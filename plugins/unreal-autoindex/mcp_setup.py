"""Locations, settings, config.yaml MCP runtime parsing, engine detection, and managed setup/remove."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
RUNNER = PLUGIN_DIR / "ue_index_runner.py"
SETTINGS_NAME = "settings.json"
ENV_ADMIN_IDS = "UNREAL_AUTOINDEX_ADMIN_IDS"
ENV_PROJECT_ROOTS = "UNREAL_AUTOINDEX_PROJECT_ROOTS"
LOCAL_PLATFORMS = frozenset({
    "", "cli", "desktop", "tui", "acp", "api", "api_server", "webapp", "dashboard",
    "local", "kanban", "a2a",
})
AUTOMATED_PLATFORMS = frozenset({"cron"})
MCP_SERVER = "unreal-rag"
AGENT_SERVER = "unreal-agent"
UE_BUNDLE = PLUGIN_DIR / "ue"
MANAGED_ENV = "UNREAL_AUTOINDEX_MANAGED"
ENV_ENGINE_ROOTS = "UNREAL_AUTOINDEX_ENGINE_ROOTS"
ENV_INDEX_ROOT = "UNREAL_AUTOINDEX_INDEX_ROOT"
RAG_TOOLS = ("unreal_rag_search", "unreal_symbol_lookup", "unreal_get_active_project", "unreal_rag_health")
ENGINES_TTL = 600
AUTO_SETUP_RETRY = 600
AUTO_OFF_NAME = "auto-setup-off"
ENV_KEYS = ("SHARED_UNREAL_CONFIG", "DIRECT_RAG_STATE_ROOT", "UNREAL58_ROOT", "UNREAL_RAG_INDEX_PATH",
            "UNREAL_ENGINE_ROOT", "UNREAL_ENGINE_ROOT_ASSOCIATION", "PYTHONUTF8", "PYTHONIOENCODING")
RUNTIME_TTL = 60
CHECK_TIMEOUT = 45

_json_cache: dict = {}
_rt_cache: dict = {"key": None, "at": 0.0, "value": None}
_setup_lock = threading.RLock()
_engines_cache: dict = {"at": 0.0, "value": None}
_auto_setup: dict = {"at": -1e9}

h = None


def bind(mod) -> None:
    global h
    h = mod


# ---- locations -----------------------------------------------------------------------------------
def _hermes_home() -> Path:
    try:  # the profile being served, when running inside Hermes
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(os.environ.get("HERMES_HOME") or (Path(local) / "hermes"))


def _data_dir() -> Path:
    return _hermes_home() / "plugin-data" / "unreal-autoindex"


def _jobs_dir() -> Path:
    return _data_dir() / "jobs"


def _history_path() -> Path:
    return _data_dir() / "history.json"


def _read_json_cached(path: Path):
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return None
    hit = _json_cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        logger.warning("[unreal-autoindex] ignoring unreadable %s: %s", path, exc)
        value = None
    _json_cache[str(path)] = (mtime, value)
    return value


# ---- settings (admin IDs, extra project roots) ---------------------------------------------------
def _settings_files() -> list[Path]:
    return [PLUGIN_DIR / SETTINGS_NAME, _data_dir() / SETTINGS_NAME]


def _settings_list(key: str) -> list:
    out: list = []
    if h is not None and h._ctx is not None and hasattr(h._ctx, "get_config"):
        try:
            cv = h._ctx.get_config(key, None)
            if isinstance(cv, (str, int)) and not isinstance(cv, bool) and str(cv).strip():
                out.append(cv)
            elif isinstance(cv, list):
                out += [v for v in cv if isinstance(v, (str, int)) and not isinstance(v, bool)]
        except Exception:
            pass
    for path in _settings_files():
        data = _read_json_cached(path)
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, (str, int)):
            value = [value]
        if isinstance(value, list):
            out += [v for v in value if isinstance(v, (str, int)) and not isinstance(v, bool)]
    return out


def admin_discord_ids() -> frozenset[str]:
    raw = [str(v) for v in _settings_list("admin_discord_ids")]
    raw += re.split(r"[\s,;]+", os.environ.get(ENV_ADMIN_IDS, ""))
    ids = set()
    for item in raw:
        ids.update(t for t in re.split(r"[\s,;]+", item.strip()) if t.isdigit())
    return frozenset(ids)


def _is_admin(platform: str, sender: str, parent_session_id: str = "") -> bool:
    p = str(platform or "").strip().lower()
    if p in LOCAL_PLATFORMS:
        return True
    return p == "discord" and str(sender or "").strip() in admin_discord_ids()


# ---- configuration (the Unreal MCP entries in config.yaml) ----------------------------------------
def _scalar(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return json.loads(raw)  # YAML double-quoted escapes match JSON for Windows paths
    if raw.startswith("'") and raw.endswith("'") and len(raw) >= 2:
        return raw[1:-1].replace("''", "'")
    return raw.split(" #", 1)[0].strip()


def parse_mcp_entry(text: str, server: str) -> dict:
    """command, args, env and enabled of one mcp_servers entry, without a YAML library (the gateway's
    YAML module is not importable from every Hermes interpreter). Only the plain block shape Hermes
    writes; anything else reads as "not installed", which only means lite mode."""
    lines = text.splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if re.fullmatch(r"mcp_servers:\s*(?:#.*)?", l))
    except StopIteration:
        return {}
    entry: dict = {}
    in_server, server_indent, section = False, 0, None
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            break
        stripped = line.strip()
        if not in_server:
            key, _, value = stripped.partition(":")
            if key.strip("'\"") == server and not value.strip():
                in_server, server_indent = True, indent
            continue
        if indent <= server_indent:
            break
        if section == "args" and stripped.startswith("- ") and indent >= server_indent + 2:
            entry.setdefault("args", []).append(_scalar(stripped[2:]))
            continue
        if indent == server_indent + 2:
            key, _, value = stripped.partition(":")
            section = key if not value.strip() else None
            if key == "command" and value.strip():
                entry["command"] = _scalar(value)
            elif key == "enabled" and value.strip():
                entry["enabled"] = _scalar(value).lower() not in {"false", "no", "off", "0"}
            continue
        if section == "env":
            key, _, value = stripped.partition(":")
            if value.strip():
                entry.setdefault("env", {})[key.strip("'\"")] = _scalar(value)
    return entry


def _mcp_entries() -> dict:
    cfg = _hermes_home() / "config.yaml"
    try:
        mtime = cfg.stat().st_mtime_ns
    except OSError:
        return {}
    hit = _json_cache.get("cfg:" + str(cfg))
    if hit and hit[0] == mtime:
        return hit[1]
    entries: dict = {}
    try:
        text = cfg.read_text(encoding="utf-8-sig")
        entries = {name: parse_mcp_entry(text, name) for name in (MCP_SERVER, AGENT_SERVER)}
    except Exception as exc:
        logger.warning("[unreal-autoindex] cannot read %s: %s", cfg, exc)
    _json_cache["cfg:" + str(cfg)] = (mtime, entries)
    return entries


def _command_path(command: str) -> str | None:
    if not command:
        return None
    p = Path(os.path.expandvars(os.path.expanduser(command)))
    if p.is_file():
        return str(p)
    return shutil.which(command)


def _entry_usable(entry: dict) -> bool:
    if not entry or entry.get("enabled") is False or not _command_path(str(entry.get("command") or "")):
        return False
    script = next((a for a in entry.get("args") or [] if str(a).lower().endswith((".py", ".js"))), None)
    return script is None or Path(script).is_file()


def _runtime_uncached() -> tuple[str, dict] | None:
    entry = _mcp_entries().get(MCP_SERVER) or {}
    if not _entry_usable(entry) or not RUNNER.is_file():
        return None
    env_cfg = {k: str(v) for k, v in (entry.get("env") or {}).items() if k in ENV_KEYS}
    root, index = env_cfg.get("UNREAL58_ROOT"), env_cfg.get("UNREAL_RAG_INDEX_PATH")
    if not root or not index or not (Path(root) / "scripts").is_dir() or not Path(index).parent.is_dir():
        return None
    return _command_path(str(entry["command"])), _child_env(env_cfg)


def _child_env(env_cfg: dict) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP"}}
    env.update(env_cfg)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _runtime() -> tuple[str, dict] | None:
    """The Unreal MCP's Python and env, or None when it is not installed (lite mode)."""
    key = (str(_hermes_home()), id(_mcp_entries()))
    now = time.monotonic()
    if _rt_cache["key"] == key and now - _rt_cache["at"] < RUNTIME_TTL:
        return _rt_cache["value"]
    value = _runtime_uncached()
    _rt_cache.update(key=key, at=now, value=value)
    return value


