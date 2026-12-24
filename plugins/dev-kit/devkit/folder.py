"""Projects without git: the same reads (file list, words, revision) from the folder itself.

`find_root` gives the git repository when there is one, else the project folder. Only the tools that look at code as it
is now use it (repo_map, code_impact, symbol_refs, shared_state, review, plan new/check, the answer check). The commit
gate, verdicts and verification need commits and keep using `gitio.find_repo`. Nothing is ever written to the folder."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import time
from pathlib import Path

from .gitio import Timeout, find_repo, left
from .lang import SCRIPT_EXT, SKIP_DIRS, SRC_EXT
from .msg import t
from .util import Fail, decode, native_path

PREFIX = "files-"                    # a "revision" made of the files on disk
MAX_FILES = 60000
MAX_TEXT = 2 * 1024 * 1024
CODE = SRC_EXT | SCRIPT_EXT
SKIP = SKIP_DIRS - {"content", "packages", "external", "vendor", "third_party", "thirdparty"}
BINARY = {".uasset", ".umap", ".ubulk", ".uexp", ".png", ".jpg", ".jpeg", ".tga", ".psd", ".exr", ".hdr", ".gif", ".bmp", ".ico", ".wav",
          ".mp3", ".ogg", ".mp4", ".mov", ".fbx", ".blend", ".obj", ".glb", ".abc", ".zip", ".7z", ".rar", ".gz", ".dll", ".lib",
          ".so", ".dylib", ".exe", ".pdb", ".a", ".o", ".pak", ".ttf", ".otf", ".pdf", ".bin", ".dat", ".db", ".sqlite", ".res"}
ENGINE = re.compile(r"\.uproject$|^project\.godot$", re.I)
GENERIC = re.compile(r"^(?:package\.json|pyproject\.toml|setup\.py|cargo\.toml|go\.mod|pom\.xml|build\.gradle(?:\.kts)?|cmakelists\.txt|"
                     r"makefile|\.dev-kit\.json)$|\.(?:sln|slnx|csproj|vcxproj)$", re.I)
_plain: dict = {}                    # project folder -> why git does not know it
_walks: dict = {}


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def is_plain(repo) -> bool:
    """True for a project folder that git does not know (find_root returned it as such)."""
    return _key(repo) in _plain


def _too_broad(folder: Path) -> bool:
    """The home folder, a drive, or a folder that holds everything a person has: never a project."""
    home = Path.home()
    keys = {_key(p) for p in (home, *home.parents)} | {_key(home / n) for n in (
        "Desktop", "Documents", "Downloads", "OneDrive", "AppData", "AppData/Local", "AppData/Roaming", "AppData/Local/Temp")}
    return folder.parent == folder or _key(folder) in keys


def _marker(folder: Path) -> str:
    try:
        names = [e.name for e in os.scandir(str(folder))]
    except OSError:
        return ""
    low = {n.lower() for n in names}
    if any(ENGINE.search(n) for n in names) or {"assets", "projectsettings"} <= low:
        return "engine"
    return "generic" if any(GENERIC.search(n) for n in names) or ".git" in low else ""


def project_root(start, marked: bool = False) -> Path | None:
    here = Path(os.path.abspath(native_path(start)))
    if here.is_file():
        here = here.parent
    if not here.is_dir():
        return None
    chain = []
    for folder in (here, *here.parents):
        if _too_broad(folder):
            break
        chain.append((folder, _marker(folder)))
    for folder, kind in chain:
        if kind == "engine":
            return folder
    for i, (folder, kind) in enumerate(chain):
        if kind:
            while i + 1 < len(chain) and chain[i + 1][1]:      # a workspace: the parent is a project folder too
                i += 1
            return chain[i][0]
    return chain[0][0] if chain and not marked else None


def find_root(start, marked: bool = False) -> Path:
    """The git repository `start` is in, else its project folder. marked: only a folder that looks like a project (a
    .uproject, package.json, .sln ...), for folders nobody named explicitly."""
    try:
        repo = find_repo(str(start))
        if _too_broad(repo):                      # the home folder itself is under git (dotfiles): not the project
            raise Fail(t("folder.wide", repo))
        _plain.pop(_key(repo), None)              # `git init` was run since the last call
        return repo
    except Timeout:
        raise
    except Fail as exc:
        root = project_root(start, marked)
        # "no references" from a folder without code would be a wrong answer, not an empty one
        if root is None or not any(os.path.splitext(f)[1].lower() in CODE for f in files(root)):
            raise
        _plain[_key(root)] = getattr(exc, "reason", "nogit")
        return root


def rel(repo, target) -> str:
    """A path given by a person or a model -> the path inside the project with / separators ("" is the whole project).
    An absolute path is accepted; one outside the project comes back as it is, so it matches nothing."""
    text = native_path(str(target or "").strip().strip('"').replace("\\", "/")).replace("\\", "/")
    if os.path.isabs(text):
        try:
            inside = os.path.relpath(os.path.realpath(text), os.path.realpath(str(repo))).replace("\\", "/")
        except ValueError:                                     # another drive
            return text
        return text if inside == ".." or inside.startswith("../") else "" if inside == "." else inside
    text = re.sub(r"^(?:\./)+", "", text).strip("/")
    return "" if text == "." else text


def _link(path) -> bool:
    """A symbolic link or a Windows junction. OneDrive's placeholders are reparse points too, but not links."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) == 0xA0000003


