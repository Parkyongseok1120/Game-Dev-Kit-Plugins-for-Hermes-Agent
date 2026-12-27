"""CLI subcommands (`hermes unreal setup | status | build | remove`) for unreal-autoindex."""
from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

h = None


def bind(mod) -> None:
    global h
    h = mod


def _cli_setup(parser) -> None:
    t = h._t
    subs = parser.add_subparsers(dest="unreal_command", required=False)
    p = subs.add_parser("setup", help=t("cli.setup.help"))
    p.add_argument("--build-all", action="store_true", help=t("cli.build_all.help"))
    p.add_argument("--engine-root", action="append", default=[], help=t("cli.engine_root.help"))
    subs.add_parser("status", help=t("cli.status.help"))
    subs.add_parser("build", help=t("cli.build.help"))
    subs.add_parser("remove", help=t("cli.remove.help"))
    parser.set_defaults(func=_cli_dispatch)


def _remember_engine_roots(roots: list[str]) -> None:
    path = h._data_dir() / h.SETTINGS_NAME
    data = h._read_json_cached(path)
    if data is None and path.is_file():
        shutil.copy2(path, path.with_name(path.name + time.strftime(".broken-%Y%m%d-%H%M%S")))
    data = dict(data) if isinstance(data, dict) else {}
    known = [str(v) for v in data.get("engine_roots") or [] if isinstance(v, str)]
    for r in roots:
        r = str(Path(r).expanduser().resolve())
        if r.casefold() not in {k.casefold() for k in known}:
            known.append(r)
    data["engine_roots"] = known
    h._write_json_atomic(path, data)


def _print_engines(engines: list[dict]) -> None:
    t = h._t
    for e in engines:
        index = h._index_root() / e["namespace"] / "rag.sqlite"
        job = h._read_status(h._engine_status_path(e["namespace"]))
        if index.is_file():
            state = t("cli.eng.present")
        elif job and job.get("state") == "running":
            state = t("cli.eng.running", prog=job.get("progress"))
        elif job and job.get("state") == "queued":
            state = t("cli.eng.queued")
        elif job and job.get("state") == "failed":
            state = t("cli.eng.failed", err=job.get("error"))
        elif job and job.get("state") == "skipped":
            state = t("cli.eng.skipped")
        else:
            state = t("cli.eng.none")
        print(f"  - UE {e['version']} ({e.get('fullVersion')}): {e['root']} -> {state}")


def _cli_dispatch(args) -> int:
    t = h._t
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sub = getattr(args, "unreal_command", None) or "status"
    if sub == "remove":
        res = h.remove()
        if res.get("backup"):
            print(t("cli.backup", path=res["backup"]))
        print(res.get("message") or "")
        jobs = res.get("jobs") or []
        if not jobs:
            print(t("cli.no_jobs"))
        for j in jobs:
            if not j.get("wasRunning"):
                print(t("cli.job_cleaned", what=j["what"]))
            elif j.get("stopped"):
                print(t("cli.job_stopped", what=j["what"], pid=j["pid"]))
            else:
                print(t("cli.job_stop_fail", what=j["what"], pid=j["pid"]))
        if res.get("state") == "removed":
            print(t("cli.kept_data", root=h._index_root()))
            print(t("cli.disconnect_soon"))
        return 0 if res.get("ok") else 1
    if sub in {"setup", "build"}:
        h._set_auto_setup_off(False)
    if sub == "setup":
        if args.engine_root:
            _remember_engine_roots(args.engine_root)
        res = h.setup(build_all=bool(args.build_all))
        print(res.get("message") or (t("cli.registered") if res.get("changed") else t("cli.already_reg")))
        if res.get("engines"):
            print(t("cli.detected_engines"))
            _print_engines(res["engines"])
        if res.get("backup"):
            print(t("cli.backup", path=res["backup"]))
        if res.get("build"):
            b = res["build"]
            if b.get("started"):
                print(t("cli.build_started", vers=", ".join(b.get("engines") or [])))
            if b.get("message"):
                print(b["message"])
        if res.get("changed"):
            print(t("cli.reload_soon"))
        return 0 if res.get("ok") else 1
    if sub == "build":
        res = h.setup(build_all=True)
        if not res.get("ok") or res.get("state") != "managed":
            print(res.get("message") or t("cli.not_registered"))
            return 0 if res.get("ok") else 1
        b = res.get("build") or {}
        if b.get("started"):
            print(t("cli.build_started_min", vers=", ".join(b.get("engines") or [])))
            if b.get("message"):
                print(b["message"])
        else:
            print(b.get("message"))
        return 0
    rag = h._mcp_entries().get(h.MCP_SERVER) or {}
    kind = (t("cli.kind_managed") if h._managed(rag) else t("cli.kind_user")) if rag else t("cli.kind_none")
    bad = "" if not rag or h._entry_usable(rag) else t("cli.unusable")
    print(t("cli.status_line", mode=h.mode(), kind=kind, bad=bad))
    print(t("cli.index_dir", root=h._index_root()))
    if h._auto_setup_off():
        print(t("cli.auto_off"))
    engines = h.detect_engines(force=True)
    print(t("cli.detected_engines") if engines else t("cli.no_engines"))
    _print_engines(engines)
    return 0
