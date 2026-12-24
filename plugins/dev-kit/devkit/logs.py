"""Build and test logs: formats of common runners, results, the log files of a repository."""
from __future__ import annotations

import os
import re
from pathlib import Path

from .lang import LOG_DIRS, LOG_EXT
from .tasktext import id_regex
from .msg import tr
from .util import decode


LINE_FORMATS = [   # (format, pattern, group of the name, group of the status, statuses that pass, statuses that skip)
    ("GoogleTest", re.compile(r"^\[\s+(OK|FAILED)\s+\]\s+(\S+)(?:\s+\(\d+ ms\))?\s*$", re.M), 2, 1, ("OK",), ()),
    ("pytest", re.compile(r"^(\S+::\S+)\s+(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\b", re.M), 1, 2, ("PASSED", "XFAIL"),
     ("SKIPPED",)),
    ("pytest", re.compile(r"^(PASSED|FAILED|ERROR)\s+(\S+::\S+)", re.M), 2, 1, ("PASSED",), ()),
    ("go test", re.compile(r"^\s*--- (PASS|FAIL|SKIP): (\S+)", re.M), 2, 1, ("PASS",), ("SKIP",)),
    ("cargo test", re.compile(r"^test (\S+) \.\.\. (ok|FAILED|ignored)", re.M), 1, 2, ("ok",), ("ignored",)),
    ("dotnet test", re.compile(r"^\s*(Passed|Failed|Skipped|통과|실패|건너뜀)\s+(\S+)(?:\s+\[[^\]]*\])?\s*$", re.M), 2, 1,
     ("Passed", "통과"), ("Skipped", "건너뜀")),
    ("CTest", re.compile(r"^\s*\d+/\d+\s+Test\s+#\d+:\s+(\S+)\s+\.+\s*(Passed|\*\*\*\w[\w ]*)", re.M), 1, 2, ("Passed",), ()),
    ("unittest", re.compile(r"^(\w+ \([\w.]+\))(?:\s+\S.*?)?\s+\.\.\.\s+(ok|FAIL|ERROR|skipped)", re.M), 1, 2, ("ok",),
     ("skipped",)),
    ("Jest/Mocha", re.compile(r"^\s*([✓✔√✕✗×])\s+(.+?)(?:\s+\(\d+\s*m?s\))?\s*$", re.M), 2, 1, ("✓", "✔", "√"), ()),
]
BUILD_OK = re.compile(r"^Result:\s*Succeeded|Build succeeded\.|BUILD SUCCESSFUL|BUILD SUCCESS\b|Build complete!"
                      r"|Compiled successfully|Finished [`']?(?:dev|release|test)\b|빌드했습니다\.", re.M)
BUILD_BAD = re.compile(r"^Result:\s*Failed|Build FAILED|BUILD FAILED|BUILD FAILURE|error: could not compile"
                       r"|ninja: build stopped|^make(?:\[\d+\])?: \*\*\*|Compilation failed|빌드하지 못했습니다", re.M)


def parse_test_log(text: str):
    """-> (format, {test name: pass | fail | skip}, (passed, failed) read from a summary line, or None)."""
    results = {}
    for m in re.finditer(r"Test Completed\. Result=\{(\w+)\} Name=\{[^}]*\} Path=\{([^}]*)\}", text):
        results[m.group(2)] = "pass" if m.group(1) == "Success" else "skip" if m.group(1) == "Skipped" else "fail"
    if results:
        return tr("Unreal 자동화 테스트"), results, None
    if "<testcase" in text:
        for m in re.finditer(r"<testcase\b([^>]*?)(?:/>|>(.*?)</testcase>)", text, re.S):
            name = re.search(r'\bname="([^"]*)"', m.group(1))
            cls = re.search(r'\bclassname="([^"]*)"', m.group(1))
            body = m.group(2) or ""
            full = (cls.group(1) + "." if cls and cls.group(1) else "") + (name.group(1) if name else "?")
            results[full] = "fail" if re.search(r"<(?:failure|error)\b", body) else "skip" if "<skipped" in body else "pass"
        return "JUnit XML", results, None
    for tag, name_attr, status_attr, fmt in (("test-case", "fullname", "result", "NUnit XML"),
                                             ("UnitTestResult", "testName", "outcome", "TRX")):
        if "<" + tag in text:
            for m in re.finditer(r"<%s\b([^>]*)>" % tag, text):
                name = re.search(r'\b%s="([^"]*)"' % name_attr, m.group(1)) or re.search(r'\bname="([^"]*)"', m.group(1))
                status = re.search(r'\b%s="([^"]*)"' % status_attr, m.group(1))
                if name and status:
                    word = status.group(1).lower()
                    results[name.group(1)] = "pass" if word in ("passed", "success") else \
                        "fail" if word in ("failed", "error", "failure", "timeout", "aborted") else "skip"
            return fmt, results, None
    best = ("", {})
    for fmt, pattern, name_group, status_group, passing, skipping in LINE_FORMATS:
        found = {}
        for m in pattern.finditer(text):
            status = m.group(status_group)
            found[m.group(name_group)] = "pass" if status in passing else "skip" if status in skipping else "fail"
        if len(found) > len(best[1]):
            best = (fmt, found)
    if best[1]:
        return best[0], best[1], None
    # no per-test lines: a summary line with totals
    def num(pattern: str) -> int | None:
        hits = re.findall(pattern, text)
        return int(hits[-1]) if hits else None
    for fmt, passed, failed in (
            ("pytest", num(r"(\d+) passed[^\n]* in [\d.]+s"), num(r"(\d+) (?:failed|errors?)[^\n]* in [\d.]+s")),
            ("Jest", num(r"Tests:[^\n]*?(\d+) passed"), num(r"Tests:[^\n]*?(\d+) failed")),
            ("dotnet test", num(r"(?:Passed|통과):\s*(\d+)"), num(r"(?:Failed|실패):\s*(\d+)")),
            ("cargo test", num(r"test result: \w+\. (\d+) passed"), num(r"test result: \w+\. \d+ passed; (\d+) failed")),
            ("GoogleTest", num(r"\[\s+PASSED\s+\]\s+(\d+) tests?"), num(r"\[\s+FAILED\s+\]\s+(\d+) tests?")),
            ("Mocha", num(r"(?m)^\s*(\d+) passing"), num(r"(?m)^\s*(\d+) failing"))):
        if passed is not None or failed is not None:
            return fmt, {}, (passed or 0, failed or 0)
    m = re.findall(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+)", text)
    if m:
        run, bad = int(m[-1][0]), int(m[-1][1]) + int(m[-1][2])
        return "JUnit", {}, (run - bad, bad)
    m = re.findall(r"\d+% tests passed, (\d+) tests failed out of (\d+)", text)
    if m:
        return "CTest", {}, (int(m[-1][1]) - int(m[-1][0]), int(m[-1][0]))
    return "", {}, None


