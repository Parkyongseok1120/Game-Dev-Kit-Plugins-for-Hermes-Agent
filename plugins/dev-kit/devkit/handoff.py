"""Session handoff notes (/dev handoff).

Saves a compact factual summary of current work (branch, diff stat, active task, last verification,
and user note) under ~/.dev-kit/<repo>/handoff.md so a new conversation picks up without losing context.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import anchor, config, verify
from .gitio import current_branch, find_repo, git, head, state_dir
from .msg import t
from .util import say, when

MAX_AGE_SECONDS = 7 * 24 * 3600


def _paths(repo: Path, make: bool = False) -> tuple[Path, Path]:
    d = state_dir(repo, make=make)
    return d / "handoff.md", d / "handoff.meta.json"


def save_handoff(repo: Path, note: str = "") -> tuple[Path, str]:
    md_path, meta_path = _paths(repo, make=True)
    br = current_branch(repo) or "(detached)"
    top = (head(repo) or "?")[:10]
    diff_stat = git(repo, "diff", "--stat", check=False).strip()
    staged_stat = git(repo, "diff", "--cached", "--stat", check=False).strip()
    task = anchor.load_task(repo)
    if task and task.get("state") != "active":
        task = None
    recs = verify.records(repo)
    last = recs[-1] if recs else None

    lines = [
        f"# Handoff ({repo.name}, {time.strftime('%Y-%m-%d %H:%M')})",
        f"- Branch: `{br}` @ `{top}`",
    ]
    if task:
        lines.append(f"- Task: `{task.get('id')}` ({task.get('title') or task.get('sheet') or ''})")
    if last:
        status = "PASS" if last.get("ok") else "FAIL"
        line = f"- Last {last.get('kind')}: {status} (`{last.get('command')}`)"
        fe = last.get("first_error")
        if fe and not last.get("ok"):
            line += f" — line {fe.get('line')}: {fe.get('text')}"
        lines.append(line)
    if staged_stat:
        lines.append("## Staged changes\n" + "\n".join(staged_stat.splitlines()[:15]))
    if diff_stat:
        lines.append("## Unstaged changes\n" + "\n".join(diff_stat.splitlines()[:15]))
    if note.strip():
        lines.append("## Note\n" + note.strip())

    body = "\n".join(lines).strip() + "\n"
    md_path.write_text(body, encoding="utf-8")
    meta_path.write_text(json.dumps({"created": time.time(), "consumed": False}, indent=1), encoding="utf-8")
    return md_path, body


def show_handoff(repo: Path) -> str | None:
    md_path, _ = _paths(repo, make=False)
    if not md_path.is_file():
        return None
    try:
        return md_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def clear_handoff(repo: Path) -> bool:
    md_path, meta_path = _paths(repo, make=False)
    existed = md_path.is_file() or meta_path.is_file()
    md_path.unlink(missing_ok=True)
    meta_path.unlink(missing_ok=True)
    return existed


def take_for_new_session(repo: Path) -> str | None:
    """Return a concise handoff reminder once on a new session's first turn, then mark consumed."""
    md_path, meta_path = _paths(repo, make=False)
    if not md_path.is_file():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    except (OSError, ValueError):
        meta = {}
    if meta.get("consumed"):
        return None
    created = float(meta.get("created") or md_path.stat().st_mtime)
    if time.time() - created > MAX_AGE_SECONDS:
        return None
    try:
        body = md_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not body:
        return None
    try:
        meta["consumed"] = True
        meta["consumed_at"] = time.time()
        meta_path.write_text(json.dumps(meta, indent=1), encoding="utf-8")
    except OSError:
        pass
    excerpt = body[:1200] + ("\n..." if len(body) > 1200 else "")
    return t("handoff.inject", when(created), excerpt)


def add_parser(sub) -> None:
    p = sub.add_parser("handoff", help="save, show, or clear a session handoff note")
    p.add_argument("words", nargs="*", help="show | clear | <note text to save>")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = find_repo(args.repo)
    config.load(repo)
    words = list(args.words or [])
    if words == ["show"]:
        body = show_handoff(repo)
        say(body if body else t("handoff.none"))
        return 0
    if words == ["clear"]:
        say(t("handoff.cleared") if clear_handoff(repo) else t("handoff.none"))
        return 0
    note = " ".join(words).strip()
    path, body = save_handoff(repo, note)
    say(t("handoff.saved", str(path)))
    say(body.rstrip("\n"))
    return 0
