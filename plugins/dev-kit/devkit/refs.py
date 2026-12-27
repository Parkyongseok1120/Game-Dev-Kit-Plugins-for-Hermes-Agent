"""F. Two checks that make "nobody uses this" and "who changes this" verifiable instead of guessed.

    python -m devkit refs <symbol>             every place a name is referred to: code, tests, file names, and the
                                               binary assets of the engine (.uasset/.umap, Unity .asset, Godot .tscn ...)
    python -m devkit refs <symbol> <symbol>... one line per name, with one pass over the code and the assets for all
    python -m devkit refs <folder or file>     what outside that path uses the definitions inside it
    python -m devkit state <variable> [file]   who reads and who writes one variable, function by function

Both save their result under the kit's state folder so that `review check` can tell that the tool was really run
(`[refs Name]` and `[state Name]` in a review refer to those records).

Uses in code come from `git grep -w` over the working tree (hits inside comments and strings left out); asset hits
from the names in the header of Unreal packages (assetindex) and from a byte search of the other asset files. An
approximation from patterns, not a compiler.
"""
from __future__ import annotations

import json
import mmap
import os
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import assetindex, config, fileuse, folder, godotrefs, impact, profiles, repomap, unityrefs
from .gitio import run_git, state_dir
from .lang import SKIP_DIRS, Lang, chain_at, code_mask, units_of
from .msg import t
from .util import Fail, read_json, say, short

ASSET_EXTS = (".uasset", ".umap", ".asset", ".prefab", ".unity", ".mat", ".anim", ".controller", ".overridecontroller",
              ".playable", ".shadergraph", ".vfx", ".uxml", ".uss", ".inputactions", ".preset", ".mixer", ".lighting",
              ".terrainlayer", ".asmdef", ".asmref", ".tscn", ".tres", ".scn", ".res", ".pck", ".godot", ".blend", ".fbx",
              ".json", ".ini", ".cfg", ".xml", ".yaml", ".yml", ".txt", ".md", ".csv")
TEXT_ASSET = (".prefab", ".unity", ".mat", ".anim", ".controller", ".overridecontroller", ".playable", ".shadergraph",
              ".vfx", ".uxml", ".uss", ".inputactions", ".preset", ".mixer", ".lighting", ".terrainlayer", ".asmdef",
              ".asmref", ".asset", ".tscn", ".tres", ".godot", ".json", ".ini", ".cfg", ".xml", ".yaml", ".yml", ".txt",
              ".md", ".csv")
SETTINGS = (".json", ".ini", ".cfg", ".xml", ".yaml", ".yml", ".txt", ".md", ".csv")       # looked through with the assets, but none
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


def _unsure(res: dict) -> bool:
    """Something was not looked at: "nothing refers to it" and "that is all of it" cannot be said."""
    return bool(res["assets"]["skipped"] or res.get("missed") or res.get("unread") or res.get("capped")
                or res["none"] and res.get("plain"))


