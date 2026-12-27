"""F. Plans in a fixed form, checked against the repository before any code changes.

    python -m devkit plan new [<task ID or title>]   a plan form in the state folder (criteria from the task sheet)
    python -m devkit plan check <label|file>          the checks below; exit 1 when something must be fixed
    python -m devkit plan use <label|file>            check, then make it the plan in progress
    python -m devkit plan show | list | clear
    python -m devkit plan done <S1> ...               mark steps done by hand (a step is also done when all its
                                                      files changed since the plan started)

What `check` looks at: the eight sections; every step names files, a change, a check and the criteria it meets;
the files exist or are marked (새 파일); identifiers in backticks exist in the code or are marked (새로 만듦) or
(외부); quotes in section 2 are on the lines they cite; every criterion has a step with a check; two options or
more and a reason for the choice; at most `plan_step_files_max` files a step (a warning); files the history and the
includes tie to the plan's files but the plan never mentions (listed, not an error); an empty section 8 (a question).
"""
from __future__ import annotations

import datetime as dt
import json
import fnmatch
import os
import re
import time
from pathlib import Path

from . import anchor, config, folder, gate
from .cite import check_cite, cites as read_cites
from .gitio import WORKTREE, Timeout, find_repo, git, head, left, run_git, state_dir, tracked
from .msg import lang, t
from .util import Fail, decode, native_path, read_json, say, short, strip_dot

SECTIONS = 8
FIELD = re.compile(r"^\s*[-*]\s*(파일|files?|바꾸는\s*것|change|피해\s*확인|harm\s*check|확인|check|충족하는\s*기준|meets|criteria)\s*:\s*(.*)$", re.I)
FIELD_KEY = {"피해확인": "harm", "harmcheck": "harm", "파일": "files", "file": "files", "files": "files", "바꾸는것": "change", "change": "change",
             "확인": "check", "check": "check", "충족하는기준": "meets", "meets": "meets", "criteria": "meets"}
STEP = re.compile(r"^###\s*(S\d+)\b[.:)]?\s*(.*)$", re.I)
CRIT = re.compile(r"^\s*(?:[-*]\s*)?(C\d+)\s*[.:)]\s*(.+)$")
OPTION = re.compile(r"^###\s*(?:방안|option)\s*(\S+?)[.:)]?\s*(.*)$", re.I)
NEW_FILE = re.compile(r"\((?:새\s*파일|new\s*file)\)", re.I)
NEW_NAME = re.compile(r"^\s*\((?:새로\s*만듦|새로\s*만든다|new)\)", re.I)
OUTSIDE = re.compile(r"^\s*\((?:외부|engine|external|library)\)", re.I)
IDENT = re.compile(r"^[A-Za-z_~][\w]*(?:(?:::|\.|->)[A-Za-z_~]\w*)*(?:\(\))?$")
PLACEHOLDERS = ("<한두 문장>", "<완료 기준>", "<이름>", "<고른 방안과 이유>", "<제목>", "<경로, 새 파일이면 뒤에 (새 파일)>",
                "<명령이나 테스트>", "<사실 한 줄과 근거>", "<one or two sentences>", "<criterion>", "<name>",
                "<the option chosen and why>", "<title>", "<path; (new file) after a new one>", "<command or test>",
                "<a fact and its source>", "<고친 뒤 원래 피해가 사라졌는지 보는 방법. 피해를 고치는 단계가 아니면 해당 없음>",
                "<how to see that the harm is gone after the fix; none when the step fixes no harm>")
SOURCE_GLOBS = ("*.c", "*.h", "*.cc", "*.cpp", "*.cxx", "*.hh", "*.hpp", "*.hxx", "*.inl", "*.m", "*.mm", "*.cs", "*.py",
                "*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx", "*.java", "*.kt", "*.kts", "*.scala", "*.go", "*.rs",
                "*.gd", "*.swift", "*.rb", "*.php", "*.lua", "*.dart", "*.vue", "*.svelte", "*.usf", "*.ush", "*.hlsl",
                "*.glsl", "*.shader", "*.ps1", "*.sh", "*.ini", "*.json", "*.yaml", "*.yml", "*.toml", "*.uproject",
                "*.uplugin", "*.Build.cs", "*.tscn", "*.tres", "*.godot",
                # build files and settings name things too: a CMake target, a config key
                "CMakeLists.txt", "*.cmake", "Makefile", "*.mk", "*.cfg", "*.conf", "*.xml", "*.csproj", "*.gradle", "*.asmdef")


def plans_dir(repo: Path, make: bool = False) -> Path:
    return state_dir(repo, make=make) / "plans"


