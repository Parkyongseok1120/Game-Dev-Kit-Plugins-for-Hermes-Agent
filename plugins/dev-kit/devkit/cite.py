"""Citations `file:line >> quoted text`: finding the file and checking that the quote is on that line."""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import folder
from .gitio import WORKTREE, file_at, git
from .msg import tr
from .util import norm, read_file

CITE_RE = re.compile(
    r"(?<![\w/\\:.])(?P<old>(?:이전|old):)?"
    r"(?P<path>(?:[A-Za-z]:[\\/][^:*?\"<>|\n]+?|[\w./\\+@-]+)(?:\.[A-Za-z0-9]{1,8}|Makefile|Dockerfile|Jenkinsfile))"
    r":(?P<line>\d+)(?:-(?P<end>\d+))?(?:[`*\s]*>>\s*(?P<quote>.+))?")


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


def check_cite(repo: Path, saved: dict, m, cache: dict) -> tuple[bool, str]:
    revision = saved["old"] if m.group("old") else saved["new"]
    label = "%s%s:%s" % (tr("이전:") if m.group("old") else "", m.group("path"), m.group("line"))
    lines, where = resolve_cite(repo, revision, m.group("path"), cache)
    if lines is None:
        return False, "%s: %s" % (label, where)
    first, last = int(m.group("line")), int(m.group("end") or m.group("line"))
    if first < 1 or last > len(lines) or last < first:
        return False, tr("%s: 줄 번호가 파일 길이(%d줄)를 벗어난다") % (label, len(lines))
    if not m.group("quote"):
        return False, tr("%s: 인용이 없다. 뒤에 `>> 그 줄의 내용`을 붙인다") % label
    probe = max((norm(p).strip("`\"' ") for p in re.split(r"\.\.\.|…", m.group("quote"))), key=len)
    if sum(2 if ord(ch) > 0x2E7F else 1 for ch in probe) < 6:      # a Korean, Japanese or Chinese character counts as two
        return False, tr("%s: 인용이 너무 짧다 (영문 6자, 한글 3자 이상)") % label
    if probe in norm(" ".join(lines[max(0, first - 4): last + 3])):
        return True, label
    for i in range(len(lines)):
        if probe in norm(" ".join(lines[i: i + 3])):
            return False, tr("%s: 인용한 내용은 이 줄 근처에 없고 %d줄 근처에 있다") % (label, i + 1)
    return False, tr("%s: 인용한 내용이 이 파일에 없다") % label
