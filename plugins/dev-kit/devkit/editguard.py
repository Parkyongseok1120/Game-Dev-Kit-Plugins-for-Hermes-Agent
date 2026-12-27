"""Non-overlapping edit guards for write_file / patch / edit_file (pre_tool_call).

Hermes already guards sensitive system/credential paths and standard binary/document formats.
This module covers the two high-impact gaps Hermes does not check:
  1. Local-LLM write_file truncation / placeholder-omission overwrites
     (e.g. shrinking an 80+ line file by >55% or writing `// ... existing code ...`).
  2. Game-engine binary assets, serialized scene/meta assets, and auto-generated headers
     (.uasset, .umap, .pak, .prefab, .unity, .meta, *.generated.h, ...).
"""
from __future__ import annotations

import glob
import os
import re
from pathlib import Path

from .msg import t
from .util import decode, native_path, short

# Binary / generated game-engine files that text tools must never overwrite.
GAME_BINARY_EXTS = frozenset({
    ".uasset", ".umap", ".uexp", ".ubulk", ".pak", ".utoc", ".ucas",
    ".unitypackage", ".ctex", ".stex",
})
# Serialized engine-managed assets (YAML/text-based, but hand-edits frequently corrupt GUIDs/scenes).
GAME_ASSET_EXTS = frozenset({
    ".prefab", ".unity", ".asset", ".meta", ".mat", ".controller", ".overridecontroller",
    ".anim", ".playable", ".shadergraph", ".vfx", ".inputactions", ".preset",
    ".scn", ".res",
})

# Placeholder-omission lines commonly hallucinated by local 30B models on whole-file rewrites.
_PLACEHOLDER_RE = re.compile(
    r"(?im)^[ \t]*(?://|#|/\*|--|<!--)[ \t]*"
    r"(?:"
    r"(?:\.\.\.|…)[ \t]*(?:existing|rest\s+of|remaining|unchanged|previous|same\s+as|omitted|keep\s+existing|other\s+(?:methods|functions|code)|생략|기존\s*코드|나머지|이하\s*동일)"
    r"|(?:rest\s+of\s+(?:the\s+)?(?:file|code|class|implementation)|existing\s+(?:code|implementation|methods|functions)|unchanged\s+(?:code|lines|methods)|keep\s+(?:the\s+)?rest|omitted\s+for\s+brevity|이하\s*생략|기존\s*내용\s*유지|나머지\s*코드\s*생략)"
    r")"
)
_BARE_ELLIPSIS_COMMENT = re.compile(r"(?m)^[ \t]*(?://|#|/\*)[ \t]*(?:\.\.\.|…)[ \t]*(?:\*/)?[ \t]*$")

_V4A_HEADER_RE = re.compile(r"(?m)^\*\*\*[ \t]+(?:(?:Update|Add|Delete)[ \t]+File|Move[ \t]+(?:to|File)):[ \t]+(.+?)[ \t]*$")

_ENDS = "|".join(sorted(e[1:] for e in GAME_BINARY_EXTS | GAME_ASSET_EXTS))
_NAMED = re.compile(r"(?i)\.(?:%s|generated\.h)(?![\w.])" % _ENDS)

MAX_READ_BYTES = 2 * 1024 * 1024  # 2 MiB
SHRINK_MIN_OLD_LINES = 80
SHRINK_MAX_RATIO = 0.45


def _mode(cfg: dict | None) -> str:
    m = (cfg or {}).get("edit_guard")
    m = "off" if m is False else str(m or "block").strip().lower()
    return m if m in ("off", "warn", "approve", "block") else "block"


def _decision(mode: str, rule_id: str, reason: str) -> dict:
    if mode == "block":
        return {"action": "block", "rule_key": f"dev-kit:edit:{rule_id}",
                "message": t("editguard.block.head", reason)}
    if mode == "approve":
        return {"action": "approve", "rule_key": f"dev-kit:edit:{rule_id}",
                "message": t("editguard.approve.head", reason)}
    return {"action": "warn", "rule_key": f"dev-kit:edit:{rule_id}",
            "message": t("editguard.warn.head", reason)}


