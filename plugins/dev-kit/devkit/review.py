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
Korean only, like the verdict form: its words (확실, 가능성 있음, ...) are part of the format the checker reads.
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
from .gitio import WORKTREE, current_branch, git, head, state_dir
from .msg import t
from .util import Fail, decode, native_path, say, short

BEGIN, END = "<!-- dev-kit review facts begin", "<!-- dev-kit review facts end -->"
CONFIDENCE = ("확실", "가능성 있음", "추측")
SECTIONS = ("0. 막힌 것", "1. 버그", "2. 위험", "3. 정리 거리", "4. 확인 후 문제 아님", "5. 확인하지 못한 것", "6. 도구 기록")
ITEM = re.compile(r"#{2,4}\s+([BRDN]\d+)\b[.:]?\s*(.*)")
TOOL_TOKEN = re.compile(r"\[(refs|state)\s+([^\]\s]+)\]")
NEGATIVE = re.compile(
    r"(?:호출|참조|사용|구독|읽|불리|쓰이|쓰는|부르는|등록|연결)[^.\n]{0,12}?(?:없|않|전무|0\s*건|0\s*곳|0건|0곳)|"
    r"(?:dead|unused|unreferenced|orphan)\b|never\s+(?:called|used|read|invoked|referenced)|no\s+(?:callers?|references?|users?)\b|"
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
         t("review.f.files", sum(langs.values()), len(files), ", ".join("%s %d" % (k, n) for k, n in langs.most_common(6)))]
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
    return """# 코드 검토: {label}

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
""".format(label=label, begin=BEGIN, sha=_digest(body), body=body, end=END)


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
    m = re.search(r"-[ \t]*%s[ \t]*:[ \t]*(.*)" % name, body)
    return (m.group(1) if m else "").strip(" `*")


def check(repo: Path, cfg: dict, path: Path) -> dict:
    text = decode(path.read_bytes()).replace("\r\n", "\n")
    problems = []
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
            problems.append(t("review.p.section", want))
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
        if PLACEHOLDER.search(it["title"]) or "한 줄 요약" == it["title"].strip():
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
            conf = _field(body, "확신도")
            if conf not in CONFIDENCE:
                problems.append(t("review.p.conf", key))
            else:
                bugs[conf] += 1
                if conf == "확실":
                    if key in unsure_ids:
                        problems.append(t("review.p.unsure", key))
                    if len(_field(body, "입력")) < 4 or PLACEHOLDER.search(_field(body, "입력")) or "어떤 상황" in _field(body, "입력"):
                        problems.append(t("review.p.input", key))
                    if len(_field(body, "결과")) < 4 or PLACEHOLDER.search(_field(body, "결과")) or "지금 무엇이" in _field(body, "결과"):
                        problems.append(t("review.p.result", key))
                if conf in ("확실", "가능성 있음") and good == 0:
                    problems.append(t("review.p.noevidence", key, conf))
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
        rows.append((key, _field(body, "확신도") if key[0] == "B" else "-", good, len(cites) - good))
    if not items:
        problems.append(t("review.p.noitems"))
    return {"path": str(path), "rows": rows, "bugs": bugs, "problems": problems}


def render_check(res: dict) -> str:
    L = [t("review.c.head", res["path"]), "", "| %s | %s | %s |" % (t("review.c.item"), t("review.c.conf"), t("report.c.cites")), "|---|---|---|"]
    for key, conf, good, bad in res["rows"]:
        L.append("| %s | %s | %d%s |" % (key, conf or "(비어 있음)", good, (" (%s %d)" % (t("report.c.bad"), bad)) if bad else ""))
    L.append("")
    L.append(t("review.c.bugs", *(res["bugs"][k] for k in CONFIDENCE)))
    if res["problems"]:
        L.append(t("review.c.fix", len(res["problems"])))
        L += ["- " + p for p in res["problems"]]
    else:
        L.append(t("review.c.pass"))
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
