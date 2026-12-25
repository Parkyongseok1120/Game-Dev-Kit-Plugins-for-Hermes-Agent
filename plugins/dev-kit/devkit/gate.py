"""A. The change gate: mechanical checks of a commit before it is made, or of commits already made.

    python -m devkit gate                      what `git commit` would record now (the staged changes)
    python -m devkit gate --command "<shell>"  the commit a shell command would make (`git add -A && git commit -m ...`)
    python -m devkit gate --range <target>     commits already made: a task ID, a commit, a branch, or A..B

Each finding has a class: block (mechanically certain), approve (needs a person), warn (an estimate). What
happens to it depends on the `gate` setting: off, warn (everything is only reported; the default) or block.
"""
from __future__ import annotations

import json
import os
import re
import time

from . import config, deps, profiles
from .gitio import (INDEX, WORKTREE, Timeout, blob_sizes, blobs_read, current_branch, default_base, file_at, find_repo, first_parent, git, git_aliases, head,
                    is_ancestor, kit_home, message_of, parallel, read_diff, rev, set_deadline, state_dir, tracked)
from .lang import Lang, kind_of
from .msg import t
from .tasktext import find_task_text, id_regex, lead_id
from .testdiff import analyze_tests, bare_name
from .util import SECRET_RE, Fail, decode, native_path, norm, read_json, say, short, to_lines

ITEMS = ("conflict", "secret", "test_weakened", "task_mismatch", "task_swapped", "branch_base", "test_count", "no_verify",
         "plan_files", "plan_steps", "debug_output", "new_todo", "commented_code", "large_binary", "unknown_import",
         "cochange_missing", "deleted_type")
CLASS_ORDER = {"block": 0, "approve": 1, "warn": 2}

# ------------------------------------------------------------------ patterns of added lines
CONFLICT_RE = re.compile(r"^(?:<{7}|>{7})(?:\s|$)")
FAKE_SECRET = re.compile(r"(?i)example|dummy|fake|sample|placeholder|xxxx|0000|1234|abcd|redacted|your[_-]?")
DEBUG_RE = re.compile(
    r"\bconsole\.(?:log|debug|trace|dir)\s*\(|\bdebugger\s*;|\bpdb\.set_trace\s*\(|\bbreakpoint\s*\(\s*\)|^\s*import\s+i?pdb\b"
    r"|\bdbg!\s*\(|\bSystem\.(?:out|err)\.print(?:ln)?\s*\(|\.printStackTrace\s*\(\s*\)|\bvar_dump\s*\(|\bprint_r\s*\(")
TODO_RE = re.compile(r"(?://|#|/\*|^\s*\*|--|;)[^\n]*?\b(TODO|FIXME|XXX|HACK)\b")
CODE_COMMENT = re.compile(r"^\s*(?://+|#(?!\s*(?:include|define|if|ifdef|ifndef|endif|else|elif|pragma|region|endregion|undef|import)\b)(?![!\[]))\s?(.*)$")
CODE_LIKE = re.compile(r"[;{}]\s*$|^\s*(?:if|for|while|return|var|let|const|auto|int|float|double|bool|def|class|func|fn|elif|else)\b"
                       r"|^\s*[\w.\[\]>-]+\s*\(.*\)\s*;?\s*$|^\s*[\w.\[\]>-]+\s*[-+*/]?=\s*\S")


# ------------------------------------------------------------------ reading a shell command
HEREDOC_SUB = re.compile(r"""\$\(\s*cat\s*<<-?\s*(['"]?)(\w+)\1[^\n]*\n(.*?)\n[ \t]*\2[ \t]*\n?\s*\)""", re.S)
HEREDOC_IN = re.compile(r"""<<-?[ \t]*(['"]?)([A-Za-z_]\w*)\1([^\n]*)\n(.*?)(?:^|\n)[ \t]*\2[ \t]*(?=\n|$)""", re.S)
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env", "--super-prefix"}
COMMIT_VALUE_LONG = {"message", "file", "reuse-message", "reedit-message", "fixup", "squash", "author", "date", "cleanup",
                     "template", "trailer", "pathspec-from-file", "pathspec-file-nul"}


def mentions_commit(command: str) -> bool:
    """The fast test the hook runs on every terminal command: plain string checks."""
    return "commit" in command and "git" in command and bool(re.search(r"\bgit\b[^\n]*?\bcommit\b|\bgit\b[\s\S]{0,200}\bcommit\b", command))


GIT_KNOWN = frozenset("""add am annotate apply archive bisect blame branch bundle cat-file check-ignore checkout cherry cherry-pick
clean clone commit config describe diff difftool fetch format-patch fsck gc grep help init lfs log ls-files ls-remote ls-tree
merge merge-base mergetool mv notes prune pull push range-diff rebase reflog remote reset restore rev-list rev-parse revert rm
shortlog show show-ref sparse-checkout stage stash status submodule switch symbolic-ref tag update-index version whatchanged
worktree""".split())


def may_alias(command: str) -> bool:
    """`git ci -m x`: a git subcommand this file does not know, so it may be an alias of commit. Plain string checks."""
    if "git" not in command:
        return False
    words = command.split()
    for i, w in enumerate(words):
        if not re.search(r"(?:^|[\\/\"'(`;&|])git(?:\.exe)?$", w):
            continue
        j = i + 1
        while j < len(words) and words[j].startswith("-"):
            j += 2 if words[j] in GIT_VALUE_OPTS else 1
        if j < len(words) and re.fullmatch(r"[A-Za-z][\w-]*", words[j].rstrip("\"';)")) and words[j].rstrip("\"';)") not in GIT_KNOWN:
            return True
    return False


# a `$` and a backquote that the shell leaves alone (in single quotes, or escaped)
LIT, LIT_TICK = "\x01", "\x02"


def _literal(text: str) -> str:
    return text.replace("$", LIT).replace("`", LIT_TICK)


def _plain(text: str) -> str:
    return text.replace(LIT, "$").replace(LIT_TICK, "`")


def _open(word: str) -> bool:
    """Still holds something only the shell can fill in."""
    return bool(re.search(r"\$\(|`|\$\{?[A-Za-z_]", word))


