"""Tool handler (`unreal_project_index`), MCP call argument correction, and error hint injection."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

WAIT_DEFAULT, WAIT_MAX = 110, 120
SYMBOL_TOP_K_CAP = 3
SYMBOL_SAFE_DETAIL = "medium"

SCHEMA = {
    "name": "unreal_project_index",
    "description": (
        "Unreal project RAG index helper (admin only). action='wait' blocks until the background indexing "
        "of the project finishes (returns done/failed/running); 'status' reports index freshness, the job and "
        "the installed engines; 'start' indexes one project's source if it is stale, or builds the first index "
        "of the project's engine (minutes) when that engine is installed but has none. Never edits project files, "
        "never launches Unreal Editor, only reads engine installs. On a PC without the Unreal MCP and without an "
        "installed engine it only reports that indexing is unavailable and where the project's files are."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["wait", "status", "start"],
                       "description": "wait (default) | status | start"},
            "project": {"type": "string",
                        "description": "Path to the .uproject or project folder, or the project name. "
                                       "Omit for the project being indexed / the active project."},
            "timeout_sec": {"type": "integer", "description": f"wait only; default {WAIT_DEFAULT}, max {WAIT_MAX}"},
        },
    },
}

_HINT_KEYS = (
    ("transport budget", "err.transport_budget"),
    ("PROJECT_SELECTOR_NOT_FOUND", "err.selector_not_found"),
    ("project_match_unavailable", "err.match_unavailable"),
    ("RAG_ENGINE_INDEX_MISMATCH", "err.engine_mismatch"),
    ("RAG_REFRESH_BUSY", "err.refresh_busy"),
)

h = None


def bind(mod) -> None:
    global h
    h = mod


def _resolve_project(raw: str, session_id: str, *, workspace_uproject: Path | None = None,
                     non_unreal_workspace: bool = False) -> Path | None:
    raw = (raw or "").strip()
    if raw:
        hits = h._projects_from_paths(raw) or h._projects_by_name(raw, has_ue_context=True, prefer=workspace_uproject)
        return hits[0] if hits else None
    st = h._session(session_id)
    active = h._active_project()
    for p in h._catalog() + ([workspace_uproject] if workspace_uproject else []) + ([active] if active else []):
        rec = st.get(h._key(p)) or st.get("lite:" + h._key(p))
        if rec and (rec.get("job") or rec.get("noted")):
            return p
    if workspace_uproject and workspace_uproject.is_file():
        return workspace_uproject
    last_raw = (st.get("_last") or {}).get("project")
    if last_raw and Path(last_raw).is_file():
        return Path(last_raw)
    if non_unreal_workspace:
        return None
    return active


def _lite_tool_result(project: Path | None) -> str:
    out = {"ok": True, "mode": "lite", "state": "unavailable", "message": h._t("tool.lite_msg")}
    if project is not None:
        out["project"] = h.project_facts(project)
    return json.dumps(out, ensure_ascii=False)


def _handle_tool(params, session_id: str = "", **kwargs):
    t = h._t
    params = params if isinstance(params, dict) else {}
    with h._lock:
        role = h._roles.get(str(session_id or ""))
    if role != "admin":
        return json.dumps({"ok": False, "error": t("tool.admin_only")}, ensure_ascii=False)
    action = str(params.get("action") or "wait").strip().lower()
    task_id = str(kwargs.get("task_id") or "")
    ws_dir, ws_uproject = h._workspace_context("", task_id)
    project = _resolve_project(
        str(params.get("project") or ""),
        str(session_id or ""),
        workspace_uproject=ws_uproject,
        non_unreal_workspace=(ws_dir is not None and ws_uproject is None),
    )
    if h.mode() != "full":
        return _lite_tool_result(project)
    if project is None:
        return json.dumps({"ok": False, "error": t("tool.no_project")}, ensure_ascii=False)
    st = h._session(str(session_id or ""))
    rec = st.setdefault(h._key(project), {"checked": time.monotonic()})
    rec["project"] = str(project)

    if action == "start":
        job = h.read_job(project)
        if not (job and job.get("state") == "running"):
            info = h.run_check(project)
            if info.get("status") == "fresh":
                rec.update(status="fresh", job=False)
                return json.dumps({"ok": True, "project": str(project), "state": "fresh",
                                   "message": t("tool.fresh")}, ensure_ascii=False)
            if info.get("status") == "engine_missing":
                job = h.start_engine_job(project, info)
                rec.update(job=not job.get("busy"), reported=False, status="engine_busy" if job.get("busy") else "running")
                return json.dumps({"ok": job.get("state") != "failed", "project": str(project),
                                   "state": "engine_busy" if job.get("busy") else job.get("state"),
                                   "engineVersion": job.get("engineVersion"), "error": job.get("error") or None,
                                   "next": t("tool.engine_next")}, ensure_ascii=False)
            if info.get("status") not in {"stale", "unknown", "missing"}:
                return json.dumps({"ok": False, "project": str(project), "state": info.get("status"),
                                   "reason": info.get("reason"), "detail": info.get("detail")}, ensure_ascii=False)
            job = h.start_job(project)
        rec.update(job=True, reported=False, status="running")
        action = "wait"

    if action == "wait":
        try:
            timeout = min(max(int(params.get("timeout_sec") or WAIT_DEFAULT), 5), WAIT_MAX)
        except (TypeError, ValueError):
            timeout = WAIT_DEFAULT
        job = h.wait_job(project, timeout)
        if not job:
            info = h.run_check(project)
            return json.dumps({"ok": True, "project": str(project), "state": "no_job",
                               "indexStatus": info.get("status"), "reason": info.get("reason")}, ensure_ascii=False)
        if job.get("state") in {"done", "failed"}:
            rec.update(reported=True, job=False, status=job.get("state"))
        next_msg = (t("tool.wait_done") if job.get("state") == "done" else
                    t("tool.wait_running") if job.get("state") == "running" else
                    t("tool.wait_failed"))
        return json.dumps({"ok": job.get("state") != "failed", "project": str(project), "state": job.get("state"),
                           "elapsedSec": job.get("elapsedSec") or int(time.time() - float(job.get("startedAt") or time.time())),
                           "progress": job.get("progress"), "error": job.get("error") or None,
                           "freshAfter": job.get("freshAfter"), "next": next_msg}, ensure_ascii=False)

    info = h.run_check(project)
    job = h.read_job(project)
    return json.dumps({"ok": True, "project": str(project), "indexStatus": info.get("status"),
                       "reason": info.get("reason"), "engineVersion": info.get("projectEngineVersion"),
                       "job": {k: job.get(k) for k in ("kind", "state", "progress", "elapsedSec", "error")} if job else None,
                       "installedEngines": [e.get("version") for e in h.detect_engines()]}, ensure_ascii=False)


def _exact_project(selector: str, prefer: Path | None = None) -> str | None:
    value = selector.strip()
    if not value or value.casefold().endswith(".uproject"):
        return None
    if h._WIN_PATH.match(value):
        hits = h._projects_from_paths(value)
        return str(hits[0]) if len(hits) == 1 else None
    want = value.casefold()
    if prefer is not None and prefer.stem.casefold() == want and prefer.is_file():
        return str(prefer)
    hits = [p for p in h._catalog() if want in {p.stem.casefold(), p.parent.name.casefold()}]
    return str(hits[0]) if len(hits) == 1 else None


def correct_args(tool_name: str, args: dict, session_id: str = "",
                 workspace_uproject: Path | None = None) -> dict:
    if tool_name not in {h.SYMBOL_TOOL, h.SEARCH_TOOL} or not isinstance(args, dict):
        return {}
    change: dict = {}
    project = args.get("project")
    if isinstance(project, str):
        exact = _exact_project(project, workspace_uproject)
        if exact:
            change["project"] = exact
    elif isinstance(project, list):
        mapped = [(_exact_project(v, workspace_uproject) or v) if isinstance(v, str) else v for v in project]
        if mapped != project:
            change["project"] = mapped
    elif not project:
        preferred = None
        if workspace_uproject and workspace_uproject.is_file():
            preferred = str(workspace_uproject)
        elif session_id:
            with h._lock:
                st = h._sessions.get(session_id) or {}
                ws_saved = st.get("_workspace")
                last = (st.get("_last") or {}).get("project")
            if last and Path(last).is_file():
                preferred = last
            elif ws_saved and Path(ws_saved).is_file():
                preferred = ws_saved
        if preferred:
            active = h._active_project()
            if not (active and str(active).casefold() == preferred.casefold()):
                change["project"] = preferred
    if tool_name == h.SYMBOL_TOOL:
        detail = str(args.get("detailLevel") or "compact").strip().lower()
        if detail not in {"medium", "large", "full"}:
            change["detailLevel"] = SYMBOL_SAFE_DETAIL
            detail = SYMBOL_SAFE_DETAIL
        if detail == "medium":
            top_k = args.get("top_k")
            if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k > SYMBOL_TOP_K_CAP:
                change["top_k"] = SYMBOL_TOP_K_CAP
        if args.get("owner") and not args.get("sourceMode"):
            change["sourceMode"] = "engine_local"
        local = (change.get("sourceMode") or args.get("sourceMode")) == "engine_local"
        if local and not args.get("project") and not change.get("project"):
            if workspace_uproject and workspace_uproject.is_file():
                change["project"] = str(workspace_uproject)
            elif session_id:
                with h._lock:
                    last = ((h._sessions.get(session_id) or {}).get("_last") or {}).get("project")
                if last:
                    change["project"] = last
    return change


def on_pre_tool_call(tool_name: str = "", args=None, session_id: str = "", **kwargs):
    tname = str(tool_name or "")
    if tname not in {h.SYMBOL_TOOL, h.SEARCH_TOOL} or not isinstance(args, dict):
        return None
    try:
        task_id = str(kwargs.get("task_id") or "")
        _, ws_uproject = h._workspace_context("", task_id)
        change = correct_args(
            tname,
            args,
            str(session_id or ""),
            workspace_uproject=ws_uproject,
        )
    except Exception as exc:
        logger.warning("[unreal-autoindex] arg correction failed: %s", exc)
        return None
    if not change:
        return None
    logger.info("[unreal-autoindex] %s args corrected: %s", tname, change)
    return {"action": "modify", "args": change}


def on_transform_tool_result(tool_name: str = "", result=None, **kwargs):
    if not str(tool_name or "").startswith(h.RAG_PREFIX) or not isinstance(result, str):
        return None
    hints = [h._t(key) for needle, key in _HINT_KEYS if needle in result]
    return result + "\n\n" + "\n".join(hints[:2]) if hints else None
