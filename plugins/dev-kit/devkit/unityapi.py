"""Lightweight local Unity API & PackageCache signature lookup (zero background server/daemon).

Searches two authoritative local sources directly on demand (<300 ms):
  1. Installed Unity Editor XML documentation (`Editor/Data/Managed/UnityEngine/*.xml` & `UnityEditor.xml`)
  2. Project installed packages (`Packages/manifest.json` + `Library/PackageCache/<pkg>@<hash>/**/*.cs` + local `Packages/`)

Helps local models verify exact Unity 6 / package C# signatures (`FindFirstObjectByType`, `linearVelocity`,
`CinemachineCamera`, `UniTask`, `Addressables`, etc.) instead of guessing obsolete Unity 2021/2022 APIs.
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .msg import t
from .profiles import unity as unity_prof
from .util import decode, short

_MEMBER_RE = re.compile(
    r'<member\s+name="([TMFPEN]):([^"]+)"[^>]*>(.*?)</member>',
    re.S,
)
_SUMMARY_RE = re.compile(r"<summary>(.*?)</summary>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_CS_DECL_RE = re.compile(
    r"^\s*(?:(?:public|protected|internal|private|static|virtual|override|abstract|sealed|async|extern|readonly|unsafe|new|partial)\s+)*"
    r"(?:(?:class|struct|interface|enum|record)\s+([A-Za-z_]\w*)|[\w<>\[\],.? ]+\s+([A-Za-z_]\w*)\s*(?:<[^>]+>)?\s*(?:\(|=>|\{\s*get))"
)


def _clean_xml_text(raw: str) -> str:
    txt = _TAG_RE.sub(" ", raw or "")
    txt = txt.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"')
    return short(re.sub(r"\s+", " ", txt).strip(), 180)


def _managed_xml_files(editor_exe: str | None) -> list[Path]:
    if not editor_exe:
        return []
    ed_dir = Path(editor_exe).parent
    # Windows/Linux: <ver>/Editor/Unity.exe -> <ver>/Editor/Data/Managed
    # macOS: <ver>/Unity.app/Contents/MacOS/Unity -> <ver>/Unity.app/Contents/Managed
    managed_cands = [
        ed_dir / "Data" / "Managed",
        ed_dir.parent / "Managed",
    ]
    xmls: list[Path] = []
    for mdir in managed_cands:
        if not mdir.is_dir():
            continue
        for top_xml in ("UnityEngine.xml", "UnityEditor.xml"):
            p = mdir / top_xml
            if p.is_file():
                xmls.append(p)
        ue_sub = mdir / "UnityEngine"
        if ue_sub.is_dir():
            xmls.extend(sorted(ue_sub.glob("*.xml")))
        break
    return xmls


def _search_xmls(xmls: list[Path], query: str, limit: int) -> list[dict]:
    if not xmls or not query:
        return []
    q_norm = query.strip().replace("::", ".")
    tail = q_norm.rsplit(".", 1)[-1]
    needle_bytes = tail.encode("utf-8", "ignore")
    q_low = q_norm.lower()
    tail_low = tail.lower()

    def scan_one(p: Path) -> list[tuple[int, dict]]:
        try:
            raw = p.read_bytes()
        except OSError:
            return []
        if needle_bytes not in raw and needle_bytes.lower() not in raw.lower():
            return []
        text = decode(raw)
        hits: list[tuple[int, dict]] = []
        for m in _MEMBER_RE.finditer(text):
            kind, full_name, body = m.group(1), m.group(2), m.group(3)
            base_name = full_name.split("(", 1)[0]
            base_low = base_name.lower()
            short_nm = base_low.rsplit(".", 1)[-1]
            # Match either exact tail or dotted suffix (e.g. Rigidbody2D.linearVelocity)
            if "." in q_low:
                if not (base_low == q_low or base_low.endswith("." + q_low)):
                    continue
                rank = 0 if base_low.endswith("." + q_low) or base_low == q_low else 2
            else:
                if short_nm != tail_low:
                    continue
                rank = 0 if kind == "T" else 1 if kind in ("M", "P") else 2
            sm = _SUMMARY_RE.search(body)
            summary = _clean_xml_text(sm.group(1)) if sm else ""
            hits.append((rank, {"kind": kind, "name": full_name, "summary": summary, "source": p.name}))
        return hits

    all_hits: list[tuple[int, dict]] = []
    workers = min(6, max(1, os.cpu_count() or 2))
    with ThreadPoolExecutor(workers) as pool:
        for part in pool.map(scan_one, xmls):
            all_hits.extend(part)
    all_hits.sort(key=lambda x: (x[0], len(x[1]["name"]), x[1]["name"]))
    dedup: list[dict] = []
    seen: set[str] = set()
    for _, h in all_hits:
        key = h["kind"] + ":" + h["name"]
        if key not in seen:
            seen.add(key)
            dedup.append(h)
            if len(dedup) >= limit:
                break
    return dedup


def _search_packages(proj_dir: Path | None, query: str, limit: int) -> list[dict]:
    if proj_dir is None or not query:
        return []
    roots = []
    pc = proj_dir / "Library" / "PackageCache"
    if pc.is_dir():
        roots.append(("PackageCache", pc))
    lp = proj_dir / "Packages"
    if lp.is_dir():
        roots.append(("Packages", lp))
    if not roots:
        return []

    q_norm = query.strip().replace("::", ".")
    tail = q_norm.rsplit(".", 1)[-1]
    owner = q_norm.rsplit(".", 1)[0].rsplit(".", 1)[-1] if "." in q_norm else ""
    needle = tail.encode("utf-8", "ignore")
    owner_bytes = owner.encode("utf-8", "ignore") if owner else b""

    cs_files: list[tuple[str, Path, Path]] = []
    for label, r in roots:
        try:
            for dirpath, dirnames, filenames in os.walk(r):
                dirnames[:] = [
                    d for d in dirnames
                    if not d.startswith(".") and not d.endswith("~") and d.lower() not in ("tests", "test", "samples", "documentation", "obj", "bin")
                ]
                for fn in filenames:
                    if fn.endswith(".cs"):
                        cs_files.append((label, r, Path(dirpath) / fn))
        except OSError:
            continue
    if not cs_files:
        return []

    word_re = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(tail) + r"(?![A-Za-z0-9_])")

    def scan_cs(job):
        label, root, p = job
        try:
            if p.stat().st_size > 512 * 1024:
                return []
            raw = p.read_bytes()
        except OSError:
            return []
        if needle not in raw:
            return []
        if owner_bytes and owner_bytes not in raw:
            return []
        text = decode(raw)
        rel = f"{label}/" + p.relative_to(root).as_posix()
        out = []
        for no, ln in enumerate(text.splitlines(), 1):
            if not word_re.search(ln):
                continue
            s = ln.strip()
            if s.startswith(("//", "*", "/*")):
                continue
            m = _CS_DECL_RE.match(ln)
            if m and (m.group(1) == tail or m.group(2) == tail):
                rank = 0 if m.group(1) == tail else 1
                out.append((rank, {"path": rel, "line": no, "text": short(s, 180)}))
                if len(out) >= 3:
                    break
        return out

    found: list[tuple[int, dict]] = []
    workers = min(6, max(1, os.cpu_count() or 2))
    with ThreadPoolExecutor(workers) as pool:
        for part in pool.map(scan_cs, cs_files):
            found.extend(part)
    found.sort(key=lambda x: (x[0], x[1]["path"], x[1]["line"]))
    return [h for _, h in found[:limit]]


def lookup(repo: Path | None, query: str, cfg: dict | None = None, limit: int = 10, scope: str = "all") -> dict:
    """Look up a Unity engine or package C# symbol in local XML docs and Library/PackageCache."""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    cap = max(1, min(30, int(limit or 10)))
    proj_dir = unity_prof.find_project_dir(repo)
    exe, matched_ver = unity_prof.find_editor(repo, cfg=cfg)
    proj_ver = unity_prof.editor_version(repo) or matched_ver or "unknown"
    pkgs = unity_prof.manifest_packages(repo)

    xml_hits: list[dict] = []
    pkg_hits: list[dict] = []
    if scope in ("all", "engine"):
        xmls = _managed_xml_files(exe)
        xml_hits = _search_xmls(xmls, query, cap)
    if scope in ("all", "packages"):
        pkg_hits = _search_packages(proj_dir, query, cap)

    return {
        "ok": True,
        "query": query,
        "unity_version": proj_ver,
        "editor_found": bool(exe),
        "xml_hits": xml_hits,
        "pkg_hits": pkg_hits,
        "package_count": len(pkgs),
    }


def render(res: dict) -> str:
    if not res.get("ok"):
        return res.get("error") or "unity_api_lookup failed"
    xml_hits = res.get("xml_hits") or []
    pkg_hits = res.get("pkg_hits") or []
    ver = res.get("unity_version") or "unknown"
    if not xml_hits and not pkg_hits:
        return t("unityapi.none", res["query"], ver)
    L = [f"# unity_api_lookup: {res['query']} (Unity {ver}, XML={len(xml_hits)}, packages={len(pkg_hits)})"]
    if xml_hits:
        L.append("[Unity Engine XML]")
        for h in xml_hits:
            line = f"  - [{h['kind']}] {h['name']} ({h['source']})"
            if h.get("summary"):
                line += f" — {h['summary']}"
            L.append(line)
    if pkg_hits:
        L.append("[Packages / PackageCache]")
        for h in pkg_hits:
            L.append(f"  - {h['path']}:{h['line']} >> {h['text']}")
    return "\n".join(L)
