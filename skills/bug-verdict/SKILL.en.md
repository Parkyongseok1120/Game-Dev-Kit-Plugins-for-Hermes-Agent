---
name: bug-verdict
description: Judge or review a finished commit or task and find bugs. Every verdict needs evidence (file, line and quoted text) that a script re-checks. Use for "review this commit", "grade this branch", "is there a bug in this change", 판정, 채점, 검수. Works in any git repository, any language or engine.
---

# bug-verdict: judge finished work by evidence

Call: `/bug-verdict <target>`

The target is a task ID (`T16`, `PROJ-12`, `#45`), a commit hash, a branch name or a range (`A..B`). Any git repository works, whatever the language, engine or project. All it needs is `git` and Python 3.8 or later.

## Rules

1. **Read only.** Apart from the one verdict file, create or change no file. Do not use git commands that change the repository (checkout, switch, restore, reset, stash, commit, merge, rebase, pull, clean). When you find a bug, write it down; do not fix it.
2. **No verdict without evidence.** If you could not check it, write `unchecked`. `unchecked` is not a fault. An unfounded `met` is.
3. **Reports, commit messages and comments are claims,** not evidence. "Tests pass" is true only when a log shows it.
4. **Do not judge your own work.** If you made the change in this conversation, tell the user that a new conversation has to judge it, and stop.
5. **Do not invent criteria.** They come from the task sheet, the issue or the user's words. If there are none anywhere, ask the user.

## Step 1. Collect the facts

Run this in a terminal inside the repository. From elsewhere, add `--repo <repository path>` at the end.

```
python "${HERMES_SKILL_DIR}/scripts/verdict_facts.py" facts <target>
```

- If there is no `python`, use `python3`; on Windows, when neither exists, `py -3`.
- If `${HERMES_SKILL_DIR}` appears literally, replace it with the skill folder path you were given when this skill was loaded (the folder of this file).
- If a line starts with `error:`, give that line to the user as it is and stop. Do not guess another target.

The output is the facts `[1]` to `[6]` and `[Next]`. A script took them mechanically from git, the task sheet and the logs. They hold no interpretation; interpreting is your part.

Check two things first.

- The `range judged` line and the `note:` lines of `[1]`. If this is not the range the user meant (the task has more commits, the whole branch should be judged), run it again with a branch name or `A..B`.
- The acceptance criteria of `[4]`. If it says there is no sheet or no criteria were found, find them in the sheet or the user's words and write one sentence in the title `### C1.` of the verdict file; add `### C2.`, `### C3.` in the same form for more. If the criteria are in a file of their own, you may run it again with `--criteria <file>`; if the sheet is elsewhere, with `--sheet <file>`.

## Step 2. Read

Read the content of the judged commit. Files in the working folder may belong to another branch, so do not take them as they are.

- The whole part of the task sheet. `[1]` gives its `file:line`.
- The whole change: `git show <commit>`, or `git diff <start>..<end>` for a range. The hashes are in `[1]`.
- Read each changed function completely, not only the diff hunk. `[Next]` shows an example of the `show` command, which prints a file of the judged commit with line numbers. The line numbers in your evidence are the numbers of this output. Change only the path and the line range of the example.
  - `FILE` alone prints the whole file, `FILE:120-180` that part
  - `--old` at the end prints the file before the change, `--find TEXT` only the lines with that text
  - files git does not manage, such as logs or task sheets, are read with the same command

## Step 3. Fill in the verdict

Open the verdict file named in `[Next]`. Fill in the two lines `- Verdict:` and `- Evidence:` of every item.

```
### C2. The total of an empty cart is 0.
- Verdict: not met
- Evidence: src/cart.py:14 >> return sum(prices) / len(prices)
  old:tests/test_cart.py:31 >> assert total([]) == 0
```

The verdict is exactly one of four words.

| Word | Meaning |
|---|---|
| `met` | You saw evidence that it is so |
| `not met` | You saw evidence that it is not so |
| `unchecked` | You got evidence for neither. Write in section 5 what would settle it |
| `n/a` | It does not apply to this change. Write the reason in place of the evidence |

Evidence is one per line, in three forms only.

- `file:line >> text copied from that line`: a file of the judged commit. Log files are written the same way.
- `old:file:line >> text`: a line of the file before the change. Use it for deleted lines.
- `facts[number]`: that section of the output of step 1. The number is 1 to 6.

The copied text needs at least 6 letters. Do not write it from memory; copy it from the `show` output. It need not be the whole line, only a part that is found on that line.

### How to judge

For every item, first ask **"if this were not true, where would it show?"** and look there. Do not collect evidence that it is right; look for evidence that it is wrong. If you looked everywhere and found none, it is `met`. If you could not look everywhere, it is `unchecked`.

| Item | Where to look |
|---|---|
| A criterion that the build and tests pass | `facts[6]`. Without a log written in this range (including Unity `-testResults` NUnit XML) it is `unchecked`. The "latest log" may be another commit's result. If a new test is "not in this log", that test never ran. |
| A criterion that asks for tests | The list of new tests in `facts[5]` and the bodies of those tests. Read whether they really check the case the criterion names. A test with the right name that checks something else is `not met`. |
| A criterion about behavior | The whole changed function. Follow which lines the input named by the criterion goes through. |
| P1 is it the same work | `facts[4]`. If the sheet's files and identifiers hardly appear, read the diff and decide whether other work was done instead. |
| P2 range | `facts[2]`. If the starting commit is not in the base branch, or commits lie before the range, check whether the task forbids that. If it does not, it is `n/a`. |
| P3 existing tests | The removed assertions, changed assertions, new returns and skip marks of `facts[5]`. If there is even one, read that line and see whether the task or the commit message gives the reason. |
| P4 test cases | Pair every case the task lists with the line of a new test that checks it. A case without a partner makes it `not met`. |
| P5 fails before the change | `met` only with a record (log, command output) that the new tests failed on the code before the change. Otherwise `unchecked`. Do not run them yourself. |
| P6 done differently | If you found something that differs from the task, see whether the commit message in `facts[2]` states it. If you found nothing, it is `met` and the evidence is `facts[4]`, which you compared with. |
| P7 unrelated changes | "changed but not named in the sheet" in `facts[3]` and `facts[4]`. Read the diff of those files. Test files, declaration files, and Unity paired `.meta` files are usually related; conversely, flag missing paired `.meta` files on Unity adds, moves, or deletes. |

### Bugs found (section 3 of the verdict)

A bug is "some input gives a result that differs from the criteria or the intent". Taste, names and better structure go into section 4 (suggestions).

- `certain`: you can name the input and the wrong result, and cite the lines of that path.
- `possible`: you see the path, but could not confirm that the input really arrives.
- `guess`: only a suspicion.

If there is no bug, write `none` and one line on what you read to decide so.

## Step 4. Check

Run the `check` command shown in `[Next]`. It looks up every quoted line again and finds verdicts without evidence and empty items.

- If it lists things to fix, **read the file again** for each one and correct it. Do not change a line number by guessing.
- If you cannot give evidence, change the verdict to `unchecked`. Do not delete evidence or make a verdict kinder just to pass.
- Repeat until it says `Check passed`. If something is left after three rounds, report it as it is.
- If it says the repository has changed, tell the user what changed.

## Step 5. Report

1. Paste the table and the totals of the `check` output as they are.
2. For each `not met` item: its number, a one-line reason, one line of evidence.
3. The bugs found, by confidence.
4. For each `unchecked` item: what would settle it.
5. The path of the verdict file.

Do not write an overall remark such as "mostly well done". If asked for a score, give `number met / (all - n/a)`, separately for the criteria and the procedure.
