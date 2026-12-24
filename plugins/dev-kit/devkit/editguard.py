"""Non-overlapping edit guards for write_file / patch / edit_file (pre_tool_call).

Hermes already guards sensitive system/credential paths and standard binary/document formats.
This module covers the two high-impact gaps Hermes does not check:
  1. Local-LLM write_file truncation / placeholder-omission overwrites
     (e.g. shrinking an 80+ line file by >55% or writing `// ... existing code ...`).
  2. Game-engine binary assets, serialized scene/meta assets, and auto-generated headers
     (.uasset, .umap, .pak, .prefab, .unity, .meta, *.generated.h, ...).
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .msg import t
from .util import decode, native_path

# Binary / generated game-engine files that text tools must never overwrite.
GAME_BINARY_EXTS = frozenset({
    ".uasset", ".umap", ".uexp", ".ubulk", ".pak", ".utoc", ".ucas",
    ".unitypackage", ".ctex", ".stex",
})
# Serialized engine-managed assets (YAML/text-based, but hand-edits frequently corrupt GUIDs/scenes).
GAME_ASSET_EXTS = frozenset({
    ".prefab", ".unity", ".asset", ".meta", ".mat", ".controller", ".anim",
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
