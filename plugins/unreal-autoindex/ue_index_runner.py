"""Out-of-process helper for the unreal-autoindex Hermes plugin.

Runs with the Unreal MCP's Python (the same interpreter as the unreal-rag MCP server), never inside
Hermes. Commands:

  check <project.uproject>            read-only: is this project's slice of rag.sqlite fresh?
  index <project.uproject> <status>   refresh ONLY that project's source rows (scope project_source)
  (v2, one index per installed engine, sibling folders <indexes>/unrealXY)
  engines [extra_root...]             read-only: installed engines that can be indexed
  check2 / index2                     as check / index, for the index of the project's own engine
  build-engine <root> <uproject|''> <status>...   first index of one engine (+ that project)
  build-engines <status_dir> <root>...            first index of each engine that has none, in turn

`index` never launches Unreal Editor, never recollects engine source, never changes the shared
active project and never touches project files: it rebuilds the project's rows in the existing
engine-bound rag.sqlite through the tool's own locked, staged, atomic refresh.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
import traceback
from pathlib import Path


def _setup() -> tuple[Path, Path]:
    root = Path(os.environ["UNREAL58_ROOT"]).resolve()
    scripts = root / "scripts"
    sys.path.insert(0, str(scripts))
    os.chdir(root)
    index = Path(os.environ["UNREAL_RAG_INDEX_PATH"]).resolve()
    return root, index


def _uproject(arg: str) -> Path:
    p = Path(arg).expanduser().resolve()
    if p.suffix.casefold() != ".uproject" or not p.is_file():
        raise SystemExit(json.dumps({"ok": False, "error": f"not an existing .uproject: {p}"}))
    return p


def _engine_version(project: Path) -> str:
    try:
        data = json.loads(project.read_text(encoding="utf-8-sig"))
        return str(data.get("EngineAssociation") or "")
    except (OSError, ValueError):
        return ""


def check(project: Path) -> dict:
    root, index = _setup()
    from direct_rag_freshness import project_freshness
    from direct_rag_refresh_target import resolve_project_refresh_target

    target = resolve_project_refresh_target(index, root, project)
    out = {
        "ok": True,
        "project": str(project),
        "projectName": project.stem,
        "engineAssociation": _engine_version(project),
        "indexExists": index.is_file(),
        "targetOk": target.get("ok") is True,
    }
    if target.get("ok") is not True:
        out.update({"status": "unsupported", "reason": str(target.get("errorCode") or target.get("error") or "target_unresolved"),
                    "detail": str(target.get("error") or "")[:400]})
        return out
    # Only the configured engine index (the one the MCP server reads) may be refreshed. A project on
    # another engine version would get a new, engine-less sibling index that nothing reads.
    target_index = Path(str(target.get("index") or "")).resolve()
    if target_index != index or target.get("unbuiltIndex"):
        out.update({"status": "unsupported", "reason": "engine_index_mismatch",
                    "projectEngineVersion": target.get("projectEngineVersion"),
                    "detail": f"project needs {target_index}, MCP reads {index}"})
        return out
    if not index.is_file():
        out.update({"status": "missing", "reason": "index_missing"})
        return out
    fr = _freshness_with_retry(index, project)
    state = (fr.get("projectStates") or [{}])[0]
    out.update({"status": state.get("status") or fr.get("freshnessStatus") or "unknown",
                "reason": state.get("reason") or fr.get("reason") or ""})
    return out


def _freshness_with_retry(index: Path, project: Path) -> dict:
    from direct_rag_freshness import invalidate_freshness_cache, project_freshness

    fr = project_freshness(index, projects=[str(project)])
    state = (fr.get("projectStates") or [{}])[0]
    if (state.get("reason") == "collection_provenance_unknown"
            and state.get("snapshotCoverage") == "unknown"):
        invalidate_freshness_cache()
        fr = project_freshness(index, projects=[str(project)])
    return fr


def _extract_refresh_error(result: dict) -> tuple[str | None, str]:
    if not isinstance(result, dict):
        return None, str(result)[:500]
    sources = [result]
    for key in ("projectSourceSync", "editorMetadataSetup", "transactionError"):
        sub = result.get(key)
        if isinstance(sub, dict):
            sources.append(sub)
            if isinstance(sub.get("transactionError"), dict):
                sources.append(sub["transactionError"])
    code = next((s.get("errorCode") for s in sources if s.get("errorCode")), None)
    msg = next((str(s.get("error")).strip() for s in sources if str(s.get("error") or "").strip()), "")
    for s in sources:
        steps = s.get("steps")
        if isinstance(steps, list):
            for st in reversed(steps):
                if isinstance(st, dict) and st.get("ok") is False:
                    step_name = st.get("name") or st.get("script") or "step"
                    step_detail = (str(st.get("error") or "").strip()
                                   or str(st.get("stderr") or "").strip()
                                   or str(st.get("stdout") or "").strip())
                    if step_detail and step_detail not in msg:
                        detail = f"{step_name}: {step_detail[-300:]}"
                        msg = f"{msg} ({detail})" if msg else detail
                    break
    if not msg:
        failed_step = next((s.get("failedStep") for s in sources if s.get("failedStep")), None)
        if failed_step:
            msg = f"failed at {failed_step}"
    return (str(code) if code else None), msg[:500]


def _write_status(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def index(project: Path, status_path: Path) -> dict:
    started = time.time()
    status = {"state": "running", "project": str(project), "projectName": project.stem, "pid": os.getpid(),
              "startedAt": started, "progress": "starting"}
    _write_status(status_path, status)
    try:
        pre = check(project)
        if pre.get("status") == "unsupported":
            raise RuntimeError(f"refresh refused: {pre.get('reason')} ({pre.get('detail', '')})")
        root, idx = _setup()
        from rag_refresh import refresh_active_project

        def progress(msg: str) -> None:
            status["progress"] = str(msg)[:300]
            status["updatedAt"] = time.time()
            try:
                _write_status(status_path, status)
            except OSError:
                pass

        result = refresh_active_project(scope="project_source", workspace=root, project=project,
                                        index_path=idx, force=False, allow_editor_launch=False,
                                        progress=progress)
        ok = result.get("ok") is True
        after = check(project) if ok else {}
        err_code, err_msg = (None, "") if ok else _extract_refresh_error(result)
        status.update({
            "state": "done" if ok else "failed",
            "finishedAt": time.time(),
            "elapsedSec": round(time.time() - started, 1),
            "errorCode": err_code,
            "error": err_msg,
            "freshAfter": after.get("status"),
        })
    except BaseException as exc:  # report every failure through the status file
        status.update({"state": "failed", "finishedAt": time.time(), "elapsedSec": round(time.time() - started, 1),
                       "error": f"{type(exc).__name__}: {exc}"[:500], "trace": traceback.format_exc()[-1500:]})
    _write_status(status_path, status)
    return status


# ---- v2: every installed engine gets its own index ---------------------------------------------------
# The MCP server reads one base index and, per request, the sibling <indexes>\unrealXY\rag.sqlite whose
# build manifest matches the project's engine (direct_rag_index_registry). check2/index2 therefore accept a
# sibling index; build-engine creates one from that engine's own install. check/index above stay as they
# were for older plugin versions.
def _scripts_only() -> Path:
    root = Path(os.environ["UNREAL58_ROOT"]).resolve()
    sys.path.insert(0, str(root / "scripts"))
    sys.path.insert(0, str(root))
    os.chdir(root)
    return root


def _engine_info(root: Path) -> dict | None:
    from engine_identity import read_unreal_build_identity
    from workspace_config import index_namespace_from_version

    root = Path(root)
    if not (root / "Engine" / "Source").is_dir():
        return None  # leftovers (a folder or registry key without the engine source) cannot be indexed
    ident = read_unreal_build_identity(root)
    if ident.get("status") != "observed":
        return None
    version = f"{ident['major']}.{ident['minor']}"
    return {"root": str(root.resolve()), "version": version, "fullVersion": ident.get("version"),
            "namespace": index_namespace_from_version(version)}


def engines(extra: list[str]) -> dict:
    _scripts_only()
    from workspace_paths import discover_engine_roots

    seen: dict[str, dict] = {}
    roots = [*discover_engine_roots(), *(Path(e) for e in extra if e)]
    for root in roots:
        try:
            info = _engine_info(Path(root))
        except Exception:  # one unreadable install must not hide the others
            info = None
        if info and info["root"].casefold() not in seen:
            seen[info["root"].casefold()] = info
    found = sorted(seen.values(), key=lambda e: tuple(int(x) for x in e["version"].split(".")), reverse=True)
    return {"ok": True, "engines": found}


def _project_engine_root(project: Path) -> str:
    from workspace_paths import resolve_engine_root_for_association

    res = resolve_engine_root_for_association(_engine_version(project), project.parent)
    root = Path(str(res.get("engineRoot") or "")) if res.get("ok") else None
    return str(root) if root and (root / "Engine" / "Source").is_dir() else ""


def check2(project: Path) -> dict:
    root, index = _setup()
    from direct_rag_freshness import project_freshness
    from direct_rag_refresh_target import resolve_project_refresh_target

    out = {"ok": True, "project": str(project), "projectName": project.stem,
           "engineAssociation": _engine_version(project)}
    target = resolve_project_refresh_target(index, root, project)
    # No index of the project's engine anywhere (e.g. nothing built yet on this PC) comes back as
    # RAG_ENGINE_INDEX_MISMATCH instead of an unbuilt sibling: same answer, build that engine's index.
    no_engine_index = target.get("errorCode") == "RAG_ENGINE_INDEX_MISMATCH"
    if target.get("ok") is not True and not no_engine_index:
        out.update({"status": "unsupported", "reason": str(target.get("errorCode") or target.get("error") or "target_unresolved"),
                    "detail": str(target.get("error") or "")[:400]})
        return out
    target_index = Path(str(target.get("index") or index)).resolve()
    out.update({"targetIndex": str(target_index), "projectEngineVersion": target.get("projectEngineVersion")})
    if no_engine_index or target.get("unbuiltIndex") or not target_index.is_file():
        engine_root = _project_engine_root(project)
        if not engine_root:
            out.update({"status": "unsupported", "reason": "engine_not_installed"})
            return out
        info = _engine_info(Path(engine_root)) or {}
        out.update({"status": "engine_missing", "reason": "engine_index_missing", "engineRoot": engine_root,
                    "engineVersion": info.get("version") or target.get("projectEngineVersion"),
                    "namespace": info.get("namespace")})
        return out
    fr = _freshness_with_retry(target_index, project)
    state = (fr.get("projectStates") or [{}])[0]
    status = state.get("status") or fr.get("freshnessStatus") or "unknown"
    reason = state.get("reason") or fr.get("reason") or ""
    if status in {"stale", "unknown", "missing"} and not _project_engine_root(project):
        out.update({"status": "unsupported", "reason": "engine_not_installed"})
        return out
    out.update({"status": status, "reason": reason})
    return out


_FOREIGN_PROJECT_RE = re.compile(
    r"Raw project belongs to a different engine binding:\s*([^\r\n)]+?\.uproject)",
    re.IGNORECASE,
)
_PROJECT_RAW_FILES = (
    "raw_projects.jsonl",
    "raw_project_architecture.jsonl",
    "raw_project_profiles.jsonl",
    "raw_project_symbols.jsonl",
)


def _prune_foreign_project_raw(index_path: Path, foreign: Path) -> int:
    """Remove leftover raw rows of a project whose EngineAssociation moved to a different engine,
    so this engine's index can refresh cleanly. Only touches raw cache files inside index_dir."""
    from direct_rag_refresh_lock import index_refresh_lock

    index_dir = index_path.parent
    target_stem = foreign.stem.casefold()
    target_root = str(foreign.parent.resolve()).casefold().replace("\\", "/")
    removed_total = 0

    def _matches(line: str) -> bool:
        if target_stem not in line.casefold():
            return False
        try:
            row = json.loads(line)
        except Exception:
            return False
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        proj = str(meta.get("project") or row.get("project") or "").strip().casefold()
        root_raw = str(meta.get("project_root") or meta.get("projectRoot") or "").strip()
        if not root_raw:
            return False
        try:
            root_norm = str(Path(root_raw).expanduser().resolve()).casefold().replace("\\", "/")
        except OSError:
            root_norm = root_raw.casefold().replace("\\", "/")
        return proj == target_stem and root_norm == target_root

    with index_refresh_lock(index_path):
        for name in _PROJECT_RAW_FILES:
            p = index_dir / name
            if not p.is_file():
                continue
            removed = 0
            tmp = p.with_suffix(".jsonl.prune.tmp")
            with p.open("r", encoding="utf-8") as src, tmp.open("w", encoding="utf-8") as dst:
                for line in src:
                    if _matches(line):
                        removed += 1
                    else:
                        dst.write(line)
            if removed > 0:
                os.replace(tmp, p)
                removed_total += removed
            else:
                tmp.unlink(missing_ok=True)
        arch_root = index_dir / "project_architecture"
        if arch_root.is_dir():
            for sub in list(arch_root.iterdir()):
                j = sub / "project_architecture.json"
                if not (sub.is_dir() and j.is_file()):
                    continue
                try:
                    data = json.loads(j.read_text(encoding="utf-8", errors="replace"))
                    p_name = str(data.get("project") or "").strip().casefold()
                    p_root = str(data.get("projectRoot") or data.get("project_root") or "").strip()
                    p_norm = str(Path(p_root).expanduser().resolve()).casefold().replace("\\", "/") if p_root else ""
                    if p_name == target_stem and p_norm == target_root:
                        shutil.rmtree(sub, ignore_errors=True)
                        removed_total += 1
                except Exception:
                    continue
    return removed_total


