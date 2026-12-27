---
name: code-review
description: Review, audit or analyze existing code (a folder, a module, a whole repository) for bugs and risks, with evidence a script re-checks. A bug names its input and wrong result; "unused / never called" claims are verified by the refs tool; shared variables get a read/write map first. Use for "review this code", "audit this module", "what is wrong with this project", 검토, 분석, 구조 봐줘. For judging one finished commit against its task, use bug-verdict instead. Works in any project folder (git or not), any language or engine.
---

# code-review: review existing code by evidence

Call: `/code-review <folder | file | empty for the whole repository>`

To compare a finished commit with its criteria, use `/bug-verdict`, not this skill. This one is for looking at **code as it is now**: "what do you think of this code", "review the structure", "are there bugs". It works with any language, engine or project, also outside a git repository. All it needs is Python 3.8 or later.

## Rules

1. **Only read the repository.** Apart from the one review file, create or change no file. The review file is made outside the repository (`~/.dev-kit`), so it does not clash with rules of other skills such as "read only", "make no files" or "plan only". Do not use git commands that change the repository (checkout, switch, restore, reset, stash, commit, merge, rebase, pull, clean). When you find a bug, write it down; do not fix it.
2. **A bug is stated as input and result.** If you cannot write "in this situation, this happens now, and that should happen", it is a risk or a guess, not a bug. Odd structure is not a bug. It goes into section 3 (cleanup).
3. **"There is none" is confirmed by a tool.** Say "nothing calls it", "it is unused" or "there are no references" only with the conclusion line of the `refs` tool. Do not search one name in one path and call it absent. `refs` also looks at assets such as Blueprints, prefabs and scenes.
4. **For a variable that several systems touch, make the table first.** For timers, state values, counters and caches that two or more systems touch, use the `state` tool to see which functions read and which change them. Always do so before you assess a state machine.
5. **Say first what blocked you.** Broken git, a build that fails, assets you cannot read: write it in section 0 and tell the user first. Do not recommend a large rewrite in that state. Without git, recommend a backup or `git init` before any fix.
6. **Ask about the context.** If you do not know whether the project is still going on or finished, and what the review is for, ask once before you start. Recommending a structural split for a finished project is usually too much.
7. **Do steps 1 and 4 even when you answer only in the chat.** If another skill is open too, the report may follow that skill's shape. Do not skip making the form (`new`) and the check (`check`) because it "looks heavy" or "only a report was asked for". If you really could not run it, start the answer with "I did not run the review check".
8. **Use only line numbers read from the original file.** Line numbers in `cat` or `sed` output over several files, or in a saved log, are numbers of that output. Open the original with `read_file`, or confirm with `grep -n`, for each line you quote.
9. **Reports, comments and document names are claims.** A folder named "Legacy" is no evidence that the code in it is unused.

## Step 1. Make the form

Run this in a terminal inside the repository. From elsewhere, add `--repo <repository path>` at the end.

```
python "${HERMES_SKILL_DIR}/scripts/review_facts.py" new [<folder or file>]
```

- If there is no `python`, use `python3`; on Windows, when neither exists, `py -3`.
- If `${HERMES_SKILL_DIR}` appears literally, replace it with the skill folder path you were given when this skill was loaded (the folder of this file).
- The output gives the path of the review file and the facts (target, HEAD, state of the working tree, number of code files, largest files). Do not edit the facts.
- If a line starts with `error:`, give that line to the user as it is and stop.
- **Projects without git, or with a broken one, are reviewed too.** The tool reads the files of the folder directly. But there is no way back and no history, so write that in section 0 and say it first in the report. If the error says that this is not a git repository, the folder is too wide, like a home folder. Pass the absolute path of the project folder with `--repo` (`repo` for the tools).

## Step 2. Collect facts

1. Call the `repo_map` tool without arguments. If the conversation's working folder is not the repository (in desktop chats it is often the home folder), pass `repo=<absolute repository path>` to every tool of this skill. Look at the languages, modules, hub files and test locations. Large files and hub files are where the review starts.
2. For every suspicious name, call `code_impact` with `target=<name>`. It gives definitions, uses and public surface as `file:line`.
3. **For every name you want to call unused**, call `symbol_refs` (in a terminal: `review_facts.py refs <name>`). Pass several names at once as `targets=[...]`; that is much faster than one call per name. To propose deleting a whole folder, pass the folder path. This also checks Unreal `.uasset`, Unity `.meta` GUID/`UnityEvent`, and Godot `.tscn`/`.tres`/`project.godot` references. Paste the conclusion line at the end into section 6 (tool records) and write `[refs Name]` in the item that makes the claim.
4. **For every variable that can change in two or more places**, call `shared_state` (in a terminal: `review_facts.py state <variable>`). Paste the table and its note lines into section 6 and write `[state variable]` in the item. Two functions that do the same kind of write are almost always a bug candidate. Follow the call path to see whether both run in one frame.
5. Read a suspicious function **completely**, not a piece of it. Then follow once to the end "which lines run in this situation". Before you report code that sets a value once (constructor, initialization), use `symbol_refs` to see whether **something applies that value again later**. The outcome becomes `- Input:` and `- Result:`.
6. When reviewing a whole repository, always read the project's **core feature code** (the feature its name or README speaks of). Name the core files you could not read in section 5. Do not say "no problem" after looking only at the structure around it.
7. When a suspicion depends on engine API signatures or runtime behavior, verify it in the installed source or with the dedicated tools (`unity_api_lookup`, `unity_log_tail`, `ue_log_tail`) instead of guessing.

