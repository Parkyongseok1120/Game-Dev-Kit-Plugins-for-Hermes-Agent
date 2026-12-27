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
_JSON_GAME_EXTS = frozenset({".uproject", ".uplugin", ".asmdef", ".asmref"})
_C_LIKE_EXTS = frozenset({".h", ".hpp", ".hh", ".hxx", ".inl", ".cpp", ".cc", ".cxx", ".c", ".cs"})
_CPP_HEADER_EXTS = frozenset({".h", ".hpp", ".hh", ".hxx"})
_CPP_EXTS = frozenset({".h", ".hpp", ".hh", ".hxx", ".inl", ".cpp", ".cc", ".cxx", ".c"})
_GD_EXTS = frozenset({".gd"})
_UE_MACRO_RE = re.compile(r"\b(UCLASS|USTRUCT|UENUM|UPROPERTY|UFUNCTION|UINTERFACE)\s*\(")
_CPP_SPECIFIERS = re.compile(
    r"\b(?:template|inline|FORCEINLINE|UE_FORCEINLINE_HINT|__forceinline|__inline|static|constexpr|consteval|friend|extern|typedef|using|requires)\b"
)
_CPP_CONTROL = frozenset({
    "if", "for", "while", "switch", "catch", "return", "sizeof", "decltype",
    "alignas", "static_assert", "noexcept", "co_return", "co_await", "co_yield",
})
_LEADING_ATTR = re.compile(
    r"^(?:\s*(?:\[\[[^\]]*\]\]|(?:UCLASS|USTRUCT|UENUM|UINTERFACE|UFUNCTION|UPROPERTY|UE_DEPRECATED|alignas|__declspec)\s*\())"
)
_GETNAME_TOSTRING = re.compile(r"(?:\.|->)\s*GetName\s*\(\s*\)\s*\.\s*ToString\s*\(\s*\)")
_UE_FMT_CALL = re.compile(r"\b(UE_LOG|FString::Printf)\s*\(")
_FSTRING_EXPR = re.compile(
    r"(?:(?:\.|->)\s*(?:GetName|ToString|GetPathName|GetFullName)\s*\(\s*\)|"
    r"(?:^|[^\w*])(?:GetNameSafe|FString::Printf|LexToString)\s*\([^()]*\))$"
)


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


def _scan_cpp_clean(src: str, *, mask_strings: bool, mask_preproc: bool) -> str:
    """Replace C++ comments (and optionally strings and preprocessor directives) with spaces, keeping newlines intact."""
    out: list[str] = []
    n = len(src)
    i = 0
    fresh = True
    while i < n:
        ch = src[i]
        if ch == "\n":
            out.append("\n")
            i += 1
            fresh = True
            continue
        if mask_preproc and ch == "#" and fresh:
            word = _DIRECTIVE.match(src, i).group(1)
            end = _end_of_directive(src, i)
            if word == "if" and re.match(r"#[ \t]*if[ \t]+(?:0|false)[ \t]*(?:/[/*].*)?$", src[i:end]):
                end = max(end, _skip_branch(src, end + 1) - 1)
            out.append("\n" * src.count("\n", i, end) + " ")
            i = end
            fresh = False
            continue
        if ch not in " \t\r":
            fresh = False
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            nl = src.find("\n", i + 2)
            if nl < 0:
                break
            out.append(" ")
            i = nl
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            if end < 0:
                out.append("\n" * src.count("\n", i))
                break
            out.append("\n" * src.count("\n", i, end + 2) + " ")
            i = end + 2
            continue
        if ch == "R" and i + 1 < n and src[i + 1] == '"':
            open_p = src.find("(", i + 2)
            if open_p > 0 and open_p - (i + 2) <= 16:
                delim = src[i + 2:open_p]
                if not any(c in delim for c in " \t\r\n()\\"):
                    close_seq = f"){delim}\""
                    end = src.find(close_seq, open_p + 1)
                    if end >= 0:
                        seg = src[i:end + len(close_seq)]
                        out.append(("\n" * seg.count("\n") + " ") if mask_strings else seg)
                        i = end + len(close_seq)
                        continue
        if ch in ('"', "'"):
            quote = ch
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "\n":
                    break
                if src[j] == quote:
                    j += 1
                    break
                j += 1
            seg = src[i:min(j, n)]
            out.append(("\n" * seg.count("\n") + " ") if mask_strings else seg)
            i = min(j, n)
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_leading_attrs(decl: str) -> str:
    """Strip leading [[...]] attributes and UE reflection/deprecation macro invocations from a declaration header."""
    s = decl.lstrip()
    while True:
        m = _LEADING_ATTR.match(s)
        if not m:
            return s
        if s.startswith("[["):
            s = s[m.end():].lstrip()
            continue
        depth, i = 1, m.end()
        while i < len(s) and depth:
            if s[i] == "(":
                depth += 1
            elif s[i] == ")":
                depth -= 1
            i += 1
        if depth != 0:
            return s
        s = s[i:].lstrip()


