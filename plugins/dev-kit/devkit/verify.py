"""C. The verification runner: runs the build or the tests, keeps a record outside the repository, and shows what
matters (the result, the first error with the lines around it, the failed tests, where the whole log is).

    python -m devkit verify build|test [--timeout S] [-- extra arguments]
    python -m devkit verify since-green        files that changed since the last passing run
    python -m devkit verify show [N]           the last N records
    python -m devkit verify detect             which commands would run, and how they were found

A record is <state folder>/runs/<time>-<kind>.json (commit, the uncommitted files with their content hashes, the
command, exit code, time taken) and .log (the whole output). Nothing is written into the repository.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import config, gate, profiles, uecrash, unitylog
from .gitio import WORKTREE, empty_tree, find_repo, git, head, parallel, run_git, state_dir, tracked
from .lang import kind_of
from .logs import build_result, parse_test_log
from .msg import t, tr
from .util import mask_file, Fail, decode, kill_tree, path_chunks, read_json, say, shell_group, short, span, when

KEEP = 100                     # records kept per repository
CODE_KINDS = ("code", "test", "build")


# ------------------------------------------------------------------ which command
def _q(word: str) -> str:
    return subprocess.list2cmdline([word]) if os.name == "nt" else shlex.quote(word)


def _python(repo: Path) -> str:
    for d in (".venv", "venv", "env"):
        for cand in (repo / d / "Scripts" / "python.exe", repo / d / "bin" / "python"):
            if cand.is_file():
                return str(cand)
    return sys.executable


def _read(repo: Path, rel: str) -> str:
    try:
        return (repo / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _js_runner(names: set) -> str:
    return "pnpm" if "pnpm-lock.yaml" in names else "yarn" if "yarn.lock" in names else \
        "bun" if ("bun.lockb" in names or "bun.lock" in names) else "npm"


_HAS_PYTEST: dict = {}


def detect(repo: Path, kind: str, cfg: dict, files: list | None = None) -> tuple:
    """-> (command, how it was found). Fail when nothing is known: the settings must name the command."""
    if cfg.get(kind):
        return cfg[kind], t("verify.src.cfg", kind)
    files = files if files is not None else tracked(repo)
    names = set(files)
    top = {f for f in files if "/" not in f}
    prof = profiles.active(cfg, files)
    if prof is not None and hasattr(prof, "commands"):
        try:
            cmds = prof.commands(files, cfg, repo)
        except TypeError:
            cmds = prof.commands(files, cfg)
        if cmds.get(kind):
            cmd = cmds[kind].replace("{repo}", str(repo))
            if "{tests}" in cmd and hasattr(prof, "test_filter"):
                cmd = cmd.replace("{tests}", prof.test_filter(repo, files))
            return cmd, t("verify.src.profile", prof.NAME)
        if cmds.get("note"):
            raise Fail(cmds["note"])
    if "package.json" in top:
        try:
            meta = json.loads(_read(repo, "package.json") or "{}")
            scripts = (meta.get("scripts") if isinstance(meta, dict) else None) or {}
        except ValueError:
            scripts = {}
        script = scripts.get(kind)
        if script and "no test specified" not in script:
            run = _js_runner(top)
            return ("%s test" % run if kind == "test" else "%s run build" % run), t("verify.src.pkg", kind)
    py_tests = [f for f in files if re.search(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$", f)]
    py_cfg = "pytest.ini" in top or any(f.endswith("conftest.py") for f in files) or \
        "[tool.pytest" in _read(repo, "pyproject.toml") or "[tool:pytest]" in _read(repo, "setup.cfg") or \
        "[pytest]" in _read(repo, "tox.ini")
    if kind == "test" and (py_cfg or py_tests):
        py = _python(repo)
        if py not in _HAS_PYTEST:
            try:
                _HAS_PYTEST[py] = subprocess.run([py, "-c", "import pytest"], capture_output=True, cwd=str(repo), timeout=20,
                                                 creationflags=0x08000000 if os.name == "nt" else 0).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                _HAS_PYTEST[py] = False
        if _HAS_PYTEST[py]:
            return "%s -m pytest -q -rA" % _q(py), t("verify.src.pytest")
        return "%s -m unittest discover -v" % _q(py), t("verify.src.unittest")
    if "Cargo.toml" in top:
        return ("cargo test" if kind == "test" else "cargo build"), "Cargo.toml"
    if "go.mod" in top:
        return ("go test ./..." if kind == "test" else "go build ./..."), "go.mod"
    dotnet = [f for f in files if f.endswith((".sln", ".csproj", ".fsproj")) and f.count("/") <= 1]
    if dotnet and not (prof is not None and prof.NAME.lower() == "unity"):
        return ("dotnet test" if kind == "test" else "dotnet build"), dotnet[0]
    if "gradlew" in top or "gradlew.bat" in top or "build.gradle" in top or "build.gradle.kts" in top:
        wrapper = ("gradlew.bat" if os.name == "nt" else "./gradlew") if ("gradlew" in top or "gradlew.bat" in top) else "gradle"
        return ("%s test" % wrapper if kind == "test" else "%s build -x test" % wrapper), "Gradle"
    if "pom.xml" in top:
        return ("mvn -q test" if kind == "test" else "mvn -q -DskipTests package"), "pom.xml"
    if "CMakeLists.txt" in top:
        build_dir = next((d for d in ("build", "out/build", "cmake-build-debug") if (repo / d / "CMakeCache.txt").is_file()), None)
        if build_dir:
            return (("ctest --test-dir %s --output-on-failure" % build_dir) if kind == "test"
                    else "cmake --build %s" % build_dir), "CMake (%s)" % build_dir
    make = next((m for m in ("Makefile", "makefile", "GNUmakefile") if m in top), None)
    if make:
        text = _read(repo, make)
        target = kind if re.search(r"(?m)^%s\s*:" % kind, text) else ("all" if kind == "build" and re.search(r"(?m)^all\s*:", text) else None)
        if target:
            return "make %s" % target, make
    raise Fail(t("verify.nocmd", kind, kind))


# ------------------------------------------------------------------ the state of the working tree
def _hash_paths(repo: Path, paths: list) -> dict:
    """{path: blob id of the file on disk, or "-" when it is gone}."""
    out = {}
    exist = [p for p in paths if (repo / p).is_file()]
    for p in paths:
        if p not in exist:
            out[p] = "-"
    for i in range(0, len(exist), 400):
        chunk = exist[i:i + 400]
        cp = run_git(repo, "hash-object", "--stdin-paths", data=("\n".join(chunk) + "\n").encode("utf-8"))
        ids = cp.stdout.decode("ascii", "replace").split()
        if len(ids) != len(chunk):                   # git stops at a file it cannot read: ask for each, or they shift
            ids = [run_git(repo, "hash-object", "--", p).stdout.decode("ascii", "replace").strip() or "?" for p in chunk]
        for p, h in zip(chunk, ids):
            out[p] = h
    return out


def _dirty_tracked(repo: Path, top: str | None) -> list:
    base = top or empty_tree(repo)
    return [x for x in git(repo, "diff", "--name-only", "-z", "--no-renames", base, check=False).split("\0") if x]


def _untracked(repo: Path) -> list:
    return [x for x in git(repo, "ls-files", "--others", "--exclude-standard", "-z", check=False).split("\0") if x]


def work_state(repo: Path) -> dict:
    """The commit and every uncommitted file (changed, new, deleted) with its content hash. Read-only."""
    top = head(repo)
    changed, new = parallel(lambda: _dirty_tracked(repo, top), lambda: _untracked(repo))
    files = _hash_paths(repo, sorted(set(changed) | set(new)))
    digest = hashlib.sha1(((top or "") + "\n" + "\n".join("%s %s" % kv for kv in sorted(files.items()))).encode("utf-8"))
    return {"head": top, "files": files, "untracked": sorted(new), "hash": digest.hexdigest()}


def _head_blobs(repo: Path, rev: str | None, paths: list) -> dict:
    """{path: blob id in that commit} for the paths it has."""
    out: dict = {}
    if not rev or not paths:
        return out
    for group in path_chunks(paths):
        for row in git(repo, "ls-tree", "-z", rev, "--", *group, check=False).split("\0"):
            meta, _, path = row.partition("\t")
            parts = meta.split()
            if len(parts) == 3 and parts[1] == "blob":
                out[path] = parts[2]
    return out


def content_then(repo: Path, state: dict, paths: list) -> dict:
    """What each path held in a recorded state: its uncommitted content then, else the recorded commit's."""
    rest = [p for p in paths if p not in state["files"]]
    blobs = _head_blobs(repo, state.get("head"), rest)
    return {p: state["files"].get(p, blobs.get(p, "-")) for p in paths}


