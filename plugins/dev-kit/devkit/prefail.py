"""Does a new test fail on the code before the fix? (optional; nothing runs it unless asked or `prefail_check` is on)

    python -m devkit verify prefail [<test file> ...] [--base <rev>] [--timeout <s>]

The base commit is checked out into a temporary worktree OUTSIDE the repository (`git worktree add --detach`), the new
or changed test files are copied into it from the working folder, the test command runs there, and the worktree is
removed again. The working folder, the index and the branches are never touched; nothing is stashed. Only git's own
worktree list changes for the time of the run (and is pruned afterwards).

Exit code: 0 the new tests fail before the fix (what we want to see), 1 they pass before the fix, 2 nothing to run.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import anchor, verify
from .gitio import default_base, git, head, rev, run_git, state_dir
from .lang import kind_of
from .msg import t, tr
from .util import mask_file, Fail, decode, kill_tree, read_json, say, shell_group, span, strip_dot, when

KEEP = 30


def prefail_dir(repo: Path, make: bool = False) -> Path:
    return state_dir(repo, make=make) / "prefail"


def records(repo: Path) -> list:
    d = prefail_dir(repo)
    out = []
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        rec = read_json(p)
        if rec and rec.get("base"):
            out.append(rec)
    out.sort(key=lambda r: r.get("started", 0))
    return out


def base_commit(repo: Path, cfg: dict, given: str | None) -> tuple:
    """-> (sha, why). --base, else the task's start commit, else where the branch left the base branch."""
    if given:
        sha = rev(repo, given)
        if not sha:
            raise Fail(t("prefail.nobase", given))
        return sha, t("prefail.base.given")
    task = anchor.load_task(repo)
    if task and task.get("status") == "active" and task.get("start_commit"):
        return task["start_commit"], t("prefail.base.task", task["id"])
    base, _ = default_base(repo, cfg.get("base"))
    if base:
        sha = git(repo, "merge-base", "HEAD", base, check=False).strip()
        if sha and sha != head(repo):
            return sha, t("prefail.base.branch", base)
    raise Fail(t("prefail.needbase"))


