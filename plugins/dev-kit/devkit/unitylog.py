"""Compact Unity Editor.log / Player.log / Crash extractor and NUnit 3 XML test result summarizer.

Reads only the tail (512 KiB) of large Editor.log / Player.log files so multi-MB Unity logs never blow up
a local model's context, and summarizes Unity Test Framework (`-runTests -testResults *.xml`) failures.
"""
from __future__ import annotations

import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from .msg import t
from .util import decode, native_path, short, when

TAIL_BYTES = 512 * 1024
_CS_ERR_RE = re.compile(r"[^\s:*?<>|]+\(\d+(?:,\d+)?\)\s*:\s*(?:fatal\s+)?error\s+(?:CS|MSB|NU)\d+\s*:", re.I)
_EXC_RE = re.compile(
    r"\b(?:NullReferenceException|MissingReferenceException|MissingComponentException|UnassignedReferenceException|"
    r"ArgumentNullException|ArgumentOutOfRangeException|ArgumentException|InvalidOperationException|"
    r"IndexOutOfRangeException|KeyNotFoundException|UnityException|AssertionException|StackOverflowException|"
    r"Script compilation failed|Multiple Unity instances cannot open the same project|UnityLockfile|"
    r"No valid Unity Editor license found|terminate with return code 198)\b"
)
_STACK_HEAD = re.compile(r"={5,}\s*OUTPUTTING STACK TRACE\s*={5,}")
_STACK_END = re.compile(r"={5,}\s*END OF STACKTRACE\s*={5,}")
_TEST_RESULTS_ARG = re.compile(r"""-testResults\s+(?:"([^"]+)"|'([^']+)'|(\S+))""", re.I)


def default_editor_log() -> Path | None:
    """Locate OS-standard Unity Editor.log (or Editor-prev.log)."""
    cands: list[Path] = []
    if os.name == "nt":
        la = os.environ.get("LOCALAPPDATA")
        if la:
            cands.append(Path(la) / "Unity" / "Editor" / "Editor.log")
            cands.append(Path(la) / "Unity" / "Editor" / "Editor-prev.log")
    elif sys.platform == "darwin":
        cands.append(Path.home() / "Library" / "Logs" / "Unity" / "Editor.log")
        cands.append(Path.home() / "Library" / "Logs" / "Unity" / "Editor-prev.log")
    else:
        cands.append(Path.home() / ".config" / "unity3d" / "Editor.log")
        cands.append(Path.home() / ".config" / "Unity" / "Editor.log")
    for p in cands:
        if p.is_file():
            return p
    return None


def parse_nunit_xml(path: Path) -> dict | None:
    """Parse Unity Test Framework NUnit 3 XML results file."""
    if not path.is_file():
        return None
    try:
        tree = ET.parse(str(path))
        root = tree.getroot()
    except (OSError, ET.ParseError):
        return None
    passed = failed_n = skipped = 0
    failed_items: list[dict] = []
    for tc in root.iter("test-case"):
        res = (tc.attrib.get("result") or "").strip().lower()
        if res == "passed":
            passed += 1
        elif res == "failed":
            failed_n += 1
            name = tc.attrib.get("fullname") or tc.attrib.get("name") or "?"
            msg = ""
            stack = ""
            fail_el = tc.find("failure")
            if fail_el is not None:
                m_el = fail_el.find("message")
                s_el = fail_el.find("stack-trace")
                msg = (m_el.text or "").strip() if m_el is not None else ""
                stack = (s_el.text or "").strip() if s_el is not None else ""
            errs = []
            if msg:
                errs.append(short(" ".join(msg.splitlines()[:3]), 240))
            if stack:
                frames = [ln.strip() for ln in stack.splitlines() if ln.strip()][:2]
                if frames:
                    errs.append(short(" | ".join(frames), 240))
            failed_items.append({"test": name, "errors": errs})
        elif res in ("skipped", "inconclusive"):
            skipped += 1
    if passed + failed_n + skipped == 0:
        return None
    return {"passed": passed, "failed": failed_items[:50], "failed_count": failed_n, "skipped": skipped, "source": str(path)}


def test_report(lines: list[str], command: str = "", repo: Path | None = None) -> dict | None:
    """Summarize Unity Test Framework results from `-testResults <xml>` or console lines."""
    m = _TEST_RESULTS_ARG.search(command or "")
    if m:
        raw = m.group(1) or m.group(2) or m.group(3)
        p = Path(native_path(raw))
        if not p.is_absolute() and repo is not None:
            p = Path(repo) / p
        if p.is_file():
            try:
                if time.time() - p.stat().st_mtime < 600:
                    rep = parse_nunit_xml(p)
                    if rep and rep["failed_count"] > 0:
                        return rep
            except OSError:
                pass
    # Fallback: scan console lines for NUnit / UTF summary when XML wasn't saved
    failed_items: list[dict] = []
    passed = failed_n = skipped = 0
    for ln in lines:
        s = ln.strip()
        m_sum = re.search(r"Passed:\s*(\d+).*?Failed:\s*(\d+)(?:.*?Skipped:\s*(\d+))?", s, re.I)
        if m_sum:
            passed = max(passed, int(m_sum.group(1)))
            failed_n = max(failed_n, int(m_sum.group(2)))
            skipped = max(skipped, int(m_sum.group(3) or 0))
        elif re.match(r"^(?:Test\s+)?Failed\s*:\s*\S+", s, re.I):
            failed_items.append({"test": short(s.split(":", 1)[1].strip(), 160), "errors": []})
    if failed_n > 0 or failed_items:
        return {"passed": passed, "failed": failed_items[:50], "failed_count": max(failed_n, len(failed_items)), "skipped": skipped}
    return None


