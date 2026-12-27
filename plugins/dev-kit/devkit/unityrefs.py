"""Unity asset reference tracking via `.meta` GUIDs.

Unity scenes (`.unity`), prefabs (`.prefab`), and ScriptableObjects (`.asset`) link to C# scripts by the
32-hex `guid` recorded in `<Script>.cs.meta` (`m_Script: {fileID: 11500000, guid: <32hex>, type: 3}`),
not by the C# class name. This module maps `.cs` files and C# types to their `.meta` GUIDs (with an
mtime-cached index under `~/.dev-kit`) and searches Unity YAML assets for those GUIDs.
"""
from __future__ import annotations

import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .gitio import state_dir
from .util import decode

UNITY_ASSET_EXTS = (".prefab", ".unity", ".asset", ".mat", ".controller", ".anim")
MAX_ASSET_BYTES = 32 * 1024 * 1024
_GUID_LINE = re.compile(r"(?m)^\s*guid:\s*([0-9a-fA-F]{32})\s*$")
_CS_TYPE = re.compile(
    r"(?m)^\s*(?:\[[^\]]*\]\s*)*(?:(?:public|internal|private|protected|abstract|sealed|static|partial|new|unsafe|readonly|ref)\s+)*"
    r"(?:class|struct|interface|enum|record)\s+([A-Za-z_]\w*)"
)


def guid_from_meta_text(text: str) -> str | None:
    m = _GUID_LINE.search(text[:2048])
    return m.group(1).lower() if m else None


def cs_types_in(text: str) -> list[str]:
    clean = re.sub(r"//[^\n]*|/\*.*?\*/", " ", text)
    return list(dict.fromkeys(_CS_TYPE.findall(clean)))


def _cache_path(repo: Path) -> Path:
    return state_dir(repo, make=False) / "unity-guids.json"


def load_guid_map(repo: Path, files: list[str]) -> dict[str, str]:
    """Return `{asset_or_script_relpath: guid_32hex}` for all `.meta` files among `files` (mtime-cached)."""
    metas = [f for f in files if f.lower().endswith(".meta")]
    if not metas:
        return {}
    cache_file = _cache_path(repo)
    cached: dict = {}
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("version") == 1 and isinstance(raw.get("items"), dict):
            cached = raw["items"]
    except (OSError, ValueError):
        cached = {}

    out: dict[str, str] = {}
    new_items: dict = {}
    dirty = False
    for meta in metas:
        target = meta[:-5]  # strip ".meta"
        p = Path(repo) / meta
        try:
            st = p.stat()
            sig = [st.st_size, st.st_mtime_ns]
        except OSError:
            continue
        prev = cached.get(meta)
        if isinstance(prev, list) and len(prev) == 3 and prev[0] == sig[0] and prev[1] == sig[1]:
            guid = prev[2]
        else:
            try:
                guid = guid_from_meta_text(decode(p.read_bytes()[:2048])) or ""
            except OSError:
                continue
            dirty = True
        new_items[meta] = [sig[0], sig[1], guid]
        if guid:
            out[target] = guid

    if dirty or len(new_items) != len(cached):
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_name(cache_file.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"version": 1, "items": new_items}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, cache_file)
        except OSError:
            pass
    return out


def guids_for_files(repo: Path, files: list[str], target_files: list[str]) -> list[str]:
    """Return 32-hex GUIDs for `target_files` (e.g. `.cs` scripts) using sibling `.meta` files."""
    if not target_files:
        return []
    gmap = load_guid_map(repo, files)
    if not gmap:
        return []
    out = []
    low_map = {k.lower(): v for k, v in gmap.items()}
    for f in target_files:
        g = gmap.get(f) or low_map.get(f.lower())
        if g and g not in out:
            out.append(g)
    return out


def asset_users(repo: Path, listed: list[str], targets: dict[str, str], until: float) -> dict:
    """Search Unity serialized assets for script/asset GUIDs.

    targets: `{key: guid_32hex}`
    -> `{"users": {key: [asset_paths]}, "of": total_assets, "unread": n, "late": bool}`
    """
    assets = [f for f in listed if os.path.splitext(f)[1].lower() in UNITY_ASSET_EXTS]
    if not targets or not assets:
        return {"users": {}, "of": len(assets), "unread": 0, "late": False}
    needles = {k: g.lower().encode("ascii") for k, g in targets.items() if g and len(g) == 32}
    if not needles:
        return {"users": {}, "of": len(assets), "unread": 0, "late": False}

    def scan(rel: str):
        if time.time() > until:
            return None
        p = Path(repo) / rel
        try:
            if p.stat().st_size > MAX_ASSET_BYTES:
                return None
            data = p.read_bytes().lower()
        except OSError:
            return None
        return [k for k, nd in needles.items() if nd in data]

    users: dict[str, list[str]] = {}
    unread = 0
    with ThreadPoolExecutor(4) as pool:
        for rel, hits in zip(assets, pool.map(scan, assets)):
            if hits is None:
                unread += 1
                continue
            for k in hits:
                users.setdefault(k, []).append(rel)
    return {"users": users, "of": len(assets), "unread": unread, "late": unread > 0}
