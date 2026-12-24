"""The final answer's `file:line` citations against the files as they are now (transform_llm_output).

A review that is only written in the chat never goes through `review check`, so nothing notices a line number that was
copied from a joined terminal output or a saved log. This looks at the answer itself. It reports only what is certain
enough to be worth a line: a number past the end of the file, a path that is not in the repository, and a cited place
where none of the names written next to it can be found although the file has them elsewhere."""
from __future__ import annotations

import os
import re
from pathlib import Path

from . import config, folder
from .gitio import git
from .msg import t
from .util import Fail, read_file

NUMS = r"\d+(?:\s*[-~–]\s*\d+)?(?:\s*,\s*:?\d+(?:\s*[-~–]\s*\d+)?)*"
CITE = re.compile(
    r"(?<![\w/\\:.@-])(?P<path>(?:[A-Za-z]:[\\/])?[\w./\\+@-]*[\w+-]\.[A-Za-z]\w{0,7}):(?P<nums>" + NUMS + r")(?![\w.:])"
    r"|(?<=`):(?P<more>" + NUMS + r")(?=`)")
FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.S | re.M)
FILE = re.compile(r"(?<![\w./\\+@-])[\w./\\+@-]+\.(?:cpp|cc|cxx|hpp|h|c|cs|py|gd|js|ts|tsx|ini|json|uasset|umap)\b", re.A | re.I)
NAME = re.compile(r"(?<![\w./\\:-])(?:[A-Za-z_]\w*(?:::|\.|->))*([A-Za-z_]\w{4,})(?![\w/\\]|\.[a-z]{1,4}\b)", re.A)
SENTENCE = re.compile(r"(?<=[\w)`*])[.!?。](?=\s|$)|[;|]|\*\*")      # a name in another sentence belongs to something else
NEAR = 8                # lines around the cited ones that still count as "there"
BODY = 120              # lines below a function's first line that still count as its body
MAX_NAMES = 3           # names taken from each side of a citation, the closest ones
COMMON = 6              # a name on more lines than this says nothing about one place
MAX_SHOWN = 8
REACH = 400             # letters on each side of a citation that are read for names (keeps odd input linear)
MIN_CITES = 3           # fewer than this is an ordinary answer, not a review


def _ranges(text: str) -> list:
    out = []
    for part in text.split(","):
        n = [int(x) for x in re.findall(r"\d+", part)]
        if n:
            out.append((n[0], n[1] if len(n) > 1 else n[0]))
    return out


def _names(line: str, m, lo: int, hi: int, path: str) -> list:
    """Code names that the answer puts next to this citation, in the same sentence."""
    before, after = line[lo:m.start()], line[m.end():hi]
    if len(before) > REACH:                           # cut at a space, so that half a name is never looked up
        before = before[-REACH:].partition(" ")[2]
    if len(after) > REACH:
        after = after[:REACH].rpartition(" ")[0]
    before, after = SENTENCE.split(before)[-1], SENTENCE.split(after)[0]
    if before.rstrip("` *").endswith("("):            # X (file:line), Y ...: what follows belongs to something else
        after = ""
    stem = re.split(r"[/\\]", path)[-1].rsplit(".", 1)[0].lower()
    out = []
    for text, words in ((before, lambda x: x[-MAX_NAMES:]), (after, lambda x: x[:MAX_NAMES])):
        text = re.sub(r"[/\\]", " ", FILE.sub(" ", text))
        near = [w for w in (x.group(1) for x in NAME.finditer(text))
                if re.search(r"[a-z][A-Z]|_|[A-Z]{2}[a-z]", w)
                and w.lower() not in (stem, "u" + stem, "a" + stem, "f" + stem, "s" + stem)]
        out += [w for w in words(near) if w not in out]
    return out


def citations(answer: str) -> list:
    """-> [{path, ranges, label, names}] in order; fenced blocks (logs, diffs, compiler output) are left out."""
    text = FENCE.sub(lambda m: "\n" * m.group(0).count("\n"), answer)
    out = []
    for line in text.split("\n"):
        found, last, wide = list(CITE.finditer(line)), None, ""
        for i, m in enumerate(found):
            if m.group("path"):
                last = m.group("path")
                wide = line[max(0, m.start() - 200):m.start()].rpartition("`")      # `My Folder/a b.cpp:3`
                wide = wide[2] + last if wide[1] and " " in wide[2] and m.end() < len(line) and line[m.end()] == "`" else ""
            elif last is None:
                continue
            nums = m.group("nums") or m.group("more")
            names = _names(line, m, found[i - 1].end() if i else 0,
                           found[i + 1].start() if i + 1 < len(found) else len(line), last)
            out.append({"path": last, "wide": wide, "ranges": _ranges(nums), "names": names,
                        "label": "%s:%s" % (last, re.sub(r"\s", "", nums))})
    return out


def _tree(repo: Path) -> list:
    if folder.is_plain(repo):
        return folder.files(repo)
    text = git(repo, "ls-files", "-co", "--exclude-standard", check=False)
    return [x for x in dict.fromkeys(text.split("\n")) if x]