def changed_since(repo: Path, then: dict, now: dict | None = None) -> list:
    """Paths whose content differs between a recorded state and now."""
    now = now or work_state(repo)
    paths = set(then["files"]) | set(now["files"])
    if then.get("head") and now.get("head") and then["head"] != now["head"]:
        paths |= {x for x in git(repo, "diff", "--name-only", "-z", "--no-renames", then["head"], now["head"],
                                 check=False).split("\0") if x}
    paths = sorted(paths)
    a, b = content_then(repo, then, paths), content_then(repo, now, paths)
    return [p for p in paths if a[p] != b[p]]


# ------------------------------------------------------------------ reading the output
FIRST_ERROR = re.compile(
    r"^Traceback \(most recent call last\)"
    r"|^_{3,} .+ _{3,}$"
    r"|^E {2,}\S"
    r"|^(?:FAILED|ERROR) \S+::"
    r"|(?i:\berror(?:\s+[A-Z]{1,4}\d{2,6})?\s*:)"
    r"|^error(?:\[E\d+\])?:"
    r"|^\s*--- FAIL:"
    r"|^FAIL\b"
    r"|^\s*● "
    r"|^\s*[✕✗×] \S"
    r"|^\s*(?:Uncaught )?[A-Z]\w*(?:Error|Exception)\b[^\n:]{0,60}:"
    r"|^\s*\d+\) \S"
    r"|\[ERROR\]"
    r"|^npm ERR!"
    r"|BUILD FAILED|Build FAILED|BUILD FAILURE"
    r"|Result=\{Fail"
    r"|(?i:^\s*fatal\b)"
    r"|^\S+\.\w+:\d+:\d+: (?:fatal )?error\b")
