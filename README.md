# Hermes Game Dev-Kit Plugins

[한국어 문서 (Korean)](README.ko.md) · [Benchmarks](docs/benchmarks.md)

A practical plugin bundle for [Hermes Agent](https://github.com/NousResearch/hermes-agent), built for software and game development—especially with **local 30B-class LLMs** (such as `Muse-Glimmer-1.5-30B` or `Qwen` on `llama.cpp`).

Every feature is intentionally **non-overlapping with Hermes core**: file rollback (`/rollback`·`/undo` via `checkpoints.enabled: true`), dangerous terminal command approval, and standard `.py`/`.json`/`.yaml`/`.toml`/`.js`/`.ts`/`.go`/`.rs` linting stay on Hermes's native engine while this bundle adds the missing game-dev and local-model guardrails.

**Download for Windows:** [Installer](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsSetup.exe) · [Uninstaller](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsUninstall.exe) · [All releases](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases)

![Installer: intro, plugin selection and finished screens](docs/images/installer-en.png)

---

## Included Plugins

| Plugin | What it does | Platforms |
|---|---|---|
| **`dev-kit`** (`0.5.2`) | Commit gate (catches deleted Unreal types, Unity `.meta` GUIDs / orphan `.meta` / missing `.meta` on new files / unpaired moves / duplicate GUIDs with `Samples~` exclusions, and Godot `.tscn`/`.tres`/`project.godot` script refs), **turn-1 workspace environment banner (classifies Unreal / Unity / Godot / general project / plain folder so the model never calls mismatched engine tools)**, **`write_file` truncation/placeholder & game-engine asset guard** (including `.overrideController`/`.playable`/`.shadergraph`/`.vfx`/`.inputactions`/`.preset` and terminal/inline-script writes), **game-dev `quicklint`** (up to 3 warnings per file: `.uproject`/`.uplugin`/`.asmdef`/`.asmref`, C++/C#/GDScript brackets, `UPROPERTY` macros, `*.generated.h` last-include & missing `GENERATED_BODY()`, `UE_LOG` missing `TEXT()` & `FName` `%s`, header non-inline `LNK2005` & `GetName().ToString()`, Unity C# `CS0104` `Object` ambiguity, multi-`MonoBehaviour` files, Unity 6 deprecated API & unguarded `UnityEditor` checks, `.ps1`, plus terminal script writes), **missing Unreal `#include` warnings** (skipping non-host `#if PLATFORM_*`), **command-line folder deletion guard**, **bounded build logs & tool outputs (`output_trim_profile`, `output_trim_text_chars`, `tool_output_max_chars`) + C++/UBT & Live Coding lock/MSVC/C# (`CS0246` etc. with `unity_api_lookup` hint) & Unity `-batchmode`/NUnit XML/lockfile/license-198 summaries + recurring-error hints**, **small-repo lightweight mode (`small_repo_hints`)**, **Unreal & Unity log/crash extractor (`ue_log_tail`, `unity_log_tail`, `/dev crash`, nested `.uproject` support)**, **local Unity API & `PackageCache` lookup (`unity_api_lookup`)**, **session handoff notes (`/dev handoff`)**, automatic Unreal (`LauncherInstalled.dat` included) & Unity Hub editor matching (including nested project subfolders), task anchoring, `repo_map` (with `.asmdef`/C# graph), `code_impact` (up to 4-hop transitive headers, dynamic string-load warnings, incremental Unity GUID/`UnityEvent` method cross-check & Godot scene refs), `plan_check` (`action="new"` & lightweight `draft` checks), **post-answer citation, stage-order, asset-use, and engine-lifecycle checks (including non-git folders)**, **evidence-based code review (`symbol_refs`, `shared_state`, `review new/check`)**, plus 4 skills (`bug-verdict`, `code-review`, `dev-plan`, `plan-preview` with Unreal/Unity/Godot procedures). | Windows, macOS, Linux |
| **`calculator`** (`1.0`) | Offline scientific/engineering calculator tool (trig in rad/deg, logs, complex numbers, statistics, unit notation) using its bundled engine cleanly. | Windows, macOS, Linux |
| **`fresh-facts`** (`1.1`) | Bilingual (`ko`/`en`) per-turn reminder with local timezone date, web-search-beats-memory rule, arithmetic hint, and Discord no-LaTeX guidance scoped strictly to Discord surfaces (strips attached file bodies). | Windows, macOS, Linux |
| **`unreal-autoindex`** (`2.3`) | Zero-setup Unreal Engine RAG integration with full `ko`/`en` i18n (`lang`): 2-stage workspace-aware `.uproject` detection (including 1–2 level nested subfolders, `{GUID}` source-build version resolution, POSIX paths, and strict Unity/Godot/plain-folder isolation), zero-cost non-RAG `pre_tool_call` short-circuit, read-only subagent guidance, per-UE-version isolated indexes, auto-healed stale cross-engine rows, and `config_schema` Desktop settings support. | Windows (UE bundled) / Lite mode anywhere |

---

## Quick Install

Install Hermes Agent and run it once first.

### Windows: installer
1. Download and run [HermesPluginsSetup.exe](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsSetup.exe). Everything is included, so it works offline.
2. Pick the plugins you want and press **Install**. Each plugin shows whether it is new or an update.

The installer is not code-signed, so Windows SmartScreen may warn you. Choose **More info → Run anyway**, or use the one-liner below. To check that the file is the original, compare it with `SHA256SUMS.txt` in the release.

### Windows: PowerShell one-liner
```powershell
irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.ps1 | iex
```
This opens the same installer and downloads the latest files from GitHub. To install chosen plugins without a window:
```powershell
$env:HERMES_PLUGINS_SELECT="calculator,fresh-facts,dev-kit"; irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.ps1 | iex
```

**Language:** Korean on Korean Windows, English everywhere else. Switch with the button in the title bar, `-Lang ko|en`, or `$env:HERMES_PLUGINS_LANG="en"` for the one-liner (`--lang ko|en` for `install.sh`). The four skills are installed in the same language, and the review, verdict and plan checks read forms in either one.

**Intro:** about 6 seconds; click or press any key to skip. It is not shown with `-NoIntro` or when Windows animation effects are off.

### macOS / Linux
```bash
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.sh | bash
```
Installs `calculator`, `fresh-facts` and `dev-kit`. To include `unreal-autoindex` (lite mode):
```bash
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.sh | bash -s -- --plugins all
```

### From a local `git clone`
```powershell
# Windows (interactive installer; add -NoIntro to skip the intro)
powershell -ExecutionPolicy Bypass -File install.ps1

# Windows (non-interactive CLI)
powershell -ExecutionPolicy Bypass -File install.ps1 -Plugins calculator,fresh-facts,dev-kit -Checkpoints yes -Restart yes -Quiet

# macOS / Linux
./install.sh --plugins calculator,fresh-facts,dev-kit
```

---

## Safety & Non-Overlap Design

- **Built on Hermes native safety:** Use Hermes's built-in `checkpoints.enabled: true` (`/rollback`, `/undo`, `/diff session`), built-in dangerous command approval, and built-in `.py`/`.json`/`.yaml`/LSP linters. The Windows installer offers a one-click checkbox to enable Hermes's native checkpoints.
- **Optional skill lock:** After a chat, Hermes may rewrite the skills it just used. To keep the four dev-kit skills (`bug-verdict`, `code-review`, `dev-plan`, `plan-preview`) as shipped, tick **Lock the dev-kit skills** in the installer, or pass `-LockSkills yes` (Windows) / `--lock-skills yes` (macOS / Linux). It is off by default; `no` unlocks, and leaving it out keeps the current state. It uses Hermes's own `hermes curator lock` / `unlock <skill>`. While locked, the agent cannot change them even when asked; your own edits and reinstalls still work.
- **Works without git too:** code review, plans, `repo_map`, `code_impact`, `symbol_refs` and `shared_state` read the project folder directly when it is not a git repository (or its `.git` is broken). The commit gate, verdicts and change history still need git.
- **Asset search reads headers:** `symbol_refs` finds classes, properties and functions in `.uasset`/`.umap` through their header, not in text inside the data itself (a string value, HLSL code). `full_assets: true` also reads the whole files, which takes much longer and is not needed to find the assets that use a class. An Unreal type is also found without its first letter (`U`, `A` ...), and the result says which name was used. Asked for the name of a header or script (`CombatLog`, `CombatLog.h`), it says so and counts what includes or imports the file and what uses the definitions inside; in languages that import a namespace or package instead of a file (C#, Java, Kotlin, Go, Swift) only the latter.
- **Removing several files:** `code_impact` with `remove: [files, folders or types]` lists what outside the list still uses them (including up to 4-hop transitive `#include` chains and dynamic string-load warnings such as `StaticLoadClass`, `Resources.Load`, and `load("res://...")`), the Unreal `.uasset`, Unity `.prefab`/`.unity` (via `.cs.meta` GUIDs), and Godot `.tscn`/`.tres`/`project.godot` assets that use them, and an order of removal in which every build in between passes; `plan_check` reports a plan whose removal steps would break the build it runs after each step. Static analysis still cannot replace the actual linker (`LNK2019`) or macro-constructed symbols.
- **Zero repository pollution:** `dev-kit` stores all logs and handoff notes under `~/.dev-kit` (`DEVKIT_HOME`), never inside your git repositories.
- **Read-only Unreal MCP:** `unreal-autoindex` keeps `ALLOW_WRITE=0`, `ALLOW_COMMANDS=0`, `ALLOW_UNREAL_BUILD=0`, never launches Unreal Editor, and never overwrites a user-configured `unreal-rag` entry.
- **Automatic backups:** Install and uninstall back up `config.yaml`, `SOUL.md`, and replaced plugins/skills under `<HERMES_HOME>/backups/`.

---

## Key `/dev` Commands (`dev-kit`)

| Command | Action |
|---|---|
| `/dev` | Show active task, last build/test verification, and commit-gate preview |
| `/dev handoff [note]` | Save branch, diff summary, last error, and note for the next new session (`show` / `clear`) |
| `/dev crash [path]` | Extract fatal errors, compile errors, exceptions, and key callstack frames from Unreal `Saved/Logs` & `Saved/Crashes` or Unity `Editor.log` & `Player.log` |
| `/dev task <ID>` / `/dev done` | Anchor or finish the task in progress |
| `/dev gate [target]` | Run the commit gate on current changes, a commit, branch, or `A..B` |
| `/dev config <key> <val>` | Configure per-repo settings (`gate`, `edit_guard`, `delete_guard`, `output_trim`, `quicklint`, `answer_check`, `lang`: see below) |

| Setting | Values | Default |
|---|---|---|
| `gate` | `off`, `warn`, `block` | `warn` (follows git aliases, variables set in the same command, and `cd` into another repository) |
| `edit_guard` | `off`, `warn`, `approve`, `block` | `block` (covers `write_file`, terminal redirects `>`/`tee`/`sed -i`/`Set-Content`, and inline script writes `python -c`/heredocs/`node -e`/`execute_code` targeting protected assets; pre-existing script files and runtime-assembled paths are not seen) |
| `delete_guard` | `off`, `warn`, `approve`, `block` | `approve` (a script on the command line that deletes a whole folder: `python -c "shutil.rmtree(...)"`, here-documents, `node -e` with `fs.rm`, `rimraf`, an encoded PowerShell command, `execute_code`. Hermes then asks you, as it does for `rm -rf`. Temporary folders and build output are left alone; deleting single files only adds a note. A script file written in the same chat is read when it is run. Where nobody can answer (`hermes chat -q`, cron) the run goes on with a note, unless Hermes refused a delete earlier in that chat; use `block` to always stop it. **It cannot stop every bypass:** script files that were there before, a name put together at run time and compiled programs are not seen) |
| `output_trim` | `on`, `off` | `on` (controlled via `output_trim_profile`: `compact` 4k/8k/80, `balanced` 8k/12k/120, `wide` 16k/32k/200, plus `output_trim_chars`. Long build/test logs keep the start, first error, and end, plus locale-independent compiler error-code API hints (`C2039`, `CS0117`, etc.). Full output is masked and stored under `~/.dev-kit` for 14 days) |
| `small_repo_hints` | `auto`, `on`, `off` | `auto` (skips heavy `repo_map` planning boilerplate on small non-game-engine repos with <35 source files and 0 game assets) |
| `quicklint` | `on`, `off` | `on` (`.uproject`/`.uplugin`, C++/C#/GDScript brackets & macros, header non-inline `LNK2005` & `UE_LOG`/`GetName().ToString()`, `.ps1`, and missing Unreal C++ includes — also runs on source files written via terminal/`execute_code`) |
| `answer_check` | `on`, `off` | `on` (checks cited `file:line` references, missing `review check`, asset-referenced Unreal/Unity/Godot types marked unused/removable, unopened target files, multi-stage removal build breaks, and unverified engine-lifecycle claims — works in non-git folders too, without editing the answer body) |
| `lang` | `auto`, `ko`, `en` | `auto` (the language chosen in the installer, else the OS locale) |

---

## Benchmarks

Controlled 20-run benchmark on a large Unreal Engine 5.8 C++ project (`JRPGMainGame`, 5,916 `.uasset`/`.umap` assets, `Muse-Glimmer-1.5-30B`, RTX 3090, 2026-12-26), comparing plugin-`OFF` against `v0.4.2`–`v0.4.5` across four zero-hint tasks:

| Version | 4-Task Model Time (vs `OFF`) | `T2` Removal Plan (`#include` breaks) | `T3` Actual Cleanup (Build & 104 Assets) | `T4` Save Hardening (Tests & Depth) |
|---|---:|---|---|---|
| **`OFF`** | 4,394.9s / 73.2m (baseline) | 1,193.3s (2 breaks) | 1,345.2s (OK, 31 files) | 1,393.5s (6/6, no `SAVG` guard or garbage-byte test) |
| **`v0.4.2`** | 5,228.5s / 87.1m (+19.0%) | 2,006.2s (8 breaks) | 1,895.9s (OK, 31 files) | **601.0s** (5/5, no `SAVG` guard) |
| **`v0.4.3`** | 3,544.0s / 59.1m (-19.4%) | 560.6s (**0 breaks**) | 941.2s (OK, +1/1 test) | 1,257.7s (6/6, `SAVG` guard + staging + readback) |
| **`v0.4.4`** | 3,020.0s / 50.3m (-31.3%) | 415.9s (4 breaks) | 1,097.2s (OK, 31 files) | 1,121.3s (9/9, `SAVG` guard + truncation test) |
| **`v0.4.5`** | **2,999.7s / 50.0m (-31.7%)** | **397.7s (0 breaks)** | **940.7s (OK, 31 files)** | 1,023.4s (**10/10**, all 5 defense layers) |
| **`v0.5.0`** *(core reg.)* | `T1` **575.3s** · `T2` 489.8s · `T4` 1,025.8s | 489.8s (**0 breaks**, 5 `plan_check`, 0 false alarms) | *(20-run baseline kept)* | 1,025.8s (5/5, 4 subsystems unified, MSVC hint fired 2×) |

On large Unreal repositories, `v0.4.5` cut total model time by 31.7% vs `OFF` and 42.6% vs `v0.4.2`, and `v0.5.0` lifted voluntary `plan_check` usage from `0` to `6` (`T1`) and `5` (`T2`) with zero false-positive post-answer alarms. Small-repo lightweight mode also closed the small-C++ gap (`v0.5.0` 195.1s / 24,450 tokens vs `OFF` 192.1s / 29,758 tokens, 6/6 traps). On a real Unity `6000.3.14f1` project (`Human-Bartender`, 9,328 tracked files, 806 assets), `v0.5.1` cut 3-task total model time from 3,279.4s (54.7m, `OFF`) to **1,726.1s (28.8m)** (**-47.4%**), and in `v0.5.2` live `-batchmode -runTests -testPlatform EditMode` verification confirmed that while `OFF / U3` failed to compile (`CS0104` + `CS0121`), `v0.5.2 / U3` finished in 1,073.2s (**-45.7%** vs `OFF` 1,975.1s, 42 vs 78 tool calls) and passed **28/28 real NUnit EditMode tests** (`SaveManagerTests` 13/13 + `CraftDiscardTests` 15/15, paired `.meta` committed, 0 duplicate GUIDs). Godot (`.tscn`/`project.godot`) and English (`-Lang en`, 0 Korean leaks) live smokes also passed, while `Gemma 4 12B` completed 3/3 smoke runs without hangs but still missed a `.uasset` reference and remains outside the recommended scope. See the [full benchmark report](docs/benchmarks.md) for setup controls, per-task audits, small-repo comparisons, and remaining limits.

---

## Uninstall

On Windows, run [HermesPluginsUninstall.exe](https://github.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/releases/latest/download/HermesPluginsUninstall.exe) or the one-liner:
```powershell
irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/uninstall.ps1 | iex
```
```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/uninstall.sh | bash
```
User history (`~/.dev-kit`) and Unreal indexes (`~/.evidence-first/indexes`) are preserved on uninstall.

---

## Development & Validation

```bash
python -m unittest discover -s tests -v
hermes plugins validate plugins/dev-kit
hermes plugins validate plugins/unreal-autoindex
python tools/bundle_ue.py --check                       # the Unreal search server has every file it needs
python tools/bundle_ue.py --from <original folder>      # rebuild plugins/unreal-autoindex/ue from its own project
```
The tests also run the install and uninstall scripts against a made-up Hermes home; your own Hermes is not touched.
Rebuild Windows SFX installers from the repo tree:
```powershell
powershell -ExecutionPolicy Bypass -File build.ps1 -FromRepo
```

## License

MIT License — see [LICENSE](LICENSE). Bundled Unreal indexing/search scripts under `plugins/unreal-autoindex/ue/` are from `UE5_Local_LLM_Agent` (MIT, [ue/LICENSE](plugins/unreal-autoindex/ue/LICENSE)).
