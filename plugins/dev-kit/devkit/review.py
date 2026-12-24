"""G. Code review of existing code (not of one change): a report skeleton made from facts, and a check of what the
model wrote. The companion of `report` (which judges a commit against its task).

    python -m devkit review new [<folder or file>]   the skeleton, in the kit's state folder; default: the whole repository
    python -m devkit review check <file>

The check re-reads every quoted line, and enforces what a reviewer most often skips:
  - a bug marked `확실` names its input and its wrong result, and has evidence that was found on the line it cites
  - a claim that something is unused, never called or never referenced carries `[refs Name]` (or `[state Name]`),
    and that tool was really run for that name (its record exists)
  - a bug the review itself lists under "not confirmed" (section 5) is not marked `확실`
  - the first section says what blocked the review (or `없음`), so broken tooling is reported, not worked around
The form is made in the language in use (Korean or English); the check reads either: 확실 = certain, 가능성 있음 = possible,
추측 = guess, 없음 = none, and the field names 확신도 / 입력 / 결과 / 증거 = Confidence / Input / Result / Evidence.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter
from pathlib import Path

from . import config, folder, refs, repomap
from .cite import CITE_RE, check_cite
from .en import inside
from .gitio import WORKTREE, current_branch, git, head, state_dir
from .msg import lang, names as in_language, t, tr
from .util import Fail, decode, native_path, say, short

BEGIN, END = "<!-- dev-kit review facts begin", "<!-- dev-kit review facts end -->"
CONFIDENCE = ("확실", "가능성 있음", "추측")
SECTIONS = ("0. 막힌 것", "1. 버그", "2. 위험", "3. 정리 거리", "4. 확인 후 문제 아님", "5. 확인하지 못한 것", "6. 도구 기록")
SECTIONS_EN = ("0. Blocked", "1. Bugs", "2. Risks", "3. Cleanup", "4. Checked, not a problem", "5. Not confirmed", "6. Tool records")
FIELDS = {"확신도": "확신도|confidence", "입력": "입력|input", "결과": "결과|result"}
UNTOUCHED = {"입력": ("어떤 상황", "in which situation"), "결과": ("지금 무엇이", "what happens now")}     # the skeleton's own text
ITEM = re.compile(r"#{2,4}\s+([BRDN]\d+)\b[.:]?\s*(.*)")
TOOL_TOKEN = re.compile(r"\[(refs|state)\s+([^\]\s]+)\]")
NEGATIVE = re.compile(
    r"(?:호출|참조|사용|구독|읽|불리|쓰이|쓰는|부르는|등록|연결)[^.\n]{0,12}?(?:없|않|전무|0\s*건|0\s*곳|0건|0곳)|"
    r"(?:dead|unused|unreferenced|orphan)\b|never\s+(?:called|used|read|invoked|referenced)|no\s+(?:callers?|references?|users?)\b|"
    r"(?:not|n't)\s+(?:ever\s+)?(?:called|used|read|invoked|referenced)\b|"
    r"(?:nothing|nobody|no\s+one|no\s+code)\s+(?:ever\s+)?(?:calls|uses|reads|invokes|references)\b|"
    r"(?:한\s*번도|아무도|어디에도|어디서도)[^.\n]{0,16}?(?:않|없)", re.I)
BUG_ID = re.compile(r"(?<![A-Za-z0-9])B(\d+)(?!\d)")          # not \b: "B11과" has no word boundary after the number
PLACEHOLDER = re.compile(r"<[^<>\n]{2,60}>")


def reviews_dir(repo: Path, make: bool = False) -> Path:
    return state_dir(repo, make=make) / "reviews"


def _digest(text: str) -> str:
    return hashlib.sha1(text.strip().replace("\r\n", "\n").encode("utf-8")).hexdigest()[:12]


def facts(repo: Path, cfg: dict, target: str | None) -> dict:
    rel = folder.rel(repo, target)
    if rel and (os.path.isabs(rel) or not (repo / rel).exists()):
        raise Fail(t("review.nopath", target))
    data = repomap.load(repo, cfg)
    files = [f for f in data["files"] if not rel or f == rel or f.startswith(rel + "/")]
    langs = Counter(repomap.language(f) for f in files if repomap.language(f))
    plain = folder.is_plain(repo)
    dirty = [] if plain else [x for x in git(repo, "status", "--porcelain", "-uall").split("\n") if x.strip()]
    untracked = sum(1 for x in dirty if x.startswith("??"))
    where = rel or "(" + t("review.whole") + ")"
    L = [t("review.f.folder", where, repo) if plain else
         t("review.f.target", where, (head(repo) or "-")[:10], current_branch(repo) or "-"),
         folder.status_line(repo) if plain else
         t("review.f.tree", len(dirty) - untracked, untracked) if dirty else t("review.f.clean"),
         t("review.f.files", sum(langs.values()), len(files), ", ".join("%s %d" % (in_language(k), n) for k, n in langs.most_common(6)))]
    def _lines(f):
        info = data["files"].get(f) if isinstance(data.get("files"), dict) else None
        return int(info.get("lines") or 0) if isinstance(info, dict) else 0
    big = sorted((_lines(f), f) for f in files if repomap.language(f))[-8:]
    if big and big[-1][0]:
        L.append(t("review.f.big", ", ".join("%s (%d)" % (os.path.basename(f), n) for n, f in reversed(big) if n)))
    defs = sum(len(v) for f, v in data["defs"].items() if f in set(files))
    L.append(t("review.f.defs", defs))
    return {"target": rel, "lines": L, "rev": data["rev"]}


def skeleton(f: dict) -> str:
    body = "\n".join(f["lines"])
    label = f["target"] or t("review.whole")
    return (FORM_EN if lang() == "en" else FORM_KO).format(label=label, begin=BEGIN, sha=_digest(body), body=body, end=END)


FORM_KO = """# 코드 검토: {label}

