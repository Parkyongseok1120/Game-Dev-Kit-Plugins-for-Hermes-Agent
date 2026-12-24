#!/usr/bin/env python
"""Fail-closed bridge to the Node project-discovery SSOT, with a Python fallback where Node is not installed."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any


_CACHE_TTL_SECONDS = 60.0
_CACHE_LIMIT = 64
_CACHE_LOCK = threading.Lock()
_CACHE: dict[
    tuple[str, str, str, str, int, int, str, str, str, str],
    tuple[float, dict[str, Any]],
] = {}


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _agent_config_path(workspace: Path) -> Path:
    configured = str(os.environ.get("AGENT_MCP_CONFIG") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return (
        workspace
        / "lmstudio-unreal-agent-mcp"
        / "config"
        / "agent-mcp.json"
    ).resolve()


def _shared_config_path() -> Path | None:
    configured = str(os.environ.get("SHARED_UNREAL_CONFIG") or "").strip()
    return Path(configured).expanduser().resolve() if configured else None


_SKIP_DIRS = frozenset({
    ".git", ".vs", ".idea", "binaries", "deriveddatacache", "intermediate", "saved", "node_modules", ".gradle", ".cache",
    ".pytest_cache", ".pytest_tmp", "wrapper_runs", "data", "local_holdout_fixtures", "text_snapshot", "editor_export_jobs",
})
_FALLBACK_SECONDS = 10.0
_FALLBACK_LIMIT = 200


def _normalize_name(value: str) -> str:
    """Same rule as normalizeProjectName in unreal-project-discovery.js."""
    text = re.sub(r"\.uproject$", "", unicodedata.normalize("NFKC", str(value or "")).strip(), flags=re.IGNORECASE)
    return re.sub(r"[\s_-]+", "", text.casefold())


def _is_fixture(path: Path) -> bool:
    return any(part in {"test", "tests", "fixture", "fixtures"} or re.search(r"[_-]fixtures?$", part)
               for part in (p.casefold() for p in path.parts))


def _read_json(path: Path | None) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig")) if path else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _resolve_in_python(workspace: Path, target: str, config_path: Path, shared_path: Path | None) -> dict[str, Any]:
    """The rules of resolveExactProjectNameSelection, for installs that carry only the Python scripts."""
    wanted = _normalize_name(target)
    if not wanted:
        return {"ok": False, "errorCode": "INVALID_TARGET", "error": "target must contain a project name", "suggestions": []}
    config = {**_read_json(config_path), **_read_json(shared_path)}
    explicit = [r.strip() for r in str(os.environ.get("PROJECT_SEARCH_ROOTS") or "").split(os.pathsep) if r.strip()]
    configured = config.get("projectSearchRoots")
    explicit += [str(workspace / r) for r in (configured if isinstance(configured, list) else []) if isinstance(r, str) and r.strip()]
    home = Path.home()
    roots = [workspace, *(Path(r).expanduser() for r in explicit)]
    if not explicit:
        roots += [home / "Documents" / "Git", home / "Documents" / "Unreal Projects", home / "Unreal Projects"]
    try:
        depth = min(max(int(os.environ.get("PROJECT_SEARCH_MAX_DEPTH") or 4), 1), 8)
    except ValueError:
        depth = 4
    deadline = time.monotonic() + _FALLBACK_SECONDS
    found: dict[str, Path] = {}
    active = str(config.get("activeProject") or "").strip()
    if active and active.lower().endswith(".uproject") and Path(active).is_file():
        found[os.path.normcase(str(Path(active).resolve()))] = Path(active).resolve()
    complete = True
    seen_dirs: set[tuple[str, int]] = set()
    for root in roots:
        stack = [(root, 0)]
        while stack:
            if time.monotonic() > deadline or len(found) >= _FALLBACK_LIMIT:
                complete = False
                break
            folder, level = stack.pop()
            key = os.path.normcase(os.path.abspath(folder))
            if (key, level) in seen_dirs:
                continue
            seen_dirs.add((key, level))
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name)
            except OSError:
                continue
            for entry in entries:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                name = entry.name.casefold()
                if is_dir:
                    if level < depth and name not in _SKIP_DIRS and not name.startswith(("pytest-", "$recycle")):
                        stack.append((Path(entry.path), level + 1))
                elif name.endswith(".uproject"):
                    path = Path(entry.path).resolve()
                    if not _is_fixture(path):
                        found[os.path.normcase(str(path))] = path
    rows = []
    for path in found.values():
        data = _read_json(path)
        if data:                                    # a broken descriptor is no project, as in the Node resolver
            rows.append({"projectName": path.stem, "projectFile": path.name, "projectPath": str(path),
                         "projectDir": str(path.parent), "preferredTarget": f"{path.stem}Editor",
                         "engineAssociation": data.get("EngineAssociation") or None})
    exact = [r for r in rows if _normalize_name(r["projectName"]) == wanted]
    base = {"target": target, "normalizedName": wanted, "candidateCount": len(rows), "searchRoots": [str(r) for r in roots],
            "searchComplete": complete}
    if len(exact) == 1 and complete:
        return {**base, "ok": True, "errorCode": None, "error": None, "selectionReason": "exact-project-name",
                "selected": exact[0], "suggestions": []}
    short = lambda items: [{k: r[k] for k in ("projectName", "projectFile", "projectPath", "preferredTarget")} for r in items[:10]]
    if exact:
        code, why = (("PROJECT_NAME_AMBIGUOUS", "Multiple projects exactly match name") if len(exact) > 1 else
                     ("PROJECT_NAME_SEARCH_INCOMPLETE", "The search stopped early, so another project may share the name"))
        return {**base, "ok": False, "errorCode": code, "error": f'{why} "{target}".', "selected": None, "suggestions": short(exact)}
    near = [r for r in rows if (n := _normalize_name(r["projectName"])) and (n in wanted or wanted in n)]
    return {**base, "ok": False, "errorCode": "PROJECT_NAME_NOT_FOUND", "selected": None, "suggestions": short(near),
            "error": f'No project exactly matched name "{target}" under configured search roots.'}


def _remember(key: tuple, now: float, payload: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        if len(_CACHE) >= _CACHE_LIMIT:
            oldest = min(_CACHE, key=lambda candidate: _CACHE[candidate][0])
            _CACHE.pop(oldest, None)
        _CACHE[key] = (now, dict(payload))


def clear_project_name_resolution_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def resolve_project_name(
    workspace: Path,
    target: str,
    *,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    """Resolve one exact project name within configured, bounded search roots.

    Project discovery and matching remain owned by ``unreal-detect.js``.  This
    bridge only transports JSON and caches recent immutable results so repeated
    control turns do not rescan the configured roots.
    """

    root = workspace.expanduser().resolve()
    config_path = _agent_config_path(root)
    shared_path = _shared_config_path()
    normalized_target = str(target or "").strip()
    node = str(os.environ.get("NODE_BINARY") or "").strip() or shutil.which("node")
    try:
        process_cwd = os.getcwd()
    except OSError:
        process_cwd = ""
    key = (
        str(root),
        str(config_path),
        str(shared_path or ""),
        normalized_target,
        _mtime_ns(config_path),
        _mtime_ns(shared_path) if shared_path else 0,
        str(os.environ.get("PROJECT_SEARCH_ROOTS") or ""),
        str(os.environ.get("PROJECT_SEARCH_MAX_DEPTH") or ""),
        str(node or ""),
        process_cwd,
    )
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] <= _CACHE_TTL_SECONDS:
            return {**cached[1], "cacheHit": True}

    cli_path = (
        root
        / "lmstudio-unreal-agent-mcp"
        / "src"
        / "resolve-project-name-cli.js"
    )
    if not node or not cli_path.is_file():
        payload = _resolve_in_python(root, normalized_target, config_path, shared_path)
        if not payload["ok"]:
            payload["status"] = "await_user"
        payload["cacheHit"] = False
        _remember(key, now, payload)
        return payload

    request = {
        "workspaceRoot": str(root),
        "target": normalized_target,
    }
    if config_path.is_file():
        request["configPath"] = str(config_path)
    try:
        completed = subprocess.run(
            [node, str(cli_path)],
            input=json.dumps(request, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, float(timeout_seconds)),
            check=False,
        )
        stdout_lines = [line for line in completed.stdout.splitlines() if line.strip()]
        payload = json.loads(stdout_lines[-1]) if stdout_lines else {}
        if not isinstance(payload, dict):
            raise ValueError("resolver output was not a JSON object")
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError) as exc:
        payload = {
            "ok": False,
            "errorCode": "PROJECT_NAME_RESOLUTION_FAILED",
            "error": str(exc),
            "suggestions": [],
        }

    payload.setdefault("ok", False)
    payload.setdefault("suggestions", [])
    if not payload.get("ok"):
        payload.setdefault("status", "await_user")
    payload["cacheHit"] = False
    _remember(key, now, payload)
    return payload
