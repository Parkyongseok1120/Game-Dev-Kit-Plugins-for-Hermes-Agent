# Hermes Game Dev-Kit Plugins

[English README](README.md) · [실측 비교 결과](docs/benchmarks.ko.md)

[Hermes Agent](https://github.com/NousResearch/hermes-agent)에서 일반 소프트웨어 및 게임(언리얼 포함) 개발 작업을 안정적으로 돌리기 위한 플러그인 4종·스킬 4종 묶음입니다. 로컬 30B급 모델(`Muse-Glimmer-1.5-30B`, `Qwen` 등)로 코딩할 때 자주 생기는 생략 덮어쓰기·게임 에셋 손상·긴 빌드 로그 폭주를 스크립트로 보완합니다.

Hermes 코어가 이미 제공하는 기능(파일 체크포인트 `/rollback`·`/undo`, 위험 터미널 명령 승인, `.py`/`.json`/`.yaml`/`.toml`/LSP 기본 린트)과는 겹치지 않게 설계했고, 언리얼을 쓰지 않는 경우 `calculator`, `fresh-facts`, `dev-kit`만 골라 설치할 수 있습니다.

**Windows 내려받기:** [설치 프로그램](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsSetup.exe) · [제거 프로그램](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsUninstall.exe) · [모든 버전](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases)

![설치 프로그램: 인트로, 플러그인 선택, 완료 화면](docs/images/installer-ko.png)

---

## 포함된 플러그인

| 플러그인 | 역할 | 지원 환경 |
|---|---|---|
| **`dev-kit`** (`0.5.2`) | 커밋 전 게이트(에셋이 아직 쓰는 언리얼 타입·Unity `.meta` GUID/고아·신규 파일 누락·미동반 이동·중복 GUID/`Samples~` 예외·Godot `.tscn`/`.tres`/`project.godot` 참조 포함), **첫 턴 작업 폴더 자동 분류 배너(Unreal / Unity / Godot / 일반 프로젝트 / 일반 폴더 — 다른 엔진 도구 오호출 방지)**, **`write_file` 생략·잘림 및 게임 에셋(`.uasset`/`.umap`/`.prefab`/`.unity`/`.overrideController`/`.playable`/`.shadergraph`/`.vfx`/`.inputactions`/`.preset`/`.meta`/`*.generated.h`) 보호 가드(터미널·인라인 스크립트 쓰기 포함)**, **게임 개발용 초경량 구문 검사(`quicklint`, 파일당 최대 3건: `.uproject`/`.uplugin`/`.asmdef`/`.asmref`, C++/C#/GDScript 괄호·`UPROPERTY`·`*.generated.h` 마지막 include·`GENERATED_BODY()` 누락·`UE_LOG` `TEXT()`·`FName` `%s`·헤더 비인라인 `LNK2005`·`GetName().ToString()`, Unity C# `CS0104` `Object` 모호성·복수 `MonoBehaviour`·Unity 6 폐기 API 및 비가드 `UnityEditor` 검사, `.ps1`, 터미널 쓰기 포함)**, **프로젝트에도 설치된 엔진에도 없는 언리얼 `#include` 경고(타 플랫폼 `#if PLATFORM_*` 제외)**, **명령줄 스크립트가 폴더를 통째로 지우기 전 확인**, **긴 빌드 로그·도구 출력 상한(`output_trim_profile`, `output_trim_text_chars`, `tool_output_max_chars`) + C++/UBT·Live Coding 잠금/MSVC/C#(`CS0246` 등 `unity_api_lookup` 안내)·Unity `-batchmode`/NUnit XML/잠금(`UnityLockfile`)/라이선스(198) 요약 + 반복 에러 힌트**, **소형 저장소 자동 경량 모드(`small_repo_hints`)**, **언리얼·유니티 로그·크래시 추출(`ue_log_tail`, `unity_log_tail`, `/dev crash`, 하위 폴더 `.uproject` 포함)**, **로컬 Unity API·`PackageCache` 시그니처 조회(`unity_api_lookup`)**, **세션 인계 노트(`/dev handoff`)**, 언리얼(`LauncherInstalled.dat` 포함)·유니티 Hub 에디터(하위 폴더 프로젝트 포함) 자동 탐색, OS 로케일 자동 언어 선택, 과제 고정, `repo_map`(`.asmdef`/C# 그래프 포함), `code_impact`(최대 4홉 전이 헤더·동적 문자열 로드·Unity 증분 GUID/`UnityEvent` 메서드 교차 검증·Godot 씬 포함), `plan_check`(`action="new"`·경량 `draft` 검사 포함), **사후 계획·삭제 순서·엔진 라이프사이클 자동 확인(`answer_check`, git 없는 프로젝트 포함)**, **증거 기반 코드 검토(`symbol_refs`, `shared_state`, `review new/check`)** + 스킬 4종(`bug-verdict`, `code-review`, `dev-plan`, `plan-preview` — Unreal·Unity·Godot 절차 반영) | Windows, macOS, Linux |
| **`calculator`** (`1.0`) | 오프라인 공학용 계산기 도구(삼각함수 도/라디안, 로그, 복소수, 통계, 공학 표기). 번들 엔진 단독 동작. | Windows, macOS, Linux |
| **`fresh-facts`** (`1.1`) | 매 턴 로컬 시간대 오늘 날짜·웹 검색 우선·계산 리마인더 주입(한·영 i18n, 첨부 문서 제외, Discord LaTeX 안내를 Discord 표면에만 한정). | Windows, macOS, Linux |
| **`unreal-autoindex`** (`2.3`) | 언리얼 프로젝트 자동 감지(1~2단계 하위 폴더 `.uproject`, `{GUID}` 소스 빌드 버전 해석, POSIX 경로 포함)·다중 엔진(예: UE 5.3 / UE 5.8)별 독립 인덱싱·`unreal-rag` 인자 보정(비-RAG 도구 즉시 반환)·서브에이전트 읽기 전용 컨텍스트 지원·한·영 i18n(`lang`). Hermes 프로젝트 폴더(`session_cwd`)를 2단계로 확인해 언리얼 폴더 안에서 잡담해도 인덱싱이 튀지 않고, Unity·Godot·일반 폴더에서는 다른 언리얼 프로젝트로 오바인딩하거나 `Library/`를 훑지 않습니다. 이름이 같은 복사본이 여럿이면 지금 작업 폴더의 것을 고릅니다. | Windows(전체 모드) / 전 OS(lite 모드) |

4개 플러그인 모두 `hermes plugins validate` 경고 0건을 충족하며, `dev-kit`과 `unreal-autoindex`는 `config_schema`를 선언해 Hermes Desktop 설정 화면에서 직접 옵션을 바꿀 수 있습니다.

---

## 빠른 설치

먼저 Hermes Agent를 설치하고 한 번 실행해 두세요.

### Windows — 설치 프로그램
1. [HermesPluginsSetup.exe](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsSetup.exe)를 내려받아 실행합니다. 필요한 파일이 모두 들어 있어 오프라인에서도 설치됩니다.
2. 설치할 플러그인을 고르고 **설치하기**를 누릅니다. 새로 설치인지 업데이트인지 플러그인마다 표시됩니다.

코드 서명을 하지 않아 Windows SmartScreen 경고가 뜰 수 있습니다. **추가 정보 → 실행**을 누르거나 아래 한 줄 설치를 쓰세요. 파일이 원본인지는 릴리즈의 `SHA256SUMS.txt`와 비교해 확인할 수 있습니다.

### Windows — PowerShell 한 줄 설치
```powershell
irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.ps1 | iex
```
같은 설치 화면이 열리고, 최신 파일을 GitHub에서 받습니다. 화면 없이 원하는 플러그인만 설치하려면:
```powershell
$env:HERMES_PLUGINS_SELECT="calculator,fresh-facts,dev-kit"; irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.ps1 | iex
```

**언어:** 한국어 Windows에서는 한국어, 그 밖에는 영어로 열립니다. 창 위쪽 버튼으로 바꾸거나 `-Lang ko|en`, 한 줄 설치에서는 `$env:HERMES_PLUGINS_LANG="en"`으로 지정합니다(`install.sh`는 `--lang ko|en`). 스킬 4개도 같은 언어로 설치되고, 검토·판정·계획 검사는 두 언어의 양식을 모두 읽습니다.

**인트로:** 약 6초이고, 클릭하거나 아무 키나 누르면 건너뜁니다. `-NoIntro`를 붙이거나 Windows 애니메이션 효과를 꺼 두면 나오지 않습니다.

### macOS / Linux
```bash
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.sh | bash
```
`calculator`, `fresh-facts`, `dev-kit`을 설치합니다. `unreal-autoindex`까지 넣으려면:
```bash
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.sh | bash -s -- --plugins all
```

### 저장소 클론 후 로컬 설치
```powershell
# Windows (설치 화면, 인트로를 빼려면 -NoIntro)
powershell -ExecutionPolicy Bypass -File install.ps1

# Windows (무인 CLI 설치)
powershell -ExecutionPolicy Bypass -File install.ps1 -Plugins calculator,fresh-facts,dev-kit -Checkpoints yes -Restart yes -Quiet

# macOS / Linux
./install.sh --plugins calculator,fresh-facts,dev-kit
```

---

## `dev-kit` 주요 명령어 & 설정

- `/dev` — 진행 중 과제, 마지막 빌드·테스트 검증, 현재 변경분 게이트 미리보기
- `/dev handoff [메모]` — 브랜치·diff 요약·최근 실패 에러·메모를 저장해 다음 새 대화 첫 턴에 자동 전달 (`show` / `clear`)
- `/dev crash [경로]` — 언리얼 `Saved/Logs`·`Saved/Crashes` 또는 유니티 `Editor.log`·`Player.log`에서 치명 오류·컴파일 에러·예외·핵심 콜스택만 20~30줄로 추출
- `/dev task <ID>` / `/dev done` — 진행 중 과제 지정 및 종료
- `/dev gate [대상]` — 현재 변경·커밋·브랜치·`A..B` 검사
- `/dev config <키> <값>` — 저장소별 동작 설정
  - `gate`: `off | warn | block` (기본 `warn` — git 별칭, 같은 명령 안의 변수, `cd`로 옮겨 간 다른 저장소의 커밋도 검사)
  - `edit_guard`: `off | warn | approve | block` (기본 `block` — `write_file` 생략·잘림 덮어쓰기 및 `.uasset`/`.umap`/`.prefab`/`.meta`/`*.generated.h` 보호. 터미널 리다이렉션(`>`, `tee`, `sed -i`, `Set-Content`)과 인라인 스크립트(`python -c`, here-doc, `node -e`, `execute_code`)가 보호 파일에 쓰는 명령도 막습니다. 대화 전부터 있던 스크립트 파일이나 런타임 조합 경로는 알 수 없습니다)
  - `delete_guard`: `off | warn | approve | block` (기본 `approve` — 명령줄의 스크립트가 폴더를 통째로 지우려 할 때. `python -c "shutil.rmtree(...)"`, here-document, `fs.rm`을 쓰는 `node -e`, `rimraf`, 인코딩된 PowerShell 명령, `execute_code`. Hermes가 `rm -rf`처럼 사용자에게 묻습니다. 임시 폴더와 빌드 산출물은 그냥 두고, 파일 하나를 지우는 것은 메모만 붙입니다. 같은 대화에서 쓴 스크립트 파일은 실행할 때 내용을 읽어 봅니다. 물어볼 사람이 없는 실행(`hermes chat -q`, cron)은 멈추지 않고 메모만 붙이며, 그 대화에서 Hermes가 삭제를 거절한 뒤에만 막습니다. 항상 막으려면 `block`. **모든 우회를 막지는 못합니다.** 전부터 있던 스크립트 파일, 실행 중에 만들어지는 이름, 컴파일된 프로그램은 알 수 없습니다)
  - `output_trim`: `on | off` (기본 `on` — `output_trim_profile`(`compact` 4k/8k/80, `balanced` 8k/12k/120, `wide` 16k/32k/200)과 `output_trim_chars`로 한도를 조절합니다. 긴 빌드·테스트 로그는 앞부분, 첫 오류 부근, 끝부분만 남기고 언어 독립 컴파일러 에러 코드(`C2039`, `CS0117` 등) 기반 API 힌트를 붙입니다. 파일 내용·검색 결과·diff는 그보다 넉넉히 남기며 전체 출력은 키와 비밀번호를 가린 채 `~/.dev-kit`에 저장하고 14일 뒤 지웁니다)
  - `small_repo_hints`: `auto | on | off` (기본 `auto` — 게임 엔진 마커·에셋이 없는 35파일 미만 소형 저장소에서는 무거운 `repo_map` 계획 안내를 생략해 불필요한 지연을 줄입니다)
  - `quicklint`: `on | off` (기본 `on` — `.uproject`/`.uplugin`, C++/C#/GDScript 괄호·매크로, 헤더 비인라인 `LNK2005`·`UE_LOG`/`GetName().ToString()`, `.ps1`, 언리얼 C++의 없는 include 검사. 터미널·`execute_code` 스크립트로 쓴 소스 파일에도 동일하게 동작)
  - `answer_check`: `on | off` (기본 `on` — 답에 적힌 `파일:줄`(`파일 (3~9줄)`, `파일, lines 3-9`, `파일#L3-L9`도 읽음)을 지금 파일과 대조해 맞지 않는 위치를 답 밑에 적고, code-review 검사를 건너뛴 답이면 그렇게 표시. 계획, 구조 점검, 삭제를 물은 답에는 사실 몇 줄을 더 붙임: 안 쓴다고 했거나 지우겠다고 한 언리얼·Unity·Godot 타입을 쓰는 에셋, 고치겠다고 했지만 이 대화에서 열어 보지 않은 파일, 단계별 삭제 순서 깨짐, 엔진 소스 미확인 라이프사이클 단정, 가장 큰 소스 10개 중 열어 보지 않은 것. git이 없는 프로젝트에서도 동작하며 답 본문은 바꾸지 않음)
  - `lang`: `auto | ko | en` (기본 `auto` — 설치할 때 고른 언어, 없으면 OS 언어)

### git이 없는 프로젝트

코드 검토, 계획 작성·검사, `repo_map`·`code_impact`·`symbol_refs`·`shared_state`는 git 저장소가 아니거나 `.git`이 깨진 프로젝트에서도 폴더를 직접 읽어 동작합니다. 커밋 게이트, 커밋 판정, 변경 이력은 git이 있어야 합니다.

### 에셋 검색의 범위

`symbol_refs`는 `.uasset`/`.umap`의 헤더에서 클래스·속성·함수 이름을 찾습니다. 데이터 안의 글자(문자열 값, HLSL 코드)는 찾지 않습니다. `full_assets: true`를 넘기면 파일 전체도 읽지만 훨씬 오래 걸립니다. 클래스를 쓰는 에셋을 찾는 데는 필요 없습니다. 언리얼 타입은 `U`, `A` 같은 앞 글자를 빼고 물어도 찾고, 어떤 이름으로 찾았는지 적습니다.

헤더나 스크립트의 파일 이름(`CombatLog`, `CombatLog.h`)으로 물으면 파일 이름이라고 밝히고, 그 파일을 include·import하는 곳과 안의 정의를 쓰는 곳을 셉니다. C#, Java, Kotlin, Go, Swift처럼 파일이 아니라 네임스페이스나 패키지를 import하는 언어에서는 안의 정의를 쓰는 곳으로 셉니다.

### 여러 파일 지우기

`code_impact`에 `remove: [지울 파일, 폴더, 타입]`을 넘기면 목록 밖에서 아직 쓰는 곳(최대 4홉 전이 `#include`와 `StaticLoadClass`·`Resources.Load`·`load("res://...")` 같은 동적 문자열 로드 경고 포함), 그 타입을 쓰는 언리얼 `.uasset`·Unity `.prefab`/`.unity`(GUID)·Godot `.tscn`/`.tres`/`project.godot` 에셋, 단계마다 빌드해도 깨지지 않는 삭제 순서를 알려 줍니다. `plan_check`는 단계마다 빌드로 확인하는 계획이 그 빌드를 깨뜨리는 순서로 지우면 문제로 알립니다. 다만 정적 텍스트 분석이므로 실제 링커 오류(`LNK2019`)나 매크로로 조합된 심볼까지 100% 대체하지는 못합니다.

### 스킬 잠그기 (선택)

Hermes는 대화가 끝나면 방금 쓴 스킬을 스스로 고칠 수 있습니다. dev-kit 스킬 4개(`bug-verdict`, `code-review`, `dev-plan`, `plan-preview`)를 그대로 두고 싶으면 설치 화면에서 **dev-kit 스킬 잠그기**를 켜세요. 기본은 꺼짐입니다.

- 명령으로 설치할 때: Windows는 `-LockSkills yes`, macOS / Linux는 `--lock-skills yes` (`no`는 잠금 해제, 생략하면 지금 상태 유지)
- Hermes 내장 기능인 `hermes curator lock`을 씁니다. 하나씩 바꾸려면 `hermes curator lock dev-plan`, `hermes curator unlock dev-plan`을 실행합니다.
- 잠그면 AI에게 부탁해도 고치지 못합니다. 직접 편집하거나 다시 설치해 업데이트하는 것은 됩니다.

파일 되돌리기는 Hermes 내장 `checkpoints.enabled: true`의 `/rollback`·`/undo`·`/diff session`을 사용합니다.

---

## 안전 및 보존 원칙

- **저장소 무오염:** `dev-kit`의 로그·인계 노트는 모두 `~/.dev-kit`에만 저장되며, 작업 중인 Git 저장소 안에는 파일을 쓰지 않습니다.
- **읽기 전용 언리얼 MCP:** `unreal-autoindex`는 `ALLOW_WRITE=0`, `ALLOW_COMMANDS=0`, `ALLOW_UNREAL_BUILD=0`을 유지하고 언리얼 에디터를 실행하지 않으며, 사용자가 직접 구성한 `unreal-rag` 설정은 건드리지 않습니다.
- **자동 백업:** 설치·제거 시 `config.yaml`, `SOUL.md`, 덮어쓴 플러그인·스킬을 `<HERMES_HOME>/backups/`에 먼저 백업합니다.

---

## 실측 비교 요약

에셋 5,916개 규모의 언리얼 5.8 C++ 프로젝트(`JRPGMainGame`, `Muse-Glimmer-1.5-30B`, RTX 3090, 2026-12-26)에서 플러그인 완전 비활성화(`OFF`)와 `v0.4.2`~`v0.4.5`를 4개 무힌트 과제씩 총 20회 통제 측정했습니다.

| 버전 | 4과제 순수 모델 합계 (`OFF` 대비) | `T2` 삭제 계획 (`#include` 깨짐) | `T3` 실제 정리 (빌드·에셋 104개) | `T4` 세이브 방어 (테스트·방어 깊이) |
|---|---:|---|---|---|
| **`OFF`** | 4,394.9초 / 73.2분 (기준) | 1,193.3초 (2건 깨짐) | 1,345.2초 (OK, 31파일) | 1,393.5초 (6/6, `SAVG` 가드·깨진 바이트 시험 없음) |
| **`v0.4.2`** | 5,228.5초 / 87.1분 (+19.0%) | 2,006.2초 (8건 깨짐) | 1,895.9초 (OK, 31파일) | **601.0초** (5/5, `SAVG` 가드 없음) |
| **`v0.4.3`** | 3,544.0초 / 59.1분 (-19.4%) | 560.6초 (**0건**) | 941.2초 (OK, +1/1 테스트) | 1,257.7초 (6/6, `SAVG` 가드+스테이징+재검증) |
| **`v0.4.4`** | 3,020.0초 / 50.3분 (-31.3%) | 415.9초 (4건 깨짐) | 1,097.2초 (OK, 31파일) | 1,121.3초 (9/9, `SAVG` 가드+잘린 파일 시험) |
| **`v0.4.5`** | **2,999.7초 / 50.0분 (-31.7%)** | **397.7초 (0건)** | **940.7초 (OK, 31파일)** | 1,023.4초 (**10/10**, 5대 방어 전부 구현) |
| **`v0.5.0`** *(핵심 회귀)* | `T1` **575.3초** · `T2` 489.8초 · `T4` 1,025.8초 | 489.8초 (**0건**, `plan_check` 5회, 오탐 0건) | *(20회 측정 기준 유지)* | 1,025.8초 (5/5, 4서브시스템 통일, MSVC 힌트 2회 발동) |

에셋이 많은 대규모 언리얼 프로젝트에서는 `v0.4.5`가 `OFF`보다 전체 시간 31.7%, `v0.4.2`보다 42.6% 빨랐고, `v0.5.0`에서는 `T1`·`T2`에서 이전 5개 버전 내내 0회였던 `plan_check`가 자발적으로 6회·5회 호출되며 오탐 경고 0건을 기록했습니다. 소형 plain C++ 저장소(15파일)에서도 `v0.5.0` 경량 모드 적용 뒤 `OFF`(192.1초 / 29,758토큰)와 대등한 195.1초 / 24,450토큰(함정 6/6)으로 역전이 해소됐습니다. 실전 Unity 6 프로젝트(`Human-Bartender`, 9,328파일·에셋 806개)에서는 `v0.5.1` 3과제 총 모델 시간이 `OFF` 3,279.4초(54.7분)에서 **1,726.1초(28.8분)**로 **47.4%** 줄었고, 이어 `v0.5.2`에서는 갱신된 Unity `6000.3.14f1` 라이선스로 실제 `-batchmode -runTests -testPlatform EditMode`까지 검증해 `OFF / U3`가 `CS0104`·`CS0121`로 컴파일 실패한 것과 달리 `v0.5.2 / U3`는 1,073.2초(`OFF` 1,975.1초 대비 **-45.7%**, 도구 42회 대 78회)에 **NUnit 28/28 통과(`SaveManagerTests` 13/13 + `CraftDiscardTests` 15/15, `.meta` 동반 커밋·중복 GUID 0건)**를 마쳤습니다. Godot(`.tscn`/`project.godot`)·영어 설치(`-Lang en`, 한국어 누출 0건) 스모크도 통과했고, 12B급 소형 모델(`Gemma 4 12B`)은 3/3 무중단 완료됐으나 에셋 참조 누락이 남아 권장 대상에서 제외했습니다. 상세 채점과 한계는 [전체 실측 보고서](docs/benchmarks.ko.md)에 정리해 두었습니다.

---

## 제거

Windows에서는 [HermesPluginsUninstall.exe](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsUninstall.exe)를 실행하거나 한 줄 명령을 씁니다.
```powershell
irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/uninstall.ps1 | iex
```
```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/uninstall.sh | bash
```
제거해도 `~/.dev-kit` 기록과 `~/.evidence-first/indexes` 인덱스 파일은 지우지 않습니다.

---

## 테스트 및 오프라인 EXE 빌드

```bash
python -m unittest discover -s tests -v
hermes plugins validate plugins/dev-kit
hermes plugins validate plugins/unreal-autoindex
```
```powershell
# 저장소 안의 plugins/·skills/로 오프라인 SFX EXE 빌드
powershell -ExecutionPolicy Bypass -File build.ps1 -FromRepo
```

## 라이선스

MIT License — [LICENSE](LICENSE). `plugins/unreal-autoindex/ue/`의 언리얼 검색·인덱싱 코드는 `UE5_Local_LLM_Agent`(MIT, [ue/LICENSE](plugins/unreal-autoindex/ue/LICENSE))를 포함합니다.
