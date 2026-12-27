"""Settings. Later layers win: built-in defaults, ~/.dev-kit/config.json (this PC), <repo>/.dev-kit.json (shared by a
team when they commit it; the kit never writes it), <state folder>/config.json (this repository on this PC)."""
from __future__ import annotations

import json
import locale
import os
from pathlib import Path

from . import msg
from .gitio import kit_home, state_dir
from .util import Fail, decode, short

DEFAULTS = {
    "gate": "warn",               # off | warn | block. warn: every finding is only reported
    "branch_check": "warn",       # warn | block: the branch does not start from the base branch
    "verify_check": "warn",       # off | warn | block: no passing verification after the last change
    "base": None,                 # the base branch; None: origin's default branch, main, master, ...
    "build": None,                # build command, e.g. "cmake --build build"; None: detected
    "test": None,                 # test command; None: detected
    "wip_prefixes": ["[미완료]", "WIP", "wip:", "[WIP]"],
    "plan_step_files_max": 5,
    "profile": "auto",            # auto | none | unreal | unity | godot
    "large_binary_kb": 1024,
    "lang": "auto",               # auto | ko | en (auto: the installer's language, else the OS locale)
    "history_commits": 500,
    "hook_budget_s": 5.0,
    "judge_words": ["판정", "채점", "검수", "리뷰", "review", "grade", "verdict", "bug-verdict"],
    "unreal_engine": None,        # this PC's engine folder (auto-detected from .uproject if unset)
    "unity_editor": None,         # this PC's Unity Editor executable or folder (auto-detected via Unity Hub if unset)
    "map_depth": 1,               # folders below a source root that make one module
    "map_commits": 500,           # recent commits read for change counts and files that change together
    "cochange_check": "warn",     # off | warn: a file that usually changes with a changed file is not in the commit
    "prefail_check": "off",       # off | on: after a passing `verify test`, also run the new tests on the code before
    "prefail_timeout": 1800,      #   the fix (a temporary worktree outside the repository; costly where builds are slow)
    "unreal_tests": None,         # the automation test filter; None: the project name
    "edit_guard": "block",        # off | warn | approve | block: write_file truncation/placeholder & game-asset guard
    "delete_guard": "approve",    # off | warn | approve | block: a script on the command line deletes a whole folder (python -c rmtree)
    "output_trim": "on",          # off | on: trim long build logs + compiler error and failed test summary + loop/API hints
    "output_trim_profile": "balanced",  # compact (4k/8k) | balanced (8k/12k) | wide (16k/32k)
    "output_trim_chars": 8000,    # output up to this many characters is never trimmed
    "output_trim_text_chars": 12000,  # code/search terminal outputs stay whole up to ~this size, then head/tail trimmed
    "output_trim_lines": 120,     # the most lines that stay of a trimmed log
    "tool_output_max_chars": 12000,   # max characters returned by dev-kit tools before head/tail trimming + saved log
    "small_repo_hints": "auto",   # auto | on | off: skip heavy exploration hints on small repos (<35 source, <20 binary assets)
    "quicklint": "on",            # off | on: fast syntax check for game-dev files (.uproject/.uplugin/C++/C#/GD/.ps1) and missing includes
    "answer_check": "on",         # off | on: file:line in the final answer compared with the files; skipped review check named
}
TRIM_PROFILES = {
    "compact": (4000, 8000, 80, 8000),
    "balanced": (8000, 12000, 120, 12000),
    "wide": (16000, 32000, 200, 24000),
}
TYPES = {k: type(v) for k, v in DEFAULTS.items() if v is not None}
CHOICES = {
    "gate": ("off", "warn", "block"),
    "branch_check": ("warn", "block"),
    "verify_check": ("off", "warn", "block"),
    "cochange_check": ("off", "warn"),
    "prefail_check": ("off", "on"),
    "profile": ("auto", "none", "unreal", "unity", "godot"),
    "lang": ("auto", "ko", "en"),
    "edit_guard": ("off", "warn", "approve", "block"),
    "delete_guard": ("off", "warn", "approve", "block"),
    "output_trim": ("off", "on"),
    "output_trim_profile": ("compact", "balanced", "wide"),
    "small_repo_hints": ("auto", "on", "off"),
    "quicklint": ("off", "on"),
    "answer_check": ("off", "on"),
}


def detect_os_lang() -> str:
    """Return 'ko' if the OS/shell locale is Korean, otherwise 'en'."""
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = (os.environ.get(env_key) or "").strip().lower()
        if val:
            if val.startswith("ko") or "korean" in val:
                return "ko"
            if val not in ("c", "posix", "c.utf-8", "c.utf8"):
                return "en"
    if os.name == "nt":
        try:
            import ctypes
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            # Primary language ID 0x12 is LANG_KOREAN (0x0412 = ko-KR)
            return "ko" if (lang_id & 0x3FF) == 0x12 else "en"
        except Exception:
            pass
    try:
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("ko") or "korean" in loc:
            return "ko"
    except Exception:
        pass
    return "en"