def _split(text: str):
    """A shell command -> its simple commands as lists of words, with "(" and ")" kept as items of their own.
    Knows quotes, comments, new lines, continued lines and redirections (`2>&1`, `> file` are not words of the
    command; a file they write follows as [">", operator, file]). ValueError when a quote is not closed."""
    files: list = []
    op = ""
    segs: list = []
    words: list = []
    cur = None                                   # the word being read; None between words ("" is a word: -m "")
    skip = False                                 # the next word is the target of a redirection
    i, n = 0, len(text)

    def word():
        nonlocal cur, skip
        if cur is not None:
            if skip:
                skip = False
                if ">" in op and not (op.endswith("&") and re.fullmatch(r"\d+|-", cur)):
                    files.append([">", op, cur])
            else:
                words.append(cur)
        cur = None

    def command():
        nonlocal words, skip
        word()
        skip = False
        if words:
            segs.append(words)
        segs.extend(files)
        words = []
        files.clear()

    while i < n:
        ch = text[i]
        if ch == "\\":
            if text.startswith("\\\r\n", i) or text.startswith("\\\n", i):
                i += 3 if text[i + 1] == "\r" else 2
                continue
            if i + 1 >= n:
                raise ValueError("no escaped character")
            cur = (cur or "") + _literal(text[i + 1])
            i += 2
        elif ch == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise ValueError("no closing quotation")
            cur = (cur or "") + _literal(text[i + 1:end])
            i = end + 1
        elif ch == '"':
            i += 1
            cur = cur or ""
            while True:
                if i >= n:
                    raise ValueError("no closing quotation")
                if text[i] == '"':
                    break
                if text[i] == "\\" and i + 1 < n and text[i + 1] in '"\\\n$`':
                    cur += "" if text[i + 1] == "\n" else _literal(text[i + 1])
                    i += 2
                    continue
                cur += text[i]
                i += 1
            i += 1
        elif ch in " \t\r":
            word()
            i += 1
        elif ch == "#" and cur is None:
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif ch in "<>" or ch == "&" and text[i + 1:i + 2] == ">":
            if cur is not None and not cur.isdigit():       # `2>`: the number belongs to the redirection
                word()
            cur = None
            at = i
            while i < n and text[i] in "<>&|":
                i += 1
            op = text[at:i]
            skip = True
        elif ch in ";&|\n":
            command()
            i += 1
        elif ch in "()":
            command()
            segs.append([ch])
            i += 1
        else:
            cur = (cur or "") + ch
            i += 1
    command()
    return segs


def _tokens(command: str):
    texts: list = []

    def keep(m):
        texts.append(_literal(m.group(3)) if m.group(1) else m.group(3))
        return "__DEVKIT_TEXT_%d__" % (len(texts) - 1)
    body = HEREDOC_SUB.sub(keep, command)
    stdin = None
    while True:                                  # what a here-document holds is text, not commands
        m = HEREDOC_IN.search(body)
        if not m:
            break
        stdin = m.group(4) if stdin is None else stdin
        body = body[:m.start()] + " " + m.group(3) + body[m.end():]
    try:
        segs = _split(body)
    except ValueError:
        return None, stdin, texts
    return [[re.sub(r"__DEVKIT_TEXT_(\d+)__", lambda x: texts[int(x.group(1))], w) for w in seg] for seg in segs], stdin, texts


# words that only stand in front of a command
LEAD = {"command", "exec", "sudo", "env", "time", "nohup", "nice", "builtin", "call", "then", "do", "else", "if", "elif", "while",
        "until", "!", "{", "winpty"}


def _strip_lead(seg: list) -> list:
    i = 0
    while i < len(seg):
        if seg[i] in LEAD or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", seg[i]):
            i += 1
        elif seg[i] == "timeout" and i + 1 < len(seg):
            i += 1
            while i < len(seg) and (seg[i].startswith("-") or re.fullmatch(r"\d+(?:\.\d+)?[smhd]?", seg[i])):
                i += 1
        else:
            break
    return seg[i:]


def _inner_script(seg: list):
    """`bash -c "..."`, `cmd /c ...`, `powershell -Command "..."`, `eval ...` -> the command line they run, else None."""
    name = re.split(r"[\\/]", seg[0])[-1].lower() if seg else ""
    name = name[:-4] if name.endswith(".exe") else name
    if name in ("bash", "sh", "zsh", "dash"):
        for i, a in enumerate(seg[1:], 1):
            if re.fullmatch(r"-[a-z]*c", a):
                return seg[i + 1] if i + 1 < len(seg) else None
            if not a.startswith("-"):
                return None
    elif name == "eval":
        return " ".join(seg[1:])
    elif name in ("cmd", "powershell", "pwsh"):
        for i, a in enumerate(seg[1:], 1):
            if a.lower() in (("/c", "/k", "//c", "//k") if name == "cmd" else ("-command", "-c")):
                rest = seg[i + 1:]
                text = rest[0] if len(rest) == 1 else " ".join('"%s"' % w if re.search(r"\s", w) else w for w in rest)
                return text.replace("\\", "/")               # there the backslash is a path separator
    return None


def _git_call(seg: list[str]):
    """(git-level -C folders, subcommand, its arguments) when the segment runs git, else None."""
    seg = _strip_lead(seg)
    i = 0
    if i >= len(seg) or not re.search(r"(?:^|[\\/])git(?:\.exe)?$", seg[i]):
        return None
    i += 1
    dirs = []
    while i < len(seg) and seg[i].startswith("-"):
        opt = seg[i]
        name = opt.split("=", 1)[0]
        if name in GIT_VALUE_OPTS and "=" not in opt:
            if name == "-C" and i + 1 < len(seg):
                dirs.append(seg[i + 1])
            i += 2
        else:
            i += 1
    if i >= len(seg):
        return None
    return dirs, seg[i], seg[i + 1:]


def _under(folder: str, path: str) -> str:
    path = native_path(os.path.expandvars(path))
    return path if os.path.isabs(path) else os.path.join(folder, path)


ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.S)
SHOW_TOP = re.compile(r"\$\(\s*git\s+rev-parse\s+--show-toplevel\s*\)|`\s*git\s+rev-parse\s+--show-toplevel\s*`")
SHOW_PWD = re.compile(r"\$\(\s*pwd\s*\)|`\s*pwd\s*`|\$\{PWD\}|\$PWD\b")


