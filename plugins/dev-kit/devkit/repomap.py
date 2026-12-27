"""D. The structure map: files, languages, dependencies between files and modules, cycles, hubs, history (what
changes often, what changes together), top-level definitions and where the tests are. Regular expressions, not a
parser: an approximation, and the output says so. Built from the HEAD commit and cached per commit.

    python -m devkit map [overview]        at most 120 lines
    python -m devkit map focus <path>      one file or module: what it uses, what uses it, what changes with it, tests
    python -m devkit map cycles            every dependency cycle
    python -m devkit map hotspots          every hub, big file and often changed file
    python -m devkit map module [<name>]   every module and the links between them, or one module
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from . import config, deps, folder, gate, profiles
from .gitio import git, head, run_git, state_dir
from .lang import SKIP_DIRS, Lang, code_mask, cs_only_member_decl_name, definitions, kind_of
from .msg import kind_label, names, t
from .util import Fail, decode, read_json, say, short, strip_dot

VERSION = 5
MAX_BYTES = 1024 * 1024
STRIP_SEGMENTS = {"public", "private", "classes", "internal", "src", "source", "include", "inc", "lib"}
LANG_NAMES = {
    ".c": "C", ".h": "C/C++ 헤더", ".cc": "C++", ".cpp": "C++", ".cxx": "C++", ".hh": "C++ 헤더", ".hpp": "C++ 헤더",
    ".hxx": "C++ 헤더", ".inl": "C++", ".ipp": "C++", ".tpp": "C++", ".m": "Objective-C", ".mm": "Objective-C++",
    ".usf": "셰이더", ".ush": "셰이더", ".hlsl": "셰이더", ".glsl": "셰이더", ".shader": "셰이더",
    ".cs": "C#", ".py": "Python", ".pyi": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript",
    ".cjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript",
    ".vue": "Vue", ".svelte": "Svelte", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".scala": "Scala",
    ".go": "Go", ".rs": "Rust", ".gd": "GDScript", ".swift": "Swift", ".rb": "Ruby", ".php": "PHP", ".lua": "Lua",
    ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir", ".ps1": "PowerShell", ".sh": "셸", ".bash": "셸", ".zsh": "셸",
    ".bat": "배치", ".cmd": "배치",
}
MANIFESTS = (
    ("CMakeLists.txt", "CMake"), ("Makefile", "Make"), ("makefile", "Make"), ("meson.build", "Meson"),
    ("package.json", "npm"), ("pyproject.toml", "Python (pyproject)"), ("setup.py", "Python (setup.py)"),
    ("setup.cfg", "Python (setup.cfg)"), ("requirements.txt", "pip"), ("Cargo.toml", "Cargo"), ("go.mod", "Go 모듈"),
    ("build.gradle", "Gradle"), ("build.gradle.kts", "Gradle"), ("pom.xml", "Maven"), ("project.godot", "Godot"),
    ("*.sln", "Visual Studio"), ("*.csproj", ".NET"), ("*.fsproj", ".NET"), ("*.uproject", "Unreal"),
    ("*.uplugin", "Unreal 플러그인"), ("*.Build.cs", "Unreal 모듈"), ("*.Target.cs", "Unreal 타깃"),
    ("Packages/manifest.json", "Unity"), ("*.asmdef", "Unity 어셈블리"),
)
MANIFEST_NAMES = {"go.mod", "Cargo.toml", "package.json", "project.godot", "pyproject.toml", "setup.cfg", "setup.py",
                  "requirements.txt", "tsconfig.json", "pom.xml", "build.gradle", "build.gradle.kts", "CMakeLists.txt"}
MAIN_RE = {
    "c": re.compile(r"^\s*(?:int|void)\s+(?:w?main|WinMain|wWinMain)\s*\("),
    ".py": re.compile(r"""^if\s+__name__\s*==\s*['"]__main__['"]"""),
    ".go": re.compile(r"^func\s+main\s*\(\s*\)"),
    ".rs": re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+main\s*\("),
    ".cs": re.compile(r"\bstatic\s+(?:async\s+)?(?:void|int|Task(?:<int>)?)\s+Main\s*\("),
    ".java": re.compile(r"\bpublic\s+static\s+void\s+main\s*\("),
    ".kt": re.compile(r"^\s*fun\s+main\s*\("),
}
TEST_NAMES = (
    (r"(^|/)test_[^/]*\.py$", "test_*.py"), (r"_test\.py$", "*_test.py"), (r"_test\.go$", "*_test.go"),
    (r"\.(?:test|spec)\.[cm]?[jt]sx?$", "*.test.js / *.spec.ts"), (r"Tests?\.(?:cs|cpp|h|java|kt)$", "*Test(s).cs/.cpp/.java"),
    (r"(^|/)test_[^/]*\.gd$", "test_*.gd"), (r"(^|/)tests?/[^/]*\.rs$", "tests/*.rs"), (r"Spec\.\w+$", "*Spec.*"),
)


