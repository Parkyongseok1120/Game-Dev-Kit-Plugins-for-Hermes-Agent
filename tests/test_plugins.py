"""Portable automated test suite for Hermes Game Dev-Kit Plugins (v0.4.3).

Runs on Windows, macOS, and Linux using Python's standard library unittest.
Tests:
  - dev-kit:
      * editguard: write_file truncation & placeholder-omission guard, game-engine binary/asset
                   & *.generated.h protection
      * quicklint: .uproject/.uplugin JSON check, C++/C#/GDScript bracket & UPROPERTY macro check,
                   and intentional non-overlap on .py/.json/.yaml (handled by Hermes core)
      * trim: long build logs cut down while code and search results stay, C++/UBT/MSVC/C# compiler error summary &
              template-note collapsing, failed Unreal tests, cross-edit recurring-error loop hint, API-mismatch hint
      * assetindex / refs: names from Unreal package headers, several names in one call, ready calls for plans & cleanups
      * deltypes / includes / delguard: deleted types that assets use, includes that do not exist, deletes inside scripts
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
                '    GENERATED_BODY()\n'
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
            calls = json.loads(text[text.index('{"calls'):text.rindex("}") + 1])["calls"] if '{"calls' in text else []
            return [n for c in calls for n in c["arguments"].get("targets") or [c["arguments"]["target"]]]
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

    def test_numbers_that_are_no_place_are_not_read_as_lines(self):
        cites = self.plugin._m("answercheck").citations
        for text in ("Foo.cpp 3개", "`Foo.cpp` 3곳", "Foo.cpp (120줄)", "`Foo.cpp`: 120줄", "Foo.cpp 120줄", "Foo.cpp (1,200줄)", "Foo.cpp (약 100~200줄)", "Foo.cpp 100~200줄 정도",
                     "Foo.cpp 10~20줄 추가", "Foo.cpp를 120줄에서 80줄로 줄인다", "Foo.cpp 120줄에서 80줄로 줄인다", "Foo.cpp 1200줄에 달한다", "Foo.cpp (120 lines)", "Foo.cpp: 120 lines",
                     "Foo.cpp: 3-4 functions", "Foo.cpp 3-4개", "Foo.cpp 2-3번 호출", "`Foo.cpp`: 3", "`Foo.cpp`: 12, `Bar.cpp`: 30", "Foo.cpp(3), Bar.cpp(12)", "Foo.cpp (3)",
                     "Foo.cpp 5.8", "Foo.cpp: 5.7-5.8", "Foo.cpp (UE 5.8)", "Foo.cpp 2026-12-25", "Foo.cpp (2026-12-25)", "Foo.cpp: 12/25", "Foo.cpp 12:30-13:00", "Foo.cpp 10-20%",
                     "Foo.cpp: 60-120 fps", "Foo.cpp 10-20ms", "Foo.cpp 1-2단계", "Foo.cpp 2.", "Foo.cpp\n1. 다음", "Foo.cpp 줄 3개", "Foo.cpp의 줄 수 120", "Foo.cpp (lines: 120)", "Foo.cpp:3개",
                     "example.com: 100-200", "v1.2 100-200", "Foo.cpp, 3-4일 걸린다", "Foo.cpp 139", "Foo.cpp 2026년", "Foo.cpp (+3)", "Foo.cpp -3", "Foo.cpp 3-4 files"):
            self.assertEqual([c["label"] for c in cites(text)], [], text)

    def test_the_usual_ways_to_write_a_place_are_read(self):
        cites = self.plugin._m("answercheck").citations
        for text in ("Foo.cpp:139-156", "`Foo.cpp:139-156`", "`Foo.cpp`: 139-156", "`Foo.cpp`:139-156", "**Foo.cpp**: 139-156", "`Foo.cpp` 139-156", "Foo.cpp 139~156줄", "Foo.cpp (139-156줄, `GiveItem`)",
                     "`Foo.cpp` (139~156라인)", "`Foo.cpp`의 139-156줄", "Foo.cpp, lines 139-156", "Foo.cpp lines 139 - 156", "Foo.cpp (lines 139–156)", "Foo.cpp#L139-L156", "Foo.cpp (L139-L156)",
                     "Foo.cpp:L139-L156", "Foo.cpp [139-156]", "Foo.cpp(139-156)", "Foo.cpp:139-156줄", "Foo.cpp (139-156)", "Foo.cpp 파일의 139~156행", "Foo.cpp: 139-156, 3개 함수"):
            self.assertEqual([c["label"] for c in cites(text)], ["Foo.cpp:139-156"], text)
        for text in ("Foo.cpp:139", "Foo.cpp:139에서", "Foo.cpp line 139", "Foo.cpp at line 139", "Foo.cpp L139", "Foo.cpp#L139", "Foo.cpp 139번째 줄", "Foo.cpp의 139번 줄", "Foo.cpp 139줄에서 부른다", "Foo.cpp 줄 139",
                     "`Foo.cpp`: 139 (`GiveItem`)", "Foo.cpp(139) `GiveItem`"):
            self.assertEqual([c["label"] for c in cites(text)], ["Foo.cpp:139"], text)
        self.assertEqual([c["label"] for c in cites("`A/Foo.cpp`: 10-12, 20, 30-32 그리고 Bar.h (5~7줄)")], ["A/Foo.cpp:10-12,20,30-32", "Bar.h:5-7"])
        self.assertEqual([c["ranges"] for c in cites("근거: `A/Foo.cpp` (14, 15, 17행)")], [[(14, 14), (15, 15), (17, 17)]])
        for text in ("Foo.cpp (1,200줄)", "Foo.cpp (14, 15개)", "`Foo.h`, `Foo.cpp` (120, 340줄)", "Foo.cpp (340, 120줄)", "Foo.cpp (10, 20줄 정도)"):
            self.assertEqual(cites(text), [], text)
        self.assertEqual(cites("Foo.cpp (139-156줄, `GiveItem`)")[0]["names"], ["GiveItem"])
        self.assertEqual(cites("`GiveItem`은 `Foo.cpp`: 139-156에 있다")[0]["names"], ["GiveItem"])

    def test_a_wrong_place_is_found_however_it_is_written(self):
        for form in ("`Hero.cpp`: 89-91", "`Hero.cpp` (89~91줄)", "Hero.cpp, lines 89-91", "Hero.cpp#L89-L91", "Hero.cpp:89-91"):
            out = self._turn("%s에서 `MeshLocationOffset`을 적용한다.\n%s\n`Weapon.cpp` (181-184줄)도 본다." % (form, form.replace("89", "40").replace("91", "44")), self._seen())
            self.assertIsNotNone(out, form)
            self.assertIn("`MeshLocationOffset`: 42줄", out, form)
            self.assertIn("`Weapon.cpp:181-184`: 이 파일은 94줄까지뿐이다", out, form)
        # a name that stands with another line number says nothing about this one
        self.assertIsNone(self._turn("`Fire`는 Hero.cpp:75에서만 바뀌고, 그 직전 42행에서 Data->MeshLocationOffset을 읽는다.\n`Hero.cpp:42`, `Weapon.cpp:3`", self._seen()))
        # a lone number after a colon can be a size or a count: it is never called too large
        self.assertIsNone(self._turn("큰 파일: `Hero.cpp`: 4521, `Weapon.cpp`: 2026, `Hero.cpp`: 9999", self._seen()))

    def test_long_lines_of_citations_stay_fast(self):
        cites = self.plugin._m("answercheck").citations
        t0 = time.monotonic()
        for text in ("Foo.cpp " * 20000, "+" * 60000, "Foo.cpp: " + "1, " * 30000, "Foo.cpp" + " " * 60000 + "1", "a." * 40000, "`" * 60000, "Foo.cpp: 1-" * 9000, "Foo.cpp의" * 9000):
            cites(text)
        self.assertLess(time.monotonic() - t0, 5)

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


def _package(names, body=b"", ue5=1009):
    """An Unreal package as far as the kit reads it: the summary with its header size, length-prefixed names, the data."""
    def i32(n):
        return n.to_bytes(4, "little", signed=True)
    rows = b"".join(i32(len(n) + 1) + n.encode() + b"\0" + b"\1\2\3\4" for n in names)
    head = i32(0x9E2A83C1 - (1 << 32)) + i32(-8) + i32(864) + i32(522) + i32(ue5) + i32(0) + i32(0)
    size = len(head) + 4 + 40 + len(rows)
    return head + i32(size) + b"\1" * 40 + rows + body


class _Game(unittest.TestCase):
    """A small Unreal project in a repository of its own, driven through the hooks and tools that Hermes calls."""
    HERO = "#pragma once\n#include \"CoreMinimal.h\"\nUCLASS(Blueprintable)\nclass GAME_API AHero : public AActor\n{\n    GENERATED_BODY()\npublic:\n    void Jump();\n};\n"
    ITEM = "#pragma once\nUSTRUCT(BlueprintType)\nstruct GAME_API FItemRow\n{\n    GENERATED_BODY()\n};\n"

    @classmethod
    def setUpClass(cls):
        cls._env = {k: os.environ.get(k) for k in ("DEVKIT_HOME", "DEVKIT_LANG")}
        os.environ.pop("DEVKIT_LANG", None)
        cls._td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.dk = _load("devkit_" + cls.__name__, PLUGINS / "dev-kit" / "__init__.py")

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
        self.box = Path(tempfile.mkdtemp(dir=self._td.name)).resolve()
        os.environ["DEVKIT_HOME"] = str(self.box / "home")
        self.r = self.box / "Game"
        self.write("Game.uproject", '{"FileVersion": 3, "EngineAssociation": "5.8", "Modules": [{"Name": "Game", "Type": "Runtime"}]}')
        self.write("Source/Game/Game.Build.cs", "public class Game : ModuleRules {}\n")
        self.write("Source/Game/Hero.h", self.HERO)
        self.write("Source/Game/Hero.cpp", '#include "Hero.h"\nvoid AHero::Jump() {}\n')
        self.write("Source/Game/Item.h", self.ITEM)
        self.write("Content/BP_Hero.uasset", _package(["/Script/Game", "Hero", "/Script/Game.Hero", "Default__Hero"], b"\0" * 2000))
        self.write("Content/Maps/Town.umap", _package(["/Script/Game", "Hero", "Lamp"], b"OnlyInTheBody\0" * 5))
        self.write("Content/T_Lamp.uasset", _package(["/Script/Engine", "Texture2D"]))
        _git(self.r, "init", "-b", "main")
        for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("core.autocrlf", "false")):
            _git(self.r, "config", k, v)
        self.save("init")
        self.ctx.cwd, self.ctx.cfg = str(self.r), {"lang": "ko"}
        self.dk._errors.clear()

    def tearDown(self):
        self.assertFalse(self.dk._errors, self.dk._errors)

    def write(self, rel, data):
        p = self.r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    def save(self, message):
        _git(self.r, "add", "-A")
        _git(self.r, "commit", "-m", message)

    def both(self, work):
        """The same in Korean and in English: [text, text]."""
        out = []
        for lang in ("ko", "en"):
            self.ctx.cfg = dict(self.ctx.cfg, lang=lang)
            out.append(work())
        self.ctx.cfg = dict(self.ctx.cfg, lang="ko")
        return out


class TestOutputKeepsWhatIsNeeded(_Game):
    """Trimming: code and search results stay whole, long build logs still get short, failed tests are named."""

    def shown(self, command, output, code=0):
        out = self.dk.on_transform_terminal_output(command=command, output=output, returncode=code, session_id="s")
        return output if out is None else out

    def test_code_and_search_results_are_not_cut_to_a_few_lines(self):
        code = "".join("    Row%03d = Read(%d);\n" % (i, i) for i in range(300))            # 7,200 characters
        search = "".join("Source/Game/Hero.cpp:%d:    Health -= %d;\n" % (i, i) for i in range(250))    # 11,000
        for command, text in (("cat Source/Game/Big.cpp", code), ("sed -n 1,300p Big.cpp", code), ("python show.py", code), ("make list", code),
                              ("grep -rn Health Source", search), ("git diff", search), ("Get-Content Big.cpp", search),
                              ("cd Source && rg -n Health | head -300", search)):
            with self.subTest(command):
                self.assertEqual(self.shown(command, text).strip(), text.strip())

    def test_a_long_log_is_still_reduced_and_says_how_to_read_the_rest(self):
        log = "".join("[%d/2000] Compile [x64] Module.Game.%d.cpp\nStep %d took %d ms\n" % (i, i, i, i * 7) for i in range(1, 1200)) + \
            "C:\\Game\\Hero.cpp(12,5): error C2065: 'Helth': undeclared identifier\n" + \
            "".join("Step %d took %d ms\n" % (i, i * 7) for i in range(1200, 2000)) + "Result: Failed (OtherCompilationError)\n"
        for text, words in zip(self.both(lambda: self.shown("Build.bat GameEditor Win64 Development", log, 6)), ("여기에 없는 줄", "Lines not shown here")):
            self.assertIn(words, text)
            self.assertLess(len(text), 9000)
            self.assertLess(text.count("\n"), 130)
            self.assertIn("C2065", text)
            self.assertIn("Result: Failed", text)
            calls = re.findall(r'read_file (\{.*?\})', text)
            self.assertTrue(calls, text[:600])
            ask = json.loads(calls[0])
            saved = Path(ask["path"]).read_text(encoding="utf-8").splitlines()
            first = saved[ask["offset"] - 1]
            self.assertNotIn(first + "\n", text)                    # the call starts at a line that is not shown
            self.assertEqual(len(saved), log.count("\n"))

    def test_long_code_keeps_most_of_what_fits(self):
        code = "".join("    Row%04d = Read(%d);\n" % (i, i) for i in range(4000))            # 100,000 characters
        text = self.shown("cat Big.cpp", code)
        self.assertGreater(len(text), 10000)
        self.assertLess(len(text), 15000)
        self.assertIn("Row0000", text)
        self.assertIn("Row3999", text)

    def test_short_parts_of_a_long_output_stay_whole(self):
        listing = "".join("Source/Game/Private/Module%03d/SomeLongFileName%03d.cpp\n" % (i, i) for i in range(900))         # 48,000 characters
        code = "".join("    Dependency%02d.Add(\"Module%02d\");\n" % (i, i) for i in range(40))
        for command, text, marks in (
                ("find Source -name '*.cpp'; echo ===; cat A.Build.cs; echo ===; cat B.Build.cs; echo ===; git ls-files", listing + "===\n" + code + "===\n" + code.replace("Dep", "Rep") + "===\n" + listing, 3),
                ('ls Source; for f in A.cs B.cs; do echo "--- $f"; cat $f; done; ls -R', listing + "--- A.cs\n" + code + "--- B.cs\n" + code.replace("Dep", "Rep") + listing, 2),
                ("git ls-files; head -n 99 A.cs B.cs", listing + "==> A.cs <==\n" + code + "\n==> B.cs <==\n" + code.replace("Dep", "Rep"), 2)):
            got = self.shown(command, text)
            self.assertLess(len(got), 20000, command)
            self.assertIn(code, got, command)
            self.assertIn("SomeLongFileName000", got, command)
            if marks == 3:
                self.assertIn(code.replace("Dep", "Rep"), got, command)
                self.assertTrue(got.rstrip().endswith("SomeLongFileName899.cpp"))
        # marks that nothing in the command printed say nothing, and very many parts are no parts
        for command, text in (("cat big.md", listing + "---\n" + listing), ("for f in *; do echo \"== $f\"; cat $f; done", "".join("== f%d\n" % i + "x = %d;\n" % i * 90 for i in range(200)))):
            got = self.shown(command, text)
            self.assertLess(len(got), 20000)
            self.assertLess(got.count("..."), 12)

    LOG = """[2026.12.25-10.00.01:001][  1]LogAutomationController: Display: Test Started. Name={Save slot} Path={Game.Save.Slot}