def _limits(res: dict) -> list:
    """What the reader has to know before trusting "nothing was found"."""
    lost = res.get("missed") or []
    blind = [t("refs.blind", res["target"])] if res.get("unread") else []
    if res.get("plain") and res["none"]:
        blind.append(t("refs.plainfile.none", res["target"]))
    if res.get("capped"):
        blind.append(t("refs.capped", res["target"], len(res["names"]) + res["capped"], len(res["names"])))
    return blind + ([t("folder.missed", len(lost), ", ".join(lost[:5]))] if lost else []) + (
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


def is_asset(rel: str) -> bool:
    ext = os.path.splitext(rel)[1].lower()
    if ext not in ASSET_EXTS:
        return False
    parts = [p.lower() for p in rel.split("/")[:-1]]
    if ext in assetindex.PACKAGE_EXTS and "content" in parts:       # Content/Build, Content/Temp ... are ordinary folders
        parts = parts[:parts.index("content")]
    return not any(p in ASSET_SKIP for p in parts)


def is_settings(rel: str) -> bool:
    return os.path.splitext(rel)[1].lower() in SETTINGS


def _split(res: dict) -> tuple:
    """(the assets that hold a name, settings and data files that do and are not among the documents of the result)"""
    hits = [p for p, _ in sorted(res["assets"]["hits"].items(), key=lambda kv: -kv[1])]
    return [p for p in hits if not is_settings(p)], [p for p in hits if is_settings(p) and p not in res["docs"]]


def _count(data, needles: list) -> int:
    return sum(len(re.findall(re.escape(nd), data)) if isinstance(data, mmap.mmap) else data.count(nd) for nd in needles)


def asset_search(repo: Path, files: list, groups: dict, *, full: bool = False, exact: bool = False,
                 seconds: float | None = None) -> dict:
    """Where the assets among `files` name something, for several names in one pass.

    groups: {key: [spelling]} -> {key: {"hits": {path: count}, "via": {path: [the strings that hold it]}, "checked": n,
    "skipped": n}}. Unreal packages are looked up in the index of their headers (assetindex); text assets and packages
    without a readable header are read whole. full: after that the packages are read whole too, the small ones first, as
    far as the time goes ("bodies" read, "unread" not); their headers have been searched all the same. exact: whole names only."""
    deadline = time.time() + (ASSET_BUDGET_SECONDS if seconds is None else seconds)
    out: dict = {key: {"hits": {}, "via": {}, "checked": 0, "skipped": 0, "packages": 0, "bodies": 0, "unread": 0} for key in groups}
    assets = [f for f in files if is_asset(f)]
    packages = [f for f in assets if f.lower().endswith(assetindex.PACKAGE_EXTS)]
    if not groups or not assets:
        return out
    whole = [f for f in assets if not f.lower().endswith(assetindex.PACKAGE_EXTS)]
    skipped, bodies, missing = 0, set(), []
    # Unity incremental reverse index: answer GUID + UnityEvent method lookups in ms without re-reading 100s of MB of YAML.
    # For pure non-GUID text probes (e.g. shader/package/setting names), keep Unity text assets in a scoped fallback scan
    # so non-GUID queries never return false 0-hits.
    is_unity = not full and any(f.lower().endswith(".meta") for f in files)
    unity_text_groups: dict = {}
    unity_text_assets: list[str] = []
    if is_unity:
        u_assets = [f for f in whole if os.path.splitext(f)[1].lower() in unityrefs.UNITY_ASSET_EXTS]
        if u_assets:
            u_items, _u_tot, u_unread = unityrefs.update_asset_index(repo, u_assets, deadline)
            skipped += u_unread
            u_set = set(u_assets)
            whole = [f for f in whole if f not in u_set]
            guid_keys: dict[str, list[str]] = defaultdict(list)
            word_keys: dict[str, list[str]] = defaultdict(list)
            for key, probes in groups.items():
                has_guid = False
                for pr in probes:
                    if re.fullmatch(r"[0-9a-fA-F]{32}", pr):
                        guid_keys[pr.lower()].append(key)
                        has_guid = True
                    elif len(pr) >= 2:
                        word_keys[pr].append(key)
                if not has_guid:
                    unity_text_groups[key] = probes
            for rel, entry in u_items.items():
                for g in entry[2]:
                    for key in guid_keys.get(g, ()):
                        out[key]["hits"][rel] = out[key]["hits"].get(rel, 0) + 1
                for mn in entry[3]:
                    for key in word_keys.get(mn, ()):
                        out[key]["hits"][rel] = out[key]["hits"].get(rel, 0) + 1
                        via = out[key]["via"].setdefault(rel, [])
                        tag = f"UnityEvent:{mn}"
                        if tag not in via and len(via) < 3:
                            via.append(tag)
            if unity_text_groups:
                unity_text_assets = u_assets
    if packages:
        index = assetindex.Index(repo)
        index.update(packages, deadline)
        found, lost = index.search(groups, exact)
        odd = index.odd()
        there = [f for f in index.gone if os.path.lexists(repo / f)]
        missing += set(index.gone) - set(there)
        skipped += len(index.left) + len(lost) + len(there)
        for f in odd:
            if assetindex.is_pointer(repo / f):          # Git LFS: only the pointer is here
                skipped += 1
            else:
                whole.append(f)
        for key, hits in found.items():
            for path, strings in hits.items():
                out[key]["hits"][path] = len(strings)
                out[key]["via"][path] = sorted(strings, key=len)[:3]
            out[key]["packages"] = len(packages) - len(odd)
        if full:
            bodies = set(packages) - set(odd) - set(index.left) - set(index.gone) - set(lost)
            whole += sorted(bodies, key=lambda f: index.files[f][0])
    needles = {key: ([w.encode("utf-8") for w in words], [w.encode("utf-16-le") for w in words]) for key, words in groups.items()}
    exact_re = {key: re.compile(rb"(?<![A-Za-z0-9_])(?:Default__)?(?:" + b"|".join(re.escape(n) for n in nd[0]) + rb")(?:_C)?(?![A-Za-z0-9_])")
                for key, nd in needles.items()} if exact else {}

    def read(rel: str, subset_keys=None):
        """-> {key: count}, None when the file was not looked at, "gone" when it is not there"""
        if time.time() > deadline:
            return None
        ext = os.path.splitext(rel)[1].lower()
        try:
            size = (repo / rel).stat().st_size
            if size > MAX_ASSET_BYTES and ext not in assetindex.PACKAGE_EXTS:
                return None
            if size > MAX_ASSET_BYTES:
                with open(repo / rel, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    return counts(data, ext, subset_keys)
            return counts((repo / rel).read_bytes(), ext, subset_keys)
        except FileNotFoundError:
            return "gone"
        except (OSError, ValueError):
            return None

    def counts(data, ext: str, subset_keys=None) -> dict:
        got = {}
        items = ((k, needles[k]) for k in subset_keys) if subset_keys is not None else needles.items()
        for key, (plain, wide) in items:
            if exact:
                n = len(exact_re[key].findall(data))
            else:
                n = _count(data, plain)
            if n == 0 and ext not in TEXT_ASSET:         # some editors store names as UTF-16
                n = _count(data, wide)
            if n:
                got[key] = n
        return got

    unread = 0
    with ThreadPoolExecutor(4) as pool:
        for rel, got in zip(whole, pool.map(read, whole)):
            if got is None:
                if rel in bodies:
                    unread += 1
                else:
                    skipped += 1
                continue
            if got == "gone":
                missing.append(rel)
                continue
            for key, n in got.items():
                out[key]["hits"].setdefault(rel, n)
        if unity_text_assets and unity_text_groups:
            ut_keys = tuple(unity_text_groups)
            for rel, got in zip(unity_text_assets, pool.map(lambda r: read(r, ut_keys), unity_text_assets)):
                if got is None:
                    skipped += 1
                    continue
                if got == "gone":
                    missing.append(rel)
                    continue
                for key, n in got.items():
                    out[key]["hits"].setdefault(rel, n)
    skipped += _left_out(repo, missing)
    for res in out.values():
        res.update(checked=len(assets) - skipped, skipped=skipped, bodies=len(bodies) - unread, unread=unread)
    return out


def _left_out(repo: Path, missing: list) -> int:
    """How many of the files that are not there git knows as left out of this copy (a sparse checkout). The others were
    deleted and not committed yet: they use nothing any more."""
    if not missing or folder.is_plain(repo):
        return 0
    rows = run_git(repo, "ls-files", "-t", "-z").stdout.decode("utf-8", "replace").split("\0")
    return len(set(missing) & {x[2:] for x in rows if x[:2] == "S "})


def _engine_asset_probes(repo: Path, files: list, def_files: list) -> list:
    """Extra asset lookup keys for Unity (.meta GUIDs) and Godot (res://, uid://)."""
    if not def_files:
        return []
    out: list = []
    if any(f.lower().endswith(".meta") for f in files):
        out += unityrefs.guids_for_files(repo, files, def_files)
    if godotrefs.project_prefix(files) is not None:
        out += godotrefs.probes_for_files(repo, files, def_files)
    return list(dict.fromkeys(out))


def _asset_hits(repo: Path, files: list, words: list, full: bool = False, exact: bool = False, extra_probes: list | None = None) -> dict:
    """The same for one name and its spellings."""
    probes = list(dict.fromkeys((words if exact else asset_words(words)) + list(extra_probes or ())))
    return asset_search(repo, files, {"": probes}, full=full, exact=exact)[""]


NO_ASSETS = {"hits": {}, "via": {}, "checked": 0, "skipped": 0, "packages": 0, "bodies": 0, "unread": 0}


def symbol_refs(repo: Path, cfg: dict, symbol: str, assets: bool = True, full: bool = False, shared: dict | None = None,
                keep: bool = True) -> dict:
    """shared: what several names have in common (the files, the map, one grep, one asset pass); see many().
    keep: save the result as the record that `review check` looks for."""
    shared = shared or {}
    data = shared.get("data") or repomap.load(repo, cfg)
    res = impact.symbol_impact(repo, cfg, data, symbol, hits=shared.get("grep"), masks=shared.get("masks"), around=not shared)
    word = res["word"]
    files = shared.get("files") or _files(repo)
    low = word.lower()
    named = [f for f in files if low in os.path.basename(f).lower() and not repomap._skipped(f)]
    def_files = set(res["def_files"])
    extra = _engine_asset_probes(repo, files, sorted(def_files)) if assets and not shared else []
    asset = dict(NO_ASSETS) if not assets else shared["assets"][symbol] if shared else _asset_hits(repo, files, res["words"], full, extra_probes=extra)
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
           "def_files": sorted(def_files), "rev": data["rev"], "type": _is_type(data, word)}
    out["named"] = _named(named, def_files)
    out["none"] = not (code or tests or asset["hits"] or res["docs"])
    out["missed"] = folder.missed(repo)
    out["unsaved"] = "" if not keep else _save(repo, "refs", word, dict({k: v for k, v in out.items() if k != "defs"}, defs=len(defs)))
    return out


def _named(named: list, def_files: set) -> list:
    """The files with the word in their name, without those that define it, their header or source file, and Foo.cs.meta."""
    own = [os.path.basename(f) for f in def_files]
    return [f for f in named if f not in def_files and not any(fileuse.pair(f, d) for d in def_files)
            and not any(os.path.basename(f).startswith(b + ".") for b in own)]


def _is_type(data: dict, word: str) -> bool:
    """A class, struct or enum: the project defines it, or the name is spelled like an Unreal type that is not here (any more)."""
    kinds = {kind for rows in data["defs"].values() for _, kind, name in rows if re.split(r"::|\.", name)[-1] == word}
    return "type" in kinds or not kinds and bool(re.match(r"[UAFEIS][A-Z][a-z]", word))


# ------------------------------------------------------------------ refs: a folder or a file
MAX_NAMES = 400                                          # of the definitions in one folder


def path_refs(repo: Path, cfg: dict, target: str, assets: bool = True, full: bool = False, called: list | None = None) -> dict:
    """called: the files that `target` is the name of, when it is no path."""
    data, files = repomap.load(repo, cfg), _files(repo)
    out = _path_names(repo, cfg, data, files, target, called)
    _path_uses(repo, data, files, out, impact._grep(repo, *out["words"]) if out["words"] else {}, {})
    extra = _engine_asset_probes(repo, files, out["inside"]) if assets else []
    found = _asset_hits(repo, files, out["probe"], full, bool(out["plain"]) and not extra, extra_probes=extra) if (out["probe"] or extra) and assets else None
    return _path_result(repo, out, found)


def _path_names(repo: Path, cfg: dict, data: dict, files: list, target: str, called: list | None = None) -> dict:
    """The result without the uses and the assets. "words": what to look for in the code, "probe": in the assets."""
    rel = target if called else target.replace("\\", "/").strip("/")
    inside = called or [f for f in files if f == rel or f.startswith(rel + "/")]
    if not inside:
        raise Fail(t("refs.nopath", target))
    inside_set = set(inside)
    own = [f for f in inside if repomap.language(f)]
    stems = sorted({fileuse.stem(f) for f in own if fileuse.spoken(f) == fileuse.stem(f)})
    plain = [] if own else list(dict.fromkeys(fileuse.stem(f) for f in inside if len(fileuse.stem(f)) > 3))[:MAX_NAMES]     # assets, settings, data
    types, others = [], []
    for f in inside:
        for _, kind, name in data["defs"].get(f, []):
            (types if kind == "type" else others).append(re.split(r"::|\.", name)[-1])
    # a type is defined twice only where another type has its name; its constructor in the .cpp is no second definition
    outer = [(kind, re.split(r"::|\.", name)[-1]) for f, rows in data["defs"].items() if f not in inside_set for _, kind, name in rows]
    elsewhere = {n for kind, n in outer if kind == "type"} | {n for _, n in outer} - set(types)
    ordered = sorted(set(types)) + sorted(set(others) - set(types))
    shared = sorted(n for n in set(ordered) if n in elsewhere)
    every = [n for n in ordered if WORD.fullmatch(n) and len(n) > 2 and n not in elsewhere]
    names = every[:MAX_NAMES]                             # the types come first, and all of them are looked for in the assets
    probe = names[:max(40, len(set(types) & set(names)))]
    prof = profiles.active(cfg, list(data["files"]))
    related = [r for n in probe for r in (prof.related_names(n) if prof is not None and hasattr(prof, "related_names") else [])]
    return {"mode": "path", "target": rel, "called": sorted(called or []), "files": len(inside), "inside": sorted(inside_set), "names": names, "capped": len(every) - len(names),
            "stems": stems, "shared": shared, "rev": data["rev"], "by_file": not own or any(fileuse.ext(f) not in fileuse.BY_NAME for f in own),
            "plain": plain, "words": list(dict.fromkeys(names + stems + [fileuse.spoken(f) for f in own] + plain)),
            "probe": list(dict.fromkeys(probe + related + [s for s in stems if len(s) > 3] + plain))}


def _path_uses(repo: Path, data: dict, files: list, out: dict, hits: dict, masks: dict) -> None:
    """Fill in who uses the files from outside. hits: one _grep for the words of this result, and perhaps of others."""
    inside, names, stems = set(out["inside"]), out["names"], out["stems"]
    reader = fileuse.Reader(repo, masks)
    # the name of a file is a word in the code where the language says so, or where the file has that word itself
    spoken = {fileuse.stem(f) for f in out["inside"] if fileuse.ext(f) in fileuse.WORD_IS_FILE
              or repomap.language(f) and fileuse.stem(f) in stems and any(impact._word_in(x, fileuse.stem(f)) for x in reader(f)[1])}
    stems = [s for s in stems if s in spoken]
    mine = re.compile(r"(?<![\w$])(?:%s)(?![\w$])" % "|".join(re.escape(w) for w in out["words"])) if out["words"] else None
    listed = re.compile(r"(?<![\w.-])(?:%s)(?![\w-])" % "|".join(re.escape(w) for w in sorted(
        {out["target"]} if out["called"] else {os.path.basename(f) for f in inside} | set(out["plain"]))))
    outside: dict = defaultdict(list)
    docs: Counter = Counter()
    dropped = 0
    importing = fileuse.lines_naming(repo, data, files, inside, hits, apart=bool(out["called"]), reader=reader)
    for path in sorted(set(hits) | set(importing)):
        if path in inside and path not in importing or repomap._skipped(path):
            continue
        rows = [(no, text) for no, text in hits.get(path, ()) if mine and mine.search(text)]
        if not repomap.language(path):
            docs[path] += sum(1 for _, text in rows if listed.search(text))
            continue
        lines, mask = reader(path)
        calls = importing.get(path, {})
        for no in sorted(set(calls) | {no for no, _ in rows}):
            text = lines[no - 1] if 0 < no <= len(lines) else dict(rows).get(no, "")
            code = mask[no - 1] if 0 < no <= len(mask) else text
            here = set(WORD.findall(code)) if path not in inside else ()
            found = [w for w in names if w in here] if here else []
            found += [w for w in stems if w not in found and path not in inside and impact._word_in(code, w)
                      and not fileuse.elsewhere(data, path, w, inside)]
            if out["plain"]:                                     # a file of data is named in a string: "Data/Items", "/Game/BP_Hero"
                kind, found = "text", [w for w in out["plain"] if impact._word_in(text, w)]
            elif no in calls:
                kind, found = "include", found or sorted({fileuse.stem(f) for f in calls[no]})
            elif not found:
                dropped += path not in inside and not mine.search(code)
                continue
            else:
                kind = ("include" if re.match(r"\s*(?:#\s*include|import|using|from)\b", code)
                        else "fwd" if re.match(r"\s*(?:class|struct|enum)\s+\w+\s*;", code) else "code")
            outside[path].append({"line": no, "kind": kind, "names": found[:3], "text": short(text.strip(), 140)})
    out.update(outside=dict(outside), docs={p: n for p, n in docs.items() if n}, dropped=dropped)


def _path_result(repo: Path, out: dict, asset: dict | None) -> dict:
    """With what the assets say; the assets below the path itself are no use from outside."""
    rel = out["target"]
    asset = dict(asset or NO_ASSETS)
    asset["hits"] = {p: n for p, n in asset["hits"].items() if p != rel and not p.startswith(rel + "/") and p not in out["inside"]}
    out["assets"] = asset
    out["none"] = not (out["outside"] or asset["hits"] or out["docs"])
    out["unread"] = not out["by_file"] and not out["names"] and any(repomap.language(f) for f in out["inside"])
    out["missed"] = folder.missed(repo)
    out["unsaved"] = _save(repo, "refs", rel.rstrip("/").split("/")[-1], out)
    _save(repo, "refs", rel, out)
    return out


def _as_path(repo: Path, target: str) -> str | None:
    """The path inside the repository that this target names, or None: a symbol."""
    as_path = folder.rel(repo, target)
    if not as_path or os.path.isabs(as_path):
        raise Fail(t("refs.nopath", target))
    if "/" in as_path or os.path.splitext(as_path)[1] or (repo / as_path).is_dir():
        if (repo / as_path).exists():
            return as_path
    return None


def _as_file(repo: Path, data: dict, files: list, target: str, defined) -> list:
    """The files that a target is the name of, when it is no name in the code: "CombatLog.h", "CombatLog", "ui/helpers".

    defined: tells whether the code defines the name (asked last, it takes a search)."""
    with_ext = fileuse.is_file_name(target)
    known = {re.split(r"::|\.", name)[-1] for rows in data["defs"].values() for _, _, name in rows}
    if not with_ext and re.split(r"::|\.", target)[-1] in known:
        return []
    got = fileuse.called(files, target)
    if not got and with_ext and re.split(r"\.", target)[-1] not in known:
        raise Fail(t("refs.nopath", target))             # else it would be a search for "h"
    return got if got and (re.search(r"[./]", target) or not defined()) else []      # Game.Target.cs is Game.Target, not some Target


def _not_a_module(data: dict, target: str) -> None:
    """"Game/Items" is what the map calls a folder: no path and no symbol. Say which call takes it."""
    if "/" in target and target.strip("/") in data["modules"]:
        raise impact.module_instead(target.strip("/"))


def refs(repo: Path, cfg: dict, target: str, assets: bool = True, full: bool = False) -> dict:
    target = target.strip()
    path = _as_path(repo, target)
    if path is not None:
        return path_refs(repo, cfg, path, assets, full)
    data = repomap.load(repo, cfg)
    _not_a_module(data, target)
    real = impact.real_names(repo, cfg, data, [target]).get(target)
    called = [] if real else _as_file(repo, data, _files(repo), target, lambda: impact.symbol_impact(repo, cfg, data, target, around=False)["defs"])
    if called:
        return path_refs(repo, cfg, target, assets, full, called)
    return dict(symbol_refs(repo, cfg, real or target, assets, full), given=target if real else "")


# ------------------------------------------------------------------ refs: several names at once
MAX_TARGETS = 40


def targets_of(repo: Path, *values) -> list:
    """The names a caller gave, as a list: ["A", "B"], "A, B", "A B" or '["A", "B"]'. A path with a space stays whole."""
    out: list = []
    for value in values:
        if isinstance(value, str) and value.strip().startswith("["):
            try:
                value = json.loads(value)
            except ValueError:
                value = value.strip().strip("[]")
        if isinstance(value, (list, tuple)):
            out += targets_of(repo, *value)
        elif isinstance(value, str) and value.strip():
            value = value.strip().strip("\"'`")
            parts = [value] if (repo / value).exists() else [p.strip("\"'`") for p in re.split(r"[,;\s]+", value)]
            out += [p for p in parts if p]
    return list(dict.fromkeys(out))


def many(repo: Path, cfg: dict, targets: list, assets: bool = True, full: bool = False) -> dict:
    """The result of refs() for each target. The names share the map, one `git grep` and one pass over the assets."""
    left = targets[MAX_TARGETS:]
    rows: dict = {}
    symbols, words = [], {}
    paths: dict = {}                                     # target -> the result without its uses and assets
    data, files = repomap.load(repo, cfg), _files(repo)
    masks, read = {}, {}                                 # two: a symbol leaves the strings of some languages in
    prof_files = list(data["files"])
    asked = targets[:MAX_TARGETS]
    real = impact.real_names(repo, cfg, data, [x for x in asked if re.fullmatch(r"\w+", x)])
    maybe = [x for x in asked if x not in real and re.fullmatch(r"[\w$]+", x) and fileuse.called(files, x)]
    seen = impact._grep(repo, *maybe) if maybe else {}
    for target in asked:
        try:
            path = _as_path(repo, target)
            if path is not None:
                paths[target] = _path_names(repo, cfg, data, files, path)
                continue
            _not_a_module(data, target)
            called = [] if target in real else _as_file(
                repo, data, files, target, lambda: impact.symbol_impact(repo, cfg, data, target, hits=seen, masks=masks, around=False)["defs"])
            if called:
                paths[target] = _path_names(repo, cfg, data, files, target, called)
                continue
            words[target] = impact.words_of(cfg, prof_files, real.get(target, target))
            symbols.append(target)
        except Fail as exc:
            rows[target] = {"mode": "error", "error": str(exc)}
    groups = {}
    for s in symbols:
        sym_defs = [f for f, rows in data["defs"].items() for _, _, nm in rows if re.split(r"::|\.", nm)[-1] in words[s]]
        extra = _engine_asset_probes(repo, files, sym_defs) if assets else []
        groups[s] = list(dict.fromkeys(asset_words(words[s]) + extra))
    for p, r in paths.items():
        if r["probe"] and not r["plain"]:
            extra = _engine_asset_probes(repo, files, r["inside"]) if assets else []
            groups[p] = list(dict.fromkeys(asset_words(r["probe"]) + extra))
    found = asset_search(repo, files, groups, full=full) if assets and groups else {}
    plain = {p: list(dict.fromkeys(r["probe"] + _engine_asset_probes(repo, files, r["inside"]))) for p, r in paths.items() if r["plain"]}
    if assets and plain:
        found = {**found, **asset_search(repo, files, plain, full=full, exact=True)}
    every = dict.fromkeys([w for s in symbols for w in words[s]] + [w for r in paths.values() for w in r["words"]])
    hits = impact._grep(repo, *every) if every else {}
    for p, r in paths.items():
        _path_uses(repo, data, files, r, hits, read)
        rows[p] = _path_result(repo, r, found.get(p))
    shared = {"data": data, "files": files, "masks": masks, "assets": found, "grep": hits}
    for s in symbols:
        rows[s] = symbol_refs(repo, cfg, real.get(s, s), assets, full, dict(shared, assets={real.get(s, s): found.get(s)}) if found else shared)
        rows[s]["given"] = s if s in real else ""
    return {"mode": "many", "rows": [[x, rows[x]] for x in asked], "left": left}


def _some(items: list, n: int) -> str:
    return ", ".join(items[:n]) + (" ..." if len(items) > n else "")


def _defined(res: dict) -> str:
    """Where a name is defined, rather than one of its forward declarations or a constructor."""
    def rank(p):
        text = p["text"].rstrip()
        return (text.endswith(";"), not re.match(r"(?:template\b.*>\s*)?(?:class|struct|enum|union|interface|def|func|fn|type|public|export)\b", text))
    if not res["defs"]:
        return t("refs.row.nodef")
    best = min(res["defs"], key=rank)
    return "%s:%d" % (best["path"], best["line"]) + (t("refs.row.fwd") if re.match(r"(?:class|struct|enum)\s[^{(]*;", best["text"]) else "")


def _importing_first(res: dict) -> list:
    """The files that use a path: those that include or import it before those that only use a name of it."""
    return sorted(res["outside"], key=lambda p: (not any(r["kind"] == "include" for r in res["outside"][p]), p))


def _imports(res: dict) -> str:
    """How many of the uses include or import the file. C#, Java, Go ... have no such line for a file: the names inside count."""
    n = sum(r["kind"] == "include" for rows in res["outside"].values() for r in rows)
    return t("refs.row.imports", n) if res["by_file"] and not res["plain"] else ""


def render_many(res: dict) -> str:
    """One line per name and which of them nothing refers to."""
    used, free, unsure, bad, alike = [], [], [], [], []
    body, notes = [], []
    max_packages, max_skipped, any_bodies, any_unread = 0, 0, False, False
    for name, r in res["rows"]:
        if r["mode"] == "error":
            bad.append(name)
            body.append("- %s: %s" % (name, r["error"]))
            continue
        given, name = r.get("given"), r["symbol"] if r.get("given") else name
        a = r["assets"]
        max_packages = max(max_packages, int(a.get("packages") or 0))
        max_skipped = max(max_skipped, int(a.get("skipped") or 0))
        any_bodies = any_bodies or bool(a.get("bodies"))
        any_unread = any_unread or bool(a.get("unread"))
        hits, settings = _split(r)
        data = "; " + t("refs.settings", len(settings), _some(settings, 2)) if settings else ""
        partial = r["none"] and _unsure(r)
        (unsure if partial else alike if r["none"] and r.get("named") else free if r["none"] else used).append(name)
        if r["mode"] == "path":
            n, first = sum(len(v) for v in r["outside"].values()), _importing_first(r)
            body.append(t("refs.row.path", t("refs.row.file", name, _some(r["called"], 3)) if r["called"] else name, len(r["names"]), n,
                          _imports(r), _some(first, 3) or "-", len(hits), _some(hits, 2) or "-")
                        + ("; " + t("impact.docs", sum(r["docs"].values()), _some(sorted(r["docs"]), 2)).lstrip("- ") if r["docs"] else "") + data)
        else:
            where = _defined(r)
            uses = ["%s:%d" % (p["path"], p["line"]) for p in r["code"]]
            row = t("refs.row", "%s (%s)" % (name, t("refs.row.given", given)) if given else name, where, len(uses), len({p["path"] for p in r["code"]}), len(r["tests"]), len(hits))
            more = [_some(uses, 3)] if uses else []
            if hits:
                more.append(_some(hits, 2))
            if r["docs"]:
                more.append(t("impact.docs", sum(r["docs"].values()), _some(sorted(r["docs"]), 2)).lstrip("- "))
            if r["named"] and r["none"]:
                more.append(t("refs.named", len(r["named"])) + ": " + _some(r["named"], 3))
            body.append(row + (": " + "; ".join(more) if more else "") + data)
        for x in _limits(r):
            if x not in notes:
                notes.append(x)
        if a["skipped"] and not any(n.startswith(t("refs.assets.skipped", a["skipped"])) for n in notes):
            notes.append(t("refs.assets.skipped", a["skipped"]))
        if a.get("unread") and not any(n.startswith(t("refs.assets.unread", a["bodies"], a["unread"])) for n in notes):
            notes.append(t("refs.assets.unread", a["bodies"], a["unread"]))
    L = [t("refs.many.head", len(res["rows"]), len(used), len(free) + len(alike) + len(unsure)), t("impact.approx")] + body + ["  " + x for x in notes]
    if max_packages > 0 and max_skipped == 0 and not any_bodies and not any_unread:
        L.append("  " + t("refs.many.assets.done", max_packages))
    if res["left"]:
        L.append(t("refs.many.left", MAX_TARGETS, _some(res["left"], 10)))
    if free:
        L.append(t("refs.many.none", ", ".join(free)))
    if alike:
        L.append(t("refs.many.named", ", ".join(alike)))
    if unsure:
        L.append(t("refs.many.unsure", ", ".join(unsure)))
    if used:
        L.append(t("refs.many.some", ", ".join(used), json.dumps({"target": used[0]}, ensure_ascii=False)))
    if sum(1 for _, r in res["rows"] if r.get("type") and r.get("def_files")) > 1:
        L.append(t("delorder.hint", json.dumps({"remove": [t("delorder.sample"), "..."]}, ensure_ascii=False)))
    return "\n".join(L)


ASKS_USES = re.compile(r"쓰는\s*곳|쓰이는|쓰이나|쓰고\s*있|사용처|사용하는\s*곳|참조\s*(?:하는|되|가|있|없|찾|검색)|부르는\s*곳|호출하는\s*곳|호출되|안\s*쓰|미사용|"
                       r"지워도|삭제해도|없애도|\bunused\b|\bnever (?:used|called)\b|\breferenc(?:ed|es)\b|\b(?:is|are|where|still|being|anything|anyone|who)\b[^.?!\n]{0,60}\buse[sd]?\b|\bsafe to (?:delete|remove)\b", re.I)
A_NAME = re.compile(r"(?<![\w./\\:-])([A-Za-z_][A-Za-z0-9_]*(?:::[A-Za-z0-9_]+)?)(?![A-Za-z0-9_/\\:-]|\.[A-Za-z0-9])")   # ASCII: a Korean particle may follow


# A request to plan a change, to look for structural problems, or to remove code. The model then searches file by file
# unless it is told which calls answer the first questions. A word for the work and a word for code must both be there:
# "여행 계획 세워줘" and "로그 파일 지워줘" get nothing.
CODE_WORD = re.compile(r"코드|소스|클래스|구조체|함수|메서드|모듈|컴포넌트|서브시스템|헤더|리팩[터토]링|구현|버그|저장소|언리얼|유니티|고도\s*엔진|블루프린트|플러그인|"
                       r"아키텍처|\b(?:code|codebase|source|class(?:es)?|structs?|functions?|methods?|modules?|components?|subsystems?|headers?|"
                       r"refactor\w*|implement\w*|bugs?|repo(?:sitory)?|unreal|unity|godot|blueprints?|plugins?|architecture)\b|"
                       r"[\w/\\]\.(?:cpp|cc|h|hpp|cs|py|gd|ts|tsx|js|rs|go|java|kt)\b", re.I)
ASKS_PLAN = re.compile(r"(?:계획|설계안?|방안)(?:을|를|도|부터|만)?\s*(?:먼저\s*|좀\s*|한번\s*)?(?:세우|세워|짜|만들|작성|수립|잡아|정리|제안|제시|알려|내\s*줘|부탁|해\s*[줘봐])|"
                       r"어떻게\s*(?:고칠|바꿀|나눌|옮길|합칠)지|\b(?:plan|design|propose|outline|draft)\b[^.?!\n]{0,60}\b(?:change|changes|refactor\w*|fix(?:es)?|"
                       r"migration|implementation|feature|split|cleanup|rework|restructur\w*)\b|\b(?:make|write|create|draft|give me|need|come up with)\b[^.?!\n]{0,30}\bplan\b", re.I)
ASKS_STRUCTURE = re.compile(r"구조(?:적|상|적인|상의|에서|를|가|의)?[^.?!\n]{0,20}(?:문제|결함|개선|분석|파악|검토|점검|살펴|훑어|봐\s*줘|설명)|아키텍처|순환\s*(?:참조|의존)|"
                            r"의존\s*(?:성|관계|방향)|결합도|기술\s*부채|중복(?:된|되는)?\s*(?:코드|구현|클래스|로직|정의)|"
                            r"\b(?:structural|architectur\w+|design)\s+(?:problems?|issues?|flaws?|review|weakness\w*)|\b(?:code|project|module)\s+structure\b|"
                            r"\b(?:circular|cyclic)\s+(?:dependenc\w+|includes?|imports?)|\bdependency\s+(?:cycles?|graph)|\b(?:technical|tech)\s+debt|"
                            r"\bcode\s+smells?|\bduplicate[ds]?\s+(?:code|class\w*|implementation\w*|logic)", re.I)
_REMOVE = r"(?:삭제|제거|지우|지워|없애|없앨|정리|걷어|치우|치워|들어내)"
ASKS_REMOVE = re.compile(r"(?:코드|소스|클래스|구조체|함수|메서드|모듈|컴포넌트|서브시스템|헤더|플러그인|타입|구현|변수)[^.?!\n]{0,25}" + _REMOVE + r"|"
                         r"(?:안\s*쓰(?:는|이는)|쓰지\s*않는|사용하지\s*않는|미사용|죽은|레거시|legacy|옛|낡은|중복(?:된)?)[^.?!\n]{0,25}" + _REMOVE + r"|"
                         r"\b(?:delete|remove|removing|deleting|clean(?:ing)?\s*up|get\s+rid\s+of|prune|strip\s+out|drop)\b[^.?!\n]{0,50}\b(?:code|class(?:es)?|structs?|"
                         r"functions?|methods?|modules?|components?|subsystems?|headers?|plugins?|types?|legacy|unused|dead|duplicates?|duplicated)\b|"
                         r"\bdead\s+code\b|\bcode\s+clean-?\s?up\b", re.I)


PROJECT_WORD = re.compile(r"프로젝트|\bproject\b", re.I)            # enough beside a structural problem, too little beside a plan
_EXECUTES_PLAN = re.compile(
    r"(?:계획(?:서)?|플랜|설계서?|plan\.md)(?:을|를|대로|에\s*따라|의\s*단계)?[^.!?\n]{0,45}"
    r"(?:구현|실행|적용|반영|수행|처리|진행|끝까지\s*(?:해|진행|구현|적용|마무리|완료))|"
    r"(?:\.plan\.md|plan\.md)\b[^.!?\n]{0,60}(?:구현|실행|적용|반영|고쳐|수정|진행|끝까지|\b(?:implement|execute|apply|follow|carry\s+out|fix)\b)|"
    r"\b(?:implement|execute|apply|carry\s+out|follow)\b[^.!?\n]{0,40}\b(?:the\s+|this\s+|that\s+)?(?:plan|steps)\b",
    re.I,
)
_CREATES_PLAN = re.compile(
    r"(?:계획|설계안?|방안)(?:을|를|도|부터|만)?\s*(?:먼저\s*|좀\s*|한번\s*)?(?:세우|세워|짜|만들|작성|수립|제안|제시)|"
    r"\b(?:make|write|create|draft|propose|outline)\b[^.?!\n]{0,30}\b(?:a\s+|new\s+)?plan\b",
    re.I,
)
NAME_REMOVED = re.compile(r"(?<![\w:])([A-Za-z_][\w:]{0,99})\s?(?:을|를)?\s?(?:(?:다|모두|전부|좀|이제|완전히)\s)?" + _REMOVE + r"|"
                          r"\b(?:delete|remove|get\s+rid\s+of|drop)\s+(?:the\s+)?([A-Za-z_][\w:]{0,99})", re.I | re.A)


def _names_in(message: str, most: int) -> list:
    return [n for n in dict.fromkeys(A_NAME.findall(message)) if re.search(r"[a-z0-9][A-Z]|[A-Za-z0-9]_[A-Za-z0-9]|::|^[UAFEI][A-Z][a-z]", n)][:most]


def call_text(*calls) -> str:
    return "tool_call " + json.dumps({"calls": [{"name": n, "arguments": a} for n, a in calls]}, ensure_ascii=False)


def about(message: str) -> dict:
    """What a message asks for: {"plan", "structure", "remove"}, all False when it is not about code."""
    message = message or ""
    if _EXECUTES_PLAN.search(message) and not _CREATES_PLAN.search(message):
        return {"plan": False, "structure": False, "remove": False}
    asks_plan = bool(ASKS_PLAN.search(message))
    names = _names_in(message, 12)
    structure = bool(ASKS_STRUCTURE.search(message))
    if not (names or CODE_WORD.search(message) or PROJECT_WORD.search(message) and structure):
        return {"plan": False, "structure": False, "remove": False}
    return {"plan": asks_plan, "structure": structure,
            "remove": bool(ASKS_REMOVE.search(message) or any(a in names or b in names for a, b in NAME_REMOVED.findall(message)))}


def hint(message: str, seen: set | None = None, *, small_repo: bool = False) -> str | None:
    """The ready calls for a question about the uses of a name, for a plan, for structural problems and for removing code
    (the tools are behind tool_search, so they are easily passed over). seen: the kinds this session has had already;
    the general ones are shown once per session, the one with the names of this message every time.
    small_repo: skip heavy exploration/planning boilerplate on small repos while keeping direct symbol_refs hints."""
    message = message or ""
    if message.lstrip().startswith("/"):              # a skill or a command: it brings its own instructions
        return None
    seen = set() if seen is None else seen
    names = _names_in(message, 12)
    if names and ASKS_USES.search(message):
        args = {"target": names[0]} if len(names) == 1 else {"targets": names}
        return t("refs.hint", call_text(("symbol_refs", args)))
    if small_repo:
        return None
    asks = about(message)
    sample = names or [t("refs.hint.name", 1), t("refs.hint.name", 2)]
    plan = t("refs.hint.plan") if asks["plan"] and "plan" not in seen else ""
    if plan:
        seen.add("plan")
    if (asks["structure"] or asks["plan"]) and "structure" not in seen:
        seen.update(("structure", "remove"))          # its text covers removing too
        return _lines(t("refs.hint.structure", call_text(("repo_map", {})), call_text(("symbol_refs", {"targets": sample})),
                 call_text(("code_impact", {"target": sample[0]}))), plan)
    if asks["remove"] and "remove" not in seen:
        seen.add("remove")
        return _lines(t("refs.hint.remove", call_text(("symbol_refs", {"targets": sample})), call_text(("symbol_refs", {"target": t("refs.hint.folder")})),
                        call_text(("code_impact", {"remove": sample}))), plan)
    return plan or None


def _lines(*parts) -> str:
    return "\n".join(p for p in parts if p)


def render_refs(res: dict, limit: int = 40) -> str:
    L = []
    a = res["assets"]
    if res["mode"] == "symbol":
        L.append(t("refs.head.sym", res["symbol"], len(res["defs"]), len(res["code"]), len({p["path"] for p in res["code"]}),
                   len(res["tests"]), len(res["named"]), len(_split(res)[0])))
        L.append(t("impact.approx"))
        if res.get("given"):
            L.append(t("impact.given", res["given"], res["symbol"]))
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
        L.append(t("refs.head.path", res["target"], res["files"], len(res["names"]), n_out, len(res["outside"]), len(_split(res)[0])))
        L.append(t("impact.approx"))
        if res["called"]:
            L.append("  " + t("refs.isfile", res["target"], ", ".join(res["called"][:6]) + (" ..." if len(res["called"]) > 6 else "")))
        if res["plain"]:
            L.append("  " + t("refs.plainfile"))
        elif not res["by_file"]:
            L.append("  " + t("refs.byname"))
        if res["names"]:
            L.append("  " + t("refs.defs.inside", ", ".join(res["names"][:12]) + (" ..." if len(res["names"]) > 12 else "")))
        if res.get("shared"):
            L.append("  " + t("refs.shared", len(res["shared"]), ", ".join(res["shared"][:6])))
        if res["outside"]:
            L.append("  " + t("refs.outside") + _imports(res))
            shown = 0
            for path in _importing_first(res):
                for r in res["outside"][path]:
                    if shown >= limit:
                        break
                    L.append("    %s:%d [%s] %s >> %s" % (path, r["line"], r["kind"], "/".join(r["names"]), r["text"]))
                    shown += 1
            if n_out > shown:
                L.append("    " + t("map.more", n_out - shown))
        if res["docs"]:
            L.append("  " + t("impact.docs", sum(res["docs"].values()), ", ".join(sorted(res["docs"])[:6])))
    if res.get("dropped"):
        L.append("  " + t("refs.dropped", res["dropped"]))
    if a["hits"]:
        L.append("  " + t("refs.assets", len(a["hits"]), a["checked"]))
        for path, n in sorted(a["hits"].items(), key=lambda kv: -kv[1])[:20]:
            via = (a.get("via") or {}).get(path)
            L.append("    %s (%s)" % (path, ", ".join(short(x, 90) for x in via) if via else n))
        if len(a["hits"]) > 20:
            L.append("    " + t("map.more", len(a["hits"]) - 20))
    elif a["checked"]:
        more = ""                                      # the header holds the name of every type an asset uses: no reason to read more
        if a.get("packages") and not a.get("bodies") and not a.get("unread"):
            more = t("refs.assets.header") if not (res.get("type") or res["mode"] == "path") else "" if a["skipped"] else t("refs.assets.enough")
        L.append("  " + t("refs.assets.none", a["checked"]) + (" " + more if more else ""))
    if a["skipped"]:
        L.append("  " + t("refs.assets.skipped", a["skipped"]))
    if a.get("unread"):
        L.append("  " + t("refs.assets.unread", a["bodies"], a["unread"]))
    key = res["word"] if res["mode"] == "symbol" else res["target"].rstrip("/").split("/")[-1]
    L += ["  " + x for x in _limits(res)]
    if res["none"]:
        L.append(t("refs.none.partial" if _unsure(res) else "refs.none.named" if res.get("named") else "refs.none", key))
    else:
        L.append(t("refs.some.partial" if _unsure(res) else "refs.some", key))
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
    p.add_argument("target", nargs="+", help="a symbol, or a folder/file inside the repository; several give one line each")
    p.add_argument("--no-assets", action="store_true", help="skip the search of asset files")
    p.add_argument("--full-assets", action="store_true", help="read Unreal packages whole instead of the names in their header (slow)")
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
        names = [args.target] if isinstance(args.target, str) else list(args.target)
        if len(names) == 1:
            say(render_refs(refs(repo, cfg, names[0], not args.no_assets, args.full_assets), args.limit))
        else:
            say(render_many(many(repo, cfg, names, not args.no_assets, args.full_assets)))
    else:
        say(render_state(shared_state(repo, cfg, args.name, args.where)))
    return 0