def render_tests(rep: dict, max_tests: int = 12) -> str:
    L = [t("unitytest.head", rep["passed"], rep["failed_count"], rep.get("skipped", 0))]
    for item in rep["failed"][:max_tests]:
        L.append(t("unitytest.failed", item["test"]))
        for err in item.get("errors", [])[:2]:
            L.append("      " + err)
    if len(rep["failed"]) > max_tests:
        L.append(f"  ... (+{len(rep['failed']) - max_tests})")
    return "\n".join(L)


def _read_tail_lines(path: Path, max_bytes: int = TAIL_BYTES) -> list[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read()
        text = decode(raw).replace("\r\n", "\n")
        lines = text.splitlines()
        return lines[1:] if size > max_bytes and len(lines) > 1 else lines
    except OSError:
        return []


def extract(path: str | Path | None = None, max_lines: int = 25) -> dict:
    """Extract key compile errors, exceptions, crash stack traces, or NUnit XML failures."""
    target: Path | None = None
    if path:
        cand = Path(native_path(str(path)))
        if cand.is_file():
            target = cand
        elif cand.is_dir():
            # Check for recent TestResults*.xml or *.log inside the given folder first
            xmls = sorted(cand.glob("**/TestResults*.xml"), key=lambda p: p.stat().st_mtime, reverse=True)
            logs = sorted(cand.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            if logs:
                target = logs[0]
            elif xmls:
                target = xmls[0]
    if target is None:
        target = default_editor_log()
    if target is None or not target.is_file():
        return {"ok": False, "error": t("unitylog.none", str(path or "Editor.log"))}

    if target.suffix.lower() == ".xml":
        rep = parse_nunit_xml(target)
        if rep is None:
            return {"ok": False, "error": t("unitylog.none", str(target))}
        return {"ok": True, "kind": "nunit", "path": str(target), "report": rep}

    lines = _read_tail_lines(target)
    compile_errs: list[str] = []
    exceptions: list[str] = []
    stack_frames: list[str] = []
    in_stack = False
    seen_c: set[str] = set()
    seen_e: set[str] = set()
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s:
            continue
        if _STACK_HEAD.search(s):
            in_stack = True
            stack_frames.clear()
            continue
        if in_stack:
            if _STACK_END.search(s):
                in_stack = False
            elif len(stack_frames) < 12:
                stack_frames.append(short(s, 180))
            continue
        if _CS_ERR_RE.search(s):
            key = s[:140].lower()
            if key not in seen_c:
                seen_c.add(key)
                compile_errs.append(short(s, 200))
        elif _EXC_RE.search(s):
            key = s[:140].lower()
            if key not in seen_e:
                seen_e.add(key)
                ctx = [short(s, 200)]
                for nxt in lines[i + 1:i + 3]:
                    ns = nxt.strip()
                    if ns and (ns.startswith("at ") or "Assets/" in ns or ".cs:" in ns):
                        ctx.append("  " + short(ns, 180))
                exceptions.append("\n".join(ctx))

    cap = max(5, min(60, int(max_lines or 25)))
    try:
        st = target.stat()
        meta = f"{round(st.st_size / 1024)} KB, {when(st.st_mtime)}"
    except OSError:
        meta = ""
    return {
        "ok": True,
        "kind": "log",
        "path": str(target),
        "meta": meta,
        "compile_errors": compile_errs[-cap:],
        "exceptions": exceptions[-max(5, cap // 2):],
        "stack_frames": stack_frames,
    }


def render(res: dict) -> str:
    if not res.get("ok"):
        return res.get("error") or t("unitylog.none", "?")
    if res.get("kind") == "nunit":
        return render_tests(res["report"])
    c_errs = res.get("compile_errors") or []
    excs = res.get("exceptions") or []
    frames = res.get("stack_frames") or []
    if not c_errs and not excs and not frames:
        return t("unitylog.clean", res["path"])
    L = [f"[dev-kit Unity log] {res['path']} ({res.get('meta') or ''})"]
    if c_errs:
        L.append(f"Compile errors ({len(c_errs)}):")
        L += [f"  - {e}" for e in c_errs]
    if excs:
        L.append(f"Exceptions / warnings ({len(excs)}):")
        L += [f"  - {e}" for e in excs]
    if frames:
        L.append("Crash stack trace:")
        L += [f"  {f}" for f in frames]
    return "\n".join(L)