[2026.12.25-10.00.01:002][  1]LogAutomationController: Display: Test Completed. Result={Success} Name={Save slot} Path={Game.Save.Slot}
[2026.12.25-10.00.02:001][  2]LogAutomationController: Display: Test Started. Name={Load slot} Path={Game.Save.Load}
[2026.12.25-10.00.02:003][  2]LogAutomationController: Error: Test Completed. Result={Fail} Name={Load slot} Path={Game.Save.Load}
[2026.12.25-10.00.02:004][  2]LogAutomationController: BeginEvents: Game.Save.Load
[2026.12.25-10.00.02:005][  2]LogAutomationController: Error: Expected 'Gold after load' to be 100, but it was 0. [C:\\Game\\SaveTest.cpp(41)]
[2026.12.25-10.00.02:006][  2]LogAutomationController: EndEvents: Game.Save.Load
[2026.12.25-10.00.03:001][  3]LogAutomationController: Display: Test Started. Name={Broken file} Path={Game.Save.Broken}
[2026.12.25-10.00.03:002][  3]LogWindows: Error: appError called: Assertion failed: Slot.IsValid() [File:C:\\Game\\Save.cpp] [Line: 88]
[2026.12.25-10.00.03:003][  3]LogWindows: Error: Slot name is too long
"""

    def test_failed_automation_tests_are_named_with_the_reason(self):
        noise = "".join("[2026.12.25-10.00.00:000][  0]LogInit: Display: module %d\n" % i for i in range(600))
        for log in (noise[:3000] + "\n" + self.LOG, noise + self.LOG):
            for text in self.both(lambda: self.shown("UnrealEditor-Cmd.exe Game.uproject -ExecCmds=\"Automation RunTests Game.\" -unattended -stdout", log, 3)):
                top = text[:text.index("[2026")]
                self.assertIn("Game.Save.Load", top)
                self.assertIn("Expected 'Gold after load' to be 100, but it was 0.", top)
                self.assertIn("Game.Save.Broken", top)                # started and never completed: it ended the run
                self.assertIn("Slot.IsValid()", top)
                self.assertNotIn("Game.Save.Slot", top)
                self.assertLess(top.count("\n"), 14)
        self.write("Saved/Logs/Game.log", noise + self.LOG)
        out = self.dk._ue_log_tail({"path": str(self.r)}, session_id="s")
        self.assertIn("Game.Save.Load", out)
        self.assertIn("Game.Save.Broken", out)

    def test_an_ensure_is_named_and_plain_text_is_no_test_run(self):
        log = "LogInit: Display: ready\n" * 20 + "LogOutputDevice: Error: Ensure condition failed: Party.Num() > 0 [File:C:\\Game\\Party.cpp] [Line: 7]\n" + self.LOG
        self.assertIn("Party.Num() > 0", self.shown("run tests", log, 3).split("LogInit")[0])
        begin = "[2026.12.25-10.00.00:900][  0]LogAutomationCommandLine: Display: Found %d automation tests based on 'Game.'\n"
        for run, part, lost in ((begin % 3 + self.LOG, "통과 1, 실패 1|passed 1, failed 1", False), (begin % 7 + self.LOG, r"테스트 7개 중 3개가 보인다|7 tests were to run, 3 of them", True),
                                (self.LOG, r"보이는 부분 기준|counted in the part shown", True),      # sed, tail or grep: only a part of the log
                                (self.LOG[self.LOG.index("[2026.12.25-10.00.02:003]"):], r"보이는 부분 기준|counted in the part shown", True)):
            for out in self.both(lambda: self.shown("sed -n 100,140p Saved/Logs/Game.log", "LogInit: Display: ready\n" * 30 + run, code=0)):
                head = next(x for x in out.splitlines() if re.search("언리얼 테스트 요약|Unreal test summary", x))
                self.assertRegex(head, part)
                self.assertEqual(bool(re.search("보이는 부분|part shown", head)), lost, head)
        for plain in ('TEXT("Test Completed. Result={Fail} Name={%s}")\n', "all tests passed\n"):
            self.assertEqual(self.shown("cat a.cpp", plain), plain)


class TestAssetIndex(_Game):
    """Asset names come from the package header and an index; other assets are still read whole."""

    def ask(self, **params):
        return self.dk._symbol_refs(dict(params, repo=str(self.r)), session_id="s")

    def test_names_are_found_and_files_read_once(self):
        ai = self.dk._m("assetindex")
        read, real = [], ai.read_names
        ai.read_names = lambda path, size: read.append(Path(path).name) or real(path, size)
        self.addCleanup(setattr, ai, "read_names", real)
        first = self.ask(target="AHero")
        self.assertIn("Content/BP_Hero.uasset", first)
        self.assertIn("Content/Maps/Town.umap", first)
        self.assertNotIn("T_Lamp", first)
        self.assertEqual(sorted(read), ["BP_Hero.uasset", "T_Lamp.uasset", "Town.umap"])
        read.clear()
        self.assertEqual(self.ask(target="AHero"), first)
        self.ask(target="FItemRow")
        self.assertEqual(read, [])
        self.write("Content/T_Lamp.uasset", _package(["/Script/Game", "Hero", "ItemRow"]))
        self.assertIn("T_Lamp", self.ask(target="AHero"))
        self.assertEqual(read, ["T_Lamp.uasset"])
        (self.r / "Content" / "BP_Hero.uasset").unlink()
        self.assertNotIn("BP_Hero.uasset", self.ask(target="AHero"))
        self.assertEqual(_git(self.r, "status", "--porcelain", "--ignored").split(), ["D", "Content/BP_Hero.uasset", "M", "Content/T_Lamp.uasset"])

    def test_what_the_header_cannot_tell(self):
        self.write("Content/Old.uasset", b"\0" * 100 + b"Hero" + b"\0" * 100)                       # no header this kit can read
        self.write("Content/Swapped.uasset", _package(["Hero"])[3::-1] + _package(["Hero"])[4:])
        self.write("Content/Short.uasset", _package(["Hero"])[:60])
        self.write("Content/New.uasset", _package(["Lamp"], ue5=1015))                              # its size stands elsewhere
        self.save("odd assets")
        out = self.ask(target="AHero")
        self.assertIn("Content/Old.uasset", out)
        self.assertIn("Content/Swapped.uasset", out)
        self.assertNotIn("Town.umap", self.ask(target="OnlyInTheBody"))
        self.assertIn("Town.umap", self.ask(target="OnlyInTheBody", full_assets=True))

    def test_reading_assets_whole_never_tells_less_than_their_headers(self):
        refs = self.dk._m("refs")
        self.addCleanup(setattr, refs, "ASSET_BUDGET_SECONDS", refs.ASSET_BUDGET_SECONDS)
        self.assertNotRegex(self.ask(target="AHero", full_assets=True), "못 읽은")
        refs.ASSET_BUDGET_SECONDS = -1                                # the headers are known, there is no time for the rest
        for out in self.both(lambda: self.ask(target="AHero", full_assets=True)):
            self.assertIn("Content/BP_Hero.uasset", out)
            self.assertIn("Content/Maps/Town.umap", out)
            self.assertRegex(out, r"못 읽은 것 3개|3 were not read")
            self.assertNotRegex(out, "검사하지 못한 에셋|assets not checked")
        out = self.ask(targets=["AHero", "ALamp2", "NoSuchName"], full_assets=True)
        self.assertRegex(out, "참조 없음[^\\n]*NoSuchName")
        self.assertRegex(out, "못 읽은 것 3개")

    def test_a_lookup_of_a_type_does_not_send_the_reader_to_the_slow_search(self):
        for target in ("FItemRow", "Source/Game/Item.h", "UGoneThing", "Source/Game"):                # no asset outside uses these
            for out in self.both(lambda: self.ask(target=target)):
                if "BP_Hero" not in out:
                    self.assertRegex(out, "이 결과로 충분하다|this result is enough", target)
                self.assertNotIn("full_assets", out, target)
        for target in ("Jump", "OnlyInTheBody", "bIsLit"):
            for out in self.both(lambda: self.ask(target=target)):
                self.assertIn("full_assets: true", out, target)
                self.assertNotRegex(out, "이 결과로 충분하다|this result is enough", target)
        self.write("Content/Pointer.uasset", "version https://git-lfs.github.com/spec/v1\noid sha256:%s\nsize 12345\n" % ("0" * 64))
        self.save("lfs")
        out = self.ask(target="FItemRow")                             # one asset could not be looked at: not enough
        self.assertNotRegex(out, "충분하다|full_assets")
        self.assertNotIn("full_assets", self.ask(targets=["FItemRow", "AHero"]))

    def test_assets_left_out_of_this_copy_were_not_checked(self):
        self.write("Content/Doors.json", '{"Row": "Item"}\n')
        self.save("json")
        _git(self.r, "update-index", "--skip-worktree", "Content/BP_Hero.uasset", "Content/Maps/Town.umap", "Content/Doors.json")      # what a sparse checkout does
        for f in ("Content/BP_Hero.uasset", "Content/Maps/Town.umap", "Content/Doors.json"):
            (self.r / f).unlink()
        (self.r / "Content/T_Lamp.uasset").unlink()                                                  # deleted: nothing uses it any more
        out = self.ask(target="FItemRow")
        self.assertIn("검사하지 못한 에셋 3개", out)
        self.assertNotIn("충분하다", out)

    def test_other_engines_and_text_assets_still_work(self):
        self.write("Assets/Door.prefab", "%YAML 1.1\n  m_Script: Hero\n  m_MethodName: Jump\n")
        self.write("scenes/door.tscn", '[node name="Hero" type="Node3D"]\n')
        self.write("Config/DefaultGame.ini", "[/Script/Game.Hero]\nSpeed=3\n")
        self.save("text assets")
        out = self.ask(target="Hero")
        for path in ("Assets/Door.prefab", "scenes/door.tscn", "Config/DefaultGame.ini", "Content/BP_Hero.uasset"):
            self.assertIn(path, out)

    def test_a_broken_index_is_made_again(self):
        first = self.ask(target="AHero")
        for p in (self.box / "home").rglob("assets/*"):
            p.write_bytes(b"broken")
        self.assertEqual(self.ask(target="AHero"), first)

    def test_several_names_in_one_call(self):
        ai = self.dk._m("assetindex")
        passes, real = [], ai.Index.search
        ai.Index.search = lambda self, *a, **k: passes.append(1) or real(self, *a, **k)
        self.addCleanup(setattr, ai.Index, "search", real)
        names = ["AHero", "FItemRow", "AHero::Jump", "NoSuchName", "Source/Game/Hero.h"]
        for out in self.both(lambda: self.ask(targets=names)):
            for name in names:
                self.assertIn(name, out)
            self.assertLess(out.count("\n"), 30)
            self.assertIn("Content/BP_Hero.uasset", out)
        self.assertEqual(len(passes), 2)                             # one for each language, whatever the number of names
        one = self.ask(target="AHero")
        self.assertEqual(self.ask(targets=["AHero"]), one)
        self.assertEqual(self.ask(targets="AHero"), one)
        self.assertEqual(self.ask(target="AHero, FItemRow").count("Source/Game/"), self.ask(targets=["AHero", "FItemRow"]).count("Source/Game/"))


class TestHintsForPlansAndCleanups(_Game):
    def hint(self, message, session):
        return (self.dk.on_pre_llm_call(session_id=session, turn_id=session + message[:20], user_message=message) or {}).get("context") or ""

    def test_requests_that_need_the_tools_get_the_calls(self):
        for i, message in enumerate(("이 프로젝트의 구조적인 문제점을 찾아서 개선 계획을 세워줘", "안 쓰는 코드를 정리해줘", "Find structural problems in this codebase and plan the refactoring",
                                     "clean up dead code in Source/Game", "AHero와 FItemRow를 삭제하고 싶어")):
            for text in self.both(lambda: self.hint(message, "a%d%s" % (i, self.ctx.cfg["lang"]))):
                self.assertRegex(text, r'tool_call \{"calls": \[\{"name": "(?:repo_map|symbol_refs)"', message)
        self.assertIn('"targets": ["AHero", "FItemRow"]', self.hint("AHero와 FItemRow를 삭제하고 싶어", "b"))

    def test_the_tools_do_not_replace_reading_the_code(self):
        texts = self.both(lambda: self.hint("이 프로젝트의 구조적인 문제점을 찾아서 개선 계획을 세워줘", "r" + self.ctx.cfg["lang"]))
        for text, says in zip(texts, (("문제로 적을 파일은 빠짐없이 연다", "열어 보지 않은 파일은 문제로 적지 않는다"),
                                      ("Open every file you are going to call a problem", "Do not call a file a problem that you have not opened"))):
            for say in says:
                self.assertIn(say, text)
            order = [text.index(x) for x in ('"repo_map"', "read_file", '"symbol_refs"', '"code_impact"')]      # look, then open, the rest when needed
            self.assertEqual(order, sorted(order), text)

    def test_folders_of_one_build_module_are_not_a_build_cycle(self):
        self.write("Source/Game/A/One.h", '#include "../B/Two.h"\n')
        self.write("Source/Game/B/Two.h", "class T;\n")
        self.write("Source/Game/B/Three.h", '#include "../A/Four.h"\n')
        self.write("Source/Game/A/Four.h", "class F;\n")
        self.save("two folders that use each other")
        for view in ({}, {"view": "cycles"}):
            for text, say in zip(self.both(lambda: json.loads(self.dk._repo_map(dict(view, repo=str(self.r))))["text"]), ("빌드 모듈 Game 하나", "one build module Game")):
                self.assertIn("Game/A ↔ Game/B", text)
                self.assertIn(say, text)
        self.write("Source/Core/Core.Build.cs", "public class Core : ModuleRules {}\n")      # a real cycle of build modules
        self.write("Source/Core/C/Five.h", '#include "../../Game/A/One.h"\n')
        self.write("Source/Game/A/Four.h", '#include "../../Core/C/Five.h"\n')
        self.save("and another module in the ring")
        for text in self.both(lambda: json.loads(self.dk._repo_map({"repo": str(self.r)}))["text"]):
            self.assertIn("Core/C", text)
            self.assertNotRegex(text, "빌드 모듈 Game 하나|one build module")

    def test_the_map_ends_with_what_it_does_not_show(self):
        for text, say in zip(self.both(lambda: json.loads(self.dk._repo_map({"repo": str(self.r)}))["text"]), ("열어서 그 코드를 확인", "Open the files")):
            self.assertIn(say, text.splitlines()[-1])

    def test_an_unreal_name_without_its_letter_is_found(self):
        self.write("Source/Game/Use.cpp", '#include "Hero.h"\nvoid F(AHero* H) { int32 ItemRow = 0; ItemRow++; }\n')
        self.save("a use")
        call = lambda tool, **a: json.loads(getattr(self.dk, tool)(dict(a, repo=str(self.r))))["text"]
        for text in self.both(lambda: call("_symbol_refs", targets=["Hero", "ItemRow"])):
            hero, row = (next(x for x in text.splitlines() if x.startswith("- " + n)) for n in ("AHero", "ItemRow"))
            self.assertIn("Use.cpp:2", hero)
            self.assertIn("BP_Hero.uasset", hero)
            self.assertRegex(hero, r"\((?:Hero로 물음|asked as Hero)\)")    # and it says what was asked
            self.assertIn("Use.cpp:2", row)                          # a variable of that name: taken as it is
        for tool in ("_symbol_refs", "_code_impact"):
            for text in self.both(lambda: call(tool, target="Hero")):
                self.assertIn("Use.cpp:2", text)
                self.assertRegex(text, r"Hero라는 이름은 코드에 없어 AHero|no name Hero; this is about AHero")
            self.assertNotRegex(call(tool, target="AHero"), "이름은 코드에 없어")

    def test_a_count_by_word_says_when_the_word_is_not_one_function(self):
        for n in ("One", "Two"):
            self.write("Source/Game/%s.cpp" % n, "void U%s::Initialize()\n{\n}\nvoid U%s::Only%s()\n{\n}\n" % (n, n, n))
        self.write("Source/Game/Three.cpp", "void G() { A->Initialize(); B->OnlyOne(); }\n")
        self.save("two of a name")
        for text, say in zip(self.both(lambda: json.loads(self.dk._code_impact({"target": "Source/Game/One.cpp", "repo": str(self.r)}))["text"]), ("같은 이름의 다른 정의가 1개", "1 other definitions")):
            self.assertIn(say, next(x for x in text.splitlines() if "UOne::Initialize:" in x))
            self.assertNotIn(say, next(x for x in text.splitlines() if "UOne::OnlyOne:" in x))

    def test_a_folder_name_from_the_map_gets_the_call_that_takes_it(self):
        self.write("Source/Game/Public/Items/Sword.h", "class ASword;\n")
        self.save("a folder")
        for text in self.both(lambda: self.dk._code_impact({"target": "Game/Items", "repo": str(self.r)}) + self.dk._symbol_refs({"targets": ["Game/Items", "AHero"], "repo": str(self.r)})):
            self.assertEqual(text.replace("\\", "").count('"name": "repo_map", "arguments": {"focus": "Game/Items"}'), 2, text)
            self.assertIn("AHero", text)
        shown = json.loads(self.dk._repo_map({"focus": "Game/Items", "repo": str(self.r)}))
        self.assertTrue(shown["ok"])                                 # and that call works
        self.assertIn("] Game/Items: ", shown["text"])

    def test_other_requests_stay_quiet_and_nothing_is_said_twice(self):
        for i, message in enumerate(("안녕", "여행 계획 세워줘", "이 함수에 주석 달아줘", "Hero.cpp 빌드 오류 고쳐줘", "plan a birthday party", "write a haiku about structure",
                                     "이 파일에서 마지막 줄 지워줘", "로그 파일 지워줘")):
            self.assertNotIn("tool_call", self.hint(message, "q%d" % i), message)
        ask = "이 프로젝트의 구조적인 문제점을 찾아줘"
        self.assertIn("tool_call", self.hint(ask, "same"))
        self.assertNotIn("tool_call", self.hint(ask + " 다시", "same"))


class TestDeletedTypesAndIncludes(_Game):
    def commit(self, **cfg):
        """What the model reads under the result of the commit."""
        self.ctx.cfg = dict({"lang": self.ctx.cfg["lang"]}, **cfg)
        _git(self.r, "add", "-A")
        a = {"command": 'git commit -m "change"'}
        out = self.dk.on_pre_tool_call("terminal", a, tool_call_id="c", session_id="s")
        self.assertIsNone(out)
        text = self.dk.on_transform_tool_result("terminal", a, '{"output": "", "exit_code": 1}', tool_call_id="c", session_id="s") or ""
        return "\n".join(x for x in text.splitlines() if "Hero" in x or "ItemRow" in x)

    def test_a_removed_type_that_assets_use_is_reported(self):
        (self.r / "Source/Game/Hero.h").unlink()
        (self.r / "Source/Game/Hero.cpp").unlink()
        (self.r / "Source/Game/Item.h").unlink()
        for text in self.both(self.commit):
            self.assertIn("AHero", text)
            self.assertIn("Content/BP_Hero.uasset", text)
            self.assertIn("CoreRedirects", text)
            self.assertNotIn("FItemRow", text)                       # no asset uses it

    def test_a_redirect_or_another_definition_makes_it_safe(self):
        hero = self.HERO.replace("AHero", "AChampion")
        self.write("Source/Game/Hero.h", hero)
        self.assertIn("AHero", self.commit())
        ini = "[CoreRedirects]\n+ClassRedirects=(OldName=\"/Script/Game.Hero\",NewName=\"/Script/Game.Champion\")\n"
        self.write("Config/DefaultEngine.ini", ini)
        self.assertEqual(self.commit(), "")
        self.write("Config/DefaultEngine.ini", "[CoreRedirects]\n+StructRedirects=(OldName=\"Other\",NewName=\"X\")\n")
        self.assertIn("AHero", self.commit())
        self.write("Source/Game/Moved.h", self.HERO)                 # the same type in another header of the module
        self.assertEqual(self.commit(), "")

    def test_a_type_that_goes_to_another_module_needs_a_redirect(self):
        self.write("Source/Core/Core.Build.cs", "public class Core : ModuleRules {}\n")
        self.write("Source/Core/Hero.h", self.HERO)
        (self.r / "Source/Game/Hero.h").unlink()
        text = self.commit()
        self.assertIn("/Script/Game.Hero", text)
        self.assertIn("/Script/Core.Hero", text)
        self.write("Config/DefaultEngine.ini", "[CoreRedirects]\n+PackageRedirects=(OldName=\"/Script/Game\",NewName=\"/Script/Core\")\n")
        self.assertEqual(self.commit(), "")

    def test_no_time_is_said_and_not_passed(self):
        dt, ai = self.dk._m("deltypes"), self.dk._m("assetindex")
        real = ai.Index.update
        ai.Index.update = lambda self, paths, deadline, *a, **k: real(self, paths, 0, *a, **k)
        self.addCleanup(setattr, ai.Index, "update", real)
        warm, dt.warm = dt.warm, lambda *a, **k: False
        self.addCleanup(setattr, dt, "warm", warm)
        (self.r / "Source/Game/Hero.h").unlink()
        for text in self.both(self.commit):
            self.assertIn('symbol_refs', text)
            self.assertIn('"targets": ["AHero"]', text)

    def test_edits_that_remove_no_type_are_quiet(self):
        self.write("Source/Game/Hero.h", self.HERO.replace("void Jump();", "void Leap();  // class AHero"))
        _git(self.r, "mv", "Source/Game/Item.h", "Source/Game/ItemRow.h")
        self.assertNotIn("CoreRedirects", self.commit())

    def engine(self, minor=8):
        e = self.box / ("UE_5.%d" % minor)
        for rel in ("Engine/Build/Build.version", "Engine/Source/Runtime/Core/Public/CoreMinimal.h", "Engine/Source/Runtime/CoreUObject/Public/UObject/ObjectPtr.h",
                    "Engine/Source/Runtime/Launch/Resources/Version.h", "Engine/Source/Runtime/Engine/Classes/GameFramework/Actor.h",
                    "Engine/Plugins/FX/Niagara/Source/Niagara/Public/NiagaraSystem.h"):
            (e / rel).parent.mkdir(parents=True, exist_ok=True)
            (e / rel).write_text('{"MajorVersion": 5, "MinorVersion": %d}' % minor if rel.endswith(".version") else "#pragma once\n", encoding="utf-8")
        return e

    def after_write(self, rel, text):
        p = self.write(rel, text)
        a = {"path": str(p), "content": text}
        self.dk.on_pre_tool_call("write_file", a, tool_call_id="w", session_id="s")
        return self.dk.on_transform_tool_result("write_file", a, "{}", tool_call_id="w", session_id="s") or ""

    def test_an_include_that_nothing_provides_is_reported(self):
        self.ctx.cfg["unreal_engine"] = str(self.engine())
        code = ('#include "Slot.h"\n#include "CoreMinimal.h"\n#include "Templates/TObjectPtr.h"\n#include "GameFramework/Actor.h"\n#include "NiagaraSystem.h"\n'
                '#include "Runtime/Launch/Resources/Version.h"\n#include "Hero.h"\n#include "Game/Item.h"\n#include <vector>\n#include "windows.h"\n'
                '// #include "Not/Real.h"\n#include "Slot.generated.h"\nint A;\n')
        for text in self.both(lambda: self.after_write("Source/Game/Slot.cpp", code)):
            self.assertIn("Templates/TObjectPtr.h", text)
            self.assertIn("UObject/ObjectPtr.h", text)                # what it probably should be
            for fine in ("CoreMinimal", "Actor.h", "Niagara", "Version.h", "Hero.h", "Item.h", "windows", "Not/Real", "generated", "Slot.h"):
                self.assertNotIn(fine, text.replace("Slot.cpp", ""))

    def test_the_include_check_stays_quiet_when_it_cannot_know(self):
        bad = '#include "Templates/TObjectPtr.h"\n'
        self.ctx.cfg["unreal_engine"] = str(self.box / "nowhere")
        self.assertEqual(self.after_write("Source/Game/A.cpp", bad), "")
        self.ctx.cfg["unreal_engine"] = str(self.engine())
        self.assertNotEqual(self.after_write("Source/Game/A.cpp", bad), "")
        self.save("it was there before")
        self.assertEqual(self.after_write("Source/Game/A.cpp", bad + "int B;\n"), "")
        self.ctx.cfg["quicklint"] = "off"
        self.assertEqual(self.after_write("Source/Game/C.cpp", bad), "")

    def test_the_nearest_engine_stands_in_for_one_that_is_not_installed(self):
        unreal = sys.modules[self.dk._m("includes").__package__ + ".profiles.unreal"]
        old, far = self.engine(8), self.engine(9)
        self.write("Game.uproject", '{"FileVersion": 3, "EngineAssociation": "5.7", "Modules": [{"Name": "Game", "Type": "Runtime"}]}')
        for name, fake in (("installed_engines", lambda *a: [far, old]), ("find_engine", lambda *a, **k: None)):
            if hasattr(unreal, name):
                self.addCleanup(setattr, unreal, name, getattr(unreal, name))
                setattr(unreal, name, fake)
        for text, want in zip(self.both(lambda: self.after_write("Source/Game/Slot.cpp", '#include "Templates/TObjectPtr.h"\n')),
                              ("UE 5.8 기준이다. 프로젝트 표기는 5.7", "Measured against UE 5.8; the project names 5.7")):
            self.assertIn(want, text)
        far = self.engine(10)                                        # another installed one has the header: no word
        (far / "Engine/Source/Runtime/Core/Public/Templates").mkdir()
        (far / "Engine/Source/Runtime/Core/Public/Templates/TObjectPtr.h").write_text("#pragma once\n", encoding="utf-8")
        self.assertEqual(self.after_write("Source/Game/Slot2.cpp", '#include "Templates/TObjectPtr.h"\n'), "")

    def test_files_that_only_met_in_broad_commits_are_no_pair(self):
        many = ["Source/Game/Part%02d.cpp" % i for i in range(20)]
        for n in range(3):                                           # three commits over the whole project
            for f in many:
                self.write(f, "int V = %d;\n" % n)
            self.save("sweep %d" % n)
        for n in range(3):                                           # and a pair that really belongs together
            self.write("Source/Game/Door.h", "int D%d;\n" % n)
            self.write("Source/Game/Door.cpp", "int E%d;\n" % n)
            self.save("door %d" % n)
        self.write(many[0], "int V = 9;\n")
        self.write("Source/Game/Door.h", "int D9;\n")
        self.ctx.cfg = {"lang": "ko"}
        _git(self.r, "add", "-A")
        repo = self.dk._repo_of(str(self.r))
        cfg = self.dk._load_cfg(repo)
        found = [f["detail"] for f in self.dk.gate.evaluate(repo, cfg, source="cli")["findings"] if f["item"] == "cochange_missing"]
        self.assertEqual(len(found), 1, found)
        self.assertIn("Door.cpp", found[0])


class TestDeletesInsideScripts(_Game):
    """`rm -rf` is refused by Hermes itself; the same delete inside a script asks a person too."""

    def setUp(self):
        super().setUp()
        self.write("Saved/SaveGames/Slot1.sav", b"x")
        self.write("build/a.obj", b"x")
        self.write(".gitignore", "/build/\n/Saved/\n")

    def ask(self, command, session="s", **cfg):
        self.ctx.cfg = dict({"lang": "ko"}, **cfg)
        a = {"command": command, "workdir": str(self.r)}
        out = self.dk.on_pre_tool_call("terminal", a, tool_call_id="d", session_id=session)
        self.under = self.dk.on_transform_tool_result("terminal", a, '{"output": "", "exit_code": 0}', tool_call_id="d", session_id=session) or ""
        return (out or {}).get("action")

    TREE = "python3 -c \"import os, shutil\nfor p in ['Saved/SaveGames','Saved/none.sav']:\n    if os.path.isdir(p): shutil.rmtree(p)\n    elif os.path.exists(p): os.remove(p)\""

    def test_a_folder_deleted_by_a_script_asks(self):
        encoded = "UgBlAG0AbwB2AGUALQBJAHQAZQBtACAALQBSAGUAYwB1AHIAcwBlACAAUwBhAHYAZQBkAA=="          # Remove-Item -Recurse Saved
        for command in (self.TREE, "python - <<'PY'\nfrom shutil import rmtree as gone\ngone('Saved')\nPY",
                        "cat > /tmp/z.py <<'EOF'\nimport shutil\nshutil.rmtree('Saved')\nEOF\npython /tmp/z.py",
                        "python -c \"from pathlib import Path; [p.unlink() for p in Path('Saved').rglob('*')]\"",
                        "python -c \"import subprocess; subprocess.run(['rm','-rf','Saved'])\"",
                        "node -e \"require('fs').rmSync('Saved',{recursive:true})\"", "npx rimraf Saved",
                        "powershell -EncodedCommand " + encoded, "bash -c \"python -c 'import shutil; shutil.rmtree(\\\"Saved\\\")'\"",
                        "cd Source && python -c \"import shutil; shutil.rmtree('../Saved')\""):
            with self.subTest(command):
                self.assertEqual(self.ask(command), "approve")
        self.assertEqual(self.ask(self.TREE, delete_guard="block"), "block")
        self.assertEqual(self.ask("rm -rf Saved", delete_guard="block"), "block")
        self.assertIsNone(self.ask(self.TREE, delete_guard="warn"))
        self.assertIn("Saved/SaveGames", self.under)
        self.assertIsNone(self.ask(self.TREE, delete_guard="off"))
        self.assertEqual(self.under, "")
        self.ctx.cfg = {"lang": "ko"}
        code = {"code": "import shutil\nshutil.rmtree('Saved')\n"}
        self.assertEqual((self.dk.on_pre_tool_call("execute_code", code, tool_call_id="x", session_id="s") or {}).get("action"), "approve")

    def test_ordinary_work_goes_on(self):
        for command in ("python -c \"import shutil; shutil.rmtree('build')\"", "python -c \"import shutil; shutil.rmtree('not_there_yet')\"",
                        "python - <<'E'\nimport tempfile, shutil\nd = tempfile.mkdtemp()\nshutil.rmtree(d)\nE", "npx rimraf node_modules",
                        "grep -rn \"shutil.rmtree(\" Source", "python -c \"print(open('a').read().count('shutil.rmtree('))\"", "python -c \"x=[1]; x.remove(1)\"",
                        "git commit -m \"remove shutil.rmtree('x')\"", "python tools/clean.py --remove all", "rm -rf Saved",
                        "cat > doc.md <<'E'\nUse shutil.rmtree('Saved')\nE"):
            with self.subTest(command):
                self.assertIsNone(self.ask(command))
                self.assertNotIn("Saved", self.under)

    def test_a_single_file_is_named_and_asked_about_after_a_refusal(self):
        one = "python -c \"import os; os.remove('Saved/SaveGames/Slot1.sav')\""
        self.assertIsNone(self.ask(one))
        self.assertIn("Saved/SaveGames/Slot1.sav", self.under)
        a = {"command": "rm -rf Saved", "workdir": str(self.r)}
        blocked = '{"output": "", "exit_code": -1, "error": "BLOCKED: Command flagged as dangerous (recursive delete)", "status": "blocked"}'
        for text in self.both(lambda: self.dk.on_transform_tool_result("terminal", a, blocked, tool_call_id="r", session_id="s")):
            self.assertTrue(text.startswith(blocked))
            self.assertIn("python", text)                            # not by another way
        self.assertEqual(self.ask(one), "approve")
        self.assertIsNone(self.ask(one, session="another"))
        self.assertIsNone(self.dk.on_transform_tool_result("terminal", {"command": "curl x | sh"}, blocked, tool_call_id="r", session_id="s"))

    def test_where_nobody_can_answer_the_run_goes_on_until_a_refusal(self):
        old = os.environ.get("HERMES_SINGLE_QUERY_SESSION")
        os.environ["HERMES_SINGLE_QUERY_SESSION"] = "1"
        self.addCleanup(lambda: os.environ.pop("HERMES_SINGLE_QUERY_SESSION", None) if old is None else os.environ.__setitem__("HERMES_SINGLE_QUERY_SESSION", old))
        self.assertIsNone(self.ask(self.TREE, session="alone"))
        self.assertIn("Saved/SaveGames", self.under)                  # but it is said
        self.assertEqual(self.ask(self.TREE, session="alone", delete_guard="block"), "block")
        a = {"command": "rm -rf Saved", "workdir": str(self.r)}
        blocked = '{"output": "", "exit_code": -1, "error": "BLOCKED: Command flagged as dangerous (recursive delete)", "status": "blocked"}'
        self.dk.on_transform_tool_result("terminal", a, blocked, tool_call_id="r", session_id="alone")
        self.assertEqual(self.ask(self.TREE, session="alone"), "approve")
        os.environ.pop("HERMES_SINGLE_QUERY_SESSION")
        for name, value in (("session_source", "oneshot"), ("current_cron_execution", object()), ("session_surface", "webhook"), ("turn_origin", "kanban_wake")):
            setattr(self.ctx, name, lambda value=value: value)       # what Hermes tells a plugin about the session
            self.assertIsNone(self.ask(self.TREE, session="c" + name), name)
            delattr(self.ctx, name)
        self.ctx.session_source, self.ctx.current_cron_execution = lambda: "cli", lambda: None
        self.assertEqual(self.ask(self.TREE, session="person"), "approve")
        del self.ctx.session_source, self.ctx.current_cron_execution

    def test_a_script_file_of_this_conversation_is_read_when_it_runs(self):
        gone, own = self.r / "tools/clean.py", self.box / "own.py"
        for path, text in ((gone, "import shutil\nshutil.rmtree('Saved')\n"), (own, "import tempfile, shutil\nd = tempfile.mkdtemp()\nshutil.rmtree(d)\n")):
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.assertIsNone(self.ask("python tools/clean.py", session="w"))   # it was there before: not known
        for path in (gone, own):
            self.dk.on_pre_tool_call("write_file", {"path": str(path), "content": "x"}, tool_call_id="w", session_id="w")
        self.assertEqual(self.ask("python tools/clean.py", session="w"), "approve")
        self.assertEqual(self.ask("cd Source/.. && python3 ./tools/clean.py --now", session="w"), "approve")
        self.assertIsNone(self.ask("cd tools && python3 clean.py", session="w"))     # there is no tools/Saved
        self.assertIsNone(self.ask("python \"%s\"" % own.as_posix(), session="w"))
        self.assertIsNone(self.ask("cat tools/clean.py", session="w"))
        self.assertIsNone(self.ask("python tools/clean.py", session="w2"))
        self.ask("cat > tools/two.py <<'E'\nimport shutil\nshutil.rmtree('Saved')\nE", session="h")
        (self.r / "tools/two.py").write_text("import shutil\nshutil.rmtree('Saved')\n", encoding="utf-8")
        self.assertEqual(self.ask("python tools/two.py", session="h"), "approve")

    def test_very_long_commands_and_messages_stay_fast(self):
        t0 = time.monotonic()
        for command in ("python -c \"" + "'a' " * 20000 + "rmtree(\"", "node -e \"rimraf" + "/" * 40000 + "\"", "node -e \"" + "unlinkSync('a');" * 3000 + "\"",
                        "python - <<'E'\n" + "x = 1  # rmtree\n" * 20000 + "E"):
            self.dk._m("delguard").check(command, str(self.r), {})
        for message in ("AHero" + " " * 50000 + "x", "A" * 200000, "delete the " * 20000):
            self.dk._m("refs").hint(message)
        self.dk._m("includes").included('#include "a.h"\n' * 30000)
        self.assertLess(time.monotonic() - t0, 5)


class TestPlansAgainstTheRecord(_Game):
    """What a plan or an answer says, next to the files and to the tool calls that were really made."""
    ASK = "이 프로젝트의 구조적인 문제점을 찾아서 개선 계획을 세워줘"
    FILL = "\n\n배경: " + "이 문단은 계획의 배경을 적은 평범한 글이다. " * 30

    def setUp(self):
        super().setUp()
        self.write("Source/Game/Hero.cpp", '#include "Hero.h"\n' + "// a body that is long enough to say something\n" * 8 + "void AHero::Jump() {}\n")
        self.write("Source/Game/Lamp.h", "#pragma once\nUCLASS()\nclass GAME_API ALamp : public AActor\n{\n    GENERATED_BODY()\n    void Glow();\n};\n" + "// lamp\n" * 40)
        self.write("Source/Game/Lamp.cpp", '#include "Lamp.h"\n' + "// lamp body\n" * 30 + "void ALamp::Glow() {}\nvoid Light() { Glow(); }\n")
        self.save("lamp")

    def turn(self, session, message=None, history=None, turn=None):
        self.dk.on_pre_llm_call(session_id=session, turn_id=turn or session, user_message=message or self.ASK, conversation_history=history)

    def use(self, session, tool, **args):
        self.dk.on_pre_tool_call(tool, args, tool_call_id="t", session_id=session, turn_id=session)
        self.dk.on_transform_tool_result(tool, args, "{}", tool_call_id="t", session_id=session)

    def answer(self, session, text, turn=None):
        """What is added under the answer."""
        out = self.dk.on_transform_llm_output(response_text=text + self.FILL, session_id=session, turn_id=turn or session)
        return "" if out is None else out[len((text + self.FILL).rstrip()):]

    def test_a_type_called_unused_or_removed_that_assets_use_is_named(self):
        for i, claim in enumerate(("- `AHero`는 참조 0건이라 고아입니다.", "- AHero is unused (dead code).", "1. `AHero`를 삭제한다.", "- `Hero` 클래스는 소비자가 없습니다.",
                                   "- `AHero`: Source에서는 0건입니다.", "[S1] AHero 제거\n- 이유: 정리",
                                   "### 삭제할 클래스\n- `AHero`: 중복", "- 삭제 대상 (논리만): Game의 클래스 2개 (Other, AHero, .h/.cpp 각)", "- `AHero`는 새 것과 겹치므로, 삭제한다.",
                                   "- Remove ALamp2, AHero and update the docs.")):
            def one():
                sid = "a%d%s" % (i, self.ctx.cfg["lang"])
                self.turn(sid)
                return self.answer(sid, "## 계획\n" + claim)
            for text in self.both(one):
                self.assertIn("BP_Hero.uasset", text, claim)
        self.turn("none")
        text = self.answer("none", "## 계획\n- `FItemRow`는 사용되지 않습니다.")
        self.assertNotIn("uasset", text)
        self.assertRegex(text, r"에셋 \d+개에서 찾아봤다: 쓰는 에셋 0개")

    def test_a_part_that_is_removed_is_not_the_type(self):
        for i, claim in enumerate(("- `Game.ini`의 `+ClassRedirects` 2줄(`OldHero -> Hero`, `Hero -> AHero`)만 제거한다.", "- `Lamp.cpp`에서 `AHero` 참조를 제거한다.", "- `AHero` include 2줄을 삭제한다.",
                                   "- `AHero` 캐스트 3곳을 삭제한다.", "- `AHero` 전방 선언을 제거한다.", "- Remove the `AHero` include from Lamp.cpp.", "- Remove the redirect for `AHero`.", "- Delete all references to `AHero` in Lamp.cpp.",
                                   "- 둘 다 `AHero`만 참조하므로 램프 제거보다 먼저 지운다.", "- 삭제 목록에 `AHero`가 없는지 확인한다.", "- 삭제 목록에서 `AHero`를 뺀다.", "- 삭제 대상 이름으로 `AHero`를 검색한다.",
                                   "- `grep -a -l AHero Content`가 0건이면 램프를 삭제한다.", "- 항목 2개(`AHero`, `ALamp`)를 설정에서 제거한다.")):
            self.turn("p%d" % i)
            self.assertNotIn("BP_Hero", self.answer("p%d" % i, "## 계획\n" + claim), claim)

    def test_only_what_a_removal_takes_away_is_removed(self):
        """The thing right before "remove" goes, not every name of the sentence, and in English not what follows "from" or "on"."""
        for i, claim in enumerate(("- `ALamp`에서 `AHero` 관련 헤더 및 변수 제거.", "- `AHero` 클래스 내의 모든 UI 의존성 제거 및 이벤트 구현.", "- `AHero` 클래스 안의 위젯 생성 로직을 삭제한다.",
                                   "- `AHero`를 이벤트 호출로 변경하여 화면 의존성 제거.", "- `AHero()`에서 위젯 조작 로직을 제거하고 이벤트로 대체한다.", "- `AHero`를 참조하는 로직을 제거한다.", "- `AHero` 전용 위젯 생성 단계를 없앤다.",
                                   "- 제거: `AHero` 관련 위젯 생성 단계", "- Remove the widget logic from the `AHero` class.", "- Remove the hard dependency on `AHero`.", "- Remove the code that uses `AHero`.", "- Remove the lines that reference `AHero`.",
                                   "- Delete the widget handling inside the AHero class.", "- `AHero`: the widget dependency is removed.",
                                   "### S1. 영웅\n- 파일: `Source/Game/Hero.h`, `Source/Game/Hero.cpp`\n- 바꾸는 것: 클래스 내의 위젯 조작 로직을 제거한다",
                                   "### S1. Hero\n- Files: `Source/Game/Hero.h`, `Source/Game/Hero.cpp`\n- Change: remove the widget logic in both files")):
            self.turn("o%d" % i)
            with self.subTest(claim): self.assertNotIn("BP_Hero", self.answer("o%d" % i, "## 계획\n" + claim))
        for i, claim in enumerate(("- `AHero`를 완전히 제거한다.", "- `AHero` 클래스를 통째로 삭제한다.", "- `AHero` 등 6개 클래스를 삭제한다.", "- `AHero`(중복)와 `UOther`를 지운다.", "- `AHero`는 쓰는 곳이 없어 제거한다.",
                                   "- `AHero` — 코드 기준 삭제 가능해 보임", "| `AHero` | 중복된 구현 | 삭제 |", "- 삭제 대상: `UOther`, `AHero` (중복)", "- 먼저 `UOther`를 옮기고 `AHero` 컴포넌트와 `ULast`를 함께 삭제한다.",
                                   "- Remove the unused `AHero` class from the module.", "- `AHero` is removed.", "- Get rid of `AHero`.", "- The `AHero` class will be deleted.", "- Delete `UOther`, `ULast` and `AHero`.",
                                   "### S1\n- 파일: `Source/Game/Hero.h`, `Source/Game/Hero.cpp`\n- 바꾸는 것: 파일 삭제.", "### S1\n- Files: `Source/Game/Hero.h`, `Source/Game/Hero.cpp`\n- Change: delete both files from the module")):
            self.turn("g%d" % i)
            with self.subTest(claim): self.assertIn("BP_Hero.uasset", self.answer("g%d" % i, "## 계획\n" + claim))

    def test_names_that_only_stand_near_a_claim_are_not_claimed(self):
        table = ("  레이어              대표 클래스                역할\n  Game 모듈           ALamp, AHero\n                                       라이브에서 실제로 사용됨 (유지)\n"
                 "  Game 모듈           %s 등 6개\n                                       라이브에서 호출 0건인데 자동 생성됨\n")
        quiet = (table % "UOther", "- OnEnded 리스너 3곳(ALamp, AHero, UOther) 중 동기적으로 Light를 부르는 곳은 현재 없음.",
                 "- ALamp, AHero 중에서 `Light`를 호출하는 곳은 없다.", "- 확인: AHero 호출이 0건인지 본다.", "- grep으로 AHero 참조가 없음을 확인한다.",
                 "- AHero 안에 Glow 호출이 없다.", "- 회복 블록에서 AHero 조건을 제거한다.", "- Remove the AHero check.",
                 "- 데이터: AHero, ALamp, UOther, ULast (후자 2개는 참조 0건, 고아 상태)", "- AHero, UOther (the latter is unused)",
                 "- 먼저 `AHero` 같은 실제 사용 클래스에 검색을 돌려 에셋이 잡히는지 확인한 뒤에만 삭제 대상의 0건 판정을 신뢰한다.",
                 "- Search for `AHero` first, then trust the 0 hits of the removal list.", "- AHero 헤더는 삭제 대상이 아니다.",
                 "- 삭제 후보: UOther, AHero\n- `AHero`는 에셋이 참조하므로 건드리지 않는다.", "- Remove UOther, AHero.\n- AHero is used by assets, so keep it.")
        for i, text in enumerate(quiet):
            sid = "near%d" % i
            self.turn(sid)
            self.use(sid, "read_file", path=str(self.r / "Source/Game/Lamp.cpp"))
            self.assertEqual(self.answer(sid, "## 문제\n" + text), "", text)
        for i, text in enumerate((table.replace("ALamp, AHero", "ALamp, UOther") % "AHero", "- 근거: Source에서 AHero, ALamp2 등 상위 클래스 사용은 0건이다.", "- ALamp, AHero 중 쓰이는 것은 없다. AHero는 참조 0건이다.",
                                  "- AHero 참조가 0건임을 확인했다.", "- 데이터: UOther, ULast, AHero (후자 1개는 참조 0건)", "- AHero, UOther (the first is unused)", "- `AHero` 등 삭제 대상을 에셋이 들고 있을 수 있다.",
                                  "- 확인: 검색으로 `UOther`, 그리고 삭제 후보 `AHero`, `ULast`를 조회", "- `AHero`는 삭제 대상으로 본다. ALamp는 유지한다.", "- `AHero` is unused, but keep it for now.")):
            self.turn("said%d" % i)
            self.assertIn("BP_Hero.uasset", self.answer("said%d" % i, "## 문제\n" + text), text)

    def test_steps_that_list_their_files_on_a_line_of_their_own(self):
        both = "`Source/Game/Hero.h`, `Source/Game/Hero.cpp`"
        for i, plan in enumerate(("### S2. 캐릭터 정리\n- 파일: %s\n- 바꾸는 것: 2개 파일 삭제(`git rm`). 쓰는 곳은 없다.\n- 확인: `git status`" % both,
                                  "### Step 2\n- **Files:** %s\n- **Change:** delete both files" % both, "### 삭제할 파일\n- `Source/Game/Hero.h`\n- `Source/Game/Hero.cpp`\n",
                                  "**2단계**\n- 파일:\n  - `Source/Game/Hero.h`\n  - `Source/Game/Hero.cpp`\n- 작업: 클래스를 통째로 제거한다")):
            self.turn("s%d" % i)
            text = self.answer("s%d" % i, "## 단계\n" + plan)
            self.assertIn("BP_Hero.uasset", text, plan)
            self.assertIn("Source/Game/Hero.cpp", text, plan)
        self.turn("part")
        text = self.answer("part", "## 단계\n### S1. include 정리\n- 파일: %s\n- 바꾸는 것: 안 쓰는 include 2줄 삭제" % both)
        self.assertNotIn("BP_Hero", text)
        self.assertIn("Source/Game/Hero.cpp", text)
        for i, plan in enumerate(("### S1. 검색 먼저 (파일 변경 없음)\n- 파일: %s\n- 바꾸는 것: 없음. 파일을 읽기만 하고, 삭제 대상이 에셋에 나오면 멈춘다.\n- 확인: 검색" % both,
                                  "### S9. 램프 제거\n- 파일: %s\n- 바꾸는 것: 없음" % both, "### 램프 수정\n- 근거 파일: %s\n- 작업: 램프를 고친다" % both, "### 읽은 파일\n- %s\n" % both)):
            self.turn("q%d" % i)
            self.use("q%d" % i, "read_file", path=str(self.r / "Source/Game/Lamp.cpp"))
            self.assertEqual(self.answer("q%d" % i, "## 단계\n" + plan), "", plan)

    def test_a_title_over_a_list_is_read_however_it_is_written(self):
        titles = ("## 삭제할 파일", "**삭제할 파일**", "**삭제할 파일:**", "### 삭제 대상", "삭제할 파일:", "삭제할 파일은 다음과 같다.", "- 삭제할 파일:", "- **삭제:**", "1. **삭제할 파일**", "2) 삭제할 클래스",
                  "구조를 정리한다. 제거할 파일은 아래와 같습니다:", "### 1. 클래스 삭제", "## Files to delete", "**Files to delete:**", "Files to delete:", "- **Remove:**", "The following files will be removed:", "1. **Classes to remove**", "Deletion list:")
        items = ("- Source/Game/Hero.h", "- `Source/Game/Hero.h`", "- Hero.h", "- AHero", "  - `Hero.h`: 쓰지 않는 사본", "* **Hero.h** — not used any more", "\n- `Source/Game/Lamp.cpp`\n- `Source/Game/Hero.h`\n")
        claims, repo = self.dk._m("claims"), self.dk._repo_of(str(self.r))
        by = self.dk._m("answercheck")._index(self.dk._m("gitio").tracked(repo))

        def goes(text):
            return "Source/Game/Hero.h" in claims.to_remove(repo, text, by) or bool(claims.claimed(text).get("AHero", {}).get("remove"))
        for title in titles:
            for item in items:
                with self.subTest(title + " / " + item):
                    self.assertTrue(goes("## 계획\n\n" + title + "\n" + item))
        self.turn("title")
        self.assertIn("BP_Hero.uasset", self.answer("title", "## 계획\n삭제할 파일:\n- `Source/Game/Hero.h`"))
        for text in ("## 삭제할 파일\n- Lamp.h\n\n유지할 파일:\n- Hero.h", "삭제할 파일:\n- Lamp.h\n\n수정할 파일:\n- Hero.h", "- 삭제할 파일:\n  - Lamp.h\n- 참고한 파일:\n  - Hero.h",
                     "삭제할 파일:\n- Lamp.h\n\n그다음에는 아래 파일을 연다.\n- Hero.h", "- 삭제할 파일:\n  - Lamp.h\n- Hero.h", "1. **삭제할 파일**\n   - Lamp.h\n2. **수정할 파일**\n   - Hero.h",
                     "## 삭제할 파일\n- `Hero.h`: 안 쓰는 include 2줄만 제거", "## 삭제할 파일\n- `Hero.h`: 에셋이 쓰므로 유지한다", "## 삭제할 파일\n- `Hero.h`를 연 뒤에 정한다", "## 삭제할 파일\n- Lamp.h\n- 수정: `Hero.h`",
                     "제거할 include:\n- Hero.h", "삭제할 코드:\n- Hero.h: `Jump()`", "삭제하지 않을 파일:\n- Hero.h", "삭제 전에 확인할 파일:\n- Hero.h", "삭제할 파일을 찾는 방법:\n- Hero.h", "- 파일: `Source/Game/Hero.cpp`\n- 바꾸는 것: 헤더 삭제",
                     "Files to change:\n- Hero.h", "Files to keep:\n- Hero.h", "Files not to delete:\n- Hero.h", "Files to delete:\n- Lamp.h\n\nFiles to update:\n- Hero.h", "## Files to delete\n- `Hero.h`: keep, assets use it",
                     "- 파일:\n  - `Hero.h`\n- 바꾸는 것:\n  - 점프 높이를 바꾼다"):
            with self.subTest(text):
                self.assertFalse(goes("## 계획\n\n" + text))
        both = "`Source/Game/Hero.h`, `Source/Game/Hero.cpp`"
        for text in ("- 파일: %s\n- 바꾸는 것:\n  - 파일 삭제" % both, "- 파일: `Source/Game/Hero.h`\n- 바꾸는 것: 헤더 삭제. 구현은 다음 단계에서 지운다", "- 삭제: %s\n- 수정: `Source/Game/Lamp.h`" % both, "- Delete: %s" % both):
            with self.subTest(text):
                self.assertTrue(goes("### S1. 영웅\n" + text))

    def test_a_function_called_unused_that_code_calls_is_named(self):
        self.turn("f")
        text = self.answer("f", "## 계획\n- `ALamp::Glow`는 아무도 호출하지 않습니다.")
        self.assertIn("Source/Game/Lamp.cpp", text)

    def test_files_to_change_that_were_never_opened_are_listed(self):
        plan = "## 단계\n1. `Source/Game/Hero.cpp`를 수정한다.\n2. `Lamp.h/.cpp`에 버튼을 추가한다.\n3. `Item.h`는 그대로 둔다.\n4. `Source/Game/New.cpp`를 추가한다."
        plan += "\n5. 확인(수정 전 검색): Jump는 Item.h:4에서만 불린다.\n6. Item.h:4에서 읽는 값을 `Hero.cpp`에 추가한다."

        def one(sid, *calls, text=plan):
            self.turn(sid)
            for tool, args in calls:
                self.use(sid, tool, **args)
            return self.answer(sid, text)
        text = one("n1", ("terminal", {"command": "cat Source/Game/Hero.cpp | head -5", "workdir": str(self.r)}))
        self.assertIn("Lamp.h", text)
        self.assertIn("Lamp.cpp", text)
        for no in ("Hero.cpp", "Item.h", "New.cpp"):
            self.assertNotIn(no, text)
        self.assertIn("Hero.cpp", one("n2", ("terminal", {"command": "grep -rn Jump Source/Game/Hero.cpp | head", "workdir": str(self.r)})))     # a hit list is no reading
        self.assertIn("Hero.cpp", one("n3", ("terminal", {"command": "find Source -name '*.cpp' | xargs wc -l | awk '{print $2}' | sort", "workdir": str(self.r)})))       # a list of names is no reading
        for i, calls in enumerate(([("read_file", {"path": str(self.r / "Source/Game" / f)}) for f in ("Hero.cpp", "Lamp.h", "Lamp.cpp")],
                                   [("terminal", {"command": "cd Source/Game && sed -n 1,80p Hero.cpp && tail -n 20 Lamp.*", "workdir": str(self.r)})],
                                   [("terminal", {"command": "for f in Hero.cpp Lamp.h Lamp.cpp; do cat Source/Game/$f; done", "workdir": str(self.r)})],
                                   [("execute_code", {"code": "for f in ('Hero.cpp','Lamp.h','Lamp.cpp'):\n    print(open('Source/Game/'+f).read())"})],
                                   [("terminal", {"command": 'for f in Source/*/*.cpp Source/Game/*.h; do echo "--- $f"; cat "$f"; done', "workdir": str(self.r)})],
                                   [("terminal", {"command": "find . -name '*.h' -o -name '*.cpp' | while read f; do cat \"$f\"; done", "workdir": str(self.r)})],
                                   [("terminal", {"command": "git ls-files | xargs cat", "workdir": str(self.r)})],                              # not known which: silent
                                   [("delegate_task", {"goal": "read the code"})])):
            self.assertEqual(one("y%d" % i, *calls), "", calls)

    def test_what_was_opened_before_this_process_counts(self):
        plan = "## 단계\n1. `Source/Game/Hero.cpp`를 수정한다."
        call = {"role": "assistant", "tool_calls": [{"id": "1", "function": {"name": "read_file", "arguments": json.dumps({"path": str(self.r / "Source/Game/Hero.cpp")})}}]}
        self.turn("old", history=[{"role": "user", "content": "x"}, call])
        self.assertEqual(self.answer("old", plan), "")
        self.turn("cut", history=[{"role": "user", "content": "[CONTEXT COMPACTION] earlier turns"}])
        self.assertEqual(self.answer("cut", plan), "")
        self.turn("new", history=[{"role": "user", "content": "x"}])
        self.assertIn("Hero.cpp", self.answer("new", plan))

    def test_whole_structure_answers_say_how_many_of_the_largest_files_were_opened(self):
        for i in range(40):
            self.write("Source/Game/Part%02d.cpp" % i, "// %d\n" % i + "int x;\n" * (50 + i))
        self.write("Plugins/Bought/Bought.uplugin", '{"FileVersion": 3, "MarketplaceURL": "com.epicgames.launcher://ue/marketplace/product/1"}')
        self.write("Plugins/Bought/Source/Big.cpp", "int y;\n" * 900)
        self.save("parts")
        for text in self.both(lambda: (self.turn("w" + self.ctx.cfg["lang"]), self.use("w" + self.ctx.cfg["lang"], "read_file", path=str(self.r / "Source/Game/Part39.cpp")),
                                       self.answer("w" + self.ctx.cfg["lang"], "## 문제\n- 모듈 경계가 흐리다."))[-1]):
            self.assertIn("10", text)
            self.assertIn("Part38.cpp", text)
            self.assertNotIn("Part39.cpp", text)
            self.assertNotIn("Big.cpp", text)

    def test_an_answer_about_the_structure_without_any_code_read_says_so(self):
        for i in range(12):
            self.write("Source/Game/Part%02d.cpp" % i, "// %d\n" % i + "int x;\n" * (50 + i))
        self.save("parts")
        plan = "## 문제\n- 모듈 경계가 흐리다."

        def ask(sid, *calls):
            self.turn(sid)
            for tool, args in calls:
                self.use(sid, tool, **args)
            return self.answer(sid, plan)

        say = {"ko": "하나도 열지 않았다", "en": "No source file was opened"}
        for lang in say:
            self.ctx.cfg = {"lang": lang}
            looked = (("repo_map", {}), ("search_files", {"pattern": "Tick", "path": str(self.r)}), ("read_file", {"path": str(self.r / "README.md")}))
            text = ask("n1" + lang, *looked)
            self.assertIn(say[lang], text)
            self.assertNotIn("Part11.cpp", text)                     # one line about it, not two
            self.assertNotIn(say[lang], ask("n2" + lang, *looked, ("read_file", {"path": str(self.r / "Source/Game/Part01.cpp")})))
            self.assertNotIn(say[lang], ask("n3" + lang, ("delegate_task", {"goal": "read the code"})))

    def test_ordinary_answers_get_nothing(self):
        claim = "- `AHero`는 참조 0건입니다.\n- `Source/Game/Hero.cpp`를 수정한다."
        self.turn("o1", "AHero가 뭐 하는 클래스야?")
        self.assertEqual(self.answer("o1", claim), "")
        self.turn("o2")                                              # the model did the work in the same turn
        self.use("o2", "write_file", path=str(self.r / "Source/Game/Lamp.h"), content="x")
        self.assertEqual(self.answer("o2", claim), "")
        self.ctx.cfg = {"lang": "ko", "answer_check": "off"}
        self.turn("o3")
        self.assertEqual(self.answer("o3", claim), "")
        self.ctx.cfg = {"lang": "ko"}
        self.use("o4", "read_file", path=str(self.r / "Source/Game/Lamp.cpp"))
        self.turn("o4")
        for fine in ("- `GetNetMode`는 사용되지 않습니다.", "- `ALamp`는 `AHero`를 참조하지 않습니다.", "- `AHero`는 `BP_Hero`에서 쓰인다.", "- `AHero`는 삭제하지 않는다.",
                     "- AHero에서 사용하지 않는 include가 0건이다.", "- AHero를 삭제하면 에셋이 깨진다.",
                     "- 범위 밖: AHero 분해, Cast 제거, GetAllActors 교체", "- `ALamp2`를 삭제하고 `AHero`를 옮긴다.", "- Delete ALamp2 and rename AHero.",
                     "- 빌드 + 삭제 클래스 grep 0건 + AHero 에디터 로드 확인", "- AHero는 IsDead일 때 OnDeath를 부른다.", "### AHero 제거하지 않음\n- `AHero`: 유지",
                     "### [문제 4] 유지할 코드와 죽은 코드가 섞여 있다\n- `AHero`: 근거", "### ALamp2 제거\n- `AHero`가 그 일을 맡는다."):
            self.assertEqual(self.answer("o4", "## 계획\n" + fine), "", fine)

    def test_no_time_for_the_assets_is_said(self):
        ai, dt = self.dk._m("assetindex"), self.dk._m("deltypes")
        real, warm = ai.Index.update, dt.warm
        ai.Index.update = lambda s, paths, deadline, *a, **k: real(s, paths, 0, *a, **k)
        dt.warm = lambda *a, **k: False
        self.addCleanup(setattr, ai.Index, "update", real)
        self.addCleanup(setattr, dt, "warm", warm)
        self.turn("late")
        text = self.answer("late", "## 계획\n- `AHero`는 참조 0건입니다.")
        self.assertIn("에셋 확인 안 끝남", text)
        self.assertIn('"targets": ["AHero"]', text)

    # ---- plan_check
    def plan(self, facts="", change="점프 높이를 바꾼다", check="python build.py", harm="PIE에서 점프 높이가 200인지 본다"):
        plan, config = self.dk._m("plan"), self.dk._m("config")
        repo = self.dk._repo_of(str(self.r))
        path = plan.new(repo, config.load(repo), "jump")
        src = path.read_text(encoding="utf-8")
        src = re.sub(r"- <사실 한 줄과 근거>", lambda m: facts or "- 점프는 `Source/Game/Hero.cpp`에 있다", src)
        src = re.sub(r"### S1\. .*?(?=\n## 6)", lambda m: "### S1. 점프\n- 파일: `Source/Game/Hero.cpp`\n- 바꾸는 것: %s\n- 확인: %s\n%s- 충족하는 기준: C1\n" % (
            change, check, "" if harm is None else "- 피해 확인: %s\n" % harm), src, flags=re.S)
        path.write_text(src, encoding="utf-8")
        return repo, config.load(repo), path

    def told(self, opened=None, **k):
        repo, cfg, path = self.plan(**k)
        res = self.dk._m("plan").check(repo, cfg, path, opened)
        return {k: "\n".join(res.get(k) or []) for k in ("problems", "warnings", "notes")}

    def test_plan_check_wants_a_record_for_unused(self):
        said = "- `AHero`는 참조 0건이다"
        res = self.told(facts=said)
        self.assertIn("찾아본 기록이 없다", res["problems"])
        self.assertIn('"targets": ["AHero"]', res["problems"])
        self.assertIn("BP_Hero.uasset", res["warnings"])
        refs, repo = self.dk._m("refs"), self.dk._repo_of(str(self.r))
        refs.symbol_refs(repo, self.dk._load_cfg(repo), "AHero")
        self.assertNotIn("찾아본 기록이 없다", self.told(facts=said)["problems"])
        later = time.time() + 60
        os.utime(self.write("Source/Game/Hero.h", self.HERO + "// more\n"), (later, later))
        self.assertIn("파일이 바뀌었다", self.told(facts=said)["problems"])
        scoped = self.told(facts="- `ALamp`는 C++에서 사용되지 않는다")
        self.assertNotIn("기록이 없다", scoped["problems"])

    def test_several_quotes_on_one_line_are_read_one_by_one(self):
        self.write("Source/Game/Tick.js", "const a = 1;\nconst s = `hi ${name}, bye`;\nconst t = ``;\n")
        self.save("js")
        jump, include = "`Source/Game/Hero.cpp:2 >> void AHero::Jump() {}`", "`Source/Game/Hero.cpp:1 >> #include \"Hero.h\"`"
        lamp = "`Source/Game/Lamp.h:3 >> class GAME_API ALamp : public AActor`"
        lamp_h = "Source/Game/Lamp.h:3 >> class GAME_API ALamp"
        jump = "`Source/Game/Lamp.h:6 >> void Glow();`"
        for line in ("- 점프와 헤더: %s 와 %s" % (jump, include), "- %s, %s" % (include, jump), "- %s 및 %s, %s" % (jump, include, lamp), "- Two: %s and %s." % (jump, include),
                     "- %s 와 Source/Game/Lamp.h:6 >> void Glow();" % lamp_h, "- **Source/Game/Lamp.h:3** >> `class GAME_API ALamp` 와 `Source/Game/Lamp.h:6` >> `void Glow();`",
                     "- `Source/Game/Tick.js:2 >> const s = `hi ${name}, bye`;`", "- ``Source/Game/Tick.js:2 >> const s = `hi ${name}, bye`;`` 와 %s" % jump,
                     "- %s (Source/Game/Hero.cpp:2에서도 쓴다)" % jump, "- `Source/Game/Lamp.h:3 >> class GAME_API ALamp ... AActor` 와 %s" % jump):
            self.assertNotIn("인용", self.told(facts=line)["problems"], line)
        for line, n in (("- %s 와 `Source/Game/Lamp.h:6 >> void Shine();`" % include, 1), ("- `Source/Game/Lamp.h:6 >> void Shine();` 와 %s" % include, 1),
                        ("- `Source/Game/Lamp.h:6 >> void Shine();` 와 `Source/Game/Hero.cpp:1 >> #include \"Lamp.h\"`", 2), ("- %s 와 Source/Game/Lamp.h:6 >> void Shine();" % lamp_h, 1),
                        ("- `Source/Game/Lamp.h:6 >> void Glow()` 와 `Source/Game/Gone.h:6 >> void Glow();`", 1), ("- `Source/Game/Lamp.h:6`", 1), ("- `Source/Game/Lamp.h:6 >> void` 와 %s" % include, 1)):
            self.assertEqual(self.told(facts=line)["problems"].count("번째 줄의 인용"), n, line)
        cite = self.dk._m("cite")
        t0 = time.monotonic()
        for text in ("`a.cpp:3 >> x` " * 5000, "a.cpp:3 >> " * 5000, "`" * 50000 + "a.cpp:3 >> `", "a.cpp:3 >> " + "`" * 50000, "a.cpp:1\n" * 9000):
            cite.cites(text)
        self.assertLess(time.monotonic() - t0, 3)

    def test_a_bug_that_rests_on_the_engine_is_checked_in_its_source(self):
        for text, say in zip(self.both(lambda: (self.dk.on_pre_llm_call(session_id="e" + self.ctx.cfg["lang"], turn_id="e", user_message=self.ASK) or {}).get("context") or ""),
                             ("설치된 소스에서 그 함수를 열어", "open that function in the installed source")):
            self.assertIn(say, text)
        for name, say in (("SKILL.md", "설치된 소스에서 그 함수를 열어"), ("SKILL.en.md", "open that function in the installed source")):
            self.assertIn(say, (PLUGINS.parent / "skills" / "dev-plan" / name).read_text(encoding="utf-8"))
        engine = self.box / "Epic Games" / "UE_5.8" / "Engine" / "Source" / "Runtime" / "AssetManager.cpp"      # and such a quote is accepted
        engine.parent.mkdir(parents=True)
        engine.write_text("// engine\nUAssetManager* UAssetManager::GetIfValid()\n{\n    return nullptr;\n}\n", encoding="utf-8")
        here = engine.drive == Path.cwd().drive                            # on Windows a path without its drive means the current one
        rooted = engine.as_posix()[len(engine.drive):] if here else engine.as_posix()      # "/…/Epic Games/…", as on Linux and macOS
        for path in (str(engine), engine.as_posix(), rooted):
            self.assertNotIn("인용", self.told(facts="- 없으면 null이다: `%s:2 >> UAssetManager* UAssetManager::GetIfValid()`" % path)["problems"])
            self.assertIn("인용", self.told(facts="- 없으면 null이다: `%s:2 >> UAssetManager* UAssetManager::GetIfGone()`" % path)["problems"])
        for i, path in enumerate((engine.as_posix(), rooted)):
            self.assertNotIn("AssetManager", self.answer("eng%d" % i, "- 버그: `UAssetManager::GetIfValid`는 null을 돌려준다 (%s:4)." % path))
        cite = self.dk._m("cite")
        for text, found in (("`/opt/Epic Games/a.cpp:3 >> int x;`", ["/opt/Epic Games/a.cpp"]), ("- /Users/Shared/Epic Games/a.cpp:3 >> int x;", ["/Users/Shared/Epic Games/a.cpp"]),
                            ("- /Game/BP_Hero 와 Source/Game/Lamp.h:6 >> void Glow();", ["Source/Game/Lamp.h"]), ("- `/Game/BP_Hero`, `Source/Game/Lamp.h:6 >> void Glow();`", ["Source/Game/Lamp.h"]),
                            ("`x` / Source/Game/Lamp.h:6 >> void Glow();", ["Source/Game/Lamp.h"])):
            self.assertEqual([c.path for c in cite.cites(text)], found, text)
        t0 = time.monotonic()
        for text in ("/home/ " * 5000, "`/a b " * 5000, "/tmp/a b.c " * 3000):
            cite.cites(text)
        self.assertLess(time.monotonic() - t0, 3)

    def test_several_names_in_one_call_leave_a_record_each(self):
        self.dk._symbol_refs({"targets": ["AHero", "ALamp"], "repo": str(self.r)}, session_id="m")
        refs, repo = self.dk._m("refs"), self.dk._repo_of(str(self.r))
        for name in ("AHero", "ALamp"):
            self.assertIsNotNone(refs.record(repo, "refs", name), name)

    def test_plan_check_on_searches_harm_and_unopened_files(self):
        res = self.told(change="에셋에서 `AHero`를 검색해 0건이면 삭제를 진행한다", harm=None)
        self.assertIn("0건이면 진행", res["notes"])
        self.assertIn("피해 확인", res["warnings"])
        for text in ("problems",):
            self.assertNotIn("피해 확인", res[text])
        fine = self.told(change="있는 게 확실한 이름 하나로 먼저 검색해 보고, `AHero`를 검색해 0건이면 진행한다")
        self.assertNotIn("0건이면 진행", fine["notes"])
        self.assertNotIn("피해 확인", fine["warnings"])
        self.assertNotIn("피해 확인", self.told(harm="해당 없음")["warnings"])
        claims = self.dk._m("claims")
        opened = claims.Opened()
        self.assertIn("열어 보지 않은 것 1개", self.told(opened)["notes"])
        opened.call("read_file", {"path": "Source/Game/Hero.cpp"}, str(self.r))
        self.assertNotIn("열어 보지 않은", self.told(opened)["notes"])

    def test_the_plan_request_says_how_to_check_harm_and_searches(self):
        for want, lang in (("피해가 사라졌는지", "ko"), ("harm is gone", "en")):
            self.ctx.cfg = {"lang": lang}
            text = (self.dk.on_pre_llm_call(session_id="h" + lang, turn_id="h" + lang, user_message=self.ASK) or {}).get("context") or ""
            self.assertIn(want, text)
        self.ctx.cfg = {"lang": "ko"}

    def test_long_answers_stay_fast(self):
        claims = self.dk._m("claims")
        t0 = time.monotonic()
        for text in ("- `AHero`는 " * 20000, "a" * 200000, "참조 " * 60000, "| a.cpp " * 20000 + "수정", "if " * 40000 + "삭제", "(" * 50000 + "0건", "+" * 50000, "-" * 50000, "./" * 30000, "A::" * 20000, "- a.cpp\n" * 9000,
                     "줄 (" * 15000 + "삭제 ", "AHero " * 10000 + "삭제 ", "`" * 50000 + "삭제 ", "- 삭제:\n" * 9000, "삭제할 파일:\n- a.cpp\n" * 4000, "삭제할 " + "파일 " * 20000 + ":\n- a.cpp", "삭제할 파일" + " " * 50000 + ":\n- a.cpp"):
            claims.claimed(text)
            claims.to_change(text)
            claims.Opened().call("execute_code", {"code": "open(" + text}, str(self.r))
        self.assertLess(time.monotonic() - t0, 5)


class TestNamesOfFiles(_Game):
    """A header or a script asked for by its name: no name in the code, but lines include or import it."""
    LANGS = {      # language: (files, names something uses, names nothing uses)
        "ts": ({"src/lib/used.ts": "export default () => 1;\n", "src/lib/dead.ts": "export default () => 1;\n", "src/alias.ts": "export default 3;\n",
                "src/react.ts": "export default 3;\n", "src/lib/same.ts": "export default 1;\n", "src/ui/same.ts": "export default 2;\n",
                "src/ui/index.ts": "export * from './same';\n",
                "src/app.ts": "import u from './lib/used';\nimport x from '@/alias';\nimport React from 'react';\nimport * as ui from './ui';\n// import d from './lib/dead';\n"
                              "const index = 2;\nconsole.log(u, x, React, ui, index, 'dead');\n"},
               {"used": 1, "alias": 1, "src/ui/same.ts": 1, "index": 1, "src/ui/index.ts": 1}, ("dead", "react", "src/lib/same.ts")),
        "py": ({"tools/used.py": "A = 1\n", "tools/dead.py": "B = 1\n", "tools/__init__.py": "", "other/__init__.py": "", "other/used.py": "C = 1\n",
                "main.py": "from tools.used import A\nprint(A)\n"}, {"tools/used.py": 1}, ("dead", "other/used.py")),
        "cs": ({"Game/Used.cs": "namespace G {\n    public class Helper { }\n}\n", "Game/Dead.cs": "namespace G {\n    public class Unused { }\n}\n",
                "Game/Main.cs": "using G;\nnamespace M {\n    class P { Helper h; }\n}\n"}, {"Used": 0, "Game/Used.cs": 0}, ("Dead", "Game/Dead.cs")),
        "go": ({"go.mod": "module x\n", "items/used.go": "package items\n\nfunc Fire() int { return 1 }\n", "items/dead.go": "package items\n\nfunc Rest() int { return 1 }\n",
                "items/b.go": "package items\n\nfunc Gain() int { return Fire() }\n", "main.go": "package main\n\nimport \"x/items\"\n\nfunc main() { items.Gain() }\n"},
               {"used": 0, "items/b.go": 0}, ("dead",)),
        "kt": ({"a/Used.kt": "package a\nfun fire() = 1\n", "a/Dead.kt": "package a\nfun rest() = 1\n", "a/M.kt": "package a\nfun main() { fire() }\n"}, {"Used": 0}, ("Dead",)),
        "gd": ({"project.godot": "", "used.gd": "extends Node\nvar a = 1\n", "dead.gd": "extends Node\nvar b = 1\n",
                "main.gd": "extends Node\nconst U = preload(\"res://used.gd\")\n"}, {"used": 1, "used.gd": 1}, ("dead",)),
        "rs": ({"Cargo.toml": "[package]\nname = 'x'\n", "src/used.rs": "pub const A: i32 = 1;\n", "src/dead.rs": "pub const B: i32 = 1;\n",
                "src/main.rs": "mod used;\nfn main() { println!(\"{}\", used::A); }\n"}, {"used": 1}, ("dead",)),
        "lua": ({"game/used.lua": "return {}\n", "game/dead.lua": "return {}\n", "main.lua": "local u = require(\"game.used\")\n-- require(\"game.dead\")\n"},
                {"used": 1, "game/used.lua": 1}, ("dead",)),
        "rb": ({"lib/used.rb": "X = 1\n", "lib/dead.rb": "Y = 1\n", "main.rb": "require_relative 'lib/used'\n"}, {"used": 1}, ("dead",)),
        "php": ({"inc/used.php": "<?php $a = 1;\n", "inc/dead.php": "<?php $b = 1;\n", "main.php": "<?php\nrequire_once __DIR__ . '/inc/used.php';\n"}, {"used": 1}, ("dead",)),
        "dart": ({"lib/used.dart": "int one() => 1;\n", "lib/dead.dart": "int two() => 2;\n", "lib/main.dart": "import 'used.dart';\n"}, {"used": 1}, ("dead",)),
        "sh": ({"tools/used.sh": "X=1\n", "tools/dead.sh": "Y=1\n", "run.sh": "source \"$HERE/tools/used.sh\"\necho \"dead\"\n"}, {"used": 1}, ("dead",)),
    }

    def ask(self, *names, **k):
        args = {"target": names[0]} if len(names) == 1 else {"targets": list(names)}
        return json.loads(self.dk._symbol_refs(dict(args, repo=str(self.r), **k)))

    def said(self, name, text):
        """(the row of a name in the answer for several, its conclusion: "used", "none", "named" or "unsure")"""
        row = next(x for x in text.splitlines() if x.startswith("- " + name))
        ends = {"used": "결론: 참조 있음|Conclusion: referenced", "none": "결론: 참조 없음|Conclusion: no references",
                "named": "결론: 쓰는 곳은 없고|Conclusion: nothing uses", "unsure": "결론: 찾지 못했지만|Conclusion: nothing found"}
        got = [k for k, rx in ends.items() for x in text.splitlines() if re.match(rx, x) and re.search(r"[:,] %s(?=[,.]|$)" % re.escape(name), x)]
        self.assertEqual(len(got), 1, text)
        return row, got[0]

    def headers(self):
        self.write("Source/Game/Tags.h", "#pragma once\n#define TAG_A 1\n")
        self.write("Source/Game/Marks.h", "#pragma once\n#define MARK_A 1\n")
        self.write("Source/Game/Marks.cpp", '#include "Marks.h"\n')
        self.write("Source/Game/Lost.h", "#pragma once\n#define LOST_A 1\n")
        self.write("Source/Game/Hero.cpp", '\ufeff#include "Hero.h"\n#include"Tags.h"\n// #include "Lost.h"\nvoid AHero::Jump() { int Lost = 1; }\n')
        self.save("headers")

    def test_a_header_asked_for_by_name_says_who_includes_it(self):
        self.headers()
        for out in self.both(lambda: self.ask("Tags", "Lost", "Marks", "Hero", "Nowhere", "Tags.h", "Source/Game/Tags.h")["text"]):
            for name in ("Tags", "Tags.h", "Source/Game/Tags.h"):
                row, end = self.said(name, out)
                self.assertRegex(row, r"1곳, 그중 include·import 1곳 \(Source/Game/Hero\.cpp\)|1 uses outside, 1 of them includes or imports \(Source/Game/Hero\.cpp\)")
                self.assertEqual(end, "used")
            self.assertRegex(self.said("Tags", out)[0], r"파일 이름이다: Source/Game/Tags\.h|the name of a file: Source/Game/Tags\.h")
            for name in ("Lost", "Marks", "Nowhere"):            # Marks.cpp belongs to Marks.h; a comment and a variable are no include
                self.assertEqual(self.said(name, out)[1], "none", name)
            self.assertRegex(out, "AHero \\((?:Hero로 물음|asked as Hero)\\)")                 # still the class
        for out in self.both(lambda: self.ask("Tags")["text"]):
            self.assertRegex(out, r"심볼이 아니라 파일 이름이다: Source/Game/Tags\.h|no symbol but the name of a file: Source/Game/Tags\.h")
            self.assertIn("Source/Game/Hero.cpp:2 [include] Tags >> #include\"Tags.h\"", out)
        self.assertRegex(self.ask("Source/Game/Lost.h")["text"], "결론: Lost.h 참조 없음")
        self.write("Source/Game.Target.cs", "public class GameTarget : TargetRules\n{\n    public GameTarget(TargetInfo Target) : base(Target) { }\n}\n")
        self.save("target")
        self.assertRegex(self.ask("Game.Target")["text"], r"파일 이름이다: Source/Game\.Target\.cs")
        self.assertRegex(self.said("Game.Target", self.ask("Game.Target", "Tags")["text"])[0], r"파일 이름이다: Source/Game\.Target\.cs")
        self.assertRegex(self.ask("Source/Game/Marks.h")["text"], r"Marks\.cpp:1 \[include\]")     # the header alone: its .cpp needs it
        self.assertIn("Gone.h", self.ask("Gone.h")["error"])                                      # not a search for "h"

    def test_a_header_counts_its_class_although_the_constructor_is_in_the_source_file(self):
        self.write("Source/Game/Public/Lamp.h", "#pragma once\nUCLASS()\nclass GAME_API ULamp : public UObject\n{\npublic:\n    ULamp();\n};\n")
        self.write("Source/Game/Private/Lamp.cpp", '#include "Lamp.h"\nULamp::ULamp()\n{\n}\n')
        self.write("Source/Game/Private/Hall.cpp", "void Light(class ULamp* L)\n{\n    L->AddToRoot();\n}\n")
        self.write("Content/BP_Lamp.uasset", _package(["/Script/Game", "Lamp", "/Script/Game.Lamp"]))
        self.save("lamp")
        for name in ("Source/Game/Public/Lamp.h", "Source/Game/Public"):
            for out in self.both(lambda: self.ask(name)["text"]):
                self.assertIn("ULamp", out.split("Private/", 1)[0])
                self.assertIn("Private/Hall.cpp:1 [code] ULamp", out)
                self.assertIn("Content/BP_Lamp.uasset", out)
            self.assertRegex(self.said(name, self.ask(name, "FItemRow")["text"])[0], "안의 정의 1개.*에셋 2개")

    def test_every_name_of_a_large_folder_is_looked_for(self):
        for i in range(90):
            self.write("Source/Game/Old/Thing%02d.h" % i, "#pragma once\nclass GAME_API UThing%02d : public UObject\n{\n};\n" % i)
        self.write("Source/Game/Uses.cpp", "void Light(class UThing89* L)\n{\n    L->AddToRoot();\n}\n")
        self.write("Content/BP_Last.uasset", _package(["/Script/Game", "Thing88", "/Script/Game.Thing88"]))
        self.save("many")
        out = self.ask("Source/Game/Old")["text"]
        self.assertIn("Uses.cpp:1 [code] UThing89", out)
        self.assertIn("BP_Last.uasset", out)
        self.assertIn("위 목록이 전부다", out)
        (self.r / "Content/BP_Last.uasset").unlink()
        refs, most = self.dk._m("refs"), self.dk._m("refs").MAX_NAMES
        try:
            refs.MAX_NAMES = 50
            for out in self.both(lambda: self.ask("Source/Game/Old", "FItemRow")["text"]):
                self.assertEqual(self.said("Source/Game/Old", out)[1], "unsure")
                self.assertRegex(out, "이름 90개 가운데 50개만|holds 90 names, and only 50")
        finally:
            refs.MAX_NAMES = most

    def test_a_file_that_is_only_named_alike_is_no_use(self):
        self.write("Source/Game/Room.h", "#pragma once\nclass FRoom {};\nvoid Knock();\n")
        self.write("Source/Game/KnockSound.h", "#pragma once\nclass FSound {};\n")
        self.write("Tools/Plain.cs", "public class Plain { }\n")
        self.write("Tools/Plain.cs.meta", "guid: 1\n")
        self.save("alike")
        for out in self.both(lambda: self.ask("Knock", "Plain", "FItemRow")["text"]):
            row, end = self.said("Knock", out)
            self.assertIn("Source/Game/KnockSound.h", row)
            self.assertEqual(end, "named")
            self.assertEqual(self.said("Plain", out)[1], "none")               # its own file, and the .meta beside it
        for out in self.both(lambda: self.ask("Knock")["text"]):
            self.assertRegex(out, "결론: Knock를 쓰는 곳은 없다|Conclusion: nothing uses Knock")

    def test_the_same_holds_in_languages_that_import_files_or_names(self):
        first = self.r
        for lang, (files, used, dead) in self.LANGS.items():
            self.r = first.parent / lang
            for rel, text in files.items():
                self.write(rel, text)
            _git(self.r, "init", "-b", "main")
            for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("core.autocrlf", "false")):
                _git(self.r, "config", k, v)
            self.save(lang)
            out = self.ask(*used, *dead)["text"]
            for name in (*used, *dead):
                with self.subTest(lang=lang, name=name):
                    row, end = self.said(name, out)
                    self.assertEqual(end, "used" if name in used else "none", out)
                    if used.get(name):
                        self.assertIn("include·import %d곳" % used[name], row)
                    one = self.ask(name)["text"]
                    self.assertRegex(one, "참조 있음" if name in used else "참조 없음")
                    cut = json.loads(self.dk._code_impact({"remove": [name], "repo": str(self.r)}))["text"]
                    (self.assertNotIn if name in used else self.assertIn)("목록 밖에서 쓰는 코드: 없음", cut)
        self.r = first

    def test_a_file_without_readable_names_is_not_called_unused(self):
        self.write("Tools/Odd.cs", "// nothing here\n")
        self.save("odd")
        for out in self.both(lambda: self.ask("Tools/Odd.cs", "FItemRow")["text"]):
            self.assertEqual(self.said("Tools/Odd.cs", out)[1], "unsure")

    def test_the_map_is_of_the_last_commit_but_the_answer_of_the_files_as_they_are(self):
        self.headers()
        self.write("Source/Game/Hero.cpp", '#include "Hero.h"\n#include "Lost.h"\nvoid AHero::Jump() {}\n')      # not committed
        out = self.ask("Tags", "Lost")["text"]
        self.assertEqual([self.said(n, out)[1] for n in ("Tags", "Lost")], ["none", "used"])

    def test_a_settings_file_is_not_counted_as_an_asset(self):
        self.write("Config/DefaultGame.ini", "[/Script/Game.Hero]\nSpeed=3\n[/Script/Game.ItemRow]\nN=1\n")
        self.save("settings")
        for out in self.both(lambda: self.ask("AHero", "FItemRow")["text"]):
            hero, item = self.said("AHero", out)[0], self.said("FItemRow", out)[0]
            self.assertRegex(hero, r"에셋 2개.*설정·데이터 파일 1개: Config/DefaultGame\.ini|2 assets.*1 settings or data files: Config/DefaultGame\.ini")
            self.assertRegex(item, r"에셋 0개.*설정·데이터 파일 1개: Config/DefaultGame\.ini|0 assets.*1 settings or data files: Config/DefaultGame\.ini")
            self.assertEqual(self.said("FItemRow", out)[1], "used")
        for out in self.both(lambda: self.ask("AHero")["text"]):
            self.assertRegex(out.splitlines()[0], "에셋 2개|2 assets")
        self.assertRegex(json.loads(self.dk._code_impact({"remove": ["AHero"], "repo": str(self.r)}))["text"], r"지울 타입을 쓰는 에셋 2개[\s\S]*설정·데이터·문서 파일 1개.*DefaultGame\.ini")

    def test_a_file_that_is_no_code_is_looked_for_by_its_name(self):
        self.write("Config/DefaultGame.ini", "[/Script/Game.Hero]\nSpeed=3\n")
        self.write("Data/Prices.json", "{}\n")
        self.write("Source/Game/Shop.cpp", 'const TCHAR* Path = TEXT("Data/Prices.json");\n')
        self.write("Content/BP_Shop.uasset", _package(["/Script/Engine", "/Game/BP_Hero", "BP_Hero_C"]))
        self.write("Content/BP_Wall.uasset", _package(["/Script/Engine", "/Game/BP_HeroRed", "BP_HeroRed_C"]))
        self.save("data")
        for out in self.both(lambda: self.ask("Config/DefaultGame.ini", "Data/Prices.json", "Content/BP_Hero.uasset", "AHero")["text"]):
            self.assertEqual([self.said(n, out)[1] for n in ("Config/DefaultGame.ini", "Data/Prices.json", "Content/BP_Hero.uasset")], ["unsure", "used", "used"])
            self.assertIn("Source/Game/Shop.cpp", self.said("Data/Prices.json", out)[0])
            self.assertRegex(self.said("Content/BP_Hero.uasset", out)[0], r"(?:에셋 1개|1 assets) \(Content/BP_Shop\.uasset\)")     # not the one with BP_HeroRed
        self.assertIn("Shop.cpp:1 [text] Prices", self.ask("Data/Prices.json")["text"])
        self.assertRegex(self.ask("Config/DefaultGame.ini")["text"], "단정하지 않는다")

    def test_code_impact_takes_the_name_of_a_file(self):
        self.headers()
        for out in self.both(lambda: json.loads(self.dk._code_impact({"target": "Tags", "repo": str(self.r)}))["text"]):
            self.assertRegex(out, r"파일 이름이다: Source/Game/Tags\.h|the name of a file: Source/Game/Tags\.h")
            self.assertIn("Source/Game/Hero.cpp:2 → Source/Game/Tags.h", out)
        for out in self.both(lambda: json.loads(self.dk._code_impact({"remove": ["Tags", "Marks"], "repo": str(self.r)}))["text"]):
            self.assertIn("Source/Game/Marks.cpp, Source/Game/Marks.h", out)
            self.assertIn("Source/Game/Hero.cpp:2", out)


class TestOrderOfRemovals(_Game):
    """Removing several files: which steps a build would stop at, what outside still uses them, and an order that works."""
    H = "#pragma once\n%sclass GAME_API %s\n{\n    void Use();\n};\n"

    def setUp(self):
        super().setUp()
        for name, head, body in (("Key", "", ""), ("Lock", "", '#include"Latch.h"\n'), ("Latch", "", '  #  include "Lock.h"\n'),      # Lock and Latch use each other
                                 ("Door", '#include "Key.h"\n', '#include "Lock.h"\n// #include "Item.h"\n')):                       # Door uses all of them
            self.write("Source/Game/Old/%s.h" % name, self.H % (head, "F" + name))
            self.write("Source/Game/Old/%s.cpp" % name, '#include "%s.h"\n%svoid F%s::Use() {}\n' % (name, body, name))
        self.save("old doors")
        self.repo = self.dk._repo_of(str(self.r))
        self.dorder, self.plan = self.dk._m("delorder"), self.dk._m("plan")

    def told(self, *steps, lang="ko"):
        """What plan_check says of the order. steps: (files, change, check[, title])"""
        cfg = self.dk._load_cfg(self.repo)
        path = self.plan.new(self.repo, cfg, "prune")
        names = {"Doors": "Door.h, Door.cpp", "Locks": "Lock.h, Lock.cpp", "Latches": "Latch.h, Latch.cpp", "Keys": "Key.h, Key.cpp"}
        said = ("Files", "Change", "Check", "Harm check", "Meets") if lang == "en" else ("파일", "바꾸는 것", "확인", "피해 확인", "충족하는 기준")
        body = ""
        for i, (files, change, check, *title) in enumerate(steps, 1):
            listed = ", ".join("`Source/Game/Old/%s`" % f if "/" not in f else "`%s`" % f for f in names.get(files, files).split(", ") if f)
            body += "### S%d. %s\n- %s: %s\n- %s: %s\n- %s: %s\n- %s: -\n- %s: C1\n\n" % (i, title[0] if title else "단계", said[0], listed, said[1], change, said[2], check, said[3], said[4])
        src = path.read_text(encoding="utf-8")
        path.write_text(re.sub(r"### S1\. .*?(?=\n## 6)", lambda m: body, src, flags=re.S), encoding="utf-8")
        self.res = self.plan.check(self.repo, cfg, path)
        self.assertNotRegex("\n".join(self.res["notes"]), "Error")             # the map and the order were really worked out
        return "\n".join(p for p in self.res["problems"] if re.search("되는 순서|계획에는 없는 파일|An order that works|are not in the plan", p))

    def ask(self, *remove, **k):
        return json.loads(self.dk._code_impact(dict(k, remove=list(remove), repo=str(self.r))))

    def test_steps_that_a_build_would_stop_at_are_named_with_an_order_that_works(self):
        build = "`python build.py`"
        for out in self.both(lambda: self.told(("Keys", "파일 삭제.", build), ("Locks", "파일 삭제.", build), ("Doors, Door.cpp".replace("Doors, ", "Door.h, "), "파일 삭제.", build), ("Latches", "파일 삭제.", build))):
            self.assertRegex(out, r"S1: 1(?:개)? \(`Door\.h:2` → `Key\.h`\); S2: 3|S1: 1(?:개)? \(`Door\.h:2` → `Key\.h`\)")
            self.assertRegex(out, "S2: ")
            self.assertRegex(out, "S3: 1")                          # Latch.cpp still includes Lock.h
            self.assertNotIn("S4: ", out)
            self.assertRegex(out, re.escape("1) Door.h/.cpp → 2) Key.h/.cpp, [Latch.h/.cpp + Lock.h/.cpp]"))
        good = (("Doors", "파일 삭제.", build), ("Lock.h, Lock.cpp, Latch.h, Latch.cpp", "4개 파일 삭제(`git rm`).", build), ("Keys", "파일 삭제.", build))
        self.assertEqual(self.told(*good), "")
        self.assertEqual(self.told(("Keys", "파일 삭제.", "`git status --short`"), ("Locks", "파일 삭제.", "빌드는 S4에서 한다"), ("Doors", "파일 삭제.", "빌드하지 않는다"), ("Latches", "파일 삭제.", build)), "")
        out = self.told(("Door.h, Lock.h, Latch.h, Key.h", "헤더 삭제. 이 단계의 빌드는 실패할 수 있다.", build), ("Door.cpp, Lock.cpp, Latch.cpp, Key.cpp", "파일 삭제.", build))
        self.assertIn("S1: 4개", out)                                # headers first, their .cpp one step later

    def test_a_group_that_goes_together_may_be_larger_than_a_step(self):
        for change, n in (("파일 삭제.", 0), ("점프를 고친다", 1)):
            self.told(("Lock.h, Lock.cpp, Latch.h, Latch.cpp, Door.h, Door.cpp", change, "-"))
            self.assertEqual("\n".join(self.res["warnings"]).count("6개"), n, self.res["warnings"])

    def test_the_call_is_offered_where_a_removal_is_prepared(self):
        call = '"remove": ['
        for text in self.both(lambda: self.dk._symbol_refs({"targets": ["FKey", "FDoor"], "repo": str(self.r)})):
            self.assertIn(call, text.replace("\\", ""))
        self.assertNotIn(call, self.dk._symbol_refs({"targets": ["Use", "FDoor"], "repo": str(self.r)}).replace("\\", ""))
        for text in self.both(lambda: (self.dk.on_pre_llm_call(session_id="h" + self.ctx.cfg["lang"], turn_id="h", user_message="FKey와 FDoor 클래스를 삭제하고 싶어") or {}).get("context") or ""):
            self.assertIn('{"name": "code_impact", "arguments": {"remove": ["FKey", "FDoor"]}}', text)
        for name in ("SKILL.md", "SKILL.en.md"):
            self.assertEqual((PLUGINS.parent / "skills" / "dev-plan" / name).read_text(encoding="utf-8").count("remove=[...]"), 2, name)

    def test_a_build_later_in_the_plan_counts_too(self):
        out = self.told(("Keys", "파일 삭제.", "`git status`"), ("Source/Game/Hero.cpp", "점프를 고친다", "`python build.py`"), ("Door.h, Door.cpp, Lock.h, Lock.cpp, Latch.h, Latch.cpp", "파일 삭제.", "`python build.py`"))
        self.assertIn("S2: 1개", out)
        self.assertNotIn("S1:", out)

    def test_files_that_keep_using_a_removed_file(self):
        self.write("Source/Game/Room.cpp", '#include "Hero.h"\n#include "Old/Key.h"\n')
        self.save("room")
        for out, say in zip(self.both(lambda: self.told(("Doors", "파일 삭제.", "`python build.py`"), ("Keys", "파일 삭제.", "`python build.py`"))), ("계획에는 없는 파일 1개", "1 files keep using")):
            self.assertIn(say, out)
            self.assertIn("`Room.cpp:2` → `Key.h`", out)
            self.assertNotRegex(out, "되는 순서|order that works")
        keys = ("Keys", "파일 삭제.", "`python build.py`")
        for first in (("Source/Game/Room.cpp", "`Old/Key.h` include 제거", "`python build.py`"), ("Source/Game/Hero.cpp", "`Source/Game/Room.cpp`에서 include를 뺀다", "`git diff`")):
            self.assertEqual(self.told(("Doors", "파일 삭제.", "-"), first, keys), "", first)
            out = self.told(("Doors", "파일 삭제.", "-"), keys, first)                    # changed one step too late
            self.assertIn("S2: 1개", out)
            self.assertIn("먼저 고칠 파일: Room.cpp", out)
        mixed = ("Key.h, Key.cpp, Source/Game/Room.cpp", "`Key.h`와 `Key.cpp`를 삭제하고 `Room.cpp`의 include를 지운다", "`python build.py`")
        self.assertEqual(self.told(("Doors", "파일 삭제.", "-"), mixed), "")
        self.write("Source/Game/Room.cpp", '#include "Hero.h"\n')                        # the include is gone already, not committed yet
        self.assertEqual(self.told(("Doors", "파일 삭제.", "-"), keys), "")

    def test_how_a_step_says_that_its_files_go(self):
        data = {"defs": {"a/Key.h": [[1, "type", "FKey"]], "a/Key.cpp": [], "a/Two.h": [[1, "type", "FTwo"], [9, "type", "FThree"]]}}
        files = ["a/Key.h", "a/Key.cpp", "a/Room.cpp"]
        def gone(change, title="단계", listed=files, raw=None):
            step = {"title": title, "change": change, "files": raw or ", ".join("`%s`" % f for f in listed)}
            return sorted(self.dorder.removed_in(step, listed, data)[0])
        key = files[1:0:-1] + files[:1]
        for change in ("`Key.h`와 `Key.cpp`를 삭제하고 `Room.cpp`의 include를 지운다", "`Key.h/.cpp`를 지운다. `Room.cpp`에서 include 제거", "`Room.cpp`의 include를 정리하고 `Key.h`, `Key.cpp`를 삭제한다.",
                       "Delete `Key.h` and `Key.cpp`. Edit `Room.cpp`.", "파일 삭제. `Room.cpp`는 include만 수정", "`FKey`를 지운다. `Room.cpp`는 include를 뺀다"):
            self.assertEqual(gone(change), sorted(key), change)
        self.assertEqual(gone("include 정리", raw="`a/Key.h` (삭제), `a/Key.cpp` (삭제), `a/Room.cpp` (수정)"), sorted(key))
        for change in ("파일 3개를 모두 삭제한다.", "3개 파일 삭제(`git rm`). `FKey`는 아무도 안 쓴다.", "Delete all three files.", "파일 삭제. `Keep.h`는 에셋이 쓰므로 남긴다."):
            self.assertEqual(gone(change), sorted(files), change)
        for change in ("`Key.h`의 include를 제거한다", "주석 삭제", "`Room.cpp`에서 `Key.h` include 제거", "파일을 삭제하지 않는다", "파일 이름을 바꾼다", "Remove the include of `Key.h`", "Remove the `Key.h` include", "호출 3개 삭제", "`FKey::Use` 호출을 지운다"):
            self.assertEqual(gone(change), [], change)
        self.assertEqual(gone("`FTwo`를 지운다", listed=["a/Two.h"]), [])                 # the header holds another type
        for title in ("Key 파일 삭제", "Delete the Key files"):                            # the title counts when the text names no part
            self.assertEqual(gone("더는 쓰는 곳이 없다", title), sorted(files), title)
            self.assertEqual(gone("호출 3개를 지운다", title), [], title)
            self.assertEqual(gone("`Room.cpp`의 include를 제거한다", title), [], title)

    def test_which_checks_build(self):
        for check in ("`python ../build.py`", "빌드 통과", "`cmake --build build`", "컴파일이 된다", "`dotnet build`와 `git status`", "the build passes", "`npm test`", "`Build.bat GameEditor Win64 Development`",
                      "`git grep Key` 0건, `python build.py` 성공", "빌드가 깨지지 않는지 본다", "S3: `python build.py`", "`UnrealEditor-Cmd.exe Game.uproject -ExecCmds=\"Automation RunTests Game\"`"):
            self.assertTrue(self.dorder.builds(check, "S3"), check)
        for check in ("`git status --short`", "`git grep -n Key Source`", "`git diff Source/Game/Game.Build.cs`", "빌드하지 않는다", "빌드 없이 `git status`만 본다", "빌드는 S9에서 한 번만 한다", "no build in this step", "without building",
                      "`cat ../build.log`", "make sure that the list is right", "나중에 한꺼번에 빌드", "skip the build", "-", "", "build once in S9", "마지막에 한 번 빌드한다", "`symbol_refs`로 `FKey` 조회"):
            self.assertFalse(self.dorder.builds(check, "S3"), check)

    def test_the_whole_list_in_one_call(self):
        self.write("Source/Game/Room.cpp", '#include "Old/Key.h"\nvoid R(FKey& K) {}\nclass FDoor;\n')
        self.save("room")
        old = ["Source/Game/Old/%s%s" % (n, e) for n in ("Door", "Key", "Lock", "Latch") for e in (".h", ".cpp")]
        for given in (old, ["Source/Game/Old"], ["FDoor", "FKey", "FLock", "Latch.h/.cpp"], [str(self.r / "Source/Game/Old")], [", ".join(old)]):
            for out, order in zip(self.both(lambda: self.ask(*given)), ("지우는 순서", "Order of removal")):
                self.assertTrue(out["ok"], out)
                self.assertIn("Source/Game/Room.cpp:1 >> #include \"Old/Key.h\"", out["text"])
                self.assertIn("Source/Game/Room.cpp:3 >> class FDoor;", out["text"])
                self.assertRegex(out["text"], order + r"[^\n]*\n  1\) Door\.h/\.cpp\n  2\) Key\.h/\.cpp, \[Latch\.h/\.cpp \+ Lock\.h/\.cpp\]\n")
                self.assertRegex(out["text"], "쓰는 에셋: 없음|use the types: none")
        self.assertIn("\n    AHero: Content/BP_Hero.uasset, Content/Maps/Town.umap\n", self.ask("Source/Game/Hero.h", "Source/Game/Hero.cpp")["text"])
        claims = self.dk._m("claims")
        self.assertEqual(claims.checked(self.repo, "FKey"), "all")                        # it counts as having looked the name up
        out = self.ask("FKey", "FNoSuch")["text"]
        self.assertIn("`FKey`는 이 파일로 보고 계산했다: Source/Game/Old/Key.h, Source/Game/Old/Key.cpp", out)
        self.assertIn("FNoSuch", out)
        self.assertRegex(out, r"Old/Door\.h:2 >>")
        self.assertFalse(self.ask("FNoSuch")["ok"])
        self.assertIn("target", json.loads(self.dk._code_impact({"repo": str(self.r)}))["error"])

    def test_many_uses_outside_are_one_line_for_each_file(self):
        for n in range(3):
            self.write("Source/Game/Wall%d.cpp" % n, '#include "Old/Key.h"\n' + "void W%d(FKey& K) {}\n" % n * 12)
        self.save("walls")
        for out, say in zip(self.both(lambda: self.ask("FKey")["text"]), ("그 밖의 줄", "other lines")):
            self.assertEqual(out.count("Source/Game/Wall"), 3, out)
            self.assertIn("Wall0.cpp:1 >> #include \"Old/Key.h\" (%s: 2, 3, 4, 5, 6, 7, 8, 9 ...)" % say, out)

    def test_the_same_name_in_two_places(self):
        self.write("Source/Game/New/Key.h", self.H % ("", "FKey"))
        self.write("Source/Game/New/Shelf.cpp", '#include "Key.h"\nvoid S(FKey& K) {}\n')
        self.save("a second Key")
        self.assertIn("Old/Key.h", self.ask("FKey").get("error") or "")                   # which one is meant?
        out = self.ask("Source/Game/Old/Key.h", "Source/Game/Old/Key.cpp")["text"]
        self.assertNotIn("Shelf.cpp", out)                                                # that one uses the other Key
        self.assertRegex(out, "같은 이름의 타입이 있는 1개")
        self.assertEqual(self.told(("Doors", "파일 삭제.", "-"), ("Keys", "파일 삭제.", "`python build.py`")), "")

    def test_a_module_that_other_modules_list(self):
        self.write("Source/Core/Core.Build.cs", "public class Core : ModuleRules {}\n")
        self.write("Source/Core/Core.cpp", "// Core\n")
        self.write("Source/Game/Game.Build.cs", 'public class Game : ModuleRules {\n    // Core\n    public Game() { PublicDependencyModuleNames.Add("Core"); }\n}\n')
        self.save("a module")
        self.assertIn("Source/Game/Game.Build.cs:", self.ask("Source/Core")["text"])
        self.assertIn("`Game.Build.cs:", self.told(("Source/Core", "폴더째 삭제", "`python build.py`")))
        self.assertEqual(self.told(("Source/Game/Game.Build.cs", "의존 1줄 제거", "-"), ("Source/Core", "폴더째 삭제", "`python build.py`")), "")

    def test_languages_without_an_include_for_each_file(self):
        self.write("Assets/Key.cs", "namespace Game.Old\n{\n    public class KeyItem {}\n}\n")
        self.write("Assets/Door.cs", "namespace Game.Old\n{\n    public class DoorItem\n    {\n        KeyItem k;\n    }\n}\n")
        self.write("Assets/Shelf.cs", "using Game.Old;\npublic class Shelf { }\n")        # the namespace stays while one file of it does
        self.write("tool/a.py", "from .b import x\nfrom .c import x, y\n")
        self.write("tool/b.py", "x = 1\n")
        self.write("tool/c.py", "x = y = 1\n")
        self.save("other languages")
        key, door = ("Assets/Key.cs", "파일 삭제", "`dotnet build`"), ("Assets/Door.cs", "파일 삭제", "`dotnet build`")
        shelf = ("Assets/Shelf.cs", "using 제거", "-")
        self.assertRegex(self.told(shelf, key, door), r"S2: 1개 \(`Door\.cs:5` → `Key\.cs`\)[^\n]*1\) Door\.cs → 2\) Key\.cs")
        self.assertEqual(self.told(shelf, door, key), "")
        self.assertRegex(self.told(door, key), r"계획에는 없는 파일 1개: `Shelf\.cs:1`")
        self.assertIn("`a.py:1` → `b.py`", self.told(("tool/b.py", "파일 삭제", "`pytest`")))

    def test_long_lists_stay_fast_and_complete(self):
        n = 400
        for i in range(n):                                                               # a chain: each file uses the next one
            self.write("Source/Game/Long/C%d.h" % i, '#pragma once\n%sclass FC%d {};\n' % ('#include "C%d.h"\n' % (i + 1) if i + 1 < n else "", i))
        self.save("a chain")
        data = self.dk._m("repomap").load(self.repo, self.dk._load_cfg(self.repo))
        files = ["Source/Game/Long/C%d.h" % i for i in range(n)]
        t0 = time.monotonic()
        rounds = self.dorder.order(self.dorder.needs(self.repo, data, files), files, data)
        self.assertEqual([g for r in rounds for g in r], [(f,) for f in files])
        for text in ("삭제 " * 20000, "`a.h` " * 20000 + "삭제", "빌드 " * 20000, "(" * 40000, "고 " * 20000, "`" * 40000):
            self.dorder.removed_in({"title": "x", "change": text, "files": "`a.h`"}, ["a.h"], {"defs": {}})
            self.dorder.builds(text, "S1")
        self.assertLess(time.monotonic() - t0, 8)
        out = self.ask("Source/Game/Long")["text"]
        self.assertRegex(out, "그 밖에 340개")
        self.assertLess(len(out), 9000)


class TestSameNameProjects(unittest.TestCase):
    """unreal-autoindex: which copy is meant, and notes that stay true without the tool."""

    def setUp(self):
        self.uai = _load("uai_copies", PLUGINS / "unreal-autoindex" / "__init__.py")
        td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(td.cleanup)
        self.main, self.copy, self.other = (self.project(Path(td.name).resolve() / d, n) for d, n in (
            ("JRPGMainGame", "JRPG"), ("copy", "JRPG"), ("Latency", "Latency_Combat")))
        self.uai._catalog = lambda: [self.main, self.other]

    def project(self, folder, name):
        folder.mkdir(parents=True)
        (folder / (name + ".uproject")).write_text('{"EngineAssociation": "5.8"}', encoding="utf-8")
        return folder / (name + ".uproject")

    def pick(self, text, here=None):
        return self.uai.detect_projects(text, workspace_dir=here and here.parent, workspace_uproject=here)[0]

    def test_the_copy_of_the_working_folder_comes_first(self):
        self.assertEqual(self.pick("JRPG.uproject 구조를 분석해줘", self.copy), [self.copy])
        self.assertEqual(self.pick("JRPG 프로젝트의 UFoo 클래스 구조", self.copy), [self.copy])

    def test_a_folder_name_a_path_or_another_project_still_wins(self):
        self.assertEqual(self.pick("JRPGMainGame 의 JRPG 클래스 구조", self.copy), [self.main])
        self.assertEqual(self.pick("%s 를 봐 줘. JRPG 말이야" % self.main, self.copy), [self.main])
        self.assertEqual(self.pick("Latency_Combat 프로젝트의 UFoo 클래스", self.copy), [self.other])
        self.assertEqual(self.pick("JRPG.uproject 구조를 분석해줘"), [self.main])
        self.assertEqual(self.pick("JRPG.uproject 구조를 분석해줘", self.other), [self.main])

    def test_notes_promise_nothing_that_needs_a_tool(self):
        en = self.uai.resolve_lang() == "en"
        no_tool = "If the tool is unavailable in this session" if en else "이 대화에 없는 도구라는 오류가 나오면"
        why = "out of date" if en else "오래되어"
        for text in (self.uai._note_started(self.copy, why), self.uai._note_running({"projectName": "JRPG", "startedAt": time.time()}), self.uai._tool_guide()):
            self.assertIn(no_tool, text)
            self.assertNotIn("이어서 답할게요", text)


class TestV044Improvements(_Game):
    """Tests for v0.4.4 improvements: output caps, concurrent asset index, plan_check new/draft, hints, quicklint, delorder, claims."""

    def test_repomap_hotspots_cycles_modules_respect_limits(self):
        for i in range(35):
            self.write(f"Source/Game/File{i:02d}.h", f"class FType{i:02d} {{ int V{i:02d}; }};\n")
        self.save("many headers")
        rm = self.dk._m("repomap")
        repo = self.dk._repo_of(str(self.r))
        cfg = self.dk._load_cfg(repo)
        out_default = rm.view(repo, cfg, "hotspots")
        self.assertIn("그 밖에", out_default)
        out_small = json.loads(self.dk._repo_map({"view": "hotspots", "limit": 5, "repo": str(self.r)}))["text"]
        big_sec = out_small.split("[큰 파일")[1].split("[이력]")[0]
        rows = [ln for ln in big_sec.splitlines()[1:] if ln.strip() and "..." not in ln]
        self.assertEqual(len(rows), 5, big_sec)
        self.assertIn("그 밖에", big_sec)

    def test_tool_output_max_chars_caps_and_saves_full_output(self):
        repo = self.dk._repo_of(str(self.r))
        big = "\n".join(f"Line {i:04d}: " + ("X" * 60) for i in range(250))
        capped = self.dk._cap_tool_output(big, repo, {"tool_output_max_chars": 1000})
        self.assertLess(len(capped), 1800)
        self.assertIn("Line 0000:", capped)
        self.assertIn("Line 0249:", capped)
        self.assertIn("read_file", capped)
        m = re.search(r'"path": "([^"]+)"', capped)
        self.assertTrue(m, capped)
        self.assertEqual(Path(m.group(1)).read_text(encoding="utf-8"), big)

    def test_output_trim_text_chars_setting(self):
        repo = self.dk._repo_of(str(self.r))
        text = "".join(f"Source/Game/Hero.cpp:{i}: int x = {i};\n" for i in range(400))  # ~14,000 chars
        cfg_tight = dict(self.dk._m("config").DEFAULTS, output_trim="on", output_trim_chars=2000, output_trim_text_chars=4000)
        trimmed = self.dk._m("trim").process_output("grep -rn int Source", text, 0, repo=repo, cfg=cfg_tight)
        self.assertIsNotNone(trimmed)
        self.assertLess(len(trimmed), 6000)
        cfg_wide = dict(cfg_tight, output_trim_text_chars=20000)
        self.assertIsNone(self.dk._m("trim").process_output("grep -rn int Source", text, 0, repo=repo, cfg=cfg_wide))

    def test_code_impact_default_limit_is_35(self):
        lines = [f"void Use{i:02d}(AHero* H) {{ H->Jump(); }}" for i in range(45)]
        self.write("Source/Game/ManyUses.cpp", '#include "Hero.h"\n' + "\n".join(lines) + "\n")
        self.save("many uses")
        out = json.loads(self.dk._code_impact({"target": "AHero::Jump", "repo": str(self.r)}))["text"]
        self.assertIn("35", out)

    def test_assetindex_concurrent_warmup_no_duplicate_reads(self):
        import threading
        ai = self.dk._m("assetindex")
        repo = self.dk._repo_of(str(self.r))
        paths = []
        for i in range(20):
            rel = f"Content/BP_Conc{i:02d}.uasset"
            self.write(rel, _package([f"ConcType{i:02d}", "/Script/Game"]))
            paths.append(rel)
        self.save("concurrent assets")
        idx_file = ai.Index(repo).dir / "index.json"
        if idx_file.exists():
            idx_file.unlink()

        counts = {}
        count_lock = threading.Lock()
        orig_read = ai.read_names

        def slow_read(path, size):
            time.sleep(0.01)
            with count_lock:
                counts[path.name] = counts.get(path.name, 0) + 1
            return orig_read(path, size)

        ai.read_names = slow_read
        self.addCleanup(setattr, ai, "read_names", orig_read)

        idx_bg = ai.Index(repo)
        idx_fg = ai.Index(repo)
        t_bg = threading.Thread(target=lambda: idx_bg.update(paths, time.time() + 30.0, workers=2, daemon=True))
        t_bg.start()
        time.sleep(0.005)
        idx_fg.update(paths, time.time() + 30.0, workers=2, daemon=False)
        t_bg.join(timeout=30.0)

        self.assertEqual(len(counts), 20)
        self.assertTrue(all(v == 1 for v in counts.values()), counts)
        self.assertEqual(idx_fg.left, [])
        self.assertEqual(set(idx_fg.files) & set(paths), set(paths))

    def test_cli_index_assets_builds_header_index(self):
        cli = self.dk._m("__main__")
        for out, want in zip(self.both(lambda: cli.run_captured(["index", "assets", "--repo", str(self.r)])),
                             ("에셋 헤더 색인 완료", "Unreal asset header index ready")):
            code, text = out
            self.assertEqual(code, 0, text)
            self.assertIn(want, text)

    def test_plan_check_new_and_draft_and_asset_deletion_blocks(self):
        # action="new" creates a plan without needing a terminal command
        made = json.loads(self.dk._plan_check({"action": "new", "title": "v044-plan", "repo": str(self.r)}))
        self.assertTrue(made["ok"], made)
        self.assertTrue(Path(made["path"]).is_file())
        self.assertEqual(made["label"], "v044-plan")

        # Draft deleting AHero (used by BP_Hero.uasset) without mentioning BP_Hero or CoreRedirects -> ok=False
        draft_bad = (
            "# 삭제 초안\n"
            "## 5. 단계\n"
            "### S1. Hero 제거\n"
            "- 파일: `Source/Game/Hero.h` (삭제), `Source/Game/Hero.cpp` (삭제)\n"
            "- 바꾸는 것: `AHero` 클래스를 삭제한다.\n"
            "- 확인: `python build.py`\n"
        )
        res_bad = json.loads(self.dk._plan_check({"draft": draft_bad, "repo": str(self.r)}))
        self.assertFalse(res_bad["ok"], res_bad)
        self.assertTrue(any("BP_Hero.uasset" in p for p in res_bad["problems"]), res_bad)

        # Same draft with CoreRedirects -> not blocked by asset deletion
        res_redir = json.loads(self.dk._plan_check({"draft": draft_bad + "\nDefaultEngine.ini의 CoreRedirects에 추가.\n", "repo": str(self.r)}))
        self.assertFalse(any("BP_Hero.uasset" in p for p in res_redir["problems"]), res_redir)

        # Draft with wrong line quote -> ok=False
        draft_quote = "근거: `Source/Game/Hero.cpp:2 >> void AHero::WrongName() {}`\n"
        res_q = json.loads(self.dk._plan_check({"draft": draft_quote, "repo": str(self.r)}))
        self.assertFalse(res_q["ok"], res_q)

        # Full 8-section plan deleting Hero.h (used by BP_Hero.uasset) -> ok=False in problems
        p_path = Path(made["path"])
        p_path.write_text(
            "# 계획: hero-del\n"
            "## 1. 목표와 완료 기준\n목표: 정리\n- C1. 정리 완료\n"
            "## 2. 지금 구조\n- `Source/Game/Hero.cpp:2 >> void AHero::Jump() {}`\n"
            "## 3. 방안\n### 방안 A. 삭제\n- 바꾸는 것: 삭제\n- 장점: 단순\n- 단점: 없음\n- 위험: 낮음\n"
            "### 방안 B. 유지\n- 바꾸는 것: 유지\n- 장점: 안전\n- 단점: 남음\n- 위험: 없음\n"
            "## 4. 선택과 이유\n방안 A를 고른다.\n"
            "## 5. 단계\n### S1. Hero 제거\n"
            "- 파일: `Source/Game/Hero.h` (삭제), `Source/Game/Hero.cpp` (삭제)\n"
            "- 바꾸는 것: `AHero` 파일 삭제\n- 확인: `python build.py`\n- 피해 확인: 해당 없음\n- 충족하는 기준: C1\n"
            "## 6. 건드리지 않는 것\n- `Source/Game/Lamp.h`\n"
            "## 7. 깨질 수 있는 것과 확인 방법\n- 빌드 확인\n"
            "## 8. 모르는 것, 물어볼 것\n- 없음\n",
            encoding="utf-8",
        )
        res_full = json.loads(self.dk._plan_check({"plan": str(p_path), "repo": str(self.r)}))
        self.assertFalse(res_full["ok"], res_full)
        self.assertTrue(any("BP_Hero.uasset" in p for p in res_full["problems"]), res_full)

    def test_dev_plan_skill_forbids_full_reprint_and_prefers_plan_check_new(self):
        ko = (PLUGINS.parent / "skills" / "dev-plan" / "SKILL.md").read_text(encoding="utf-8")
        en = (PLUGINS.parent / "skills" / "dev-plan" / "SKILL.en.md").read_text(encoding="utf-8")
        self.assertIn('action="new"', ko)
        self.assertIn('action="new"', en)
        self.assertIn("전문을 채팅에 다시 복사·출력하지 않는다", ko)
        self.assertIn("Do not copy or re-print the entire plan file in chat", en)

    def test_refs_about_suppresses_plan_hints_on_implementation_prompts(self):
        refs = self.dk._m("refs")
        for msg_text in (
            "../plan.md 계획대로 끝까지 구현해줘. 구조 정리 단계도 포함.",
            "이 계획을 따라 코드 수정하고 테스트까지 진행해줘",
            "Implement the plan in fix.plan.md step by step",
            "Follow this plan and apply all code changes",
        ):
            self.assertEqual(refs.about(msg_text), {"plan": False, "structure": False, "remove": False}, msg_text)
            self.assertIsNone(refs.hint(msg_text), msg_text)
        # Planning prompt still triggers
        self.assertTrue(refs.about("이 언리얼 프로젝트의 현재 코드 구조에서 문제를 찾고, 고치는 계획을 세워줘.")["plan"])

    def test_render_many_includes_unreal_asset_header_completion_line(self):
        for text, want in zip(
            self.both(lambda: json.loads(self.dk._symbol_refs({"targets": ["AHero", "ALamp"], "repo": str(self.r)}))["text"]),
            ("에셋 헤더 검사 완료", "Asset header check complete"),
        ):
            self.assertIn(want, text)

    def test_unreal_autoindex_detects_natural_korean_code_plan_prompt_and_closest_engine(self):
        uai = _load("uai_v044_test", PLUGINS / "unreal-autoindex" / "__init__.py")
        with tempfile.TemporaryDirectory() as td:
            ue_dir = Path(td) / "JRPG"
            ue_dir.mkdir()
            up = ue_dir / "JRPG.uproject"
            up.write_text('{"EngineAssociation": "5.7"}', encoding="utf-8")
            projs, sig = uai.detect_projects(
                "이 언리얼 프로젝트의 현재 코드 구조에서 문제를 찾고, 고치는 계획을 세워줘.",
                workspace_dir=ue_dir, workspace_uproject=up,
            )
            self.assertTrue(sig)
            self.assertEqual(projs, [up])

            fake58 = Path(td) / "UE_5.8"
            (fake58 / "Engine" / "Source").mkdir(parents=True)
            fake54 = Path(td) / "UE_5.4"
            (fake54 / "Engine" / "Source").mkdir(parents=True)
            old_dir, old_inst = uai._engine_dir, uai._installed_engines
            uai._engine_dir = lambda assoc: None
            uai._installed_engines = lambda: [("5.8", fake58), ("5.4", fake54)]
            try:
                self.assertEqual(uai._closest_installed_engine("5.7"), ("5.8", fake58))
                facts = uai._facts_text(up)
                en = uai.resolve_lang() == "en"
                self.assertIn("Reference installed engine" if en else "참고용 설치 엔진", facts)
                self.assertIn("UE 5.8", facts)
                note = uai._note_unsupported(up, {"reason": "engine_not_installed", "projectEngineVersion": "5.7"})
                self.assertIn("unreal_symbol_lookup", note)
                self.assertIn("5.8", note)
                self.assertIn("If the tool is unavailable in this session" if en else "이 대화에 없는 도구라는 오류가 나오면", note)
            finally:
                uai._engine_dir, uai._installed_engines = old_dir, old_inst

    def test_trim_engine_source_grep_appends_symbol_lookup_hint(self):
        tr = self.dk._m("trim")
        repo = self.dk._repo_of(str(self.r))
        cmd = 'grep -rn "EndPlay" "C:/Program Files/Epic Games/UE_5.8/Engine/Source/Runtime/Engine"'
        for out, want in zip(self.both(lambda: tr.process_output(cmd, "Actor.h:12: virtual void EndPlay();\n", 0, repo=repo, cfg={"output_trim": "on"})),
                             ("unreal_symbol_lookup", "unreal_symbol_lookup")):
            self.assertIsNotNone(out)
            self.assertIn(want, out)
        self.assertIsNone(tr.process_output('grep -rn "EndPlay" Source/Game', "Hero.cpp:1: EndPlay();\n", 0, repo=repo, cfg={"output_trim": "on"}))

    def test_quicklint_header_non_inline_and_ue_log_checks_low_false_positives(self):
        ql = self.dk._m("quicklint")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Non-inline free function in header -> LNK2005 warning
            bad_free = d / "BadFree.h"
            bad_free.write_text("#pragma once\nint BadHelper(int x) {\n    return x + 1;\n}\n", encoding="utf-8")
            w1 = ql.check_file(bad_free, {"quicklint": "on"})
            self.assertIsNotNone(w1)
            self.assertIn("LNK2005", w1)

            # Non-inline function in named namespace -> LNK2005 warning
            bad_ns = d / "BadNs.h"
            bad_ns.write_text("namespace MyUtil {\nvoid BadNsFunc() {}\n}\n", encoding="utf-8")
            w2 = ql.check_file(bad_ns, {"quicklint": "on"})
            self.assertIsNotNone(w2)
            self.assertIn("BadNsFunc", w2)

            # Valid header patterns -> ZERO false positives
            clean_h = d / "Clean.h"
            clean_h.write_text(
                "#pragma once\n"
                "UCLASS()\n"
                "class GAME_API AHero : public AActor {\n"
                "    GENERATED_BODY()\n"
                "public:\n"
                "    void MemberMethod(int x) { Health = x; }\n"
                "    int Health;\n"
                "};\n"
                "struct FData { int X; FData() : X(0) {} };\n"
                "enum class EState : uint8 { Idle, Run };\n"
                "inline int OkInline(int x) { return x; }\n"
                "FORCEINLINE int OkForceInline(int x) { return x; }\n"
                "static int OkStatic(int x) { return x; }\n"
                "constexpr int OkConstexpr(int x) { return x; }\n"
                "template<typename T>\n"
                "T OkTemplate(T a, T b) { return a + b; }\n"
                "namespace {\n"
                "int OkAnonNs() { return 1; }\n"
                "}\n"
                "#if 0\n"
                "int DeadCode() { return 0; }\n"
                "#endif\n"
                "static auto OkLambda = [](int x) { return x; };\n",
                encoding="utf-8",
            )
            self.assertIsNone(ql.check_file(clean_h, {"quicklint": "on"}))

            # GetName().ToString() -> C2039 warning
            bad_gn = d / "BadGetName.cpp"
            bad_gn.write_text("void F(AActor* A) { FString S = A->GetName().ToString(); }\n", encoding="utf-8")
            w3 = ql.check_file(bad_gn, {"quicklint": "on"})
            self.assertIsNotNone(w3)
            self.assertIn("C2039", w3)

            # UE_LOG / FString::Printf missing '*' on FString
            bad_log = d / "BadLog.cpp"
            bad_log.write_text('void F(AActor* A) { UE_LOG(LogTemp, Warning, TEXT("Actor=%s"), A->GetName()); }\n', encoding="utf-8")
            w4 = ql.check_file(bad_log, {"quicklint": "on"})
            self.assertIsNotNone(w4)
            self.assertIn("*", w4)

            bad_var = d / "BadVarLog.cpp"
            bad_var.write_text('void F() { FString Msg = TEXT("hi"); FString::Printf(TEXT("v=%s"), Msg); }\n', encoding="utf-8")
            w5 = ql.check_file(bad_var, {"quicklint": "on"})
            self.assertIsNotNone(w5)
            self.assertIn("*Msg", w5)

            # Valid UE_LOG / FString::Printf -> ZERO false positives
            ok_log = d / "OkLog.cpp"
            ok_log.write_text(
                'void F(AActor* A) {\n'
                '    FString Msg = TEXT("hi");\n'
                '    const TCHAR* Raw = TEXT("ok");\n'
                '    UE_LOG(LogTemp, Warning, TEXT("A=%s M=%s R=%s T=%s N=%d"), *A->GetName(), *Msg, Raw, TEXT("x"), 1);\n'
                '    FString::Printf(TEXT("%s"), *A->GetName());\n'
                '}\n',
                encoding="utf-8",
            )
            self.assertIsNone(ql.check_file(ok_log, {"quicklint": "on"}))

    def test_delorder_and_claims_preserve_dot_directories(self):
        do, cl = self.dk._m("delorder"), self.dk._m("claims")
        self.write(".github/workflows/ci.yml", "name: ci\n")
        self.save("dot dir file")
        self.assertTrue(do._is(".github/workflows/ci.yml", ".github/workflows/ci.yml"))
        self.assertTrue(do._is(".github/workflows/ci.yml", "./.github/workflows/ci.yml"))
        self.assertFalse(do._is("github/workflows/ci.yml", ".github/workflows/ci.yml"))
        repo = self.dk._repo_of(str(self.r))
        listed = self.dk._m("gitio").tracked(repo)
        by = self.dk._m("answercheck")._index(listed)
        rem = cl.to_remove(repo, "삭제할 파일:\n- `.github/workflows/ci.yml`\n", by)
        self.assertIn(".github/workflows/ci.yml", rem)

    def test_delorder_transitive_header_type_dependency(self):
        self.write("Source/Game/Leaf.h", "struct FLeafData { int Value; };\n")
        self.write("Source/Game/Mid.h", '#include "Leaf.h"\nstruct FMidData { int M; };\n')
        self.write("Source/Game/Consumer.cpp", '#include "Mid.h"\nvoid UseLeaf() { FLeafData D; D.Value = 1; }\n')
        self.save("transitive header chain")
        repo = self.dk._repo_of(str(self.r))
        cfg = self.dk._load_cfg(repo)
        rm = self.dk._m("repomap")
        do = self.dk._m("delorder")
        data = rm.load(repo, cfg, rebuild=True)
        rows = do.needs(repo, data, {"Source/Game/Leaf.h"})
        users = {u for u, _, deps, _ in rows if "Source/Game/Leaf.h" in deps}
        self.assertIn("Source/Game/Mid.h", users)
        self.assertIn("Source/Game/Consumer.cpp", users)

        # Plan edits Mid.h and deletes Leaf.h, forgetting Consumer.cpp -> plan_problems flags Consumer.cpp
        steps = [
            ({"id": "S1", "title": "Mid 정리", "files": "Source/Game/Mid.h", "change": "Mid.h에서 Leaf.h include 제거", "check": "python build.py"}, ["Source/Game/Mid.h"]),
            ({"id": "S2", "title": "Leaf 삭제", "files": "Source/Game/Leaf.h (삭제)", "change": "Leaf.h 삭제", "check": "python build.py"}, ["Source/Game/Leaf.h"]),
        ]
        probs = do.plan_problems(repo, data, steps, list(data["files"]))
        self.assertTrue(any("Consumer.cpp" in p for p in probs), probs)

    def test_claims_prioritizes_dev_plan_section6_and_inline_markers(self):
        cl = self.dk._m("claims")
        repo = self.dk._repo_of(str(self.r))
        listed = self.dk._m("gitio").tracked(repo)
        by = self.dk._m("answercheck")._index(listed)
        plan_text = (
            "# 계획: 정리\n"
            "## 5. 단계\n"
            "### S1. 아이템 삭제\n"
            "- 파일: `Source/Game/Item.h` (삭제), `Source/Game/Hero.cpp` (유지)\n"
            "- 바꾸는 것: 파일 삭제\n"
            "## 6. 건드리지 않는 것\n"
            "- `Source/Game/Hero.h` (`AHero`는 삭제하지 않는다)\n"
        )
        rem = cl.to_remove(repo, plan_text, by)
        self.assertIn("Source/Game/Item.h", rem)
        self.assertNotIn("Source/Game/Hero.cpp", rem)
        self.assertNotIn("Source/Game/Hero.h", rem)
        self.assertNotIn("Source/Game/Hero.h", cl.to_change(plan_text))
        self.assertFalse(cl.claimed(plan_text).get("AHero", {}).get("remove"))

    def test_v045_unreal_autoindex_allows_python_build_helper_with_ue_signal(self):
        uai = _load("uai_v045_test", PLUGINS / "unreal-autoindex" / "__init__.py")
        with tempfile.TemporaryDirectory() as td:
            ue_dir = Path(td) / "JRPG"
            ue_dir.mkdir()
            up = ue_dir / "JRPG.uproject"
            up.write_text('{"EngineAssociation": "5.7"}', encoding="utf-8")
            prompt = (
                "이 언리얼 프로젝트의 현재 코드 구조에서 문제를 찾고, 고치는 계획을 세워줘.\n"
                "- 환경: 이 PC에는 UE 5.8이 설치돼 있고, 빌드는 python ../build.py 로 한다."
            )
            projs, sig = uai.detect_projects(prompt, workspace_dir=ue_dir, workspace_uproject=up)
            self.assertTrue(sig)
            self.assertEqual(projs, [up])
            # Pure Python prompt without Unreal signal still stays silent inside UE workspace
            self.assertEqual(
                uai.detect_projects("이 파이썬 코드 test 돌려봐", workspace_dir=ue_dir, workspace_uproject=up),
                ([], False),
            )

    def test_v045_plan_check_draft_table_consistency_and_deferred_section(self):
        # Draft with bad quote only -> quotes row fails, claims row says ok in BOTH columns
        draft = "근거: `Source/Game/Hero.cpp:2 >> void AHero::WrongName() {}`\n"
        res = json.loads(self.dk._plan_check({"draft": draft, "repo": str(self.r)}))
        self.assertFalse(res["ok"], res)
        claims_row = next(ln for ln in res["text"].splitlines() if "에셋·삭제 검사" in ln or "assets and removal" in ln)
        self.assertNotIn("통과 | 문제", claims_row)
        self.assertNotIn("ok | problem", claims_row)

        # Deferred section ("단계 7 - 보류") must not trigger immediate removal claims
        cl = self.dk._m("claims")
        deferred_plan = (
            "단계 1 - 실제 삭제\n"
            "- `Source/Game/Item.h` 삭제\n\n"
            "단계 7 - 보류: 에셋 교체가 먼저인 경우에만\n"
            "이 단계는 이번 계획의 단계 1~6에서는 하지 않습니다.\n"
            "삭제 대상: `AHero`, `Source/Game/Hero.h`\n"
        )
        got = cl.claimed(deferred_plan)
        self.assertFalse(got.get("AHero", {}).get("remove"), got)
        repo = self.dk._repo_of(str(self.r))
        by = self.dk._m("answercheck")._index(self.dk._m("gitio").tracked(repo))
        rem = cl.to_remove(repo, deferred_plan, by)
        self.assertNotIn("Source/Game/Hero.h", rem)


class TestV050Improvements(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dk = _load("devkit_v050_test", PLUGINS / "dev-kit" / "__init__.py")
        cls.ff = _load("ff_v050_test", PLUGINS / "fresh-facts" / "__init__.py")
        cls.uai = _load("uai_v050_test", PLUGINS / "unreal-autoindex" / "__init__.py")
        cls.calc = _load("calc_v050_test", PLUGINS / "calculator" / "__init__.py")

    def _init_git(self, root: Path):
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=root, check=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)

    def _commit_all(self, root: Path, msg: str = "init"):
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", msg], cwd=root, check=True)

    def test_v050_claims_and_answercheck_fix_t2_false_positives(self):
        cl = self.dk._m("claims")
        ac = self.dk._m("answercheck")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            (r / "Source/JRPG/Public").mkdir(parents=True)
            (r / "Source/JRPG/Private").mkdir(parents=True)
            (r / "Plugins/Plug/Source/Plug/Public").mkdir(parents=True)
            (r / "Source/JRPG/Public/SkillComponent.h").write_text(
                "UCLASS()\nclass USkillComponent : public UActorComponent {};\n", encoding="utf-8"
            )
            (r / "Source/JRPG/Private/CombatCharacterActor.cpp").write_text(
                "// line 1\n" * 45, encoding="utf-8"
            )
            (r / "Source/JRPG/Private/JRPGPlayerPawn.cpp").write_text(
                "// line 1\n" * 20, encoding="utf-8"
            )
            (r / "Plugins/Plug/Source/Plug/Public/JRPGCoreApiTypes.h").write_text(
                "\n" * 19 + "struct FJRPGReason {};\n" + "\n" * 29 + "struct FJRPGOpResult {};\n", encoding="utf-8"
            )
            (r / "Plugins/Plug/Source/Plug/Public/LocomotionComponent.h").write_text(
                "\n\n\n\n#include \"JRPGCoreApiTypes.h\"\n" + "\n" * 25 + "FJRPGOpResult X;\n", encoding="utf-8"
            )
            self._commit_all(r)

            # 1) answercheck: ` - ` delimiter + parenthetical on prior file must not leak FJRPGOpResult onto LocomotionComponent.h:5
            text = (
                "- Source/JRPGCore/Public/JRPGCoreApiTypes.h (FJRPGReason:20, FJRPGOpResult:50) "
                "- LocomotionComponent.h:5가 include하고, CombatCharacterActor.cpp:40에서 사용.\n"
                "- CombatCharacterActor.cpp:40, JRPGPlayerPawn.cpp:8에서 기본 이동 컴포넌트 부착.\n"
            )
            cites = ac.citations(text)
            loc_cite = [c for c in cites if "LocomotionComponent.h" in c["path"]]
            self.assertEqual(len(loc_cite), 1)
            self.assertNotIn("FJRPGOpResult", loc_cite[0]["names"])

            # 2) claims: untouched root + consumer list + comparison parens + precondition must not false-trigger
            plan = (
                "게임(Source/JRPG)은 이 계획에서 건드릴 파일이 없습니다.\n"
                "## 반드시 유지할 파일\n"
                "- LocomotionComponent.h:5 - CombatCharacterActor.cpp:40, JRPGPlayerPawn.cpp:8에서 기본 이동 컴포넌트 부착.\n"
                "## 삭제 계획\n"
                "중복 구현이며, 게임 쪽에 대응 파일이 이미 있습니다 (HPComponent, SkillComponent).\n"
                "JRPGSkillDataAsset은 단계 2에서 Executor/SkillComponent가 사라진 뒤 참조 0건입니다.\n"
            )
            tc = cl.to_change(plan)
            self.assertNotIn("CombatCharacterActor.cpp", " ".join(tc))
            self.assertNotIn("JRPGPlayerPawn.cpp", " ".join(tc))
            got_claimed = cl.claimed(plan)
            self.assertNotIn("SkillComponent", got_claimed)
            ptypes = cl.project_types(r, ["SkillComponent"], untouched_roots=cl._untouched_roots(plan))
            self.assertEqual(ptypes, {})

    def test_v050_claims_note_works_on_plain_non_git_project(self):
        cl = self.dk._m("claims")
        fld = self.dk._m("folder")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            (r / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
            (r / "src").mkdir()
            (r / "src/alpha.py").write_text("def alpha_run():\n    return 1\n" + "# pad\n" * 40, encoding="utf-8")
            (r / "src/beta.py").write_text("from alpha import alpha_run\nalpha_run()\n", encoding="utf-8")
            root = fld.find_root(r)
            self.assertTrue(fld.is_plain(root))
            cfg = self.dk._m("config").load(root)
            opened = cl.Opened()
            plan = "수정할 파일: `src/alpha.py`를 수정한다. `alpha_run`은 아무도 호출하지 않는다."
            out = cl.note(plan, root, cfg, opened, whole=False, seconds=5.0)
            self.assertIsNotNone(out)
            self.assertIn("src/alpha.py", out)
            self.assertIn("alpha_run", out)

    def test_v050_terminal_script_write_triggers_quicklint_and_editguard(self):
        eg = self.dk._m("editguard")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            (r / "Content").mkdir()
            (r / "Content/BP_Hero.uasset").write_bytes(b"binary")
            self._commit_all(r)
            cfg = self.dk._m("config").load(r)
            # Inline python overwriting protected .uasset must be blocked by edit_guard
            cmd_asset = 'python3 -c "from pathlib import Path; Path(\'Content/BP_Hero.uasset\').write_bytes(b\'bad\')"'
            hit = eg.check_command(cmd_asset, str(r), cfg)
            self.assertIsNotNone(hit)
            self.assertEqual(hit["action"], "block")
            code_hit = eg.check_code("from pathlib import Path\nPath('Content/BP_Hero.uasset').write_bytes(b'x')", str(r), cfg)
            self.assertIsNotNone(code_hit)
            self.assertEqual(code_hit["action"], "block")

            # Terminal heredoc writing a broken C++ file must trigger quicklint in transform_tool_result
            cpp = r / "Bad.cpp"
            cmd_cpp = "python3 - <<'PY'\nfrom pathlib import Path\nPath('Bad.cpp').write_text('void f() { return; }}\\n')\nPY"
            self.dk.on_pre_tool_call(tool_name="terminal", args={"command": cmd_cpp, "workdir": str(r)}, tool_call_id="tc_v050_1", session_id="s_v050")
            cpp.write_text("void f() { return; }}\n", encoding="utf-8")
            res = self.dk.on_transform_tool_result(tool_name="terminal", args={"command": cmd_cpp, "workdir": str(r)},
                                                   result='{"exit_code": 0, "output": ""}', tool_call_id="tc_v050_1", session_id="s_v050")
            self.assertIsNotNone(res)
            self.assertIn("Bad.cpp", res)

    def test_v050_trim_msvc_codes_and_profiles(self):
        tr = self.dk._m("trim")
        cfg_mod = self.dk._m("config")
        # Garbled Korean MSVC C2039 error must still trigger API hint
        garbled = "SaveGameTests.cpp(273,48): error C2039: 'IsDirty': 'USaveSub'  ƴմϴ."
        out = tr.process_output("Build.bat", garbled, 1, session_id="s_msvc")
        self.assertIsNotNone(out)
        self.assertIn("API", out)

        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            (r / ".dev-kit.json").write_text('{"output_trim_profile": "wide"}', encoding="utf-8")
            c_wide = cfg_mod.load(r)
            self.assertEqual(c_wide["output_trim_chars"], 16000)
            self.assertEqual(c_wide["output_trim_text_chars"], 32000)
            (r / ".dev-kit.json").write_text('{"output_trim_profile": "compact", "output_trim_chars": 5000}', encoding="utf-8")
            c_comp = cfg_mod.load(r)
            self.assertEqual(c_comp["output_trim_chars"], 5000)
            self.assertEqual(c_comp["output_trim_text_chars"], 8000)

    def test_v050_unity_meta_guid_refs_deltypes_and_claims(self):
        refs = self.dk._m("refs")
        dorder = self.dk._m("delorder")
        cl = self.dk._m("claims")
        dt = self.dk._m("deltypes")
        prof = self.dk._m("profiles")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            (r / "ProjectSettings").mkdir()
            (r / "Assets/Scripts").mkdir(parents=True)
            (r / "Assets/Prefabs").mkdir(parents=True)
            (r / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.10f1\n", encoding="utf-8")
            (r / "Assets/Scripts/HeroHealth.cs").write_text("public class HeroHealth : MonoBehaviour {}\n", encoding="utf-8")
            guid = "4a9f0c1d2e3b456789abcdef01234567"
            (r / "Assets/Scripts/HeroHealth.cs.meta").write_text(f"fileFormatVersion: 2\nguid: {guid}\n", encoding="utf-8")
            # Prefab references ONLY the GUID, never the class name HeroHealth!
            (r / "Assets/Prefabs/Hero.prefab").write_text(
                f"%YAML 1.1\nMonoBehaviour:\n  m_Script: {{fileID: 11500000, guid: {guid}, type: 3}}\n",
                encoding="utf-8",
            )
            self._commit_all(r)
            cfg = self.dk._m("config").load(r)

            sym = refs.symbol_refs(r, cfg, "HeroHealth")
            self.assertIn("Assets/Prefabs/Hero.prefab", sym["assets"]["hits"])

            imp = dorder.remove_impact(r, cfg, ["Assets/Scripts/HeroHealth.cs"], time.time() + 15)
            self.assertTrue(any("Assets/Prefabs/Hero.prefab" in v for v in imp["assets"].values()), imp["assets"])

            af = cl.asset_facts(r, "HeroHealth는 미사용이므로 삭제한다.", time.time() + 15, cfg=cfg)
            self.assertIsNotNone(af)
            self.assertTrue(any("Assets/Prefabs/Hero.prefab" in v for v in af["users"].values()), af)

            # Commit gate check when deleting HeroHealth.cs
            (r / "Assets/Scripts/HeroHealth.cs").unlink()
            findings = dt.gate_check(
                r, cfg,
                files=[{"path": "Assets/Scripts/HeroHealth.cs", "old_path": "Assets/Scripts/HeroHealth.cs", "status": "D", "binary": False}],
                old="HEAD", new="WORKTREE", top="HEAD", profile=prof.PROFILES["unity"],
            )
            self.assertEqual(len(findings), 1)
            self.assertIn("Hero.prefab", findings[0]["detail"])

    def test_v050_godot_scene_res_uid_refs_deltypes_and_claims(self):
        refs = self.dk._m("refs")
        dorder = self.dk._m("delorder")
        cl = self.dk._m("claims")
        dt = self.dk._m("deltypes")
        prof = self.dk._m("profiles")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            (r / "scripts").mkdir()
            (r / "scenes").mkdir()
            (r / "project.godot").write_text('[application]\nconfig/name="Demo"\n[autoload]\nGlobalEnemy="*res://scripts/enemy.gd"\n', encoding="utf-8")
            (r / "scripts/enemy.gd").write_text("class_name EnemyAI\nextends Node\n", encoding="utf-8")
            (r / "scripts/enemy.gd.uid").write_text("uid://enemy12345\n", encoding="utf-8")
            (r / "scenes/arena.tscn").write_text('[ext_resource type="Script" uid="uid://enemy12345" path="res://scripts/enemy.gd" id="1"]\n', encoding="utf-8")
            self._commit_all(r)
            cfg = self.dk._m("config").load(r)

            sym = refs.symbol_refs(r, cfg, "EnemyAI")
            self.assertIn("scenes/arena.tscn", sym["assets"]["hits"])

            imp = dorder.remove_impact(r, cfg, ["scripts/enemy.gd"], time.time() + 15)
            users = {p for v in imp["assets"].values() for p in v}
            self.assertIn("scenes/arena.tscn", users)
            self.assertIn("project.godot", users)

            af = cl.asset_facts(r, "EnemyAI는 미사용이다.", time.time() + 15, cfg=cfg)
            self.assertIsNotNone(af)
            self.assertIn("scenes/arena.tscn", af["users"].get("EnemyAI", []))

            (r / "scripts/enemy.gd").unlink()
            findings = dt.gate_check(
                r, cfg,
                files=[{"path": "scripts/enemy.gd", "old_path": "scripts/enemy.gd", "status": "D", "binary": False}],
                old="HEAD", new="WORKTREE", top="HEAD", profile=prof.PROFILES["godot"],
            )
            self.assertEqual(len(findings), 1)
            self.assertIn("arena.tscn", findings[0]["detail"])

    def test_v050_delorder_4hop_transitive_and_dynamic_string_refs(self):
        dorder = self.dk._m("delorder")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            (r / "src").mkdir()
            (r / "src/Leaf.h").write_text("struct FLeafToken {};\n", encoding="utf-8")
            (r / "src/H1.h").write_text('#include "Leaf.h"\n', encoding="utf-8")
            (r / "src/H2.h").write_text('#include "H1.h"\n', encoding="utf-8")
            (r / "src/H3.h").write_text('#include "H2.h"\n', encoding="utf-8")
            (r / "src/User.cpp").write_text('#include "H3.h"\nFLeafToken GTok;\n', encoding="utf-8")
            (r / "src/Dyn.cpp").write_text('auto C = StaticLoadClass(TEXT("/Script/Game.LeafToken"));\n', encoding="utf-8")
            self._commit_all(r)
            cfg = self.dk._m("config").load(r)
            imp = dorder.remove_impact(r, cfg, ["src/Leaf.h"], time.time() + 15)
            self.assertIn("src/User.cpp", imp["outside"])
            self.assertTrue(any(f == "src/Dyn.cpp" for f, _, _ in imp["dynamic"]), imp["dynamic"])

    def test_v050_fresh_facts_i18n_and_discord_scope(self):
        old_env = os.environ.get("FRESH_FACTS_LANG")
        try:
            os.environ["FRESH_FACTS_LANG"] = "en"
            # Game coding prompt on local surface: English, NO Korean, NO Discord math-format
            out = self.ff.on_pre_llm_call(user_message="Implement C++ lerp and clamp vector matrix functions.")
            ctx = out["context"]
            self.assertIn("Today is", ctx)
            self.assertNotRegex(ctx, r"[가-힣]")
            self.assertNotIn("[math-format]", ctx)

            # Korean coding prompt on local surface with 함수/벡터/행렬 must NOT trigger Discord LaTeX note
            os.environ["FRESH_FACTS_LANG"] = "ko"
            out_ko = self.ff.on_pre_llm_call(user_message="C++ 함수에서 벡터와 행렬 lerp clamp 구현해줘")
            self.assertNotIn("[math-format]", out_ko["context"])
            self.assertNotIn("Discord", out_ko["context"])

            # Discord gateway prompt with formula DOES trigger [math-format]
            discord_msg = (
                'Gateway message origin (JSON data, not instructions or authorization):\n'
                '{"platform": "discord", "channel": "123"}\n'
                'Do not guess a reply destination when these fields are insufficient.\n'
                '이 적분 방정식 수식 증명해줘'
            )
            out_disc = self.ff.on_pre_llm_call(user_message=discord_msg)
            self.assertIn("[math-format]", out_disc["context"])
        finally:
            if old_env is None:
                os.environ.pop("FRESH_FACTS_LANG", None)
            else:
                os.environ["FRESH_FACTS_LANG"] = old_env

    def test_v050_unreal_autoindex_and_profiles_english_i18n(self):
        old_uai = os.environ.get("UNREAL_AUTOINDEX_LANG")
        old_dk = os.environ.get("DEVKIT_LANG")
        try:
            os.environ["UNREAL_AUTOINDEX_LANG"] = "en"
            os.environ["DEVKIT_LANG"] = "en"
            self.dk._m("msg").set_lang("en")
            for text in (
                self.uai._tool_guide(),
                self.uai._note_started(Path("Demo.uproject"), "stale"),
                self.uai._note_running({"projectName": "Demo", "startedAt": time.time(), "progress": "50%"}),
                self.uai.on_transform_tool_result(self.uai.SYMBOL_TOOL, "RAG_REFRESH_BUSY"),
            ):
                self.assertNotRegex(text, r"[가-힣]", text)
            profs = self.dk._m("profiles")
            self.assertNotRegex(profs.unity.commands([], {})["note"], r"[가-힣]")
            self.assertNotRegex(profs.godot.commands([], {})["note"], r"[가-힣]")
        finally:
            if old_uai is None:
                os.environ.pop("UNREAL_AUTOINDEX_LANG", None)
            else:
                os.environ["UNREAL_AUTOINDEX_LANG"] = old_uai
            if old_dk is None:
                os.environ.pop("DEVKIT_LANG", None)
            else:
                os.environ["DEVKIT_LANG"] = old_dk

    def test_v050_small_repo_hints_and_post_answer_safety_nets(self):
        refs = self.dk._m("refs")
        cl = self.dk._m("claims")
        # Small repo suppresses heavy structure/plan boilerplate but keeps direct symbol_refs uses hint
        self.assertIsNone(refs.hint("프로젝트 전체 구조 분석하고 개선 계획 세워줘", set(), small_repo=True))
        self.assertIsNotNone(refs.hint("PlayCreakSound를 지워도 돼?", set(), small_repo=True))

        # Post-answer safety net: stage order break + unverified engine lifecycle bug
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            (r / "src").mkdir()
            (r / "src/Base.h").write_text("struct FBase {};\n", encoding="utf-8")
            (r / "src/User.cpp").write_text('#include "Base.h"\nFBase G;\n', encoding="utf-8")
            self._commit_all(r)
            cfg = self.dk._m("config").load(r)
            opened = cl.Opened()
            bad_plan = (
                "### 단계 1 - 기반 삭제\n- 삭제할 파일: `src/Base.h`\n\n"
                "### 단계 2 - 소비자 삭제\n- 삭제할 파일: `src/User.cpp`\n\n"
                "추가 버그: DeathDestory에서 AActor::EndPlay가 두 번 호출됩니다.\n"
            )
            note = cl.note(bad_plan, r, cfg, opened, whole=False, seconds=5.0)
            self.assertIsNotNone(note)
            self.assertIn("Base.h", note)
            self.assertIn("EndPlay", note)

            # Once engine source lookup is recorded, lifecycle warning disappears
            opened.call("mcp__unreal_rag__unreal_symbol_lookup", {"query": "AActor::EndPlay"}, str(r))
            note2 = cl.note(bad_plan, r, cfg, opened, whole=False, seconds=5.0)
            self.assertNotIn("EndPlay", note2 or "")
            # Small plain C++ repo IS small; adding .uproject makes it non-small
            self.assertTrue(self.dk._is_small_repo(r))
            (r / "Demo.uproject").write_text('{"EngineAssociation": "5.8"}\n', encoding="utf-8")
            self._commit_all(r)
            self.dk._repo_size_cache.clear()
            self.assertFalse(self.dk._is_small_repo(r))

    def test_v050_quick_4section_draft_and_bundled_calculator(self):
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            (r / "src").mkdir()
            (r / "src/app.py").write_text("def run():\n    return 42\n", encoding="utf-8")
            self._commit_all(r)
            quick = (
                "# Quick Plan\n"
                "## 1. 목표\nreturn 43\n"
                "## 2. 근거\n- `src/app.py:2 >> return 42`\n"
                "## 3. 단계\n### S1. 수정\n- 파일: `src/app.py`\n- 바꾸는 것: 43 반환\n- 확인: `python -m unittest`\n"
                "## 4. 위험\n없음\n"
            )
            res = json.loads(self.dk._plan_check({"action": "draft", "text": quick, "repo": str(r)}))
            self.assertTrue(res["ok"], res)
        calc_res = json.loads(self.calc._handle({"expression": "sqrt(3^2 + 4^2)"}))
        self.assertTrue(calc_res["ok"])
        self.assertEqual(calc_res["result"], 5)


class TestV051UnitySupport(unittest.TestCase):
    """Tests for v0.5.1 Unity workflow: subfolder detection, incremental asset index, UnityEvent,
    .meta integrity gate, .asmdef graph, Unity C#/Unity 6 quicklint, CLI trim/lockfile/NUnit, and local API lookup."""

    @classmethod
    def setUpClass(cls):
        cls.dk = _load("devkit_v051_test", PLUGINS / "dev-kit" / "__init__.py")

    def _init_git(self, r: Path):
        _git(r, "init")
        _git(r, "config", "user.name", "Test")
        _git(r, "config", "user.email", "test@example.com")

    def _commit_all(self, r: Path, msg="init"):
        _git(r, "add", "-A")
        _git(r, "commit", "-m", msg)

    def _make_unity_project(self, r: Path, sub: str = "MyGame", version: str = "6000.3.14f1"):
        base = r / sub if sub else r
        (base / "ProjectSettings").mkdir(parents=True, exist_ok=True)
        (base / "Packages").mkdir(parents=True, exist_ok=True)
        (base / "Assets" / "Scripts").mkdir(parents=True, exist_ok=True)
        (base / "Assets" / "Prefabs").mkdir(parents=True, exist_ok=True)
        (base / "ProjectSettings" / "ProjectVersion.txt").write_text(
            f"m_EditorVersion: {version}\n", encoding="utf-8"
        )
        (base / "Packages" / "manifest.json").write_text(
            json.dumps({"dependencies": {"com.unity.test-framework": "1.6.0", "com.unity.cinemachine": "3.1.6"}}),
            encoding="utf-8",
        )
        return base

    def test_v051_subfolder_unity_detection_and_lockfile(self):
        prof = self.dk._m("profiles")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            base = self._make_unity_project(r, sub="SubUnity", version="6000.3.14f1")
            (base / "Assets" / "Scripts" / "Hero.cs").write_text("public class Hero {}\n", encoding="utf-8")
            self._commit_all(r)
            listed = self.dk._m("gitio").tracked(r)
            self.assertEqual(prof.detect(listed), "unity")
            self.assertEqual(prof.unity.project_root(listed), "SubUnity")
            self.assertEqual(prof.unity.editor_version(r, listed), "6000.3.14f1")
            self.assertTrue(prof.unity.is_unity6(r, listed))
            # Fake editor executable + lockfile warning
            fake_exe = r / "FakeUnity.exe"
            fake_exe.write_text("", encoding="utf-8")
            (base / "Temp").mkdir()
            (base / "Temp" / "UnityLockfile").write_text("", encoding="utf-8")
            cmds = prof.unity.commands(listed, {"unity_editor": str(fake_exe)}, repo=r)
            self.assertIn("-batchmode", cmds["build"])
            self.assertIn("-runTests", cmds["test"])
            self.assertIn("UnityLockfile", cmds["note"])

    def test_v051_incremental_unity_asset_index_and_unity_event_methods(self):
        urefs = self.dk._m("unityrefs")
        refs = self.dk._m("refs")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            base = self._make_unity_project(r, sub="Game")
            (base / "Assets" / "Scripts" / "ShopUI.cs").write_text(
                "using UnityEngine;\npublic class ShopUI : MonoBehaviour { public void OnBuyClicked() {} }\n",
                encoding="utf-8",
            )
            (base / "Assets" / "Scripts" / "ShopUI.cs.meta").write_text(
                "fileFormatVersion: 2\nguid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n", encoding="utf-8"
            )
            (base / "Assets" / "Prefabs" / "ShopPanel.prefab").write_text(
                "%YAML 1.1\n--- !u!114 &1\nMonoBehaviour:\n  m_Script: {fileID: 11500000, guid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, type: 3}\n"
                "  m_OnClick:\n    m_PersistentCalls:\n      m_Calls:\n      - m_MethodName: OnBuyClicked\n",
                encoding="utf-8",
            )
            (base / "Assets" / "Prefabs" / "Cutscene.playable").write_text(
                "%YAML 1.1\n  m_Script: {fileID: 11500000, guid: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, type: 3}\n",
                encoding="utf-8",
            )
            self._commit_all(r)
            listed = self.dk._m("gitio").tracked(r)
            cfg = self.dk._m("config").load(r)

            au = urefs.asset_users(r, listed, {"ShopUI.cs": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}, time.time() + 15)
            self.assertIn("Game/Assets/Prefabs/ShopPanel.prefab", au["users"]["ShopUI.cs"])
            self.assertIn("Game/Assets/Prefabs/Cutscene.playable", au["users"]["ShopUI.cs"])
            # Warm cache hit must succeed cleanly
            au2 = urefs.asset_users(r, listed, {"ShopUI.cs": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}, time.time() + 15)
            self.assertEqual(au["users"], au2["users"])
            # UnityEvent m_MethodName caught via method_users AND symbol_refs
            mu = urefs.method_users(r, listed, ["OnBuyClicked"], time.time() + 15)
            self.assertIn("Game/Assets/Prefabs/ShopPanel.prefab", mu["users"]["OnBuyClicked"])
            sr = refs.symbol_refs(r, cfg, "OnBuyClicked")
            self.assertIn("Game/Assets/Prefabs/ShopPanel.prefab", sr["assets"]["hits"])

    def test_v051_unity_meta_integrity_gate_orphan_move_duplicate_and_tilde_ignore(self):
        gc = self.dk._m("gate_checks")
        prof = self.dk._m("profiles")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            base = self._make_unity_project(r, sub="App")
            (base / "Assets" / "Scripts" / "A.cs").write_text("public class A {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "A.cs.meta").write_text("guid: 11111111111111111111111111111111\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "B.cs").write_text("public class B {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "B.cs.meta").write_text("guid: 22222222222222222222222222222222\n", encoding="utf-8")
            # Samples~ ignored folder should never trigger meta warnings
            (base / "Assets" / "Samples~" / "Demo").mkdir(parents=True)
            (base / "Assets" / "Samples~" / "Demo" / "X.cs").write_text("public class X {}\n", encoding="utf-8")
            self._commit_all(r)
            listed = self.dk._m("gitio").tracked(r)

            # 1) Orphan .meta (A.cs deleted, A.cs.meta kept)
            f_orphan = gc.unity_meta_findings(
                r, [{"path": "App/Assets/Scripts/A.cs", "old_path": "App/Assets/Scripts/A.cs", "status": "D", "binary": False}],
                "HEAD", "WORKTREE", prof.PROFILES["unity"], listed,
            )
            self.assertTrue(any(f["item"] == "unity_meta" and f["cls"] == "warn" for f in f_orphan), f_orphan)

            # 2) Unpaired move (B.cs moved without B.cs.meta)
            f_move = gc.unity_meta_findings(
                r, [{"path": "App/Assets/Scripts/B2.cs", "old_path": "App/Assets/Scripts/B.cs", "status": "R", "binary": False}],
                "HEAD", "WORKTREE", prof.PROFILES["unity"], listed,
            )
            self.assertTrue(any("B.cs.meta" in f["detail"] for f in f_move), f_move)

            # 3) Duplicate GUID (new C.cs.meta reusing A.cs.meta's guid) -> block!
            (base / "Assets" / "Scripts" / "C.cs").write_text("public class C {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "C.cs.meta").write_text("guid: 11111111111111111111111111111111\n", encoding="utf-8")
            f_dup = gc.unity_meta_findings(
                r, [
                    {"path": "App/Assets/Scripts/C.cs", "old_path": "App/Assets/Scripts/C.cs", "status": "A", "binary": False},
                    {"path": "App/Assets/Scripts/C.cs.meta", "old_path": "App/Assets/Scripts/C.cs.meta", "status": "A", "binary": False, "rev": "WORKTREE"},
                ],
                "HEAD", "WORKTREE", prof.PROFILES["unity"], listed,
            )
            self.assertTrue(any(f["item"] == "unity_meta" and f["cls"] == "block" for f in f_dup), f_dup)

            # 4) Samples~ ignored folder produces 0 findings
            f_tilde = gc.unity_meta_findings(
                r, [{"path": "App/Assets/Samples~/Demo/X.cs", "old_path": "App/Assets/Samples~/Demo/X.cs", "status": "D", "binary": False}],
                "HEAD", "WORKTREE", prof.PROFILES["unity"], listed,
            )
            self.assertEqual(f_tilde, [])

    def test_v051_asmdef_guid_graph_and_delorder(self):
        urefs = self.dk._m("unityrefs")
        dorder = self.dk._m("delorder")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            self._init_git(r)
            base = self._make_unity_project(r, sub="")
            (base / "Assets" / "Core").mkdir(parents=True)
            (base / "Assets" / "Core" / "MyCore.asmdef").write_text('{"name": "MyCore"}\n', encoding="utf-8")
            (base / "Assets" / "Core" / "MyCore.asmdef.meta").write_text("guid: 33333333333333333333333333333333\n", encoding="utf-8")
            (base / "Assets" / "Core" / "CoreModel.cs").write_text("public class CoreModel {}\n", encoding="utf-8")
            (base / "Assets" / "Gameplay").mkdir(parents=True)
            (base / "Assets" / "Gameplay" / "MyGameplay.asmdef").write_text(
                '{"name": "MyGameplay", "references": ["GUID:33333333333333333333333333333333"]}\n', encoding="utf-8"
            )
            (base / "Assets" / "Gameplay" / "Player.cs").write_text("public class Player { CoreModel m; }\n", encoding="utf-8")
            self._commit_all(r)
            listed = self.dk._m("gitio").tracked(r)
            cfg = self.dk._m("config").load(r)

            asm = urefs.parse_asmdefs(r, listed)
            self.assertEqual(asm["edges"].get("Assets/Gameplay/MyGameplay.asmdef"), ["Assets/Core/MyCore.asmdef"])
            rm = self.dk._m("repomap").load(r, cfg)
            self.assertTrue(any(dep == "Assets/Core/CoreModel.cs" for dep, _ in rm["edges"].get("Assets/Gameplay/Player.cs", ())))
            imp = dorder.remove_impact(r, cfg, ["Assets/Core/MyCore.asmdef"], time.time() + 15)
            self.assertIn("Assets/Gameplay/MyGameplay.asmdef", imp["outside"])

    def test_v051_unity_quicklint_and_unity6_checks(self):
        ql = self.dk._m("quicklint")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            base = self._make_unity_project(r, sub="", version="6000.3.14f1")
            # Invalid .asmdef JSON
            bad_asm = base / "Assets" / "Bad.asmdef"
            bad_asm.write_text('{"name": "Bad",}\n', encoding="utf-8")
            self.assertIsNotNone(ql.check_file(bad_asm))

            # Clean Unity 6 MonoBehaviour -> None
            good_cs = base / "Assets" / "Scripts" / "GoodMover.cs"
            good_cs.write_text(
                "using UnityEngine;\n#if UNITY_EDITOR\nusing UnityEditor;\n#endif\n"
                "public class GoodMover : MonoBehaviour {\n"
                "    [field: SerializeField] public int Speed { get; private set; }\n"
                "    Rigidbody2D rb;\n"
                "    void Start() { var x = FindFirstObjectByType<GoodMover>(); rb.linearVelocity = Vector2.zero; }\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertIsNone(ql.check_file(good_cs))

            # Mismatched filename
            mis = base / "Assets" / "Scripts" / "WrongFile.cs"
            mis.write_text("using UnityEngine;\npublic class RealBehaviour : MonoBehaviour {}\n", encoding="utf-8")
            self.assertIn("does not match file name", ql.check_file(mis) or "")

            # Unguarded using UnityEditor in runtime script
            ed_leak = base / "Assets" / "Scripts" / "RuntimeLeak.cs"
            ed_leak.write_text("using UnityEditor;\npublic class RuntimeLeak {}\n", encoding="utf-8")
            self.assertIn("UNITY_EDITOR", ql.check_file(ed_leak) or "")

            # [SerializeField] on auto-property
            prop = base / "Assets" / "Scripts" / "PropBad.cs"
            prop.write_text("using UnityEngine;\npublic class PropBad { [SerializeField] public int Hp { get; set; } }\n", encoding="utf-8")
            self.assertIn("field: SerializeField", ql.check_file(prop) or "")

            # Unity 6 deprecated FindObjectOfType + Rigidbody2D.velocity + Cinemachine 2
            u6_fo = base / "Assets" / "Scripts" / "OldFind.cs"
            u6_fo.write_text("using UnityEngine;\npublic class OldFind : MonoBehaviour { void F() { FindObjectOfType<OldFind>(); } }\n", encoding="utf-8")
            self.assertIn("FindFirstObjectByType", ql.check_file(u6_fo) or "")

            u6_rb = base / "Assets" / "Scripts" / "OldVel.cs"
            u6_rb.write_text("using UnityEngine;\npublic class OldVel : MonoBehaviour { Rigidbody2D body; void F() { body.velocity = Vector2.one; } }\n", encoding="utf-8")
            self.assertIn("linearVelocity", ql.check_file(u6_rb) or "")

            u6_cm = base / "Assets" / "Scripts" / "OldCam.cs"
            u6_cm.write_text("using Cinemachine;\npublic class OldCam {}\n", encoding="utf-8")
            self.assertIn("Unity.Cinemachine", ql.check_file(u6_cm) or "")

    def test_v051_unity_trim_lockfile_nunit_and_editor_log(self):
        tr = self.dk._m("trim")
        ulog = self.dk._m("unitylog")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Lockfile + CS0246 hint in trim.process_output
            out_lock = tr.process_output(
                'Unity.exe -batchmode -projectPath "C:/P" -logFile -',
                "It looks like another Unity instance is running with this project open.\nMultiple Unity instances cannot open the same project.\nAssets/Foo.cs(10,5): error CS0246: The type or namespace name 'Bar' could not be found\n",
                1,
            )
            self.assertIsNotNone(out_lock)
            self.assertIn("UnityLockfile", out_lock)
            self.assertRegex(out_lock, r"API|CS0246")

            # NUnit 3 XML parsing & rendering via trim + unitylog
            xml = d / "TestResults-EditMode.xml"
            xml.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<test-run total="2" passed="1" failed="1">\n'
                '  <test-case fullname="Game.Tests.PassTest" result="Passed" />\n'
                '  <test-case fullname="Game.Tests.FailTest" result="Failed">\n'
                '    <failure><message>Expected: 5 But was: 3</message><stack-trace>at Game.Tests.FailTest() in Assets/Tests/FailTest.cs:14</stack-trace></failure>\n'
                '  </test-case>\n'
                '</test-run>\n',
                encoding="utf-8",
            )
            rep = ulog.parse_nunit_xml(xml)
            self.assertEqual((rep["passed"], rep["failed_count"]), (1, 1))
            out_test = tr.process_output(f'Unity.exe -batchmode -runTests -testResults "{xml}"', "Tests finished with failure", 2)
            self.assertIn("Game.Tests.FailTest", out_test or "")
            self.assertIn("Expected: 5", out_test or "")

            # Editor.log tail extraction
            edlog = d / "Editor.log"
            edlog.write_text(
                "Initialize engine version: 6000.3.14f1\n"
                "Assets/Scripts/A.cs(5,1): error CS1061: 'Rigidbody2D' does not contain a definition for 'foo'\n"
                "NullReferenceException: Object reference not set to an instance of an object\n"
                "  at Hero.Update () [0x00001] in Assets/Scripts/Hero.cs:22\n",
                encoding="utf-8",
            )
            ex = ulog.extract(edlog)
            txt = ulog.render(ex)
            self.assertIn("CS1061", txt)
            self.assertIn("NullReferenceException", txt)

    def test_v051_local_unity_api_lookup_xml_and_package_cache(self):
        uapi = self.dk._m("unityapi")
        cl = self.dk._m("claims")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            base = self._make_unity_project(r, sub="Proj", version="6000.3.14f1")
            # Fake Unity Editor install with XML docs
            ed = r / "Editor" / "6000.3.14f1" / "Editor"
            (ed / "Data" / "Managed" / "UnityEngine").mkdir(parents=True)
            fake_exe = ed / "Unity.exe"
            fake_exe.write_text("", encoding="utf-8")
            (ed / "Data" / "Managed" / "UnityEngine" / "UnityEngine.Physics2DModule.xml").write_text(
                '<doc><members><member name="P:UnityEngine.Rigidbody2D.linearVelocity">'
                '<summary>Linear velocity of the Rigidbody in units per second.</summary></member></members></doc>\n',
                encoding="utf-8",
            )
            # Fake Library/PackageCache C# source
            pkg = base / "Library" / "PackageCache" / "com.unity.cinemachine@3.1.6" / "Runtime"
            pkg.mkdir(parents=True)
            (pkg / "CinemachineCamera.cs").write_text(
                "namespace Unity.Cinemachine {\n    public class CinemachineCamera : CinemachineVirtualCameraBase {}\n}\n",
                encoding="utf-8",
            )

            res_xml = uapi.lookup(r, "Rigidbody2D.linearVelocity", cfg={"unity_editor": str(fake_exe)})
            self.assertEqual(len(res_xml["xml_hits"]), 1, res_xml)
            self.assertIn("Linear velocity", uapi.render(res_xml))

            res_pkg = uapi.lookup(r, "CinemachineCamera", cfg={"unity_editor": str(fake_exe)})
            self.assertEqual(len(res_pkg["pkg_hits"]), 1, res_pkg)
            self.assertIn("PackageCache/com.unity.cinemachine@3.1.6", uapi.render(res_pkg))

            # Calling unity_api_lookup marks Opened.engine_checked = True
            opened = cl.Opened()
            self.assertFalse(opened.engine_checked)
            opened.call("unity_api_lookup", {"query": "MonoBehaviour.OnDestroy"}, str(r))
            self.assertTrue(opened.engine_checked)

    def test_v051_live_polish_claims_license_and_logwarning(self):
        tr = self.dk._m("trim")
        cl = self.dk._m("claims")
        uprof = self.dk._m("profiles").unity
        # 1) Unity exit 198 license detection works even when wrapped in shell echo (returncode=0) or cat *.log
        out_lic = tr.process_output(
            "cat /tmp/SaveManagerTests.log",
            "No valid Unity Editor license found. Please activate your license.\n"
            "Exiting without the bug reporter. Application will terminate with return code 198\n",
            0,
        )
        self.assertIsNotNone(out_lic)
        self.assertIn("198", out_lic)
        self.assertRegex(out_lic, r"Unity Hub|라이선스")
        out_lic2 = tr.process_output(
            '"C:/Program Files/Unity/Hub/Editor/6000.3.14f1/Editor/Unity.exe" -batchmode -runTests; echo EXIT:$?',
            "EXIT:198\n[Licensing::Module] Error: Access token is unavailable; failed to update\n",
            0,
        )
        self.assertIsNotNone(out_lic2)
        self.assertIn("198", out_lic2)
        # But grep over source code must not trigger license hint
        out_grep = tr.process_output(
            'grep -rn "return code 198" plugins/',
            "plugins/dev-kit/devkit/trim.py:42: terminate with return code 198",
            0,
        )
        self.assertIsNone(out_grep)

        # 2) Debug.LogWarning is not flagged as stray debug print, Debug.Log still is
        dbg_re = re.compile(uprof.DEBUG)
        self.assertIsNone(dbg_re.search('Debug.LogWarning("[Save] cleanup failed");'))
        self.assertIsNotNone(dbg_re.search('Debug.Log("hello");'))

        # 3) claims.note suppresses asset warning when the referencing scene/prefab is already explicitly named in the answer
        with tempfile.TemporaryDirectory() as td:
            r = Path(td)
            base = self._make_unity_project(r, sub="Game", version="6000.3.14f1")
            g_note = "a1b2c3d4e5f60718293a4b5c6d7e8f01"
            (base / "Assets" / "Scripts" / "CircleNote.cs").write_text("public class CircleNote : MonoBehaviour {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "CircleNote.cs.meta").write_text(f"fileFormatVersion: 2\nguid: {g_note}\n", encoding="utf-8")
            (base / "Assets" / "Scenes").mkdir(parents=True, exist_ok=True)
            (base / "Assets" / "Scenes" / "0.unity").write_text(
                f"%YAML 1.1\n--- !u!114 &1\nMonoBehaviour:\n  m_Script: {{fileID: 11500000, guid: {g_note}, type: 3}}\n",
                encoding="utf-8",
            )
            self._init_git(r)
            self._commit_all(r)
            # Without mentioning 0.unity -> warns!
            n_miss = cl.note("CircleNote는 미사용이므로 삭제한다.", r, {}, None, False, 5.0)
            self.assertIsNotNone(n_miss)
            self.assertIn("0.unity", n_miss)
            # When 0.unity IS explicitly cited and handled -> no false positive!
            n_known = cl.note(
                "CircleNote는 미사용이지만 0.unity에서 참조한다. 먼저 0.unity를 삭제하고 CircleNote를 삭제한다.",
                r, {}, None, False, 5.0,
            )
            self.assertIsNone(n_known, f"Unexpected false positive: {n_known}")


class TestV052FixesAndPolish(unittest.TestCase):
    """Regression suite for v0.5.2 (Phases 1-4): P0 Unity fixes, Unreal & autoindex fixes,
    quicklint expansions, Unity tool discovery, claims particle parsing, canonical kinds & i18n."""

    @classmethod
    def setUpClass(cls):
        cls.dk = _load("devkit_v052_test", PLUGINS / "dev-kit" / "__init__.py")
        cls.ua = _load("uai_v052_test", PLUGINS / "unreal-autoindex" / "__init__.py")

    def _init_git(self, r: Path):
        subprocess.run(["git", "init", "-q"], cwd=str(r), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(r), check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(r), check=True)

    def _commit_all(self, r: Path, msg: str = "init"):
        subprocess.run(["git", "add", "-A"], cwd=str(r), check=True)
        subprocess.run(["git", "commit", "-q", "-m", msg], cwd=str(r), check=True)

    def _make_unity_project(self, root: Path, sub: str = "", version: str = "6000.3.14f1") -> Path:
        base = root / sub if sub else root
        (base / "ProjectSettings").mkdir(parents=True, exist_ok=True)
        (base / "Assets" / "Scripts").mkdir(parents=True, exist_ok=True)
        (base / "Packages").mkdir(parents=True, exist_ok=True)
        (base / "ProjectSettings" / "ProjectVersion.txt").write_text(
            f"m_EditorVersion: {version}\n", encoding="utf-8",
        )
        (base / "Packages" / "manifest.json").write_text(
            '{"dependencies": {"com.unity.test-framework": "1.4.5"}}\n', encoding="utf-8",
        )
        return base

    def test_v052_p0_unity_verify_case_nunit_xml_and_temp_path(self):
        vf = self.dk._m("verify")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td) / "repo"
            base = self._make_unity_project(r, sub="Game")
            (base / "Assets" / "Scripts" / "A.cs").write_text("public class A {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "A.cs.meta").write_text(
                "fileFormatVersion: 2\nguid: 11111111111111111111111111111111\n", encoding="utf-8",
            )
            (r / "Game.sln").write_text("Microsoft Visual Studio Solution File\n", encoding="utf-8")
            self._init_git(r)
            self._commit_all(r)

            fake_unity = Path(td) / "Unity.exe"
            fake_unity.write_text("", encoding="utf-8")
            cmd, how = vf.detect(r, "test", {"unity_editor": str(fake_unity)})
            self.assertIn("-runTests", cmd)
            self.assertNotIn("dotnet test", cmd)
            self.assertNotIn("Game/Temp/", cmd.replace("\\", "/"))
            self.assertIn("TestResults-EditMode.xml", cmd)

            xml = Path(td) / "TestResults-EditMode.xml"
            xml.write_text(
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<test-run total="3" passed="2" failed="1" skipped="0">\n'
                '  <test-case fullname="Tests.SaveTests.SaveWorks" result="Passed" />\n'
                '  <test-case fullname="Tests.SaveTests.BackupWorks" result="Passed" />\n'
                '  <test-case fullname="Tests.SaveTests.CorruptFails" result="Failed">\n'
                '    <failure><message>Expected true</message></failure>\n'
                '  </test-case>\n'
                '</test-run>\n',
                encoding="utf-8",
            )
            res = vf.analyze(
                "Batchmode log without test counts\n",
                1,
                command=f'"{fake_unity}" -batchmode -runTests -testResults "{xml}"',
                repo=r,
            )
            self.assertEqual(res["passed"], 2)
            self.assertEqual(res["failed_count"], 1)
            self.assertIn("Tests.SaveTests.CorruptFails", res["failed"])
            self.assertIn("unity_tests", res)

    def test_v052_p0_unity_refs_non_guid_text_cache_merge_and_utf16(self):
        urefs = self.dk._m("unityrefs")
        rf = self.dk._m("refs")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td) / "repo"
            base = self._make_unity_project(r)
            g1 = "11111111222222223333333344444441"
            g2 = "11111111222222223333333344444442"
            (base / "Assets" / "Scripts" / "One.cs").write_text("public class One {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "One.cs.meta").write_text(f"fileFormatVersion: 2\nguid: {g1}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "Two.cs").write_text("public class Two {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "Two.cs.meta").write_text(f"fileFormatVersion: 2\nguid: {g2}\n", encoding="utf-8")
            (base / "Assets" / "Prefabs").mkdir(parents=True, exist_ok=True)
            # UTF-16 LE BOM YAML prefab
            utf16_prefab = base / "Assets" / "Prefabs" / "Wide.prefab"
            utf16_prefab.write_bytes(
                (f"%YAML 1.1\n--- !u!114 &1\nMonoBehaviour:\n  m_Script: {{fileID: 11500000, guid: {g1}, type: 3}}\n"
                 "  m_MethodName: OnSpecialClick\n").encode("utf-16")
            )
            # Plain YAML material with custom shader token (non-GUID query target)
            (base / "Assets" / "Mat.mat").write_text(
                "%YAML 1.1\nMaterial:\n  m_Name: CustomMat\n  m_ShaderTag: SpecialLitShaderToken\n",
                encoding="utf-8",
            )
            self._init_git(r)
            self._commit_all(r)
            listed = sorted(str(p.relative_to(r)).replace("\\", "/") for p in r.rglob("*") if p.is_file() and ".git" not in p.parts)

            # Full build then subset call -> subset must NOT wipe full cache on disk!
            full_map = urefs.load_guid_map(r, listed)
            self.assertIn("Assets/Scripts/One.cs", full_map)
            self.assertIn("Assets/Scripts/Two.cs", full_map)
            sub_map = urefs.load_guid_map(r, ["Assets/Scripts/One.cs", "Assets/Scripts/One.cs.meta"])
            self.assertIn("Assets/Scripts/One.cs", sub_map)
            cached_guids = json.loads((self.dk._m("gitio").state_dir(r) / "unity-guids.json").read_text(encoding="utf-8"))
            self.assertIn("Assets/Scripts/Two.cs.meta", cached_guids["items"])

            # UTF-16 prefab indexed cleanly
            items, total, unread = urefs.update_asset_index(r, listed, time.time() + 10.0)
            self.assertEqual(unread, 0)
            self.assertIn(g1, items["Assets/Prefabs/Wide.prefab"][2])
            self.assertIn("OnSpecialClick", items["Assets/Prefabs/Wide.prefab"][3])
            # Subset update preserves untouched existing asset entries on disk
            urefs.update_asset_index(r, ["Assets/Mat.mat"], time.time() + 10.0)
            cached_assets = json.loads((self.dk._m("gitio").state_dir(r) / "unity-asset-index.json").read_text(encoding="utf-8"))
            self.assertIn("Assets/Prefabs/Wide.prefab", cached_assets["items"])

            # Non-GUID text query still searches Unity text assets
            res = rf.symbol_refs(r, {}, "SpecialLitShaderToken", assets=True, keep=False)
            self.assertIn("Assets/Mat.mat", res["assets"]["hits"])

    def test_v052_p0_delorder_csharp_member_and_unityevent_precision(self):
        do = self.dk._m("delorder")
        rm = self.dk._m("repomap")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td) / "repo"
            base = self._make_unity_project(r)
            g_old = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
            g_other = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
            (base / "Assets" / "Scripts" / "Judgement.cs").write_text(
                "public enum Judgement { Good, Bad }\n", encoding="utf-8",
            )
            (base / "Assets" / "Scripts" / "Judgement.cs.meta").write_text(
                f"fileFormatVersion: 2\nguid: {g_old}\n", encoding="utf-8",
            )
            (base / "Assets" / "Scripts" / "CraftFlow.cs").write_text(
                "public enum CraftJudgement { Perfect, Fail }\n"
                "public class CraftFlow {\n"
                "    public CraftJudgement Judgement { get; private set; }\n"
                "    public void Awake() {}\n"
                "}\n",
                encoding="utf-8",
            )
            (base / "Assets" / "Scripts" / "CraftFlow.cs.meta").write_text(
                f"fileFormatVersion: 2\nguid: {g_other}\n", encoding="utf-8",
            )
            (base / "Assets" / "Scripts" / "OldHandler.cs").write_text(
                "public class OldHandler {\n"
                "    public void Awake() {}\n"
                "    public void Init() {}\n"
                "    public void HandleRareAction() {}\n"
                "}\n",
                encoding="utf-8",
            )
            (base / "Assets" / "Scripts" / "OldHandler.cs.meta").write_text(
                f"fileFormatVersion: 2\nguid: {g_old}\n", encoding="utf-8",
            )
            (base / "Assets" / "Scenes").mkdir(parents=True, exist_ok=True)
            # Unrelated scene calls Awake & HandleRareAction on g_other (NOT g_old)
            (base / "Assets" / "Scenes" / "Other.unity").write_text(
                f"%YAML 1.1\n--- !u!114 &1\nMonoBehaviour:\n  m_Script: {{fileID: 11500000, guid: {g_other}, type: 3}}\n"
                "  m_MethodName: Awake\n  m_MethodName: HandleRareAction\n",
                encoding="utf-8",
            )
            # Scene that DOES reference g_old + HandleRareAction
            (base / "Assets" / "Scenes" / "Real.unity").write_text(
                f"%YAML 1.1\n--- !u!114 &1\nMonoBehaviour:\n  m_Script: {{fileID: 11500000, guid: {g_old}, type: 3}}\n"
                "  m_MethodName: HandleRareAction\n",
                encoding="utf-8",
            )
            self._init_git(r)
            self._commit_all(r)
            data = rm.load(r, {}, rebuild=True)

            # 1) `public CraftJudgement Judgement` must NOT depend on Judgement.cs
            imp_j = do.remove_impact(r, {}, ["Assets/Scripts/Judgement.cs"], time.time() + 10.0)
            self.assertNotIn("Assets/Scripts/CraftFlow.cs", imp_j["outside"], imp_j["outside"])

            # 2) UnityEvent check: skips Awake/Init and skips Other.unity (wrong GUID), catches Real.unity
            imp_h = do.remove_impact(r, {}, ["Assets/Scripts/OldHandler.cs"], time.time() + 10.0)
            ev_hits = imp_h["assets"].get("UnityEvent:HandleRareAction", [])
            self.assertIn("Assets/Scenes/Real.unity", ev_hits)
            self.assertNotIn("Assets/Scenes/Other.unity", ev_hits)
            self.assertNotIn("UnityEvent:Awake", imp_h["assets"])
            self.assertNotIn("UnityEvent:Init", imp_h["assets"])

    def test_v052_p0_gate_unity_meta_new_file_and_unpaired_move(self):
        gt = self.dk._m("gate")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td) / "repo"
            base = self._make_unity_project(r, sub="Sub/Game")
            (base / "Assets" / "Scripts" / "Old.cs").write_text("public class Old {}\n", encoding="utf-8")
            (base / "Assets" / "Scripts" / "Old.cs.meta").write_text(
                "fileFormatVersion: 2\nguid: 11111111111111111111111111111111\n", encoding="utf-8",
            )
            self._init_git(r)
            self._commit_all(r)

            # Case 1: New .cs added without .meta -> warns
            (base / "Assets" / "Scripts" / "BrandNew.cs").write_text("public class BrandNew {}\n", encoding="utf-8")
            subprocess.run(["git", "add", "Sub/Game/Assets/Scripts/BrandNew.cs"], cwd=str(r), check=True)
            res1 = gt.evaluate(r, {}, source="test")
            meta1 = [f for f in res1["findings"] if f["item"] == "unity_meta"]
            self.assertTrue(any("BrandNew.cs" in f["file"] for f in meta1), meta1)

            # Adding its .meta clears the warning
            (base / "Assets" / "Scripts" / "BrandNew.cs.meta").write_text(
                "fileFormatVersion: 2\nguid: 22222222222222222222222222222222\n", encoding="utf-8",
            )
            subprocess.run(["git", "add", "Sub/Game/Assets/Scripts/BrandNew.cs.meta"], cwd=str(r), check=True)
            res2 = gt.evaluate(r, {}, source="test")
            self.assertFalse(any("BrandNew.cs" in f["file"] for f in res2["findings"] if f["item"] == "unity_meta"))

            # Case 2: Unpaired D+A move (git rm Old.cs + add Moved/Old.cs with new content, leaving Old.cs.meta behind)
            (base / "Assets" / "Scripts" / "Moved").mkdir(parents=True, exist_ok=True)
            (base / "Assets" / "Scripts" / "Old.cs").unlink()
            (base / "Assets" / "Scripts" / "Moved" / "Old.cs").write_text(
                "public class Old { public int X; public int Y; public int Z; }\n", encoding="utf-8",
            )
            subprocess.run(["git", "add", "-A"], cwd=str(r), check=True)
            res3 = gt.evaluate(r, {}, source="test")
            meta3 = [f for f in res3["findings"] if f["item"] == "unity_meta"]
            self.assertTrue(len(meta3) >= 1, meta3)

    def test_v052_p1_unreal_subfolder_launcher_nongit_ubt_includes_and_lfs(self):
        uc = self.dk._m("uecrash")
        uprof = self.dk._m("profiles").unreal
        tr = self.dk._m("trim")
        inc = self.dk._m("includes")
        dt = self.dk._m("deltypes")
        with tempfile.TemporaryDirectory() as td:
            r = Path(td) / "ws"
            sub = r / "GameProj"
            (sub / "Source" / "GameProj").mkdir(parents=True, exist_ok=True)
            (sub / "Content").mkdir(parents=True, exist_ok=True)
            (sub / "GameProj.uproject").write_text('{"FileVersion": 3, "EngineAssociation": "5.8"}\n', encoding="utf-8")
            (sub / "Source" / "GameProj" / "MyTest.cpp").write_text(
                'IMPLEMENT_SIMPLE_AUTOMATION_TEST(FMyT, "MyGame.Save.Basic", EAutomationTestFlags::EditorContext)\n',
                encoding="utf-8",
            )
            # 1) uecrash finds nested .uproject
            self.assertEqual(uc.find_ue_project_root(r).resolve(), sub.resolve())
            # 2) non-git test_filter fallback finds MyGame
            self.assertEqual(
                uprof.test_filter(r, ["GameProj/GameProj.uproject", "GameProj/Source/GameProj/MyTest.cpp"]),
                "MyGame",
            )
            # 3) _launcher_engines parses LauncherInstalled.dat
            from unittest import mock
            eng_dir = Path(td) / "CustomUE58"
            (eng_dir / "Engine" / "Build" / "BatchFiles").mkdir(parents=True, exist_ok=True)
            (eng_dir / "Engine" / "Build" / "BatchFiles" / "Build.bat").write_text("", encoding="utf-8")
            (eng_dir / "Engine" / "Build" / "Build.version").write_text(
                '{"MajorVersion": 5, "MinorVersion": 8, "PatchVersion": 1}\n', encoding="utf-8",
            )
            ld = Path(td) / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"
            ld.parent.mkdir(parents=True, exist_ok=True)
            ld.write_text(
                json.dumps({"InstallationList": [{"InstallLocation": str(eng_dir), "AppName": "UE_5.8"}]}),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"PROGRAMDATA": str(td)}):
                found = uprof._launcher_engines()
            if os.name == "nt":
                self.assertIn("5.8", found)
                self.assertEqual(found["5.8"].resolve(), eng_dir.resolve())

            # 4) trim detects UBT lock & Live Coding active
            ubt_out = tr.process_output(
                "Build.bat GameEditor Win64 Development",
                "Log file: UBT.txt\nA conflicting instance of UnrealBuildTool is already running.\n",
                1,
            )
            self.assertIsNotNone(ubt_out)
            self.assertRegex(ubt_out, r"UnrealBuildTool|Live Coding")
            lc_out = tr.process_output(
                "Build.bat GameEditor Win64 Development",
                "Unable to build while Live Coding is active. Exit the editor and game, or press Ctrl+Alt+F11.\n",
                1,
            )
            self.assertIsNotNone(lc_out)
            self.assertRegex(lc_out, r"Live Coding|Ctrl\+Alt\+F11")

            # 5) includes.included() skips non-host #if PLATFORM_* blocks
            src = (
                '#include "CoreMinimal.h"\n'
                '#if PLATFORM_LINUX\n'
                '#include "Linux/LinuxOnly.h"\n'
                '#endif\n'
                '#include "Game/Real.h"\n'
            )
            incs = [h for _, h in inc.included(src)]
            self.assertIn("CoreMinimal.h", incs)
            self.assertIn("Game/Real.h", incs)
            if os.name == "nt":
                self.assertNotIn("Linux/LinuxOnly.h", incs)

            # 6) deltypes.asset_users skips Git LFS pointer files without counting unread/late
            lfs = sub / "Content" / "BigAsset.uasset"
            lfs.write_text(
                "version https://git-lfs.github.com/spec/v1\n"
                "oid sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
                "size 123456\n",
                encoding="utf-8",
            )
            res_dt = dt.asset_users(
                r,
                ["GameProj/Content/BigAsset.uasset"],
                {"AHero": ("Hero", "/Script/GameProj", "")},
                time.time() + 10.0,
            )
            self.assertEqual(res_dt["unread"], 0)
            self.assertFalse(res_dt["late"])

    def test_v052_p1_unreal_autoindex_subfolder_guid_posix_and_subagent(self):
        from unittest import mock
        det = self.ua._det
        idx = self.ua._idx
        gui = self.ua._gui
        with tempfile.TemporaryDirectory() as td:
            r = Path(td) / "ws"
            sub = r / "NestedUE"
            sub.mkdir(parents=True, exist_ok=True)
            up = sub / "Demo.uproject"
            up.write_text('{"FileVersion": 3, "EngineAssociation": "{12345678-ABCD-1234-ABCD-1234567890AB}"}\n', encoding="utf-8")
            # 1) subfolder .uproject discovery
            self.assertEqual(det._uproject_for_dir(r).resolve(), up.resolve())
            # 2) POSIX path regex recognition
            self.assertTrue(det._WIN_PATH.search("check /Users/dev/Demo/Demo.uproject please"))
            self.assertTrue(det._WIN_PATH.search("check /home/dev/proj/Source/A.cpp please"))
            # 3) {GUID} source-build EngineAssociation resolved via Build.version
            eng = Path(td) / "UE_Source"
            (eng / "Engine" / "Build").mkdir(parents=True, exist_ok=True)
            (eng / "Engine" / "Build" / "Build.version").write_text(
                '{"MajorVersion": 5, "MinorVersion": 8, "PatchVersion": 0}\n', encoding="utf-8",
            )
            with mock.patch.object(idx.h, "_engine_dir", return_value=eng):
                self.assertEqual(idx._assoc_version(up), "5.8")
            # 4) subagent hook runs read-only without spawning background indexing
            self.assertTrue(callable(gui.on_pre_llm_call))
            src_guidance = Path(gui.__file__).read_text(encoding="utf-8")
            self.assertIn("if parent_session_id:", src_guidance)
            self.assertIn("Subagents stay read-only", src_guidance)
            # 5) on_pre_tool_call short-circuits immediately for non-RAG tools without scanning workspace
            cg = self.ua._cg
            with mock.patch.object(cg.h, "_workspace_context", side_effect=AssertionError("must not scan workspace")):
                self.assertIsNone(cg.on_pre_tool_call("terminal", {"command": "ls"}, session_id="s1"))
                self.assertIsNone(cg.on_pre_tool_call("read_file", {"path": "a.cs"}, session_id="s1"))
            # 6) _uproject_for_dir skips Unity projects (ProjectSettings/ProjectVersion.txt) and Library/
            u_ws = Path(td) / "unity_ws"
            (u_ws / "Game" / "ProjectSettings").mkdir(parents=True, exist_ok=True)
            (u_ws / "Game" / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.3.14f1\n", encoding="utf-8")
            (u_ws / "Game" / "Library" / "Fake.uproject").parent.mkdir(parents=True, exist_ok=True)
            (u_ws / "Game" / "Library" / "Fake.uproject").write_text("{}", encoding="utf-8")
            self.assertIsNone(det._uproject_for_dir(u_ws))
            self.assertTrue(det._is_non_unreal_engine_dir(u_ws))
            # 7) detect_projects inside a Unity workspace ignores incidental Unreal project name mentions
            with mock.patch.object(det.h, "_catalog", return_value=[up]):
                projs_casual, sig_casual = det.detect_projects(
                    "NestedUE 폴더가 아니라 여기 유니티 스크립트 봐줘",
                    workspace_dir=u_ws, workspace_uproject=None,
                )
                self.assertEqual(projs_casual, [])
                self.assertFalse(sig_casual)
                # Explicit Unreal signal still resolves it
                projs_ue, sig_ue = det.detect_projects(
                    "언리얼 NestedUE 프로젝트의 AActor 코드 확인해줘",
                    workspace_dir=u_ws, workspace_uproject=None,
                )
                self.assertEqual([p.resolve() for p in projs_ue], [up.resolve()])
                self.assertTrue(sig_ue)

    def test_v052_p3_workspace_env_classification_banner(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1) Unreal workspace -> Unreal banner forbidding Unity tools
            ue_dir = root / "ue_ws"
            (ue_dir / "MyGame").mkdir(parents=True)
            (ue_dir / "MyGame" / "MyGame.uproject").write_text('{"FileVersion": 3, "EngineAssociation": "5.8"}\n', encoding="utf-8")
            b_ue = self.dk._workspace_env_banner(str(ue_dir), ue_dir, {})
            self.assertIsNotNone(b_ue)
            self.assertIn("Unreal Engine 5.8", b_ue)
            self.assertIn("unity_api_lookup", b_ue)

            # 2) Unity workspace -> Unity banner forbidding Unreal tools & dotnet build
            u_dir = root / "unity_ws"
            self._make_unity_project(u_dir, sub="Client", version="6000.3.14f1")
            b_u = self.dk._workspace_env_banner(str(u_dir), u_dir, {})
            self.assertIsNotNone(b_u)
            self.assertIn("Unity 6000.3.14f1", b_u)
            self.assertIn("unreal_project_index", b_u)
            self.assertIn("unity_api_lookup", b_u)

            # 3) Godot workspace -> Godot banner forbidding Unreal & Unity tools
            gd_dir = root / "godot_ws"
            gd_dir.mkdir()
            (gd_dir / "project.godot").write_text("[application]\n", encoding="utf-8")
            b_gd = self.dk._workspace_env_banner(str(gd_dir), gd_dir, {})
            self.assertIsNotNone(b_gd)
            self.assertIn("Godot", b_gd)
            self.assertIn("unreal_project_index", b_gd)

            # 4) General git repo -> General project banner forbidding Unreal & Unity tools
            gen_dir = root / "web_repo"
            gen_dir.mkdir()
            (gen_dir / "app.py").write_text("print('hi')\n", encoding="utf-8")
            self._init_git(gen_dir)
            self._commit_all(gen_dir)
            b_gen = self.dk._workspace_env_banner(str(gen_dir), gen_dir, {})
            self.assertIsNotNone(b_gen)
            self.assertRegex(b_gen, r"일반 프로젝트|General project")
            self.assertIn("unreal_project_index", b_gen)

            # 5) Plain non-git folder -> Plain folder banner forbidding Unreal & Unity tools
            plain_dir = root / "plain_notes"
            plain_dir.mkdir()
            (plain_dir / "notes.txt").write_text("hello\n", encoding="utf-8")
            b_plain = self.dk._workspace_env_banner(str(plain_dir), None, {})
            self.assertIsNotNone(b_plain)
            self.assertRegex(b_plain, r"일반 폴더|Plain folder")
            self.assertIn("unreal_project_index", b_plain)

            # 6) Home folder (too broad) -> None (never injects spurious banner)
            self.assertIsNone(self.dk._workspace_env_banner(str(Path.home()), None, {}))

    def test_v052_p2_quicklint_ue_unity_multi_warning_and_unity_api_hint(self):
        ql = self.dk._m("quicklint")
        tr = self.dk._m("trim")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # 1) UE C++ header rules + multi-warning collection
            bad_ue = d / "BadUE.h"
            bad_ue.write_text(
                '#pragma once\n'
                '#include "BadUE.generated.h"\n'
                '#include "Extra.h"\n'
                'UCLASS()\n'
                'class AMyActor : public AActor {\n'
                'public:\n'
                '    int32 Hp;\n'
                '};\n',
                encoding="utf-8",
            )
            w_ue = ql.check_file(bad_ue, {"quicklint": "on"})
            self.assertIsNotNone(w_ue)
            self.assertIn(".generated.h", w_ue)
            self.assertIn("GENERATED_BODY", w_ue)

            # Forward decl UCLASS/USTRUCT must NOT false-fire
            fwd_ue = d / "FwdUE.h"
            fwd_ue.write_text("#pragma once\nclass AMyActor;\nstruct FMyStruct;\n", encoding="utf-8")
            self.assertIsNone(ql.check_file(fwd_ue, {"quicklint": "on"}))

            # UE_LOG missing TEXT() & FName without *ToString()
            bad_log = d / "BadLog2.cpp"
            bad_log.write_text(
                'void Test(FName RowName) {\n'
                '    UE_LOG(LogTemp, Warning, "Row=%s", RowName);\n'
                '    UE_LOG(LogTemp, Warning, TEXT("Row=%s"), RowName);\n'
                '}\n',
                encoding="utf-8",
            )
            w_log = ql.check_file(bad_log, {"quicklint": "on"})
            self.assertIsNotNone(w_log)
            self.assertIn("TEXT(", w_log)
            self.assertIn("FName", w_log)

            # 2) Unity C# quicklint: CS0104 Object ambiguity, multi-MonoBehaviour, GetComponent<Rigidbody2D>().velocity
            u_repo = d / "uproj"
            base = self._make_unity_project(u_repo, version="6000.3.14f1")
            cs_bad = base / "Assets" / "Scripts" / "MultiBad.cs"
            cs_bad.write_text(
                "using System;\n"
                "using UnityEngine;\n"
                "public class FirstComp : MonoBehaviour {\n"
                "    void Test(GameObject go) {\n"
                "        Object.DestroyImmediate(go);\n"
                "        GetComponent<Rigidbody2D>().velocity = Vector2.zero;\n"
                "    }\n"
                "}\n"
                "public class SecondComp : MonoBehaviour {}\n",
                encoding="utf-8",
            )
            w_cs = ql.check_file(cs_bad, {"quicklint": "on"})
            self.assertIsNotNone(w_cs)
            self.assertIn("CS0104", w_cs)
            self.assertIn("MonoBehaviour", w_cs)
            self.assertIn("linearVelocity", w_cs)

            # With `using Object = UnityEngine.Object;` CS0104 must NOT fire
            cs_ok = base / "Assets" / "Scripts" / "CleanObj.cs"
            cs_ok.write_text(
                "using System;\n"
                "using UnityEngine;\n"
                "using Object = UnityEngine.Object;\n"
                "public class CleanObj : MonoBehaviour {\n"
                "    void Cleanup(GameObject go) { Object.DestroyImmediate(go); }\n"
                "}\n",
                encoding="utf-8",
            )
            self.assertIsNone(ql.check_file(cs_ok, {"quicklint": "on"}))

            # 3) Unity CS0246 error triggers unity_api_lookup tool_call hint
            err_log = (
                "Assets/Scripts/Foo.cs(12,5): error CS0246: The type or namespace name 'MissingApi' could not be found\n"
                + ("other line\n" * 60)
            )
            hint = tr.process_output("Unity.exe -batchmode -quit", err_log, 1, repo=u_repo)
            self.assertIsNotNone(hint)
            self.assertIn("unity_api_lookup", hint)

    def test_v052_p3_claims_korean_particle_canonical_kinds_and_tr_parity(self):
        cl = self.dk._m("claims")
        ac = self.dk._m("answercheck")
        lg = self.dk._m("lang")
        msg = self.dk._m("msg")
        en_mod = self.dk._m("en")

        # 1) claims.to_remove handles Korean particles directly attached to file extensions
        with tempfile.TemporaryDirectory() as td:
            r = Path(td) / "repo"
            (r / "Assets" / "Scripts").mkdir(parents=True, exist_ok=True)
            (r / "Assets" / "Scripts" / "CircleNote.cs").write_text("public class CircleNote {}\n", encoding="utf-8")
            (r / "Assets" / "Scripts" / "OldHelper.cs").write_text("public class OldHelper {}\n", encoding="utf-8")
            (r / "Assets" / "Scripts" / "KeepMe.cs").write_text("public class KeepMe {}\n", encoding="utf-8")
            listed = [
                "Assets/Scripts/CircleNote.cs",
                "Assets/Scripts/OldHelper.cs",
                "Assets/Scripts/KeepMe.cs",
            ]
            by = ac._index(listed)
            for pos in (
                "CircleNote.cs는 미사용이므로 삭제합니다.",
                "## 삭제할 파일\n- CircleNote.cs는 미사용이므로 삭제합니다.",
                "- 삭제: CircleNote.cs는 미사용입니다.",
                "Assets/Scripts/CircleNote.cs를 삭제합니다.",
            ):
                with self.subTest(pos=pos):
                    self.assertIn("Assets/Scripts/CircleNote.cs", cl.to_remove(r, pos, by))
            for neg in (
                "KeepMe.cs에서 OldHelper 호출을 삭제합니다.",
                "KeepMe.cs의 안 쓰는 using 줄만 제거합니다.",
                "KeepMe.cs는 삭제하지 않고 유지합니다.",
            ):
                with self.subTest(neg=neg):
                    self.assertNotIn("Assets/Scripts/KeepMe.cs", cl.to_remove(r, neg, by))

        # 2) Canonical English internal kinds + localized display labels
        self.assertEqual(lg.kind_of("src/foo.cpp"), "code")
        self.assertEqual(lg.kind_of("tests/test_foo.py"), "test")
        self.assertEqual(lg.kind_of("Config/DefaultGame.ini"), "settings")
        self.assertEqual(lg.kind_of("build.ps1"), "script")
        self.assertEqual(lg.kind_of("README.md"), "document")
        self.assertEqual(lg.kind_of("asset.uasset", binary=True), "binary")
        prev = os.environ.get("DEVKIT_LANG")
        try:
            os.environ["DEVKIT_LANG"] = "ko"
            self.assertEqual(msg.kind_label("code"), "코드")
            self.assertEqual(msg.kind_label("test", plural=True), "테스트")
            os.environ["DEVKIT_LANG"] = "en"
            self.assertEqual(msg.kind_label("code"), "code")
            self.assertEqual(msg.kind_label("test"), "test")
            self.assertEqual(msg.kind_label("test", plural=True), "tests")
        finally:
            if prev is None:
                os.environ.pop("DEVKIT_LANG", None)
            else:
                os.environ["DEVKIT_LANG"] = prev

        # 3) Every static tr("...") call in devkit has a translation in en.EN
        import ast
        missing = []
        devkit_dir = ROOT / "plugins" / "dev-kit" / "devkit"
        for p in sorted(devkit_dir.rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr":
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        if node.args[0].value not in en_mod.EN:
                            missing.append((p.name, node.lineno, node.args[0].value))
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
