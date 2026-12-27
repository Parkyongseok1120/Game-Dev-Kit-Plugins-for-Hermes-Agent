"""unreal-autoindex: make Unreal project questions work in Hermes without manual setup.

Split into cohesive modules while preserving the flat plugin entry API:
  - messages.py   : bilingual (ko/en) message catalog & language resolution
  - mcp_setup.py  : locations, settings, config.yaml MCP runtime, managed setup/remove
  - detection.py  : prompt stripping, catalog scan, 2-stage workspace-aware detection, lite facts
  - indexing.py   : background indexing jobs, freshness checks, ETA history
  - guidance.py   : session state, localized model notes, tool guides, pre_llm_call hook
  - call_guard.py : unreal_project_index tool, MCP argument correction, error hints
  - cli_cmd.py    : `hermes unreal setup | status | build | remove`
"""
from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from collections import OrderedDict
from pathlib import Path

logger = logging.getLogger(__name__)
PLUGIN_DIR = Path(__file__).resolve().parent


def _load_sibling(stem: str):
    """Load sibling module cleanly under both Hermes package import and standalone spec_from_file_location."""
    mod_name = f"{__name__}._{stem}"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(PLUGIN_DIR / f"{stem}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_msg = _load_sibling("messages")
_mcp = _load_sibling("mcp_setup")
_det = _load_sibling("detection")
_idx = _load_sibling("indexing")
_gui = _load_sibling("guidance")
_cg = _load_sibling("call_guard")
_cli = _load_sibling("cli_cmd")

# Shared constants & runtime state
RUNNER = _mcp.RUNNER
SETTINGS_NAME = _mcp.SETTINGS_NAME
ENV_ADMIN_IDS = _mcp.ENV_ADMIN_IDS
ENV_PROJECT_ROOTS = _mcp.ENV_PROJECT_ROOTS
LOCAL_PLATFORMS = _mcp.LOCAL_PLATFORMS
AUTOMATED_PLATFORMS = _mcp.AUTOMATED_PLATFORMS
MCP_SERVER = _mcp.MCP_SERVER
AGENT_SERVER = _mcp.AGENT_SERVER
UE_BUNDLE = _mcp.UE_BUNDLE
MANAGED_ENV = _mcp.MANAGED_ENV
ENV_ENGINE_ROOTS = _mcp.ENV_ENGINE_ROOTS
ENV_INDEX_ROOT = _mcp.ENV_INDEX_ROOT
RAG_TOOLS = _mcp.RAG_TOOLS
ENGINES_TTL = _mcp.ENGINES_TTL
AUTO_SETUP_RETRY = _mcp.AUTO_SETUP_RETRY
AUTO_OFF_NAME = _mcp.AUTO_OFF_NAME
ENV_KEYS = _mcp.ENV_KEYS
RECHECK_SECONDS = 30 * 60
RUNTIME_TTL = _mcp.RUNTIME_TTL
CATALOG_TTL = _det.CATALOG_TTL
CATALOG_SYNC_BUDGET = _det.CATALOG_SYNC_BUDGET
CATALOG_BG_BUDGET = _det.CATALOG_BG_BUDGET
CATALOG_MAX_DIRS = _det.CATALOG_MAX_DIRS
CHECK_TIMEOUT = _idx.CHECK_TIMEOUT
WAIT_DEFAULT, WAIT_MAX = _cg.WAIT_DEFAULT, _cg.WAIT_MAX
RAG_PREFIX = "mcp__unreal_rag__"
SYMBOL_TOOL = RAG_PREFIX + "unreal_symbol_lookup"
SEARCH_TOOL = RAG_PREFIX + "unreal_rag_search"
SYMBOL_TOP_K_CAP = _cg.SYMBOL_TOP_K_CAP
SYMBOL_SAFE_DETAIL = _cg.SYMBOL_SAFE_DETAIL
WAIT_CALL = _gui.WAIT_CALL
SCHEMA = _cg.SCHEMA

_ctx = None
_lock = threading.Lock()
_roles: "OrderedDict[str, str]" = OrderedDict()
_sessions: "OrderedDict[str, dict]" = OrderedDict()


def _t(key: str, **kw) -> str:
    return _msg.t(key, ctx=_ctx, **kw)


def resolve_lang() -> str:
    return _msg.resolve_lang(_ctx)


# Re-export public and test-facing symbols from submodules
for _src in (_mcp, _det, _idx, _gui, _cg, _cli):
    for _name in dir(_src):
        if _name in ("h", "bind", "logger", "Path", "OrderedDict", "annotations"):
            continue
        if _name.startswith("__"):
            continue
        if not hasattr(sys.modules[__name__], _name):
            setattr(sys.modules[__name__], _name, getattr(_src, _name))

# Bind facade reference to all submodules (enables test monkey-patching on this module)
_this = sys.modules[__name__]
for _sub in (_mcp, _det, _idx, _gui, _cg, _cli):
    _sub.bind(_this)


def register(ctx):
    global _ctx
    _ctx = ctx
    _msg.bind_ctx(ctx)
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    ctx.register_hook("transform_tool_result", on_transform_tool_result)
    ctx.register_tool(
        name="unreal_project_index",
        toolset="unreal-autoindex",
        schema=SCHEMA,
        handler=_handle_tool,
        description="Wait for / check / start Unreal project RAG indexing (admin only; "
                    "reports 'unavailable' on PCs without the Unreal MCP).",
        emoji="🔧",
    )
    try:
        ctx.register_cli_command(
            name="unreal",
            help=_t("cli.help"),
            setup_fn=_cli_setup,
            handler_fn=_cli_dispatch,
            description="hermes unreal setup [--build-all] | status | build | remove",
        )
    except Exception as exc:
        logger.debug("[unreal-autoindex] CLI command not registered: %s", exc)
