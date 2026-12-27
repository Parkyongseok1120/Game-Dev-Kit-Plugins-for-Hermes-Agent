"""A. The change gate: mechanical checks of a commit before it is made, or of commits already made.

    python -m devkit gate                      what `git commit` would record now (the staged changes)
    python -m devkit gate --command "<shell>"  the commit a shell command would make (`git add -A && git commit -m ...`)
    python -m devkit gate --range <target>     commits already made: a task ID, a commit, a branch, or A..B

Each finding has a class: block (mechanically certain), approve (needs a person), warn (an estimate). What
happens to it depends on the `gate` setting: off, warn (everything is only reported; the default) or block.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import config, deps, profiles
from .gitio import (INDEX, WORKTREE, Timeout, blob_sizes, blobs_read, current_branch, default_base, file_at, find_repo, first_parent, git, git_aliases, head,
                    is_ancestor, kit_home, message_of, parallel, read_diff, rev, set_deadline, state_dir, tracked)
from .lang import Lang, kind_of
from .msg import t
from .tasktext import find_task_text, id_regex, lead_id
from .testdiff import analyze_tests, bare_name
from .util import SECRET_RE, Fail, decode, native_path, norm, read_json, say, short, to_lines

ITEMS = ("conflict", "secret", "test_weakened", "task_mismatch", "task_swapped", "branch_base", "test_count", "no_verify",
         "plan_files", "plan_steps", "debug_output", "new_todo", "commented_code", "large_binary", "unknown_import",
         "cochange_missing", "deleted_type", "unity_meta")
CLASS_ORDER = {"block": 0, "approve": 1, "warn": 2}


from .cmdparse import (
    COMMIT_VALUE_LONG, GIT_KNOWN, GIT_VALUE_OPTS, HEREDOC_IN, HEREDOC_SUB,
    Steps, _open, _plain, may_alias, mentions_commit, parse_command,
)
from .gate_checks import (
    CODE_COMMENT, CODE_LIKE, CONFLICT_RE, DEBUG_RE, FAKE_SECRET, TODO_RE,
    _finding, _merge_many, _same_file, _used_before, branch_finding, hygiene, import_findings, looks_secret, task_findings, task_start, unity_meta_findings, weakened,
)

# ------------------------------------------------------------------ what a commit will record
def _untracked(repo) -> list[str]:
    return [x for x in git(repo, "ls-files", "--others", "--exclude-standard", "-z", check=False).split("\0") if x]


def _rel_spec(repo, cwd: str, spec: str) -> str:
    top = re.match(r":(?:/|\(top\))", spec)                      # `:/x` counts from the top of the repository
    if top:
        return spec[top.end():].strip("/")
    spec = native_path(spec)
    full = os.path.normpath(spec if os.path.isabs(spec) else os.path.join(cwd, spec))
    try:
        rel = os.path.relpath(full, str(repo)).replace("\\", "/")
    except ValueError:
        return spec
    return "" if rel == "." else rel


def _matches(path: str, specs: list[str]) -> bool:
    for s in specs:
        if s in ("", ":/", "*") or path == s or path.startswith(s.rstrip("/") + "/"):
            return True
        if any(ch in s for ch in "*?[") and re.fullmatch(re.escape(s).replace(r"\*", ".*").replace(r"\?", "."), path):
            return True
    return False


def new_file_entry(repo, path: str) -> dict:
    """A file that git does not track yet, as read_diff would describe it after `git add`."""
    try:
        with open(os.path.join(str(repo), path), "rb") as fh:
            data = fh.read(4000001)
    except OSError:
        data = b""
    binary = b"\0" in data[:8000] or len(data) > 4000000
    lines = [] if binary else to_lines(decode(data))
    return {"path": path, "old_path": path, "binary": binary, "status": "A", "added": len(lines), "removed": 0,
            "add_lines": {i: x for i, x in enumerate(lines, 1)}, "del_lines": {}, "kind": kind_of(path, binary), "rev": WORKTREE}


def _inside(folder: str, repo) -> bool:
    for real in (os.path.abspath, os.path.realpath):
        a, b = (os.path.normcase(real(str(x))) for x in (folder, repo))
        if a == b or a.startswith(b.rstrip("\\/") + os.sep):
            return True
    return False


def commit_files(repo, info: dict) -> tuple[str | None, list[dict]]:
    """(the parent the commit will have, the files it changes, each with the revision its new content is read from)."""
    top = head(repo)
    old = (first_parent(repo, top) if info.get("amend") else top) if top else None
    adds = [a for a in info.get("adds", []) if _inside(a["cwd"], repo)]      # not what another repository stages
    every = info.get("all") or any(a["all"] and not a["specs"] for a in adds)
    specs = [_rel_spec(repo, a["cwd"], s) for a in adds for s in a["specs"]]
    paths = [_rel_spec(repo, info.get("cwd") or str(repo), p) for p in info.get("paths", [])]
    new_specs = [s for a in adds if not a["update"] for s in ([""] if a["all"] and not a["specs"]      # `git add -A` in a subfolder adds everywhere
                                                               else [_rel_spec(repo, a["cwd"], x) for x in a["specs"]])]
    wide = bool(every or specs or paths)
    staged_d, disk_d, untracked = parallel(lambda: read_diff(repo, old, INDEX),
                                           lambda: read_diff(repo, old, WORKTREE) if wide else [],
                                           lambda: _untracked(repo) if wide and new_specs else [])
    staged = {f["path"]: dict(f, rev=INDEX) for f in staged_d}
    if wide:
        disk = {f["path"]: dict(f, rev=WORKTREE) for f in disk_d}
        for p, f in disk.items():
            if every or _matches(p, specs + paths):
                staged[p] = f
        for p in list(staged):
            if p not in disk and (every or _matches(p, specs + paths)) and staged[p]["status"] != "D":
                staged.pop(p)                    # staged earlier, now undone on disk
        if new_specs:
            for p in untracked:
                if _matches(p, new_specs) and p not in staged:
                    staged[p] = new_file_entry(repo, p)
    if paths:
        staged = {p: f for p, f in staged.items() if _matches(p, paths)}
    return old, sorted(staged.values(), key=lambda f: (f["kind"], f["path"]))



# ------------------------------------------------------------------ running the gate
def evaluate(repo, cfg: dict, *, info: dict | None = None, target: str | None = None, task_override: str | None = None,
             source: str = "cli") -> dict:
    """All findings for a commit about to be made (`info` from parse_command) or for commits already made (`target`)."""
    from . import anchor                                     # late: anchor imports gate for its own checks
    t0 = time.monotonic()
    def base_of():
        try:
            return default_base(repo, cfg.get("base"))[0], None
        except Timeout:
            raise
        except Fail as exc:                              # a `base` that does not exist must not switch every check off
            return default_base(repo, None)[0], str(exc)
    (base, no_base), top, branch, files_all = parallel(base_of, lambda: head(repo),
                                                 lambda: current_branch(repo), lambda: tracked(repo))
    profile = profiles.active(cfg, files_all)
    active = anchor.load_task(repo)
    active = active if active and active.get("status") == "active" else None
    wip_prefixes = [p for p in (cfg.get("wip_prefixes") or []) if p]
    range_titles: list = []
    if target:
        from .verdict import resolve_target
        tgt = resolve_target(repo, target, base, task_override)
        old, new = tgt["old"], tgt["new"]
        commits = [r for r in git(repo, "log", "--format=%H%x1f%s", ("%s..%s" % (old, new)) if old else new,
                                  *([] if old else ["-n", "1"])).split("\n") if r]
        title = commits[0].split("\x1f", 1)[1] if commits else ""
        message = "\n\n".join(message_of(repo, c.split("\x1f", 1)[0]) for c in commits)
        known = True
        task_id = tgt["task_id"] or lead_id(title)
        range_titles = [c.split("\x1f", 1)[1] for c in commits[1:]]
        files = read_diff(repo, old, new)
        task_files, task_old, task_new = files, old, new
        start = old
        what = tgt["how"]
        branch_of = ""
    else:
        info = info or {"all": False, "amend": False, "message": None, "message_known": False, "paths": [], "adds": []}
        old, files = commit_files(repo, info)
        new = INDEX
        message = info.get("message")
        if info.get("reuse"):
            message = message_of(repo, info["reuse"])
        elif info.get("fixup"):
            message = "fixup! " + (message_of(repo, info["fixup"]).split("\n")[0])
        known = bool(info.get("message_known"))
        title = (message or "").strip().split("\n")[0] if known else ""
        task_id = (active or {}).get("id") or (lead_id(title) if title else None) or \
            (lead_id(branch.rsplit("/", 1)[-1], branch=True) if branch not in ("", "HEAD") else None)
        start = task_start(repo, task_id, old, base, active)
        task_old = start
        task_new = old
        task_files = list(files)
        if start and old and start != old:
            earlier = {f["path"]: f for f in read_diff(repo, start, old)}
            for f in files:                  # the task so far plus this commit; only paths and added text are used
                if f["path"] in earlier:
                    both = list(earlier[f["path"]]["add_lines"].values()) + list(f["add_lines"].values())
                    earlier[f["path"]] = dict(f, add_lines={i: x for i, x in enumerate(both, 1)})
                else:
                    earlier[f["path"]] = f
            task_files = list(earlier.values())
        what = t("gate.what.commit", len(files))
        branch_of = branch
        if not files:                        # git would refuse the commit: nothing to say about it
            return {"findings": [], "what": what, "target": None, "title": title, "task": task_id, "task_sheet": None,
                    "wip": False, "message_known": known, "base": base, "files": 0, "elapsed": time.monotonic() - t0,
                    "mode": cfg.get("gate", "warn"), "source": source, "head": top, "profile": getattr(profile, "NAME", None)}
    wip = bool(title) and any(title.strip().lower().startswith(p.lower()) for p in wip_prefixes)
    task = None
    if task_id:
        mine = active if (active and target is None and id_regex(active["id"]).fullmatch(task_id)) else None
        task = dict(mine) if mine else {"id": task_id}
        sheet = find_task_text(repo, task["id"], (mine or {}).get("sheet_file"))
        if sheet:
            task["sheet_parsed"] = sheet
            task["sheet"] = "%s:%d" % (_rel(repo, sheet["path"]), sheet["line"])
    if target:
        names = {os.path.basename(x) for r in (new, old) if r for x in tracked(repo, r)}
    else:
        names = {os.path.basename(x) for x in files_all}

    texts = [f for f in files if not f["binary"] and f["kind"] in ("code", "test")]
    wanted = [(f.get("rev", new), f["path"]) for f in texts if f["status"] != "D"]
    wanted += [(old, f["old_path"]) for f in texts if f["status"] != "A"]
    with blobs_read(repo, wanted):
        findings = []
        if no_base:
            findings.append(_finding("branch_base", "warn", "", 0, "", no_base, t("gate.base.fix"), "nobase"))
        findings += hygiene(repo, files, cfg, profile, new if target else INDEX)
        findings += weakened(repo, old, new, files, message, known)
        new_tests = []
        if task and task.get("sheet_parsed"):
            if target or task_old == old:
                new_tests = analyze_tests(repo, old, new, files)["new_tests"]
            else:
                by_name: dict = {}
                for o, n, fs in ((task_old, task_new, read_diff(repo, task_old, task_new) if task_old != task_new else []), (old, new, files)):
                    for nt in (analyze_tests(repo, o, n, fs)["new_tests"] if fs else []):
                        by_name[nt["name"]] = nt
                new_tests = list(by_name.values())
        findings += task_findings(repo, task, title, branch_of, files, task_files, new_tests, wip, range_titles, names)
        findings += branch_finding(repo, base, start, branch if not target else "", cfg, bool(task_id) or bool(target))
        findings += import_findings(repo, files, profile) if not target else import_findings_range(repo, old, new, files, profile)
        findings += unity_meta_findings(repo, files, old, new if target else INDEX, profile, files_all)
        for extra in _extensions():
            try:
                findings += extra(repo, cfg, files=files, task=task, target=target, old=old, new=new, top=top, profile=profile)
            except Timeout:
                raise
            except Exception as exc:                         # one broken extension must not stop the gate
                findings.append(_finding(getattr(extra, "ITEM", "cochange_missing"), "warn", "", 0, "", "check failed: %s" % exc))
        findings.sort(key=lambda f: (CLASS_ORDER[f["cls"]], ITEMS.index(f["item"]), f["file"], f["line"]))
        return {"findings": findings, "what": what, "target": target, "title": title, "task": (task or {}).get("id"),
                "task_sheet": (task or {}).get("sheet"), "wip": wip, "message_known": known, "base": base, "files": len(files),
                "elapsed": time.monotonic() - t0, "mode": cfg.get("gate", "warn"), "source": source, "head": top,
                "profile": getattr(profile, "NAME", None)}


def import_findings_range(repo, old, new, files, profile) -> list[dict]:
    """For commits already made: imports added in the range that the new revision cannot resolve."""
    out = []
    code = [f for f in files if not f["binary"] and f["status"] != "D" and f["kind"] in ("code", "test") and f["add_lines"]]
    if not code:
        return out
    listed = tracked(repo, new)
    resolver = deps.Resolver(listed, lambda p: file_at(repo, new, p))
    declared = None
    local = {p.split("/")[0].split(".")[0] for p in listed} | {os.path.splitext(os.path.basename(p))[0] for p in listed}
    check_inc = getattr(profile, "CHECK_INCLUDES", True) if profile is not None else True
    for f in code:
        for no, kind, spec in deps.extract(f["path"], file_at(repo, new, f["path"]) or []):
            if no not in f["add_lines"] or kind in ("using", "jvm", "gdclass", "sysinclude") or (kind == "include" and not check_inc):
                continue
            status, _ = resolver.resolve(f["path"], kind, spec)
            if status == "unresolved":
                if kind == "include" and old and git(repo, "grep", "-F", "-l", "-e", '"%s"' % spec, old, "--", check=False).strip():
                    continue
                out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.file", spec)))
            elif status == "external" and kind in ("py", "js", "go", "rsuse", "crate"):
                if declared is None:
                    declared = deps.declared_packages(listed, lambda p: file_at(repo, new, p))
                if not deps.package_known(kind, spec, declared, local):
                    out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.pkg", spec)))
    return _merge_many(out)


_EXTRA: list = []


def register_check(fn) -> None:
    """Checks that other parts of the kit add (verification records, plans, files that change together)."""
    if fn not in _EXTRA:
        _EXTRA.append(fn)


def _extensions() -> list:
    for name in ("verify", "plan", "repomap", "deltypes"):
        try:
            __import__(__package__ + "." + name)
        except ImportError:
            pass
    return list(_EXTRA)


def _rel(repo, path) -> str:
    try:
        return os.path.relpath(str(path), str(repo)).replace("\\", "/")
    except ValueError:
        return str(path)


# ------------------------------------------------------------------ what to do with the findings
def decide(repo, result: dict, record: bool = True) -> dict:
    """-> {action: None | block | approve, message, warnings}. Applies the mode and the third-time rule."""
    mode = result["mode"]
    findings = result["findings"]
    path = state_dir(repo, make=mode == "block" and record) / "gate_blocks.json"
    counts = {k: n for k, n in (read_json(path) or {}).items() if isinstance(n, int)}
    action, lines = None, []
    if mode == "block":
        blocks = [f for f in findings if f["cls"] == "block"]
        for f in blocks:
            if counts.get(f["key"], 0) >= 2:
                f["cls"], f["note"] = "approve", t("gate.third")
        if any(f["cls"] == "block" for f in findings):
            action = "block"
        elif any(f["cls"] == "approve" for f in findings):
            action = "approve"
        if record:
            for f in findings:
                if f["cls"] == "block":
                    counts[f["key"]] = counts.get(f["key"], 0) + 1
            keys = {f["key"] for f in findings}
            counts = {k: v for k, v in counts.items() if k in keys}
            try:
                path.write_text(json.dumps(counts), encoding="utf-8")
            except OSError:
                pass
    text = render(result, short_form=True)
    return {"action": action, "message": text, "findings": findings}


def render(result: dict, short_form: bool = False) -> str:
    L = []
    mode = result["mode"]
    head_line = t("gate.head", result.get("target") or result["what"], mode)
    if result.get("task"):
        head_line += t("gate.head.task", result["task"], result.get("task_sheet") or t("gate.nosheet"))
    L.append(head_line)
    if not result["findings"]:
        L.append(t("gate.clean"))
        return "\n".join(L)
    for f in result["findings"]:
        cls = f["cls"]
        eff = cls if mode == "block" else "warn"
        label = t("cls." + cls) + ("" if eff == cls else t("gate.as_warn"))
        where = ("%s:%d" % (f["file"], f["line"]) if f["line"] else f["file"]) if f["file"] else ""
        row = "- %s [%s] %s" % (label, t("item." + f["item"]), f["detail"])
        if where:
            row += " (%s%s)" % (where, " >> " + f["text"] if f["text"] and f["line"] else "")
        elif f["text"]:
            row += " (%s)" % f["text"]
        L.append(row)
        if f.get("note"):
            L.append("    " + f["note"])
        if f["fix"] and (cls != "warn" or not short_form):
            L.append("    " + t("gate.fix") + f["fix"])
    n = {c: sum(1 for f in result["findings"] if f["cls"] == c) for c in ("block", "approve", "warn")}
    L.append(t("gate.sum", n["block"], n["approve"], n["warn"]) + ("" if mode == "block" else t("gate.sum.warnmode", mode)))
    return "\n".join(L)


def log(repo, result: dict, action: str | None, extra: dict | None = None) -> None:
    row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": result.get("source"), "mode": result["mode"],
           "head": (result.get("head") or "")[:12], "target": result.get("target"), "title": short(result.get("title") or "", 80),
           "task": result.get("task"), "elapsed_ms": int(result.get("elapsed", 0) * 1000), "action": action,
           "findings": [{"item": f["item"], "cls": f["cls"], "file": f["file"], "line": f["line"]} for f in result["findings"]]}
    if extra:
        row.update(extra)
    try:
        with open(str(state_dir(repo) / "gate.log"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def run_budgeted(fn, budget: float):
    """Runs fn() in a worker thread with git calls bounded by the budget. -> (result, None) or (None, reason)."""
    import threading
    box: dict = {}

    def work():
        set_deadline(time.monotonic() + budget)
        try:
            box["value"] = fn()
        except Timeout as exc:
            box["error"] = "timeout: %s" % exc
        except Exception as exc:                          # the hook must never fail the user's work
            box["error"] = "%s: %s" % (type(exc).__name__, exc)
        finally:
            set_deadline(None)
    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(budget + 0.5)
    if th.is_alive():
        return None, "timeout"
    return box.get("value"), box.get("error")


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("gate", help="check a commit before it is made, or commits already made")
    p.add_argument("--range", dest="target", help="commits already made: task ID, commit, branch or A..B")
    p.add_argument("--task", help="task ID, when --range is a commit, a branch or a range")
    p.add_argument("--command", help="the shell command that would make the commit (as the hook sees it)")
    p.add_argument("-m", "--message", help="commit message, for checking staged changes without --command")
    p.add_argument("-a", "--all", action="store_true", help="as `git commit -a`: all changes to tracked files")
    p.add_argument("--mode", choices=("off", "warn", "block"), help="instead of the `gate` setting")
    p.add_argument("--json", action="store_true", help="findings as JSON")
    p.add_argument("--repo", default=".", help="any folder inside the repository")


def run(args) -> int:
    from .gitio import find_repo
    repo = find_repo(args.repo)
    cfg = config.load(repo)
    if args.mode:
        cfg["gate"] = args.mode
    if cfg.get("gate") == "off":
        say(t("gate.off"))
        return 0
    if args.target:
        result = evaluate(repo, cfg, target=args.target, task_override=args.task)
    else:
        if args.command:
            info = parse_command(args.command, str(repo) if args.repo == "." else os.path.abspath(args.repo), git_aliases)
            if info is None:
                say(t("gate.nocommit"))
                return 0
        else:
            info = {"cwd": str(repo), "all": args.all, "amend": False, "message": args.message,
                    "message_known": args.message is not None, "paths": [], "adds": []}
        result = evaluate(repo, cfg, info=info)
    if args.json:
        say(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    else:
        say(render(result))
    classes = {f["cls"] for f in result["findings"]}
    log(repo, result, None, {"cli": True})
    if cfg.get("gate") != "block":
        return 0
    return 1 if "block" in classes else 3 if "approve" in classes else 0


__all__ = ["evaluate", "decide", "render", "parse_command", "mentions_commit", "run_budgeted", "register_check", "log",
           "kit_home", "Fail"]