def _find_func_params(decl: str) -> tuple[int, int] | None:
    """If decl ends in a C++ function parameter list (...) + optional trailing qualifiers, return (lparen, rparen)."""
    s = decl.rstrip()
    # Strip trailing qualifiers after the closing ')' of parameter list: const, volatile, noexcept(...), -> ret, override, final, &, &&
    s = re.sub(r"\s*->\s*[^;{]+$", "", s).rstrip()
    while True:
        prev = s
        s = re.sub(r"\s*\bnoexcept\s*(?:\([^()]*\))?\s*$", "", s).rstrip()
        s = re.sub(r"\s*(?:\b(?:const|volatile|override|final)\b|&&?|__attribute__\s*\([^()]*\))\s*$", "", s).rstrip()
        if s == prev:
            break
    if not s.endswith(")"):
        return None
    rparen = len(s) - 1
    depth = 1
    i = rparen - 1
    while i >= 0 and depth:
        if s[i] == ")":
            depth += 1
        elif s[i] == "(":
            depth -= 1
        i -= 1
    if depth != 0:
        return None
    return i + 1, rparen


def _has_top_level_char(text: str, target: str) -> bool:
    depth = 0
    for ch in text:
        if ch in "([<":
            depth += 1
        elif ch in ")]>" and depth:
            depth -= 1
        elif ch == target and depth == 0:
            return True
    return False


def _check_header_non_inline(p: Path, masked: str) -> str | None:
    """Warn on non-inline free or namespace function bodies defined in a C++ header (causes LNK2005)."""
    scope_stack: list[str] = []
    paren_depth = 0
    stmt_start = 0
    n = len(masked)
    i = 0
    while i < n:
        ch = masked[i]
        if ch in "([":
            paren_depth += 1
        elif ch in ")]" and paren_depth:
            paren_depth -= 1
        elif paren_depth == 0 and ch == ";":
            stmt_start = i + 1
        elif paren_depth == 0 and ch == "}":
            if scope_stack:
                scope_stack.pop()
            stmt_start = i + 1
        elif paren_depth == 0 and ch == "{":
            raw_decl = masked[stmt_start:i]
            decl = _strip_leading_attrs(raw_decl)
            if re.match(r"^(?:inline\s+)?namespace\s*$", decl):
                scope_stack.append("anon_ns")
            elif re.match(r"^(?:inline\s+)?namespace\b", decl) or re.match(r"^extern\s*$", decl):
                scope_stack.append("ns")
            else:
                params = _find_func_params(decl)
                is_type = bool(
                    re.match(r"^(?:template\s*<[\s\S]*>\s*)?(?:class|struct|union|enum(?:\s+(?:class|struct))?)\b", decl)
                    and params is None
                )
                if is_type:
                    scope_stack.append("type")
                else:
                    if all(s == "ns" for s in scope_stack) and params is not None:
                        lparen, _ = params
                        prefix = decl[:lparen].strip()
                        if (
                            prefix
                            and not _has_top_level_char(prefix, "=")
                            and not _CPP_SPECIFIERS.search(prefix)
                            and not ("::" in prefix and "<" in prefix)
                        ):
                            m = re.search(r"((?:[A-Za-z_]\w*::)*~?[A-Za-z_]\w*)\s*$", prefix)
                            if m:
                                fname = m.group(1)
                                base = fname.split("::")[-1].lstrip("~")
                                ret_type = prefix[:m.start()].strip()
                                if (
                                    ret_type
                                    and base not in _CPP_CONTROL
                                    and not re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", base)
                                ):
                                    offset = raw_decl.rfind(fname)
                                    pos = stmt_start + (offset if offset >= 0 else 0)
                                    line_no = masked.count("\n", 0, pos) + 1
                                    return (
                                        f"{p.name}:{line_no}: non-inline function '{fname}' defined in header "
                                        "(add inline/static or move to .cpp to avoid LNK2005)"
                                    )
                    scope_stack.append("block")
            stmt_start = i + 1
        i += 1
    return None