def build_result(text: str) -> str | None:
    ok = [m.start() for m in BUILD_OK.finditer(text)]
    bad = [m.start() for m in BUILD_BAD.finditer(text)]
    if not ok and not bad:
        return None
    return "성공" if ok and (not bad or ok[-1] > bad[-1]) else "실패"


def log_files(repo: Path, given: list[str] | None) -> tuple[list[Path], list[Path]]:
    """Log files to look at, and the folders they came from."""
    if given:
        roots = [Path(os.path.expanduser(p)) if os.path.isabs(os.path.expanduser(p)) else repo / p for p in given]
    else:
        roots = [repo / d for d in LOG_DIRS]
    seen, out, used = set(), [], []
    def add(path: Path, any_ext: bool = False) -> None:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key not in seen and (any_ext or path.suffix.lower() in LOG_EXT):
            seen.add(key)
            out.append(path)
    for root in roots:
        key = os.path.normcase(os.path.abspath(str(root)))
        if root.is_file():
            add(root, True)
        elif root.is_dir() and key not in seen:
            seen.add(key)
            used.append(root)
            for folder, dirs, names in os.walk(str(root)):
                if len(Path(folder).relative_to(root).parts) >= 2:
                    dirs[:] = []
                for name in names:
                    add(Path(folder) / name)
                if len(out) > 4000:
                    break
    if not given:                        # result files that some runners leave in the project root
        for path in repo.iterdir():
            if path.is_file() and re.search(r"(?i)test|junit|result|build", path.name):
                add(path)
    return out, used


def read_logs(files: list[Path], task_id: str | None, t0: int, t1: int, new_tests: list[dict]) -> list[dict]:
    """Logs named after the task or written between the start and the end of the judged range, plus the latest others."""
    pat = id_regex(task_id) if task_id and re.search(r"[A-Za-z]", task_id) else None
    cands = []
    for path in files:
        try:
            st = path.stat()
        except OSError:
            continue
        named = bool(pat and pat.search(path.stem))
        cands.append((st.st_mtime, named, t0 < st.st_mtime <= t1 + 5, st.st_size, path))
    cands.sort(key=lambda c: c[0])
    mine = [c for c in cands if c[1] or c[2]][-25:]
    rest = [c for c in cands if not (c[1] or c[2])][-6:]
    out = []
    for mtime, named, in_window, size, path in mine + rest:
        if size > 80000000:
            continue
        try:
            text = decode(path.read_bytes())
        except OSError:
            continue
        fmt, results, summary = parse_test_log(text)
        entry = {"path": path, "mtime": mtime, "named": named, "in_window": in_window, "delta": mtime - t1,
                 "format": fmt, "is_test": bool(results or summary), "build": build_result(text),
                 "errors": len(re.findall(r"(?im)^.*\berror\b\s*[A-Z]*\d*\s*:", text)),
                 "warnings": len(re.findall(r"(?im)^.*\bwarning\b\s*[A-Z]*\d*\s*:", text)),
                 "compiled": sorted(set(re.findall(
                     r"(?m)^\[\d+/\d+\]\s+(?:Compile|Compiling|Building \S+ object)\s+(?:\[[^\]]*\]\s+)?(\S+)", text)))}
        if results:
            entry["passed"] = sum(1 for s in results.values() if s == "pass")
            entry["failed"] = sorted(n for n, s in results.items() if s == "fail")
            entry["new_tests"] = {}
            for t in new_tests:
                name = t["name"]
                hit = next((s for n, s in results.items()
                            if n == name or n.endswith(("." + name, "::" + name, "/" + name, " " + name))), None)
                entry["new_tests"][name] = {"pass": tr("성공"), "fail": tr("실패"), "skip": tr("건너뜀"), None: tr("이 로그에 없음")}[hit]
        elif summary:
            entry["passed"], entry["failed"], entry["new_tests"] = summary[0], summary[1], None
        out.append(entry)
    return out
