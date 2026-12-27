"""Gate check for Unreal: a type that this commit removes (UCLASS, USTRUCT, UENUM, UINTERFACE) while assets still use it.

The build does not notice it: the code compiles, and the assets lose their class when the editor loads them. An asset
names a type without its U, A or F prefix, next to the module it comes from (`/Script/Module`). A redirect in the
config (`[CoreRedirects]`) makes a rename or a move safe, so what a redirect covers is not reported.

The names come from the index of asset headers (assetindex). When the time of the hook is not enough to bring the index
up to date the finding says so, and the index goes on being built in the background.
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from . import assetindex, gate, godotrefs, refs, unityrefs
from .gitio import INDEX, WORKTREE, Timeout, file_at, git, left, tracked
from .msg import t
from .util import decode

ITEM = "deleted_type"
HEADERS = (".h", ".hpp", ".hh", ".hxx", ".inl")
RESERVE = 0.9                         # seconds of the hook's budget kept for writing the index and the other checks
MAX_ROWS = 8

_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"", re.S)
_MACRO = re.compile(r"^[ \t]*(UCLASS|USTRUCT|UENUM|UINTERFACE)\s*\(", re.M)
_TYPE = re.compile(r"\s*(?:template\s*<[^>]*>\s*)?(class|struct|enum(?:\s+(?:class|struct))?|namespace)\s+"
                   r"((?:(?:\w+\s*\([^)]*\)|\[\[[^\]]*\]\]|[A-Z][A-Z0-9_]*)\s+)*)(\w+)")
_REDIRECT = re.compile(r"^\s*[+.!-]?\s*(Active)?(Class|Struct|Enum|Package|GameName|Object|Type)\w*Redirects\s*=\s*\((.*)\)", re.I)
_FIELD = re.compile(r"(\w+)\s*=\s*(?:\"([^\"]*)\"|([^,)\s]+))")


def _no_comments(text: str) -> str:
    return _COMMENT.sub(lambda m: '""' if m.group(0)[0] == '"' else re.sub(r"[^\n]", " ", m.group(0)), text)


def reflected_types(text: str) -> dict:
    """{C++ name: the macro in front of it} of the types the engine knows about."""
    out: dict = {}
    if not re.search(r"\bU(?:CLASS|STRUCT|ENUM|INTERFACE)\b", text):
        return out
    text = _no_comments(text)
    for m in _MACRO.finditer(text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        d = _TYPE.match(text, i)
        if d:
            out[d.group(3)] = m.group(1)
    return out


def asset_name(name: str) -> str:
    """The name an asset uses: without the prefix U, A or F; an enum keeps its E."""
    return name[1:] if re.match(r"[UAF][A-Z0-9]", name) else name


def modules_of(files: list) -> dict:
    """{folder of a module: its name}, from the *.Build.cs files."""
    return {f.rsplit("/", 1)[0] if "/" in f else "": f.rsplit("/", 1)[-1][:-len(".Build.cs")] for f in files if f.endswith(".Build.cs")}


def module_at(path: str, modules: dict) -> str:
    d = path
    while "/" in d:
        d = d.rsplit("/", 1)[0]
        if d in modules:
            return modules[d]
    return modules.get("", "")


def redirects(texts: list) -> list:
    """[(kind, old name, module or "", is it a part of the name)] from the text of ini files."""
    out = []
    for text in texts:
        for line in text.splitlines():
            m = _REDIRECT.match(line)
            if not m:
                continue
            fields = {k.lower(): a or b for k, a, b in _FIELD.findall(m.group(3))}
            old = next((fields[k] for k in ("oldname", "oldclassname", "oldstructname", "oldenumname", "oldgamename", "oldpackagename", "oldtypename")
                        if fields.get(k)), "")
            part = fields.get("matchsubstring", "").lower() in ("true", "1") or fields.get("matchwildcard", "").lower() in ("true", "1")
            kind = m.group(2).lower()
            if not old:
                continue
            if kind in ("package", "gamename"):
                out.append(("package", old, "", part))
            else:
                where = re.match(r"/Script/(\w+)\.(.+)$", old)
                out.append((kind, where.group(2) if where else old.rsplit(".", 1)[-1], where.group(1) if where else "", part))
    return out


def redirected(name: str, module: str, rules: list) -> bool:
    for kind, old, where, part in rules:
        if kind == "package":
            if module and (old == "/Script/" + module or part and old in "/Script/" + module):
                return True
        elif (not where or not module or where == module) and (old == name or part and old in name):
            return True
    return False


def _defined_in(repo, names: list, new: str, changed: dict, deleted: set) -> dict:
    """{name: [module folders' files that define it in the new state]}"""
    out: dict = {n: [] for n in names}
    for path, text in changed.items():
        for n in reflected_types(text):
            if n in out:
                out[n].append(path)
    args = ["grep", "-l", "-w", "-F"] + [x for n in names for x in ("-e", n)]
    args += ["--cached"] if new == INDEX else [] if new == WORKTREE else [new]
    rows = git(repo, *args, "--", *("*" + e for e in HEADERS), check=False).splitlines()
    for row in rows:
        path = row.split(":", 1)[1] if new not in (INDEX, WORKTREE) and ":" in row else row
        if path in changed or path in deleted:
            continue
        text = "\n".join(file_at(repo, new, path) or [])
        if any(n in text for n in names):
            for n in reflected_types(text):
                if n in out:
                    out[n].append(path)
    return out


# ------------------------------------------------------------------ keeping the index warm
_warming: dict = {}
_lock = threading.Lock()


def warm(repo, again: float = 600.0) -> bool:
    """Bring the index of asset names/GUIDs up to date in the background, at most once in `again` seconds. Daemon worker
    threads never hold up process exit, and cooperate with foreground calls via per-repo state."""
    key = str(repo)
    workers = min(4, max(1, (os.cpu_count() or 2) // 2))

    def work():
        try:
            all_files = tracked(Path(repo))
            ue_files = [f for f in all_files if f.lower().endswith(assetindex.PACKAGE_EXTS) and refs.is_asset(f)]
            if ue_files:
                assetindex.Index(repo).update(ue_files, time.time() + 300, workers=workers, daemon=True)
            elif any(f.lower().endswith(".meta") for f in all_files):
                unityrefs.load_guid_map(Path(repo), all_files)
                unityrefs.update_asset_index(Path(repo), all_files, time.time() + 120)
        except Exception:                              # only a head start: the check itself reports what goes wrong
            pass
    with _lock:
        at, thread = _warming.get(key, (0.0, None))
        if time.time() - at < again or thread is not None and thread.is_alive():
            return False
        thread = threading.Thread(target=work, name="dev-kit asset index", daemon=True)
        _warming[key] = (time.time(), thread)
        thread.start()
    return True


# ------------------------------------------------------------------ the check
def _gate_unity(repo, files, old, deleted, listed, until):
    # Track renamed .meta pairs so moving Foo.cs + Foo.cs.meta together (preserving GUID) is not flagged
    moved_metas = {
        (f.get("old_path") or "")[:-5]: f["path"][:-5]
        for f in files
        if f["status"] == "R" and (f.get("old_path") or "").lower().endswith(".meta") and f["path"].lower().endswith(".meta")
    }
    # Collect [MovedFrom(...)] old class names declared in added/modified C# files of this commit
    moved_from: set[str] = set()
    for f in files:
        if f["status"] != "D" and f["path"].lower().endswith(".cs"):
            txt = "\n".join(file_at(repo, f.get("rev", WORKTREE), f["path"]) or [])
            moved_from |= unityrefs.moved_from_names(txt)

    check_exts = (".cs",) + unityrefs.UNITY_ASSET_EXTS
    gone_items: dict[str, str] = {}
    for f in files:
        was = f.get("old_path") or f["path"]
        if f["status"] not in ("D", "R") or unityrefs.is_unity_ignored(was):
            continue
        if not was.lower().endswith(check_exts):
            continue
        if f["status"] == "R" and moved_metas.get(was) == f["path"]:
            continue  # moved together with its .meta -> GUID preserved
        if was.lower().endswith(".cs") and moved_from:
            old_txt = "\n".join(file_at(repo, old, was) or [])
            old_types = unityrefs.cs_types_in(old_txt)
            if old_types and all(tp in moved_from for tp in old_types):
                continue
        meta = was + ".meta"
        meta_lines = file_at(repo, old, meta) or (_disk(repo, meta).splitlines() if (Path(repo) / meta).is_file() else [])
        guid = unityrefs.guid_from_meta_text("\n".join(meta_lines))
        if guid:
            gone_items[was] = guid
    if not gone_items:
        return []
    keep_listed = [p for p in listed if p not in deleted]
    got = unityrefs.asset_users(repo, keep_listed, gone_items, until)
    out = []
    for path, guid in sorted(gone_items.items()):
        users = [u for u in got["users"].get(path, []) if u != path]
        if users:
            out.append(gate._finding(ITEM, "warn", path, 0, "", t("gate.deltype.unity", path, guid[:8], len(users), _few(users)),
                                     t("gate.deltype.unity.fix"), path))
    return out[:MAX_ROWS]


def _gate_godot(repo, files, old, deleted, listed, until):
    prefix = godotrefs.project_prefix(listed)
    if prefix is None:
        return []
    gone_probes = {}
    for f in files:
        was = f.get("old_path") or f["path"]
        if f["status"] in ("D", "R") and was.lower().endswith((".gd", ".cs", ".tscn", ".tres")):
            probes = []
            rp = godotrefs.res_path(was, prefix)
            if rp:
                probes.append(rp)
            old_text = "\n".join(file_at(repo, old, was) or [])
            if was.lower().endswith(".gd"):
                probes += godotrefs.gd_classes_in(old_text)
            uid_lines = file_at(repo, old, was + ".uid")
            if uid_lines:
                m = godotrefs._UID_RE.search("\n".join(uid_lines))
                if m:
                    probes.append(m.group(0))
            if probes:
                gone_probes[was] = list(dict.fromkeys(probes))
    if not gone_probes:
        return []
    keep_listed = [p for p in listed if p not in deleted]
    got = godotrefs.asset_users(repo, keep_listed, gone_probes, until)
    out = []
    for path in sorted(gone_probes):
        users = [u for u in got["users"].get(path, []) if u != path]
        if users:
            out.append(gate._finding(ITEM, "warn", path, 0, "", t("gate.deltype.godot", path, len(users), _few(users)),
                                     t("gate.deltype.godot.fix"), path))
    return out[:MAX_ROWS]


def gate_check(repo, cfg, *, files=None, target=None, old=None, new=None, top=None, profile=None, **_):
    pname = getattr(profile, "NAME", "")
    if pname not in ("Unreal", "Unity", "Godot") or not files or not old:
        return []
    if target and new != top:
        return []                                      # the assets on disk are those of the newest commit
    if pname in ("Unity", "Godot"):
        listed = tracked(repo)
        deleted = {f["path"] for f in files if f["status"] == "D"} | {f["old_path"] for f in files if f["status"] == "R"}
        rest = left()
        until = time.time() + (30.0 if rest is None else max(0.0, rest - RESERVE))
        return _gate_unity(repo, files, old, deleted, listed, until) if pname == "Unity" else _gate_godot(repo, files, old, deleted, listed, until)
    # ---- which types are gone
    gone: dict = {}                                    # C++ name -> (macro, the file it was in)
    now: dict = {}                                     # changed header -> its new text
    for f in files:
        if f.get("binary"):
            continue
        header = f["path"].lower().endswith(HEADERS)
        if header and f["status"] != "D":
            now[f["path"]] = "\n".join(file_at(repo, f.get("rev", new), f["path"]) or [])
        was = f.get("old_path") or f["path"]
        if f["status"] == "A" or not was.lower().endswith(HEADERS):
            continue
        for name, macro in reflected_types("\n".join(file_at(repo, old, was) or [])).items():
            gone[name] = (macro, was)
    here = {p: reflected_types(text) for p, text in now.items()}
    gone = {n: v for n, v in gone.items() if n not in here.get(v[1], {})}
    if not gone:
        return []
    listed = tracked(repo)
    deleted = {f["path"] for f in files if f["status"] == "D"} | {f["old_path"] for f in files if f["status"] == "R"}
    modules = {**modules_of([f["old_path"] for f in files if f["status"] in "DR"]), **modules_of(listed)}
    defined = _defined_in(repo, sorted(gone), new, now, deleted)
    inis = [p for p in listed if p.lower().endswith(".ini") and "/config/" in "/" + p.lower() and p not in deleted]
    changed_rev = {f["path"]: f.get("rev", new) for f in files}
    texts = {p: "\n".join(file_at(repo, changed_rev[p], p) or []) if p in changed_rev else _disk(repo, p) for p in inis}
    rules = redirects(list(texts.values()))
    check: dict = {}                                   # C++ name -> (asset name, module it was in, module it is in now)
    for name, (macro, was) in gone.items():
        module = module_at(was, modules)
        homes = {module_at(p, modules) for p in defined[name]}
        if module in homes or redirected(asset_name(name), module, rules) or (homes and not module):
            continue
        check[name] = (asset_name(name), module, sorted(homes)[0] if homes else "")
    if not check:
        return []
    # ---- who still names them
    rest = left()
    got = asset_users(repo, [p for p in listed if p not in deleted], check, time.time() + (60.0 if rest is None else max(0.0, rest - RESERVE)))
    out = []
    for name, (short_name, module, moved) in sorted(check.items()):
        mark = "/Script/" + module
        users = list(got["users"].get(name, []))
        users += [p for p, text in texts.items() if module and re.search(re.escape(mark + "." + short_name) + r"(?!\w)", _no_redirects(text))]
        if users:
            detail = t("gate.deltype.moved", name, module, moved, len(users), _few(users), module, short_name, moved, short_name) if moved else \
                t("gate.deltype", name, len(users), _few(users), module or "Module", short_name)
            out.append(gate._finding(ITEM, "warn", gone[name][1], 0, "", detail, t("gate.deltype.fix"), name))
    if len(out) > MAX_ROWS:
        more = out[MAX_ROWS:]
        names = ", ".join(f["key"].split(":", 1)[1] for f in more[:12]) + (" ..." if len(more) > 12 else "")
        out = out[:MAX_ROWS] + [gate._finding(ITEM, "warn", "", 0, "", t("gate.deltype.more", len(more), names), t("gate.deltype.fix"), "more")]
    if got["late"]:
        warm(repo, 0)
        names = sorted(check)
        out.append(gate._finding(ITEM, "warn", "", 0, "", t("gate.deltype.late", ", ".join(names[:6]) + (" ..." if len(names) > 6 else ""),
                                 got["unread"], got["of"], refs.call_text(("symbol_refs", {"targets": names[:40]}))), "", "late"))
    return out


def asset_users(repo, listed: list, types: dict, until: float) -> dict:
    """Which Unreal packages use these types, from the index of their headers.

    types: {key: (name in assets, its module or "", the module it moved to or "")}
    -> {"users": {key: [paths]}, "of": packages, "unread": n, "late": some were not looked at}"""
    packages = [p for p in listed if p.lower().endswith(assetindex.PACKAGE_EXTS) and refs.is_asset(p)]
    index = assetindex.Index(repo)
    late = False
    modules = {x for v in types.values() for x in v[1:] if x}
    try:
        index.update(packages, until)
        found, lost = index.search({**{k: [v[0]] for k, v in types.items()}, **{"/Script/" + m: ["/Script/" + m] for m in modules}}, exact=True)
    except Timeout:
        found, lost, late = {}, [], True
    users: dict = {}
    for key, (name, module, moved) in types.items():
        mark = "/Script/" + module
        for path, strings in found.get(key, {}).items():
            full = any(mark + "." + name in s for s in strings) if module else False
            named = any(s in (name, "Default__" + name) for s in strings)
            if full or named and (not module or path in found.get(mark, {})):
                if moved and not full and path in found.get("/Script/" + moved, {}):
                    continue                           # it names both modules: the type may be the one that stays
                users.setdefault(key, []).append(path)
    real_odd = sum(1 for p in index.odd() if not assetindex.is_pointer(Path(repo) / p))
    unread = len(index.left) + len(index.gone) + len(lost) + real_odd
    return {"users": users, "of": len(packages), "unread": unread, "late": late or unread > 0}


def _few(paths: list) -> str:
    return ", ".join(sorted(paths)[:3]) + (" (+%d)" % (len(paths) - 3) if len(paths) > 3 else "")


def _disk(repo, rel: str) -> str:
    try:
        return decode((Path(repo) / rel).read_bytes())
    except OSError:
        return ""


def _no_redirects(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if "redirects" not in ln.lower())


gate_check.ITEM = ITEM
gate.register_check(gate_check)
