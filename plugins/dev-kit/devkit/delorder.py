"""Removing files: what still needs them after each step, and an order in which every build in between passes.

    python -m devkit impact --remove <file, folder or type> ...

A file needs another one when it includes or imports it (the structure map), when it names a type that only the other file
defines, in languages that use a type of the same project without naming its file (C#, Java, Kotlin, Go, Swift), and when
it lists an Unreal module whose Build.cs goes. Not seen: a type that comes in through another include, link errors,
reflection and strings.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from pathlib import Path

from . import claims, deltypes, fileuse, folder, godotrefs, impact, profiles, refs, repomap, unityrefs
from .lang import Lang, code_mask, cs_only_member_decl_name as _cs_only_member_decl_name
from .msg import t
from .util import Fail, strip_dot

BODIES = (".c", ".cc", ".cpp", ".cxx", ".m", ".mm")
C_FAMILY = impact.HEADERS + BODIES + (".inl",)
BY_NAME = fileuse.BY_NAME                                       # these use a type of their own package without an import
MODULE = ".build.cs"
MODULE_LISTS = (MODULE, ".target.cs", ".uplugin", ".uproject", ".asmdef", ".asmref")
MAX_TYPES = 200


def _ext(path: str) -> str:
    return os.path.splitext(path)[1].lower()


def _last(name: str) -> str:
    return re.split(r"::|\.", name)[-1]


# ------------------------------------------------------------------ who needs a file that goes
def needs(repo: Path, data: dict, gone) -> list:
    """[(user, line, files, all of them must go to break it)] for every file, the removed ones too, that needs one of `gone`."""
    gone, out, texts = set(gone), [], {}
    for user, outs in sorted(data["edges"].items()):
        if not any(dep in gone for dep, _ in outs) or not (repo / user).is_file():
            continue
        lines = defaultdict(list)
        for dep, no in outs:
            if dep != user:
                lines[no].append(dep)
        whole = _ext(user) in C_FAMILY + BY_NAME           # several files behind one line: any of them will do
        for no, deps in sorted(lines.items()):
            hit = [d for d in deps if d in gone]
            if not hit or whole and len(hit) < len(deps):
                continue
            if _ext(user) in C_FAMILY:                     # the map is of the last commit: is the include still there?
                if user not in texts:
                    texts[user] = "\n".join(impact._read(repo, user))
                hit = [d for d in hit if os.path.basename(d) in texts[user]]
            if hit:
                out.append((user, no, hit, whole))
    return out + _transitive_c(repo, data, gone, out) + _asmdef_needs(repo, data, gone) + _unresolved(repo, data, gone) + _by_name(repo, data, gone)


def _asmdef_needs(repo: Path, data: dict, gone: set) -> list:
    """Unity .asmdef/.asmref files that reference a removed .asmdef (by name or GUID:)."""
    gone_asm = {f for f in gone if f.lower().endswith(".asmdef")}
    if not gone_asm:
        return []
    listed = list(data["files"])
    asm = unityrefs.parse_asmdefs(repo, listed)
    out = []
    for src, tgts in sorted(asm["edges"].items()):
        hit = [t for t in tgts if t in gone_asm and src != t]
        if hit and (repo / src).is_file():
            out.append((src, 1, hit, True))
    return out


MAX_TRANSITIVE_HOPS = 4
_DYNAMIC_LOAD = re.compile(
    r"\b(?:LoadClass|StaticLoadObject|StaticLoadClass|StaticFindObject|FindObject|FSoftClassPath|FSoftObjectPath|"
    r"FClassFinder|FObjectFinder|Type\.GetType|Resources\.Load|AddComponent|SendMessage|ResourceLoader\.load|"
    r"Addressables\.LoadAsset\w*|AssetDatabase\.LoadAsset\w*|ScriptableObject\.CreateInstance|"
    r"StartCoroutine|InvokeRepeating|Invoke|preload|load)\s*[<(]",
    re.I,
)


def _transitive_c(repo: Path, data: dict, gone: set, direct: list) -> list:
    """Bounded (up to 4-hop, cycle-safe BFS) transitive C++ header type dependencies: user includes a header chain
    reaching a removed header H, and uses a type defined exclusively in H."""
    gone_headers = [f for f in gone if _ext(f) in impact.HEADERS]
    if not gone_headers:
        return []
    all_homes: dict[str, set[str]] = defaultdict(set)
    for f, rows in data["defs"].items():
        for _, kind, name in rows:
            if kind == "type":
                all_homes[_last(name)].add(f)
    header_types: dict[str, list[str]] = defaultdict(list)
    for name, files in all_homes.items():
        if len(name) <= 2 or not (files <= gone):
            continue
        for f in files:
            if _ext(f) in impact.HEADERS:
                header_types[f].append(name)
    if not header_types:
        return []
    rev_headers: dict[str, set[str]] = defaultdict(set)
    rev_all: dict[str, set[str]] = defaultdict(set)
    for user, outs in data["edges"].items():
        if _ext(user) not in C_FAMILY:
            continue
        is_h = _ext(user) in impact.HEADERS
        for dep, _ in outs:
            if dep != user and _ext(dep) in impact.HEADERS:
                rev_all[dep].add(user)
                if is_h:
                    rev_headers[dep].add(user)
    direct_pairs = {(u, d) for u, _, deps, _ in direct for d in deps}
    cand_headers: dict[str, set[str]] = defaultdict(set)
    for h in header_types:
        visited = {h}
        frontier = rev_headers.get(h, set()) - visited
        reachable_mids: set[str] = set()
        for _ in range(MAX_TRANSITIVE_HOPS):
            if not frontier:
                break
            reachable_mids |= frontier
            visited |= frontier
            nxt: set[str] = set()
            for mid in frontier:
                nxt |= rev_headers.get(mid, set())
            frontier = nxt - visited
        for mid in reachable_mids:
            for user in rev_all.get(mid, ()):
                if user != h and (user, h) not in direct_pairs and (repo / user).is_file():
                    cand_headers[user].add(h)
    out = []
    for user, headers in sorted(cand_headers.items()):
        lines = impact._read(repo, user)
        if not lines:
            continue
        mask = code_mask(lines, Lang(user))
        for h in sorted(headers):
            types = header_types[h]
            hit_line = None
            for no, code in enumerate(mask, 1):
                if any(impact._word_in(code, name) for name in types):
                    hit_line = no
                    break
            if hit_line is not None:
                out.append((user, hit_line, [h], True))
    return out


def _dynamic_refs(repo: Path, gone: set, names: list[str]) -> list[tuple[str, int, str]]:
    """Detect string/reflection-based dynamic loads outside `gone` (LoadClass, Type.GetType, load('res://...'), etc.)."""
    probes = sorted({n for n in names if len(n) > 3} | {deltypes.asset_name(n) for n in names if len(n) > 4}
                    | {fileuse.stem(f) for f in gone if len(fileuse.stem(f)) > 3})[:200]
    if not probes:
        return []
    out: list[tuple[str, int, str]] = []
    seen: set[tuple[str, int]] = set()
    for path, rows in sorted(impact._grep(repo, *probes).items()):
        if path in gone or not repomap.language(path) or repomap._skipped(path):
            continue
        for no, text in rows:
            if (path, no) not in seen and _DYNAMIC_LOAD.search(text) and re.search(r"""["'][^"'\n]+["']""", text):
                seen.add((path, no))
                out.append((path, no, text.strip()[:140]))
                if len(out) >= 25:
                    return out
    return out


def _unresolved(repo: Path, data: dict, gone: set) -> list:
    """The same for imports that the map could not resolve: an alias like "@/lib/x", Lua, Ruby, PHP, Dart, a shell script."""
    ours = [f for f in gone if _ext(f) not in C_FAMILY + BY_NAME and repomap.language(f)]
    if not ours:
        return []
    known = {(user, no) for user, outs in data["edges"].items() for _, no in outs}
    hits = impact._grep(repo, *sorted({n for f in ours for n in fileuse.names(f)})[:400])
    calls = fileuse.lines_naming(repo, data, list(data["files"]), ours, hits, apart=True)
    return [(user, no, sorted(set(deps)), True) for user, rows in sorted(calls.items()) for no, deps in sorted(rows.items()) if (user, no) not in known]


def _by_name(repo: Path, data: dict, gone: set) -> list:
    """The same for what is used without naming its file: types and free functions in BY_NAME languages, Unreal modules."""
    where: dict = {}                                       # name -> the files that define it
    for f in gone:
        if f.lower().endswith(MODULE):
            where[os.path.basename(f)[:-len(MODULE)]] = [f]
    modules, free = set(where), _free_functions(repo, data, gone)
    if any(_ext(f) in BY_NAME and f in data["defs"] for f in gone):
        homes = defaultdict(set)
        for f, rows in data["defs"].items():
            for _, kind, name in rows:
                if kind == "type" or _last(name) in free:
                    homes[_last(name)].add(f)
        for name, files in homes.items():
            if len(name) > 2 and name not in modules and files <= gone and any(_ext(f) in BY_NAME for f in files):
                where[name] = sorted(files)
    out = []
    for path, rows in sorted(impact._grep(repo, *sorted(where)[:400]).items()) if where else []:
        listing = path.lower().endswith(MODULE_LISTS)
        if not listing and (_ext(path) not in BY_NAME or repomap._skipped(path)):
            continue
        lines = impact._read(repo, path)
        mask = lines if listing else code_mask(lines, Lang(path))      # a module stands in a string
        seen: set = set()
        for no, text in rows:
            code = mask[no - 1] if 0 < no <= len(mask) else text
            for name in where:
                if name not in seen and (name in modules) == listing and path not in where[name] and impact._word_in(code, name) \
                        and (name not in free or _calls(code, name, path, where[name])):
                    # In C#, `public CraftJudgement Judgement { get; }` declares a property/field/param named `Judgement`
                    # of a *different* type (`CraftJudgement`), not a reference to an unrelated `enum Judgement` type.
                    if not listing and name not in free and _ext(path) == ".cs" and _cs_only_member_decl_name(code, name):
                        continue
                    seen.add(name)
                    out.append((path, no, where[name], True))
    return out


def _free_functions(repo: Path, data: dict, gone: set) -> set:
    """Functions outside any type in Go, Kotlin, Swift: defined at the left edge, and no method (`func (r *T) Name`)."""
    out = set()
    for f in gone:
        rows = [(no, name) for no, kind, name in data["defs"].get(f, ()) if kind != "type"] if _ext(f) in BY_NAME else []
        lines = impact._read(repo, f) if rows else []
        out |= {_last(name) for no, name in rows if 0 < no <= len(lines) and re.match(r"(?:[a-z]+\s+)*fun[c]?\s+(?!\()", lines[no - 1])}
    return out


def _calls(code: str, name: str, user: str, homes: list) -> bool:
    """In the same folder the bare name; from another package `items.Fire` (Go) or a call."""
    if any(os.path.dirname(user) == os.path.dirname(h) for h in homes):
        return bool(re.search(r"(?<![\w$.])%s(?![\w$])" % re.escape(name), code))
    if _ext(user) == ".go":
        return any(re.search(r"\b%s\.%s(?![\w$])" % (re.escape(os.path.basename(os.path.dirname(h))), re.escape(name)), code) for h in homes)
    return bool(re.search(r"(?<![\w$])%s\s*[({]" % re.escape(name), code))


def broken(rows: list, gone: set, handled=()) -> dict:
    """{file: (line, the removed file)}: what no longer builds once `gone` is removed and `handled` is changed."""
    out: dict = {}
    for user, no, deps, whole in rows:
        if user in gone or user in handled or user in out:
            continue
        hit = [d for d in deps if d in gone]
        if hit and (not whole or len(hit) == len(deps)):
            out[user] = (no, hit[0])
    return out


# ------------------------------------------------------------------ an order that works
def order(rows: list, gone, data: dict) -> list:
    """[[group, ...], ...]: rounds of files to remove. Nothing left after a round needs what went, and the files of one
    group (a header with its .cpp, files that include each other) go together."""
    gone = set(gone)
    graph: dict = {f: set() for f in gone}
    for user, _, deps, _ in rows:
        if user in gone:
            graph[user] |= set(deps) & gone - {user}
    by_stem = defaultdict(list)
    for f in gone:
        by_stem[os.path.splitext(os.path.basename(f))[0]].append(f)
    for files in by_stem.values():
        for body in (f for f in files if _ext(f) in BODIES):
            for head in (f for f in files if _ext(f) in impact.HEADERS):
                if head in graph[body] or _module(data, head) == _module(data, body):
                    graph[body].add(head)
                    graph[head].add(body)
    group = {f: (f,) for f in gone}
    for comp in repomap.strongly_connected(sorted(graph), {f: sorted(x) for f, x in graph.items()}):
        for f in comp:
            group[f] = tuple(sorted(comp))
    left, out = set(group.values()), []
    while left:
        needed = {group[d] for g in left for f in g for d in graph[f] if group[d] != g}
        now = sorted(left - needed)
        out.append(now)
        left -= set(now)
    return out


def _module(data: dict, path: str) -> str:
    return (data["files"].get(path) or {}).get("module") or os.path.dirname(path)


def _pairs(files) -> list:
    """Lamp.h, Lamp.cpp -> "Lamp.h/.cpp"; the whole path where one name stands for two places."""
    stems: dict = {}
    for f in sorted(files, key=lambda f: (os.path.splitext(os.path.basename(f))[0], _ext(f) in BODIES, f)):
        base, ext = os.path.splitext(os.path.basename(f))
        stems.setdefault(base, []).append((ext, f))
    out = []
    for base, rows in stems.items():
        exts = [e for e, _ in rows]
        out += [f for _, f in rows] if len(set(exts)) < len(exts) else [base + "/".join(exts)]
    return out


def order_lines(rounds: list, most: int = 60) -> list:
    """One line per round; files of a group stand in brackets."""
    out, shown = [], 0
    for n, groups in enumerate(rounds, 1):
        parts = []
        for g in groups:
            if shown < most:
                names = _pairs(g)
                parts.append(names[0] if len(names) == 1 else "[" + " + ".join(names) + "]")
            shown += 1
        if parts:
            out.append("%d) %s" % (n, ", ".join(parts)))
    if shown > most:
        out.append(t("map.more", shown - most))
    return out


# ------------------------------------------------------------------ the steps of a plan
_BUILD = re.compile(r"빌드|컴파일|(?<![\w.])(?:re)?build(?:s|ing)?(?![\w])|\bcompil(?:e[sd]?|ing|ation)\b|\bubt\b|UnrealBuildTool|\bRunUAT\b|\bBuildCookRun\b|\bmsbuild\b|\bcmake\b|"
                    r"\bninja\b|\bmake\b(?!\s+(?:sure|certain|it|the|a)\b)|\bxcodebuild\b|\bcargo\b|\bgo\s+(?:build|test|vet|run)\b|\bdotnet\b|\btsc\b|\bgradlew?\b|\bmvnw?\b|\bpytest\b|"
                    r"\bunittest\b|\bctest\b|\b(?:npm|yarn|pnpm)\s+(?:run\s+)?(?:build|test|lint)\b|\bRunTests\b", re.I)
_NOT_BUILD = re.compile(r"[\w./\\:-]*\.(?:build|target)\.cs\b|[\w./\\:-]*\.(?:log|txt|md|json)\b|\bgit\s[^`\n]*|\b(?:grep|rg|findstr|ls|cat|find)\s[^`\n]*", re.I)
_NO_BUILD = re.compile(r"(?:빌드|컴파일)(?:는|은|를|을|도)?\s*(?:아직\s*)?(?:하지\s*않|안\s*(?:한|하|돌)|(?:돌리|실행하)지\s*않|생략|건너|없이|미룬|미루|나중|마지막)|(?:나중|마지막)에[^.,;\n]{0,20}(?:빌드|컴파일)|"
                       r"\b(?:no|without(?:\s+an?|\s+the)?|skip(?:s|ping)?(?:\s+the)?|not|don't|doesn't)\s+(?:yet\s+)?(?:run\s+)?(?:an?\s+|the\s+)?(?:re)?(?:build|compil)\w*|"
                       r"\b(?:re)?build\s+(?:later|only\s+(?:after|at|in)|at\s+the\s+end)\b", re.I)


def builds(check: str, step: str = "") -> bool:
    """The check of a step runs a build or tests, so the code must hold together at that point."""
    commands = [m.group(1) for m in re.finditer(r"`([^`\n]+)`", check)]
    words = re.sub(r"`([^`\n]+)`", lambda m: " build " if _BUILD.search(_NOT_BUILD.sub(" ", m.group(1))) else " ", check)
    if not commands:
        words = _NOT_BUILD.sub(" ", words)
    for clause in re.split(r"[.,;()\n]", words):
        others = [x for x in re.findall(r"\bS\d+", clause, re.I) if x.upper() != step.upper()]
        if not others and _BUILD.search(_NO_BUILD.sub(" ", clause)):      # "the build is run in S9" is about another step
            return True
    return False


_CLAUSE = re.compile(r"(?<=고)\s+|(?<=지만)\s+|(?<=며)\s+|(?<=[,;])\s+|\s+(?:and\s+then|but|while)\s+")
_MARK = re.compile(r"[`'\"*]*\s*\(([^()\n]{1,60})\)")


def _parts(sentence: str) -> list:
    """The clauses of a sentence; "`A.h`, `A.cpp`를 삭제" is one, and `A.h/.cpp` is written out."""
    out, names = [], ""
    sentence = claims.FILE.sub(lambda m: m.group(0) if not m.group(2) else ", ".join(claims._files(m.group(0))), sentence)
    for part in _CLAUSE.split(sentence):
        if part and claims._only_names(part) and len(names) < 2000:
            names += part + " "
        else:
            out.append(names + part)
            names = ""
    return out + ([names] if names else [])


def _file_goes(part: str, written: str) -> bool:
    """The file goes, not a line about it: "`Room.cpp`에서 `Key.h` include 제거" removes no file."""
    part = re.sub(r"\([^()]*\)", " ", part)
    at = part.find(written)
    after = part[at + len(written):] if at >= 0 else ""
    verb = claims._REMOVE.search(after)
    return claims._goes(part, written) and not re.search(claims._PART, after[:verb.start()] if verb else after[:30], re.I)


def _edits(said: str) -> bool:
    return claims._changes(said) or bool(re.search(r"정리|뺀다|빼고|끊|떼어|대체|치환|\b(?:clean|detach|swap|switch)", said, re.I))


def _is(path: str, written: str) -> bool:
    written = strip_dot(written.replace("\\", "/"))
    return path == written or path.endswith("/" + written)


def removed_in(step: dict, files: list, data: dict) -> tuple:
    """(the files of a step that it takes away, the ones it changes, with those its text names)"""
    marked = [m.group(1) for m in claims.FILE.finditer(step["files"])
              for x in [_MARK.match(step["files"], m.end())] if x and claims._REMOVE.search(x.group(1))]
    if marked:
        gone = {f for f in files if any(_is(f, w) for w in marked)}
        return gone, set(files) - gone
    whole, gone, changed, types, within = False, set(), set(), set(), False
    title = step["title"]
    for s in [s for s, _ in claims.sentences(step["change"])] + [title]:
        for part in _parts(s):
            if s is title and within:                      # "HP 파일 삭제 준비" over "호출 3개를 지운다": the text says what goes
                continue
            within = within or _edits(part) and bool(re.search(claims._PART, part, re.I))
            written = claims._files(part)
            named = {f for f in files for w in written if _is(f, w)}
            if claims._removes(part):
                whole = whole or claims._takes_away(re.sub(r"\([^()]*\)", " ", part), files)
                gone |= {f for f in files for w in written if _is(f, w) and _file_goes(part, w)}
                types |= {n.split("::")[-1] for n, v in claims.claimed(part).items() if v["remove"]}
            elif s is not title and _edits(part):
                changed |= named
    for f in files:                                        # "remove `UFoo`": the header that defines only that, and its .cpp
        own = {_last(name) for _, kind, name in data["defs"].get(f, ()) if kind == "type"}
        if own and own <= types:
            stem = os.path.splitext(os.path.basename(f))[0]
            gone |= {x for x in files if os.path.splitext(os.path.basename(x))[0] == stem}
    gone = (set(files) if whole else gone) - (changed - gone)
    return gone, set(files) - gone


def only_removes(step: dict, files: list) -> bool:
    return len(removed_in(step, files, {"defs": {}})[0]) == len(files)


def _inside(files: list, path: str) -> list:
    return [f for f in files if f == path or f.startswith(path.rstrip("/") + "/")]


def plan_problems(repo: Path, data: dict, steps: list, listed: list) -> list:
    """steps: [(a step of plan.parse, the files it lists)]. What a build between the steps would trip over."""
    stages, everything, touched = [], set(), set()
    known = set(data["files"])
    for step, paths in steps:
        files = [f for p in paths for f in (_inside(listed, p) or [p])]
        gone, changed = removed_in(step, files, data)
        for w in (w for s, _ in claims.sentences(step["change"]) if _edits(s) for w in claims._files(s)):
            changed |= {f for f in known if _is(f, w)}     # "and take the include out of `B.cpp`"
        changed -= gone
        stages.append((step, gone, changed))
        everything |= gone
        touched |= changed
    if not everything:
        return []
    rows = needs(repo, data, everything)
    left = broken(rows, everything, touched)               # nothing in the plan takes care of these
    gone, changed, late = set(), set(), []
    for step, out, edits in stages:
        gone |= out
        changed |= edits
        bad = {f: x for f, x in broken(rows, gone, changed).items() if f not in left} if builds(step["check"], step["id"]) else {}
        if bad:
            late.append((step["id"], bad))
    out = []
    if late:
        first = sorted({f for _, bad in late for f in bad if f not in everything})
        out.append(t("delorder.p.order", "; ".join("%s: %s" % (sid, t("delorder.files", len(bad), _examples(bad, 2 if len(late) < 4 else 1))) for sid, bad in late[:12]) + (" ..." if len(late) > 12 else ""),
                     (t("delorder.first", ", ".join(_pairs(first)[:12])) + " " if first else "") + " → ".join(order_lines(order(rows, everything, data)))))
    if left:
        out.append(t("delorder.p.left", len(left), _examples(left, 5)))
    return out


def _examples(bad: dict, most: int) -> str:
    rows = ["`%s:%d` → `%s`" % (os.path.basename(f), no, os.path.basename(dep)) for f, (no, dep) in sorted(bad.items())]
    return ", ".join(rows[:most]) + (" ..." if len(rows) > most else "")


# ------------------------------------------------------------------ code_impact with a list to remove
def expand(repo: Path, cfg: dict, data: dict, given: list) -> tuple:
    """(files, {what was given: why it stands for no file}, {type: its files}) for paths, folders, "A.h/.cpp" and type names."""
    listed = refs._files(repo)
    files, bad, types = [], {}, {}
    names = [g for g in given if re.fullmatch(r"\w+", g)]
    real = impact.real_names(repo, cfg, data, names) if names else {}
    homes = defaultdict(list)
    for f, rows in data["defs"].items():
        for _, kind, name in rows:
            if kind == "type":
                homes[_last(name)].append(f)
    for g in given:
        path = strip_dot((folder.rel(repo, g) or g).replace("\\", "/")).strip("/")
        got = _inside(listed, path)
        if not got:
            m = re.fullmatch(r"(.+)(\.\w+)((?:\s?/\s?\.\w+)+)", path)      # Lamp.h/.cpp
            wanted = [m.group(1) + e for e in [m.group(2)] + re.findall(r"\.\w+", m.group(3))] if m else [path]
            for w in wanted:
                hits = [f for f in listed if f.endswith("/" + w) or f == w]
                if len(hits) > 1:
                    bad[g] = t("map.ambiguous", w, ", ".join(sorted(hits)[:4]))
                got += hits if len(hits) == 1 else []
        if not got and g not in bad:
            name = real.get(g, _last(g))
            at = sorted(set(homes.get(name, ())))
            named = [] if at else fileuse.called(listed, g)            # "CombatLog": the name of a header, not of a type
            if named and all(f == named[0] or fileuse.pair(f, named[0]) or _module(data, f) == _module(data, named[0]) and {_ext(f), _ext(named[0])} <= set(C_FAMILY)
                             for f in named):
                got = types[g] = named
            elif named:
                bad[g] = t("map.ambiguous", g, ", ".join(named[:4]))
            if len(at) == 1:
                stem = os.path.splitext(os.path.basename(at[0]))[0]
                got = [at[0]] + [f for f in listed if f != at[0] and _ext(f) in C_FAMILY and os.path.splitext(os.path.basename(f))[0] == stem
                                 and _module(data, f) == _module(data, at[0])]
                types[g] = got
            elif at:
                bad[g] = t("map.ambiguous", name, ", ".join(at[:4]))
        if got:
            files += got
        else:
            bad.setdefault(g, t("map.nopath", g))
    return list(dict.fromkeys(files)), bad, types


def remove_impact(repo: Path, cfg: dict, given: list, until: float) -> dict:
    data = repomap.load(repo, cfg)
    files, bad, by_type = expand(repo, cfg, data, given)
    if not files:
        raise Fail("; ".join(bad.values()) or t("arg.need", "remove", "remove", "[\"Source/Old.h\"]"))
    gone = set(files)
    here = {_last(name) for f in files for _, kind, name in data["defs"].get(f, ()) if kind == "type"}
    here = {n for n in here if len(n) > 2}
    twice = {_last(name) for f, rows in data["defs"].items() if f not in gone for _, kind, name in rows if kind == "type"} & here
    names = sorted(here - twice) + sorted(twice)
    looked, hits, skipped, checked, settings = [], {}, 0, 0, set()
    for i in range(0, min(len(names), MAX_TYPES), refs.MAX_TARGETS):
        looked += refs.many(repo, cfg, names[i:i + refs.MAX_TARGETS])["rows"]
    rows = needs(repo, data, gone)
    outside: dict = defaultdict(dict)                      # file -> {line: (text, include)}
    for user, no, _, _ in rows:
        if user not in gone:
            lines = impact._read(repo, user)
            outside[user][no] = lines[no - 1].strip() if 0 < no <= len(lines) else ""
    needing = set(outside)
    for name, r in looked:
        if r["mode"] != "symbol":
            continue
        a = r["assets"]
        skipped, checked = max(skipped, a["skipped"]), max(checked, a["checked"])
        users = [p for p in a["hits"] if p not in gone and not refs.is_settings(p)]
        settings.update(p for p in a["hits"] if p not in gone and refs.is_settings(p))
        if users:
            hits[name] = users
        for p in r["code"] + r["tests"] + r["defs"]:       # a "definition" out there is a forward declaration
            if p["path"] not in gone and (name not in twice or p["path"] in needing):      # another type of that name may be meant
                if _ext(p["path"]) == ".cs" and _cs_only_member_decl_name(p.get("text") or "", name):
                    continue
                outside[p["path"]].setdefault(p["line"], p["text"])
    prof = profiles.active(cfg, list(data["files"]))
    pname = getattr(prof, "NAME", "")
    all_files = refs._files(repo)
    if hits and pname == "Unreal":     # a name inside another name, or the same class of another module
        real = claims.types_of_files(repo, files)
        got = deltypes.asset_users(repo, all_files, {v[0]: (v[1], v[2], "") for v in real.values()}, until)
        hits = {n: [p for p in users if p not in gone] for n, users in got["users"].items()}
        hits = {n: users for n, users in hits.items() if users}
        skipped = max(skipped, got["unread"])
    elif pname == "Unity":
        gmap = unityrefs.load_guid_map(repo, all_files)
        utargets = {os.path.basename(f): gmap[f] for f in files if f in gmap}
        if utargets:
            got = unityrefs.asset_users(repo, all_files, utargets, until)
            for n, users in got["users"].items():
                clean_u = [p for p in users if p not in gone]
                if clean_u:
                    hits[n] = sorted(set(hits.get(n, ())) | set(clean_u))
            skipped = max(skipped, got["unread"])
            checked = max(checked, got["of"])
        # Also check UnityEvent m_MethodName callbacks for methods defined inside removed C# files.
        # Filter out universal Unity lifecycle / generic names, and require the asset to actually reference
        # the removed script's GUID (when known) so unrelated prefabs with the same method name are not false-flagged.
        _SKIP_UE_METHODS = frozenset({
            "Awake", "Start", "Update", "FixedUpdate", "LateUpdate", "OnEnable", "OnDisable",
            "OnDestroy", "OnValidate", "OnApplicationQuit", "OnApplicationPause", "OnGUI",
            "Reset", "Init", "Initialize", "Setup", "Open", "Close", "Show", "Hide",
            "Dispose", "Clear", "Refresh", "Run", "Play", "Stop", "Pause", "Resume", "Tick",
        })
        _CS_PUB_METHOD = re.compile(
            r"^\s*(?:public|internal|protected|private)\s+(?:(?:virtual|override|async|new|sealed)\s+)*"
            r"(?:void|bool|int|float|double|string|IEnumerator|[A-Z][A-Za-z0-9_<>\[\]?]*)\s+([A-Za-z_]\w*)\s*\(",
            re.M,
        )
        method_to_guids: dict[str, set[str]] = defaultdict(set)
        for f in files:
            if not f.lower().endswith(".cs"):
                continue
            fg = gmap.get(f, "")
            found_mns = set()
            for _, kind, name in data["defs"].get(f, ()):
                if kind != "type":
                    found_mns.add(_last(name))
            cs_lines = impact._read(repo, f)
            if cs_lines:
                cs_mask = "\n".join(code_mask(cs_lines, Lang(f)))
                for m in _CS_PUB_METHOD.finditer(cs_mask):
                    found_mns.add(m.group(1))
            for mn in found_mns:
                if len(mn) > 2 and mn not in _SKIP_UE_METHODS:
                    if fg:
                        method_to_guids[mn].add(fg)
                    else:
                        method_to_guids.setdefault(mn, set())
        if method_to_guids:
            mgot = unityrefs.method_users(repo, all_files, sorted(method_to_guids), until)
            u_items, _, _ = unityrefs.update_asset_index(repo, all_files, until)
            for mn, users in mgot["users"].items():
                req_guids = method_to_guids[mn]
                clean_u = []
                for p in users:
                    if p in gone:
                        continue
                    if req_guids:
                        asset_guids = set((u_items.get(p) or (0, 0, (), ()))[2])
                        if not (asset_guids & req_guids):
                            continue
                    clean_u.append(p)
                if clean_u:
                    key = f"UnityEvent:{mn}"
                    hits[key] = sorted(set(hits.get(key, ())) | set(clean_u))
    elif pname == "Godot":
        gtargets = {}
        for f in files:
            pr = godotrefs.probes_for_files(repo, all_files, [f])
            if f.lower().endswith(".gd"):
                try:
                    pr += godotrefs.gd_classes_in("\n".join(impact._read(repo, f)))
                except Exception:
                    pass
            if pr:
                gtargets[os.path.basename(f)] = list(dict.fromkeys(pr))
        if gtargets:
            got = godotrefs.asset_users(repo, all_files, gtargets, until)
            for n, users in got["users"].items():
                clean_u = [p for p in users if p not in gone]
                if clean_u:
                    hits[n] = sorted(set(hits.get(n, ())) | set(clean_u))
            skipped = max(skipped, got["unread"])
            checked = max(checked, got["of"])
    dynamic = _dynamic_refs(repo, gone, names)
    return {"files": files, "bad": bad, "by_type": by_type, "types": names[:MAX_TYPES], "left": names[MAX_TYPES:], "twice": sorted(twice),
            "outside": {f: sorted(x.items()) for f, x in sorted(outside.items())}, "needing": sorted(needing), "assets": hits, "settings": sorted(settings),
            "dynamic": dynamic, "checked": checked, "skipped": skipped,
            "rounds": order(rows, [f for f in files if repomap.language(f) or f.lower().endswith((MODULE, ".asmdef", ".asmref"))], data)}


def render(res: dict, limit: int = 35) -> str:
    used = {p for users in res["assets"].values() for p in users}
    L = [t("delorder.head", len(res["files"]), len(res["types"]), len(res["outside"]), len(used)), t("impact.approx")]
    for g, files in res["by_type"].items():
        L.append(t("delorder.given", g, ", ".join(files)))
    if res["bad"]:
        L.append(t("delorder.bad", "; ".join("%s (%s)" % x for x in list(res["bad"].items())[:10])))
    if res["assets"]:
        L.append(t("delorder.assets", len(used)))
        for n, users in sorted(res["assets"].items()):
            L.append("    %s: %s" % (n, ", ".join(sorted(users)[:4]) + (" (+%d)" % (len(users) - 4) if len(users) > 4 else "")))
    elif res["checked"]:
        L.append(t("delorder.assets.none", res["checked"]))
    if res["settings"]:
        L.append(t("delorder.settings", len(res["settings"]), ", ".join(res["settings"][:8]) + (" ..." if len(res["settings"]) > 8 else "")))
    if res["skipped"]:
        L.append("  " + t("refs.assets.skipped", res["skipped"]))
    if res["left"]:
        L.append(t("refs.many.left", MAX_TYPES, ", ".join(res["left"][:10])))
    if res["outside"]:
        L.append(t("delorder.outside", len(res["outside"])))
        short = sum(len(x) for x in res["outside"].values()) > 20      # then one line for each file
        rows = []
        for f in sorted(res["outside"], key=lambda f: (f not in res["needing"], f)):
            places = res["outside"][f]
            for no, text in places[:1] if short else places:
                rest = ", ".join("%d" % n for n, _ in places[1:9]) + (" ..." if len(places) > 9 else "") if short else ""
                rows.append("    %s:%d >> %s%s" % (f, no, text[:160], " " + t("delorder.lines", rest) if rest else ""))
        L += rows[:limit]
        if len(rows) > limit:
            L.append("    " + t("map.more", len(rows) - limit))
    else:
        L.append(t("delorder.outside.none"))
    if res.get("dynamic"):
        L.append(t("delorder.dynamic", len(res["dynamic"])))
        for f, no, text in res["dynamic"][:10]:
            L.append("    %s:%d >> %s" % (f, no, text))
    if res["twice"]:
        L.append("  " + t("delorder.twice", len(res["twice"]), ", ".join(res["twice"][:8])))
    if res["rounds"]:
        L.append(t("delorder.order.after" if res["needing"] else "delorder.order"))
        L += ["  " + x for x in order_lines(res["rounds"])]
        L.append(t("delorder.how"))
    L.append(t("delorder.limit"))
    return "\n".join(L)
