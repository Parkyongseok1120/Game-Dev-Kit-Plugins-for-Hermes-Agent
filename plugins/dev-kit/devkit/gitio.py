"""Reading git: commands, the repository, revisions, diffs. Every call here is a read command."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from .lang import kind_of
from .util import Fail, decode, read_file, to_lines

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
        raise Timeout("시간 예산을 다 썼다")
    try:
        return subprocess.run(cmd, capture_output=True, input=data, stdin=None if data is not None else subprocess.DEVNULL,
                              timeout=budget, creationflags=NO_WINDOW)
    except FileNotFoundError:
        raise Fail("git 명령을 찾지 못했다. git을 설치하고 PATH에 넣는다.")
    except subprocess.TimeoutExpired:
        raise Timeout("git %s: 시간 예산을 넘었다" % " ".join(args[:2]))


def git(repo, *args: str, check: bool = True) -> str:
    cp = run_git(repo, *args)
    if check and cp.returncode != 0:
        raise Fail("git %s 실패: %s" % (" ".join(args), cp.stderr.decode("utf-8", "replace").strip()))
    return cp.stdout.decode("utf-8", "replace")


def git_ok(repo, *args: str) -> bool:
    return run_git(repo, *args).returncode == 0


def rev(repo, name: str) -> str | None:
    return git(repo, "rev-parse", "--verify", "--quiet", name + "^{commit}", check=False).strip() or None


def file_at(repo, revision: str, path: str) -> list[str] | None:
    if revision == WORKTREE:
        try:
            return read_file(Path(repo) / path)
        except OSError:
            return None
    cp = run_git(repo, "show", "%s:%s" % ("" if revision == INDEX else revision, path))
    return to_lines(decode(cp.stdout)) if cp.returncode == 0 else None


def find_repo(start: str) -> Path:
    if os.path.isfile(start):
        start = os.path.dirname(os.path.abspath(start))
    elif not os.path.isdir(start):                        # a typo; never "the repository above it is broken"
        exc = Fail("폴더가 없다: %s. 경로를 확인한다." % os.path.abspath(start))
        exc.reason = "missing"
        raise exc
    try:
        cp = subprocess.run(["git", "-C", start, "rev-parse", "--show-toplevel"], capture_output=True,
                            stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except FileNotFoundError:
        exc = Fail("git 명령을 찾지 못했다. git을 설치하고 PATH에 넣는다.")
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
    return ("git이 이 저장소를 열기를 거부했다: %s (폴더의 소유자가 지금 계정과 다르다). 저장소가 깨진 것이 아니므로 다시 clone하지 않는다. "
            "사용자가 믿는 폴더인지 확인한 뒤 직접 git config --global --add safe.directory <저장소 경로>를 실행하면 풀린다. "
            "이 설정을 대신 바꾸지 않는다." % os.path.abspath(start))


def norepo_message(start: str) -> str:
    dot = broken_git_dir(start)
    if dot is not None:
        return ("git 저장소가 깨져 있다: %s (.git은 있지만 git이 읽지 못한다. HEAD나 objects가 없는 상태). 되돌릴 수단이 없으니 "
                "이것을 먼저 사용자에게 알린다. 복구(원격에서 다시 clone하거나 .git을 되살리기) 전까지 커밋을 보는 기능(게이트, 판정, 검증, "
                "dev_status)은 모두 같은 이유로 실패하므로 --repo를 바꿔 가며 다시 시도하지 않는다. 코드 검토 도구는 프로젝트 폴더를 지정하면 된다." % dot)
    return "git 저장소가 아니다: %s. 저장소 안에서 실행하거나 --repo로 알려 준다." % os.path.abspath(start)


def default_base(repo, given: str | None) -> tuple[str | None, str]:
    if given:
        if not rev(repo, given):
            raise Fail("기준 브랜치 '%s'가 없다." % given)
        return given, "--base로 지정"
    head = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", check=False).strip()
    local = head.split("/", 1)[1] if "/" in head else ""
    for name, why in ((local, "origin의 기본 브랜치와 같은 이름"), (head, "origin의 기본 브랜치"), ("main", "이름으로 추정"),
                      ("master", "이름으로 추정"), ("trunk", "이름으로 추정"), ("develop", "이름으로 추정")):
        if name and rev(repo, name):
            return name, why
    return None, "찾지 못함"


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


def blob_size(repo, revision: str, path: str) -> int | None:
    if revision == WORKTREE:
        try:
            return (Path(repo) / path).stat().st_size
        except OSError:
            return None
    out = git(repo, "cat-file", "-s", "%s:%s" % ("" if revision == INDEX else revision, path), check=False).strip()
    return int(out) if out.isdigit() else None
