"""bug-verdict: facts for judging a change in a git repository, and a checker for the verdict.

    python verdict_facts.py facts <target>     target: a task ID, a commit, a branch, or a range A..B
    python verdict_facts.py show <label> <file>[:from-to]   a file as it is in the judged commit, numbered
    python verdict_facts.py check <label>      label: the name `facts` printed

facts  prints what git, the task description and the logs say about the change, and writes a verdict
       form to fill in.
check  re-reads the filled-in verdict: every cited file:line and quote is looked up again, verdicts
       without evidence are flagged, the score is counted, and the repository is compared with its
       state when `facts` ran.

Any git repository, any OS, Python 3.8 or later, standard library only. Nothing is assumed about the
language, the engine, the folder layout or the shape of task IDs. Test functions, assertions, skip
marks and log formats of common frameworks are recognised by pattern; what is not recognised is
reported as not recognised, never guessed.

Reads only: every git call is a read command. The only files written are the verdict files, outside
the repository: --out, else $BUG_VERDICT_DIR, else ~/.bug-verdict/<repository name>-<id>/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from .cite import check_cite, cites as read_cites, resolve_cite
from .gitio import (branch_tip, commits_in, default_base, find_repo, first_parent, git, git_ok, read_diff, repo_state,
                    rev)
from .logs import log_files, read_logs
from .en import CONFIDENCE_RE, VERDICT_RE, inside
from .msg import kind_label, tr
from .tasktext import find_task_text, id_regex, lead_id, parse_task_text
from .testdiff import analyze_tests
from .util import (Fail, command_line, decode, locate, norm, read_file, safe_label, same_file, short, span, to_lines, when,
                   write_file)

PROG = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else "verdict_facts.py"
ME = None

VERDICTS = ("충족", "미충족", "미확인", "해당 없음")
CONFIDENCE = ("확실", "가능성 있음", "추측")
FACT_SECTIONS = 6
PROCEDURE_ITEMS = [
    ("P1", "변경 내용이 지시한 작업과 같은 작업이다. 다른 작업이나 더 작은 작업으로 바꾸지 않았다."),
    ("P2", "판정 범위에 이 과제의 변경만 있고, 범위의 시작이 기준 브랜치에 들어 있다."),
    ("P3", "기존 테스트를 약하게 만들지 않았다. 단언 삭제, 기대값 완화, 중간 return, 건너뛰기 표시가 없다."),
    ("P4", "지시가 요구한 테스트 경우를 빠짐없이 만들었다. 요구한 테스트가 없으면 해당 없음이다."),
    ("P5", "새 테스트가 수정 전 코드에서는 실패한다. 실제로 돌린 기록이 없으면 미확인, 새 테스트가 없으면 해당 없음이다."),
    ("P6", "지시와 다르게 한 점이 있으면 커밋 메시지나 보고에 적혀 있다. 다르게 한 점이 없으면 충족이다."),
    ("P7", "과제와 관계없는 변경이 없다. 관계없는 파일, 쓰지 않는 코드, 디버그 출력이 없다."),
]


def resolve_target(repo, target: str, base: str | None, task: str | None) -> dict:
    """What `target` means -> {old, new, how, task_id, notes}. old is None when the change starts at the root."""
    out = {"notes": [], "task_id": task}
    notes = out["notes"]

    def whole_branch(name: str, tip: str) -> None:
        out["task_id"] = out["task_id"] or lead_id(name.rsplit("/", 1)[-1], branch=True)
        fork = git(repo, "merge-base", base, tip, check=False).strip() if base else ""
        if fork and fork != tip:
            out.update(old=fork, new=tip, how=tr("브랜치 %s 전체 (%s와 갈라진 곳부터 끝까지)") % (name, base))
        elif fork:
            one_commit(tip, tr("브랜치 %s의 끝 커밋 하나 (이 브랜치는 이미 %s에 들어 있어 갈라진 곳이 없다. 전체를 보려면 범위 A..B로 준다)")
                       % (name, base))
        else:
            one_commit(tip, tr("브랜치 %s의 끝 커밋 하나 (기준 브랜치가 없거나 이 브랜치와 이어져 있지 않다)") % name)

    def one_commit(sha: str, how: str) -> None:
        out.update(old=first_parent(repo, sha), new=sha, how=how)

    if ".." in target and not target.startswith("."):
        a, b = re.split(r"\.{2,3}", target, maxsplit=1)
        old, new = rev(repo, a or "HEAD"), rev(repo, b or "HEAD")
        if not old or not new:
            raise Fail(tr("범위 '%s'의 양쪽을 커밋으로 찾지 못했다.") % target)
        fork = git(repo, "merge-base", old, new, check=False).strip()
        if fork and fork != old:
            notes.append(tr("범위의 왼쪽(%s)이 오른쪽의 조상이 아니어서, 둘이 갈라진 커밋 %s부터 본다.") % (old[:7], fork[:7]))
            old = fork
        out.update(old=old, new=new, how=tr("범위 %s") % target)
        return out
    tip = branch_tip(repo, target)
    if tip:
        whole_branch(target, tip)
        return out
    sha = rev(repo, target)
    if sha:
        one_commit(sha, tr("커밋 하나"))
        return out

    # not a commit, a branch or a range: a task ID
    pat = id_regex(target)
    out["task_id"] = task or target
    hits, lead = [], []
    for row in git(repo, "log", "--all", "-n", "20000", "--format=%H%x1f%P%x1f%ct%x1f%s").split("\n"):
        if not row:
            continue
        sha, parents, ct, subject = row.split("\x1f", 3)
        m = pat.search(subject)
        if m:
            hit = (int(ct), sha, parents.split(), subject)
            hits.append(hit)
            if re.fullmatch(r"\s*(?:\[[^\]]*\]\s*|\w+[:(]\s*)?[\[(]*", subject[:m.start()]):
                lead.append(hit)
    hits = sorted(lead or hits, reverse=True)
    if hits:
        out["task_id"] = task or pat.search(hits[0][3]).group(0)
        by_sha = {h[1]: h for h in hits}
        chain, cur = [], hits[0]
        while cur:
            chain.append(cur)
            cur = by_sha.get(cur[2][0]) if cur[2] else None
        out.update(old=chain[-1][2][0] if chain[-1][2] else None, new=chain[0][1])
        out["how"] = tr("제목에 '%s'이(가) 있는 커밋 %s") % (target, tr("하나") if len(chain) == 1 else tr("%d개 (이어져 있다)") % len(chain))
        rest = [h for h in hits if h not in chain]
        if rest:
            notes.append(tr("제목에 '%s'이(가) 있는 커밋이 %d개 더 있다 (%s%s). 사이에 다른 커밋이 있어 이 판정에 넣지 않았다. "
                         "같이 판정하려면 대상을 범위(A..B)나 브랜치 이름으로 준다.")
                         % (target, len(rest), ", ".join(h[1][:7] for h in rest[:6]), " ..." if len(rest) > 6 else ""))
        for row in git(repo, "for-each-ref", "--format=%(refname:short)%09%(objectname)", "refs/heads", "refs/remotes").split("\n"):
            name, _, tip = row.partition("\t")
            if name and pat.search(name.rsplit("/", 1)[-1]) and tip != out["new"]:
                notes.append(tr("이름에 '%s'이(가) 있는 브랜치 %s의 끝(%s)은 판정하는 커밋이 아니다. 그 브랜치 전체를 판정하려면 대상을 %s(으)로 준다.")
                             % (target, name, tip[:7], name))
        return out
    for scope in ("refs/heads", "refs/remotes"):
        for row in git(repo, "for-each-ref", "--format=%(refname:short)%09%(objectname)", scope).split("\n"):
            name, _, tip = row.partition("\t")
            if name and pat.search(name.rsplit("/", 1)[-1]):
                out["task_id"] = task or pat.search(name.rsplit("/", 1)[-1]).group(0)
                notes.append(tr("제목에 %s가 있는 커밋이 없어서, 이름에 이 ID가 있는 브랜치 %s를 판정한다.") % (target, name))
                whole_branch(name, tip)
                return out
    raise Fail(tr("'%s'을(를) 커밋, 브랜치, 범위로 찾지 못했고, 제목이나 브랜치 이름에 이 ID가 있는 것도 없다.") % target)


def out_dir(repo: Path, given: str | None) -> Path:
    if given:
        return Path(os.path.expanduser(given)).resolve()
    env = os.environ.get("BUG_VERDICT_DIR")
    root = Path(os.path.expanduser(env)) if env else Path.home() / ".bug-verdict"
    key = hashlib.sha1(os.path.normcase(str(repo.resolve())).encode("utf-8")).hexdigest()[:8]
    return root / ("%s-%s" % (re.sub(r"[^\w.-]+", "_", repo.name) or "repo", key))


def load_state(out: Path, target: str) -> tuple[str, dict]:
    """The label and the saved state of an earlier `facts` run."""
    states = {p.name[: -len(".state.json")]: p for p in out.glob("*.state.json")}
    want, pat = safe_label(target).lower(), id_regex(target)
    label = next((k for k in states if k.lower() == want), None) or next((k for k in sorted(states) if pat.fullmatch(k)), None)
    if not label:
        raise Fail(tr("%s: 상태 파일이 없다 (%s). 먼저 facts를 실행한다. facts에 --out을 썼으면 같은 --out을 쓴다.") % (target, out))
    return label, json.loads(states[label].read_text(encoding="utf-8"))


def cmd_facts(args) -> int:
    repo = find_repo(args.repo)
    base, base_how = default_base(repo, args.base)
    tgt = resolve_target(repo, args.target, base, args.task)
    if args.start:
        start = rev(repo, args.start)
        if not start:
            raise Fail(tr("--from '%s'을(를) 커밋으로 찾지 못했다.") % args.start)
        tgt["old"], tgt["how"] = start, tr("%s, 시작은 --from %s") % (tgt["how"], args.start)
    old, new = tgt["old"], tgt["new"]
    commits = commits_in(repo, old, new)
    if not commits:
        raise Fail(tr("판정할 커밋이 없다 (%s). 범위의 시작과 끝이 같다.") % tgt["how"])
    tip = commits[0]
    task_id = tgt["task_id"] or lead_id(tip["subject"])
    label = safe_label(task_id or new[:7])
    files = read_diff(repo, old, new)
    tests = analyze_tests(repo, old, new, files)
    sheet = None
    whole = args.criteria or (args.sheet if not task_id else None)
    if whole:
        path = locate(repo, whole)
        try:
            lines = read_file(path)
        except OSError:
            raise Fail(tr("기준 파일을 읽지 못했다: %s") % path)
        sheet = parse_task_text(lines, 0, len(lines), all_criteria=True)
        sheet.update(path=path, line=1, title=next((short(x, 60) for x in lines if x.strip()), ""), others=[])
    elif task_id:
        sheet = find_task_text(repo, task_id, args.sheet)
    t0 = int(git(repo, "show", "-s", "--format=%ct", old).strip()) if old else 0
    found_logs, log_dirs = log_files(repo, args.logs)
    logs = read_logs(found_logs, task_id, t0, tip["time"], tests["new_tests"])
    state = repo_state(repo)

    def rel(path) -> str:
        try:
            return os.path.relpath(str(path), str(repo)).replace("\\", "/") if Path(path).is_absolute() else str(path)
        except ValueError:
            return str(path)

    L: list = []
    say = L.append
    say(tr("# 판정 사실: 스크립트가 git, 지시서, 로그에서 뽑은 값이다. 해석은 들어 있지 않다."))
    say("")
    say(tr("[1] 대상"))
    if task_id and sheet:
        say(tr("- 과제: %s / %s (지시서 %s:%d)") % (task_id, sheet["title"], rel(sheet["path"]), sheet["line"]))
    elif sheet:
        say(tr("- 판정 기준 파일: %s") % rel(sheet["path"]))
    elif task_id:
        say(tr("- 과제: %s / 이 ID가 제목에 있는 문서를 찾지 못했다 (--sheet나 --criteria로 알려 줄 수 있다)") % task_id)
    else:
        say(tr("- 과제 ID: 없음. 판정 기준은 사용자에게 받거나 --criteria 파일로 준다."))
    say(tr("- 판정 범위: %s") % tgt["how"])
    say(tr("    %s..%s, 커밋 %d개") % ((old or tr("(처음)"))[:10], new[:10], len(commits)))
    for c in commits[:8]:
        say("    %s \"%s\" (%s)" % (c["sha"][:10], short(c["subject"], 80), when(c["time"])))
    if len(commits) > 8:
        say(tr("    ... 외 %d개") % (len(commits) - 8))
    branches = git(repo, "branch", "--points-at", new, "--format=%(refname:short)").split()
    say(tr("- 범위의 끝을 가리키는 브랜치: ") + (", ".join(branches) or tr("없음")))
    for note in tgt["notes"]:
        say(tr("- 주의: ") + note)
    if sheet and sheet.get("others"):
        say(tr("- 주의: 같은 ID의 제목이 다른 곳에도 있다: %s. 그쪽이 맞으면 --sheet로 알려 준다.")
            % ", ".join(rel(x.rsplit(":", 1)[0]) + ":" + x.rsplit(":", 1)[1] for x in sheet["others"]))
    if any(len(c["parents"]) > 1 for c in commits):
        say(tr("- 주의: 범위에 병합 커밋이 있다."))

    say("")
    say(tr("[2] 브랜치와 커밋"))
    if base:
        say(tr("- 기준 브랜치: %s (%s, %s)") % (base, (rev(repo, base) or "")[:10], base_how))
        if old:
            inside = git_ok(repo, "merge-base", "--is-ancestor", old, base)
            say(tr("- 범위의 시작 커밋 %s이(가) %s에 들어 있는가: %s")
                % (old[:10], base, tr("예") if inside else tr("아니요 (%s에 없는 커밋 위에 쌓였다)") % base))
        stack = [r for r in git(repo, "log", "--format=%h %s", "%s..%s" % (base, new)).split("\n") if r]
        before = stack[len(commits):]
        say(tr("- %s 이후 범위 끝까지의 커밋: %d개 (판정 범위 안 %d개, 범위 앞 %d개)")
            % (base, len(stack), len(stack) - len(before), len(before)))
        for row in before[:6]:
            say(tr("    범위 앞: ") + short(row, 100))
        if len(before) > 6:
            say(tr("    ... 외 %d개") % (len(before) - 6))
        if not stack:
            say(tr("- 범위의 끝이 이미 %s에 들어 있다.") % base)
    else:
        say(tr("- 기준 브랜치를 찾지 못했다. --base로 알려 주면 브랜치에 관한 사실이 나온다."))
    if task_id:
        pat = id_regex(task_id)
        other = ["%s(%s)" % (lead_id(c["subject"]), c["sha"][:7]) for c in commits
                 if lead_id(c["subject"]) and not pat.search(lead_id(c["subject"]))]
        if other:
            say(tr("- 범위 안에 다른 ID로 시작하는 커밋 제목이 있다: ") + ", ".join(other[:8]))
    for name in branches:
        rows = git(repo, "reflog", "show", "--date=unix", "--format=%gd%x09%gs", "refs/heads/" + name, check=False).split("\n")
        rows = [r for r in rows if r]
        m = re.search(r"@\{(\d+)\}", rows[-1]) if rows and "Created" in rows[-1] else None
        if m:
            made = int(m.group(1))
            say(tr("- 브랜치 %s 생성: %s (범위의 끝 커밋보다 %s %s)")
                % (name, when(made), span(tip["time"] - made), tr("먼저") if made <= tip["time"] else tr("뒤")))
    say(tr("- 커밋 메시지:"))
    for c in commits[:5]:
        body = [x for x in c["body"].split("\n") if x.strip()]
        say("    %s %s" % (c["sha"][:7], short(c["subject"], 100)))
        for x in body[:12]:
            say("      | " + short(x, 110))
        say(tr("      (본문 없음)") if not body else tr("      | ... 외 %d줄") % (len(body) - 12) if len(body) > 12 else tr("      (본문 %d줄)") % len(body))
    dirty = [x for x in state["status"].split("\n") if x.strip()]
    say(tr("- 지금 작업 트리: %s / 현재 브랜치 %s (%s)")
        % (tr("깨끗함") if not dirty else tr("커밋되지 않은 변경 %d개") % len(dirty), state["branch"], state["head"][:10]))

    say("")
    say(tr("[3] 바뀐 파일 (판정 범위 전체)"))
    say(tr("    종류       +줄   -줄  상태  파일"))
    kinds: dict = {}
    for f in files[:60]:
        say("    %-9s%7d%6d   %s    %s" % (kind_label(f["kind"]), f["added"], f["removed"], f["status"], f["path"]))
    if len(files) > 60:
        say(tr("    ... 외 %d개") % (len(files) - 60))
    for f in files:
        k = kinds.setdefault(f["kind"], [0, 0, 0])
        k[0], k[1], k[2] = k[0] + 1, k[1] + f["added"], k[2] + f["removed"]
    say(tr("- 합계: ") + (", ".join(tr("%s %d개 (+%d -%d)") % (kind_label(k), v[0], v[1], v[2]) for k, v in kinds.items()) or tr("바뀐 파일 없음")))

    say("")
    say(tr("[4] 지시서와 비교 (지시서 글에서 기계적으로 뽑았다)"))
    criteria_ids = []
    if not sheet:
        say(tr("- 지시서가 없다. 판정 기준은 사용자의 말, 이슈 본문, 커밋 메시지에서 가져와 판정문의 C 항목으로 적는다."))
    else:
        names = set()
        for r in (new, old):
            if r:
                names.update(os.path.basename(t) for t in git(repo, "ls-tree", "-r", "--name-only", r, check=False).split("\n"))
        in_repo = [s for s in sheet["files"] if os.path.basename(s) in names]
        outside = [s for s in sheet["files"] if s not in in_repo]
        hit = [s for s in in_repo if any(same_file(f["path"], s) for f in files)]
        extra = ["%s (%s)" % (f["path"], kind_label(f["kind"])) for f in files if not any(same_file(f["path"], s) for s in sheet["files"])]
        say(tr("- 지시서에 나온 저장소 파일 %d개 중 이 범위에서 바뀐 것: %d개 (지시서는 읽기만 할 파일도 적으므로, 안 바뀐 파일이 곧 잘못은 아니다)")
            % (len(in_repo), len(hit)))
        say(tr("    바뀜: ") + (", ".join(hit) or tr("없음")))
        say(tr("    안 바뀜: ") + (", ".join(s for s in in_repo if s not in hit) or tr("없음")))
        if outside:
            say(tr("    저장소에 없는 파일 (저장소 밖의 파일이거나, 만들라고 했는데 만들지 않은 파일): ") + ", ".join(outside))
        say(tr("- 지시서에 없는데 바뀐 파일: ") + (", ".join(extra[:30]) or tr("없음")) + (tr(" ... 외 %d개") % (len(extra) - 30) if len(extra) > 30 else ""))
        added_text = "\n".join(t for f in files for t in f["add_lines"].values())
        present = [w for w in sheet["identifiers"] if re.search(r"(?<!\w)%s(?!\w)" % re.escape(w), added_text)]
        say(tr("- 지시서의 `코드 표기`에 나온 식별자 %d개 중 추가된 줄에 나오는 것: %d개 (문제 설명 부분은 뺐다)")
            % (len(sheet["identifiers"]), len(present)))
        say(tr("    나옴: ") + (", ".join(present) or tr("없음")))
        say(tr("    안 나옴: ") + (", ".join(w for w in sheet["identifiers"] if w not in present) or tr("없음")))
        if sheet["criteria"]:
            say(tr("- 완료 기준 (판정문의 항목 번호):"))
            for i, c in enumerate(sheet["criteria"], 1):
                criteria_ids.append("C%d" % i)
                say("    C%d. %s" % (i, c["text"]) + (tr(" [세부: %s]") % " / ".join(c["details"]) if c["details"] else ""))
            say(tr("- 지시서가 요구한 테스트 경우 (글에서 센 추정값): %d개") % sheet["listed_tests"])
        else:
            say(tr("- 지시서에서 완료 기준으로 표시된 부분을 찾지 못했다. 지시서 %s:%d-%d를 읽고 기준을 판정문의 C 항목으로 직접 적는다.")
                % (rel(sheet["path"]), sheet["line"], sheet.get("last", sheet["line"])))

    say("")
    say(tr("[5] 테스트 변경"))
    say(tr("- 새로 추가된 테스트: %d개 (테스트 함수 하나가 여러 경우를 검사할 수 있다)") % len(tests["new_tests"]))
    for t in tests["new_tests"][:40]:
        say("    %s  (%s:%d%s)" % (t["name"], t["file"], t["line"], "" if t["asserts"] is None else tr(", 단언 %d개") % t["asserts"]))
    say(tr("- 전부터 있던 테스트에서 지워진 단언: %d개") % len(tests["removed"]))
    for r in tests["removed"][:15]:
        say(tr("    이전:%s:%d >> %s  (테스트: %s)") % (r["file"], r["line"], short(r["text"], 120), r["test"] or tr("함수 밖")))
    say(tr("- 전부터 있던 테스트에서 내용이 바뀐 단언: %d개") % len(tests["changed"]))
    for r in tests["changed"][:15]:
        say(tr("    이전:%s:%d >> %s") % (r["file"], r["line"], short(r["text"], 120)))
        say(tr("      바뀐 뒤: %s:%d >> %s") % (r["new_file"], r["new_line"], short(r["new_text"], 120)))
    for title, rows in ((tr("전부터 있던 함수 안에 새로 생긴 return"), [s for s in tests["skips"] if s["existing"]]),
                        (tr("이번에 새로 만든 함수 안의 중간 return"), [s for s in tests["skips"] if not s["existing"]])):
        say(tr("- %s (return false 제외, 같은 함수에서 뒤에 단언이 남는 것): %d곳") % (title, len(rows)))
        for s in rows[:15]:
            say("    %s:%d >> %s" % (s["file"], s["line"], s["text"]))
            say(tr("      테스트: %s / 이 줄 뒤 같은 함수의 단언 %d개 / %s") % (
                s["test"], s["asserts_after"],
                tr("감싼 조건: ") + short(s["condition"], 90) if s["condition"] else tr("조건 없이 함수 본문에 있다")))
    say(tr("- 건너뛰기 표시나 주석 처리된 단언이 새로 생긴 줄: %d개") % len(tests["markers"]))
    for mk in tests["markers"][:10]:
        say("    %s:%d >> %s" % (mk["file"], mk["line"], short(mk["text"], 120)))
    if tests["deleted_files"]:
        say(tr("- 지워진 테스트 파일: ") + ", ".join(tests["deleted_files"]))
    if tests["mixed"]:
        say(tr("- 테스트가 함께 들어 있는 코드 파일 (테스트 함수 안만 보았다): ") + ", ".join(tests["mixed"]))
    if tests["no_units"]:
        say(tr("- 함수 경계를 알아보지 못한 테스트 파일 (return 검사를 하지 못했다): ") + ", ".join(tests["no_units"]))
    say(tr("- 이 스크립트는 새 테스트를 수정 전 코드로 돌려 보지 않는다."))

    say("")
    say(tr("[6] 빌드·테스트 로그 (%s)") % (", ".join(rel(d) for d in log_dirs) or tr("로그 폴더 없음")))
    try:
        from .verify import facts_lines            # the runner's records, when the kit's runner was used
        for line in facts_lines(repo, old, new):
            say(line)
        from .prefail import facts_lines as prefail_lines
        for line in prefail_lines(repo):
            say(line)
    except ImportError:
        pass
    if not found_logs:
        say(tr("- 로그 파일을 찾지 못했다. 다른 곳에 있으면 --logs <폴더나 파일>로 알려 준다."))

    def stamp(e) -> str:
        return tr("%s, 범위의 끝 커밋 %s %s") % (when(e["mtime"]), span(e["delta"]), tr("전") if e["delta"] <= 0 else tr("후"))

    mine = [e for e in logs if e["named"] or e["in_window"]]
    builds = [e for e in mine if e["build"] and not e["is_test"]]
    ran = [e for e in mine if e["is_test"]]
    unknown = [e for e in mine if e["named"] and not e["build"] and not e["is_test"]]
    if found_logs:
        say(tr("- 이 범위의 빌드 로그 (이름에 과제 ID가 있거나, 범위의 시작 커밋 뒤부터 끝 커밋 사이에 쓰인 것): %d개") % len(builds))
        for e in builds:
            say(tr("    %s (%s) 결과: %s, error 줄 %d개, warning 줄 %d개") % (rel(e["path"]), stamp(e), tr(e["build"]), e["errors"], e["warnings"]))
            if e["compiled"]:
                say(tr("      컴파일된 파일: ") + ", ".join(e["compiled"][:12]) + (" ..." if len(e["compiled"]) > 12 else ""))
        say(tr("- 이 범위의 테스트 로그 (같은 조건): %d개") % len(ran))
        shown = ran or [e for e in logs if e["is_test"]][-1:]
        if not ran and shown:
            say(tr("- 가장 최근 테스트 로그 (이 범위에서 쓰인 것이 아니다. 다른 커밋의 코드로 돌린 결과일 수 있다):"))
        for e in shown:
            failed = e["failed"] if isinstance(e["failed"], list) else None
            say(tr("    %s (%s) [%s] 성공 %d / 실패 %d%s") % (
                rel(e["path"]), stamp(e), e["format"], e["passed"], len(failed) if failed is not None else e["failed"],
                "" if not e["build"] else tr(" / 빌드 ") + tr(e["build"])))
            for name in (failed or [])[:10]:
                say(tr("      실패: ") + name)
            if e["new_tests"] is None:
                say(tr("      (합계 줄만 있고 테스트별 결과가 없다. 새 테스트가 돌았는지는 이 로그로 알 수 없다)"))
            else:
                for name, result in e["new_tests"].items():
                    say(tr("      새 테스트 %s: %s") % (name, result))
        if not shown:
            say(tr("- 알아볼 수 있는 테스트 결과가 든 로그가 없다."))
        for e in unknown:
            say(tr("- 형식을 알아보지 못한 로그: %s (%s) error 줄 %d개, warning 줄 %d개") % (rel(e["path"]), stamp(e), e["errors"], e["warnings"]))

    out = out_dir(repo, args.out)
    out.mkdir(parents=True, exist_ok=True)
    if (out / (label + ".verdict.md")).exists() and args.new:
        n = 2
        while (out / ("%s-%d.verdict.md" % (label, n))).exists():
            n += 1
        label = "%s-%d" % (label, n)
    verdict = out / (label + ".verdict.md")
    made = not verdict.exists()
    if made:
        write_file(verdict, make_form(label, old, new, sheet, rel))
    tail = ["--repo", repo] + (["--out", out] if args.out else [])
    me = ME or (sys.executable, PROG)
    say("")
    say(tr("[다음]"))
    say(tr("- 판정문 파일: %s%s") % (verdict, tr(" (새로 만든 틀)") if made else tr(" (이미 있어서 그대로 두었다. 새 틀이 필요하면 --new)")))
    say(tr("- 이 사실은 %s 에도 있다.") % (out / (label + ".facts.txt")))
    sample = next((f for f in files if not f["binary"] and f["status"] != "D" and f["add_lines"]), None)
    if sample:
        first = min(sample["add_lines"])
        say(tr("- 판정 대상 커밋의 파일을 줄 번호와 함께 읽는 명령. 아래는 바뀐 파일 하나의 예다. 파일 경로와 줄 범위를 바꿔 쓴다."))
        say(tr("  줄 범위를 빼면 파일 전체, 끝에 --old를 붙이면 바뀌기 전 파일, --find 글자를 붙이면 그 글자가 있는 줄만 나온다."))
        say("    " + command_line(*me, "show", label, "%s:%d-%d" % (sample["path"], max(1, first - 20), first + 40), *tail))
    else:
        say(tr("- 판정 대상 커밋의 파일을 줄 번호와 함께 읽는 명령. 파일경로 자리에 읽을 파일을 쓴다 (일부만 보려면 파일경로:10-60)."))
        say("    " + command_line(*me, "show", label, tr("파일경로"), *tail))
    say(tr("- 판정문을 다 채운 뒤 실행할 명령:"))
    say("    " + command_line(*me, "check", label, *tail))
    say(tr("- 판정문 파일을 고칠 수 없는 위치이면 --out <쓸 수 있는 폴더>를 붙여 facts를 다시 실행한다."))
    write_file(out / (label + ".facts.txt"), "\n".join(L) + "\n")
    write_file(out / (label + ".state.json"), json.dumps({
        "label": label, "task_id": task_id, "old": old, "new": new, "repo": str(repo), "state": state,
        "items": criteria_ids + [p[0] for p in PROCEDURE_ITEMS],
        "time": dt.datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=1))
    print("\n".join(L))
    return 0


def make_form(label: str, old: str | None, new: str, sheet: dict | None, rel) -> str:
    L = [tr("# 판정: %s%s") % (label, " / " + sheet["title"] if sheet and sheet.get("title") else ""),
         tr("판정 범위: %s..%s") % (old or tr("(처음)"), new),
         tr("판정 기준: ") + ("%s:%d" % (rel(sheet["path"]), sheet["line"]) if sheet else tr("(문서 없음. 받은 기준을 아래 C 항목으로 적는다)")),
         "",
         tr("판정은 `충족`, `미충족`, `미확인`, `해당 없음` 중 하나만 쓴다."),
         tr("증거는 한 줄에 하나씩 `파일:줄 >> 그 줄에서 그대로 베낀 내용` 또는 `사실[번호]`로 쓴다."),
         tr("바뀌기 전 파일의 줄은 `이전:파일:줄 >> 내용`으로 쓴다. `해당 없음`은 증거 자리에 이유를 쓴다."),
         "",
         tr("## 1. 완료 기준")]
    if sheet and sheet["criteria"]:
        for i, c in enumerate(sheet["criteria"], 1):
            L += ["", "### C%d. %s" % (i, c["text"])]
            L += [tr("  - 세부: ") + d for d in c["details"]]
            L += [tr("- 판정: "), tr("- 증거: ")]
    else:
        L += ["", tr("### C1. (기준을 한 문장으로 적는다. 기준이 더 있으면 C2, C3으로 같은 형식의 항목을 늘린다)"), tr("- 판정: "), tr("- 증거: ")]
    L += ["", tr("## 2. 절차 점검")]
    for pid, text in PROCEDURE_ITEMS:
        L += ["", "### %s. %s" % (pid, tr(text)), tr("- 판정: "), tr("- 증거: ")]
    L += ["", tr("## 3. 찾은 버그"),
          tr("버그: 어떤 입력에서 기준이나 의도와 다른 결과가 나오는 것. 없으면 이 줄 아래에 `없음`이라고 쓴다."),
          tr("버그마다 아래 형식으로 쓴다 (B1, B2, ...). 확신도는 `확실`, `가능성 있음`, `추측` 중 하나."),
          "",
          tr("<!-- 형식"),
          tr("### B1. 한 줄 요약"),
          tr("- 확신도: "),
          tr("- 입력과 결과: 어떤 입력에서 무엇이 나오고, 무엇이 나와야 하는가"),
          tr("- 증거: "),
          "-->",
          "", tr("## 4. 개선 제안 (버그 아님)"), "", tr("## 5. 확인하지 못한 것"), ""]
    return "\n".join(L)


def cmd_check(args) -> int:
    repo = find_repo(args.repo)
    out = out_dir(repo, args.out)
    label, saved = load_state(out, args.target)
    verdict_path = out / (label + ".verdict.md")
    if not verdict_path.exists():
        raise Fail(tr("판정문 파일이 없다: %s. facts를 다시 실행하면 틀이 생긴다.") % verdict_path)
    text = re.sub(r"<!--.*?-->", "", decode(verdict_path.read_bytes()), flags=re.S)
    blocks, cur = {}, None
    for line in to_lines(text):
        h = re.match(r"#{2,4}\s+([CPB]\d+)\b[.:]?\s*(.*)", line)
        if h:
            cur = h.group(1)
            blocks[cur] = {"title": h.group(2).strip(), "lines": []}
        elif re.match(r"##\s", line):
            cur = None
        elif cur and not re.match(r"(?i)\s*-\s*(?:세부|detail)\s*:", line):
            blocks[cur]["lines"].append(line)

    problems, rows, cache = [], [], {}
    counts = {"C": dict.fromkeys(VERDICTS, 0), "P": dict.fromkeys(VERDICTS, 0)}
    extra = sorted((k for k in blocks if k[0] in "CP" and k not in saved["items"]), key=lambda k: (k[0], int(k[1:])))
    for item in saved["items"] + extra:
        block = blocks.get(item)
        if not block:
            problems.append(tr("%s: 판정문에서 이 항목이 사라졌다") % item)
            rows.append((item, tr("(없음)"), "", ""))
            continue
        body = "\n".join(block["lines"])
        v = re.search(r"(?i)-\s*(?:판정|verdict)\s*:\s*[*`\s]*(?:(%s)(?![A-Za-z]))?" % VERDICT_RE, body)
        verdict = inside(v.group(1) or "") if v else ""
        e = re.search(r"(?i)-\s*(?:증거|evidence)\s*:(.*)", body, re.S)
        reason = norm(e.group(1)) if e else ""
        cites = [check_cite(repo, saved, c, cache) for c in read_cites(body)]
        facts = [int(n) for n in re.findall(r"(?i)(?:사실|facts?)\s*\[\s*(\d+)\s*\]", body)]
        bad_facts = [n for n in facts if not 1 <= n <= FACT_SECTIONS]
        bad = sum(1 for ok, _ in cites if not ok) + len(bad_facts)
        good = len(cites) + len(facts) - bad
        if item == "C1" and any(x in block["title"] for x in ("기준을 한 문장으로 적는다", "write the criterion in one sentence")):
            problems.append(tr("C1: 판정 기준이 아직 적혀 있지 않다. 제목을 기준 문장으로 바꾼다"))
        if not verdict:
            problems.append(tr("%s: 판정이 비었거나 형식이 다르다. `- 판정: ` 뒤에 충족, 미충족, 미확인, 해당 없음 중 하나를 쓴다") % item)
        else:
            counts[item[0]][verdict] += 1
            if verdict in ("충족", "미충족") and good == 0:
                problems.append(tr("%s: '%s'인데 확인된 증거가 없다. 증거를 붙이거나 미확인으로 바꾼다") % (item, tr(verdict)))
            if verdict == "해당 없음" and len(reason) < 4:
                problems.append(tr("%s: '해당 없음'의 이유가 없다. `- 증거: ` 뒤에 이유를 쓴다") % item)
        problems += [tr("%s: 증거 %s") % (item, msg) for ok, msg in cites if not ok]
        problems += [tr("%s: 사실[%d]은 없는 번호다 (1~%d)") % (item, n, FACT_SECTIONS) for n in bad_facts]
        rows.append((item, tr(verdict) if verdict else tr("(비어 있음)"), tr("%d개 확인") % good + (tr(", %d개 문제") % bad if bad else ""),
                     short(block["title"], 46)))

    bugs = dict.fromkeys(CONFIDENCE, 0)
    for key in sorted((k for k in blocks if k[0] == "B"), key=lambda k: int(k[1:])):
        body = "\n".join(blocks[key]["lines"])
        c = re.search(r"(?i)-\s*(?:확신도|confidence)\s*:\s*[*`\s]*(?:(%s)(?![A-Za-z]))?" % CONFIDENCE_RE, body)
        conf = inside(c.group(1) or "") if c else ""
        cites = [check_cite(repo, saved, cm, cache) for cm in read_cites(body)]
        if not conf:
            problems.append(tr("%s: 확신도가 비었거나 형식이 다르다. 확실, 가능성 있음, 추측 중 하나를 쓴다") % key)
        else:
            bugs[conf] += 1
            if conf == "확실" and not any(ok for ok, _ in cites):
                problems.append(tr("%s: 확신도가 '확실'인데 확인된 증거가 없다") % key)
        problems += [tr("%s: 증거 %s") % (key, msg) for ok, msg in cites if not ok]

    now = repo_state(repo)
    moved = [name for name, key in (("HEAD", "head"), (tr("현재 브랜치"), "branch"), (tr("작업 트리"), "status"),
                                    ("stash", "stash"), (tr("브랜치 목록"), "refs")) if now[key] != saved["state"][key]]
    if moved:
        problems.append(tr("facts를 실행한 뒤로 저장소가 바뀌었다: ") + ", ".join(moved) + tr(". 판정은 읽기만 해야 한다"))

    print(tr("# 판정 검사: %s (%s..%s)") % (label, (saved["old"] or tr("(처음)"))[:10], saved["new"][:10]))
    print(tr("판정문: %s") % verdict_path)
    print("")
    print(tr("| 항목 | 판정 | 증거 | 내용 |"))
    print("|---|---|---|---|")
    for r in rows:
        print("| " + " | ".join(r) + " |")
    print("")
    for group, name in (("C", tr("완료 기준")), ("P", tr("절차"))):
        c = counts[group]
        print(tr("%s: 충족 %d / 미충족 %d / 미확인 %d / 해당 없음 %d (전체 %d)")
              % (name, c["충족"], c["미충족"], c["미확인"], c["해당 없음"], sum(1 for r in rows if r[0][0] == group)))
    print(tr("찾은 버그: ") + ", ".join("%s %d" % (tr(k), v) for k, v in bugs.items()))
    print(tr("저장소 변화: ") + (tr("있음 (") + ", ".join(moved) + ")" if moved else tr("없음")))
    print("")
    if problems:
        print(tr("고칠 것 %d개 (파일을 다시 읽고 판정문을 고친 뒤 check를 다시 실행한다):") % len(problems))
        for p in problems:
            print("- " + p)
        return 1
    print(tr("검사 통과: 판정마다 확인된 증거가 있다."))
    return 0


def cmd_show(args) -> int:
    repo = find_repo(args.repo)
    label, saved = load_state(out_dir(repo, args.out), args.target)
    m = re.fullmatch(r"(.+?):(\d+)(?:-(\d+))?", args.path)
    path = m.group(1) if m else args.path
    revision = saved["old"] if args.old else saved["new"]
    lines, where = resolve_cite(repo, revision, path, {})
    if lines is None:
        raise Fail("%s%s: %s" % (tr("이전:") if args.old else "", path, where))
    in_commit = bool(revision) and bool(git(repo, "ls-tree", "--name-only", revision, "--", where, check=False).strip())
    if in_commit:
        print(tr("# %s%s (커밋 %s, 전체 %d줄)") % (tr("이전:") if args.old else "", where, revision[:10], len(lines)))
    else:
        print(tr("# %s (git이 관리하지 않는 파일이라 지금 작업 폴더에 있는 것을 읽었다, 전체 %d줄)") % (where, len(lines)))
    if args.find:
        hits = [i for i, text in enumerate(lines, 1) if args.find.lower() in text.lower()]
        print(tr("# '%s'이(가) 있는 줄: %d개") % (args.find, len(hits)))
        picked = hits[:200]
    else:
        first = int(m.group(2)) if m else 1
        last = int(m.group(3)) if m and m.group(3) else (first + 15 if m else len(lines))
        first = max(1, first - 15) if m and not m.group(3) else max(1, first)
        picked = list(range(first, min(last, len(lines), first + 399) + 1))
        if picked and picked[-1] < min(last, len(lines)):
            print(tr("# 400줄까지만 보여 준다. 나머지는 줄 범위를 주어 다시 실행한다."))
    for i in picked:
        print("%5d| %s" % (i, lines[i - 1]))
    return 0


def main(argv=None, prog=None, me=None) -> int:
    """prog: the script path to print in the next commands; me: the whole command instead (python, kit folder, verdict)."""
    global PROG, ME
    if prog:
        PROG = prog
    ME = tuple(me) if me else None
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Facts for judging a change in a git repository, and a checker for the verdict.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("facts", "check", "show"):
        p = sub.add_parser(name)
        p.add_argument("target", help="facts: a task ID, a commit, a branch or a range A..B. check, show: the label facts printed")
        if name == "show":
            p.add_argument("path", help="file to print as it is in the judged commit; file:12 or file:12-40 for a part")
            p.add_argument("--old", action="store_true", help="the file as it was before the change")
            p.add_argument("--find", help="print only the lines that contain this text")
        p.add_argument("--repo", default=".", help="any folder inside the repository (default: the current folder)")
        p.add_argument("--out", help="folder for the verdict files (default: $BUG_VERDICT_DIR, else ~/.bug-verdict/<repo>)")
        if name == "facts":
            p.add_argument("--base", help="the branch work starts from (default: origin's default branch, main, master)")
            p.add_argument("--from", dest="start", help="judge from this commit up to the target")
            p.add_argument("--task", help="task ID, when the target is a commit, a branch or a range")
            p.add_argument("--sheet", help="document that has a heading with the task ID (default: searched in the repository)")
            p.add_argument("--criteria", help="text file whose whole content is the criteria for this change")
            p.add_argument("--logs", action="append", help="log folder or file; may be repeated (default: common log folders)")
            p.add_argument("--new", action="store_true", help="make a new numbered verdict form when one already exists")
    args = ap.parse_args(argv)
    try:
        from . import config
        config.load(None)                            # sets the language
    except (Fail, OSError, ValueError):
        pass
    try:
        return {"facts": cmd_facts, "check": cmd_check, "show": cmd_show}[args.cmd](args)
    except Fail as exc:
        print(tr("오류: %s") % exc)
        return 2