def _index(tree: list) -> dict:
    by: dict = {}
    for f in tree:
        by.setdefault(os.path.basename(f).lower(), []).append(f)
    return by


def _hits(repo: Path, by: dict, path: str) -> list:
    p = re.sub(r"^\./", "", path.replace("\\", "/"))
    root = str(repo).replace("\\", "/").rstrip("/") + "/"
    if p.lower().startswith(root.lower()):
        p = p[len(root):]
    same = by.get(os.path.basename(p).lower(), [])
    low = p.lower()
    return [f for f in same if f.lower() == low] or [f for f in same if f.lower().endswith("/" + low)] or (
        same if "/" not in p else [])


def pick_repo(folders: list, cites: list):
    """The repository (or project folder) the answer talks about: of the folders seen in this turn, the one that has most cited files.
    The session folder alone is not enough: a desktop chat often runs in the home folder."""
    best, seen = (0, None, None), set()
    for i, given in enumerate(folders):
        low = str(given).replace("\\", "/").rstrip("/").lower() + "/"
        if any(low.startswith(r.replace("\\", "/").rstrip("/") + "/") for r in seen):
            continue                          # inside a repository already looked at
        try:
            repo = folder.find_root(given, marked=i > 0)       # the first one is the session's own folder
        except Fail:
            continue
        if str(repo).lower() in seen:
            continue
        seen.add(str(repo).lower())
        by = _index(_tree(repo))
        n = sum(1 for p in {c["path"] for c in cites} if _hits(repo, by, p))
        if n > best[0]:
            best = (n, repo, by)
    return best[1], best[2]


def _there(lines: list, name: str, at: int, first: int, last: int) -> bool:
    if first - NEAR <= at <= last + NEAR:
        return True
    text = lines[at - 1].rstrip()             # the cited lines are in the body of the function with this name
    return 0 < first - at <= BODY and name + "(" in text and not text.endswith((";", ","))


def check(repo: Path, by: dict, cites: list) -> tuple:
    """-> (number of citations compared, [(label, what is wrong)])"""
    cache: dict = {}
    bad, seen, compared = [], set(), 0
    tops = {f.split("/", 1)[0] for fs in by.values() for f in fs if "/" in f}

    def lines_of(f):
        if f not in cache:
            try:
                cache[f] = read_file(repo / f)
            except OSError:
                cache[f] = None
        return cache[f]

    for c in cites:
        files = [f for f in (c["wide"] and _hits(repo, by, c["wide"])) or _hits(repo, by, c["path"]) if lines_of(f) is not None]
        if not files:
            p = c["path"].replace("\\", "/")
            if "/" in p and p.split("/", 1)[0] in tops and not (repo / p).is_file():    # claims to be in this repository
                compared += 1
                if c["label"] not in seen:
                    seen.add(c["label"])
                    bad.append((c["label"], t("answer.nofile")))
            continue
        compared += 1
        if c["label"] in seen:
            continue
        # one past the end is allowed: some readers count the empty line after the last newline
        length = max(len(cache[f]) for f in files)
        if any(b > length + 1 or a < 1 for a, b in c["ranges"]):
            seen.add(c["label"])
            bad.append((c["label"], t("answer.range", length)))
            continue
        if len(files) != 1:
            continue
        lines, elsewhere, here = cache[files[0]], [], False
        for name in c["names"]:
            at = [i for i, x in enumerate(lines, 1) if name in x]
            if len(at) > COMMON or any(_there(lines, name, i, a, b) for a, b in c["ranges"] for i in at):
                here = True                   # it is there, or the name is too common to tell
                break
            if at:
                elsewhere.append((name, at))
        if elsewhere and not here:
            seen.add(c["label"])
            bad.append((c["label"], t("answer.moved", ", ".join(
                t("answer.at", n, ", ".join(map(str, at))) for n, at in elsewhere[:3]))))
    return compared, bad


def note(answer: str, folders: list, skill: bool = False, checked: str = "") -> str | None:
    """The text to put under the answer, or None. skill: code-review was opened in this turn; checked: "" (review check
    was not run), "failed" or "passed"."""
    cites = citations(answer)
    compared, bad = 0, []
    if len(cites) >= MIN_CITES:
        repo, by = pick_repo(folders, cites)
        if repo is not None:
            if config.load(repo).get("answer_check") in ("off", False):
                return None
            compared, bad = check(repo, by, cites)
    parts = []
    if bad:
        parts.append(t("answer.head", compared, len(bad)))
        parts += ["- `%s`: %s" % b for b in bad[:MAX_SHOWN]]
        if len(bad) > MAX_SHOWN:
            parts.append(t("answer.more", len(bad) - MAX_SHOWN))
    if skill and checked != "passed" and (len(cites) >= MIN_CITES or len(answer) >= 1500):
        if parts:
            parts.append("")
        parts.append(t("answer.failed" if checked == "failed" else "answer.unchecked"))
        if compared and not bad:
            parts.append(t("answer.fine", compared))
    return "\n".join(parts) or None
