"""Task descriptions: task IDs, finding the part of a document about a task, and its criteria."""
from __future__ import annotations

import os
import re
from pathlib import Path

from .lang import DOC_EXT, EXT_ALT, SKIP_DIRS
from .msg import tr
from .util import Fail, indent_of, read_file

LIST_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(.*)$")
FILE_TOKEN = re.compile(r"((?:[\w.+-]+[/\\])*[\w.+-]+\.(?:%s))(?::[\d,\s:~-]+)?" % EXT_ALT)
FILE_BARE = re.compile(r"(?<![\w./\\`-])((?:[\w.+-]+[/\\])+[\w.+-]+\.(?:%s))(?!\w)" % EXT_ALT)


CRIT_WORDS = ("완료 기준", "완료 조건", "수용 기준", "인수 기준", "인수 조건", "합격 기준", "통과 기준", "검증 기준", "acceptance",
              "definition of done", "done when", "done criteria", "success criteria", "exit criteria", "criteria",
              "requirement", "요구 사항", "요구사항", "expected", "기대 동작", "기대 결과", "test plan", "test cases")
CRIT_EXACT = ("tests", "test", "테스트", "검증", "done", "dod", "기준", "조건")
BG_WORDS = ("문제", "배경", "원인", "현상", "증상", "재현", "problem", "background", "context", "cause", "symptom",
            "motivation", "why", "repro", "current behavio", "actual", "현재 동작")
OTHER_WORDS = ("변경", "설계", "수정", "방법", "구현", "범위", "주의", "참고", "제약", "작업", "할 일", "change", "design",
               "approach", "implementation", "scope", "note", "constraint", "files", "steps", "todo", "tasks", "summary",
               "description", "요약", "설명")


def id_regex(task: str):
    """Matches the ID as a whole token; leading zeros of a trailing number do not matter (T4 = T04)."""
    m = re.fullmatch(r"(.*?)(\d+)", task.strip())
    body = re.escape(m.group(1)) + "0*" + str(int(m.group(2))) if m else re.escape(task.strip())
    return re.compile(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % body, re.I)


def lead_id(text: str, branch: bool = False) -> str | None:
    """An ID that a commit title starts with (T16: ..., [PROJ-12] ..., #45 ...) or a branch name (28-some-branch).
    A bare word with a number (UE5 ...) is taken as an ID only when a colon, a bracket or a hyphen marks it as one."""
    m = re.match(r"\s*(?:\[[^\]]*\]\s*)?([\[(]?)((?:[A-Za-z][A-Za-z0-9]{0,11}-?\d+)|#\d+)[\])]?(.?)", text)
    if m and not m.group(3).isalnum():
        ident = m.group(2)
        if branch or m.group(1) or "-" in ident or ident.startswith("#") or m.group(3) == ":":
            return ident
    m = re.match(r"(\d+)[-_]", text) if branch else None
    return m.group(1) if m else None


def doc_files(repo: Path) -> list[Path]:
    out = []
    for root, dirs, names in os.walk(str(repo)):
        depth = len(Path(root).relative_to(repo).parts)
        dirs[:] = [d for d in sorted(dirs) if depth < 4 and not d.startswith(".") and d.lower() not in SKIP_DIRS]
        out += [Path(root) / n for n in sorted(names) if os.path.splitext(n)[1].lower() in DOC_EXT]
        if len(out) > 3000:
            break
    return out


def parse_label(line: str):
    """(indent, label, rest of the line, strong, is a list item, is a heading) when the line names a part."""
    m = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
    if m:
        text = m.group(1).strip("*_ :：")
        return (0, text, "", True, False, True) if len(text) <= 60 else None
    lm = LIST_RE.match(line)
    body = lm.group(2) if lm else line.strip()
    m = re.match(r"^(\*\*|__)(.{1,50}?)(?:[:：]\s*\1|\1\s*[:：]?)\s*(.*)$", body)
    if m:
        return indent_of(line), m.group(2).strip(" :："), m.group(3).strip(), True, bool(lm), False
    m = re.match(r"^([^:：`*\[\](){}<>|]{1,40}?)\s*[:：]\s*(.*)$", body)
    if m:
        return indent_of(line), m.group(1).strip(), m.group(2).strip(), False, bool(lm), False
    return None


def label_kind(label: str, strong: bool) -> str | None:
    low = label.lower().strip()
    if any(w in low for w in CRIT_WORDS) or low in CRIT_EXACT:
        return "criteria"
    if any(w in low for w in BG_WORDS):
        return "background"
    return "other" if strong or any(low.startswith(w) for w in OTHER_WORDS) else None


def code_words(token: str) -> list[str]:
    """Words of a `code` token that look like identifiers: two capitals with a small letter, or an inner underscore."""
    return [w for w in re.findall(r"[A-Za-z_]\w{2,}", token)
            if (sum(c.isupper() for c in w) >= 2 and any(c.islower() for c in w)) or "_" in w.strip("_")]