def _split_call_args(text: str, open_paren: int) -> tuple[list[str], int] | None:
    """Split balanced call arguments starting at open_paren ('('). Returns (args, close_paren) or None."""
    args: list[str] = []
    depth = 1
    cur_start = open_paren + 1
    i = open_paren + 1
    n = len(text)
    while i < n and depth:
        ch = text[i]
        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append(text[cur_start:i].strip())
                return args, i
        elif ch == "," and depth == 1:
            args.append(text[cur_start:i].strip())
            cur_start = i + 1
        i += 1
    return None


def _extract_fmt_string(arg: str) -> str | None:
    """Extract concatenated string literal content from TEXT("...") or "..." format argument."""
    parts = re.findall(r'"((?:\\.|[^"\\])*)"', arg)
    return "".join(parts) if parts else None


_UE_GENERATED_INC = re.compile(r'^\s*#\s*include\s+"[^"\n]+\.generated\.h"')
_UE_ANY_INC = re.compile(r'^\s*#\s*include\s+[<"][^"\n>]+[>"]')
_UE_REFLECT_MACRO = re.compile(r"^[ \t]*(UCLASS|USTRUCT)\s*\(", re.M)
_UE_GEN_BODY = re.compile(r"\bGENERATED_(?:UCLASS_|USTRUCT_|IINTERFACE_)?BODY\s*\(")


def _check_ue_header_rules(p: Path, no_comments: str, masked: str) -> list[str]:
    """Low-false-positive Unreal UHT header checks: *.generated.h last include, missing GENERATED_BODY()."""
    warns: list[str] = []
    # 1. *.generated.h must be the last #include in a UHT header
    if ".generated.h" in no_comments:
        gen_line = 0
        if0_depth = 0
        for idx, ln in enumerate(no_comments.splitlines(), 1):
            s = ln.strip()
            if re.match(r"^#\s*if\s+0\b", s):
                if0_depth += 1
                continue
            if if0_depth:
                if re.match(r"^#\s*if", s):
                    if0_depth += 1
                elif re.match(r"^#\s*endif\b", s):
                    if0_depth -= 1
                continue
            if _UE_GENERATED_INC.match(ln):
                gen_line = idx
            elif gen_line and _UE_ANY_INC.match(ln):
                warns.append(f"{p.name}:{idx}: #include after *.generated.h (line {gen_line}) fails UHT; move *.generated.h to the last #include")
                break

    # 2. UCLASS(...) / USTRUCT(...) definition body must contain GENERATED_BODY()
    if "UCLASS" in masked or "USTRUCT" in masked:
        n = len(masked)
        for m in _UE_REFLECT_MACRO.finditer(masked):
            macro = m.group(1)
            depth, i = 1, m.end()
            while i < n and depth:
                ch = masked[i]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                i += 1
            # Find opening '{' before ';' (skip forward declarations)
            j = i
            brace = -1
            while j < n:
                ch = masked[j]
                if ch == ";":
                    break
                if ch == "{":
                    brace = j
                    break
                j += 1
            if brace < 0:
                continue
            # Scan balanced class/struct body
            bdepth, k = 1, brace + 1
            while k < n and bdepth:
                if masked[k] == "{":
                    bdepth += 1
                elif masked[k] == "}":
                    bdepth -= 1
                k += 1
            body = masked[brace:k]
            if not _UE_GEN_BODY.search(body):
                line_no = masked.count("\n", 0, m.start()) + 1
                warns.append(f"{p.name}:{line_no}: {macro} body is missing GENERATED_BODY()")
                if len(warns) >= 3:
                    break
    return warns


