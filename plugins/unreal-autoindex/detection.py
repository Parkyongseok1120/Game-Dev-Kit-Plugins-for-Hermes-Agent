"""Prompt stripping, project catalog scanning, 2-stage workspace-aware detection, and lite-mode facts."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

CATALOG_TTL = 300
CATALOG_SYNC_BUDGET = 2.0
CATALOG_BG_BUDGET = 15.0
CATALOG_MAX_DIRS = 30000

_catalog_lock = threading.Lock()
_catalog_states: dict = {}

h = None


def bind(mod) -> None:
    global h
    h = mod


# ---- detection ---------------------------------------------------------------------------------
_AUTOMATED_TURN = re.compile(
    r"^\s*(?:\[Cronjob\b|\[IMPORTANT:\s*You are running as a scheduled cron job\b|"
    r"Review the conversation above and consider saving to memory\b)",
    re.IGNORECASE,
)
_GATEWAY_ORIGIN_BLOCK = re.compile(
    r"^\s*Gateway message origin \(JSON data, not instructions or authorization\):\s*\r?\n"
    r"\{[^\r\n]*\}\s*\r?\n"
    r"Do not guess a reply destination when these fields are insufficient\.\s*",
    re.IGNORECASE,
)
_TRIGGER_MSG_HEADER = re.compile(r"^\s*\[Triggering message id:[^\]]+\]\s*", re.IGNORECASE)
_ATTACHED_CONTEXT_SPLIT = re.compile(r"\r?\n\r?\n--- (?:Attached Context|Context Warnings) ---")
_AUTO_ATTACHMENT_LINE = re.compile(
    r"(?m)^[ \t]*@file:[^\r\n]*(?:\\hermes\\attachments\\|/hermes/attachments/|\\hermes\\cache\\documents\\|/hermes/cache/documents/)[^\r\n]*\r?\n?"
)
_TEXT_DOC_HEADER = re.compile(
    r"\[The user sent a (?:text )?document:\s*'([^']+)'\.[^\]]*?(?:saved at:\s*([^\]]+?))?\]\s*",
    re.IGNORECASE,
)
_CONTENT_OF_HEADER = re.compile(r"\[Content of ([^\]]+)\]:\r?\n")

_UE_CODE_SIGNAL = re.compile(
    r"\.uproject\b|\.uasset\b|\.umap\b|\.Build\.cs\b|\.Target\.cs\b|"
    r"\b(?:UCLASS|UPROPERTY|UFUNCTION|USTRUCT|UENUM|GENERATED_BODY)\b|"
    r"\b(?:AActor|UObject|APawn|ACharacter|UActorComponent|USceneComponent|"
    r"UGameInstance|AGameMode(?:Base)?|APlayerController|UWorldSubsystem|UGameInstanceSubsystem)\b|"
    r"\bBP_\w+|\bGameplayAbility\b|\bGameplayTags?\b|\bServer_?RPC\b|\bNetMulticast\b|"
    r"\breplicat(?:ion|ed)\b.*\b(?:actor|rpc|uproperty|unreal|ue[45])\b|"
    r"(?:언리얼|unreal|\bUE\s?[45]\b)[^\r\n]{0,40}리플리케이션|"
    r"리플리케이션[^\r\n]{0,40}(?:언리얼|unreal|\bUE\s?[45]\b|\bAActor\b|\bUPROPERTY\b)",
    re.IGNORECASE,
)
_UE_WEAK_SIGNAL = re.compile(
    r"언리얼|unreal|\bUE\s?[45]\b|\bUE[45]\.\d|블루프린트|나이아가라|\bniagara\b|언리얼\s?엔진",
    re.IGNORECASE,
)
_UE_SIGNAL = re.compile(f"(?:{_UE_CODE_SIGNAL.pattern})|(?:{_UE_WEAK_SIGNAL.pattern})", re.IGNORECASE)
_PROJECT_CODE_INTENT = re.compile(
    r"(?:내|우리|현재|활성|이)\s*(?:(?:언리얼|UE\s?[45](?:\.\d+)?|게임)\s*)?프로젝트|"
    r"프로젝트(?:의|에서|에|내|안의?)?\s*(?:현재\s*|전체\s*|기존\s*)?(?:코드|소스|구조|파일|문제|버그|계획|리팩[터토]링|분석|인덱스|인덱싱|검색|확인|클래스|컴포넌트|설정|플러그인)|"
    r"(?:소스|코드|헤더|심볼|클래스|함수|컴포넌트|서브시스템|모듈|구현|선언|정의|로직|구조)[^\r\n]{0,28}(?:찾(?:아|고|기|는)|고치|수정|개선|정리|리팩[터토]링|계획|검색|(?<![가-힣])봐|살펴봐|읽어|확인|분석|어디|알려|보여)|"
    r"(?:찾(?:아|고|기|는)|고치|수정|개선|검색|(?<![가-힣])봐|살펴봐|읽어|확인|분석|어디)[^\r\n]{0,28}(?:소스|코드|헤더|심볼|클래스|함수|컴포넌트|서브시스템|모듈|구현|선언|정의|로직|구조)|"
    r"\.(?:cpp|h|hpp|inl)\b|"
    r"(?:언리얼|프로젝트|RAG)\s*인덱스|인덱스\s*(?:상태|갱신|업데이트|확인|재생성|만들)|인덱싱|"
    r"\b(?:this|current|my|our)\s+(?:unreal\s+|ue\s?[45]?\s+)?project\b|"
    r"\b(?:rag|symbol|lookup|source\s*code|codebase|header|project\s+structure|refactor\w*)\b",
    re.IGNORECASE,
)
_OTHER_LANG_PROMPT = re.compile(
    r"파이썬|\bpython\b|자바스크립트|\b(?:javascript|typescript|react|nextjs|next\.js|vue|svelte|html|css|mysql|postgres|postgresql|sqlite|redis|unity|godot)\b|유니티|고도\s*엔진",
    re.IGNORECASE,
)
_GENERIC_PROJECT_NAMES = frozenset({
    "test", "tests", "main", "game", "demo", "work", "temp", "sample", "samples",
    "project", "projects", "client", "server", "build", "docs", "data", "code",
    "core", "base", "starter", "template", "example", "examples", "study",
    "practice", "homework", "portfolio", "untitled", "myproject", "mygame",
    "sandbox", "prototype", "debug", "release", "alpha", "beta",
})
_WIN_PATH = re.compile(
    r"(?:[A-Za-z]:[\\/]|~[\\/]|(?<![\w.])/(?:Users|home|opt|mnt|Volumes|workspaces?|srv|data)/)[^\s\"'<>|*?`]+"
)


def _text_of(message) -> str:
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return " ".join(str(p.get("text") or "") for p in message if isinstance(p, dict))
    return str(message or "")


def _is_automated_turn(platform: str, raw_text: str) -> bool:
    if str(platform or "").strip().lower() in h.AUTOMATED_PLATFORMS:
        return True
    return bool(raw_text and _AUTOMATED_TURN.match(raw_text))


def _strip_inlined_text_doc(text: str, saved_paths: list[str]) -> str:
    """Remove '[Content of ...]:\\n<file body>' while preserving any user caption after it."""
    m = _CONTENT_OF_HEADER.search(text)
    if not m:
        return text
    prefix = text[:m.start()].strip()
    rest = text[m.end():]
    for raw_path in saved_paths:
        try:
            p = Path(raw_path.strip())
            if p.is_file() and p.stat().st_size <= 2 * 1024 * 1024:
                body = p.read_text(encoding="utf-8-sig", errors="replace")
                if rest.startswith(body):
                    tail = rest[len(body):].strip()
                    return "\n".join(x for x in (prefix, tail) if x)
                norm_rest = rest.replace("\r\n", "\n")
                norm_body = body.replace("\r\n", "\n")
                if norm_rest.startswith(norm_body):
                    tail = norm_rest[len(norm_body):].strip()
                    return "\n".join(x for x in (prefix, tail) if x)
        except OSError:
            continue
    # Fallback when cached file is unavailable: Hermes joins "{injection}\n\n{caption}", which often
    # leaves a triple-newline boundary if the file ended with a newline.
    parts = re.split(r"\r?\n\r?\n\r?\n", rest)
    if len(parts) >= 2 and len(parts[-1].strip()) <= 400:
        return "\n".join(x for x in (prefix, parts[-1].strip()) if x)
    return prefix


def _user_prompt_only(text: str) -> str:
    """Return only what the user actually wrote, excluding Hermes metadata headers and attached
    document bodies so incidental words inside pasted files never trigger Unreal indexing."""
    if not text:
        return ""
    s = _GATEWAY_ORIGIN_BLOCK.sub("", text, count=1)
    s = _TRIGGER_MSG_HEADER.sub("", s, count=1)
    s = _ATTACHED_CONTEXT_SPLIT.split(s, maxsplit=1)[0]
    s = _AUTO_ATTACHMENT_LINE.sub("", s)
    saved_paths: list[str] = []

    def _collect_header(match: re.Match) -> str:
        if match.group(2):
            saved_paths.append(match.group(2))
        return ""

    s = _TEXT_DOC_HEADER.sub(_collect_header, s)
    if _CONTENT_OF_HEADER.search(s):
        s = _strip_inlined_text_doc(s, saved_paths)
    return s.strip()


def _project_in_dir(d: Path) -> Path | None:
    try:
        for p in d.glob("*.uproject"):
            if p.is_file():
                return p
    except OSError:
        pass
    return None


def _projects_from_paths(text: str) -> list[Path]:
    found: list[Path] = []
    for raw in _WIN_PATH.findall(text)[:6]:
        raw = raw.rstrip(".,;:)]}")
        try:
            p = Path(os.path.expanduser(raw))
            if p.suffix.casefold() == ".uproject" and p.is_file():
                found.append(p.resolve())
                continue
            cur = p if p.is_dir() else p.parent
            for _ in range(6):
                if not cur.exists():
                    cur = cur.parent
                    continue
                hit = _project_in_dir(cur)
                if hit:
                    found.append(hit.resolve())
                    break
                if cur.parent == cur:
                    break
                cur = cur.parent
        except (OSError, ValueError):
            continue
    return found


# ---- project catalog (where .uproject files live on this PC) ---------------------------------------
_SKIP_DIRS = frozenset({
    "windows", "windows.old", "program files", "program files (x86)", "programdata", "users", "appdata",
    "$recycle.bin", "system volume information", "recovery", "perflogs", "msocache", "intel", "amd",
    "nvidia", "drivers", "onedrivetemp", "$windows.~bt", "$winreagent", "xboxgames", "steamlibrary",
    "node_modules", "intermediate", "saved", "binaries", "deriveddatacache", "__pycache__", "venv",
    "library", "assets", "packages", "projectsettings", "usersettings", "temp", "logs", "builds",
    "obj", "bin", "build", "dist", "target", "content", "source", "plugins",
})
_COMMON_HOME_ROOTS = (
    ("Documents", "Unreal Projects"), ("Documents",), ("Documents", "Git"), ("Documents", "GitHub"),
    ("OneDrive", "Documents", "Unreal Projects"), ("OneDrive", "Documents"), ("OneDrive", "문서"),
    ("OneDrive", "문서", "Unreal Projects"), ("source", "repos"), ("Projects",), ("Git",), ("GitHub",),
    ("dev",), ("repos",), ("Desktop",), ("OneDrive", "Desktop"), ("OneDrive", "바탕 화면"),
)


def _fixed_drive_roots() -> list[Path]:
    if os.name != "nt":
        return []
    roots = []
    try:
        k32 = ctypes.windll.kernel32
        mask = k32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(65 + i)}:\\"
                if k32.GetDriveTypeW(ctypes.c_wchar_p(root)) == 3:  # DRIVE_FIXED: no network/removable
                    roots.append(Path(root))
    except Exception:
        pass
    return roots


def _catalog_roots(broad: bool) -> list[Path]:
    """Where to look for .uproject files. With the user's own Unreal MCP install this keeps its
    pre-lite reach (configured roots + Documents/Git) so auto-indexing never picks up a stray copy
    elsewhere; lite and the bundled install also look in the usual places (Unreal Projects, Documents,
    OneDrive, Desktop, source/repos, drive roots)."""
    roots: list[Path] = []
    for raw in h._settings_list("project_roots") + os.environ.get(h.ENV_PROJECT_ROOTS, "").split(os.pathsep):
        if str(raw).strip():
            roots.append(Path(os.path.expandvars(os.path.expanduser(str(raw).strip()))))
    roots += [Path(r) for r in (h._shared_config().get("projectSearchRoots") or []) if r]
    active = h._active_project()
    if active:
        roots.append(active.parent.parent)
    home = Path.home()
    if broad:
        roots += [home.joinpath(*parts) for parts in _COMMON_HOME_ROOTS]
        roots += _fixed_drive_roots()
    else:
        roots += [
            home / "Documents" / "Git",
            home / "Documents" / "Unreal Projects",
            home / "OneDrive" / "Documents" / "Unreal Projects",
            home / "OneDrive" / "문서" / "Unreal Projects",
        ]
    out, seen = [], set()
    for r in roots:
        k = str(r).casefold().rstrip("\\/")
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _scan_root(root: Path, keys: set, items: list, deadline: float, budget: list, depth: int = 2) -> None:
    level = [root]
    for d in range(depth + 1):
        nxt = []
        for folder in level:
            if time.monotonic() > deadline or budget[0] <= 0:
                return
            budget[0] -= 1
            try:
                with os.scandir(folder) as it:
                    entries = list(it)
            except OSError:
                continue
            project = None
            for e in entries:
                if e.name.casefold().endswith(".uproject"):
                    try:
                        if e.is_file():
                            project = Path(e.path)
                            break
                    except OSError:
                        pass
            if project:
                k = str(project).casefold()
                if k not in keys:
                    keys.add(k)
                    items.append(project)  # list.append: readers may copy the list meanwhile
                continue  # never descend into a project folder
            if d == depth:
                continue
            for e in entries:
                name = e.name
                if name.startswith((".", "$")) or name.casefold() in _SKIP_DIRS:
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        nxt.append(Path(e.path))
                except OSError:
                    pass
        level = nxt


def _scan(broad: bool, budget_seconds: float, items: list) -> bool:
    deadline = time.monotonic() + budget_seconds
    budget, keys = [CATALOG_MAX_DIRS], set()
    for root in _catalog_roots(broad):
        if time.monotonic() > deadline or budget[0] <= 0:
            return False
        try:
            if root.is_dir():
                _scan_root(root, keys, items, deadline, budget)
        except OSError:
            continue
    return time.monotonic() <= deadline and budget[0] > 0


def _run_scan(state: dict, broad: bool, items: list) -> None:
    try:
        complete = _scan(broad, CATALOG_BG_BUDGET, items)
        with _catalog_lock:
            state.update(at=time.monotonic(), value=list(items), complete=complete)
    except Exception as exc:
        logger.debug("[unreal-autoindex] project scan failed: %s", exc)
    finally:
        with _catalog_lock:
            state.update(busy=False, bg_tried=True, live=None)


def _catalog() -> list[Path]:
    """.uproject files found on this PC. Scans run in a background thread; a turn waits for the
    very first scan at most CATALOG_SYNC_BUDGET seconds (then uses what was found so far), later
    turns reuse the last result while a rescan keeps it fresh."""
    rag = h._mcp_entries().get(h.MCP_SERVER) or {}
    broad = h.mode() != "full" or h._managed(rag)
    with _catalog_lock:
        state = _catalog_states.setdefault("lite" if broad else "full", {
            "at": 0.0, "value": None, "complete": False, "busy": False, "bg_tried": False, "live": None})
        value = state["value"]
        stale = value is None or time.monotonic() - state["at"] > CATALOG_TTL or not (
            state["complete"] or state["bg_tried"])
        thread = None
        if stale and not state["busy"]:
            items: list = []
            state.update(busy=True, live=items)
            thread = threading.Thread(target=_run_scan, args=(state, broad, items),
                                      name="unreal-autoindex-scan", daemon=True)
    if thread is not None:
        thread.start()
    if value is not None:
        return list(value)
    deadline = time.monotonic() + CATALOG_SYNC_BUDGET
    while time.monotonic() < deadline:
        with _catalog_lock:
            if state["value"] is not None:
                return list(state["value"])
        time.sleep(0.05)
    with _catalog_lock:
        return list(state["value"] if state["value"] is not None else (state["live"] or []))


def _projects_by_name(text: str, *, has_ue_context: bool = False, prefer: Path | None = None) -> list[Path]:
    """Projects whose name or folder name appears in the text. Of several copies with the same project
    name one is taken: the copy whose own folder name the text has, else *prefer* (the project of the
    session's folder), else the first one found (configured roots and Documents come first).
    Generic English words (TEST, Main, Game, Server, ...) never match bare words in prose — only
    explicit project references like 'TEST.uproject' or 'TEST 프로젝트' / 'project TEST'."""
    hits, places, by_folder = [], {}, set()
    known = h._catalog()
    if prefer is not None and all(str(p).casefold() != str(prefer).casefold() for p in known):
        known = known + [prefer]                       # a copy outside the scanned folders
    for p in known:
        for name in dict.fromkeys((p.parent.name, p.stem)):
            if len(name) < 4:
                continue
            esc = re.escape(name)
            if name.casefold() in _GENERIC_PROJECT_NAMES:
                pat = (
                    rf"(?<![A-Za-z0-9_]){esc}\.uproject\b"
                    rf"|(?<![A-Za-z0-9_]){esc}\s*(?:프로젝트|project)\b"
                    rf"|\b(?:project|프로젝트)\s*['\"`]?{esc}['\"`]?(?![A-Za-z0-9_])"
                )
                if not re.search(pat, text, re.IGNORECASE):
                    continue
            elif not re.search(rf"(?<![A-Za-z0-9_]){esc}(?![A-Za-z0-9_])", text, re.IGNORECASE):
                continue
            stem = p.stem.casefold()
            named = name.casefold() != stem            # "JRPGMainGame", not just "JRPG"
            if stem not in places:
                places[stem] = len(hits)
                hits.append(p)
            elif stem in by_folder and not named:
                break
            elif named and stem not in by_folder or (
                    named == (stem in by_folder) and prefer is not None and str(p).casefold() == str(prefer).casefold()):
                hits[places[stem]] = p
            if named:
                by_folder.add(stem)
            break
    return hits


def _same_name_others(project: Path) -> list[Path]:
    return [p for p in h._catalog() if p.stem.casefold() == project.stem.casefold()
            and str(p).casefold() != str(project).casefold()][:3]


def _generic_workspace_roots() -> set[str]:
    home = Path.home()
    roots = [
        home, home / "Desktop", home / "Documents", home / "Documents" / "Git",
        home / "Documents" / "Unreal Projects", home / "OneDrive",
        home / "OneDrive" / "Documents", home / "OneDrive" / "문서",
        home / "OneDrive" / "Desktop", home / "OneDrive" / "바탕 화면",
        h._hermes_home(),
    ]
    out = set()
    for r in roots:
        try:
            out.add(str(r.resolve()).casefold().rstrip("\\/"))
        except OSError:
            out.add(str(r).casefold().rstrip("\\/"))
    return out


_uproject_dir_cache: dict[str, tuple[float, Path | None]] = {}


def _is_non_unreal_engine_dir(folder: Path) -> bool:
    """True when *folder* (or one non-skipped direct subfolder) is a Unity or Godot project."""
    try:
        if (folder / "ProjectSettings" / "ProjectVersion.txt").is_file() or (folder / "project.godot").is_file():
            return True
        for i, child in enumerate(sorted(folder.iterdir())):
            if i >= 30:
                break
            if not child.is_dir() or child.name.startswith(".") or child.name.casefold() in _SKIP_DIRS:
                continue
            if (child / "ProjectSettings" / "ProjectVersion.txt").is_file() or (child / "project.godot").is_file():
                return True
    except OSError:
        pass
    return False


def _uproject_for_dir(folder: Path) -> Path | None:
    """Find a .uproject in *folder*, its nearest ancestor (never crossing generic roots), or 1-2 subfolders down."""
    generic = _generic_workspace_roots()
    try:
        cur = folder.expanduser().resolve()
    except OSError:
        return None
    if not cur.is_dir():
        return None
    cache_key = str(cur).casefold().rstrip("\\/")
    now = time.monotonic()
    hit_c = _uproject_dir_cache.get(cache_key)
    if hit_c is not None and now - hit_c[0] < 30.0:
        return hit_c[1]

    def _remember(val: Path | None) -> Path | None:
        if len(_uproject_dir_cache) > 64:
            _uproject_dir_cache.clear()
        _uproject_dir_cache[cache_key] = (now, val)
        return val

    start = cur
    for _ in range(5):
        key = str(cur).casefold().rstrip("\\/")
        if cur.parent == cur or key in generic:
            break
        hit = _project_in_dir(cur)
        if hit:
            return _remember(hit.resolve())
        cur = cur.parent
    # Subfolder Unreal repo layout (e.g. <Repo>/Game/MyGame.uproject) — only when not a generic root.
    # Bounded tightly (max 40 children, max 40 grandchildren, 0.2s budget) and skips Unity/Godot roots
    # so large non-Unreal workspaces (e.g. Unity Library/) can never slow down hooks.
    if cache_key not in generic:
        if (start / "ProjectSettings" / "ProjectVersion.txt").is_file() or (start / "project.godot").is_file():
            return _remember(None)
        found: list[Path] = []
        deadline = time.monotonic() + 0.2
        try:
            for ci, child in enumerate(sorted(start.iterdir())):
                if ci >= 40 or time.monotonic() > deadline:
                    break
                if not child.is_dir() or child.name.startswith(".") or child.name.casefold() in _SKIP_DIRS:
                    continue
                if (child / "ProjectSettings" / "ProjectVersion.txt").is_file() or (child / "project.godot").is_file():
                    continue
                hit = _project_in_dir(child)
                if hit:
                    found.append(hit.resolve())
                    if len(found) > 1:
                        return _remember(None)
                    continue
                for gi, grand in enumerate(sorted(child.iterdir())):
                    if gi >= 40 or time.monotonic() > deadline:
                        break
                    if not grand.is_dir() or grand.name.startswith(".") or grand.name.casefold() in _SKIP_DIRS:
                        continue
                    hit2 = _project_in_dir(grand)
                    if hit2:
                        found.append(hit2.resolve())
                        if len(found) > 1:
                            return _remember(None)
        except OSError:
            return _remember(None)
        if len(found) == 1:
            return _remember(found[0])
    return _remember(None)


def _session_workspace_dir(platform: str = "", task_id: str = "") -> Path | None:
    """Return the Hermes Desktop/CLI project folder bound to the current session, or None when the
    session is on a messaging platform or has no dedicated project folder."""
    if str(platform or "").strip().lower() not in h.LOCAL_PLATFORMS:
        return None
    raw = ""
    if h is not None and h._ctx is not None:
        try:
            raw = str(h._ctx.session_cwd() or "").strip()
        except Exception:
            raw = ""
    if not raw or raw in {".", "./", ".\\"}:
        return None
    try:
        p = Path(os.path.expanduser(raw)).resolve()
    except OSError:
        return None
    key = str(p).casefold().rstrip("\\/")
    if p.parent == p or key in _generic_workspace_roots():
        return None
    return p


def _workspace_context(platform: str = "", task_id: str = "") -> tuple[Path | None, Path | None]:
    """(bound Hermes project folder, .uproject inside it if it is an Unreal project)."""
    ws = _session_workspace_dir(platform, task_id)
    if ws is None:
        return None, None
    return ws, _uproject_for_dir(ws)


def detect_projects(
    text: str,
    *,
    session_project: Path | None = None,
    workspace_dir: Path | None = None,
    workspace_uproject: Path | None = None,
) -> tuple[list[Path], bool]:
    """(projects named in the user's prompt, whether the prompt needs Unreal tools).
    Strips attached file bodies and Hermes headers first.
    1. Explicit project paths win, then folder names, then project names; when only the project name
       matches and the session's folder holds a project of that name, it is that one.
    2. Inside an Unreal Hermes workspace, unrelated prompts (chat, translation, CS study, generic
       job/news queries) stay silent; code/project-lookup or Unreal code prompts automatically bind
       to that workspace's .uproject.
    3. Inside a non-Unreal Hermes workspace (e.g. Portfolio), never fall back to global activeProject.
    4. Outside a dedicated workspace (general chat / Discord), fall back to session_project or
       activeProject only when code signals or Unreal + code-lookup intent are present."""
    prompt = _user_prompt_only(text)
    if not prompt:
        return [], False
    code_signal = bool(_UE_CODE_SIGNAL.search(prompt))
    weak_signal = bool(_UE_WEAK_SIGNAL.search(prompt))
    code_intent = bool(_PROJECT_CODE_INTENT.search(prompt))
    any_ue = code_signal or weak_signal
    projects: list[Path] = []
    given = _projects_from_paths(prompt)
    for p in given:
        if all(str(p).casefold() != str(q).casefold() for q in projects):
            projects.append(p)
    # Inside a Unity/Godot workspace, do not match unrelated Unreal project names unless the user
    # explicitly mentions Unreal/UE signals (explicit .uproject paths above still work).
    in_other_engine = (
        workspace_dir is not None
        and workspace_uproject is None
        and _is_non_unreal_engine_dir(workspace_dir)
    )
    if not in_other_engine or any_ue:
        for p in _projects_by_name(prompt, has_ue_context=any_ue, prefer=workspace_uproject):
            # a path already says which copy of that project is meant
            if all(p.stem.casefold() != q.stem.casefold() for q in given) and all(
                    str(p).casefold() != str(q).casefold() for q in projects):
                projects.append(p)
    if projects:
        return projects[:2], True
    if workspace_uproject is not None:
        if code_signal:
            return [workspace_uproject], True
        if code_intent and (weak_signal or not _OTHER_LANG_PROMPT.search(prompt)):
            return [workspace_uproject], True
        return [], False
    if workspace_dir is not None:
        return [], False
    wants_project = code_signal or (weak_signal and code_intent)
    if wants_project:
        fallback = (session_project if (session_project and session_project.is_file()) else None) or h._active_project()
        if fallback:
            projects.append(fallback)
    return projects[:2], wants_project


# ---- project facts (lite mode, and projects the index cannot cover) -----------------------------
def _engine_dir(association: str) -> Path | None:
    assoc = (association or "").strip()
    if not assoc:
        return None
    candidates: list[str] = []
    program_data = os.environ.get("PROGRAMDATA") or os.environ.get("ALLUSERSPROFILE")
    if re.fullmatch(r"\d+\.\d+", assoc) and program_data:
        dat = Path(program_data) / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"
        data = h._read_json_cached(dat)
        for e in (data or {}).get("InstallationList") or []:
            if isinstance(e, dict) and str(e.get("AppName") or "") == f"UE_{assoc}":
                candidates.append(str(e.get("InstallLocation") or ""))
    if os.name == "nt":
        try:
            import winreg
            if assoc.startswith("{"):
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Epic Games\Unreal Engine\Builds") as k:
                    candidates.append(str(winreg.QueryValueEx(k, assoc)[0]))
            else:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\EpicGames\Unreal Engine\{assoc}") as k:
                    candidates.append(str(winreg.QueryValueEx(k, "InstalledDirectory")[0]))
        except OSError:
            pass
    for c in candidates:
        if c and (Path(c) / "Engine" / "Source").is_dir():
            return Path(c)
    return None


def _installed_engines() -> list[tuple[str, Path]]:
    """Installed Unreal engines with Engine/Source on this PC as [(version, path)], newest first."""
    found: dict[str, Path] = {}
    program_data = os.environ.get("PROGRAMDATA") or os.environ.get("ALLUSERSPROFILE")
    if program_data:
        dat = Path(program_data) / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"
        data = h._read_json_cached(dat)
        for e in (data or {}).get("InstallationList") or []:
            if not isinstance(e, dict):
                continue
            app = str(e.get("AppName") or "")
            loc = str(e.get("InstallLocation") or "")
            m = re.fullmatch(r"UE_(\d+\.\d+)", app)
            if m and loc and (Path(loc) / "Engine" / "Source").is_dir():
                found.setdefault(m.group(1), Path(loc))
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine") as root:
                i = 0
                while True:
                    try:
                        ver = winreg.EnumKey(root, i)
                        i += 1
                    except OSError:
                        break
                    if not re.fullmatch(r"\d+\.\d+", ver) or ver in found:
                        continue
                    try:
                        with winreg.OpenKey(root, ver) as k:
                            loc = str(winreg.QueryValueEx(k, "InstalledDirectory")[0])
                        if loc and (Path(loc) / "Engine" / "Source").is_dir():
                            found[ver] = Path(loc)
                    except OSError:
                        continue
        except OSError:
            pass

    def ver_key(v: str) -> tuple[int, int]:
        parts = v.split(".")
        return int(parts[0]), int(parts[1])

    return sorted(found.items(), key=lambda kv: ver_key(kv[0]), reverse=True)


def _closest_installed_engine(association: str) -> tuple[str, Path] | None:
    """When the project's exact EngineAssociation is not installed, return the closest installed UE (version, path)."""
    engines = h._installed_engines()
    if not engines:
        return None
    m = re.fullmatch(r"(\d+)\.(\d+)", (association or "").strip())
    if not m:
        return engines[0]
    want = int(m.group(1)) * 100 + int(m.group(2))

    def dist(item: tuple[str, Path]) -> tuple[int, int, int]:
        maj, minor = (int(x) for x in item[0].split("."))
        val = maj * 100 + minor
        # Prefer same major version, smallest distance, newer over older on ties
        return (0 if maj == int(m.group(1)) else 1, abs(val - want), -val)

    return min(engines, key=dist)


def project_facts(project: Path) -> dict:
    folder = project.parent
    try:
        data = json.loads(project.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    assoc = str(data.get("EngineAssociation") or "")
    modules = [f"{m.get('Name')}({m.get('Type') or '?'})" for m in data.get("Modules") or []
               if isinstance(m, dict) and m.get("Name")]
    source = folder / "Source"
    try:
        built = [p.parent.name for p in sorted(source.glob("*/*.Build.cs"))]
    except OSError:
        built = []
    for name in built:
        if all(not m.startswith(name + "(") for m in modules):
            modules.append(name)
    try:
        uplugins = sorted({p.stem for p in (folder / "Plugins").glob("*/*.uplugin")}
                          | {p.stem for p in (folder / "Plugins").glob("*/*/*.uplugin")})
    except OSError:
        uplugins = []
    enabled = [str(p.get("Name")) for p in data.get("Plugins") or []
               if isinstance(p, dict) and p.get("Enabled") and p.get("Name")]
    engine = _engine_dir(assoc)
    fallback_engine = None if engine else _closest_installed_engine(assoc)
    return {
        "name": project.stem, "uproject": str(project), "folder": str(folder),
        "engineAssociation": assoc, "engineDir": str(engine) if engine else None,
        "fallbackEngineVersion": fallback_engine[0] if fallback_engine else None,
        "fallbackEngineDir": str(fallback_engine[1]) if fallback_engine else None,
        "source": str(source) if source.is_dir() else None, "modules": modules[:10],
        "config": str(folder / "Config") if (folder / "Config").is_dir() else None,
        "projectPlugins": uplugins[:10], "enabledPlugins": enabled[:10],
        "content": (folder / "Content").is_dir(),
    }


def _facts_text(project: Path) -> str:
    f = project_facts(project)
    assoc = f["engineAssociation"]
    engine = (f"UE {assoc}" if re.fullmatch(r"\d+\.\d+", assoc) else
              h._t("facts.src_engine", assoc=assoc) if assoc else h._t("facts.no_version"))
    lines = [f"- .uproject: {f['uproject']} ({engine})"]
    if f["engineDir"]:
        lines.append(h._t("facts.engine_dir", path=Path(f["engineDir"]) / "Engine" / "Source"))
    elif f.get("fallbackEngineDir"):
        lines.append(h._t("facts.fallback_engine", path=Path(f["fallbackEngineDir"]) / "Engine" / "Source",
                          fb_ver=f["fallbackEngineVersion"], assoc=assoc or "?"))
    lines.append(h._t("facts.code", src=f["source"], mods=", ".join(f["modules"]) or "?") if f["source"] else
                 h._t("facts.no_source"))
    if f["config"]:
        lines.append(h._t("facts.config", cfg=f["config"]))
    if f["projectPlugins"]:
        lines.append(h._t("facts.proj_plugins", path=Path(f["folder"]) / "Plugins", plugins=", ".join(f["projectPlugins"])))
    if f["enabledPlugins"]:
        lines.append(h._t("facts.enabled_plugins", plugins=", ".join(f["enabledPlugins"])))
    if f["content"]:
        lines.append(h._t("facts.content"))
    return "\n".join(lines)


def _note_lite(project: Path) -> str:
    others = _same_name_others(project)
    also = h._t("lite.others", others="; ".join(str(p.parent) for p in others)) if others else ""
    return h._t("lite.note", stem=project.stem, facts=_facts_text(project), also=also)


def _note_lite_again(project: Path) -> str:
    return h._t("lite.again", stem=project.stem, parent=project.parent)


def _note_no_project() -> str:
    found = sorted(h._catalog(), key=lambda p: p.stem.casefold())
    if 0 < len(found) <= 6:
        listing = "; ".join(f"{p.stem} ({p})" for p in found)
        return h._t("lite.no_proj_list", listing=listing)
    return h._t("lite.no_proj")

