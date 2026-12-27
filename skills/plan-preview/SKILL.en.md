---
name: plan-preview
description: "Write a content-named plan under Plan/ and preview it."
version: 0.5.2
author: Park Yong-seok, Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [planning, plan-folder, preview, desktop]
    related_skills: [dev-plan]
---

# plan-preview: a plan is a titled file in the project's plan folder, read in the preview pane

## When to Use

- "make a plan", "write a plan in the Plan folder", "show it in the preview", "only plan, do not change code"
- When the user wants the result **as a file, not in the chat**: a review of the code structure, a direction for refactoring, a study or work plan
- Call: `/plan-preview <what to do>`

The purpose is not to paste the whole plan into the chat but to **make a `<title>.md` file in the project's plan folder and read it in the preview pane on the right**. There is no HTML conversion and no rendering script: write the one plan file.

## How it differs from dev-plan

- This skill: general plans and analyses. No git repository and no script check needed. The only product is the plan file.
- `dev-plan`: a code change over several files in a fixed form (8 sections), checked by `plan_check` and then approved.
- For an implementation plan that needs approval, use `dev-plan` first. The plan file it makes can be opened in the preview with steps 2 and 3 of this skill.

## Rules

1. **Write the plan in English,** unless the user writes in or asks for another language: title, section titles, text and tables. Keep code, identifiers, file paths, commands and quoted lines as they are.
2. **Do not change code before approval.** When the user says "only plan", the plan file is the only file this skill makes.
3. **Facts come from tools.** Do not write structure or uses from memory or by guessing; use only results of `search_files`, `read_file` and `terminal`. Write sources as `file:line >> the text of that line`.
4. **Say where criteria come from.** The completion criteria of the whole goal come only from the user's words or a task sheet. If there are none, ask, or leave them "unconfirmed". You may propose how to check each step; mark such proposals `(proposed)`. Mark files and names to be made `(new)`.
5. **Make only what was asked for.** Add conversion steps, helper scripts or extra procedures only when the user asked for them. If the target (which project, which file) is unclear, take the current working folder and write that you assumed so.
6. **Open the plan file in the preview yourself.** Step 3 says how.

## Step 1. Investigate

Confirm the facts for the plan first. For code, find the files and symbols; for documents or settings, read the files. What you could not confirm stays "unconfirmed" in step 2.

After a long conversation was summarized or compacted, do not use details you confirmed earlier (who calls what, values, line numbers) from memory. Read the file again before writing them.

## Step 2. Write the plan file

Write the plan file with `write_file`. Do not use the fixed names `plan.md` or `Plan.md`.

Where:

- If the user gave a path, use it.
- Finding the project root: start at the current working directory and go up; the nearest folder with a project marker (such as `.git`, `package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `*.sln`, `*.uproject`, `ProjectSettings/ProjectVersion.txt`, `project.godot`) is the root.
- Plan folder: if the root already has one (also under a similar name such as `Plan/` or `plans/`), use it. Otherwise make `Plan/`. Never make two plan folders in one project.
- If you find no project root, write into the `Plan/` folder of the Hermes outbox: `$LOCALAPPDATA/hermes/outbox/Plan/` on Windows, elsewhere `$HERMES_HOME/outbox/Plan/` (`~/.hermes/outbox/Plan/` when `$HERMES_HOME` is not set).
- Inside a git repository, do not commit the plan file unless the user asks.

The file name (after the content):

- The title shows the goal or subject at a glance and means the same as the H1 title of the document. Examples: `lighting-improvement-plan.md`, `algorithm-review-plan.md`, `main-menu-ui-refactoring-plan.md`.
- Turn spaces into `-`. Drop characters a file system does not allow (`< > : " / \ | ? *` and control characters) or turn them into `-`. Remove dots and spaces at both ends. If it is long, keep only the key words.
- Before choosing the name, look through the files in the plan folder for one on the same subject.
- A plan that revises the same subject goes into the existing file. A plan on another subject does not overwrite an existing file; make a new one. If a file has the same name but another subject, add `-2`, `-3`.

The form (choose the sections you need; numbers and titles are free):

```markdown
# <title>

## Goal
## Current structure / sources   ← file:line >> text
## Problems                      ← a grade for each: bug / design problem / undecided
## Options                       ← only when there is a real choice; with pros, cons, risks
## Choice and reason
## Steps                         ← for each: files, what to do, how to check
## Not touched
## Risks and unconfirmed         ← also what you did not do (build, run, files not read)
```

If only an analysis was asked for, turn "Steps" into "Improvement plan"; for an implementation plan keep "Problems" short. Put what the user asked about (structure or bugs) first and group what you found besides after it.

Grades of problems (never grade up):

- **Bug**: you followed the path to the wrong result from start to end. If you cannot write in one sentence "in this situation → this code runs → this goes wrong", it is not a bug. If you did not run it, add "so it looks from the code; needs a run to confirm".
- **Design problem**: works now, but is hard to change or easy to break.
- **Undecided**: depends on files or settings you cannot read. Say what would decide it.
- A value or behavior that may be intended is not called a bug; write "confirm the intent". If a fix would change how it feels, say how.

## Step 3. Open the preview and verify

1. Call `desktop_preview(action="open", url="<absolute path of the plan file>", label="<plan title>")`. Write the path with slashes (`/`). When the plan changes, correct the plan file and `open` the same file again.
   - If `desktop_preview` is not in the tool list, it is loaded on demand. Find it with `tool_search` or `tool_describe`, then call it with `tool_call`.
   - If there is no such tool because this is not the desktop app, say that you cannot open it and give the absolute path of the plan file. Do not say that you opened it.
2. Confirm with `read_file` that the title and the sections of the plan file are complete. (The preview's `read` returns no text for a file tab, so use `read_file` for the content.)
3. Do not paste the whole plan into the chat. Give one paragraph with the main conclusion, the absolute path of the plan file, and what is unconfirmed. The preview exists only in the desktop app; when the file must go elsewhere, such as a messenger, add `MEDIA:<absolute path of the plan file>` as the last line.

## Step 4. Verify the sources again

Do this when the user asks for it, or when the plan has a problem graded "bug".

1. Compare every claim with the original again. Use a code index or search tool if there is one, otherwise read the file. If the index is old or finds nothing, read the file directly.
2. Reading the same line once more is no verification. Decide what code would have to exist if the claim were wrong, and look for it. Confirm claims about behavior (timing, state changes, notifications, missing cleanup) in the function body and at its callers, not in the declaration.
3. Correct wrong claims in the plan file, and record the outcome (confirmed / corrected / undecided) with the source in a "Verification" section. Do not drop them quietly: write one line, "the earlier X was wrong, because Y". If the order of the steps or the conclusion changes, correct that too.

## Pitfalls

- Do not conclude "nothing calls it", "it is not cleaned up" or "it sends no notification" from a search with no hits. Read the code to see whether another path (the parent class, a function called on a state change, the caller) does it.
- When a step sets a limit ("bug fix only", "values do not change"), read again at the end whether every item of the step keeps it. If one item mixes a bug fix with a structural change, split it into two steps.
- When you correct one place, correct the other sections that say the same (summary table, conclusion, completion criteria). Do not use numbers of another document ("1-3", "Phase 1") without explaining them.
- Do not paste the content of the plan file into the chat. Reading it in the preview is the point of this skill.
- `desktop_preview` opens only in the current window. In another window it must be opened again.
- Do not write secrets (.env and the like) into the plan file.
