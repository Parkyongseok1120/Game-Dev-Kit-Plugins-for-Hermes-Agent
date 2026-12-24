#!/usr/bin/env python3
"""A partial plan check for folders that are not git repositories (the dev-plan skill's fallback).

`plan check` needs a git repository. Where there is none, this script checks what can be checked from the plan file
and the project folder alone:
  1. every `path:line >> text` quote in section 2 is on that line of that file (spaces and tabs are not compared),
  2. every criterion C1..Cn of section 1 is named by at least one step,
  3. no step lists more than 5 files,
  4. every file a step lists exists, unless it is marked as a new file.

    python verify_plan_quotes.py <plan file> [--root <project folder>]

Paths in the plan are read against --root (default: the current folder). The last line starts with OK or FAIL.
Exit 0 when everything passes, 1 when something does not, 2 when the plan or the folder cannot be read.
Needs Python 3.8 or newer and nothing else.
"""
import argparse
import re
import sys
from pathlib import Path

MAX_FILES = 5
NEW_FILE = ("(새 파일)", "(new file)")
QUOTE = re.compile(r"^[-*]\s+`(.+?):(\d+)\s*>>\s?(.*)`\s*$")
SECTION = re.compile(r"^##\s+(\d+)\.", re.M)
STEP = re.compile(r"^###\s+(S\d+)\.", re.M)
FILES = re.compile(r"^-\s*(?:파일|Files?)\s*:(.*)$", re.M)
MEETS = re.compile(r"^-\s*(?:충족하는 기준|Meets|Criteria)\s*:(.*)$", re.M)


def norm(s):
    return " ".join(s.split())


def sections(text):
    """{number: body} of the `## N.` sections."""
    marks = list(SECTION.finditer(text))
    return {int(m.group(1)): text[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(text))]
            for i, m in enumerate(marks)}


def read_lines(path):
    return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")     # a console that cannot show a character must not stop the check
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Partial plan check for folders that are not git repositories.")
    ap.add_argument("plan")
    ap.add_argument("--root", default=".")
    args = ap.parse_args()
    plan, root = Path(args.plan), Path(args.root)
    if not root.is_dir():
        print("FAIL: not a folder: %s" % root)
        return 2
    try:
        text = plan.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        print("FAIL: cannot read the plan: %s" % exc)
        return 2

    problems = []
    parts = sections(text)

    quotes = 0
    cache = {}
    for raw in parts.get(2, "").splitlines():
        m = QUOTE.match(raw.strip())
        if not m:
            continue
        quotes += 1
        rel, lineno, quote = m.group(1).strip(), int(m.group(2)), m.group(3)
        if rel not in cache:
            try:
                cache[rel] = read_lines(root / rel)
            except OSError:
                cache[rel] = None
        lines = cache[rel]
        if lines is None:
            problems.append("MISMATCH %s:%d  the file cannot be read under %s" % (rel, lineno, root))
        elif not 1 <= lineno <= len(lines):
            problems.append("MISMATCH %s:%d  the file has %d lines" % (rel, lineno, len(lines)))
        elif norm(quote) not in norm(lines[lineno - 1]):
            near = [n for n in range(max(1, lineno - 5), min(len(lines), lineno + 5) + 1)
                    if norm(quote) and norm(quote) in norm(lines[n - 1])]
            hint = "  (that text is on line %s)" % ", ".join(str(n) for n in near) if near else ""
            problems.append("MISMATCH %s:%d%s\n  plan: %s\n  file: %s" % (rel, lineno, hint, quote, lines[lineno - 1].strip()))
    if quotes == 0:
        problems.append("section 2 has no `path:line >> text` quote")

    criteria = sorted(set(re.findall(r"^[-*]\s+(C\d+)\.", parts.get(1, ""), re.M)), key=lambda c: int(c[1:]))
    if not criteria:
        problems.append("section 1 has no criterion (`- C1. ...`)")

    met = set()
    marks = list(STEP.finditer(text))
    if not marks:
        problems.append("no step (`### S1. ...`)")
    for i, m in enumerate(marks):
        name = m.group(1)
        body = text[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(text))]
        nxt = re.search(r"^##\s", body, re.M)      # a step ends where the next section starts
        if nxt:
            body = body[:nxt.start()]
        fm = FILES.search(body)
        line = fm.group(1) if fm else ""
        files = [(f.group(1).strip(), line[f.end():f.end() + 14].lstrip().startswith(NEW_FILE))
                 for f in re.finditer(r"`([^`]+)`", line)]
        if not files:                               # paths written without backticks, separated by commas
            for part in line.split(","):
                is_new = any(mark in part for mark in NEW_FILE)
                for mark in NEW_FILE:
                    part = part.replace(mark, "")
                if part.strip():
                    files.append((part.strip(), is_new))
        if not files:
            problems.append("%s: no file listed" % name)
        if len(files) > MAX_FILES:
            problems.append("%s: %d files (at most %d a step)" % (name, len(files), MAX_FILES))
        for rel, is_new in files:
            if not is_new and not (root / rel).exists():
                problems.append("%s: no such file under %s: %s" % (name, root, rel))
        for mm in MEETS.finditer(body):
            met.update(re.findall(r"C\d+", mm.group(1)))
    for c in criteria:
        if c not in met:
            problems.append("%s is not named by any step" % c)

    for p in problems:
        print(p)
    print("%s: %d quote(s), %d criteria, %d step(s), %d problem(s)"
          % ("OK" if not problems else "FAIL", quotes, len(criteria), len(marks), len(problems)))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
