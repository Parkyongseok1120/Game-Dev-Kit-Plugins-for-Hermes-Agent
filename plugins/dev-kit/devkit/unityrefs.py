"""Unity asset reference tracking via `.meta` GUIDs, incremental YAML reverse indexing,
UnityEvent `m_MethodName` lookup, `[MovedFrom]`/`[FormerlySerializedAs]` helpers, and `.meta` integrity checks.

Unity scenes (`.unity`), prefabs (`.prefab`), ScriptableObjects (`.asset`), materials, animators, timelines,
shader graphs, UI Toolkit assets, Input Actions, and `.asmdef` files link to C# scripts and other assets by
the 32-hex `guid` recorded in `<File>.meta` (`guid: <32hex>` or `"GUID:<32hex>"`), not by class name.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .gitio import state_dir
from .util import decode

UNITY_ASSET_EXTS = (
    ".prefab", ".unity", ".asset", ".mat", ".controller", ".overridecontroller",
    ".anim", ".playable", ".shadergraph", ".vfx", ".uxml", ".uss",
    ".inputactions", ".preset", ".mixer", ".lighting", ".terrainlayer",
    ".asmdef", ".asmref",
)
UNITY_EVENT_EXTS = (".prefab", ".unity", ".asset")
CHUNK_BYTES = 2 * 1024 * 1024  # 2 MiB streaming chunks for large YAML assets (e.g. 38 MB TMP SDF fonts)
MAX_ASSET_BYTES = 128 * 1024 * 1024

_GUID_LINE = re.compile(r"(?m)^\s*guid:\s*([0-9a-fA-F]{32})\s*$")
_GUID_REF_BYTES = re.compile(rb"(?:guid:\s*|GUID:)([0-9a-fA-F]{32})\b")
_EVENT_METHOD_BYTES = re.compile(rb"(?m)^\s*(?:-\s*)?m_MethodName:\s*([A-Za-z_][A-Za-z0-9_]{1,120})\s*$")
_CS_TYPE = re.compile(
    r"(?m)^\s*(?:\[[^\]]*\]\s*)*(?:(?:public|internal|private|protected|abstract|sealed|static|partial|new|unsafe|readonly|ref)\s+)*"
    r"(?:class|struct|interface|enum|record)\s+([A-Za-z_]\w*)"
)
_MOVED_FROM = re.compile(
    r"\[\s*(?:UnityEngine\.Scripting\.APIUpdating\.)?MovedFrom\s*\(([^)]*)\)\s*\]",
    re.S,
)
_FORMERLY = re.compile(
    r"\[\s*(?:UnityEngine\.Serialization\.)?FormerlySerializedAs\s*\(\s*\"([A-Za-z_]\w*)\"\s*\)\s*\]"
)

_INDEX_LOCKS: dict[str, threading.Lock] = {}
_GLOBAL_LOCK = threading.Lock()


def _repo_lock(repo: Path) -> threading.Lock:
    key = str(Path(repo)).casefold()
    with _GLOBAL_LOCK:
        lk = _INDEX_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _INDEX_LOCKS[key] = lk
        return lk


def is_unity_ignored(path: str) -> bool:
    """Unity ignores folders ending with `~` (e.g. Samples~, Documentation~) or starting with `.`."""
    parts = path.replace("\\", "/").split("/")
    return any(p.endswith("~") or (p.startswith(".") and p not in (".", "..")) for p in parts[:-1]) or (
        bool(parts) and (parts[-1].endswith("~") or parts[-1].startswith("."))
    )


def guid_from_meta_text(text: str) -> str | None:
    m = _GUID_LINE.search(text[:2048])
    return m.group(1).lower() if m else None


def cs_types_in(text: str) -> list[str]:
    clean = re.sub(r"//[^\n]*|/\*.*?\*/", " ", text)
    return list(dict.fromkeys(_CS_TYPE.findall(clean)))


def moved_from_names(text: str) -> set[str]:
    """Extract old class names declared via `[MovedFrom(..., sourceClassName: "OldName")]` or positional args."""
    out: set[str] = set()
    if "MovedFrom" not in text:
        return out
    for m in _MOVED_FROM.finditer(text):
        body = m.group(1)
        named = re.search(r'sourceClassName\s*:\s*"([A-Za-z_]\w*)"', body)
        if named:
            out.add(named.group(1))
            continue
        strs = re.findall(r'"([A-Za-z_]\w*)"', body)
        if len(strs) >= 3:
            out.add(strs[2])
        elif len(strs) == 1:
            out.add(strs[0])
    return out


def formerly_serialized_names(text: str) -> set[str]:
    if "FormerlySerializedAs" not in text:
        return set()
    return set(_FORMERLY.findall(text))


def _guid_cache_path(repo: Path) -> Path:
    return state_dir(repo, make=False) / "unity-guids.json"


def _asset_cache_path(repo: Path) -> Path:
    return state_dir(repo, make=False) / "unity-asset-index.json"


def _atomic_write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def load_guid_map(repo: Path, files: list[str]) -> dict[str, str]:
    """Return `{asset_or_script_relpath: guid_32hex}` for all `.meta` files among `files` (parallel + mtime-cached)."""
    metas = [f for f in files if f.lower().endswith(".meta") and not is_unity_ignored(f)]
    if not metas:
        return {}
    repo = Path(repo)
    cache_file = _guid_cache_path(repo)
    with _repo_lock(repo):
        cached: dict = {}
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("version") == 1 and isinstance(raw.get("items"), dict):
                cached = raw["items"]
        except (OSError, ValueError):
            cached = {}

        def check_one(meta: str):
            p = repo / meta
            try:
                st = p.stat()
                sig = [st.st_size, st.st_mtime_ns]
            except OSError:
                return meta, None, False
            prev = cached.get(meta)
            if isinstance(prev, list) and len(prev) == 3 and prev[0] == sig[0] and prev[1] == sig[1]:
                return meta, [sig[0], sig[1], prev[2]], False
            try:
                with p.open("rb") as fh:
                    guid = guid_from_meta_text(decode(fh.read(2048))) or ""
            except OSError:
                return meta, None, False
            return meta, [sig[0], sig[1], guid], True

        out: dict[str, str] = {}
        new_items: dict = {}
        dirty = False
        workers = min(8, max(2, os.cpu_count() or 4))
        if len(metas) >= 64:
            with ThreadPoolExecutor(workers) as pool:
                rows = list(pool.map(check_one, metas))
        else:
            rows = [check_one(m) for m in metas]
        merged = dict(cached)
        for meta, entry, changed in rows:
            if entry is None:
                merged.pop(meta, None)
                dirty = True
                continue
            merged[meta] = entry
            if changed:
                dirty = True
            if entry[2]:
                out[meta[:-5]] = entry[2]
        # Prune only entries whose files were actually deleted from disk (never drop valid entries on subset calls)
        stale_keys = [k for k in merged if k not in {m for m, e, _ in rows if e is not None} and not (repo / k).exists()]
        for k in stale_keys:
            merged.pop(k, None)
            dirty = True

        if dirty:
            _atomic_write_json(cache_file, {"version": 1, "items": merged})
        return out


def duplicate_guids(repo: Path, files: list[str]) -> dict[str, list[str]]:
    """Return `{guid: [meta_relpaths]}` for any duplicate 32-hex GUID across non-ignored `.meta` files."""
    gmap = load_guid_map(repo, files)
    by_guid: dict[str, list[str]] = {}
    for target, guid in gmap.items():
        if guid:
            by_guid.setdefault(guid, []).append(target + ".meta")
    return {g: sorted(paths) for g, paths in by_guid.items() if len(paths) > 1}


def guids_for_files(repo: Path, files: list[str], target_files: list[str]) -> list[str]:
    """Return 32-hex GUIDs for `target_files` (e.g. `.cs` scripts or assets) using sibling `.meta` files."""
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


def _scan_asset_file(p: Path, capture_events: bool) -> tuple[list[str], list[str]] | None:
    """Stream-scan a Unity serialized asset in 2 MiB chunks for 32-hex GUIDs and UnityEvent `m_MethodName`."""
    try:
        size = p.stat().st_size
        if size > MAX_ASSET_BYTES:
            return None
        guids: set[str] = set()
        methods: set[str] = set()
        with p.open("rb") as fh:
            first = fh.read(CHUNK_BYTES)
            if first[:2] in (b"\xff\xfe", b"\xfe\xff"):
                # UTF-16 text asset: decode to UTF-8 so GUID/UnityEvent regexes scan it instead of skipping as binary
                rest = fh.read(MAX_ASSET_BYTES - len(first))
                enc = "utf-16-le" if first[:2] == b"\xff\xfe" else "utf-16-be"
                utf8 = (first[2:] + rest).decode(enc, errors="ignore").encode("utf-8", errors="ignore")
                for g in _GUID_REF_BYTES.findall(utf8):
                    guids.add(g.decode("ascii").lower())
                if capture_events and b"m_MethodName:" in utf8:
                    for m in _EVENT_METHOD_BYTES.findall(utf8):
                        try:
                            methods.add(m.decode("ascii"))
                        except UnicodeDecodeError:
                            pass
                return sorted(guids), sorted(methods)
            if b"\x00" in first[:4096]:
                return [], []  # binary Unity asset (not YAML text)
            chunk = first
            while chunk:
                for g in _GUID_REF_BYTES.findall(chunk):
                    guids.add(g.decode("ascii").lower())
                if capture_events and b"m_MethodName:" in chunk:
                    for m in _EVENT_METHOD_BYTES.findall(chunk):
                        try:
                            methods.add(m.decode("ascii"))
                        except UnicodeDecodeError:
                            pass
                nxt = fh.read(CHUNK_BYTES)
                if not nxt:
                    break
                # Keep 160-byte overlap so matches straddling chunk boundary are never missed
                chunk = chunk[-160:] + nxt
        return sorted(guids), sorted(methods)
    except OSError:
        return None


def update_asset_index(repo: Path, listed: list[str], until: float) -> tuple[dict, int, int]:
    """Incrementally index GUID references and UnityEvent method names across Unity YAML assets.

    Returns `(items_dict, total_assets, unread_count)` where
    `items_dict[rel] = [size, mtime_ns, [guid_32hex, ...], [method_name, ...]]`.
    """
    assets = [
        f for f in listed
        if os.path.splitext(f)[1].lower() in UNITY_ASSET_EXTS and not is_unity_ignored(f)
    ]
    if not assets:
        return {}, 0, 0
    repo = Path(repo)
    cache_file = _asset_cache_path(repo)
    with _repo_lock(repo):
        cached: dict = {}
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("version") == 2 and isinstance(raw.get("items"), dict):
                cached = raw["items"]
        except (OSError, ValueError):
            cached = {}

        to_scan: list[tuple[str, list[int], bool]] = []
        items: dict = {}
        unread = 0
        for rel in assets:
            p = repo / rel
            try:
                st = p.stat()
                sig = [st.st_size, st.st_mtime_ns]
            except OSError:
                continue
            prev = cached.get(rel)
            if isinstance(prev, list) and len(prev) == 4 and prev[0] == sig[0] and prev[1] == sig[1]:
                items[rel] = prev
            else:
                cap_ev = os.path.splitext(rel)[1].lower() in UNITY_EVENT_EXTS
                to_scan.append((rel, sig, cap_ev))

        dirty = False
        if to_scan:
            workers = min(4, max(1, (os.cpu_count() or 2) // 2))

            def worker(job):
                rel, sig, cap_ev = job
                if time.time() > until:
                    return rel, None
                res = _scan_asset_file(repo / rel, cap_ev)
                if res is None:
                    return rel, None
                return rel, [sig[0], sig[1], res[0], res[1]]

            if len(to_scan) >= 8:
                with ThreadPoolExecutor(workers) as pool:
                    results = list(pool.map(worker, to_scan))
            else:
                results = [worker(j) for j in to_scan]

            for rel, entry in results:
                if entry is None:
                    unread += 1
                    if rel in cached:
                        items[rel] = cached[rel]
                else:
                    items[rel] = entry
                    dirty = True

        merged = dict(cached)
        merged.update(items)
        stale_keys = [k for k in merged if k not in items and not (repo / k).exists()]
        for k in stale_keys:
            merged.pop(k, None)
            dirty = True
        if dirty:
            _atomic_write_json(cache_file, {"version": 2, "items": merged})
        return items, len(assets), unread


def asset_users(repo: Path, listed: list[str], targets: dict[str, str], until: float) -> dict:
    """Search Unity serialized assets for script/asset GUIDs using the incremental reverse index.

    targets: `{key: guid_32hex}`
    -> `{"users": {key: [asset_paths]}, "of": total_assets, "unread": n, "late": bool}`
    """
    if not targets:
        return {"users": {}, "of": 0, "unread": 0, "late": False}
    by_guid: dict[str, list[str]] = {}
    for k, g in targets.items():
        if g and len(g) == 32:
            by_guid.setdefault(g.lower(), []).append(k)
    if not by_guid:
        return {"users": {}, "of": 0, "unread": 0, "late": False}

    items, total, unread = update_asset_index(repo, listed, until)
    users: dict[str, list[str]] = {}
    for rel, entry in items.items():
        for g in entry[2]:
            keys = by_guid.get(g)
            if keys:
                for k in keys:
                    users.setdefault(k, []).append(rel)
    for k in users:
        users[k] = sorted(set(users[k]))
    return {"users": users, "of": total, "unread": unread, "late": unread > 0}


def method_users(repo: Path, listed: list[str], methods: list[str], until: float) -> dict:
    """Search Unity serialized `UnityEvent` `m_MethodName` entries via the incremental index.

    -> `{"users": {method_name: [asset_paths]}, "of": total_assets, "unread": n, "late": bool}`
    """
    wanted = {m for m in methods if m and len(m) >= 2}
    if not wanted:
        return {"users": {}, "of": 0, "unread": 0, "late": False}
    items, total, unread = update_asset_index(repo, listed, until)
    users: dict[str, list[str]] = {}
    for rel, entry in items.items():
        for mn in entry[3]:
            if mn in wanted:
                users.setdefault(mn, []).append(rel)
    for k in users:
        users[k] = sorted(set(users[k]))
    return {"users": users, "of": total, "unread": unread, "late": unread > 0}


def parse_asmdefs(repo: Path, listed: list[str], read=None) -> dict:
    """Parse Unity `.asmdef` and `.asmref` JSON files, resolving both name and `GUID:<32hex>` references.

    Returns:
        {
          "asmdefs": {path: {"name": str, "dir": str, "editor_only": bool, "root_ns": str, "raw_refs": list[str]}},
          "asmrefs": {path: {"dir": str, "raw_ref": str}},
          "edges": {src_path: [target_asmdef_path, ...]},
          "editor_dirs": [dir_prefix, ...],
        }
    """
    asmdef_paths = [f for f in listed if f.lower().endswith(".asmdef") and not is_unity_ignored(f)]
    asmref_paths = [f for f in listed if f.lower().endswith(".asmref") and not is_unity_ignored(f)]
    if not asmdef_paths and not asmref_paths:
        return {"asmdefs": {}, "asmrefs": {}, "edges": {}, "editor_dirs": []}

    repo = Path(repo)

    def _read_text(rel: str) -> str:
        if read is not None:
            lines = read(rel)
            if lines is not None:
                return "\n".join(lines)
        try:
            return decode((repo / rel).read_bytes())
        except OSError:
            return ""

    asmdefs: dict[str, dict] = {}
    by_name: dict[str, str] = {}
    editor_dirs: list[str] = []
    for p in asmdef_paths:
        try:
            data = json.loads(_read_text(p) or "{}")
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        name = str(data.get("name") or os.path.splitext(os.path.basename(p))[0]).strip()
        inc = data.get("includePlatforms") or []
        editor_only = isinstance(inc, list) and len(inc) > 0 and all(str(x) == "Editor" for x in inc)
        d = os.path.dirname(p)
        raw_refs = [str(r) for r in (data.get("references") or []) if isinstance(r, str) and r.strip()]
        asmdefs[p] = {
            "name": name,
            "dir": d,
            "editor_only": editor_only,
            "root_ns": str(data.get("rootNamespace") or "").strip(),
            "raw_refs": raw_refs,
        }
        if name:
            by_name[name] = p
        if editor_only and d:
            editor_dirs.append(d)

    gmap = load_guid_map(repo, listed)
    by_guid = {g.lower(): rel for rel, g in gmap.items() if rel.lower().endswith(".asmdef") and g}

    def _resolve_ref(spec: str) -> str | None:
        if spec.upper().startswith("GUID:"):
            return by_guid.get(spec[5:].strip().lower())
        return by_name.get(spec)

    edges: dict[str, list[str]] = {}
    for p, info in asmdefs.items():
        targets = []
        for spec in info["raw_refs"]:
            t = _resolve_ref(spec)
            if t and t != p and t not in targets:
                targets.append(t)
        if targets:
            edges[p] = targets

    asmrefs: dict[str, dict] = {}
    for p in asmref_paths:
        try:
            data = json.loads(_read_text(p) or "{}")
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        raw_ref = str(data.get("reference") or "").strip()
        d = os.path.dirname(p)
        asmrefs[p] = {"dir": d, "raw_ref": raw_ref}
        t = _resolve_ref(raw_ref) if raw_ref else None
        if t:
            edges[p] = [t]
            if asmdefs.get(t, {}).get("editor_only") and d:
                editor_dirs.append(d)

    return {"asmdefs": asmdefs, "asmrefs": asmrefs, "edges": edges, "editor_dirs": sorted(set(editor_dirs))}