def new_tests(repo: Path, base: str) -> list:
    """Test files that differ from the base: changed in commits since, changed and not committed, or untracked."""
    names = set(x for x in git(repo, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AM", base, check=False).split("\0") if x)
    names |= set(x for x in git(repo, "ls-files", "--others", "--exclude-standard", "-z", check=False).split("\0") if x)
    return sorted(p for p in names if kind_of(p) == "test" and (repo / p).is_file())


def _remove(repo: Path, folder: Path) -> None:
    run_git(repo, "worktree", "remove", "--force", str(folder))
    shutil.rmtree(str(folder.parent), ignore_errors=True)
    run_git(repo, "worktree", "prune")


def check(repo: Path, cfg: dict, files: list, base_given: str | None = None, timeout: float | None = None) -> dict:
    base, why = base_commit(repo, cfg, base_given)
    files = [strip_dot(f.replace("\\", "/")) for f in files] or new_tests(repo, base)
    missing = [f for f in files if not (repo / f).is_file()]
    if missing:
        raise Fail(t("prefail.nofile", ", ".join(missing)))
    if not files:
        raise Fail(t("prefail.notests", base[:10]))
    tmp = Path(tempfile.mkdtemp(prefix="devkit-prefail-"))
    wt = tmp / "wt"
    d = prefail_dir(repo, make=True)
    d.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S")
    n = 2
    while (d / (name + ".json")).exists():
        name = "%s-%d" % (time.strftime("%Y%m%d-%H%M%S"), n)
        n += 1
    log_path = d / (name + ".log")
    state = verify.work_state(repo)
    try:
        cp = run_git(repo, "worktree", "add", "--detach", "--quiet", str(wt), base)
        if cp.returncode != 0:
            raise Fail(t("prefail.noworktree", cp.stderr.decode("utf-8", "replace").strip()[:300]))
        for f in files:
            dest = wt / f
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(repo / f), str(dest))
        command, how = verify.detect(wt, "test", cfg, files)
        say(t("prefail.start", base[:10], len(files), command, log_path))
        started = time.time()
        timed_out = False
        with open(str(log_path), "wb") as fh:
            try:
                proc = subprocess.Popen(command, shell=True, cwd=str(wt), stdout=fh, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, **shell_group())
            except OSError as exc:
                raise Fail(t("verify.cantrun", command, exc))
            try:
                code = proc.wait(timeout=timeout or float(cfg.get("prefail_timeout") or 1800))
            except subprocess.TimeoutExpired:
                kill_tree(proc)
                code = proc.wait()
                timed_out = True
        took = time.time() - started
    finally:
        _remove(repo, wt)
    mask_file(log_path)
    try:
        text = decode(log_path.read_bytes())
    except OSError:
        text = ""
    res = verify.analyze(text, code)
    failed_before = (code != 0 or bool(res.get("failed_count"))) and not timed_out
    rec = {"base": base, "base_why": why, "files": files, "command": command, "how": how, "exit_code": code,
           "timed_out": timed_out, "started": started, "seconds": round(took, 2), "state": state, "log": str(log_path),
           "failed_before": failed_before}
    rec.update({k: res.get(k) for k in ("passed", "failed_count", "failed", "first_error", "lines", "format")})
    (d / (name + ".json")).write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    for old in sorted(d.glob("*.json"))[:-KEEP]:
        for q in (old, old.with_suffix(".log")):
            try:
                q.unlink()
            except OSError:
                pass
    return rec


def render(rec: dict) -> str:
    L = [t("prefail.head", rec["base"][:10], rec["base_why"], len(rec["files"]), ", ".join(rec["files"][:6]), rec["command"])]
    if rec["timed_out"]:
        L.append(t("prefail.timeout", span(rec["seconds"])))
    elif rec["failed_before"]:
        L.append(t("prefail.failed", rec["exit_code"], span(rec["seconds"])))
    else:
        L.append(t("prefail.passed", span(rec["seconds"])))
    if rec.get("passed") is not None or rec.get("failed_count") is not None:
        L.append(t("verify.counts", rec.get("passed") or 0, rec.get("failed_count") or 0, rec.get("format") or "?"))
    for name in (rec.get("failed") or [])[:10]:
        L.append("    " + t("prefail.failname", name))
    fe = rec.get("first_error")
    if fe and rec["failed_before"]:
        L.append(t("verify.first", fe["line"], rec["lines"]))
        for no, text in fe["context"]:
            L.append("    %5d %s %s" % (no, ">" if no == fe["line"] else "|", text))
    L.append(t("prefail.where", rec["log"]))
    return "\n".join(L)


def facts_lines(repo: Path) -> list:
    """Lines for bug-verdict facts [6] (P5). Empty without records, so the facts stay as they were."""
    recs = records(repo)[-3:]
    if not recs:
        return []
    now = verify.work_state(repo)["hash"]
    out = [tr("- dev-kit 수정 전 실패 확인 (기준 커밋에 새 테스트만 얹어 돌린 기록): %d개") % len(recs)]
    for r in recs:
        result = tr("시간 초과") if r["timed_out"] else (tr("실패: 새 테스트가 수정 전 코드에서 실패했다") if r["failed_before"]
                                                 else tr("통과: 새 테스트가 수정 전 코드에서도 통과했다"))
        out.append(tr("    기준 %s, 테스트 파일 %d개 (%s), %s, 종료 코드 %s: %s") % (r["base"][:10], len(r["files"]),
                                                                  ", ".join(r["files"][:4]), when(r["started"]),
                                                                  r["exit_code"], result))
        out.append(tr("      지금 상태와: %s") % (tr("같음") if (r.get("state") or {}).get("hash") == now else tr("다름")))
        out.append(tr("      기록: %s") % r["log"])
    return out


def run(args, cfg: dict, repo: Path) -> int:
    extra = [a for a in (args.extra or []) if a != "--"]
    try:
        rec = check(repo, cfg, extra, getattr(args, "base", None), args.timeout)
    except Fail as exc:
        say(str(exc))
        return 2
    say(render(rec))
    return 0 if rec["failed_before"] else 1
