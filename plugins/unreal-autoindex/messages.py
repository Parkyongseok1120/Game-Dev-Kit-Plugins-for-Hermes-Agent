"""Bilingual (ko/en) message catalog and language resolution for unreal-autoindex."""
from __future__ import annotations

import ctypes
import locale
import os
from pathlib import Path

_ctx = None


def bind_ctx(ctx) -> None:
    global _ctx
    _ctx = ctx


def _detect_os_lang() -> str:
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = (os.environ.get(env_key) or "").strip().lower()
        if val:
            if val.startswith("ko") or "korean" in val:
                return "ko"
            if val not in ("c", "posix", "c.utf-8", "c.utf8"):
                return "en"
    if os.name == "nt":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return "ko" if (lang_id & 0x3FF) == 0x12 else "en"
        except Exception:
            pass
    try:
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("ko") or "korean" in loc:
            return "ko"
    except Exception:
        pass
    return "en"


def _installed_lang() -> str | None:
    here = Path(__file__).resolve().parent
    for cand in (here / "installed_lang", here.parent / "dev-kit" / "installed_lang"):
        try:
            word = cand.read_text(encoding="utf-8-sig").strip().lower()
            if word in ("ko", "en"):
                return word
        except OSError:
            continue
    return None


def resolve_lang(ctx=None) -> str:
    for env_key in ("UNREAL_AUTOINDEX_LANG", "DEVKIT_LANG", "HERMES_PLUGINS_LANG"):
        v = (os.environ.get(env_key) or "").strip().lower()
        if v in ("ko", "en"):
            return v
    c = ctx if ctx is not None else _ctx
    if c is not None and hasattr(c, "get_config"):
        try:
            v = str(c.get_config("lang", "") or "").strip().lower()
            if v in ("ko", "en"):
                return v
        except Exception:
            pass
    return _installed_lang() or _detect_os_lang()