# ------------------------------------------------------------------ the form
def template(title: str, criteria: list) -> str:
    ko = lang() != "en"
    crit = "\n".join("- C%d. %s" % (i, c) for i, c in enumerate(criteria, 1)) or ("- C1. <완료 기준>" if ko else "- C1. <criterion>")
    if ko:
        return """# 계획: {title}

## 1. 목표와 완료 기준
목표: <한두 문장>
{crit}

## 2. 지금 구조
repo_map, code_impact에서 가져온 사실. 한 줄에 하나, 근거는 `파일:줄 >> 그 줄의 내용`으로 적는다.
- <사실 한 줄과 근거>

## 3. 방안
### 방안 A. <이름>
- 바꾸는 것:
- 장점:
- 단점:
- 위험:

### 방안 B. <이름>
- 바꾸는 것:
- 장점:
- 단점:
- 위험:

## 4. 선택과 이유
<고른 방안과 이유>

## 5. 단계
### S1. <제목>
- 파일: <경로, 새 파일이면 뒤에 (새 파일)>
- 바꾸는 것:
- 확인: <명령이나 테스트>
- 피해 확인: <고친 뒤 원래 피해가 사라졌는지 보는 방법. 피해를 고치는 단계가 아니면 해당 없음>
- 충족하는 기준: C1

## 6. 건드리지 않는 것
-

## 7. 깨질 수 있는 것과 확인 방법
-

## 8. 모르는 것, 물어볼 것
-
""".format(title=title, crit=crit)
    return """# Plan: {title}

## 1. Goal and completion criteria
Goal: <one or two sentences>
{crit}

## 2. Current structure
Facts from repo_map and code_impact, one a line, each with its source as `file:line >> that line`.
- <a fact and its source>

## 3. Options
### Option A. <name>
- Change:
- Pros:
- Cons:
- Risks:

### Option B. <name>
- Change:
- Pros:
- Cons:
- Risks:

## 4. Choice and reason
<the option chosen and why>

## 5. Steps
### S1. <title>
- Files: <path; (new file) after a new one>
- Change:
- Check: <command or test>
- Harm check: <how to see that the harm is gone after the fix; none when the step fixes no harm>
- Meets: C1

## 6. Not touched
-

## 7. What could break and how to check
-

## 8. Unknowns, questions
-
""".format(title=title, crit=crit)


def _criterion(c: dict) -> str:
    text = c["text"].rstrip()
    if c.get("details"):
        text = text.rstrip(":") + ": " + "; ".join(d.strip() for d in c["details"])
    return text


def _label_for(text: str) -> str:
    label = re.sub(r"[^\w.-]+", "-", text.strip())[:40].strip("-") or "plan"
    return label


def new(repo: Path, cfg: dict, what: str | None) -> Path:
    task = anchor.load_task(repo)
    title, criteria, label = what or "", [], None
    if what:
        from .tasktext import find_task_text
        found = find_task_text(repo, what, None)
        if found and anchor.is_task_heading(found, what):
            title = "%s %s" % (what, found["title"] or "")
            criteria = [_criterion(c) for c in found["criteria"]]
            label = what
    elif task and task.get("status") == "active":
        from .tasktext import find_task_text
        found = find_task_text(repo, task["id"], task.get("sheet_file"))
        title = "%s %s" % (task["id"], task.get("title") or "")
        criteria = [_criterion(c) for c in found["criteria"]] if found else list(task.get("criteria") or [])
        label = task["id"]
    if not title:
        raise Fail(t("plan.need"))
    d = plans_dir(repo, make=True)
    d.mkdir(parents=True, exist_ok=True)
    base = _label_for(label or title)
    path = d / (base + ".plan.md")
    n = 2
    while path.exists():
        path = d / ("%s-%d.plan.md" % (base, n))
        n += 1
    path.write_text(template(title.strip(), criteria), encoding="utf-8")
    return path


# ------------------------------------------------------------------ reading a plan
def locate(repo: Path, given: str) -> Path:
    p = Path(native_path(given))
    for cand in (p, Path.cwd() / p, repo / p, plans_dir(repo) / given, plans_dir(repo) / (given + ".plan.md")):
        if cand.is_file():
            return cand.resolve()
    raise Fail(t("plan.nofile", given, plans_dir(repo)))


def parse(text: str) -> dict:
    lines = text.splitlines()
    sections: dict = {}
    order = []
    cur = None
    for no, line in enumerate(lines, 1):
        m = re.match(r"^##\s*(\d+)\s*[.)]?\s*(.*)$", line)
        if m and not line.startswith("###"):
            cur = int(m.group(1))
            order.append(cur)
            sections[cur] = {"title": m.group(2).strip(), "line": no, "rows": []}
            continue
        if cur is not None:
            sections[cur]["rows"].append((no, line))
    title = next((re.sub(r"^#\s*(?:계획|plan)\s*:\s*", "", x, flags=re.I).strip() for x in lines if re.match(r"^#\s", x)), "")
    criteria = []
    for no, line in sections.get(1, {}).get("rows", []):
        m = CRIT.match(line)
        if m:
            criteria.append({"id": m.group(1).upper(), "text": m.group(2).strip(), "line": no})
    steps = []
    field = None
    for no, line in sections.get(5, {}).get("rows", []):
        m = STEP.match(line)
        if m:
            steps.append({"id": m.group(1).upper(), "title": m.group(2).strip(), "line": no,
                          "files": "", "change": "", "check": "", "harm": "", "meets": "", "file_lines": []})
            field = None
            continue
        if not steps:
            continue
        f = FIELD.match(line)
        if f:
            field = FIELD_KEY.get(re.sub(r"\s+", "", f.group(1).lower()), None)
            if field:
                steps[-1][field] = f.group(2).strip()
                if field == "files":
                    steps[-1]["file_lines"].append(no)
            continue
        if field and re.match(r"^\s{2,}\S|^\s*[-*]\s", line) and line.strip():
            steps[-1][field] = (steps[-1][field] + ", " + re.sub(r"^\s*[-*]\s*", "", line).strip()).strip(", ")
            if field == "files":
                steps[-1]["file_lines"].append(no)
        elif line.strip() and not line.startswith("#"):
            field = None
    options = []
    for no, line in sections.get(3, {}).get("rows", []):
        m = OPTION.match(line)
        if m:
            options.append({"name": m.group(1), "title": m.group(2).strip(), "line": no, "body": []})
        elif options and line.strip():
            options[-1]["body"].append(line.strip())
    return {"title": title, "sections": sections, "order": order, "criteria": criteria, "steps": steps, "options": options,
            "lines": lines}


