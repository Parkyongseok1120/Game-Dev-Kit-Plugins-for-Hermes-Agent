"""python -m devkit config show | set <key> <value> | unset <key>: this repository's settings on this PC."""
from __future__ import annotations

import json

from . import config
from .gitio import find_repo, state_dir
from .msg import t
from .util import Fail, say


def add_parser(sub) -> None:
    p = sub.add_parser("config", help="settings of this repository on this PC (kept outside the repository)")
    p.add_argument("action", choices=("show", "set", "unset"), nargs="?", default="show")
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = find_repo(args.repo)
    if args.action in ("set", "unset"):
        if args.key not in config.DEFAULTS:
            raise Fail(t("cfg.unknown", args.key, ", ".join(sorted(config.DEFAULTS))))
        try:
            value = None if args.action == "unset" else config.parse_value(args.key, args.value or "")
        except ValueError as exc:
            raise Fail(t("cfg.bad", exc))
        path = config.save(repo, args.key, value)
        say("%s = %s  (%s)" % (args.key, json.dumps(value, ensure_ascii=False), path))
        return 0
    issues: list = []
    cfg = config.load(repo, issues)
    say("# %s" % (state_dir(repo, make=False) / "config.json"))
    for k in sorted(cfg):
        say("%s = %s" % (k, json.dumps(cfg[k], ensure_ascii=False)))
    for line in issues:
        say("! " + line)
    return 0
