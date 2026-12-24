"""Compact Unreal Engine crash & log extractor (ue_log_tail tool and /dev crash).

Reads only the tail of huge Saved/Logs/*.log files (up to 512 KiB) and the newest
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
    "KERNEL32", "ntdll", "ucrtbase", "VCRUNTIME",
)


def find_ue_project_root(folder: str | Path) -> Path | None:
    """Walk upward from folder to locate a directory containing a .uproject file."""
    try:
        cur = Path(native_path(folder)).resolve()
    except (OSError, ValueError):
        return None
    if cur.is_file():
        cur = cur.parent
    for _ in range(8):
        try:
            if any(p.suffix.lower() == ".uproject" for p in cur.iterdir() if p.is_file()):
                return cur
        except OSError:
            return None
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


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
    lines = _read_tail_lines(log_path)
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
    data = summarize(target, max_lines=max(5, min(60, getattr(args, "lines", 25) or 25)))
    say(render(data))
    return 0
