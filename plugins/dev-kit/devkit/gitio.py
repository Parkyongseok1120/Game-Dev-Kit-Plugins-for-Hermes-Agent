"""Reading git: commands, the repository, revisions, diffs. Every call here is a read command."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .lang import kind_of
from .msg import t, tr
from .util import Fail, decode, native_path, path_chunks, read_file, short, to_lines

INDEX = "<index>"           # the staged content: what `git commit` would record
WORKTREE = "<worktree>"     # the files on disk (tracked files only in diffs)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW: no console flashes under a GUI host
_local = threading.local()


class Timeout(Fail):
    pass


def set_deadline(at: float | None) -> None:
    """A time.monotonic() value after which git calls of this thread stop (hooks keep their time budget)."""
    _local.deadline = at


def left() -> float | None:
    at = getattr(_local, "deadline", None)
    return None if at is None else at - time.monotonic()


def parallel(*fns):
    """Runs independent reads at once (git spends most of its time starting up on some systems).
    Each worker keeps the caller's deadline. -> their results in order; the first error is raised."""
    if len(fns) < 2:
        return [f() for f in fns]
    at = getattr(_local, "deadline", None)
    box: list = [None] * len(fns)
    errs: list = [None] * len(fns)

    def work(i, f):
        set_deadline(at)
        try:
            box[i] = f()
        except BaseException as exc:          # handed to the caller below
            errs[i] = exc
        finally:
            set_deadline(None)
    threads = [threading.Thread(target=work, args=(i, f), daemon=True) for i, f in enumerate(fns)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    for e in errs:
        if e is not None:
            raise e
    return box


def run_git(repo, *args: str, data: bytes | None = None):
    cmd = ["git", "--no-optional-locks", "-c", "core.quotepath=false", "-c", "i18n.logOutputEncoding=utf-8",
           "-C", str(repo), *args]
    budget = left()
    if budget is not None and budget <= 0:
        raise Timeout(t("git.budget"))
    try:
        return subprocess.run(cmd, capture_output=True, input=data, stdin=None if data is not None else subprocess.DEVNULL,
                              timeout=budget, creationflags=NO_WINDOW)
    except FileNotFoundError as exc:
        # Windows gives the same exception when the command line is too long (winerror 206)
        if getattr(exc, "winerror", 0) == 206 or shutil.which("git"):
            raise Fail(t("git.cantrun", " ".join(args[:2]), exc))
        raise Fail(t("git.noexe"))
    except subprocess.TimeoutExpired:
        raise Timeout(t("git.slow", " ".join(args[:2])))


def git(repo, *args: str, check: bool = True) -> str:
    cp = run_git(repo, *args)
    if check and cp.returncode != 0:
        raise Fail(t("git.failed", short(" ".join(args), 200), cp.stderr.decode("utf-8", "replace").strip()))
    return cp.stdout.decode("utf-8", "replace")


def git_ok(repo, *args: str) -> bool:
    return run_git(repo, *args).returncode == 0


_aliases: dict = {}


def git_aliases(folder: str) -> dict:
    """The git aliases that hold in this folder, {name: command line}. Kept for a minute."""
    key = os.path.normcase(os.path.abspath(folder))
    kept = _aliases.get(key)
    if kept and time.monotonic() - kept[0] < 60:
        return kept[1]
    out: dict = {}
    try:
        for row in git(folder, "config", "-z", "--get-regexp", r"^alias\.", check=False).split("\0"):
            name, _, value = row.partition("\n")
            if name.lower().startswith("alias.") and value.strip():
                out[name[6:].lower()] = value.strip()
    except (Fail, OSError):
        return out
    if len(_aliases) > 50:
        _aliases.clear()
    _aliases[key] = (time.monotonic(), out)
    return out


def rev(repo, name: str) -> str | None:
    return git(repo, "rev-parse", "--verify", "--quiet", name + "^{commit}", check=False).strip() or None


def file_at(repo, revision: str, path: str) -> list[str] | None:
    if revision == WORKTREE:
        try:
            return read_file(Path(repo) / path)
        except OSError:
            return None
    spec = "%s:%s" % ("" if revision == INDEX else revision, path)
    kept = getattr(_local, "blobs", None)
    if kept is not None and (str(repo), spec) in kept:
        data = kept[(str(repo), spec)]
        return None if data is None else to_lines(decode(data))
    cp = run_git(repo, "show", spec)
    return to_lines(decode(cp.stdout)) if cp.returncode == 0 else None


@contextmanager
def blobs_read(repo, wanted):
    """with blobs_read(repo, [(revision, path), ...]): file_at() of these in this thread answers from one
    `git cat-file --batch` instead of one git process per file (a commit of 150 files took longer than the hook has)."""
    specs = sorted({"%s:%s" % ("" if r == INDEX else r, p) for r, p in wanted if r and p and r != WORKTREE and "\n" not in p})
    before = getattr(_local, "blobs", None)
    kept = dict(before or {})
    for group in path_chunks(specs, 10 ** 9, 500):
        out = run_git(repo, "cat-file", "--batch", data=("\n".join(group) + "\n").encode("utf-8")).stdout
        at = 0
        for spec in group:
            end = out.find(b"\n", at)
            if end < 0:
                break
            head_line = out[at:end].split()
            at = end + 1
            if len(head_line) == 3 and head_line[2].isdigit() and len(head_line[0]) >= 40:
                size = int(head_line[2])
                kept[(str(repo), spec)] = out[at:at + size] if head_line[1] == b"blob" else None
                at += size + 1
            else:                                                  # "<spec> missing"
                kept[(str(repo), spec)] = None
    _local.blobs = kept
    try:
        yield
    finally:
        _local.blobs = before


def find_repo(start: str) -> Path:
    start = native_path(start)
    if os.path.isfile(start):
        start = os.path.dirname(os.path.abspath(start))
    elif not os.path.isdir(start):                        # a typo; never "the repository above it is broken"
        exc = Fail(t("git.nofolder", os.path.abspath(start)))
        exc.reason = "missing"
        raise exc
    try:
        cp = subprocess.run(["git", "-C", start, "rev-parse", "--show-toplevel"], capture_output=True,
                            stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except FileNotFoundError:
        exc = Fail(t("git.noexe"))
        exc.reason = "noexe"
        raise exc
    if cp.returncode != 0:
        owner = b"safe.directory" in cp.stderr            # healthy, but git refuses it: another account owns the folder
        exc = Fail(owner_message(start) if owner else norepo_message(start))
        exc.reason = "owner" if owner else "broken" if broken_git_dir(start) else "nogit"
        raise exc
    return Path(cp.stdout.decode("utf-8", "replace").strip())


def broken_git_dir(start: str):
    """The .git folder git refuses to read, when one exists at `start` or above it (a repository with no HEAD, a
    half-copied clone); None when there is simply no .git."""
    here = Path(os.path.abspath(start))
    for folder in (here, *here.parents):
        dot = folder / ".git"
        if dot.exists():
            return dot
    return None


def owner_message(start: str) -> str:
    return t("git.owner", os.path.abspath(start))


def norepo_message(start: str) -> str:
    dot = broken_git_dir(start)
    if dot is not None:
        return t("git.broken", dot)
    return t("git.norepo", os.path.abspath(start))


def default_base(repo, given: str | None) -> tuple[str | None, str]:
    if given:
        if not rev(repo, given):
            raise Fail(t("git.nobase", given))
        return given, tr("--base로 지정")
    head = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False).strip()
    local = head.split("/", 1)[1] if "/" in head else ""
    for name, why in ((local, tr("origin의 기본 브랜치와 같은 이름")), (head, tr("origin의 기본 브랜치")), ("main", tr("이름으로 추정")),
                      ("master", tr("이름으로 추정")), ("trunk", tr("이름으로 추정")), ("develop", tr("이름으로 추정"))):
        if name and rev(repo, name):
            return name, why
    return None, tr("찾지 못함")


def branch_tip(repo, name: str) -> str | None:
    for ref in ("refs/heads/" + name, "refs/remotes/" + name):
        if git_ok(repo, "show-ref", "--verify", "--quiet", ref):
            return rev(repo, ref)
    return None


def first_parent(repo, sha: str) -> str | None:
    return (git(repo, "show", "-s", "--format=%P", sha).split() or [None])[0]


def commits_in(repo, old: str | None, new: str) -> list[dict]:
    """Commits of the judged range, newest first."""
    args = ["log", "--format=%H%x1f%P%x1f%ct%x1f%s%x1f%b%x1e"]
    args += ["-n", "1", new] if old is None else ["%s..%s" % (old, new)]
    out = []
    for rec in git(repo, *args).split("\x1e"):
        rec = rec.strip("\n")
        if rec:
            sha, parents, ct, subject, body = rec.split("\x1f", 4)
            out.append({"sha": sha, "parents": parents.split(), "time": int(ct), "subject": subject, "body": body.strip()})
    return out


def empty_tree(repo) -> str:
    try:
        cp = subprocess.run(["git", "-C", str(repo), "hash-object", "-t", "tree", "--stdin"], input=b"", capture_output=True,
                            creationflags=NO_WINDOW)
        return cp.stdout.decode().strip() or "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
    except OSError:
        return "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


# ------------------------------------------------------------------ diff
def read_diff(repo, old: str | None, new: str) -> list[dict]:
    """Every changed file with its kind, its status and its added and removed lines by line number."""
    start = old or empty_tree(repo)
    ends = ["--cached", start] if new == INDEX else [start] if new == WORKTREE else [start, new]
    opts = ["-M", "--no-ext-diff", "--no-textconv", "--no-color"]
    files = {}
    numstat, names, patch = parallel(lambda: git(repo, "diff", "--numstat", "-z", *opts, *ends),
                                     lambda: git(repo, "diff", "--name-status", "-z", *opts, *ends),
                                     lambda: git(repo, "diff", "-U0", "--src-prefix=a/", "--dst-prefix=b/", *opts, *ends))
    parts = numstat.split("\0")
    i = 0
    while i < len(parts):
        if not parts[i]:
            i += 1
            continue
        add, rem, path = parts[i].split("\t", 2)
        old_path = path
        if path == "":                     # a rename: the two paths follow as separate fields
            old_path, path = parts[i + 1], parts[i + 2]
            i += 2
        i += 1
        files[path] = {"path": path, "old_path": old_path, "binary": add == "-", "status": "M",
                       "added": 0 if add == "-" else int(add), "removed": 0 if add == "-" else int(rem),
                       "add_lines": {}, "del_lines": {}}
    parts = names.split("\0")
    i = 0
    while i + 1 < len(parts):
        status = parts[i]
        if not status:
            i += 1
            continue
        step = 3 if status[0] in "RC" else 2
        path = parts[i + step - 1]
        if path in files:
            files[path]["status"] = status[0]
        i += step
    cur, in_hunk, old_p, old_no, new_no = None, False, "", 0, 0
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            cur, in_hunk, old_p = None, False, ""
        elif not in_hunk and line.startswith("--- "):
            old_p = line[4:].split("\t")[0]
        elif not in_hunk and line.startswith("+++ "):
            new_p = line[4:].split("\t")[0]
            cur = files.get(new_p[2:] if new_p != "/dev/null" else old_p[2:])
        elif line.startswith("@@ "):
            m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if m:
                old_no, new_no, in_hunk = int(m.group(1)), int(m.group(2)), True
        elif in_hunk and cur is not None:
            if line.startswith("+"):
                cur["add_lines"][new_no] = line[1:].rstrip("\r")
                new_no += 1
            elif line.startswith("-"):
                cur["del_lines"][old_no] = line[1:].rstrip("\r")
                old_no += 1
    for f in files.values():
        f["kind"] = kind_of(f["path"], f["binary"])
    return sorted(files.values(), key=lambda f: (f["kind"], f["path"]))


def repo_state(repo) -> dict:
    return {"head": git(repo, "rev-parse", "HEAD", check=False).strip(),
            "branch": git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False).strip(),
            "status": git(repo, "status", "--porcelain=v1", "-uall"), "stash": git(repo, "stash", "list", check=False),
            "refs": git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads")}


# ------------------------------------------------------------------ the kit's own folder (outside every repository)
def kit_home() -> Path:
    env = os.environ.get("DEVKIT_HOME")
    return Path(os.path.expanduser(env)) if env else Path.home() / ".dev-kit"


def repo_key(repo) -> str:
    """<repository folder name>-<8 hex digits of its path>: the same repository always gets the same folder."""
    path = Path(repo).resolve()
    key = hashlib.sha1(os.path.normcase(str(path)).encode("utf-8")).hexdigest()[:8]
    return "%s-%s" % (re.sub(r"[^\w.-]+", "_", path.name) or "repo", key)


def state_dir(repo, make: bool = True) -> Path:
    d = kit_home() / repo_key(repo)
    if make:
        d.mkdir(parents=True, exist_ok=True)
    return d


def current_branch(repo) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD", check=False).strip()


def head(repo) -> str | None:
    return rev(repo, "HEAD")


def is_ancestor(repo, a: str, b: str) -> bool:
    return git_ok(repo, "merge-base", "--is-ancestor", a, b)


def message_of(repo, sha: str) -> str:
    return git(repo, "show", "-s", "--format=%B", sha, check=False).strip()


_TREES: dict = {}


def tracked(repo, revision: str | None = None) -> list[str]:
    """Files git tracks: in the index (no revision), or in a commit (kept per commit id; a commit never changes)."""
    if revision and revision not in (INDEX, WORKTREE):
        key = (str(repo), revision)
        if re.fullmatch(r"[0-9a-f]{40}", revision) and key in _TREES:
            return list(_TREES[key])
        out = [x for x in git(repo, "ls-tree", "-r", "-z", "--name-only", revision, check=False).split("\0") if x]
        if re.fullmatch(r"[0-9a-f]{40}", revision):
            if len(_TREES) > 8:
                _TREES.clear()
            _TREES[key] = out
        return list(out)
    return [x for x in git(repo, "ls-files", "-z", check=False).split("\0") if x]


def blob_sizes(repo, revision: str, paths: list) -> dict:
    """{path: bytes} of many files with one git process (see blob_size)."""
    if revision == WORKTREE:
        return {p: blob_size(repo, revision, p) for p in paths}
    out: dict = {}
    good = [p for p in paths if "\n" not in p]
    for group in path_chunks(good, 10 ** 9, 2000):
        text = "".join("%s:%s\n" % ("" if revision == INDEX else revision, p) for p in group)
        rows = run_git(repo, "cat-file", "--batch-check=%(objectsize)", data=text.encode("utf-8")).stdout.decode("utf-8", "replace").split("\n")
        out.update((p, int(r)) for p, r in zip(group, rows) if r.isdigit())
    return out


def blob_size(repo, revision: str, path: str) -> int | None:
    if revision == WORKTREE:
        try:
            return (Path(repo) / path).stat().st_size
        except OSError:
            return None
    out = git(repo, "cat-file", "-s", "%s:%s" % ("" if revision == INDEX else revision, path), check=False).strip()
    return int(out) if out.isdigit() else None
