#!/usr/bin/env python
"""Copy the Unreal search server into plugins/unreal-autoindex/ue, with only the files it really uses.

    python tools/bundle_ue.py --from <UE5_Local_LLM_Agent folder>    rebuild the bundle from the original
    python tools/bundle_ue.py --check                                 is the bundle complete, with nothing extra?

The original project (MIT) also holds benchmarks, evaluations, installers and editor tools. The plugin starts two things:
the MCP server and, through ue_index_runner.py, the index build. The scripts they need are found by following imports and
the script names passed to subprocesses, so a file that upstream adds comes along by itself. Fix bugs in the original and
run this again; do not edit ue/ by hand.
"""
from __future__ import annotations

import argparse
import ast
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugins" / "unreal-autoindex"
BUNDLE = PLUGIN / "ue"
RUNNER = PLUGIN / "ue_index_runner.py"
SERVER = "scripts/unreal_rag_direct.py"
CODE_DIRS = ("scripts", "installer")
DATA = (                                         # files that the scripts read, next to the code
    "LICENSE", "EPIC_NOTICE.md", "RAG_Project_Guidelines",
    "config/retrieval_profiles.json", "config/stable_tool_manifest.json", "config/unreal_asset_taxonomy.json",
    "config/unreal_contracts.json",
    "docs/model-guidance/generated-pattern-catalog.json", "docs/model-guidance/unreal-patterns.md",
)
NOTE = ("Copied from UE5_Local_LLM_Agent (MIT, see LICENSE) by tools/bundle_ue.py: only the search server, the index build and "
        "the files they read. Do not edit here; change the original and run the script again. Indexes are built on each PC from "
        "its own Unreal Engine install (EPIC_NOTICE.md).\n")


def _code(base: Path) -> dict:
    """Module name -> file. `installer.x` and `x` both name installer/x.py."""
    out = {}
    for folder in CODE_DIRS:
        for p in sorted((base / folder).rglob("*.py")):
            if "__pycache__" not in p.parts:
                out.setdefault(p.stem, p)
                out[p.relative_to(base).with_suffix("").as_posix().replace("/", ".")] = p
    return out


def _uses(path: Path, mods: dict) -> set:
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"), str(path))):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] + [f"{node.module}.{a.name}" if node.module else a.name for a in node.names]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value) < 200:
            names = re.findall(r"(\w+)\.py\b", node.value) + ([node.value] if "_" in node.value else [])
        else:
            continue
        found |= {mods[n] for n in names if n in mods}
    return found


def needed(base: Path) -> list:
    """Every script reached from the server and the runner."""
    mods = _code(base)
    todo = [base / SERVER, *_uses(RUNNER, mods)]
    seen: set = set()
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        init = p.parent / "__init__.py"
        todo += [*_uses(p, mods), *([init] if init.is_file() else [])]
    return sorted(seen)


def _files(base: Path) -> set:
    return {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts}


def wanted(base: Path) -> set:
    out = {p.relative_to(base).as_posix() for p in needed(base)}
    for item in DATA:
        p = base / item
        if not p.exists():
            raise SystemExit(f"missing in {base}: {item}")
        out |= {item} if p.is_file() else {f"{item}/{f}" for f in _files(p)}
    return out


def check() -> list:
    """What is wrong with the bundle in the repository; an empty list is good."""
    have, want = _files(BUNDLE) - {"BUNDLED_FROM.txt"}, wanted(BUNDLE)
    return [f"not used: {f}" for f in sorted(have - want)] + [f"missing: {f}" for f in sorted(want - have)]


def bundle(source: Path) -> int:
    source = source.resolve()
    if not (source / SERVER).is_file():
        raise SystemExit(f"not the original project: {source} (no {SERVER})")
    names = sorted(wanted(source))
    stage = Path(tempfile.mkdtemp(prefix=".ue-", dir=str(PLUGIN)))
    try:
        for name in names:
            dst = stage / "new" / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            data = (source / name).read_bytes()
            dst.write_bytes(data.replace(b"\r\n", b"\n"))
        (stage / "new" / "BUNDLED_FROM.txt").write_bytes(NOTE.encode("utf-8"))
        if BUNDLE.exists():
            BUNDLE.rename(stage / "old")
        try:
            (stage / "new").rename(BUNDLE)
        except OSError:
            if (stage / "old").exists():
                (stage / "old").rename(BUNDLE)       # the previous bundle stays usable
            raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return len(names)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="source", type=Path, help="folder of the original project")
    ap.add_argument("--check", action="store_true", help="only check the bundle in this repository")
    args = ap.parse_args()
    if bool(args.source) == args.check:
        ap.error("give either --from <folder> or --check")
    if args.source:
        print(f"copied {bundle(args.source)} files")
    problems = check()
    print("\n".join(problems) or "bundle OK")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
