"""Citations `file:line >> quoted text`: finding the file and checking that the quote is on that line."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import NamedTuple

from . import folder
from .gitio import WORKTREE, file_at, git
from .msg import tr
from .util import norm, read_file

# "/Users/Shared/Epic Games/x.cpp": spaces are read right behind a quote mark or in a usual top folder; "/Game/BP_Hero and a.h:3" is two things
_UNIX = r"(?:(?<=[`\"'])/(?=[\w.@+-])|/(?:home|Users|opt|mnt|media|usr|srv|root|tmp|var|private|data|workspaces?|Applications|Volumes)/)[^:*?\"<>|\n`]{1,300}?"
CITE_RE = re.compile(
    r"(?<![\w/\\:.])(?P<old>(?:이전|old):)?"
    r"(?P<path>(?:[A-Za-z]:[\\/][^:*?\"<>|\n]+?|" + _UNIX + r"|[\w./\\+@-]+)(?:\.[A-Za-z0-9]{1,8}|Makefile|Dockerfile|Jenkinsfile))"
    r":(?P<line>\d+)(?:-(?P<end>\d+))?(?:[`*\s]*>>\s*(?P<quote>.+))?")

_JOIN = re.compile(r"(?:\s+(?:와|과|및|그리고|또는|and|or)|\s*[,;/|·]|[`*\s]+)+$")


class Cite(NamedTuple):
    old: bool                              # "이전:": as it was before the change
    path: str
    line: int
    end: int
    quotes: tuple                          # the ways to read the quote, the closest first; () without one


def cites(text: str) -> list:
    """Every citation of a text. A quote in backticks ends at the closing one and several can stand on a line. Code can
    hold backticks itself, so the rest of the line is kept as a second way to read the quote: one of them has to fit."""
    out, at = [], 0
    while True:
        m = CITE_RE.search(text, at)
        if not m:
            return out
        quote = m.group("quote")
        if quote is None:
            if not (out and out[-1].quotes and "\n" not in text[at:m.start()]):    # behind a quote on the same line: a remark
                out.append(Cite(bool(m.group("old")), m.group("path"), int(m.group("line")), int(m.group("end") or m.group("line")), ()))
            at = m.end()
            continue
        start = m.start("quote")
        own = re.match(r"`+", quote)
        before = re.search(r"`+$", text[max(0, m.start() - 4):m.start()])
        fence = own.group(0) if own else before.group(0) if before and "`" not in text[m.end("line"):start] else ""
        skip = len(fence) if own else 0
        close = re.search(r"(?<!\x60)" + fence + r"(?!\x60)", quote[skip:]) if fence else None
        if close:
            short, at = quote[skip:skip + close.start()], start + skip + close.end()
        else:                                              # no backticks: up to the next citation that has a quote
            following = next((n for n in CITE_RE.finditer(quote) if n.group("quote")), None)
            short, at = (_JOIN.sub("", quote[:following.start()]), start + following.start()) if following else (quote, m.end())
        out.append(Cite(bool(m.group("old")), m.group("path"), int(m.group("line")), int(m.group("end") or m.group("line")),
                        tuple(dict.fromkeys((short, quote)))))


def resolve_cite(repo: Path, revision: str | None, path: str, cache: dict):
    """The lines of a cited file as it is in `revision` -> (lines, where it was found) or (None, why not)."""
    path = path.strip().replace("\\", "/")
    if re.match(r"[A-Za-z]:/|/", path):
        if not Path(path).is_file():
            return None, tr("파일이 없다")
        return read_file(Path(path)), path
    path = re.sub(r"^\./", "", path)
    if revision and revision not in cache:
        cache[revision] = folder.files(repo) if revision == WORKTREE else \
            git(repo, "ls-tree", "-r", "--name-only", revision, check=False).split("\n")
    tree = cache.get(revision, [])
    hits = ([t for t in tree if t == path] or [t for t in tree if t.endswith("/" + path)]
            or [t for t in tree if os.path.basename(t) == os.path.basename(path)])
    if len(hits) == 1:
        return file_at(repo, revision, hits[0]), hits[0]
    if len(hits) > 1:
        return None, tr("같은 이름의 파일이 여러 개다 (%s). 경로를 더 적는다") % ", ".join(hits[:3])
    if (repo / path).is_file():              # not tracked by git: a log or a document, for example
        return read_file(repo / path), path
    return None, tr("이 폴더에 이 파일이 없다") if revision == WORKTREE else tr("그 커밋에 이 파일이 없다")


def check_cite(repo: Path, saved: dict, c: Cite, cache: dict) -> tuple[bool, str]:
    revision = saved["old"] if c.old else saved["new"]
    label = "%s%s:%s" % (tr("이전:") if c.old else "", c.path, c.line)
    lines, where = resolve_cite(repo, revision, c.path, cache)
    if lines is None:
        return False, "%s: %s" % (label, where)
    if c.line < 1 or c.end > len(lines) or c.end < c.line:
        return False, tr("%s: 줄 번호가 파일 길이(%d줄)를 벗어난다") % (label, len(lines))
    if not c.quotes:
        return False, tr("%s: 인용이 없다. 뒤에 `>> 그 줄의 내용`을 붙인다") % label
    whys = []
    for quote in c.quotes:
        why = _misquoted(lines, c, quote, label)
        if why is None:
            return True, label
        whys.append(why)
    return False, whys[0]


def _misquoted(lines: list, c: Cite, quote: str, label: str) -> str | None:
    """Why the quote is not what the cited lines say, None when it is."""
    probe = max((norm(p).strip("`\"' ") for p in re.split(r"\.\.\.|…", quote)), key=len)
    if sum(2 if ord(ch) > 0x2E7F else 1 for ch in probe) < 6:      # a Korean, Japanese or Chinese character counts as two
        return tr("%s: 인용이 너무 짧다 (영문 6자, 한글 3자 이상)") % label
    if probe in norm(" ".join(lines[max(0, c.line - 4): c.end + 3])):
        return None
    for i in range(len(lines)):
        if probe in norm(" ".join(lines[i: i + 3])):
            return tr("%s: 인용한 내용은 이 줄 근처에 없고 %d줄 근처에 있다") % (label, i + 1)
    return tr("%s: 인용한 내용이 이 파일에 없다") % label