def _body(section: dict | None) -> str:
    if not section:
        return ""
    return "\n".join(line for _, line in section["rows"]).strip()


def _filled(text: str) -> bool:
    """Something written beyond dashes, field names and the form's placeholders."""
    rest = text
    for ph in PLACEHOLDERS:
        rest = rest.replace(ph, "")
    rest = re.sub(r"(?m)^\s*[-*]\s*[^:\n]{1,12}:\s*$", "", rest)
    rest = re.sub(r"(?m)^\s*[-*]\s*$", "", rest)
    return bool(re.search(r"\w", rest))


def split_files(value: str) -> list:
    """-> [(path, marked new)] from a `파일:` value: comma separated, backticks optional."""
    out = []
    for ph in PLACEHOLDERS:
        value = (value or "").replace(ph, "")
    for part in re.split(r",|;|\s{2,}", value or ""):
        is_new = bool(NEW_FILE.search(part))
        path = NEW_FILE.sub("", part).strip().strip("`'\" ").replace("\\", "/")
        path = re.sub(r"\s*\(.*?\)\s*$", "", path).strip().strip("`'\" ")
        if path and path not in ("-", "—", "없음", "none") and not path.startswith("<"):
            out.append((path, is_new))
    return out


def _find_path(repo: Path, files: list, path: str) -> tuple:
    """-> (found path or None, why). Accepts a unique tail of a tracked path."""
    path = strip_dot(path)
    if path in files or (repo / path).exists():
        return path, ""
    tails = [f for f in files if f.endswith("/" + path)]
    if len(tails) == 1:
        return tails[0], ""
    if tails:
        return None, t("plan.p.ambiguous", path, ", ".join(sorted(tails)[:3]))
    return None, t("plan.p.nofile", path)


def _words_in_code(repo: Path, words: list) -> set:
    found = set()
    if folder.is_plain(repo):
        hits = folder.grep(repo, words, lambda f: any(fnmatch.fnmatch(f.rsplit("/", 1)[-1].lower(), g.lower()) for g in SOURCE_GLOBS))
        text = "\n".join(s for rows in hits.values() for _, s in rows)
        return {w for w in words if re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(w), text)}
    for i in range(0, len(words), 60):
        args = []
        for w in words[i:i + 60]:
            args += ["-e", w]
        cp = run_git(repo, "grep", "-o", "-h", "-w", "-I", "-F", "--untracked", *args, "--", *SOURCE_GLOBS)
        found |= set(cp.stdout.decode("utf-8", "replace").split())
    return found


# commands a plan names beside the code: not names of the project
COMMANDS = frozenset("cmake ctest make ninja msbuild dotnet cargo npm npx node yarn pnpm pip pytest python python3 git bash cmd powershell pwsh clang "
                     "gcc ubt uat godot gradle mvn go rustc tsc eslint grep find repo_map code_impact symbol_refs shared_state plan_check dev_status "
                     "ue_log_tail devkit hcalc".split())


def _parts(tok: str) -> list:
    return [x for x in re.split(r"::|\.|->", tok.replace("()", "")) if x]


