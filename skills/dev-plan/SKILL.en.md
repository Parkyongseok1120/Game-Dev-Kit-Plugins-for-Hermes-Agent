---
name: dev-plan
description: Plan a code change before writing it, in a fixed form that a script checks against the repository (files, identifiers, quoted lines, criteria, options). Use for "plan this change", "design before coding", 계획, 설계, and before any task that touches more than one file. Works in any project folder (git or not), any language or engine.
---

# dev-plan: plan before changing code, and have a script check the plan

Call: `/dev-plan <task ID or what to do>`

It works with any language, engine or project, also outside a git repository. All it needs is Python 3.8 or later.

## Rules

1. **Do not change code before approval.** The plan file is the only file this skill makes. Do not create or change files of the repository, and do not use git commands that change it.
2. **Facts come from tools.** Do not write structure, dependencies or uses from memory or by guessing. Use only the output of `repo_map` and `code_impact`, or files you read yourself.
3. **Write sources as `file:line >> the text of that line`.** Copy the text from the file. A script looks the line up again.
4. **Mark what does not exist yet.** `(new file)` after the path of a file to be made, `(new)` after the backticks of a name to be made, `(external)` for names of an engine or library. Once per name in the whole plan is enough.
5. **Do not invent completion criteria.** They come from the task sheet, the issue or the user's words. If there are none, ask the user.
6. **Write the plan in English,** unless the user writes in or asks for another language. Keep the section titles and numbers of the form. Keep code, identifiers, file paths, commands and quoted lines as they are.

## Choosing Quick vs Full Path

- **Quick plan (≤ 5 files, single module, focused bug fix):** Skip Step 1 (`plan new` file creation) and the full 8-section template. Read the target files directly, draft a compact 4-section plan (1. Goal & criteria, 2. Evidence `file:line >> text`, 3. Steps `### S1.` with `- Files:` / `- Change:` / `- Check:`, 4. Risks & unknowns), validate it once with `plan_check(draft="<draft>")`, and ask for approval.
- **Full plan (multi-module refactor, bulk removal, architecture change, or task-ID gate registration):** Follow Steps 1–5 with the full 8-section template below.

## Step 1. Make the form

First call the `plan_check` tool with `action="new"` and `title="<task ID or title>"` (add `repo=<absolute repository path>` when outside the repository). This avoids terminal checkpoint delays. Fall back to the terminal command only if the `plan_check` tool is unavailable.

```
python "${HERMES_SKILL_DIR}/scripts/dev_kit.py" plan new <task ID or title>
```

- If there is no `python`, use `python3`; on Windows, when neither exists, `py -3`.
- If `${HERMES_SKILL_DIR}` appears literally, replace it with the skill folder path you were given when this skill was loaded (the folder of this file).
- The output names the plan file. When the task sheet of the ID was found, section 1 already holds the criteria `C1, C2, ...`.
- If a line starts with `error:`, give that line to the user as it is and stop. If it says that this is not a git repository, the folder is too wide, like a home folder; pass the absolute path of the project folder with `--repo`.

## Step 2. Collect facts

1. Call the `repo_map` tool without arguments. If the conversation's working folder is not the repository, pass `repo=<absolute repository path>` to every tool of this skill. Look at the languages, modules, hubs, test locations, and build and test commands.
2. Once you see where to change, call `repo_map` with `focus=<file or module>`. It shows what that uses, what uses it, files that used to change together, and related tests. When the plan removes or renames things, call `symbol_refs` once with all the names (`targets=[...]`): it also shows the assets that use them. When the plan removes several files or types, pass all of them to `code_impact` in one call (`remove=[...]`): it shows what outside the list still uses them, and an order of removal that keeps a build after every step working.
3. For every function, type or variable to change, call `code_impact` with `target=<name>`. It gives definitions, uses and public surface (replication, RPC, serialization, exports) as `file:line`.
4. Open the file itself for every line you will use in the plan. After the conversation was summarized or compacted, do not use names, values or line numbers from memory; read them again.
5. When you build on claims from a review or an older plan, check those lines in the original again too. If one is wrong, tell the user instead of quietly leaving it out.
6. When a problem rests on how an engine or library function behaves, open that function in the installed source and write it in section 2 as `<absolute path>:line >> text`. In a Unity project, use `unity_api_lookup` to check installed editor/package signatures and `unity_log_tail` for recent compile or test errors. If there is no source, or you could not check it, say so in section 8.

## Step 3. Fill in the form

Open the plan file and fill every `< >`. Do not change the section titles and numbers or the form `### S1.`.