# ------------------------------------------------------------------ reading HEAD
def _tree(repo: Path, rev: str) -> list:
    """[(path, blob id, size)] of every file in the commit (without git: of the folder; the path stands for the id)."""
    if rev.startswith(folder.PREFIX):
        return [(f, f, size) for f, size, _ in folder.walk(repo)]
    out = []
    raw = run_git(repo, "ls-tree", "-r", "-l", "-z", rev).stdout.decode("utf-8", "replace")
    for row in raw.split("\0"):
        meta, _, path = row.partition("\t")
        parts = meta.split()
        if len(parts) == 4 and parts[1] == "blob":
            out.append((path, parts[2], int(parts[3]) if parts[3].isdigit() else 0))
    return out


def _blobs(repo: Path, ids: list, rev: str = "") -> dict:
    """{blob id: bytes} through one `git cat-file --batch`."""
    out = {}
    if rev.startswith(folder.PREFIX):
        for f in ids:
            try:
                out[f] = (repo / f).read_bytes()
            except OSError:
                pass
        return out
    if not ids:
        return out
    data = run_git(repo, "cat-file", "--batch", data=("\n".join(ids) + "\n").encode("ascii")).stdout
    i = 0
    while i < len(data):
        nl = data.index(b"\n", i)
        head_line = data[i:nl].split()
        i = nl + 1
        if len(head_line) < 3 or head_line[1] == b"missing":
            continue
        size = int(head_line[2])
        out[head_line[0].decode("ascii")] = data[i:i + size]
        i += size + 1
    return out


def _skipped(path: str) -> bool:
    return any(part.lower() in SKIP_DIRS for part in path.split("/")[:-1])


def language(path: str) -> str | None:
    return LANG_NAMES.get(os.path.splitext(path)[1].lower())


# ------------------------------------------------------------------ modules
def _profile_roots(prof, files: list) -> list:
    if prof is None:
        return []
    name = getattr(prof, "NAME", "")
    if name == "Unreal":
        return sorted({os.path.dirname(f) for f in files if f.endswith(".Build.cs")}, key=len, reverse=True)
    if name == "Unity":
        return sorted({os.path.dirname(f) for f in files if f.endswith(".asmdef")}, key=len, reverse=True)
    return []


def _auto_root(code_files: list) -> str:
    """Go down while one folder holds most of the source files."""
    prefix = ""
    while True:
        under = [f[len(prefix):] for f in code_files if f.startswith(prefix)]
        deeper = Counter(f.split("/", 1)[0] for f in under if "/" in f)
        if not deeper or not under:
            return prefix.rstrip("/")
        top, n = deeper.most_common(1)[0]
        if n < 0.7 * len(under) or len(deeper) == 1 and not any("/" in f.split("/", 1)[1] for f in under if f.startswith(top + "/")):
            return prefix.rstrip("/")
        prefix = prefix + top + "/"


def assign_modules(files: list, prof, depth: int) -> dict:
    """{path: module name}. Engine roots first (Unreal: the folders of *.Build.cs), then the folder under the main
    source root. Public/Private/src/include are skipped so a header and its source land in the same module."""
    code = [f for f in files if language(f) and not _skipped(f)]
    roots = _profile_roots(prof, files)
    auto = _auto_root(code)
    out = {}
    for f in files:
        root = next((r for r in roots if f.startswith(r + "/")), None)
        if root is not None:
            label, rest = os.path.basename(root), f[len(root) + 1:]
        elif auto and f.startswith(auto + "/"):
            label, rest = auto, f[len(auto) + 1:]
        else:
            label, rest = "", f
        dirs = rest.split("/")[:-1]
        while label and dirs and dirs[0].lower() in STRIP_SEGMENTS:
            dirs = dirs[1:]
        sub = "/".join(dirs[:depth])
        name = "/".join(x for x in (label, sub) if x) or "(최상위)"
        out[f] = name
    return out


