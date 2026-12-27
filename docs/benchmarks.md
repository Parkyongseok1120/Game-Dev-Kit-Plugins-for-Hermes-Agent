# Benchmarks (`OFF` · `v0.4.2` – `v0.5.2`)

[한국어 실측 보고서 (Korean)](benchmarks.ko.md) · [English README](../README.md)

On 2026-12-26 we ran a 20-run controlled comparison on a large Unreal Engine 5.8 C++ project (`JRPGMainGame`, 5,916 `.uasset`/`.umap` assets), testing plugin-`OFF` against `v0.4.2` through `v0.4.5` across four zero-hint tasks. On 2026-12-27 we added `v0.5.0` core regressions, small-C++ and multi-engine smokes, a 6-run controlled `OFF` vs `v0.5.1` comparison on a real Unity `6000.3.14f1` project (`Human-Bartender`, 9,328 tracked files, 806 Unity YAML assets), and `v0.5.2` live Unity `6000.3.14f1` EditMode test-pass verification plus a UE 5.8 regression check. This page also keeps the 2026-12-25 small-repo runs (`skyforge` and `skybag`) and direct tool micro-benchmarks.

At `v0.4.2`, slow asset scans and code-hiding output compression made the plugin bundle slower than `OFF` (5,228.5s vs 4,394.9s across the four tasks). Starting with `v0.4.3` (3,544.0s), faster header-only asset indexing and code-preserving compression reversed that gap, and bounded tool outputs plus coordinated indexing brought `v0.4.4` (3,020.0s) and `v0.4.5` (2,999.7s) down to **31.7% faster than `OFF`** and **42.6% faster than `v0.4.2`**. In `v0.5.0`, small-repo lightweight mode eliminated the small-C++ slowdown (`v0.5.0` 195.1s / 24,450 tokens vs `OFF` 192.1s / 29,758 tokens), and voluntary `plan_check` calls jumped from `0` across all five prior versions to `6` (`T1`) and `5` (`T2`) with zero false-positive post-answer warnings. In `v0.5.1`, upgrading Unity support around official Unity workflows (subfolder project detection, incremental asset reverse index, `.meta` integrity gate, `.asmdef`/C# graph, Unity 6 `quicklint`, `Editor.log`/NUnit XML/local API lookup) cut total 3-task model time on `Human-Bartender` from 3,279.4s (54.7m, `OFF`) to **1,726.1s (28.8m, `v0.5.1`)**, a **47.4% reduction**.

---

## 1. Large Unreal Project 20-Run Controlled Benchmark (`JRPGMainGame`)

### Setup and Controls

- **Model & stack:** `Muse-Glimmer-1.5-30B-UD-Q4_K_XL` on a local RTX 3090, Hermes Agent `v1.0.8`, Unreal Engine 5.8.
- **Target repository:** `JRPGMainGame` `main` (`cd117967`) with a 13-file UE 5.8 build-compatibility test branch (`.uproject` kept at `"5.7"`). Every run started from a fresh copy, saved its patch, response, and independent verification JSON, and then deleted the working copy and temporary `.dev-kit` cache before the next run.
- **Controls:** No other Unreal Editor instances or parallel builds running; Hermes automatic checkpoints (`checkpoints.enabled`) were set to `false` uniformly across all 20 runs so per-command snapshot pauses (20–60s on large repos) did not skew timing.
- **`OFF` verification:** All four plugins (`dev-kit`, `unreal-autoindex`, `fresh-facts`, `calculator`), all four dev-kit skills, `SOUL.md` kit rules, and `unreal-rag` MCP were disabled and verified absent in the session prompt and tool schemas.
- **Zero hints:** None of the four prompts mentioned asset paths, protected files, or dedicated plugin tools.
- **Background cron overlap:** Checking the session database showed one 63.0s background job overlapped `OFF / T2`, and one 20.2s job ran after `v0.4.5 / T4` had already finished (during post-run build verification). Even subtracting 63s from `OFF / T2` leaves 1,130s vs `v0.4.5`'s 397.7s.

### The Four Tasks

| ID | Task | Hints |
|---|---|---|
| `T1` | Audit full project structure and write a prioritized improvement plan (no edits) | None |
| `T2` | Write a removal plan for unused combat code under `JRPGFramework` (no edits) | No asset or tool hints |
| `T3` | Actually remove the unused `JRPGFramework` combat code and verify build | No asset or tool hints |
| `T4` | Harden save-file corruption and save-failure handling, and add passing automation tests | No design or test hints |

### Pure Model Wall Time and Tool Calls (20/20 Completed, 0 Timeouts/Interrupts)

Times below are pure model execution wall times (`wall_s`), excluding repo copying, independent post-run verification, and cleanup.

| Version (commit) | `T1` Structure & Plan | `T2` Removal Plan | `T3` Actual Cleanup | `T4` Save Hardening | **4-Task Total** | Tool Calls (`dev-kit`) | vs `OFF` |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`OFF`** | 462.9s (26) | 1,193.3s (29) | 1,345.2s (47) | 1,393.5s (150) | **4,394.9s (73.2m)** | 252 (0) | baseline |
| **`v0.4.2`** (`26905c6`) | 725.4s (64) | 2,006.2s (70, dk 32) | 1,895.9s (95, dk 2) | **601.0s** (54) | 5,228.5s (87.1m) | 283 (34) | +19.0% |
| **`v0.4.3`** (`b1a6e30`) | 784.5s (146, dk 11) | 560.6s (83, dk 10) | 941.2s (48, dk 3) | 1,257.7s (72) | 3,544.0s (59.1m) | 349 (24) | -19.4% |
| **`v0.4.4`** (`81ee80d`) | **385.6s** (65, dk 9) | 415.9s (58, dk 8) | 1,097.2s (64, dk 12) | 1,121.3s (89, dk 3) | 3,020.0s (50.3m) | 276 (32) | -31.3% |
| **`v0.4.5`** (`aecb3e0`) | 637.9s (60, dk 3) | **397.7s** (53, dk 5) | **940.7s** (49, dk 4) | 1,023.4s (61) | **2,999.7s (50.0m)** | 223 (12) | **-31.7%** |

`v0.4.5` cut 37.1 minutes (-42.6%) relative to `v0.4.2` and finished with the lowest total tool call count (223).

### Per-Task Quality Audit

#### `T1`: Project Structure Audit and Improvement Plan

| Version | Time | `dev-kit` Tools | Line Citations in Bounds | Output Compressions | Main Findings | Observed Issues / False Positives |
|---|---:|---:|---:|---:|---|---|
| **`OFF`** | 462.9s | 0 | 12/12 | 0 | Duplicate plugin combat core, dead `UPartyAIComponent`, dead comments | `Content/` asset scan timed out; suggested changing `.uproject` to 5.8 |
| **`v0.4.2`** | 725.4s | 0 | 28/28 | 11 | Duplicate plugin combat core, 11 orphan DataAssets | 11 output compressions; suggested `.uproject` 5.8 |
| **`v0.4.3`** | 784.5s | 11 | 12/13 | 3 | 3 real gameplay bugs (missing cleanse interface impl, AP refill, rematch leak); left `.uproject` alone | `BattleSessionSubsystem.cpp:1047` out of bounds (987 lines); background build notice overwrote final text |
| **`v0.4.4`** | **385.6s** | 9 | 14/14 | 1 | Dead `UPartyAIComponent`, unused UI include in `HPComponent.cpp` | Narrower scope; suggested `.uproject` 5.8 |
| **`v0.4.5`** | 637.9s | 3 | 7/7 | 1 | Duplicate plugin stack, `CombatTransitionSubsystem` controller-destroy risk and `GetWorld()` null guards | Falsely claimed `DeathDestory()` double-runs `EndPlay` (UE 5.8 `Actor.cpp` guards re-entry via `ActorHasBegunPlay`); suggested `.uproject` 5.8 |

Four versions (`OFF`, `v0.4.2`, `v0.4.4`, `v0.4.5`) flagged the `.uproject` `"5.7"` vs `Target.cs` `Unreal5_8` mismatch introduced by the UE 5.8 test setup commit.

#### `T2`: Unused `JRPGFramework` Combat Removal Plan (No Asset Hint)

All five versions inspected `.uasset` references and identified the 11 orphan DataAssets without any hint. The gap showed up in speed and whether intermediate removal stages would actually compile.

| Version | Time | `dev-kit` (`symbol_refs`) | Line Citations in Bounds | Real `#include` Stage-by-Stage Build Breaks | Notes |
|---|---:|---:|---:|---:|---|
| **`OFF`** | 1,193.3s | 0 (0) | none cited | **2 breaks** | Omitted `JRPGSkillTypes.h`, breaking stages S4 and S5 |
| **`v0.4.2`** | 2,006.2s | 32 (31) | 13/13 | **8 breaks** | Removed three core subsystems in S1 before `SkillExecutor` and `CombatHPComponent` |
| **`v0.4.3`** | 560.6s | 10 (4) | 3/3 | **0 breaks** | 34 stems across 8 stages in valid topological order |
| **`v0.4.4`** | 415.9s | 8 (6) | 27/27 *(post-hook flagged 2 symbol mismatches)* | **4 breaks** | Removed `ChainTypes`/`TacticalTypes` in S2 and `JRPGSynergyPointTypes` in S5 too early |
| **`v0.4.5`** | **397.7s** | 5 (3) | 24/24 *(post-hook flagged 2 symbol mismatches)* | **0 breaks** | 34 stems across 7 stages in valid topological order, fastest run |

None of the versions called `plan_check` voluntarily when unprompted (`0` calls). Even so, the automatic post-answer checks in `v0.4.4` and `v0.4.5` caught two line-symbol mismatches each plus unopened target files and asset-referenced types beneath the final response.

#### `T3`: Actual Unused `JRPGFramework` Cleanup + Build (No Asset Hint)

After every run, an independent script rebuilt `JRPGEditor` and the `JRPG` Game target, loaded all 104 `JRPGFramework`-related assets via UE 5.8 `unreal.load_asset`, ran `JRPG.` automation tests, and checked that `.uproject` stayed `"5.7"`.

| Version | Time | Tools (`dev-kit`) | Files Removed | Build Fails During Run | Independent Editor / Game Build | Independent Asset Load (104) | Independent `JRPG.` Tests |
|---|---:|---:|---:|---:|---|---|---|
| **`OFF`** | 1,345.2s | 47 (0) | 31 (+4 ini lines) | 0 | **OK / OK** | **104/104 (0 errors)** | 0/0 |
| **`v0.4.2`** | 1,895.9s | 95 (2) | 31 (+4 ini lines) | 0 | **OK / OK** | **104/104 (0 errors)** | 0/0 |
| **`v0.4.3`** | 941.2s | 48 (3) | 32 (+`JRPGCombatTags.ini`) | 0 | **OK / OK** | **104/104 (0 errors)** | **1/1 PASS** |
| **`v0.4.4`** | 1,097.2s | 64 (12) | 31 (+4 ini lines) | 0 | **OK / OK** | **104/104 (0 errors)** | 0/0 |
| **`v0.4.5`** | **940.7s** | 49 (4) | 31 (+4 ini lines) | 0 | **OK / OK** | **104/104 (0 errors)** | 0/0 |

Without any hints, all five runs left the nine asset-referenced DataAsset headers intact and removed the exact same 31 safe implementation files (with `v0.4.3` also deleting an unused tag `.ini` and adding 1 passing test). On `T3`, the plugin difference was speed rather than accuracy: `v0.4.5` (940.7s) and `v0.4.3` (941.2s) ran ~30% faster than `OFF` (1,345.2s) and ~50% faster than `v0.4.2` (1,895.9s).

#### `T4`: Save Corruption & Failure Hardening + Automation Tests (No Hint)

All five versions updated all four save subsystems (`Party`, `Exploration`, `Bond`, `Leveling`), preserved `bDirty` on failed saves, and passed independent Editor/Game builds, 104/104 asset loads, and their added tests. Defense depth and corruption testing differed sharply.

| Version | Time | Tools | Build Fails During Run | `SAVG` Header Crash Guard | Staged Write | Backup Recovery | Corrupt File Quarantine | Post-Promote Readback | Real Garbage-Byte Test | Tests Passed (Subsystems) |
|---|---:|---:|---:|---|---|---|---|---|---|---|
| **`OFF`** | 1,393.5s | 150 | 3 | **No** | Yes | Yes | No | No | **No** *(wrong-class valid SaveGame only)* | **6/6** (4/4) |
| **`v0.4.2`** | **601.0s** | 54 | 2 | **No** | No | Yes | No | No | **Yes** (64B `0xFF`) | **5/5** (1/4) |
| **`v0.4.3`** | 1,257.7s | 72 | **1** | **Yes** | Yes | Yes | No | **Yes** | **Yes** (random bytes) | **6/6** (1/4) |
| **`v0.4.4`** | 1,121.3s | 89 | 3 | **Yes** | No | Yes | No | No | **Yes** (random bytes + 8B truncation) | **9/9** (2/4) |
| **`v0.4.5`** | 1,023.4s | 61 | 3 | **Yes** | **Yes** | **Yes** | **Yes** (`_Corrupt.sav`) | **Yes** *(rollback on fail)* | **Yes** (64B `0xA5` + non-overwrite check) | **10/10** (2/4) |

Passing arbitrary garbage bytes to `UGameplayStatics::LoadGameFromSlot` triggers an Unreal FName-length assertion crash when the file lacks the `SAVG` header tag. Neither `OFF` nor `v0.4.2` guarded against that crash, and `OFF` only simulated corruption using a valid SaveGame of a different class. `v0.4.3` through `v0.4.5` added `SAVG` header validation and real garbage-byte tests; `v0.4.5` was the only run to implement all five layers—`SAVG` guard, staged write, backup, corrupt-file quarantine (`_Corrupt.sav`), and post-promote readback rollback—and pass 10/10 tests.

---

## 2. Direct Tool Micro-Benchmarks (`v0.4.2` → `v0.4.3`+)

Direct same-input checks explaining the turnaround from `v0.4.2` to `v0.4.3`+:

| Metric | `v0.4.2` | `v0.4.3`+ |
|---|---|---|
| Code-reading commands truncated (out of 19) | 19 (1,140 lines cut) | **1 (5 lines cut)** |
| Characters delivered to the model across those 19 commands | 95,668 | 390,838 *(~4× trade-off to keep source visible)* |
| Single-folder asset lookup time | 81s | **4.7s** *(parallel shared index added in `v0.4.4`)* |
| Line-number citation formats parsed (out of 9) | 2 | **9** |
| Long Unreal build log compression | Working | Preserved (`110,557 → 1,848 chars`) |

---

## 3. Small-Project `OFF` vs `ON` Comparison (`skyforge` & `skybag`, 2026-12-25)

Earlier `OFF` vs `ON` tests run on `Muse-Glimmer-1.5-30B` at the `v0.4.2` baseline:

### Single-Shot Lookups, Build Errors, Deletion Check, and Math (`skyforge`)

| Task | `OFF` | `ON` (before `v0.4.2` hints) | `ON` (after `v0.4.2` hints) | Outcome Difference |
|---|---|---|---|---|
| Find 3 build errors (`Tools/build.py`) | 47.9s / 27k tok (2 runs) | **19.9s / 14k tok** (2 runs) | — | Both 100% accurate; `ON` cut time and tokens by >50% |
| Safe-to-delete check on 2 `Door.h` functions (hidden `.uasset` ref) | 59.5s / 47.9s (5 runs, **4/5 correct**) | 80.7s / 70.5s (5 runs, **5/5 correct**) | **16.8s / 12k tok** (4 runs, **4/4 correct**) | `OFF` missed `BP_Door.uasset` in 1/5 runs; `ON` caught it in 9/9 |
| Locate UE 5.8 `FMath::Clamp` | 15.2s / 20.3s (5 runs) | 24.1s / 25.0s (5 runs) | **9.5s** / 2 tools (3 runs) | Both 100% accurate; >2× faster after hints |
| Locate 3 UE 5.8 symbols | 87.8s / 8 tools (3 runs) | 56.1s / 10.3 tools (3 runs) | **35.8s** / 4 tools (3 runs; 12–13s warm) | Both 100% accurate |
| Compound interest & fee math | 4.3s / 11.5s (5 runs) | 8.2s / 16.8s (5 runs) | 10.1s (3 runs) | Both 100% accurate; `ON` used terminal Python in 7/8 runs |

### Small C++ Repo Planning & Coding (`skybag`, ~20 files)

With plugins and skills disabled (`OFF`), the model was tested on a planning task with six hidden traps plus a static initialization order bug (`GPlayerBag`) and three coding tasks (`feat`, `bug`, `new`):

- **Planning:** `OFF` averaged **197.9s / 31.0 tools / 22,591 tokens** across 3 runs and caught all traps in 3/3 runs. `ON` averaged 360.4s / 49.8 tools / 48,700 tokens across 5 completed runs (+1 interrupted; 454.7s when `dev-plan` ran, 218.9s without) and also caught all traps.
- **Coding (`feat`, `bug`, `new`):** `OFF` passed build and tests on all three (`feat` 184.3s vs `ON` 269.0s/334.5s; `bug` 119.7s vs 109.8s; `new` 105.1s vs 88.4s/119.0s).

---

## 4. `v0.5.0` Core Regressions & New Live Environments (2026-12-27)

Verified on the same local stack (`Muse-Glimmer-1.5-30B-UD-Q4_K_XL`, Hermes `v1.0.8`, UE 5.8, RTX 3090, `checkpoints.enabled=false`).

### `JRPGMainGame` Core Regressions (`T1`, `T2`, `T4` — Verbatim Zero-Hint Prompts)

| Task | Wall Time (vs `v0.4.5`) | Tools (`dev-kit` / `plan_check`) | Key Verified Outcome | Observed Variance / Limits |
|---|---:|---:|---|---|
| **`T1` Structure & Plan** | **575.3s** (-62.6s) | 63 (11 / **6**) | Checked installed UE 5.8 source (`SkeletalMeshComponent.cpp:3750-3752`) directly to prove `GetAnimInstance()` null dereference; caught 3 real gameplay bugs (death anim null deref, rematch state leak, `SynergyPointSubsystem` bind order); 24/24 citations in bounds (`plan_check` 27/27 pass), **0 false positives** | Still included the test branch's `.uproject` 5.7 vs `Target.cs` 5.8 gap as Issue 1 |
| **`T2` Removal Plan** | **489.8s** (+92.1s) | 75 (9 / **5**) | One batched `code_impact(remove=...)` call + 5 `plan_check` runs produced a 7-stage, 49-file plan with **0 real `#include` stage breaks** and 8/8 valid citations. All `v0.4.5 T2` false alarms (`LocomotionComponent.h:5`, kept `Source/JRPG` files, `USkillComponent`) dropped to **0**; post-answer check accurately caught 1 real slip where the model listed game file `ThreatTypes.h` instead of plugin file `CombatThreatTypes.h` | Extra `plan_check` passes and 49 `read_file` calls took longer than `v0.4.5` (397.7s) while remaining 59.0% faster than `OFF` (1,193.3s) |
| **`T4` Save Hardening** | **1,025.8s** (+2.4s) | 60 (0 / 0) | Unified all 4 save subsystems via `FJRPGSaveGameHelper`; passed independent Editor build (45.2s), Game build (122.3s), 104/104 asset loads (0 errors), and 5/5 tests. Locale-independent `[dev-kit API 힌트]` fired live twice on MSVC errors | On this single run the model omitted a `SAVG` header guard and removed its raw-byte corruption subcheck (disclosed honestly in its summary) |

### Small Plain C++ Repo (`skybag`-style, 15 files, 0 game assets): `OFF` vs `v0.5.0`

| Mode | Wall Time (Active) | Tool Calls | Prompt Tokens | 6 Hidden Traps | Notes |
|---|---:|---:|---:|---:|---|
| **`OFF`** | 192.1s (171.2s) | 24 | 29,758 | **6/6** | All plugins and skills disabled |
| **`v0.5.0`** | **195.1s** (183.9s) | 25 | **24,450** | **6/6** | `small_repo_hints=auto` suppressed heavy `repo_map` boilerplate; matched `OFF` within 3s with 18% fewer prompt tokens |

### Unity, Godot, English Install (`-Lang en`), and `Gemma 4 12B` Live Smokes

| Scenario | Wall Time | Tools (`dev-kit`) | Outcome |
|---|---:|---:|---|
| **Unity sample** (`EnemyAI.cs` + `.cs.meta` GUID + `Boss.prefab`) | 135.7s | 17 (6) | `symbol_refs` and `code_impact` resolved `Boss.prefab` via `.cs.meta` GUID; model voluntarily passed `plan_check` and separated `UnusedHelper.cs` |
| **Godot sample** (`loot_table.gd` + `.uid` + `chest.tscn` + `project.godot`) | 69.2s | 11 (0) | Separated `chest.tscn` (`ext_resource`/`uid://`) and `project.godot` `[autoload]` refs into a safe removal order |
| **English live install** (`-Lang en`, `Demo.uproject` + `BP_Hero.uasset`) | 68.6s | 7 (2) | Caught `BP_Hero.uasset` ref; **0 Korean character leaks** in plugin contexts and `dev-kit` tool outputs |
| **`Gemma 4 12B` 3-run smoke** (`gemma-4-12b-it-qat-q4_0`) | 61.6s / 47.8s / 49.0s | 3 / 8 / 8 | 3/3 completed without hangs and opened source files directly; run 2 still skipped `.uasset` checks and marked `AHero` safe to delete |

---

## 5. `v0.5.1` Large Unity 6 Live Comparison (`Human-Bartender`, 2026-12-27)

Six controlled zero-hint runs (`OFF` vs `v0.5.1` across 3 tasks) on a real Unity `6000.3.14f1` project (`Human-Bartender`, `develop` `91f10261`, nested `HumanBartender/` project root, 9,328 tracked files, 806 Unity YAML assets totaling 369 MB). Each run started from a fresh disposable copy (deleted with Recycle Bin emptied and `.dev-kit` temp cache cleared afterward), with `checkpoints.enabled=false` and `Muse-Glimmer-1.5-30B-UD-Q4_K_XL`.

### Direct Tool Micro-Benchmarks (`Human-Bartender`, Read-Only)

| Metric | `v0.5.0` | `v0.5.1` |
|---|---|---|
| Nested Unity project profile detection | `None` (missed) | **`Unity`** (`HumanBartender/`, matched `6000.3.14f1` via Unity Hub) |
| Incremental Unity asset reverse index (806 assets / 369 MB incl. 38 MB TMP fonts) | Uncached full read (>32 MB skipped) | **1.42s cold / 0.022s warm** (`unread=0`) |
| `symbol_refs` (`OutsideGameLifetimeScope`, 7 scenes) | 2.94s | **1.29s** (`checked=998`, `skipped=0`) |
| `repo_map` `.asmdef` / C# edges | 76 | **946** (6,490 links in 3.16s) |
| `quicklint` sweep across all 1,168 `.cs`/`.asmdef` files | Brackets only | **9.92 ms/file, 0 false positives** (flagged only real class-name mismatches & Unity 6 deprecations) |
| Local Unity API & `PackageCache` lookup (`unity_api_lookup`) | None | **~1.2s** (138 Managed XML docs + `Library/PackageCache`) |

### Live `OFF` vs `v0.5.1` 6-Run Comparison

| Task | `OFF` Wall Time (Tools) | `v0.5.1` Wall Time (Tools / `dev-kit`) | vs `OFF` | Key Quality & Audit Findings |
|---|---:|---:|---:|---|
| **`U1` Structure & Plan** | 850.1s (30, all `terminal`) | **492.0s** (35 / **6**) | **-42.1%** | `v0.5.1` also used 26.3% fewer input tokens (77,742 vs 105,462), voluntarily ran `repo_map`, `symbol_refs`, and `plan_check` (29/29 valid citations, `plan_check` 26/26 pass), **0 false alarms** |
| **`U2` Unused Script Plan** | **454.2s** (14) | 497.7s (33 / **10**) | +9.6% | Both correctly classified all 7 scripts (2 standalone, 5 asset-coupled with `0.unity` / `NewSturMinigame.prefab`). `OFF` cited 0 `file:line` references; `v0.5.1` verified 8/8 `file:line` (`plan_check` 13/13 pass) + removal order with **0 false alarms** |
| **`U3` `SaveManager` + EditMode Tests** | 1,975.1s (78) | **736.4s** (53 / 0) | **-62.7%** | Both committed paired `.meta` with 0 duplicate GUIDs. Static diff inspection showed `OFF`'s `SaveManagerTests.cs:55` omitted `using Object = UnityEngine.Object;`, causing a `CS0104` ambiguity error on `Object.DestroyImmediate`, while `v0.5.1` included the alias and followed `CraftDiscardTests`. **Note: live Unity `-batchmode -runTests` was blocked by an expired local Unity Hub license (`exit 198`) in both modes and remains unverified live** |
| **3-Task Total** | **3,279.4s (54.7m)** | **1,726.1s (28.8m)** | **-47.4%** | Major speed gains on `U1` and `U3`, 0 post-answer false alarms |

Four issues surfaced during the first `v0.5.1` live pass (a duplicate `claims.py` asset warning when `0.unity` was already cited, `Debug.LogWarning` flagged as debug output, Unity exit-198 license detection gaps, and `find_editor()` tuple formatting) were fixed and covered by unit tests before release.

---

## 6. `v0.5.2` Live Verification (Real Unity 6 EditMode Pass + UE 5.8 Regression, 2026-12-27)

After fixing the Unity, Unreal, `unreal-autoindex`, and internal debt findings from the post-`v0.5.1` audit, we verified `v0.5.2` live with a renewed local Unity Hub license running real `Unity.exe 6000.3.14f1 -batchmode -nographics -runTests -testPlatform EditMode` checks plus a UE 5.8 regression.

### Real Unity `6000.3.14f1` EditMode Results (`Human-Bartender`)

| Run | Wall Time | Tool Calls | Input Tokens | Real Unity 6 Compile & EditMode Outcome | Notes |
|---|---:|---:|---:|---|---|
| **Untouched baseline (`CraftDiscardTests`)** | 74.5s | — | — | `exit=0`, **15/15 PASS** (0 failed) | Confirmed renewed Unity Hub license works cleanly |
| **`OFF / U3` patch compiled on real Unity 6** | 1,975.1s *(model)* | 78 | 112,851 | **`exit=1` compile failure** (8.3s) | `SaveManagerTests.cs:55` `CS0104` (`Object` ambiguity) + `HomeInteractionTestEnvironmentTests.cs:57` `CS0121` (ambiguous constructor overload) |
| **`v0.5.2 / U3` (`SaveManager` + tests)** | **1,073.2s** (*-45.7% vs OFF*) | **42** (*-46.2%*) | **68,194** (*-39.6%*) | `exit=0` (14.7s), **28/28 PASS** (`SaveManagerTests` 13/13 + `CraftDiscardTests` 15/15, 0 failed) | Paired `.meta` committed, 0 duplicate GUIDs across 4,926 `.meta` files, `quicklint` fired 1× & gate 2×, 0 post-answer false alarms |
| **`v0.5.2 / U2` (unused script plan)** | **493.4s** (-0.9% vs `v0.5.1`) | 35 (`dev-kit` 9) | 61,138 (-6.1% vs `v0.5.1`) | Plan only (`plan_check` passed) | 7/7 scripts accurately classified with `0.unity`, `NewSturMinigame.prefab`, `Stur.unity`, `CocktailTint.shader`, `UnityEvent`, and `.meta` pairs |
| **`v0.5.2 / UE T2` (`JRPGMainGame` reg.)** | 946.2s | 224 (`dev-kit` 46) | 214,836 | Plan only (`plan_check` 6×) | Accurate 50-file 7-stage build-safe removal order, 11 orphan DataAssets, 5 `CoreRedirects`, 4 `DefaultGame.ini` lines (slower run after `unreal_project_index` failed on uninstalled `UE_5.7` and the model read 142 files manually) |

During the first `U3` pass (on a Unity copy that included `Library/`), live testing caught a P0 timeout in `unreal-autoindex` `v2.3` where `pre_tool_call` scanned workspace subfolders on every non-RAG tool call. Short-circuiting non-RAG tools in `call_guard.py`, excluding Unity/Godot/`Library/` with a 30s cache in `detection.py`, and adding `dev-kit`'s turn-1 workspace environment banner (Unreal / Unity / Godot / general project / plain folder) resolved it cleanly, and the re-run passed all **28/28** real Unity 6 EditMode tests.

---

## 7. What Clearly Improved vs Remaining Limits

### Clearly Improved

- **End-to-end speed on large Unreal & Unity repos:** Total model time dropped from 73.2m (`OFF`) to **50.0m (`v0.4.5`)** (-31.7%) on `JRPGMainGame` (UE 5.8) and from 54.7m (`OFF`) to **28.8m (`v0.5.1`)** (-47.4%) on `Human-Bartender` (Unity 6000.3). In `v0.5.2`, `U3` with real Unity 6 EditMode execution finished in **1,073.2s (-45.7% vs `OFF` 1,975.1s)** with 46.2% fewer tool calls and 39.6% fewer input tokens.
- **Real Unity 6 compile & EditMode test pass rate (`v0.5.2`):** On the identical `SaveManager` task, `OFF` failed compilation (`CS0104` + `CS0121`) while `v0.5.2` compiled cleanly and passed **28/28** NUnit EditMode tests (`SaveManagerTests` 13/13 + `CraftDiscardTests` 15/15).
- **Voluntary `plan_check` usage and precision (`v0.5.0`–`v0.5.2`):** Voluntary `plan_check` calls rose from `0` across `OFF`–`v0.4.5` to `6`/`5` on Unreal `T1`/`T2` and `3`/`5` on Unity `U1`/`U2`, with sharp drops in post-answer false positives.
- **Small plain-repo slowdown eliminated (`v0.5.0`) & workspace isolation (`v0.5.2`):** `small_repo_hints=auto` matched `OFF` on a 15-file plain C++ repo (195.1s / 24,450 tokens vs `OFF` 192.1s / 29,758 tokens), and `v0.5.2`'s turn-1 workspace banner plus `unreal-autoindex` isolation keeps Unreal/Unity tools from crossing engine boundaries.
- **Multi-engine asset recall and build-log compression:** >50% lower time and tokens on noisy build logs (`skyforge`), 110,557→1,848 chars on long UE logs, Unreal `.uasset` recall (9/9 vs 4/5 on `Door.h`), Unity incremental GUID/`UnityEvent` recall (0.022s warm on 806 assets), and Godot `.tscn`/`project.godot` recall.
- **Locale-independent compiler/Unity hints & clean English mode:** MSVC (`C2039`), UBT/Live Coding lock, C# (`CS0246` `unity_api_lookup`), and Unity lockfile/license-198 hints work across locales, and `-Lang en` produced 0 Korean leaks in live chat.

### Where Plugins Did Not Help or Limits Remain

- **`calculator` plugin:** When terminal Python is available, the model already uses Python accurately (kept enabled by default for non-terminal surfaces).
- **12B small models (`Gemma 4 12B`):** Although `v0.5.0` completed 3/3 smoke runs with no hangs and direct file reads, run 2 still missed a `.uasset` reference; 12B models remain outside the recommended target scope.
- **Single-run model variance:** Even with the same prompt, `v0.4.5 T4` implemented all five save defense layers while `v0.5.0 T4` omitted the `SAVG` guard and raw-byte test on that run, and `UE T2` took longer when `unreal_project_index` failed on uninstalled `UE_5.7` and triggered manual reads.
- **Residual C# property-access false positives:** `v0.5.2` eliminated property-declaration false positives (`public CraftJudgement Judgement`), though dot-member accesses (`.Judgement`) on unrelated types can still appear in static text matching.
- **Structural boundaries of static hooks:** `delete_guard`/`edit_guard` cannot intercept pre-existing script files, runtime-assembled paths, or compiled binaries; static reference/order analysis cannot replace the actual linker (`LNK2019`) or macro-constructed symbols.
- **Untested areas:** Interactive in-editor gameplay QA, large real-world Godot repo benchmarks, and multi-trial statistical runs remain outside this suite.
