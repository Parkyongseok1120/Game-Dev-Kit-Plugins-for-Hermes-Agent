"""Per-session state, localized model notes, tool guides, symbol-lookup shortcut, and pre_llm_call hook."""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

logger = logging.getLogger(__name__)

WAIT_CALL = '{"name": "unreal_project_index", "arguments": {"action": "wait"}}'
_ENGINE_NAME = re.compile(r"(?<![\w:])([UAFTIES][A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*::[A-Za-z_][A-Za-z0-9_]*)")
_LOOKUP_INTENT = re.compile(
    r"어디|선언|정의|헤더|줄\s*번호|몇\s*줄|인자|매개\s*변수|파라미터|반환|시그니처|확인|찾아|있어|있나|"
    r"\b(?:where|declar\w*|defin\w*|header|signature|param\w*|line)\b",
    re.IGNORECASE,
)

_WHY_KEY = {
    "project_rows_missing": "why.missing",
    "project_source_changed": "why.changed",
    "collection_provenance_unknown": "why.unknown",
    "index_missing": "why.missing",
}

h = None


def bind(mod) -> None:
    global h
    h = mod


def _remember_role(session_id: str, role: str) -> None:
    if not session_id:
        return
    with h._lock:
        h._roles[session_id] = role
        h._roles.move_to_end(session_id)
        while len(h._roles) > 4000:
            h._roles.popitem(last=False)


def _session(session_id: str) -> dict:
    with h._lock:
        s = h._sessions.setdefault(session_id or "-", {})
        h._sessions.move_to_end(session_id or "-")
        while len(h._sessions) > 2000:
            h._sessions.popitem(last=False)
        return s


def _search_hint(project: Path) -> str:
    active = h._active_project()
    if active and str(active).casefold() == str(project).casefold():
        return h._t("hint.active")
    return h._t("hint.non_active", project=project)


def _note_fresh(project: Path) -> str:
    return h._t("note.fresh", stem=project.stem, hint=_search_hint(project))


def _note_started(project: Path, why: str) -> str:
    return h._t(
        "note.started",
        stem=project.stem,
        project=project,
        why=why,
        eta=h._eta_text(project),
        wait_call=WAIT_CALL,
        no_tool=h._t("note.no_tool"),
        hint=_search_hint(project),
    )


def _note_running(job: dict) -> str:
    el = int(time.time() - float(job.get("startedAt") or time.time()))
    return h._t(
        "note.running",
        name=job.get("projectName"),
        el=el,
        prog=job.get("progress") or "",
        wait_call=WAIT_CALL,
        no_tool=h._t("note.no_tool"),
    )


def _note_engine_started(project: Path, version: str, eta: str) -> str:
    return h._t(
        "note.engine_started",
        stem=project.stem,
        ver=version,
        eta=eta,
        facts=h._facts_text(project),
    )


def _note_engine_running(job: dict, project: Path) -> str:
    el = int(time.time() - float(job.get("startedAt") or time.time()))
    other = str(job.get("project") or "").casefold() != str(project).casefold()
    who = h._t("note.engine_who", name=job.get("projectName") or h._t("note.engine_other")) if other and job.get("projectName") else ""
    return h._t(
        "note.engine_running",
        ver=job.get("engineVersion") or "?",
        who=who,
        el=el,
        prog=job.get("progress") or "",
        stem=project.stem,
        parent=project.parent,
    )


def _note_job_running(job: dict, project: Path) -> str:
    return _note_engine_running(job, project) if job.get("kind") == "engine" else _note_running(job)


def _note_finished(job: dict) -> str:
    if job.get("kind") == "engine":
        ver = job.get("engineVersion") or "?"
        if job.get("state") == "done":
            return h._t("note.engine_done", ver=ver, el=job.get("elapsedSec"),
                        name=job.get("projectName") or h._t("note.engine_this"))
        return h._t("note.engine_failed", ver=ver, err=job.get("error") or job.get("errorCode"))
    if job.get("state") == "done":
        return h._t("note.proj_done", name=job.get("projectName"), el=job.get("elapsedSec"))
    return h._t("note.proj_failed", name=job.get("projectName"), err=job.get("error") or job.get("errorCode"))


