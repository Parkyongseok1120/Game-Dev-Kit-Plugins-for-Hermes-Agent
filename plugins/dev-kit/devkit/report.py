"""A report skeleton made from facts, for the model to fill in, and a check of what it wrote.

    python -m devkit report [<task ID | commit | branch | A..B>]   default: the task in progress (its start..HEAD)
    python -m devkit report check <file>

The first part (between the dev-kit markers) is written by the kit: the range and its commits, the files changed,
the verification records, the pre-fix check, what the gate says about the range, the plan's steps. It carries a hash;
`check` says so when it was edited. The second part is for the model: a verdict and evidence for every criterion,
what was done, what differs from the task, what was not checked. `check` re-reads every quoted line, as plan check does.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from . import anchor, config, gate, verify
from .cite import CITE_RE, check_cite
from .gitio import current_branch, default_base, find_repo, git, head, state_dir
from .lang import kind_of
from .msg import lang, t
from .tasktext import lead_id
from .util import Fail, decode, native_path, read_json, say, short, when

BEGIN, END = "<!-- dev-kit facts begin", "<!-- dev-kit facts end -->"
VERDICTS = ("충족", "미충족", "미확인", "해당 없음", "met", "not met", "unchecked", "n/a")
PLACE = re.compile(r"<(?:충족|met)\s*\|[^>]*>|<(?:증거|evidence)[^>]*>|<(?:한두 문단|무엇을|없으면|what|none)[^>]*>")


def reports_dir(repo: Path, make: bool = False) -> Path:
    return state_dir(repo, make=make) / "reports"


def _range(repo: Path, cfg: dict, target: str | None) -> dict:
    from .verdict import resolve_target
    base, _ = default_base(repo, cfg.get("base"))
    task = anchor.load_task(repo)
    if not target:
        if not (task and task.get("status") == "active"):
            raise Fail(t("report.need"))
        target = task["id"]
    tgt = resolve_target(repo, target, base, None)
    return {"target": target, "old": tgt["old"], "new": tgt["new"], "task_id": tgt.get("task_id"), "how": tgt.get("how")}


def facts(repo: Path, cfg: dict, target: str | None) -> dict:
    rg = _range(repo, cfg, target)
    old, new = rg["old"], rg["new"]
    span_ = ("%s..%s" % (old, new)) if old else new
    commits = [r.split("\x1f", 1) for r in git(repo, "log", "--format=%h%x1f%s", span_, *([] if old else ["-n", "1"])).split("\n") if r]
    numstat = [r.split("\t") for r in git(repo, "diff", "--numstat", "--no-renames", old or new + "^", new, check=False).split("\n") if r.count("\t") >= 2]
    dirty = [x for x in git(repo, "status", "--porcelain", "-uall").split("\n") if x.strip()]
    task = None
    task_id = rg["task_id"] or (lead_id(commits[0][1]) if commits else None)
    if task_id:
        from .tasktext import find_task_text
        found = find_task_text(repo, task_id, None)
        if found and anchor.is_task_heading(found, task_id):
            task = {"id": task_id, "title": found["title"], "where": "%s:%d" % (anchor._rel(repo, found["path"]), found["line"]),
                    "criteria": [c["text"] + ((" " + "; ".join(d.strip() for d in c["details"])) if c.get("details") else "")
                                 for c in found["criteria"]]}
    L = []
    if task:
        L.append(t("report.f.task", task["id"], task["title"] or "", task["where"]))
    L.append(t("report.f.range", rg["target"], (old or "")[:10] or "-", new[:10], current_branch(repo) or "-", len(commits)))
    for sha, subj in commits[:20]:
        L.append("    %s %s" % (sha, short(subj, 90)))
    kinds: dict = {}
    for added, removed, path in numstat:
        kinds.setdefault(kind_of(path), []).append((path, added, removed))
    L.append(t("report.f.files", len(numstat), ", ".join("%s %d" % (k, len(v)) for k, v in sorted(kinds.items()))))
    for k, rows in sorted(kinds.items()):
        for path, added, removed in rows[:15]:
            L.append("    [%s] %s (+%s -%s)" % (k, path, added, removed))
    if dirty:
        L.append(t("report.f.dirty", len(dirty), ", ".join(x[3:] for x in dirty[:8])))
    # verification
    recs = verify.records(repo)
    in_range = set(x for x in git(repo, "rev-list", span_, check=False).split() if x)
    mine = [r for r in recs if r["state"].get("head") in in_range]
    now = verify.work_state(repo)["hash"] if recs else None
    v_ok = False
    if not mine:
        L.append(t("report.f.noverify"))
    for kind in ("build", "test"):
        last = [r for r in mine if r["kind"] == kind]
        if not last:
            continue
        r = last[-1]
        same = r["state"].get("hash") == now
        exact = r["state"].get("head") == new
        if kind == "test":
            v_ok = r["ok"] and same and exact
        L.append(t("report.f.verify", kind, t("verify.ok") if r["ok"] else t("verify.fail"), r["exit_code"], when(r["started"]),
                   r["state"].get("head", "")[:10], t("verify.same") if same else t("verify.differs"), r["log"]))
        if r.get("passed") is not None or r.get("failed_count") is not None:
            L.append("    " + t("verify.counts", r.get("passed") or 0, r.get("failed_count") or 0, r.get("format") or "?"))
    try:
        from . import prefail
        pre = [r for r in prefail.records(repo) if r["state"].get("head") in in_range]
    except ImportError:
        pre = []
    if pre:
        r = pre[-1]
        L.append(t("report.f.prefail", r["base"][:10], len(r["files"]),
                   t("report.f.pre.failed") if r["failed_before"] else t("report.f.pre.passed"), r["log"]))
    else:
        L.append(t("report.f.noprefail"))
    # the gate over the range
    try:
        res = gate.evaluate(repo, cfg, target=rg["target"], source="report")
        found = [f for f in res["findings"] if f["item"] != "branch_base"] + [f for f in res["findings"] if f["item"] == "branch_base"]
        if not found:
            L.append(t("report.f.gate.none"))
        else:
            L.append(t("report.f.gate", len(found)))
            for f in found[:12]:
                where = ("%s:%d" % (f["file"], f["line"]) if f["line"] else f["file"]) if f["file"] else ""
                L.append("    - %s [%s] %s%s" % (t("cls." + f["cls"]), t("item." + f["item"]), short(f["detail"], 160),
                                                (" (%s)" % where) if where else ""))
    except Exception as exc:                         # the report is still useful without the gate
        L.append(t("report.f.gate.error", exc))
    try:
        from . import plan
        info = plan.status_info(repo, None)
    except ImportError:
        info = None
    if info:
        L.append(info["line"].lstrip("- "))
    return {"range": rg, "task": task, "lines": L, "verified": v_ok, "label": (task or {}).get("id") or rg["target"]}


def _digest(text: str) -> str:
    return hashlib.sha1(text.strip().replace("\r\n", "\n").encode("utf-8")).hexdigest()[:12]


def skeleton(f: dict) -> str:
    body = "\n".join(f["lines"])
    ko = lang() != "en"
    title = "%s %s" % (f["task"]["id"], f["task"]["title"] or "") if f["task"] else f["range"]["target"]
    crit = (f["task"] or {}).get("criteria") or []
    rows = "\n".join("| C%d. %s | <충족|미충족|미확인|해당 없음> | <증거: `파일:줄 >> 내용`, 또는 사실[검증]> |"
                     % (i, short(c, 120).replace("|", "/")) for i, c in enumerate(crit, 1)) or \
        "| C1. <기준> | <충족|미충족|미확인|해당 없음> | <증거> |"
    if not ko:
        rows = rows.replace("<충족|미충족|미확인|해당 없음>", "<met|not met|unchecked|n/a>").replace(
            "<증거: `파일:줄 >> 내용`, 또는 사실[검증]>", "<evidence: `file:line >> text`, or facts[verify]>").replace("<기준>", "<criterion>").replace("<증거>", "<evidence>")
    head_ = t("report.s.title", title)
    facts_block = "%s sha1:%s -->\n%s\n%s" % (BEGIN, _digest(body), body, END)
    if ko:
        rest = """## 완료 기준
