"""Which files a bare name stands for, and which lines name a file: `CombatLog` may be a header and no name in the code.

Where a language calls a file by its name (#include "x.h", import "./x", require "x", preload("res://x.gd")) the name stands in
a string, and a search for words in the code does not see it. The structure map has these lines resolved to files; what it cannot
resolve (an alias, a language it has no resolver for, a line that is not committed yet) is read from the line itself. C#, Java,
Kotlin, Scala, Go and Swift import a namespace or a package, not a file: there the names a file defines tell who uses it.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from pathlib import Path

from . import deps, impact, repomap
from .lang import Lang, code_mask

BY_NAME = (".cs", ".java", ".kt", ".kts", ".scala", ".go", ".swift")
WORD_IS_FILE = (".py", ".pyi", ".rs")                             # `helpers.run()`: the name of the file is a name in the code
SHELL = (".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd")
FOLDER_FILE = {"__init__": deps.PY_EXT, "index": deps.JS_EXT, "mod": {".rs"}, "init": {".lua"}}       # imported by the folder's name
IMPORTS = re.compile(r"\b(?:include|include_once|include_next|import|export|from|require|require_once|require_relative|load|load_file|"
                     r"loadfile|dofile|preload|source|part|library|extends|import_module|__import__|autoload|mod)\b|^\s*\.\s")
QUOTED = re.compile(r"""["'`<]([^"'`<>\n]+)["'`>]""")
HERE = re.compile(r"""["'][./]+["']|\bfrom\s+\.+\s+import\b""")    # import x from "."


def ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def stem(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def spoken(path: str) -> str:
    """The word an import says for this file: its name, or that of its folder for index.ts, __init__.py, mod.rs and init.lua."""
    home = os.path.basename(os.path.dirname(path))
    return home if home and ext(path) in FOLDER_FILE.get(stem(path), ()) else stem(path)


def names(path: str) -> list:
    return list(dict.fromkeys((stem(path), spoken(path))))


def words(path: str) -> set:
    return {x.lower() for x in names(path)}


def pair(a: str, b: str) -> bool:
    """A header and the source file that goes with it."""
    return stem(a) == stem(b) and ext(a) in deps.C_EXT and ext(b) in deps.C_EXT and (ext(a) in impact.HEADERS) != (ext(b) in impact.HEADERS)


def called(files, name: str) -> list:
    """The code files that a name stands for: "CombatLog", "CombatLog.h", "Core/CombatLog.h", "ui/helpers"."""
    name = re.sub(r"^(?:\./)+", "", name.strip().replace("\\", "/")).strip("/")
    if not name or not re.fullmatch(r"[\w./ +-]+", name):
        return []
    code = [f for f in files if repomap.language(f) and not repomap._skipped(f)]
    for same in (str, str.lower):
        want = same(name)
        for cut in (lambda f: f, lambda f: os.path.splitext(f)[0]):
            got = [f for f in code if same(cut(f)) == want or same(cut(f)).endswith("/" + want)]
            if got:
                return sorted(got)
    return []


def is_file_name(name: str) -> bool:
    """`Lamp.h`, `ui/helpers.ts`: written with the extension of a language."""
    return "::" not in name and ext(name) in repomap.LANG_NAMES and bool(stem(name))


class Reader:
    """The lines of files and the same lines without comments and strings, read once."""

    def __init__(self, repo: Path, masks: dict | None = None):
        self.repo, self.masks = repo, {} if masks is None else masks

    def __call__(self, path: str) -> tuple:
        if path not in self.masks:
            lines = impact._read(self.repo, path)
            mask = code_mask(lines, Lang(path))
            self.masks[path] = (lines, [x.split("--")[0].ljust(len(x)) for x in mask] if ext(path) == ".lua" else mask)
        return self.masks[path]


def _tail(spec: str, path: str) -> int:
    """How many parts from the end the path in an import and a file have in common."""
    a = [x for x in re.split(r"[/\\]", spec) if x not in ("", ".", "..") and not x.endswith(":") and not re.match(r"[@~#$]$|\$\w+$|package:", x)]
    if len(a) == 1 and "." in a[0]:
        a = a[0].split(".")                                          # Lua, Python: "game.helpers"
    b = os.path.splitext(path)[0].split("/")
    if spoken(path) != stem(path) and a and a[-1].lower() == spoken(path).lower():
        b = b[:-1]
    n = 0
    while n < min(len(a), len(b)) and a[-1 - n].lower() == b[-1 - n].lower():
        n += 1
    return n if n >= min(2, len(a)) else 0


def _meant(user: str, spec: str, homes: dict) -> set:
    """The files that the text of an import may mean, when the map could not say it."""
    known = ext(spec) in repomap.LANG_NAMES
    if ext(user) in SHELL and not known or ext(user) in deps.JS_EXT and not re.search(r"[/\\]", spec):
        return set()                                                 # a word in a shell string; a package
    cut = os.path.splitext(spec)[0] if known else spec
    last = re.split(r"[/\\]", cut)[-1].lower()
    near = homes.get(last) or homes.get(re.split(r"[.:]", last)[-1]) or ()
    if ext(user) not in SHELL:
        kin = next((group for group in (deps.C_EXT, deps.JS_EXT, deps.PY_EXT) if ext(user) in group), {ext(user)})
        near = [f for f in near if ext(f) in kin]
    rank = {f: _tail(cut, f) for f in near}
    best = max(rank.values(), default=0)
    return {f for f, n in rank.items() if n == best} if best else set()


def lines_naming(repo: Path, data: dict, files: list, inside, hits: dict, *, apart: bool = False, reader: Reader | None = None) -> dict:
    """{user: {line: [files of `inside`]}}: where another file includes or imports one of `inside`.

    hits: the result of impact._grep for the words() of `inside`. apart: `inside` are files of one name, not one folder, so
    one of them may use another; only a header and its own source file belong together."""
    inside = {f for f in inside if repomap.language(f) and ext(f) not in BY_NAME}
    reader = reader or Reader(repo)
    out: dict = defaultdict(dict)
    if not inside:
        return out

    def counts(user: str, dep: str) -> bool:
        return dep in inside and user != dep and (user not in inside or apart and not pair(user, dep))

    def says(user: str, no: int, names: set) -> bool:
        lines, mask = reader(user)
        return (0 < no <= len(lines) and bool(IMPORTS.search(mask[no - 1])) and
                (any(n in lines[no - 1].lower() for n in names) or bool(HERE.search(lines[no - 1]))))
    for user, outs in data["edges"].items():
        mine = [(dep, no) for dep, no in outs if counts(user, dep)] if ext(user) not in BY_NAME else ()
        for dep, no in mine:                                         # the map is of the last commit: is the line still there, and where?
            names = words(dep)
            at = no if says(user, no, names) else next((i for i in range(1, len(reader(user)[0]) + 1) if says(user, i, names)), 0)
            if at:
                out[user].setdefault(at, []).append(dep)
    homes: dict = defaultdict(list)
    wanted = {w for f in inside for w in words(f)}
    for f in files:
        if words(f) & wanted and repomap.language(f) and not repomap._skipped(f):
            for w in words(f):
                homes[w].append(f)
    for user, rows in hits.items():
        if ext(user) in BY_NAME or not repomap.language(user) or repomap._skipped(user):
            continue
        resolved = {w for dep, _ in data["edges"].get(user, ()) for w in words(dep)}
        for no, text in rows:
            if no in out.get(user, ()) or not any(w in text.lower() for w in wanted) or not QUOTED.search(text):
                continue
            mask = reader(user)[1]
            code = mask[no - 1] if 0 < no <= len(mask) else ""
            if not (code.strip() if ext(user) in SHELL else IMPORTS.search(code)):
                continue
            for spec in QUOTED.findall(text):
                got = sorted(f for f in _meant(user, spec.strip(), homes) if counts(user, f) and not words(f) & resolved)
                if got:
                    out[user].setdefault(no, []).extend(got)
    return {user: rows for user, rows in out.items() if rows}


def elsewhere(data: dict, user: str, word: str, inside) -> bool:
    """This file imports a file of that name, but another one than those of `inside`."""
    same = [dep for dep, _ in data["edges"].get(user, ()) if word.lower() in words(dep)]
    return bool(same) and not any(dep in inside for dep in same)