NOT_ERROR = re.compile(r"(?i)\b0 error|\berrors?: 0\b|-Werror|no errors|error_reporting|\berror(?:s)?\.(?:log|txt)\b"
                       r"|onerror|errorlevel|^\s*#|^\s*//")
TOOL_WORDS = re.compile(r"(?i)(?:^|[\s/\\\"'])(?:pytest|py\.test|unittest|npm|pnpm|yarn|bun|npx|jest|vitest|mocha|tsc|cargo|go|"
                        r"dotnet|msbuild|gradle|gradlew(?:\.bat)?|mvn|make|cmake|ctest|ninja|Build\.(?:bat|sh)|RunUAT\.\w+|"
                        r"UnrealEditor(?:-Cmd)?(?:\.exe)?|UnrealBuildTool|godot\S*|Unity(?:\.exe)?)(?=$|[\s\"'.])")


def first_error(lines: list) -> int | None:
    for i, line in enumerate(lines):
        if len(line) < 2000 and FIRST_ERROR.search(line) and not NOT_ERROR.search(line):
            return i
    return None


def analyze(text: str, code: int, command: str = "", repo: Path | None = None) -> dict:
    lines = text.splitlines()
    i = first_error(lines)
    fmt, results, summary = parse_test_log(text)
    if not fmt and command:
        m_xml = unitylog._TEST_RESULTS_ARG.search(command)
        if m_xml:
            raw_xml = m_xml.group(1) or m_xml.group(2) or m_xml.group(3)
            xp = Path(raw_xml)
            if not xp.is_absolute() and repo is not None:
                xp = Path(repo) / xp
            if xp.is_file():
                try:
                    fmt, results, summary = parse_test_log(decode(xp.read_bytes()))
                except OSError:
                    pass
    failed = sorted(n for n, s in results.items() if s == "fail")
    passed = sum(1 for s in results.values() if s == "pass") if results else (summary[0] if summary else None)
    nfail = len(failed) if results else (summary[1] if summary else None)
    build = build_result(text)
    ok = code == 0 and not nfail and build != "실패"
    out = {"ok": ok, "lines": len(lines), "format": fmt, "failed": failed[:50], "passed": passed, "failed_count": nfail,
           "build": build}
    ue = uecrash.test_report(lines) if not ok and "Log" in text else None
    if ue:
        out["ue_tests"] = ue
    if not ok and command and re.search(r"(?i)\bunity(?:\.exe)?\b|-runTests|-testResults", command):
        ut = unitylog.test_report(lines, command=command, repo=repo)
        if ut:
            out["unity_tests"] = ut
    if i is not None and not ok:
        lo, hi = max(0, i - 3), min(len(lines), i + 12)
        out["first_error"] = {"line": i + 1, "text": short(lines[i].strip(), 200),
                              "context": [[n + 1, short(lines[n], 200)] for n in range(lo, hi)]}
    return out


