"""E. Impact: what else to look at when changing a file or a symbol. Where it is defined, where it is used (code and
tests apart, hits inside comments and strings left out), which files include or import it, which files changed with
it, what marks make it visible to other code, the engine or the network, and the related tests.

    python -m devkit impact <symbol>          a function, type, field ... (AThing::Fire and Server.Handle work too)
    python -m devkit impact <file>            a tracked file
    python -m devkit impact ... --limit 60    lines of places at most; past that, counts per file
    python -m devkit impact --remove <file, folder or type> ...    removing several files at once (delorder.py)

Uses come from `git grep -w` over the working tree; the include graph and the history from the structure map of HEAD.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from . import config, folder, profiles, repomap
from .gitio import run_git
from .lang import Lang, code_mask, kind_of
from .msg import names, t
from .util import Fail, decode, say, short

GENERAL_SURFACE = (
    (r"^\s*export\s", "general.export"),
    (r"^\s*pub(?:\s*\([^)]*\))?\s", "general.pub"),
    (r"^\s*(?:\[[^\]]*\]\s*)*public\s", "general.public"),
    (r"\b(?:virtual|override|abstract)\b|^\s*(?:export\s+)?interface\s|^\s*(?:pub\s+)?trait\s", "general.virtual"),
    (r"\[\s*(?:Serializable|System\.Serializable|DataContract|DataMember|JsonProperty)\b|@Serializable\b|"
     r"#\[derive\([^)]*Serialize|`json:\"|@JsonProperty", "general.serial"),
)
HEADERS = (".h", ".hh", ".hpp", ".hxx")
DECL_BEFORE = re.compile(r"(?:^|[\s(,])(?:[\w:<>,]+[\s*&]+|[*&]\s*)$")       # a type in front: `float Health`, `void Fire(`
DECL_AFTER = re.compile(r"\s*(?:\([^;{}]*\)\s*(?:const\s*)?(?:override\s*)?(?:final\s*)?(?:=\s*0\s*)?[;{]|\([^;{}]*$|"
                        r"\s*(?:=[^;]*)?;|\s*\[[^\]]*\]\s*;)")
BODY_AFTER = re.compile(r"\s*(?:<[^()]*>)?\s*\([^;]*\)\s*(?:const\s*|override\s*|final\s*|noexcept\s*|throws\s+[\w.,\s]+|"
                        r":\s*[\w<>\[\]?.]+\s*|->\s*[^{;]+)*(?:\{|=>|$)|\s*\{\s*(?:get|set|init)\b|\s*=>")
NOT_TYPE = re.compile(r"(?:^|[^\w])(?:return|new|throw|await|yield|else|case|typeof|sizeof|delete|goto|co_return|co_yield|in|of|"
                      r"not|and|or|is|as|print|echo)\s+$")
DEF_WORDS = re.compile(r"\b(?:class|struct|enum|interface|trait|union|record|def|func|fn|function|type|signal|class_name)\s+$")


# `git grep -I` skips binary files, but only after opening each one: seconds in a repository with thousands of assets.
BINARY = ("uasset", "umap", "ubulk", "uexp", "png", "jpg", "jpeg", "tga", "psd", "exr", "hdr", "dds", "gif", "fbx", "blend", "wav",
          "mp3", "ogg", "mp4", "mov", "dll", "exe", "pdb", "lib", "obj", "so", "dylib", "zip", "7z", "ttf", "otf")


def _grep(repo: Path, *words: str) -> dict:
    """{path: [(line number, text)]} of whole-word hits in the working tree (tracked and untracked, not ignored)."""
    if folder.is_plain(repo):
        return folder.grep(repo, words)
    args = []
    for w in words:
        args += ["-e", w]
    cp = run_git(repo, "grep", "-n", "-w", "-I", "-z", "--untracked", *args,
                 "--", ".", *(":(exclude,icase)*." + x for x in BINARY))
    if cp.returncode > 1:                            # 1 is "no hits"; an error must not read as "no uses"
        raise Fail(t("git.failed", "grep", cp.stderr.decode("utf-8", "replace").strip()))
    out: dict = defaultdict(list)
    for row in cp.stdout.decode("utf-8", "replace").split("\n"):
        parts = row.split("\0", 2)
        if len(parts) == 3 and parts[1].isdigit():
            out[parts[0]].append((int(parts[1]), parts[2]))
    return out


def _read(repo: Path, rel: str) -> list:
    try:
        return decode((repo / rel).read_bytes()).splitlines()
    except OSError:
        return []


def _surface(prof, path: str, lines: list, no: int) -> list:
    """The marks on a declaration: its line and the three above it (UPROPERTY(...) sits above the field)."""
    near = [lines[no - 1]] if 0 < no <= len(lines) else []
    for j in range(no - 2, max(-1, no - 7), -1):
        s = lines[j].strip()
        if not s or s.startswith(("//", "/*", "*")):
            continue
        if re.match(r"(?:U[A-Z]+\s*\(|\[|@|#\[|GENERATED_)", s):      # attributes and engine macros above a declaration
            near.append(lines[j])
            continue
        break
    out = []
    for rx, label in (getattr(prof, "SURFACE", ()) if prof is not None else ()):
        if any(re.search(rx, x) for x in near):
            out.append(t(label))
    line = lines[no - 1] if 0 < no <= len(lines) else ""
    for rx, key in GENERAL_SURFACE:
        if re.search(rx, line) or (key == "general.serial" and any(re.search(rx, x) for x in near)):
            out.append(t("impact." + key))
    parts = path.lower().split("/")
    if os.path.splitext(path)[1].lower() in (".h", ".hpp", ".hh", ".hxx") and ("public" in parts or "include" in parts):
        out.append(t("impact.general.header"))
    return sorted(set(out))


def _word_in(code: str, word: str) -> bool:
    return bool(re.search(r"(?<![\w$])%s(?![\w$])" % re.escape(word), code))


def module_instead(name: str) -> Fail:
    """A module or folder was given where a file or a symbol is needed: the call that takes one."""
    from .refs import call_text
    return Fail(t("impact.notfile", name, call_text(("repo_map", {"focus": name})), name))


def words_of(cfg: dict, files: list, symbol: str) -> list:
    """The word to search for a symbol, and the names the engine derives from it."""
    word = re.split(r"::|\.", symbol)[-1]
    if not re.fullmatch(r"[A-Za-z_$][\w$]*", word or ""):
        raise Fail(t("impact.badsym", symbol))
    prof = profiles.active(cfg, files)
    return [word] + (list(prof.related_names(word)) if prof is not None and hasattr(prof, "related_names") else [])


def symbol_impact(repo: Path, cfg: dict, data: dict, symbol: str, *, hits: dict | None = None, masks: dict | None = None,
                  around: bool = True) -> dict:
    """hits: the result of one _grep for several symbols; masks: {path: (lines, masked lines)} they share;
    around=False leaves out the includers, the files that change together and the related tests."""
    words = words_of(cfg, list(data["files"]), symbol)
    word = words[0]
    prof = profiles.active(cfg, list(data["files"]))
    masks = {} if masks is None else masks
    defs = []
    for p, items in data["defs"].items():
        for no, kind, name in items:
            last = re.split(r"::|\.", name)[-1]
            if last in words and (symbol == word or name == symbol or name.endswith(symbol)
                                  or name.endswith(symbol.rsplit("::", 1)[0] + "::" + last)):
                defs.append([p, no, kind, name])
    if hits is None:
        hits = _grep(repo, *words)
    else:
        mine = re.compile(r"(?<![\w$])(?:%s)(?![\w$])" % "|".join(re.escape(w) for w in words))
        hits = {p: kept for p, kept in ((p, [r for r in rows if mine.search(r[1])]) for p, rows in hits.items()) if kept}
    places = []
    dropped = 0
    docs: Counter = Counter()
    def_keys = {(p, no) for p, no, _, _ in defs}
    for path, rows in sorted(hits.items()):
        if repomap._skipped(path):
            continue
        lang_name = repomap.language(path)
        if not lang_name:
            docs[path] += len(rows)
            continue
        lang = Lang(path)
        if path not in masks:
            lines = _read(repo, path)
            masks[path] = (lines, code_mask(lines, lang) if (lang.brace or lang.indent) else lines)
        lines, mask = masks[path]
        kind = kind_of(path)
        header = os.path.splitext(path)[1].lower() in HEADERS
        for no, text in rows:
            code = mask[no - 1] if 0 < no <= len(mask) else text
            m = next((m for m in (re.search(r"(?<![\w$])%s(?![\w$])" % re.escape(w), code) for w in words) if m), None)
            if not m:
                dropped += 1
                continue
            before, after = code[:m.start()], code[m.end():]
            typed = DECL_BEFORE.search(before) and not NOT_TYPE.search(before)
            declared = typed and (DECL_AFTER.match(after) if header else lang.brace and BODY_AFTER.match(after))
            role = "def" if (path, no) in def_keys or DEF_WORDS.search(before) or declared else \
                ("test" if kind == "test" else "code")
            if role == "def" and (path, no) not in def_keys:
                defs.append([path, no, "?", word])
                def_keys.add((path, no))
            marks = _surface(prof, path, lines, no) if role == "def" else []
            places.append({"path": path, "line": no, "role": role, "text": short(text.strip(), 160), "marks": marks})
    def_files = sorted({p for p, _, _, _ in defs})
    return {"symbol": symbol, "word": word, "words": words, "defs": sorted(defs), "places": places, "dropped": dropped, "docs": dict(docs),
            "def_files": def_files, **(_around(data, set(def_files)) if around else {})}


def real_names(repo: Path, cfg: dict, data: dict, names: list) -> dict:
    """{name: the name the code has} for Unreal types that were given without their letter: BattleSession for
    UBattleSession. Only when the code has no such word itself, for it may be a variable too."""
    if getattr(profiles.active(cfg, list(data["files"])), "NAME", "") != "Unreal":
        return {}
    known = {name for rows in data["defs"].values() for _, kind, name in rows if kind == "type"}
    maybe = {}
    for n in names:
        if re.fullmatch(r"[A-Z]\w*", n) and n not in known:
            found = [p + n for p in "UAFEIST" if p + n in known]
            if found and not (len(found) > 1 and set(found) != {"U" + n, "I" + n}):      # an interface has both
                maybe[n] = found[0] if len(found) == 1 else "I" + n
    if not maybe:
        return {}
    hits, masks = _grep(repo, *maybe), {}
    return {n: real for n, real in maybe.items()
            if not symbol_impact(repo, cfg, data, n, hits=hits, masks=masks, around=False)["places"]}


def _around(data: dict, members: set) -> dict:
    includers = []
    for p, outs in sorted(data["edges"].items()):
        if p in members:
            continue
        for dep, no in outs:
            if dep in members:
                includers.append([p, no, dep])
    together = []
    for p in sorted(members):
        for other, n, c in repomap.partners(data["history"], p):
            if other not in members:
                together.append([p, other, n, c])
    tests = repomap.related_tests(data, members)
    return {"includers": includers, "together": together, "tests": [list(x) for x in tests],
            "history_commits": data["history"]["commits"]}


def file_impact(repo: Path, cfg: dict, data: dict, path: str) -> dict:
    prof = profiles.active(cfg, list(data["files"]))
    lines = _read(repo, path)
    defs = []
    for no, kind, name in data["defs"].get(path, ()):
        defs.append({"line": no, "kind": kind, "name": name, "marks": _surface(prof, path, lines, no) if lines else []})
    uses = []
    named = [(d["name"], re.split(r"::|\.", d["name"])[-1]) for d in defs if d["kind"] in ("type", "function")][:12]
    named = [(name, word) for name, word in named if len(word) >= 3]
    same: dict = {}                                     # word -> the full names of all definitions with it
    for rows in data["defs"].values():
        for _, _, name in rows:
            same.setdefault(re.split(r"::|\.", name)[-1], set()).add(name)
    found = _grep(repo, *sorted({w for _, w in named})) if named else {}     # one pass over the repository for all
    hits = [(p, text) for p in found if p != path and repomap.language(p) and not repomap._skipped(p) for _, text in found[p]]
    for name, word in named:
        pat = re.compile(r"(?<![\w])%s(?![\w])" % re.escape(word))
        mine = [p for p, text in hits if pat.search(text)]
        uses.append([name, len(mine), len(set(mine)), len(same.get(word, set()) - {name, word})])
    from . import fileuse
    res = {"file": path, "defs": defs, "uses": uses, **_around(data, {path})}
    if repomap.language(path) and fileuse.ext(path) not in fileuse.BY_NAME:      # with the lines the map could not resolve
        calls = fileuse.lines_naming(repo, data, list(data["files"]), [path], _grep(repo, *fileuse.names(path)))
        res["includers"] = [[p, no, path] for p, rows in sorted(calls.items()) for no in sorted(rows)]
    return res


def impact(repo: Path, cfg: dict, target: str) -> dict:
    data = repomap.load(repo, cfg)
    target = target.strip()
    as_path = target.replace("\\", "/")
    if "/" in as_path or os.path.splitext(as_path)[1].lower() in repomap.LANG_NAMES or as_path in data["files"]:
        try:
            kind, key = repomap._resolve_path(data, as_path)
        except Fail:
            kind, key = None, None
        if kind == "file":
            return dict(file_impact(repo, cfg, data, key), mode="file", rev=data["rev"])
        if kind is not None:
            raise module_instead(target)
    from . import fileuse
    if fileuse.is_file_name(target) and not any(p.lower().endswith("." + target.rsplit(".", 1)[-1].lower()) for p in data["files"]):
        raise Fail(t("map.nopath", target))
    real = real_names(repo, cfg, data, [target]).get(target)
    res = dict(symbol_impact(repo, cfg, data, real or target), mode="symbol", rev=data["rev"], given=target if real else "")
    called = [] if real or res["defs"] else fileuse.called(list(data["files"]), target)
    if called and not [p for p in res["places"] if p["role"] == "code"]:            # no name in the code: the file is meant
        head = next((f for f in called if os.path.splitext(f)[1].lower() in HEADERS), called[0])
        if any(f != head and not fileuse.pair(f, head) for f in called):
            raise Fail(t("map.ambiguous", target, ", ".join(called[:6])))
        return dict(file_impact(repo, cfg, data, head), mode="file", rev=data["rev"], called=target, others=[f for f in called if f != head])
    return dict(res, same_file=called)


# ------------------------------------------------------------------ text
def render(res: dict, limit: int = 35) -> str:
    L = []
    if res["mode"] == "file":
        L.append(t("impact.head.file", res["file"], len(res["includers"]), len(res["together"]), len(res["tests"])))
        L.append(t("impact.approx"))
        if res.get("called"):
            L.append("- " + t("refs.isfile", res["called"], ", ".join([res["file"]] + res["others"])))
        marked = [d for d in res["defs"] if d["marks"]]
        L.append(t("impact.defs", len(res["defs"])))
        for d in res["defs"][:30]:
            L.append("    %s:%d %s %s%s" % (res["file"], d["line"], d["kind"], d["name"],
                                          (" [" + ", ".join(d["marks"]) + "]") if d["marks"] else ""))
        if len(res["defs"]) > 30:
            L.append("    " + t("map.more", len(res["defs"]) - 30))
        if marked:
            L.append(t("impact.surface.n", len(marked)))
        if res["uses"]:
            L.append(t("impact.uses.summary"))
            for name, n, files, *others in res["uses"]:
                L.append("    " + (t("impact.count.same", name, others[0], n, files) if others and others[0] else t("impact.count", name, n, files)))
    else:
        code = [p for p in res["places"] if p["role"] == "code"]
        tests = [p for p in res["places"] if p["role"] == "test"]
        defs = [p for p in res["places"] if p["role"] == "def"]
        L.append(t("impact.head.sym", res["symbol"], len(res["defs"]), len(code), len({p["path"] for p in code}), len(tests),
                   res["dropped"]))
        L.append(t("impact.approx"))
        if res.get("given"):
            L.append(t("impact.given", res["given"], res["symbol"]))
        if not res["defs"] and not res["places"]:
            L.append(t("impact.none", res["word"]))
        if res.get("same_file"):
            L.append(t("impact.samefile", ", ".join(res["same_file"][:4]), json.dumps({"target": res["same_file"][0]}, ensure_ascii=False)))
        marks = [p for p in res["places"] if p["marks"]]
        if marks:
            L.append(t("impact.surface"))
            for p in marks[:12]:
                L.append("    %s:%d [%s] >> %s" % (p["path"], p["line"], ", ".join(p["marks"]), short(p["text"], 100)))
        L.append(t("impact.look"))
        budget = max(10, limit)
        rows = []
        for title, group in ((t("impact.role.def"), defs), (t("impact.role.code"), code), (t("impact.role.test"), tests)):
            if group:
                rows.append((title, group))
        total = sum(len(g) for _, g in rows)
        for title, group in rows:
            L.append("  " + title)
            if total <= budget:
                for p in group:
                    L.append("    %s:%d >> %s" % (p["path"], p["line"], p["text"]))
            else:
                per = Counter(p["path"] for p in group)
                first = {}
                for p in group:
                    first.setdefault(p["path"], p["line"])
                for path, n in per.most_common():
                    L.append("    %s:%d (%s)" % (path, first[path], t("impact.places", n)))
        if total > budget:
            L.append("  " + t("impact.capped", total, budget))
        if res["docs"]:
            L.append(t("impact.docs", sum(res["docs"].values()), ", ".join(sorted(res["docs"])[:6])))
    if res["includers"]:
        L.append(t("impact.includers", len(res["includers"])))
        for p, no, dep in res["includers"][:30]:
            L.append("    %s:%d → %s" % (p, no, dep))
        if len(res["includers"]) > 30:
            L.append("    " + t("map.more", len(res["includers"]) - 30))
    if res["together"]:
        L.append(t("impact.together", len(res["together"]), res["history_commits"]))
        for p, other, n, c in res["together"][:15]:
            L.append("    " + t("impact.pair", other, p, n, c))
    if res["tests"]:
        L.append(t("impact.tests", len(res["tests"])))
        for p, why in res["tests"][:15]:
            L.append("    %s (%s)" % (p, why))
    elif res["mode"] == "file" or not [p for p in res.get("places", []) if p["role"] == "test"]:
        L.append(t("impact.notests"))
    return names("\n".join(L))


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("impact", help="what else to look at when changing a file or symbol, or when removing several files (E)")
    p.add_argument("target", nargs="?", default="", help="a symbol or a tracked file")
    p.add_argument("--remove", nargs="+", default=[], metavar="FILE", help="files, folders or types to remove: who uses them, and in which order they can go")
    p.add_argument("--limit", type=int, default=35, help="lines of places at most; past that, counts per file")
    p.add_argument("--json", action="store_true")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = folder.find_root(args.repo)
    cfg = config.load(repo)
    if args.remove:
        from . import delorder
        res = delorder.remove_impact(repo, cfg, args.remove, time.time() + 60.0)
        say(json.dumps(res, ensure_ascii=False, indent=1) if args.json else delorder.render(res, args.limit))
        return 0
    if not args.target:
        raise Fail(t("arg.need", "target", "target", "AMyWeapon::Fire"))
    res = impact(repo, cfg, args.target)
    say(json.dumps(res, ensure_ascii=False, indent=1) if args.json else render(res, args.limit))
    return 0
