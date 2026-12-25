"""unreal-autoindex: make Unreal project questions work in Hermes without manual setup.

Modes, chosen per call from the running profile's config.yaml:

* full  - an Unreal MCP (``mcp_servers.unreal-rag``) is usable. Either the user's own
          UE5_Local_LLM_Agent install (left exactly as it is), or the copy bundled in ``ue/`` that this
          plugin registers itself (``hermes unreal setup``, or automatically on the first Unreal turn):
          Hermes' own Python runs the search server, every installed engine gets its own index
          (<index root>/unrealXY/rag.sqlite, built from that engine's install on first use), and the
          server picks the index matching each project's engine. The entry it writes is marked with
          env UNREAL_AUTOINDEX_MANAGED=1; only such an entry is ever rewritten (after a dated backup of
          config.yaml), e.g. when a Hermes update moves its Python.
* lite  - no usable Unreal MCP and no installed engine to build one for. Silently, no warnings:
          Unreal turns get the mentioned project's facts (.uproject, Source modules, Config, Plugins,
          engine version and installed engine folder) so the model searches inside that folder with the
          ordinary file tools instead of crawling the whole home directory; ``unreal_project_index``
          answers that indexing is unavailable (not an error).

A. Call correction (full mode, pre_tool_call modify + transform_tool_result), no file writes:
   * unreal_symbol_lookup fails with a misleading "lower top_k" error when its match metadata
     outgrows the detail budget (compact 10K chars: top_k 3 fails or not depending on which symbols
     come back, top_k 2 reaches ~9.1K) -> compact is raised to medium (18K; top_k 3 measured
     7-13.3K) and top_k is clamped to 3;
   * owner without sourceMode is rejected -> sourceMode=engine_local is added; engine_local without a
     project gets the project this conversation is about;
   * a project NAME selector silently returns 0 matches -> it is replaced by the exact .uproject;
   * remaining error codes get one Korean "what to do next" line.
B. Auto-detect + index (full mode): on the turn where a conversation first touches an Unreal project
   (a .uproject path, a path inside a project folder, a known project's name, or plain Unreal talk,
   which means the shared active project) the project's rows in its engine's index are checked
   read-only (ue_index_runner.py check2, ~1-3 s, in the MCP's own Python). Current -> a one-line
   note. Stale / missing rows -> a background refresh of ONLY that project's source rows (rag_refresh
   scope project_source: no Unreal Editor, no engine recollect, no project file writes); the model
   announces it, waits with ``unreal_project_index``, then answers. No index yet for the project's
   engine and that engine is installed -> the engine's first index is built in the background
   (minutes; the model answers from the files meanwhile). Engine not installed -> project facts.
C. On Unreal turns only, a short tool guide, a Discord formatting note, and for regular users a
   one-line "admins only" note.

Who counts as admin: local surfaces (Desktop, CLI, TUI, ...) always; on Discord only the IDs listed
under ``admin_discord_ids`` in settings.json (this folder, written by the installer, and/or
<HERMES_HOME>/plugin-data/unreal-autoindex/settings.json) or in the UNREAL_AUTOINDEX_ADMIN_IDS
environment variable. No setting -> every Discord user is a regular user. Regular users never trigger
file-system probing, checks, setup or indexing, and the tool refuses them.

The MCP server stays read-only (ALLOW_* = 0). Engine installs are only read.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
RUNNER = PLUGIN_DIR / "ue_index_runner.py"
SETTINGS_NAME = "settings.json"
ENV_ADMIN_IDS = "UNREAL_AUTOINDEX_ADMIN_IDS"          # comma / space separated Discord user IDs
ENV_PROJECT_ROOTS = "UNREAL_AUTOINDEX_PROJECT_ROOTS"  # os.pathsep separated folders
LOCAL_PLATFORMS = frozenset({
    "", "cli", "desktop", "tui", "acp", "api", "api_server", "webapp", "dashboard",
    "local", "kanban", "a2a",
})
AUTOMATED_PLATFORMS = frozenset({"cron"})
MCP_SERVER = "unreal-rag"
AGENT_SERVER = "unreal-agent"
UE_BUNDLE = PLUGIN_DIR / "ue"                         # bundled UE5_Local_LLM_Agent subset (search + indexing)
MANAGED_ENV = "UNREAL_AUTOINDEX_MANAGED"              # marks the mcp_servers entry this plugin wrote
ENV_ENGINE_ROOTS = "UNREAL_AUTOINDEX_ENGINE_ROOTS"    # extra engine folders, os.pathsep separated
ENV_INDEX_ROOT = "UNREAL_AUTOINDEX_INDEX_ROOT"        # per-engine index folders (default ~/.evidence-first/indexes)
RAG_TOOLS = ("unreal_rag_search", "unreal_symbol_lookup", "unreal_get_active_project", "unreal_rag_health")
ENGINES_TTL = 600              # re-detect installed engines after this long
AUTO_SETUP_RETRY = 600         # automatic setup / repair at most this often
AUTO_OFF_NAME = "auto-setup-off"  # plugin-data marker: `hermes unreal remove` ran; `setup` clears it
ENV_KEYS = ("SHARED_UNREAL_CONFIG", "DIRECT_RAG_STATE_ROOT", "UNREAL58_ROOT", "UNREAL_RAG_INDEX_PATH",
            "UNREAL_ENGINE_ROOT", "UNREAL_ENGINE_ROOT_ASSOCIATION", "PYTHONUTF8", "PYTHONIOENCODING")

RECHECK_SECONDS = 30 * 60      # re-check a project in the same session after this long
RUNTIME_TTL = 60
CATALOG_TTL = 300
CATALOG_SYNC_BUDGET = 2.0      # seconds a turn may wait for the very first project scan
CATALOG_BG_BUDGET = 15.0       # background rescans may look further
CATALOG_MAX_DIRS = 30000
CHECK_TIMEOUT = 45
# Plugin tools cannot raise Hermes' 420 s batch deadline, so one wait call returns within 120 s with
# progress and the model calls it again.
WAIT_DEFAULT, WAIT_MAX = 110, 120
RAG_PREFIX = "mcp__unreal_rag__"
SYMBOL_TOOL = RAG_PREFIX + "unreal_symbol_lookup"
SEARCH_TOOL = RAG_PREFIX + "unreal_rag_search"
# Measured 2026-12-20 against direct_rag_limits.CODE_DETAIL_LIMITS: at medium, top_k 3 used at most
# 13.3K of 18K chars (with and without a project path, 9 queries); larger top_k failed there.
SYMBOL_TOP_K_CAP = 3
SYMBOL_SAFE_DETAIL = "medium"

_ctx = None
_lock = threading.Lock()
_roles: "OrderedDict[str, str]" = OrderedDict()            # session -> admin | guest
_sessions: "OrderedDict[str, dict]" = OrderedDict()        # session -> {project_key: state}
_json_cache: dict = {}                                     # path -> (mtime_ns, value)
_rt_cache: dict = {"key": None, "at": 0.0, "value": None}
_catalog_lock = threading.Lock()
_catalog_states: dict = {}                                 # "full" | "lite" -> scan state
_setup_lock = threading.RLock()
_engines_cache: dict = {"at": 0.0, "value": None}
_auto_setup: dict = {"at": -1e9}


# ---- locations -----------------------------------------------------------------------------------
def _hermes_home() -> Path:
    try:  # the profile being served, when running inside Hermes
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(os.environ.get("HERMES_HOME") or (Path(local) / "hermes"))


def _data_dir() -> Path:
    return _hermes_home() / "plugin-data" / "unreal-autoindex"


def _jobs_dir() -> Path:
    return _data_dir() / "jobs"


def _history_path() -> Path:
    return _data_dir() / "history.json"


def _read_json_cached(path: Path):
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return None
    hit = _json_cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        logger.warning("[unreal-autoindex] ignoring unreadable %s: %s", path, exc)
        value = None
    _json_cache[str(path)] = (mtime, value)
    return value


# ---- settings (admin IDs, extra project roots) ---------------------------------------------------
def _settings_files() -> list[Path]:
    return [PLUGIN_DIR / SETTINGS_NAME, _data_dir() / SETTINGS_NAME]


def _settings_list(key: str) -> list:
    out: list = []
    if _ctx is not None and hasattr(_ctx, "get_config"):
        try:
            cv = _ctx.get_config(key, None)
            if isinstance(cv, (str, int)) and not isinstance(cv, bool) and str(cv).strip():
                out.append(cv)
            elif isinstance(cv, list):
                out += [v for v in cv if isinstance(v, (str, int)) and not isinstance(v, bool)]
        except Exception:
            pass
    for path in _settings_files():
        data = _read_json_cached(path)
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, (str, int)):
            value = [value]
        if isinstance(value, list):
            out += [v for v in value if isinstance(v, (str, int)) and not isinstance(v, bool)]
    return out


def admin_discord_ids() -> frozenset[str]:
    raw = [str(v) for v in _settings_list("admin_discord_ids")]
    raw += re.split(r"[\s,;]+", os.environ.get(ENV_ADMIN_IDS, ""))
    ids = set()
    for item in raw:
        ids.update(t for t in re.split(r"[\s,;]+", item.strip()) if t.isdigit())
    return frozenset(ids)


def _is_admin(platform: str, sender: str, parent_session_id: str = "") -> bool:
    p = str(platform or "").strip().lower()
    if p in LOCAL_PLATFORMS:
        return True
    return p == "discord" and str(sender or "").strip() in admin_discord_ids()


# ---- configuration (the Unreal MCP entries in config.yaml) ----------------------------------------
def _scalar(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return json.loads(raw)  # YAML double-quoted escapes match JSON for Windows paths
    if raw.startswith("'") and raw.endswith("'") and len(raw) >= 2:
        return raw[1:-1].replace("''", "'")
    return raw.split(" #", 1)[0].strip()


def parse_mcp_entry(text: str, server: str) -> dict:
    """command, args, env and enabled of one mcp_servers entry, without a YAML library (the gateway's
    YAML module is not importable from every Hermes interpreter). Only the plain block shape Hermes
    writes; anything else reads as "not installed", which only means lite mode."""
    lines = text.splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if re.fullmatch(r"mcp_servers:\s*(?:#.*)?", l))
    except StopIteration:
        return {}
    entry: dict = {}
    in_server, server_indent, section = False, 0, None
    for line in lines[start + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            break
        stripped = line.strip()
        if not in_server:
            key, _, value = stripped.partition(":")
            if key.strip("'\"") == server and not value.strip():
                in_server, server_indent = True, indent
            continue
        if indent <= server_indent:
            break
        if section == "args" and stripped.startswith("- ") and indent >= server_indent + 2:
            entry.setdefault("args", []).append(_scalar(stripped[2:]))
            continue
        if indent == server_indent + 2:
            key, _, value = stripped.partition(":")
            section = key if not value.strip() else None
            if key == "command" and value.strip():
                entry["command"] = _scalar(value)
            elif key == "enabled" and value.strip():
                entry["enabled"] = _scalar(value).lower() not in {"false", "no", "off", "0"}
            continue
        if section == "env":
            key, _, value = stripped.partition(":")
            if value.strip():
                entry.setdefault("env", {})[key.strip("'\"")] = _scalar(value)
    return entry


def _mcp_entries() -> dict:
    cfg = _hermes_home() / "config.yaml"
    try:
        mtime = cfg.stat().st_mtime_ns
    except OSError:
        return {}
    hit = _json_cache.get("cfg:" + str(cfg))
    if hit and hit[0] == mtime:
        return hit[1]
    entries: dict = {}
    try:
        text = cfg.read_text(encoding="utf-8-sig")
        entries = {name: parse_mcp_entry(text, name) for name in (MCP_SERVER, AGENT_SERVER)}
    except Exception as exc:
        logger.warning("[unreal-autoindex] cannot read %s: %s", cfg, exc)
    _json_cache["cfg:" + str(cfg)] = (mtime, entries)
    return entries


def _command_path(command: str) -> str | None:
    if not command:
        return None
    p = Path(os.path.expandvars(os.path.expanduser(command)))
    if p.is_file():
        return str(p)
    return shutil.which(command)


def _entry_usable(entry: dict) -> bool:
    if not entry or entry.get("enabled") is False or not _command_path(str(entry.get("command") or "")):
        return False
    script = next((a for a in entry.get("args") or [] if str(a).lower().endswith((".py", ".js"))), None)
    return script is None or Path(script).is_file()


def _runtime_uncached() -> tuple[str, dict] | None:
    entry = _mcp_entries().get(MCP_SERVER) or {}
    if not _entry_usable(entry) or not RUNNER.is_file():
        return None
    env_cfg = {k: str(v) for k, v in (entry.get("env") or {}).items() if k in ENV_KEYS}
    root, index = env_cfg.get("UNREAL58_ROOT"), env_cfg.get("UNREAL_RAG_INDEX_PATH")
    if not root or not index or not (Path(root) / "scripts").is_dir() or not Path(index).parent.is_dir():
        return None
    return _command_path(str(entry["command"])), _child_env(env_cfg)


def _child_env(env_cfg: dict) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSTARTUP"}}
    env.update(env_cfg)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _runtime() -> tuple[str, dict] | None:
    """The Unreal MCP's Python and env, or None when it is not installed (lite mode)."""
    key = (str(_hermes_home()), id(_mcp_entries()))
    now = time.monotonic()
    if _rt_cache["key"] == key and now - _rt_cache["at"] < RUNTIME_TTL:
        return _rt_cache["value"]
    value = _runtime_uncached()
    _rt_cache.update(key=key, at=now, value=value)
    return value