def _extract_paths(tool_name: str, args: dict, base_dir: str) -> list[str]:
    raws: list[str] = []
    for key in ("path", "file_path", "target_file"):
        v = args.get(key)
        if isinstance(v, str) and v.strip():
            raws.append(v.strip())
    if tool_name == "patch" and isinstance(args.get("patch"), str):
        for m in _V4A_HEADER_RE.finditer(args["patch"]):
            p = m.group(1).strip()
            if p:
                raws.append(p)
    out: list[str] = []
    for r in raws:
        p = native_path(r)
        if not os.path.isabs(p) and base_dir:
            p = os.path.join(base_dir, p)
        if p not in out:
            out.append(p)
    return out


def _check_game_asset_path(path: str) -> tuple[str, str] | None:
    low = path.replace("\\", "/").lower()
    name = low.rsplit("/", 1)[-1]
    if name.endswith(".generated.h"):
        return "generated_header", t("editguard.generated_header", os.path.basename(path))
    _, ext = os.path.splitext(name)
    if ext in GAME_BINARY_EXTS:
        return "game_binary", t("editguard.game_binary", os.path.basename(path), ext)
    if ext in GAME_ASSET_EXTS and os.path.isfile(path):
        return "game_asset", t("editguard.game_asset", os.path.basename(path), ext)
    return None


def _check_write_truncation(path: str, new_content: str) -> tuple[str, str] | None:
    try:
        p = Path(path)
        if not p.is_file():
            return None
        st = p.stat()
        if st.st_size == 0 or st.st_size > MAX_READ_BYTES:
            return None
        raw = p.read_bytes()
        old_text = decode(raw)                           # UTF-16 with a BOM too: Unreal and Visual Studio write it
        if "\x00" in old_text[:4096]:
            return None
    except OSError:
        return None

    old_lines = old_text.splitlines()
    new_lines = new_content.splitlines()
    old_n = len(old_lines)
    new_n = len(new_lines)

    # 1. Newly introduced placeholder omission comments ("// ... existing code ...")
    old_ph = {m.group(0).strip().lower() for m in _PLACEHOLDER_RE.finditer(old_text)}
    for m in _PLACEHOLDER_RE.finditer(new_content):
        hit = m.group(0).strip()
        if hit.lower() not in old_ph:
            return "placeholder", t("editguard.placeholder", p.name, hit[:80])

    # Bare `// ...` or `# ...` line when the file also shrunk noticeably
    if old_n >= 30 and new_n <= int(old_n * 0.8):
        old_bare = len(_BARE_ELLIPSIS_COMMENT.findall(old_text))
        new_bare = len(_BARE_ELLIPSIS_COMMENT.findall(new_content))
        if new_bare > old_bare:
            return "placeholder", t("editguard.placeholder", p.name, "// ...")

    # 2. Severe shrinkage of an existing non-trivial file in one write_file call
    if old_n >= SHRINK_MIN_OLD_LINES and new_n <= int(old_n * SHRINK_MAX_RATIO):
        pct = max(1, round((1.0 - (new_n / old_n)) * 100))
        return "shrink", t("editguard.shrink", p.name, old_n, new_n, pct)

    return None


def check_edit(tool_name: str, args: dict | None, base_dir: str, cfg: dict | None = None) -> dict | None:
    """Inspect a write_file / patch / edit_file call before execution."""
    mode = _mode(cfg)
    if mode == "off" or not isinstance(args, dict):
        return None
    paths = _extract_paths(tool_name, args, base_dir)
    for path in paths:
        hit = _check_game_asset_path(path)
        if hit is not None:
            return _decision(mode, hit[0], hit[1])

    if tool_name == "write_file" and paths and isinstance(args.get("content"), str):
        hit = _check_write_truncation(paths[0], args["content"])
        if hit is not None:
            return _decision(mode, hit[0], hit[1])

    return None


