"""Slash command (`/dev`) and CLI (`hermes dev-kit`) helpers for the dev-kit plugin."""
from __future__ import annotations

import argparse
import shlex

SHORT = {"done": ["task", "done"], "clear": ["task", "clear"]}
NO_REPO_ARG = ("verdict", "crash")
PLAIN_OK = ("map", "impact", "refs", "state", "review", "plan", "index")


def dev_argv(raw: str) -> list[str]:
    raw = (raw or "").strip()
    first = raw.split(None, 1)
    if first and first[0].lower() == "handoff" and len(first) == 2 and first[1].strip().lower() not in ("show", "clear"):
        return ["handoff", "--", first[1].strip()]            # a note is prose: apostrophes and backslashes stay
    try:
        words = shlex.split(raw.replace("\\", "/"))
    except ValueError:                                        # an apostrophe that is no quote
        words = raw.replace("\\", "/").split()
    if not words:
        return ["status"]
    head = words[0] = words[0].lower()
    if head in SHORT:
        return SHORT[head] + words[1:]
    if head == "task" and len(words) >= 2 and words[1] not in ("start", "show", "done", "clear", "remind", "detect"):
        return ["task", "start"] + words[1:]
    if head == "task" and len(words) == 1:
        return ["task", "show"]
    if head == "plan" and len(words) == 1:
        return ["plan", "show"]
    if head == "plan" and words[1] not in ("new", "check", "use", "show", "list", "clear", "done"):
        return ["plan", "use"] + words[1:]
    return words


def run_dev_command(host, raw_args: str = "", session_id: str = "") -> str:
    try:
        if (raw_args or "").strip().lower() in ("help", "-h", "--help", "?"):
            return host.t("dev.help")
        argv = dev_argv(raw_args)
        folder = host._command_session_folder(session_id)
        options = argv[:argv.index("--")] if "--" in argv else argv
        if argv[0] != "verdict" and not any(a == "--repo" or a.startswith("--repo=") for a in options):
            if argv[0] not in NO_REPO_ARG + PLAIN_OK and host._repo_of(folder) is None:
                return "[dev-kit] " + host._why_norepo(folder)
            argv = argv[:1] + ["--repo", folder] + argv[1:]
        box = {}

        def work():
            box["out"] = host.cli.run_captured(argv)
        _, err = host.gate.run_budgeted(work, 120.0)
        if err == "timeout":                                  # the thread goes on: a long build still ends in a record
            return host.t("dev.still")
        if err:
            return "[dev-kit] %s" % err
        code, text = box["out"]
        if argv[0] == "status":
            with host._lock:
                recent = list(host._errors[-3:])
            for line in host.config.problems(host._repo_of(folder)):
                text += "\n  ! " + line
            if recent:
                text += "\n" + "\n".join("  ! %s %s: %s" % e for e in recent)
        return text or ("exit %d" % code)
    except Exception as exc:
        host._note_error("/dev", exc)
        return "[dev-kit] %s: %s" % (type(exc).__name__, exc)


def cli_setup(parser, handler):
    parser.add_argument("words", nargs=argparse.REMAINDER, help="the same as python -m devkit ... (gate, task, status, config, ...)")
    parser.set_defaults(func=handler)
