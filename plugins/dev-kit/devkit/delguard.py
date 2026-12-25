"""Deletion inside a script that a terminal command passes to an interpreter.

Hermes reads the command line itself and asks a person before `rm -rf`, `Remove-Item -Recurse`, `rd /s` or `find -delete`.
A script given to an interpreter is a single rule there ("script execution via -e/-c flag"). Once a person has allowed that
rule for good, `python -c "shutil.rmtree(...)"` runs without a question, also right after `rm -rf` was refused. This module
reads such scripts: python -c, here-documents, node -e, perl/ruby/php, rimraf, an encoded PowerShell command, and the code
of the execute_code tool.

  a whole folder   -> delete_guard: off | warn | approve (a person decides, as for `rm -rf`) | block
  a single file    -> a line under the result (`rm file` is not asked about either); asked about once Hermes has refused a
                      delete in the same session
  temporary folders, build output and folders that do not exist yet are left alone.

A script file is read too when it was written in the same conversation and a command runs it.

Where nobody can answer (`hermes chat -q`, cron) Hermes turns "a person decides" into a refusal, which would stop unattended
work. So there a script's delete runs with a line under the result, until Hermes has refused a delete in that session:
doing it another way after that is what this module is for.

It reads text, so it is a safety net and not a wall: a script that was there before, one that another script writes, a name
put together at run time or a compiled program is not seen."""
from __future__ import annotations

import ast
import base64
import hashlib
import os
import re
import tempfile
import textwrap
import warnings

from . import gitio
from .msg import t
from .util import native_path, short

_QUICK = re.compile(r"rmtree|remove|unlink|rimraf|rmSync|rmdir|\brm\b|rm_r|::Delete|File\.delete|-recurse|\s-e(?:c|nc\w*)\s|\brd\s+/", re.I)
_LANGS = ((re.compile(r"(?:python|pypy)[\d.]*w?|py"), "python"), (re.compile(r"node|nodejs|deno|bun"), "node"),
          (re.compile(r"perl[\d.]*"), "perl"), (re.compile(r"ruby[\d.]*"), "ruby"), (re.compile(r"php[\d.]*"), "php"),
          (re.compile(r"powershell|pwsh"), "powershell"))
_RUNNERS = {"uv", "uvx", "poetry", "pipenv", "conda", "hatch", "pdm", "npx", "pnpm", "yarn", "bunx", "xargs", "winpty"}
_FLAG = {"python": r"-[A-Za-z]*c", "node": r"-e|-p|-pe|--eval|--print|eval", "perl": r"-[A-Za-z0-9]*[eE]", "ruby": r"-[A-Za-z0-9]*e",
         "php": r"-r|--run"}
_HEREDOC = re.compile(r"""^([^\n]*)<<-?[ \t]*(['"]?)([A-Za-z_]\w*)\2([^\n]*)\n(.*?)(?:^|\n)[ \t]*\3[ \t]*(?=\n|$)""", re.S | re.M)
_STRING = r"""(?:"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')"""

# language -> [(what is called, True for a whole folder)]; the text after the match holds the arguments
_CALLS = {
    "python": [(r"\brmtree\s*\(", True), (r"\bos\.(?:remove|unlink)\s*\(|\.unlink\s*\(", False)],
    "node": [(r"\b(?:rm|rmdir)(?:Sync)?\s*\((?=[^;]*\brecursive\s*:\s*true)", True), (r"\brimraf(?:Sync|\.sync)?\s*\(", True),
             (r"\b(?:removeSync|emptyDir(?:Sync)?|(?:fse|fs)\.remove)\s*\(", True), (r"\bunlink(?:Sync)?\s*\(|\.rm(?:Sync)?\s*\(", False)],
    "perl": [(r"\b(?:remove_tree|rmtree)\b(?!\s*[;)}])\s*\(?", True), (r"\bunlink\b\s*\(?", False)],
    "ruby": [(r"\b(?:rm_rf|rm_r|rmtree|remove_dir|remove_entry\w*)\b\s*\(?", True), (r"\bFile\.(?:delete|unlink)\b\s*\(?|\bFileUtils\.(?:rm|rm_f|remove)\b\s*\(?", False)],
    "php": [(r"\bunlink\s*\(", False)],
    "powershell": [(r"(?:\bRemove-Item|(?<![\w-])(?:ri|rm|del|erase|rd|rmdir))\b(?=[^;|\n]*\s-r)", True),
                   (r"\[(?:System\.)?IO\.Directory\]::Delete\s*\((?=[^)]*,\s*(?:\$true|1))", True),
                   (r"\bRemove-Item\b|\[(?:System\.)?IO\.File\]::Delete\s*\(", False)],
}
_COMMENT = {"node": r"//[^\n]*|/\*.*?\*/", "php": r"//[^\n]*|/\*.*?\*/|#[^\n]*"}
# a shell command inside a string of a script
_SHELL = re.compile(r"(?:^|[\s;&|(\"'`])(?:rm\s+(?:-\w+\s+)*-(?:\w*[rR]\w*|-recursive)\b|(?:rd|rmdir)\s+(?:/q\s+)?/s\b|del\s+(?:/\w\s+)*/s\b|"
                    r"Remove-Item\b[^;|\n]*\s-r|rimraf\s|find\s[^;|\n]*\s-delete\b)", re.I)