def _check_ue_log_printf(p: Path, no_comments: str, masked: str) -> list[str]:
    """Warn on GetName().ToString() (C2039), UE_LOG missing TEXT(), and un-dereferenced FString/FName passed to %s."""
    warns: list[str] = []
    m_gn = _GETNAME_TOSTRING.search(masked)
    if m_gn:
        line_no = masked.count("\n", 0, m_gn.start()) + 1
        warns.append(f"{p.name}:{line_no}: GetName() already returns FString; remove '.ToString()' (C2039)")
    if "UE_LOG" not in no_comments and "FString::Printf" not in no_comments:
        return warns
    for m in _UE_FMT_CALL.finditer(no_comments):
        parsed = _split_call_args(no_comments, m.end() - 1)
        if not parsed:
            continue
        args, _ = parsed
        is_log = m.group(1) == "UE_LOG"
        fmt_idx = 2 if is_log else 0
        if len(args) <= fmt_idx:
            continue
        fmt_arg = args[fmt_idx].strip()
        if is_log and fmt_arg.startswith('"'):
            line_no = no_comments.count("\n", 0, m.start()) + 1
            warns.append(f"{p.name}:{line_no}: UE_LOG format literal must be wrapped in TEXT(...)")
            if len(warns) >= 3:
                return warns
        if len(args) <= fmt_idx + 1:
            continue
        fmt = _extract_fmt_string(fmt_arg)
        if not fmt or "%s" not in fmt or re.search(r"%[-+ #0-9.]*\*", fmt):
            continue
        specs = [sm.group(1) for sm in re.finditer(r"%(?:%|[-+ #0-9.]*[hlLzjt]*([a-zA-Z]))", fmt) if sm.group(1)]
        for spec, val_arg in zip(specs, args[fmt_idx + 1:]):
            if spec != "s":
                continue
            a = val_arg.strip()
            if not a or a.startswith(("*", 'TEXT(', '"', 'L"', 'u"')) or "?" in a or "GetData(" in a or ".c_str(" in a:
                continue
            bad_expr = bool(_FSTRING_EXPR.search(a))
            is_fname = False
            if not bad_expr and re.fullmatch(r"[A-Za-z_]\w*", a):
                bad_expr = bool(
                    re.search(r"(?<![\w*&])FString(?:\s+const)?\s+" + re.escape(a) + r"\b", masked)
                    and not re.search(r"\b(?:TCHAR|char|ANSICHAR|WIDECHAR)\s*\*\s*" + re.escape(a) + r"\b", masked)
                )
                if not bad_expr:
                    is_fname = bool(
                        re.search(r"(?<![\w*&])FName(?:\s+const)?\s+" + re.escape(a) + r"\b", masked)
                        and not re.search(r"\b(?:TCHAR|char|ANSICHAR|WIDECHAR)\s*\*\s*" + re.escape(a) + r"\b", masked)
                    )
            if bad_expr or is_fname:
                line_no = no_comments.count("\n", 0, m.start()) + 1
                if is_fname:
                    warns.append(f"{p.name}:{line_no}: %s expects TCHAR* — convert FName with '*{a}.ToString()'")
                else:
                    warns.append(f"{p.name}:{line_no}: %s expects TCHAR* — dereference FString with '*' (e.g. *{a})")
                if len(warns) >= 3:
                    return warns
    return warns


def _check_cpp_pitfalls(p: Path) -> str | None:
    """Low-false-positive C++/Unreal checks after bracket balance passes (collects up to 3 warnings)."""
    if p.suffix.lower() not in _CPP_EXTS:
        return None
    try:
        src = decode(p.read_bytes()).replace("\r\n", "\n")
    except OSError:
        return None
    masked = _scan_cpp_clean(src, mask_strings=True, mask_preproc=True)
    no_comments = _scan_cpp_clean(src, mask_strings=False, mask_preproc=False)
    warns: list[str] = []
    if p.suffix.lower() in _CPP_HEADER_EXTS:
        w = _check_header_non_inline(p, masked)
        if w:
            warns.append(w)
        warns.extend(_check_ue_header_rules(p, no_comments, masked))
    if len(warns) < 3:
        warns.extend(_check_ue_log_printf(p, no_comments, masked))
    return "; ".join(warns[:3]) if warns else None


