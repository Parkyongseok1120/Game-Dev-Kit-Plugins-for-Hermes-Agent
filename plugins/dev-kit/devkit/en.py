"""English for the sentences written in Korean in the code (the verdict facts, form and check): `msg.tr(korean)`."""
from __future__ import annotations

import re

EN = {
    "브랜치 %s 전체 (%s와 갈라진 곳부터 끝까지)": "the whole branch %s (from where it left %s to its tip)",
    "브랜치 %s의 끝 커밋 하나 (이 브랜치는 이미 %s에 들어 있어 갈라진 곳이 없다. 전체를 보려면 범위 A..B로 준다)":
        "only the last commit of branch %s (the branch is already in %s, so there is no fork point; give a range A..B to see all of it)",
    "브랜치 %s의 끝 커밋 하나 (기준 브랜치가 없거나 이 브랜치와 이어져 있지 않다)":
        "only the last commit of branch %s (there is no base branch, or it is not connected to this one)",
    "범위 '%s'의 양쪽을 커밋으로 찾지 못했다.": "Could not find both sides of the range '%s' as commits.",
    "범위의 왼쪽(%s)이 오른쪽의 조상이 아니어서, 둘이 갈라진 커밋 %s부터 본다.":
        "The left side of the range (%s) is not an ancestor of the right side, so this starts at their fork point %s.",
    "범위 %s": "range %s",
    "커밋 하나": "one commit",
    "제목에 '%s'이(가) 있는 커밋 %s": "commits with '%s' in the title: %s",
    "하나": "one",
    "%d개 (이어져 있다)": "%d (consecutive)",
    "제목에 '%s'이(가) 있는 커밋이 %d개 더 있다 (%s%s). 사이에 다른 커밋이 있어 이 판정에 넣지 않았다. 같이 판정하려면 대상을 범위(A..B)나 브랜치 이름으로 준다.":
        "There are more commits with '%s' in the title: %d (%s%s). Other commits lie between, so they are not part of this verdict. To judge them together, give a range (A..B) or a branch name.",
    "이름에 '%s'이(가) 있는 브랜치 %s의 끝(%s)은 판정하는 커밋이 아니다. 그 브랜치 전체를 판정하려면 대상을 %s(으)로 준다.":
        "The tip of the branch with '%s' in its name, %s (%s), is not the commit being judged. To judge that whole branch, give %s as the target.",
    "제목에 %s가 있는 커밋이 없어서, 이름에 이 ID가 있는 브랜치 %s를 판정한다.":
        "No commit has %s in its title, so the branch with this ID in its name, %s, is judged.",
    "'%s'을(를) 커밋, 브랜치, 범위로 찾지 못했고, 제목이나 브랜치 이름에 이 ID가 있는 것도 없다.":
        "'%s' is not a commit, a branch or a range, and no title or branch name contains this ID.",
    "%s: 상태 파일이 없다 (%s). 먼저 facts를 실행한다. facts에 --out을 썼으면 같은 --out을 쓴다.":
        "%s: no state file (%s). Run facts first. If facts was given --out, use the same --out.",
    "--from '%s'을(를) 커밋으로 찾지 못했다.": "--from '%s' is not a commit.",
    "%s, 시작은 --from %s": "%s, starting at --from %s",
    "판정할 커밋이 없다 (%s). 범위의 시작과 끝이 같다.":
        "There is no commit to judge (%s). The range starts and ends at the same commit.",
    "기준 파일을 읽지 못했다: %s": "Could not read the criteria file: %s",
    "# 판정 사실: 스크립트가 git, 지시서, 로그에서 뽑은 값이다. 해석은 들어 있지 않다.":
        "# Verdict facts: taken by a script from git, the task sheet and the logs. No interpretation is included.",
    "[1] 대상": "[1] Target",
    "- 과제: %s / %s (지시서 %s:%d)": "- task: %s / %s (sheet %s:%d)",
    "- 판정 기준 파일: %s": "- criteria file: %s",
    "- 과제: %s / 이 ID가 제목에 있는 문서를 찾지 못했다 (--sheet나 --criteria로 알려 줄 수 있다)":
        "- task: %s / found no document with this ID in a heading (--sheet or --criteria can name one)",
    "- 과제 ID: 없음. 판정 기준은 사용자에게 받거나 --criteria 파일로 준다.":
        "- task ID: none. Get the criteria from the user, or pass them with --criteria.",
    "- 판정 범위: %s": "- range judged: %s",
    "    %s..%s, 커밋 %d개": "    %s..%s, %d commits",
    "(처음)": "(start)",
    "    ... 외 %d개": "    ... %d more",
    "- 범위의 끝을 가리키는 브랜치: ": "- branches that point at the end of the range: ",
    "없음": "none",
    "- 주의: ": "- note: ",
    "- 주의: 같은 ID의 제목이 다른 곳에도 있다: %s. 그쪽이 맞으면 --sheet로 알려 준다.":
        "- note: a heading with the same ID exists elsewhere too: %s. If that is the right one, name it with --sheet.",
    "- 주의: 범위에 병합 커밋이 있다.": "- note: the range contains a merge commit.",
    "[2] 브랜치와 커밋": "[2] Branch and commits",
    "- 기준 브랜치: %s (%s, %s)": "- base branch: %s (%s, %s)",
    "- 범위의 시작 커밋 %s이(가) %s에 들어 있는가: %s": "- is the first commit of the range, %s, in %s: %s",
    "예": "yes",
    "아니요 (%s에 없는 커밋 위에 쌓였다)": "no (it is built on a commit that %s does not have)",
    "- %s 이후 범위 끝까지의 커밋: %d개 (판정 범위 안 %d개, 범위 앞 %d개)":
        "- commits after %s up to the end of the range: %d (%d inside the range, %d before it)",
    "    범위 앞: ": "    before the range: ",
    "- 범위의 끝이 이미 %s에 들어 있다.": "- the end of the range is already in %s.",
    "- 기준 브랜치를 찾지 못했다. --base로 알려 주면 브랜치에 관한 사실이 나온다.":
        "- found no base branch. Name one with --base to get the facts about the branch.",
    "- 범위 안에 다른 ID로 시작하는 커밋 제목이 있다: ": "- commit titles in the range that start with another ID: ",
    "- 브랜치 %s 생성: %s (범위의 끝 커밋보다 %s %s)": "- branch %s created: %s (%s %s the last commit of the range)",
    "먼저": "before",
    "뒤": "after",
    "- 커밋 메시지:": "- commit messages:",
    "      (본문 없음)": "      (no body)",
    "      | ... 외 %d줄": "      | ... %d more lines",
    "      (본문 %d줄)": "      (body of %d lines)",
    "- 지금 작업 트리: %s / 현재 브랜치 %s (%s)": "- working tree now: %s / current branch %s (%s)",
    "깨끗함": "clean",
    "커밋되지 않은 변경 %d개": "%d uncommitted changes",
    "[3] 바뀐 파일 (판정 범위 전체)": "[3] Changed files (the whole range)",
    "    종류       +줄   -줄  상태  파일": "    kind       +lines -lines status file",
    "- 합계: ": "- total: ",
    "%s %d개 (+%d -%d)": "%s %d (+%d -%d)",
    "바뀐 파일 없음": "no changed files",
    "[4] 지시서와 비교 (지시서 글에서 기계적으로 뽑았다)": "[4] Compared with the task sheet (taken from its text by pattern)",
    "- 지시서가 없다. 판정 기준은 사용자의 말, 이슈 본문, 커밋 메시지에서 가져와 판정문의 C 항목으로 적는다.":
        "- there is no task sheet. Take the criteria from the user's words, the issue or the commit message, and write them as C items in the verdict form.",
    "- 지시서에 나온 저장소 파일 %d개 중 이 범위에서 바뀐 것: %d개 (지시서는 읽기만 할 파일도 적으므로, 안 바뀐 파일이 곧 잘못은 아니다)":
        "- of %d repository files named in the sheet, changed in this range: %d (a sheet also names files that are only to be read, so an unchanged file is not a fault by itself)",
    "    바뀜: ": "    changed: ",
    "    안 바뀜: ": "    not changed: ",
    "    저장소에 없는 파일 (저장소 밖의 파일이거나, 만들라고 했는데 만들지 않은 파일): ":
        "    not in the repository (outside it, or asked for and not created): ",
    "- 지시서에 없는데 바뀐 파일: ": "- changed but not named in the sheet: ",
    " ... 외 %d개": " ... %d more",
    "- 지시서의 `코드 표기`에 나온 식별자 %d개 중 추가된 줄에 나오는 것: %d개 (문제 설명 부분은 뺐다)":
        "- of %d identifiers in the sheet's `code marks`, found in added lines: %d (the problem description is left out)",
    "    나옴: ": "    found: ",
    "    안 나옴: ": "    not found: ",
    "- 완료 기준 (판정문의 항목 번호):": "- acceptance criteria (item numbers of the verdict form):",
    " [세부: %s]": " [details: %s]",
    "- 지시서가 요구한 테스트 경우 (글에서 센 추정값): %d개":
        "- test cases the sheet asks for (an estimate counted from its text): %d",
    "- 지시서에서 완료 기준으로 표시된 부분을 찾지 못했다. 지시서 %s:%d-%d를 읽고 기준을 판정문의 C 항목으로 직접 적는다.":
        "- found no part of the sheet marked as acceptance criteria. Read %s:%d-%d and write the criteria as C items in the verdict form.",
    "[5] 테스트 변경": "[5] Test changes",
    "- 새로 추가된 테스트: %d개 (테스트 함수 하나가 여러 경우를 검사할 수 있다)":
        "- newly added tests: %d (one test function may check several cases)",
    ", 단언 %d개": ", %d assertions",
    "- 전부터 있던 테스트에서 지워진 단언: %d개": "- assertions removed from tests that existed before: %d",
    "    이전:%s:%d >> %s  (테스트: %s)": "    old:%s:%d >> %s  (test: %s)",
    "함수 밖": "outside a function",
    "- 전부터 있던 테스트에서 내용이 바뀐 단언: %d개": "- assertions changed in tests that existed before: %d",
    "    이전:%s:%d >> %s": "    old:%s:%d >> %s",
    "      바뀐 뒤: %s:%d >> %s": "      now: %s:%d >> %s",
    "전부터 있던 함수 안에 새로 생긴 return": "new returns inside functions that existed before",
    "이번에 새로 만든 함수 안의 중간 return": "early returns inside functions added now",
    "- %s (return false 제외, 같은 함수에서 뒤에 단언이 남는 것): %d곳":
        "- %s (without return false; assertions follow in the same function): %d",
    "      테스트: %s / 이 줄 뒤 같은 함수의 단언 %d개 / %s":
        "      test: %s / %d assertions after this line in the function / %s",
    "감싼 조건: ": "condition around it: ",
    "조건 없이 함수 본문에 있다": "directly in the function body, without a condition",
    "- 건너뛰기 표시나 주석 처리된 단언이 새로 생긴 줄: %d개": "- lines with a new skip mark or a commented-out assertion: %d",
    "- 지워진 테스트 파일: ": "- deleted test files: ",
    "- 테스트가 함께 들어 있는 코드 파일 (테스트 함수 안만 보았다): ":
        "- code files that also contain tests (only the test functions were looked at): ",
    "- 함수 경계를 알아보지 못한 테스트 파일 (return 검사를 하지 못했다): ":
        "- test files whose function limits were not recognised (returns were not checked): ",
    "- 이 스크립트는 새 테스트를 수정 전 코드로 돌려 보지 않는다.":
        "- this script does not run the new tests against the code before the change.",
    "[6] 빌드·테스트 로그 (%s)": "[6] Build and test logs (%s)",
    "로그 폴더 없음": "no log folder",
    "- 로그 파일을 찾지 못했다. 다른 곳에 있으면 --logs <폴더나 파일>로 알려 준다.":
        "- found no log file. If they are elsewhere, name the place with --logs <folder or file>.",
    "%s, 범위의 끝 커밋 %s %s": "%s, %s %s the last commit of the range",
    "전": "before",
    "후": "after",
    "- 이 범위의 빌드 로그 (이름에 과제 ID가 있거나, 범위의 시작 커밋 뒤부터 끝 커밋 사이에 쓰인 것): %d개":
        "- build logs of this range (the task ID is in the name, or written between the first and the last commit of the range): %d",
    "    %s (%s) 결과: %s, error 줄 %d개, warning 줄 %d개":
        "    %s (%s) result: %s, %d error lines, %d warning lines",
    "      컴파일된 파일: ": "      compiled files: ",
    "- 이 범위의 테스트 로그 (같은 조건): %d개": "- test logs of this range (same rule): %d",
    "- 가장 최근 테스트 로그 (이 범위에서 쓰인 것이 아니다. 다른 커밋의 코드로 돌린 결과일 수 있다):":
        "- the latest test log (not written in this range; it may be the result of another commit's code):",
    "    %s (%s) [%s] 성공 %d / 실패 %d%s": "    %s (%s) [%s] passed %d / failed %d%s",
    " / 빌드 ": " / build ",
    "      실패: ": "      failed: ",
    "      (합계 줄만 있고 테스트별 결과가 없다. 새 테스트가 돌았는지는 이 로그로 알 수 없다)":
        "      (only totals, no result per test: this log cannot tell whether the new tests ran)",
    "      새 테스트 %s: %s": "      new test %s: %s",
    "- 알아볼 수 있는 테스트 결과가 든 로그가 없다.": "- no log contains test results that could be recognised.",
    "- 형식을 알아보지 못한 로그: %s (%s) error 줄 %d개, warning 줄 %d개":
        "- log of an unknown format: %s (%s) %d error lines, %d warning lines",
    "[다음]": "[Next]",
    "- 판정문 파일: %s%s": "- verdict file: %s%s",
    " (새로 만든 틀)": " (a new form)",
    " (이미 있어서 그대로 두었다. 새 틀이 필요하면 --new)": " (already there, left as it is; use --new for a new form)",
    "- 이 사실은 %s 에도 있다.": "- these facts are also in %s",
    "- 판정 대상 커밋의 파일을 줄 번호와 함께 읽는 명령. 아래는 바뀐 파일 하나의 예다. 파일 경로와 줄 범위를 바꿔 쓴다.":
        "- the command that reads a file of the judged commit with line numbers. Below is an example with one changed file; replace the path and the line range.",
    "  줄 범위를 빼면 파일 전체, 끝에 --old를 붙이면 바뀌기 전 파일, --find 글자를 붙이면 그 글자가 있는 줄만 나온다.":
        "  Without a line range it prints the whole file; --old at the end gives the file before the change; --find TEXT only the lines with that text.",
    "- 판정 대상 커밋의 파일을 줄 번호와 함께 읽는 명령. 파일경로 자리에 읽을 파일을 쓴다 (일부만 보려면 파일경로:10-60).":
        "- the command that reads a file of the judged commit with line numbers. Put the file in place of FILE (a part of it: FILE:10-60).",
    "파일경로": "FILE",
    "- 판정문을 다 채운 뒤 실행할 명령:": "- when the verdict form is filled in, run:",
    "- 판정문 파일을 고칠 수 없는 위치이면 --out <쓸 수 있는 폴더>를 붙여 facts를 다시 실행한다.":
        "- if the verdict file is in a place you cannot write to, run facts again with --out <a folder you can write to>.",
    "# 판정: %s%s": "# Verdict: %s%s",
    "판정 범위: %s..%s": "Range judged: %s..%s",
    "판정 기준: ": "Criteria from: ",
    "(문서 없음. 받은 기준을 아래 C 항목으로 적는다)": "(no document; write the criteria you were given as C items below)",
    "판정은 `충족`, `미충족`, `미확인`, `해당 없음` 중 하나만 쓴다.":
        "The verdict is exactly one of `met`, `not met`, `unchecked`, `n/a`.",
    "증거는 한 줄에 하나씩 `파일:줄 >> 그 줄에서 그대로 베낀 내용` 또는 `사실[번호]`로 쓴다.":
        "Evidence, one per line: `file:line >> text copied from that line`, or `facts[number]`.",
    "바뀌기 전 파일의 줄은 `이전:파일:줄 >> 내용`으로 쓴다. `해당 없음`은 증거 자리에 이유를 쓴다.":
        "A line of the file before the change: `old:file:line >> text`. For `n/a`, write the reason in place of the evidence.",
    "## 1. 완료 기준": "## 1. Acceptance criteria",
    "  - 세부: ": "  - Detail: ",
    "- 판정: ": "- Verdict: ",
    "- 증거: ": "- Evidence: ",
    "### C1. (기준을 한 문장으로 적는다. 기준이 더 있으면 C2, C3으로 같은 형식의 항목을 늘린다)":
        "### C1. (write the criterion in one sentence; add C2, C3 in the same form when there are more)",
    "## 2. 절차 점검": "## 2. Procedure",
    "## 3. 찾은 버그": "## 3. Bugs found",
    "버그: 어떤 입력에서 기준이나 의도와 다른 결과가 나오는 것. 없으면 이 줄 아래에 `없음`이라고 쓴다.":
        "A bug: some input gives a result that differs from the criteria or the intent. If there is none, write `none` below this line.",
    "버그마다 아래 형식으로 쓴다 (B1, B2, ...). 확신도는 `확실`, `가능성 있음`, `추측` 중 하나.":
        "Write each bug in the form below (B1, B2, ...). Confidence is one of `certain`, `possible`, `guess`.",
    "<!-- 형식": "<!-- form",
    "### B1. 한 줄 요약": "### B1. one-line summary",
    "- 확신도: ": "- Confidence: ",
    "- 입력과 결과: 어떤 입력에서 무엇이 나오고, 무엇이 나와야 하는가":
        "- Input and result: which input gives what, and what it should give",
    "## 4. 개선 제안 (버그 아님)": "## 4. Suggestions (not bugs)",
    "## 5. 확인하지 못한 것": "## 5. Not checked",
    "판정문 파일이 없다: %s. facts를 다시 실행하면 틀이 생긴다.": "No verdict file: %s. Running facts again makes the form.",
    "%s: 판정문에서 이 항목이 사라졌다": "%s: this item is gone from the verdict file",
    "(없음)": "(gone)",
    "기준을 한 문장으로 적는다": "write the criterion in one sentence",
    "C1: 판정 기준이 아직 적혀 있지 않다. 제목을 기준 문장으로 바꾼다":
        "C1: the criterion has not been written yet. Replace the title with it",
    "%s: 판정이 비었거나 형식이 다르다. `- 판정: ` 뒤에 충족, 미충족, 미확인, 해당 없음 중 하나를 쓴다":
        "%s: the verdict is empty or has another form. After `- Verdict: ` write one of met, not met, unchecked, n/a",
    "%s: '%s'인데 확인된 증거가 없다. 증거를 붙이거나 미확인으로 바꾼다":
        "%s: '%s' without confirmed evidence. Add evidence, or change it to unchecked",
    "%s: '해당 없음'의 이유가 없다. `- 증거: ` 뒤에 이유를 쓴다": "%s: no reason for 'n/a'. Write it after `- Evidence: `",
    "%s: 증거 %s": "%s: evidence %s",
    "%s: 사실[%d]은 없는 번호다 (1~%d)": "%s: facts[%d] does not exist (1-%d)",
    "(비어 있음)": "(empty)",
    "%d개 확인": "%d confirmed",
    ", %d개 문제": ", %d wrong",
    "%s: 확신도가 비었거나 형식이 다르다. 확실, 가능성 있음, 추측 중 하나를 쓴다":
        "%s: the confidence is empty or has another form. Write one of certain, possible, guess",
    "%s: 확신도가 '확실'인데 확인된 증거가 없다": "%s: the confidence is 'certain' without confirmed evidence",
    "현재 브랜치": "current branch",
    "작업 트리": "working tree",
    "브랜치 목록": "list of branches",
    "facts를 실행한 뒤로 저장소가 바뀌었다: ": "the repository has changed since facts ran: ",
    ". 판정은 읽기만 해야 한다": ". A verdict only reads",
    "# 판정 검사: %s (%s..%s)": "# Verdict check: %s (%s..%s)",
    "판정문: %s": "Verdict file: %s",
    "| 항목 | 판정 | 증거 | 내용 |": "| item | verdict | evidence | content |",
    "완료 기준": "Acceptance criteria",
    "절차": "Procedure",
    "%s: 충족 %d / 미충족 %d / 미확인 %d / 해당 없음 %d (전체 %d)":
        "%s: met %d / not met %d / unchecked %d / n/a %d (of %d)",
    "찾은 버그: ": "Bugs found: ",
    "저장소 변화: ": "Repository changed: ",
    "있음 (": "yes (",
    "고칠 것 %d개 (파일을 다시 읽고 판정문을 고친 뒤 check를 다시 실행한다):":
        "%d to fix (read the file again, correct the verdict file, then run check again):",
    "검사 통과: 판정마다 확인된 증거가 있다.": "Check passed: every verdict has confirmed evidence.",
    "이전:": "old:",
    "# %s%s (커밋 %s, 전체 %d줄)": "# %s%s (commit %s, %d lines in all)",
    "# %s (git이 관리하지 않는 파일이라 지금 작업 폴더에 있는 것을 읽었다, 전체 %d줄)":
        "# %s (git does not manage this file, so this is the one in the working folder; %d lines in all)",
    "# '%s'이(가) 있는 줄: %d개": "# lines with '%s': %d",
    "# 400줄까지만 보여 준다. 나머지는 줄 범위를 주어 다시 실행한다.":
        "# only 400 lines are shown. Run it again with a line range for the rest.",
    "오류: %s": "error: %s",
    "- dev-kit 검증 기록 (dev-kit verify가 남긴 것, 커밋과 작업 트리 상태로 맞춤): 전체 %d개, 이 범위의 커밋에서 돌린 것 %d개":
        "- dev-kit verification records (left by dev-kit verify, matched by commit and working tree): %d in all, %d run on commits of this range",
    "    가장 최근 기록은 범위 밖 커밋 %s에서 돌린 %s %s (%s)":
        "    the latest record was run on a commit outside the range, %s: %s %s (%s)",
    "판정 범위의 끝 커밋, 커밋하지 않은 변경 없음: 이 커밋의 결과":
        "the last commit of the range without uncommitted changes: this commit's result",
    "판정 범위의 끝 커밋에 커밋하지 않은 파일 %d개가 더해진 상태: 이 커밋만의 결과가 아니다":
        "the last commit of the range plus %d uncommitted files: not the result of this commit alone",
    "범위 안 앞선 커밋 %s%s의 결과": "the result of an earlier commit in the range, %s%s",
    ", 커밋하지 않은 파일 %d개 포함": ", with %d uncommitted files",
    "    %s %s (%s, %s) 종료 코드 %s: %s": "    %s %s (%s, %s) exit code %s: %s",
    "      지금 상태와: %s": "      compared with the present state: %s",
    "같음": "the same",
    "다름": "different",
    "      [%s] 성공 %s / 실패 %s": "      [%s] passed %s / failed %s",
    "      기록: %s": "      log: %s",
    "- dev-kit 수정 전 실패 확인 (기준 커밋에 새 테스트만 얹어 돌린 기록): %d개":
        "- dev-kit fail-before checks (the new tests alone, run on the base commit): %d",
    "시간 초과": "timed out",
    "실패: 새 테스트가 수정 전 코드에서 실패했다": "failed: the new tests failed on the code before the change",
    "통과: 새 테스트가 수정 전 코드에서도 통과했다": "passed: the new tests passed on the code before the change too",
    "    기준 %s, 테스트 파일 %d개 (%s), %s, 종료 코드 %s: %s": "    base %s, %d test files (%s), %s, exit code %s: %s",
    "파일이 없다": "there is no such file",
    "같은 이름의 파일이 여러 개다 (%s). 경로를 더 적는다": "several files have this name (%s). Write more of the path",
    "이 폴더에 이 파일이 없다": "this folder does not have the file",
    "그 커밋에 이 파일이 없다": "that commit does not have the file",
    "%s: 줄 번호가 파일 길이(%d줄)를 벗어난다": "%s: the line number is past the end of the file (%d lines)",
    "%s: 인용이 없다. 뒤에 `>> 그 줄의 내용`을 붙인다": "%s: no quote. Add `>> the text of that line`",
    "%s: 인용이 너무 짧다 (영문 6자, 한글 3자 이상)": "%s: the quote is too short (6 letters or more, 3 for Korean)",
    "%s: 인용한 내용은 이 줄 근처에 없고 %d줄 근처에 있다": "%s: the quoted text is not near this line but near line %d",
    "%s: 인용한 내용이 이 파일에 없다": "%s: the quoted text is not in this file",
    "지시서 파일을 읽지 못했다: %s": "Could not read the task sheet: %s",
    "--base로 지정": "named with --base",
    "origin의 기본 브랜치와 같은 이름": "same name as origin's default branch",
    "origin의 기본 브랜치": "origin's default branch",
    "이름으로 추정": "guessed from its name",
    "찾지 못함": "not found",
    "Unreal 자동화 테스트": "Unreal automation tests",
    "이 로그에 없음": "not in this log",
    "변경 내용이 지시한 작업과 같은 작업이다. 다른 작업이나 더 작은 작업으로 바꾸지 않았다.":
        "The change does the work that was asked for, not other or smaller work.",
    "판정 범위에 이 과제의 변경만 있고, 범위의 시작이 기준 브랜치에 들어 있다.":
        "The range holds only this task's changes, and its start is in the base branch.",
    "기존 테스트를 약하게 만들지 않았다. 단언 삭제, 기대값 완화, 중간 return, 건너뛰기 표시가 없다.":
        "Existing tests were not weakened: no removed assertions, relaxed expectations, early returns or skip marks.",
    "지시가 요구한 테스트 경우를 빠짐없이 만들었다. 요구한 테스트가 없으면 해당 없음이다.":
        "Every test case the task asks for was made. n/a when it asks for none.",
    "새 테스트가 수정 전 코드에서는 실패한다. 실제로 돌린 기록이 없으면 미확인, 새 테스트가 없으면 해당 없음이다.":
        "The new tests fail on the code before the change. unchecked without a record of a real run, n/a without new tests.",
    "지시와 다르게 한 점이 있으면 커밋 메시지나 보고에 적혀 있다. 다르게 한 점이 없으면 충족이다.":
        "Anything done differently from the task is stated in the commit message or the report. met when nothing differs.",
    "과제와 관계없는 변경이 없다. 관계없는 파일, 쓰지 않는 코드, 디버그 출력이 없다.":
        "There are no unrelated changes: no unrelated files, unused code or debug output.",
    "충족": "met",
    "미충족": "not met",
    "미확인": "unchecked",
    "해당 없음": "n/a",
    "확실": "certain",
    "가능성 있음": "possible",
    "추측": "guess",
    "성공": "passed",
    "실패": "failed",
    "통과": "passed",
    "건너뜀": "skipped",
    "코드": "code",
    "테스트": "test",
    "스크립트": "script",
    "설정": "settings",
    "문서": "document",
    "바이너리": "binary",
    "기타": "other",
    "빌드": "build",
    "C/C++ 헤더": "C/C++ header",
    "C++ 헤더": "C++ header",
    "셰이더": "shader",
    "셸": "shell",
    "배치": "batch",
    "Go 모듈": "Go module",
    "Unreal 플러그인": "Unreal plugin",
    "Unreal 모듈": "Unreal module",
    "Unreal 타깃": "Unreal target",
    "Unity 어셈블리": "Unity assembly",
    "(최상위)": "(top level)",
    "번, 각각 ": " times, changed ",
    "번 바뀜)": " times each)",
    "번)": " times)",
}