{begin} sha1:{sha} -->
{body}
{end}

판정 낱말: 버그의 확신도는 `확실`, `가능성 있음`, `추측` 중 하나. 증거는 한 줄에 하나씩 `파일:줄 >> 그 줄에서 그대로 베낀 내용`.
"없다, 호출되지 않는다, 쓰이지 않는다"는 주장에는 `[refs 이름]`(또는 `[state 이름]`)을 붙인다. 그 도구를 실제로 돌린 기록이 있어야 통과한다.
버그는 "어떤 입력에서 틀린 결과가 나오는 것"이다. 증상이 아직 없으면 2절, 동작은 맞고 구조만 고칠 것이면 3절에 쓴다.

## 0. 막힌 것
(git이 깨졌다, 빌드할 수 없다, 에셋을 읽을 수 없다 같은 것. 없으면 `없음`)

## 1. 버그
(없으면 `없음`. 있으면 B1, B2, ... 아래 형식 그대로)

### B1. 한 줄 요약
- 확신도:
- 입력: 어떤 상황·입력에서
- 결과: 지금 무엇이 되고 → 무엇이 되어야 하는가
- 증거:

## 2. 위험 (지금은 증상 없음)
(R1, R2, ... 각 항목에 `- 증거:` 한 줄 이상)

## 3. 정리 거리 (동작은 맞음)
(D1, D2, ... 각 항목에 `- 증거:` 한 줄 이상. 고칠 때 얻는 것을 한 줄로)

## 4. 확인 후 문제 아님
(N1, N2, ... 의심했다가 아닌 것으로 확인한 것. 무엇을 보고 그렇게 판단했는지 `- 증거:`)

## 5. 확인하지 못한 것
(무엇이 있으면 확인되는지 같이 적는다. 없으면 `없음`)

## 6. 도구 기록
(돌린 `refs`, `state` 명령과 그 결론 줄을 붙인다)
"""

FORM_EN = """# Code review: {label}