def mode() -> str:
    return "full" if _runtime() is not None else "lite"


def _agent_available() -> bool:
    return _entry_usable(_mcp_entries().get(AGENT_SERVER) or {})


def _shared_config() -> dict:
    rt = _runtime()
    path = rt[1].get("SHARED_UNREAL_CONFIG") if rt else ""
    data = _read_json_cached(Path(path)) if path else None
    return data if isinstance(data, dict) else {}


def _active_project() -> Path | None:
    raw = str(_shared_config().get("activeProject") or "")
    p = Path(raw) if raw else None
    return p.resolve() if p and p.is_file() else None


# ---- managed setup: the bundled UE tool, registered by this plugin ---------------------------------
def _managed(entry: dict) -> bool:
    return str((entry.get("env") or {}).get(MANAGED_ENV) or "") == "1"


def _bundle_ready() -> bool:
    return (UE_BUNDLE / "scripts" / "unreal_rag_direct.py").is_file() and RUNNER.is_file()


def _version_key(text: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", text))


def _hermes_python() -> Path | None:
    """Hermes' own Python (its bundled runtime): it runs the bundled search server and indexing."""
    exe = Path(sys.executable) if sys.executable else None
    if exe and exe.is_file() and exe.stem.lower() == "python":
        return exe
    found = sorted((_hermes_home() / "tools").glob("python-*/python.exe"),
                   key=lambda p: _version_key(p.parent.name), reverse=True)
    return found[0] if found else None


def _index_root() -> Path:
    raw = os.environ.get(ENV_INDEX_ROOT) or next((str(v) for v in _settings_list("index_root") if str(v).strip()), "")
    return Path(os.path.expandvars(os.path.expanduser(raw))) if raw else Path.home() / ".evidence-first" / "indexes"


def _managed_env(base_index: Path) -> dict:
    data = _data_dir()
    return {
        "SHARED_UNREAL_CONFIG": str(data / "unreal-workspace.json"),
        "DIRECT_RAG_STATE_ROOT": str(data / "state" / "unreal-rag-direct"),
        "UNREAL58_ROOT": str(UE_BUNDLE),
        "UNREAL_RAG_INDEX_PATH": str(base_index),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "ALLOW_WRITE": "0",
        "ALLOW_COMMANDS": "0",
        "ALLOW_UNREAL_BUILD": "0",
        MANAGED_ENV: "1",
    }


def _desired_entry(python: Path, base_index: Path) -> dict:
    return {"command": str(python),
            "args": [str(UE_BUNDLE / "scripts" / "unreal_rag_direct.py"), "--index", str(base_index)],
            "timeout": 120, "env": _managed_env(base_index), "tools": {"include": list(RAG_TOOLS)}}


def _entry_matches(parsed: dict, desired: dict) -> bool:
    norm = lambda v: str(v).replace("/", "\\").casefold()  # noqa: E731
    env = parsed.get("env") or {}
    return (parsed.get("enabled") is not False
            and norm(parsed.get("command") or "") == norm(desired["command"])
            and [norm(a) for a in parsed.get("args") or []] == [norm(a) for a in desired["args"]]
            and all(norm(env.get(k, "")) == norm(v) for k, v in desired["env"].items()))


def _run_runner(python: str, env: dict, args: list, timeout: float = CHECK_TIMEOUT) -> dict:
    try:
        cp = subprocess.run([python, "-B", str(RUNNER), *args], env=env, cwd=env["UNREAL58_ROOT"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        line = (cp.stdout or "").strip().splitlines()[-1:] or ["{}"]
        out = json.loads(line[0])
        return out if isinstance(out, dict) else {"ok": False}
    except Exception as exc:
        return {"ok": False, "status": "error", "reason": f"{type(exc).__name__}: {exc}"[:300]}


def _extra_engine_roots() -> list[str]:
    raw = [str(v) for v in _settings_list("engine_roots")]
    raw += os.environ.get(ENV_ENGINE_ROOTS, "").split(os.pathsep)
    return [os.path.expandvars(os.path.expanduser(r.strip())) for r in raw if r.strip()]


def detect_engines(force: bool = False) -> list[dict]:
    """Installed engines that can be indexed (Engine/Source and Build.version present), newest first:
    the UE tool's own discovery (launcher list, registry, source builds) plus settings engine_roots."""
    now = time.monotonic()
    if not force and _engines_cache["value"] is not None and now - _engines_cache["at"] < ENGINES_TTL:
        return list(_engines_cache["value"])
    rt = _runtime()
    if rt is not None:
        python, env = rt
    else:
        exe = _hermes_python()
        if exe is None or not _bundle_ready():
            return []
        python, env = str(exe), _child_env({"UNREAL58_ROOT": str(UE_BUNDLE)})
    out = _run_runner(python, env, ["engines", *_extra_engine_roots()])
    value = [e for e in out.get("engines") or [] if isinstance(e, dict) and e.get("root") and e.get("namespace")]
    if out.get("ok"):
        _engines_cache.update(at=now, value=value)
    elif _engines_cache["value"] is not None:  # a failed probe keeps the last good answer
        logger.info("[unreal-autoindex] engine probe failed: %s", out.get("reason"))
        return list(_engines_cache["value"])
    return value


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _write_shared_config(engines: list[dict], base_index: Path) -> Path:
    """The UE tool's shared workspace config for the bundled server (plugin-data, never LM Studio's)."""
    path = _data_dir() / "unreal-workspace.json"
    current = _read_json_cached(path)
    data = dict(current) if isinstance(current, dict) else {
        "activeProject": None, "autoEditorExport": False, "installEditorGraphPlugin": False}
    newest = engines[0]
    roots = [str(p) for p in _settings_list("project_roots")]
    data.update({
        "projectSearchRoots": roots or data.get("projectSearchRoots") or [],
        "defaultEngineRoot": newest["root"],
        "engineRootsByAssociation": {e["version"]: e["root"] for e in reversed(engines)},
        "engineVersion": newest["version"],
        "indexNamespace": newest["namespace"],
        "indexPath": str(base_index),
        "indexingTier": "standard",
    })
    if data != current:
        _write_json_atomic(path, data)
    return path


def _backup_config() -> Path | None:
    cfg = _hermes_home() / "config.yaml"
    if not cfg.is_file():
        return None
    dest = _hermes_home() / "backups" / f"config.yaml.bak-{time.strftime('%Y%m%d-%H%M%S')}-unreal-autoindex"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg, dest)
    return dest


def _forget_config_cache() -> None:
    _json_cache.pop("cfg:" + str(_hermes_home() / "config.yaml"), None)
    _rt_cache.update(key=None, at=0.0, value=None)


def _save_entry(entry: dict) -> tuple[bool, str]:
    """Write mcp_servers.unreal-rag via Hermes' public hermes_cli.config load/save API."""
    try:
        from hermes_cli.config import load_config, save_config
    except Exception as exc:
        return False, h._t("setup.no_hermes_cfg", err=type(exc).__name__)
    try:
        cfg = load_config()
        servers = cfg.get("mcp_servers")
        if not isinstance(servers, dict):
            servers = {}
            cfg["mcp_servers"] = servers
        there = servers.get(MCP_SERVER)
        env = there.get("env") if isinstance(there, dict) else None
        if there and not (isinstance(env, dict) and str(env.get(MANAGED_ENV) or "") == "1"):
            # parse_mcp_entry reads only Hermes' own block style; an entry in another style is still the user's
            return False, h._t("setup.user_entry")
        servers[MCP_SERVER] = entry
        save_config(cfg)
    except Exception as exc:
        return False, h._t("setup.save_failed", err=f"{type(exc).__name__}: {exc}")[:300]
    finally:
        _forget_config_cache()
    return True, ""


def setup(build_all: bool = False, reason: str = "setup") -> dict:
    """Register the bundled Unreal search server for every installed engine. Idempotent; never touches
    an unreal-rag entry the user made; config.yaml is backed up before any change."""
    with _setup_lock:
        _forget_config_cache()
        rag = _mcp_entries().get(MCP_SERVER) or {}
        if rag and not _managed(rag):
            if _entry_usable(rag):
                return {"ok": True, "changed": False, "state": "external",
                        "message": h._t("setup.external_ok")}
            return {"ok": False, "changed": False, "state": "external_broken",
                    "message": h._t("setup.external_broken")}
        if not _bundle_ready():
            return {"ok": False, "changed": False, "state": "bundle_missing",
                    "message": h._t("setup.bundle_missing", path=UE_BUNDLE)}
        python = _hermes_python()
        if python is None:
            return {"ok": False, "changed": False, "state": "python_missing",
                    "message": h._t("setup.python_missing")}
        engines = detect_engines(force=True)
        if not engines:
            return {"ok": True, "changed": False, "state": "no_engine", "engines": [],
                    "message": h._t("setup.no_engine")}
        base = _index_root() / engines[0]["namespace"] / "rag.sqlite"
        base.parent.mkdir(parents=True, exist_ok=True)
        (_data_dir() / "state" / "unreal-rag-direct").mkdir(parents=True, exist_ok=True)
        _write_shared_config(engines, base)
        desired = _desired_entry(python, base)
        changed, backup = False, None
        if not (rag and _entry_matches(rag, desired)):
            backup = _backup_config()
            ok, msg = _save_entry(desired)
            if not ok:
                return {"ok": False, "changed": False, "state": "save_failed", "message": msg,
                        "backup": str(backup) if backup else None}
            changed = True
            logger.info("[unreal-autoindex] %s: registered the bundled Unreal MCP (%s), backup %s", reason,
                        ", ".join(e["version"] for e in engines), backup)
        out = {"ok": True, "changed": changed, "state": "managed", "engines": engines, "index": str(base),
               "backup": str(backup) if backup else None}
        if build_all:
            out["build"] = h.start_build_all(engines)
        return out


def _maybe_auto_setup() -> None:
    """On an admin's Unreal turn: register the bundled server when no Unreal MCP is configured, keep a
    managed entry pointing at the current Hermes Python and engines. Never touches the user's own entry."""
    now = time.monotonic()
    if now - _auto_setup["at"] < AUTO_SETUP_RETRY or not _bundle_ready() or _auto_setup_off():
        return
    rag = _mcp_entries().get(MCP_SERVER) or {}
    if rag and not _managed(rag):
        return
    _auto_setup["at"] = now
    try:
        res = setup(reason="auto")
        if not res.get("ok"):
            logger.info("[unreal-autoindex] automatic setup skipped: %s", res.get("message"))
    except Exception as exc:
        logger.warning("[unreal-autoindex] automatic setup failed: %s", exc)


def _auto_setup_off() -> bool:
    return (_data_dir() / AUTO_OFF_NAME).is_file()


def _set_auto_setup_off(off: bool) -> None:
    marker = _data_dir() / AUTO_OFF_NAME
    if off:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + " hermes unreal remove\n", encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)


def _is_runner_process(pid: int) -> bool:
    """Only ever stop a process whose command line is this plugin's runner (pids get reused)."""
    if os.name != "nt":
        try:
            return "ue_index_runner.py" in Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
        except OSError:
            return False
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return "ue_index_runner.py" in (cp.stdout or "")
    except Exception:
        return False


def stop_jobs() -> list[dict]:
    """Stop this plugin's background indexing (one entry per process). Safe mid-build: builds are
    staged and swapped in atomically, the index lock is released by the OS, the old index stays."""
    try:
        paths = sorted(_jobs_dir().glob("*.json"))
    except OSError:
        return []
    by_pid: dict[int, dict] = {}
    for p in paths:
        job = h._read_status(p)
        if not job or job.get("state") not in {"running", "queued"}:
            continue
        pid = int(job.get("pid") or 0)
        what = (h._t("job.engine_what", ver=job.get("engineVersion") or "?") if job.get("kind") == "engine"
                else h._t("job.project_what", name=job.get("projectName") or "?"))
        rec = by_pid.setdefault(pid, {"pid": pid, "what": [], "paths": []})
        if what not in rec["what"]:
            rec["what"].append(what)
        rec["paths"].append((p, job))
    out = []
    for pid, rec in by_pid.items():
        alive = h._pid_alive(pid)
        stopped = not alive
        if alive and _is_runner_process(pid):
            try:
                cp = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"] if os.name == "nt" else ["kill", str(pid)],
                                    capture_output=True, text=True, errors="replace", timeout=30,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                stopped = cp.returncode == 0 or not h._pid_alive(pid)
            except Exception:
                stopped = False
        for p, job in rec["paths"]:
            if stopped:
                try:
                    _write_json_atomic(p, {**job, "state": "failed", "finishedAt": time.time(),
                                           "error": "stopped by `hermes unreal remove`"})
                except OSError:
                    pass
        out.append({"pid": pid, "what": ", ".join(rec["what"]), "wasRunning": alive, "stopped": stopped})
    return out


def remove() -> dict:
    """Undo `setup` for an uninstaller: drop mcp_servers.unreal-rag only when this plugin wrote it
    (env UNREAL_AUTOINDEX_MANAGED=1), after a dated config.yaml backup, with Hermes' own writer.
    Stops this plugin's background indexing. Indexes and plugin-data stay."""
    with _setup_lock:
        _forget_config_cache()
        try:
            from hermes_cli.config import load_config, save_config
        except Exception as exc:
            return {"ok": False, "state": "error", "message": h._t("setup.no_hermes_cfg", err=type(exc).__name__)}
        _set_auto_setup_off(True)  # an Unreal turn before `plugins disable` must not register it again
        try:
            cfg = load_config()
        except Exception as exc:
            return {"ok": False, "changed": False, "state": "error", "message": h._t("setup.read_failed", err=f"{type(exc).__name__}: {exc}")[:300]}
        servers = cfg.get("mcp_servers") or {}
        entry = servers.get(MCP_SERVER) if isinstance(servers, dict) else None
        jobs = stop_jobs()
        if entry is None:
            return {"ok": True, "changed": False, "state": "none", "jobs": jobs,
                    "message": h._t("remove.none")}
        env = entry.get("env") if isinstance(entry, dict) else None
        if not (isinstance(env, dict) and str(env.get(MANAGED_ENV) or "") == "1"):
            return {"ok": True, "changed": False, "state": "external", "jobs": jobs,
                    "message": h._t("remove.external")}
        backup = _backup_config()
        try:
            servers_copy = dict(servers)
            removed = servers_copy.pop(MCP_SERVER, None) is not None
            if servers_copy:
                cfg["mcp_servers"] = servers_copy
            else:
                cfg.pop("mcp_servers", None)
            save_config(cfg)
        except Exception as exc:
            return {"ok": False, "changed": False, "state": "save_failed", "jobs": jobs,
                    "backup": str(backup) if backup else None,
                    "message": h._t("setup.save_failed", err=f"{type(exc).__name__}: {exc}")[:300]}
        finally:
            _forget_config_cache()
        logger.info("[unreal-autoindex] remove: bundled Unreal MCP entry removed, backup %s", backup)
        return {"ok": True, "changed": removed, "state": "removed", "jobs": jobs,
                "backup": str(backup) if backup else None,
                "message": h._t("remove.done")}


