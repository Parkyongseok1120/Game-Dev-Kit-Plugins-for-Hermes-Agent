"""Imports and includes: read them from source lines and resolve them to files of the repository.

An approximation by regular expressions, not a parser. A spec that names no file of the repository is
`external` (a package, the standard library, an engine or system header) or `unresolved` (it looks like it
should be in the repository and is not).
"""
from __future__ import annotations

import json
import os
import re
import sys

from .util import strip_dot

C_EXT = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".m", ".mm", ".ipp", ".tpp", ".usf", ".ush",
         ".hlsl", ".glsl", ".cu", ".cuh"}
JS_EXT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"}
PY_EXT = {".py", ".pyi"}
JVM_EXT = {".java", ".kt", ".kts", ".scala"}
LANG_OF = {".cs": "C#", ".go": "Go", ".rs": "Rust", ".gd": "GDScript", ".swift": "Swift", ".rb": "Ruby", ".php": "PHP",
           ".lua": "Lua", ".dart": "Dart", ".zig": "Zig"}
for _e in C_EXT:
    LANG_OF[_e] = "C/C++" if _e not in (".usf", ".ush", ".hlsl", ".glsl") else "Shader"
for _e in JS_EXT:
    LANG_OF[_e] = "TypeScript" if "t" in _e[1:3] and _e not in (".vue",) else "JavaScript"
for _e in PY_EXT:
    LANG_OF[_e] = "Python"
for _e in JVM_EXT:
    LANG_OF[_e] = {".java": "Java", ".scala": "Scala"}.get(_e, "Kotlin")
LANG_OF[".vue"], LANG_OF[".svelte"], LANG_OF[".m"], LANG_OF[".mm"] = "Vue", "Svelte", "Objective-C", "Objective-C"

C_INC = re.compile(r'^\s*#\s*(?:include|import)\s*([<"])([^>"\n]+)[>"]')
PY_IMP = re.compile(r"^\s*import\s+([\w.]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+(?:\s+as\s+\w+)?)*)")
PY_FROM = re.compile(r"^\s*from\s+(\.*[\w.]*)\s+import\s+\(?\s*([\w*][\w\s,*]*)")
JS_IMP = re.compile(r"""(?:^|[^\w.$])(?:import\s+(?:type\s+)?(?:[\w*{}\s,$]+?\s+from\s+)?|export\s+(?:type\s+)?[\w*{}\s,$]+?\s+from\s+"""
                    r"""|require\s*\(\s*|import\s*\(\s*)['"]([^'"\n]+)['"]""")
CS_USING = re.compile(r"^\s*(?:global\s+)?using\s+(?:static\s+)?(?:\w+\s*=\s*)?([A-Za-z_][\w.]*)\s*;")
CS_NS = re.compile(r"^\s*namespace\s+([A-Za-z_][\w.]*)")
JVM_IMP = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z_][\w.]*)(\.\*)?\s*;?")
GO_ONE = re.compile(r'^\s*import\s+(?:[\w.]+\s+)?"([^"]+)"')
GO_IN_BLOCK = re.compile(r'^\s*(?:[\w.]+\s+)?"([^"]+)"')
RS_MOD = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;")
RS_USE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+(?:::)?(\w+)((?:::\w+)*)")
RS_EXTERN = re.compile(r"^\s*extern\s+crate\s+(\w+)")
GD_LOAD = re.compile(r"""\b(?:preload|load)\s*\(\s*["'](res://[^"']+)["']""")
GD_EXTENDS = re.compile(r"""^\s*extends\s+(?:["'](res://[^"']+)["']|([A-Za-z_]\w*))""")
GD_CLASS = re.compile(r"^\s*class_name\s+([A-Za-z_]\w*)")