def _note_unsupported(project: Path, info: dict) -> str:
    ver = info.get("projectEngineVersion") or info.get("engineAssociation") or "?"
    near = h._closest_installed_engine(str(ver)) if info.get("reason") == "engine_not_installed" else None
    if info.get("reason") == "engine_not_installed":
        why = h._t("note.unsup_missing", ver=ver)
    else:
        why = h._t("note.unsup_other", reason=info.get("reason") or "?")
    fallback = ""
    if near:
        near_ver, _ = near
        fallback = h._t("note.unsup_fallback", near=near_ver, ver=ver, no_tool=h._t("note.no_tool"))
    return h._t("note.unsupported", stem=project.stem, ver=ver, why=why, fallback=fallback, facts=h._facts_text(project))


def _handle_project(session_id: str, project: Path) -> str | None:
    st = _session(session_id)
    st["_last"] = {"project": str(project)}
    key = h._key(project)
    rec = st.get(key)
    now = time.monotonic()

    if rec and rec.get("job"):
        job = h.read_job(project)
        if job and job.get("state") == "running":
            return _note_job_running(job, project)
        if job and not rec.get("reported"):
            rec["reported"] = True
            h._record_history(job)
            rec.update(job=False, checked=now, status=job.get("state"))
            return _note_finished(job)
        rec["job"] = False

    if rec and rec.get("status") == "engine_busy":
        busy = h._engine_job_running()
        if busy:
            return _note_engine_running(busy, project)
        rec = None
    if rec and now - rec.get("checked", 0) < h.RECHECK_SECONDS:
        status = rec.get("status")
        if status in {"fresh", "done"}:
            active = h._active_project()
            if not (active and str(active).casefold() == str(project).casefold()):
                return f"[unreal-autoindex] {_search_hint(project)}."
        return None

    running = h.read_job(project)
    if running and running.get("state") == "running":
        st[key] = {"checked": now, "status": "running", "job": True, "reported": False, "project": str(project)}
        return _note_job_running(running, project)

    info = h.run_check(project)
    status = info.get("status")
    logger.info("[unreal-autoindex] session=%s project=%s status=%s reason=%s", session_id, project.stem,
                status, info.get("reason"))
    if status == "fresh":
        st[key] = {"checked": now, "status": "fresh"}
        return _note_fresh(project)
    if status == "unsupported":
        st[key] = {"checked": now, "status": "unsupported"}
        return _note_unsupported(project, info)
    if status == "engine_missing":
        job = h.start_engine_job(project, info)
        if job.get("busy"):
            st[key] = {"checked": now, "status": "engine_busy"}
            return _note_engine_running(job, project)
        if job.get("state") != "running":
            st[key] = {"checked": now, "status": "failed"}
            return _note_finished({**job, "projectName": project.stem})
        st[key] = {"checked": now, "status": "running", "job": True, "reported": False, "project": str(project)}
        return _note_engine_started(project, str(info.get("engineVersion") or "?"),
                                    h._engine_eta(str(info.get("namespace") or "")))
    if status in {"stale", "unknown", "missing"}:
        job = h.start_job(project)
        if job.get("state") != "running":
            st[key] = {"checked": now, "status": "failed"}
            return _note_finished({**job, "projectName": project.stem})
        st[key] = {"checked": now, "status": "running", "job": True, "reported": False, "project": str(project)}
        why_key = _WHY_KEY.get(str(info.get("reason")), "why.default")
        return _note_started(project, h._t(why_key))
    st[key] = {"checked": now, "status": "error"}
    logger.warning("[unreal-autoindex] check failed for %s: %s", project, info.get("reason"))
    return None


def _handle_project_lite(session_id: str, project: Path) -> str:
    st = _session(session_id)
    key = "lite:" + h._key(project)
    rec = st.get(key)
    now = time.monotonic()
    if rec and now - rec.get("noted", 0) < h.RECHECK_SECONDS:
        return h._note_lite_again(project)
    st[key] = {"noted": now}
    return h._note_lite(project)


def _tool_guide() -> str:
    agent = h._t("guide.agent") if h._agent_available() else h._t("guide.no_agent")
    return h._t("guide.full", agent=agent, no_tool=h._t("note.no_tool"))


def _symbol_note(prompt: str) -> str | None:
    names = list(dict.fromkeys(_ENGINE_NAME.findall(prompt)))[:4]
    if not names or not _LOOKUP_INTENT.search(prompt) or h._OTHER_LANG_PROMPT.search(prompt):
        return None
    active = h._active_project()
    version = h._assoc_version(active) if active else None
    asked = set(re.findall(r"(?<![\d.])([45]\.\d{1,2})(?![\d])", prompt))
    if not version or (asked and version not in asked):
        return None
    calls = [{"name": h.SYMBOL_TOOL, "arguments": {"query": n, "sourceMode": "engine_local", "top_k": 3}} for n in names]
    return h._t("guide.symbol", calls=json.dumps({"calls": calls}, ensure_ascii=False), ver=version)