# ------------------------------------------------------------------ checking
def check(repo: Path, cfg: dict, path: Path, opened=None) -> dict:
    """opened: the files this conversation has looked into (claims.Opened), None when that is not known."""
    text = decode(path.read_bytes())
    p = parse(text)
    rows, problems, warnings, notes = [], [], [], []

    def row(item, ok, detail):
        rows.append((item, t("plan.ok") if ok else t("plan.bad"), detail))

    # form
    missing = [n for n in range(1, SECTIONS + 1) if n not in p["sections"]]
    out_of_order = p["order"] != sorted(p["order"])
    if missing or out_of_order:
        problems.append(t("plan.p.sections", ", ".join("%d" % n for n in missing) or "-"))
    row(t("plan.i.form"), not missing and not out_of_order, t("plan.d.form", len(p["sections"])))
    left = [ph for ph in PLACEHOLDERS if ph in text]
    if left:
        problems.append(t("plan.p.placeholder", ", ".join(left[:4])))

    # criteria
    crit_ids = [c["id"] for c in p["criteria"]]
    task = anchor.load_task(repo)
    sheet_n = None
    if task and task.get("status") == "active" and re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(task["id"]), p["title"]):
        sheet_n = len(task.get("criteria") or [])
    else:
        m = re.match(r"(\S+)", p["title"])
        if m:
            from .tasktext import find_task_text
            found = find_task_text(repo, m.group(1), None)
            if found and anchor.is_task_heading(found, m.group(1)):
                sheet_n = len(found["criteria"])
    if not crit_ids:
        problems.append(t("plan.p.nocrit"))
    elif sheet_n and len(crit_ids) < sheet_n:
        problems.append(t("plan.p.fewcrit", sheet_n, len(crit_ids)))

    # steps
    steps = p["steps"]
    if not steps:
        problems.append(t("plan.p.nosteps"))
    files = folder.files(repo) if folder.is_plain(repo) else tracked(repo)
    from . import delorder
    limit = int(cfg.get("plan_step_files_max") or 5)
    step_files, bad_files = [], []
    covered: dict = {c: [] for c in crit_ids}
    for s in steps:
        for key in ("files", "change", "check", "meets"):
            if not _filled(s[key]):
                problems.append(t("plan.p.field", s["id"], s["line"], t("plan.f." + key)))
        listed = split_files(s["files"])
        if len(listed) > limit and not delorder.only_removes(s, [fp for fp, _ in listed]):      # files that use each other go together
            warnings.append(t("plan.w.many", s["id"], len(listed), limit))
        for fp, is_new in listed:
            found, why = _find_path(repo, files, fp)
            if found and is_new:
                warnings.append(t("plan.w.notnew", s["id"], found))
            if found:
                step_files.append((s["id"], found))
            elif not is_new:
                bad_files.append(t("plan.p.stepfile", s["id"], why))
            else:
                step_files.append((s["id"], fp))
        for cid in re.findall(r"\bC\d+\b", s["meets"].upper()):
            if cid in covered:
                if _filled(s["check"]):
                    covered[cid].append(s["id"])
            else:
                problems.append(t("plan.p.unknowncrit", s["id"], cid))
    no_harm = [s["id"] for s in steps if not _filled(s["harm"])]
    if no_harm:
        warnings.append(t("plan.w.harm", ", ".join(no_harm[:8]) + (" ..." if len(no_harm) > 8 else "")))
    zero = [s["id"] for s in steps if ZERO_PASSES.search(s["change"] + " " + s["check"]) and SEARCHES.search(s["change"] + " " + s["check"])
            and not CONTROL.search(s["change"] + " " + s["check"])]
    if zero:
        notes.append(t("plan.n.zero", ", ".join(zero[:8])))
    problems += bad_files
    row(t("plan.i.files"), not bad_files, t("plan.d.files", len(step_files), len(bad_files)))
    uncovered = [c for c, by in covered.items() if not by]
    for c in uncovered:
        problems.append(t("plan.p.uncovered", c))
    row(t("plan.i.crit"), bool(crit_ids) and not uncovered, t("plan.d.crit", len(crit_ids), len(crit_ids) - len(uncovered)))

    # identifiers in backticks; a name marked once, anywhere in the plan, needs no second mark
    names, spots = [], {}
    marked = {x for m in re.finditer(r"`([^`\n]+)`", text) if NEW_NAME.match(text[m.end():]) or OUTSIDE.match(text[m.end():])
              for x in _parts(m.group(1).strip())}
    file_names = {part for f in files for part in (*f.split("/"), os.path.splitext(f)[0].rsplit("/", 1)[-1])}
    for n in (2, 3, 4, 5, 6, 7):
        for no, line in p["sections"].get(n, {}).get("rows", []):
            if FIELD.match(line) and FIELD_KEY.get(re.sub(r"\s+", "", FIELD.match(line).group(1).lower())) in ("check", "harm"):
                continue
            for m in re.finditer(r"`([^`\n]+)`", line):
                tok = m.group(1).strip()
                after = line[m.end():]
                if NEW_NAME.match(after) or OUTSIDE.match(after) or " " in tok or not IDENT.match(tok):
                    continue
                if tok in file_names or tok.lower() in COMMANDS or (repo / tok).exists() or "/" in tok or re.search(r"\.(?:h|hpp|cpp|cs|py|js|ts|go|rs|gd|java|kt|ini|json|md)$", tok, re.I):
                    continue                              # a path: checked with the steps' files
                for part in _parts(tok):
                    if len(part) >= 3 and part not in spots and part not in marked and part not in file_names:
                        names.append(part)
                        spots[part] = no
    present = _words_in_code(repo, names) if names else set()
    absent = [w for w in names if w not in present]
    for w in absent:
        problems.append(t("plan.p.ident", w, spots[w]))
    row(t("plan.i.ident"), not absent, t("plan.d.ident", len(names), len(absent)))

    # quotes in section 2
    top = WORKTREE if folder.is_plain(repo) else head(repo)
    cites = []
    for no, line in p["sections"].get(2, {}).get("rows", []):
        for m in read_cites(line):
            ok, why = check_cite(repo, {"old": None, "new": top}, m, {})
            if not ok:
                ok2, _ = check_cite(repo, {"old": None, "new": None}, m, {})
                ok = ok or ok2
            cites.append((no, ok, why))
    bad_cites = [c for c in cites if not c[1]]
    for no, _, why in bad_cites:
        problems.append(t("plan.p.cite", no, why))
    if not cites:
        problems.append(t("plan.p.nocite"))
    row(t("plan.i.cite"), bool(cites) and not bad_cites, t("plan.d.cite", len(cites), len(bad_cites)))

    # options and the choice
    real = [o for o in p["options"] if _filled("\n".join(o["body"])) and "<" not in o["title"]]
    if len(real) < 2:
        problems.append(t("plan.p.options", len(real)))
    if not _filled(_body(p["sections"].get(4))):
        problems.append(t("plan.p.reason"))
    row(t("plan.i.options"), len(real) >= 2 and _filled(_body(p["sections"].get(4))), t("plan.d.options", len(real)))

    # what the plan calls unused or removes, next to the records and the assets; files it changes unseen
    removed_step_files = []
    try:
        from . import repomap
        data = repomap.load(repo, cfg)
        for s in steps:
            s_files = [f for sid, f in step_files if sid == s["id"]]
            gone_s, _ = delorder.removed_in(s, s_files, data)
            removed_step_files.extend(sorted(gone_s))
    except Exception:
        data = None
    _claims(repo, cfg, text, opened, [f for _, f in step_files], problems, warnings, notes, removed_step_files=removed_step_files)

    # files tied to the plan's files that the plan never mentions; what a build between removal steps would trip over
    try:
        from . import repomap
        if data is None:
            data = repomap.load(repo, cfg)
        problems += delorder.plan_problems(repo, data, [(s, [f for sid, f in step_files if sid == s["id"]]) for s in steps], files)
        mentioned = text.replace("\\", "/")
        members = {f for _, f in step_files if f in data["files"]}
        related = {}
        for f in sorted(members):
            for other, n, c in repomap.partners(data["history"], f):
                related.setdefault(other, t("plan.n.together", f, n, c))
            stem = os.path.splitext(f)[0]
            for other in data["files"]:
                if other != f and os.path.splitext(other)[0].split("/")[-1] == stem.split("/")[-1] \
                        and os.path.splitext(other)[1].lower() in (".h", ".hpp", ".cpp", ".cc", ".c", ".inl"):
                    related.setdefault(other, t("plan.n.twin", f))
        for other, why in repomap.related_tests(data, members):
            related.setdefault(other, t("plan.n.test", why))
        for other, why in sorted(related.items()):
            if other not in mentioned and os.path.basename(other) not in mentioned:
                notes.append("%s (%s)" % (other, why))
    except Exception as exc:                          # the map is help, never a reason the check fails
        notes.append(t("plan.n.nomap", exc))
    if not _filled(_body(p["sections"].get(8))):
        notes.insert(0, t("plan.n.unknowns"))
    return {"path": str(path), "title": p["title"], "rows": rows, "problems": problems, "warnings": warnings,
            "notes": notes[:20], "steps": [{"id": s["id"], "title": s["title"],
                                             "files": [f for sid, f in step_files if sid == s["id"]]} for s in steps],
            "untouched": [fp for fp, _ in split_files(", ".join(re.sub(r"^\s*[-*]\s*", "", x) for _, x in
                                                                p["sections"].get(6, {}).get("rows", []) if x.strip()))
                          if "/" in fp or "." in fp],
            "text": text}


