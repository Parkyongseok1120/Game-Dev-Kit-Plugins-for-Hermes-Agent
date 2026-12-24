"""Trim long terminal outputs, summarize C++/UBT/MSVC/C# compiler errors, break cross-edit error loops,
and flag API-mismatch hallucinations.

Complements Hermes's built-in tool_output limits (100K head/tail split) and tool_loop_guardrails
(identical-arg call repeat detector) with local-30B-tuned 8K/120-line trimming, compiler root-cause
extraction, and cross-edit recurring-error detection.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path

from . import verify
from .gitio import kit_home, state_dir
from .msg import t
from .util import mask_secrets, short

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_API_HALLUCINATION = re.compile(
    r"\b(?:AttributeError|ImportError|ModuleNotFoundError|NoSuchMethodError|NameError)\s*:"
    r"|has no attribute\s+['\"]|cannot import name\s+['\"]"
    r"|no member named\s+['\"]|is not a member of\s+['\"]|no matching member function"
    r"|cannot find symbol\b|Property '[^']+' does not exist on type\b"
    r"|is not a function\b|unexpected keyword argument\b",
    re.IGNORECASE,
)

# Compiler / linker / UBT / UHT / C# root error patterns
_COMPILER_ERR_RE = re.compile(
    r"(?:"
    r"(?:^|\s)[^\s:*?<>|]+\(\d+(?:,\d+)?\)\s*:\s*(?:fatal\s+)?error\s+(?:C|LNK|CS|MSB|NU)\d+\s*:"
    r"|(?:^|\s)(?:error|fatal error)\s+(?:LNK|C|CS)\d+\s*:"
    r"|^\S+\.(?:h|hpp|hh|cpp|cc|cxx|c|cs|inl|rs|go):\d+(?::\d+)?:\s*(?:fatal\s+)?error\s*:"
    r"|^\s*(?:LogCompile|LogUObjectGlobals|UnrealHeaderTool|UnrealBuildTool)[^:\n]*:\s*Error\s*:"
    r"|undefined reference to\s+[`'\"].+"
    r")",
    re.IGNORECASE,
)
_COMPILER_NOISE_RE = re.compile(
    r"(?i)^\s*(?:"
    r"(?:\S+:\d+:\d+:\s*)?note:\s*(?:see reference to|while compiling|see declaration of|candidate function|in instantiation of|required from)"
    r"|In file included from\s+"
    r"|\s*from\s+\S+:\d+[,:]"
    r"|\[\d+/\d+\]\s+(?:Compile|Link|Building|Copying)\s+"
    r")"
)

KEEP_OUTPUTS = 50
KEEP_DAYS = 14
_swept = False
_lock = threading.Lock()
_recent_errors: "OrderedDict[str, tuple[str, int]]" = OrderedDict()  # session_key -> (sig, streak)


def _strip_noise(text: str) -> str:
    text = _ANSI.sub("", text)
    out_lines = []
    for raw in text.splitlines():
        if "\r" in raw:
            parts = [p for p in raw.split("\r") if p.strip()]
            out_lines.append(parts[-1] if parts else "")
        else:
            out_lines.append(raw)
    return "\n".join(out_lines)


def _normalize_sig(line: str) -> str:
    s = line.strip().lower()
    s = re.sub(r"\b0x[0-9a-f]+\b", "<hex>", s)
    s = re.sub(r"\b\d{4,}\b", "<n>", s)
    s = re.sub(r"\s+", " ", s)
    return hashlib.sha1(s[:220].encode("utf-8", "replace")).hexdigest()[:12]


def _track_error(session_key: str, err_line: str | None, returncode) -> int:
    with _lock:
        if not returncode or not err_line:
            _recent_errors.pop(session_key, None)
            return 0
        sig = _normalize_sig(err_line)
        prev = _recent_errors.get(session_key)
        streak = (prev[1] + 1) if (prev and prev[0] == sig) else 1
        _recent_errors[session_key] = (sig, streak)
        _recent_errors.move_to_end(session_key)
        while len(_recent_errors) > 200:
            _recent_errors.popitem(last=False)
        return streak


def _sweep() -> None:
    """Once per run: saved outputs of every project that are older than KEEP_DAYS go away."""
    global _swept
    if _swept:
        return
    _swept = True
    limit = time.time() - KEEP_DAYS * 86400
    for p in kit_home().glob("*/outputs/*.log"):
        try:
            if p.stat().st_mtime < limit:
                p.unlink()
        except OSError:
            continue


def _save_full(text: str, repo: Path | None) -> Path | None:
    try:
        base = (state_dir(repo, make=True) if repo is not None else (kit_home() / "global")) / "outputs"
        base.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        digest = hashlib.sha1(text[:4096].encode("utf-8", "replace")).hexdigest()[:6]
        path = base / f"{stamp}-{digest}.log"
        path.write_text(mask_secrets(text), encoding="utf-8", errors="replace")
        old = sorted(base.glob("*.log"))
        for p in old[:-KEEP_OUTPUTS]:
            p.unlink(missing_ok=True)
        _sweep()
        return path
    except OSError:
        return None


def extract_compiler_errors(lines: list[str], limit: int = 5) -> tuple[list[str], int, int]:
    """Return (top_unique_errors, total_error_count, noise_line_count)."""
    found: list[str] = []
    seen: set[str] = set()
    total_err = 0
    noise = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if _COMPILER_NOISE_RE.search(s):
            noise += 1
            continue
        if len(s) < 2000 and _COMPILER_ERR_RE.search(s) and not verify.NOT_ERROR.search(s):
            total_err += 1
            key = _normalize_sig(s)
            if key not in seen:
                seen.add(key)
                if len(found) < limit:
                    found.append(short(s, 190))
    return found, total_err, noise


def _collapse_compiler_noise(lines: list[str]) -> list[str]:
    """Collapse runs of repetitive template notes / include chains / progress lines."""
    out: list[str] = []
    skipped = 0
    for ln in lines:
        if _COMPILER_NOISE_RE.search(ln):
            skipped += 1
            continue
        if skipped:
            if skipped >= 3:
                out.append(f"... ({skipped} compiler note/progress lines collapsed) ...")
            skipped = 0
        out.append(ln)
    if skipped >= 3:
        out.append(f"... ({skipped} compiler note/progress lines collapsed) ...")
    return out


def _excerpt(lines: list[str], err_idx: int | None) -> str:
    n = len(lines)
    ranges: list[tuple[int, int]] = [(0, min(10, n))]
    if err_idx is not None:
        ranges.append((max(0, err_idx - 5), min(n, err_idx + 25)))
    ranges.append((max(0, n - 25), n))
    ranges.sort()
    merged: list[tuple[int, int]] = []
    for lo, hi in ranges:
        if merged and lo <= merged[-1][1] + 2:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    parts: list[str] = []
    prev_end = 0
    for lo, hi in merged:
        if lo > prev_end:
            parts.append(f"... ({lo - prev_end} lines omitted) ...")
        parts.extend(lines[lo:hi])
        prev_end = hi
    return "\n".join(parts)


def process_output(
    command: str,
    output: str,
    returncode,
    *,
    repo: Path | None = None,
    session_id: str = "",
    cfg: dict | None = None,
) -> str | None:
    """Trim verbose terminal logs, summarize C++/UBT/C# errors, and append loop/API hints."""
    if not isinstance(output, str) or not output:
        return None
    cfg = cfg or {}
    cleaned = _strip_noise(output)
    lines = cleaned.splitlines()
    err_idx = verify.first_error(lines) if returncode else None
    err_line = lines[err_idx] if err_idx is not None else None

    comp_errs, comp_total, comp_noise = extract_compiler_errors(lines) if returncode else ([], 0, 0)
    if comp_errs and err_line is None:
        err_line = comp_errs[0]

    streak = _track_error(session_id or str(repo or "-"), err_line, returncode)
    notes: list[str] = []
    if streak >= 2 and err_line:
        notes.append(t("trim.loop", streak, short(err_line.strip(), 140)))
    if returncode and _API_HALLUCINATION.search(cleaned):
        notes.append(t("trim.api_hint"))

    trim_on = str(cfg.get("output_trim") or "on").strip().lower() != "off"
    max_chars = int(cfg.get("output_trim_chars") or 8000)
    max_lines = int(cfg.get("output_trim_lines") or 120)
    should_trim = trim_on and (len(cleaned) > max_chars or len(lines) > max_lines)

    comp_block = ""
    if comp_errs and (should_trim or comp_noise >= 6 or len(lines) >= 25):
        comp_lines = [t("trim.compile_head", len(comp_errs), comp_total, comp_noise)]
        comp_lines.extend(f"  - {e}" for e in comp_errs)
        comp_block = "\n".join(comp_lines)

    if should_trim:
        saved = _save_full(output, repo)
        kb = max(1, round(len(output.encode("utf-8", "replace")) / 1024))
        head = t("trim.head", len(lines), kb, str(saved) if saved else "(not saved)")
        compact_lines = _collapse_compiler_noise(lines) if comp_errs else lines
        c_err_idx = verify.first_error(compact_lines) if returncode else None
        body = _excerpt(compact_lines, c_err_idx)
        parts = [head]
        if comp_block:
            parts.append(comp_block)
        elif err_idx is not None:
            parts.append(t("verify.annotate", err_idx + 1, len(lines), short(lines[err_idx].strip(), 160)))
        parts.append(body)
        if notes:
            parts.append("\n".join(notes))
        return "\n".join(parts)

    if comp_block or notes:
        prefix = verify.annotate_output(command, output, returncode)
        base_out = prefix if prefix is not None else output
        head_bits = [comp_block] if comp_block else []
        tail_bits = notes
        out_str = ("\n".join(head_bits) + "\n\n" + base_out) if head_bits else base_out
        if tail_bits:
            out_str = out_str + "\n\n" + "\n".join(tail_bits)
        return out_str

    return verify.annotate_output(command, output, returncode)
