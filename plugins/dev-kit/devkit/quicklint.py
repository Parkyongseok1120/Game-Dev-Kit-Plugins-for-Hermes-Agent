"""Ultra-fast (<10ms) post-edit syntax checks for game-dev & Windows files NOT linted by Hermes.

Hermes already lints .py, .json, .yaml/.yml, .toml, .js, .ts, .go, .rs (+ LSP) inside write_file/patch.
This module covers only the remaining high-value extensions:
  - .uproject / .uplugin  (JSON parse check — a stray comma breaks Unreal project loading)
  - .h / .hpp / .hh / .hxx / .inl / .cpp / .cc / .cxx / .c / .cs / .gd
      (lexer-aware bracket balance + unclosed Unreal reflection macro parens, no compiler needed)
  - .ps1                  (PowerShell AST parser on Windows)

Silent when valid (0 tokens added).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from .gitio import NO_WINDOW
from .msg import t

MAX_BYTES = 2 * 1024 * 1024  # 2 MiB
_JSON_GAME_EXTS = frozenset({".uproject", ".uplugin"})
_C_LIKE_EXTS = frozenset({".h", ".hpp", ".hh", ".hxx", ".inl", ".cpp", ".cc", ".cxx", ".c", ".cs"})
_GD_EXTS = frozenset({".gd"})
_UE_MACRO_RE = re.compile(r"\b(UCLASS|USTRUCT|UENUM|UPROPERTY|UFUNCTION|UINTERFACE)\s*\(")


def _check_json_file(p: Path) -> str | None:
    try:
        json.loads(p.read_text(encoding="utf-8-sig"))
        return None
    except json.JSONDecodeError as exc:
        return f"{p.name}:{exc.lineno}:{exc.colno}: {exc.msg}"
    except OSError:
        return None


def _check_c_like(p: Path) -> str | None:
    """Fast lexer-aware bracket balance check for C/C++/C#, plus unclosed Unreal macro parens."""
    try:
        src = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None

    is_cs = p.suffix.lower() == ".cs"
    n = len(src)
    i = 0
    line = 1
    stack: list[tuple[str, int]] = []
    match = {")": "(", "}": "{", "]": "["}
    expected = {"(": ")", "{": "}", "[": "]"}

    while i < n:
        ch = src[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        # Line comment //
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            nl = src.find("\n", i + 2)
            if nl < 0:
                break
            i = nl + 1
            line += 1
            continue
        # Block comment /* ... */
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            if end < 0:
                return f"{p.name}:{line}: unclosed block comment '/*'"
            line += src.count("\n", i + 2, end)
            i = end + 2
            continue
        # C++ raw string literal: R"delim(...)delim"
        if not is_cs and ch == "R" and i + 1 < n and src[i + 1] == '"':
            open_p = src.find("(", i + 2)
            if open_p > 0 and open_p - (i + 2) <= 16:
                delim = src[i + 2:open_p]
                if not any(c in delim for c in " \t\r\n()\\"):
                    close_seq = f"){delim}\""
                    end = src.find(close_seq, open_p + 1)
                    if end < 0:
                        return f"{p.name}:{line}: unclosed C++ raw string literal"
                    line += src.count("\n", i, end + len(close_seq))
                    i = end + len(close_seq)
                    continue
        # C# verbatim string @"..." (or $@"..." / @$"...")
        if is_cs and ch == "@" and i + 1 < n and src[i + 1] == '"':
            j = i + 2
            while j < n:
                if src[j] == "\n":
                    line += 1
                elif src[j] == '"':
                    if j + 1 < n and src[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            i = j
            continue
        # Standard string or char literal
        if ch in ('"', "'"):
            quote = ch
            j = i + 1
            while j < n:
                c = src[j]
                if c == "\\":
                    j += 2
                    continue
                if c == "\n":
                    line += 1
                    j += 1
                    break
                if c == quote:
                    j += 1
                    break
                j += 1
            i = j
            continue
        if ch in "({[":
            stack.append((ch, line))
        elif ch in ")}]":
            if not stack:
                return f"{p.name}:{line}: unexpected '{ch}'"
            top_ch, top_line = stack.pop()
            if top_ch != match[ch]:
                return f"{p.name}:{line}: mismatched '{ch}' (expected '{expected[top_ch]}' for line {top_line})"
        i += 1

    if stack:
        top_ch, top_line = stack[-1]
        # Give a sharper message when the unclosed paren belongs to an Unreal reflection macro.
        if top_ch == "(":
            lines = src.splitlines()
            if 1 <= top_line <= len(lines):
                m = _UE_MACRO_RE.search(lines[top_line - 1])
                if m:
                    return f"{p.name}:{top_line}: unclosed {m.group(1)}(...)"
        return f"{p.name}:{top_line}: unclosed '{top_ch}'"
    return None


def _check_gdscript(p: Path) -> str | None:
    """Fast bracket balance check for GDScript (.gd), skipping # comments and quoted strings."""
    try:
        src = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None

    n = len(src)
    i = 0
    line = 1
    stack: list[tuple[str, int]] = []
    match = {")": "(", "}": "{", "]": "["}
    expected = {"(": ")", "{": "}", "[": "]"}

    while i < n:
        ch = src[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch == "#":
            nl = src.find("\n", i + 1)
            if nl < 0:
                break
            i = nl + 1
            line += 1
            continue
        if ch in ('"', "'"):
            if src[i:i + 3] == ch * 3:
                end = src.find(ch * 3, i + 3)
                if end < 0:
                    return f"{p.name}:{line}: unclosed triple-quoted string"
                line += src.count("\n", i + 3, end)
                i = end + 3
                continue
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "\n":
                    line += 1
                    j += 1
                    break
                if src[j] == ch:
                    j += 1
                    break
                j += 1
            i = j
            continue
        if ch in "({[":
            stack.append((ch, line))
        elif ch in ")}]":
            if not stack:
                return f"{p.name}:{line}: unexpected '{ch}'"
            top_ch, top_line = stack.pop()
            if top_ch != match[ch]:
                return f"{p.name}:{line}: mismatched '{ch}' (expected '{expected[top_ch]}' for line {top_line})"
        i += 1

    if stack:
        top_ch, top_line = stack[-1]
        return f"{p.name}:{top_line}: unclosed '{top_ch}'"
    return None


def _check_ps1(p: Path) -> str | None:
    if os.name != "nt":
        return None
    escaped = str(p).replace("'", "''")
    script = (
        "$e = $null; $t = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{escaped}', [ref]$t, [ref]$e); "
        "if ($e -and $e.Count -gt 0) { "
        "  $e | Select-Object -First 3 | ForEach-Object { "
        "    Write-Output ($_.Extent.StartLineNumber.ToString() + ':' + $_.Message) "
        "  }; exit 1 "
        "}"
    )
    try:
        cp = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=3.0, creationflags=NO_WINDOW,
        )
        if cp.returncode != 0 and (cp.stdout or "").strip():
            first = (cp.stdout or "").strip().splitlines()[:2]
            return "; ".join(f"{p.name}:{line}" for line in first)
    except Exception:
        pass
    return None


def check_file(path: str | Path, cfg: dict | None = None) -> str | None:
    """Return a short warning string on syntax error, or None when clean / unsupported."""
    cfg = cfg or {}
    if str(cfg.get("quicklint") or "on").strip().lower() == "off":
        return None
    try:
        p = Path(path).expanduser().resolve()
        if not p.is_file() or p.stat().st_size > MAX_BYTES:
            return None
    except OSError:
        return None

    ext = p.suffix.lower()
    err = None
    if ext in _JSON_GAME_EXTS:
        err = _check_json_file(p)
    elif ext in _C_LIKE_EXTS:
        err = _check_c_like(p)
    elif ext in _GD_EXTS:
        err = _check_gdscript(p)
    elif ext == ".ps1":
        err = _check_ps1(p)
    if not err:
        return None
    return t("quicklint.err", err)