class Steps:
    """The simple commands of a shell command in the order they run, each with the folder it runs in: `cd`, `pushd`,
    ( ... ), `bash -c "..."`, variables set in the same command and git aliases are followed.
    rows: [(folder, lost, words)]; `lost` holds the `cd` target that only the shell knows, "" when the folder is sure."""

    def __init__(self, command: str, cwd: str, aliases=None):
        self.aliases, self.rows, self.env = aliases, [], {}
        self.here, self.lost, self.last = native_path(cwd), "", (native_path(cwd), "")
        self.before: list = []                   # folders to come back to: ( ... ) and pushd
        segs, self.stdin, _ = _tokens(command)
        self.ok = segs is not None
        if self.ok:
            self._run(segs, 0)

    def _top(self) -> str:
        try:
            return str(find_repo(self.here))
        except Fail:
            return self.here

    def _fill(self, word: str) -> str:
        if "$" not in word and "`" not in word:
            return word
        if not self.lost:
            word = SHOW_PWD.sub(lambda m: self.here, word)
            if SHOW_TOP.search(word):
                top = self._top()
                word = SHOW_TOP.sub(lambda m: top, word)

        def value(m):
            name = m.group(1) or m.group(2)
            v = self.env[name] if name in self.env else os.environ.get(name)
            return m.group(0) if v is None else v
        return re.sub(r"\$\{([A-Za-z_]\w*)\}|\$(?:env:)?([A-Za-z_]\w*)", value, word)

    def _set(self, name: str, value: str) -> None:
        value = self._fill(value)
        self.env[name] = None if _open(value) or value.endswith("$") else value

    def _go(self, word: str) -> None:
        to = self._fill(word)
        old = (self.here, self.lost)
        if _open(to):
            self.lost = _plain(to)
        else:
            to = native_path(_plain(to))
            if os.path.isabs(to):
                self.here, self.lost = to, ""
            elif not self.lost:
                self.here = os.path.join(self.here, to)
        self.last = old

    def _run(self, segs: list, depth: int) -> None:
        for seg in segs:
            if seg == ["("]:
                self.before.append(("(", self.here, self.lost, dict(self.env)))
                continue
            if seg == [")"]:
                while self.before:
                    kind, here, lost, env = self.before.pop()
                    if kind == "(":
                        self.here, self.lost, self.env = here, lost, env
                        break
                continue
            if seg[0] == ">" and len(seg) == 3:
                self.rows.append((self.here, self.lost, [">", seg[1], self._fill(seg[2])]))
                continue
            power = re.fullmatch(r"\$([A-Za-z_]\w*)(?:=(.*))?", seg[0], re.S)       # PowerShell: $x = "..."
            if power and (power.group(2) is not None and len(seg) == 1 or len(seg) == 3 and seg[1] == "="):
                self._set(power.group(1), power.group(2) if len(seg) == 1 else seg[2])
                continue
            sets = [ASSIGN.fullmatch(w) for w in (seg[1:] if seg[0] in ("export", "declare", "local", "readonly", "typeset") else seg)]
            if seg[0] in ("export", "declare", "local", "readonly", "typeset") or all(sets):
                for m in filter(None, sets):
                    self._set(m.group(1), m.group(2))
                continue
            seg = [self._fill(w) for w in _strip_lead(seg)]
            if not seg:
                continue
            script = _inner_script(seg) if depth < 4 else None
            inner = _tokens(_plain(script))[0] if script else None
            if inner:
                self._run([["("]] + inner + [[")"]], depth + 1)
                continue
            if seg[0] in ("cd", "pushd", "popd", "chdir"):
                self._cd(seg)
                continue
            call = _git_call(seg) if self.aliases and depth < 4 else None
            if call and call[1] not in GIT_KNOWN and not self.lost and self._alias(call, depth):
                continue
            self.rows.append((self.here, self.lost, seg))

    def _cd(self, seg: list) -> None:
        to = [w for w in seg[1:] if w not in ("--", "-P", "-L", "/d", "/D")]
        if seg[0] == "popd":
            if self.before and self.before[-1][0] == "pushd":
                self.here, self.lost = self.before.pop()[1:3]
        elif to and to[0] == "-":
            (self.here, self.lost), self.last = self.last, (self.here, self.lost)
        elif to or seg[0] != "pushd":
            if seg[0] == "pushd":
                self.before.append(("pushd", self.here, self.lost, self.env))
            self._go(to[0] if to else "~")

    def _alias(self, call, depth: int) -> bool:
        dirs, sub, args = call
        where = self.here
        for d in dirs:
            where = _under(where, _plain(d))
        text = self.aliases(where).get(sub.lower())
        if not text:
            return False
        shell = text.startswith("!")
        try:
            segs = _split(text[1:] if shell else text)
        except ValueError:
            return False
        if not segs:
            return False
        last = next((i for i in range(len(segs) - 1, -1, -1) if segs[i][0] not in (">", "(", ")")), 0)
        segs[last] = segs[last] + args                       # git puts the rest of the line behind the alias
        if shell:                                            # a shell alias runs at the top of the repository
            keep, self.here = self.here, where
            self.here = self._top()
            self._run([["("]] + segs + [[")"]], depth + 1)
            self.here = keep
        else:
            head = ["git"] + [w for d in dirs for w in ("-C", d)]
            self._run([head + segs[0]] + segs[1:], depth + 1)
        return True


def parse_command(command: str, cwd: str, aliases=None) -> dict | None:
    """The `git commit` of a shell command -> {cwd, lost, all, amend, message, message_known, paths, adds, dry_run, others}.
    `adds` are the `git add` calls that run before it in the same command. Several commits in one folder are looked at
    as one, so nothing the later ones record is missed; commits in other folders come in `others`. `aliases(folder)` gives
    the git aliases there. None when there is no commit."""
    if not mentions_commit(command) and not (aliases and may_alias(command)):
        return None
    steps = Steps(command, cwd, aliases)
    if not steps.ok:
        if not mentions_commit(command):
            return None
        return {"cwd": native_path(cwd), "lost": "", "all": False, "amend": False, "message": None, "message_known": False, "paths": [],
                "adds": [], "dry_run": False, "unparsed": True, "others": []}
    adds: list = []
    found: list = []
    for here, lost, seg in steps.rows:
        call = _git_call(seg) if seg[0] != ">" else None
        if not call:
            continue
        dirs, sub, args = call
        where = here
        for d in dirs:
            d = _plain(d) if not _open(d) else d
            if _open(d):
                lost = lost or d
            else:
                where = _under(where, d)
                lost = "" if os.path.isabs(native_path(d)) else lost
        if sub in ("add", "stage"):
            args = [_plain(a) for a in args]
            specs = [a for a in args if not a.startswith("-")]
            flags = [a for a in args if a.startswith("-")]
            every = any(f in ("-A", "--all") for f in flags) or (not specs and any(f in ("-u", "--update") for f in flags))
            adds.append({"cwd": where, "all": every, "update": any(f in ("-u", "--update") for f in flags),
                         "specs": specs, "dry": any(f in ("-n", "--dry-run") for f in flags)})
        elif sub == "commit":
            info = _commit_args(args, where, steps.stdin)
            info["adds"] = [a for a in adds if not a["dry"]]
            info["lost"] = lost
            found.append(info)
    real = [x for x in found if not x["dry_run"]] or found[:1]
    folders: dict = {}
    for more in real:
        key = (more["lost"], os.path.normcase(os.path.normpath(more["cwd"])))
        info = folders.setdefault(key, more)
        if info is more:
            continue
        info["adds"] = more["adds"]
        info["all"] = info["all"] or more["all"]
        info["paths"] = info["paths"] + more["paths"] if info["paths"] and more["paths"] else []
        info["message_known"] = info["message_known"] and more["message_known"]
        info["message"] = "\n\n".join(m for m in (info["message"], more["message"]) if m) or None
    if not folders:
        return None
    first, *others = folders.values()
    first["others"] = others
    return first