NODE_BUILTIN = set("""assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns
domain events fs http http2 https inspector module net os path perf_hooks process punycode querystring readline repl stream
string_decoder sys timers tls trace_events tty url util v8 vm wasi worker_threads zlib test""".split())
RUST_BUILTIN = {"std", "core", "alloc", "proc_macro", "test", "crate", "self", "super"}
PY_STD_FALLBACK = set("""__future__ abc argparse array ast asyncio base64 bisect builtins bz2 calendar cmath codecs collections
colorsys concurrent configparser contextlib contextvars copy csv ctypes dataclasses datetime decimal difflib dis email enum
errno faulthandler fcntl filecmp fnmatch fractions functools gc getopt getpass gettext glob gzip hashlib heapq hmac html http
imaplib importlib inspect io ipaddress itertools json keyword linecache locale logging lzma math mimetypes msvcrt multiprocessing
numbers operator os pathlib pdb pickle platform plistlib pprint profile pstats queue random re reprlib resource sched secrets
select selectors shelve shlex shutil signal site socket socketserver sqlite3 ssl stat statistics string struct subprocess sys
sysconfig tarfile tempfile textwrap threading time timeit tkinter token tokenize tomllib traceback types typing unicodedata
unittest urllib uuid venv warnings weakref winreg wsgiref xml xmlrpc zipfile zipimport zlib zoneinfo""".split())
PY_STD = set(getattr(sys, "stdlib_module_names", ())) | PY_STD_FALLBACK
PY_ALIAS = {"yaml": "pyyaml", "cv2": "opencv-python", "PIL": "pillow", "sklearn": "scikit-learn", "bs4": "beautifulsoup4",
            "dateutil": "python-dateutil", "dotenv": "python-dotenv", "jwt": "pyjwt", "serial": "pyserial", "Crypto": "pycryptodome",
            "google": "google", "attr": "attrs", "magic": "python-magic", "win32api": "pywin32", "win32con": "pywin32"}


def lang_of(path: str) -> str | None:
    return LANG_OF.get(os.path.splitext(path)[1].lower())


def extract(path: str, lines: list[str]) -> list[tuple[int, str, str]]:
    """(line number, kind, spec) for every import-like line. kind: include, sysinclude, py, pyrel, js, using, jvm, go,
    rsmod, rsuse, crate, res, gdclass."""
    ext = os.path.splitext(path)[1].lower()
    out = []
    if ext in C_EXT:
        for no, line in enumerate(lines, 1):
            m = C_INC.match(line)
            if m:
                out.append((no, "include" if m.group(1) == '"' else "sysinclude", m.group(2).strip()))
    elif ext in PY_EXT:
        for no, line in enumerate(lines, 1):
            m = PY_FROM.match(line)
            if m:
                mod = m.group(1)
                if mod.startswith("."):
                    names = [n.strip() for n in m.group(2).split(",") if n.strip() and n.strip() != "*"]
                    out.append((no, "pyrel", mod))
                    out += [(no, "pyname", mod + n.split()[0]) for n in names if mod.strip(".") == ""]
                else:
                    out.append((no, "py", mod))
                continue
            m = PY_IMP.match(line)
            if m:
                out += [(no, "py", part.split()[0]) for part in m.group(1).split(",") if part.strip()]
    elif ext in JS_EXT:
        for no, line in enumerate(lines, 1):
            if line.lstrip().startswith(("//", "*", "/*")):
                continue
            out += [(no, "js", m.group(1)) for m in JS_IMP.finditer(line)]
    elif ext == ".cs":
        for no, line in enumerate(lines, 1):
            m = CS_USING.match(line)
            if m:
                out.append((no, "using", m.group(1)))
    elif ext in JVM_EXT:
        for no, line in enumerate(lines, 1):
            m = JVM_IMP.match(line)
            if m and not line.lstrip().startswith("import ("):
                out.append((no, "jvm", m.group(1) + (".*" if m.group(2) else "")))
    elif ext == ".go":
        block = False
        for no, line in enumerate(lines, 1):
            s = line.strip()
            if block:
                if s.startswith(")"):
                    block = False
                    continue
                m = GO_IN_BLOCK.match(line)
                if m:
                    out.append((no, "go", m.group(1)))
            elif re.match(r"import\s*\($", s):
                block = True
            else:
                m = GO_ONE.match(line)
                if m:
                    out.append((no, "go", m.group(1)))
    elif ext == ".rs":
        for no, line in enumerate(lines, 1):
            m = RS_MOD.match(line)
            if m:
                out.append((no, "rsmod", m.group(1)))
                continue
            m = RS_EXTERN.match(line)
            if m:
                out.append((no, "crate", m.group(1)))
                continue
            m = RS_USE.match(line)
            if m:
                out.append((no, "rsuse", m.group(1) + m.group(2)))
    elif ext == ".gd":
        for no, line in enumerate(lines, 1):
            out += [(no, "res", m.group(1)) for m in GD_LOAD.finditer(line)]
            m = GD_EXTENDS.match(line)
            if m:
                out.append((no, "res", m.group(1)) if m.group(1) else (no, "gdclass", m.group(2)))
    return out