def _find_unity_project_for_file(p: Path) -> Path | None:
    """Walk upward from a C# file to locate its enclosing Unity project root, or None."""
    cur = p.parent
    for _ in range(12):
        if (cur / "ProjectSettings" / "ProjectVersion.txt").is_file() or (
            (cur / "Assets").is_dir() and (cur / "ProjectSettings").is_dir()
        ):
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _is_unity_editor_script(p: Path, unity_root: Path) -> bool:
    """True when the script sits inside an Editor/ folder or an Editor-only .asmdef directory."""
    try:
        rel_parts = [x.lower() for x in p.relative_to(unity_root).parts[:-1]]
    except ValueError:
        rel_parts = [x.lower() for x in p.parts[:-1]]
    if "editor" in rel_parts:
        return True
    cur = p.parent
    for _ in range(8):
        try:
            for asm in cur.glob("*.asmdef"):
                data = json.loads(decode(asm.read_bytes()) or "{}")
                inc = data.get("includePlatforms") if isinstance(data, dict) else None
                if isinstance(inc, list) and inc and all(str(x) == "Editor" for x in inc):
                    return True
                return False  # nearest asmdef is not Editor-only
        except (OSError, ValueError):
            pass
        if cur == unity_root or cur.parent == cur:
            break
        cur = cur.parent
    return False


_CS_UNITY_BASE = re.compile(
    r"(?m)^\s*(?:public\s+)?(?:sealed\s+)?class\s+([A-Za-z_]\w*)\s*:\s*[^{\n]*\b(MonoBehaviour|ScriptableObject)\b"
)
_CS_SKIP_CLASS = re.compile(r"\b(?:partial|abstract|static)\s+class\b|class\s+[A-Za-z_]\w*\s*<")
_CS_SER_PROP = re.compile(
    r"\[\s*(?:UnityEngine\.)?SerializeField\s*\](?:\s*\[[^\]]*\])*\s*"
    r"(?:(?:public|private|protected|internal|new|virtual|override|sealed|readonly)\s+)*"
    r"[\w<>\[\],.? ]+\s+([A-Za-z_]\w*)\s*\{\s*(?:(?:private|protected|internal)\s+)?get\b"
)
_CS_UNITY_EDITOR_USING = re.compile(r"^\s*(?:global\s+)?using\s+(?:static\s+)?UnityEditor(?:\s*[.;])")
_CS_FINDOBJ = re.compile(r"\bFindObjects?OfType\s*(?:<|\()")
_CS_RB_DECL = re.compile(r"\bRigidbody(?:2D)?\s+([A-Za-z_]\w*)\b")
_CS_GETCOMP_RB_VEL = re.compile(r"\bGetComponent\s*<\s*Rigidbody(?:2D)?\s*>\s*\(\s*\)\s*\.velocity\b")
_CS_CM2_USING = re.compile(r"^\s*using\s+Cinemachine\s*;")
_CS_CM2_TYPE = re.compile(r"\bCinemachineVirtualCamera\b")
_CS_USING_SYS = re.compile(r"(?m)^\s*using\s+System\s*;")
_CS_USING_UE = re.compile(r"(?m)^\s*using\s+UnityEngine\s*;")
_CS_OBJ_ALIAS = re.compile(r"(?m)^\s*(?:global\s+)?using\s+Object\s*=")
_CS_BARE_UE_OBJECT = re.compile(
    r"(?<![.\w])Object\.(?:Destroy(?:Immediate)?|Instantiate|Find(?:First|Any)?Objects?(?:ByType|OfType)?|DontDestroyOnLoad)\s*(?:<|\()"
)