def _commit_args(args: list, where: str, stdin: str | None) -> dict:
    """The options of one `git commit`."""
    info = {"cwd": where, "all": False, "amend": False, "message": None, "message_known": False, "paths": [], "adds": [],
            "dry_run": False, "unparsed": False}
    msgs, file_arg, reuse, fixup, no_edit = [], None, None, None, False
    i = 0
    while i < len(args):
        a = args[i]
        nxt = args[i + 1] if i + 1 < len(args) else ""
        if a == "--":
            info["paths"] += args[i + 1:]
            break
        if a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            if name in COMMIT_VALUE_LONG and not eq:
                val, i = nxt, i + 1
            if name == "message":
                msgs.append(val)
            elif name == "file":
                file_arg = val
            elif name in ("reuse-message", "reedit-message"):
                reuse = val
            elif name in ("fixup", "squash"):
                fixup = val
            elif name == "all":
                info["all"] = True
            elif name == "amend":
                info["amend"] = True
            elif name == "no-edit":
                no_edit = True
            elif name == "dry-run":
                info["dry_run"] = True
        elif a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                c = a[j]
                if c in "mFCct":
                    val = a[j + 1:]
                    if not val:
                        val, i = nxt, i + 1
                    if c == "m":
                        msgs.append(val)
                    elif c == "F":
                        file_arg = val
                    elif c in "Cc":
                        reuse = val
                    break
                if c == "a":
                    info["all"] = True
                elif c in "uS":
                    break                        # optional attached value
                j += 1
        else:
            info["paths"].append(a)
        i += 1
    if msgs:
        info["message"] = "\n\n".join(msgs)
    elif file_arg:
        if file_arg == "-":
            info["message"] = _literal(stdin) if stdin is not None else None
        else:
            try:
                with open(_under(where, _plain(file_arg)), "rb") as fh:
                    info["message"] = _literal(decode(fh.read()))
            except OSError:
                info["message"] = None
    elif reuse:
        info["reuse"] = reuse
    elif fixup:
        info["fixup"] = fixup
    elif info["amend"] and no_edit:
        info["reuse"] = "HEAD"
    msg = info["message"]
    info["message_known"] = (msg is not None and not _open(msg)) or bool(info.get("reuse") or info.get("fixup"))
    info["message"] = _plain(msg) if msg is not None and info["message_known"] else None
    info["paths"] = [_plain(p) for p in info["paths"]]
    return info


# ------------------------------------------------------------------ what a commit will record
def _untracked(repo) -> list[str]:
    return [x for x in git(repo, "ls-files", "--others", "--exclude-standard", "-z", check=False).split("\0") if x]


def _rel_spec(repo, cwd: str, spec: str) -> str:
    top = re.match(r":(?:/|\(top\))", spec)                      # `:/x` counts from the top of the repository
    if top:
        return spec[top.end():].strip("/")
    spec = native_path(spec)
    full = os.path.normpath(spec if os.path.isabs(spec) else os.path.join(cwd, spec))
    try:
        rel = os.path.relpath(full, str(repo)).replace("\\", "/")
    except ValueError:
        return spec
    return "" if rel == "." else rel


def _matches(path: str, specs: list[str]) -> bool:
    for s in specs:
        if s in ("", ":/", "*") or path == s or path.startswith(s.rstrip("/") + "/"):
            return True
        if any(ch in s for ch in "*?[") and re.fullmatch(re.escape(s).replace(r"\*", ".*").replace(r"\?", "."), path):
            return True
    return False


def new_file_entry(repo, path: str) -> dict:
    """A file that git does not track yet, as read_diff would describe it after `git add`."""
    try:
        with open(os.path.join(str(repo), path), "rb") as fh:
            data = fh.read(4000001)
    except OSError:
        data = b""
    binary = b"\0" in data[:8000] or len(data) > 4000000
    lines = [] if binary else to_lines(decode(data))
    return {"path": path, "old_path": path, "binary": binary, "status": "A", "added": len(lines), "removed": 0,
            "add_lines": {i: x for i, x in enumerate(lines, 1)}, "del_lines": {}, "kind": kind_of(path, binary), "rev": WORKTREE}


def _inside(folder: str, repo) -> bool:
    for real in (os.path.abspath, os.path.realpath):
        a, b = (os.path.normcase(real(str(x))) for x in (folder, repo))
        if a == b or a.startswith(b.rstrip("\\/") + os.sep):
            return True
    return False


def commit_files(repo, info: dict) -> tuple[str | None, list[dict]]:
    """(the parent the commit will have, the files it changes, each with the revision its new content is read from)."""
    top = head(repo)
    old = (first_parent(repo, top) if info.get("amend") else top) if top else None
    adds = [a for a in info.get("adds", []) if _inside(a["cwd"], repo)]      # not what another repository stages
    every = info.get("all") or any(a["all"] and not a["specs"] for a in adds)
    specs = [_rel_spec(repo, a["cwd"], s) for a in adds for s in a["specs"]]
    paths = [_rel_spec(repo, info.get("cwd") or str(repo), p) for p in info.get("paths", [])]
    new_specs = [s for a in adds if not a["update"] for s in ([""] if a["all"] and not a["specs"]      # `git add -A` in a subfolder adds everywhere
                                                               else [_rel_spec(repo, a["cwd"], x) for x in a["specs"]])]
    wide = bool(every or specs or paths)
    staged_d, disk_d, untracked = parallel(lambda: read_diff(repo, old, INDEX),
                                           lambda: read_diff(repo, old, WORKTREE) if wide else [],
                                           lambda: _untracked(repo) if wide and new_specs else [])
    staged = {f["path"]: dict(f, rev=INDEX) for f in staged_d}
    if wide:
        disk = {f["path"]: dict(f, rev=WORKTREE) for f in disk_d}
        for p, f in disk.items():
            if every or _matches(p, specs + paths):
                staged[p] = f
        for p in list(staged):
            if p not in disk and (every or _matches(p, specs + paths)) and staged[p]["status"] != "D":
                staged.pop(p)                    # staged earlier, now undone on disk
        if new_specs:
            for p in untracked:
                if _matches(p, new_specs) and p not in staged:
                    staged[p] = new_file_entry(repo, p)
    if paths:
        staged = {p: f for p, f in staged.items() if _matches(p, paths)}
    return old, sorted(staged.values(), key=lambda f: (f["kind"], f["path"]))


