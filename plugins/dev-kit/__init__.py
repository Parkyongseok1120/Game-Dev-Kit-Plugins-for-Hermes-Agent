"""dev-kit for Hermes: hooks, dev tools (dev_status, repo_map, code_impact, plan_check, ue_log_tail),
the /dev chat command and `hermes dev-kit`.

Non-overlapping by design with Hermes core (which already provides /rollback checkpoints, dangerous
terminal command approval, and built-in linters for .py/.json/.yaml/.toml/.js/.ts/.go/.rs):

    pre_tool_call              edit_guard (write_file truncation/placeholder & game-engine asset guard), delete_guard
                               (a script on the command line deletes a folder), and commit gate on `git commit`
    transform_tool_result      game-dev quicklint (.uproject/.uplugin/C++/C#/GD/.ps1), missing Unreal includes, edit_guard
                               warn, commit gate findings & task completion; code-review opened / saved log read / a delete
                               refused: a reminder
    transform_llm_output       the final answer's file:line compared with the files, and a skipped review check named
    pre_verify                 a turn that edited files is about to end: the gate on current changes, once
    pre_llm_call               task anchor + one-shot /dev handoff note on new sessions + ready tool calls for questions
                               about uses, plans, structure and cleanups
    on_session_start           marks a new conversation so its first turn hears about handoff/unfinished task
    transform_terminal_output  long build logs cut down (code and search results stay), C++/UBT/MSVC/C# error and failed
                               Unreal test summary, cross-edit recurring-error & API-mismatch hints

Every hook keeps its own time budget and never fails the user's work.
"""
import argparse
import importlib
import importlib.util
import json
import logging
import os
import re
import shlex
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)
_HERE = Path(__file__).resolve().parent