# ------------------------------------------------------------------ graphs
def strongly_connected(nodes, edges: dict) -> list:
    """Tarjan, without recursion. Components with more than one node, or a node depending on itself."""
    index, low, on, stack, out = {}, {}, set(), [], []
    counter = 0
    for start in nodes:
        if start in index:
            continue
        work = [(start, iter(edges.get(start, ())))]
        index[start] = low[start] = counter
        counter += 1
        stack.append(start)
        on.add(start)
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on.add(nxt)
                    work.append((nxt, iter(edges.get(nxt, ()))))
                    advanced = True
                    break
                if nxt in on:
                    low[node] = min(low[node], index[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    x = stack.pop()
                    on.discard(x)
                    comp.append(x)
                    if x == node:
                        break
                if len(comp) > 1 or node in edges.get(node, ()):
                    out.append(sorted(comp))
    return sorted(out, key=lambda c: (-len(c), c))


# ------------------------------------------------------------------ history
_HISTORY: dict = {}


def history(repo: Path, rev: str, limit: int = 500, max_files: int = 50) -> dict:
    """Change counts and pairs of files that change together, from the last `limit` commits before `rev`.
    Commits touching `max_files` files or more are left out (mass renames, formatting). "weak" holds the pairs that
    only met in broad commits: a commit of k files says 1/(k-1) about each of its pairs, and less than half a point in
    all is no sign that one needs the other. On 369 commits of a game project this removed two thirds of the gate's
    wrong warnings."""
    if rev.startswith(folder.PREFIX):
        return {"rev": rev, "commits": 0, "skipped": 0, "limit": limit, "changes": {}, "together": [], "weak": []}
    key = (str(repo), rev, limit, max_files)
    if key in _HISTORY:
        return _HISTORY[key]
    cache = state_dir(repo, make=False) / "map" / ("history2-%s-%d-%d.json" % (rev[:16], limit, max_files))
    if cache.is_file():
        data = read_json(cache)
        if data and isinstance(data.get("together"), list) and isinstance(data.get("changes"), dict):
            _HISTORY[key] = data
            return data
    raw = git(repo, "log", "-n", str(limit), "--no-merges", "--no-renames", "--name-only", "--format=%x00%H", rev, check=False)
    now = set(x for x in git(repo, "ls-tree", "-r", "--name-only", "-z", rev, check=False).split("\0") if x)
    changes: Counter = Counter()
    pairs: Counter = Counter()
    says: Counter = Counter()
    commits = skipped = 0
    for block in raw.split("\0")[1:]:
        lines = [x for x in block.splitlines()[1:] if x.strip()]
        commits += 1
        if len(lines) >= max_files:
            skipped += 1
            continue
        files = sorted(set(x for x in lines if x in now))
        changes.update(files)
        for i, a in enumerate(files):
            for b in files[i + 1:]:
                pairs[(a, b)] += 1
                says[(a, b)] += 1 / (len(lines) - 1)
    together = []
    for (a, b), n in pairs.items():
        if n >= 3 and (n >= 0.5 * changes[a] or n >= 0.5 * changes[b]):
            together.append([a, b, n, changes[a], changes[b]])
    together.sort(key=lambda p: (-p[2], p[0], p[1]))
    data = {"rev": rev, "commits": commits, "skipped": skipped, "limit": limit, "changes": dict(changes),
            "together": together, "weak": [[a, b] for a, b, *_ in together if says[(a, b)] < 0.5]}
    _HISTORY[key] = data
    if len(_HISTORY) > 16:
        _HISTORY.pop(next(iter(_HISTORY)))
    if cache.parent.parent.is_dir():                # cache only when the state folder exists; never create it here
        try:
            cache.parent.mkdir(exist_ok=True)
            cache.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass
    return data


def partners(hist: dict, path: str) -> list:
    """[(other file, times together, times this file changed)] where the other usually changed with it."""
    out = []
    for a, b, n, ca, cb in hist["together"]:
        if a == path and n >= 0.5 * ca:
            out.append((b, n, ca))
        elif b == path and n >= 0.5 * cb:
            out.append((a, n, cb))
    return out


# ------------------------------------------------------------------ building the map
def _cfg_key(cfg: dict) -> str:
    keys = ("map_depth", "map_commits", "profile")
    return hashlib.sha1(json.dumps([cfg.get(k) for k in keys]).encode("utf-8")).hexdigest()[:8]


def cache_path(repo: Path, rev: str, cfg: dict) -> Path:
    return state_dir(repo, make=False) / "map" / ("map-%s-%s-v%d.json" % (rev[:16], _cfg_key(cfg), VERSION))


def build(repo: Path, cfg: dict, rev: str) -> dict:
    t0 = time.monotonic()
    tree = _tree(repo, rev)
    paths = [p for p, _, _ in tree]
    prof = profiles.active(cfg, paths)
    wanted = [(p, b, s) for p, b, s in tree if s <= MAX_BYTES and
              (language(p) or os.path.basename(p) in MANIFEST_NAMES or p.endswith((".csproj", ".asmdef", ".asmref", ".uplugin", ".uproject")))]
    blobs = _blobs(repo, [b for _, b, _ in wanted], rev)
    text: dict = {}
    files = {}
    by_path = {p: (b, s) for p, b, s in tree}
    for p, b, s in tree:
        data = blobs.get(b)
        binary = data is None and not language(p) or (data is not None and b"\0" in data[:8000])
        if data is not None and not binary:
            body = decode(data)
            lines = body.splitlines()
            if language(p):
                text[p] = lines
            n = len(lines)
        else:
            n = None
        files[p] = {"lang": language(p), "lines": n, "size": s, "kind": kind_of(p, binary=bool(binary) and not language(p)),
                    "skipped": _skipped(p)}
    depth = int(cfg.get("map_depth") or 1)
    modules_of = assign_modules(paths, prof, depth)
    for p in files:
        files[p]["module"] = modules_of[p]

    # dependencies
    def read(path):
        if path in text:
            return text[path]
        b = by_path.get(path)
        if not b:
            return None
        data = blobs.get(b[0])
        return decode(data).splitlines() if data is not None else None

    resolver = deps.Resolver(paths, read)
    edges: dict = {}
    unresolved: Counter = Counter()
    counts: dict = defaultdict(Counter)
    defs = {}
    masks = {}
    for p, lines in text.items():
        if files[p]["skipped"]:
            continue
        lang = Lang(p)
        mask = code_mask(lines, lang) if (lang.brace or lang.indent) else lines
        masks[p] = mask
        found = []
        for no, kind, spec in deps.extract(p, lines):
            if no <= len(mask) and not mask[no - 1].strip():
                continue                                        # commented out
            family = "include" if kind in ("include", "sysinclude") else kind
            status, hits = resolver.resolve(p, kind, spec)
            if kind == "py" and status == "repo" and hits and hits[0].endswith("__init__.py"):
                # `from pkg import mod`: the names may be modules of the package
                m = deps.PY_FROM.match(lines[no - 1])
                subs = []
                for name in (m.group(2).split(",") if m else []):
                    name = name.strip().split(" ")[0]
                    if name and name != "*":
                        st, hs = resolver.resolve(p, "py", spec + "." + name)
                        if st == "repo" and hs and not hs[0].endswith("__init__.py"):
                            subs += hs
                if subs:
                    hits = subs
            counts[family][status] += 1
            if status == "repo":
                found += [[h, no] for h in hits if h != p or kind == "rsmod"]
            elif status == "unresolved":
                unresolved[spec] += 1
        if found:
            seen = set()
            edges[p] = [x for x in found if not (x[0] in seen or seen.add(x[0]))]
        d = definitions(p, lines, mask)
        if d:
            defs[p] = [list(x) for x in d[:200]]

    # Unity: add .asmdef/.asmref reference edges + same-project C# type reference edges so structure map isn't sparse
    if prof is not None and getattr(prof, "NAME", "") == "Unity":
        from . import unityrefs
        asm = unityrefs.parse_asmdefs(repo, paths, read=read)
        for src_asm, tgts in asm["edges"].items():
            cur = edges.setdefault(src_asm, [])
            seen_t = {x[0] for x in cur}
            for tgt in tgts:
                if tgt not in seen_t:
                    cur.append([tgt, 1])
                    seen_t.add(tgt)
        # Map unique C# type names (len > 2) to their defining file
        cs_homes: dict[str, list[str]] = defaultdict(list)
        for f, rows in defs.items():
            if f.lower().endswith(".cs") and not files[f]["skipped"]:
                for _, kind, nm in rows:
                    if kind == "type":
                        short_nm = nm.rsplit(".", 1)[-1]
                        if len(short_nm) > 2:
                            cs_homes[short_nm].append(f)
        unique_cs = {nm: fs[0] for nm, fs in cs_homes.items() if len(set(fs)) == 1}
        if unique_cs:
            ident_re = re.compile(r"\b[A-Z][A-Za-z0-9_]{2,}\b")
            for p, lines in text.items():
                if not p.lower().endswith(".cs") or files[p]["skipped"]:
                    continue
                mask = masks.get(p) or lines
                cur = edges.get(p, [])
                seen_t = {x[0] for x in cur}
                seen_t.add(p)
                added_cs = 0
                for no, ln in enumerate(mask, 1):
                    if not ln.strip():
                        continue
                    for tok in ident_re.findall(ln):
                        tgt = unique_cs.get(tok)
                        if tgt and tgt not in seen_t and not cs_only_member_decl_name(ln, tok):
                            cur.append([tgt, no])
                            seen_t.add(tgt)
                            added_cs += 1
                            if added_cs >= 30:
                                break
                    if added_cs >= 30:
                        break
                if cur:
                    edges[p] = cur

    # entry points
    entries = []
    for p, lines in text.items():
        if files[p]["skipped"] or files[p]["kind"] == "test":
            continue
        ext = os.path.splitext(p)[1].lower()
        pat = MAIN_RE.get("c" if ext in (".c", ".cc", ".cpp", ".cxx") else ext)
        if pat:
            for no, line in enumerate(lines[:5000], 1):
                if pat.search(line):
                    entries.append([p, no, t("map.entry.main")])
                    break
    pkg = text.get("package.json") or read("package.json")
    if pkg:
        try:
            meta = json.loads("\n".join(pkg))
            meta = meta if isinstance(meta, dict) else {}
            for k in ("main", "module"):
                if isinstance(meta.get(k), str):
                    entries.append([strip_dot(meta[k]), 0, "package.json %s" % k])
            b = meta.get("bin")
            for v in ([b] if isinstance(b, str) else list(b.values()) if isinstance(b, dict) else []):
                entries.append([strip_dot(str(v)), 0, "package.json bin"])
        except ValueError:
            pass
    for hint in getattr(prof, "ENTRY_HINTS", ()) if prof is not None else ():
        for p in paths:
            if fnmatch.fnmatch(p, hint):
                entries.append([p, 0, t("map.entry.profile", prof.NAME)])
    entries = entries[:40]

    manifests = []
    for pattern, label in MANIFESTS:
        for p in paths:
            if p.count("/") <= 4 and not _skipped(p) and (p == pattern or fnmatch.fnmatch(os.path.basename(p), pattern)
                                                          or (("/" in pattern) and p.endswith(pattern))):
                manifests.append([p, label])
    manifests = sorted(manifests, key=lambda m: (m[0].count("/"), m[0]))[:40]

    # modules and their links
    module_info: dict = defaultdict(lambda: {"files": 0, "lines": 0, "tests": 0, "code": 0})
    for p, f in files.items():
        if not f["lang"] or f["skipped"]:
            continue
        m = module_info[f["module"]]
        m["files"] += 1
        m["lines"] += f["lines"] or 0
        m["tests" if f["kind"] == "test" else "code"] += 1
    module_edges: Counter = Counter()
    for a, outs in edges.items():
        for b, _ in outs:
            ma, mb = files[a]["module"], files[b]["module"]
            if ma != mb:
                module_edges[(ma, mb)] += 1
    file_graph = {a: [b for b, _ in outs] for a, outs in edges.items()}
    cycles = strongly_connected(sorted(file_graph), file_graph)
    mod_graph: dict = defaultdict(list)
    for (a, b) in module_edges:
        mod_graph[a].append(b)
    module_cycles = [c for c in strongly_connected(sorted(mod_graph), mod_graph) if len(c) > 1]
    incoming: Counter = Counter()
    for a, outs in edges.items():
        for b, _ in outs:
            incoming[b] += 1

    tests = [p for p, f in files.items() if f["kind"] == "test" and f["lang"] and not f["skipped"]]
    patterns: Counter = Counter()
    for p in tests:
        name = next((label for rx, label in TEST_NAMES if re.search(rx, p)), None)
        patterns[name or t("map.tests.folder")] += 1
    test_dirs = Counter(os.path.dirname(p) or "." for p in tests)

    hist = history(repo, rev, int(cfg.get("map_commits") or 500))
    include_total = counts["include"]["repo"] + counts["include"]["unresolved"]
    return {
        "version": VERSION, "rev": rev, "made": time.time(), "seconds": round(time.monotonic() - t0, 2),
        "profile": getattr(prof, "NAME", None), "check_includes": getattr(prof, "CHECK_INCLUDES", True) if prof else True,
        "depth": depth, "files": files, "edges": edges, "defs": defs, "entries": entries, "manifests": manifests,
        "modules": dict(module_info), "module_edges": [[a, b, n] for (a, b), n in module_edges.most_common()],
        "cycles": cycles, "module_cycles": module_cycles, "incoming": dict(incoming),
        "deps": {k: dict(v) for k, v in counts.items()}, "unresolved": unresolved.most_common(30),
        "include_unresolved": [counts["include"]["unresolved"], include_total],
        "tests": {"files": len(tests), "patterns": patterns.most_common(), "dirs": test_dirs.most_common(8)},
        "history": hist,
    }


def load(repo: Path, cfg: dict | None = None, rebuild: bool = False, save: bool = True) -> dict:
    cfg = cfg if cfg is not None else config.load(repo)
    rev = None if folder.is_plain(repo) else head(repo)
    if not rev:                                     # no git here, or no commit yet: the files as they are
        rev = folder.revision(repo)
    path = cache_path(repo, rev, cfg)
    if not rebuild and path.is_file():
        data = read_json(path)
        if data and data.get("version") == VERSION:
            data["cached"] = True
            return data
    data = build(repo, cfg, rev)
    if save:
        try:
            path = state_dir(repo, make=True) / "map" / path.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            old = sorted(path.parent.glob("map-*.json"), key=lambda p: p.stat().st_mtime)
            for p in old[:-6]:
                p.unlink()
        except OSError:
            pass
    data["cached"] = False
    return data


# ------------------------------------------------------------------ showing it
def _n(x) -> str:
    return "{:,}".format(x or 0)


def _header(data: dict, repo: Path) -> list:
    L = [t("map.head.files" if data["rev"].startswith(folder.PREFIX) else "map.head", repo.name, data["rev"][:14 if data["rev"].startswith(folder.PREFIX) else 10], t("map.cached") if data.get("cached") else t("map.built", data["seconds"]))]
    L.append(t("map.approx"))
    return L


def _includes_line(data: dict) -> str | None:
    bad, total = data["include_unresolved"]
    if not total:
        return None
    line = t("map.inc", bad, total, 100.0 * bad / total)
    if not data.get("check_includes", True):
        line += " " + t("map.inc.engine")
    return line


def overview(data: dict, repo: Path, cfg: dict) -> str:
    files = data["files"]
    L = _header(data, repo)
    langs: dict = defaultdict(lambda: [0, 0])
    kinds: Counter = Counter()
    for p, f in files.items():
        kinds[f["kind"]] += 1
        if f["lang"] and not f["skipped"]:
            langs[f["lang"]][0] += 1
            langs[f["lang"]][1] += f["lines"] or 0
    skipped = sum(1 for f in files.values() if f["skipped"] and f["lang"])
    L.append(t("map.files", _n(len(files)), ", ".join("%s %s" % (kind_label(k, plural=True), _n(v)) for k, v in kinds.most_common())))
    L.append(t("map.langs", ", ".join(t("map.lang1", k, _n(v[0]), _n(v[1])) for k, v in
                                      sorted(langs.items(), key=lambda kv: -kv[1][1])[:8])))
    if skipped:
        L.append(t("map.skipped", _n(skipped)))
    if data["manifests"]:
        L.append(t("map.manifests", ", ".join("%s (%s)" % (p, label) for p, label in data["manifests"][:8])
                   + (" ..." if len(data["manifests"]) > 8 else "")))
    if data["entries"]:
        L.append(t("map.entries", ", ".join(("%s:%d" % (p, no) if no else p) + " (%s)" % why for p, no, why in data["entries"][:6])
                   + (" ..." if len(data["entries"]) > 6 else "")))
    try:
        from .verify import detect
        for kind in ("build", "test"):
            try:
                cmd, how = detect(repo, kind, cfg)
                L.append(t("map.cmd", kind, short(cmd, 160), how))
            except Fail:
                L.append(t("map.cmd.none", kind))
    except ImportError:
        pass
    mods = sorted(data["modules"].items(), key=lambda kv: -kv[1]["lines"])
    outs: Counter = Counter()
    ins: Counter = Counter()
    for a, b, n in data["module_edges"]:
        outs[a] += n
        ins[b] += n
    L.append("")
    L.append(t("map.modules", len(mods), data["depth"]))
    L.append("    " + t("map.cols"))
    for name, m in mods[:20]:
        L.append("    %5d %8s %5d %5d %5d  %s" % (m["files"], _n(m["lines"]), m["tests"], outs[name], ins[name], name))
    if len(mods) > 20:
        L.append("    " + t("map.more", len(mods) - 20))
    if data["module_edges"]:
        L.append(t("map.modlinks", ", ".join("%s → %s (%d)" % (a, b, n) for a, b, n in data["module_edges"][:12])
                   + (" ..." if len(data["module_edges"]) > 12 else "")))
    L.append("")
    L.append(t("map.cycles", len(data["cycles"]), len(data["module_cycles"])))
    for c in data["cycles"][:5]:
        L.append("    " + " ↔ ".join(c[:6]) + (" ..." if len(c) > 6 else ""))
    for c in data["module_cycles"][:3]:
        L.append("    " + t("map.modcycle") + " " + " ↔ ".join(c[:6]))
        if _inside_one(data, c):
            L.append("      " + t("map.modcycle.inside", _inside_one(data, c)))
    hubs = sorted(data["incoming"].items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    if hubs:
        L.append(t("map.hubs"))
        for p, n in hubs:
            L.append("    %3d  %s" % (n, p))
    hist = data["history"]
    hot = sorted(hist["changes"].items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    L.append(t("map.hist", hist["commits"], hist["skipped"]))
    for p, n in hot:
        L.append("    %3d  %s" % (n, p))
    if hist["together"]:
        L.append(t("map.together", len(hist["together"])))
        for a, b, n, ca, cb in hist["together"][:8]:
            L.append("    %s + %s (%d번, 각각 %d·%d번 바뀜)" % (a, b, n, ca, cb))
    L.append("")
    tests = data["tests"]
    L.append(t("map.tests", tests["files"], ", ".join("%s %d" % tuple(kv) for kv in tests["patterns"][:5]) or "-"))
    if tests["dirs"]:
        L.append(t("map.testdirs", ", ".join("%s (%d)" % tuple(kv) for kv in tests["dirs"][:5])))
    no_tests = [name for name, m in mods if m["code"] and not m["tests"]]
    if no_tests and tests["files"]:
        L.append(t("map.notests", len(no_tests), ", ".join(no_tests[:8]) + (" ..." if len(no_tests) > 8 else "")))
    inc = _includes_line(data)
    if inc:
        L.append(inc)
    other = {k: v for k, v in data["deps"].items() if k != "include" and v.get("unresolved")}
    if other:
        L.append(t("map.unres.other", ", ".join("%s %d" % (k, v["unresolved"]) for k, v in other.items())))
    L.append(t("map.next"))
    return names("\n".join(L[:119] + [t("map.read")]))


def _resolve_path(data: dict, path: str) -> tuple:
    """-> ("file", path) | ("module", name) | ("dir", prefix). Accepts a unique tail of a path."""
    path = path.replace("\\", "/").strip("/")
    files = data["files"]
    if path in files:
        return "file", path
    if path in data["modules"]:
        return "module", path
    if any(p.startswith(path + "/") for p in files):
        return "dir", path
    tails = [p for p in files if p.endswith("/" + path)]
    if len(tails) == 1:
        return "file", tails[0]
    if tails:
        raise Fail(t("map.ambiguous", path, ", ".join(sorted(tails)[:6])))
    raise Fail(t("map.nopath", path))


def related_tests(data: dict, members: set) -> list:
    """Test files that import one of the members, or whose name carries a member's name."""
    out = []
    stems = {os.path.splitext(os.path.basename(p))[0].lower().lstrip("_") for p in members}
    stems = {re.sub(r"^[auf](?=[A-Z])", "", s) for s in stems} | stems
    for p, f in data["files"].items():
        if f["kind"] != "test" or not f["lang"]:
            continue
        why = None
        if any(dep in members for dep, _ in data["edges"].get(p, ())):
            why = t("map.why.imports")
        else:
            base = os.path.splitext(os.path.basename(p))[0].lower()
            base = re.sub(r"^(test_|test)|(_test|test|tests|_spec|spec|\.test|\.spec)$", "", base)
            if base and any(len(s) >= 3 and (s == base or s in base) for s in stems):
                why = t("map.why.name")
        if why:
            out.append((p, why))
    found = {p for p, _ in out}
    for p, f in data["files"].items():                    # one more step: tests that include a test helper found above
        if f["kind"] == "test" and p not in found and any(dep in found for dep, _ in data["edges"].get(p, ())):
            out.append((p, t("map.why.helper")))
    return sorted(out)


def focus(data: dict, repo: Path, target: str) -> str:
    kind, key = _resolve_path(data, target)
    files = data["files"]
    if kind == "file":
        members = {key}
    elif kind == "module":
        members = {p for p, f in files.items() if f["module"] == key}
    else:
        members = {p for p in files if p.startswith(key + "/")}
    L = _header(data, repo)
    if kind == "file":
        f = files[key]
        L.append(t("map.focus.file", key, f["lang"] or kind_label(f["kind"]), _n(f["lines"]), f["module"]))
    else:
        lines = sum((files[p]["lines"] or 0) for p in members)
        L.append(t("map.focus.group", key, len(members), _n(lines)))
    uses, used_by = [], []
    for p in sorted(members):
        for dep, no in data["edges"].get(p, ()):
            if dep not in members:
                uses.append("%s:%d → %s" % (p, no, dep))
    for p, outs in sorted(data["edges"].items()):
        if p in members:
            continue
        for dep, no in outs:
            if dep in members:
                used_by.append("%s:%d → %s" % (p, no, dep))
    L.append(t("map.focus.uses", len(uses)))
    L += ["    " + x for x in uses[:40]] + (["    " + t("map.more", len(uses) - 40)] if len(uses) > 40 else [])
    L.append(t("map.focus.usedby", len(used_by)))
    L += ["    " + x for x in used_by[:40]] + (["    " + t("map.more", len(used_by) - 40)] if len(used_by) > 40 else [])
    hist = data["history"]
    together = []
    for p in sorted(members):
        for other, n, c in partners(hist, p):
            if other not in members:
                together.append("%s + %s (%d/%d번)" % (p, other, n, c))
    L.append(t("map.focus.together", len(together), hist["commits"]))
    L += ["    " + x for x in together[:20]]
    changed = sum(hist["changes"].get(p, 0) for p in members)
    L.append(t("map.focus.changes", hist["commits"], changed))
    tests = related_tests(data, members)
    inside = sorted(p for p in members if files[p]["kind"] == "test")
    L.append(t("map.focus.tests", len(tests), len(inside)))
    L += ["    %s (%s)" % tuple(kv) for kv in tests[:20]]
    L += ["    %s" % p for p in inside[:20] if p not in dict(tests)]
    defs = [(p, d) for p in sorted(members) for d in data["defs"].get(p, ())]
    L.append(t("map.focus.defs", len(defs)))
    for p, (no, k, name) in defs[:60]:
        L.append("    %s:%d %s %s" % (p, no, k, name))
    if len(defs) > 60:
        L.append("    " + t("map.more", len(defs) - 60))
    return names("\n".join(L))


def _inside_one(data: dict, cycle: list) -> str | None:
    """The build module (Unreal *.Build.cs, Unity *.asmdef) that holds every folder of a cycle, else None."""
    units = {os.path.basename(os.path.dirname(f)) for f in data["files"] if f.endswith((".Build.cs", ".asmdef"))}
    tops = {name.split("/")[0] for name in cycle}
    return tops.pop() if len(tops) == 1 and tops <= units else None


def cycles_view(data: dict, repo: Path, limit: int = 30) -> str:
    n = max(1, min(100, int(limit or 30)))
    L = _header(data, repo)
    L.append(t("map.cycles", len(data["cycles"]), len(data["module_cycles"])))
    for i, c in enumerate(data["cycles"][:n], 1):
        L.append(t("map.cycle.n", i, len(c)))
        members = set(c)
        for p in c:
            for dep, no in data["edges"].get(p, ()):
                if dep in members:
                    L.append("    %s:%d → %s" % (p, no, dep))
    if len(data["cycles"]) > n:
        L.append("  " + t("map.more", len(data["cycles"]) - n))
    for c in data["module_cycles"][:n]:
        L.append(t("map.modcycle") + " " + " ↔ ".join(c))
        if _inside_one(data, c):
            L.append("  " + t("map.modcycle.inside", _inside_one(data, c)))
        members = set(c)
        for a, b, cnt in data["module_edges"]:
            if a in members and b in members:
                L.append("    %s → %s (%d)" % (a, b, cnt))
    if len(data["module_cycles"]) > n:
        L.append("  " + t("map.more", len(data["module_cycles"]) - n))
    return names("\n".join(L))


def modules_view(data: dict, repo: Path, limit: int = 40) -> str:
    """Modules and links between modules, capped for context safety."""
    n = max(1, min(200, int(limit or 40)))
    L = _header(data, repo)
    outs: Counter = Counter()
    ins: Counter = Counter()
    for a, b, cnt in data["module_edges"]:
        outs[a] += cnt
        ins[b] += cnt
    mods = sorted(data["modules"].items(), key=lambda kv: -kv[1]["lines"])
    L.append(t("map.modules", len(mods), data["depth"]))
    L.append("    " + t("map.cols"))
    for name, m in mods[:n]:
        L.append("    %5d %8s %5d %5d %5d  %s" % (m["files"], _n(m["lines"]), m["tests"], outs[name], ins[name], name))
    if len(mods) > n:
        L.append("    " + t("map.more", len(mods) - n))
    L.append(t("map.modlinks", ""))
    edge_cap = n * 2
    for a, b, cnt in data["module_edges"][:edge_cap]:
        L.append("    %s → %s (%d)" % (a, b, cnt))
    if len(data["module_edges"]) > edge_cap:
        L.append("    " + t("map.more", len(data["module_edges"]) - edge_cap))
    return names("\n".join(L))


def hotspots_view(data: dict, repo: Path, limit: int = 25) -> str:
    n = max(1, min(100, int(limit or 25)))
    L = _header(data, repo)
    files = data["files"]
    L.append(t("map.hot.in"))
    inc = sorted(data["incoming"].items(), key=lambda kv: (-kv[1], kv[0]))
    for p, cnt in inc[:n]:
        L.append("    %4d  %s" % (cnt, p))
    if len(inc) > n:
        L.append("    " + t("map.more", len(inc) - n))
    L.append(t("map.hot.out"))
    out_rows = sorted(data["edges"].items(), key=lambda kv: (-len(kv[1]), kv[0]))
    for p, outs in out_rows[:n]:
        L.append("    %4d  %s" % (len(outs), p))
    if len(out_rows) > n:
        L.append("    " + t("map.more", len(out_rows) - n))
    L.append(t("map.hot.big"))
    big = sorted(((p, f["lines"]) for p, f in files.items() if f["lang"] and f["lines"] and not f["skipped"]),
                 key=lambda kv: (-kv[1], kv[0]))
    for p, cnt in big[:n]:
        L.append("    %6s  %s" % (_n(cnt), p))
    if len(big) > n:
        L.append("    " + t("map.more", len(big) - n))
    hist = data["history"]
    L.append(t("map.hist", hist["commits"], hist["skipped"]))
    changes = sorted(hist["changes"].items(), key=lambda kv: (-kv[1], kv[0]))
    for p, cnt in changes[:n]:
        L.append("    %4d  %s" % (cnt, p))
    if len(changes) > n:
        L.append("    " + t("map.more", len(changes) - n))
    L.append(t("map.together", len(hist["together"])))
    for a, b, cnt, ca, cb in hist["together"][:n]:
        L.append("    %s + %s (%d번, 각각 %d·%d번 바뀜)" % (a, b, cnt, ca, cb))
    if len(hist["together"]) > n:
        L.append("    " + t("map.more", len(hist["together"]) - n))
    return names("\n".join(L))


def view(repo: Path, cfg: dict, what: str = "overview", path: str | None = None, rebuild: bool = False,
         limit: int | None = None) -> str:
    data = load(repo, cfg, rebuild=rebuild)
    if what == "focus":
        if not path:
            raise Fail(t("map.focus.need"))
        return focus(data, repo, path)
    if what == "cycles":
        return cycles_view(data, repo, limit if limit is not None else 30)
    if what == "hotspots":
        return hotspots_view(data, repo, limit if limit is not None else 25)
    if what in ("module", "modules"):
        return focus(data, repo, path) if path else modules_view(data, repo, limit if limit is not None else 40)
    return overview(data, repo, cfg)


# ------------------------------------------------------------------ the gate's check
def gate_check(repo, cfg, *, files=None, target=None, top=None, **_):
    """Files that usually change with a file of this commit but are not in it (commits being made only)."""
    if target or not files or not top or cfg.get("cochange_check") == "off":
        return []
    hist = history(Path(repo), top, int(cfg.get("map_commits") or 500))
    if not hist["together"]:
        return []
    changed = {f["path"] for f in files}
    weak = {frozenset(p) for p in hist.get("weak") or ()}
    out = []
    seen = set()
    for f in files:
        if f["status"] == "D" or f["kind"] not in ("code", "test", "settings", "build"):
            continue
        for other, n, c in partners(hist, f["path"]):
            if other in changed or other in seen or frozenset((f["path"], other)) in weak:
                continue
            seen.add(other)
            out.append(gate._finding("cochange_missing", "warn", f["path"], 0, "",
                                     t("map.gate.missing", f["path"], other, n, c), t("map.gate.fix", other), other))
    return out[:5]


gate_check.ITEM = "cochange_missing"
gate.register_check(gate_check)


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("map", help="structure of the repository (D)")
    p.add_argument("view", nargs="?", default="overview", help="overview | focus <path> | focus=<path> | module [name] | cycles | hotspots")
    p.add_argument("path", nargs="?", help="focus: a file, a module or a folder")
    p.add_argument("--rebuild", action="store_true", help="ignore the cache")
    p.add_argument("--limit", type=int, default=None, help="max items per section for hotspots, cycles or modules")
    p.add_argument("--json", action="store_true", help="the whole map as JSON")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    repo = folder.find_root(args.repo)
    cfg = config.load(repo)
    what, path = args.view, args.path
    if what.startswith("focus="):
        what, path = "focus", what.split("=", 1)[1]
    if what not in ("overview", "focus", "cycles", "hotspots", "module", "modules"):
        raise Fail(t("map.badview", what))
    if args.json:
        data = load(repo, cfg, rebuild=args.rebuild)
        say(json.dumps(data, ensure_ascii=False, indent=1))
        return 0
    say(view(repo, cfg, what, path, args.rebuild, limit=args.limit))
    return 0

