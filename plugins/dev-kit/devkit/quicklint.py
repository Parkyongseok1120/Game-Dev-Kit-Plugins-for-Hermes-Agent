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
from .util import decode, native_path

MAX_BYTES = 2 * 1024 * 1024  # 2 MiB
_JSON_GAME_EXTS = frozenset({".uproject", ".uplugin"})
_C_LIKE_EXTS = frozenset({".h", ".hpp", ".hh", ".hxx", ".inl", ".cpp", ".cc", ".cxx", ".c", ".cs"})
_GD_EXTS = frozenset({".gd"})
_UE_MACRO_RE = re.compile(r"\b(UCLASS|USTRUCT|UENUM|UPROPERTY|UFUNCTION|UINTERFACE)\s*\(")


def _check_json_file(p: Path) -> str | None:
    try:
        raw = p.read_bytes()
        if not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                return f"{p.name}:{raw.count(bytes([10]), 0, exc.start) + 1}: not saved as UTF-8 (Unreal shows this text broken)"
        json.loads(decode(raw))
        return None
    except json.JSONDecodeError as exc:
        return f"{p.name}:{exc.lineno}:{exc.colno}: {exc.msg}"
    except (OSError, RecursionError):
        return None


_DIRECTIVE = re.compile(r"[ \t]*#[ \t]*(\w*)")
_NUMBER = re.compile(r"(?<![\w])[0-9][0-9A-Za-z_.']*$")


def _end_of_directive(src: str, i: int) -> int:
    """The end of a preprocessor line, lines continued with a backslash included. Its text is no code: `#error don't`,
    `#define BEGIN {`."""
    while True:
        nl = src.find("\n", i)
        if nl < 0:
            return len(src)
        if src[nl - 1:nl] != "\\":
            return nl
        i = nl + 1


def _skip_branch(src: str, i: int) -> int:
    """From inside a branch that is not compiled (`#if 0`): the start of the #else, #elif or #endif that ends it."""
    depth = 0
    while i < len(src):
        nl = src.find("\n", i)
        nl = len(src) if nl < 0 else nl
        m = _DIRECTIVE.match(src, i, nl)
        if m:
            word = m.group(1)
            if word in ("if", "ifdef", "ifndef"):
                depth += 1
            elif depth == 0 and word in ("else", "elif", "elifdef", "elifndef", "endif"):
                return i
            elif word == "endif":
                depth -= 1
        i = nl + 1
    return len(src)


def _cs_string(src: str, i: int) -> int:
    """The end of the C# string that starts at i with any of $ @ in front, holes `{...}` with their own strings included."""
    n, dollars, verbatim = len(src), 0, False
    while src[i] in "$@":
        dollars += src[i] == "$"
        verbatim = verbatim or src[i] == "@"
        i += 1
    quotes = 0
    while i + quotes < n and src[i + quotes] == '"':
        quotes += 1
    if quotes >= 3 and not verbatim:                       # raw string: ends at as many quotes
        end = src.find('"' * quotes, i + quotes)
        if end < 0:
            return n
        end += quotes
        while end < n and src[end] == '"':
            end += 1
        return end
    i += 1
    while i < n:
        c = src[i]
        if c == "\\" and not verbatim:
            i += 2
        elif c == '"':
            if verbatim and src[i + 1:i + 2] == '"':
                i += 2
                continue
            return i + 1
        elif c == "\n" and not verbatim:
            return i
        elif dollars and c == "{":
            if src[i + 1:i + 2] == "{":
                i += 2
                continue
            i = _cs_hole(src, i + 1, verbatim)
        else:
            i += 1
    return n


def _cs_hole(src: str, i: int, verbatim: bool) -> int:
    depth = 0
    while i < len(src):
        c = src[i]
        if c == '"' or c in "$@" and re.match(r'[$@]+"', src[i:i + 4]):
            i = _cs_string(src, i)
            continue
        if c == "'" and (m := re.match(r"'(?:\\.[^'\n]*|[^'\\\n])'", src[i:i + 12])):
            i += m.end()
            continue
        if c == "\n" and not verbatim:
            return i                                       # unclosed: go on with the next line
        if c in "({[":
            depth += 1
        elif c in ")]" or c == "}" and depth:
            depth -= 1
        elif c == "}":
            return i + 1
        i += 1
    return i


def _check_c_like(p: Path) -> str | None:
    """Fast lexer-aware bracket balance check for C/C++/C#, plus unclosed Unreal macro parens."""
    try:
        src = decode(p.read_bytes()).replace("\r\n", "\n")
    except OSError:
        return None

    is_cs = p.suffix.lower() == ".cs"
    n = len(src)
    i = 0
    line = 1
    stack: list[tuple[str, int]] = []
    match = {")": "(", "}": "{", "]": "["}
    expected = {"(": ")", "{": "}", "[": "]"}
    ifs: list[list] = []         # for each open #if: [brackets open before it, brackets open after its first compiled branch, `#if 0` now]
    fresh = True                 # nothing but spaces so far on this line

    while i < n:
        ch = src[i]
        if ch == "\n":
            line += 1
            i += 1
            fresh = True
            continue
        if ch == "#" and fresh:
            word = _DIRECTIVE.match(src, i).group(1)
            end = _end_of_directive(src, i)
            if word in ("if", "ifdef", "ifndef"):
                dead = bool(re.match(r"#[ \t]*if[ \t]+(?:0|false)[ \t]*(?:/[/*].*)?$", src[i:end]))
                ifs.append([list(stack), None, dead])
                if dead:
                    end = max(end, _skip_branch(src, end + 1) - 1)
            elif word in ("else", "elif", "elifdef", "elifndef") and ifs:
                # each branch starts from what was open before the #if; only one of them is compiled
                if ifs[-1][1] is None and not ifs[-1][2]:
                    ifs[-1][1] = list(stack)
                ifs[-1][2] = False
                stack = list(ifs[-1][0])
            elif word == "endif" and ifs:
                first = ifs.pop()[1]
                stack = first if first is not None else stack
            line += src.count("\n", i, end)
            i = end
            continue
        if ch not in " \t\r":
            fresh = False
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
        # C# strings: "...", $"...{x}...", @"...", $@"...", """..."""
        if is_cs and (ch == '"' or ch in "$@" and re.match(r'[$@]+"', src[i:i + 8])):
            j = _cs_string(src, i)
            line += src.count("\n", i, j)
            i = j
            continue
        # C++ digit separator: 1'000'000
        if ch == "'" and not is_cs and src[i + 1:i + 2].isalnum() and _NUMBER.search(src, max(0, i - 40), i):
            i += 1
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
                    break
                if c == quote:
                    j += 1
                    break
                j += 1
            line += src.count("\n", i, j)               # a string continued with a backslash
            i = min(j, n)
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
        src = decode(p.read_bytes()).replace("\r\n", "\n")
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
                    break
                if src[j] == ch:
                    j += 1
                    break
                j += 1
            line += src.count("\n", i, j)
            i = min(j, n)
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
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $e = $null; $t = $null; "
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
            timeout=8.0, creationflags=NO_WINDOW,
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
    if cfg.get("quicklint") is False or str(cfg.get("quicklint") or "on").strip().lower() == "off":
        return None
    try:
        p = Path(native_path(path)).resolve()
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
