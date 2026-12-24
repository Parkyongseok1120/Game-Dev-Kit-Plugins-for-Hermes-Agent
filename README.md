# Hermes Game Dev-Kit Plugins

[한국어 문서 (Korean)](README.ko.md)

A practical plugin bundle for [Hermes Agent](https://github.com/NousResearch/hermes-agent), built for software and game development—especially with **local 30B-class LLMs** (such as `Muse-Glimmer-1.5-30B` or `Qwen` on `llama.cpp`).

Every feature is intentionally **non-overlapping with Hermes core**: file rollback (`/rollback`·`/undo` via `checkpoints.enabled: true`), dangerous terminal command approval, and standard `.py`/`.json`/`.yaml`/`.toml`/`.js`/`.ts`/`.go`/`.rs` linting stay on Hermes's native engine while this bundle adds the missing game-dev and local-model guardrails.

---

## Included Plugins

| Plugin | What it does | Platforms |
|---|---|---|
| **`dev-kit`** (`0.3.0`) | Commit gate, **`write_file` truncation/placeholder & game-engine asset guard** (`.uasset`/`.umap`/`.prefab`/`.meta`/`*.generated.h`), **game-dev `quicklint`** (`.uproject`/`.uplugin`, C++/C#/GDScript brackets & `UPROPERTY` macros, `.ps1`), **local-LLM 8K terminal output trim + C++/UBT/MSVC/C# compiler error summary + API-mismatch & recurring-error hints**, **Unreal crash/log extractor (`ue_log_tail` / `/dev crash`)**, **session handoff notes (`/dev handoff`)**, automatic Unreal Engine path matching, task anchoring, `repo_map`, `code_impact`, `plan_check`, plus 3 skills (`bug-verdict`, `dev-plan`, `plan-preview`). Passes `hermes plugins validate` with 0 warnings and exposes `config_schema` for Hermes Desktop settings UI. | Windows, macOS, Linux |
| **`calculator`** (`1.0`) | Offline scientific/engineering calculator tool (trig in rad/deg, logs, complex numbers, statistics, unit notation) so small models never do mental math. | Windows, macOS, Linux |
| **`fresh-facts`** (`1.0`) | Ephemeral per-turn reminder with today's date, web-search-beats-memory rule, and calculator/math formatting hints (strips attached file bodies to avoid false triggers). | Windows, macOS, Linux |
| **`unreal-autoindex`** (`2.1`) | Zero-setup Unreal Engine RAG integration: 2-stage workspace-aware `.uproject` detection (unrelated chats never trigger indexing; non-UE folders never fall back globally), per-UE-version isolated indexes, auto-healed stale cross-engine rows, and `config_schema` Desktop settings support. | Windows (UE bundled) / Lite mode anywhere |

---

## Quick Install

### Windows — Dark Editorial WPF Installer (One-Liner, no SmartScreen warning)
```powershell
irm https://raw.githubusercontent.com/Parkyongseok1120/Hermes-Game-Dev-Kit-Plugins/main/install.ps1 | iex
```
Pick specific plugins non-interactively (non-Unreal developers):
```powershell
$env:HERMES_PLUGINS_SELECT="calculator,fresh-facts,dev-kit"; irm https://raw.githubusercontent.com/Parkyongseok1120/Hermes-Game-Dev-Kit-Plugins/main/install.ps1 | iex
```
Or download `HermesPluginsSetup.exe` from [GitHub Releases](https://github.com/Parkyongseok1120/Hermes-Game-Dev-Kit-Plugins/releases) for the offline WPF GUI installer.

### macOS / Linux
```bash
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Hermes-Game-Dev-Kit-Plugins/main/install.sh | bash
```
Installs `calculator`, `fresh-facts`, and `dev-kit` by default. Pass `--plugins all` to include `unreal-autoindex` (lite mode).

### From a local `git clone`
```powershell
# Windows (interactive installer; add -NoIntro to skip the 6-second intro)
# Shown in Korean on Korean Windows, otherwise in English. Switch with the button in the title bar or -Lang en|ko.
powershell -ExecutionPolicy Bypass -File install.ps1

# Windows (non-interactive CLI)
powershell -ExecutionPolicy Bypass -File install.ps1 -Plugins calculator,fresh-facts,dev-kit -Checkpoints yes -Restart yes -Quiet

# macOS / Linux
./install.sh --plugins calculator,fresh-facts,dev-kit
```

---

## Safety & Non-Overlap Design

- **Built on Hermes native safety:** Use Hermes's built-in `checkpoints.enabled: true` (`/rollback`, `/undo`, `/diff session`), built-in dangerous command approval, and built-in `.py`/`.json`/`.yaml`/LSP linters. The Windows installer offers a one-click checkbox to enable Hermes's native checkpoints.
- **Zero repository pollution:** `dev-kit` stores all logs and handoff notes under `~/.dev-kit` (`DEVKIT_HOME`), never inside your git repositories.
- **Read-only Unreal MCP:** `unreal-autoindex` keeps `ALLOW_WRITE=0`, `ALLOW_COMMANDS=0`, `ALLOW_UNREAL_BUILD=0`, never launches Unreal Editor, and never overwrites a user-configured `unreal-rag` entry.
- **Automatic backups:** Install and uninstall back up `config.yaml`, `SOUL.md`, and replaced plugins/skills under `<HERMES_HOME>/backups/`.

---

## Key `/dev` Commands (`dev-kit`)

| Command | Action |
|---|---|
| `/dev` | Show active task, last build/test verification, and commit-gate preview |
| `/dev handoff [note]` | Save branch, diff summary, last error, and note for the next new session (`show` / `clear`) |
| `/dev crash [path]` | Extract fatal errors, asserts, and key callstack frames from Unreal `Saved/Logs` & `Saved/Crashes` |
| `/dev task <ID>` / `/dev done` | Anchor or finish the task in progress |
| `/dev gate [target]` | Run the commit gate on current changes, a commit, branch, or `A..B` |
| `/dev config <key> <val>` | Configure per-repo settings (`gate`, `edit_guard`, `output_trim`, `quicklint`, `lang` (`auto`/`ko`/`en`), ...) |

---

## Uninstall

```powershell
# Windows
irm https://raw.githubusercontent.com/Parkyongseok1120/Hermes-Game-Dev-Kit-Plugins/main/uninstall.ps1 | iex
```
```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Hermes-Game-Dev-Kit-Plugins/main/uninstall.sh | bash
```
User history (`~/.dev-kit`) and Unreal indexes (`~/.evidence-first/indexes`) are preserved on uninstall.

---

## Development & Validation

```bash
python -m unittest discover -s tests -v
hermes plugins validate plugins/dev-kit
hermes plugins validate plugins/unreal-autoindex
```
Rebuild Windows SFX installers from the repo tree:
```powershell
powershell -ExecutionPolicy Bypass -File build.ps1 -FromRepo
```

## License

MIT License — see [LICENSE](LICENSE). Bundled Unreal indexing/search scripts under `plugins/unreal-autoindex/ue/` are from `UE5_Local_LLM_Agent` (MIT, [ue/LICENSE](plugins/unreal-autoindex/ue/LICENSE)).
