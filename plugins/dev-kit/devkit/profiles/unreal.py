"""Unreal Engine: a .uproject at the top, C++ modules under Source/, plugins under Plugins/."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

NAME = "Unreal"
# temporary logging (LogTemp below Warning) and on-screen debug text; Warning and Error are real messages
DEBUG = r"\bUE_LOG\s*\(\s*LogTemp\s*,\s*(?:Log|Display|Verbose|VeryVerbose)\b|AddOnScreenDebugMessage\s*\(|\bDrawDebug\w+\s*\(|\bUKismetSystemLibrary::PrintString\s*\("
# engine headers are not in the repository: unresolved quoted includes cannot be judged without the engine
CHECK_INCLUDES = False
ENTRY_HINTS = ("*.uproject", "Source/*/*.Build.cs", "Source/*.Target.cs", "Plugins/*/*.uplugin")
# marks that make a symbol part of what other code, Blueprints or the network see
SURFACE = (
    (r"\bUPROPERTY\s*\([^)]*\bReplicated(?:Using\s*=\s*\w+)?", "prof.unreal.replicated"),
    (r"\bUFUNCTION\s*\([^)]*\b(?:Server|Client|NetMulticast)\b", "prof.unreal.rpc"),
    (r"\bUFUNCTION\s*\([^)]*\bBlueprint\w*", "prof.unreal.bp"),
    (r"\bUPROPERTY\s*\([^)]*\b(?:EditAnywhere|EditDefaultsOnly|VisibleAnywhere|BlueprintReadWrite|BlueprintReadOnly|Config|SaveGame)\b",
     "prof.unreal.prop"),
    (r"\bGetLifetimeReplicatedProps\b|\bDOREPLIFETIME\w*\s*\(", "prof.unreal.dorep"),
    (r"\b[A-Z0-9_]+_API\b", "prof.unreal.api"),
)


def detect(files: list[str]) -> bool:
    return any(f.lower().endswith(".uproject") and f.count("/") <= 1 for f in files)


def _is_engine_dir(p: Path) -> bool:
    return (p / "Engine" / "Build" / "Build.version").is_file() or (p / "Engine" / "Build" / "BatchFiles").is_dir()


def _engine_version(p: Path) -> str:
    vf = p / "Engine" / "Build" / "Build.version"
    if not vf.is_file():
        return ""
    try:
        data = json.loads(vf.read_text(encoding="utf-8-sig"))
        maj = data.get("MajorVersion")
        mn = data.get("MinorVersion")
        if maj is not None and mn is not None:
            return f"{maj}.{mn}"
    except (OSError, ValueError):
        pass
    return ""


def _read_uproject_association(repo: Path | None, proj_rel: str) -> str:
    if repo is None:
        return ""
    p = repo / proj_rel
    if not p.is_file():
        return ""
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return str(data.get("EngineAssociation") or "").strip()
    except (OSError, ValueError):
        return ""


def _settings_engine_roots() -> list[Path]:
    out: list[Path] = []
    homes: list[Path] = []
    if os.environ.get("HERMES_HOME"):
        homes.append(Path(os.path.expanduser(os.environ["HERMES_HOME"])))
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        homes.append(Path(os.environ["LOCALAPPDATA"]) / "hermes")
    homes.append(Path.home() / ".hermes")
    for h in homes:
        for sub in (h / "plugins" / "unreal-autoindex" / "settings.json",
                    h / "plugin-data" / "unreal-autoindex" / "settings.json"):
            if not sub.is_file():
                continue
            try:
                data = json.loads(sub.read_text(encoding="utf-8-sig"))
                for raw in data.get("engine_roots") or []:
                    if isinstance(raw, str) and raw.strip():
                        p = Path(os.path.expanduser(raw.strip()))
                        if p.is_dir() and p not in out:
                            out.append(p)
            except (OSError, ValueError):
                continue
    return out


def _registry_engines() -> dict[str, Path]:
    """Windows registry Epic Games engine map: {association_or_version: Path}."""
    found: dict[str, Path] = {}
    if os.name != "nt":
        return found
    try:
        import winreg  # type: ignore
    except ImportError:
        return found
    # Custom/source builds registered by GUID
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Epic Games\Unreal Engine\Builds") as key:
            i = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, i)
                    i += 1
                    if isinstance(val, str) and val.strip():
                        p = Path(val.strip())
                        if _is_engine_dir(p):
                            found[name.strip()] = p
                except OSError:
                    break
    except OSError:
        pass
    # Launcher-installed engines
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\EpicGames\Unreal Engine") as root_key:
                i = 0
                while True:
                    try:
                        subname = winreg.EnumKey(root_key, i)
                        i += 1
                        with winreg.OpenKey(root_key, subname) as sk:
                            val, _ = winreg.QueryValueEx(sk, "InstalledDirectory")
                            if isinstance(val, str) and val.strip():
                                p = Path(val.strip())
                                if _is_engine_dir(p):
                                    found[subname.strip()] = p
                    except OSError:
                        break
        except OSError:
            pass
    return found


def _launcher_engines() -> dict[str, Path]:
    """Read Epic Games Launcher's official LauncherInstalled.dat ({'5.8': Path(...)}) on Windows."""
    found: dict[str, Path] = {}
    if os.name != "nt":
        return found
    pd = os.environ.get("PROGRAMDATA") or os.environ.get("ALLUSERSPROFILE")
    if not pd:
        return found
    dat = Path(pd) / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"
    if not dat.is_file():
        return found
    try:
        data = json.loads(dat.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return found
    for item in (data or {}).get("InstallationList") or []:
        if not isinstance(item, dict):
            continue
        app = str(item.get("AppName") or "").strip()
        loc = str(item.get("InstallLocation") or "").strip()
        if not app.startswith("UE_") or not loc:
            continue
        p = Path(loc)
        if _is_engine_dir(p):
            found[app[3:]] = p
    return found


def installed_engines(reg: dict[str, Path] | None = None) -> list[Path]:
    """Every Unreal Engine folder of this computer that can be found, each once."""
    reg = _registry_engines() if reg is None else reg
    launcher = _launcher_engines()
    candidates: list[Path] = list(reg.values()) + list(launcher.values())
    for root in _settings_engine_roots():
        if _is_engine_dir(root):
            candidates.append(root)
        else:
            try:
                for child in root.iterdir():
                    if child.is_dir() and _is_engine_dir(child):
                        candidates.append(child)
            except OSError:
                pass

    std_parents: list[Path] = []
    if os.name == "nt":
        for drive in ("C:", "D:", "E:", "F:"):
            std_parents.extend([Path(drive + "\\Program Files\\Epic Games"), Path(drive + "\\Engines")])
    elif sys.platform == "darwin":
        std_parents.append(Path("/Users/Shared/Epic Games"))
    else:
        std_parents.extend([Path.home() / "UnrealEngine", Path("/opt/UnrealEngine")])
    for parent in std_parents:
        if not parent.is_dir():
            continue
        if _is_engine_dir(parent):
            candidates.append(parent)
            continue
        try:
            for child in parent.iterdir():
                if child.is_dir() and child.name.lower().startswith("ue") and _is_engine_dir(child):
                    candidates.append(child)
        except OSError:
            pass

    # Deduplicate preserving order
    uniq: list[Path] = []
    seen: set[str] = set()
    for c in candidates:
        try:
            key = str(c.resolve()).casefold()
        except OSError:
            key = str(c).casefold()
        if key not in seen:
            seen.add(key)
            uniq.append(c)
    return uniq


def find_engine(repo: Path | None, proj_rel: str, cfg: dict | None = None) -> str | None:
    """Resolve the matching Unreal Engine install directory automatically when cfg['unreal_engine'] is unset."""
    cfg = cfg or {}
    if cfg.get("unreal_engine"):
        return str(cfg["unreal_engine"])

    assoc = _read_uproject_association(repo, proj_rel)
    reg = _registry_engines()
    if assoc and assoc in reg:
        return str(reg[assoc])
    launcher = _launcher_engines()
    if assoc and assoc in launcher:
        return str(launcher[assoc])

    uniq = installed_engines(reg)
    if not uniq:
        return None
    if assoc:
        for c in uniq:
            if _engine_version(c) == assoc:
                return str(c)
        for c in uniq:
            if c.name.lower() in (f"ue_{assoc}".lower(), f"ue{assoc}".lower()):
                return str(c)
    # Fallback: single installed engine only (avoid guessing wrong version when multiple exist)
    if len(uniq) == 1:
        return str(uniq[0])
    return None


def commands(files: list[str], cfg: dict, repo: Path | None = None) -> dict:
    """Build and test command templates. Auto-resolves installed UE matching .uproject EngineAssociation
    when `unreal_engine` is not explicitly configured."""
    projects = sorted((f for f in files if f.lower().endswith(".uproject") and f.count("/") <= 1), key=len)
    if not projects:
        return {}
    proj = projects[0]
    name = proj.rsplit("/", 1)[-1][:-len(".uproject")]
    engine = find_engine(repo, proj, cfg)
    if not engine:
        from ..msg import t
        return {"note": t("verify.unreal")}
    tests = cfg.get("unreal_tests") or "{tests}"
    if sys.platform == "darwin":
        build = "%s/Engine/Build/BatchFiles/Mac/Build.sh" % engine
        editor = "%s/Engine/Binaries/Mac/UnrealEditor.app/Contents/MacOS/UnrealEditor" % engine
        platform = "Mac"
    elif os.name == "nt":
        build = "%s/Engine/Build/BatchFiles/Build.bat" % engine
        editor = "%s/Engine/Binaries/Win64/UnrealEditor-Cmd.exe" % engine
        platform = "Win64"
    else:
        build = "%s/Engine/Build/BatchFiles/Linux/Build.sh" % engine
        editor = "%s/Engine/Binaries/Linux/UnrealEditor-Cmd" % engine
        platform = "Linux"
    return {"build": '"%s" %sEditor %s Development "-Project={repo}/%s" -WaitMutex' % (build, name, platform, proj),
            "test": '"%s" "{repo}/%s" -unattended -nullrhi -nosplash -NoSound "-ExecCmds=Automation RunTests %s" '
                    '"-TestExit=Automation Test Queue Empty" -stdout -FullStdOutLogOutput' % (editor, proj, tests)}


def test_filter(repo, files: list[str]) -> str:
    """The automation test filter: the first word of the test names most tests in the repository share
    (IMPLEMENT_SIMPLE_AUTOMATION_TEST(F, "Word.Rest", ...)), else the project name."""
    import re
    import subprocess
    from collections import Counter
    words: Counter = Counter()
    cp = subprocess.run(["git", "-C", str(repo), "grep", "-h", "-o", "-E",
                         r'AUTOMATION_TEST[A-Z_]*\([^,]*,[[:space:]]*"[^".]+', "--", "*.cpp", "*.h"],
                        capture_output=True, creationflags=0x08000000 if os.name == "nt" else 0)
    for line in cp.stdout.decode("utf-8", "replace").splitlines():
        words[line.rsplit('"', 1)[-1]] += 1
    if not words and repo is not None:
        # Non-git fallback: scan Source/ and Plugins/ directly (capped for speed)
        pat = re.compile(r'AUTOMATION_TEST[A-Z_]*\([^,]*,\s*"([^".]+)')
        scanned = 0
        for rel in files:
            low = rel.lower()
            if not low.endswith((".cpp", ".h")) or ("source/" not in low and "plugins/" not in low):
                continue
            scanned += 1
            if scanned > 600:
                break
            try:
                txt = (Path(repo) / rel).read_text(encoding="utf-8", errors="ignore")
                if "AUTOMATION_TEST" in txt:
                    for m in pat.finditer(txt):
                        words[m.group(1)] += 1
            except OSError:
                continue
    if words:
        return words.most_common(1)[0][0]
    projects = sorted((f for f in files if f.lower().endswith(".uproject") and f.count("/") <= 1), key=len)
    return projects[0].rsplit("/", 1)[-1][:-len(".uproject")] if projects else "Project"


def related_names(word: str) -> list[str]:
    """Names the engine derives from one: an RPC Foo is written as Foo_Implementation (and Foo_Validate)."""
    return [word + "_Implementation", word + "_Validate"]
