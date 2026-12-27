"""Background indexing jobs, freshness checks, ETA history, and wait loops for unreal-autoindex."""
from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

logger = logging.getLogger(__name__)

CHECK_TIMEOUT = 45

h = None


def bind(mod) -> None:
    global h
    h = mod


# ---- jobs (full mode) ------------------------------------------------------------------------------
def _key(project: Path) -> str:
    return hashlib.sha1(str(project).casefold().encode("utf-8")).hexdigest()[:12]


def _status_path(project: Path) -> Path:
    return h._jobs_dir() / f"{_key(project)}.json"


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _engine_status_path(namespace: str) -> Path:
    return h._jobs_dir() / f"engine-{namespace}.json"


def read_job(project: Path) -> dict | None:
    return _read_status(_status_path(project))


def _read_status(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("state") == "running" and not _pid_alive(int(data.get("pid") or 0)):
        if time.time() - float(data.get("startedAt") or 0) > 10:  # runner died without a final write
            data["state"] = "failed"
            data.setdefault("error", "indexing process exited unexpectedly")
    return data


def _history() -> dict:
    try:
        data = json.loads(h._history_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _record_history(job: dict) -> None:
    if job.get("state") != "done" or not job.get("elapsedSec"):
        return
    hist = _history()
    if job.get("kind") == "engine":
        hist["engine:" + str(job.get("namespace") or "")] = float(job["elapsedSec"])
        hist["_last_engine"] = float(job["elapsedSec"])
    else:
        hist[_key(Path(job["project"]))] = float(job["elapsedSec"])
        hist["_last"] = float(job["elapsedSec"])
    try:
        h._data_dir().mkdir(parents=True, exist_ok=True)
        h._history_path().write_text(json.dumps(hist), encoding="utf-8")
    except OSError:
        pass


def _eta_text(project: Path) -> str:
    hist = _history()
    sec = hist.get(_key(project)) or hist.get("_last")
    if not sec:
        return ""
    minutes = max(1, round(float(sec) / 60))
    return h._t("eta.project", m=minutes)


def _engine_eta(namespace: str) -> str:
    hist = _history()
    sec = hist.get("engine:" + namespace) or hist.get("_last_engine")
    return h._t("eta.engine", m=max(1, round(float(sec) / 60))) if sec else ""


def run_check(project: Path) -> dict:
    rt = h._runtime()
    if rt is None:
        return {"ok": False, "status": "lite", "reason": "unreal MCP not installed"}
    python, env = rt
    out = h._run_runner(python, env, ["check2", str(project)])
    if not out.get("ok"):
        out.setdefault("status", "error")
    return out


def _spawn_runner(args: list, log_name: str) -> int | None:
    """Start the runner detached (it outlives a CLI call); returns its pid."""
    rt = h._runtime()
    if rt is None:
        return None
    python, env = rt
    jobs = h._jobs_dir()
    jobs.mkdir(parents=True, exist_ok=True)
    log = open(jobs / log_name, "a", encoding="utf-8")
    log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(str(a) for a in args[:3])}\n")
    log.flush()
    base = 0
    if os.name == "nt":
        base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        for flags in ((base | 0x01000000, base) if os.name == "nt" else (0,)):  # 0x01000000: break away from a job object
            try:
                proc = subprocess.Popen([python, "-B", str(h.RUNNER), *[str(a) for a in args]], env=env,
                                        cwd=env["UNREAL58_ROOT"], stdin=subprocess.DEVNULL, stdout=log,
                                        stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
                return proc.pid
            except OSError:
                if flags == base:
                    raise
    finally:
        log.close()
    return None


def _engine_job_running() -> dict | None:
    try:
        paths = sorted(h._jobs_dir().glob("engine-*.json"))
    except OSError:
        return None
    for p in paths:
        job = _read_status(p)
        if job and job.get("state") == "running":
            return job
    return None


def start_engine_job(project: Path, info: dict) -> dict:
    """Build the first index of the project's engine (and that project) in the background. One engine
    build at a time: while another runs, the caller gets that job back with busy=True."""
    busy = _engine_job_running()
    if busy:
        return {**busy, "busy": True}
    ns = str(info.get("namespace") or "unknown")
    paths = [_engine_status_path(ns), _status_path(project)]
    job = {"state": "running", "kind": "engine", "project": str(project), "projectName": project.stem,
           "engineVersion": info.get("engineVersion"), "engineRoot": info.get("engineRoot"), "namespace": ns,
           "startedAt": time.time(), "progress": "starting"}
    try:
        pid = _spawn_runner(["build-engine", info.get("engineRoot") or "", project, *paths], f"engine-{ns}.log")
    except OSError as exc:
        return {**job, "state": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
    if not pid:
        return {**job, "state": "failed", "error": "unreal MCP not installed"}
    job["pid"] = pid
    for p in paths:
        h._write_json_atomic(p, job)
    logger.info("[unreal-autoindex] started UE %s engine index build pid=%s for %s", info.get("engineVersion"), pid, project)
    return job


def _assoc_version(project: Path) -> str | None:
    """"5.8" for EngineAssociation 5.8 / 5.8.1, or read from Engine/Build/Build.version for source-build {GUID}."""
    try:
        data = json.loads(project.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    assoc = str(data.get("EngineAssociation") or "").strip() if isinstance(data, dict) else ""
    m = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)*", assoc)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    if assoc.startswith("{"):
        ed = h._engine_dir(assoc) if h is not None else None
        if ed is not None:
            vf = ed / "Engine" / "Build" / "Build.version"
            try:
                vdata = json.loads(vf.read_text(encoding="utf-8-sig"))
                maj, mn = vdata.get("MajorVersion"), vdata.get("MinorVersion")
                if maj is not None and mn is not None:
                    return f"{maj}.{mn}"
            except (OSError, ValueError):
                pass
    return None


def _catalog_wait(timeout: float) -> list[Path]:
    """h._catalog(), but waits (CLI only) until the project scan has finished."""
    value = h._catalog()
    rag = h._mcp_entries().get(h.MCP_SERVER) or {}
    key = "lite" if (h.mode() != "full" or h._managed(rag)) else "full"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with h._det._catalog_lock:
            state = h._det._catalog_states.get(key) or {}
            if not state.get("busy"):
                return list(state.get("value") if state.get("value") is not None else value)
        time.sleep(0.1)
    return value


def start_build_all(engines: list[dict]) -> dict:
    """Index every detected engine that has no index yet, one after another, in the background.
    The UE tool needs a project of that engine for its first build, so an engine none of the found
    projects uses is skipped (it is built the first time one of its projects comes up)."""
    h._mcp._rt_cache.update(key=None)
    todo = [e for e in engines if not (h._index_root() / e["namespace"] / "rag.sqlite").is_file()]
    if not todo:
        return {"started": False, "message": h._t("build.all_done")}
    busy = _engine_job_running()
    if busy:
        return {"started": False, "message": h._t("build.busy", ver=busy.get("engineVersion"))}
    projects = _catalog_wait(h.CATALOG_BG_BUDGET + 5)
    plan, skipped = {}, []
    for e in todo:
        cands = [p for p in projects if h._assoc_version(p) in {e["version"], None}]
        cands.sort(key=lambda p: h._assoc_version(p) is None)  # exact version first, GUID-bound after
        if cands:
            plan[e["root"]] = [str(p) for p in cands[:20]]
        else:
            skipped.append(e["version"])
    todo = [e for e in todo if e["root"] in plan]
    skip_msg = h._t("build.skipped", vers=", ".join(skipped)) if skipped else ""
    if not todo:
        return {"started": False, "skipped": skipped, "message": skip_msg}
    h._write_json_atomic(h._jobs_dir() / "build-projects.json", plan)
    paths = [_engine_status_path(e["namespace"]) for e in todo]
    for e, path in zip(todo, paths):  # written before the runner starts, so its own updates win
        h._write_json_atomic(path, {
            "state": "running" if e is todo[0] else "queued", "kind": "engine", "engineVersion": e["version"],
            "engineRoot": e["root"], "namespace": e["namespace"], "pid": 0, "startedAt": time.time(),
            "progress": "starting" if e is todo[0] else "waiting"})
    try:
        pid = _spawn_runner(["build-engines", h._jobs_dir(), *[e["root"] for e in todo]], "engines-all.log")
    except OSError as exc:
        pid, error = None, h._t("build.start_err", err=exc)
    else:
        error = "" if pid else h._t("build.no_mcp")
    for path in paths:
        job = _read_status(path) or {}
        if not pid:
            if job.get("pid") == 0:
                path.unlink(missing_ok=True)
        elif not job.get("pid") and job.get("state") in {"running", "queued"}:
            h._write_json_atomic(path, {**job, "pid": pid})
    if not pid:
        return {"started": False, "message": error}
    return {"started": True, "pid": pid, "engines": [e["version"] for e in todo], "skipped": skipped,
            "message": skip_msg}


def start_job(project: Path) -> dict:
    """Start (or join) the background refresh of one project's source rows."""
    job = read_job(project)
    if job and job.get("state") == "running":
        return job
    status = _status_path(project)
    try:
        pid = _spawn_runner(["index2", project, status], f"{_key(project)}.log")
    except OSError as exc:
        return {"state": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
    if not pid:
        return {"state": "failed", "error": "unreal MCP not installed"}
    job = {"state": "running", "kind": "project", "project": str(project), "projectName": project.stem,
           "pid": pid, "startedAt": time.time(), "progress": "starting"}
    h._write_json_atomic(status, job)
    logger.info("[unreal-autoindex] started project_source refresh pid=%s for %s", pid, project)
    return job


def wait_job(project: Path, timeout: float) -> dict | None:
    deadline = time.monotonic() + timeout
    job = read_job(project)
    while job and job.get("state") == "running" and time.monotonic() < deadline:
        time.sleep(2)
        job = read_job(project)
    if job and job.get("state") == "done":
        _record_history(job)
    return job


