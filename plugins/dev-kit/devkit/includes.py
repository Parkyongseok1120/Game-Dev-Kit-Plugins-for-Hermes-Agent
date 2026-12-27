"""Right after a C++ file is written in an Unreal project: quoted includes that exist neither in the project nor in the
installed engine (`#include "Templates/TObjectPtr.h"`). Without this the mistake shows up only in the next build.

The engine's header list comes from its folders on disk and is kept under the kit's state folder. The check stays quiet
when it cannot know: no Unreal project, no engine found, the header list not ready in time, a generated header, an
include the file had already in the last commit. It only warns.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import uecrash
from .gitio import INDEX, file_at, kit_home
from .msg import t
from .profiles import unreal
from .util import decode, native_path

CPP = (".h", ".hpp", ".hh", ".hxx", ".inl", ".cpp", ".cc", ".cxx", ".c")
HEADERS = (".h", ".hpp", ".hh", ".hxx", ".inl", ".ipp", ".inc", ".tcc")
SKIP_DIRS = {"intermediate", "binaries", "content", "saved", "deriveddatacache", "documentation", ".git", "node_modules"}
SECONDS = 4.0                          # the most this check takes when the engine's header list has to be made first
FRESH = 24 * 3600                      # an older list is made again before it is used to call an include missing
MAX_BYTES = 2 * 1024 * 1024

_INCLUDE = re.compile(r"^[ \t]*#[ \t]*include[ \t]+\"([^\"\n]+)\"", re.M)
_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_lists: dict = {}                      # engine folder -> (time it was made, {lower case file name: [path]})
_lock = threading.Lock()


_IF_DIR = re.compile(r"^[ \t]*#[ \t]*(if|ifdef|ifndef|elif|else|endif)\b(.*)$")
_NON_HOST_PLATFORM = (
    re.compile(r"\b(?:PLATFORM_(?:LINUX|MAC|IOS|ANDROID|UNIX|APPLE|TVOS|PS4|PS5|XBOXONE|XSX|SWITCH)|__APPLE__|__linux__|__ANDROID__)\b|!\s*PLATFORM_WINDOWS\b")
    if os.name == "nt"
    else re.compile(r"\b(?:PLATFORM_WINDOWS|PLATFORM_WIN64|PLATFORM_IOS|PLATFORM_ANDROID|PLATFORM_PS4|PLATFORM_PS5|PLATFORM_XBOXONE|PLATFORM_XSX|PLATFORM_SWITCH|_WIN32)\b")
)


def included(text: str) -> list:
    """[(line number, path)] of the quoted includes, skipping comments and non-host `#if PLATFORM_*` blocks."""
    clean = _COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)) if m.group(0).startswith("/*") else "", text)
    out = []
    # Track simple conditional platform stack: each entry is True when currently inside a non-host platform branch
    skip_stack: list[bool] = []
    for no, ln in enumerate(clean.splitlines(), 1):
        dm = _IF_DIR.match(ln)
        if dm:
            kw, expr = dm.group(1), dm.group(2)
            if kw in ("if", "ifdef", "ifndef"):
                is_other = kw != "ifndef" and bool(_NON_HOST_PLATFORM.search(expr)) and "||" not in expr
                skip_stack.append(is_other)
            elif kw == "elif" and skip_stack:
                skip_stack[-1] = bool(_NON_HOST_PLATFORM.search(expr)) and "||" not in expr
            elif kw == "else" and skip_stack:
                skip_stack[-1] = False
            elif kw == "endif" and skip_stack:
                skip_stack.pop()
            continue
        if any(skip_stack):
            continue
        m = _INCLUDE.match(ln)
        if m:
            out.append((no, m.group(1).strip().replace("\\", "/")))
    return out


def _walk(root: str, deadline: float) -> list | None:
    out, stack = [], [root]
    while stack:
        if time.time() > deadline:
            return None
        folder = stack.pop()
        try:
            with os.scandir(folder) as rows:
                for e in rows:
                    if e.is_dir(follow_symlinks=False):
                        if e.name.lower() not in SKIP_DIRS:
                            stack.append(e.path)
                    elif e.name.lower().endswith(HEADERS):
                        out.append(e.path.replace("\\", "/"))
        except OSError:
            continue
    return out


def _by_name(paths: list) -> dict:
    out: dict = {}
    for p in paths:
        out.setdefault(p.rsplit("/", 1)[-1].lower(), []).append(p)
    return out


def _cache_file(engine: str) -> Path:
    key = hashlib.sha1((os.path.normcase(os.path.abspath(engine)) + "|" + unreal._engine_version(Path(engine))).encode("utf-8")).hexdigest()[:12]
    return kit_home() / "global" / ("ue-headers-%s.z" % key)


def engine_headers(engine: str, seconds: float, fresh: bool = False, workers: int = 8) -> dict | None:
    """{file name: [path]} of every header of the engine and its plugins, or None when the time was not enough.
    fresh: do not use a list older than FRESH."""
    with _lock:
        made, names = _lists.get(engine, (0.0, None))
    cache = _cache_file(engine)
    if names is None:
        try:
            made = cache.stat().st_mtime
            names = _by_name(zlib.decompress(cache.read_bytes()).decode("utf-8").split("\n"))
        except (OSError, zlib.error, UnicodeDecodeError):
            made, names = 0.0, None
    if names is None or fresh and time.time() - made > FRESH:
        deadline = time.time() + seconds
        tops = []
        for base in ("Engine/Source", "Engine/Plugins"):
            for one in _subdirs(os.path.join(engine, base)):
                tops += _subdirs(one) or [one]
                # headers that lie directly in this folder
                tops.append((one,))
        if workers > 1:
            with ThreadPoolExecutor(workers) as pool:
                parts = list(pool.map(lambda x: _flat(x[0]) if isinstance(x, tuple) else _walk(x, deadline), tops))
        else:
            parts = [_flat(x[0]) if isinstance(x, tuple) else _walk(x, deadline) for x in tops]
        if any(p is None for p in parts):
            return None
        paths = sorted({p for part in parts for p in part})
        if not paths:
            return None
        made, names = time.time(), _by_name(paths)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_name(cache.name + ".%d.tmp" % os.getpid())
            tmp.write_bytes(zlib.compress("\n".join(paths).encode("utf-8"), 1))
            os.replace(tmp, cache)
        except OSError:
            pass
    with _lock:
        _lists[engine] = (made, names)
        while len(_lists) > 4:
            _lists.pop(next(iter(_lists)))
    return names


def _subdirs(folder: str) -> list:
    try:
        with os.scandir(folder) as rows:
            return [e.path for e in rows if e.is_dir(follow_symlinks=False) and e.name.lower() not in SKIP_DIRS]
    except OSError:
        return []


def _flat(folder: str) -> list:
    try:
        with os.scandir(folder) as rows:
            return [e.path.replace("\\", "/") for e in rows if e.is_file() and e.name.lower().endswith(HEADERS)]
    except OSError:
        return []


def _has(names: dict, spec: str) -> bool:
    """Some header path ends with this include."""
    tail = "/" + re.sub(r"^(?:\.\.?/)+", "", spec).lower()
    return any(("/" + p).lower().endswith(tail) for p in names.get(tail.rsplit("/", 1)[-1], ()))


def _spell(path: str) -> str:
    """The include line for a header: what follows Public, Classes or Private, else the module folder."""
    m = re.search(r"/(?:Public|Classes|Private)/(.+)$", path)
    if m:
        return m.group(1)
    m = re.search(r"/Source/(?:Runtime|Editor|Developer|ThirdParty|Programs)/[^/]+/(.+)$|/Source/[^/]+/(.+)$", path)
    return next(g for g in m.groups() if g) if m else path.rsplit("/", 1)[-1]


def _similar(spec: str, *lists: dict) -> list:
    """Headers with the same file name elsewhere, or whose name differs only by a type prefix (TObjectPtr.h, ObjectPtr.h)."""
    name = spec.rsplit("/", 1)[-1].lower()
    raw = spec.rsplit("/", 1)[-1]
    tries = [name]
    if re.match(r"[UAFTIES][A-Z]", raw):
        tries.append(name[1:])
    tries += [p + name for p in ("u", "a", "f", "t", "i")]
    out: list = []
    for one in tries:
        for names in lists:
            rows = names.get(one, ())
            ranked = sorted(rows, key=lambda p: ("/Private/" in p, "/ThirdParty/" in p, "/Plugins/" in p, len(p)))
            out += [x for x in dict.fromkeys(map(_spell, ranked)) if x not in out]
        if out:
            return out[:3]
    folder = "/" + spec.rsplit("/", 2)[-2].lower() + "/" if "/" in spec else ""      # a misspelled name in the right folder
    if folder:
        there = {p.rsplit("/", 1)[-1]: p for names in lists for rows in names.values() for p in rows if folder in p.lower()}
        out = [_spell(there[n]) for n in difflib.get_close_matches(raw, list(there), 3, 0.8)]
    return out[:3]


def _project_roots(root: Path) -> list:
    """The project's Source and Plugins folders, and the plugin folders its .uproject names elsewhere."""
    roots = [root / "Source", root / "Plugins"]
    for proj in root.glob("*.uproject"):
        m = re.search(r"\"AdditionalPluginDirectories\"\s*:\s*\[([^\]]*)\]", decode(proj.read_bytes()))
        roots += [root / x for x in re.findall(r"\"([^\"]+)\"", m.group(1))] if m else []
    return [str(r) for r in roots if r.is_dir()]


