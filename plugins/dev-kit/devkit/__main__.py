"""python -m devkit <command> ...

    verdict facts|show|check ...   judging finished work (the bug-verdict skill)
    gate                           mechanical checks of a commit (A)
    task start|show|done|clear     the task in progress (B)
    status                         task, last verification, what the gate would say now
    verify build|test|since-green  run and record builds and tests (C)
    map                            structure of the repository (D)
    impact <file|symbol>           what else to look at when changing it (E)
    plan new|check|use             plans in a fixed form, checked against the repository (F)
    report                         a report skeleton made from facts
    handoff [show|clear|<note>]    save or view a session handoff note
    crash [path]                   extract Unreal Saved/Logs & Saved/Crashes errors
    index [assets]                 build or refresh the Unreal asset header index
    config show|set|unset          settings of this repository on this PC
"""
from __future__ import annotations

import argparse
import importlib
import os
import sys

if not __package__:
    # run as `python <the devkit folder> ...`: import the package from the folder above, not this folder's files
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _here]
    sys.path.insert(0, os.path.dirname(_here))
    from devkit.__main__ import main as _main
    sys.exit(_main())

from . import config, msg
from .util import Fail, capture, say

COMMANDS = ("gate", "anchor", "status", "verify", "repomap", "impact", "refs", "plan", "report", "review", "handoff", "uecrash",
            "assetindex", "settings")


class _Exit(Exception):
    def __init__(self, code: int):
        Exception.__init__(self, code)
        self.code = code


class Parser(argparse.ArgumentParser):
    """argparse that reports through say() and never ends the process (it also runs inside Hermes)."""

    def error(self, message):
        raise Fail("%s\n%s" % (self.format_usage().strip(), message))

    def _print_message(self, message, file=None):
        if message:
            say(message.rstrip("\n"))

    def exit(self, status=0, message=None):
        if message:
            say(message.rstrip("\n"))
        raise _Exit(status)


def build_parser():
    ap = Parser(prog="python -m devkit", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.required = True
    sub.add_parser("verdict", help="facts, show, check: see `python -m devkit verdict -h`")
    handlers = {}
    for name in COMMANDS:
        try:
            mod = importlib.import_module("." + name, __package__)
        except ImportError:
            continue
        before = set(sub.choices)
        mod.add_parser(sub)
        for new in set(sub.choices) - before:
            handlers[new] = mod.run
    return ap, handlers


def _repo_last(argv) -> list:
    """`review new --repo X Y` -> `review new Y --repo X`: argparse gives up on positionals split by an option."""
    argv = list(argv)
    end = argv.index("--") if "--" in argv else len(argv)
    i = next((i for i in range(end) if argv[i] == "--repo" or argv[i].startswith("--repo=")), None)
    if i is None or argv[:1] == ["verdict"]:
        return argv
    n = 1 if "=" in argv[i] else 2
    given, words = argv[i:i + n], argv[:i] + argv[i + n:end]
    # with a `--` the option has to stay in front of it, else it would be one of the words after it
    return words + given + argv[end:] if end == len(argv) else words[:1] + given + words[1:] + argv[end:]


def dispatch(argv) -> int:
    """Runs one command; its text goes through say(). -> exit code."""
    msg.set_lang(config.load(None).get("lang"))
    ap, handlers = build_parser()
    try:
        args = ap.parse_args(_repo_last(argv))
        return handlers[args.cmd](args)
    except _Exit as exc:
        return exc.code
    except Fail as exc:
        say(("오류: %s" if msg.lang() == "ko" else "error: %s") % exc)
        return 2
    except Exception as exc:                       # a full disk, no permission, or a defect of the kit: no traceback in a chat
        if os.environ.get("DEVKIT_DEBUG"):
            raise
        say(("오류: %s: %s" if msg.lang() == "ko" else "error: %s: %s") % (type(exc).__name__, exc))
        return 2


def run_captured(argv) -> tuple:
    """For a chat command inside Hermes: (exit code, the command's text). The process's stdout is not touched."""
    with capture() as lines:
        code = dispatch(argv)
    return code, "\n".join(lines)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "verdict":
        from .verdict import main as verdict_main
        from .util import KIT_DIR
        return verdict_main(argv[1:], me=(sys.executable, str(KIT_DIR), "verdict"))
    return dispatch(argv)


if __name__ == "__main__":
    sys.exit(main())
