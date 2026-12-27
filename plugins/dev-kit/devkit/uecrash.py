"""Compact Unreal Engine crash & log extractor (ue_log_tail tool and /dev crash), and which automation tests failed
and why (also used for the output of a terminal command and by `verify`).

Reads only the tail of huge Saved/Logs/*.log files (up to 512 KiB, 8 MiB for test results) and the newest
Saved/Crashes/*/CrashContext.runtime-xml so a 50+ MB Unreal log never explodes a local model's context.
"""
from __future__ import annotations

import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from .msg import t
from .util import Fail, decode, native_path, say, short, span, when

TAIL_BYTES = 512 * 1024  # 512 KiB max read from the end of a log file
TEST_TAIL_BYTES = 8 * 1024 * 1024  # results of a test run are spread over the whole log
_FATAL_RE = re.compile(
    r"(?i)\b(?:Fatal error|Assertion failed|Ensure condition failed|Unhandled Exception|"
    r"EXCEPTION_ACCESS_VIOLATION|Critical error|LogWindows:\s*Error)\b|^\S*Log\w+:\s*Fatal:"
)
_ERROR_RE = re.compile(r"\bLog\w+:\s*Error:|\berror [A-Z]{1,3}\d{3,5}\b")      # LogTemp: Error:, LogScript: Error: ...
_STAMP = re.compile(r"^(?:\[[^\]]*\])+\s*")                                     # [2026.01.01-10.00.00:000][ 12]
_ENGINE_FRAME_PREFIXES = (
    "UnrealEditor_Core", "UnrealEditor_CoreUObject", "UnrealEditor_Engine",
    "UnrealEditor_ApplicationCore", "UnrealEditor_Slate", "UnrealEditor_RenderCore",
    "UnrealEditor_RHI", "UnrealEditor_D3D12RHI", "UnrealEditor_Projects",
    "UnrealGame_Core", "UnrealGame_CoreUObject", "UnrealGame_Engine",
    "UE4Editor_Core", "UE4Editor_CoreUObject", "UE4Editor_Engine",
    "libUnrealEditor", "libUnrealGame", "libsystem_", "libc.so", "libpthread", "dyld",
    "KERNEL32", "ntdll", "ucrtbase", "VCRUNTIME",
)


# ------------------------------------------------------------------ automation tests
# Written by the engine (AutomationControllerManager.cpp): "Test Started. Name={} Path={}", then "Test Completed.
# Result={} Name={} Path={}", then the messages of that test between "BeginEvents: <path>" and "EndEvents: <path>".
_GREP_NO = re.compile(r"^(?:\S+?:)?\d+[:-](?=\s*(?:\[\d{4}\.|Log[A-Z]))")          # the line numbers of grep -n
_T_START = re.compile(r"^LogAutomationController:.*?Test Started\. Name=\{(.*?)\} Path=\{(.*?)\}")
_T_DONE = re.compile(r"^LogAutomationController:.*?Test Completed\. Result=\{(\w+)\} Name=\{(.*?)\} Path=\{(.*?)\}")
_T_EVENTS = re.compile(r"^LogAutomationController:(?: \w+:)? (Begin|End)Events: (.+?)\s*$")
_T_ERROR = re.compile(r"^LogAutomationController: Error: (.+)$")
_T_FOUND = re.compile(r"^LogAutomationCommandLine:.*?(?:Found (\d+) automation tests based on '(.*)'|Running (\d+) Automation Tests)")     # before the first one
_UE_CAT = re.compile(r"^(Log\w+): (?:(?:Error|Fatal|Warning|Display): )?(.*)$")
_CRASH = re.compile(r"^(?:Log\w+: (?:Error|Fatal): )?(?:appError called: )?((?:Assertion failed|Fatal error|Unhandled Exception)\b.*)$")
_ENSURE = re.compile(r"^(?:Log\w+: (?:Error|Warning): )?(Ensure condition failed: .*)$")
_WHERE = re.compile(r"\s*\[File:\s*(?:[^\]]*[\\/])?([^\\/\]]+)\]\s*\[Line:\s*(\d+)\s*\]\s*")
_TEST_FILE = re.compile(r"\[(?:[^\]]*[\\/])([^\\/\]]+\(\d+\))\]")