def annotate_output(command: str, output: str, returncode) -> str | None:
    """For transform_terminal_output: a failed build or test command with long output gets one line in front saying
    where its first error is. The output itself is kept whole. None when there is nothing to add."""
    try:
        if not returncode or not isinstance(output, str) or not isinstance(command, str):
            return None
        if "devkit verify" in command or not TOOL_WORDS.search(command):
            return None
        lines = output.splitlines()
        if len(lines) < 40:
            return None
        i = first_error(lines)
        if i is None:
            return None
        return t("verify.annotate", i + 1, len(lines), short(lines[i].strip(), 160)) + "\n" + output
    except Exception:
        return None


# ------------------------------------------------------------------ records
def runs_dir(repo: Path, make: bool = False) -> Path:
    return state_dir(repo, make=make) / "runs"


def records(repo: Path) -> list:
    d = runs_dir(repo)
    out = []
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json")):
        rec = read_json(p)
        if rec and isinstance(rec.get("state"), dict) and isinstance(rec["state"].get("files"), dict) and rec.get("kind"):
            rec["_json"] = str(p)
            out.append(rec)
    out.sort(key=lambda r: r.get("started", 0))
    return out


def last_green(repo: Path, recs: list | None = None) -> dict | None:
    recs = records(repo) if recs is None else recs
    green = [r for r in recs if r.get("ok")]
    tests = [r for r in green if r.get("kind") == "test"]
    return (tests or green or [None])[-1]


def _prune(d: Path) -> None:
    recs = sorted(d.glob("*.json"))
    for p in recs[:-KEEP]:
        for q in (p, p.with_suffix(".log")):
            try:
                q.unlink()
            except OSError:
                pass


def execute(repo: Path, kind: str, cfg: dict, extra: list, timeout: float | None = None) -> dict:
    command, how = detect(repo, kind, cfg)
    if extra:
        command += " " + " ".join(_q(a) for a in extra)
    d = runs_dir(repo, make=True)
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = "%s-%s" % (stamp, kind)
    n = 2
    while (d / (name + ".json")).exists():
        name = "%s-%s-%d" % (stamp, kind, n)
        n += 1
    log_path = d / (name + ".log")
    before = work_state(repo)
    say(t("verify.start", kind, command, how, log_path))
    sys.stdout.flush()
    started = time.time()
    timed_out = False
    with open(str(log_path), "wb") as fh:
        try:
            proc = subprocess.Popen(command, shell=True, cwd=str(repo), stdout=fh, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, **shell_group())
        except OSError as exc:
            raise Fail(t("verify.cantrun", command, exc))
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            code = proc.wait()
            timed_out = True
    took = time.time() - started
    mask_file(log_path)
    try:
        text = decode(log_path.read_bytes())
    except OSError:
        text = ""
    res = analyze(text, code, command=command, repo=repo)
    if timed_out:
        res["ok"] = False
    after = work_state(repo)
    rec = {"kind": kind, "command": command, "how": how, "exit_code": code, "timed_out": timed_out,
           "started": started, "seconds": round(took, 2), "state": before, "log": str(log_path),
           "changed_during_run": changed_since(repo, before, after) if after["hash"] != before["hash"] else []}
    rec.update(res)
    (d / (name + ".json")).write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    _prune(d)
    return rec


# ------------------------------------------------------------------ telling about a record
def _state_words(rec: dict) -> str:
    n = len(rec["state"].get("files") or {})
    top = (rec["state"].get("head") or "")[:10] or t("verify.nocommit")
    return t("verify.state", top, n) if n else t("verify.state.clean", top)


def render(rec: dict) -> str:
    L = []
    result = t("verify.ok") if rec["ok"] else t("verify.fail")
    L.append(t("verify.head", rec["kind"], result, rec["exit_code"], span(rec["seconds"]), rec["command"]))
    if rec.get("timed_out"):
        L.append(t("verify.timeout"))
    if rec["exit_code"] == 0 and not rec["ok"] and rec.get("failed_count"):
        L.append(t("verify.exit0"))
    if rec.get("passed") is not None or rec.get("failed_count") is not None:
        L.append(t("verify.counts", rec.get("passed") or 0, rec.get("failed_count") or 0, rec.get("format") or "?"))
    if rec.get("failed"):
        L.append(t("verify.failed", len(rec["failed"]), ", ".join(rec["failed"][:10]) + (" ..." if len(rec["failed"]) > 10 else "")))
    if rec.get("ue_tests"):
        L.append(uecrash.render_tests(rec["ue_tests"]))
    if rec.get("unity_tests"):
        L.append(unitylog.render_tests(rec["unity_tests"]))
    fe = rec.get("first_error")
    if fe:
        L.append(t("verify.first", fe["line"], rec["lines"]))
        for no, text in fe["context"]:
            L.append("    %5d %s %s" % (no, ">" if no == fe["line"] else "|", text))
    elif not rec["ok"]:
        L.append(t("verify.noerror", rec["lines"]))
    if rec.get("changed_during_run"):
        L.append(t("verify.during", len(rec["changed_during_run"]), ", ".join(rec["changed_during_run"][:6])))
    L.append(t("verify.where", _state_words(rec), rec["log"]))
    return "\n".join(L)