def index2(project: Path, status_path: Path) -> dict:
    started = time.time()
    status = {"state": "running", "kind": "project", "project": str(project), "projectName": project.stem,
              "pid": os.getpid(), "startedAt": started, "progress": "starting"}
    _write_status(status_path, status)
    try:
        pre = check2(project)
        if pre.get("status") in {"unsupported", "engine_missing"}:
            raise RuntimeError(f"refresh refused: {pre.get('reason')} ({pre.get('detail', '')})")
        root, _ = _setup()
        from rag_refresh import refresh_active_project

        def progress(msg: str) -> None:
            status["progress"] = str(msg)[:300]
            status["updatedAt"] = time.time()
            try:
                _write_status(status_path, status)
            except OSError:
                pass

        target_index = Path(pre["targetIndex"])
        ok, err_code, err_msg = False, None, ""
        pruned_foreign: set[str] = set()
        for _ in range(4):
            result = refresh_active_project(scope="project_source", workspace=root, project=project,
                                            index_path=target_index, force=False, allow_editor_launch=False,
                                            progress=progress)
            ok = result.get("ok") is True
            if ok:
                err_code, err_msg = None, ""
                break
            err_code, err_msg = _extract_refresh_error(result)
            m = _FOREIGN_PROJECT_RE.search(err_msg) if err_code == "ENGINE_EVIDENCE_COLLECT_FAILED" else None
            if not m:
                break
            foreign = Path(m.group(1).strip()).expanduser().resolve()
            fkey = str(foreign).casefold()
            if fkey == str(project.resolve()).casefold() or fkey in pruned_foreign:
                break
            pruned_foreign.add(fkey)
            progress(f"pruning stale foreign-engine rows for {foreign.stem}")
            if _prune_foreign_project_raw(target_index, foreign) <= 0:
                break
        after = check2(project) if ok else {}
        status.update({"state": "done" if ok else "failed", "finishedAt": time.time(),
                       "elapsedSec": round(time.time() - started, 1), "errorCode": err_code,
                       "error": err_msg, "freshAfter": after.get("status")})
    except BaseException as exc:
        status.update({"state": "failed", "finishedAt": time.time(), "elapsedSec": round(time.time() - started, 1),
                       "error": f"{type(exc).__name__}: {exc}"[:500], "trace": traceback.format_exc()[-1500:]})
    _write_status(status_path, status)
    return status