def _brief(text: str, limit: int = 300) -> str:
    """The message with the file's name in place of its whole path: [File:D:\\build\\...\\X.cpp] [Line: 3] -> [X.cpp:3]."""
    text = _WHERE.sub(lambda m: " [%s:%s] " % m.groups(), text)
    return short(_TEST_FILE.sub(lambda m: "[%s]" % m.group(1), text).strip(), limit)


def test_report(lines: list, ended: bool = True) -> dict | None:
    """Which automation tests failed and why, from the lines of a log or of a command's output. None when they hold no
    failed test, no crash and no failed ensure. ended: the program is no longer running, so that a test without a
    result did not finish. "found": how many tests the engine was about to run, None when that line is not among them (a part
    of a log, from sed, tail or grep)."""
    state: dict = {}                               # path -> "run" | "ok" | "fail"
    errors: dict = {}                              # path -> [message]
    crashes: list = []                             # [text, the test that was running]
    ensures: dict = {}                             # text -> None, in order
    running = events = None
    found: dict = {}                               # what was asked for -> number of tests
    clean = [_STAMP.sub("", _GREP_NO.sub("", ln)) for ln in lines]

    def reason(i: int, text: str) -> str:
        """The engine writes the message of a check on the line after it, in the same category."""
        cat = _UE_CAT.match(clean[i])
        for nxt in clean[i + 1:i + 3]:
            m = _UE_CAT.match(nxt)
            if m and cat and m.group(1) == cat.group(1) and m.group(2).strip():
                more = m.group(2).strip()
                if not re.match(r"(?i)(?:\[callstack\]|stack:|===|handled ensure|error reporting|assertion failed|appError)", more):
                    return _brief(text) + " - " + _brief(more, 200)
                break
        return _brief(text)

    for i, ln in enumerate(clean):
        if len(ln) > 4000:
            ln = ln[:4000]
        if ln.startswith("LogAutomationController:"):
            m = _T_START.match(ln)
            if m:
                running = m.group(2) or m.group(1)
                state.setdefault(running, "run")
                continue
            m = _T_DONE.match(ln)
            if m:
                path = m.group(3) or m.group(2)
                word = m.group(1).lower()
                state[path] = "fail" if word.startswith("fail") else "ok" if word.startswith(("succ", "pass")) else "skip"
                running = None
                events = path if state[path] == "fail" else None
                continue
            m = _T_EVENTS.match(ln)
            if m:
                events = m.group(2) if m.group(1) == "Begin" else None
                continue
            m = _T_ERROR.match(ln)
            if m and events:
                errors.setdefault(events, []).append(m.group(1))
                continue
        m = _T_FOUND.match(ln) if ln.startswith("LogAutomationCommandLine:") else None
        if m:
            found[m.group(2) or ""] = int(m.group(1) or m.group(3))
        m = _CRASH.match(ln)
        if m and (ln.startswith("Log") or "[File:" in ln):
            crashes.append([reason(i, m.group(1)), running])
            continue
        m = _ENSURE.match(ln)
        if m:
            ensures.setdefault(reason(i, m.group(1)[len("Ensure condition failed: "):]))
    failed = [p for p, s in state.items() if s == "fail"]
    crashed = {test for _, test in crashes if test and state.get(test) == "run"}
    still = [p for p, s in state.items() if s == "run" and (ended or p in crashed)]
    # the same crash is written several times: the text with the reason first, then without
    seen: dict = {}
    for text, test in crashes:
        key = text.split(" - ")[0]
        if key not in seen or len(text) > len(seen[key][0]):
            seen[key] = [text, test if test in crashed else seen.get(key, [0, None])[1]]
    if not failed and not seen and not ensures and not (still and any(s == "ok" for s in state.values())):
        return None
    return {"passed": sum(1 for s in state.values() if s == "ok"),
            "failed": [{"test": p, "errors": list(dict.fromkeys(_brief(e) for e in errors.get(p, ())))[:20]} for p in failed[:50]],
            "open": [{"test": p, "crash": p in crashed} for p in still],
            "crashes": list(seen.values()), "ensures": list(ensures), "tests": len(state),
            "found": sum(found.values()) if found else None}