def _ago(ts: float) -> str:
    return span(max(0.0, time.time() - ts))


def quick_same(repo: Path, rec: dict) -> bool:
    """Cheap test that the tracked files still hold what they held at the run (new untracked files are not looked at)."""
    state = rec["state"]
    if head(repo) != state.get("head"):
        return False
    now = set(_dirty_tracked(repo, state.get("head")))
    if now - set(state["files"]):
        return False
    hashed = _hash_paths(repo, sorted(state["files"]))
    return all(hashed.get(p) == h for p, h in state["files"].items())


def remind_line(repo: Path, task: dict | None) -> str | None:
    recs = records(repo)
    if not recs:
        return None
    rec = recs[-1]
    same = quick_same(repo, rec)
    return t("verify.remind", rec["kind"], t("verify.ok") if rec["ok"] else t("verify.fail"), _ago(rec["started"]),
             t("verify.same") if same else t("verify.differs"))


def status_info(repo: Path, task: dict | None) -> dict | None:
    recs = records(repo)
    if not recs:
        return None
    rec = recs[-1]
    green = last_green(repo, recs)
    return {"line": remind_line(repo, task), "last": {k: rec.get(k) for k in ("kind", "ok", "exit_code", "command", "seconds",
                                                                                "failed", "first_error", "log")},
            "last_green": (green or {}).get("log")}


def facts_lines(repo: Path, old: str | None, new: str) -> list:
    """Lines for bug-verdict facts [6]: the runner's records of the judged commits, matched by commit and working-tree
    state rather than by file times. Empty when the repository has no records."""
    recs = records(repo)
    if not recs:
        return []
    in_range = set(x for x in git(repo, "rev-list", ("%s..%s" % (old, new)) if old else new, check=False).split() if x)
    mine = [r for r in recs if r["state"].get("head") in in_range][-8:]
    out = [tr("- dev-kit 검증 기록 (dev-kit verify가 남긴 것, 커밋과 작업 트리 상태로 맞춤): 전체 %d개, 이 범위의 커밋에서 돌린 것 %d개")
           % (len(recs), len(mine))]
    if not mine:
        last = recs[-1]
        out.append(tr("    가장 최근 기록은 범위 밖 커밋 %s에서 돌린 %s %s (%s)") % ((last["state"].get("head") or "")[:10], last["kind"],
                                                             tr("통과" if last["ok"] else "실패"), when(last["started"])))
        return out
    now = work_state(repo)
    for r in mine:
        files = r["state"].get("files") or {}
        if r["state"].get("head") == new and not files:
            whose = tr("판정 범위의 끝 커밋, 커밋하지 않은 변경 없음: 이 커밋의 결과")
        elif r["state"].get("head") == new:
            whose = tr("판정 범위의 끝 커밋에 커밋하지 않은 파일 %d개가 더해진 상태: 이 커밋만의 결과가 아니다") % len(files)
        else:
            whose = tr("범위 안 앞선 커밋 %s%s의 결과") % (r["state"]["head"][:10], (tr(", 커밋하지 않은 파일 %d개 포함") % len(files)) if files else "")
        out.append(tr("    %s %s (%s, %s) 종료 코드 %s: %s") % (r["kind"], tr("통과" if r["ok"] else "실패"), when(r["started"]),
                                                   span(r["seconds"]), r["exit_code"], whose))
        out.append(tr("      지금 상태와: %s") % (tr("같음") if r["state"].get("hash") == now["hash"] else tr("다름")))
        if r.get("passed") is not None or r.get("failed_count") is not None:
            out.append(tr("      [%s] 성공 %s / 실패 %s") % (r.get("format") or "?", r.get("passed") or 0, r.get("failed_count") or 0))
        for name in (r.get("failed") or [])[:10]:
            out.append(tr("      실패: ") + name)
        out.append(tr("      기록: %s") % r["log"])
    return out


