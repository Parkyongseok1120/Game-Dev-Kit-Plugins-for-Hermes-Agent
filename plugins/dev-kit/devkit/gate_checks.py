"""Built-in commit gate checks extracted from gate.py (hygiene, tests, task scope, imports)."""
from __future__ import annotations

import os
import re

from . import deps, profiles
from .gitio import INDEX, WORKTREE, blob_sizes, blobs_read, file_at, git, head, is_ancestor, rev, tracked
from .lang import Lang
from .msg import t
from .tasktext import find_task_text, id_regex, lead_id
from .testdiff import analyze_tests, bare_name
from .util import SECRET_RE, norm, short

CONFLICT_RE = re.compile(r"^(?:<{7}|>{7})(?:\s|$)")
FAKE_SECRET = re.compile(r"(?i)example|dummy|fake|sample|placeholder|xxxx|0000|1234|abcd|redacted|your[_-]?")
DEBUG_RE = re.compile(
    r"\bconsole\.(?:log|debug|trace|dir)\s*\(|\bdebugger\s*;|\bpdb\.set_trace\s*\(|\bbreakpoint\s*\(\s*\)|^\s*import\s+i?pdb\b"
    r"|\bdbg!\s*\(|\bSystem\.(?:out|err)\.print(?:ln)?\s*\(|\.printStackTrace\s*\(\s*\)|\bvar_dump\s*\(|\bprint_r\s*\(")
TODO_RE = re.compile(r"(?://|#|/\*|^\s*\*|--|;)[^\n]*?\b(TODO|FIXME|XXX|HACK)\b")
CODE_COMMENT = re.compile(r"^\s*(?://+|#(?!\s*(?:include|define|if|ifdef|ifndef|endif|else|elif|pragma|region|endregion|undef|import)\b)(?![!\[]))\s?(.*)$")
CODE_LIKE = re.compile(r"[;{}]\s*$|^\s*(?:if|for|while|return|var|let|const|auto|int|float|double|bool|def|class|func|fn|elif|else)\b"
                       r"|^\s*[\w.\[\]>-]+\s*\(.*\)\s*;?\s*$|^\s*[\w.\[\]>-]+\s*[-+*/]?=\s*\S")

# ------------------------------------------------------------------ the checks
def _finding(item, cls, file="", line=0, text="", detail="", fix="", subject="") -> dict:
    return {"item": item, "cls": cls, "file": file, "line": line, "text": text, "detail": detail, "fix": fix,
            "key": "%s:%s" % (item, subject or file)}


def looks_secret(text: str) -> bool:
    """Not a placeholder, and for the loose `sk-...` shape not a hyphenated name (sk-my-long-css-class-name-...)."""
    if FAKE_SECRET.search(text) or len(set(text)) <= 6:
        return False
    return not text.startswith("sk-") or bool(re.search(r"\d", text) and re.search(r"[A-Z]", text))