# "0 hits: go on" as a gate, without a look whether that search can find anything at all
ZERO_PASSES = re.compile(r"(?:0\s*(?:건|곳|개)|없|안\s*나오)\w{0,4}면|\b(?:if|when|once)\b[^.\n]{0,40}\b(?:no|zero|0|nothing|none)\b", re.I)
SEARCHES = re.compile(r"검색|조회|찾|훑|\bgrep\b|\brg\b|findstr|\bsearch\w*|\blook(?:s|ing)?\s+(?:for|up)|\bscan\w*", re.I)
CONTROL = re.compile(r"symbol_refs|devkit\s+refs|(?:확실|있는\s*것으로\s*아는|이미\s*쓰는|쓰이는\s*것이\s*확인된)[^.\n]{0,40}(?:먼저|이름|검색)|대조군|\b(?:known|control|sanity)\b", re.I)


_REDIRECT_WORD = re.compile(r"(?<![A-Za-z0-9_])(?:CoreRedirects|ActiveClassRedirects|ClassRedirects|StructRedirects|EnumRedirects|PackageRedirects)(?![A-Za-z0-9_])", re.I)


def _claims(repo: Path, cfg: dict, text: str, opened, step_files: list, problems: list, warnings: list, notes: list,
            removed_step_files: list | None = None) -> None:
    from . import answercheck, claims, deltypes, refs, repomap
    try:
        rest = left()
        until = time.time() + (60.0 if rest is None else max(1.0, rest - 2.0))
        named = claims.claimed(text)
        sure = [n for n, v in named.items() if v["unused"] and not v["scoped"]]
        if sure:
            known = {re.split(r"::|\.", name)[-1] for rows in repomap.load(repo, cfg)["defs"].values() for _, _, name in rows}
            sure = [n for n in sure if n.split("::")[-1] in known]
        state = {n: claims.checked(repo, n) for n in sure}
        none = [n for n in sure if not state[n]]
        old = [n for n in sure if state[n] == "old"]
        for key, rows in (("plan.p.norecord", none), ("plan.p.oldrecord", old)):
            if rows:
                problems.append(t(key, ", ".join("`%s`" % n for n in rows[:8]), refs.call_text(("symbol_refs", {"targets": rows[:refs.MAX_TARGETS]}))))
        facts = claims.asset_facts(repo, text, until)
        if facts:
            used = {n: p for n, p in facts["users"].items() if not any(os.path.splitext(os.path.basename(x))[0] in text for x in p)}
            if used:                                  # the plan does not name these assets
                has_redirect = bool(_REDIRECT_WORD.search(text))
                listed = folder.files(repo) if folder.is_plain(repo) else tracked(repo)
                rem_files = set(removed_step_files or ()) | set(claims.to_remove(repo, text, answercheck._index(listed)))
                rem_types = set(claims.types_of_files(repo, list(rem_files)))
                rem_names = {n for n, v in named.items() if v["remove"]}
                rem_short = {deltypes.asset_name(n) for n in rem_names} | {deltypes.asset_name(n) for n in rem_types}
                blocking = {}
                advisory = {}
                for n, p in used.items():
                    is_removed = n in rem_names or n in rem_types or deltypes.asset_name(n) in rem_short
                    if is_removed and not has_redirect:
                        blocking[n] = p
                    else:
                        advisory[n] = p
                if blocking:
                    problems.append(t("claims.assets", len(facts["types"]), len(blocking), "; ".join(
                        "`%s` %s" % (n, claims._some([os.path.basename(x) for x in sorted(p)], 2)) for n, p in sorted(blocking.items())[:12])))
                if advisory:
                    warnings.append(t("claims.assets", len(facts["types"]), len(advisory), "; ".join(
                        "`%s` %s" % (n, claims._some([os.path.basename(x) for x in sorted(p)], 2)) for n, p in sorted(advisory.items())[:12])))
            if facts["late"]:
                rows = [n for n in facts["types"] if n not in facts["users"]]
                warnings.append(t("claims.assets.late", facts["unread"], facts["of"], len(rows), refs.call_text(("symbol_refs", {"targets": rows[:refs.MAX_TARGETS]}))))
        if opened is not None and not opened.unsure:
            rows = [f for f in dict.fromkeys(step_files) if (repo / f).is_file() and f.lower().endswith(claims.SOURCE) and not opened.has(repo, f)]
            if rows:
                notes.append(t("claims.unopened", len(rows), claims._some(rows)))
    except Timeout:
        raise
    except Exception as exc:                          # help beside the check, never a reason that it fails
        notes.append(t("plan.n.noclaims", exc))