# ------------------------------------------------------------------ the gate's check
def gate_check(repo, cfg, *, files=None, task=None, target=None, old=None, new=None, top=None, **_):
    """No passing run since the code in this commit last changed (commits being made only)."""
    if target or not files or cfg.get("verify_check") == "off":
        return []
    code = [f for f in files if f["kind"] in CODE_KINDS and not f.get("binary")]
    if not code:
        return []
    try:
        detect(Path(repo), "test", cfg)
        kind = "test"
    except Fail:
        try:
            detect(Path(repo), "build", cfg)
            kind = "build"
        except Fail:
            return []                                     # no command known: nothing to expect
    cls = "block" if cfg.get("verify_check") == "block" else "warn"
    recs = records(Path(repo))
    green = last_green(Path(repo), recs)
    if green is None:
        return [gate._finding("no_verify", cls, "", 0, "", t("verify.gate.none", kind), t("verify.gate.fix", kind), "none")]
    paths = [f["path"] for f in code]
    then = content_then(Path(repo), green["state"], paths)
    staged = {}
    for group in path_chunks(paths):
        for row in git(repo, "ls-files", "-s", "-z", "--", *group, check=False).split("\0"):
            meta, _, path = row.partition("\t")
            if len(meta.split()) >= 2:
                staged[path] = meta.split()[1]
    disk = _hash_paths(Path(repo), [f["path"] for f in code if f.get("rev") == WORKTREE])
    now = {}
    for f in code:
        p = f["path"]
        now[p] = "-" if f["status"] == "D" else disk.get(p) if f.get("rev") == WORKTREE else staged.get(p, "-")
    moved = [p for p in paths if now.get(p) != then.get(p)]
    if not moved:
        return []
    return [gate._finding("no_verify", cls, moved[0], 0, "", t("verify.gate.changed", green["kind"], _ago(green["started"]),
                                                                 len(moved), ", ".join(moved[:5])),
                          t("verify.gate.fix", kind), "changed")]


gate_check.ITEM = "no_verify"
gate.register_check(gate_check)


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("verify", help="run and record the build or the tests (C)")
    p.add_argument("action", choices=("build", "test", "since-green", "show", "detect", "prefail"))
    p.add_argument("extra", nargs="*", help="after --: more arguments for the command (verify test -- -k name)")
    p.add_argument("--count", type=int, default=5, help="show: how many records")
    p.add_argument("--timeout", type=float, help="stop the command after this many seconds")
    p.add_argument("--base", help="prefail: the commit before the fix (default: the task's start, else the branch's base)")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = find_repo(args.repo)
    cfg = config.load(repo)
    extra = [a for a in (args.extra or [])]
    if extra[:1] == ["--"]:
        extra = extra[1:]
    if args.action == "prefail":
        from . import prefail
        return prefail.run(args, cfg, repo)
    if args.action in ("build", "test"):
        rec = execute(repo, args.action, cfg, extra, args.timeout)
        say(render(rec))
        if rec["ok"] and args.action == "test" and cfg.get("prefail_check") == "on":
            from . import prefail
            say("")
            try:
                say(prefail.render(prefail.check(repo, cfg, [], args.base)))
            except Fail as exc:
                say(str(exc))
        return 0 if rec["ok"] else (rec["exit_code"] or 1)
    if args.action == "detect":
        for kind in ("build", "test"):
            try:
                cmd, how = detect(repo, kind, cfg)
                say("%s: %s  (%s)" % (kind, cmd, how))
            except Fail as exc:
                say("%s: %s" % (kind, exc))
        return 0
    recs = records(repo)
    if args.action == "show":
        if not recs:
            say(t("verify.norecords"))
        for rec in recs[-max(1, args.count):]:
            say("%s  %s %s  %s  %s" % (when(rec["started"]), rec["kind"], t("verify.ok") if rec["ok"] else t("verify.fail"),
                                       _state_words(rec), rec["log"]))
        return 0
    green = last_green(repo, recs)
    if green is None:
        say(t("verify.nogreen"))
        return 1
    moved = changed_since(repo, green["state"])
    say(t("verify.since", green["kind"], when(green["started"]), _state_words(green), len(moved)))
    for p in moved[:200]:
        say("    " + p)
    return 0