class Resolver:
    """Resolves specs against the tracked files of one revision. Build once per repository state."""

    def __init__(self, files: list[str], read=None):
        self.files = files
        self.set = set(files)
        self.by_base: dict = {}
        for f in files:
            self.by_base.setdefault(os.path.basename(f).lower(), []).append(f)
        self.dirs = {os.path.dirname(f) for f in files}
        self.read = read            # read(path) -> lines or None; used for namespaces, class_name, manifests
        self._ns = None
        self._gdclass = None
        self._gomod = None
        self._godot_root = None

    # -- helpers
    def _suffix(self, spec: str) -> list[str]:
        spec = strip_dot(spec.replace("\\", "/"))
        cands = self.by_base.get(os.path.basename(spec).lower(), [])
        low = spec.lower()
        return [c for c in cands if c.lower() == low or c.lower().endswith("/" + low)]

    def _first(self, *paths: str) -> str | None:
        for p in paths:
            p = os.path.normpath(p).replace("\\", "/")
            if p.startswith("./"):
                p = p[2:]
            if p in self.set:
                return p
        return None

    def namespaces(self) -> dict:
        if self._ns is None:
            self._ns = {}
            for f in self.files:
                if f.endswith(".cs") and self.read:
                    for line in (self.read(f) or [])[:400]:
                        m = CS_NS.match(line)
                        if m:
                            self._ns.setdefault(m.group(1), []).append(f)
        return self._ns

    def gd_classes(self) -> dict:
        if self._gdclass is None:
            self._gdclass = {}
            for f in self.files:
                if f.endswith(".gd") and self.read:
                    for line in (self.read(f) or [])[:60]:
                        m = GD_CLASS.match(line)
                        if m:
                            self._gdclass[m.group(1)] = f
        return self._gdclass

    def go_module(self) -> tuple[str, str]:
        if self._gomod is None:
            self._gomod = ("", "")
            mods = sorted((f for f in self.files if os.path.basename(f) == "go.mod"), key=len)
            if mods and self.read:
                text = "\n".join(self.read(mods[0]) or [])
                m = re.search(r"(?m)^module\s+(\S+)", text)
                if m:
                    self._gomod = (m.group(1), os.path.dirname(mods[0]))
        return self._gomod

    # -- the answer
    def resolve(self, frm: str, kind: str, spec: str) -> tuple[str, list[str]]:
        """-> (status, files). status: repo (files found), external, unresolved."""
        here = os.path.dirname(frm)
        if kind in ("include", "sysinclude"):
            hit = self._first(os.path.join(here, spec), spec)
            hits = [hit] if hit else self._suffix(spec)
            if hits:
                return "repo", hits[:1] if len(hits) == 1 else self._closest(frm, hits)
            return ("external" if kind == "sysinclude" else "unresolved"), []
        if kind in ("py", "pyrel", "pyname"):
            if kind in ("pyrel", "pyname"):
                dots = len(spec) - len(spec.lstrip("."))
                base = here
                for _ in range(dots - 1):
                    base = os.path.dirname(base)
                rest = spec.lstrip(".").replace(".", "/")
                stem = os.path.join(base, rest) if rest else base
                hit = self._first(stem + ".py", os.path.join(stem, "__init__.py"), stem + ".pyi")
                if hit:
                    return "repo", [hit]
                return ("unresolved" if rest and kind == "pyrel" else "external"), []
            parts = spec.split(".")
            for n in range(len(parts), 0, -1):
                rel = "/".join(parts[:n])
                for root in self._py_roots():
                    hit = self._first(os.path.join(root, rel + ".py"), os.path.join(root, rel, "__init__.py"),
                                      os.path.join(root, rel + ".pyi"))
                    if hit:
                        # an import names a module: a package of the repository without that module is a missing file
                        return ("repo" if n == len(parts) else "unresolved"), [hit]
            return "external", []
        if kind == "js":
            if not spec.startswith((".", "/")):
                return "external", []
            stem = os.path.join(here, spec)
            exts = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".json", ".vue", ".svelte", ".d.ts")
            hit = self._first(*[stem + e for e in exts] + [os.path.join(stem, "index" + e) for e in exts[1:7]])
            if not hit and stem.endswith(".js"):
                hit = self._first(stem[:-3] + ".ts", stem[:-3] + ".tsx")
            return ("repo", [hit]) if hit else ("unresolved", [])
        if kind == "using":
            ns = self.namespaces()
            hits = ns.get(spec) or [f for k, v in ns.items() if k.startswith(spec + ".") for f in v]
            return ("repo", sorted(set(hits))[:20]) if hits else ("external", [])
        if kind == "jvm":
            rel = spec.replace(".*", "").replace(".", "/")
            hits = [f for f in self.files if os.path.splitext(f)[1] in JVM_EXT and
                    (os.path.splitext(f)[0].endswith("/" + rel) or os.path.splitext(f)[0] == rel or
                     (spec.endswith(".*") and os.path.dirname(f).endswith(rel)))]
            return ("repo", hits[:20]) if hits else ("external", [])
        if kind == "go":
            mod, root = self.go_module()
            if mod and (spec == mod or spec.startswith(mod + "/")):
                d = os.path.normpath(os.path.join(root, spec[len(mod):].lstrip("/"))).replace("\\", "/")
                d = "" if d == "." else d
                hits = [f for f in self.files if f.endswith(".go") and os.path.dirname(f) == d and not f.endswith("_test.go")]
                return ("repo", hits) if hits else ("unresolved", [])
            return "external", []
        if kind == "rsmod":
            name = os.path.basename(frm)
            base = here if name in ("lib.rs", "main.rs", "mod.rs") else os.path.join(here, os.path.splitext(name)[0])
            hit = self._first(os.path.join(base, spec + ".rs"), os.path.join(base, spec, "mod.rs"))
            return ("repo", [hit]) if hit else ("unresolved", [])
        if kind == "rsuse":
            parts = spec.split("::")
            if parts[0] != "crate":
                return "external", []
            src = self._rust_src(frm)
            for n in range(len(parts), 1, -1):
                rel = "/".join(parts[1:n])
                hit = self._first(os.path.join(src, rel + ".rs"), os.path.join(src, rel, "mod.rs"))
                if hit:
                    return "repo", [hit]
            return "external", []
        if kind == "crate":
            return "external", []
        if kind == "res":
            root = self.godot_root()
            hit = self._first(os.path.join(root, spec[len("res://"):]))
            return ("repo", [hit]) if hit else ("unresolved", [])
        if kind == "gdclass":
            hit = self.gd_classes().get(spec)
            return ("repo", [hit]) if hit else ("external", [])
        return "external", []

    def _closest(self, frm: str, hits: list[str]) -> list[str]:
        """Of several files with the same tail, the one sharing the longest folder prefix with the includer."""
        def common(a: str) -> int:
            return len(os.path.commonprefix([a.split("/"), frm.split("/")]))
        return [max(hits, key=common)]

    def _py_roots(self) -> list[str]:
        roots = [""] + [d for d in ("src", "lib", "python", "app") if d in self.dirs or any(x.startswith(d + "/") for x in self.dirs)]
        return roots

    def _rust_src(self, frm: str) -> str:
        parts = frm.split("/")
        if "src" in parts:
            return "/".join(parts[: parts.index("src") + 1])
        return "src"

    def godot_root(self) -> str:
        if self._godot_root is None:
            projects = sorted((f for f in self.files if os.path.basename(f) == "project.godot"), key=len)
            self._godot_root = os.path.dirname(projects[0]) if projects else ""
        return self._godot_root