def check_draft(repo: Path, cfg: dict, text: str, opened=None) -> dict:
    """Lightweight check for an inline chat plan draft without requiring a saved file or all 8 sections.
    Checks mentioned files, line quotes/citations, unused & Unreal asset deletion claims, and removal build order."""
    from . import answercheck, claims, delorder, repomap
    rows, problems, warnings, notes = [], [], [], []

    def row(item, ok, detail):
        rows.append((item, t("plan.ok") if ok else t("plan.bad"), detail))

    files = folder.files(repo) if folder.is_plain(repo) else tracked(repo)
    p = parse(text)
    step_files: list[tuple[str, str]] = []
    bad_files: list[str] = []
    if p["steps"]:
        for s in p["steps"]:
            for fp, is_new in split_files(s["files"]):
                found, why = _find_path(repo, files, fp)
                if found:
                    step_files.append((s["id"], found))
                elif not is_new:
                    bad_files.append(t("plan.p.stepfile", s["id"], why))
                else:
                    step_files.append((s["id"], fp))
    else:
        for fp in claims.to_change(text):
            if NEW_FILE.search(text[max(0, text.find(fp)):text.find(fp) + len(fp) + 30]):
                continue
            found, why = _find_path(repo, files, fp)
            if found:
                step_files.append(("draft", found))
            else:
                bad_files.append(why)
    problems += bad_files
    row(t("plan.i.files"), not bad_files, t("plan.d.files", len(step_files), len(bad_files)))

    # Quotes (`file:line >> text`) and file:line citations anywhere in the draft
    top = WORKTREE if folder.is_plain(repo) else head(repo)
    cites = []
    cite_probs: list[str] = []
    for no, line in enumerate(text.splitlines(), 1):
        for m in read_cites(line):
            ok, why = check_cite(repo, {"old": None, "new": top}, m, {})
            if not ok:
                ok2, _ = check_cite(repo, {"old": None, "new": None}, m, {})
                ok = ok or ok2
            cites.append((no, ok, why))
    bad_cites = [c for c in cites if not c[1]]
    for no, _, why in bad_cites:
        cite_probs.append(t("plan.p.cite", no, why))
    if not cites:
        c_list = answercheck.citations(text)
        if c_list:
            _, bad_ac = answercheck.check(repo, answercheck._index(files), c_list)
            for label, why in bad_ac:
                cite_probs.append("`%s`: %s" % (label, why))
    problems += cite_probs
    row(t("plan.i.cite"), not cite_probs, t("plan.d.cite", len(cites), len(bad_cites)))

    removed_step_files: list[str] = []
    data = None
    try:
        data = repomap.load(repo, cfg)
        if p["steps"]:
            for s in p["steps"]:
                s_files = [f for sid, f in step_files if sid == s["id"]]
                gone_s, _ = delorder.removed_in(s, s_files, data)
                removed_step_files.extend(sorted(gone_s))
            problems += delorder.plan_problems(repo, data, [(s, [f for sid, f in step_files if sid == s["id"]]) for s in p["steps"]], files)
        else:
            rem = claims.to_remove(repo, text, answercheck._index(files))
            removed_step_files.extend(rem)
            if rem:
                need_rows = delorder.needs(repo, data, rem)
                touched = {f for _, f in step_files} - set(rem)
                left_users = delorder.broken(need_rows, set(rem), touched)
                if left_users:
                    problems.append(t("delorder.p.left", len(left_users), delorder._examples(left_users, 5)))
    except Exception as exc:
        notes.append(t("plan.n.nomap", exc))

    _claims(repo, cfg, text, opened, [f for _, f in step_files], problems, warnings, notes, removed_step_files=removed_step_files)
    non_claim = set(bad_files) | set(cite_probs)
    claim_probs = [x for x in problems if x not in non_claim]
    row(t("plan.i.claims"), not claim_probs, t("plan.ok") if not claim_probs else t("plan.bad"))
    return {"path": "(draft)", "title": p["title"] or "draft", "rows": rows, "problems": problems, "warnings": warnings,
            "notes": notes[:20], "steps": [{"id": s["id"], "title": s["title"],
                                             "files": [f for sid, f in step_files if sid == s["id"]]} for s in p["steps"]],
            "untouched": [], "text": text}