# ------------------------------------------------------------------ files that a terminal command writes
_SCRIPT_WRITE_HINT = re.compile(r"write_text|write_bytes|writeFile|Set-Content|Add-Content|Out-File|\bopen\s*\(|<<", re.I)
_SOURCE_LINT_EXTS = frozenset({
    ".h", ".hpp", ".hh", ".hxx", ".inl", ".cpp", ".cc", ".cxx", ".c",
    ".cs", ".gd", ".uproject", ".uplugin", ".asmdef", ".asmref", ".ps1",
})
_PY_OPEN_WRITE = re.compile(
    r"""\bopen\s*\(\s*(?:r?["']([^"'\n]+)["'])\s*,\s*["'][^"'\n]*[wa+x][^"'\n]*["']"""
    r"""|\bPath\s*\(\s*r?["']([^"'\n]+)["']\s*\)\s*\.\s*(?:write_text|write_bytes|open\s*\(\s*["'][^"'\n]*[wa+x])"""
    r"""|\b(?:writeFileSync|writeFile|appendFileSync|appendFile)\s*\(\s*["'`]([^"'`\n]+)["'`]"""
    r"""|\b([A-Za-z_]\w*)\s*=\s*(?:pathlib\.)?Path\s*\(\s*r?["']([^"'\n]+)["']\s*\)""",
    re.I,
)
_QUOTED_PATH = re.compile(r"""["'`]([^"'`\n]{2,260}\.[A-Za-z]\w{0,10})["'`]""")


def _script_write_paths(text: str, cwd: str) -> list[str]:
    """Extract literal file paths written by inline Python/Node/PowerShell scripts or execute_code."""
    if not text or not _SCRIPT_WRITE_HINT.search(text):
        return []
    found: list[str] = []
    var_paths: dict[str, str] = {}
    for m in _PY_OPEN_WRITE.finditer(text[:40000]):
        direct = m.group(1) or m.group(2) or m.group(3)
        if direct:
            found.append(direct)
        elif m.group(4) and m.group(5):
            var_paths[m.group(4)] = m.group(5)
    for var, raw in var_paths.items():
        if re.search(r"\b" + re.escape(var) + r"\s*\.\s*(?:write_text|write_bytes|open\s*\(\s*[\"'][^\"']*[wa+x])", text):
            found.append(raw)
    out: list[str] = []
    for raw in found:
        if "$" in raw or "{" in raw:
            continue
        p = native_path(raw.strip())
        if not os.path.isabs(p) and cwd:
            p = os.path.join(cwd, p)
        if p not in out:
            out.append(p)
    return out


def check_code(code: str, cwd: str, cfg: dict | None = None) -> dict | None:
    """Inspect execute_code body for writes to protected game assets / generated headers."""
    mode = _mode(cfg)
    if mode == "off" or not code or not _NAMED.search(code):
        return None
    for path in _script_write_paths(code, cwd):
        hit = _check_game_asset_path(path)
        if hit is not None:
            return _decision(mode, hit[0], hit[1])
    return None


def written_source_paths(command: str, cwd: str, *, code: bool = False) -> list[str]:
    """Candidate source files that a terminal command or execute_code snippet is about to create or modify,
    so post-command quicklint and missing-include checks can run on them too."""
    if not command:
        return []
    raws: list[str] = []
    if code:
        raws.extend(_script_write_paths(command, cwd))
    else:
        if _SCRIPT_WRITE_HINT.search(command):
            raws.extend(_script_write_paths(command, cwd))
        if any(tok in command for tok in (">", "tee", "sed", "perl", "Set-Content", "Add-Content", "Out-File")):
            from . import gate
            steps = gate.Steps(command[:20000], cwd)
            if steps.ok:
                for here, _, seg in steps.rows:
                    plain_seg = [gate._plain(w) for w in seg]
                    targets = [plain_seg[2]] if (plain_seg[0] == ">" and len(plain_seg) == 3) else _targets(plain_seg)
                    for raw in targets:
                        if raw == "*" or any(ch in raw for ch in "*?["):
                            continue
                        p = native_path(raw)
                        if not os.path.isabs(p) and here:
                            p = os.path.join(here, p)
                        raws.append(p)
    out: list[str] = []
    for p in raws:
        ext = os.path.splitext(p)[1].lower()
        if ext in _SOURCE_LINT_EXTS and p not in out:
            out.append(p)
    return out[:12]