M: dict[str, tuple[str, str]] = {
    # ---- setup / remove
    "setup.no_hermes_cfg": (
        "Hermes 설정 모듈을 불러오지 못했습니다({err}). Hermes 안에서 실행해야 합니다.",
        "Could not import Hermes config module ({err}). Run this inside Hermes.",
    ),
    "setup.user_entry": (
        "config.yaml에 사용자가 만든 unreal-rag 설정이 있어 바꾸지 않았습니다.",
        "config.yaml has a user-configured unreal-rag entry; left untouched.",
    ),
    "setup.save_failed": (
        "config.yaml 저장 실패: {err}",
        "Failed to save config.yaml: {err}",
    ),
    "setup.read_failed": (
        "config.yaml을 읽지 못했습니다: {err}",
        "Could not read config.yaml: {err}",
    ),
    "setup.external_ok": (
        "이미 설치된 언리얼 MCP(unreal-rag)를 그대로 씁니다. 설정은 바꾸지 않았습니다.",
        "Using the existing user-configured unreal-rag MCP entry; config left unchanged.",
    ),
    "setup.external_broken": (
        "config.yaml에 사용자가 만든 unreal-rag 설정이 있는데 쓸 수 없는 상태입니다. "
        "직접 고치거나 지우면 이 플러그인이 내장본으로 설정합니다. 설정은 바꾸지 않았습니다.",
        "config.yaml contains a user-configured unreal-rag entry that is not usable. "
        "Fix or remove it to let this plugin register the bundled server; config left unchanged.",
    ),
    "setup.bundle_missing": (
        "플러그인 안에 언리얼 도구가 없습니다: {path}",
        "Bundled Unreal search server is missing: {path}",
    ),
    "setup.python_missing": (
        "Hermes 내장 Python을 찾지 못했습니다.",
        "Could not locate Hermes' Python interpreter.",
    ),
    "setup.no_engine": (
        "이 PC에서 인덱싱할 수 있는 언리얼 엔진(Engine\\Source 포함 설치본)을 찾지 못했습니다. "
        "언리얼 대화는 파일 도구로 동작합니다(lite).",
        "No indexable Unreal Engine install (with Engine/Source) was found on this PC. "
        "Unreal chats will run in lite mode using standard file tools.",
    ),
    "job.engine_what": (
        "UE {ver} 엔진 인덱스 만들기",
        "UE {ver} engine index build",
    ),
    "job.project_what": (
        "'{name}' 프로젝트 인덱싱",
        "'{name}' project indexing",
    ),
    "remove.none": (
        "등록된 내장 서버 없음 (config.yaml에 unreal-rag 설정이 없습니다).",
        "No bundled server registered (config.yaml has no unreal-rag entry).",
    ),
    "remove.external": (
        "config.yaml의 unreal-rag는 사용자 설치본이라 그대로 둡니다.",
        "config.yaml's unreal-rag entry is user-managed; left untouched.",
    ),
    "remove.done": (
        "내장 언리얼 검색 서버(unreal-rag)를 config.yaml에서 지웠습니다.",
        "Removed bundled Unreal search server (unreal-rag) from config.yaml.",
    ),
    # ---- lite facts & notes
    "facts.src_engine": (
        "소스 빌드 엔진 {assoc}",
        "source-built engine {assoc}",
    ),
    "facts.no_version": (
        "엔진 버전 미지정",
        "engine version unspecified",
    ),
    "facts.engine_dir": (
        "- 설치된 엔진: {path} (엔진 헤더, 읽기만)",
        "- Installed engine: {path} (engine headers, read-only)",
    ),
    "facts.fallback_engine": (
        "- 참고용 설치 엔진: {path} (UE {fb_ver} — 프로젝트의 UE {assoc} 미설치로 가장 가까운 설치본, 버전 차이를 밝혀 참고)",
        "- Reference installed engine: {path} (UE {fb_ver} — closest installed engine because UE {assoc} is not installed; note the version gap)",
    ),
    "facts.code": (
        "- 코드: {src} (모듈: {mods})",
        "- Code: {src} (modules: {mods})",
    ),
    "facts.no_source": (
        "- 코드: Source 폴더 없음(블루프린트 전용 프로젝트일 수 있다)",
        "- Code: no Source folder (may be Blueprint-only)",
    ),
    "facts.config": (
        "- 설정: {cfg} (DefaultEngine.ini, DefaultGame.ini 등)",
        "- Config: {cfg} (DefaultEngine.ini, DefaultGame.ini, etc.)",
    ),
    "facts.proj_plugins": (
        "- 프로젝트 플러그인: {path} ({plugins})",
        "- Project plugins: {path} ({plugins})",
    ),
    "facts.enabled_plugins": (
        "- .uproject에서 켠 플러그인: {plugins}",
        "- Enabled plugins in .uproject: {plugins}",
    ),
    "facts.content": (
        "- Content의 .uasset/.umap은 바이너리라 내용을 직접 읽을 수 없다",
        "- Content .uasset/.umap files are binary and cannot be read as text directly",
    ),
    "lite.others": (
        "\n- 같은 이름의 다른 폴더도 있다: {others} (사용자가 다른 쪽을 말하는 것 같으면 확인하라)",
        "\n- Other copies with the same name exist: {others} (confirm if the user meant another one)",
    ),
    "lite.note": (
        "[unreal-autoindex] 언리얼 프로젝트 '{stem}' (이 PC에는 언리얼 검색 인덱스가 없다):\n"
        "{facts}{also}\n"
        "코드는 search_files로 위 폴더 안에서 클래스·함수 이름을 찾고 read_file로 읽어라. 홈 폴더나 드라이브 전체를 뒤지지 마라.",
        "[unreal-autoindex] Unreal project '{stem}' (no Unreal search index on this PC):\n"
        "{facts}{also}\n"
        "Search classes/functions inside this folder with search_files and inspect with read_file. Do not crawl the home directory or whole drive.",
    ),
    "lite.again": (
        "[unreal-autoindex] '{stem}' 프로젝트 폴더: {parent} — 이 안에서 search_files/read_file로 찾아라.",
        "[unreal-autoindex] '{stem}' project folder: {parent} — search inside it with search_files/read_file.",
    ),
    "lite.no_proj_list": (
        "[unreal-autoindex] 특정 프로젝트 질문인데 어느 것인지 모르면 이 PC의 프로젝트 중에서 고르거나 사용자에게 물어라(홈 폴더 전체 검색 금지): {listing}",
        "[unreal-autoindex] If the question is about a specific project and it is ambiguous, pick from these local projects or ask the user (do not scan home): {listing}",
    ),
    "lite.no_proj": (
        "[unreal-autoindex] 특정 프로젝트 질문인데 어느 것인지 모르면 사용자에게 .uproject 경로나 프로젝트 이름을 물어라. 홈 폴더나 드라이브 전체를 검색하지 마라.",
        "[unreal-autoindex] If the question is about a specific project and it is ambiguous, ask the user for the .uproject path or project name. Do not crawl the home folder or drive.",
    ),
    # ---- ETA & build-all
    "eta.project": (" (지난번 약 {m}분)", " (last run ~{m}m)"),
    "eta.engine": (", 지난번 약 {m}분", ", last run ~{m}m"),
    "build.all_done": ("모든 엔진에 인덱스가 이미 있습니다.", "All detected engines already have indexes."),
    "build.busy": ("UE {ver} 엔진 인덱스를 이미 만드는 중입니다.", "UE {ver} engine index build is already running."),
    "build.skipped": (
        "이 엔진을 쓰는 프로젝트를 아직 못 찾아 지금은 건너뜁니다: UE {vers} (그 엔진 프로젝트를 처음 물어볼 때 만듭니다)",
        "Skipped engines with no local project found yet: UE {vers} (will build on first question for a project using them)",
    ),
    "build.start_err": ("시작 실패: {err}", "Failed to start: {err}"),
    "build.no_mcp": ("언리얼 MCP 설정이 아직 없습니다.", "Unreal MCP is not configured yet."),
    # ---- model notes (full mode)
    "hint.active": (
        "unreal_rag_search / unreal_symbol_lookup(top_k ≤ 3)는 기본값(활성 프로젝트)으로 쓰면 된다",
        "Use unreal_rag_search / unreal_symbol_lookup (top_k <= 3) with default active project",
    ),
    "hint.non_active": (
        "이 프로젝트는 활성 프로젝트가 아니므로 unreal_rag_search / unreal_symbol_lookup(top_k ≤ 3)에 project=\"{project}\" 를 꼭 넣어라",
        "This is not the active project, so pass project=\"{project}\" to unreal_rag_search / unreal_symbol_lookup (top_k <= 3)",
    ),
    "note.fresh": (
        "[unreal-autoindex] 언리얼 프로젝트 '{stem}' 인덱스는 최신이다. 인덱스/인덱싱 이야기는 꺼내지 말고 바로 답하라. {hint}.",
        "[unreal-autoindex] Index for Unreal project '{stem}' is up to date. Do not mention indexing; answer directly. {hint}.",
    ),
    "note.no_tool": (
        "이 대화에 없는 도구라는 오류가 나오면 다시 부르지 말고 search_files/read_file로 파일을 직접 읽어 답한다",
        "If the tool is unavailable in this session, do not retry it; inspect files directly with search_files/read_file",
    ),
    "note.started": (
        "[unreal-autoindex] 언리얼 프로젝트 '{stem}' ({project})의 검색 인덱스가 {why} 방금 이 "
        "프로젝트 소스만 백그라운드로 인덱싱하기 시작했다(엔진 인덱스 유지, 에디터 실행 없음). 반드시 이 순서로 하라:\n"
        "1) 답변 맨 첫 줄에 이렇게 알린다: \"🔧 '{stem}' 프로젝트 인덱스가 {why} 백그라운드에서 새로 만드는 중입니다{eta}.\" 기다렸다가 답하겠다는 말은 아직 하지 않는다.\n"
        "2) 그다음 기다린다: tool_call로 {wait_call} 을 호출한다(tool_describe 불필요). 결과가 running이면 "
        "진행 상황(progress, 경과 초)을 한 줄로 알리고 다시 호출한다. 한 번에 최대 2분씩 기다린다. {no_tool}.\n"
        "3) done이면 원래 질문에 답한다. {hint}. failed면 이유를 한 줄로 알리고 파일을 직접 읽어 답한다.",
        "[unreal-autoindex] Search index for '{stem}' ({project}) is {why}, so a background refresh of this project's source "
        "just started (engine index kept, no Unreal Editor launched). Follow this order:\n"
        "1) Start your reply with: \"🔧 Refreshing the '{stem}' project index in the background ({why}){eta}.\"\n"
        "2) Wait by calling {wait_call} via tool_call (no tool_describe needed). If still running, report progress and call wait again (up to 2 min each). {no_tool}.\n"
        "3) When done, answer the question. {hint}. If failed, state the error briefly and inspect files directly.",
    ),
    "note.running": (
        "[unreal-autoindex] '{name}' 인덱싱이 아직 진행 중이다({el}초 경과, {prog}). 프로젝트 검색 결과가 불완전할 수 있으니, "
        "프로젝트 코드를 검색해야 하면 먼저 tool_call로 {wait_call} 을 호출해 기다려라. {no_tool}.",
        "[unreal-autoindex] Indexing for '{name}' is still running ({el}s elapsed, {prog}). Results may be incomplete; "
        "call {wait_call} first if you need project search. {no_tool}.",
    ),
    "note.engine_started": (
        "[unreal-autoindex] '{stem}'은 UE {ver} 프로젝트인데 이 PC에 UE {ver}용 언리얼 검색 자료가 아직 없어서 "
        "방금 백그라운드로 만들기 시작했다(설치된 엔진은 읽기만 한다, 처음 한 번만 몇 분{eta}). 이번 답은 기다리지 말고:\n"
        "1) 답변 첫 줄에 이렇게 알린다: \"🔧 UE {ver} 엔진 검색 자료를 처음 만드는 중이에요(몇 분). 이번 답은 프로젝트 파일을 직접 읽어서 할게요.\"\n"
        "2) 언리얼 검색 도구는 아직 이 프로젝트에 쓰지 말고, 아래 폴더 안에서 search_files/read_file로 찾아 바로 답한다:\n{facts}",
        "[unreal-autoindex] '{stem}' uses UE {ver}, which has no local search index yet; a one-time background engine index build "
        "just started (read-only on engine install, a few minutes{eta}). Do not wait for this turn:\n"
        "1) Start your reply with: \"🔧 Building the initial UE {ver} engine search index in the background (a few minutes). Answering this turn directly from project files.\"\n"
        "2) Answer using search_files/read_file inside:\n{facts}",
    ),
    "note.engine_who": (" ('{name}' 요청으로)", " (triggered by '{name}')"),
    "note.engine_other": ("다른 요청", "another request"),
    "note.engine_running": (
        "[unreal-autoindex] UE {ver} 엔진 검색 자료를 아직 만드는 중이다{who}({el}초 경과, {prog}). "
        "'{stem}' 질문은 끝날 때까지 언리얼 검색 도구 대신 {parent} 안에서 search_files/read_file로 답하라.",
        "[unreal-autoindex] UE {ver} engine search index is still building{who} ({el}s elapsed, {prog}). "
        "Until it finishes, answer questions about '{stem}' using search_files/read_file under {parent}.",
    ),
    "note.engine_done": (
        "[unreal-autoindex] UE {ver} 엔진 검색 자료가 완성됐다({el}초). 아직 알리지 않았다면 사용자에게 한 줄로 알려라. "
        "이제 '{name}' 프로젝트도 언리얼 검색 도구로 찾을 수 있다(project에 .uproject 전체 경로).",
        "[unreal-autoindex] UE {ver} engine search index is ready ({el}s). Mention this in one line if not yet reported. "
        "You can now query '{name}' with the Unreal search tools (pass the full .uproject path as project).",
    ),
    "note.engine_this": ("이 엔진의", "this engine's"),
    "note.engine_failed": (
        "[unreal-autoindex] UE {ver} 엔진 검색 자료 만들기가 실패했다: {err}. 사용자에게 한 줄로 알리고, 프로젝트 파일을 직접 읽어 답하라.",
        "[unreal-autoindex] UE {ver} engine index build failed: {err}. Report briefly and read project files directly.",
    ),
    "note.proj_done": (
        "[unreal-autoindex] '{name}' 인덱싱이 끝났다({el}초). 아직 사용자에게 알리지 않았다면 한 줄로 완료를 알려라.",
        "[unreal-autoindex] Indexing for '{name}' finished ({el}s). Mention completion in one line if not yet reported.",
    ),
    "note.proj_failed": (
        "[unreal-autoindex] '{name}' 인덱싱이 실패했다: {err}. 사용자에게 한 줄로 알리고, 프로젝트 파일을 직접 읽어 답하라.",
        "[unreal-autoindex] Indexing for '{name}' failed: {err}. Report briefly and read project files directly.",
    ),
    "note.unsup_missing": (
        "이 PC에 UE {ver} 엔진(Engine\\Source가 있는 설치본)이 없어서 이 프로젝트용 언리얼 검색 자료를 만들 수 없다(엔진을 설치하면 다음부터 자동으로 만든다)",
        "UE {ver} (with Engine/Source) is not installed on this PC, so a search index cannot be built for it yet (installing it enables automatic indexing)",
    ),
    "note.unsup_other": (
        "이 프로젝트는 언리얼 검색 자료로 다룰 수 없다({reason})",
        "this project cannot be indexed ({reason})",
    ),
    "note.unsup_fallback": (
        " 단, 엔진 클래스·함수 확인이 필요하면 설치된 UE {near} 헤더 기준으로 "
        "unreal_symbol_lookup(sourceMode=\"engine_local\")을 참고하되 버전 차이(프로젝트 UE {ver} vs 참고 UE {near})를 함께 밝혀라({no_tool}).",
        " For engine symbol lookups, you may reference installed UE {near} headers via "
        "unreal_symbol_lookup(sourceMode=\"engine_local\"), noting the version difference (project UE {ver} vs UE {near}) ({no_tool}).",
    ),
    "note.unsupported": (
        "[unreal-autoindex] '{stem}'(UE {ver}): {why}. 프로젝트 코드는 아래 폴더의 파일을 직접 읽어 답하라.{fallback}\n{facts}",
        "[unreal-autoindex] '{stem}' (UE {ver}): {why}. Read project files directly below.{fallback}\n{facts}",
    ),
    "why.missing": ("아직 없어서", "missing"),
    "why.changed": ("오래돼서(소스가 바뀜)", "stale (source changed)"),
    "why.unknown": ("언제 만든 것인지 확인할 수 없어서", "out of date (unknown provenance)"),
    "why.default": ("오래돼서", "out of date"),
    # ---- guides & symbol hint
    "guide.agent": (
        "mcp__unreal_agent__read_symbol {{path(절대 경로), symbol, view?: body|declaration|member}} = 파일에서 함수 본문 읽기. ",
        "mcp__unreal_agent__read_symbol {{path (absolute), symbol, view?: body|declaration|member}} = read function body. ",
    ),
    "guide.no_agent": ("파일 본문은 read_file로 읽는다. ", "Read file bodies with read_file. "),
    "guide.full": (
        "[unreal-tools] 언리얼 도구는 tool_describe 없이 tool_call로 바로 부른다. "
        "mcp__unreal_rag__unreal_rag_search {{query, project?, scope?: engine|project|mixed}} = 엔진/프로젝트 코드 검색; "
        "mcp__unreal_rag__unreal_symbol_lookup {{query(클래스·함수 이름), top_k ≤ 3, project?, "
        "owner+sourceMode:\"engine_local\" = 설치된 엔진 헤더 직접 읽기}} = 선언 찾기; "
        "{agent}"
        "project에는 .uproject 전체 경로를 쓴다(이름을 쓰면 자동으로 바뀐다). 결과가 잘리면 같은 호출을 "
        "detailLevel:\"large\"로 다시 한다. 인덱스 결과보다 파일을 직접 읽은 내용이 우선이다. {no_tool}.",
        "[unreal-tools] Call Unreal tools directly via tool_call without tool_describe. "
        "mcp__unreal_rag__unreal_rag_search {{query, project?, scope?: engine|project|mixed}} = engine/project code search; "
        "mcp__unreal_rag__unreal_symbol_lookup {{query (class/function), top_k <= 3, project?, "
        "owner+sourceMode:\"engine_local\" = read installed engine headers}} = find declarations; "
        "{agent}"
        "Pass the full .uproject path as project (names are resolved automatically). If truncated, retry with "
        "detailLevel:\"large\". Direct file reads always override index results. {no_tool}.",
    ),
    "guide.lite": (
        "[unreal-tools] 이 PC에는 언리얼 검색 도구(MCP)가 없다. 프로젝트 코드는 search_files(path=프로젝트 폴더 또는 "
        "Source 폴더, pattern=클래스·함수 이름)로 찾고 read_file로 읽는다. 엔진 API는 위에 '설치된 엔진' 폴더가 있으면 그 "
        "Engine\\Source에서 찾고, 없으면 일반 지식으로 답하되 확실하지 않은 부분은 그렇다고 말한다.",
        "[unreal-tools] No Unreal MCP search server is installed on this PC. Search project code with search_files "
        "(inside the project or Source folder) and read with read_file. For engine APIs, inspect the installed Engine/Source "
        "folder listed above if available; otherwise state any uncertainty clearly.",
    ),
    "guide.discord": (
        "[unreal-tools] Discord는 메시지가 2000자씩 끊긴다: 코드는 핵심 몇 줄만 인용하고 위치는 경로:줄번호로 적어라.",
        "[unreal-tools] Discord splits messages at 2000 chars: quote only key lines and cite locations as path:line.",
    ),
    "guide.guest": (
        "[unreal-tools] 이 사용자는 일반 유저라 언리얼 프로젝트 검색 도구를 쓸 수 없다. 특정 프로젝트 코드를 "
        "봐야 하는 질문이면 '프로젝트 코드 검색은 관리자만 쓸 수 있어요'라고 한 줄 안내하고 일반 지식으로만 답하라.",
        "[unreal-tools] This user is not an admin and cannot use Unreal project search tools. If the question requires "
        "reading private project code, explain that project search is admin-only and answer with general knowledge.",
    ),
    "guide.symbol": (
        "[unreal-tools] 엔진 클래스의 선언 위치는 파일 검색 대신 이 호출 한 번으로 찾는다: tool_call {calls}. "
        "resolved로 나온 파일과 줄은 설치된 UE {ver} 헤더에서 방금 읽은 것이니 다시 확인하지 말고 답하라. "
        "not_found이거나 프로젝트의 클래스이거나 이 대화에 없는 도구라는 오류가 나오면 파일 검색으로 찾는다.",
        "[unreal-tools] Look up engine declarations in one call instead of grepping: tool_call {calls}. "
        "Files and lines under `resolved` were read live from installed UE {ver} headers—answer directly. "
        "Fall back to file search if not_found, project-defined, or tool unavailable.",
    ),
    # ---- tool responses
    "tool.lite_msg": (
        "이 PC에는 언리얼 MCP(검색 인덱스)가 설치되지 않아 인덱싱은 할 수 없다. 기다릴 것 없이 파일 도구(search_files, read_file)로 프로젝트 폴더 안에서 진행하라.",
        "No Unreal MCP search index is installed on this PC. Proceed immediately with search_files and read_file inside the project folder.",
    ),
    "tool.admin_only": (
        "unreal_project_index는 관리자 대화에서만 쓸 수 있습니다.",
        "unreal_project_index is restricted to admin sessions.",
    ),
    "tool.no_project": (
        "프로젝트(.uproject)를 찾지 못했습니다. 경로를 정확히 주세요.",
        "Could not locate the .uproject file. Please provide the exact path.",
    ),
    "tool.fresh": (
        "이미 최신이라 인덱싱할 필요가 없습니다.",
        "Index is already up to date; no refresh needed.",
    ),
    "tool.engine_next": (
        "엔진 검색 자료는 처음 한 번 몇 분 걸린다. 기다리지 말고 사용자에게 한 줄로 알린 뒤 프로젝트 파일을 직접 읽어 답하라.",
        "Initial engine indexing takes a few minutes. Do not wait; inform the user in one line and answer from project files directly.",
    ),
    "tool.wait_done": (
        "인덱싱 완료. 사용자에게 한 줄로 알리고 원래 질문에 답하라.",
        "Indexing complete. Inform the user briefly and answer the question.",
    ),
    "tool.wait_running": (
        "아직 진행 중: 진행 상황(progress, elapsedSec)을 사용자에게 한 줄로 알리고 같은 wait를 다시 호출하라.",
        "Still running: report progress and elapsedSec briefly, then call wait again.",
    ),
    "tool.wait_failed": (
        "실패 이유를 알리고 파일을 직접 읽어 답하라.",
        "Report the failure reason and inspect files directly.",
    ),
    # ---- transform_tool_result error hints
    "err.transport_budget": (
        "[unreal-tools] 결과 크기 한도에 걸렸다. 같은 호출을 detailLevel:\"large\"(top_k ≤ 3)로 다시 하라.",
        "[unreal-tools] Response hit the transport budget. Retry the same call with detailLevel:\"large\" (top_k <= 3).",
    ),
    "err.selector_not_found": (
        "[unreal-tools] 이 이름으로 인덱스된 프로젝트가 없다. project에 .uproject 전체 경로를 넣어 다시 검색하고, 그래도 없으면 "
        "tool_call로 unreal_project_index {\"action\": \"start\", \"project\": \"<.uproject 경로>\"} 로 인덱싱하라. 그 도구가 이 대화에 없으면 파일을 직접 읽어 답하라.",
        "[unreal-tools] No indexed project matches this name. Retry with the full .uproject path as project, or start indexing via "
        "unreal_project_index {\"action\": \"start\", \"project\": \"<.uproject path>\"}. If unavailable, read files directly.",
    ),
    "err.match_unavailable": (
        "[unreal-tools] 이 프로젝트의 인덱스 검색 결과가 0건이다(인덱스가 없거나 오래됐을 수 있다). "
        "tool_call로 unreal_project_index {\"action\": \"status\", \"project\": \"<경로>\"} 로 확인하고, 그동안은 파일을 직접 읽어 답하라.",
        "[unreal-tools] Project index returned 0 matches (may be missing or stale). Check with "
        "unreal_project_index {\"action\": \"status\", \"project\": \"<path>\"} and read files directly in the meantime.",
    ),
    "err.engine_mismatch": (
        "[unreal-tools] 이 프로젝트 엔진용 검색 자료가 아직 없다. 그 엔진이 설치돼 있으면 "
        "tool_call로 unreal_project_index {\"action\": \"start\", \"project\": \"<.uproject 경로>\"} 로 만들 수 있다(처음 한 번 몇 분). 그동안은 파일을 직접 읽어 답하라.",
        "[unreal-tools] No search index exists for this project's engine version yet. If installed, build it with "
        "unreal_project_index {\"action\": \"start\", \"project\": \"<.uproject path>\"} (a few minutes once) and read files directly meanwhile.",
    ),
    "err.refresh_busy": (
        "[unreal-tools] 다른 인덱싱이 진행 중이다. 잠시 뒤 다시 시도하라.",
        "[unreal-tools] Another indexing job is currently running. Retry shortly.",
    ),
    # ---- CLI
    "cli.help": ("언리얼 검색 서버 설정·상태 (unreal-autoindex)", "Unreal search server setup and status (unreal-autoindex)"),
    "cli.setup.help": ("플러그인에 든 언리얼 검색 서버를 이 PC의 Hermes에 등록 (설치 프로그램용)", "Register the bundled Unreal search server with Hermes"),
    "cli.build_all.help": ("감지한 엔진 중 인덱스가 없는 것을 지금 백그라운드로 전부 만들기 시작", "Build missing indexes for all detected engines in the background"),
    "cli.engine_root.help": ("자동으로 못 찾는 엔진 폴더(UE_5.x 같은, Engine 폴더의 상위). 여러 번 쓸 수 있고 설정에 저장됨", "Extra Unreal Engine install root (repeatable, saved to settings)"),
    "cli.status.help": ("언리얼 검색 설정, 감지한 엔진, 인덱스, 진행 중인 작업 보기", "Show Unreal search config, detected engines, indexes, and running jobs"),
    "cli.build.help": ("인덱스가 없는 엔진을 지금 백그라운드로 전부 만들기", "Build missing indexes for all detected engines in the background"),
    "cli.remove.help": ("플러그인이 등록한 언리얼 검색 서버를 config.yaml에서 지우기 (사용자 설정·인덱스·plugin-data 유지)", "Remove the plugin-managed unreal-rag entry from config.yaml (preserves user config and indexes)"),
    "cli.eng.present": ("인덱스 있음", "indexed"),
    "cli.eng.running": ("인덱스 만드는 중 ({prog})", "building ({prog})"),
    "cli.eng.queued": ("대기 중", "queued"),
    "cli.eng.failed": ("실패: {err}", "failed: {err}"),
    "cli.eng.skipped": ("인덱스 없음 (이 엔진을 쓰는 프로젝트를 못 찾음, 그 프로젝트를 처음 물어볼 때 만듦)", "no index yet (no project found for this engine; will build on first query)"),
    "cli.eng.none": ("인덱스 없음 (첫 언리얼 대화 때 자동으로 만듦)", "no index yet (built automatically on first Unreal chat)"),
    "cli.backup": ("config.yaml 백업: {path}", "config.yaml backup: {path}"),
    "cli.no_jobs": ("진행 중인 백그라운드 인덱싱 없음.", "No background indexing jobs running."),
    "cli.job_cleaned": ("백그라운드 인덱싱 기록 정리: {what} (이미 끝난 프로세스)", "Cleaned stale job record: {what} (process already exited)"),
    "cli.job_stopped": ("백그라운드 인덱싱을 멈췄습니다: {what} (pid {pid}). 만들던 임시 자료는 버려지고 기존 인덱스는 그대로입니다.", "Stopped background indexing: {what} (pid {pid}). Temporary build files discarded; existing index preserved."),
    "cli.job_stop_fail": ("백그라운드 인덱싱을 멈추지 못했습니다: {what} (pid {pid}).", "Could not stop background indexing: {what} (pid {pid})."),
    "cli.kept_data": ("인덱스({root})와 plugin-data\\unreal-autoindex 폴더는 지우지 않았습니다.", "Indexes ({root}) and plugin-data/unreal-autoindex were preserved."),
    "cli.disconnect_soon": ("실행 중인 Hermes는 1분 안에 이 서버 연결을 끊습니다(재시작 불필요).", "Running Hermes will drop this server within ~1 minute (no restart required)."),
    "cli.registered": ("언리얼 검색 서버를 등록했습니다.", "Registered the bundled Unreal search server."),
    "cli.already_reg": ("언리얼 검색 서버가 이미 등록돼 있습니다.", "Bundled Unreal search server is already registered."),
    "cli.detected_engines": ("감지한 엔진:", "Detected engines:"),
    "cli.no_engines": ("감지한 엔진: 없음", "Detected engines: none"),
    "cli.build_started": ("인덱스 만들기 시작: UE {vers} (백그라운드, `hermes unreal status`로 확인)", "Started background engine indexing: UE {vers} (check with `hermes unreal status`)"),
    "cli.reload_soon": ("실행 중인 Hermes는 1분 안에 새 설정을 읽습니다(재시작 불필요).", "Running Hermes will pick up the new config within ~1 minute (no restart required)."),
    "cli.not_registered": ("내장 언리얼 검색 서버가 등록돼 있지 않습니다.", "Bundled Unreal search server is not registered."),
    "cli.build_started_min": ("인덱스 만들기 시작(백그라운드, 엔진마다 몇 분): UE {vers}", "Started background engine indexing (a few minutes per engine): UE {vers}"),
    "cli.kind_managed": ("내장본(플러그인이 등록)", "bundled (managed by plugin)"),
    "cli.kind_user": ("사용자 설치본", "user-configured"),
    "cli.kind_none": ("없음", "none"),
    "cli.unusable": (" (쓸 수 없는 상태)", " (unusable)"),
    "cli.status_line": ("모드: {mode}  /  unreal-rag 설정: {kind}{bad}", "Mode: {mode}  /  unreal-rag config: {kind}{bad}"),
    "cli.index_dir": ("인덱스 폴더: {root}", "Index folder: {root}"),
    "cli.auto_off": ("자동 설정: 꺼짐 (hermes unreal remove 이후). hermes unreal setup 하면 다시 켜집니다.", "Auto-setup: off (after `hermes unreal remove`). Run `hermes unreal setup` to re-enable."),
}


def t(key: str, ctx=None, **kw) -> str:
    pair = M.get(key)
    if pair is None:
        return key
    text = pair[1] if resolve_lang(ctx) == "en" else pair[0]
    return text.format(**kw) if kw else text