def render(res: dict, label: str) -> str:
    L = [t("plan.c.head", label, res["path"]), "", "| %s | %s | %s |" % (t("plan.c.item"), t("plan.c.result"), t("plan.c.detail")),
         "|---|---|---|"]
    for r in res["rows"]:
        L.append("| " + " | ".join(r) + " |")
    L.append("")
    if res["warnings"]:
        L.append(t("plan.c.warn", len(res["warnings"])))
        L += ["- " + w for w in res["warnings"]]
    if res["notes"]:
        L.append(t("plan.c.notes"))
        L += ["- " + n for n in res["notes"]]
    if res["problems"]:
        L.append(t("plan.c.fix", len(res["problems"])))
        L += ["- " + p for p in res["problems"]]
    else:
        L.append(t("plan.c.pass"))
    return "\n".join(L)


# ------------------------------------------------------------------ the plan in progress
def _active_path(repo: Path) -> Path:
    return plans_dir(repo) / "active.json"


def active(repo: Path) -> dict | None:
    data = read_json(_active_path(repo))
    if not data or not all(isinstance(data.get(k), str) for k in ("label", "path")) or not isinstance(data.get("files"), list) \
            or not isinstance(data.get("steps"), list) or not all(isinstance(s, dict) and s.get("id") for s in data["steps"]):
        return None                                  # not a plan this kit registered
    return data


def use(repo: Path, cfg: dict, path: Path, label: str) -> dict:
    res = check(repo, cfg, path)
    if res["problems"]:
        return res
    task = anchor.load_task(repo)
    files = sorted({f for s in res["steps"] for f in s["files"]})
    data = {"label": label, "path": str(path), "title": res["title"], "steps": res["steps"], "files": files,
            "untouched": res["untouched"], "start_commit": head(repo), "started": dt.datetime.now().isoformat(timespec="seconds"),
            "task": task["id"] if task and task.get("status") == "active" else None, "done": []}
    d = plans_dir(repo, make=True)
    d.mkdir(parents=True, exist_ok=True)
    _active_path(repo).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    if task and task.get("status") == "active":
        task["plan"] = label
        anchor.save_task(repo, task)
    res["registered"] = True
    return res


def changed_since(repo: Path, start: str | None, extra=()) -> set:
    out = set(extra)
    if start:
        out |= {x for x in git(repo, "diff", "--name-only", "-z", "--no-renames", start, check=False).split("\0") if x}
    out |= {x for x in git(repo, "ls-files", "--others", "--exclude-standard", "-z", check=False).split("\0") if x}
    return out


def progress(repo: Path, plan: dict, extra=()) -> list:
    """[(step, done)] — done by hand, or when every file of the step changed since the plan started."""
    changed = changed_since(repo, plan.get("start_commit"), extra)
    out = []
    for s in plan["steps"]:
        done = s["id"] in plan.get("done", []) or (bool(s["files"]) and all(f in changed for f in s["files"]))
        out.append((s, done))
    return out


def remind_line(repo: Path, task: dict | None) -> str | None:
    plan = active(repo)
    if not plan:
        return None
    steps = progress(repo, plan)
    done = sum(1 for _, d in steps if d)
    nxt = next((s for s, d in steps if not d), None)
    return t("plan.remind", plan["label"], done, len(steps),
             ("%s. %s" % (nxt["id"], short(nxt["title"], 40))) if nxt else t("plan.alldone"))