def parse_task_text(lines: list[str], first: int, last: int, all_criteria: bool = False) -> dict:
    """Lines first+1..last of a task description -> criteria, files it names, identifiers it names."""
    cur = {"kind": "criteria" if all_criteria else "other", "indent": 10 ** 6, "rows": [], "label": ""}
    parts, fence = [cur], False
    for no in range(first + 1, last + 1):
        line = lines[no - 1]
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if not line.strip():
            continue
        lab = None if fence else parse_label(line)
        if lab:
            indent, label, rest, strong, is_list, heading = lab
            kind = label_kind(label, strong)
            if kind and (heading or not is_list or indent <= cur["indent"]):
                cur = {"kind": kind, "indent": indent if is_list else -1, "rows": [], "label": label}
                parts.append(cur)
                if rest:
                    cur["rows"].append((-1, True, rest, no))
                continue
        lm = LIST_RE.match(line)
        cur["rows"].append((indent_of(line), bool(lm), lm.group(2) if lm else line.strip(), no))

    crit_parts = [p for p in parts if p["kind"] == "criteria" and p["label"]] or ([parts[0]] if all_criteria else [])
    criteria = []
    for part in crit_parts:
        levels = [r[0] for r in part["rows"] if r[1] and r[0] >= 0]
        base = min(levels) if levels else None
        for ind, is_list, text, no in part["rows"]:
            if ind < 0 or base is None or (is_list and ind == base) or not criteria:
                criteria.append({"text": text, "details": [], "line": no})
            elif is_list:
                criteria[-1]["details"].append(text)
            else:
                criteria[-1]["text"] += " " + text          # a wrapped line
    if not criteria and not all_criteria:                   # no labelled part: take the checkboxes
        for no in range(first + 1, last + 1):
            m = re.match(r"^\s*[-*+]\s+\[[ xX]\]\s+(.*)$", lines[no - 1])
            if m:
                criteria.append({"text": m.group(1).strip(), "details": [], "line": no})

    files, words = [], []
    for part in parts:
        for _, _, text, _ in part["rows"]:
            for token in re.findall(r"`([^`\n]+)`", text):
                m = FILE_TOKEN.fullmatch(token.strip())
                if m:
                    files.append(m.group(1).replace("\\", "/"))
                elif part["kind"] != "background":
                    words += code_words(token)
            files += [m.group(1).replace("\\", "/") for m in FILE_BARE.finditer(text)]
    listed = 0
    for c in criteria:
        if re.match(r"(?i)\s*(?:테스트|test|case|케이스)\s*\d+\s*[:.)]", c["text"]):
            listed += 1
        elif (re.search(r"(?i)테스트|\btests?\b", c["text"])
              and re.search(r"(?i)추가|작성|만든다|만들어|검사|\badd|\bwrite|\bcover|\bcreate|\bverif", c["text"])):
            listed += max(1, len(c["details"]))
    return {"criteria": criteria, "files": list(dict.fromkeys(files)), "identifiers": list(dict.fromkeys(words)),
            "listed_tests": listed}


def section_end(lines: list[str], no: int, level: int, task_id: str) -> int:
    """Last line of the section that starts at line `no` (a heading of `level`, or a plain line when level is 0)."""
    m = re.fullmatch(r"(.*?)\d+", task_id)
    sibling = None
    if level == 0 and m and m.group(1):
        sibling = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?(?:\[[ xX]\]\s+)?[*_`\[(]*%s\d+(?![A-Za-z0-9])" % re.escape(m.group(1)),
                             re.I)
    for i in range(no, len(lines)):
        hm = re.match(r"^(#{1,6})\s", lines[i])
        if hm and (level == 0 or len(hm.group(1)) <= level):
            return i
        if re.match(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", lines[i]) or (sibling and sibling.match(lines[i])):
            return i
    return len(lines)


def clean_title(tail: str) -> str:
    """The title that follows a task ID in a heading, without the separator and without half an emphasis mark."""
    text = re.sub(r"^[\s:.\-–—\])]+", "", tail).strip()
    for mark in ("**", "__", "*", "_"):
        if text.endswith(mark) and text.count(mark) % 2:
            text = text[: -len(mark)].rstrip()
        if text.startswith(mark) and text.count(mark) % 2:
            text = text[len(mark):].lstrip()
    return text.rstrip(" \t:")


def find_task_text(repo: Path, task_id: str, sheet: str | None) -> dict | None:
    """The part of a document under a heading that carries the task ID, parsed. None when there is none."""
    pat = id_regex(task_id)
    paths = [Path(sheet).expanduser() if os.path.isabs(os.path.expanduser(sheet)) else repo / sheet] if sheet else doc_files(repo)
    found = []
    for path in paths:
        try:
            if path.stat().st_size > 2000000:
                continue
            lines = read_file(path)
        except OSError:
            if sheet:
                raise Fail(tr("지시서 파일을 읽지 못했다: %s") % path)
            continue
        hits = 0
        for no, line in enumerate(lines, 1):
            hm = re.match(r"^(#{1,6})\s+(.*)$", line)
            m = pat.search(hm.group(2) if hm else line)
            if not m:
                continue
            if hm:
                if m.start() > 12:
                    continue
                level, tail = len(hm.group(1)), hm.group(2)[m.end():]
            else:
                if not re.fullmatch(r"\s*(?:[-*+]\s+|\d+[.)]\s+)?(?:\[[ xX]\]\s+)?[*_`\[(]*", line[:m.start()]):
                    continue
                if not re.match(r"[*_`\])]*\s*(?:[.:)\-–—]|$)", line[m.end():]):
                    continue
                level, tail = 0, line[m.end():]
            last = section_end(lines, no, level, task_id)
            parsed = parse_task_text(lines, no, last)
            parsed.update(path=path, line=no, last=last, title=clean_title(tail), heading=level > 0)
            found.append(parsed)
            hits += 1
            if hits >= 5:
                break
    if not found:
        return None
    found.sort(key=lambda p: (not p["criteria"], not p["heading"], len(p["path"].parts), str(p["path"]), p["line"]))
    best = found[0]
    best["others"] = ["%s:%d" % (p["path"], p["line"]) for p in found[1:6]]
    return best