def check_file(path: str, cfg: dict | None = None, seconds: float = SECONDS) -> str | None:
    """One warning for the includes of this file that nothing provides, or None."""
    cfg = cfg or {}
    if cfg.get("quicklint") is False or str(cfg.get("quicklint") or "on").strip().lower() == "off":
        return None
    p = Path(native_path(str(path)))
    if p.suffix.lower() not in CPP:
        return None
    started = time.time()
    try:
        if p.stat().st_size > MAX_BYTES:
            return None
        rows = included(decode(p.read_bytes()))
    except OSError:
        return None
    root = uecrash.find_ue_project_root(p) if rows else None
    if root is None:
        return None
    left: dict = {}                                    # include -> its first line
    for no, spec in rows:
        name = spec.rsplit("/", 1)[-1].lower()
        if not name.endswith(HEADERS) or name.endswith((".generated.h", ".gen.h")) or os.path.isabs(spec) or "$" in spec:
            continue
        if name.rsplit(".", 1)[0] == p.stem.lower():
            continue                                   # Foo.cpp written before its Foo.h
        if "/" not in spec and spec == spec.lower():
            continue                                   # windows.h, d3d12.h, zlib.h: of the system or of a library
        if (p.parent / spec).is_file():
            continue
        left.setdefault(spec, no)
    if not left:
        return None
    own: list = []
    for r in _project_roots(root):
        own += _walk(r, started + seconds) or []
    project = _by_name(own)
    left = {s: no for s, no in left.items() if not _has(project, s)}
    if not left:
        return None
    engines, wanted = _engines(root, cfg)
    lists = [project]
    for engine in engines:
        for fresh in (False, True):                    # a list that is a day old is made anew before anything is called missing
            names = engine_headers(engine, max(0.5, started + seconds - time.time()), fresh)
            if names is None:
                return None
            left = {s: no for s, no in left.items() if not _has(names, s)}
            if not left:
                return None
        lists.append(names)
    if not engines:
        return None
    before = _before(root, p)
    left = {s: no for s, no in left.items() if s not in before}
    if not left:
        return None
    parts = []
    for spec, no in list(left.items())[:5]:
        near = _similar(spec, *lists)
        parts.append(t("includes.row", no, spec) + (t("includes.near", ", ".join(near)) if near else ""))
    versions = [unreal._engine_version(Path(e)) or "?" for e in engines]
    return t("includes.head", p.name, versions[0], len(left)) + " " + "; ".join(parts) + ". " + (
        t("includes.other", versions[0], wanted, ", ".join(versions[1:]) or "-") + " " if wanted else "") + t("includes.fix")


