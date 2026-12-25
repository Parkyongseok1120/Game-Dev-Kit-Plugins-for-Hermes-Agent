"""Portable automated test suite for Hermes Game Dev-Kit Plugins (v0.4.2).

Runs on Windows, macOS, and Linux using Python's standard library unittest.
Tests:
  - dev-kit:
      * editguard: write_file truncation & placeholder-omission guard, game-engine binary/asset
                   & *.generated.h protection
      * quicklint: .uproject/.uplugin JSON check, C++/C#/GDScript bracket & UPROPERTY macro check,
                   and intentional non-overlap on .py/.json/.yaml (handled by Hermes core)
      * trim: long terminal output trimming, C++/UBT/MSVC/C# compiler error summary & template-note
              collapsing, cross-edit recurring-error loop hint, API-mismatch hint
      * uecrash: CrashContext.runtime-xml & Saved/Logs/*.log compact extraction
      * profiles/unreal: automatic UE install matching from .uproject EngineAssociation
      * config: OS locale auto-detection (ko / en)
      * handoff: save + one-shot new-session injection
  - unreal-autoindex: prompt wrapper/attachment stripping, cron skip, 2-stage workspace detection
  - fresh-facts: attachment stripping + arithmetic detection
  - calculator: engineering/trig evaluation
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "plugins"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str) -> str:
    cp = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return cp.stdout.strip()


class TestDevKitFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_home = tempfile.TemporaryDirectory()
        os.environ["DEVKIT_HOME"] = cls._tmp_home.name
        sys.path.insert(0, str(PLUGINS / "dev-kit"))
        import devkit.config as config
        import devkit.editguard as editguard
        import devkit.handoff as handoff
        import devkit.profiles.unreal as ue_profile
        import devkit.quicklint as quicklint
        import devkit.trim as trim
        import devkit.uecrash as uecrash
        cls.config = config
        cls.editguard = editguard
        cls.handoff = handoff
        cls.ue_profile = ue_profile
        cls.quicklint = quicklint
        cls.trim = trim
        cls.uecrash = uecrash

    @classmethod
    def tearDownClass(cls):
        cls._tmp_home.cleanup()

    def _make_repo(self) -> tuple[tempfile.TemporaryDirectory, Path]:
        td = tempfile.TemporaryDirectory()
        repo = Path(td.name)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "test@example.com")
        _git(repo, "config", "user.name", "Test")
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "init")
        return td, repo

    def test_editguard_catches_truncation_placeholders_and_game_assets(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            big = base / "Character.cpp"
            big.write_text("\n".join(f"int Line{i} = {i};" for i in range(120)) + "\n", encoding="utf-8")

            cfg_approve = dict(self.config.DEFAULTS, edit_guard="approve")
            cfg_block = dict(self.config.DEFAULTS, edit_guard="block")
            cfg_off = dict(self.config.DEFAULTS, edit_guard="off")

            # 1. Placeholder omission comment
            ph_content = "void Tick() {\n    // ... existing code ...\n}\n"
            hit = self.editguard.check_edit("write_file", {"path": str(big), "content": ph_content}, str(base), cfg_approve)
            self.assertIsNotNone(hit)
            self.assertEqual(hit["action"], "approve")
            self.assertEqual(hit["rule_key"], "dev-kit:edit:placeholder")

            # 2. Severe shrinkage (>55% lost on 120-line file) without placeholder comment
            tiny = "\n".join(f"int Line{i} = {i};" for i in range(20)) + "\n"
            hit2 = self.editguard.check_edit("write_file", {"path": str(big), "content": tiny}, str(base), cfg_block)
            self.assertIsNotNone(hit2)
            self.assertEqual(hit2["action"], "block")
            self.assertEqual(hit2["rule_key"], "dev-kit:edit:shrink")

            # Normal small edit passes cleanly
            normal = "\n".join(f"int Line{i} = {i};" for i in range(118)) + "\n"
            self.assertIsNone(self.editguard.check_edit("write_file", {"path": str(big), "content": normal}, str(base), cfg_approve))
            self.assertIsNone(self.editguard.check_edit("write_file", {"path": str(big), "content": ph_content}, str(base), cfg_off))

            # 3. Game engine binary, generated header, and existing serialized asset
            for bad_name in ("Hero.uasset", "Level01.umap", "MyActor.generated.h"):
                g_hit = self.editguard.check_edit("write_file", {"path": str(base / bad_name), "content": "x"}, str(base), cfg_block)
                self.assertIsNotNone(g_hit, f"Expected editguard hit for {bad_name}")
                self.assertEqual(g_hit["action"], "block")

            prefab = base / "Player.prefab"
            prefab.write_text("%YAML 1.1\n", encoding="utf-8")
            p_hit = self.editguard.check_edit("patch", {"path": str(prefab), "old_string": "1.1", "new_string": "1.2"}, str(base), cfg_approve)
            self.assertIsNotNone(p_hit)
            self.assertEqual(p_hit["rule_key"], "dev-kit:edit:game_asset")

    def test_quicklint_game_files_only_and_skips_hermes_builtin_exts(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Non-overlap: Hermes already lints .py/.json/.yaml, so quicklint stays silent on them
            py_bad = d / "broken.py"
            py_bad.write_text("def bad(:\n    pass\n", encoding="utf-8")
            self.assertIsNone(self.quicklint.check_file(py_bad, {"quicklint": "on"}))

            # .uproject JSON check
            up_ok = d / "Game.uproject"
            up_ok.write_text('{"FileVersion": 3, "EngineAssociation": "5.8"}\n', encoding="utf-8")
            self.assertIsNone(self.quicklint.check_file(up_ok, {"quicklint": "on"}))

            up_bad = d / "Bad.uproject"
            up_bad.write_text('{"FileVersion": 3,}\n', encoding="utf-8")
            self.assertIsNotNone(self.quicklint.check_file(up_bad, {"quicklint": "on"}))

            # C++ clean (with raw string + comments containing unbalanced brackets)
            cpp_ok = d / "Good.h"
            cpp_ok.write_text(
                '// comment with { unbalanced (\n'
                'UCLASS()\n'
                'class AGood : public AActor {\n'
                '    const char* s = R"raw(unbalanced {{{ )raw";\n'
                '};\n',
                encoding="utf-8",
            )
            self.assertIsNone(self.quicklint.check_file(cpp_ok, {"quicklint": "on"}))

            # C++ unclosed UPROPERTY macro paren
            cpp_bad = d / "Bad.h"
            cpp_bad.write_text(
                'UCLASS()\n'
                'class ABad : public AActor {\n'
                '    UPROPERTY(EditAnywhere, BlueprintReadWrite\n'
                '    int32 Health;\n'
                '};\n',
                encoding="utf-8",
            )
            err = self.quicklint.check_file(cpp_bad, {"quicklint": "on"})
            self.assertIsNotNone(err)
            self.assertTrue("Bad.h" in err)

            # GDScript bracket mismatch
            gd_bad = d / "player.gd"
            gd_bad.write_text("# comment )\nfunc move(x:\n    pass\n", encoding="utf-8")
            self.assertIsNotNone(self.quicklint.check_file(gd_bad, {"quicklint": "on"}))

    def test_trim_compiler_error_summary_loop_breaker_and_api_hint(self):
        td, repo = self._make_repo()
        try:
            cfg = dict(self.config.DEFAULTS, output_trim="on", output_trim_lines=40, output_trim_chars=1500)
            lines = [f"[{i}/120] Compile CombatComponent.cpp" for i in range(1, 35)]
            lines.append(r"D:\Proj\Source\Combat.cpp(42): error C2039: 'GetDashCooldown': is not a member of 'UCombatComponent'")
            lines += [f"note: see reference to function template instantiation 'void Foo<{i}>()' being compiled" for i in range(25)]
            lines.append(r"D:\Proj\Source\Combat.cpp(58): error LNK2019: unresolved external symbol Foo")
            lines += [f"tail line {i}" for i in range(40)]
            big = "\x1b[31m" + "\n".join(lines) + "\x1b[0m"

            out1 = self.trim.process_output("Build.bat", big, 1, repo=repo, session_id="loop-s", cfg=cfg)
            self.assertIsNotNone(out1)
            self.assertIn("error C2039", out1)
            self.assertIn("error LNK2019", out1)
            self.assertIn("API", out1)
            self.assertTrue("컴파일 에러 요약" in out1 or "compiler error summary" in out1)
            self.assertLess(len(out1), len(big))

            # Repeat exact same failure -> loop breaker fires on 2nd consecutive hit.
            out2 = self.trim.process_output("Build.bat", big, 1, repo=repo, session_id="loop-s", cfg=cfg)
            self.assertTrue("루프" in out2 or "loop" in out2.lower())

            # A passing run resets the streak.
            self.trim.process_output("Build.bat", "Result: Succeeded", 0, repo=repo, session_id="loop-s", cfg=cfg)
            out3 = self.trim.process_output("Build.bat", big, 1, repo=repo, session_id="loop-s", cfg=cfg)
            self.assertFalse("루프" in out3 or "loop" in out3.lower())
        finally:
            td.cleanup()

    def test_uecrash_extracts_crash_xml_and_saved_log_compactly(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "MyGame"
            (proj / "Saved" / "Crashes" / "UECC-Windows-0001").mkdir(parents=True)
            (proj / "Saved" / "Logs").mkdir(parents=True)
            (proj / "MyGame.uproject").write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")

            xml = (
                "<FGenericCrashContext><RuntimeProperties>"
                "<CrashType>Assert</CrashType>"
                "<BuildVersion>++UE5+Release-5.8</BuildVersion>"
                "<ErrorMessage>Assertion failed: HealthComp != nullptr [File:Combat.cpp] [Line:88]</ErrorMessage>"
                "<CallStack>"
                "UnrealEditor_Core!FDebug::CheckVerifyFailed()\n"
                "UnrealEditor_MyGame!UCombatComponent::ApplyHit() [Combat.cpp:88]\n"
                "UnrealEditor_Engine!AActor::Tick()\n"
                "</CallStack>"
                "</RuntimeProperties></FGenericCrashContext>"
            )
            (proj / "Saved" / "Crashes" / "UECC-Windows-0001" / "CrashContext.runtime-xml").write_text(xml, encoding="utf-8")
            log_lines = ["LogInit: Display: Starting engine..."] * 200
            log_lines.append("LogWindows: Error: Fatal error: Assertion failed: HealthComp != nullptr")
            log_lines.append("LogWindows: Error: UnrealEditor_MyGame!UCombatComponent::ApplyHit()")
            (proj / "Saved" / "Logs" / "MyGame.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")

            data = self.uecrash.summarize(proj)
            text = self.uecrash.render(data)
            self.assertTrue(data["ok"])
            self.assertIn("HealthComp != nullptr", text)
            self.assertIn("UCombatComponent::ApplyHit", text)
            self.assertLess(len(text.splitlines()), 40)

    def test_unreal_profile_auto_detects_matching_engine_from_uproject(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            fake_hermes = d / "hermes"
            (fake_hermes / "plugin-data" / "unreal-autoindex").mkdir(parents=True)
            eng = d / "Engines" / "UE_5.99"
            (eng / "Engine" / "Build" / "BatchFiles").mkdir(parents=True)
            (eng / "Engine" / "Build" / "Build.version").write_text(
                json.dumps({"MajorVersion": 5, "MinorVersion": 99, "PatchVersion": 0}), encoding="utf-8"
            )
            (fake_hermes / "plugin-data" / "unreal-autoindex" / "settings.json").write_text(
                json.dumps({"engine_roots": [str(d / "Engines")]}), encoding="utf-8"
            )
            repo = d / "Proj"
            repo.mkdir()
            (repo / "Demo.uproject").write_text(json.dumps({"EngineAssociation": "5.99"}), encoding="utf-8")

            prev = os.environ.get("HERMES_HOME")
            os.environ["HERMES_HOME"] = str(fake_hermes)
            try:
                resolved = self.ue_profile.find_engine(repo, "Demo.uproject", {})
                self.assertIsNotNone(resolved)
                self.assertEqual(Path(resolved).resolve(), eng.resolve())
                cmds = self.ue_profile.commands(["Demo.uproject"], {}, repo)
                self.assertIn("build", cmds)
                self.assertIn("DemoEditor", cmds["build"])
            finally:
                if prev is None:
                    os.environ.pop("HERMES_HOME", None)
                else:
                    os.environ["HERMES_HOME"] = prev

    def test_os_locale_auto_detection(self):
        saved = {k: os.environ.get(k) for k in ("DEVKIT_LANG", "LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE")}
        try:
            for k in saved:
                os.environ.pop(k, None)
            os.environ["LANG"] = "en_US.UTF-8"
            self.assertEqual(self.config.resolve_lang("auto"), "en")
            os.environ["LANG"] = "ko_KR.UTF-8"
            self.assertEqual(self.config.resolve_lang("auto"), "ko")
            # Explicit setting overrides OS locale
            self.assertEqual(self.config.resolve_lang("en"), "en")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_config_save_and_cli_settings_roundtrip(self):
        td, repo = self._make_repo()
        try:
            p = self.config.save(repo, "edit_guard", "block")
            self.assertTrue(p.is_file())
            self.assertEqual(self.config.load(repo)["edit_guard"], "block")
            self.config.save(repo, "edit_guard", None)
            self.assertEqual(self.config.load(repo)["edit_guard"], "block")
        finally:
            td.cleanup()

    def test_handoff_save_and_single_new_session_injection(self):
        td, repo = self._make_repo()
        try:
            path, body = self.handoff.save_handoff(repo, "Check Dash cooldown next")
            self.assertTrue(path.is_file())
            self.assertIn("Check Dash cooldown next", body)

            first_inject = self.handoff.take_for_new_session(repo)
            self.assertIsNotNone(first_inject)
            self.assertIn("Check Dash cooldown next", first_inject)
            self.assertIsNone(self.handoff.take_for_new_session(repo))
            self.assertIn("Check Dash cooldown next", self.handoff.show_handoff(repo))
        finally:
            td.cleanup()


    def test_dev_command_uses_workspace_seen_in_turn_not_profile_cwd(self):
        # Slash commands run outside the turn scope, where ctx.session_cwd() is the profile folder.
        devkit_plugin = _load("devkit_plugin_ci_test", PLUGINS / "dev-kit" / "__init__.py")
        td, repo = self._make_repo()
        with td, tempfile.TemporaryDirectory() as profile_dir:
            class FakeCtx:
                def session_cwd(self):
                    return profile_dir
            old = devkit_plugin._ctx
            devkit_plugin._ctx = FakeCtx()
            try:
                self.assertEqual(devkit_plugin._command_session_folder("s-unknown"), profile_dir)
                devkit_plugin._remember_cwd("s-1", str(repo))
                self.assertEqual(devkit_plugin._command_session_folder("s-1"), str(repo))
                devkit_plugin._remember_cwd("s-1", str(Path(str(repo)) / "missing"))
                self.assertEqual(devkit_plugin._command_session_folder("s-1"), str(repo))
            finally:
                devkit_plugin._ctx = old


class TestUnrealAutoindexAndFreshFacts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.uai = _load("uai_ci_test", PLUGINS / "unreal-autoindex" / "__init__.py")
        cls.ff = _load("ff_ci_test", PLUGINS / "fresh-facts" / "__init__.py")
        cls.calc = _load("calc_ci_test", PLUGINS / "calculator" / "__init__.py")

    def test_prompt_stripping_blocks_attached_doc_and_cron_false_triggers(self):
        attached = (
            "@file:C:\\Users\\demo\\AppData\\Local\\hermes\\attachments\\pasted_2026-12-21.txt\n\n"
            "첨부한 글을 다듬어 줘.\n\n"
            "--- Attached Context ---\n\n"
            "언리얼 UE5 ACharacter UPROPERTY 123 + 456 = 579\n"
        )
        self.assertEqual(self.uai._user_prompt_only(attached), "첨부한 글을 다듬어 줘.")
        self.assertEqual(self.uai.detect_projects(attached), ([], False))

        ff_out = self.ff.on_pre_llm_call(user_message=attached)
        self.assertNotIn("[calculator]", ff_out["context"])

        cron_msg = '[Cronjob "Game Recruitment Report" output] 언리얼 클라이언트 신입 공고'
        self.assertTrue(self.uai._is_automated_turn("desktop", cron_msg))
        self.assertTrue(self.uai._is_automated_turn("cron", "UE5 ACharacter"))

    def test_engine_symbol_question_gets_the_ready_call(self):
        uai, old = self.uai, (self.uai._active_project, self.uai._assoc_version)
        try:
            uai._active_project, uai._assoc_version = lambda: Path("Game.uproject"), lambda p: "5.8"
            note = uai._symbol_note("UE 5.8.4 헤더에서 FMath::Clamp가 어디 있어? AActor::BeginPlay도")
            calls = json.loads(note[note.index("{"):note.rindex("}") + 1])["calls"]
            self.assertEqual([c["arguments"]["query"] for c in calls], ["FMath::Clamp", "AActor::BeginPlay"])  # no particle in the name
            self.assertEqual({c["name"] for c in calls}, {uai.SYMBOL_TOOL})
            for quiet in ("UE 5.7에서 FMath::Clamp 선언 찾아줘",          # another engine than the tool reads
                          "std::vector::at 어디 있어", "SQLite::Open 정의 어디", "FMath::Clamp 써서 고쳐줘", "안녕"):
                self.assertIsNone(uai._symbol_note(quiet), quiet)
            uai._active_project = lambda: None
            self.assertIsNone(uai._symbol_note("FMath::Clamp가 어디 있어?"))
        finally:
            uai._active_project, uai._assoc_version = old

    def test_two_stage_workspace_detection(self):
        with tempfile.TemporaryDirectory() as td:
            ue_dir = Path(td) / "MyUnrealGame"
            ue_dir.mkdir()
            up = ue_dir / "MyUnrealGame.uproject"
            up.write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")

            non_ue = Path(td) / "Portfolio"
            non_ue.mkdir()

            self.assertEqual(
                self.uai.detect_projects("오늘 저녁 뭐 먹지?", workspace_dir=ue_dir, workspace_uproject=up),
                ([], False),
            )
            self.assertEqual(
                self.uai.detect_projects("MySQL 인덱스 구조 설명해줘", workspace_dir=ue_dir, workspace_uproject=up),
                ([], False),
            )
            self.assertEqual(
                self.uai.detect_projects("이 파이썬 코드 test 돌려봐", workspace_dir=ue_dir, workspace_uproject=up),
                ([], False),
            )
            projs, sig = self.uai.detect_projects("이 프로젝트 구조 분석해줘", workspace_dir=ue_dir, workspace_uproject=up)
            self.assertTrue(sig)
            self.assertEqual(projs, [up])

            # Inside non-UE workspace: never falls back to global activeProject
            self.assertEqual(
                self.uai.detect_projects("이 프로젝트 코드 구조 분석해줘", workspace_dir=non_ue, workspace_uproject=None),
                ([], False),
            )

            # Generic project name like TEST must not hijack Unreal prompts mentioning bare 'test'
            test_ue = Path(td) / "TEST"
            test_ue.mkdir()
            test_up = test_ue / "TEST.uproject"
            test_up.write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
            orig_cat = self.uai._catalog
            self.uai._catalog = lambda: [test_up]
            try:
                self.assertEqual(self.uai._projects_by_name("Hero.uasset 파일에 'test' 써줘", has_ue_context=True), [])
                self.assertEqual(self.uai._projects_by_name("TEST 프로젝트 분석해줘", has_ue_context=True), [test_up])
            finally:
                self.uai._catalog = orig_cat

    def test_calculator_plugin_evaluates_expression(self):
        res = self.calc._handle({"expression": "sin(30)", "angle": "deg"})
        self.assertIn("0.5", res)


class TestReviewTools(unittest.TestCase):
    """symbol_refs / shared_state / review check (dev-kit 0.4.0)."""

    @classmethod
    def setUpClass(cls):
        cls._tmp_home = tempfile.TemporaryDirectory()
        os.environ["DEVKIT_HOME"] = cls._tmp_home.name
        cls._old_lang = os.environ.get("DEVKIT_LANG")
        os.environ["DEVKIT_LANG"] = "ko"          # the checks below read the Korean wording; CI runners are English
        sys.path.insert(0, str(PLUGINS / "dev-kit"))
        import devkit.config as config
        import devkit.refs as refs
        import devkit.review as review
        cls.config, cls.refs, cls.review = config, refs, review
        cls._td = tempfile.TemporaryDirectory()
        cls.repo = Path(cls._td.name)
        repo = cls.repo
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "test@example.com")
        _git(repo, "config", "user.name", "Test")
        (repo / "Source").mkdir()
        (repo / "Source" / "Timer.h").write_text(
            "class UCTimer {\npublic:\n    void Tick(float Dt);\n    void TickState(float Dt);\n    bool TryStart();\n"
            "    float Remaining = 0.f;\n};\nclass UCOrbWidget {};\n", encoding="utf-8")
        (repo / "Source" / "Timer.cpp").write_text(
            "#include \"Timer.h\"\nvoid UCTimer::Tick(float Dt)\n{\n    Remaining -= Dt;\n    TickState(Dt);\n}\n"
            "void UCTimer::TickState(float Dt)\n{\n    Remaining = FMath::Max(0.f, Remaining - Dt);\n    if (Remaining <= 0.f) return;\n}\n"
            "bool UCTimer::TryStart() { return true; }\n", encoding="utf-8")
        (repo / "Source" / "Controller.cpp").write_text(
            "#include \"Timer.h\"\n/*\nvoid Make()\n{\n    Widget = CreateWidget<UCOrbWidget>(this);\n}\n*/\n"
            "void Other() { /* nothing */ }\n", encoding="utf-8")
        (repo / "Content").mkdir()
        (repo / "Content" / "WBP_Orb.uasset").write_bytes(b"\x00\x01junk/Script/Game.COrbWidget\x00more")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "init")
        cls.cfg = config.load(repo)

    @classmethod
    def tearDownClass(cls):
        if cls._old_lang is None:
            os.environ.pop("DEVKIT_LANG", None)
        else:
            os.environ["DEVKIT_LANG"] = cls._old_lang
        cls._td.cleanup()
        cls._tmp_home.cleanup()

    def test_refs_filters_comments_and_searches_assets(self):
        res = self.refs.symbol_refs(self.repo, self.cfg, "UCOrbWidget")
        self.assertEqual(res["code"], [], "the use inside the block comment is not a use")
        self.assertEqual(res["dropped"], 1)
        self.assertIn("Content/WBP_Orb.uasset", res["assets"]["hits"], "Unreal assets store the class name without its U prefix")
        self.assertFalse(res["none"])
        text = self.refs.render_refs(res)
        self.assertIn("1", text)
        none = self.refs.symbol_refs(self.repo, self.cfg, "TryStart")
        self.assertTrue(none["none"])
        self.assertIn("참조 없음", self.refs.render_refs(none))
        self.assertIsNotNone(self.refs.record(self.repo, "refs", "TryStart"), "the run is recorded for review check")

    def test_refs_path_mode_reports_outside_uses(self):
        res = self.refs.path_refs(self.repo, self.cfg, "Source/Timer.h")
        outside = {p for p in res["outside"]}
        self.assertIn("Source/Timer.cpp", outside)
        self.assertIn("Content/WBP_Orb.uasset", res["assets"]["hits"])

    def test_shared_state_finds_two_decrementing_functions(self):
        res = self.refs.shared_state(self.repo, self.cfg, "Remaining")
        kinds = {(g["func"].split("(")[0].split("::")[-1], k) for g in res["groups"] for k, _ in g["writes"]}
        self.assertIn(("Tick", "decrease"), kinds)
        self.assertIn(("TickState", "decrease"), kinds, "x = Max(0, x - dt) is a decrease, not a plain assignment")
        self.assertTrue(any("감소" in n for n in res["notes"]), res["notes"])
        decl = [g for g in res["groups"] if g["path"].endswith("Timer.h")]
        self.assertTrue(decl and not decl[0]["writes"], "the declaration with an initializer is not a write")

    def test_review_check_enforces_evidence_and_tool_records(self):
        path = self.review.make(self.repo, self.cfg, None)
        src = path.read_text(encoding="utf-8")
        head = src[:src.index("## 0. 막힌 것")]
        bad = head + ("## 0. 막힌 것\n\n## 1. 버그\n\n### B1. 한 줄 요약\n- 확신도: 확실\n- 입력: \n- 결과: \n"
                      "- 증거: Source/Timer.cpp:4 >> Remaining += Dt;\n\n"
                      "### B2. TryStart는 아무도 부르지 않는다\n- 확신도: 가능성 있음\n- 증거: Source/Timer.h:5 >> bool TryStart();\n\n"
                      "## 2. 위험 (지금은 증상 없음)\n\n### R1. Make는 호출되지 않는다 [refs Make]\n- 증거: Source/Timer.h:5 >> bool TryStart();\n\n"
                      "## 3. 정리 거리 (동작은 맞음)\n\n## 4. 확인 후 문제 아님\n\n## 5. 확인하지 못한 것\n\n## 6. 도구 기록\n")
        bad_path = Path(self._tmp_home.name) / (path.stem + "-bad.md")
        bad_path.write_text(bad, encoding="utf-8")
        res = self.review.check(self.repo, self.cfg, bad_path)
        joined = "\n".join(res["problems"])
        for want in ("0절", "B1: 제목", "B1: 증거", "입력", "결과", "B2:", "부정 주장", "R1: [refs Make]"):
            self.assertIn(want, joined, joined)
        self.refs.symbol_refs(self.repo, self.cfg, "TryStart")      # now the tool was run
        good = head + ("## 0. 막힌 것\n없음\n\n## 1. 버그\n\n### B1. 타이머가 한 틱에 두 번 줄어든다\n- 확신도: 확실\n"
                       "- 입력: Tick이 TickState를 부르는 매 프레임\n- 결과: 남은 시간이 두 배 빨리 준다 → Dt만큼만 줄어야 한다\n"
                       "- 증거: Source/Timer.cpp:4 >> Remaining -= Dt;\n  Source/Timer.cpp:9 >> Remaining = FMath::Max(0.f, Remaining - Dt);\n\n"
                       "## 2. 위험 (지금은 증상 없음)\n\n### R1. TryStart는 호출하는 곳이 없다\n- 증거: Source/Timer.h:5 >> bool TryStart();\n  [refs TryStart]\n\n"
                       "## 3. 정리 거리 (동작은 맞음)\n\n## 4. 확인 후 문제 아님\n\n## 5. 확인하지 못한 것\n없음\n\n## 6. 도구 기록\n")
        good_path = Path(self._tmp_home.name) / (path.stem + "-good.md")
        good_path.write_text(good, encoding="utf-8")
        res = self.review.check(self.repo, self.cfg, good_path)
        self.assertEqual(res["problems"], [], res["problems"])
        self.assertEqual(res["bugs"]["확실"], 1)
        # section 5 names B1 as unconfirmed ("B1과": no word boundary after the number) -> it cannot be 확실
        unsure = good.replace("## 5. 확인하지 못한 것\n없음", "## 5. 확인하지 못한 것\n- 에셋 값: B10·R1과 B1과 관련된 발현 여부")
        self.assertNotEqual(unsure, good)
        good_path.write_text(unsure, encoding="utf-8")
        res = self.review.check(self.repo, self.cfg, good_path)
        self.assertEqual([p for p in res["problems"] if "5절" in p and p.startswith("B1:")], res["problems"])
        self.assertEqual(len(res["problems"]), 1)
        good_path.write_text(unsure.replace("확신도: 확실", "확신도: 가능성 있음"), encoding="utf-8")
        self.assertEqual(self.review.check(self.repo, self.cfg, good_path)["problems"], [])
        good_path.write_text(unsure.replace("B1과", "B12와"), encoding="utf-8")
        self.assertEqual(self.review.check(self.repo, self.cfg, good_path)["problems"], [], "B10 and B12 are not B1")
        edited = good.replace("sha1:", "sha1:0")
        good_path.write_text(edited, encoding="utf-8")
        res = self.review.check(self.repo, self.cfg, good_path)
        self.assertTrue(any("사실 부분" in p for p in res["problems"]))

    def test_review_facts_count_code_files_apart_from_assets(self):
        text = "\n".join(self.review.facts(self.repo, self.cfg, None)["lines"])
        self.assertIn("코드 파일 3개", text)
        self.assertIn("전체 파일 4개", text)

    def test_broken_git_message_names_the_dot_git(self):
        import devkit.gitio as gitio
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".git").mkdir()
            msg = gitio.norepo_message(td)
            self.assertIn("깨져", msg)
            self.assertIn("--repo", msg)
        with tempfile.TemporaryDirectory() as td:
            self.assertIn("git 저장소가 아니다", gitio.norepo_message(td))


class TestAnswerCheck(unittest.TestCase):
    """The final answer's file:line against the files, and code-review without its check (dev-kit answer_check)."""

    @classmethod
    def setUpClass(cls):
        cls._tmp_home = tempfile.TemporaryDirectory()
        cls._env = {k: os.environ.get(k) for k in ("DEVKIT_HOME", "DEVKIT_LANG")}
        os.environ["DEVKIT_HOME"], os.environ["DEVKIT_LANG"] = cls._tmp_home.name, "ko"
        cls.plugin = _load("devkit_plugin_answer", PLUGINS / "dev-kit" / "__init__.py")
        cls._td = tempfile.TemporaryDirectory()
        cls.repo = Path(cls._td.name).resolve() / "game"
        (cls.repo / "Source").mkdir(parents=True)
        body = ["// filler %d" % i for i in range(1, 121)]
        body[9] = "AHero::AHero()"
        body[41] = "    Mesh->Apply(Data->MeshLocationOffset);"
        body[60] = "void AHero::CreateWidgets()"
        body[59] = "    RewindHistory = Create<URewindHistory>();"
        (cls.repo / "Source" / "Hero.cpp").write_text("\n".join(body) + "\n", encoding="utf-8")
        (cls.repo / "Source" / "Weapon.cpp").write_text("int Fire;\n" * 94, encoding="utf-8")
        _git(cls.repo, "init", "-b", "main")
        _git(cls.repo, "add", ".")
        _git(cls.repo, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-m", "init")
        cls.home = Path(cls._td.name).resolve() / "elsewhere"       # the session folder is not the repository
        cls.home.mkdir()
        cls.plugin._session_folder = lambda task_id="", session_id="": str(cls.home)

    @classmethod
    def tearDownClass(cls):
        for k, v in cls._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        cls._td.cleanup()
        cls._tmp_home.cleanup()

    def _turn(self, answer, *tools, message="봐 줘", turn="t1"):
        self.plugin.on_pre_llm_call(session_id="s", turn_id=turn, user_message=message)
        self.notes = [self.plugin.on_transform_tool_result(tool_name=n, args=a, result=r, tool_call_id="c", session_id="s", turn_id=turn)
                      for n, a, r in tools]
        return self.plugin.on_transform_llm_output(response_text=answer, session_id="s", turn_id=turn)

    def _seen(self):
        return ("read_file", {"path": str(self.repo / "Source" / "Hero.cpp")}, "{}")

    REVIEW = {"name": "code-review"}

    def test_question_about_uses_gets_the_ready_call(self):
        old = self.plugin._session_folder
        self.plugin._session_folder = lambda task_id="", session_id="": str(self.repo)
        self.addCleanup(setattr, self.plugin, "_session_folder", old)

        def names(message):
            text = (self.plugin.on_pre_llm_call(session_id="h", turn_id=message, user_message=message) or {}).get("context") or ""
            return [c["arguments"]["target"] for c in json.loads(text[text.index('{"calls'):text.rindex("}") + 1])["calls"]] if '{"calls' in text else []
        self.assertEqual(names("Source/Door.h 의 PlayCreakSound를 지워도 돼? ADoor::Reset은 쓰는 곳이 있어?"), ["PlayCreakSound", "ADoor::Reset"])
        self.assertEqual(names("is OpenDoor unused?"), ["OpenDoor"])
        for quiet in ("GetHp를 참조해서 함수 하나 만들어줘", "README.md 지워도 돼?", "OpenDoor 함수 고쳐줘", "안녕"):
            self.assertEqual(names(quiet), [], quiet)

    def test_wrong_lines_are_named_and_right_ones_are_not(self):
        out = self._turn("`Hero.cpp:89-91`이 `MeshLocationOffset`을 적용한다.\n4개를 만든다(`Weapon.cpp:181-184`).\n"
                         "`MeshLocationOffset`은 `Source/Hero.cpp:42`에 있다. 생성은 `CreateWidgets`(`Hero.cpp:75, 110`).\n"
                         "`Source/Gone.cpp:3`도 있다. 엔진의 `Actor.h:900`은 저장소 밖이다.", self._seen())
        self.assertIn("4개를 만든다(`Weapon.cpp:181-184`)", out)               # the answer itself stays
        note = out.split("\n---\n")[1]
        self.assertIn("`Hero.cpp:89-91`", note)
        self.assertIn("`MeshLocationOffset`: 42줄", note)
        self.assertIn("`Weapon.cpp:181-184`: 이 파일은 94줄까지뿐이다", note)
        self.assertIn("`Source/Gone.cpp:3`", note)
        for fine in ("Hero.cpp:42", "Hero.cpp:75", "Actor.h", "review check"):
            self.assertNotIn(fine, note)

    def test_ordinary_answers_are_left_alone(self):
        self.assertIsNone(self._turn("`Weapon.cpp:500`을 고쳤다.", self._seen()))                       # not a review
        self.assertIsNone(self._turn("`Hero.cpp:42`, `Hero.cpp:60`, `Weapon.cpp:3`", self._seen()))     # all right
        self.assertIsNone(self._turn("```\nWeapon.cpp:500: error\nWeapon.cpp:501: error\nWeapon.cpp:502: error\n```", self._seen()))
        self.assertIsNone(self._turn("어디에 쓸 검토인가요?", ("skill_view", self.REVIEW, "{}")))         # a question back

    def test_skipped_review_check_is_named(self):
        fine = "`Hero.cpp:42`, `Hero.cpp:60`, `Weapon.cpp:3`"
        view = ("skill_view", self.REVIEW, "{}")
        other = ("skill_view", {"name": "ue5-structure-audit"}, "{}")
        cmd = {"command": 'cd "%s" && python "x/review_facts.py" check a.review.md' % self.repo.as_posix()}
        out = self._turn(fine, view, other, self._seen())
        self.assertIn("돌리지 않은", out)
        self.assertTrue(all("~/.dev-kit" in n for n in self.notes[:2]), self.notes)   # also under the skill opened after it
        self.assertIsNone(self.notes[2])
        self.assertIsNone(self._turn(fine, view, ("terminal", cmd, '{"output": "", "exit_code": 0}')))
        self.assertIn("고칠 것이 남은", self._turn(fine, view, ("terminal", cmd, '{"output": "", "exit_code": 1}')))
        self.assertIsNone(self._turn(fine, self._seen(), turn="t2"))                  # the next turn starts clean
        self.assertIn("돌리지 않은", self._turn(fine, self._seen(), message='[IMPORTANT: The user has invoked the "code-review" skill, indicating'))

    def test_saved_log_says_whose_line_numbers_they_are(self):
        log = Path(os.environ["DEVKIT_HOME"]) / "global" / "outputs" / "a.log"
        self._turn("x", ("read_file", {"path": str(log)}, "1|int Fire;"), self._seen())
        self.assertIn("원본 소스의 줄 번호가 아니다", self.notes[0])
        self.assertTrue(self.notes[0].startswith("1|int Fire;"))
        self.assertIsNone(self.notes[1])

    def test_tools_find_the_repository_the_conversation_works_in(self):
        p = self.plugin
        call = lambda params, session: json.loads(p._symbol_refs(params, session_id=session))
        p.on_pre_llm_call(session_id="a", turn_id="a1", user_message="x")
        res = call({"target": "CreateWidgets"}, "a")                      # nothing seen yet: says which argument to pass
        self.assertFalse(res["ok"])
        self.assertIn('"repo"', res["error"])
        cmd = 'cd "%s" && ls' % self.repo.as_posix()
        p.on_transform_tool_result(tool_name="terminal", args={"command": cmd}, result="{}", tool_call_id="c", session_id="a", turn_id="a1")
        self.assertTrue(call({"target": "CreateWidgets"}, "a")["ok"])
        p.on_pre_llm_call(session_id="a", turn_id="a2", user_message="y")  # still known in the next turn
        self.assertTrue(call({"target": "CreateWidgets"}, "a")["ok"])
        self.assertFalse(call({"target": "CreateWidgets"}, "b")["ok"])     # never taken from another conversation
        self.assertFalse(call({"target": "CreateWidgets", "repo": str(self.home)}, "a")["ok"])   # a given folder is not replaced
        self.assertTrue(json.loads(p._dev_status({"gate": False}, session_id="a"))["ok"])

    def test_can_be_turned_off(self):
        cfg = Path(os.environ["DEVKIT_HOME"]) / "config.json"
        cfg.write_text('{"answer_check": "off"}', encoding="utf-8")
        try:
            self.assertIsNone(self._turn("`Weapon.cpp:181`, `Weapon.cpp:182`, `Weapon.cpp:183`", self._seen()))
        finally:
            cfg.unlink()


class TestWithoutGit(unittest.TestCase):
    """The tools that read code work on a project folder git does not know, and give what they give with git."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        base = Path(self._td.name).resolve()
        self._env = {k: os.environ.get(k) for k in ("DEVKIT_HOME", "DEVKIT_LANG")}
        os.environ["DEVKIT_HOME"], os.environ["DEVKIT_LANG"] = str(base / "home"), "ko"
        self.plugin = _load("devkit_plugin_plain", PLUGINS / "dev-kit" / "__init__.py")
        self.m = self.plugin._m
        self.git, self.plain = base / "git" / "Game", base / "plain" / "Game"
        for root in (self.git, self.plain):
            (root / "Source").mkdir(parents=True)
            (root / "Binaries").mkdir()
            (root / "Content").mkdir()
            (root / "Game.uproject").write_text("{}", encoding="utf-8")
            (root / "Source" / "Timer.cpp").write_text(
                "void UCTimer::Tick(float Dt)\n{\n    Remaining -= Dt; // Remaining\n}\nvoid UCTimer::Step(float Dt)\n{\n    Remaining -= Dt;\n}\n"
                "void UCTimer::Unused() { RemainingTime = 0; }\n", encoding="utf-8")
            (root / "Content" / "BP_Timer.uasset").write_bytes(b"\x00\x01CTimer\x00")
        (self.plain / "Binaries" / "Old.cpp").write_text("int Remaining;\n", encoding="utf-8")
        _git(self.git, "init", "-b", "main")
        _git(self.git, "add", ".")
        _git(self.git, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-m", "init")

    def tearDown(self):
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self._td.cleanup()

    def test_same_answers_as_with_git(self):
        folder, refs, repomap, config = self.m("folder"), self.m("refs"), self.m("repomap"), self.m("config")
        got = []
        for root in (self.git, self.plain):
            repo = folder.find_root(root / "Source")
            self.assertEqual(Path(repo).resolve(), root)
            cfg = config.load(repo)
            state = refs.shared_state(repo, cfg, "Remaining")
            used = refs.symbol_refs(repo, cfg, "UCTimer")
            data = repomap.load(repo, cfg)
            got.append(([(r["path"], r["line"], r["kinds"]) for r in state["rows"]], state["writers"], used["assets"]["hits"],
                        data["defs"], [(p["path"], p["line"], p["role"]) for p in refs.impact.symbol_impact(repo, cfg, data, "Tick")["places"]]))
        self.assertEqual(got[0], got[1])
        self.assertEqual([r[1] for r in got[1][0]], [3, 7])               # not RemainingTime, not Binaries/
        self.assertEqual(got[1][2], {"Content/BP_Timer.uasset": 1})
        self.assertFalse((self.plain / ".dev-kit").exists())
        self.assertFalse(folder.is_plain(self.git))

    def test_a_saved_file_is_seen_at_once(self):
        folder, repomap, config = self.m("folder"), self.m("repomap"), self.m("config")
        repo = folder.find_root(self.plain)
        one = repomap.load(repo, config.load(repo))
        self.assertTrue(repomap.load(repo, config.load(repo))["cached"])
        (self.plain / "Source" / "New.cpp").write_text("void Fresh() {}\n", encoding="utf-8")
        folder._walks.clear()
        two = repomap.load(repo, config.load(repo))
        self.assertNotEqual(one["rev"], two["rev"])
        self.assertIn("Source/New.cpp", two["files"])

    def test_review_new_and_check(self):
        folder, review, config = self.m("folder"), self.m("review"), self.m("config")
        (self.plain / ".git").mkdir()                                      # broken: git cannot read it
        repo = folder.find_root(self.plain)
        path = review.make(repo, config.load(repo), None)
        src = path.read_text(encoding="utf-8")
        self.assertIn("깨져", src)
        body = ("## 0. 막힌 것\n%s\n\n## 1. 버그\n\n### B1. 두 번 줄어든다\n- 확신도: 확실\n- 입력: 매 프레임 둘 다 호출\n- 결과: 두 배로 준다 → 한 번이어야 한다\n"
                "- 증거: Timer.cpp:3 >> Remaining -= Dt;\n  Source/Timer.cpp:7 >> Remaining -= Dt;\n\n## 2. 위험\n\n## 3. 정리 거리\n\n"
                "## 4. 확인 후 문제 아님\n\n## 5. 확인하지 못한 것\n없음\n\n## 6. 도구 기록\n")
        head = src[:src.index("## 0. 막힌 것")]
        path.write_text(head + body % "없음", encoding="utf-8")
        problems = review.check(repo, config.load(repo), path)["problems"]
        self.assertEqual(len(problems), 1, problems)                       # it must say that git is missing
        self.assertIn("git", problems[0])
        path.write_text(head + body % "git이 깨져 있다", encoding="utf-8")
        self.assertEqual(review.check(repo, config.load(repo), path)["problems"], [])

    def test_tools_and_answer_without_git(self):
        p = self.plugin
        home = Path(self._td.name).resolve() / "elsewhere"
        home.mkdir()
        p._session_folder = lambda task_id="", session_id="": str(home)
        p.on_pre_llm_call(session_id="s", turn_id="t", user_message="x")
        p.on_transform_tool_result(tool_name="read_file", args={"path": str(self.plain / "Source" / "Timer.cpp")}, result="{}",
                                   tool_call_id="c", session_id="s", turn_id="t")
        res = json.loads(p._shared_state({"name": "Remaining"}, session_id="s"))
        self.assertTrue(res["ok"], res)
        self.assertEqual(Path(res["repo"]).resolve(), self.plain)
        out = p.on_transform_llm_output(response_text="`Timer.cpp:3`, `Timer.cpp:7`, `Timer.cpp:80`", session_id="s", turn_id="t")
        self.assertIn("`Timer.cpp:80`", out.split("\n---\n")[1])
        self.assertFalse(json.loads(p._dev_status({}, session_id="s"))["ok"])     # commits: still needs git

    def test_whole_home_is_never_a_project(self):
        folder = self.m("folder")
        for wide in (Path.home(), Path.home() / "Documents", Path(Path.home().anchor)):
            self.assertIsNone(folder.project_root(wide), wide)

    def test_the_uses_hint_stays_out_of_other_requests(self):
        hint = self.m("refs").hint
        for q in ("`GetHp`를 지워도 돼?", "BagPanel 쓰는 곳 어디야", "Is `OldBag` still used anywhere?", "who uses BagPanel?", "where is GetHp used",
                  "is SellAll referenced by a test?", "UShop::SellAll 사용처 알려줘"):
            self.assertIn("symbol_refs", hint(q) or "", q)
        for q in ("I used BagPanel as a base, add a SellAll button", "BagPanel에 버튼을 추가해줘", "GetHp 함수를 고쳐줘", "쓰는 곳이 어디야?",
                  "Use BagPanel to draw forty cells", "write a reference page for BagPanel", "안녕"):
            self.assertIsNone(hint(q), q)

    def test_plan_names_that_are_not_invented_are_not_reported(self):
        folder, plan, config = self.m("folder"), self.m("plan"), self.m("config")
        for root in (self.git, self.plain):
            (root / "CMakeLists.txt").write_text("add_executable(timer_test Source/Timer.cpp)\n", encoding="utf-8")
            (root / "Game.cfg").write_text("timer.step 5\n", encoding="utf-8")
            (root / "Notes.md").write_text("OnlyInNotes\n", encoding="utf-8")
            repo = folder.find_root(root)
            path = plan.new(repo, config.load(repo), "names")
            src = path.read_text(encoding="utf-8")
            line = ("- `Timer` 파일, `CMakeLists.txt`, 빌드 대상 `timer_test`, 설정 `timer.step`, 명령 `cmake`, 도구 `code_impact`.\n"
                    "- `UCTimer::GetStep()`은 `GetStep()` (새로 만듦)이고 `timer.maxStep` (새로 만듦) 값을 읽는다. 다시 `GetStep()`, `maxStep`.\n"
                    "- `UCTimer::GetGone()`과 `OnlyInNotes`는 없다.\n")
            head = re.search(r"^## 2\..*$", src, re.M)
            path.write_text(src[:head.end()] + "\n" + line + src[head.end():], encoding="utf-8")
            told = [x for x in plan.check(repo, config.load(repo), path)["problems"] if "저장소의 코드에 없다" in x]
            self.assertEqual([re.match(r"`(\w+)`", x)[1] for x in told], ["GetGone", "OnlyInNotes"], root)

    def test_plan_check_reads_the_folder(self):
        folder, plan, config = self.m("folder"), self.m("plan"), self.m("config")
        repo = folder.find_root(self.plain)
        self.assertEqual(plan._words_in_code(repo, ["Remaining", "Nowhere"]), {"Remaining"})
        path = plan.new(repo, config.load(repo), "timer fix")
        self.assertTrue(plan.check(repo, config.load(repo), path)["problems"])    # an unfilled form is checked, not refused

    # ---- things that go wrong
    def test_the_saved_map_reads_like_the_new_one(self):
        folder, repomap, config = self.m("folder"), self.m("repomap"), self.m("config")
        (self.git / "Tests").mkdir()
        (self.git / "Tests" / "test_timer.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
        _git(self.git, "add", ".")
        _git(self.git, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-m", "test")
        repo = folder.find_root(self.git)
        cfg = config.load(repo)
        for view, focus in (("overview", None), ("focus", "Source/Timer.cpp"), ("focus", "Tests")):
            shown = [repomap.view(repo, cfg, view, focus).split("\n", 1)[1] for _ in range(2)]
            self.assertEqual(shown[0], shown[1])                # the second one comes from the saved JSON
        self.assertTrue(repomap.load(repo, cfg)["cached"])

    def test_paths_may_be_absolute_and_options_in_any_order(self):
        folder, review, config = self.m("folder"), self.m("review"), self.m("config")
        repo = folder.find_root(self.plain)
        whole = review.facts(repo, config.load(repo), str(self.plain))
        self.assertEqual(whole["target"], "")
        self.assertEqual(review.facts(repo, config.load(repo), str(self.plain / "Source"))["target"], "Source")
        main = importlib.import_module(review.__package__ + ".__main__")
        for argv in (["review", "new", "--repo", str(repo), str(repo)], ["review", "new", str(repo / "Source"), "--repo", str(repo)]):
            code, text = main.run_captured(argv)
            self.assertEqual(code, 0, text)
        for where in (str(self.plain / "Source" / "Timer.cpp"), "Source", "Timer.cpp"):
            self.assertEqual(self._state(where=where)["text"].count("Timer.cpp"), 2, where)
        for where in ("Sorce", str(self.git)):
            self.assertFalse(self._state(where=where)["ok"], where)

    def test_two_reviews_in_one_second_are_two_files(self):
        folder, review, config = self.m("folder"), self.m("review"), self.m("config")
        repo = folder.find_root(self.plain)
        paths = {review.make(repo, config.load(repo), None) for _ in range(4)}
        self.assertEqual(len(paths), 4)

    def _state(self, **a):
        return json.loads(self.plugin._shared_state(dict({"name": "Remaining", "repo": str(self.plain)}, **a)))

    def test_odd_arguments_get_an_answer_the_model_can_use(self):
        for bad in ("", "  ", None):
            err = self._state(name=bad)["error"]
            self.assertIn('{"name":', err)
        self.assertIn("5", self._state(where=5)["error"])
        res = json.loads(self.plugin._code_impact({"target": "Remaining", "repo": str(self.plain), "limit": "abc"}))
        self.assertTrue(res["ok"], res)

    def test_a_missing_folder_is_not_a_broken_repository(self):
        err = self._state(repo=str(self.git / "Sorce"))["error"]              # a typo inside a healthy repository
        self.assertIn("폴더가 없다", err)
        self.assertNotIn("깨져", err)
        inside = self.m("folder").find_root(self.git / "Source" / "Timer.cpp")    # a file is as good as its folder
        self.assertFalse(self.m("folder").is_plain(inside))

    def test_a_repository_of_another_owner_is_not_called_broken(self):
        folder = self.m("folder")
        # without the machine's own git settings: CI runners trust every folder (safe.directory=*)
        env = {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        os.environ.update(env)
        try:
            with self.assertRaises(self.m("util").Fail) as got:
                self.m("gitio").find_repo(str(self.git))
            repo = folder.find_root(self.git)
            line = folder.status_line(repo)
        finally:
            for k in env:
                del os.environ[k]
        self.assertIn("safe.directory", str(got.exception))
        self.assertIn("깨진 것이 아니다", line)
        self.assertFalse(folder.is_plain(folder.find_root(self.git)))          # readable again: git is used again

    def test_links_are_not_followed_and_are_named(self):
        folder, refs, config = self.m("folder"), self.m("refs"), self.m("config")
        link = self.plain / "Source" / "Again"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.plain)], capture_output=True, check=True)
        else:
            os.symlink(str(self.plain), str(link))
        repo = folder.find_root(self.plain)
        self.assertEqual(folder.missed(repo), ["Source/Again"])
        self.assertEqual(len(refs.shared_state(repo, config.load(repo), "Remaining")["rows"]), 2)
        text = refs.render_refs(refs.symbol_refs(repo, config.load(repo), "NoSuchName"))
        self.assertIn("단정하지 않는다", text)                                    # nothing found, but not everything seen
        self.assertIn("Source/Again", text)

    def test_results_survive_an_unwritable_state_folder(self):
        blocked = Path(self._td.name) / "blocked"
        blocked.write_text("", encoding="utf-8")
        os.environ["DEVKIT_HOME"] = str(blocked)
        res = self._state()
        self.assertTrue(res["ok"], res)
        self.assertIn("저장하지 못했다", res["text"])

    def test_long_and_odd_answers_stay_fast(self):
        check = self.m("answercheck")
        t0 = time.time()
        for text in ("`" + "aB_" * 40000 + "` `Timer.cpp:3`", "a/" * 60000 + "b.cpp:1", "x.cpp:" + "1," * 60000,
                     "`Timer.cpp:3` " * 5000, "a->" * 30000 + "`Timer.cpp:3`"):
            check.note(text, [str(self.plain)])
        self.assertLess(time.time() - t0, 5)
        found = check.citations("`Source/My Folder/Timer.cpp:3`")
        self.assertEqual(found[0]["wide"], "Source/My Folder/Timer.cpp")


class TestDefectsOfTheFullReview(unittest.TestCase):
    """One case for each defect the review of 2026-12-25 reproduced, and the inputs that must stay quiet."""
    CONFLICT = "<<<<<<< HEAD\na\n"

    @classmethod
    def setUpClass(cls):
        cls._env = {k: os.environ.get(k) for k in ("DEVKIT_HOME", "DEVKIT_LANG")}
        os.environ.pop("DEVKIT_LANG", None)
        cls._td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.root = Path(cls._td.name).resolve()
        cls.dk = _load("devkit_review_test", PLUGINS / "dev-kit" / "__init__.py")
        cls.calc = _load("calc_review_test", PLUGINS / "calculator" / "hcalc.py")
        cls.calc_tool = _load("calc_tool_review_test", PLUGINS / "calculator" / "__init__.py")
        cls.calc_tool._hcalc = cls.calc                     # never this PC's shared copy

        class Ctx:
            cwd, cfg = "", {}

            def session_cwd(self):
                return self.cwd

            def get_config(self, key, default=None):
                return self.cfg.get(key, default)
        cls.ctx = cls.dk._ctx = Ctx()

    @classmethod
    def tearDownClass(cls):
        cls.dk._ctx = None
        for k, v in cls._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        cls._td.cleanup()

    def setUp(self):
        self.box = Path(tempfile.mkdtemp(dir=str(self.root)))
        os.environ["DEVKIT_HOME"] = str(self.box / "home")
        self.ctx.cfg = {"lang": "ko"}
        self.dk._errors.clear()

    def repo(self):
        r = self.box / "repo"
        r.mkdir()
        _git(r, "init", "-b", "main")
        for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("core.autocrlf", "false")):
            _git(r, "config", k, v)
        (r / "a.py").write_text("x = 1\n", encoding="utf-8")
        _git(r, "add", "-A")
        _git(r, "commit", "-m", "init")
        self.ctx.cwd = str(r)
        return r

    def commit(self, command, **args):
        out = self.dk.on_pre_tool_call("terminal", dict(args, command=command), tool_call_id="c")
        return (out or {}).get("action")

    def test_every_way_to_write_a_commit_is_seen(self):
        parse = self.dk.gate.parse_command
        for command in ('git commit -m x 2>&1 | tail -5', 'git commit -m x > out.txt', 'git commit -m x &> o', 'git commit -m x # note',
                        'bash -c "git commit -m x"', "sh -c 'git add -A && git commit -m x'", 'cmd /c "git commit -m x"',
                        'powershell -Command "git commit -m x"', 'if true; then git commit -m x; fi', '{ git commit -m x; }',
                        '! git commit -m x', 'time git commit -m x', 'A=1 git commit -m x', 'timeout 60 git commit -m x',
                        'git status\ngit commit -m x', 'git status && \\\ngit commit -m x', 'git commit \\\n  -m x',
                        'cat <<EOF > n.txt && git commit -m x\ntext\nEOF'):
            with self.subTest(command):
                info = parse(command, "/repo")
                self.assertIsNotNone(info)
                self.assertEqual((info["message"], info["paths"]), ("x", []))
        for command in ('echo "git commit -m x"', '# git commit -m x', "cat > n.md <<'EOF'\ngit commit -m x\nEOF", 'git log --grep commit',
                        'grep -r "git commit" .', 'git status # then git commit'):
            with self.subTest(command):
                self.assertIsNone(parse(command, "/repo"))
        info = parse('git commit -m "fix: don\'t (break) > it; ok # 3"', "/repo")
        self.assertEqual(info["message"], "fix: don't (break) > it; ok # 3")
        info = parse("(cd sub && git add x.py); git commit -m x", "/repo")
        self.assertEqual(Path(info["cwd"]), Path("/repo"))
        self.assertEqual(Path(info["adds"][0]["cwd"]), Path("/repo/sub"))
        info = parse("git commit -m a && git add b.py && git commit -m b", "/repo")
        self.assertEqual(info["adds"][0]["specs"], ["b.py"])

    def test_gate_stops_what_it_used_to_miss(self):
        self.ctx.cfg["gate"] = "block"
        r = self.repo()
        (r / "sub").mkdir()
        (r / "sub" / "k.py").write_text("y = 1\n", encoding="utf-8")
        (r / "bad.py").write_text(self.CONFLICT, encoding="utf-8")
        self.assertEqual(self.commit("cd sub && git add -A && git commit -m x"), "block")
        self.assertIsNone(self.commit("git add sub && git commit -m x"))
        if os.name == "nt":
            p = str(r).replace("\\", "/")
            p = "/" + p[0].lower() + p[2:]
            self.ctx.cwd = str(self.root)
            self.assertEqual(self.commit("cd %s && git add . && git commit -m x" % p), "block")
            shell = os.path.join(p, "..") + "/repo"
            self.assertEqual(self.commit("git add . && git commit -m x", workdir=shell), "block")

    def make_repo(self, name):
        r = self.box / name
        r.mkdir()
        _git(r, "init", "-b", "main")
        for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("core.autocrlf", "false")):
            _git(r, "config", k, v)
        (r / "a.py").write_text("x = 1\n", encoding="utf-8")
        _git(r, "add", "-A")
        _git(r, "commit", "-m", "init")
        return r

    def after(self, command, code=0):
        return self.dk.on_transform_tool_result("terminal", {"command": command}, json.dumps({"exit_code": code}), tool_call_id="c") or ""

    def test_commits_behind_variables_aliases_and_other_folders(self):
        self.ctx.cfg["gate"] = "block"
        good, bad = self.make_repo("good"), self.make_repo("bad one")
        (bad / "z.py").write_text(self.CONFLICT, encoding="utf-8")
        for k, v in (("alias.ci", "commit"), ("alias.save", "!git add -A && git commit"), ("alias.st", "status"),
                     ("alias.cam", "commit -a -m"), ("alias.loop", "loop")):
            _git(bad, "config", k, v)
        b = str(bad).replace("\\", "/")
        self.ctx.cwd = str(good)
        for command in ('D="%s"; cd "$D" && git add -A && git commit -m x' % b, 'export D="%s"\ncd "${D}"\ngit add . && git commit -m x' % b,
                        'git commit --allow-empty -m a && cd "%s" && git add -A && git commit -m b' % b,
                        'cd "%s" && git add -A && git ci -m x' % b, 'cd "%s" && git save -m x' % b,
                        'cd "%s" && cd "$(git rev-parse --show-toplevel)" && git add -A && git commit -m x' % b,
                        '$d = "%s"; cd $d; git add -A; git commit -m x' % b, 'git -C "%s" save -m x' % b):
            with self.subTest(command):
                shutil.rmtree(os.environ["DEVKIT_HOME"], ignore_errors=True)      # the same finding is let through the second time
                self.assertEqual(self.commit(command), "block", self.dk._errors)
        self.ctx.cwd = str(bad)
        for command in ("git st", "git loop", "git ci --dry-run", 'cd "%s" && git add -A && git commit -m x' % str(good).replace("\\", "/"),
                        "git add -A; cd '%s' && git commit --allow-empty -m x" % str(good).replace("\\", "/")):
            with self.subTest(command):
                self.assertIsNone(self.commit(command), self.dk._errors)
                self.assertNotIn("검사하지 못했다", self.after(command))
        unknown = 'cd "$(some-tool)" && git commit -m x'
        self.assertIsNone(self.commit(unknown))
        self.assertIn("some-tool", self.after(unknown))
        parse = self.dk.gate.parse_command
        self.assertEqual(parse("git commit -m 'costs $FIVE `a`'", str(good))["message"], "costs $FIVE `a`")
        self.assertFalse(parse('git commit -m "costs $FIVE_X"', str(good))["message_known"])
        self.assertFalse(self.dk.gate.may_alias("git status && git log -1 && echo digit xx"))

    def test_terminal_writes_to_engine_files_are_guarded(self):
        d = self.box / "Game"
        (d / "Assets").mkdir(parents=True)
        (d / "Assets" / "P.prefab").write_text("%YAML 1.1\n", encoding="utf-8")
        (d / "big.cpp").write_text("".join("int a%d;\n" % i for i in range(200)), encoding="utf-8")
        self.ctx.cwd = str(d)
        for command in ("echo x > Content/A.uasset", "cd Assets && sed -i 's/a/b/' P.prefab", "echo x | tee -a Assets/P.prefab",
                        "F=Assets/P.prefab; echo x >> \"$F\"", "sed -i -e s/a/b/ Assets/*.prefab", "cat a 2>&1 >X.generated.h",
                        "find . -name '*.prefab' -exec sed -i s/a/b/ {} +", "find . -name '*.prefab' | xargs sed -i s/a/b/",
                        "powershell -Command \"Set-Content -Path Assets/P.prefab -Value x\"", "dd if=/dev/zero of=A.umap",
                        "cat > big.cpp <<'EOF'\nint a;\nEOF", "cat <<EOF > big.cpp\n// ... existing code ...\nEOF"):
            with self.subTest(command):
                self.assertEqual(self.commit(command), "block", self.dk._errors)
        for command in ("grep x Assets/P.prefab > out.txt", "cp Assets/P.prefab Assets/Q.prefab", "sed -n 1p Assets/P.prefab", "ls *.uasset 2>/dev/null",
                        "cat Assets/P.prefab", "echo x > Assets/New.prefab", "cat >> big.cpp <<'EOF'\nint b;\nEOF", "sed 's/a/b/' Assets/P.prefab | head",
                        "cat > new.cpp <<'EOF'\nint a;\nEOF", "git rm Content/A.uasset", "python x.py <<'EOF' > big.cpp\nprint(1)\nEOF"):
            with self.subTest(command):
                self.assertIsNone(self.commit(command), self.dk._errors)
        self.ctx.cfg["edit_guard"] = "warn"
        self.assertIsNone(self.commit("echo x > A.uasset"))
        self.assertIn("A.uasset", self.after("echo x > A.uasset"))
        self.ctx.cfg["edit_guard"] = "off"
        self.assertIsNone(self.commit("echo x > A.uasset"))

    def test_a_big_commit_is_checked_within_the_time_of_the_hook(self):
        self.ctx.cfg["gate"] = "block"
        r = self.repo()
        for i in range(200):
            (r / ("f%d.py" % i)).write_text("a = %d\n" % i, encoding="utf-8")
        (r / "z.py").write_text(self.CONFLICT, encoding="utf-8")
        _git(r, "add", "-A")
        self.assertEqual(self.commit("git commit -m x"), "block", self.dk._errors)

    def test_broken_settings_and_state_do_not_switch_the_gate_off(self):
        self.ctx.cfg["gate"] = "block"
        r = self.repo()
        (r / "z.py").write_text(self.CONFLICT, encoding="utf-8")
        _git(r, "add", "z.py")
        state = self.dk.gitio.state_dir(r)
        for name in ("gate_blocks.json", "task.json", "handoff.meta.json"):
            (state / name).write_text("[]", encoding="utf-8")
        (state / "plans").mkdir()
        (state / "plans" / "active.json").write_text("null", encoding="utf-8")
        (r / ".dev-kit.json").write_text(json.dumps({"large_binary_kb": "abc", "base": "nobranch", "map_commits": [1],
                                                     "wip_prefixes": 5}), encoding="utf-8")
        self.assertEqual(self.commit("git commit -m x"), "block", self.dk._errors)
        text = self.dk._dev_command("status", "s")
        for word in ("large_binary_kb", "map_commits", "wip_prefixes", "nobranch"):
            self.assertIn(word, text)

    def test_a_long_name_is_no_secret(self):
        real, looks = self.dk.gate.SECRET_RE, self.dk.gate.looks_secret
        found = [bool(m and looks(m.group(0))) for m in map(real.search, (
            "sk-my-very-long-component-class-name-for-buttons", "sk-" + "proj-aB3dE5gH7jK9mN1pQ2sT4uV6wX8yZ0bC1dE"))]
        self.assertEqual(found, [False, True])

    def test_a_skipped_check_is_said(self):
        self.ctx.cfg["gate"] = "block"
        self.repo()
        real = self.dk.gate.run_budgeted
        self.dk.gate.run_budgeted = lambda fn, budget: (None, "timeout")
        try:
            self.assertIsNone(self.commit("git commit -m x"))
        finally:
            self.dk.gate.run_budgeted = real
        out = self.dk.on_transform_tool_result("terminal", {"command": "git commit -m x"}, '{"exit_code": 0}', tool_call_id="c")
        self.assertIn("검사하지 못했다", out)

    def test_settings_as_people_write_them(self):
        config = self.dk.config
        r = self.repo()
        for raw, want in ((False, "off"), ("OFF", "off"), ("Block", "block"), ("nonsense", "warn")):
            self.ctx.cfg["gate"] = raw
            self.assertEqual(config.load(r)["gate"], want)
        self.ctx.cfg = {"edit_guard": False, "output_trim": False, "quicklint": False, "output_trim_chars": "abc"}
        cfg = config.load(r)
        self.assertEqual([cfg[k] for k in ("edit_guard", "output_trim", "quicklint", "output_trim_chars")], ["off", "off", "off", 8000])
        self.ctx.cfg = {}
        for enc in ("utf-8-sig", "utf-16"):
            (r / ".dev-kit.json").write_bytes('{"gate": "block"}'.encode(enc))
            self.assertEqual(config.load(r)["gate"], "block", enc)
        (r / ".dev-kit.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(len(config.problems(r)), 1)
        own = self.dk.gitio.state_dir(r) / "config.json"
        own.write_text("{broken", encoding="utf-8")
        with self.assertRaises(self.dk.util.Fail):
            config.save(r, "gate", "warn")
        self.assertEqual(own.read_text(encoding="utf-8"), "{broken")

    def test_handoff_keeps_the_note_and_the_task(self):
        r = self.repo()
        self.dk.anchor.save_task(r, {"id": "T1", "title": "Timer", "status": "active"})
        text = self.dk._dev_command("handoff don't touch C:\\a\\b --repo", "s")
        self.assertIn("don't touch C:\\a\\b --repo", text)
        self.assertIn("`T1`", text)

    def test_chat_commands_without_git(self):
        d = self.box / "plain"
        d.mkdir()
        (d / "package.json").write_text("{}", encoding="utf-8")
        (d / "a.js").write_text("function foo() {}\n", encoding="utf-8")
        self.ctx.cwd = str(d)
        for command in ("map", "refs foo", "impact foo", "state foo", "review", "plan list"):
            self.assertNotIn("git 저장소가 아니다", self.dk._dev_command(command, "n"), command)
        self.assertIn("git 저장소가 아니다", self.dk._dev_command("gate", "n"))

    def test_unreal_log_shows_what_ended_the_run(self):
        ue = self.dk.uecrash
        d = self.box / "Game"
        logs = d / "Saved" / "Logs"
        logs.mkdir(parents=True)
        (d / "Game.uproject").write_text("{}", encoding="utf-8")
        log = logs / "Game.log"
        log.write_text("".join("[1][%d]LogBlueprint: Error: early %d\n" % (i, i) for i in range(200)) + "Fatal error: THE_END\n", encoding="utf-8")
        old = log.stat().st_mtime - 50
        os.utime(str(log), (old, old))
        (logs / "cef3.log").write_text("noise\n", encoding="utf-8")
        text = ue.render(ue.summarize(d))
        self.assertIn("THE_END", text)
        self.assertIn("early 0", text)
        self.assertNotIn("cef3.log", text)
        other = logs / "Old.log"
        other.write_bytes("LogTemp: Error: WIDE\n".encode("utf-16"))
        self.assertIn("WIDE", ue.render(ue.summarize(other)))            # the file that was named, in UTF-16
        self.ctx.cwd = str(d)
        for bad in ({"lines": "abc"}, {"path": ["x"]}, {"lines": float("inf")}):
            self.assertTrue(json.loads(self.dk._ue_log_tail(bad))["ok"], bad)

    def test_quicklint_leaves_correct_code_alone(self):
        good = {"sep.cpp": "int f(){ return (1'000'000); }\n",
                "if.cpp": "#if A\nvoid f(int a) {\n#else\nvoid f() {\n#endif\n}\n#if 0\n don't (\n#endif\n#error it's {\n#define B {\n",
                "c.h": "#ifdef __cplusplus\nextern \"C\" {\n#endif\nint a;\n#ifdef __cplusplus\n}\n#endif\n",
                "i.cs": "class A { string s = $\"{d[\"a\"]} }} {{ {(x ? \"}\" : \"{\")}\"; string r = \"\"\"\n { \" (\n\"\"\"; string v = @\"c:\\\"; char c = '\"'; }\n"}
        for name, text in good.items():
            p = self.box / name
            p.write_text(text, encoding="utf-8")
            self.assertIsNone(self.dk.quicklint.check_file(p), name)
        bad = {"b.cpp": "#if A\nvoid f() {\n#else\nvoid g() {\n#endif\n", "n.cpp": "int a = 1'000;\nint f() { return (1; }\n", "b.cs": "class A { string s = $\"{x}\"; \n"}
        for name, text in bad.items():
            p = self.box / name
            p.write_text(text, encoding="utf-8")
            self.assertIsNotNone(self.dk.quicklint.check_file(p), name)
        for enc, ok in (("utf-16", True), ("cp949", False)):
            p = self.box / "k.uproject"
            p.write_bytes('{"Description": "한글"}'.encode(enc))
            self.assertEqual(self.dk.quicklint.check_file(p) is None, ok, enc)

    def test_a_timeout_ends_the_whole_command(self):
        r = self.repo()
        mark = self.box / "still-running"
        child = self.box / "child.py"
        child.write_text("import time, sys\ntime.sleep(3)\nopen(sys.argv[1], 'w').close()\n", encoding="utf-8")
        cfg = dict(self.dk.config.load(r), test='"%s" "%s" "%s"' % (sys.executable, child, mark))
        with self.dk.util.capture():
            rec = self.dk._m("verify").execute(r, "test", cfg, [], timeout=1)
        self.assertTrue(rec["timed_out"])
        time.sleep(3)
        self.assertFalse(mark.exists(), "the program the shell started was still running after the timeout")

    def test_calculator_answers(self):
        cases = {"1,234*2": "2,468", "12,000/3": "4,000", "1,234,567+1": "1,234,568", "(1,234+1)*2": "2,470", "max(100,200)": "200",
                 "1,234, 5,678": "1,234, 5,678", "round(2.5)": "3", "round(-2.5)": "-3", "round(0.125,2)": "0.13", "round(1250,-2)": "1,300",
                 "sind(180)": "0", "50%": "0.5", "200*10%": "20", "10 % 3": "1", "5!": "120", "3²": "9", "３+４": "7", "2^10": "1,024"}
        for text, want in cases.items():
            self.assertEqual(self.calc.calculate(text).get("display"), want, text)
        for text in ("sum(1,234, 5)", "tand(90)", "2**-5000", "1e308*10", "", "gcd()", "log(1,000)"):
            self.assertFalse(self.calc.calculate(text)["ok"], text)
        for params in ("2+3", None, 5, [], {"expression": None}, {"expression": "inf"}, {"expression": "nan"}, {"expression": [1]}):
            text = self.calc_tool._handle(params)
            json.loads(text, parse_constant=lambda name: self.fail("not JSON: " + name))
        self.assertEqual(json.loads(self.calc_tool._handle("2+3"))["result"], 5)

    def test_prompts_of_many_lines_stay_fast(self):
        text = "\n" * 100000 + "x"
        for name in ("fresh-facts", "unreal-autoindex"):
            mod = _load(name.replace("-", "_") + "_review_test", PLUGINS / name / "__init__.py")
            t0 = time.time()
            mod._AUTO_ATTACHMENT_LINE.sub("", text)
            self.assertLess(time.time() - t0, 2, name)


class TestBothLanguages(unittest.TestCase):
    """The verdict form, the review form and their checks in Korean and English; what is kept in saved outputs."""

    KO = {"verdict": {"met": "충족", "not met": "미충족", "unchecked": "미확인", "n/a": "해당 없음"}, "v": "판정", "e": "증거", "f": "사실", "old": "이전"}
    HAN = re.compile("[가-힣]")

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.box = Path(self._td.name)
        self._env = {k: os.environ.get(k) for k in ("DEVKIT_HOME", "DEVKIT_LANG", "BUG_VERDICT_DIR")}
        os.environ["DEVKIT_HOME"], os.environ["BUG_VERDICT_DIR"] = str(self.box / "kit"), str(self.box / "verdicts")
        sys.path.insert(0, str(PLUGINS / "dev-kit"))
        import devkit.config as config
        import devkit.en as en
        import devkit.msg as msg
        import devkit.refs as refs
        import devkit.review as review
        import devkit.trim as trim
        import devkit.util as util
        import devkit.verdict as verdict
        self.config, self.en, self.msg, self.refs, self.review, self.trim, self.util, self.verdict = config, en, msg, refs, review, trim, util, verdict
        self.repo = self.box / "repo"
        (self.repo / "src").mkdir(parents=True)
        for a in (("init", "-b", "main"), ("config", "user.email", "t@example.com"), ("config", "user.name", "T"), ("config", "core.autocrlf", "false")):
            _git(self.repo, *a)
        self.put("src/cart.py", "def total(prices):\n    return sum(prices)\n\n\ndef unused_helper():\n    return 1\n")
        self.put("src/shop.py", "from cart import total\n\nprint(total([1, 2]))\n")
        self.commit("start")

    def tearDown(self):
        for k, v in self._env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self._td.cleanup()

    def put(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8", newline="\n")

    def commit(self, title):
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", title)

    def run_verdict(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.verdict.main(list(argv) + ["--repo", str(self.repo)])
        return code, out.getvalue()

    # ---------------------------------------------------------------- the texts
    def test_every_korean_sentence_has_its_english(self):
        spec = re.compile(r"%(?:%|[-\d]*[sd])")
        for k, v in self.en.EN.items():
            self.assertEqual(spec.findall(k), spec.findall(v), k)
            self.assertIsNone(self.HAN.search(v), k)
        for k, (ko, en) in self.msg.M.items():
            self.assertIsNone(self.HAN.search(en), k)
        found = 0
        for f in (PLUGINS / "dev-kit" / "devkit").glob("*.py"):
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tr":
                    first = node.args[0]
                    for a in (first.body, first.orelse) if isinstance(first, ast.IfExp) else (first,):
                        if isinstance(a, ast.Constant) and isinstance(a.value, str) and self.HAN.search(a.value):
                            found += 1
                            self.assertIn(a.value, self.en.EN, f.name)
        self.assertGreater(found, 200)
        for name, text in self.verdict.PROCEDURE_ITEMS:
            self.assertIn(text, self.en.EN)

    # ---------------------------------------------------------------- the verdict
    def fill(self, lang, form, answers):
        word = (lambda w: self.KO["verdict"][w]) if lang == "ko" else (lambda w: w)
        v, e = ("판정", "증거") if lang == "ko" else ("Verdict", "Evidence")
        out, item = [], None
        for line in form.split("\n"):
            m = re.match(r"### ([CP]\d+)\.", line)
            if m:
                item = m.group(1)
                if item == "C1":
                    line = "### C1. an empty cart totals 0"
            if item and line.startswith("- %s:" % v):
                line = "- %s: %s" % (v, word(answers[item][0]))
            elif item and line.startswith("- %s:" % e):
                line = "- %s: %s" % (e, answers[item][1] if lang == "en" else answers[item][1].replace("facts[", "사실[").replace("old:", "이전:"))
            out.append(line)
        return "\n".join(out)

    def test_the_verdict_is_the_same_in_both_languages(self):
        self.put("src/cart.py", "def total(prices):\n    return sum(prices) if prices else 0\n\n\ndef unused_helper():\n    return 1\n")
        self.commit("T7 empty cart")
        good = {"C1": ("met", "src/cart.py:2 >> return sum(prices) if prices else 0"), "P1": ("met", "facts[4]"), "P2": ("met", "facts[2]"),
                "P3": ("n/a", "there are no tests here"), "P4": ("n/a", "none was asked for"), "P5": ("unchecked", ""),
                "P6": ("not met", "old:src/cart.py:2 >> return sum(prices)"), "P7": ("met", "facts[3]")}
        bad = dict(good, C1=("met", "src/cart.py:2 >> return max(prices)"), P1=("met", "facts[9]"), P3=("n/a", ""), P7=("not met", ""))
        seen = {}
        for lang in ("ko", "en"):
            os.environ["DEVKIT_LANG"] = lang
            shutil.rmtree(self.box / "verdicts", ignore_errors=True)
            code, facts = self.run_verdict("facts", "HEAD")
            self.assertEqual(code, 0, facts)
            path = next((self.box / "verdicts").rglob("*.verdict.md"))
            form = path.read_text(encoding="utf-8")
            if lang == "en":
                self.assertIsNone(self.HAN.search(facts + form), [x for x in (facts + form).split("\n") if self.HAN.search(x)][:3])
            label = path.name[:-len(".verdict.md")]
            code, text = self.run_verdict("check", label)
            self.assertEqual(code, 1, "an empty form does not pass")
            for name, answers in (("good", good), ("bad", bad)):
                path.write_text(self.fill(lang, form, answers), encoding="utf-8")
                for speak in ("ko", "en"):                       # the check reads a form of the other language too
                    os.environ["DEVKIT_LANG"] = speak
                    code, text = self.run_verdict("check", label)
                    key = (name, speak)
                    self.assertEqual(code, 0 if name == "good" else 1, text)
                    if speak == "en" and lang == "en":
                        self.assertIsNone(self.HAN.search(text), text)
                    rows = [x.rsplit("|", 2)[0] for x in text.split("\n") if x.startswith("| ") and "---" not in x]
                    marks = len([x for x in text.split("\n") if x.startswith("- ")])
                    self.assertEqual(seen.setdefault(key, (rows, marks)), (rows, marks))
                os.environ["DEVKIT_LANG"] = lang
        self.assertGreaterEqual(seen[("bad", "en")][1], 4)

    # ---------------------------------------------------------------- the review
    REVIEW = {
        "ko": ("## 0. 막힌 것\n없음\n\n## 1. 버그\n\n### B1. 빈 목록에서 틀린 값\n- 확신도: 확실\n- 입력: 빈 목록을 넣는다\n- 결과: 오류가 난다 → 0이어야 한다\n"
               "- 증거: src/cart.py:2 >> return sum(prices)\n\n### B2. 의심\n- 확신도: 추측\n\n## 2. 위험\n\n### R1. {name}을 부르는 곳이 없다 [refs {name}]\n"
               "- 증거: src/cart.py:{line} >> def {name}\n\n## 3. 정리 거리\n\n## 4. 확인 후 문제 아님\n\n## 5. 확인하지 못한 것\n없음\n\n## 6. 도구 기록\n"),
        "en": ("## 0. Blocked\nnone\n\n## 1. Bugs\n\n### B1. wrong value for an empty list\n- Confidence: certain\n- Input: an empty list is passed\n"
               "- Result: it raises an error → it should be 0\n- Evidence: src/cart.py:2 >> return sum(prices)\n\n### B2. a suspicion\n- Confidence: guess\n\n"
               "## 2. Risks\n\n### R1. {name} is never called [refs {name}]\n- Evidence: src/cart.py:{line} >> def {name}\n\n## 3. Cleanup\n\n"
               "## 4. Checked, not a problem\n\n## 5. Not confirmed\nnone\n\n## 6. Tool records\n")}

    def check_review(self, lang, name="unused_helper", line=5, change=None):
        os.environ["DEVKIT_LANG"] = lang
        cfg = self.config.load(self.repo)
        made = self.review.make(self.repo, cfg, None).read_text(encoding="utf-8")
        if lang == "en":
            self.assertIsNone(self.HAN.search(made), made)
        text = made[:made.index("## 0.")] + self.REVIEW[lang].replace("{name}", name).replace("{line}", str(line))
        p = self.box / "r.md"
        p.write_text(change(text) if change else text, encoding="utf-8")
        res = self.review.check(self.repo, cfg, p)
        shown = self.review.render_check(res)
        if lang == "en":
            self.assertIsNone(self.HAN.search(shown), shown)
        return res

    def test_the_review_is_checked_the_same_in_both_languages(self):
        cfg = self.config.load(self.repo)
        for lang in ("ko", "en"):
            self.assertEqual(len(self.check_review(lang)["problems"]), 1, "refs was not run yet")
        self.refs.symbol_refs(self.repo, cfg, "unused_helper")
        for lang, sure, field in (("ko", "확신도: 확실", "- 결과: "), ("en", "Confidence: certain", "- Result: ")):
            res = self.check_review(lang)
            self.assertEqual((res["problems"], res["warnings"], list(res["bugs"].values())), ([], [], [1, 0, 1]), lang)
            self.assertEqual(len(self.check_review(lang, change=lambda x: x.replace(field, "- x: "))["problems"]), 1, lang)
            self.assertEqual(len(self.check_review(lang, change=lambda x: x.replace(sure, sure[:5]))["problems"]), 1, lang)
        os.environ["DEVKIT_LANG"] = "ko"
        untouched = self.review.make(self.repo, cfg, None)
        self.assertTrue(self.review.check(self.repo, cfg, untouched)["problems"])

    def test_a_claim_the_tool_record_contradicts_is_named(self):
        cfg = self.config.load(self.repo)
        self.refs.symbol_refs(self.repo, cfg, "total")
        for lang in ("ko", "en"):
            res = self.check_review(lang, "total", 1)
            self.assertEqual((res["problems"], len(res["warnings"])), ([], 1), lang)
            self.assertIn("src/shop.py", res["warnings"][0])
            known = self.check_review(lang, "total", 1, change=lambda x: x.replace("[refs total]", "[refs total] (shop.py)"))
            self.assertEqual(known["warnings"], [], "the item names the place itself")
        later = time.time() + 60
        os.utime(self.repo / "src" / "shop.py", (later, later))
        res = self.check_review("en", "total", 1)
        self.assertEqual(len(res["problems"]), 1, "a record older than the code does not count")
        self.assertIn("shop.py", res["problems"][0])

    # ---------------------------------------------------------------- saved outputs
    def test_saved_outputs_hold_no_keys_and_are_removed_in_time(self):
        key = "ghp_" + "a1B2c3D4e5" * 4
        old = self.box / "kit" / "other-project" / "outputs" / "20200101-000000-abcdef.log"
        old.parent.mkdir(parents=True)
        old.write_text("x", encoding="utf-8")
        past = time.time() - 30 * 86400
        os.utime(old, (past, past))
        keep = old.with_name("note.txt")
        keep.write_text("x", encoding="utf-8")
        os.utime(keep, (past, past))
        self.trim._swept = False
        p = self.trim._save_full("line 1\ntoken = " + key + "\nline 3\n", self.repo)
        text = p.read_text(encoding="utf-8")
        self.assertNotIn(key, text)
        self.assertIn(self.util.MASK, text)
        self.assertTrue(text.startswith("line 1\n") and text.endswith("line 3\n"))
        self.assertFalse(old.exists())
        self.assertTrue(keep.exists(), "only saved outputs are removed")
        script = self.box / "p.py"
        script.write_text("print('api_key = \"" + key + "\"')\n", encoding="utf-8")
        import devkit.verify as verify
        cfg = dict(self.config.load(self.repo), test='"%s" "%s"' % (sys.executable, script))
        with self.util.capture():
            rec = verify.execute(self.repo, "test", cfg, [], timeout=60)
        self.assertNotIn(key, Path(rec["log"]).read_text(encoding="utf-8", errors="replace"))


if __name__ == "__main__":
    unittest.main()