def may_write(command: str) -> bool:
    """The fast test for every terminal command: names a protected file, or writes a here-document to a file."""
    return bool(_NAMED.search(command)) or ("<<" in command and (">" in command or bool(_SCRIPT_WRITE_HINT.search(command))))


def _name_of(word: str) -> str:
    name = re.split(r"[\\/]", word)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _targets(seg: list[str]) -> list[str]:
    """The files that a text tool in the terminal rewrites. Copying, moving and deleting are left alone: they do not turn
    an asset into text."""
    name, args = _name_of(seg[0]), seg[1:]
    plain = [a for a in args if not a.startswith("-")]
    if name == "tee":
        return plain
    if name == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if name in ("sed", "gsed", "perl"):
        flags = [a for a in args if a.startswith("-")]
        if not any(f.startswith("--in-place") or re.match(r"-[a-zA-Z0-9]*i", f) and not f.startswith("--") for f in flags):
            return []
        script = any(f.startswith("--expression") or f.startswith("--file") or re.fullmatch(r"-[a-zA-Z0-9.]*[ef]", f) for f in flags)
        return plain if script else plain[1:]
    if name in ("set-content", "add-content", "clear-content", "out-file"):
        for i, a in enumerate(args[:-1]):
            if a.lower() in ("-path", "-literalpath", "-filepath"):
                return [args[i + 1]]
        return plain[:1]
    if name in ("find", "xargs"):                          # the files are not named: judge by the pattern
        for i, a in enumerate(args):
            if _name_of(a) in ("sed", "gsed", "perl", "tee") and _targets([a, *args[i + 1:], "x", "x"]):
                return ["*"]
    return []


def check_command(command: str, cwd: str, cfg: dict | None = None) -> dict | None:
    """Inspect a terminal command before it runs: `> file`, tee, sed -i, Set-Content, and inline script writes."""
    from . import gate
    mode = _mode(cfg)
    if mode == "off" or not may_write(command):
        return None
    if _NAMED.search(command):
        for path in _script_write_paths(command, cwd):
            hit = _check_game_asset_path(path)
            if hit is not None:
                return _decision(mode, hit[0], hit[1])
    steps = gate.Steps(command, cwd)
    if not steps.ok:
        return None
    patterns = [w for _, _, seg in steps.rows for w in seg if "*" in w and _NAMED.search(w)]
    before: list = []
    for here, lost, seg in steps.rows:
        seg = [gate._plain(w) for w in seg]
        write = seg[0] == ">" and len(seg) == 3
        for raw in ([seg[2]] if write else _targets(seg)):
            if raw == "*":
                if patterns:
                    return _decision(mode, "game_asset", t("editguard.many", short(gate._plain(patterns[0]), 60)))
                continue
            path = native_path(raw)
            if not os.path.isabs(path):
                path = os.path.join(here, path)
            many = sorted(glob.glob(path))[:50] if any(ch in raw for ch in "*?[") else []
            for one in many or [path]:
                hit = _check_game_asset_path(one)
                if hit is not None:
                    return _decision(mode, hit[0], hit[1])
            if (write and seg[1] in (">", ">|") and not lost and steps.stdin is not None and command.count("<<") == 1
                    and before and _name_of(before[0]) == "cat" and len(before) == 1):
                hit = _check_write_truncation(path, steps.stdin)
                if hit is not None:
                    return _decision(mode, hit[0], hit[1])
        if not write:
            before = seg
    return None