MADE = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", "intermediate", "deriveddatacache", ".godot",
        ".gradle", "cmakefiles", ".cache"}
MADE_IF_IGNORED = {"build", "dist", "out", "obj", "bin", "binaries", "target", "temp", "tmp", "cache", "coverage", ".next"}
TMP = "<tmp>"


_RUN = re.compile(r"(?i)[\w./\\:~$-]+\.(?:py|pyw|js|mjs|cjs|ts|pl|rb|php|ps1)\b")
_SUFFIX = {"py": "python", "pyw": "python", "js": "node", "mjs": "node", "cjs": "node", "ts": "node", "pl": "perl", "rb": "ruby", "php": "php",
           "ps1": "powershell"}
MAX_SCRIPT = 300_000


def is_script(path: str) -> bool:
    return path.rsplit(".", 1)[-1].lower() in _SUFFIX


def may_run(text: str) -> bool:
    return bool(_RUN.search(text))


def may_make(text: str) -> bool:
    return "<<" in text and may_run(text)


def someone_there(ctx=None) -> bool:
    """False in a session where Hermes itself refuses what needs a person: a single query, cron, a webhook or API
    client, a turn that Hermes started by itself. ctx: the plugin context; each question is asked if it knows it."""
    def ask(name):
        try:
            return getattr(ctx, name)()
        except Exception:                             # no such question in this Hermes version, or outside a session
            return None
    return not (ask("session_source") == "oneshot" or ask("current_cron_execution") is not None
                or ask("session_surface") in ("webhook", "msgraph_webhook", "api_server")
                or ask("turn_origin") in ("kanban_wake", "process_notification", "delegation_result")
                or any(os.environ.get(k, "").strip().lower() in ("1", "true", "yes") for k in ("HERMES_SINGLE_QUERY_SESSION", "HERMES_CRON_SESSION")))


def made(command: str, cwd: str) -> list:
    """The script files that here-documents of this command write."""
    out = []
    for m in _HEREDOC.finditer(command) if may_make(command) else ():
        to = re.search(r">\s*[\"']?([^\s\"'|<>]+)", m.group(1) + " " + m.group(4))
        if to and is_script(to.group(1)) and "$" not in to.group(1):
            out.append(os.path.join(cwd, native_path(to.group(1))))
    return out


def written_scripts(command: str, cwd: str, written) -> list:
    """[(language, code, folder, the folder is sure)] of the files among `written` that this command runs."""
    from . import gate
    out: list = []
    steps = gate.Steps(command, cwd)
    for here, lost, seg in steps.rows if steps.ok else ():
        words = [gate._plain(w) for w in seg]
        at = _at(words)
        for w in words[at + 1:] if at >= 0 else words[:1]:
            path = os.path.normcase(os.path.normpath(os.path.join(here, native_path(w)))) if is_script(w) else ""
            if path in written:
                try:
                    if os.path.getsize(path) <= MAX_SCRIPT:
                        with open(path, encoding="utf-8", errors="replace") as f:
                            out.append((_SUFFIX[path.rsplit(".", 1)[-1].lower()], f.read(), here, not lost))
                except OSError:
                    pass
                break
    return out