def build_engine(engine_root: Path, status_paths: list[Path], project: Path | None) -> dict:
    """First index for one installed engine (tier standard: engine public symbols + the project, if any).
    Staged and atomic (the UE tool's own build plan); the engine folder is only read. The same status goes
    to every path given (the engine's job file, and the project's when a project asked for it)."""
    started = time.time()
    status = {"state": "running", "kind": "engine", "engineRoot": str(engine_root), "pid": os.getpid(),
              "startedAt": started, "progress": "starting",
              **({"project": str(project), "projectName": project.stem} if project else {})}

    def publish() -> None:
        for path in status_paths:
            try:
                _write_status(path, status)
            except OSError:
                pass

    publish()
    try:
        root, base = _setup()
        sys.path.insert(0, str(root))  # installer.direct_rag_build lives next to scripts/
        info = _engine_info(engine_root)
        if not info:
            raise RuntimeError(f"not an indexable engine install (Engine/Source + Build.version): {engine_root}")
        status.update({"engineVersion": info["version"], "namespace": info["namespace"]})
        index = base.parent.parent / info["namespace"] / "rag.sqlite"
        status["index"] = str(index)
        index.parent.mkdir(parents=True, exist_ok=True)
        from installer.direct_rag_build import create_direct_rag_build_plan
        from direct_rag_refresh_lock import index_refresh_lock
        from direct_rag_refresh_transaction import recover_interrupted_refresh
        import subprocess

        with index_refresh_lock(index):
            recover_interrupted_refresh(index.parent)
            plan = create_direct_rag_build_plan(
                python_executable=Path(sys.executable), index_dir=index, tier="standard",
                project_roots=[project.parent] if project else [], active_project=project,
                engine_root=Path(info["root"]), root=root)
            try:
                for n, step in enumerate(plan.steps, 1):
                    status.update(progress=f"{n}/{len(plan.steps)} {step.name}", updatedAt=time.time())
                    publish()
                    cp = subprocess.run(list(step.command), cwd=str(root), stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if cp.returncode != 0:
                        detail = (cp.stderr or "").strip() or (cp.stdout or "").strip()
                        raise RuntimeError(f"step {step.name} failed (exit {cp.returncode}): {detail[-400:]}")
                plan.commit()
            finally:
                plan.discard()
        status.update({"state": "done", "finishedAt": time.time(), "elapsedSec": round(time.time() - started, 1),
                       "progress": "done", "freshAfter": check2(project).get("status") if project else None})
    except BaseException as exc:
        status.update({"state": "failed", "finishedAt": time.time(), "elapsedSec": round(time.time() - started, 1),
                       "error": f"{type(exc).__name__}: {exc}"[:500], "trace": traceback.format_exc()[-1500:]})
    publish()
    return status


def _same_path(a: str, b: str) -> bool:
    try:
        return bool(a) and bool(b) and str(Path(a).resolve()).casefold() == str(Path(b).resolve()).casefold()
    except OSError:
        return False


def build_engines(status_dir: Path, roots: list[str]) -> dict:
    """Index every given engine that has no index yet, one after another (status_dir/engine-<ns>.json).
    The UE tool builds an engine index together with at least one project bound to that engine:
    status_dir/build-projects.json maps each engine root to candidate .uproject files (the plugin's
    scan); the first whose EngineAssociation really resolves to that root is used. No such project:
    the engine is skipped (reason no_project) and gets built when one of its projects comes up."""
    _, base = _setup()
    try:
        plan = json.loads((status_dir / "build-projects.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        plan = {}
    plan = plan if isinstance(plan, dict) else {}
    results = []
    for raw in roots:
        info = _engine_info(Path(raw))
        if not info:
            results.append({"engineRoot": raw, "state": "skipped", "reason": "not an indexable engine"})
            continue
        if (base.parent.parent / info["namespace"] / "rag.sqlite").is_file():
            results.append({"engineRoot": raw, "state": "skipped", "reason": "already indexed"})
            continue
        status_path = status_dir / f"engine-{info['namespace']}.json"
        project = None
        for cand in plan.get(raw) or []:
            p = Path(str(cand))
            try:
                if p.is_file() and _same_path(_project_engine_root(p), info["root"]):
                    project = p
                    break
            except Exception:
                continue
        if project is None:
            st = {"state": "skipped", "kind": "engine", "reason": "no_project", "engineRoot": raw,
                  "engineVersion": info["version"], "namespace": info["namespace"], "finishedAt": time.time()}
            try:
                _write_status(status_path, st)
            except OSError:
                pass
            results.append(st)
            continue
        st = build_engine(Path(info["root"]), [status_path], project)
        results.append({k: v for k, v in st.items() if k != "trace"})
    return {"ok": all(r.get("state") != "failed" for r in results), "results": results}


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "check":
        print(json.dumps(check(_uproject(argv[1])), ensure_ascii=False))
        return 0
    if len(argv) >= 3 and argv[0] == "index":
        st = index(_uproject(argv[1]), Path(argv[2]))
        print(json.dumps({k: v for k, v in st.items() if k != "trace"}, ensure_ascii=False))
        return 0 if st.get("state") == "done" else 1
    if argv[:1] == ["engines"]:
        print(json.dumps(engines(argv[1:]), ensure_ascii=False))
        return 0
    if len(argv) >= 2 and argv[0] == "check2":
        print(json.dumps(check2(_uproject(argv[1])), ensure_ascii=False))
        return 0
    if len(argv) >= 3 and argv[0] == "index2":
        st = index2(_uproject(argv[1]), Path(argv[2]))
        print(json.dumps({k: v for k, v in st.items() if k != "trace"}, ensure_ascii=False))
        return 0 if st.get("state") == "done" else 1
    if len(argv) >= 4 and argv[0] == "build-engine":
        project = _uproject(argv[2]) if argv[2] else None
        st = build_engine(Path(argv[1]), [Path(a) for a in argv[3:]], project)
        print(json.dumps({k: v for k, v in st.items() if k != "trace"}, ensure_ascii=False))
        return 0 if st.get("state") == "done" else 1
    if len(argv) >= 3 and argv[0] == "build-engines":
        out = build_engines(Path(argv[1]), argv[2:])
        print(json.dumps(out, ensure_ascii=False))
        return 0 if out["ok"] else 1
    print(json.dumps({"ok": False, "error": "usage: check|check2 <uproject> | index|index2 <uproject> <status.json> | "
                                            "engines [extra_root...] | build-engine <engine_root> <uproject|''> <status.json>... | "
                                            "build-engines <status_dir> <engine_root>..."}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
