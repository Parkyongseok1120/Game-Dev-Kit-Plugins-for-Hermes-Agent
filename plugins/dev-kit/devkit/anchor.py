"""B. Task anchoring: which task is in progress, from which task description, and a short reminder of it.

    python -m devkit task start <ID> [--sheet <file>]   record the task in progress (its description must be found)
    python -m devkit task show | done | clear
    python -m devkit task remind [--session S]          the reminder a hook adds to each turn

The record is <state folder>/task.json, outside the repository.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re

from . import config
from .gitio import current_branch, find_repo, head, state_dir
from .msg import t
from .tasktext import find_task_text, id_regex
from .util import Fail, read_file, say, short

ID_TOKEN = re.compile(r"(?<![\w#/.\\-])((?:[A-Za-z][A-Za-z0-9]{0,11}-?\d+)|#\d+)(?![\w/\\-])")
MAX_LINES, MAX_CHARS = 6, 400


def _path(repo, make: bool = False):
    return state_dir(repo, make=make) / "task.json"


def load_task(repo) -> dict | None:
    try:
        data = json.loads(_path(repo).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("id") else None
    except (OSError, ValueError):
        return None


def save_task(repo, data: dict) -> None:
    _path(repo, make=True).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _rel(repo, path) -> str:
    try:
        return os.path.relpath(str(path), str(repo)).replace("\\", "/")
    except ValueError:
        return str(path)


def is_task_heading(sheet: dict, task_id: str) -> bool:
    """The line that names the task has the ID followed by a separator (`T16.`, `PROJ-7:`, `#45 -`) or nothing:
    a heading such as `# UE5 setup` is not a task."""
    try:
        line = read_file(sheet["path"])[sheet["line"] - 1]
    except (OSError, IndexError):
        return False
    pat = id_regex(task_id).pattern
    return bool(re.search(r"%s[*_`]*\s*(?:[.:)\]\-–—]|$)" % pat, line, re.I))


def start(repo, task_id: str, sheet_file: str | None = None, session: str = "", how: str = "manual") -> dict:
    found = find_task_text(repo, task_id, sheet_file)
    if not found:
        raise Fail(t("task.nosheet", task_id))
    prev = load_task(repo)
    data = {"id": task_id, "title": found["title"], "sheet": "%s:%d" % (_rel(repo, found["path"]), found["line"]),
            "sheet_file": _rel(repo, found["path"]), "criteria": [c["text"] for c in found["criteria"]],
            "listed_tests": found["listed_tests"], "files": found["files"], "identifiers": found["identifiers"],
            "start_commit": head(repo), "branch": current_branch(repo), "status": "active", "how": how,
            "started": dt.datetime.now().isoformat(timespec="seconds"), "sessions": [session] if session else [],
            "plan": None}
    if prev and prev.get("status") == "active" and prev.get("id") != task_id:
        data["replaced"] = prev["id"]
    save_task(repo, data)
    return data


def finish(repo, how: str = "manual") -> dict | None:
    data = load_task(repo)
    if not data or data.get("status") != "active":
        return None
    data.update(status="done", ended=dt.datetime.now().isoformat(timespec="seconds"), ended_how=how)
    save_task(repo, data)
    return data


def clear(repo) -> bool:
    try:
        _path(repo).unlink()
        return True
    except OSError:
        return False


def ids_in(text: str) -> list[str]:
    out = []
    for m in ID_TOKEN.finditer(text or ""):
        tok = m.group(1)
        if re.fullmatch(r"[A-Za-z]+\d+", tok) and len(re.match(r"[A-Za-z]+", tok).group(0)) > 4 and "-" not in tok:
            continue                       # long words with a number (Python3, Windows11) are not task IDs
        if tok not in out:
            out.append(tok)
    return out[:6]


def from_message(repo, text: str, cfg: dict, session: str = "") -> dict | None:
    """Starts the task a user message names, when its description is found in the repository and exactly one ID
    in the message has one. Messages that ask for judging a task (bug-verdict) do not start it."""
    if not text or any(w.lower() in text.lower() for w in cfg.get("judge_words") or []):
        return None
    found = []
    for tid in ids_in(text):
        sheet = find_task_text(repo, tid, None)
        if sheet and (sheet["criteria"] or sheet["listed_tests"]) and is_task_heading(sheet, tid):
            found.append(tid)
    if len(found) != 1:
        return None
    cur = load_task(repo)
    if cur and cur.get("status") == "active" and id_regex(cur["id"]).fullmatch(found[0]):
        return None
    return start(repo, found[0], None, session, how="auto")


def reminder(repo, cfg: dict, session: str = "", first_turn: bool = False) -> str | None:
    """At most six lines and 400 characters, or None when no task is in progress."""
    data = load_task(repo)
    if not data or data.get("status") != "active":
        return None
    new_session = bool(session) and session not in (data.get("sessions") or [])
    lines = [t("task.r.head", data["id"], data.get("title") or "", data.get("sheet") or "")]
    crit = len(data.get("criteria") or [])
    lines.append(t("task.r.criteria", crit, data.get("listed_tests") or 0))
    for name in ("plan", "verify"):
        try:
            mod = __import__(__package__ + "." + name, fromlist=["remind_line"])
            line = mod.remind_line(repo, data)
        except (ImportError, AttributeError):
            line = None
        except Exception:                  # a reminder must never break a turn
            line = None
        if line:
            lines.append(line)
    lines.append(t("task.r.gate"))
    if new_session or (first_turn and data.get("sessions")):
        lines.append(t("task.r.resumed"))
    if new_session:
        data["sessions"] = (data.get("sessions") or [])[-20:] + [session]
        save_task(repo, data)
    text = "\n".join(lines[:MAX_LINES])
    while len(text) > MAX_CHARS and len(lines[0]) > 40:
        lines[0] = short(lines[0], len(lines[0]) - (len(text) - MAX_CHARS) - 1)
        text = "\n".join(lines[:MAX_LINES])
    return text[:MAX_CHARS]


def remind_at(folder: str, session: str = "", first_turn: bool = False) -> str | None:
    """The reminder for whatever repository `folder` is in; None outside a repository or without a task."""
    try:
        repo = find_repo(folder)
        return reminder(repo, config.load(repo), session, first_turn)
    except Fail:
        return None


def commit_passed(repo, result: dict) -> dict | None:
    """After a commit of the task in progress went through: a commit that is not marked unfinished and that the gate
    found nothing to block or approve in ends the task. -> the finished record, or None."""
    data = load_task(repo)
    if not data or data.get("status") != "active" or result.get("wip") or not result.get("task"):
        return None
    if not id_regex(data["id"]).fullmatch(result["task"]):
        return None
    if any(f["cls"] in ("block", "approve") for f in result.get("findings") or []):
        return None
    return finish(repo, how="commit")


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("task", help="the task in progress (start, show, done, clear, remind)")
    p.add_argument("action", choices=("start", "show", "done", "clear", "remind", "detect"))
    p.add_argument("task_id", nargs="?", help="start: the task ID; detect: a message text")
    p.add_argument("--sheet", help="document with the task description (default: searched in the repository)")
    p.add_argument("--session", default="", help="remind: the conversation ID")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = find_repo(args.repo)
    cfg = config.load(repo)
    if args.action == "start":
        if not args.task_id:
            raise Fail(t("task.need_id"))
        data = start(repo, args.task_id, args.sheet, args.session)
        say(t("task.started", data["id"], data["title"], data["sheet"], len(data["criteria"]), data["listed_tests"]))
        if data.get("replaced"):
            say(t("task.replaced", data["replaced"]))
        return 0
    if args.action == "detect":
        data = from_message(repo, args.task_id or "", cfg, args.session)
        say(t("task.started", data["id"], data["title"], data["sheet"], len(data["criteria"]), data["listed_tests"])
              if data else t("task.nodetect"))
        return 0
    if args.action == "done":
        data = finish(repo)
        say(t("task.done", data["id"]) if data else t("task.none"))
        return 0
    if args.action == "clear":
        say(t("task.cleared") if clear(repo) else t("task.none"))
        return 0
    if args.action == "remind":
        text = reminder(repo, cfg, args.session)
        say(text or t("task.none"))
        return 0
    data = load_task(repo)
    if not data:
        say(t("task.none"))
        return 0
    say(t("task.show", data["id"], data.get("title", ""), data.get("status"), data.get("sheet", ""),
            (data.get("start_commit") or "")[:10], data.get("branch", ""), data.get("started", "")))
    for i, c in enumerate(data.get("criteria") or [], 1):
        say("  C%d. %s" % (i, short(c, 110)))
    return 0