def may_delete(text: str) -> bool:
    """The fast test for every command."""
    return bool(_QUICK.search(text))


def mode_of(cfg: dict | None) -> str:
    m = (cfg or {}).get("delete_guard")
    m = "off" if m is False else str(m or "approve").strip().lower()
    return m if m in ("off", "warn", "approve", "block") else "approve"


# ------------------------------------------------------------------ which scripts a command runs
def _lang(word: str) -> str:
    name = re.split(r"[\\/]", word)[-1].lower()
    name = name[:-4] if name.endswith(".exe") else name
    return next((lang for rx, lang in _LANGS if rx.fullmatch(name)), "")


def _at(seg: list) -> int:
    """Where the interpreter stands in a simple command (`uv run python ...`), -1 without one."""
    if not seg:
        return -1
    if _lang(seg[0]):
        return 0
    if re.split(r"[\\/]", seg[0])[-1].lower() in _RUNNERS:
        return next((i for i, w in enumerate(seg) if _lang(w)), -1)
    return -1


def _decode(word: str) -> str:
    try:
        return base64.b64decode(word + "=" * (-len(word) % 4), validate=True).decode("utf-16-le")
    except ValueError:
        return ""


def _inline(seg: list) -> list:
    i = _at(seg)
    if i < 0:
        return []
    lang, args = _lang(seg[i]), seg[i + 1:]
    if lang == "powershell":
        return [(lang, _decode(b)) for a, b in zip(args, args[1:]) if re.fullmatch(r"[-/]e(?:c|nc\w*)?", a, re.I)]
    out = []
    for a, b in zip(args, args[1:]):
        if re.fullmatch(_FLAG[lang], a):
            out.append(b)
            if lang not in ("perl", "ruby"):
                break
        elif not a.startswith("-") and lang != "python" and not out:
            break                                    # a script file: what follows are its own arguments
        elif not a.startswith("-") and lang == "python" and re.search(r"\.pyw?$", a):
            break
    out += [a.split("=", 1)[1] for a in args if a.startswith(("--eval=", "--print="))]
    return [(lang, "\n".join(out))] if out else []


def scripts(command: str, cwd: str) -> list:
    """[(language, code, folder it runs in, the folder is sure)]"""
    from . import gate
    out: list = []
    steps = gate.Steps(command, cwd)
    if not steps.ok:                                 # a quote is not closed here: judge the text as it stands
        lang = next((_lang(w) for w in re.findall(r"[\w.]+", command) if _lang(w)), "")
        return [(lang, command, cwd, False)] if lang else []
    rows = [(here, not lost, [gate._plain(w) for w in seg]) for here, lost, seg in steps.rows]
    last: list = []
    for here, sure, seg in rows:
        out += [(lang, code, here, sure) for lang, code in _inline(seg)]
        i = _at(seg)
        if i >= 0 and last and last[0] in ("echo", "printf") and all(w.startswith("-") for w in seg[i + 1:]):
            out.append((_lang(seg[i]), " ".join(last[1:]), here, sure))        # a script that is handed over through a pipe
        if seg and seg[0] != ">":
            last = seg
    here, sure = (rows[-1][0], rows[-1][1]) if rows else (cwd, True)
    for m in _HEREDOC.finditer(command) if "<<" in command else ():
        around = re.split(r"&&|\|\||;", m.group(1))[-1] + " " + m.group(4)
        words = re.findall(r"[^\s|'\"<>]+", around)
        lang = next((_lang(w) for w in words if _lang(w)), "")
        if not lang:                                 # written to a file that this very command runs
            to = re.search(r">\s*[\"']?([^\s\"'|<>]+)", around)
            name = re.split(r"[\\/]", to.group(1))[-1] if to else ""
            lang = next((_lang(s[_at(s)]) for _, _, s in rows if name and _at(s) >= 0 and any(re.split(r"[\\/]", w)[-1] == name for w in s)), "")
        if lang:
            out.append((lang, m.group(5), here, sure))
    return out