def hygiene(repo, files: list[dict], cfg: dict, profile, default_rev: str = INDEX) -> list[dict]:
    out = []
    dbg = profiles.debug_pattern(profile)
    sizes: dict = {}
    for r in {f.get("rev", default_rev) for f in files if f["binary"]}:
        sizes.update(blob_sizes(repo, r, [f["path"] for f in files if f["binary"] and f.get("rev", default_rev) == r]))
    for f in files:
        if f["binary"]:
            if f["status"] in "AM":
                size = sizes.get(f["path"]) or 0
                if size >= int(cfg.get("large_binary_kb") or 1024) * 1024:
                    out.append(_finding("large_binary", "warn", f["path"], 0, "", t("gate.large_binary", size // 1024)))
            continue
        lang = Lang(f["path"])
        code_file = f["kind"] in ("code", "test")
        run: list = []
        for no, text in sorted(f["add_lines"].items()):
            if CONFLICT_RE.match(text):
                out.append(_finding("conflict", "block", f["path"], no, short(text, 60), t("gate.conflict"), t("gate.conflict.fix")))
            m = SECRET_RE.search(text)
            if m and looks_secret(m.group(0)):
                out.append(_finding("secret", "block", f["path"], no, m.group(0)[:6] + "…", t("gate.secret"), t("gate.secret.fix")))
            if not code_file:
                continue
            code = lang.code(text)
            if f["kind"] == "code" and (DEBUG_RE.search(code) or (dbg and dbg.search(code))):
                out.append(_finding("debug_output", "warn", f["path"], no, short(text, 90), t("gate.debug")))
            tm = TODO_RE.search(text)
            if tm:
                out.append(_finding("new_todo", "warn", f["path"], no, short(text, 90), t("gate.todo", tm.group(1))))
            cm = CODE_COMMENT.match(text)
            if cm and cm.group(1).strip() and CODE_LIKE.search(cm.group(1)):
                if run and run[-1][0] == no - 1:
                    run.append((no, text))
                else:
                    run = [(no, text)]
                if len(run) == 3:
                    out.append(_finding("commented_code", "warn", f["path"], run[0][0], short(run[0][1], 90), t("gate.commented")))
            else:
                run = []
    return _merge_many(out)


def _merge_many(found: list[dict]) -> list[dict]:
    """At most three findings of one warning kind per file, then a count."""
    out, seen = [], {}
    for f in found:
        if f["cls"] != "warn":
            out.append(f)
            continue
        k = (f["item"], f["file"])
        seen[k] = seen.get(k, 0) + 1
        if seen[k] <= 3:
            out.append(f)
        elif seen[k] == 4:
            out.append(dict(f, line=0, text="", detail=t("gate.more")))
    return out


def weakened(repo, old, new, files: list[dict], message: str | None, known: bool) -> list[dict]:
    """Existing tests made weaker: assertions removed, an early return, a skip mark, an assertion turned into a comment,
    a test file deleted. Allowed (reported as a warning) when the commit message body names the test."""
    if not files:
        return []
    res = analyze_tests(repo, old, new, files)
    added = {norm(x) for f in files for x in f["add_lines"].values()}
    body = "\n".join((message or "").split("\n")[1:]) if known else ""
    rows = []
    for r in res["removed"]:
        if r["text"] in added:
            continue                         # moved to another test or file, not removed
        rows.append(("removed", r["file"], r["line"], r["text"], r["test"], t("gate.weak.removed", r["test"] or "?")))
    for s in res["skips"]:
        if s["existing"]:
            rows.append(("return", s["file"], s["line"], s["text"], s["test"], t("gate.weak.return", s["test"], s["asserts_after"])))
    for mk in res["markers"]:
        if mk.get("existing"):
            rows.append(("marker", mk["file"], mk["line"], mk["text"], mk["test"],
                         t("gate.weak.comment" if mk.get("commented") else "gate.weak.skip", mk["test"])))
    for path in res["deleted_files"]:
        rows.append(("deleted", path, 0, "", os.path.basename(path), t("gate.weak.deleted")))
    out = []
    for kind, path, line, text, test, detail in rows:
        names = {test, bare_name(test or ""), (test or "").split(".")[-1], (test or "").split("::")[-1]}
        named = any(n and len(n) >= 4 and n in body for n in names)
        if named:
            out.append(_finding("test_weakened", "warn", path, line, short(text, 100), detail + " " + t("gate.weak.named"), "",
                                test or path))
        elif not known:
            out.append(_finding("test_weakened", "approve", path, line, short(text, 100), detail + " " + t("gate.weak.nomsg"),
                                t("gate.weak.fix"), test or path))
        else:
            out.append(_finding("test_weakened", "block", path, line, short(text, 100), detail, t("gate.weak.fix"), test or path))
    return out


def task_findings(repo, task: dict | None, title: str, branch: str, files: list[dict], task_files: list[dict],
                  new_tests: list, wip: bool, range_titles: list[str], names: set) -> list[dict]:
    out = []
    if not task or not task.get("id"):
        return out
    tid = task["id"]
    pat = id_regex(tid)
    if not wip:
        lid = lead_id(title or "")
        if title and lid and not pat.fullmatch(lid):
            out.append(_finding("task_mismatch", "approve", "", 0, short(title, 80), t("gate.mismatch.title", tid, lid),
                                t("gate.mismatch.fix"), "title"))
        bid = lead_id(branch.rsplit("/", 1)[-1], branch=True) if branch and branch != "HEAD" else None
        if bid and not pat.fullmatch(bid):
            out.append(_finding("task_mismatch", "approve", "", 0, branch, t("gate.mismatch.branch", tid, bid),
                                t("gate.mismatch.fix"), "branch"))
        for other in range_titles:
            o = lead_id(other)
            if o and not pat.fullmatch(o):
                out.append(_finding("task_mismatch", "approve", "", 0, short(other, 80), t("gate.mismatch.title", tid, o),
                                    t("gate.mismatch.fix"), "title:" + o))
                break
    sheet = task.get("sheet_parsed")
    if sheet and not wip:
        names = names | {os.path.basename(f["path"]) for f in task_files}
        in_repo = [s for s in sheet["files"] if os.path.basename(s) in names]
        hit = [s for s in in_repo if any(_same_file(f["path"], s) for f in task_files)]
        added_text = "\n".join(x for f in task_files for x in f["add_lines"].values())
        present = [w for w in sheet["identifiers"] if re.search(r"(?<!\w)%s(?!\w)" % re.escape(w), added_text)]
        if (in_repo or sheet["identifiers"]) and not hit and not present:
            out.append(_finding("task_swapped", "approve", task.get("sheet", ""), 0, "",
                                t("gate.swapped", len(in_repo), len(sheet["identifiers"])), t("gate.swapped.fix"), tid))
        want = sheet.get("listed_tests") or 0
        if want and len(new_tests) < want:
            out.append(_finding("test_count", "warn", task.get("sheet", ""), 0, "", t("gate.test_count", want, len(new_tests)),
                                t("gate.test_count.fix"), tid))
    return out


def _same_file(a: str, b: str) -> bool:
    return a == b or a.endswith("/" + b) or b.endswith("/" + a) or os.path.basename(a) == os.path.basename(b)


def task_start(repo, task_id: str | None, top: str | None, base: str | None, anchor: dict | None) -> str | None:
    """The commit this task's work starts from: where the task was started, else below the run of commits whose
    titles carry the task ID. None at the root."""
    if not top:
        return None
    if anchor and anchor.get("start_commit") and task_id and anchor.get("id") and id_regex(anchor["id"]).fullmatch(task_id):
        if is_ancestor(repo, anchor["start_commit"], top):
            return anchor["start_commit"]
    if not task_id:
        return top
    pat = id_regex(task_id)
    rng = ["%s..%s" % (base, top)] if base and rev(repo, base) else ["-n", "200", top]
    start = top
    for row in git(repo, "log", "--first-parent", "--format=%H%x1f%P%x1f%s", *rng, check=False).split("\n"):
        if not row:
            continue
        sha, parents, subject = row.split("\x1f", 2)
        lid = lead_id(subject)
        if lid and pat.fullmatch(lid) or (not lid and pat.search(subject)):
            start = (parents.split() or [None])[0]
            if start is None:
                return None
        else:
            break
    return start


def branch_finding(repo, base: str | None, start: str | None, branch: str, cfg: dict, task_known: bool) -> list[dict]:
    """The work does not start from the base branch: it sits on top of other unmerged commits."""
    if not base or start is None or not task_known or (branch and branch == base):
        return []
    if is_ancestor(repo, start, base):
        return []
    stacked = [r for r in git(repo, "log", "--format=%h %s", "%s..%s" % (base, start), check=False).split("\n") if r]
    cls = "block" if cfg.get("branch_check") == "block" else "warn"
    return [_finding("branch_base", cls, "", 0, start[:10], t("gate.branch", base, len(stacked), ", ".join(short(s, 40) for s in stacked[:3])),
                     t("gate.branch.fix", base), "branch")]


def import_findings(repo, files: list[dict], profile) -> list[dict]:
    out = []
    code = [f for f in files if not f["binary"] and f["status"] != "D" and f["kind"] in ("code", "test") and f["add_lines"]]
    if not code:
        return out
    listed = tracked(repo) + [f["path"] for f in files if f["status"] == "A"]
    resolver = deps.Resolver(sorted(set(listed)), lambda p: file_at(repo, INDEX, p) or file_at(repo, WORKTREE, p))
    declared = None
    local = {p.split("/")[0].split(".")[0] for p in listed} | {os.path.splitext(os.path.basename(p))[0] for p in listed}
    check_inc = getattr(profile, "CHECK_INCLUDES", True) if profile is not None else True
    for f in code:
        lines = file_at(repo, f.get("rev", INDEX), f["path"]) or []
        for no, kind, spec in deps.extract(f["path"], lines):
            if no not in f["add_lines"] or kind in ("using", "jvm", "gdclass", "sysinclude"):
                continue
            if kind == "include" and not check_inc:
                continue
            status, _ = resolver.resolve(f["path"], kind, spec)
            if status == "repo":
                continue
            if status == "unresolved":
                if kind == "include" and _used_before(repo, '"%s"' % spec):
                    continue
                out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.file", spec)))
                continue
            if kind in ("py", "js", "go", "rsuse", "crate"):
                if declared is None:
                    declared = deps.declared_packages(listed, lambda p: file_at(repo, INDEX, p))
                if not deps.package_known(kind, spec, declared, local):
                    out.append(_finding("unknown_import", "warn", f["path"], no, spec, t("gate.import.pkg", spec)))
    return _merge_many(out)


def _used_before(repo, text: str) -> bool:
    return bool(git(repo, "grep", "-F", "-l", "-e", text, "HEAD", "--", check=False).strip()) if head(repo) else False


def unity_meta_findings(repo, files: list[dict], old, new, profile, listed: list[str]) -> list[dict]:
    """Unity `.meta` integrity commit gate: orphan .meta, unpaired asset/script moves, and duplicate GUIDs.
    Respects Unity's `~` suffix (Samples~, Documentation~) and `.` hidden folder ignore rules."""
    if getattr(profile, "NAME", "") != "Unity" or not files:
        return []
    from pathlib import Path
    from . import unityrefs

    proj_rel = profile.project_root(listed)
    if proj_rel is None:
        return []
    assets_pfx = (proj_rel + "/Assets/") if proj_rel else "Assets/"
    pkgs_pfx = (proj_rel + "/Packages/") if proj_rel else "Packages/"
    has_pkg_metas = any(p.startswith(pkgs_pfx) and p.lower().endswith(".meta") for p in listed)

    def _in_meta_scope(path: str) -> bool:
        if unityrefs.is_unity_ignored(path):
            return False
        if path.startswith(assets_pfx):
            return True
        return has_pkg_metas and path.startswith(pkgs_pfx)

    deleted_paths = {f["path"] for f in files if f["status"] == "D"} | {f["old_path"] for f in files if f["status"] == "R"}
    added_paths = {f["path"] for f in files if f["status"] in ("A", "R")}
    listed_set = set(listed)
    after = (listed_set - deleted_paths) | added_paths
    renamed_map = {f["old_path"]: f["path"] for f in files if f["status"] == "R"}

    # Detect D+A same-basename moves when git rename similarity didn't classify as R
    da_deleted_by_base: dict[str, list[str]] = {}
    for f in files:
        p = f["path"]
        if f["status"] == "D" and not p.lower().endswith(".meta") and _in_meta_scope(p):
            da_deleted_by_base.setdefault(os.path.basename(p).lower(), []).append(p)
    da_added_by_base: dict[str, list[str]] = {}
    for f in files:
        p = f["path"]
        if f["status"] == "A" and not p.lower().endswith(".meta") and _in_meta_scope(p):
            da_added_by_base.setdefault(os.path.basename(p).lower(), []).append(p)
    da_moved_added: set[str] = set()

    out: list[dict] = []
    # 1. Orphan .meta when target file/folder was deleted, newly added .meta with no target,
    #    or newly added file/asset missing its paired .meta
    for f in files:
        p = f["path"]
        if not _in_meta_scope(p):
            continue
        if f["status"] == "D" and not p.lower().endswith(".meta"):
            meta = p + ".meta"
            if meta in after:
                out.append(_finding("unity_meta", "warn", meta, 0, "", t("gate.unity.meta_orphan", p),
                                    t("gate.unity.meta_orphan.fix"), "orphan:" + meta))
        elif f["status"] == "A" and p.lower().endswith(".meta"):
            target = p[:-5]
            has_target = (target in after) or any(x.startswith(target + "/") for x in after)
            if not has_target:
                out.append(_finding("unity_meta", "warn", p, 0, "", t("gate.unity.meta_orphan", target),
                                    t("gate.unity.meta_orphan.fix"), "orphan:" + p))
        elif f["status"] == "A" and not p.lower().endswith(".meta"):
            base_low = os.path.basename(p).lower()
            d_cands = da_deleted_by_base.get(base_low) or []
            a_cands = da_added_by_base.get(base_low) or []
            if len(d_cands) == 1 and len(a_cands) == 1 and d_cands[0] != p:
                old_p = d_cands[0]
                old_meta, new_meta = old_p + ".meta", p + ".meta"
                da_moved_added.add(p)
                if old_meta in listed_set and (old_meta in after or new_meta not in after):
                    out.append(_finding("unity_meta", "warn", p, 0, "", t("gate.unity.meta_move", old_p, old_meta),
                                        t("gate.unity.meta_move.fix"), "move:" + p))
                    continue
            meta = p + ".meta"
            if meta not in after and not (Path(repo) / meta).is_file():
                out.append(_finding("unity_meta", "warn", p, 0, "", t("gate.unity.meta_missing", p, meta),
                                    t("gate.unity.meta_missing.fix"), "missing:" + p))

    # 2. Unpaired move (R) without moving its sibling .meta -> breaks GUID references
    for f in files:
        if f["status"] != "R":
            continue
        old_p, new_p = f["old_path"], f["path"]
        if old_p.lower().endswith(".meta") or not (_in_meta_scope(old_p) or _in_meta_scope(new_p)):
            continue
        old_meta, new_meta = old_p + ".meta", new_p + ".meta"
        if old_meta in listed_set and renamed_map.get(old_meta) != new_meta:
            out.append(_finding("unity_meta", "warn", new_p, 0, "", t("gate.unity.meta_move", old_p, old_meta),
                                t("gate.unity.meta_move.fix"), "move:" + new_p))

    # 3. Duplicate GUID across active .meta files (block!)
    changed_metas = [
        f for f in files
        if f["status"] in ("A", "M", "R") and f["path"].lower().endswith(".meta") and _in_meta_scope(f["path"])
    ]
    if changed_metas:
        gmap = unityrefs.load_guid_map(Path(repo), [x for x in listed if x not in deleted_paths])
        guid_owners: dict[str, set[str]] = {}
        for target_rel, guid in gmap.items():
            meta_rel = target_rel + ".meta"
            if meta_rel not in deleted_paths and guid:
                guid_owners.setdefault(guid, set()).add(meta_rel)
        # Update owners with the commit's new .meta contents
        changed_by_meta: dict[str, str] = {}
        for f in changed_metas:
            mpath = f["path"]
            for s in guid_owners.values():
                s.discard(mpath)
            lines = file_at(repo, f.get("rev", new), mpath)
            if lines is None and (Path(repo) / mpath).is_file():
                try:
                    lines = (Path(repo) / mpath).read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    lines = []
            guid = unityrefs.guid_from_meta_text("\n".join(lines or []))
            if guid:
                changed_by_meta[mpath] = guid
                guid_owners.setdefault(guid, set()).add(mpath)
        reported_guids: set[str] = set()
        for mpath, guid in sorted(changed_by_meta.items()):
            owners = sorted(guid_owners.get(guid, set()))
            if len(owners) > 1 and guid not in reported_guids:
                reported_guids.add(guid)
                sample = ", ".join(owners[:3]) + (" ..." if len(owners) > 3 else "")
                out.append(_finding("unity_meta", "block", mpath, 0, guid[:12], t("gate.unity.meta_dup", guid[:12], sample),
                                    t("gate.unity.meta_dup.fix"), "dup:" + guid[:12]))
    return _merge_many(out)