def status_info(repo: Path, task: dict | None) -> dict | None:
    plan = active(repo)
    if not plan:
        return None
    steps = progress(repo, plan)
    return {"line": remind_line(repo, task), "label": plan["label"], "path": plan["path"],
            "steps": [{"id": s["id"], "title": s["title"], "done": d, "files": s["files"]} for s, d in steps]}


def gate_check(repo, cfg, *, files=None, target=None, task=None, **_):
    """Files outside the plan, files the plan says it leaves alone, steps not done (commits being made only)."""
    if target or not files:
        return []
    plan = active(Path(repo))
    if not plan:
        return []
    if plan.get("task") and task and task.get("id") and plan["task"] != task["id"]:
        return []
    out = []
    try:
        text = Path(plan["path"]).read_text(encoding="utf-8", errors="replace").replace("\\", "/")
    except OSError:
        text = ""
    inside = set(plan["files"])
    paths = [f["path"] for f in files if f["kind"] in ("code", "test", "settings", "build", "script")]
    outside = [p for p in paths if p not in inside and p not in text and os.path.basename(p) not in text]
    if outside:
        out.append(gate._finding("plan_files", "warn", outside[0], 0, "", t("plan.g.outside", plan["label"], len(outside),
                                                                            ", ".join(outside[:5])),
                                 t("plan.g.outside.fix"), "outside"))
    untouched = [f["path"] for f in files
                 if any(f["path"] == u or f["path"].endswith("/" + strip_dot(u)) for u in plan.get("untouched", []))]
    if untouched:
        out.append(gate._finding("plan_files", "warn", untouched[0], 0, "", t("plan.g.untouched", ", ".join(untouched[:5])),
                                 t("plan.g.untouched.fix"), "untouched"))
    steps = progress(Path(repo), plan, extra=[f["path"] for f in files])
    left = [s["id"] for s, d in steps if not d]
    if left:
        out.append(gate._finding("plan_steps", "warn", "", 0, "", t("plan.g.steps", plan["label"], len(left), len(steps),
                                                                   ", ".join(left[:8])),
                                 t("plan.g.steps.fix"), "steps"))
    return out


gate_check.ITEM = "plan_files"
gate.register_check(gate_check)


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("plan", help="plans in a fixed form, checked against the repository (F)")
    p.add_argument("action", choices=("new", "check", "use", "show", "list", "clear", "done"))
    p.add_argument("what", nargs="*", help="new: a task ID or a title; check, use: a label or a file; done: step IDs")
    p.add_argument("--repo", default=".")
    p.add_argument("--json", action="store_true")


def run(args) -> int:
    # registering a plan is for the commit gate, so that part still needs git
    repo = find_repo(args.repo) if args.action in ("use", "done") else folder.find_root(args.repo)
    cfg = config.load(repo)
    what = " ".join(args.what).strip()
    if args.action == "new":
        path = new(repo, cfg, what or None)
        say(t("plan.made", path))
        return 0
    if args.action in ("check", "use"):
        if not what:
            plan = active(repo)
            if not plan:
                raise Fail(t("plan.need.file"))
            what = plan["path"]
        path = locate(repo, what)
        label = path.name[:-len(".plan.md")] if path.name.endswith(".plan.md") else path.stem
        res = use(repo, cfg, path, label) if args.action == "use" else check(repo, cfg, path)
        if args.json:
            say(json.dumps({k: v for k, v in res.items() if k != "text"}, ensure_ascii=False, indent=1))
        else:
            say(render(res, label))
            if res.get("registered"):
                say(t("plan.used", label))
            elif args.action == "use":
                say(t("plan.notused"))
        return 1 if res["problems"] else 0
    if args.action == "list":
        d = plans_dir(repo)
        names = sorted(d.glob("*.plan.md")) if d.is_dir() else []
        cur = (active(repo) or {}).get("path")
        for pth in names:
            say("%s %s" % ("*" if str(pth) == cur else " ", pth))
        if not names:
            say(t("plan.none"))
        return 0
    if args.action == "clear":
        try:
            _active_path(repo).unlink()
            say(t("plan.cleared"))
        except OSError:
            say(t("plan.noactive"))
        return 0
    plan = active(repo)
    if not plan:
        say(t("plan.noactive"))
        return 0 if args.action == "show" else 1
    if args.action == "done":
        ids = [w.upper() for w in args.what]
        known = {s["id"] for s in plan["steps"]}
        bad = [i for i in ids if i not in known]
        if bad:
            raise Fail(t("plan.badstep", ", ".join(bad), ", ".join(sorted(known))))
        plan["done"] = sorted(set(plan.get("done", [])) | set(ids))
        _active_path(repo).write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    say(t("plan.show.head", plan["label"], plan["path"], (plan.get("start_commit") or "")[:10]))
    for s, d in progress(repo, plan):
        say("  [%s] %s. %s  (%s)" % ("x" if d else " ", s["id"], s["title"], ", ".join(s["files"]) or "-"))
    return 0