# ------------------------------------------------------------------ manifests: packages a project says it uses
def declared_packages(files: list[str], read) -> dict:
    """{ecosystem: set of names} from package.json, Python requirement files, go.mod, Cargo.toml."""
    out = {"js": set(), "py": set(), "go": set(), "rs": set()}
    for f in files:
        base = os.path.basename(f).lower()
        if f.count("/") > 3 or "node_modules" in f:
            continue
        if base == "package.json":
            try:
                data = json.loads("\n".join(read(f) or []) or "{}")
            except ValueError:
                continue
            data = data if isinstance(data, dict) else {}
            for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                if isinstance(data.get(key), dict):
                    out["js"].update(data[key])
            if isinstance(data.get("name"), str):
                out["js"].add(data["name"])
        elif base in ("pyproject.toml", "setup.cfg", "setup.py", "pipfile", "environment.yml") or re.match(r"requirements.*\.(txt|in)$", base):
            for line in read(f) or []:
                for name in re.findall(r"^\s*[\"']?([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:[<>=!~;\"',]|$)", line):
                    out["py"].add(name.lower().replace("_", "-"))
                for name in re.findall(r"[\"']([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:[<>=!~;][^\"']*)?[\"']", line):
                    out["py"].add(name.lower().replace("_", "-"))
        elif base == "go.mod":
            for line in read(f) or []:
                m = re.match(r"\s*(?:require\s+)?([\w.-]+\.[\w.-]+/[^\s]+)\s+v", line)
                if m:
                    out["go"].add(m.group(1))
        elif base == "cargo.toml":
            section = ""
            for line in read(f) or []:
                h = re.match(r"\s*\[([^\]]+)\]", line)
                if h:
                    section = h.group(1)
                    m = re.match(r"(?:.*\.)?(?:dev-|build-)?dependencies\.([\w-]+)$", section)
                    if m:
                        out["rs"].add(m.group(1).replace("-", "_"))
                    continue
                if re.search(r"dependencies$", section):
                    m = re.match(r"\s*([\w-]+)\s*=", line)
                    if m:
                        out["rs"].add(m.group(1).replace("-", "_"))
    return out


def package_known(kind: str, spec: str, declared: dict, local_names: set) -> bool:
    """Whether an external spec is the standard library, a builtin, or a package the manifests declare."""
    if kind == "py":
        top = spec.split(".")[0]
        if top in PY_STD or top in local_names:
            return True
        names = {top.lower(), top.lower().replace("_", "-"), PY_ALIAS.get(top, "").lower()}
        return bool(names & declared["py"]) or not declared["py"]          # no manifest: nothing to compare with
    if kind == "js":
        if spec.startswith("node:") or spec.split("/")[0] in NODE_BUILTIN:
            return True
        name = "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]
        return name in declared["js"] or not declared["js"]
    if kind == "go":
        if "." not in spec.split("/")[0]:
            return True                      # standard library: no dot in the first element
        return any(spec == m or spec.startswith(m + "/") for m in declared["go"]) or not declared["go"]
    if kind == "rsuse" or kind == "crate":
        top = spec.split("::")[0]
        return top in RUST_BUILTIN or top in declared["rs"] or top in local_names or not declared["rs"]
    return True
