"""Godot scene and resource reference tracking (`res://`, `uid://`, `class_name`, `project.godot` autoloads).

Godot scenes (`.tscn`) and resources (`.tres`) reference scripts and packed scenes via `res://...` paths,
Godot 4.x `uid://...` identifiers (stored in sibling `.uid` files or inside resource headers), and global
`class_name` declarations. `project.godot` also registers `[autoload]` scripts.
"""
from __future__ import annotations

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .util import decode

GODOT_ASSET_EXTS = (".tscn", ".tres", ".scn", ".res")
MAX_ASSET_BYTES = 32 * 1024 * 1024
_CLASS_NAME = re.compile(r"(?m)^\s*class_name\s+([A-Za-z_]\w*)\b")
_UID_RE = re.compile(r"uid://[A-Za-z0-9_-]+")


def project_prefix(files: list[str]) -> str | None:
    """Folder prefix holding `project.godot` ("" at repo root, or "game/"), or None if not a Godot project."""
    roots = sorted((f for f in files if f == "project.godot" or f.endswith("/project.godot")), key=len)
    if not roots:
        return None
    top = roots[0]
    return top[:-len("project.godot")]


def res_path(rel: str, prefix: str) -> str | None:
    """Convert a repo-relative path to a Godot `res://...` URI when inside `prefix`."""
    norm = rel.replace("\\", "/").lstrip("/")
    if prefix:
        if not norm.startswith(prefix):
            return None
        norm = norm[len(prefix):]
    return "res://" + norm


def gd_classes_in(text: str) -> list[str]:
    return list(dict.fromkeys(_CLASS_NAME.findall(text)))


def uid_of(repo: Path, rel: str) -> str | None:
    """Read sibling `<file>.uid` (Godot 4.4+) or header `uid="uid://..."` for a `.tscn`/`.tres`."""
    uid_file = Path(repo) / (rel + ".uid")
    if uid_file.is_file():
        try:
            m = _UID_RE.search(decode(uid_file.read_bytes()[:512]))
            if m:
                return m.group(0)
        except OSError:
            pass
    if os.path.splitext(rel)[1].lower() in (".tscn", ".tres"):
        p = Path(repo) / rel
        if p.is_file():
            try:
                head = decode(p.read_bytes()[:512])
                m = _UID_RE.search(head)
                if m:
                    return m.group(0)
            except OSError:
                pass
    return None


def probes_for_files(repo: Path, files: list[str], target_files: list[str]) -> list[str]:
    """Return `res://...` paths and `uid://...` strings for Godot scripts/scenes in `target_files`."""
    prefix = project_prefix(files)
    if prefix is None or not target_files:
        return []
    out: list[str] = []
    for rel in target_files:
        rp = res_path(rel, prefix)
        if rp and rp not in out:
            out.append(rp)
        u = uid_of(repo, rel)
        if u and u not in out:
            out.append(u)
    return out


def asset_users(repo: Path, listed: list[str], targets: dict[str, list[str]], until: float) -> dict:
    """Search Godot scenes, resources, and `project.godot` for `res://`, `uid://`, or `class_name` references.

    targets: `{key: [probe_strings]}`
    -> `{"users": {key: [asset_paths]}, "of": total_assets, "unread": n, "late": bool}`
    """
    assets = [f for f in listed if os.path.splitext(f)[1].lower() in GODOT_ASSET_EXTS
              or f == "project.godot" or f.endswith("/project.godot")]
    if not targets or not assets:
        return {"users": {}, "of": len(assets), "unread": 0, "late": False}

    uri_needles: dict[str, list[bytes]] = {}
    word_patterns: dict[str, list[re.Pattern]] = {}
    for k, probes in targets.items():
        uris, words = [], []
        for pr in probes:
            if not pr:
                continue
            if pr.startswith(("res://", "uid://")):
                uris.append(pr.encode("utf-8"))
            else:
                words.append(re.compile(rb"(?<![A-Za-z0-9_])" + re.escape(pr.encode("utf-8")) + rb"(?![A-Za-z0-9_])"))
        if uris:
            uri_needles[k] = uris
        if words:
            word_patterns[k] = words

    keys = sorted(set(uri_needles) | set(word_patterns))
    if not keys:
        return {"users": {}, "of": len(assets), "unread": 0, "late": False}

    def scan(rel: str):
        if time.time() > until:
            return None
        p = Path(repo) / rel
        try:
            if p.stat().st_size > MAX_ASSET_BYTES:
                return None
            data = p.read_bytes()
        except OSError:
            return None
        hits = []
        for k in keys:
            if any(nd in data for nd in uri_needles.get(k, ())):
                hits.append(k)
            elif any(pat.search(data) for pat in word_patterns.get(k, ())):
                hits.append(k)
        return hits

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