### Before you write something down as a bug

Reading the same line once more is no confirmation. Decide **what code would have to exist if the claim were wrong**, and look for that code.

| You want to write | Look first at |
|---|---|
| "It is not handled", "it is not cleaned up" | Whether another path does it: the parent class, a function called on a state change, the caller |
| "The component is missing", "it is not assigned" | The constructors of parent and child, and Blueprints or prefabs. If you cannot read the assets: `possible` |
| "This branch never runs" | The real default value, and lines of the same function that `return` earlier |
| "Time is added twice", "it is too early" | **When** the function is called: the timer setup or the caller. It may be a callback after the wind-up has ended |
| "Everything stops", "everything is blocked" | What the condition really encloses. Often only the effect is blocked and the end timer keeps running |
| "A and B do not match" (player and enemy, server and client) | The common parent and each implementation, not the names. One of two similar names may be a thin class that only sends a signal |

- A claim about a condition and a claim about the constant in it are different claims. Give evidence for each.
- If a value or behavior may be intended, do not call it a bug. Write "confirm the intent" in section 5, and how it would feel different after a change.
- After the conversation was summarized or compacted, do not use names, values or line numbers from memory. Read the file again.

## Step 3. Fill in the review

Keep the section titles and numbers of the form. The form of an item:

```
### B1. The boss's waiting time lasts only half of its setting
- Confidence: certain
- Input: Recover state after the fight starts, BaseRecoveryDuration = 2.0
- Result: the next pattern starts after about 1 second → it should take 2 seconds
- Evidence: Source/Boss/PhaseComponent.cpp:93 >> StateTimeRemaining -= DeltaTime;
  Source/Boss/PhaseComponent.cpp:640 >> StateTimeRemaining = FMath::Max(0.f, StateTimeRemaining - DeltaTime);
  [state StateTimeRemaining]
```

| Section | What goes in | What it needs |
|---|---|---|
| 0. Blocked | What tools or the environment kept you from seeing. `none` if nothing | At least one line |
| 1. Bugs (B) | An input that gives a wrong result | Confidence; for `certain` input, result and evidence; for `possible` evidence |
| 2. Risks (R) | No symptom now, but it breaks when conditions change (dead hooks, return values that break a contract, values captured in a constructor) | Evidence |
| 3. Cleanup (D) | Works; only the structure should change. One line on what the change gains | Evidence |
| 4. Checked, not a problem (N) | Suspected and found to be fine | What you looked at to decide so |
| 5. Not confirmed | What would confirm it. Name the number (B3) when it decides whether a bug occurs | A bug named here cannot be `certain` |
| 6. Tool records | Conclusion lines and tables of `refs` and `state` | |

The confidence is exactly one of three words.

| Word | Meaning |
|---|---|
| `certain` | You can name the input and the wrong result and cited the lines of that path. You also confirmed that the input occurs with the default settings |
| `possible` | You see the path, but could not confirm that the input really arrives. This includes anything that needs an asset value, a non-default setting or a missing reference |
| `guess` | Only a suspicion. It needs no evidence |

Evidence is `file:line >> text copied from that line`. Do not write it from memory; copy it from the file. The copied text needs at least 6 letters.

### Common mistakes

- Writing "whether B3 occurs depends on an asset value" in section 5 and leaving B3 `certain`. The check refuses it. Lower the confidence.
- Calling it a bug only because two code paths overlap. Without a wrong result on screen or in a number it belongs in section 2 (risk).
- Deriving the result by logic alone: "the hook is not called → nothing is cleaned up → it runs forever". Along the real path of death something else may clean up first. If you did not follow it, it is `possible`.
- Searching only `#include` with the folder path and writing "no references". Class names must be searched too. `refs` does both.
- Stopping at "there are two state machines". What matters is whether both touch **the same variable**. `state` shows it.
- Listing 2 bugs and 10 structural remarks with the same weight. That is why there are sections.
- Recommending a large split for a finished project. Section 3 always says what the change gains, so the user can sort it out.

## Step 4. Check

```
python "${HERMES_SKILL_DIR}/scripts/review_facts.py" check <review file>
```

- It looks up every quoted line again, and sees whether `certain` has an input and a result, and whether negative claims have `[refs ...]` and a record that the tool was run.
- If it lists things to fix, **read the file again** for each one and correct it. Do not change a line number by guessing. If you cannot give evidence, lower the confidence. Do not delete a claim just to pass.
- If it lists things to look at again, the tool's record does not fit the claim. Read those places and correct the claim, or write in the item why they do not count.
- Repeat until it says `Check passed`. If something is left after three rounds, report it as it is.

## Step 5. Report

1. Section 0 (blocked) first, unless it is `none`.
2. The `certain` bugs with input, result and evidence. Then the `possible` ones.
3. Of risks and cleanup only the number and the titles. The details are in the review file.
4. The order you recommend: a way back (git) → certain bugs → risks → cleanup. Cleanup only if the project goes on.
5. Whether you built, ran or tested it, and which files you could not read. If you ran nothing, write "confirmed from the code only".
6. The path of the review file.

If the user asked about the structure, answer that first; if about bugs, those first; group whatever else you found after it. When something you said earlier turns out wrong, do not drop it quietly. Say in one line: "What I said about X was wrong. Reason: Y". When asked to review again, do not trust the claims of the earlier review either; read the originals again.

dev-kit compares every `file:line` in your answer with the present files once more. If places that do not match are listed under an answer, correct those first in the next one.

Do not write an overall remark such as "mostly well done" or "the structure is good in general". Write only what you looked at and what you could not see.
