"""Trim long terminal outputs, summarize C++/UBT/MSVC/C# compiler errors and failed Unreal tests, break cross-edit
error loops, and flag API-mismatch hallucinations.

Complements Hermes's built-in tool_output limits (100K head/tail split) and tool_loop_guardrails (identical-arg call
repeat detector). What is cut depends on what the output is:

- up to `output_trim_chars` characters: nothing, however many lines it has
- a log of a build, a test run or an installer: the first lines, the lines around the first error and the last lines,
  at most `output_trim_lines` lines
- everything else (file contents, search results, a script that prints code): the model asked for this text, so it
  passes whole up to `output_trim_text_chars` (+10% grace); above that the first three quarters and the last quarter
  of that size. When one command line printed several things with marks between them, the short ones stay whole

The text says which lines are missing and how to read them; the whole output is kept outside the repository.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path

from . import uecrash, unitylog, verify
from .gitio import kit_home, state_dir
from .msg import t
from .util import mask_secrets, short

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_API_HALLUCINATION = re.compile(
    r"\b(?:AttributeError|ImportError|ModuleNotFoundError|NoSuchMethodError|NameError)\s*:"
    r"|has no attribute\s+['\"]|cannot import name\s+['\"]"
    r"|no member named\s+['\"]|is not a member of\s+['\"]|no matching member function"
    r"|cannot find symbol\b|Property '[^']+' does not exist on type\b"
    r"|is not a function\b|unexpected keyword argument\b"
    r"|\b(?:fatal\s+)?error\s+(?:C2039|C2661|C3861|C2065|C2504|C1083|CS0117|CS0103|CS1061|CS0246|CS0234|CS1501|CS1503|CS0115|CS0535|E0599|E0425)\b"
    r"|\bTS2339\b",
    re.IGNORECASE,
)
_UNITY_LOCK_RE = re.compile(r"Multiple Unity instances cannot open the same project|Temp[/\\]UnityLockfile|\bUnityLockfile\b", re.I)
_UNITY_LICENSE_RE = re.compile(
    r"No valid Unity Editor license found|terminate with return code 198\b|"
    r"(?:UNITY_)?EXIT\s*[:=]\s*198\b|Error:\s*'com\.unity\.editor\.headless'\s+was not found|"
    r"\[Licensing::Module\]\s*Error:\s*Access token is unavailable",
    re.I,
)
_UE_UBT_LOCK_RE = re.compile(
    r"A conflicting instance of UnrealBuildTool is already running|"
    r"Unable to build while Live Coding is active|"
    r"Live Coding is enabled.*cannot build|"
    r"Waiting for .*UnrealBuildTool.*mutex",
    re.I,
)

# Compiler / linker / UBT / UHT / C# root error patterns
_COMPILER_ERR_RE = re.compile(
    r"(?:"
    r"(?:^|\s)[^\s:*?<>|]+\(\d+(?:,\d+)?\)\s*:\s*(?:fatal\s+)?error\s+(?:C|LNK|CS|MSB|NU)\d+\s*:"
    r"|(?:^|\s)(?:error|fatal error)\s+(?:LNK|C|CS)\d+\s*:"
    r"|^\S+\.(?:h|hpp|hh|cpp|cc|cxx|c|cs|inl|rs|go):\d+(?::\d+)?:\s*(?:fatal\s+)?error\s*:"
    r"|^\s*(?:LogCompile|LogUObjectGlobals|UnrealHeaderTool|UnrealBuildTool)[^:\n]*:\s*Error\s*:"
    r"|^\s*Script compilation failed\b"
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
    """No color codes, one kind of line end, and of a progress bar only its last state."""
    text = re.sub(r"\r+\n", "\n", _ANSI.sub("", text))
    if "\r" not in text:
        return text
    out_lines = []
    for raw in text.split("\n"):
        if "\r" in raw:
            parts = [p for p in raw.split("\r") if p.strip()]
            raw = parts[-1] if parts else ""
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
        # newline="\n": the line numbers shown to the model must be the ones of this file on every system
        with path.open("w", encoding="utf-8", errors="replace", newline="\n") as f:
            f.write(mask_secrets(text))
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


def _collapse_compiler_noise(lines: list[str]) -> list[tuple[int, str]]:
    """[(line number, text)] without runs of repetitive template notes / include chains / progress lines."""
    out: list[tuple[int, str]] = []
    run: list[tuple[int, str]] = []

    def close():
        if len(run) >= 3:
            out.append((0, f"... ({len(run)} compiler note/progress lines collapsed) ..."))
        else:
            out.extend(run)
        run.clear()
    for no, ln in enumerate(lines, 1):
        if _COMPILER_NOISE_RE.search(ln):
            run.append((no, ln))
            continue
        close()
        out.append((no, ln))
    close()
    return out


# ------------------------------------------------------------------ a log, or text the model asked for?
# Programs whose own output is a log. Compared with the words a command starts with, not with the whole command line:
# `grep -rn "go test" docs` is a search.
_LOG_TOOL = re.compile(
    r"(?i)^(?:\S*[\\/])?(?:"
    r"(?:build|rebuild|runuat|runubt|generateprojectfiles)\.(?:bat|cmd|sh)|(?:unrealeditor|ue4editor)(?:-cmd)?(?:\.exe)?|unity(?:\.exe)?"
    r"|unrealbuildtool(?:\.exe)?|msbuild(?:\.exe)?|devenv(?:\.com|\.exe)?|cl(?:\.exe)?|clang(?:\+\+)?(?:-\d+)?|g?cc|[gc]\+\+"
    r"|make|gmake|ninja|cmake|ctest|meson|scons|bazel|mvn|gradlew?(?:\.bat)?|pytest|py\.test|tox|nox|jest|vitest|tsc|webpack"
    r"|(?:npm|pnpm|yarn|bun)(?:\.cmd)? (?:run|test|t|install|i|ci|add|build|update)|yarn"
    r"|npx (?:jest|vitest|tsc|webpack|vite|mocha|playwright|eslint)"
    r"|cargo (?:build|test|check|clippy|install|bench|doc)|go (?:build|test|vet|install|get|mod|generate)"
    r"|dotnet (?:build|test|restore|publish|pack)|docker(?:-compose)? (?:build|compose (?:build|up|pull)|pull|push)"
    r"|flutter (?:build|test|pub)|git (?:clone|fetch|pull|push|gc|lfs (?:pull|fetch|push))"
    r"|(?:apt|apt-get|dnf|yum|brew|choco|winget|conda|mamba|poetry|uv|gem|bundle|composer|pip3?)(?:\.exe)?"
    r" (?:-\S+ )*(?:install|update|upgrade|uninstall|remove|add|sync|lock|build|download|create|require)"
    r"|(?:python[\d.]*|py)(?:\.exe)? (?:-\S+ )*-m (?:pytest|unittest|build|tox|nox|pip (?:install|download|uninstall))"
    r")(?=\s|$)")
# Commands that only pass on or prepare: they say nothing about what the output is.
_NEUTRAL = re.compile(r"(?i)^(?:cd|pushd|popd|set|export|echo|printf|tail|head|tee|sort|uniq|true|exit|sleep|time|mkdir|source|\.)(?=\s|$)")
_SEARCH = re.compile(r"(?i)^(?:\S*[\\/])?(?:git grep|grep|egrep|fgrep|rg|ag|findstr|select-string|sls)(?:\.exe)?(?=\s|$)")
_ENGINE_SOURCE_RE = re.compile(r"Engine[/\\]Source(?:[/\\]|$|[\s\"'])", re.I)
_FIND_OR_SEARCH = re.compile(r"(?i)^(?:\S*[\\/])?(?:git grep|grep|egrep|fgrep|rg|ag|findstr|select-string|sls|find)(?:\.exe)?(?=\s|$)")
_LOG_LINE = re.compile(
    r"^\s*(?:"
    r"\[\s*\d+/\d+\]|\[\s*\d+%\]|\d{1,3}%[ |]"                                             # [12/340] Compile, [ 45%], 45%|###
    r"|\[?\d{4}[-./]\d\d[-./]\d\d[T .\-]\d\d[:.]\d\d|\[?\d\d:\d\d:\d\d[\].,: ]"            # a time stamp
    r"|Log[A-Z]\w+: "                                                                     # Unreal
    r"|(?:npm|yarn|pnpm) (?:WARN|ERR!|notice|http|info)\b|(?:make|gmake|ninja)(?:\[\d+\])?: "
    r"|\[?(?:INFO|DEBUG|WARN|WARNING|ERROR|TRACE|FATAL|NOTICE)\]?[: \]]"
    r"|(?:PASS|FAIL|PASSED|FAILED|SKIPPED|XFAIL|ok|not ok|=== RUN|=== PAUSE|=== CONT|--- PASS|--- FAIL|--- SKIP)[: ]"
    r"|\S+::\S+.* (?:PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)\b|\S+ \([\w.]+\) \.\.\. |test \S+ \.\.\. "
    r"|(?:Compiling|Downloading|Downloaded|Building|Linking|Installing|Fetching|Unpacking|Resolving|Collecting|Preparing"
    r"|Extracting|Copying|Generating|Restored|Restoring|Requirement already|Using cached|Successfully|Setting up"
    r"|Selecting previously|Processing triggers|Reading package|Get:\d+|Hit:\d+|Checking|Scanning|Determining|Parsing headers)\b"
    r"|(?:CC|CXX|LD|AR|AS|GEN|LINK)\s+\S+$|-- [A-Z]|> (?:Task|Configure) "
    r"|[^\s:*?<>|]+\(\d+(?:,\d+)?\)\s*: (?:fatal error|error|warning|note)\b|\S+:\d+:\d+: (?:fatal error|error|warning|note): "
    r")")


def _programs(command: str) -> list[str]:
    """The commands of a command line, each from its first word on; what a pipe or `;` joins is split. Text inside
    quotes and here-documents never starts a command."""
    text = re.sub(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2(?=\s|$)", " ", command or "", flags=re.S)
    text = re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", lambda m: re.sub(r"[\s;|&()]", "_", m.group(0)[1:-1]) or "_", text)
    text = re.sub(r"\d?>&\d|&>>?", " ", text)              # 2>&1 joins no commands
    out = []
    for part in re.split(r"&&|\|\||[;|\n&(){}]", text):
        part = re.sub(r"^\s*(?:(?:if|then|do|else|while|until|sudo|time|nohup|env|command|call|exec|start|&)\s+|[A-Za-z_]\w*=\S*\s+)*", "", part).strip()
        part = re.sub(r"^timeout\s+(?:-\S+\s+)*\S+\s+", "", part)
        if part:
            out.append(re.sub(r"\s+", " ", part))
    return out


def output_kind(command: str, lines: list[str], compile_errors: int = 0) -> str:
    """"log": the output of a build, a test run, an installer, or a log file that is shown. "text": what was asked for
    (file contents, search results, what a script printed)."""
    progs = _programs(command)
    work = [p for p in progs if not _NEUTRAL.search(p)]
    if work and all(_SEARCH.search(p) for p in work):
        return "text"                                  # the lines somebody searched for, also when they are of a log
    if work and all(_LOG_TOOL.search(p) or _SEARCH.search(p) for p in work):
        return "log"
    full = [ln for ln in lines if ln.strip()]
    loggy = sum(1 for ln in full if _LOG_LINE.match(ln) or _COMPILER_NOISE_RE.search(ln))
    if full and loggy >= 0.5 * len(full):
        return "log"
    return "log" if compile_errors and any(_LOG_TOOL.search(p) for p in work) else "text"


# ------------------------------------------------------------------ what is shown
def _clip(line: str, limit: int) -> str:
    """One very long line (minified code, a data dump) must not use up everything."""
    if len(line) <= limit:
        return line
    head, tail = limit * 3 // 4, limit // 5
    return "%s ...[%s]... %s" % (line[:head], t("trim.cut", len(line) - head - tail), line[len(line) - tail:])


def _merge(ranges: list[tuple[int, int]], gap: int = 2) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for lo, hi in sorted(r for r in ranges if r[0] < r[1]):
        if merged and lo <= merged[-1][1] + gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def _join(items: list[tuple[int, str]], keep: list[tuple[int, int]], total: int) -> tuple[str, list[tuple[int, int]]]:
    """-> (the kept lines with a marker where lines are missing, the missing ranges as line numbers of the saved file)"""
    parts: list[str] = []
    missing: list[tuple[int, int]] = []
    at = 0
    for lo, hi in keep + [(len(items), len(items))]:
        gone = [no for no, _ in items[at:lo] if no]
        if gone:
            missing.append((gone[0], gone[-1]))
            parts.append(t("trim.gap", gone[0], gone[-1]))
        parts.extend(text for _, text in items[lo:hi])
        at = hi
    return "\n".join(parts), missing


def _log_body(items: list[tuple[int, str]], total: int, err_no: int | None, max_chars: int, max_lines: int) -> tuple:
    """The first lines, the lines around the first error, the last lines."""
    items = [(no, _clip(text, 1000)) for no, text in items]
    n = len(items)
    scale = min(1.0, max_lines / 65.0)
    err = next((i for i, (no, _) in enumerate(items) if no == err_no), None) if err_no else None
    while True:
        a, before, after, b = (max(1, int(k * scale)) for k in (10, 5, 25, 25))
        ranges = [(0, min(a, n)), (max(0, n - b), n)]
        if err is not None:
            ranges.append((max(0, err - before), min(n, err + after)))
        keep = _merge(ranges)
        if scale < 0.1 or sum(len(items[i][1]) + 1 for lo, hi in keep for i in range(lo, hi)) <= max_chars:
            return _join(items, keep, total)
        scale *= 0.7


_ECHO = re.compile(r"\b(?:echo|printf|Write-Host|Write-Output)\s+(?:-\w+\s+)*(?:'([^'\n]*)'|\"([^\"\n]*)\"|([^\s;|&()'\"]+))")
MAX_PARTS = 40


def _parts(command: str, lines: list[str]) -> list[tuple[int, int]]:
    """An output of several commands, as index ranges: a part begins where the command printed a mark (`echo ===`,
    `echo "--- $f"`) or where head/tail named a file. One part when there is no such mark, or very many of them."""
    whole, starts = set(), {" "}
    for m in _ECHO.finditer(command or ""):
        text = next(g for g in m.groups() if g is not None).replace("\\n", "").strip("\n")
        fixed = re.split(r"[$`%]", text)[0]
        if fixed == text and text.strip():
            whole.add(text.strip())
        elif len(fixed) >= 2 and not fixed.isalnum():
            starts.add(fixed)
    starts.discard(" ")
    begin = tuple(starts)
    at = [i for i, ln in enumerate(lines) if len(ln) <= 300 and (
        ln.strip() in whole or (begin and ln.startswith(begin)) or re.match(r"==> .+ <==$", ln))]
    edges = [0] + [i for i in at if i] + [len(lines)]
    return list(zip(edges, edges[1:])) if len(edges) <= MAX_PARTS + 1 else [(0, len(lines))]


def _text_body(items: list[tuple[int, str]], total: int, err_no: int | None, limit: int, parts: list | None = None) -> tuple:
    """Three quarters from the start and one quarter from the end, in whole lines. Of several parts the short ones stay
    whole and the long ones share what is left, so a long file list does not push out the code printed after it."""
    items = [(no, _clip(text, max(200, limit // 4))) for no, text in items]
    size = lambda a, b: sum(len(items[i][1]) + 1 for i in range(a, b))
    ranges, left = [], limit
    todo = sorted(((size(a, b), a, b) for a, b in parts or [(0, len(items))]))
    for k, (used, a, b) in enumerate(todo):
        share = left // (len(todo) - k)
        if used <= share:
            ranges.append((a, b))
            left -= used
            continue
        left -= share
        lo, used = a, 0
        while lo < b and used + len(items[lo][1]) + 1 <= share * 3 // 4:
            used += len(items[lo][1]) + 1
            lo += 1
        hi, used = b, 0
        while hi > lo and used + len(items[hi - 1][1]) + 1 <= share // 4:
            hi -= 1
            used += len(items[hi][1]) + 1
        ranges += [(a, lo), (hi, b)]
        if err_no and lo < err_no <= hi:
            ranges.append((max(lo, err_no - 6), min(hi, err_no + 24)))
    return _join(items, _merge(ranges, 0), total)


def _head(kind: str, total: int, kb: int, missing: list[tuple[int, int]], saved: Path | None) -> str:
    spans = ", ".join("%d-%d" % r if r[0] != r[1] else "%d" % r[0] for r in missing[:6]) + (" ..." if len(missing) > 6 else "")
    out = t("trim.head.log" if kind == "log" else "trim.head.text", total, kb)
    if missing:
        out += " " + t("trim.missing", spans, sum(b - a + 1 for a, b in missing))
    if saved is None:
        return out + " " + t("trim.unsaved")
    if not missing:
        return out + " " + t("trim.saved", saved.as_posix())
    first = max(missing[:6], key=lambda r: r[1] - r[0]) if kind == "log" else missing[0]
    call = '{"path": "%s", "offset": %d, "limit": %d}' % (saved.as_posix(), first[0], min(300, first[1] - first[0] + 1))
    return out + " " + t("trim.howto", call)


def process_output(
    command: str,
    output: str,
    returncode,
    *,
    repo: Path | None = None,
    session_id: str = "",
    cfg: dict | None = None,
) -> str | None:
    """Trim verbose terminal logs, summarize C++/UBT/C# errors and failed Unreal tests, and append loop/API hints."""
    if not isinstance(output, str) or not output:
        return None
    cfg = cfg or {}
    cleaned = _strip_noise(output)
    lines = cleaned.split("\n")
    if lines and not lines[-1]:
        lines.pop()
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
        is_cs_err = bool(re.search(r"\berror\s+CS(?:0117|0103|1061|0246|0234|1501|1503|0115|0535)\b", cleaned, re.I))
        is_unity_ctx = bool(re.search(r"(?i)\bunity(?:\.exe)?\b|Assets[/\\]|Library[/\\]PackageCache", (command or "") + "\n" + cleaned[:2000]))
        if not is_unity_ctx and repo is not None:
            from .profiles import unity as unity_prof
            is_unity_ctx = unity_prof.find_project_dir(repo) is not None
        notes.append(t("trim.unity.api_hint") if (is_cs_err and is_unity_ctx) else t("trim.api_hint"))
    unity_ctx = bool(returncode) or bool(re.search(r"(?i)\bunity(?:\.exe)?\b|\.log\b|-batchmode|-runTests", command or ""))
    not_search = not any(_SEARCH.search(p) for p in _programs(command or ""))
    if unity_ctx and not_search and _UNITY_LOCK_RE.search(cleaned):
        notes.append(t("trim.unity.lock"))
    if unity_ctx and not_search and _UNITY_LICENSE_RE.search(cleaned):
        notes.append(t("trim.unity.license"))
    ue_ctx = bool(returncode) or bool(re.search(r"(?i)build\.(?:bat|sh)|unrealbuildtool|runuat|\.log\b", command or ""))
    if ue_ctx and not_search and _UE_UBT_LOCK_RE.search(cleaned):
        notes.append(t("trim.ue.lock"))
    if _ENGINE_SOURCE_RE.search(command or "") and any(_FIND_OR_SEARCH.search(p) for p in _programs(command or "")):
        notes.append(t("trim.engine_grep_hint"))

    trim_on = str(cfg.get("output_trim") or "on").strip().lower() != "off"
    max_chars = int(cfg.get("output_trim_chars") or 8000)
    raw_text_limit = cfg.get("output_trim_text_chars")
    text_limit = max(max_chars, int(raw_text_limit) if raw_text_limit is not None else 12000)
    max_lines = int(cfg.get("output_trim_lines") or 120)
    kind = output_kind(command, lines, comp_total) if trim_on and len(cleaned) > max_chars else ""
    # a tenth more passes too: cutting a few lines saves nothing and costs the model another call
    should_trim = kind == "log" or (kind == "text" and len(cleaned) > int(text_limit * 1.1))

    blocks: list[str] = []
    if len(lines) >= 25 or should_trim:
        tests = uecrash.test_report(lines, ended=returncode is not None)
        if tests:
            blocks.append(uecrash.render_tests(tests))
    if re.search(r"(?i)\bunity(?:\.exe)?\b|-runTests|-testResults", command or ""):
        utests = unitylog.test_report(lines, command=command or "", repo=repo)
        if utests:
            blocks.append(unitylog.render_tests(utests))
    if comp_errs and (should_trim or comp_noise >= 6 or len(lines) >= 25):
        blocks.append("\n".join([t("trim.compile_head", len(comp_errs), comp_total, comp_noise)]
                                + [f"  - {e}" for e in comp_errs]))

    if should_trim:
        saved = _save_full(cleaned, repo)
        kb = max(1, round(len(cleaned.encode("utf-8", "replace")) / 1024))
        items = _collapse_compiler_noise(lines) if comp_errs else list(enumerate(lines, 1))
        err_no = err_idx + 1 if err_idx is not None else None
        if kind == "log":
            body, missing = _log_body(items, len(lines), err_no, max_chars, max_lines)
        else:
            body, missing = _text_body(items, len(lines), err_no, text_limit, _parts(command, lines) if len(items) == len(lines) else None)
        parts = [_head(kind, len(lines), kb, missing, saved)] + blocks
        if err_idx is not None and not blocks:
            parts.append(t("verify.annotate", err_idx + 1, len(lines), short(lines[err_idx].strip(), 160)))
        parts.append(body)
        return "\n".join(parts + notes)

    if blocks or notes:
        prefix = verify.annotate_output(command, output, returncode)
        out_str = "\n".join(blocks) + ("\n\n" if blocks else "") + (prefix if prefix is not None else output)
        return out_str + ("\n\n" + "\n".join(notes) if notes else "")

    return verify.annotate_output(command, output, returncode)