def _engines(root: Path, cfg: dict | None) -> tuple:
    """(engine folders to look in, the version the project asks for when that one is not installed). Without the
    project's own version the closest installed one is the measure, and the others are asked too before a header is
    called missing: what none of them has is worth a word."""
    proj = next((x.name for x in sorted(root.glob("*.uproject"))), "")
    engine = unreal.find_engine(root, proj, cfg)
    if engine:
        return ([engine], "") if os.path.isdir(engine) else ([], "")
    wanted = unreal._read_uproject_association(root, proj)

    def number(v):
        got = [int(n) for n in re.findall(r"\d+", v or "")[:2]]
        return got[0] * 100 + (got[1] if len(got) > 1 else 0) if got else 0
    found = [(unreal._engine_version(e), str(e)) for e in unreal.installed_engines()]
    want = number(wanted)                              # the closest version first; of two as close, the newer one
    found.sort(key=lambda x: (abs(number(x[0]) - want), -number(x[0])) if want else (0, -number(x[0])))
    return [e for _, e in found[:3]], wanted


def _before(root: Path, p: Path) -> set:
    """The includes this file had in the last commit: whatever they are, this edit did not bring them."""
    try:
        from .gitio import find_repo
        repo = find_repo(str(root))
        rel = os.path.relpath(p.resolve(), Path(repo).resolve()).replace("\\", "/")
        return {s for _, s in included("\n".join(file_at(repo, "HEAD", rel) or file_at(repo, INDEX, rel) or []))}
    except Exception:                                  # no git, no commit yet
        return set()


def warm(folder: str, cfg: dict | None = None) -> None:
    """Make the engine's header list in the background when there is none, so that the first check has it."""
    root = uecrash.find_ue_project_root(folder)
    if root is None:
        return

    def work():
        try:
            for engine in _engines(root, cfg)[0]:
                if not _cache_file(engine).is_file():
                    engine_headers(engine, 120, workers=1)
        except Exception:                              # only a head start
            pass
    threading.Thread(target=work, name="dev-kit engine headers", daemon=True).start()