| 기준 | 판정 | 증거 |
|---|---|---|
{rows}

판정은 네 낱말 중 하나만 쓴다. `충족`과 `미충족`에는 증거가 있어야 한다. 증거는 `파일:줄 >> 그 줄의 내용`(파일에서 그대로 베낀다)이나, 빌드·테스트 통과를 말할 때 `사실[검증]`이다. `사실[검증]`은 위의 검증 기록이 지금 상태의 통과일 때만 증거가 된다.

## 한 일
<한두 문단>

## 지시와 다르게 한 것
<없으면 없음>

## 확인하지 못한 것
<없으면 없음>
""".format(rows=rows)
    else:
        rest = """## Completion criteria
| criterion | verdict | evidence |
|---|---|---|
{rows}

One of the four words only. `met` and `not met` need evidence: `file:line >> that line` (copied from the file), or `facts[verify]` for a passing build or test. `facts[verify]` counts only when the record above is a pass of the current state.

## What was done
<what was done>

## What differs from the task
<none if none>

## Not checked
<none if none>
""".format(rows=rows)
    return "%s\n\n%s\n\n%s" % (head_, facts_block, rest)


def make(repo: Path, cfg: dict, target: str | None) -> Path:
    f = facts(repo, cfg, target)
    d = reports_dir(repo, make=True)
    d.mkdir(parents=True, exist_ok=True)
    label = re.sub(r"[^\w.-]+", "-", f["label"]).strip("-")[:40] or "report"
    path = d / ("%s-%s.report.md" % (label, time.strftime("%Y%m%d-%H%M%S")))
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(skeleton(f))
    meta = {"target": f["range"]["target"], "old": f["range"]["old"], "new": f["range"]["new"], "verified": f["verified"]}
    path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    return path


def check(repo: Path, cfg: dict, path: Path) -> dict:
    text = decode(path.read_bytes()).replace("\r\n", "\n")
    problems, rows_out = [], []
    m = re.search(re.escape(BEGIN) + r" sha1:(\w+) -->\n(.*?)\n" + re.escape(END), text, re.S)
    if not m:
        problems.append(t("report.p.nofacts"))
    elif _digest(m.group(2)) != m.group(1):
        problems.append(t("report.p.edited"))
    meta = read_json(path.with_suffix(".json")) or {}
    if PLACE.search(text):
        problems.append(t("report.p.placeholder", ", ".join(sorted(set(x.group(0) for x in PLACE.finditer(text)))[:3])))
    rest = text[m.end():] if m else text
    cache: dict = {}
    top = head(repo)
    for no, line in enumerate(rest.split("\n"), 1):
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.strip().startswith("|") else []
        if len(cells) < 3 or not re.match(r"C\d+\b", cells[0]):
            continue
        cid, verdict, evidence = cells[0].split(".")[0], cells[1].strip("`* "), "|".join(cells[2:])
        if verdict not in VERDICTS:
            problems.append(t("report.p.verdict", cid, verdict))
            continue
        cites = [c for part in (re.findall(r"`([^`\n]+)`", evidence) or [evidence]) for c in CITE_RE.finditer(part)]
        fact = bool(re.search(r"사실\[검증\]|facts\[verify\]", evidence))
        bad = []
        for c in cites:
            ok, why = check_cite(repo, {"old": None, "new": top}, c, cache)
            if not ok:
                ok, _ = check_cite(repo, {"old": None, "new": None}, c, cache)
            if not ok:
                bad.append(why)
        for why in bad:
            problems.append(t("report.p.cite", cid, why))
        if verdict in ("충족", "미충족", "met", "not met") and not cites and not fact:
            problems.append(t("report.p.noevidence", cid, verdict))
        if fact and verdict in ("충족", "met") and not meta.get("verified"):
            problems.append(t("report.p.noverify", cid))
        rows_out.append((cid, verdict, len(cites), len(bad)))
    if not rows_out:
        problems.append(t("report.p.norows"))
    return {"path": str(path), "rows": rows_out, "problems": problems}


def render_check(res: dict) -> str:
    L = [t("report.c.head", res["path"]), "", "| %s | %s | %s |" % (t("report.c.crit"), t("report.c.verdict"), t("report.c.cites")),
         "|---|---|---|"]
    for cid, verdict, n, bad in res["rows"]:
        L.append("| %s | %s | %d (%s %d) |" % (cid, verdict, n, t("report.c.bad"), bad))
    L.append("")
    if res["problems"]:
        L.append(t("report.c.fix", len(res["problems"])))
        L += ["- " + p for p in res["problems"]]
    else:
        L.append(t("report.c.pass"))
    return "\n".join(L)


def add_parser(sub) -> None:
    p = sub.add_parser("report", help="a report skeleton made from facts, and a check of the filled report")
    p.add_argument("what", nargs="*", help="[task ID | commit | branch | A..B], or: check <file>")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = find_repo(args.repo)
    cfg = config.load(repo)
    words = list(args.what or [])
    if words[:1] == ["check"]:
        if len(words) < 2:
            raise Fail(t("report.need.file"))
        path = Path(native_path(words[1]))
        if not path.is_file():
            cand = reports_dir(repo) / words[1]
            path = cand if cand.is_file() else path
        if not path.is_file():
            raise Fail(t("report.nofile", words[1], reports_dir(repo)))
        res = check(repo, cfg, path)
        say(render_check(res))
        return 1 if res["problems"] else 0
    path = make(repo, cfg, words[0] if words else None)
    say(path.read_text(encoding="utf-8"))
    say("")
    say(t("report.made", path, " ".join(["report", "check", str(path)])))
    return 0
