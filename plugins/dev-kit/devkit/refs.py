"""F. Two checks that make "nobody uses this" and "who changes this" verifiable instead of guessed.

    python -m devkit refs <symbol>             every place a name is referred to: code, tests, file names, and the
                                               binary assets of the engine (.uasset/.umap, Unity .asset, Godot .tscn ...)
    python -m devkit refs <folder or file>     what outside that path uses the definitions inside it
    python -m devkit state <variable> [file]   who reads and who writes one variable, function by function

Both save their result under the kit's state folder so that `review check` can tell that the tool was really run
(`[refs Name]` and `[state Name]` in a review refer to those records).

Uses in code come from `git grep -w` over the working tree (hits inside comments and strings left out); asset hits
from a byte search of the files git does not read as text. An approximation from patterns, not a compiler.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path

from . import config, folder, impact, profiles, repomap
from .gitio import run_git, state_dir
from .lang import SKIP_DIRS, Lang, chain_at, code_mask, units_of
from .msg import t
from .util import Fail, read_json, say, short

ASSET_EXTS = (".uasset", ".umap", ".asset", ".prefab", ".unity", ".mat", ".anim", ".controller", ".tscn", ".tres", ".scn",
              ".res", ".pck", ".blend", ".fbx", ".json", ".ini", ".cfg", ".xml", ".yaml", ".yml", ".txt", ".md", ".csv")
TEXT_ASSET = (".prefab", ".unity", ".mat", ".anim", ".controller", ".asset", ".tscn", ".tres", ".json", ".ini", ".cfg", ".xml",
              ".yaml", ".yml", ".txt", ".md", ".csv")
ASSET_SKIP = (SKIP_DIRS - {"content", "packages", "external"}) | {".git"}     # Unreal keeps its assets in Content
MAX_ASSET_BYTES = 64 * 1024 * 1024
ASSET_BUDGET_SECONDS = 60.0
WORD = re.compile(r"[A-Za-z_$][\w$]*")

# ---- writes to a variable
ASSIGN = r"(?:=(?!=)|\+=|-=|\*=|/=|%=|\|=|&=|\^=|<<=|>>=|\?\?=|:=)"
MUTATORS = ("Empty", "Reset", "Add", "AddUnique", "Remove", "RemoveAt", "RemoveAll", "Append", "Push", "Pop", "Clear", "Insert",
            "Sort", "Emplace", "SetNum", "Init", "Swap", "append", "extend", "insert", "pop", "remove", "clear", "sort", "update",
            "push", "push_back", "pop_back", "erase", "splice", "shift", "unshift", "fill", "reverse", "set", "delete")


def _files(repo: Path) -> list:
    """Tracked and untracked (not ignored) files of the working tree, with / separators."""
    if folder.is_plain(repo):
        return folder.files(repo)
    cp = run_git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if cp.returncode != 0:                           # an empty list would read as "nothing uses it"
        raise Fail(t("git.failed", "ls-files", cp.stderr.decode("utf-8", "replace").strip()))
    return [x for x in cp.stdout.decode("utf-8", "replace").split("\0") if x]


def _save(repo: Path, kind: str, key: str, data: dict) -> str:
    """Keep the result for `review check`. -> "" or why it could not be kept; the result itself is still good."""
    d = state_dir(repo, make=False) / "reviews" / "tools"
    path = d / ("%s-%s.json" % (kind, re.sub(r"[^\w.-]+", "_", key)[:60]))
    data = dict(data, saved=time.time())
    try:
        d.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    except OSError as exc:
        return "%s: %s" % (type(exc).__name__, d)
    return ""


def _limits(res: dict) -> list:
    """What the reader has to know before trusting "nothing was found"."""
    lost = res.get("missed") or []
    return ([t("folder.missed", len(lost), ", ".join(lost[:5]))] if lost else []) + (
        [t("refs.unsaved", res["unsaved"])] if res.get("unsaved") else [])


def record(repo: Path, kind: str, key: str) -> dict | None:
    """The saved result of `refs`/`state` for this name, or None when the tool was never run for it."""
    path = state_dir(repo, make=False) / "reviews" / "tools" / ("%s-%s.json" % (kind, re.sub(r"[^\w.-]+", "_", key)[:60]))
    return read_json(path)


# ------------------------------------------------------------------ refs: a symbol
def asset_words(words: list) -> list:
    """The spellings an asset may hold: the name, and (Unreal) the name without its U/A/F/E/I/T prefix, as assets
    store `/Script/Module.CFoo` for class UCFoo."""
    out = list(dict.fromkeys(words))
    for w in words:
        m = re.match(r"^[UAFEIT]([A-Z]\w+)$", w)
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def _asset_hits(repo: Path, files: list, words: list) -> dict:
    """Byte search of the words in asset files -> {path: count}; also how many files were skipped (too big, time)."""
    words = asset_words(words)
    needles = [w.encode("utf-8") for w in words]
    wide = [w.encode("utf-16-le") for w in words]           # some editors store names as UTF-16
    hits: dict = {}
    skipped, checked = 0, 0
    started = time.time()
    for rel in files:
        ext = os.path.splitext(rel)[1].lower()
        if ext not in ASSET_EXTS or any(part.lower() in ASSET_SKIP for part in rel.split("/")[:-1]):
            continue
        if time.time() - started > ASSET_BUDGET_SECONDS:
            skipped += 1
            continue
        full = repo / rel
        try:
            size = full.stat().st_size
            if size > MAX_ASSET_BYTES:
                skipped += 1
                continue
            data = full.read_bytes()
        except OSError:
            skipped += 1
            continue
        checked += 1
        n = sum(data.count(nd) for nd in needles)
        if n == 0 and ext not in TEXT_ASSET:
            n = sum(data.count(wd) for wd in wide)
        if n:
            hits[rel] = n
    return {"hits": hits, "checked": checked, "skipped": skipped}


def symbol_refs(repo: Path, cfg: dict, symbol: str, assets: bool = True) -> dict:
    data = repomap.load(repo, cfg)
    res = impact.symbol_impact(repo, cfg, data, symbol)
    word = res["word"]
    files = _files(repo)
    low = word.lower()
    named = [f for f in files if low in os.path.basename(f).lower() and not repomap._skipped(f)]
    asset = _asset_hits(repo, files, res["words"]) if assets else {"hits": {}, "checked": 0, "skipped": 0}
    def_files = set(res["def_files"])
    member = re.compile(r"(?<![\w$])%s\s*::\s*~?\w+\s*\(" % re.escape(word))
    code, inside, members = [], [], []
    for p in res["places"]:
        if p["role"] != "code":
            continue
        if member.search(p["text"]) and not p["text"].rstrip().endswith(";"):
            members.append(p)           # `Type::Method(...) {` defines a member; it is not a use of the type
        elif p["path"] in def_files:
            inside.append(p)
        else:
            code.append(p)
    tests = [p for p in res["places"] if p["role"] == "test"]
    defs = [p for p in res["places"] if p["role"] == "def"]
    out = {"mode": "symbol", "symbol": symbol, "word": word, "words": res["words"], "defs": defs, "code": code, "inside": inside,
           "members": len(members), "tests": tests, "docs": res["docs"], "named": named, "assets": asset, "dropped": res["dropped"],
           "def_files": sorted(def_files), "rev": data["rev"]}
    out["none"] = not (code or tests or named or asset["hits"] or res["docs"])
    out["missed"] = folder.missed(repo)
    out["unsaved"] = _save(repo, "refs", word, dict({k: v for k, v in out.items() if k != "defs"}, defs=len(defs)))
    return out


# ------------------------------------------------------------------ refs: a folder or a file
def path_refs(repo: Path, cfg: dict, target: str) -> dict:
    data = repomap.load(repo, cfg)
    rel = target.replace("\\", "/").strip("/")
    files = _files(repo)
    inside = [f for f in files if f == rel or f.startswith(rel + "/")]
    if not inside:
        raise Fail(t("refs.nopath", target))
    inside_set = set(inside)
    stems = sorted({os.path.splitext(os.path.basename(f))[0] for f in inside if repomap.language(f)})
    types, others = [], []
    for f in inside:
        for _, kind, name in data["defs"].get(f, []):
            (types if kind == "type" else others).append(re.split(r"::|\.", name)[-1])
    elsewhere = {re.split(r"::|\.", name)[-1] for f, rows in data["defs"].items() if f not in inside_set for _, _, name in rows}
    ordered = sorted(set(types)) + sorted(set(others) - set(types))
    shared = sorted(n for n in set(ordered) if n in elsewhere)
    names = [n for n in ordered if WORD.fullmatch(n) and len(n) > 2 and n not in elsewhere][:80]
    prof = profiles.active(cfg, list(data["files"]))
    related = [r for n in names[:40] for r in (prof.related_names(n) if prof is not None and hasattr(prof, "related_names") else [])]
    hits = impact._grep(repo, *(names + stems)) if (names or stems) else {}
    outside: dict = defaultdict(list)
    dropped = 0
    for path, rows in hits.items():
        if path in inside_set or repomap._skipped(path) or not repomap.language(path):
            continue
        lines = impact._read(repo, path)
        mask = code_mask(lines, Lang(path))
        for no, text in rows:
            code = mask[no - 1] if 0 < no <= len(mask) else text
            found = [w for w in names + stems if impact._word_in(code, w)]
            if not found:
                dropped += 1
                continue
            if found:
                kind = ("include" if re.match(r"\s*(?:#\s*include|import|using|from)\b", code)
                        else "fwd" if re.match(r"\s*(?:class|struct|enum)\s+\w+\s*;", code) else "code")
                outside[path].append({"line": no, "kind": kind, "names": found[:3], "text": short(text.strip(), 140)})
    probe = list(dict.fromkeys(names[:40] + related + [s for s in stems if len(s) > 3]))
    asset = _asset_hits(repo, [f for f in files if f not in inside_set], probe) if probe else {"hits": {}, "checked": 0, "skipped": 0}
    out = {"mode": "path", "target": rel, "files": len(inside), "names": names, "stems": stems, "shared": shared, "outside": dict(outside),
           "dropped": dropped, "assets": asset, "rev": data["rev"]}
    out["none"] = not (outside or asset["hits"])
    out["missed"] = folder.missed(repo)
    out["unsaved"] = _save(repo, "refs", rel.rstrip("/").split("/")[-1], out)
    _save(repo, "refs", rel, out)
    return out


def refs(repo: Path, cfg: dict, target: str, assets: bool = True) -> dict:
    target = target.strip()
    as_path = folder.rel(repo, target)
    if not as_path or os.path.isabs(as_path):
        raise Fail(t("refs.nopath", target))
    if "/" in as_path or os.path.splitext(as_path)[1] or (repo / as_path).is_dir():
        if (repo / as_path).exists():
            return path_refs(repo, cfg, as_path)
    return symbol_refs(repo, cfg, target, assets)


ASKS_USES = re.compile(r"쓰는\s*곳|쓰이는|쓰이나|쓰고\s*있|사용처|사용하는\s*곳|참조\s*(?:하는|되|가|있|없|찾|검색)|부르는\s*곳|호출하는\s*곳|호출되|안\s*쓰|미사용|"
                       r"지워도|삭제해도|없애도|\bunused\b|\bnever (?:used|called)\b|\breferenc(?:ed|es)\b|\b(?:is|are|where|still|being|anything|anyone|who)\b[^.?!\n]{0,60}\buse[sd]?\b|\bsafe to (?:delete|remove)\b", re.I)
A_NAME = re.compile(r"(?<![\w./\\:-])([A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z0-9_]+)?)(?![A-Za-z0-9_/\\:-]|\.[A-Za-z0-9])")   # ASCII: a Korean particle may follow


def hint(message: str) -> str | None:
    """The ready call for a question about the uses of a name (the tool is behind tool_search, so it is easily passed over)."""
    if not ASKS_USES.search(message or ""):
        return None
    names = [n for n in dict.fromkeys(A_NAME.findall(message)) if re.search(r"[a-z0-9][A-Z]|[A-Za-z0-9]_[A-Za-z0-9]|::", n)][:4]
    if not names:
        return None
    return t("refs.hint", json.dumps({"calls": [{"name": "symbol_refs", "arguments": {"target": n}} for n in names]}, ensure_ascii=False))


def render_refs(res: dict, limit: int = 40) -> str:
    L = []
    a = res["assets"]
    if res["mode"] == "symbol":
        L.append(t("refs.head.sym", res["symbol"], len(res["defs"]), len(res["code"]), len({p["path"] for p in res["code"]}),
                   len(res["tests"]), len(res["named"]), len(a["hits"])))
        L.append(t("impact.approx"))
        if res.get("inside") or res.get("members"):
            L.append("  " + t("refs.inside", len(res.get("inside") or []), res.get("members") or 0, ", ".join(res.get("def_files") or [])[:160]))
        for title, group in ((t("impact.role.def"), res["defs"]), (t("refs.role.outside"), res["code"]), (t("impact.role.test"), res["tests"])):
            if not group:
                continue
            L.append("  " + title)
            for p in group[:limit]:
                L.append("    %s:%d >> %s" % (p["path"], p["line"], p["text"]))
            if len(group) > limit:
                L.append("    " + t("map.more", len(group) - limit))
        if res["named"]:
            L.append("  " + t("refs.named", len(res["named"])))
            for f in res["named"][:15]:
                L.append("    " + f)
        if res["docs"]:
            L.append("  " + t("impact.docs", sum(res["docs"].values()), ", ".join(sorted(res["docs"])[:6])))
    else:
        n_out = sum(len(v) for v in res["outside"].values())
        L.append(t("refs.head.path", res["target"], res["files"], len(res["names"]), n_out, len(res["outside"]), len(a["hits"])))
        L.append(t("impact.approx"))
        if res["names"]:
            L.append("  " + t("refs.defs.inside", ", ".join(res["names"][:12]) + (" ..." if len(res["names"]) > 12 else "")))
        if res.get("shared"):
            L.append("  " + t("refs.shared", len(res["shared"]), ", ".join(res["shared"][:6])))
        if res["outside"]:
            L.append("  " + t("refs.outside"))
            shown = 0
            for path, rows in sorted(res["outside"].items()):
                for r in rows:
                    if shown >= limit:
                        break
                    L.append("    %s:%d [%s] %s >> %s" % (path, r["line"], r["kind"], "/".join(r["names"]), r["text"]))
                    shown += 1
            if n_out > shown:
                L.append("    " + t("map.more", n_out - shown))
    if res.get("dropped"):
        L.append("  " + t("refs.dropped", res["dropped"]))
    if a["hits"]:
        L.append("  " + t("refs.assets", len(a["hits"]), a["checked"]))
        for path, n in sorted(a["hits"].items(), key=lambda kv: -kv[1])[:20]:
            L.append("    %s (%d)" % (path, n))
        if len(a["hits"]) > 20:
            L.append("    " + t("map.more", len(a["hits"]) - 20))
    elif a["checked"]:
        L.append("  " + t("refs.assets.none", a["checked"]))
    if a["skipped"]:
        L.append("  " + t("refs.assets.skipped", a["skipped"]))
    key = res["word"] if res["mode"] == "symbol" else res["target"].rstrip("/").split("/")[-1]
    L += ["  " + x for x in _limits(res)]
    partial = res["none"] and (a["skipped"] or res.get("missed"))
    L.append(t("refs.none.partial" if partial else "refs.none" if res["none"] else "refs.some", key))
    return "\n".join(L)


# ------------------------------------------------------------------ state: who reads, who writes
KEYWORDS = {"return", "else", "case", "delete", "throw", "new", "typeof", "await", "yield", "in", "is", "not", "and", "or", "if",
            "while", "for", "switch", "co_return", "co_yield", "sizeof", "goto", "print", "echo", "default"}
DECL = r"(?:^|[\s(,])(?:(?:const|static|mutable|volatile|constexpr|inline|private|public|protected|readonly|var|let|val)\s+)*" \
       r"([A-Za-z_][\w:<>,\s]*?)\s*[\s*&]+%s\s*(?:=[^=]|;|,|\)|\{|$|:)"


def _classify(code: str, word: str) -> list:
    """The kinds of access to `word` on this (masked) line."""
    w = re.escape(word)
    m = re.search(DECL % w, code)
    if m and m.group(1).split()[-1].rstrip("*&") not in KEYWORDS and not re.search(r"(?<![\w$.>])%s\s*(?:->|\.)" % w, code[:m.end()]):
        return ["decl"]
    kinds = []
    m = re.search(r"(?<![\w$.>])%s\s*(?:\[[^\]]*\]\s*)?(?:\.\w+\s*)?(%s)(.*)$" % (w, ASSIGN), code)
    if m:
        op, rhs = m.group(1), m.group(2)
        if op == "-=":
            kinds.append("decrease")
        elif op == "+=":
            kinds.append("increase")
        elif op in ("=", ":=") and re.search(r"(?<![\w$.>])%s(?![\w$])" % w, rhs):
            kinds.append("decrease" if re.search(r"%s\s*-\s*(?!-)" % w, rhs) else "increase" if re.search(r"%s\s*\+\s*(?!\+)" % w, rhs) else "assign")
        else:
            kinds.append("assign")
    if re.search(r"(?:\+\+|--)\s*(?<![\w$])%s(?![\w$])|(?<![\w$.>])%s\s*(?:\+\+|--)" % (w, w), code):
        kinds.append("decrease" if re.search(r"--\s*%s|%s\s*--" % (w, w), code) else "increase")
    if re.search(r"(?<![\w$.>])%s\s*(?:->|\.)\s*(?:%s)\s*\(" % (w, "|".join(MUTATORS)), code):
        kinds.append("mutate")
    if re.search(r"\b(?:ref|out|inout)\s+%s(?![\w$])" % w, code) or re.search(r"[(,]\s*&\s*%s(?![\w$])" % w, code):
        kinds.append("byref")
    if re.search(r"(?<![\w$])(?:const\s+)?[\w:<>]+\s*[&*]\s*\w+\s*=\s*%s(?![\w$])" % w, code):
        kinds.append("alias")
    return kinds or ["read"]


def shared_state(repo: Path, cfg: dict, name: str, where: str | None = None) -> dict:
    word = re.split(r"::|\.|->", name.strip())[-1]
    if not WORD.fullmatch(word or ""):
        raise Fail(t("impact.badsym", name))
    hits = impact._grep(repo, word)
    scope = folder.rel(repo, where)
    if scope and (os.path.isabs(scope) or not (repo / scope).exists()) and not any(os.path.basename(f) == scope for f in _files(repo)):
        raise Fail(t("refs.nopath", where))                   # else a typo would read as "nothing touches it"
    rows = []
    for path, items in sorted(hits.items()):
        if repomap._skipped(path) or not repomap.language(path):
            continue
        if scope and not (path == scope or path.startswith(scope + "/") or os.path.basename(path) == scope):
            continue
        lines = impact._read(repo, path)
        lang = Lang(path)
        mask = code_mask(lines, lang) if (lang.brace or lang.indent) else lines
        units = units_of(lines, lang)
        for no, text in items:
            code = mask[no - 1] if 0 < no <= len(mask) else text
            if not impact._word_in(code, word):
                continue
            chain = chain_at(units, no)
            fn = chain[-1]["text"] if chain else t("state.toplevel")
            fn = short(re.sub(r"\s+", " ", fn).strip(), 70)
            rows.append({"path": path, "line": no, "func": fn, "kinds": _classify(code, word), "text": short(text.strip(), 120)})
    groups: dict = {}
    for r in rows:
        g = groups.setdefault((r["path"], r["func"]), {"path": r["path"], "func": r["func"], "reads": 0, "writes": [], "lines": []})
        g["lines"].append(r["line"])
        wk = [k for k in r["kinds"] if k not in ("read", "decl", "alias")]
        if wk:
            g["writes"] += [(k, r["line"]) for k in wk]
        elif "read" in r["kinds"] or "alias" in r["kinds"]:
            g["reads"] += 1
    writers = [g for g in groups.values() if g["writes"]]
    by_kind: dict = defaultdict(list)
    for g in writers:
        for k, _ in g["writes"]:
            by_kind[k].append(g["func"])
    notes = []
    for k in ("decrease", "increase", "mutate"):
        fns = sorted(set(by_kind.get(k, [])))
        if len(fns) >= 2:
            notes.append(t("state.note.multi", t("state.k." + k), len(fns), ", ".join(fns[:4])))
    if any("byref" in [k for k, _ in g["writes"]] for g in writers):
        notes.append(t("state.note.byref"))
    out = {"name": name, "word": word, "scope": scope, "rows": rows, "groups": sorted(groups.values(), key=lambda g: (g["path"], g["lines"][0])),
           "writers": len(writers), "readers": sum(1 for g in groups.values() if g["reads"] and not g["writes"]), "notes": notes}
    out["missed"] = folder.missed(repo)
    out["unsaved"] = _save(repo, "state", word, {k: v for k, v in out.items() if k != "rows"})
    return out


def render_state(res: dict, limit: int = 60) -> str:
    L = [t("state.head", res["name"], len(res["groups"]), res["writers"], res["readers"], len({r["path"] for r in res["rows"]})),
         t("impact.approx")]
    if not res["rows"]:
        L += [t("state.none", res["word"])] + _limits(res)
        return "\n".join(L)
    L.append("")
    L.append("| %s | %s | %s | %s |" % (t("state.c.func"), t("state.c.reads"), t("state.c.writes"), t("state.c.lines")))
    L.append("|---|---|---|---|")
    for g in res["groups"][:limit]:
        writes = ", ".join("%s:%d" % (t("state.k." + k), no) for k, no in g["writes"]) or "-"
        lines = ", ".join(str(n) for n in g["lines"][:6]) + (" ..." if len(g["lines"]) > 6 else "")
        L.append("| %s %s | %d | %s | %s |" % (g["path"], g["func"], g["reads"], writes, lines))
    if len(res["groups"]) > limit:
        L.append(t("map.more", len(res["groups"]) - limit))
    L.append("")
    for n in res["notes"]:
        L.append(t("state.note", n))
    if not res["notes"]:
        L.append(t("state.quiet"))
    L += _limits(res)
    return "\n".join(L)


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("refs", help="every place a symbol is referred to (code, tests, file names, binary assets), or what uses a folder")
    p.add_argument("target", help="a symbol, or a folder/file inside the repository")
    p.add_argument("--no-assets", action="store_true", help="skip the byte search of asset files")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--repo", default=".")
    s = sub.add_parser("state", help="who reads and who writes one variable, function by function")
    s.add_argument("name", help="the variable (Name or Class::Name)")
    s.add_argument("where", nargs="?", default=None, help="a file or folder to limit the search")
    s.add_argument("--repo", default=".")


def run(args) -> int:
    repo = folder.find_root(args.repo)
    cfg = config.load(repo)
    if args.cmd == "refs":
        say(render_refs(refs(repo, cfg, args.target, assets=not args.no_assets), args.limit))
    else:
        say(render_state(shared_state(repo, cfg, args.name, args.where)))
    return 0
