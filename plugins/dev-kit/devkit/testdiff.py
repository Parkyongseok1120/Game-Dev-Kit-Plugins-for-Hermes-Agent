"""What a change did to the tests: new tests, removed or rewritten assertions, early returns, skip marks."""
from __future__ import annotations

import difflib
import re

from .gitio import file_at
from .lang import (MIXED_RE, RETURN_RE, STRING_RE, TEST_UNIT_RE, WEAKEN_RE, Lang, chain_at, condition_text,
                   is_test_unit, ue_test_names, unit_name, units_of)
from .util import norm


def analyze_tests(repo, old: str | None, new: str, files: list[dict]) -> dict:
    res = {"new_tests": [], "skips": [], "removed": [], "changed": [], "markers": [], "deleted_files": [],
           "no_units": [], "mixed": []}
    for f in files:
        if f["binary"] or f["kind"] not in ("test", "code"):
            continue
        pure = f["kind"] == "test"
        if f["status"] == "D":
            if pure:
                res["deleted_files"].append(f["path"])
            continue
        lines = file_at(repo, f.get("rev", new), f["path"])
        if lines is None:
            continue
        if not pure:                         # a code file matters here only when tests live inside it
            if not MIXED_RE.search("\n".join(lines)):
                continue
            res["mixed"].append(f["path"])
        lang = Lang(f["path"])
        add, dele, new_file = f["add_lines"], f["del_lines"], f["status"] == "A"
        units, ue = units_of(lines, lang), ue_test_names(lines)
        old_lines = (file_at(repo, old, f["old_path"]) or []) if old and not new_file else []
        old_units, old_ue = units_of(old_lines, lang), ue_test_names(old_lines)

        def in_test(no: int, us: list[dict]) -> bool:
            return pure or any(is_test_unit(u) for u in chain_at(us, no))

        def owner(no: int, us: list[dict], names: dict) -> str:
            """Name of the test a line belongs to (of the innermost function when it is not inside a test)."""
            chain = chain_at(us, no)
            return unit_name(next((u for u in chain if is_test_unit(u)), chain[-1])["text"], names) if chain else ""

        def asserts_in(unit: dict, start: int | None = None) -> int:
            return sum(lang.is_assert(lines[i - 1]) for i in range(start or unit["open"], unit["close"] + 1))

        # tests that did not exist before: compared by name, so a reworded declaration is not a new test
        before = {name for name, _ in old_ue.values()}
        before |= {unit_name(u["text"], old_ue) for u in old_units if TEST_UNIT_RE.search(u["text"])}
        taken = set()
        for cls, (name, decl) in ue.items():
            unit = next((u for u in units if re.search(r"\b%s::RunTest\b" % re.escape(cls), u["text"])), None)
            if unit:
                taken.add(unit["head"])
            if name not in before:
                res["new_tests"].append({"name": name, "file": f["path"], "line": decl,
                                         "asserts": asserts_in(unit) if unit else None})
        for unit in units:
            if unit["head"] in taken or not TEST_UNIT_RE.search(unit["text"]):
                continue
            name = unit_name(unit["text"], ue)
            if name not in before:
                res["new_tests"].append({"name": name, "file": f["path"], "line": unit["head"], "asserts": asserts_in(unit)})
        if not units and pure:
            res["no_units"].append(f["path"])
            for no, text in sorted(add.items()):
                m = re.match(r"\s*(?:(?:it|test|specify|scenario)\s*\(?\s*[\"'](.+?)[\"']|def\s+(test_\w+))", text)
                if m:
                    res["new_tests"].append({"name": m.group(1) or m.group(2), "file": f["path"], "line": no,
                                             "asserts": None})

        # a new `return` (not `return false`) that leaves assertions of the same function unreached
        for no, text in sorted(add.items()):
            if not RETURN_RE.search(re.sub(r"\byield\s+return\b", "", lang.code(text))):
                continue
            chain = chain_at(units, no)
            if not chain or not in_test(no, units):
                continue
            unit = chain[-1]
            after = asserts_in(unit, no + 1)
            if not after or (lang.brace and no < unit["open"]):
                continue
            test = next((u for u in chain if is_test_unit(u)), None)
            name = unit_name((test or unit)["text"], ue)
            existing = name in before if test else not any(n in add for n in range(unit["head"], unit["open"] + 1))
            res["skips"].append({"file": f["path"], "line": no, "text": norm(text), "asserts_after": after, "test": name,
                                 "condition": condition_text(lines, lang, unit, no), "existing": existing and not new_file})

        # skip marks and assertions turned into comments
        for no, text in sorted(add.items()):
            if in_test(no, units) and (WEAKEN_RE.search(text) or lang.commented_assert(text)):
                test = marker_owner(lines, units, ue, no)
                res["markers"].append({"file": f["path"], "line": no, "text": norm(text), "test": test,
                                       "existing": not new_file and bool(test) and (test in before or bare_name(test) in before),
                                       "commented": lang.commented_assert(text)})
        if new_file:
            continue

        # assertions that were removed or rewritten, matched only inside the test of the same name
        gone = [(no, norm(t), owner(no, old_units, old_ue)) for no, t in sorted(dele.items())
                if lang.is_assert(t) and in_test(no, old_units)]
        came = [(no, norm(t), owner(no, units, ue)) for no, t in sorted(add.items())
                if lang.is_assert(t) and in_test(no, units)]
        came_keys, gone_keys, used = {(t, o) for _, t, o in came}, {(t, o) for _, t, o in gone}, set()
        slow = len(gone) * len(came) > 40000
        for no, text, own in gone:
            if (text, own) in came_keys:
                continue                     # only moved or re-indented inside the same test
            key = STRING_RE.search(text)
            best, score = None, 0.0
            for j, (_, other, other_own) in enumerate(came):
                if j in used or other_own != own or (other, other_own) in gone_keys:
                    continue
                other_key = STRING_RE.search(other)
                if key and other_key and len(key.group(1)) >= 6 and key.group(1) == other_key.group(1):
                    s = 1.0
                elif slow:
                    continue
                else:
                    s = difflib.SequenceMatcher(None, text, other).ratio()
                if s > score:
                    best, score = j, s
            entry = {"file": f["old_path"], "line": no, "text": text, "test": own}
            if best is not None and score >= 0.6:
                used.add(best)
                entry.update(new_file=f["path"], new_line=came[best][0], new_text=came[best][1])
                res["changed"].append(entry)
            else:
                res["removed"].append(entry)
    return res


def bare_name(name: str) -> str:
    """A test name without a disabling prefix (GoogleTest's DISABLED_), so a renamed test is still the old one."""
    return re.sub(r"(^|[.:])DISABLED_", r"\1", name)


def marker_owner(lines: list[str], units: list[dict], ue: dict, no: int) -> str:
    """Name of the test a skip mark belongs to: the test around the line, or the first test declared below it
    (an attribute or a decorator stands above its function)."""
    around = [u for u in chain_at(units, no) if is_test_unit(u)]
    if around:
        return unit_name(around[0]["text"], ue)
    below = sorted((u for u in units if u["head"] >= no and is_test_unit(u)), key=lambda u: u["head"])
    if below and below[0]["head"] - no <= 4:
        return unit_name(below[0]["text"], ue)
    return ""