def render_tests(rep: dict, max_tests: int = 12) -> str:
    """A few lines: every failed test with its first messages, the test during which the editor crashed, ensures."""
    L = [t("uetest.head", rep["passed"], len(rep["failed"]), len(rep["open"])) if rep["tests"] else t("uetest.head.notests")]
    found = rep.get("found")
    if rep["tests"] and "found" in rep and (found is None or found > rep["tests"]):       # never let the numbers of a part pass for the whole run
        L[0] += " " + (t("uetest.part") if found is None else t("uetest.part.of", found, rep["tests"]))
    for item in rep["failed"][:max_tests]:
        L.append(t("uetest.failed", item["test"]))
        L += ["      " + e for e in item["errors"][:3]] or [t("uetest.noreason")]
        if len(item["errors"]) > 3:
            L.append(t("uetest.more.err", len(item["errors"]) - 3))
    if len(rep["failed"]) > max_tests:
        L.append(t("uetest.more", len(rep["failed"]) - max_tests))
    told = set()
    for item in rep["open"][:max_tests]:
        L.append(t("uetest.open.crash" if item["crash"] else "uetest.open", item["test"]))
        for i, (text, test) in enumerate(rep["crashes"]):
            if test == item["test"]:
                told.add(i)
                L.append("      " + text)
    L += [t("uetest.fatal", text) for i, (text, _) in enumerate(rep["crashes"]) if i not in told][:3]
    L += [t("uetest.ensure", e) for e in rep["ensures"][:3]]
    return "\n".join(L)


_UE_SCAN_SKIP = frozenset({
    "saved", "intermediate", "binaries", "content", "deriveddatacache",
    "node_modules", ".git", ".vs", ".idea", "__pycache__",
})


def find_ue_project_root(folder: str | Path) -> Path | None:
    """Locate an Unreal project directory containing a .uproject file (upward 8 levels, then 1-2 subfolders down)."""
    try:
        start = Path(native_path(folder)).resolve()
    except (OSError, ValueError):
        return None
    if start.is_file():
        start = start.parent
    cur = start
    for _ in range(8):
        try:
            if any(p.suffix.lower() == ".uproject" for p in cur.iterdir() if p.is_file()):
                return cur
        except OSError:
            return None
        if cur.parent == cur:
            break
        cur = cur.parent
    # Subfolder Unreal repo layout (e.g. <Repo>/Game/MyGame.uproject) — consistent with profiles/unreal.py
    found: list[Path] = []
    try:
        for child in sorted(start.iterdir()):
            if not child.is_dir() or child.name.startswith(".") or child.name.lower() in _UE_SCAN_SKIP:
                continue
            if any(p.suffix.lower() == ".uproject" for p in child.iterdir() if p.is_file()):
                found.append(child)
                continue
            for grand in sorted(child.iterdir()):
                if not grand.is_dir() or grand.name.startswith(".") or grand.name.lower() in _UE_SCAN_SKIP:
                    continue
                if any(p.suffix.lower() == ".uproject" for p in grand.iterdir() if p.is_file()):
                    found.append(grand)
    except OSError:
        return None
    return found[0] if len(found) == 1 else None