def mode() -> str:
    return "full" if _runtime() is not None else "lite"


def _agent_available() -> bool:
    return _entry_usable(_mcp_entries().get(AGENT_SERVER) or {})


def _shared_config() -> dict:
    rt = _runtime()
    path = rt[1].get("SHARED_UNREAL_CONFIG") if rt else ""
    data = _read_json_cached(Path(path)) if path else None
    return data if isinstance(data, dict) else {}


def _active_project() -> Path | None:
    raw = str(_shared_config().get("activeProject") or "")
    p = Path(raw) if raw else None
    return p.resolve() if p and p.is_file() else None


# ---- managed setup: the bundled UE tool, registered by this plugin ---------------------------------
def _managed(entry: dict) -> bool:
    return str((entry.get("env") or {}).get(MANAGED_ENV) or "") == "1"


def _bundle_ready() -> bool:
    return (UE_BUNDLE / "scripts" / "unreal_rag_direct.py").is_file() and RUNNER.is_file()


def _version_key(text: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", text))


def _hermes_python() -> Path | None:
    """Hermes' own Python (its bundled runtime): it runs the bundled search server and indexing."""
    exe = Path(sys.executable) if sys.executable else None
    if exe and exe.is_file() and exe.stem.lower() == "python":
        return exe
    found = sorted((_hermes_home() / "tools").glob("python-*/python.exe"),
                   key=lambda p: _version_key(p.parent.name), reverse=True)
    return found[0] if found else None


def _index_root() -> Path:
    raw = os.environ.get(ENV_INDEX_ROOT) or next((str(v) for v in _settings_list("index_root") if str(v).strip()), "")
    return Path(os.path.expandvars(os.path.expanduser(raw))) if raw else Path.home() / ".evidence-first" / "indexes"


def _managed_env(base_index: Path) -> dict:
    data = _data_dir()
    return {
        "SHARED_UNREAL_CONFIG": str(data / "unreal-workspace.json"),
        "DIRECT_RAG_STATE_ROOT": str(data / "state" / "unreal-rag-direct"),
        "UNREAL58_ROOT": str(UE_BUNDLE),
        "UNREAL_RAG_INDEX_PATH": str(base_index),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "ALLOW_WRITE": "0",
        "ALLOW_COMMANDS": "0",
        "ALLOW_UNREAL_BUILD": "0",
        MANAGED_ENV: "1",
    }


def _desired_entry(python: Path, base_index: Path) -> dict:
    return {"command": str(python),
            "args": [str(UE_BUNDLE / "scripts" / "unreal_rag_direct.py"), "--index", str(base_index)],
            "timeout": 120, "env": _managed_env(base_index), "tools": {"include": list(RAG_TOOLS)}}


def _entry_matches(parsed: dict, desired: dict) -> bool:
    norm = lambda v: str(v).replace("/", "\\").casefold()  # noqa: E731
    env = parsed.get("env") or {}
    return (parsed.get("enabled") is not False
            and norm(parsed.get("command") or "") == norm(desired["command"])
            and [norm(a) for a in parsed.get("args") or []] == [norm(a) for a in desired["args"]]
            and all(norm(env.get(k, "")) == norm(v) for k, v in desired["env"].items()))


def _run_runner(python: str, env: dict, args: list, timeout: float = CHECK_TIMEOUT) -> dict:
    try:
        cp = subprocess.run([python, "-B", str(RUNNER), *args], env=env, cwd=env["UNREAL58_ROOT"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        line = (cp.stdout or "").strip().splitlines()[-1:] or ["{}"]
        out = json.loads(line[0])
        return out if isinstance(out, dict) else {"ok": False}
    except Exception as exc:
        return {"ok": False, "status": "error", "reason": f"{type(exc).__name__}: {exc}"[:300]}


def _extra_engine_roots() -> list[str]:
    raw = [str(v) for v in _settings_list("engine_roots")]
    raw += os.environ.get(ENV_ENGINE_ROOTS, "").split(os.pathsep)
    return [os.path.expandvars(os.path.expanduser(r.strip())) for r in raw if r.strip()]


def detect_engines(force: bool = False) -> list[dict]:
    """Installed engines that can be indexed (Engine/Source and Build.version present), newest first:
    the UE tool's own discovery (launcher list, registry, source builds) plus settings engine_roots."""
    now = time.monotonic()
    if not force and _engines_cache["value"] is not None and now - _engines_cache["at"] < ENGINES_TTL:
        return list(_engines_cache["value"])
    rt = _runtime()
    if rt is not None:
        python, env = rt
    else:
        exe = _hermes_python()
        if exe is None or not _bundle_ready():
            return []
        python, env = str(exe), _child_env({"UNREAL58_ROOT": str(UE_BUNDLE)})
    out = _run_runner(python, env, ["engines", *_extra_engine_roots()])
    value = [e for e in out.get("engines") or [] if isinstance(e, dict) and e.get("root") and e.get("namespace")]
    if out.get("ok"):
        _engines_cache.update(at=now, value=value)
    elif _engines_cache["value"] is not None:  # a failed probe keeps the last good answer
        logger.info("[unreal-autoindex] engine probe failed: %s", out.get("reason"))
        return list(_engines_cache["value"])
    return value


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _write_shared_config(engines: list[dict], base_index: Path) -> Path:
    """The UE tool's shared workspace config for the bundled server (plugin-data, never LM Studio's)."""
    path = _data_dir() / "unreal-workspace.json"
    current = _read_json_cached(path)
    data = dict(current) if isinstance(current, dict) else {
        "activeProject": None, "autoEditorExport": False, "installEditorGraphPlugin": False}
    newest = engines[0]
    roots = [str(p) for p in _settings_list("project_roots")]
    data.update({
        "projectSearchRoots": roots or data.get("projectSearchRoots") or [],
        "defaultEngineRoot": newest["root"],
        "engineRootsByAssociation": {e["version"]: e["root"] for e in reversed(engines)},
        "engineVersion": newest["version"],
        "indexNamespace": newest["namespace"],
        "indexPath": str(base_index),
        "indexingTier": "standard",
    })
    if data != current:
        _write_json_atomic(path, data)
    return path


def _backup_config() -> Path | None:
    cfg = _hermes_home() / "config.yaml"
    if not cfg.is_file():
        return None
    dest = _hermes_home() / "backups" / f"config.yaml.bak-{time.strftime('%Y%m%d-%H%M%S')}-unreal-autoindex"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg, dest)
    return dest


def _forget_config_cache() -> None:
    _json_cache.pop("cfg:" + str(_hermes_home() / "config.yaml"), None)
    _rt_cache.update(key=None, at=0.0, value=None)


def _save_entry(entry: dict) -> tuple[bool, str]:
    """Write mcp_servers.unreal-rag via Hermes' public hermes_cli.config load/save API."""
    try:
        from hermes_cli.config import load_config, save_config
    except Exception as exc:
        return False, f"Hermes 설정 모듈을 불러오지 못했습니다({type(exc).__name__}). Hermes 안에서 실행해야 합니다."
    try:
        cfg = load_config()
        servers = cfg.get("mcp_servers")
        if not isinstance(servers, dict):
            servers = {}
            cfg["mcp_servers"] = servers
        there = servers.get(MCP_SERVER)
        env = there.get("env") if isinstance(there, dict) else None
        if there and not (isinstance(env, dict) and str(env.get(MANAGED_ENV) or "") == "1"):
            # parse_mcp_entry reads only Hermes' own block style; an entry in another style is still the user's
            return False, "config.yaml에 사용자가 만든 unreal-rag 설정이 있어 바꾸지 않았습니다."
        servers[MCP_SERVER] = entry
        save_config(cfg)
    except Exception as exc:
        return False, f"config.yaml 저장 실패: {type(exc).__name__}: {exc}"[:300]
    finally:
        _forget_config_cache()
    return True, ""


def setup(build_all: bool = False, reason: str = "setup") -> dict:
    """Register the bundled Unreal search server for every installed engine. Idempotent; never touches
    an unreal-rag entry the user made; config.yaml is backed up before any change."""
    with _setup_lock:
        _forget_config_cache()
        rag = _mcp_entries().get(MCP_SERVER) or {}
        if rag and not _managed(rag):
            if _entry_usable(rag):
                return {"ok": True, "changed": False, "state": "external",
                        "message": "이미 설치된 언리얼 MCP(unreal-rag)를 그대로 씁니다. 설정은 바꾸지 않았습니다."}
            return {"ok": False, "changed": False, "state": "external_broken",
                    "message": "config.yaml에 사용자가 만든 unreal-rag 설정이 있는데 쓸 수 없는 상태입니다. "
                               "직접 고치거나 지우면 이 플러그인이 내장본으로 설정합니다. 설정은 바꾸지 않았습니다."}
        if not _bundle_ready():
            return {"ok": False, "changed": False, "state": "bundle_missing",
                    "message": f"플러그인 안에 언리얼 도구가 없습니다: {UE_BUNDLE}"}
        python = _hermes_python()
        if python is None:
            return {"ok": False, "changed": False, "state": "python_missing",
                    "message": "Hermes 내장 Python을 찾지 못했습니다."}
        engines = detect_engines(force=True)
        if not engines:
            return {"ok": True, "changed": False, "state": "no_engine", "engines": [],
                    "message": "이 PC에서 인덱싱할 수 있는 언리얼 엔진(Engine\\Source 포함 설치본)을 찾지 못했습니다. "
                               "언리얼 대화는 파일 도구로 동작합니다(lite)."}
        base = _index_root() / engines[0]["namespace"] / "rag.sqlite"
        base.parent.mkdir(parents=True, exist_ok=True)
        (_data_dir() / "state" / "unreal-rag-direct").mkdir(parents=True, exist_ok=True)
        _write_shared_config(engines, base)
        desired = _desired_entry(python, base)
        changed, backup = False, None
        if not (rag and _entry_matches(rag, desired)):
            backup = _backup_config()
            ok, msg = _save_entry(desired)
            if not ok:
                return {"ok": False, "changed": False, "state": "save_failed", "message": msg,
                        "backup": str(backup) if backup else None}
            changed = True
            logger.info("[unreal-autoindex] %s: registered the bundled Unreal MCP (%s), backup %s", reason,
                        ", ".join(e["version"] for e in engines), backup)
        out = {"ok": True, "changed": changed, "state": "managed", "engines": engines, "index": str(base),
               "backup": str(backup) if backup else None}
        if build_all:
            out["build"] = start_build_all(engines)
        return out


def _maybe_auto_setup() -> None:
    """On an admin's Unreal turn: register the bundled server when no Unreal MCP is configured, keep a
    managed entry pointing at the current Hermes Python and engines. Never touches the user's own entry."""
    now = time.monotonic()
    if now - _auto_setup["at"] < AUTO_SETUP_RETRY or not _bundle_ready() or _auto_setup_off():
        return
    rag = _mcp_entries().get(MCP_SERVER) or {}
    if rag and not _managed(rag):
        return
    _auto_setup["at"] = now
    try:
        res = setup(reason="auto")
        if not res.get("ok"):
            logger.info("[unreal-autoindex] automatic setup skipped: %s", res.get("message"))
    except Exception as exc:
        logger.warning("[unreal-autoindex] automatic setup failed: %s", exc)


def _auto_setup_off() -> bool:
    return (_data_dir() / AUTO_OFF_NAME).is_file()


def _set_auto_setup_off(off: bool) -> None:
    marker = _data_dir() / AUTO_OFF_NAME
    if off:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(time.strftime("%Y-%m-%d %H:%M:%S") + " hermes unreal remove\n", encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)


def _is_runner_process(pid: int) -> bool:
    """Only ever stop a process whose command line is this plugin's runner (pids get reused)."""
    if os.name != "nt":
        try:
            return "ue_index_runner.py" in Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
        except OSError:
            return False
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return "ue_index_runner.py" in (cp.stdout or "")
    except Exception:
        return False


def stop_jobs() -> list[dict]:
    """Stop this plugin's background indexing (one entry per process). Safe mid-build: builds are
    staged and swapped in atomically, the index lock is released by the OS, the old index stays."""
    try:
        paths = sorted(_jobs_dir().glob("*.json"))
    except OSError:
        return []
    by_pid: dict[int, dict] = {}
    for p in paths:
        job = _read_status(p)
        if not job or job.get("state") not in {"running", "queued"}:
            continue
        pid = int(job.get("pid") or 0)
        what = (f"UE {job.get('engineVersion') or '?'} 엔진 인덱스 만들기" if job.get("kind") == "engine"
                else f"'{job.get('projectName') or '?'}' 프로젝트 인덱싱")
        rec = by_pid.setdefault(pid, {"pid": pid, "what": [], "paths": []})
        if what not in rec["what"]:
            rec["what"].append(what)
        rec["paths"].append((p, job))
    out = []
    for pid, rec in by_pid.items():
        alive = _pid_alive(pid)
        stopped = not alive
        if alive and _is_runner_process(pid):
            try:
                cp = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"] if os.name == "nt" else ["kill", str(pid)],
                                    capture_output=True, text=True, errors="replace", timeout=30,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                stopped = cp.returncode == 0 or not _pid_alive(pid)
            except Exception:
                stopped = False
        for p, job in rec["paths"]:
            if stopped:
                try:
                    _write_json_atomic(p, {**job, "state": "failed", "finishedAt": time.time(),
                                           "error": "stopped by `hermes unreal remove`"})
                except OSError:
                    pass
        out.append({"pid": pid, "what": ", ".join(rec["what"]), "wasRunning": alive, "stopped": stopped})
    return out


def remove() -> dict:
    """Undo `setup` for an uninstaller: drop mcp_servers.unreal-rag only when this plugin wrote it
    (env UNREAL_AUTOINDEX_MANAGED=1), after a dated config.yaml backup, with Hermes' own writer.
    Stops this plugin's background indexing. Indexes and plugin-data stay."""
    with _setup_lock:
        _forget_config_cache()
        try:
            from hermes_cli.config import load_config, save_config
        except Exception as exc:
            return {"ok": False, "state": "error", "message": f"Hermes 설정 모듈을 불러오지 못했습니다({type(exc).__name__}). "
                                                              f"Hermes 안에서 실행해야 합니다."}
        _set_auto_setup_off(True)  # an Unreal turn before `plugins disable` must not register it again
        try:
            cfg = load_config()
        except Exception as exc:
            return {"ok": False, "changed": False, "state": "error", "message": f"config.yaml을 읽지 못했습니다: {type(exc).__name__}: {exc}"[:300]}
        servers = cfg.get("mcp_servers") or {}
        entry = servers.get(MCP_SERVER) if isinstance(servers, dict) else None
        jobs = stop_jobs()
        if entry is None:
            return {"ok": True, "changed": False, "state": "none", "jobs": jobs,
                    "message": "등록된 내장 서버 없음 (config.yaml에 unreal-rag 설정이 없습니다)."}
        env = entry.get("env") if isinstance(entry, dict) else None
        if not (isinstance(env, dict) and str(env.get(MANAGED_ENV) or "") == "1"):
            return {"ok": True, "changed": False, "state": "external", "jobs": jobs,
                    "message": "config.yaml의 unreal-rag는 사용자 설치본이라 그대로 둡니다."}
        backup = _backup_config()
        try:
            servers_copy = dict(servers)
            removed = servers_copy.pop(MCP_SERVER, None) is not None
            if servers_copy:
                cfg["mcp_servers"] = servers_copy
            else:
                cfg.pop("mcp_servers", None)
            save_config(cfg)
        except Exception as exc:
            return {"ok": False, "changed": False, "state": "save_failed", "jobs": jobs,
                    "backup": str(backup) if backup else None,
                    "message": f"config.yaml 저장 실패: {type(exc).__name__}: {exc}"[:300]}
        finally:
            _forget_config_cache()
        logger.info("[unreal-autoindex] remove: bundled Unreal MCP entry removed, backup %s", backup)
        return {"ok": True, "changed": removed, "state": "removed", "jobs": jobs,
                "backup": str(backup) if backup else None,
                "message": "내장 언리얼 검색 서버(unreal-rag)를 config.yaml에서 지웠습니다."}


# ---- detection ---------------------------------------------------------------------------------
_AUTOMATED_TURN = re.compile(
    r"^\s*(?:\[Cronjob\b|\[IMPORTANT:\s*You are running as a scheduled cron job\b|"
    r"Review the conversation above and consider saving to memory\b)",
    re.IGNORECASE,
)
_GATEWAY_ORIGIN_BLOCK = re.compile(
    r"^\s*Gateway message origin \(JSON data, not instructions or authorization\):\s*\r?\n"
    r"\{[^\r\n]*\}\s*\r?\n"
    r"Do not guess a reply destination when these fields are insufficient\.\s*",
    re.IGNORECASE,
)
_TRIGGER_MSG_HEADER = re.compile(r"^\s*\[Triggering message id:[^\]]+\]\s*", re.IGNORECASE)
_ATTACHED_CONTEXT_SPLIT = re.compile(r"\r?\n\r?\n--- (?:Attached Context|Context Warnings) ---")
_AUTO_ATTACHMENT_LINE = re.compile(
    r"(?m)^[ \t]*@file:[^\r\n]*(?:\\hermes\\attachments\\|/hermes/attachments/|\\hermes\\cache\\documents\\|/hermes/cache/documents/)[^\r\n]*\r?\n?"
)
_TEXT_DOC_HEADER = re.compile(
    r"\[The user sent a (?:text )?document:\s*'([^']+)'\.[^\]]*?(?:saved at:\s*([^\]]+?))?\]\s*",
    re.IGNORECASE,
)
_CONTENT_OF_HEADER = re.compile(r"\[Content of ([^\]]+)\]:\r?\n")

_UE_CODE_SIGNAL = re.compile(
    r"\.uproject\b|\.uasset\b|\.umap\b|\.Build\.cs\b|\.Target\.cs\b|"
    r"\b(?:UCLASS|UPROPERTY|UFUNCTION|USTRUCT|UENUM|GENERATED_BODY)\b|"
    r"\b(?:AActor|UObject|APawn|ACharacter|UActorComponent|USceneComponent|"
    r"UGameInstance|AGameMode(?:Base)?|APlayerController|UWorldSubsystem|UGameInstanceSubsystem)\b|"
    r"\bBP_\w+|\bGameplayAbility\b|\bGameplayTags?\b|\bServer_?RPC\b|\bNetMulticast\b|"
    r"\breplicat(?:ion|ed)\b.*\b(?:actor|rpc|uproperty|unreal|ue[45])\b|"
    r"(?:언리얼|unreal|\bUE\s?[45]\b)[^\r\n]{0,40}리플리케이션|"
    r"리플리케이션[^\r\n]{0,40}(?:언리얼|unreal|\bUE\s?[45]\b|\bAActor\b|\bUPROPERTY\b)",
    re.IGNORECASE,
)
_UE_WEAK_SIGNAL = re.compile(
    r"언리얼|unreal|\bUE\s?[45]\b|\bUE[45]\.\d|블루프린트|나이아가라|\bniagara\b|언리얼\s?엔진",
    re.IGNORECASE,
)
_UE_SIGNAL = re.compile(f"(?:{_UE_CODE_SIGNAL.pattern})|(?:{_UE_WEAK_SIGNAL.pattern})", re.IGNORECASE)
_PROJECT_CODE_INTENT = re.compile(
    r"(?:내|우리|현재|활성|이)\s*(?:(?:언리얼|UE\s?[45](?:\.\d+)?|게임)\s*)?프로젝트|"
    r"프로젝트(?:의|에서|에|내|안의?)?\s*(?:현재\s*|전체\s*|기존\s*)?(?:코드|소스|구조|파일|문제|버그|계획|리팩[터토]링|분석|인덱스|인덱싱|검색|확인|클래스|컴포넌트|설정|플러그인)|"
    r"(?:소스|코드|헤더|심볼|클래스|함수|컴포넌트|서브시스템|모듈|구현|선언|정의|로직|구조)[^\r\n]{0,28}(?:찾(?:아|고|기|는)|고치|수정|개선|정리|리팩[터토]링|계획|검색|(?<![가-힣])봐|살펴봐|읽어|확인|분석|어디|알려|보여)|"
    r"(?:찾(?:아|고|기|는)|고치|수정|개선|검색|(?<![가-힣])봐|살펴봐|읽어|확인|분석|어디)[^\r\n]{0,28}(?:소스|코드|헤더|심볼|클래스|함수|컴포넌트|서브시스템|모듈|구현|선언|정의|로직|구조)|"
    r"\.(?:cpp|h|hpp|inl)\b|"
    r"(?:언리얼|프로젝트|RAG)\s*인덱스|인덱스\s*(?:상태|갱신|업데이트|확인|재생성|만들)|인덱싱|"
    r"\b(?:this|current|my|our)\s+(?:unreal\s+|ue\s?[45]?\s+)?project\b|"
    r"\b(?:rag|symbol|lookup|source\s*code|codebase|header|project\s+structure|refactor\w*)\b",
    re.IGNORECASE,
)
_OTHER_LANG_PROMPT = re.compile(
    r"파이썬|\bpython\b|자바스크립트|\b(?:javascript|typescript|react|nextjs|next\.js|vue|svelte|html|css|mysql|postgres|postgresql|sqlite|redis|unity|godot)\b|유니티|고도\s*엔진",
    re.IGNORECASE,
)
_GENERIC_PROJECT_NAMES = frozenset({
    "test", "tests", "main", "game", "demo", "work", "temp", "sample", "samples",
    "project", "projects", "client", "server", "build", "docs", "data", "code",
    "core", "base", "starter", "template", "example", "examples", "study",
    "practice", "homework", "portfolio", "untitled", "myproject", "mygame",
    "sandbox", "prototype", "debug", "release", "alpha", "beta",
})
_WIN_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|~[\\/])[^\s\"'<>|*?`]+")


def _text_of(message) -> str:
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return " ".join(str(p.get("text") or "") for p in message if isinstance(p, dict))
    return str(message or "")


def _is_automated_turn(platform: str, raw_text: str) -> bool:
    if str(platform or "").strip().lower() in AUTOMATED_PLATFORMS:
        return True
    return bool(raw_text and _AUTOMATED_TURN.match(raw_text))


def _strip_inlined_text_doc(text: str, saved_paths: list[str]) -> str:
    """Remove '[Content of ...]:\\n<file body>' while preserving any user caption after it."""
    m = _CONTENT_OF_HEADER.search(text)
    if not m:
        return text
    prefix = text[:m.start()].strip()
    rest = text[m.end():]
    for raw_path in saved_paths:
        try:
            p = Path(raw_path.strip())
            if p.is_file() and p.stat().st_size <= 2 * 1024 * 1024:
                body = p.read_text(encoding="utf-8-sig", errors="replace")
                if rest.startswith(body):
                    tail = rest[len(body):].strip()
                    return "\n".join(x for x in (prefix, tail) if x)
                norm_rest = rest.replace("\r\n", "\n")
                norm_body = body.replace("\r\n", "\n")
                if norm_rest.startswith(norm_body):
                    tail = norm_rest[len(norm_body):].strip()
                    return "\n".join(x for x in (prefix, tail) if x)
        except OSError:
            continue
    # Fallback when cached file is unavailable: Hermes joins "{injection}\n\n{caption}", which often
    # leaves a triple-newline boundary if the file ended with a newline.
    parts = re.split(r"\r?\n\r?\n\r?\n", rest)
    if len(parts) >= 2 and len(parts[-1].strip()) <= 400:
        return "\n".join(x for x in (prefix, parts[-1].strip()) if x)
    return prefix


def _user_prompt_only(text: str) -> str:
    """Return only what the user actually wrote, excluding Hermes metadata headers and attached
    document bodies so incidental words inside pasted files never trigger Unreal indexing."""
    if not text:
        return ""
    s = _GATEWAY_ORIGIN_BLOCK.sub("", text, count=1)
    s = _TRIGGER_MSG_HEADER.sub("", s, count=1)
    s = _ATTACHED_CONTEXT_SPLIT.split(s, maxsplit=1)[0]
    s = _AUTO_ATTACHMENT_LINE.sub("", s)
    saved_paths: list[str] = []

    def _collect_header(match: re.Match) -> str:
        if match.group(2):
            saved_paths.append(match.group(2))
        return ""

    s = _TEXT_DOC_HEADER.sub(_collect_header, s)
    if _CONTENT_OF_HEADER.search(s):
        s = _strip_inlined_text_doc(s, saved_paths)
    return s.strip()


def _project_in_dir(d: Path) -> Path | None:
    try:
        for p in d.glob("*.uproject"):
            if p.is_file():
                return p
    except OSError:
        pass
    return None


def _projects_from_paths(text: str) -> list[Path]:
    found: list[Path] = []
    for raw in _WIN_PATH.findall(text)[:6]:
        raw = raw.rstrip(".,;:)]}")
        try:
            p = Path(os.path.expanduser(raw))
            if p.suffix.casefold() == ".uproject" and p.is_file():
                found.append(p.resolve())
                continue
            cur = p if p.is_dir() else p.parent
            for _ in range(6):
                if not cur.exists():
                    cur = cur.parent
                    continue
                hit = _project_in_dir(cur)
                if hit:
                    found.append(hit.resolve())
                    break
                if cur.parent == cur:
                    break
                cur = cur.parent
        except (OSError, ValueError):
            continue
    return found


# ---- project catalog (where .uproject files live on this PC) ---------------------------------------
_SKIP_DIRS = frozenset({
    "windows", "windows.old", "program files", "program files (x86)", "programdata", "users", "appdata",
    "$recycle.bin", "system volume information", "recovery", "perflogs", "msocache", "intel", "amd",
    "nvidia", "drivers", "onedrivetemp", "$windows.~bt", "$winreagent", "xboxgames", "steamlibrary",
    "node_modules", "intermediate", "saved", "binaries", "deriveddatacache", "__pycache__", "venv",
})
_COMMON_HOME_ROOTS = (
    ("Documents", "Unreal Projects"), ("Documents",), ("Documents", "Git"), ("Documents", "GitHub"),
    ("OneDrive", "Documents", "Unreal Projects"), ("OneDrive", "Documents"), ("OneDrive", "문서"),
    ("OneDrive", "문서", "Unreal Projects"), ("source", "repos"), ("Projects",), ("Git",), ("GitHub",),
    ("dev",), ("repos",), ("Desktop",), ("OneDrive", "Desktop"), ("OneDrive", "바탕 화면"),
)


def _fixed_drive_roots() -> list[Path]:
    if os.name != "nt":
        return []
    roots = []
    try:
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3:  # DRIVE_FIXED: no network/removable
                    roots.append(Path(root))
    except Exception:
        pass
    return roots


def _catalog_roots(broad: bool) -> list[Path]:
    """Where to look for .uproject files. With the user's own Unreal MCP install this keeps its
    pre-lite reach (configured roots + Documents/Git) so auto-indexing never picks up a stray copy
    elsewhere; lite and the bundled install also look in the usual places (Unreal Projects, Documents,
    OneDrive, Desktop, source/repos, drive roots)."""
    roots: list[Path] = []
    for raw in _settings_list("project_roots") + os.environ.get(ENV_PROJECT_ROOTS, "").split(os.pathsep):
        if str(raw).strip():
            roots.append(Path(os.path.expandvars(os.path.expanduser(str(raw).strip()))))
    roots += [Path(r) for r in (_shared_config().get("projectSearchRoots") or []) if r]
    active = _active_project()
    if active:
        roots.append(active.parent.parent)
    home = Path.home()
    if broad:
        roots += [home.joinpath(*parts) for parts in _COMMON_HOME_ROOTS]
        roots += _fixed_drive_roots()
    else:
        roots += [
            home / "Documents" / "Git",
            home / "Documents" / "Unreal Projects",
            home / "OneDrive" / "Documents" / "Unreal Projects",
            home / "OneDrive" / "문서" / "Unreal Projects",
        ]
    out, seen = [], set()
    for r in roots:
        k = str(r).casefold().rstrip("\\/")
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _scan_root(root: Path, keys: set, items: list, deadline: float, budget: list, depth: int = 2) -> None:
    level = [root]
    for d in range(depth + 1):
        nxt = []
        for folder in level:
            if time.monotonic() > deadline or budget[0] <= 0:
                return
            budget[0] -= 1
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                continue
            project = None
            for e in entries:
                if e.name.casefold().endswith(".uproject"):
                    try:
                        if e.is_file():
                            project = Path(e.path)
                            break
                    except OSError:
                        pass
            if project:
                k = str(project).casefold()
                if k not in keys:
                    keys.add(k)
                    items.append(project)  # list.append: readers may copy the list meanwhile
                continue  # never descend into a project folder
            if d == depth:
                continue
            for e in entries:
                name = e.name
                if name.startswith((".", "$")) or name.casefold() in _SKIP_DIRS:
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        nxt.append(Path(e.path))
                except OSError:
                    pass
        level = nxt


def _scan(broad: bool, budget_seconds: float, items: list) -> bool:
    deadline = time.monotonic() + budget_seconds
    budget, keys = [CATALOG_MAX_DIRS], set()
    for root in _catalog_roots(broad):
        if time.monotonic() > deadline or budget[0] <= 0:
            return False
        try:
            if root.is_dir():
                _scan_root(root, keys, items, deadline, budget)
        except OSError:
            continue
    return time.monotonic() <= deadline and budget[0] > 0


def _run_scan(state: dict, broad: bool, items: list) -> None:
    try:
        complete = _scan(broad, CATALOG_BG_BUDGET, items)
        with _catalog_lock:
            state.update(at=time.monotonic(), value=list(items), complete=complete)
    except Exception as exc:
        logger.debug("[unreal-autoindex] project scan failed: %s", exc)
    finally:
        with _catalog_lock:
            state.update(busy=False, bg_tried=True, live=None)


def _catalog() -> list[Path]:
    """.uproject files found on this PC. Scans run in a background thread; a turn waits for the
    very first scan at most CATALOG_SYNC_BUDGET seconds (then uses what was found so far), later
    turns reuse the last result while a rescan keeps it fresh."""
    rag = _mcp_entries().get(MCP_SERVER) or {}
    broad = mode() != "full" or _managed(rag)
    with _catalog_lock:
        state = _catalog_states.setdefault("lite" if broad else "full", {
            "at": 0.0, "value": None, "complete": False, "busy": False, "bg_tried": False, "live": None})
        value = state["value"]
        stale = value is None or time.monotonic() - state["at"] > CATALOG_TTL or not (
            state["complete"] or state["bg_tried"])
        thread = None
        if stale and not state["busy"]:
            items: list = []
            state.update(busy=True, live=items)
            thread = threading.Thread(target=_run_scan, args=(state, broad, items),
                                      name="unreal-autoindex-scan", daemon=True)
    if thread is not None:
        thread.start()
    if value is not None:
        return list(value)
    deadline = time.monotonic() + CATALOG_SYNC_BUDGET
    while time.monotonic() < deadline:
        with _catalog_lock:
            if state["value"] is not None:
                return list(state["value"])
        time.sleep(0.05)
    with _catalog_lock:
        return list(state["value"] if state["value"] is not None else (state["live"] or []))


def _projects_by_name(text: str, *, has_ue_context: bool = False, prefer: Path | None = None) -> list[Path]:
    """Projects whose name or folder name appears in the text. Of several copies with the same project
    name one is taken: the copy whose own folder name the text has, else *prefer* (the project of the
    session's folder), else the first one found (configured roots and Documents come first).
    Generic English words (TEST, Main, Game, Server, ...) never match bare words in prose — only
    explicit project references like 'TEST.uproject' or 'TEST 프로젝트' / 'project TEST'."""
    hits, places, by_folder = [], {}, set()
    known = _catalog()
    if prefer is not None and all(str(p).casefold() != str(prefer).casefold() for p in known):
        known = known + [prefer]                       # a copy outside the scanned folders
    for p in known:
        for name in dict.fromkeys((p.parent.name, p.stem)):
            if len(name) < 4:
                continue
            esc = re.escape(name)
            if name.casefold() in _GENERIC_PROJECT_NAMES:
                pat = (
                    rf"(?<![A-Za-z0-9_]){esc}\.uproject\b"
                    rf"|(?<![A-Za-z0-9_]){esc}\s*(?:프로젝트|project)\b"
                    rf"|\b(?:project|프로젝트)\s*['\"`]?{esc}['\"`]?(?![A-Za-z0-9_])"
                )
                if not re.search(pat, text, re.IGNORECASE):
                    continue
            elif not re.search(rf"(?<![A-Za-z0-9_]){esc}(?![A-Za-z0-9_])", text, re.IGNORECASE):
                continue
            stem = p.stem.casefold()
            named = name.casefold() != stem            # "JRPGMainGame", not just "JRPG"
            if stem not in places:
                places[stem] = len(hits)
                hits.append(p)
            elif stem in by_folder and not named:
                break
            elif named and stem not in by_folder or (
                    named == (stem in by_folder) and prefer is not None and str(p).casefold() == str(prefer).casefold()):
                hits[places[stem]] = p
            if named:
                by_folder.add(stem)
            break
    return hits


def _same_name_others(project: Path) -> list[Path]:
    return [p for p in _catalog() if p.stem.casefold() == project.stem.casefold()
            and str(p).casefold() != str(project).casefold()][:3]


def _generic_workspace_roots() -> set[str]:
    home = Path.home()
    roots = [
        home, home / "Desktop", home / "Documents", home / "Documents" / "Git",
        home / "Documents" / "Unreal Projects", home / "OneDrive",
        home / "OneDrive" / "Documents", home / "OneDrive" / "문서",
        home / "OneDrive" / "Desktop", home / "OneDrive" / "바탕 화면",
        _hermes_home(),
    ]
    out = set()
    for r in roots:
        try:
            out.add(str(r.resolve()).casefold().rstrip("\\/"))
        except OSError:
            out.add(str(r).casefold().rstrip("\\/"))
    return out


def _uproject_for_dir(folder: Path) -> Path | None:
    """Find a .uproject in *folder* or its nearest ancestor (never crossing generic roots)."""
    generic = _generic_workspace_roots()
    try:
        cur = folder.expanduser().resolve()
    except OSError:
        return None
    if not cur.is_dir():
        return None
    for _ in range(5):
        key = str(cur).casefold().rstrip("\\/")
        if cur.parent == cur or key in generic:
            break
        hit = _project_in_dir(cur)
        if hit:
            return hit.resolve()
        cur = cur.parent
    return None


def _session_workspace_dir(platform: str = "", task_id: str = "") -> Path | None:
    """Return the Hermes Desktop/CLI project folder bound to the current session, or None when the
    session is on a messaging platform or has no dedicated project folder."""
    if str(platform or "").strip().lower() not in LOCAL_PLATFORMS:
        return None
    raw = ""
    if _ctx is not None:
        try:
            raw = str(_ctx.session_cwd() or "").strip()
        except Exception:
            raw = ""
    if not raw or raw in {".", "./", ".\\"}:
        return None
    try:
        p = Path(os.path.expanduser(raw)).resolve()
    except OSError:
        return None
    key = str(p).casefold().rstrip("\\/")
    if p.parent == p or key in _generic_workspace_roots():
        return None
    return p


def _workspace_context(platform: str = "", task_id: str = "") -> tuple[Path | None, Path | None]:
    """(bound Hermes project folder, .uproject inside it if it is an Unreal project)."""
    ws = _session_workspace_dir(platform, task_id)
    if ws is None:
        return None, None
    return ws, _uproject_for_dir(ws)


def detect_projects(
    text: str,
    *,
    session_project: Path | None = None,
    workspace_dir: Path | None = None,
    workspace_uproject: Path | None = None,
) -> tuple[list[Path], bool]:
    """(projects named in the user's prompt, whether the prompt needs Unreal tools).
    Strips attached file bodies and Hermes headers first.
    1. Explicit project paths win, then folder names, then project names; when only the project name
       matches and the session's folder holds a project of that name, it is that one.
    2. Inside an Unreal Hermes workspace, unrelated prompts (chat, translation, CS study, generic
       job/news queries) stay silent; code/project-lookup or Unreal code prompts automatically bind
       to that workspace's .uproject.
    3. Inside a non-Unreal Hermes workspace (e.g. Portfolio), never fall back to global activeProject.
    4. Outside a dedicated workspace (general chat / Discord), fall back to session_project or
       activeProject only when code signals or Unreal + code-lookup intent are present."""
    prompt = _user_prompt_only(text)
    if not prompt:
        return [], False
    code_signal = bool(_UE_CODE_SIGNAL.search(prompt))
    weak_signal = bool(_UE_WEAK_SIGNAL.search(prompt))
    code_intent = bool(_PROJECT_CODE_INTENT.search(prompt))
    any_ue = code_signal or weak_signal
    projects: list[Path] = []
    given = _projects_from_paths(prompt)
    for p in given:
        if all(str(p).casefold() != str(q).casefold() for q in projects):
            projects.append(p)
    for p in _projects_by_name(prompt, has_ue_context=any_ue, prefer=workspace_uproject):
        # a path already says which copy of that project is meant
        if all(p.stem.casefold() != q.stem.casefold() for q in given) and all(
                str(p).casefold() != str(q).casefold() for q in projects):
            projects.append(p)
    if projects:
        return projects[:2], True
    if workspace_uproject is not None:
        if code_signal:
            return [workspace_uproject], True
        if code_intent and (weak_signal or not _OTHER_LANG_PROMPT.search(prompt)):
            return [workspace_uproject], True
        return [], False
    if workspace_dir is not None:
        return [], False
    wants_project = code_signal or (weak_signal and code_intent)
    if wants_project:
        fallback = (session_project if (session_project and session_project.is_file()) else None) or _active_project()
        if fallback:
            projects.append(fallback)
    return projects[:2], wants_project


# ---- project facts (lite mode, and projects the index cannot cover) -----------------------------
def _engine_dir(association: str) -> Path | None:
    assoc = (association or "").strip()
    if not assoc:
        return None
    candidates: list[str] = []
    program_data = os.environ.get("PROGRAMDATA") or os.environ.get("ALLUSERSPROFILE")
    if re.fullmatch(r"\d+\.\d+", assoc) and program_data:
        dat = Path(program_data) / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"
        data = _read_json_cached(dat)
        for e in (data or {}).get("InstallationList") or []:
            if isinstance(e, dict) and str(e.get("AppName") or "") == f"UE_{assoc}":
                candidates.append(str(e.get("InstallLocation") or ""))
    if os.name == "nt":
        try:
            import winreg
            if assoc.startswith("{"):
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Epic Games\Unreal Engine\Builds") as k:
                    candidates.append(str(winreg.QueryValueEx(k, assoc)[0]))
            else:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\EpicGames\Unreal Engine\{assoc}") as k:
                    candidates.append(str(winreg.QueryValueEx(k, "InstalledDirectory")[0]))
        except OSError:
            pass
    for c in candidates:
        if c and (Path(c) / "Engine" / "Source").is_dir():
            return Path(c)
    return None


def _installed_engines() -> list[tuple[str, Path]]:
    """Installed Unreal engines with Engine/Source on this PC as [(version, path)], newest first."""
    found: dict[str, Path] = {}
    program_data = os.environ.get("PROGRAMDATA") or os.environ.get("ALLUSERSPROFILE")
    if program_data:
        dat = Path(program_data) / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"
        data = _read_json_cached(dat)
        for e in (data or {}).get("InstallationList") or []:
            if not isinstance(e, dict):
                continue
            app = str(e.get("AppName") or "")
            loc = str(e.get("InstallLocation") or "")
            m = re.fullmatch(r"UE_(\d+\.\d+)", app)
            if m and loc and (Path(loc) / "Engine" / "Source").is_dir():
                found.setdefault(m.group(1), Path(loc))
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine") as root:
                i = 0
                while True:
                    try:
                        ver = winreg.EnumKey(root, i)
                        i += 1
                    except OSError:
                        break
                    if not re.fullmatch(r"\d+\.\d+", ver) or ver in found:
                        continue
                    try:
                        with winreg.OpenKey(root, ver) as k:
                            loc = str(winreg.QueryValueEx(k, "InstalledDirectory")[0])
                        if loc and (Path(loc) / "Engine" / "Source").is_dir():
                            found[ver] = Path(loc)
                    except OSError:
                        continue
        except OSError:
            pass

    def ver_key(v: str) -> tuple[int, int]:
        parts = v.split(".")
        return int(parts[0]), int(parts[1])

    return sorted(found.items(), key=lambda kv: ver_key(kv[0]), reverse=True)


def _closest_installed_engine(association: str) -> tuple[str, Path] | None:
    """When the project's exact EngineAssociation is not installed, return the closest installed UE (version, path)."""
    engines = _installed_engines()
    if not engines:
        return None
    m = re.fullmatch(r"(\d+)\.(\d+)", (association or "").strip())
    if not m:
        return engines[0]
    want = int(m.group(1)) * 100 + int(m.group(2))

    def dist(item: tuple[str, Path]) -> tuple[int, int, int]:
        maj, minor = (int(x) for x in item[0].split("."))
        val = maj * 100 + minor
        # Prefer same major version, smallest distance, newer over older on ties
        return (0 if maj == int(m.group(1)) else 1, abs(val - want), -val)

    return min(engines, key=dist)


def project_facts(project: Path) -> dict:
    folder = project.parent
    try:
        data = json.loads(project.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    assoc = str(data.get("EngineAssociation") or "")
    modules = [f"{m.get('Name')}({m.get('Type') or '?'})" for m in data.get("Modules") or []
               if isinstance(m, dict) and m.get("Name")]
    source = folder / "Source"
    try:
        built = [p.parent.name for p in sorted(source.glob("*/*.Build.cs"))]
    except OSError:
        built = []
    for name in built:
        if all(not m.startswith(name + "(") for m in modules):
            modules.append(name)
    try:
        uplugins = sorted({p.stem for p in (folder / "Plugins").glob("*/*.uplugin")}
                          | {p.stem for p in (folder / "Plugins").glob("*/*/*.uplugin")})
    except OSError:
        uplugins = []
    enabled = [str(p.get("Name")) for p in data.get("Plugins") or []
               if isinstance(p, dict) and p.get("Enabled") and p.get("Name")]
    engine = _engine_dir(assoc)
    fallback_engine = None if engine else _closest_installed_engine(assoc)
    return {
        "name": project.stem, "uproject": str(project), "folder": str(folder),
        "engineAssociation": assoc, "engineDir": str(engine) if engine else None,
        "fallbackEngineVersion": fallback_engine[0] if fallback_engine else None,
        "fallbackEngineDir": str(fallback_engine[1]) if fallback_engine else None,
        "source": str(source) if source.is_dir() else None, "modules": modules[:10],
        "config": str(folder / "Config") if (folder / "Config").is_dir() else None,
        "projectPlugins": uplugins[:10], "enabledPlugins": enabled[:10],
        "content": (folder / "Content").is_dir(),
    }


def _facts_text(project: Path) -> str:
    f = project_facts(project)
    assoc = f["engineAssociation"]
    engine = (f"UE {assoc}" if re.fullmatch(r"\d+\.\d+", assoc) else
              f"소스 빌드 엔진 {assoc}" if assoc else "엔진 버전 미지정")
    lines = [f"- .uproject: {f['uproject']} ({engine})"]
    if f["engineDir"]:
        lines.append(f"- 설치된 엔진: {Path(f['engineDir']) / 'Engine' / 'Source'} (엔진 헤더, 읽기만)")
    elif f.get("fallbackEngineDir"):
        lines.append(
            f"- 참고용 설치 엔진: {Path(f['fallbackEngineDir']) / 'Engine' / 'Source'} "
            f"(UE {f['fallbackEngineVersion']} — 프로젝트의 UE {assoc or '?'} 미설치로 가장 가까운 설치본, 버전 차이를 밝혀 참고)"
        )
    lines.append(f"- 코드: {f['source']} (모듈: {', '.join(f['modules']) or '?'})" if f["source"] else
                 "- 코드: Source 폴더 없음(블루프린트 전용 프로젝트일 수 있다)")
    if f["config"]:
        lines.append(f"- 설정: {f['config']} (DefaultEngine.ini, DefaultGame.ini 등)")
    if f["projectPlugins"]:
        lines.append(f"- 프로젝트 플러그인: {Path(f['folder']) / 'Plugins'} ({', '.join(f['projectPlugins'])})")
    if f["enabledPlugins"]:
        lines.append(f"- .uproject에서 켠 플러그인: {', '.join(f['enabledPlugins'])}")
    if f["content"]:
        lines.append("- Content의 .uasset/.umap은 바이너리라 내용을 직접 읽을 수 없다")
    return "\n".join(lines)


def _note_lite(project: Path) -> str:
    others = _same_name_others(project)
    also = (f"\n- 같은 이름의 다른 폴더도 있다: {'; '.join(str(p.parent) for p in others)} (사용자가 다른 쪽을 "
            f"말하는 것 같으면 확인하라)") if others else ""
    return (f"[unreal-autoindex] 언리얼 프로젝트 '{project.stem}' (이 PC에는 언리얼 검색 인덱스가 없다):\n"
            f"{_facts_text(project)}{also}\n"
            f"코드는 search_files로 위 폴더 안에서 클래스·함수 이름을 찾고 read_file로 읽어라. 홈 폴더나 드라이브 "
            f"전체를 뒤지지 마라.")


def _note_lite_again(project: Path) -> str:
    return (f"[unreal-autoindex] '{project.stem}' 프로젝트 폴더: {project.parent} — 이 안에서 search_files/read_file로 "
            f"찾아라.")


def _note_no_project() -> str:
    found = sorted(_catalog(), key=lambda p: p.stem.casefold())
    if 0 < len(found) <= 6:
        listing = "; ".join(f"{p.stem} ({p})" for p in found)
        return (f"[unreal-autoindex] 특정 프로젝트 질문인데 어느 것인지 모르면 이 PC의 프로젝트 중에서 고르거나 사용자에게 "
                f"물어라(홈 폴더 전체 검색 금지): {listing}")
    return ("[unreal-autoindex] 특정 프로젝트 질문인데 어느 것인지 모르면 사용자에게 .uproject 경로나 프로젝트 이름을 "
            "물어라. 홈 폴더나 드라이브 전체를 검색하지 마라.")


# ---- jobs (full mode) ------------------------------------------------------------------------------
def _key(project: Path) -> str:
    return hashlib.sha1(str(project).casefold().encode("utf-8")).hexdigest()[:12]


def _status_path(project: Path) -> Path:
    return _jobs_dir() / f"{_key(project)}.json"


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _engine_status_path(namespace: str) -> Path:
    return _jobs_dir() / f"engine-{namespace}.json"


def read_job(project: Path) -> dict | None:
    return _read_status(_status_path(project))


def _read_status(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("state") == "running" and not _pid_alive(int(data.get("pid") or 0)):
        if time.time() - float(data.get("startedAt") or 0) > 10:  # runner died without a final write
            data["state"] = "failed"
            data.setdefault("error", "indexing process exited unexpectedly")
    return data


def _history() -> dict:
    try:
        data = json.loads(_history_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _record_history(job: dict) -> None:
    if job.get("state") != "done" or not job.get("elapsedSec"):
        return
    h = _history()
    if job.get("kind") == "engine":
        h["engine:" + str(job.get("namespace") or "")] = float(job["elapsedSec"])
        h["_last_engine"] = float(job["elapsedSec"])
    else:
        h[_key(Path(job["project"]))] = float(job["elapsedSec"])
        h["_last"] = float(job["elapsedSec"])
    try:
        _data_dir().mkdir(parents=True, exist_ok=True)
        _history_path().write_text(json.dumps(h), encoding="utf-8")
    except OSError:
        pass


def _eta_text(project: Path) -> str:
    h = _history()
    sec = h.get(_key(project)) or h.get("_last")
    if not sec:
        return ""
    minutes = max(1, round(float(sec) / 60))
    return f" (지난번 약 {minutes}분)"


def _engine_eta(namespace: str) -> str:
    h = _history()
    sec = h.get("engine:" + namespace) or h.get("_last_engine")
    return f", 지난번 약 {max(1, round(float(sec) / 60))}분" if sec else ""


def run_check(project: Path) -> dict:
    rt = _runtime()
    if rt is None:
        return {"ok": False, "status": "lite", "reason": "unreal MCP not installed"}
    python, env = rt
    out = _run_runner(python, env, ["check2", str(project)])
    if not out.get("ok"):
        out.setdefault("status", "error")
    return out


def _spawn_runner(args: list, log_name: str) -> int | None:
    """Start the runner detached (it outlives a CLI call); returns its pid."""
    rt = _runtime()
    if rt is None:
        return None
    python, env = rt
    jobs = _jobs_dir()
    jobs.mkdir(parents=True, exist_ok=True)
    log = open(jobs / log_name, "a", encoding="utf-8")
    log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {' '.join(str(a) for a in args[:3])}\n")
    log.flush()
    base = 0
    if os.name == "nt":
        base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        for flags in ((base | 0x01000000, base) if os.name == "nt" else (0,)):  # 0x01000000: break away from a job object
            try:
                proc = subprocess.Popen([python, "-B", str(RUNNER), *[str(a) for a in args]], env=env,
                                        cwd=env["UNREAL58_ROOT"], stdin=subprocess.DEVNULL, stdout=log,
                                        stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
                return proc.pid
            except OSError:
                if flags == base:
                    raise
    finally:
        log.close()
    return None


def _engine_job_running() -> dict | None:
    try:
        paths = sorted(_jobs_dir().glob("engine-*.json"))
    except OSError:
        return None
    for p in paths:
        job = _read_status(p)
        if job and job.get("state") == "running":
            return job
    return None


def start_engine_job(project: Path, info: dict) -> dict:
    """Build the first index of the project's engine (and that project) in the background. One engine
    build at a time: while another runs, the caller gets that job back with busy=True."""
    busy = _engine_job_running()
    if busy:
        return {**busy, "busy": True}
    ns = str(info.get("namespace") or "unknown")
    paths = [_engine_status_path(ns), _status_path(project)]
    job = {"state": "running", "kind": "engine", "project": str(project), "projectName": project.stem,
           "engineVersion": info.get("engineVersion"), "engineRoot": info.get("engineRoot"), "namespace": ns,
           "startedAt": time.time(), "progress": "starting"}
    try:
        pid = _spawn_runner(["build-engine", info.get("engineRoot") or "", project, *paths], f"engine-{ns}.log")
    except OSError as exc:
        return {**job, "state": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
    if not pid:
        return {**job, "state": "failed", "error": "unreal MCP not installed"}
    job["pid"] = pid
    for p in paths:
        _write_json_atomic(p, job)
    logger.info("[unreal-autoindex] started UE %s engine index build pid=%s for %s", info.get("engineVersion"), pid, project)
    return job


def _assoc_version(project: Path) -> str | None:
    """"5.8" for EngineAssociation 5.8 / 5.8.1; None for a GUID (source build) or anything else."""
    try:
        data = json.loads(project.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    assoc = str(data.get("EngineAssociation") or "").strip() if isinstance(data, dict) else ""
    m = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)*", assoc)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def _catalog_wait(timeout: float) -> list[Path]:
    """_catalog(), but waits (CLI only) until the project scan has finished."""
    value = _catalog()
    rag = _mcp_entries().get(MCP_SERVER) or {}
    key = "lite" if (mode() != "full" or _managed(rag)) else "full"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _catalog_lock:
            state = _catalog_states.get(key) or {}
            if not state.get("busy"):
                return list(state.get("value") if state.get("value") is not None else value)
        time.sleep(0.1)
    return value


def start_build_all(engines: list[dict]) -> dict:
    """Index every detected engine that has no index yet, one after another, in the background.
    The UE tool needs a project of that engine for its first build, so an engine none of the found
    projects uses is skipped (it is built the first time one of its projects comes up)."""
    _rt_cache.update(key=None)
    todo = [e for e in engines if not (_index_root() / e["namespace"] / "rag.sqlite").is_file()]
    if not todo:
        return {"started": False, "message": "모든 엔진에 인덱스가 이미 있습니다."}
    busy = _engine_job_running()
    if busy:
        return {"started": False, "message": f"UE {busy.get('engineVersion')} 엔진 인덱스를 이미 만드는 중입니다."}
    projects = _catalog_wait(CATALOG_BG_BUDGET + 5)
    plan, skipped = {}, []
    for e in todo:
        cands = [p for p in projects if _assoc_version(p) in {e["version"], None}]
        cands.sort(key=lambda p: _assoc_version(p) is None)  # exact version first, GUID-bound after
        if cands:
            plan[e["root"]] = [str(p) for p in cands[:20]]
        else:
            skipped.append(e["version"])
    todo = [e for e in todo if e["root"] in plan]
    skip_msg = ("이 엔진을 쓰는 프로젝트를 아직 못 찾아 지금은 건너뜁니다: UE " + ", ".join(skipped)
                + " (그 엔진 프로젝트를 처음 물어볼 때 만듭니다)") if skipped else ""
    if not todo:
        return {"started": False, "skipped": skipped, "message": skip_msg}
    _write_json_atomic(_jobs_dir() / "build-projects.json", plan)
    paths = [_engine_status_path(e["namespace"]) for e in todo]
    for e, path in zip(todo, paths):  # written before the runner starts, so its own updates win
        _write_json_atomic(path, {
            "state": "running" if e is todo[0] else "queued", "kind": "engine", "engineVersion": e["version"],
            "engineRoot": e["root"], "namespace": e["namespace"], "pid": 0, "startedAt": time.time(),
            "progress": "starting" if e is todo[0] else "waiting"})
    try:
        pid = _spawn_runner(["build-engines", _jobs_dir(), *[e["root"] for e in todo]], "engines-all.log")
    except OSError as exc:
        pid, error = None, f"시작 실패: {exc}"
    else:
        error = "" if pid else "언리얼 MCP 설정이 아직 없습니다."
    for path in paths:
        job = _read_status(path) or {}
        if not pid:
            if job.get("pid") == 0:
                path.unlink(missing_ok=True)
        elif not job.get("pid") and job.get("state") in {"running", "queued"}:
            _write_json_atomic(path, {**job, "pid": pid})
    if not pid:
        return {"started": False, "message": error}
    return {"started": True, "pid": pid, "engines": [e["version"] for e in todo], "skipped": skipped,
            "message": skip_msg}


def start_job(project: Path) -> dict:
    """Start (or join) the background refresh of one project's source rows."""
    job = read_job(project)
    if job and job.get("state") == "running":
        return job
    status = _status_path(project)
    try:
        pid = _spawn_runner(["index2", project, status], f"{_key(project)}.log")
    except OSError as exc:
        return {"state": "failed", "error": f"{type(exc).__name__}: {exc}"[:300]}
    if not pid:
        return {"state": "failed", "error": "unreal MCP not installed"}
    job = {"state": "running", "kind": "project", "project": str(project), "projectName": project.stem,
           "pid": pid, "startedAt": time.time(), "progress": "starting"}
    _write_json_atomic(status, job)
    logger.info("[unreal-autoindex] started project_source refresh pid=%s for %s", pid, project)
    return job


def wait_job(project: Path, timeout: float) -> dict | None:
    deadline = time.monotonic() + timeout
    job = read_job(project)
    while job and job.get("state") == "running" and time.monotonic() < deadline:
        time.sleep(2)
        job = read_job(project)
    if job and job.get("state") == "done":
        _record_history(job)
    return job


# ---- per-session state ---------------------------------------------------------------------------
def _remember_role(session_id: str, role: str) -> None:
    if not session_id:
        return
    with _lock:
        _roles[session_id] = role
        _roles.move_to_end(session_id)
        while len(_roles) > 4000:
            _roles.popitem(last=False)


def _session(session_id: str) -> dict:
    with _lock:
        s = _sessions.setdefault(session_id or "-", {})
        _sessions.move_to_end(session_id or "-")
        while len(_sessions) > 2000:
            _sessions.popitem(last=False)
        return s


# ---- notes for the model (full mode) ---------------------------------------------------------------
def _search_hint(project: Path) -> str:
    active = _active_project()
    if active and str(active).casefold() == str(project).casefold():
        return "unreal_rag_search / unreal_symbol_lookup(top_k ≤ 3)는 기본값(활성 프로젝트)으로 쓰면 된다"
    return (f"이 프로젝트는 활성 프로젝트가 아니므로 unreal_rag_search / unreal_symbol_lookup(top_k ≤ 3)에 "
            f"project=\"{project}\" 를 꼭 넣어라")


def _note_fresh(project: Path) -> str:
    return (f"[unreal-autoindex] 언리얼 프로젝트 '{project.stem}' 인덱스는 최신이다. 인덱스/인덱싱 이야기는 꺼내지 "
            f"말고 바로 답하라. {_search_hint(project)}.")


WAIT_CALL = '{"name": "unreal_project_index", "arguments": {"action": "wait"}}'
# Hermes tells a hook nothing about the tools of the session (`hermes chat -t ...` leaves some out), so every
# note that names a tool also says what to do without it, and promises the user nothing that needs it.
NO_TOOL = "이 대화에 없는 도구라는 오류가 나오면 다시 부르지 말고 search_files/read_file로 파일을 직접 읽어 답한다"


def _note_started(project: Path, why: str) -> str:
    eta = _eta_text(project)
    return (
        f"[unreal-autoindex] 언리얼 프로젝트 '{project.stem}' ({project})의 검색 인덱스가 {why} 방금 이 "
        f"프로젝트 소스만 백그라운드로 인덱싱하기 시작했다(엔진 인덱스 유지, 에디터 실행 없음). 반드시 이 순서로 하라:\n"
        f"1) 답변 맨 첫 줄에 이렇게 알린다: \"🔧 '{project.stem}' 프로젝트 인덱스가 {why} 백그라운드에서 새로 만드는 "
        f"중입니다{eta}.\" 기다렸다가 답하겠다는 말은 아직 하지 않는다.\n"
        f"2) 그다음 기다린다: tool_call로 {WAIT_CALL} 을 호출한다(tool_describe 불필요). 결과가 running이면 "
        f"진행 상황(progress, 경과 초)을 한 줄로 알리고 다시 호출한다. 한 번에 최대 2분씩 기다린다. {NO_TOOL}.\n"
        f"3) done이면 원래 질문에 답한다. {_search_hint(project)}. failed면 이유를 한 줄로 알리고 파일을 직접 읽어 답한다."
    )


def _note_running(job: dict) -> str:
    el = int(time.time() - float(job.get("startedAt") or time.time()))
    return (f"[unreal-autoindex] '{job.get('projectName')}' 인덱싱이 아직 진행 중이다({el}초 경과, "
            f"{job.get('progress') or ''}). 프로젝트 검색 결과가 불완전할 수 있으니, 프로젝트 코드를 검색해야 하면 먼저 "
            f"tool_call로 {WAIT_CALL} 을 호출해 기다려라. {NO_TOOL}.")


def _note_engine_started(project: Path, version: str, eta: str) -> str:
    return (
        f"[unreal-autoindex] '{project.stem}'은 UE {version} 프로젝트인데 이 PC에 UE {version}용 언리얼 검색 자료가 아직 없어서 "
        f"방금 백그라운드로 만들기 시작했다(설치된 엔진은 읽기만 한다, 처음 한 번만 몇 분{eta}). 이번 답은 기다리지 말고:\n"
        f"1) 답변 첫 줄에 이렇게 알린다: \"🔧 UE {version} 엔진 검색 자료를 처음 만드는 중이에요(몇 분). 이번 답은 프로젝트 "
        f"파일을 직접 읽어서 할게요.\"\n"
        f"2) 언리얼 검색 도구는 아직 이 프로젝트에 쓰지 말고, 아래 폴더 안에서 search_files/read_file로 찾아 바로 답한다:\n"
        f"{_facts_text(project)}"
    )


def _note_engine_running(job: dict, project: Path) -> str:
    el = int(time.time() - float(job.get("startedAt") or time.time()))
    other = str(job.get("project") or "").casefold() != str(project).casefold()
    who = f" ('{job.get('projectName') or '다른 요청'}' 요청으로)" if other and job.get("projectName") else ""
    return (f"[unreal-autoindex] UE {job.get('engineVersion') or '?'} 엔진 검색 자료를 아직 만드는 중이다{who}({el}초 경과, "
            f"{job.get('progress') or ''}). '{project.stem}' 질문은 끝날 때까지 언리얼 검색 도구 대신 {project.parent} "
            f"안에서 search_files/read_file로 답하라.")


def _note_job_running(job: dict, project: Path) -> str:
    return _note_engine_running(job, project) if job.get("kind") == "engine" else _note_running(job)


def _note_finished(job: dict) -> str:
    if job.get("kind") == "engine":
        ver = job.get("engineVersion") or "?"
        if job.get("state") == "done":
            return (f"[unreal-autoindex] UE {ver} 엔진 검색 자료가 완성됐다({job.get('elapsedSec')}초). 아직 알리지 않았다면 "
                    f"사용자에게 한 줄로 알려라. 이제 '{job.get('projectName') or '이 엔진의'}' 프로젝트도 언리얼 검색 도구로 "
                    f"찾을 수 있다(project에 .uproject 전체 경로).")
        return (f"[unreal-autoindex] UE {ver} 엔진 검색 자료 만들기가 실패했다: {job.get('error') or job.get('errorCode')}. "
                f"사용자에게 한 줄로 알리고, 프로젝트 파일을 직접 읽어 답하라.")
    if job.get("state") == "done":
        return (f"[unreal-autoindex] '{job.get('projectName')}' 인덱싱이 끝났다({job.get('elapsedSec')}초). 아직 "
                f"사용자에게 알리지 않았다면 한 줄로 완료를 알려라.")
    return (f"[unreal-autoindex] '{job.get('projectName')}' 인덱싱이 실패했다: {job.get('error') or job.get('errorCode')}. "
            f"사용자에게 한 줄로 알리고, 프로젝트 파일을 직접 읽어 답하라.")


def _note_unsupported(project: Path, info: dict) -> str:
    ver = info.get("projectEngineVersion") or info.get("engineAssociation") or "?"
    near = _closest_installed_engine(str(ver)) if info.get("reason") == "engine_not_installed" else None
    if info.get("reason") == "engine_not_installed":
        why = (f"이 PC에 UE {ver} 엔진(Engine\\Source가 있는 설치본)이 없어서 이 프로젝트용 언리얼 검색 자료를 만들 수 "
               f"없다(엔진을 설치하면 다음부터 자동으로 만든다)")
    else:
        why = f"이 프로젝트는 언리얼 검색 자료로 다룰 수 없다({info.get('reason') or '?'})"
    engine_fallback = ""
    if near:
        near_ver, _ = near
        engine_fallback = (
            f" 단, 엔진 클래스·함수 확인이 필요하면 설치된 UE {near_ver} 헤더 기준으로 "
            f"unreal_symbol_lookup(sourceMode=\"engine_local\")을 참고하되 버전 차이(프로젝트 UE {ver} vs 참고 UE {near_ver})를 "
            f"함께 밝혀라({NO_TOOL})."
        )
    return (f"[unreal-autoindex] '{project.stem}'(UE {ver}): {why}. 프로젝트 코드는 아래 폴더의 파일을 직접 읽어 답하라.{engine_fallback}\n"
            f"{_facts_text(project)}")


_WHY = {
    "project_rows_missing": "아직 없어서",
    "project_source_changed": "오래돼서(소스가 바뀜)",
    "collection_provenance_unknown": "언제 만든 것인지 확인할 수 없어서",
    "index_missing": "아직 없어서",
}


def _handle_project(session_id: str, project: Path) -> str | None:
    st = _session(session_id)
    st["_last"] = {"project": str(project)}
    key = _key(project)
    rec = st.get(key)
    now = time.monotonic()

    if rec and rec.get("job"):
        job = read_job(project)
        if job and job.get("state") == "running":
            return _note_job_running(job, project)
        if job and not rec.get("reported"):
            rec["reported"] = True
            _record_history(job)
            rec.update(job=False, checked=now, status=job.get("state"))
            return _note_finished(job)
        rec["job"] = False

    if rec and rec.get("status") == "engine_busy":
        busy = _engine_job_running()
        if busy:
            return _note_engine_running(busy, project)
        rec = None  # the other engine build ended: check this project again now
    if rec and now - rec.get("checked", 0) < RECHECK_SECONDS:
        status = rec.get("status")
        if status in {"fresh", "done"}:
            active = _active_project()
            if not (active and str(active).casefold() == str(project).casefold()):
                return f"[unreal-autoindex] {_search_hint(project)}."
        return None

    running = read_job(project)
    if running and running.get("state") == "running":  # started by another session/process
        st[key] = {"checked": now, "status": "running", "job": True, "reported": False, "project": str(project)}
        return _note_job_running(running, project)

    info = run_check(project)
    status = info.get("status")
    logger.info("[unreal-autoindex] session=%s project=%s status=%s reason=%s", session_id, project.stem,
                status, info.get("reason"))
    if status == "fresh":
        st[key] = {"checked": now, "status": "fresh"}
        return _note_fresh(project)
    if status == "unsupported":
        st[key] = {"checked": now, "status": "unsupported"}
        return _note_unsupported(project, info)
    if status == "engine_missing":
        job = start_engine_job(project, info)
        if job.get("busy"):
            st[key] = {"checked": now, "status": "engine_busy"}
            return _note_engine_running(job, project)
        if job.get("state") != "running":
            st[key] = {"checked": now, "status": "failed"}
            return _note_finished({**job, "projectName": project.stem})
        st[key] = {"checked": now, "status": "running", "job": True, "reported": False, "project": str(project)}
        return _note_engine_started(project, str(info.get("engineVersion") or "?"),
                                    _engine_eta(str(info.get("namespace") or "")))
    if status in {"stale", "unknown", "missing"}:
        job = start_job(project)
        if job.get("state") != "running":
            st[key] = {"checked": now, "status": "failed"}
            return _note_finished({**job, "projectName": project.stem})
        st[key] = {"checked": now, "status": "running", "job": True, "reported": False, "project": str(project)}
        return _note_started(project, _WHY.get(str(info.get("reason")), "오래돼서"))
    st[key] = {"checked": now, "status": "error"}  # check itself failed: stay quiet, retry later
    logger.warning("[unreal-autoindex] check failed for %s: %s", project, info.get("reason"))
    return None


def _handle_project_lite(session_id: str, project: Path) -> str:
    st = _session(session_id)
    key = "lite:" + _key(project)
    rec = st.get(key)
    now = time.monotonic()
    if rec and now - rec.get("noted", 0) < RECHECK_SECONDS:
        return _note_lite_again(project)
    st[key] = {"noted": now}
    return _note_lite(project)


# ---- C: short guide on Unreal turns ---------------------------------------------------------------
def _tool_guide() -> str:
    agent = ("mcp__unreal_agent__read_symbol {path(절대 경로), symbol, view?: body|declaration|member} = 파일에서 "
             "함수 본문 읽기. ") if _agent_available() else "파일 본문은 read_file로 읽는다. "
    return (
        "[unreal-tools] 언리얼 도구는 tool_describe 없이 tool_call로 바로 부른다. "
        "mcp__unreal_rag__unreal_rag_search {query, project?, scope?: engine|project|mixed} = 엔진/프로젝트 코드 검색; "
        "mcp__unreal_rag__unreal_symbol_lookup {query(클래스·함수 이름), top_k ≤ 3, project?, "
        "owner+sourceMode:\"engine_local\" = 설치된 엔진 헤더 직접 읽기} = 선언 찾기; "
        f"{agent}"
        "project에는 .uproject 전체 경로를 쓴다(이름을 쓰면 자동으로 바뀐다). 결과가 잘리면 같은 호출을 "
        "detailLevel:\"large\"로 다시 한다. 인덱스 결과보다 파일을 직접 읽은 내용이 우선이다. "
        f"{NO_TOOL}."
    )


LITE_GUIDE = (
    "[unreal-tools] 이 PC에는 언리얼 검색 도구(MCP)가 없다. 프로젝트 코드는 search_files(path=프로젝트 폴더 또는 "
    "Source 폴더, pattern=클래스·함수 이름)로 찾고 read_file로 읽는다. 엔진 API는 위에 '설치된 엔진' 폴더가 있으면 그 "
    "Engine\\Source에서 찾고, 없으면 일반 지식으로 답하되 확실하지 않은 부분은 그렇다고 말한다."
)
DISCORD_NOTE = ("[unreal-tools] Discord는 메시지가 2000자씩 끊긴다: 코드는 핵심 몇 줄만 인용하고 위치는 "
                "경로:줄번호로 적어라.")
GUEST_NOTE = ("[unreal-tools] 이 사용자는 일반 유저라 언리얼 프로젝트 검색 도구를 쓸 수 없다. 특정 프로젝트 코드를 "
              "봐야 하는 질문이면 '프로젝트 코드 검색은 관리자만 쓸 수 있어요'라고 한 줄 안내하고 일반 지식으로만 답하라.")


_ENGINE_NAME = re.compile(r"(?<![\w:])([UAFTIES][A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*::[A-Za-z_][A-Za-z0-9_]*)")   # ASCII: a Korean particle may follow
_LOOKUP_INTENT = re.compile(r"어디|선언|정의|헤더|줄\s*번호|몇\s*줄|인자|매개\s*변수|파라미터|반환|시그니처|확인|찾아|있어|있나|"
                            r"\b(?:where|declar\w*|defin\w*|header|signature|param\w*|line)\b", re.IGNORECASE)


def _symbol_note(prompt: str) -> str | None:
    """The one call that answers "where is FMath::Clamp declared", ready to send: the tool is behind tool_search, and
    without this the model greps the engine folder. Given in any folder, as the question itself names the engine class."""
    names = list(dict.fromkeys(_ENGINE_NAME.findall(prompt)))[:4]
    if not names or not _LOOKUP_INTENT.search(prompt) or _OTHER_LANG_PROMPT.search(prompt):
        return None
    active = _active_project()
    version = _assoc_version(active) if active else None
    asked = set(re.findall(r"(?<![\d.])([45]\.\d{1,2})(?![\d])", prompt))
    if not version or (asked and version not in asked):    # the tool reads the engine of the active project only
        return None
    calls = [{"name": SYMBOL_TOOL, "arguments": {"query": n, "sourceMode": "engine_local", "top_k": 3}} for n in names]
    return (f"[unreal-tools] 엔진 클래스의 선언 위치는 파일 검색 대신 이 호출 한 번으로 찾는다: tool_call "
            f"{json.dumps({'calls': calls}, ensure_ascii=False)}. resolved로 나온 파일과 줄은 설치된 UE {version} 헤더에서 방금 "
            "읽은 것이니 다시 확인하지 말고 답하라. not_found이거나 프로젝트의 클래스이거나 이 대화에 없는 도구라는 오류가 나오면 "
            "파일 검색으로 찾는다.")


def _pending_job_notes(session_id: str) -> list[str]:
    """Report a job this session started even when the turn is about something else."""
    notes = []
    st = _session(session_id)
    for key, rec in list(st.items()):
        if rec.get("job") and not rec.get("reported"):
            job = read_job(Path(rec["project"])) if rec.get("project") else None
            if job is None:
                for p in _catalog() + ([_active_project()] if _active_project() else []):
                    if _key(p) == key:
                        job = read_job(p)
                        break
            if job and job.get("state") in {"done", "failed"}:
                rec.update(reported=True, job=False, status=job.get("state"))
                _record_history(job)
                notes.append(_note_finished(job))
    return notes


def on_pre_llm_call(session_id: str = "", user_message=None, platform: str = "", sender_id: str = "",
                    parent_session_id: str = "", **kwargs):
    raw_text = _text_of(user_message)
    if _is_automated_turn(platform, raw_text):
        return None
    admin = _is_admin(platform, sender_id, parent_session_id)
    _remember_role(str(session_id or ""), "admin" if admin else "guest")
    prompt = _user_prompt_only(raw_text)
    if not admin:  # regular users: no file system probing, no checks, no indexing; just one note
        return {"context": GUEST_NOTE} if prompt and (
            _UE_CODE_SIGNAL.search(prompt) or (_UE_WEAK_SIGNAL.search(prompt) and _PROJECT_CODE_INTENT.search(prompt))
        ) else None
    if parent_session_id:  # delegated children leave detection/indexing to the parent
        return None
    try:
        sid = str(session_id or "")
        task_id = str(kwargs.get("task_id") or "")
        ws_dir, ws_uproject = _workspace_context(platform, task_id)
        if sid and ws_uproject is not None:
            _session(sid)["_workspace"] = str(ws_uproject)
        elif sid and ws_dir is not None:
            _session(sid)["_workspace"] = ""
        last_raw = ((_session(sid).get("_last") or {}).get("project")) if sid else None
        session_proj = Path(last_raw) if last_raw else None
        projects, signal = (
            detect_projects(
                raw_text,
                session_project=session_proj,
                workspace_dir=ws_dir,
                workspace_uproject=ws_uproject,
            )
            if prompt
            else ([], False)
        )
        if projects or signal:
            _maybe_auto_setup()
        full = mode() == "full"
        if full:
            notes = [n for n in (_handle_project(sid, p) for p in projects) if n]
        else:
            notes = [_handle_project_lite(sid, p) for p in projects]
        if signal:
            if not full and not projects:
                notes.append(_note_no_project())
            notes.append(_tool_guide() if full else LITE_GUIDE)
            if str(platform or "").strip().lower() == "discord":
                notes.append(DISCORD_NOTE)
        if full and signal and not projects:
            notes += _pending_job_notes(sid)
        symbol_note = _symbol_note(prompt) if full else None
        if symbol_note:
            notes.append(symbol_note)
        return {"context": "\n".join(notes)} if notes else None
    except Exception as exc:  # never break a turn
        logger.warning("[unreal-autoindex] hook failed: %s", exc)
        return None


# ---- tool ----------------------------------------------------------------------------------------
SCHEMA = {
    "name": "unreal_project_index",
    "description": (
        "Unreal project RAG index helper (admin only). action='wait' blocks until the background indexing "
        "of the project finishes (returns done/failed/running); 'status' reports index freshness, the job and "
        "the installed engines; 'start' indexes one project's source if it is stale, or builds the first index "
        "of the project's engine (minutes) when that engine is installed but has none. Never edits project files, "
        "never launches Unreal Editor, only reads engine installs. On a PC without the Unreal MCP and without an "
        "installed engine it only reports that indexing is unavailable and where the project's files are."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["wait", "status", "start"],
                       "description": "wait (default) | status | start"},
            "project": {"type": "string",
                        "description": "Path to the .uproject or project folder, or the project name. "
                                       "Omit for the project being indexed / the active project."},
            "timeout_sec": {"type": "integer", "description": f"wait only; default {WAIT_DEFAULT}, max {WAIT_MAX}"},
        },
    },
}


def _resolve_project(raw: str, session_id: str, *, workspace_uproject: Path | None = None,
                     non_unreal_workspace: bool = False) -> Path | None:
    raw = (raw or "").strip()
    if raw:
        hits = _projects_from_paths(raw) or _projects_by_name(raw, has_ue_context=True, prefer=workspace_uproject)
        return hits[0] if hits else None
    st = _session(session_id)
    for p in _catalog() + ([workspace_uproject] if workspace_uproject else []) + ([_active_project()] if _active_project() else []):
        rec = st.get(_key(p)) or st.get("lite:" + _key(p))
        if rec and (rec.get("job") or rec.get("noted")):
            return p
    if workspace_uproject and workspace_uproject.is_file():
        return workspace_uproject
    last_raw = (st.get("_last") or {}).get("project")
    if last_raw and Path(last_raw).is_file():
        return Path(last_raw)
    if non_unreal_workspace:
        return None
    return _active_project()


def _lite_tool_result(project: Path | None) -> str:
    out = {"ok": True, "mode": "lite", "state": "unavailable",
           "message": "이 PC에는 언리얼 MCP(검색 인덱스)가 설치되지 않아 인덱싱은 할 수 없다. 기다릴 것 없이 파일 "
                      "도구(search_files, read_file)로 프로젝트 폴더 안에서 진행하라."}
    if project is not None:
        out["project"] = project_facts(project)
    return json.dumps(out, ensure_ascii=False)


def _handle_tool(params, session_id: str = "", **kwargs):
    params = params if isinstance(params, dict) else {}
    with _lock:
        role = _roles.get(str(session_id or ""))
    if role != "admin":
        return json.dumps({"ok": False, "error": "unreal_project_index는 관리자 대화에서만 쓸 수 있습니다."},
                          ensure_ascii=False)
    action = str(params.get("action") or "wait").strip().lower()
    task_id = str(kwargs.get("task_id") or "")
    ws_dir, ws_uproject = _workspace_context("", task_id)
    project = _resolve_project(
        str(params.get("project") or ""),
        str(session_id or ""),
        workspace_uproject=ws_uproject,
        non_unreal_workspace=(ws_dir is not None and ws_uproject is None),
    )
    if mode() != "full":
        return _lite_tool_result(project)
    if project is None:
        return json.dumps({"ok": False, "error": "프로젝트(.uproject)를 찾지 못했습니다. 경로를 정확히 주세요."},
                          ensure_ascii=False)
    st = _session(str(session_id or ""))
    rec = st.setdefault(_key(project), {"checked": time.monotonic()})
    rec["project"] = str(project)

    if action == "start":
        job = read_job(project)
        if not (job and job.get("state") == "running"):
            info = run_check(project)
            if info.get("status") == "fresh":
                rec.update(status="fresh", job=False)
                return json.dumps({"ok": True, "project": str(project), "state": "fresh",
                                   "message": "이미 최신이라 인덱싱할 필요가 없습니다."}, ensure_ascii=False)
            if info.get("status") == "engine_missing":
                job = start_engine_job(project, info)
                rec.update(job=not job.get("busy"), reported=False, status="engine_busy" if job.get("busy") else "running")
                return json.dumps({"ok": job.get("state") != "failed", "project": str(project),
                                   "state": "engine_busy" if job.get("busy") else job.get("state"),
                                   "engineVersion": job.get("engineVersion"), "error": job.get("error") or None,
                                   "next": "엔진 검색 자료는 처음 한 번 몇 분 걸린다. 기다리지 말고 사용자에게 한 줄로 알린 뒤 "
                                           "프로젝트 파일을 직접 읽어 답하라."}, ensure_ascii=False)
            if info.get("status") not in {"stale", "unknown", "missing"}:
                return json.dumps({"ok": False, "project": str(project), "state": info.get("status"),
                                   "reason": info.get("reason"), "detail": info.get("detail")}, ensure_ascii=False)
            job = start_job(project)
        rec.update(job=True, reported=False, status="running")
        action = "wait"

    if action == "wait":
        try:
            timeout = min(max(int(params.get("timeout_sec") or WAIT_DEFAULT), 5), WAIT_MAX)
        except (TypeError, ValueError):
            timeout = WAIT_DEFAULT
        job = wait_job(project, timeout)
        if not job:
            info = run_check(project)
            return json.dumps({"ok": True, "project": str(project), "state": "no_job",
                               "indexStatus": info.get("status"), "reason": info.get("reason")}, ensure_ascii=False)
        if job.get("state") in {"done", "failed"}:
            rec.update(reported=True, job=False, status=job.get("state"))
        return json.dumps({"ok": job.get("state") != "failed", "project": str(project), "state": job.get("state"),
                           "elapsedSec": job.get("elapsedSec") or int(time.time() - float(job.get("startedAt") or time.time())),
                           "progress": job.get("progress"), "error": job.get("error") or None,
                           "freshAfter": job.get("freshAfter"),
                           "next": ("인덱싱 완료. 사용자에게 한 줄로 알리고 원래 질문에 답하라." if job.get("state") == "done" else
                                    "아직 진행 중: 진행 상황(progress, elapsedSec)을 사용자에게 한 줄로 알리고 같은 wait를 "
                                    "다시 호출하라." if job.get("state") == "running" else
                                    "실패 이유를 알리고 파일을 직접 읽어 답하라.")}, ensure_ascii=False)

    info = run_check(project)
    job = read_job(project)
    return json.dumps({"ok": True, "project": str(project), "indexStatus": info.get("status"),
                       "reason": info.get("reason"), "engineVersion": info.get("projectEngineVersion"),
                       "job": {k: job.get(k) for k in ("kind", "state", "progress", "elapsedSec", "error")} if job else None,
                       "installedEngines": [e.get("version") for e in detect_engines()]}, ensure_ascii=False)


# ---- A: call correction (full mode) -------------------------------------------------------------
def _exact_project(selector: str, prefer: Path | None = None) -> str | None:
    """A .uproject path for a project name / folder / path selector, only when it is unambiguous; *prefer* (the
    project of the session's folder) decides between copies with the same project name."""
    value = selector.strip()
    if not value or value.casefold().endswith(".uproject"):
        return None
    if _WIN_PATH.match(value):
        hits = _projects_from_paths(value)
        return str(hits[0]) if len(hits) == 1 else None
    want = value.casefold()
    if prefer is not None and prefer.stem.casefold() == want and prefer.is_file():
        return str(prefer)
    hits = [p for p in _catalog() if want in {p.stem.casefold(), p.parent.name.casefold()}]
    return str(hits[0]) if len(hits) == 1 else None


def correct_args(tool_name: str, args: dict, session_id: str = "",
                 workspace_uproject: Path | None = None) -> dict:
    """Keys to change in an unreal-rag call (empty: leave the call alone).
    When the model omits `project` inside an Unreal Hermes workspace (or a session bound to another
    project), automatically route to that project so the right engine index is queried."""
    if tool_name not in {SYMBOL_TOOL, SEARCH_TOOL} or not isinstance(args, dict):
        return {}
    change: dict = {}
    project = args.get("project")
    if isinstance(project, str):
        exact = _exact_project(project, workspace_uproject)
        if exact:
            change["project"] = exact
    elif isinstance(project, list):
        mapped = [(_exact_project(v, workspace_uproject) or v) if isinstance(v, str) else v for v in project]
        if mapped != project:
            change["project"] = mapped
    elif not project:
        preferred = None
        if workspace_uproject and workspace_uproject.is_file():
            preferred = str(workspace_uproject)
        elif session_id:
            with _lock:
                st = _sessions.get(session_id) or {}
                ws_saved = st.get("_workspace")
                last = (st.get("_last") or {}).get("project")
            if last and Path(last).is_file():
                preferred = last
            elif ws_saved and Path(ws_saved).is_file():
                preferred = ws_saved
        if preferred:
            active = _active_project()
            if not (active and str(active).casefold() == preferred.casefold()):
                change["project"] = preferred
    if tool_name == SYMBOL_TOOL:
        detail = str(args.get("detailLevel") or "compact").strip().lower()
        if detail not in {"medium", "large", "full"}:      # missing, compact or unknown (= compact)
            change["detailLevel"] = SYMBOL_SAFE_DETAIL
            detail = SYMBOL_SAFE_DETAIL
        if detail == "medium":
            top_k = args.get("top_k")
            if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k > SYMBOL_TOP_K_CAP:
                change["top_k"] = SYMBOL_TOP_K_CAP
        if args.get("owner") and not args.get("sourceMode"):
            change["sourceMode"] = "engine_local"
        local = (change.get("sourceMode") or args.get("sourceMode")) == "engine_local"
        if local and not args.get("project") and not change.get("project"):
            if workspace_uproject and workspace_uproject.is_file():
                change["project"] = str(workspace_uproject)
            elif session_id:
                with _lock:
                    last = ((_sessions.get(session_id) or {}).get("_last") or {}).get("project")
                if last:  # engine_local needs one exact project to know which engine's headers to read
                    change["project"] = last
    return change


def on_pre_tool_call(tool_name: str = "", args=None, session_id: str = "", **kwargs):
    try:
        task_id = str(kwargs.get("task_id") or "")
        _, ws_uproject = _workspace_context("", task_id)
        change = correct_args(
            str(tool_name or ""),
            args if isinstance(args, dict) else {},
            str(session_id or ""),
            workspace_uproject=ws_uproject,
        )
    except Exception as exc:  # never break a tool call
        logger.warning("[unreal-autoindex] arg correction failed: %s", exc)
        return None
    if not change:
        return None
    logger.info("[unreal-autoindex] %s args corrected: %s", tool_name, change)
    return {"action": "modify", "args": change}


_HINTS = (
    ("transport budget", "[unreal-tools] 결과 크기 한도에 걸렸다. 같은 호출을 detailLevel:\"large\"(top_k ≤ 3)로 "
                         "다시 하라."),
    ("PROJECT_SELECTOR_NOT_FOUND", "[unreal-tools] 이 이름으로 인덱스된 프로젝트가 없다. project에 .uproject 전체 경로를 넣어 "
                                   "다시 검색하고, 그래도 없으면 tool_call로 unreal_project_index {\"action\": \"start\", "
                                   "\"project\": \"<.uproject 경로>\"} 로 인덱싱하라. 그 도구가 이 대화에 없으면 파일을 직접 읽어 "
                                   "답하라."),
    ("project_match_unavailable", "[unreal-tools] 이 프로젝트의 인덱스 검색 결과가 0건이다(인덱스가 없거나 오래됐을 수 있다). "
                                  "tool_call로 unreal_project_index {\"action\": \"status\", \"project\": \"<경로>\"} 로 "
                                  "확인하고, 그동안은 파일을 직접 읽어 답하라."),
    ("RAG_ENGINE_INDEX_MISMATCH", "[unreal-tools] 이 프로젝트 엔진용 검색 자료가 아직 없다. 그 엔진이 설치돼 있으면 "
                                  "tool_call로 unreal_project_index {\"action\": \"start\", \"project\": \"<.uproject 경로>\"} "
                                  "로 만들 수 있다(처음 한 번 몇 분). 그동안은 파일을 직접 읽어 답하라."),
    ("RAG_REFRESH_BUSY", "[unreal-tools] 다른 인덱싱이 진행 중이다. 잠시 뒤 다시 시도하라."),
)


def on_transform_tool_result(tool_name: str = "", result=None, **kwargs):
    if not str(tool_name or "").startswith(RAG_PREFIX) or not isinstance(result, str):
        return None
    hints = [hint for needle, hint in _HINTS if needle in result]
    return result + "\n\n" + "\n".join(hints[:2]) if hints else None


def _cli_setup(parser) -> None:
    subs = parser.add_subparsers(dest="unreal_command", required=False)
    p = subs.add_parser("setup", help="플러그인에 든 언리얼 검색 서버를 이 PC의 Hermes에 등록 (설치 프로그램용)")
    p.add_argument("--build-all", action="store_true",
                   help="감지한 엔진 중 인덱스가 없는 것을 지금 백그라운드로 전부 만들기 시작")
    p.add_argument("--engine-root", action="append", default=[],
                   help="자동으로 못 찾는 엔진 폴더(UE_5.x 같은, Engine 폴더의 상위). 여러 번 쓸 수 있고 설정에 저장됨")
    subs.add_parser("status", help="언리얼 검색 설정, 감지한 엔진, 인덱스, 진행 중인 작업 보기")
    subs.add_parser("build", help="인덱스가 없는 엔진을 지금 백그라운드로 전부 만들기")
    subs.add_parser("remove", help="플러그인이 등록한 언리얼 검색 서버를 config.yaml에서 지우기 (제거 프로그램용; "
                                   "사용자가 만든 설정·인덱스·plugin-data는 그대로)")
    parser.set_defaults(func=_cli_dispatch)


def _remember_engine_roots(roots: list[str]) -> None:
    path = _data_dir() / SETTINGS_NAME
    data = _read_json_cached(path)
    if data is None and path.is_file():  # broken: keep what the user wrote before a new file replaces it
        shutil.copy2(path, path.with_name(path.name + time.strftime(".broken-%Y%m%d-%H%M%S")))
    data = dict(data) if isinstance(data, dict) else {}
    known = [str(v) for v in data.get("engine_roots") or [] if isinstance(v, str)]
    for r in roots:
        r = str(Path(r).expanduser().resolve())
        if r.casefold() not in {k.casefold() for k in known}:
            known.append(r)
    data["engine_roots"] = known
    _write_json_atomic(path, data)


def _print_engines(engines: list[dict]) -> None:
    for e in engines:
        index = _index_root() / e["namespace"] / "rag.sqlite"
        job = _read_status(_engine_status_path(e["namespace"]))
        state = ("인덱스 있음" if index.is_file() else
                 f"인덱스 만드는 중 ({job.get('progress')})" if job and job.get("state") == "running" else
                 "대기 중" if job and job.get("state") == "queued" else
                 f"실패: {job.get('error')}" if job and job.get("state") == "failed" else
                 "인덱스 없음 (이 엔진을 쓰는 프로젝트를 못 찾음, 그 프로젝트를 처음 물어볼 때 만듦)"
                 if job and job.get("state") == "skipped" else
                 "인덱스 없음 (첫 언리얼 대화 때 자동으로 만듦)")
        print(f"  - UE {e['version']} ({e.get('fullVersion')}): {e['root']} -> {state}")


def _cli_dispatch(args) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sub = getattr(args, "unreal_command", None) or "status"
    if sub == "remove":
        res = remove()
        if res.get("backup"):
            print(f"config.yaml 백업: {res['backup']}")
        print(res.get("message") or "")
        jobs = res.get("jobs") or []
        if not jobs:
            print("진행 중인 백그라운드 인덱싱 없음.")
        for j in jobs:
            if not j.get("wasRunning"):
                print(f"백그라운드 인덱싱 기록 정리: {j['what']} (이미 끝난 프로세스)")
            elif j.get("stopped"):
                print(f"백그라운드 인덱싱을 멈췄습니다: {j['what']} (pid {j['pid']}). 만들던 임시 자료는 버려지고 기존 인덱스는 그대로입니다.")
            else:
                print(f"백그라운드 인덱싱을 멈추지 못했습니다: {j['what']} (pid {j['pid']}).")
        if res.get("state") == "removed":
            print(f"인덱스({_index_root()})와 plugin-data\\unreal-autoindex 폴더는 지우지 않았습니다.")
            print("실행 중인 Hermes는 1분 안에 이 서버 연결을 끊습니다(재시작 불필요).")
        return 0 if res.get("ok") else 1
    if sub in {"setup", "build"}:
        _set_auto_setup_off(False)
    if sub == "setup":
        if args.engine_root:
            _remember_engine_roots(args.engine_root)
        res = setup(build_all=bool(args.build_all))
        print(res.get("message") or ("언리얼 검색 서버를 등록했습니다." if res.get("changed") else
                                     "언리얼 검색 서버가 이미 등록돼 있습니다."))
        if res.get("engines"):
            print("감지한 엔진:")
            _print_engines(res["engines"])
        if res.get("backup"):
            print(f"config.yaml 백업: {res['backup']}")
        if res.get("build"):
            b = res["build"]
            if b.get("started"):
                print("인덱스 만들기 시작: UE " + ", ".join(b.get("engines") or []) + " (백그라운드, `hermes unreal status`로 확인)")
            if b.get("message"):
                print(b["message"])
        if res.get("changed"):
            print("실행 중인 Hermes는 1분 안에 새 설정을 읽습니다(재시작 불필요).")
        return 0 if res.get("ok") else 1
    if sub == "build":
        res = setup(build_all=True)
        if not res.get("ok") or res.get("state") != "managed":
            print(res.get("message") or "내장 언리얼 검색 서버가 등록돼 있지 않습니다.")
            return 0 if res.get("ok") else 1
        b = res.get("build") or {}
        if b.get("started"):
            print("인덱스 만들기 시작(백그라운드, 엔진마다 몇 분): UE " + ", ".join(b.get("engines") or []))
            if b.get("message"):
                print(b["message"])
        else:
            print(b.get("message"))
        return 0
    rag = _mcp_entries().get(MCP_SERVER) or {}
    kind = ("내장본(플러그인이 등록)" if _managed(rag) else "사용자 설치본") if rag else "없음"
    print(f"모드: {mode()}  /  unreal-rag 설정: {kind}{'' if not rag or _entry_usable(rag) else ' (쓸 수 없는 상태)'}")
    print(f"인덱스 폴더: {_index_root()}")
    if _auto_setup_off():
        print("자동 설정: 꺼짐 (hermes unreal remove 이후). hermes unreal setup 하면 다시 켜집니다.")
    engines = detect_engines(force=True)
    print("감지한 엔진:" if engines else "감지한 엔진: 없음")
    _print_engines(engines)
    return 0


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    ctx.register_hook("transform_tool_result", on_transform_tool_result)
    ctx.register_tool(name="unreal_project_index", toolset="unreal-autoindex", schema=SCHEMA,
                      handler=_handle_tool,
                      description="Wait for / check / start Unreal project RAG indexing (admin only; "
                                  "reports 'unavailable' on PCs without the Unreal MCP).",
                      emoji="🔧")
    try:
        ctx.register_cli_command(name="unreal", help="언리얼 검색 서버 설정·상태 (unreal-autoindex)",
                                 setup_fn=_cli_setup, handler_fn=_cli_dispatch,
                                 description="hermes unreal setup [--build-all] | status | build | remove")
    except Exception as exc:  # older Hermes without plugin CLI commands: hooks and tool still work
        logger.debug("[unreal-autoindex] CLI command not registered: %s", exc)