# ------------------------------------------------------------------ what a script deletes
class _Python(ast.NodeVisitor):
    """[(call, whole folder, [targets] or None when they are only known at run time)]"""

    def __init__(self):
        self.found, self.names, self.values, self.loops, self.walks, self.moves = [], {}, {}, 0, False, False

    def dotted(self, node) -> str:
        if isinstance(node, ast.Name):
            return self.names.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return self.dotted(node.value) + "." + node.attr
        return ""

    def visit_Import(self, node):
        for a in node.names:
            self.names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]

    def visit_ImportFrom(self, node):
        for a in node.names:
            self.names[a.asname or a.name] = "%s.%s" % (node.module, a.name)

    def text(self, node):
        """The texts a value can have, None when unknown."""
        if isinstance(node, ast.Constant):
            return [node.value] if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            return self.values.get(node.id)
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            rows = [self.text(e) for e in node.elts]
            return None if None in rows else [x for r in rows for x in r]
        if isinstance(node, ast.JoinedStr):
            return self.join([v.value if isinstance(v, ast.FormattedValue) else v for v in node.values], "")
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add)):
            return self.join([node.left, node.right], "/" if isinstance(node.op, ast.Div) else "")
        if isinstance(node, ast.Attribute):
            return self.text(node.value) if node.attr in ("name", "parent") and self.text(node.value) == [TMP] else None
        if isinstance(node, ast.Subscript) or isinstance(node, ast.Call):
            name = self.dotted(node.value if isinstance(node, ast.Subscript) else node.func)
            args = [node.slice] if isinstance(node, ast.Subscript) else node.args
            if name in ("os.environ", "os.getenv", "os.environ.get"):
                return [TMP] if args and self.text(args[0]) in (["TEMP"], ["TMP"], ["TMPDIR"]) else None
            if name.startswith("tempfile."):
                return [TMP]
            if name.split(".")[-1] in ("Path", "PurePath", "WindowsPath", "PosixPath", "str", "join", "abspath", "realpath", "normpath",
                                       "resolve", "expanduser", "absolute", "fspath"):
                return self.join(args, "/") if args else self.text(node.func.value) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else None
        return None

    def join(self, nodes, sep):
        rows = [self.text(n) for n in nodes]
        if not rows or None in rows:
            return None
        out = [""]
        for i, r in enumerate(rows):
            out = [(a + sep + b if i else b) for a in out for b in r][:50]
        return out

    def keep(self, target, value):
        if isinstance(target, ast.Name):
            had = self.values.get(target.id, value)
            self.values[target.id] = None if value is None or had is None else list(dict.fromkeys(had + value))

    def visit_Assign(self, node):
        for target in node.targets:
            self.keep(target, self.text(node.value))
        self.generic_visit(node)

    def visit_With(self, node):
        for item in node.items:
            if item.optional_vars is not None:
                self.keep(item.optional_vars, self.text(item.context_expr))
        self.generic_visit(node)

    def visit_For(self, node):
        self.keep(node.target, self.text(node.iter))
        self.loops += 1
        self.generic_visit(node)
        self.loops -= 1

    visit_ListComp = visit_SetComp = visit_GeneratorExp = lambda self, node: self.comp(node)

    def comp(self, node):
        for g in node.generators:
            self.keep(g.target, self.text(g.iter))
            self.visit(g)
        self.loops += 1
        self.visit(node.elt)
        self.loops -= 1

    def visit_Call(self, node):
        name = self.dotted(node.func)
        last = name.split(".")[-1]
        first = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg in ("path", "args")), None)
        if name == "os.walk" or last == "rglob" or last in ("glob", "iglob") and (
                any("**" in x for x in self.text(first) or []) if first is not None else False):
            self.walks = True
        if name == "os.chdir":
            self.moves = True
        if last == "rmtree":
            self.found.append((name.lstrip("."), True, self.text(first) if first is not None else None))
        elif name in ("os.remove", "os.unlink"):
            self.found.append((name, None if self.loops else False, self.text(first) if first is not None else None))
        elif last == "unlink" and isinstance(node.func, ast.Attribute):
            self.found.append(("Path.unlink", None if self.loops else False, self.text(node.func.value)))
        elif name.startswith("subprocess.") or name in ("os.system", "os.popen"):
            words = [n.value for a in node.args[:1] for n in ast.walk(a) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            if _SHELL.search(" ".join(words)):
                self.found.append((name, True, None))
        self.generic_visit(node)

    def rows(self) -> list:                          # files deleted in a loop over a whole tree: the same as deleting the folder
        return [(n, self.walks if whole is None else whole, to) for n, whole, to in self.found]


def _python(code: str):
    """(rows, the script changes its folder) or None when this is not Python that can be read"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(textwrap.dedent(code.replace("\r\n", "\n")).strip())
            seen = _Python()
            seen.visit(tree)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    return seen.rows(), seen.moves


def _by_text(lang: str, code: str) -> list:
    if lang in _COMMENT:                             # a "//" inside a string is not a comment
        code = re.sub(_STRING + "|(" + _COMMENT[lang] + ")", lambda m: "" if m.group(1) else m.group(0), code, flags=re.S)
    bare = re.sub(_STRING, lambda m: m.group(0)[0] + "\x00" * (len(m.group(0)) - 2) + m.group(0)[0], code)     # names in strings do not call
    rows, taken = [], []
    for rx, whole in _CALLS[lang]:
        for m in re.finditer(rx, bare, re.I if lang == "powershell" else 0):
            if any(m.start() < b and a < m.end() for a, b in taken):       # Remove-Item -Recurse is no single file as well
                continue
            if len(rows) >= 200:
                return rows
            taken.append((m.start(), m.end()))
            rest = code[m.end():m.end() + 300]
            to = re.match(r"\s*(?:-\w+\s+)*(?:(%s)|(\$?\w[\w.:/\\*-]*))" % _STRING, rest)
            target = None
            if to and to.group(1):
                target = [to.group(1)[1:-1]]
            elif to and lang == "powershell" and not to.group(2).startswith("$"):
                target = [to.group(2)]
            elif to:
                put = re.search(r"(?<![\w.])%s\s*=\s*(%s)" % (re.escape(to.group(2)), _STRING), code)
                target = [put.group(1)[1:-1]] if put else None
            rows.append((re.sub(r"[\s(]+$", "", m.group(0)).lstrip("."), whole, target))
    if lang != "powershell":
        rows += [("shell", True, None) for m in re.finditer(_STRING, code)
                 if _SHELL.search(m.group(0)) and re.search(r"exec|spawn|system|`|qx", bare)]
    return rows


def deletions(lang: str, code: str) -> tuple:
    """([(call, whole folder, targets or None)], the script changes its folder)"""
    if lang == "python":
        got = _python(code)
        if got is not None:
            return got
    return _by_text(lang, code), bool(re.search(r"\bchdir\b|Set-Location", code))


# ------------------------------------------------------------------ what may go
def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return path != folder and path.startswith(folder.rstrip("\\/") + os.sep)


def _first(path: str, folder: str) -> str:
    return os.path.normcase(os.path.relpath(path, folder)).split(os.sep)[0]


def _harmless(target: str, here: str, sure: bool) -> bool:
    """Temporary, made by a build, or not there yet (so this command makes it)."""
    if target.startswith(TMP):
        return True
    raw = native_path(os.path.expanduser(target.strip()))
    if not raw or raw in (".", "..", "/", "\\"):
        return False
    if os.name == "nt" and re.match(r"/tmp/[^/]", raw) and ".." not in raw:
        return True                                  # Git Bash's own temporary folder; Python from 3.13 on calls it relative
    path = os.path.normpath(raw if os.path.isabs(raw) else os.path.join(here, raw))
    temps = [tempfile.gettempdir(), *(os.environ.get(k) or "" for k in ("TEMP", "TMP", "TMPDIR")), native_path("/tmp")]
    if _inside(here, path) or os.path.normcase(path) == os.path.normcase(os.path.normpath(here)):
        return False
    for x in temps:
        if x and os.path.isabs(x) and _inside(path, x):
            if not _inside(here, x) or _first(path, x) != _first(here, x):
                return True                          # work that itself lives in the temporary folder is still work
    parts = [p.lower() for p in re.split(r"[\\/]", os.path.relpath(path, here) if _inside(path, here) else os.path.basename(path)) if p]
    if any(p in MADE for p in parts):
        return True
    if sure and any(p in MADE_IF_IGNORED for p in parts):
        if os.path.isdir(here) and gitio.git_ok(here, "check-ignore", "-q", "--", path):
            return True
    return sure and not re.search(r"[*?\[]", raw) and not os.path.lexists(path)


def direct(command: str) -> bool:
    """The command line itself deletes a whole folder. Hermes asks about these on its own."""
    return bool(_SHELL.search(command) or re.search(r"(?:^|[\s;&|(])(?:ri|rm|del)\s[^;|\n]*\s-r(?:ecurse)?\b", command, re.I))


def found_in(command: str, cwd: str) -> list:
    """[(call, whole folder, [targets])] without what may go."""
    out = []
    for lang, code, here, sure in scripts(command, cwd):
        out += _left(lang, code, here, sure)
    from . import gate
    steps = gate.Steps(command, cwd)
    for here, lost, seg in steps.rows if steps.ok else []:
        words = [gate._plain(w) for w in seg]
        at = next((i for i, w in enumerate(words) if re.split(r"[\\/]", w)[-1].lower() in ("rimraf", "rimraf.cmd")), -1)
        if at == 0 or at > 0 and re.split(r"[\\/]", words[0])[-1].lower() in _RUNNERS:
            to = [w for w in words[at + 1:] if not w.startswith("-")]
            to = [w for w in to if not _harmless(w, here, not lost)]
            if to:
                out.append(("rimraf", True, to))
    if re.search(r"powershell|pwsh", command, re.I) and "::Delete" in command:
        line = re.search(r"\s[-/]c(?:ommand)?\s+(%s)" % _STRING, command, re.I)
        out += [r for r in _left("powershell", line.group(1)[1:-1] if line else command, cwd, False) if "::Delete" in r[0]]
    return out


def _left(lang: str, code: str, here: str, sure: bool) -> list:
    out = []
    rows, moves = deletions(lang, code)
    for call, whole, to in rows:
        left = None if to is None else [x for x in to if not _harmless(x, here, sure and not moves)]
        if to is None or left:
            out.append((call, whole, left or []))
    return out


def check(command: str, cwd: str, cfg: dict | None = None, refused: bool = False, code: bool = False, written=(),
          someone: bool = True) -> dict | None:
    """The decision about a terminal command, or with `code` about a Python script (execute_code).
    written: script files of this conversation. someone: a person can answer a question."""
    mode = mode_of(cfg)
    if mode == "off":
        return None
    rows: list = []
    if may_delete(command):
        rows = _left("python", command, cwd, False) if code else found_in(command, cwd)
    for lang, text, here, sure in written_scripts(command, cwd, written) if written and not code else ():
        rows += _left(lang, text, here, sure) if may_delete(text) else []
    if mode == "approve" and not someone and not refused:
        mode = "warn"
    if mode == "block" and not code and not rows and direct(command):
        return {"action": mode, "rule_key": "dev-kit:delete:direct",
                "message": " ".join((t("delguard.head"), t("delguard.direct", short(command.strip(), 100)), t("delguard.blocked")))}
    if not rows:
        return None
    big = [r for r in rows if r[1]] or (rows if refused else [])
    names = list(dict.fromkeys(r[0] for r in big or rows))
    targets = list(dict.fromkeys(x for r in big or rows for x in r[2]))
    what = ", ".join(names[:3])
    where = ", ".join(short(x, 80) for x in targets[:5]) + (" …" if len(targets) > 5 else "") if targets else t("delguard.unknown")
    if not big:
        return {"action": "warn", "message": t("delguard.file", what, where)}
    text = t("delguard.again" if refused and not any(r[1] for r in rows) else "delguard.folder", what, where)
    if mode == "warn":
        return {"action": "warn", "message": " ".join((t("delguard.head"), text, t("delguard.ran")))}
    key = short(" ".join(targets), 60) if targets else hashlib.sha256(command.encode("utf-8", "replace")).hexdigest()[:12]
    return {"action": mode, "rule_key": "dev-kit:delete:" + key,
            "message": t("delguard.head") + " " + text + " " + t("delguard.blocked" if mode == "block" else "delguard.ask")}