def _read_tail_lines(path: Path, max_bytes: int = TAIL_BYTES) -> list[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            bom = f.read(2)
            wide = {b"\xff\xfe": "utf-16-le", b"\xfe\xff": "utf-16-be"}.get(bom)
            at = max(0, size - max_bytes)
            f.seek(at - at % 2 if wide else at)
            raw = f.read()
        if wide:
            text = raw.decode(wide, errors="replace").lstrip("\ufeff")
        else:
            text = raw.decode("utf-8", errors="replace") if at else decode(raw)
        lines = text.splitlines()
        return lines[1:] if at else lines            # after a seek the first line is a part of one
    except OSError:
        return []


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _parse_crash_xml(xml_path: Path) -> dict | None:
    try:
        tree = ET.parse(xml_path)
        root = tree.getroot()
    except (OSError, ET.ParseError):
        return None

    def get_text(tag: str) -> str:
        el = root.find(f".//{tag}")
        return (el.text or "").strip() if el is not None else ""

    err_msg = get_text("ErrorMessage")
    crash_type = get_text("CrashType")
    build_ver = get_text("BuildVersion")
    callstack_raw = get_text("CallStack") or get_text("PortableCallStack")

    frames = [ln.strip() for ln in callstack_raw.splitlines() if ln.strip()]
    # Prioritize project-module frames first, then leading frames
    proj_frames = [f for f in frames if not any(f.startswith(pfx) for pfx in _ENGINE_FRAME_PREFIXES)]
    picked: list[str] = []
    for f in frames[:6]:
        if f not in picked:
            picked.append(f)
    for f in proj_frames[:6]:
        if f not in picked:
            picked.append(f)

    return {
        "file": str(xml_path),
        "time": _mtime(xml_path),
        "crash_type": crash_type,
        "build_version": build_ver,
        "error_message": short(err_msg.replace("\r", " ").replace("\n", " | "), 320),
        "frames": [short(f, 160) for f in picked[:12]],
        "total_frames": len(frames),
    }


def _find_latest_crash(saved_dir: Path) -> Path | None:
    crashes_dir = saved_dir / "Crashes"
    if not crashes_dir.is_dir():
        return None
    cands: list[tuple[float, Path]] = []
    try:
        for d in crashes_dir.iterdir():
            if not d.is_dir():
                continue
            xml = d / "CrashContext.runtime-xml"
            if xml.is_file():
                try:
                    cands.append((xml.stat().st_mtime, xml))
                except OSError:
                    continue
    except OSError:
        return None
    if not cands:
        return None
    cands.sort(key=lambda x: x[0], reverse=True)
    return cands[0][1]


def _find_latest_log(saved_dir: Path, project: str = "") -> Path | None:
    """The project's own newest log. Saved/Logs also holds logs of other programs (cef3.log of the web browser)."""
    logs_dir = saved_dir / "Logs"
    if not logs_dir.is_dir():
        return None
    primary: list[tuple[float, Path]] = []
    backups: list[tuple[float, Path]] = []
    try:
        for p in logs_dir.iterdir():
            if not p.is_file() or p.suffix.lower() != ".log":
                continue
            try:
                mt = p.stat().st_mtime
            except OSError:
                continue
            if "-backup-" in p.name.lower():
                backups.append((mt, p))
            else:
                primary.append((mt, p))
    except OSError:
        return None
    stem = project.lower()
    own = [(mt, p) for mt, p in primary if stem and re.fullmatch(re.escape(stem) + r"(?:_\d+)?\.log", p.name.lower())]
    known = [(mt, p) for mt, p in primary if not re.match(r"(?i)cef\d*\b|ushell|trace", p.name)]
    pool = own or known or backups or primary
    if not pool:
        return None
    pool.sort(key=lambda x: x[0], reverse=True)
    return pool[0][1]


def summarize(folder: str | Path, *, max_lines: int = 25) -> dict:
    """Inspect Saved/Crashes and Saved/Logs under an Unreal project folder."""
    try:
        p = Path(native_path(folder)).resolve()
    except (OSError, ValueError):
        raise Fail(t("uecrash.noproject", str(folder)))
    # a file named by the caller is the one to read, also when it lies inside a project
    if p.is_file() and p.suffix.lower() == ".log":
        return _summarize_single_log(p, max_lines=max_lines)
    if p.is_file() and p.name.lower().endswith("runtime-xml"):
        c = _parse_crash_xml(p)
        if c is None:
            raise Fail(t("uecrash.badxml", str(p)))
        return {"ok": True, "project": str(p.parent), "crash": c, "log": None}
    root = find_ue_project_root(p)
    if root is not None:
        saved = root / "Saved"
    elif (p / "Logs").is_dir() or (p / "Crashes").is_dir():
        root, saved = p.parent, p                      # a Saved folder on its own
    else:
        raise Fail(t("uecrash.noproject", str(p)))
    stem = next((f.stem for f in sorted(root.glob("*.uproject"))), "")
    crash_xml = _find_latest_crash(saved)
    log_path = _find_latest_log(saved, stem)
    crash = _parse_crash_xml(crash_xml) if crash_xml else None
    log_info = _extract_log_highlights(log_path, max_lines=max_lines) if log_path else None
    if crash and log_info:
        crash["before_log"] = bool(crash["time"] and log_info["time"] and crash["time"] < log_info["time"] - 600)
    return {
        "ok": True,
        "project": str(root),
        "crash": crash,
        "log": log_info,
    }


def _extract_log_highlights(log_path: Path, max_lines: int = 25) -> dict:
    lines = _read_tail_lines(log_path, TEST_TAIL_BYTES)
    tests = test_report(lines)
    used = 0
    for at in range(len(lines) - 1, -1, -1):           # the error lines come from the last 512 KiB only
        used += len(lines[at]) + 1
        if used > TAIL_BYTES:
            lines = lines[at + 1:]
            break
    # Which lines to show when there are more than fit: the last fatal ones first (that is what ended the run), then the
    # first errors (often the cause), then the newest. Shown in the order of the log.
    fatal, errors, seen = [], [], set()
    for idx, ln in enumerate(lines):
        kind = fatal if _FATAL_RE.search(_STAMP.sub("", ln)) else errors if _ERROR_RE.search(ln) else None
        if kind is None:
            continue
        key = _STAMP.sub("", ln.strip())
        if key not in seen:
            seen.add(key)
            kind.append(idx)
    keep: dict = {}

    def add(idx, follow):
        for k in range(idx, min(len(lines), idx + 1 + follow)):   # up to 2 following lines: callstack, context
            if lines[k].strip() and k not in keep and len(keep) < max_lines:
                keep[k] = short(lines[k].strip(), 180)
    for idx in reversed(fatal):
        add(idx, 2)
    for idx in errors[:3]:
        add(idx, 0)
    for idx in reversed(errors[3:]):
        add(idx, 0)
    hits = [keep[k] for k in sorted(keep)]
    missed = len([i for i in fatal + errors if i not in keep])
    tail = [short(ln.strip(), 180) for ln in lines[-8:] if ln.strip()]
    try:
        st = log_path.stat()
        size_kb, mtime = max(1, round(st.st_size / 1024)), st.st_mtime
    except OSError:
        size_kb, mtime = 0, 0.0
    return {
        "file": str(log_path),
        "size_kb": size_kb,
        "time": mtime,
        "errors": hits,
        "more_errors": missed,
        "tail": tail,
        "tests": tests if tests and tests["tests"] else None,
    }


def _summarize_single_log(log_path: Path, max_lines: int = 25) -> dict:
    return {
        "ok": True,
        "project": str(log_path.parent),
        "crash": None,
        "log": _extract_log_highlights(log_path, max_lines=max_lines),
    }


def _when(item: dict) -> str:
    at = item.get("time")
    return " " + t("uecrash.when", when(at), span(time.time() - at)) if at else ""


def render(data: dict) -> str:
    lines: list[str] = [t("uecrash.head", data.get("project") or "?")]
    crash = data.get("crash")
    log = data.get("log")
    if not crash and not log:
        lines.append(t("uecrash.empty"))
        return "\n".join(lines)

    if crash:
        lines.append(t("uecrash.crash_file", crash["file"]) + _when(crash))
        if crash.get("before_log"):
            lines.append(t("uecrash.old"))
        if crash.get("crash_type") or crash.get("build_version"):
            lines.append(f"  type={crash.get('crash_type') or '?'}  build={crash.get('build_version') or '?'}")
        if crash.get("error_message"):
            lines.append(f"  error: {crash['error_message']}")
        if crash.get("frames"):
            lines.append(t("uecrash.frames", len(crash["frames"]), crash.get("total_frames", len(crash["frames"]))))
            for f in crash["frames"]:
                lines.append(f"    {f}")

    if log:
        lines.append(t("uecrash.log_file", log["file"], log.get("size_kb", 0)) + _when(log))
        if log.get("tests"):
            lines += ["  " + ln for ln in render_tests(log["tests"]).splitlines()]
        if log.get("errors"):
            lines.append(t("uecrash.log_errors", len(log["errors"])))
            for e in log["errors"]:
                lines.append(f"    {e}")
            if log.get("more_errors"):
                lines.append(t("uecrash.more", log["more_errors"]))
        elif log.get("tail"):
            lines.append(t("uecrash.log_tail"))
            for ln in log["tail"]:
                lines.append(f"    {ln}")
    return "\n".join(lines)


def add_parser(sub) -> None:
    p = sub.add_parser("crash", help="extract fatal errors and callstacks from Unreal Saved/Logs and Saved/Crashes")
    p.add_argument("target", nargs="?", default="", help="project folder or log file (default: --repo)")
    p.add_argument("--repo", default=".", help="repository or project folder")
    p.add_argument("--lines", type=int, default=25, help="maximum error lines to show")


def run(args) -> int:
    target = (getattr(args, "target", "") or "").strip() or getattr(args, "repo", ".")
    max_lines = max(5, min(60, getattr(args, "lines", 25) or 25))
    if find_ue_project_root(target) is None:
        from . import unitylog
        from .profiles import unity as unity_prof
        p = Path(native_path(target))
        if p.is_dir() and unity_prof.find_project_dir(p) is not None:
            say(unitylog.render(unitylog.extract(None, max_lines=max_lines)))
            return 0
    data = summarize(target, max_lines=max_lines)
    say(render(data))
    return 0