{begin} sha1:{sha} -->
{body}
{end}

Words: the confidence of a bug is one of `certain`, `possible`, `guess`. Evidence, one per line: `file:line >> text copied from that line`.
A claim that something does not exist, is never called or is unused carries `[refs Name]` (or `[state Name]`). It passes only when that tool was really run.
A bug is "some input gives a wrong result". No symptom yet: section 2. Works, but the structure should change: section 3.

## 0. Blocked
(git is broken, the project does not build, assets cannot be read, and so on. `none` if nothing)

## 1. Bugs
(`none` if there are none. Otherwise B1, B2, ... exactly in the form below)

### B1. one-line summary
- Confidence:
- Input: in which situation, with which input
- Result: what happens now → what should happen
- Evidence:

## 2. Risks (no symptom now)
(R1, R2, ... at least one `- Evidence:` line each)

## 3. Cleanup (works as it is)
(D1, D2, ... at least one `- Evidence:` line each, and one line on what the change would gain)

## 4. Checked, not a problem
(N1, N2, ... suspected and found to be fine. What you looked at to decide so: `- Evidence:`)

## 5. Not confirmed
(also say what would confirm it. `none` if nothing)

## 6. Tool records
(paste the `refs` and `state` commands you ran with their conclusion lines)
"""


def make(repo: Path, cfg: dict, target: str | None) -> Path:
    f = facts(repo, cfg, target)
    d = reviews_dir(repo, make=True)
    d.mkdir(parents=True, exist_ok=True)
    label = re.sub(r"[^\w.-]+", "-", f["target"] or "repo").strip("-")[:40] or "repo"
    base, n = "%s-%s" % (label, time.strftime("%Y%m%d-%H%M%S")), 1
    while True:
        path = d / ("%s%s.review.md" % (base, "-%d" % n if n > 1 else ""))
        try:                                       # "x": two chats may start a review of one project in the same second
            with open(str(path), "x", encoding="utf-8", newline="\n") as fh:
                fh.write(skeleton(f))
            break
        except FileExistsError:
            n += 1
    path.with_suffix(".json").write_text(json.dumps({"target": f["target"], "rev": f["rev"]}), encoding="utf-8")
    return path


def _blocks(text: str) -> tuple:
    """-> ({section title: lines}, {item id: {"title", "lines", "section"}})"""
    sections: dict = {}
    items: dict = {}
    sec, cur = None, None
    for line in text.split("\n"):
        h2 = re.match(r"##\s+(\d\.\s.*)", line)
        if h2:
            sec, cur = h2.group(1).strip(), None
            sections.setdefault(sec, [])
            continue
        it = ITEM.match(line)
        if it:
            cur = it.group(1)
            items[cur] = {"title": it.group(2).strip(), "lines": [], "section": sec}
            continue
        if cur:
            items[cur]["lines"].append(line)
        elif sec:
            sections[sec].append(line)
    return sections, items


def _field(body: str, name: str) -> str:
    m = re.search(r"(?i)-[ \t]*(?:%s)[ \t]*:[ \t]*(.*)" % FIELDS[name], body)
    return (m.group(1) if m else "").strip(" `*")


def _changed_since(repo: Path, rec: dict) -> str:
    """A file the record is about that was saved after the tool ran -> its name, else ""."""
    names = list(rec.get("def_files") or []) + [p.get("path", "") for k in ("code", "inside") for p in rec.get(k) or [] if isinstance(p, dict)]
    names += [g.get("path", "") for g in rec.get("groups") or [] if isinstance(g, dict)] + list(rec.get("outside") or [])
    for name in dict.fromkeys(n for n in names if n):
        try:
            if (repo / name).stat().st_mtime > float(rec.get("saved") or 0) + 1:
                return name
        except OSError:
            return name                              # deleted or renamed since
    return ""


def _contrary(kind: str, rec: dict, text: str) -> str:
    """Where the tool did find a use, when the item says there is none and mentions none of these places. -> "" when they agree."""
    if kind == "state":
        if not re.search(r"읽|참조|사용|쓰이|쓰는|unused|unreferenced|dead|read|used|references?", text, re.I):
            return ""
        places = [(g["path"], n) for g in rec.get("groups") or [] if g.get("reads") for n in (g.get("lines") or [])[:3]]
    elif rec.get("mode") == "path":
        places = [(p, r["line"]) for p, rows in (rec.get("outside") or {}).items() for r in rows if r.get("kind") != "fwd"]
    else:
        places = [(p["path"], p["line"]) for p in rec.get("code") or []]
    places += [(a, 0) for a in ((rec.get("assets") or {}).get("hits") or {})]
    if not places or any(path.rsplit("/", 1)[-1] in text for path, _ in places):
        return ""                                    # the writer knows these places: a narrower claim, not a wrong one
    return ", ".join("%s:%d" % x if x[1] else x[0] for x in places[:3]) + (" …" if len(places) > 3 else "")


def check(repo: Path, cfg: dict, path: Path) -> dict:
    text = decode(path.read_bytes()).replace("\r\n", "\n")
    problems = []
    warnings = []
    m = re.search(re.escape(BEGIN) + r" sha1:(\w+) -->\n(.*?)\n" + re.escape(END), text, re.S)
    if not m:
        problems.append(t("review.p.nofacts"))
    elif _digest(m.group(2)) != m.group(1):
        problems.append(t("review.p.edited"))
    rest = text[m.end():] if m else text
    rest = re.sub(r"<!--.*?-->", "", rest, flags=re.S)
    sections, items = _blocks(rest)
    for want in SECTIONS:
        if not any(s.startswith(want.split(" ")[0]) for s in sections):
            problems.append(t("review.p.section", SECTIONS_EN[SECTIONS.index(want)] if lang() == "en" else want))
    blocked = "\n".join(sections.get(next((s for s in sections if s.startswith("0.")), ""), [])).strip()
    blocked = re.sub(r"^\(.*?\)\s*$", "", blocked, flags=re.S | re.M).strip()
    if not blocked:
        problems.append(t("review.p.blocked"))
    elif folder.is_plain(repo) and "git" not in blocked.lower():
        problems.append(t("review.p.nogit"))
    unsure = "\n".join(line for s, lines in sections.items() if s.startswith("5.") for line in lines)
    unsure_ids = {"B" + n for n in BUG_ID.findall(unsure)}
    cache: dict = {}
    top = WORKTREE if folder.is_plain(repo) else head(repo)
    rows = []
    bugs = dict.fromkeys(CONFIDENCE, 0)
    for key in sorted(items, key=lambda k: (k[0], int(k[1:]))):
        it = items[key]
        body = "\n".join(it["lines"])
        if PLACEHOLDER.search(it["title"]) or it["title"].strip() in ("한 줄 요약", "one-line summary"):
            problems.append(t("review.p.title", key))
        cites = []
        for c in CITE_RE.finditer(body):
            ok, why = check_cite(repo, {"old": None, "new": None}, c, cache)
            if not ok and top:
                ok, why2 = check_cite(repo, {"old": None, "new": top}, c, cache)
                why = why if not ok else why2
            cites.append((ok, why))
        good = sum(1 for ok, _ in cites if ok)
        problems += [t("review.p.cite", key, why) for ok, why in cites if not ok]
        if key[0] == "B":
            conf = inside(_field(body, "확신도"))
            if conf not in CONFIDENCE:
                problems.append(t("review.p.conf", key))
            else:
                bugs[conf] += 1
                if conf == "확실":
                    if key in unsure_ids:
                        problems.append(t("review.p.unsure", key))
                    if len(_field(body, "입력")) < 4 or PLACEHOLDER.search(_field(body, "입력")) or any(x in _field(body, "입력") for x in UNTOUCHED["입력"]):
                        problems.append(t("review.p.input", key))
                    if len(_field(body, "결과")) < 4 or PLACEHOLDER.search(_field(body, "결과")) or any(x in _field(body, "결과") for x in UNTOUCHED["결과"]):
                        problems.append(t("review.p.result", key))
                if conf in ("확실", "가능성 있음") and good == 0:
                    problems.append(t("review.p.noevidence", key, tr(conf)))
        elif good == 0:
            problems.append(t("review.p.noevidence.item", key))
        whole = it["title"] + "\n" + body
        if key[0] in "BRD" and NEGATIVE.search(whole):
            tokens = TOOL_TOKEN.findall(whole)
            if not tokens:
                problems.append(t("review.p.negative", key, short(NEGATIVE.search(whole).group(0), 40)))
            for kind, name in tokens:
                rec = refs.record(repo, kind, re.split(r"::|\.|->", name)[-1]) or refs.record(repo, kind, name)
                if rec is None:
                    problems.append(t("review.p.norecord", key, kind, name))
                    continue
                late = _changed_since(repo, rec)
                if late:
                    problems.append(t("review.p.oldrecord", key, kind, name, late))
                elif _contrary(kind, rec, whole):
                    warnings.append(t("review.w.contrary", key, kind, name, _contrary(kind, rec, whole)))
                elif kind == "refs" and rec.get("none") and ((rec.get("assets") or {}).get("skipped") or rec.get("missed")):
                    warnings.append(t("review.w.partial", key, kind, name))
        rows.append((key, tr(inside(_field(body, "확신도"))) if key[0] == "B" else "-", good, len(cites) - good))
    if not items:
        problems.append(t("review.p.noitems"))
    return {"path": str(path), "rows": rows, "bugs": bugs, "problems": problems, "warnings": warnings}


def render_check(res: dict) -> str:
    L = [t("review.c.head", res["path"]), "", "| %s | %s | %s |" % (t("review.c.item"), t("review.c.conf"), t("report.c.cites")), "|---|---|---|"]
    for key, conf, good, bad in res["rows"]:
        L.append("| %s | %s | %d%s |" % (key, conf or tr("(비어 있음)"), good, (" (%s %d)" % (t("report.c.bad"), bad)) if bad else ""))
    L.append("")
    L.append(t("review.c.bugs", *(res["bugs"][k] for k in CONFIDENCE)))
    if res["problems"]:
        L.append(t("review.c.fix", len(res["problems"])))
        L += ["- " + p for p in res["problems"]]
    else:
        L.append(t("review.c.pass"))
    if res.get("warnings"):
        L.append(t("review.c.look", len(res["warnings"])))
        L += ["- " + p for p in res["warnings"]]
    return "\n".join(L)


def add_parser(sub) -> None:
    p = sub.add_parser("review", help="code review of existing code: new [folder] makes the skeleton, check <file> checks it")
    p.add_argument("what", nargs="*", help="new [<folder or file>] | check <file>")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = folder.find_root(args.repo)
    cfg = config.load(repo)
    words = list(args.what or [])
    if words[:1] == ["check"]:
        if len(words) < 2:
            raise Fail(t("review.need.file"))
        path = Path(native_path(words[1]))
        if not path.is_file():
            cand = reviews_dir(repo) / words[1]
            path = cand if cand.is_file() else path
        if not path.is_file():
            raise Fail(t("review.nofile", words[1], reviews_dir(repo)))
        res = check(repo, cfg, path)
        say(render_check(res))
        return 1 if res["problems"] else 0
    if words[:1] == ["new"]:
        words = words[1:]
    path = make(repo, cfg, words[0] if words else None)
    say(path.read_text(encoding="utf-8"))
    say("")
    say(t("review.made", path, " ".join(["review", "check", str(path)])))
    return 0