def walk(repo) -> list:
    """[(path with /, size, mtime)] of the folder's files; build output, caches and dot folders are left out."""
    key = _key(repo)
    kept = _walks.get(key)
    if kept and time.monotonic() - kept[0] < 2.0:              # one tool call asks several times
        return kept[1]
    out, base, missed = [], str(repo), []

    def rel_of(p):
        return os.path.relpath(p, base).replace("\\", "/")
    for folder, dirs, names in os.walk(base, onerror=lambda e: missed.append(rel_of(e.filename or base))):
        budget = left()
        if budget is not None and budget <= 0:
            raise Timeout(t("git.budget"))
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP and not d.startswith("."))
        links = [d for d in dirs if _link(os.path.join(folder, d))]          # may lead back here, or out of the project
        missed += [rel_of(os.path.join(folder, d)) for d in links]
        dirs[:] = [d for d in dirs if d not in links]
        rel = rel_of(folder)
        for n in sorted(names):
            try:
                st = os.stat(os.path.join(folder, n))
            except OSError:
                missed.append(n if rel == "." else rel + "/" + n)
                continue
            out.append((n if rel == "." else rel + "/" + n, st.st_size, st.st_mtime_ns))
        if len(out) > MAX_FILES:
            raise Fail(t("folder.big", repo, MAX_FILES))
    if len(_walks) > 4:
        _walks.clear()
    _walks[key] = (time.monotonic(), out, missed)
    return out


def missed(repo) -> list:
    """Folders and files of a plain folder that could not be read (no permission) or were not followed (links)."""
    if not is_plain(repo):
        return []
    walk(repo)
    return list(_walks[_key(repo)][2]) if _key(repo) in _walks else []


def files(repo) -> list:
    return [f for f, _, _ in walk(repo)]


def revision(repo) -> str:
    """Changes whenever a file is added, removed or saved, so a cached map is never stale."""
    h = hashlib.sha1()
    for row in walk(repo):
        h.update(("%s\0%d\0%d\n" % row).encode("utf-8", "surrogatepass"))
    return PREFIX + h.hexdigest()


def grep(repo, words, match=None) -> dict:
    """{path: [(line number, text)]} of whole-word hits, like `git grep -n -w -I`."""
    words = [w for w in words if w]
    if not words:
        return {}
    needles = [w.encode("utf-8") for w in words]
    pat = re.compile(r"(?<![A-Za-z0-9_])(?:%s)(?![A-Za-z0-9_])" % "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)))
    out: dict = {}
    for f, size, _ in walk(repo):
        if size > MAX_TEXT or os.path.splitext(f)[1].lower() in BINARY or (match and not match(f)):
            continue
        budget = left()
        if budget is not None and budget <= 0:
            raise Timeout(t("git.budget"))
        try:
            data = (Path(repo) / f).read_bytes()
        except OSError:
            continue
        wide = data[:2] in (b"\xff\xfe", b"\xfe\xff")
        if not wide and (b"\0" in data[:8000] or not any(n in data for n in needles)):
            continue
        rows = [(i, s) for i, s in enumerate(decode(data).splitlines(), 1) if pat.search(s)]
        if rows:
            out[f] = rows
    return out


def status_line(repo) -> str:
    """What to tell the user about the missing git, for the review's facts."""
    out = t("folder." + _plain.get(_key(repo), "nogit"))
    lost = missed(repo)
    return out + ("\n" + t("folder.missed", len(lost), ", ".join(lost[:5])) if lost else "")
