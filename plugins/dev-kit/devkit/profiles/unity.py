"""Unity: Assets/ and ProjectSettings/ (at repo root or a project subfolder), assembly definitions (*.asmdef),
Unity Hub editor lookup, and headless -batchmode compile / EditMode test commands."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

NAME = "Unity"
DEBUG = r"\bDebug\.(?:Log|LogFormat|DrawLine|DrawRay|Break)\s*\("
CHECK_INCLUDES = True
ENTRY_HINTS = (
    "ProjectSettings/ProjectVersion.txt",
    "*/ProjectSettings/ProjectVersion.txt",
    "**/*.asmdef",
    "Packages/manifest.json",
    "*/Packages/manifest.json",
)
SURFACE = (
    (r"\[\s*SerializeField\b", "prof.unity.serfield"),
    (r"\[\s*(?:Serializable|System\.Serializable)\b", "prof.unity.sertype"),
    (r"\bpublic\s+(?!class|struct|interface|enum|static\s+class)[\w<>\[\],. ]+\s+\w+\s*[;=]", "prof.unity.pubfield"),
    (r"\[\s*(?:ServerRpc|ClientRpc|Rpc|Command|SyncVar)\b", "prof.unity.rpc"),
)

_VER_RE = re.compile(r"(?m)^\s*m_EditorVersion:\s*(\S+)")
_PKG_CACHE: dict[str, tuple[int, int, dict[str, str]]] = {}


def _is_ignored_segment(path: str) -> bool:
    """Unity ignores folders ending with `~` (e.g. Samples~, Documentation~) or starting with `.`."""
    parts = path.replace("\\", "/").split("/")
    return any(p.endswith("~") or (p.startswith(".") and p not in (".", "..")) for p in parts[:-1])


def project_root(files: list[str]) -> str | None:
    """Repo-relative Unity project root folder ("" at repo root, or e.g. "MyGame"), or None if not Unity."""
    pvs = []
    for f in files:
        norm = f.replace("\\", "/")
        if _is_ignored_segment(norm):
            continue
        if norm == "ProjectSettings/ProjectVersion.txt":
            return ""
        if norm.endswith("/ProjectSettings/ProjectVersion.txt"):
            prefix = norm[:-len("/ProjectSettings/ProjectVersion.txt")]
            if prefix.count("/") <= 2:
                pvs.append(prefix)
    if pvs:
        return min(pvs, key=lambda p: (p.count("/"), len(p)))

    asset_roots: set[str] = set()
    ps_roots: set[str] = set()
    for f in files:
        norm = f.replace("\\", "/")
        if _is_ignored_segment(norm):
            continue
        if norm.startswith("Assets/"):
            asset_roots.add("")
        elif "/Assets/" in norm:
            pre = norm.split("/Assets/", 1)[0]
            if pre.count("/") <= 2:
                asset_roots.add(pre)
        if norm.startswith("ProjectSettings/"):
            ps_roots.add("")
        elif "/ProjectSettings/" in norm:
            pre = norm.split("/ProjectSettings/", 1)[0]
            if pre.count("/") <= 2:
                ps_roots.add(pre)
    both = asset_roots & ps_roots
    if both:
        return min(both, key=lambda p: (p.count("/"), len(p)))
    return None


def detect(files: list[str]) -> bool:
    return project_root(files) is not None


def find_project_dir(repo: Path | None, files: list[str] | None = None) -> Path | None:
    """Absolute Path to the Unity project directory (containing Assets/ and ProjectSettings/)."""
    if repo is None:
        return None
    root = Path(repo)
    if files is not None:
        rel = project_root(files)
        if rel is None:
            return None
        return root if not rel else (root / rel)
    if (root / "ProjectSettings" / "ProjectVersion.txt").is_file() or (
        (root / "Assets").is_dir() and (root / "ProjectSettings").is_dir()
    ):
        return root
    try:
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith(".") or child.name.endswith("~"):
                continue
            if (child / "ProjectSettings" / "ProjectVersion.txt").is_file() or (
                (child / "Assets").is_dir() and (child / "ProjectSettings").is_dir()
            ):
                return child
    except OSError:
        pass
    return None


def editor_version(repo: Path | None, files: list[str] | None = None) -> str:
    """Read `m_EditorVersion` from `<project>/ProjectSettings/ProjectVersion.txt`, else ""."""
    pdir = find_project_dir(repo, files)
    if pdir is None:
        return ""
    pv = pdir / "ProjectSettings" / "ProjectVersion.txt"
    if not pv.is_file():
        return ""
    try:
        text = pv.read_text(encoding="utf-8-sig", errors="replace")[:1024]
    except OSError:
        return ""
    m = _VER_RE.search(text)
    return m.group(1).strip() if m else ""


def is_unity6(repo: Path | None, files: list[str] | None = None) -> bool:
    ver = editor_version(repo, files)
    if not ver:
        return False
    m = re.match(r"(\d+)\.", ver)
    return bool(m and int(m.group(1)) >= 6000)


def manifest_packages(repo: Path | None, files: list[str] | None = None) -> dict[str, str]:
    """Return `{package_name: version_or_url}` from `<project>/Packages/manifest.json` (mtime-cached)."""
    pdir = find_project_dir(repo, files)
    if pdir is None:
        return {}
    mf = pdir / "Packages" / "manifest.json"
    if not mf.is_file():
        return {}
    key = str(mf)
    try:
        st = mf.stat()
        hit = _PKG_CACHE.get(key)
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            return hit[2]
        data = json.loads(mf.read_text(encoding="utf-8-sig"))
        deps = data.get("dependencies") if isinstance(data, dict) else {}
        out = {str(k): str(v) for k, v in deps.items()} if isinstance(deps, dict) else {}
        _PKG_CACHE[key] = (st.st_size, st.st_mtime_ns, out)
        return out
    except (OSError, ValueError):
        return {}


def _editor_exe(version_dir: Path) -> Path | None:
    if os.name == "nt":
        exe = version_dir / "Editor" / "Unity.exe"
    elif sys.platform == "darwin":
        exe = version_dir / "Unity.app" / "Contents" / "MacOS" / "Unity"
    else:
        exe = version_dir / "Editor" / "Unity"
    return exe if exe.is_file() else None


def installed_editors() -> list[tuple[str, Path]]:
    """Discover installed Unity Editors via Unity Hub configs and standard install directories."""
    roots: list[Path] = []
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            hub = Path(appdata) / "UnityHub"
            sec = hub / "secondaryInstallPath.json"
            if sec.is_file():
                try:
                    raw = json.loads(sec.read_text(encoding="utf-8-sig"))
                    if isinstance(raw, str) and raw.strip():
                        roots.append(Path(raw.strip()))
                except (OSError, ValueError):
                    pass
            eds = hub / "editors.json"
            if eds.is_file():
                try:
                    data = json.loads(eds.read_text(encoding="utf-8-sig"))
                    if isinstance(data, dict):
                        for entry in data.values():
                            if isinstance(entry, dict):
                                for loc in entry.get("location") or []:
                                    if isinstance(loc, str) and loc.strip():
                                        p = Path(loc.strip())
                                        if p.is_file():
                                            roots.append(p.parent.parent)
                except (OSError, ValueError):
                    pass
        for drive in ("C:", "D:", "E:", "F:"):
            roots.append(Path(drive + "\\Program Files\\Unity\\Hub\\Editor"))
            roots.append(Path(drive + "\\Unity\\Hub\\Editor"))
    elif sys.platform == "darwin":
        roots.append(Path("/Applications/Unity/Hub/Editor"))
        roots.append(Path.home() / "Applications" / "Unity" / "Hub" / "Editor")
    else:
        roots.append(Path.home() / "Unity" / "Hub" / "Editor")
        roots.append(Path("/opt/Unity/Hub/Editor"))

    found: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for r in roots:
        if not r.is_dir():
            continue
        exe_direct = _editor_exe(r)
        if exe_direct:
            key = str(exe_direct).casefold()
            if key not in seen:
                seen.add(key)
                found.append((r.name, exe_direct))
            continue
        try:
            for child in sorted(r.iterdir(), reverse=True):
                if not child.is_dir():
                    continue
                exe = _editor_exe(child)
                if exe:
                    key = str(exe).casefold()
                    if key not in seen:
                        seen.add(key)
                        found.append((child.name, exe))
        except OSError:
            continue
    return found


def find_editor(repo: Path | None, files: list[str] | None = None, cfg: dict | None = None) -> tuple[str | None, str | None]:
    """Return `(unity_exe_path, matched_version)` matching `ProjectVersion.txt`, or `(None, None)`."""
    cfg = cfg or {}
    if cfg.get("unity_editor"):
        p = Path(os.path.expanduser(str(cfg["unity_editor"])))
        if p.is_file():
            return str(p), p.parent.parent.name
        exe = _editor_exe(p)
        if exe:
            return str(exe), p.name
        return str(p), None

    want = editor_version(repo, files)
    editors = installed_editors()
    if not editors:
        return None, None
    if want:
        for ver, exe in editors:
            if ver == want:
                return str(exe), ver
        mm = ".".join(want.split(".")[:2])
        for ver, exe in editors:
            if ver.startswith(mm + "."):
                return str(exe), ver
    if len(editors) == 1:
        return str(editors[0][1]), editors[0][0]
    return None, None


def is_editor_locked(repo: Path | None, files: list[str] | None = None) -> bool:
    """True when Unity Editor currently holds `<project>/Temp/UnityLockfile`."""
    pdir = find_project_dir(repo, files)
    return bool(pdir and (pdir / "Temp" / "UnityLockfile").exists())


def commands(files: list[str], cfg: dict, repo: Path | None = None) -> dict:
    """Batchmode compile check & EditMode test command templates using the matched Unity Hub editor."""
    from ..msg import t

    pdir = find_project_dir(repo, files)
    exe, _ver = find_editor(repo, files, cfg)
    if not exe or pdir is None:
        return {"note": t("prof.unity.note")}

    proj_arg = str(pdir)
    out: dict = {
        "build": '"%s" -batchmode -nographics -quit -projectPath "%s" -logFile -' % (exe, proj_arg),
    }
    pkgs = manifest_packages(repo, files)
    has_tests = "com.unity.test-framework" in pkgs or any(
        re.search(r"(?:^|/)(?:Tests?|Editor)/[^/]*Tests?\.cs$", f, re.I) for f in files
    )
    if has_tests:
        import tempfile
        from ..gitio import state_dir
        results_xml = str(
            (state_dir(repo, make=False) / "TestResults-EditMode.xml")
            if repo is not None
            else (Path(tempfile.gettempdir()) / "devkit-unity-TestResults-EditMode.xml")
        )
        out["test"] = (
            '"%s" -batchmode -nographics -projectPath "%s" -runTests -testPlatform EditMode '
            '-testResults "%s" -logFile -' % (exe, proj_arg, results_xml)
        )
    if is_editor_locked(repo, files):
        out["note"] = t("prof.unity.locked")
    return out
