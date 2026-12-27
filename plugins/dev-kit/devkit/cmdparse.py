"""Shell and git commit command parser extracted from gate.py (Steps, parse_command, alias detection)."""
from __future__ import annotations

import os
import re

from .gitio import find_repo
from .util import Fail, decode, native_path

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