| Section | What to write |
|---|---|
| 1. Goal and completion criteria | One or two sentences of goal. Criteria one per line: `- C1. ...` |
| 2. Current structure | Facts from step 2, each with its source `file:line >> text` |
| 3. Options | Two or more: `### Option A.`, `### Option B.` with change, pros, cons, risks |
| 4. Choice and reason | The option chosen and why |
| 5. Steps | Under `### S1. title`: `- Files:`, `- Change:`, `- Check:`, `- Harm check:`, `- Meets:`. At most 5 files per step |
| 6. Not touched | Files and behavior that will not change |
| 7. What could break and how to check | Look for it in the uses and public surface from `code_impact` |
| 8. Unknowns, questions | What you could not confirm. If there really is nothing, `none` and why |

- Every criterion needs at least one step that meets it, and that step's `Check:` names a command or a test.
- Put the command of `Check:` in backticks.
- `Harm check:` says how to see that **the original harm is gone** after the fix. For a step against "saves are overwritten", look at whether the save survives, not whether a log line appears. Write `none` when the step fixes no harm.
- Before you write "unused", "no references" or "orphan", look the name up with `symbol_refs`; the check looks for that record. If only code was searched, give the limit: "unused in C++, assets not checked".
- A step that goes on "when the search finds nothing" first runs the same search for one name that is surely there. Assets store names without the U/A/F prefix, so a search with the prefix always finds nothing.
- Open the files that will change or go before you write the plan. The check lists the ones you did not open as a note.
- To check removal steps with a build, arrange them in the order that `code_impact remove=[...]` gave, with the files in `[ ]` in one step (a step that only removes may have more than 5 files). In any other order, do not build in the removal steps; build once after everything is gone.
- In a Unity project, include paired `.meta` files and GUID/`UnityEvent` checks via `symbol_refs`/`code_impact` in any step that deletes or moves files or folders. In a Godot project, check `.tscn`/`.tres`/`.uid` and `[autoload]` references in `project.godot`.
- Separate bug fixes from structural changes into different steps. Mixed in one step, nobody can tell what changed the behavior.
- If a step or section 6 sets a limit ("values do not change", "bug fix only"), read all steps again at the end to see that they keep it.
- If a behavior may be intended, ask in section 8. Say also how the feel or the result would change.
- When you correct one place, correct every other place that says the same (the reason in section 4, section 7, the summary).

## Step 4. Check

Call the `plan_check` tool with `plan=<label>`. Without the tool, run it in a terminal.

```
python "${HERMES_SKILL_DIR}/scripts/dev_kit.py" plan check <label>
```

- If `ok` is false or it lists things to fix, **read the file again** for each one and correct the plan. Do not delete sources or drop criteria just to pass.
- "Related files not mentioned" is a note, not an error. Look at each: if it must change, add it to a step; if not, write it in section 6.
- Repeat until the check passes. If something is left after three rounds, report it as it is.

## Outside a git repository

`plan new` and `plan check` read the files of the folder directly when git is missing or broken, and check the same things. Three things differ.

1. There is no way back. Write that in section 8 and tell the user first to make a backup or run `git init` before changing anything. When git is broken (there is a .git that cannot be read), say so before the plan.
2. Without history there are no "files that change together". Use the uses from `code_impact` instead.
3. Without commits, `plan use` (registering with the gate) does not work. After approval, go through the steps of section 5 in order yourself.

If you wrote the plan directly into the project's plan folder, pass that file path to `plan check`. Where dev-kit cannot be used, compare at least the quoted lines with `python "${HERMES_SKILL_DIR}/scripts/verify_plan_quotes.py" <plan file> --root <project folder>`, and do not say that the check passed.

## Step 5. Get approval

1. Let the user see the plan file. If there is a preview tool (`desktop_preview`), open it first: `desktop_preview(action="open", url="<absolute path of the plan file>", label="<task ID>")` (path with slashes). If it is not in the tool list, find it with `tool_search`. Where the tool does not exist, do not say you opened it; give the absolute path of the plan file.
2. **Do not copy or re-print the entire plan file in chat.** In your reply, include only: (a) the plan file path, (b) the chosen option and reason in one paragraph, (c) a compact step list (ID, title, files), (d) the `plan_check` result table, and (e) the questions from section 8.
3. When the user approves, register it. From then on the gate reports files outside the plan and the steps left.

```
python "${HERMES_SKILL_DIR}/scripts/dev_kit.py" plan use <label>
```

The user may also register it with `/dev plan <label>`. Without approval, wait and do not change code.

## A plan written elsewhere

If you were given a plan file in this form by the user or a larger model, skip steps 1 to 3 and start at step 4. A plan that passed the check is only carried out, step by step. If you must do something differently, stop and tell the user.