def _mask_cs(src: str) -> str:
    """Replace C# comments and string literals with spaces while preserving newlines."""
    out: list[str] = []
    n = len(src)
    i = 0
    while i < n:
        ch = src[i]
        if ch == "/" and i + 1 < n and src[i + 1] == "/":
            nl = src.find("\n", i + 2)
            if nl < 0:
                break
            out.append(" ")
            i = nl
            continue
        if ch == "/" and i + 1 < n and src[i + 1] == "*":
            end = src.find("*/", i + 2)
            if end < 0:
                out.append("\n" * src.count("\n", i))
                break
            out.append("\n" * src.count("\n", i, end + 2) + " ")
            i = end + 2
            continue
        if ch == '"' or (ch in "$@" and re.match(r'[$@]+"', src[i:i + 8])):
            j = _cs_string(src, i)
            out.append("\n" * src.count("\n", i, j) + " ")
            i = j
            continue
        if ch == "'":
            j = i + 1
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "'":
                    j += 1
                    break
                j += 1
            out.append(" ")
            i = min(j, n)
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _check_unity_cs(p: Path) -> str | None:
    """Low-false-positive Unity C# & Unity 6 checks after bracket balance passes (collects up to 3 warnings)."""
    unity_root = _find_unity_project_for_file(p)
    if unity_root is None:
        return None
    try:
        src = decode(p.read_bytes()).replace("\r\n", "\n")
    except OSError:
        return None
    masked = _mask_cs(src)
    lines = masked.split("\n")
    warns: list[str] = []

    # 1. Runtime script using UnityEditor outside `#if UNITY_EDITOR`
    if not _is_unity_editor_script(p, unity_root):
        ed_stack: list[bool] = []
        for idx, ln in enumerate(lines, 1):
            s = ln.strip()
            if s.startswith("#"):
                m = _DIRECTIVE.match(s)
                w = m.group(1) if m else ""
                if w == "if":
                    ed_stack.append(bool(re.search(r"\bUNITY_EDITOR\b", s) and not re.search(r"!\s*UNITY_EDITOR\b", s)))
                elif w in ("ifdef", "ifndef"):
                    ed_stack.append(False)
                elif w == "elif" and ed_stack:
                    ed_stack[-1] = bool(re.search(r"\bUNITY_EDITOR\b", s) and not re.search(r"!\s*UNITY_EDITOR\b", s))
                elif w == "else" and ed_stack:
                    ed_stack[-1] = False
                elif w == "endif" and ed_stack:
                    ed_stack.pop()
                continue
            if _CS_UNITY_EDITOR_USING.match(ln) and not any(ed_stack):
                warns.append(f"{p.name}:{idx}: 'using UnityEditor' outside '#if UNITY_EDITOR' in runtime script (breaks player builds)")
                break

    # 2. [SerializeField] placed on an auto-property instead of [field: SerializeField]
    m_sp = _CS_SER_PROP.search(masked)
    if m_sp:
        line_no = masked.count("\n", 0, m_sp.start()) + 1
        warns.append(f"{p.name}:{line_no}: [SerializeField] on auto-property '{m_sp.group(1)}' is ignored; use [field: SerializeField]")

    # 3. CS0104 ambiguity: `using System;` + `using UnityEngine;` + bare `Object.Destroy...` without `using Object = UnityEngine.Object;`
    if _CS_USING_SYS.search(masked) and _CS_USING_UE.search(masked) and not _CS_OBJ_ALIAS.search(masked):
        m_obj = _CS_BARE_UE_OBJECT.search(masked)
        if m_obj:
            line_no = masked.count("\n", 0, m_obj.start()) + 1
            warns.append(f"{p.name}:{line_no}: ambiguous 'Object' between System.Object and UnityEngine.Object (CS0104); add 'using Object = UnityEngine.Object;' or qualify 'UnityEngine.Object'")

    # 4. Top-level MonoBehaviour / ScriptableObject class name must match filename; multiple MonoBehaviours; no `new MonoBehaviour()`
    stem = p.stem
    unity_classes: list[tuple[str, str, int]] = []
    brace_depth = 0
    in_ns_depth = 0
    for idx, ln in enumerate(lines, 1):
        if re.match(r"^\s*namespace\s+[\w.]+\s*(?:\{|$)", ln) and ";" not in ln:
            in_ns_depth = max(in_ns_depth, 1)
        if brace_depth <= in_ns_depth and not _CS_SKIP_CLASS.search(ln):
            mc = _CS_UNITY_BASE.match(ln)
            if mc:
                unity_classes.append((mc.group(1), mc.group(2), idx))
        brace_depth += ln.count("{") - ln.count("}")
        if brace_depth < 0:
            brace_depth = 0

    if unity_classes:
        all_declared = set(re.findall(r"\b(?:class|struct|interface|enum|record)\s+([A-Za-z_]\w*)", masked))
        if stem not in all_declared and not re.search(r"\bpartial\s+class\s+" + re.escape(stem) + r"\b", masked):
            cname, base, ln = unity_classes[0]
            warns.append(f"{p.name}:{ln}: {base} '{cname}' does not match file name '{p.name}' (Unity cannot attach mismatched script names)")
        else:
            extra_mbs = [(c, ln) for c, b, ln in unity_classes if b == "MonoBehaviour" and c != stem]
            if extra_mbs:
                cname, ln = extra_mbs[0]
                warns.append(f"{p.name}:{ln}: extra MonoBehaviour '{cname}' in '{p.name}' cannot be attached by Unity (move to '{cname}.cs')")
        for cname, base, _ in unity_classes:
            m_new = re.search(r"\bnew\s+" + re.escape(cname) + r"\s*\(", masked)
            if m_new:
                line_no = masked.count("\n", 0, m_new.start()) + 1
                fix = f"AddComponent<{cname}>()" if base == "MonoBehaviour" else f"ScriptableObject.CreateInstance<{cname}>()"
                warns.append(f"{p.name}:{line_no}: avoid 'new {cname}()' for {base}; use {fix}")
                break

    # 5. Unity 6 (6000.x) deprecated API checks (strictly gated on ProjectVersion.txt >= 6000)
    from .profiles import unity as unity_prof
    if len(warns) < 3 and unity_prof.is_unity6(unity_root):
        m_fo = _CS_FINDOBJ.search(masked)
        if m_fo:
            line_no = masked.count("\n", 0, m_fo.start()) + 1
            warns.append(f"{p.name}:{line_no}: {m_fo.group(0).rstrip('<(')} is deprecated in Unity 6; use FindFirstObjectByType / FindAnyObjectByType / FindObjectsByType")
        m_gc_vel = _CS_GETCOMP_RB_VEL.search(masked)
        if m_gc_vel:
            line_no = masked.count("\n", 0, m_gc_vel.start()) + 1
            warns.append(f"{p.name}:{line_no}: Rigidbody.velocity is deprecated in Unity 6; use '.linearVelocity'")
        else:
            rb_vars = {v for v in _CS_RB_DECL.findall(masked) if v not in ("if", "for", "while", "return", "new")}
            for v in sorted(rb_vars):
                m_vel = re.search(r"\b" + re.escape(v) + r"\.velocity\b", masked)
                if m_vel:
                    line_no = masked.count("\n", 0, m_vel.start()) + 1
                    warns.append(f"{p.name}:{line_no}: Rigidbody.velocity is deprecated in Unity 6; use '{v}.linearVelocity'")
                    break
        pkgs = unity_prof.manifest_packages(unity_root)
        cm_ver = pkgs.get("com.unity.cinemachine", "")
        if cm_ver.startswith("3."):
            m_cm = _CS_CM2_USING.search(masked) or _CS_CM2_TYPE.search(masked)
            if m_cm:
                line_no = masked.count("\n", 0, m_cm.start()) + 1
                warns.append(f"{p.name}:{line_no}: Cinemachine 3 uses 'using Unity.Cinemachine;' and 'CinemachineCamera' (not Cinemachine 2 API)")
    return "; ".join(warns[:3]) if warns else None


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
        if not err and ext in _CPP_EXTS:
            cpp_warn = _check_cpp_pitfalls(p)
            if cpp_warn:
                return t("quicklint.ue", cpp_warn)
        elif not err and ext == ".cs":
            u_warn = _check_unity_cs(p)
            if u_warn:
                return t("quicklint.unity", u_warn)
    elif ext in _GD_EXTS:
        err = _check_gdscript(p)
    elif ext == ".ps1":
        err = _check_ps1(p)
    if not err:
        return None
    return t("quicklint.err", err)