def _load_sibling(stem):
    """Load a sibling module next to this __init__.py (works under both package import and spec_from_file_location)."""
    mod_name = f"{__name__}._{stem}"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(_HERE / f"{stem}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_schemas = _load_sibling("tool_schemas")
_slash = _load_sibling("slash_cmds")
DEV_STATUS = _schemas.DEV_STATUS
REPO_MAP = _schemas.REPO_MAP
CODE_IMPACT = _schemas.CODE_IMPACT
SYMBOL_REFS = _schemas.SYMBOL_REFS
SHARED_STATE = _schemas.SHARED_STATE
UE_LOG_TAIL = _schemas.UE_LOG_TAIL
PLAN_CHECK = _schemas.PLAN_CHECK
UNITY_LOG_TAIL = _schemas.UNITY_LOG_TAIL
UNITY_API_LOOKUP = _schemas.UNITY_API_LOOKUP
SHORT = _slash.SHORT
NO_REPO_ARG = _slash.NO_REPO_ARG
PLAIN_OK = _slash.PLAIN_OK
_dev_argv = _slash.dev_argv


def _load_kit():
    """The devkit package: bundled next to this file, else the source tree this plugin folder sits in."""
    try:
        return importlib.import_module(__name__ + ".devkit")
    except ImportError:
        pass
    for up in _HERE.parents:
        if (up / "devkit" / "__init__.py").is_file() and (up / "devkit" / "gate.py").is_file():
            if str(up) not in sys.path:
                sys.path.insert(0, str(up))
            return importlib.import_module("devkit")
    raise ImportError("dev-kit: the devkit package is missing; reinstall the plugin")


_kit = _load_kit()


def _m(name):
    return importlib.import_module(_kit.__name__ + "." + name)


gate = _m("gate")
anchor = _m("anchor")
config = _m("config")
gitio = _m("gitio")
msg = _m("msg")
status = _m("status")
editguard, delguard = _m("editguard"), _m("delguard")
trim = _m("trim")
rootfinder = _m("folder")
answercheck = _m("answercheck")
claims = _m("claims")
quicklint = _m("quicklint")
handoff = _m("handoff")
refs = _m("refs")
uecrash = _m("uecrash")
includes = _m("includes")
cli = _m("__main__")
util = _m("util")
t = msg.t

_ctx = None
_lock = threading.Lock()
_pending = {}            # tool_call_id -> [(repo, gate result, decision)]: read back by transform_tool_result
_edit_paths = {}         # tool_call_id -> (repo, path, optional warn text): post-edit quicklint/warn
_term_writes = {}        # tool_call_id -> (repo, [(path, (mtime_ns, size) | None)]): post-terminal quicklint/includes
_fresh = set()           # conversations that just started
_refused = {}            # session id -> True: Hermes refused a delete in it
_opened = {}             # session id -> claims.Opened: the files this conversation has looked into
_scripts = {}            # session id -> script files written in it
_hinted = {}             # session id -> the kinds of hints it has had
_errors = []             # the kit's own recent errors: (time, hook, text)
_cwd_of = {}             # session_id -> workspace seen during a turn: /dev commands get no cwd scope from Hermes
_turns = {}              # turn_id (or session_id) -> what this turn did: {"review": bool, "checked": str, "folders": [...]}
_repo_size_cache = {}    # repo str -> (ts, is_small)
_SMALL_SRC_MAX = 35
_GAME_ASSET_EXTS = (".uasset", ".umap", ".prefab", ".unity", ".asset", ".tscn", ".tres")
TERMINAL = "terminal"
EDIT_TOOLS = frozenset({"write_file", "patch", "edit_file"})


def _note_error(where, exc):
    text = "%s: %s" % (type(exc).__name__, exc) if isinstance(exc, BaseException) else str(exc)
    logger.debug("[dev-kit] %s failed: %s", where, text)
    with _lock:
        _errors.append((time.strftime("%H:%M:%S"), where, text[:300]))
        del _errors[:-10]


def _budget(cfg, default=5.0):
    try:
        return max(0.5, float(cfg.get("hook_budget_s") or default))
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ which folder the work happens in
def _session_folder(task_id="", session_id=""):
    """Session workspace folder via Hermes public plugin APIs only (no private core imports)."""
    if _ctx is not None:
        try:
            here = _ctx.session_cwd()
            if here and os.path.isdir(here):
                return here
        except Exception:
            pass
    try:
        from agent.runtime_cwd import resolve_agent_cwd
        resolved = str(resolve_agent_cwd())
        if resolved and os.path.isdir(resolved):
            return resolved
    except Exception:
        pass
    return os.getcwd()


def _remember_cwd(session_id, folder):
    """Called from in-turn hooks, where ctx.session_cwd() is the session's own workspace."""
    if session_id and folder and os.path.isdir(folder):
        with _lock:
            _cwd_of.pop(session_id, None)
            _cwd_of[session_id] = folder
            while len(_cwd_of) > 200:
                _cwd_of.pop(next(iter(_cwd_of)))


def _command_session_folder(session_id=""):
    """A slash command runs outside the turn scope, so ctx.session_cwd() falls back to the profile's
    terminal folder there. Prefer the workspace the same session reported during its last turn."""
    with _lock:
        known = _cwd_of.get(session_id or "")
    if known and os.path.isdir(known):
        return known
    return _session_folder("", session_id)


def _command_folder(args, task_id):
    base = _session_folder(task_id)
    workdir = args.get("workdir") if isinstance(args, dict) else None
    if isinstance(workdir, str) and workdir.strip():
        workdir = util.native_path(workdir.strip())
        return workdir if os.path.isabs(workdir) else os.path.join(base, workdir)
    return base


def _host_setting(key):
    """A value from Hermes' own settings screen for this plugin; None when it is not set there."""
    if _ctx is None or not hasattr(_ctx, "get_config"):
        return None
    return _ctx.get_config(key, None)


config.set_host(_host_setting)        # every config.load() in this process sees Hermes' settings: hooks, tools and /dev


def _load_cfg(repo):
    return config.load(repo)


def _repo_of(folder):
    try:
        return gitio.find_repo(folder)
    except Exception:
        return None


def _target_path(args, task_id, session_id):
    if not isinstance(args, dict):
        return None
    raw = args.get("path") or args.get("file_path") or args.get("target_file")
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = util.native_path(raw.strip())
    if not os.path.isabs(p):
        p = os.path.join(_session_folder(task_id, session_id), p)
    return p


def _file_sig(path):
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _snapshot_term_writes(tool_call_id, command, folder, repo, code=False):
    if not tool_call_id or not command:
        return
    try:
        paths = editguard.written_source_paths(command, folder, code=code)
        if not paths:
            return
        snaps = [(p, _file_sig(p)) for p in paths]
        with _lock:
            _term_writes[tool_call_id] = (repo, snaps)
            while len(_term_writes) > 100:
                _term_writes.pop(next(iter(_term_writes)))
    except Exception as exc:
        _note_error("pre_tool_call term_writes", exc)


# ------------------------------------------------------------------ hooks
def on_pre_tool_call(tool_name="", args=None, task_id="", session_id="", tool_call_id="", **kwargs):
    if tool_name in EDIT_TOOLS:
        try:
            base_dir = _session_folder(task_id, session_id)
            _remember_cwd(session_id, base_dir)
            target = _target_path(args, task_id, session_id)
            folder = os.path.dirname(target) if target else base_dir
            repo = _repo_of(folder) if folder and os.path.isdir(folder) else _repo_of(base_dir)
            cfg = _load_cfg(repo)
            _script_written(target, session_id)
            eg = editguard.check_edit(tool_name, args, base_dir, cfg)
            ewarn = None
            if eg is not None:
                if eg["action"] == "block":
                    return {"action": "block", "message": eg["message"]}
                if eg["action"] == "approve":
                    return {"action": "approve", "message": eg["message"], "rule_key": eg["rule_key"]}
                if eg["action"] == "warn":
                    ewarn = eg["message"]
            if tool_call_id and (target or ewarn):
                with _lock:
                    _edit_paths[tool_call_id] = (repo, target, ewarn)
                    while len(_edit_paths) > 100:
                        _edit_paths.pop(next(iter(_edit_paths)))
        except Exception as exc:
            _note_error("pre_tool_call edit", exc)
        return None

    if tool_name == "execute_code" and isinstance(args, dict) and isinstance(args.get("code"), str):
        code_body = args["code"]
        base_dir = _session_folder(task_id, session_id)
        repo = _repo_of(base_dir)
        cfg = _load_cfg(repo)
        eg = None
        try:
            eg = editguard.check_code(code_body, base_dir, cfg)
        except Exception as exc:
            _note_error("pre_tool_call edit_code", exc)
        if eg is not None and eg["action"] in ("block", "approve"):
            return {k: eg[k] for k in ("action", "message", "rule_key") if k != "rule_key" or eg["action"] == "approve"}
        if eg is not None:
            _keep(tool_call_id, [(None, None, {"message": eg["message"]})])
        note = _delete_check(code_body, lambda: base_dir, session_id, code=True)
        if note and note["action"] == "warn":
            _keep(tool_call_id, [(None, None, {"message": note["message"]})])
        if note and note["action"] != "warn":
            return note
        _snapshot_term_writes(tool_call_id, code_body, base_dir, repo, code=True)
        return None

    if tool_name != TERMINAL or not isinstance(args, dict):
        return None
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return None
    note = _delete_check(command, lambda: _command_folder(args, task_id), session_id, task_id=task_id)
    if note and note["action"] != "warn":
        return note
    if note:
        _keep(tool_call_id, [(None, None, {"message": note["message"]})])
    note = None
    cmd_folder = None
    if editguard.may_write(command):
        try:
            cmd_folder = _command_folder(args, task_id)
            eg = editguard.check_command(command, cmd_folder, _load_cfg(_repo_of(cmd_folder)))
            if eg is not None and eg["action"] in ("block", "approve"):
                return {k: eg[k] for k in ("action", "message", "rule_key") if k != "rule_key" or eg["action"] == "approve"}
            note = eg["message"] if eg else None
        except Exception as exc:
            _note_error("pre_tool_call edit", exc)
    if note:
        _keep(tool_call_id, [(None, None, {"message": note})])
    if any(tok in command for tok in (">", "tee", "sed", "perl", "Set-Content", "Add-Content", "Out-File", "write_text", "write_bytes", "writeFile", "open(")):
        if cmd_folder is None:
            cmd_folder = _command_folder(args, task_id)
        _snapshot_term_writes(tool_call_id, command, cmd_folder, _repo_of(cmd_folder), code=False)
    if not (gate.mentions_commit(command) or gate.may_alias(command)):
        return None                                   # the common case: plain string checks only
    try:
        return _gate_commit(command, args, task_id, tool_call_id)
    except Exception as exc:                          # the kit's own failure never blocks the user's commit
        _note_error("pre_tool_call", exc)
        return None


def _script_written(path, session_id):
    """A script file that was written in this conversation: it is read when a command runs it."""
    if path and delguard.is_script(path):
        with _lock:
            _scripts.setdefault(session_id, set()).add(os.path.normcase(os.path.normpath(path)))
            while len(_scripts) > 50:
                _scripts.pop(next(iter(_scripts)))


def _delete_check(text, folder_of, session_id, code=False, task_id=""):
    with _lock:
        written = set(_scripts.get(session_id, ())) if not code else set()
    if not delguard.may_delete(text) and not (written and delguard.may_run(text)) and not (not code and delguard.may_make(text)):
        return None
    try:
        folder = folder_of()
        with _lock:
            refused = session_id in _refused
        for path in delguard.made(text, folder) if not code else ():
            _script_written(path, session_id)
        return delguard.check(text, folder, _load_cfg(_repo_of(folder)), refused, code, written, delguard.someone_there(_ctx))
    except Exception as exc:
        _note_error("pre_tool_call delete", exc)
        return None


def _delete_refused(tool_name, args, result, session_id):
    """Hermes refused a delete: its own message asks for "an alternative approach", which a model reads as another way to delete."""
    if tool_name not in (TERMINAL, "execute_code") or not isinstance(args, dict) or not isinstance(result, str) or "BLOCKED" not in result[:4000]:
        return None
    if delguard.mode_of(_load_cfg(None)) == "off":
        return None
    try:
        data = json.loads(result)
        error = str(data.get("error") or "")
    except (ValueError, AttributeError):
        return None
    if not error.startswith("BLOCKED"):
        return None                                   # the word came from the output of a command that ran
    ours = "dev-kit:delete:" in error or t("delguard.head") in error
    if not ours and not (data.get("status") == "blocked" and delguard.direct(str(args.get("command") or ""))):
        return None
    with _lock:
        _refused[session_id] = True
        while len(_refused) > 50:
            _refused.pop(next(iter(_refused)))
    return t("delguard.refused")


def _keep(tool_call_id, items):
    """What transform_tool_result will say under the result of this call."""
    if not tool_call_id or not items:
        return
    with _lock:
        _pending[tool_call_id] = _pending.get(tool_call_id, []) + items
        while len(_pending) > 50:
            _pending.pop(next(iter(_pending)))


def _gate_commit(command, args, task_id, tool_call_id):
    first = gate.parse_command(command, _command_folder(args, task_id), gitio.git_aliases)
    if not first or first.get("dry_run"):
        return None
    infos = [first] + first.pop("others", [])
    approvals, items = [], []
    for info in infos:
        repo = None if info.get("lost") else _repo_of(info["cwd"])
        if repo is None:
            why = t("gate.nowhere", info["lost"]) if info.get("lost") else \
                t("gate.newrepo", info["cwd"]) if re.search(r"\b(?:init|clone|worktree)\b", command) else ""
            if why:                                       # not silent: the model reads under the result that nothing was checked
                items.append((None, None, {"message": t("gate.skipped", why)}))
            continue
        cfg = _load_cfg(repo)
        if cfg.get("gate") == "off":
            continue
        result, err = gate.run_budgeted(lambda: gate.evaluate(repo, cfg, info=info, source="hook"), _budget(cfg) / len(infos))
        if result is None:
            _note_error("gate", err or "no result")
            gate.log(repo, {"source": "hook", "mode": cfg.get("gate"), "findings": [], "title": "", "target": None},
                     "skipped", {"error": err})
            items.append((repo, None, {"message": t("gate.skipped", err or "no result")}))
            continue
        decision = gate.decide(repo, result)
        gate.log(repo, result, decision["action"], {"tool_call_id": tool_call_id or ""})
        if decision["action"] == "block":
            return {"action": "block", "message": t("gate.block.head") + "\n" + decision["message"]}
        items.append((repo, result, decision))
        if decision["action"] == "approve":
            approvals.append((decision["message"], next((f["key"] for f in result["findings"] if f["cls"] == "approve"), "gate")))
    _keep(tool_call_id, items)
    if approvals:
        return {"action": "approve", "message": t("gate.approve.head") + "\n" + "\n".join(m for m, _ in approvals),
                "rule_key": "dev-kit:%s" % approvals[0][1]}
    return None


def _exit_code(result):
    try:
        data = json.loads(result) if isinstance(result, str) else result
        return int(data.get("exit_code")) if isinstance(data, dict) and data.get("exit_code") is not None else None
    except (ValueError, TypeError, AttributeError):
        return None


REVIEW_CHECK = re.compile(r"(?:review_facts\.py[\"']?\s+|\breview\s+)check\s+\S")
PLAN_SKILL = re.compile(r"(?:^|[:/])dev-plan$")
INVOKED_PLAN = re.compile(r"The user has invoked the [^\n]{0,40}dev-plan\b|^Skills loaded:[^\n]*\bdev-plan\b", re.M)
REVIEW_SKILL = re.compile(r"(?:^|[:/])code-review$")
INVOKED_REVIEW = re.compile(r"The user has invoked the [^\n]{0,40}code-review\b|^Skills loaded:[^\n]*\bcode-review\b", re.M)
SHELL_CD = re.compile(r"(?:^|[;&|\n(]\s*)cd\s+(?:/d\s+)?(\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|]+)|--repo[ =](\"[^\"\n]+\"|'[^'\n]+'|[^\s;&|]+)|-C\s+(\"[^\"\n]+\"|'[^'\n]+')")


def _begin_turn(key, user_message, session_id=""):
    if not key:
        return
    text = user_message if isinstance(user_message, str) else ""
    with _lock:
        before = next((x["folders"] for x in reversed(list(_turns.values())) if session_id and x["session"] == session_id), [])
        _turns.pop(key, None)
        asks = refs.about(text[:20000])
        _turns[key] = {"review": bool(INVOKED_REVIEW.search(text[:4000])), "checked": "", "folders": before[-20:],
                       "session": session_id, "plan": any(asks.values()) or bool(INVOKED_PLAN.search(text[:4000])),
                       "whole": asks["structure"], "edited": False}
        while len(_turns) > 200:
            _turns.pop(next(iter(_turns)))


def _opened_of(session_id):
    with _lock:
        got = _opened.setdefault(session_id or "", claims.Opened())
        while len(_opened) > 100:
            _opened.pop(next(iter(_opened)))
        return got


def _follow_files(tool_name, args, task_id, session_id):
    """Which files this conversation opened, and whether this turn changed code: what a plan is compared with at its end."""
    base = _session_folder(task_id, session_id)
    _opened_of(session_id).call(tool_name, args, base)
    if tool_name in EDIT_TOOLS:
        path = _target_path(args, task_id, session_id)
        if path and path.lower().endswith(claims.SOURCE) and _repo_of(os.path.dirname(path)) is not None:
            with _lock:
                for turn in _turns.values():
                    if turn["session"] == session_id:
                        turn["edited"] = True


def _native(path):
    """/c/Users/x (Git Bash on Windows) -> C:/Users/x"""
    return util.native_path(path.strip().strip("\"'"))


def _saved_log(path):
    parts = path.replace("\\", "/").rsplit("/", 2)
    home = str(gitio.kit_home()).replace("\\", "/").lower()
    return len(parts) == 3 and parts[1] == "outputs" and path.replace("\\", "/").lower().startswith(home)


def _follow_turn(tool_name, args, result, key):
    """Remembers what the final answer's check needs to know. -> a note for the model under this result, or None."""
    args = args if isinstance(args, dict) else {}
    with _lock:
        turn = _turns.get(key or "")
    if turn is None:
        return None
    folders, note = [], None
    if tool_name == "skill_view":
        if REVIEW_SKILL.search(str(args.get("name") or "").strip()):
            turn["review"] = True
        if PLAN_SKILL.search(str(args.get("name") or "").strip()):
            turn["plan"] = True
        if turn["review"] and not args.get("file_path"):
            note = t("answer.skill")          # also under a skill opened after it: that is where "read-only" rules come from
    elif tool_name == TERMINAL:
        command = args.get("command") if isinstance(args.get("command"), str) else ""
        folders = [next(g for g in m.groups() if g) for m in SHELL_CD.finditer(command[:4000])]
        if isinstance(args.get("workdir"), str):
            folders.append(args["workdir"])
        if REVIEW_CHECK.search(command):
            turn["checked"] = "passed" if _exit_code(result) == 0 else "failed"
    else:
        for key in ("path", "file_path", "repo"):
            if isinstance(args.get(key), str) and args[key].strip():
                folders.append(args[key])
        if tool_name == "read_file" and folders and _saved_log(_native(folders[0])):
            note, folders = t("answer.log"), []
    with _lock:
        for f in map(_native, folders):
            if os.path.isabs(f) and f not in turn["folders"]:
                turn["folders"] = (turn["folders"] + [f])[-60:]
    return note


def _tool_repo(given, task_id, session_id, plain=False):
    """The repository a tool call is about -> (repo or None, the folder that was tried). A desktop chat often runs in
    the home folder while its commands work somewhere else (`cd <project> && ...`), so without a `repo` argument the
    repository this conversation used last stands in for a session folder that is in none.
    plain: the tool also works on a project folder without git; an unnamed one must look like a project."""
    def root(f, marked):
        try:
            return rootfinder.find_root(f, marked) if plain else gitio.find_repo(f)
        except Exception:
            return None
    given = "" if given is None else str(given).strip()
    folder = _native(given) if given else _session_folder(task_id, session_id)
    repo = root(folder, not given)
    if repo is not None or given:
        return repo, folder
    with _lock:
        seen = next((list(x["folders"]) for x in reversed(list(_turns.values())) if session_id and x["session"] == session_id), [])
    for f in list(reversed(seen))[:12]:
        while f and not os.path.isdir(f) and os.path.dirname(f) != f:
            f = os.path.dirname(f)
        found = root(f, True) if f else None
        if found is not None:
            return found, f
    return root(folder, False), folder


def _why_norepo(folder):
    """The real reason: no such folder, no .git, a broken one, another owner, or no git command."""
    try:
        gitio.find_repo(folder)
    except util.Fail as exc:
        return str(exc)
    return gitio.norepo_message(folder)


def _norepo(folder):
    return json.dumps({"ok": False, "error": "[dev-kit] " + _why_norepo(folder) + " " + t("tool.norepo")}, ensure_ascii=False)


def on_transform_tool_result(tool_name="", args=None, result=None, tool_call_id="", session_id="", turn_id="", **kwargs):
    note = None
    try:
        note = _follow_turn(tool_name, args, result, turn_id or session_id)
    except Exception as exc:
        _note_error("follow turn", exc)
    try:
        _follow_files(tool_name, args, kwargs.get("task_id") or "", session_id)
    except Exception as exc:
        _note_error("follow files", exc)
    try:
        note = "\n".join(x for x in (note, _delete_refused(tool_name, args, result, session_id)) if x)
    except Exception as exc:
        _note_error("delete refused", exc)
    out = _tool_notes(tool_name, result, tool_call_id)
    if not note:
        return out
    text = out if isinstance(out, str) else result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    return text + "\n\n" + note


PLAN_LETTERS = 600       # a shorter answer to a planning question is no plan


def on_transform_llm_output(response_text="", session_id="", turn_id="", **kwargs):
    """Adds a short note under the final answer; the answer itself is never changed."""
    try:
        if not isinstance(response_text, str) or not response_text.strip():
            return None
        with _lock:
            turn = dict(_turns.get(turn_id or session_id) or {})
        review = bool(turn.get("review"))
        plan = bool(turn.get("plan")) and not turn.get("edited") and len(response_text) >= PLAN_LETTERS
        if not review and not plan and len(answercheck.citations(response_text)) < answercheck.MIN_CITES:
            return None                               # the common case: plain string checks only
        base = _session_folder("", session_id)
        cfg = _load_cfg(None)
        if cfg.get("answer_check") in ("off", False):       # YAML reads a bare off as false
            return None

        notes = []

        def work():
            folders = []
            for f in [base] + list(reversed(turn.get("folders") or [])):
                while f and not os.path.isdir(f) and os.path.dirname(f) != f:
                    f = os.path.dirname(f)
                if f and f not in folders:
                    folders.append(f)
            started = time.monotonic()
            notes.append(answercheck.note(response_text, folders[:20], review, turn.get("checked") or ""))
            if plan:
                repo = (_repo_of(base)
                        or answercheck.pick_repo(folders[:20], answercheck.citations(response_text))[0]
                        or _tool_repo("", "", session_id, plain=True)[0])
                if repo is not None:
                    notes.append(claims.note(response_text, repo, cfg, _opened_of(session_id), bool(turn.get("whole")),
                                             _budget(cfg) - (time.monotonic() - started) - 0.3))
        _, err = gate.run_budgeted(work, _budget(cfg))
        if err:
            _note_error("transform_llm_output", err)
        note = "\n\n".join(x for x in list(notes) if x)
        return response_text.rstrip() + "\n\n---\n" + note if note else None
    except Exception as exc:
        _note_error("transform_llm_output", exc)
        return None


def _tool_notes(tool_name, result, tool_call_id):
    if not tool_call_id:
        return None
    if tool_name in EDIT_TOOLS:
        with _lock:
            edit_item = _edit_paths.pop(tool_call_id, None)
        if not edit_item:
            return None
        try:
            repo, target, ewarn = edit_item
            cfg = _load_cfg(repo)
            notes = []
            if ewarn:
                notes.append(ewarn)
            if target:
                ql = quicklint.check_file(target, cfg)
                if ql:
                    notes.append(ql)
                inc = includes.check_file(target, cfg)
                if inc:
                    notes.append(inc)
            if not notes:
                return None
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            return text + "\n\n" + "\n".join(notes)
        except Exception as exc:
            _note_error("quicklint", exc)
            return None

    if tool_name not in (TERMINAL, "execute_code"):
        return None
    with _lock:
        kept = _pending.pop(tool_call_id, None)
        tw = _term_writes.pop(tool_call_id, None)
    if not kept and not tw:
        return None
    try:
        notes = []
        for repo, res, decision in (kept or ()):
            if res is None or res["findings"]:
                notes.append(decision["message"])
            if res is None or _exit_code(result) != 0:
                continue
            done = anchor.commit_passed(repo, res)
            if done:
                notes.append(t("hook.task_done", done["id"], done["id"]))
        if tw:
            tw_repo, snaps = tw
            cfg = _load_cfg(tw_repo)
            checked = 0
            for path, before in snaps:
                if checked >= 5:
                    break
                after = _file_sig(path)
                if after is None or after == before:
                    continue
                checked += 1
                ql = quicklint.check_file(path, cfg)
                if ql:
                    notes.append(ql)
                inc = includes.check_file(path, cfg)
                if inc:
                    notes.append(inc)
        if not notes:
            return None
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        return text + "\n\n" + "\n".join(notes)
    except Exception as exc:
        _note_error("transform_tool_result", exc)
        return None


def on_pre_verify(session_id="", attempt=0, changed_paths=None, **kwargs):
    changed_paths = [p for p in changed_paths if isinstance(p, str)] if isinstance(changed_paths, (list, tuple, set)) else []
    if attempt:
        return None                                   # once per turn end
    try:
        return _verify_changes(session_id, changed_paths or [])
    except Exception as exc:
        _note_error("pre_verify", exc)
        return None


VERIFY_SKIP = ("branch_base", "test_count")           # about the task's commits, not this turn's edits


def _verify_changes(session_id, changed_paths):
    repos = []
    for p in list(changed_paths)[:20]:
        p = util.native_path(p)
        folder = p if os.path.isdir(p) else os.path.dirname(p) if os.path.isabs(p) else ""
        repo = _repo_of(folder) if folder and os.path.isdir(folder) else None
        if repo is not None and repo not in repos:
            repos.append(repo)
    if not repos:
        repo = _repo_of(_session_folder("", session_id))
        repos = [repo] if repo is not None else []
    parts = []
    for repo in repos[:3]:
        cfg = _load_cfg(repo)
        if cfg.get("gate") == "off":
            continue
        result, err = gate.run_budgeted(lambda: gate.evaluate(repo, cfg, info=status.preview_info(repo), source="pre_verify"),
                                        _budget(cfg))
        if result is None:
            _note_error("pre_verify gate", err or "no result")
            continue                                  # dev_status and the commit itself say it when it matters
        result["findings"] = [f for f in result["findings"] if f["item"] not in VERIFY_SKIP]
        gate.log(repo, result, "nudge" if result["findings"] else None, {"pre_verify": True})
        if result["findings"]:
            parts.append(gate.render(dict(result, mode="warn"), short_form=True))
    if not parts:
        return None
    return {"action": "continue", "message": t("hook.verify.head") + "\n" + "\n\n".join(parts)}


def _hints_of(session_id):
    """The kinds of hints this session has had (see refs.hint)."""
    with _lock:
        seen = _hinted.setdefault(session_id, set())
        while len(_hinted) > 200:
            _hinted.pop(next(iter(_hinted)))
        return seen


def _know_files(session_id, task_id, user_message, history):
    """A conversation that this process has not seen before: the files it opened come from its own tool calls."""
    with _lock:
        new = (session_id or "") not in _opened
    got = _opened_of(session_id)
    folder = _session_folder(task_id, session_id)
    if new and isinstance(history, list):
        got.replay(history[-2000:], folder)
    if isinstance(user_message, str) and "```" in user_message:
        got.pasted(user_message, folder)              # code that came with the question


def _is_small_repo(repo):
    """True for small non-game-engine repos (<35 source files, 0 game assets, no UE/Unity/Godot markers).
    Game-engine repos always keep full hints because binary/GUID/scene asset refs matter even in small projects."""
    key = str(repo)
    now = time.monotonic()
    with _lock:
        hit = _repo_size_cache.get(key)
        if hit and now - hit[0] < 60.0:
            return hit[1]
    try:
        repomap_mod = _m("repomap")
        profiles_mod = _m("profiles")
        listed = rootfinder.files(Path(repo)) if rootfinder.is_plain(Path(repo)) else gitio.tracked(Path(repo))
        if profiles_mod.detect(listed) is not None:
            small = False
        else:
            src_n = sum(1 for f in listed if repomap_mod.language(f) and not repomap_mod._skipped(f))
            asset_n = sum(1 for f in listed if f.lower().endswith(_GAME_ASSET_EXTS))
            small = src_n < _SMALL_SRC_MAX and asset_n == 0
    except Exception:
        small = False
    with _lock:
        _repo_size_cache[key] = (now, small)
        while len(_repo_size_cache) > 50:
            _repo_size_cache.pop(next(iter(_repo_size_cache)))
    return small


def _find_godot_dir(base: Path) -> Path | None:
    if (base / "project.godot").is_file():
        return base
    try:
        for i, child in enumerate(sorted(base.iterdir())):
            if i >= 30:
                break
            if child.is_dir() and not child.name.startswith(".") and (child / "project.godot").is_file():
                return child
    except OSError:
        pass
    return None


def _workspace_env_banner(folder: str, repo: Path | None, cfg: dict) -> str | None:
    """Classify the active workspace (Unreal / Unity / Godot / general project / plain folder) on turn 1
    so the model uses matching engine tools and never calls mismatched game-engine tools."""
    base = Path(repo) if repo is not None else (Path(folder) if folder and os.path.isdir(folder) else None)
    if base is None:
        return None
    try:
        if rootfinder._too_broad(base.resolve()):
            return None
    except OSError:
        return None

    ue_root = uecrash.find_ue_project_root(str(base))
    if ue_root is not None:
        ups = sorted(ue_root.glob("*.uproject"))
        up_name = ups[0].name if ups else "*.uproject"
        ver = "?"
        if ups:
            try:
                meta = json.loads(ups[0].read_text(encoding="utf-8-sig"))
                assoc = str((meta or {}).get("EngineAssociation") or "").strip()
                if assoc:
                    ver = assoc
            except (OSError, ValueError):
                pass
        rel_ue = os.path.relpath(str(ue_root), str(base)).replace("\\", "/") if repo is not None else ue_root.name
        return t("hook.ue.env", ver, rel_ue, up_name)

    uprof = _m("profiles").unity
    updir = uprof.find_project_dir(base)
    if updir is not None:
        uver = uprof.editor_version(base) or "?"
        ued_info = uprof.find_editor(base, cfg=cfg)
        ued = ued_info[0] if isinstance(ued_info, tuple) else (ued_info or "(not found)")
        rel_proj = os.path.relpath(str(updir), str(base)).replace("\\", "/")
        env_line = t("hook.unity.env", uver, rel_proj, ued)
        if uprof.is_editor_locked(base):
            env_line += " " + t("prof.unity.locked")
        return env_line

    gdir = _find_godot_dir(base)
    if gdir is not None:
        rel_gd = os.path.relpath(str(gdir), str(base)).replace("\\", "/")
        return t("hook.godot.env", rel_gd)

    is_plain = repo is None or rootfinder.is_plain(base)
    label = t("hook.generic.plain") if is_plain else t("hook.generic.repo")
    return t("hook.generic.env", label, base.name)


def on_pre_llm_call(session_id="", task_id="", user_message="", is_first_turn=False, turn_id="", **kwargs):
    try:
        try:
            _know_files(session_id, task_id, user_message, kwargs.get("conversation_history"))
        except Exception as exc:
            _note_error("know files", exc)
        _begin_turn(turn_id or session_id, user_message, session_id)
        first = bool(is_first_turn)
        with _lock:
            if session_id in _fresh:
                _fresh.discard(session_id)
                first = True
        folder = _session_folder(task_id, session_id)
        _remember_cwd(session_id, folder)
        repo = _repo_of(folder)
        if repo is None:
            if first and folder and os.path.isdir(folder):
                cfg = _load_cfg(None)
                env_line = _workspace_env_banner(folder, None, cfg)
                return {"context": env_line} if env_line else None
            return None
        cfg = _load_cfg(repo)
        box = {}

        def work():
            started = anchor.from_message(repo, user_message if isinstance(user_message, str) else "", cfg, session_id)
            box["text"] = anchor.reminder(repo, cfg, session_id, first)
            if started:
                box["started"] = t("hook.started", started["id"], started["sheet"])
            sr_mode = cfg.get("small_repo_hints", "auto")
            is_small = (sr_mode == "off") or (sr_mode == "auto" and _is_small_repo(repo))
            box["refs"] = refs.hint(user_message, _hints_of(session_id), small_repo=is_small) if isinstance(user_message, str) else None
            asks = refs.about(user_message) if isinstance(user_message, str) else {}
            if first:
                box["handoff"] = handoff.take_for_new_session(repo)
                box["ws_env"] = _workspace_env_banner(folder, repo, cfg)
            if first or any(asks.values()):
                if uecrash.find_ue_project_root(folder) is not None:
                    _m("deltypes").warm(repo)              # so that the first commit, edit or plan need not wait
                    includes.warm(folder, cfg)
                elif _m("profiles").unity.find_project_dir(repo) is not None:
                    _m("deltypes").warm(repo)
        _, err = gate.run_budgeted(lambda: work(), min(_budget(cfg), 2.0))
        if err:
            _note_error("pre_llm_call", err)
        text = "\n".join(x for x in (box.get("ws_env"), box.get("started"), box.get("handoff"), box.get("text"), box.get("refs")) if x)
        return {"context": text} if text else None
    except Exception as exc:
        _note_error("pre_llm_call", exc)
        return None


def on_session_start(session_id="", **kwargs):
    if session_id:
        with _lock:
            _fresh.add(session_id)
            while len(_fresh) > 200:
                _fresh.pop()
    return None


def on_transform_terminal_output(command="", output="", returncode=0, session_id="", task_id="", **kwargs):
    try:
        folder = _session_folder(task_id, session_id)
        repo = _repo_of(folder) if folder and os.path.isdir(folder) else None
        cfg = _load_cfg(repo)
        return trim.process_output(command, output, returncode, repo=repo,
                                   session_id=str(session_id or ""), cfg=cfg)
    except Exception as exc:
        _note_error("transform_terminal_output", exc)
        return None


# ------------------------------------------------------------------ the tools
def _dev_status(params=None, task_id="", session_id="", **kwargs):
    params = params if isinstance(params, dict) else {}
    try:
        repo, folder = _tool_repo(params.get("path"), task_id, session_id)
        if repo is None:
            return _norepo(folder)
        if _repo_of(folder) is None:
            folder = str(repo)
        with_gate = params.get("gate") is not False
        data, err = gate.run_budgeted(lambda: status.collect(folder, with_gate=with_gate), 60.0)
        if data is None:
            return json.dumps({"ok": False, "error": err or "no result"}, ensure_ascii=False)
        data["ok"] = True
        data["text"] = status.render(data)
        bad = config.problems(_repo_of(folder))
        if bad:
            data["settings_problems"] = bad
            data["text"] += "\n" + "\n".join("  ! " + x for x in bad)
        return json.dumps(data, ensure_ascii=False)
    except Exception as exc:
        _note_error("dev_status", exc)
        return json.dumps({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, ensure_ascii=False)


def _ue_log_tail(params=None, task_id="", session_id="", **kwargs):
    params = params if isinstance(params, dict) else {}
    try:
        base = _session_folder(task_id, session_id)
        given = params.get("path")
        given = given.strip() if isinstance(given, str) else ""
        folder = os.path.join(base, util.native_path(given)) if given else base
        max_lines = max(5, min(60, _limit({"limit": params.get("lines")}, 25)))
        config.load(_repo_of(folder) if os.path.isdir(folder) else None)
        data, err = gate.run_budgeted(lambda: uecrash.summarize(folder, max_lines=max_lines), 10.0)
        if data is None:
            return json.dumps({"ok": False, "error": err or "no result"}, ensure_ascii=False)
        data["text"] = uecrash.render(data)
        return json.dumps(data, ensure_ascii=False)
    except util.Fail as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
    except Exception as exc:
        _note_error("ue_log_tail", exc)
        return json.dumps({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, ensure_ascii=False)


def _cap_tool_output(text, repo, cfg):
    """Keep dev-kit tool responses bounded so one large output never triggers context compaction."""
    if not isinstance(text, str):
        return text
    cap = int((cfg or {}).get("tool_output_max_chars") or 12000)
    if len(text) <= cap:
        return text
    lines = text.splitlines()
    head_budget = max(200, cap * 3 // 4)
    tail_budget = max(100, cap // 4)
    head, used = [], 0
    for ln in lines:
        add = len(ln) + 1
        if head and used + add > head_budget:
            break
        head.append(trim._clip(ln, head_budget) if len(ln) > head_budget else ln)
        used += add
    tail, used = [], 0
    for ln in reversed(lines[len(head):]):
        add = len(ln) + 1
        if tail and used + add > tail_budget:
            break
        tail.append(trim._clip(ln, tail_budget) if len(ln) > tail_budget else ln)
        used += add
    tail.reverse()
    omitted_lines = max(0, len(lines) - len(head) - len(tail))
    omitted_chars = max(0, len(text) - sum(len(x) + 1 for x in head) - sum(len(x) + 1 for x in tail))
    saved = trim._save_full(text, repo)
    if saved is not None:
        offset = len(head) + 1
        call = '{"path": "%s", "offset": %d, "limit": %d}' % (saved.as_posix(), offset, min(300, max(1, omitted_lines)))
        header = t("tool.trimmed", len(text), len(lines), call)
    else:
        header = t("tool.trimmed.unsaved", len(text), len(lines))
    parts = [header] + head
    if omitted_lines > 0 or omitted_chars > 0:
        parts.append(t("tool.gap", omitted_lines, omitted_chars))
    parts += tail
    return "\n".join(parts)


def _run_tool(name, params, task_id, session_id, work):
    params = params if isinstance(params, dict) else {}
    try:
        repo, folder = _tool_repo(params.get("repo"), task_id, session_id, plain=True)
        if repo is None:
            return _norepo(folder)
        cfg = _m("config").load(repo)
        text, err = gate.run_budgeted(lambda: work(repo, cfg, params), 90.0)
        if text is None:
            return json.dumps({"ok": False, "error": err or "no result"}, ensure_ascii=False)
        text = _cap_tool_output(text, repo, cfg)
        return json.dumps({"ok": True, "repo": str(repo), "text": text}, ensure_ascii=False)
    except util.Fail as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
    except Exception as exc:
        _note_error(name, exc)
        return json.dumps({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, ensure_ascii=False)


def _need(p, key, example):
    """A required text argument; the model gets an example instead of a bare exception."""
    value = p.get(key)
    if value is None or not str(value).strip():
        raise util.Fail(t("arg.need", key, key, example))
    return str(value).strip()


def _limit(p, default):
    try:
        return max(1, min(500, int(float(p.get("limit") or default))))
    except (TypeError, ValueError, OverflowError):
        return default


def _repo_map(params=None, task_id="", session_id="", **kwargs):
    def work(repo, cfg, p):
        focus = str(p.get("focus") or p.get("path") or "") or None
        view = str(p.get("view") or "") or ("focus" if focus else "overview")
        if focus and view == "overview":
            view = "focus"
        lim = _limit(p, 25) if p.get("limit") is not None else None
        return _m("repomap").view(repo, cfg, view, focus, limit=lim)
    return _run_tool("repo_map", params, task_id, session_id, work)


def _plan_check(params=None, task_id="", session_id="", **kwargs):
    params = params if isinstance(params, dict) else {}
    try:
        repo, folder = _tool_repo(params.get("repo"), task_id, session_id, plain=True)
        if repo is None:
            return _norepo(folder)
        pl = _m("plan")
        cfg = _m("config").load(repo)
        action = str(params.get("action") or "check").strip().lower()
        if action == "new":
            title = str(params.get("title") or params.get("plan") or "").strip() or None
            path, err = gate.run_budgeted(lambda: pl.new(repo, cfg, title), 30.0)
            if path is None:
                return json.dumps({"ok": False, "error": err or "no result"}, ensure_ascii=False)
            label = path.name[:-len(".plan.md")] if path.name.endswith(".plan.md") else path.stem
            return json.dumps({"ok": True, "path": str(path), "label": label, "text": t("plan.made", path)}, ensure_ascii=False)

        draft = params.get("draft")
        if not (isinstance(draft, str) and draft.strip()) and action == "draft":
            draft = params.get("text") or params.get("plan")
        if isinstance(draft, str) and draft.strip():
            def work_draft():
                with _lock:
                    opened = _opened.get(session_id or "")
                return pl.check_draft(repo, cfg, draft, opened), "draft"
            out, err = gate.run_budgeted(work_draft, 90.0)
        else:
            def work():
                path = pl.locate(repo, str(params.get("plan") or "").strip() or "?")
                label = path.name[:-len(".plan.md")] if path.name.endswith(".plan.md") else path.stem
                with _lock:
                    opened = _opened.get(session_id or "")
                return pl.check(repo, cfg, path, opened), label
            out, err = gate.run_budgeted(work, 90.0)
        if out is None:
            return json.dumps({"ok": False, "error": err or "no result"}, ensure_ascii=False)
        res, label = out
        return json.dumps({"ok": not res["problems"], "problems": res["problems"], "warnings": res["warnings"],
                           "notes": res["notes"], "path": res["path"], "text": _cap_tool_output(pl.render(res, label), repo, cfg)}, ensure_ascii=False)
    except util.Fail as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
    except Exception as exc:
        _note_error("plan_check", exc)
        return json.dumps({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, ensure_ascii=False)


def _code_impact(params=None, task_id="", session_id="", **kwargs):
    def work(repo, cfg, p):
        imp = _m("impact")
        gone = _m("refs").targets_of(repo, p.get("remove"))
        if gone:
            d = _m("delorder")
            return d.render(d.remove_impact(repo, cfg, gone, time.time() + 60.0), _limit(p, 35))
        return imp.render(imp.impact(repo, cfg, _need(p, "target", "AMyWeapon::Fire")), _limit(p, 35))
    return _run_tool("code_impact", params, task_id, session_id, work)

def _symbol_refs(params=None, task_id="", session_id="", **kwargs):
    def work(repo, cfg, p):
        r = _m("refs")
        assets = str(p.get("assets")).lower() not in ("false", "0", "no")
        full = str(p.get("full_assets")).lower() in ("true", "1", "yes")
        names = r.targets_of(repo, p.get("targets"), p.get("target"))
        if len(names) > 1:
            return r.render_many(r.many(repo, cfg, names, assets, full))
        return r.render_refs(r.refs(repo, cfg, names[0] if names else _need(p, "target", "AMyWeapon"), assets, full), _limit(p, 40))
    return _run_tool("symbol_refs", params, task_id, session_id, work)


def _shared_state(params=None, task_id="", session_id="", **kwargs):
    def work(repo, cfg, p):
        r = _m("refs")
        return r.render_state(r.shared_state(repo, cfg, _need(p, "name", "CurrentHealth"), str(p.get("where") or "") or None))
    return _run_tool("shared_state", params, task_id, session_id, work)



# ------------------------------------------------------------------ /dev in the chat
def _unity_log_tail(params=None, task_id="", session_id="", **kwargs):
    params = params if isinstance(params, dict) else {}
    try:
        base = _session_folder(task_id, session_id)
        given = params.get("path")
        given = given.strip() if isinstance(given, str) else ""
        target = os.path.join(base, util.native_path(given)) if given else None
        max_lines = max(5, min(60, _limit({"limit": params.get("lines")}, 25)))
        config.load(_repo_of(base) if os.path.isdir(base) else None)
        ulog = _m("unitylog")
        data, err = gate.run_budgeted(lambda: ulog.extract(target, max_lines=max_lines), 10.0)
        if data is None:
            return json.dumps({"ok": False, "error": err or "no result"}, ensure_ascii=False)
        data["text"] = ulog.render(data)
        return json.dumps(data, ensure_ascii=False)
    except Exception as exc:
        _note_error("unity_log_tail", exc)
        return json.dumps({"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, ensure_ascii=False)


def _unity_api_lookup(params=None, task_id="", session_id="", **kwargs):
    def work(repo, cfg, p):
        uapi = _m("unityapi")
        query = _need(p, "query", "FindFirstObjectByType")
        scope = str(p.get("scope") or "all").strip().lower()
        if scope not in ("all", "engine", "packages"):
            scope = "all"
        res = uapi.lookup(repo, query, cfg=cfg, limit=_limit(p, 10), scope=scope)
        return uapi.render(res)
    return _run_tool("unity_api_lookup", params, task_id, session_id, work)


def _dev_command(raw_args="", session_id="", **kwargs):
    return _slash.run_dev_command(sys.modules[__name__], raw_args=raw_args, session_id=session_id)


# ------------------------------------------------------------------ hermes dev-kit ...
def _cli_setup(parser):
    _slash.cli_setup(parser, _cli_run)


def _cli_run(args):
    return cli.main(list(getattr(args, "words", None) or ["status"]))


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_tool_call", on_pre_tool_call)
    ctx.register_hook("transform_tool_result", on_transform_tool_result)
    ctx.register_hook("transform_llm_output", on_transform_llm_output)
    ctx.register_hook("pre_verify", on_pre_verify)
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
    ctx.register_hook("on_session_start", on_session_start)
    ctx.register_hook("transform_terminal_output", on_transform_terminal_output)
    ctx.register_tool(name="dev_status", toolset="dev-kit", schema=DEV_STATUS, handler=_dev_status,
                      description="Task, verification, plan and gate preview of the current repository (read-only).",
                      emoji="🧰")
    for tool_name, schema, fn, what, emoji in (
            ("repo_map", REPO_MAP, _repo_map, "Structure of the repository: modules, dependencies, cycles, history (read-only).", "🗺️"),
            ("code_impact", CODE_IMPACT, _code_impact, "Places to look at before changing a symbol or file (read-only).", "🎯"),
            ("symbol_refs", SYMBOL_REFS, _symbol_refs, "Every reference to a name, in code, tests, file names and assets; or what uses a folder (read-only).", "🔎"),
            ("shared_state", SHARED_STATE, _shared_state, "Who reads and who writes one variable, function by function (read-only).", "🧭"),
            ("plan_check", PLAN_CHECK, _plan_check, "Check a plan in the dev-plan form against the repository (read-only).", "📋"),
            ("ue_log_tail", UE_LOG_TAIL, _ue_log_tail, "Compact extractor for Unreal Saved/Logs and Saved/Crashes (read-only).", "🪵"),
            ("unity_log_tail", UNITY_LOG_TAIL, _unity_log_tail, "Compact extractor for Unity Editor.log, Player.log, crashes, and NUnit XML test results (read-only).", "🪵"),
            ("unity_api_lookup", UNITY_API_LOOKUP, _unity_api_lookup, "Local Unity Engine XML docs and Library/PackageCache C# API signature lookup (read-only).", "📖")):
        try:
            ctx.register_tool(name=tool_name, toolset="dev-kit", schema=schema, handler=fn, description=what, emoji=emoji)
        except Exception as exc:
            _note_error("register " + tool_name, exc)
    try:
        ctx.register_command("dev", _dev_command, description="dev-kit: task, gate, verification, handoff, crash (/dev help)",
                             args_hint="[status|task <ID>|done|handoff|crash|refs|state|review|gate|config|help]")
    except Exception as exc:                           # older Hermes without chat commands: hooks and tool still work
        _note_error("register /dev", exc)
    try:
        ctx.register_cli_command(name="dev-kit", help="dev-kit: gate, task, status, config, handoff, crash (python -m devkit ...)",
                                 setup_fn=_cli_setup, handler_fn=_cli_run,
                                 description="hermes dev-kit status | gate | task ... | handoff | crash | config ...")
    except Exception as exc:
        _note_error("register cli", exc)
