"""python -m devkit status: the task in progress, the last verification, the plan in use, and what the gate would say if
every change in the working tree were committed now. The dev_status tool returns the same data to the model."""
from __future__ import annotations

import json

from . import anchor, config, gate
from .gitio import current_branch, find_repo, head
from .msg import t
from .util import say, short


def preview_info(repo) -> dict:
    """`git add -A && git commit` with a message that names nothing: the gate's view of all current changes."""
    return {"cwd": str(repo), "all": True, "amend": False, "message": "", "message_known": True, "paths": [],
            "adds": [{"cwd": str(repo), "all": True, "update": False, "specs": [], "dry": False}]}


def collect(folder: str, cfg: dict | None = None, with_gate: bool = True) -> dict:
    repo = find_repo(folder)
    cfg = cfg or config.load(repo)
    out = {"repo": str(repo), "branch": current_branch(repo), "head": (head(repo) or "")[:10], "gate_mode": cfg.get("gate")}
    task = anchor.load_task(repo)
    if task:
        out["task"] = {"id": task.get("id"), "title": task.get("title"), "status": task.get("status"),
                       "sheet": task.get("sheet"), "criteria": task.get("criteria") or [],
                       "listed_tests": task.get("listed_tests") or 0, "start_commit": (task.get("start_commit") or "")[:10],
                       "branch": task.get("branch"), "started": task.get("started")}
    for name in ("verify", "plan"):
        try:
            mod = __import__(__package__ + "." + name, fromlist=["status_info"])
            info = mod.status_info(repo, task)
        except (ImportError, AttributeError):
            info = None
        if info:
            out[name] = info
    if with_gate:
        res = gate.evaluate(repo, cfg, info=preview_info(repo), source="status")
        out["gate"] = {"files": res["files"], "elapsed_ms": int(res["elapsed"] * 1000), "task": res.get("task"),
                       "findings": [{"item": f["item"], "cls": f["cls"], "file": f["file"], "line": f["line"],
                                     "detail": f["detail"], "fix": f["fix"]} for f in res["findings"]]}
    return out


def render(data: dict) -> str:
    L = [t("status.head", data["repo"], data["branch"], data["head"], data.get("gate_mode"))]
    task = data.get("task")
    if task and task.get("status") == "active":
        L.append(t("status.task", task["id"], short(task.get("title") or "", 80), task.get("sheet") or "",
                   len(task.get("criteria") or []), task.get("listed_tests") or 0))
        for i, c in enumerate(task.get("criteria") or [], 1):
            L.append("    C%d. %s" % (i, short(c, 100)))
    elif task:
        L.append(t("status.task.ended", task["id"], task.get("status")))
    else:
        L.append(t("status.notask"))
    for name in ("verify", "plan"):
        info = data.get(name)
        if info and info.get("line"):
            L.append(info["line"])
    g = data.get("gate")
    if g is not None:
        if not g["files"]:
            L.append(t("status.nochanges"))
        elif not g["findings"]:
            L.append(t("status.gate.clean", g["files"]))
        else:
            L.append(t("status.gate", g["files"]))
            for f in g["findings"]:
                where = ("%s:%d" % (f["file"], f["line"]) if f["line"] else f["file"]) if f["file"] else ""
                L.append("    - %s [%s] %s%s" % (t("cls." + f["cls"]), t("item." + f["item"]), f["detail"],
                                                (" (%s)" % where) if where else ""))
    return "\n".join(L)


def add_parser(sub) -> None:
    p = sub.add_parser("status", help="task in progress, last verification, and what the gate would say now")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-gate", action="store_true", help="skip the gate preview")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    data = collect(args.repo, with_gate=not args.no_gate)
    say(json.dumps(data, ensure_ascii=False, indent=1) if args.json else render(data))
    return 0