def _pending_job_notes(session_id: str) -> list[str]:
    notes = []
    st = _session(session_id)
    active = h._active_project()
    for key, rec in list(st.items()):
        if rec.get("job") and not rec.get("reported"):
            job = h.read_job(Path(rec["project"])) if rec.get("project") else None
            if job is None:
                for p in h._catalog() + ([active] if active else []):
                    if h._key(p) == key:
                        job = h.read_job(p)
                        break
            if job and job.get("state") in {"done", "failed"}:
                rec.update(reported=True, job=False, status=job.get("state"))
                h._record_history(job)
                notes.append(_note_finished(job))
    return notes


def on_pre_llm_call(session_id: str = "", user_message=None, platform: str = "", sender_id: str = "",
                    parent_session_id: str = "", **kwargs):
    raw_text = h._text_of(user_message)
    if h._is_automated_turn(platform, raw_text):
        return None
    admin = h._is_admin(platform, sender_id, parent_session_id)
    _remember_role(str(session_id or ""), "admin" if admin else "guest")
    prompt = h._user_prompt_only(raw_text)
    if not admin:
        return {"context": h._t("guide.guest")} if prompt and (
            h._UE_CODE_SIGNAL.search(prompt) or (h._UE_WEAK_SIGNAL.search(prompt) and h._PROJECT_CODE_INTENT.search(prompt))
        ) else None
    if parent_session_id:
        # Subagents stay read-only (never spawn background indexing jobs), but still receive
        # project binding and RAG tool guidance when working on an Unreal workspace/prompt.
        if not prompt:
            return None
        try:
            task_id = str(kwargs.get("task_id") or "")
            ws_dir, ws_uproject = h._workspace_context(platform, task_id)
            projects, signal = h.detect_projects(
                raw_text, workspace_dir=ws_dir, workspace_uproject=ws_uproject,
            )
            if not projects and not signal:
                return None
            full = h.mode() == "full"
            notes = []
            for p in projects:
                notes.append(f"[unreal-autoindex] {_search_hint(p)}." if full else h._note_lite(p))
            if signal:
                notes.append(_tool_guide() if full else h._t("guide.lite"))
            symbol_note = _symbol_note(prompt) if full else None
            if symbol_note:
                notes.append(symbol_note)
            return {"context": "\n".join(notes)} if notes else None
        except Exception as exc:
            logger.warning("[unreal-autoindex] subagent hook failed: %s", exc)
            return None
    try:
        sid = str(session_id or "")
        task_id = str(kwargs.get("task_id") or "")
        ws_dir, ws_uproject = h._workspace_context(platform, task_id)
        if sid and ws_uproject is not None:
            _session(sid)["_workspace"] = str(ws_uproject)
        elif sid and ws_dir is not None:
            _session(sid)["_workspace"] = ""
        last_raw = ((_session(sid).get("_last") or {}).get("project")) if sid else None
        session_proj = Path(last_raw) if last_raw else None
        projects, signal = (
            h.detect_projects(
                raw_text,
                session_project=session_proj,
                workspace_dir=ws_dir,
                workspace_uproject=ws_uproject,
            )
            if prompt
            else ([], False)
        )
        if projects or signal:
            h._maybe_auto_setup()
        full = h.mode() == "full"
        if full:
            notes = [n for n in (_handle_project(sid, p) for p in projects) if n]
        else:
            notes = [_handle_project_lite(sid, p) for p in projects]
        if signal:
            if not full and not projects:
                notes.append(h._note_no_project())
            notes.append(_tool_guide() if full else h._t("guide.lite"))
            if str(platform or "").strip().lower() == "discord":
                notes.append(h._t("guide.discord"))
        if full and signal and not projects:
            notes += _pending_job_notes(sid)
        symbol_note = _symbol_note(prompt) if full else None
        if symbol_note:
            notes.append(symbol_note)
        return {"context": "\n".join(notes)} if notes else None
    except Exception as exc:
        logger.warning("[unreal-autoindex] hook failed: %s", exc)
        return None