def resolve_lang(configured: str | None) -> str:
    env = (os.environ.get("DEVKIT_LANG") or "").strip().lower()
    if env in ("ko", "en"):
        return env
    if configured in ("ko", "en"):
        return configured
    return installed_lang() or detect_os_lang()


def installed_lang() -> str | None:
    """The language the installer was run in: it left the word next to the plugin."""
    try:
        word = (Path(__file__).resolve().parent.parent / "installed_lang").read_text(encoding="utf-8-sig").strip().lower()
    except (OSError, ValueError):
        return None
    return word if word in ("ko", "en") else None


def _read(path: Path, issues: list | None = None) -> dict:
    """The settings in one file. A file that cannot be read is named in `issues`, not silently skipped."""
    try:
        raw = path.read_bytes()
    except OSError:
        return {}
    try:
        data = json.loads(decode(raw))          # with a BOM or in UTF-16, as Notepad and PowerShell 5.1 write it
    except (ValueError, RecursionError) as exc:
        data = str(exc)
    if isinstance(data, dict):
        return data
    if issues is not None:
        issues.append(msg.t("cfg.broken", path, data if isinstance(data, str) else type(data).__name__))
    return {}


def clean(key: str, value):
    """A value from a settings file or from Hermes -> the form the kit uses. ValueError says what was expected.
    YAML reads a bare `off` as False and `on` as True, so both are taken for the choices that have them."""
    default = DEFAULTS[key]
    if key in CHOICES:
        if isinstance(value, bool):
            value = "on" if value else "off"
        text = str(value).strip().lower()
        if text not in CHOICES[key]:
            raise ValueError("|".join(CHOICES[key]))
        return text
    if isinstance(default, (int, float)):
        want = "a number above 0"
        if isinstance(value, bool):
            raise ValueError(want)
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(want)
        if not 0 < number < 1e12:                                  # also false for nan
            raise ValueError(want)
        return number if isinstance(default, float) else max(1, int(number))
    if isinstance(default, list):
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ValueError("a list of texts")
        return [x.strip() for x in value if x.strip()]
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if not isinstance(value, str):
        raise ValueError("a text")
    return value


_host = None                      # the plugin sets this: key -> the value in Hermes' own plugin settings, or None


def set_host(fn) -> None:
    global _host
    _host = fn


HOST_KEYS = ("gate", "edit_guard", "delete_guard", "output_trim", "output_trim_profile", "output_trim_chars",
             "output_trim_text_chars", "output_trim_lines", "tool_output_max_chars", "small_repo_hints",
             "quicklint", "answer_check", "lang", "unreal_engine", "unity_editor")


def load(repo=None, issues: list | None = None) -> dict:
    """The settings in effect. issues: gets one line for every file or value that could not be used."""
    cfg = dict(DEFAULTS)
    layers = [kit_home() / "config.json"]
    if repo is not None:
        layers += [Path(repo) / ".dev-kit.json", state_dir(repo, make=False) / "config.json"]
    found = [(str(path), _read(path, issues)) for path in layers]
    if _host is not None:                              # Hermes' settings screen wins over the files
        host = {}
        for k in HOST_KEYS:
            try:
                v = _host(k)
            except Exception:
                continue
            if v is not None and v != "":
                host[k] = v
        found.append(("Hermes", host))
    explicit: set[str] = set()
    for where, data in found:
        for k, v in data.items():
            if k not in DEFAULTS or v is None and DEFAULTS[k] is not None:
                continue
            try:
                cfg[k] = clean(k, v)
                explicit.add(k)
            except ValueError as exc:                  # one bad value must not switch a whole check off
                if issues is not None:
                    issues.append(msg.t("cfg.ignored", k, short(json.dumps(v, ensure_ascii=False, default=str), 60), exc, where))
    prof = cfg.get("output_trim_profile")
    if prof in TRIM_PROFILES and prof != "balanced":
        c_lim, t_lim, l_lim, tool_lim = TRIM_PROFILES[prof]
        for k, val in (("output_trim_chars", c_lim), ("output_trim_text_chars", t_lim),
                       ("output_trim_lines", l_lim), ("tool_output_max_chars", tool_lim)):
            if k not in explicit:
                cfg[k] = val
    resolved = resolve_lang(cfg.get("lang"))
    cfg["lang"] = resolved
    msg.set_lang(resolved)
    return cfg


def problems(repo=None) -> list:
    out: list = []
    load(repo, out)
    return out


def parse_value(key: str, text: str):
    if key not in DEFAULTS:
        raise ValueError(key)
    kind = TYPES.get(key)
    if text.lower() in ("null", "none", ""):
        return None
    if kind is bool:
        return text.lower() in ("1", "true", "yes", "on", "예")
    try:
        return clean(key, text)
    except ValueError as exc:
        raise ValueError("%s: %s" % (key, exc))


def save(repo, key: str, value) -> Path:
    """Writes one key into the repository's own settings in the state folder (never into the repository)."""
    path = (state_dir(repo, make=True) if repo is not None else kit_home()) / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    broken: list = []
    data = _read(path, broken)
    if broken:                                    # writing now would throw away what is in the file
        raise Fail(broken[0])
    if value is None:
        data.pop(key, None)
    else:
        data[key] = value
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


set_value = save