# ------------------------------------------------------------------ the checks
def _finding(item, cls, file="", line=0, text="", detail="", fix="", subject="") -> dict:
    return {"item": item, "cls": cls, "file": file, "line": line, "text": text, "detail": detail, "fix": fix,
            "key": "%s:%s" % (item, subject or file)}


def looks_secret(text: str) -> bool:
    """Not a placeholder, and for the loose `sk-...` shape not a hyphenated name (sk-my-long-css-class-name-...)."""
    if FAKE_SECRET.search(text) or len(set(text)) <= 6:
        return False
    return not text.startswith("sk-") or bool(re.search(r"\d", text) and re.search(r"[A-Z]", text))


def hygiene(repo, files: list[dict], cfg: dict, profile, default_rev: str = INDEX) -> list[dict]:
    out = []
    dbg = profiles.debug_pattern(profile)
    sizes: dict = {}
    for r in {f.get("rev", default_rev) for f in files if f["binary"]}:
        sizes.update(blob_sizes(repo, r, [f["path"] for f in files if f["binary"] and f.get("rev", default_rev) == r]))
    for f in files:
        if f["binary"]:
            if f["status"] in "AM":
                size = sizes.get(f["path"]) or 0
                if size >= int(cfg.get("large_binary_kb") or 1024) * 1024:
                    out.append(_finding("large_binary", "warn", f["path"], 0, "", t("gate.large_binary", size // 1024)))
            continue
        lang = Lang(f["path"])
        code_file = f["kind"] in ("코드", "테스트")
        run: list = []
        for no, text in sorted(f["add_lines"].items()):
            if CONFLICT_RE.match(text):
                out.append(_finding("conflict", "block", f["path"], no, short(text, 60), t("gate.conflict"), t("gate.conflict.fix")))
            m = SECRET_RE.search(text)
            if m and looks_secret(m.group(0)):
                out.append(_finding("secret", "block", f["path"], no, m.group(0)[:6] + "…", t("gate.secret"), t("gate.secret.fix")))
            if not code_file:
                continue
            code = lang.code(text)
            if f["kind"] == "코드" and (DEBUG_RE.search(code) or (dbg and dbg.search(code))):
                out.append(_finding("debug_output", "warn", f["path"], no, short(text, 90), t("gate.debug")))
            tm = TODO_RE.search(text)
            if tm:
                out.append(_finding("new_todo", "warn", f["path"], no, short(text, 90), t("gate.todo", tm.group(1))))
            cm = CODE_COMMENT.match(text)
            if cm and cm.group(1).strip() and CODE_LIKE.search(cm.group(1)):
                if run and run[-1][0] == no - 1:
                    run.append((no, text))
                else:
                    run = [(no, text)]
                if len(run) == 3:
                    out.append(_finding("commented_code", "warn", f["path"], run[0][0], short(run[0][1], 90), t("gate.commented")))
            else:
                run = []
    return _merge_many(out)


def _merge_many(found: list[dict]) -> list[dict]:
    """At most three findings of one warning kind per file, then a count."""
    out, seen = [], {}
    for f in found:
        if f["cls"] != "warn":
            out.append(f)
            continue
        k = (f["item"], f["file"])
        seen[k] = seen.get(k, 0) + 1
        if seen[k] <= 3:
            out.append(f)
        elif seen[k] == 4:
            out.append(dict(f, line=0, text="", detail=t("gate.more")))
    return out


def weakened(repo, old, new, files: list[dict], message: str | None, known: bool) -> list[dict]:
    """Existing tests made weaker: assertions removed, an early return, a skip mark, an assertion turned into a comment,
    a test file deleted. Allowed (reported as a warning) when the commit message body names the test."""
    if not files:
        return []
    res = analyze_tests(repo, old, new, files)
    added = {norm(x) for f in files for x in f["add_lines"].values()}
    body = "\n".join((message or "").split("\n")[1:]) if known else ""
    rows = []
    for r in res["removed"]:
        if r["text"] in added:
            continue                         # moved to another test or file, not removed
        rows.append(("removed", r["file"], r["line"], r["text"], r["test"], t("gate.weak.removed", r["test"] or "?")))
    for s in res["skips"]:
        if s["existing"]:
            rows.append(("return", s["file"], s["line"], s["text"], s["test"], t("gate.weak.return", s["test"], s["asserts_after"])))
    for mk in res["markers"]:
        if mk.get("existing"):
            rows.append(("marker", mk["file"], mk["line"], mk["text"], mk["test"],
                         t("gate.weak.comment" if mk.get("commented") else "gate.weak.skip", mk["test"])))
    for path in res["deleted_files"]:
        rows.append(("deleted", path, 0, "", os.path.basename(path), t("gate.weak.deleted")))
    out = []
    for kind, path, line, text, test, detail in rows:
        names = {test, bare_name(test or ""), (test or "").split(".")[-1], (test or "").split("::")[-1]}
        named = any(n and len(n) >= 4 and n in body for n in names)
        if named:
            out.append(_finding("test_weakened", "warn", path, line, short(text, 100), detail + " " + t("gate.weak.named"), "",
                                test or path))
        elif not known:
            out.append(_finding("test_weakened", "approve", path, line, short(text, 100), detail + " " + t("gate.weak.nomsg"),
                                t("gate.weak.fix"), test or path))
        else:
            out.append(_finding("test_weakened", "block", path, line, short(text, 100), detail, t("gate.weak.fix"), test or path))
    return out


def task_findings(repo, task: dict | None, title: str, branch: str, files: list[dict], task_files: list[dict],
                  new_tests: list, wip: bool, range_titles: list[str], names: set) -> list[dict]:
    out = []
    if not task or not task.get("id"):
        return out
    tid = task["id"]
    pat = id_regex(tid)
    if not wip:
        lid = lead_id(title or "")
        if title and lid and not pat.fullmatch(lid):
            out.append(_finding("task_mismatch", "approve", "", 0, short(title, 80), t("gate.mismatch.title", tid, lid),
                                t("gate.mismatch.fix"), "title"))
        bid = lead_id(branch.rsplit("/", 1)[-1], branch=True) if branch and branch != "HEAD" else None
        if bid and not pat.fullmatch(bid):
            out.append(_finding("task_mismatch", "approve", "", 0, branch, t("gate.mismatch.branch", tid, bid),
                                t("gate.mismatch.fix"), "branch"))
        for other in range_titles:
            o = lead_id(other)
            if o and not pat.fullmatch(o):
                out.append(_finding("task_mismatch", "approve", "", 0, short(other, 80), t("gate.mismatch.title", tid, o),
                                    t("gate.mismatch.fix"), "title:" + o))
                break
    sheet = task.get("sheet_parsed")
    if sheet and not wip:
        names = names | {os.path.basename(f["path"]) for f in task_files}
        in_repo = [s for s in sheet["files"] if os.path.basename(s) in names]
        hit = [s for s in in_repo if any(_same_file(f["path"], s) for f in task_files)]
        added_text = "\n".join(x for f in task_files for x in f["add_lines"].values())
        present = [w for w in sheet["identifiers"] if re.search(r"(?<!\w)%s(?!\w)" % re.escape(w), added_text)]
        if (in_repo or sheet["identifiers"]) and not hit and not present:
            out.append(_finding("task_swapped", "approve", task.get("sheet", ""), 0, "",
                                t("gate.swapped", len(in_repo), len(sheet["identifiers"])), t("gate.swapped.fix"), tid))
        want = sheet.get("listed_tests") or 0
        if want and len(new_tests) < want:
            out.append(_finding("test_count", "warn", task.get("sheet", ""), 0, "", t("gate.test_count", want, len(new_tests)),
                                t("gate.test_count.fix"), tid))
    return out


def _same_file(a: str, b: str) -> bool:
    return a == b or a.endswith("/" + b) or b.endswith("/" + a) or os.path.basename(a) == os.path.basename(b)


def task_start(repo, task_id: str | None, top: str | None, base: str | None, anchor: dict | None) -> str | None:
    """The commit this task's work starts from: where the task was started, else below the run of commits whose
    titles carry the task ID. None at the root."""
    if not top:
        return None
    if anchor and anchor.get("start_commit") and task_id and anchor.get("id") and id_regex(anchor["id"]).fullmatch(task_id):
        if is_ancestor(repo, anchor["start_commit"], top):
            return anchor["start_commit"]
    if not task_id:
        return top
    pat = id_regex(task_id)
    rng = ["%s..%s" % (base, top)] if base and rev(repo, base) else ["-n", "200", top]
    start = top
    for row in git(repo, "log", "--first-parent", "--format=%H%x1f%P%x1f%s", *rng, check=False).split("\n"):
        if not row:
            continue
        sha, parents, subject = row.split("\x1f", 2)
        lid = lead_id(subject)
        if lid and pat.fullmatch(lid) or (not lid and pat.search(subject)):
            start = (parents.split() or [None])[0]
            if start is None:
                return None
        else:
            break
    return start


def branch_finding(repo, base: str | None, start: str | None, branch: str, cfg: dict, task_known: bool) -> list[dict]:
    """The work does not start from the base branch: it sits on top of other unmerged commits."""
    if not base or start is None or not task_known or (branch and branch == base):
        return []
    if is_ancestor(repo, start, base):
        return []
    stacked = [r for r in git(repo, "log", "--format=%h %s", "%s..%s" % (base, start), check=False).split("\n") if r]
    cls = "block" if cfg.get("branch_check") == "block" else "warn"
    return [_finding("branch_base", cls, "", 0, start[:10], t("gate.branch", base, len(stacked), ", ".join(short(s, 40) for s in stacked[:3])),
                     t("gate.branch.fix", base), "branch")]


def import_findings(repo, files: list[dict], profile) -> list[dict]:
    out = []
    code = [f for f in files if not f["binary"] and f["status"] != "D" and f["kind"] in ("코드", "테스트") and f["add_lines"]]
    if not code:
        return out
    listed = tracked(repo) + [f["path"] for f in files if f["status"] == "A"]
    resolver = deps.Resolver(sorted(set(listed)), lambda p: file_at(repo, INDEX, p) or file_at(repo, WORKTREE, p))
    declared = None
    local = {p.split("/")[0].split(".")[0] for p in listed} | {os.path.splitext(os.path.basename(p))[0] for p in listed}
    check_inc = getattr(profile, "CHECK_INCLUDES", True) if profile is not None else True
    for f in code:
        lines = file_at(repo, f.get("rev", INDEX), f["path"]) or []
        for no, kind, spec in deps.extract(f["path"], lines):
            if no not in f["add_lines"] or kind in ("using", "jvm", "gdclass", "sysinclude"):
                continue
            if kind == "include" and not check_inc:
                continue
            status, _ = resolver.resolve(f["path"], kind, spec)
            if status == "repo":
                continue
            if status == "unresolved":
                if kind == "include" and _used_before(repo, '"%s"' % spec):
                    continue
                out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.file", spec)))
                continue
            if kind in ("py", "js", "go", "rsuse", "crate"):
                if declared is None:
                    declared = deps.declared_packages(listed, lambda p: file_at(repo, INDEX, p))
                if not deps.package_known(kind, spec, declared, local):
                    out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.pkg", spec)))
    return _merge_many(out)


def _used_before(repo, text: str) -> bool:
    return bool(git(repo, "grep", "-F", "-l", "-e", text, "HEAD", "--", check=False).strip()) if head(repo) else False


# ------------------------------------------------------------------ running the gate
def evaluate(repo, cfg: dict, *, info: dict | None = None, target: str | None = None, task_override: str | None = None,
             source: str = "cli") -> dict:
    """All findings for a commit about to be made (`info` from parse_command) or for commits already made (`target`)."""
    from . import anchor                                     # late: anchor imports gate for its own checks
    t0 = time.monotonic()
    def base_of():
        try:
            return default_base(repo, cfg.get("base"))[0], None
        except Timeout:
            raise
        except Fail as exc:                              # a `base` that does not exist must not switch every check off
            return default_base(repo, None)[0], str(exc)
    (base, no_base), top, branch, files_all = parallel(base_of, lambda: head(repo),
                                                 lambda: current_branch(repo), lambda: tracked(repo))
    profile = profiles.active(cfg, files_all)
    active = anchor.load_task(repo)
    active = active if active and active.get("status") == "active" else None
    wip_prefixes = [p for p in (cfg.get("wip_prefixes") or []) if p]
    range_titles: list = []
    if target:
        from .verdict import resolve_target
        tgt = resolve_target(repo, target, base, task_override)
        old, new = tgt["old"], tgt["new"]
        commits = [r for r in git(repo, "log", "--format=%H%x1f%s", ("%s..%s" % (old, new)) if old else new,
                                  *([] if old else ["-n", "1"])).split("\n") if r]
        title = commits[0].split("\x1f", 1)[1] if commits else ""
        message = "\n\n".join(message_of(repo, c.split("\x1f", 1)[0]) for c in commits)
        known = True
        task_id = tgt["task_id"] or lead_id(title)
        range_titles = [c.split("\x1f", 1)[1] for c in commits[1:]]
        files = read_diff(repo, old, new)
        task_files, task_old, task_new = files, old, new
        start = old
        what = tgt["how"]
        branch_of = ""
    else:
        info = info or {"all": False, "amend": False, "message": None, "message_known": False, "paths": [], "adds": []}
        old, files = commit_files(repo, info)
        new = INDEX
        message = info.get("message")
        if info.get("reuse"):
            message = message_of(repo, info["reuse"])
        elif info.get("fixup"):
            message = "fixup! " + (message_of(repo, info["fixup"]).split("\n")[0])
        known = bool(info.get("message_known"))
        title = (message or "").strip().split("\n")[0] if known else ""
        task_id = (active or {}).get("id") or (lead_id(title) if title else None) or \
            (lead_id(branch.rsplit("/", 1)[-1], branch=True) if branch not in ("", "HEAD") else None)
        start = task_start(repo, task_id, old, base, active)
        task_old = start
        task_new = old
        task_files = list(files)
        if start and old and start != old:
            earlier = {f["path"]: f for f in read_diff(repo, start, old)}
            for f in files:                  # the task so far plus this commit; only paths and added text are used
                if f["path"] in earlier:
                    both = list(earlier[f["path"]]["add_lines"].values()) + list(f["add_lines"].values())
                    earlier[f["path"]] = dict(f, add_lines={i: x for i, x in enumerate(both, 1)})
                else:
                    earlier[f["path"]] = f
            task_files = list(earlier.values())
        what = t("gate.what.commit", len(files))
        branch_of = branch
        if not files:                        # git would refuse the commit: nothing to say about it
            return {"findings": [], "what": what, "target": None, "title": title, "task": task_id, "task_sheet": None,
                    "wip": False, "message_known": known, "base": base, "files": 0, "elapsed": time.monotonic() - t0,
                    "mode": cfg.get("gate", "warn"), "source": source, "head": top, "profile": getattr(profile, "NAME", None)}
    wip = bool(title) and any(title.strip().lower().startswith(p.lower()) for p in wip_prefixes)
    task = None
    if task_id:
        mine = active if (active and target is None and id_regex(active["id"]).fullmatch(task_id)) else None
        task = dict(mine) if mine else {"id": task_id}
        sheet = find_task_text(repo, task["id"], (mine or {}).get("sheet_file"))
        if sheet:
            task["sheet_parsed"] = sheet
            task["sheet"] = "%s:%d" % (_rel(repo, sheet["path"]), sheet["line"])
    if target:
        names = {os.path.basename(x) for r in (new, old) if r for x in tracked(repo, r)}
    else:
        names = {os.path.basename(x) for x in files_all}

    texts = [f for f in files if not f["binary"] and f["kind"] in ("코드", "테스트")]
    wanted = [(f.get("rev", new), f["path"]) for f in texts if f["status"] != "D"]
    wanted += [(old, f["old_path"]) for f in texts if f["status"] != "A"]
    with blobs_read(repo, wanted):
        findings = []
        if no_base:
            findings.append(_finding("branch_base", "warn", "", 0, "", no_base, t("gate.base.fix"), "nobase"))
        findings += hygiene(repo, files, cfg, profile, new if target else INDEX)
        findings += weakened(repo, old, new, files, message, known)
        new_tests = []
        if task and task.get("sheet_parsed"):
            if target or task_old == old:
                new_tests = analyze_tests(repo, old, new, files)["new_tests"]
            else:
                by_name: dict = {}
                for o, n, fs in ((task_old, task_new, read_diff(repo, task_old, task_new) if task_old != task_new else []), (old, new, files)):
                    for nt in (analyze_tests(repo, o, n, fs)["new_tests"] if fs else []):
                        by_name[nt["name"]] = nt
                new_tests = list(by_name.values())
        findings += task_findings(repo, task, title, branch_of, files, task_files, new_tests, wip, range_titles, names)
        findings += branch_finding(repo, base, start, branch if not target else "", cfg, bool(task_id) or bool(target))
        findings += import_findings(repo, files, profile) if not target else import_findings_range(repo, old, new, files, profile)
        for extra in _extensions():
            try:
                findings += extra(repo, cfg, files=files, task=task, target=target, old=old, new=new, top=top, profile=profile)
            except Timeout:
                raise
            except Exception as exc:                         # one broken extension must not stop the gate
                findings.append(_finding(getattr(extra, "ITEM", "cochange_missing"), "warn", "", 0, "", "check failed: %s" % exc))
        findings.sort(key=lambda f: (CLASS_ORDER[f["cls"]], ITEMS.index(f["item"]), f["file"], f["line"]))
        return {"findings": findings, "what": what, "target": target, "title": title, "task": (task or {}).get("id"),
                "task_sheet": (task or {}).get("sheet"), "wip": wip, "message_known": known, "base": base, "files": len(files),
                "elapsed": time.monotonic() - t0, "mode": cfg.get("gate", "warn"), "source": source, "head": top,
                "profile": getattr(profile, "NAME", None)}


def import_findings_range(repo, old, new, files, profile) -> list[dict]:
    """For commits already made: imports added in the range that the new revision cannot resolve."""
    out = []
    code = [f for f in files if not f["binary"] and f["status"] != "D" and f["kind"] in ("코드", "테스트") and f["add_lines"]]
    if not code:
        return out
    listed = tracked(repo, new)
    resolver = deps.Resolver(listed, lambda p: file_at(repo, new, p))
    declared = None
    local = {p.split("/")[0].split(".")[0] for p in listed} | {os.path.splitext(os.path.basename(p))[0] for p in listed}
    check_inc = getattr(profile, "CHECK_INCLUDES", True) if profile is not None else True
    for f in code:
        for no, kind, spec in deps.extract(f["path"], file_at(repo, new, f["path"]) or []):
            if no not in f["add_lines"] or kind in ("using", "jvm", "gdclass", "sysinclude") or (kind == "include" and not check_inc):
                continue
            status, _ = resolver.resolve(f["path"], kind, spec)
            if status == "unresolved":
                if kind == "include" and old and git(repo, "grep", "-F", "-l", "-e", '"%s"' % spec, old, "--", check=False).strip():
                    continue
                out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.file", spec)))
            elif status == "external" and kind in ("py", "js", "go", "rsuse", "crate"):
                if declared is None:
                    declared = deps.declared_packages(listed, lambda p: file_at(repo, new, p))
                if not deps.package_known(kind, spec, declared, local):
                    out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.pkg", spec)))
    return _merge_many(out)


_EXTRA: list = []


def register_check(fn) -> None:
    """Checks that other parts of the kit add (verification records, plans, files that change together)."""
    if fn not in _EXTRA:
        _EXTRA.append(fn)


def _extensions() -> list:
    for name in ("verify", "plan", "repomap", "deltypes"):
        try:
            __import__(__package__ + "." + name)
        except ImportError:
            pass
    return list(_EXTRA)


def _rel(repo, path) -> str:
    try:
        return os.path.relpath(str(path), str(repo)).replace("\\", "/")
    except ValueError:
        return str(path)


# ------------------------------------------------------------------ what to do with the findings
def decide(repo, result: dict, record: bool = True) -> dict:
    """-> {action: None | block | approve, message, warnings}. Applies the mode and the third-time rule."""
    mode = result["mode"]
    findings = result["findings"]
    path = state_dir(repo, make=mode == "block" and record) / "gate_blocks.json"
    counts = {k: n for k, n in (read_json(path) or {}).items() if isinstance(n, int)}
    action, lines = None, []
    if mode == "block":
        blocks = [f for f in findings if f["cls"] == "block"]
        for f in blocks:
            if counts.get(f["key"], 0) >= 2:
                f["cls"], f["note"] = "approve", t("gate.third")
        if any(f["cls"] == "block" for f in findings):
            action = "block"
        elif any(f["cls"] == "approve" for f in findings):
            action = "approve"
        if record:
            for f in findings:
                if f["cls"] == "block":
                    counts[f["key"]] = counts.get(f["key"], 0) + 1
            keys = {f["key"] for f in findings}
            counts = {k: v for k, v in counts.items() if k in keys}
            try:
                path.write_text(json.dumps(counts), encoding="utf-8")
            except OSError:
                pass
    text = render(result, short_form=True)
    return {"action": action, "message": text, "findings": findings}


def render(result: dict, short_form: bool = False) -> str:
    L = []
    mode = result["mode"]
    head_line = t("gate.head", result.get("target") or result["what"], mode)
    if result.get("task"):
        head_line += t("gate.head.task", result["task"], result.get("task_sheet") or t("gate.nosheet"))
    L.append(head_line)
    if not result["findings"]:
        L.append(t("gate.clean"))
        return "\n".join(L)
    for f in result["findings"]:
        cls = f["cls"]
        eff = cls if mode == "block" else "warn"
        label = t("cls." + cls) + ("" if eff == cls else t("gate.as_warn"))
        where = ("%s:%d" % (f["file"], f["line"]) if f["line"] else f["file"]) if f["file"] else ""
        row = "- %s [%s] %s" % (label, t("item." + f["item"]), f["detail"])
        if where:
            row += " (%s%s)" % (where, " >> " + f["text"] if f["text"] and f["line"] else "")
        elif f["text"]:
            row += " (%s)" % f["text"]
        L.append(row)
        if f.get("note"):
            L.append("    " + f["note"])
        if f["fix"] and (cls != "warn" or not short_form):
            L.append("    " + t("gate.fix") + f["fix"])
    n = {c: sum(1 for f in result["findings"] if f["cls"] == c) for c in ("block", "approve", "warn")}
    L.append(t("gate.sum", n["block"], n["approve"], n["warn"]) + ("" if mode == "block" else t("gate.sum.warnmode", mode)))
    return "\n".join(L)


def log(repo, result: dict, action: str | None, extra: dict | None = None) -> None:
    row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "source": result.get("source"), "mode": result["mode"],
           "head": (result.get("head") or "")[:12], "target": result.get("target"), "title": short(result.get("title") or "", 80),
           "task": result.get("task"), "elapsed_ms": int(result.get("elapsed", 0) * 1000), "action": action,
           "findings": [{"item": f["item"], "cls": f["cls"], "file": f["file"], "line": f["line"]} for f in result["findings"]]}
    if extra:
        row.update(extra)
    try:
        with open(str(state_dir(repo) / "gate.log"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def run_budgeted(fn, budget: float):
    """Runs fn() in a worker thread with git calls bounded by the budget. -> (result, None) or (None, reason)."""
    import threading
    box: dict = {}

    def work():
        set_deadline(time.monotonic() + budget)
        try:
            box["value"] = fn()
        except Timeout as exc:
            box["error"] = "timeout: %s" % exc
        except Exception as exc:                          # the hook must never fail the user's work
            box["error"] = "%s: %s" % (type(exc).__name__, exc)
        finally:
            set_deadline(None)
    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(budget + 0.5)
    if th.is_alive():
        return None, "timeout"
    return box.get("value"), box.get("error")


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("gate", help="check a commit before it is made, or commits already made")
    p.add_argument("--range", dest="target", help="commits already made: task ID, commit, branch or A..B")
    p.add_argument("--task", help="task ID, when --range is a commit, a branch or a range")
    p.add_argument("--command", help="the shell command that would make the commit (as the hook sees it)")
    p.add_argument("-m", "--message", help="commit message, for checking staged changes without --command")
    p.add_argument("-a", "--all", action="store_true", help="as `git commit -a`: all changes to tracked files")
    p.add_argument("--mode", choices=("off", "warn", "block"), help="instead of the `gate` setting")
    p.add_argument("--json", action="store_true", help="findings as JSON")
    p.add_argument("--repo", default=".", help="any folder inside the repository")


def run(args) -> int:
    from .gitio import find_repo
    repo = find_repo(args.repo)
    cfg = config.load(repo)
    if args.mode:
        cfg["gate"] = args.mode
    if cfg.get("gate") == "off":
        say(t("gate.off"))
        return 0
    if args.target:
        result = evaluate(repo, cfg, target=args.target, task_override=args.task)
    else:
        if args.command:
            info = parse_command(args.command, str(repo) if args.repo == "." else os.path.abspath(args.repo), git_aliases)
            if info is None:
                say(t("gate.nocommit"))
                return 0
        else:
            info = {"cwd": str(repo), "all": args.all, "amend": False, "message": args.message,
                    "message_known": args.message is not None, "paths": [], "adds": []}
        result = evaluate(repo, cfg, info=info)
    if args.json:
        say(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    else:
        say(render(result))
    classes = {f["cls"] for f in result["findings"]}
    log(repo, result, None, {"cli": True})
    if cfg.get("gate") != "block":
        return 0
    return 1 if "block" in classes else 3 if "approve" in classes else 0


__all__ = ["evaluate", "decide", "render", "parse_command", "mentions_commit", "run_budgeted", "register_check", "log",
           "kit_home", "Fail"]