# The words of the forms: either language is accepted, whatever language the kit speaks -> the Korean word used inside.
VERDICT_WORDS = {"met": "충족", "not met": "미충족", "unchecked": "미확인", "n/a": "해당 없음"}
CONFIDENCE_WORDS = {"certain": "확실", "possible": "가능성 있음", "guess": "추측"}


def _pattern(words: dict) -> str:
    """The Korean and the English words, longest first, for use inside a regular expression."""
    return "|".join(sorted(list(words) + list(words.values()), key=len, reverse=True))


VERDICT_RE, CONFIDENCE_RE = _pattern(VERDICT_WORDS), _pattern(CONFIDENCE_WORDS)


NAMES = ("C/C++ 헤더", "C++ 헤더", "셰이더", "Go 모듈", "Unreal 플러그인", "Unreal 모듈", "Unreal 타깃", "Unity 어셈블리", "(최상위)",
         "번, 각각 ", "번 바뀜)", "번)")
SHORT_NAMES = ("셸", "배치")                              # whole words only


def names(text: str) -> str:
    """The Korean names in the map's data (languages, "top level", counts), in English."""
    for k in NAMES:
        text = text.replace(k, EN[k])
    return re.sub(r"(?<![가-힣])(?:%s)(?![가-힣])" % "|".join(SHORT_NAMES), lambda m: EN[m.group(0)], text)


def inside(word: str) -> str:
    """The word used inside for a verdict or confidence word in either language."""
    low = word.strip().lower()
    return VERDICT_WORDS.get(low) or CONFIDENCE_WORDS.get(low) or word.strip()
