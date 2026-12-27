"""The install and uninstall scripts, run for real against a made-up Hermes home and a stand-in `hermes` command.

Nothing of this PC's Hermes is touched: every script gets the made-up home, and the shell test stops unless the
`hermes` it would call is the stand-in.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ("bug-verdict", "code-review", "dev-plan", "plan-preview")
ALL = "calculator,fresh-facts,dev-kit,unreal-autoindex"


def find_bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")                     # System32\bash.exe is WSL: another machine with its own files
    for base in ([Path(git).resolve().parents[1], Path(git).resolve().parents[2]] if git else []) + [Path("C:/Program Files/Git")]:
        if (base / "bin" / "bash.exe").is_file():
            return str(base / "bin" / "bash.exe")
    return None


class TestInstallers(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.box = Path(self._td.name).resolve()
        self.home, self.stub, self.log = self.box / "hermes home", self.box / "stub", self.box / "calls.txt"
        for d in (self.home, self.stub, self.box / "user"):
            d.mkdir()
        (self.home / "config.yaml").write_text("model: x\n", encoding="utf-8")
        (self.home / "SOUL.md").write_text("You are Hermes.\n", encoding="utf-8")
        (self.home / "toolkit").mkdir()
        (self.home / "toolkit" / "hcalc.py").write_text("# old\n", encoding="utf-8")
        stale = self.home / "plugins" / "unreal-autoindex" / "ue" / "scripts" / "no_longer_there.py"
        stale.parent.mkdir(parents=True)
        stale.write_text("", encoding="utf-8")
        # like the real one, it acts on HERMES_HOME and lists an enabled plugin in config.yaml
        (self.stub / "stub.py").write_text(
            "import os, sys\nhome, args = os.environ.get('HERMES_HOME', ''), sys.argv[1:]\n"
            "open(%r, 'a', encoding='utf-8').write(home + '|' + ' '.join(args) + '\\n')\n"
            "if args[:2] == ['plugins', 'enable'] and home:\n"
            "    open(os.path.join(home, 'config.yaml'), 'a', encoding='utf-8').write('  - ' + args[2] + '\\n')\n" % str(self.log), encoding="utf-8")
        sh = self.stub / "hermes"
        sh.write_bytes(('#!/usr/bin/env bash\nexec "%s" "%s" "$@"\n' % (Path(sys.executable).as_posix(), (self.stub / "stub.py").as_posix())).encode("utf-8"))
        sh.chmod(0o755)
        (self.stub / "hermes.cmd").write_bytes(('@"%s" "%s" %%*\r\n' % (sys.executable, self.stub / "stub.py")).encode("utf-8"))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES", "DEVKIT", "LC_")) and k != "LANG"}
        self.env.update(PATH=str(self.stub) + os.pathsep + os.environ["PATH"], HOME=str(self.box / "user"), USERPROFILE=str(self.box / "user"),
                        LOCALAPPDATA=str(self.box / "user"), LANG="en_US.UTF-8")

    def tearDown(self):
        self._td.cleanup()

    def run_ok(self, argv):
        cp = subprocess.run(argv, env=self.env, capture_output=True, stdin=subprocess.DEVNULL, timeout=240, cwd=str(self.box))
        out = (cp.stdout + cp.stderr).decode("utf-8", "replace")
        self.assertEqual(cp.returncode, 0, out)
        return out

    def check_installed(self, lang):
        for name in ALL.split(","):
            self.assertTrue((self.home / "plugins" / name / "plugin.yaml").is_file(), name)
        self.assertFalse((self.home / "plugins/unreal-autoindex/ue/scripts/no_longer_there.py").exists(), "a file of the old version stayed")
        self.assertEqual((self.home / "toolkit" / "hcalc.py").read_bytes(), (ROOT / "plugins/calculator/hcalc.py").read_bytes())
        for lp in ("dev-kit", "fresh-facts", "unreal-autoindex"):
            self.assertEqual((self.home / "plugins" / lp / "installed_lang").read_text(encoding="utf-8").strip(), lang, lp)
        for s in SKILLS:
            want = ROOT / "skills" / s / ("SKILL.en.md" if lang == "en" else "SKILL.md")
            self.assertEqual((self.home / "skills" / s / "SKILL.md").read_bytes(), want.read_bytes(), s)
            self.assertFalse((self.home / "skills" / s / "SKILL.en.md").exists())
        self.assertEqual((self.home / "SOUL.md").read_text(encoding="utf-8").count("JUDGE WORK BY EVIDENCE"), 1)
        old = [p for p in (self.home / "backups").rglob("hcalc.py") if p.parent.name == "toolkit"]
        self.assertIn("# old", [p.read_text(encoding="utf-8").strip() for p in old if p.stat().st_size < 20], "the replaced copy is in the backup")

    def check_removed(self):
        for name in ALL.split(","):
            self.assertFalse((self.home / "plugins" / name).exists(), name)
        for s in SKILLS:
            self.assertFalse((self.home / "skills" / s).exists(), s)
        self.assertTrue((self.home / "config.yaml").is_file())
        self.assertTrue((self.home / "toolkit" / "hcalc.py").is_file(), "the shared calculator is not the plugin's to remove")

    def calls(self):
        """What the scripts asked of hermes; every call has to be for the made-up home."""
        text = self.log.read_text(encoding="utf-8") if self.log.exists() else ""
        for line in text.splitlines():
            self.assertEqual(Path(line.split("|")[0]), self.home, line)
        return text

    def test_shell_scripts(self):
        bash = find_bash()
        if not bash:
            self.skipTest("no bash")
        found = self.run_ok([bash, "-c", 'cat "$(command -v hermes)"'])
        if "stub.py" not in found:
            self.skipTest("the stand-in hermes is not the one bash finds")
        for lang in ("ko", "en"):
            self.run_ok([bash, (ROOT / "install.sh").as_posix(), "--hermes-home", self.home.as_posix(), "--plugins", ALL, "--lock-skills", "yes"]
                        + (["--lang", "ko"] if lang == "ko" else []))              # en: from LANG
            self.check_installed(lang)
        for want in ("plugins enable dev-kit", "curator lock code-review"):
            self.assertIn(want, self.calls())
        self.run_ok([bash, (ROOT / "uninstall.sh").as_posix(), "--hermes-home", self.home.as_posix()])
        self.assertIn("plugins disable dev-kit", self.calls())
        self.check_removed()

    def test_two_shell_installs_in_one_second_keep_both_backups(self):
        bash = find_bash()
        if not bash or "stub.py" not in self.run_ok([bash, "-c", 'cat "$(command -v hermes)"']):
            self.skipTest("no bash with the stand-in hermes")
        date = self.stub / "date"
        date.write_bytes(b"#!/usr/bin/env bash\necho 20260101-000000\n")
        date.chmod(0o755)
        for _ in range(3):
            self.run_ok([bash, "-c", 'export PATH="$(dirname "$(command -v hermes)"):$PATH"; exec bash "$0" "$@"', (ROOT / "install.sh").as_posix(),
                         "--hermes-home", self.home.as_posix(), "--plugins", "calculator"])
        self.assertEqual(sorted(p.name for p in (self.home / "backups").iterdir()),
                         ["plugin-installer-20260101-000000" + x for x in ("", "-2", "-3")])

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_powershell_scripts(self):
        ps = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
        tail = ["-HermesHome", str(self.home), "-HermesExe", str(self.stub / "hermes.cmd"), "-Quiet", "-Restart", "no"]
        for lang in ("ko", "en"):
            self.run_ok(ps + [str(ROOT / "installer/install.ps1")] + tail + ["-Plugins", ALL, "-Lang", lang, "-BuildIndex", "no", "-Checkpoints", "no"])
            self.check_installed(lang)
        self.assertIn("plugins enable dev-kit", self.calls())
        self.run_ok(ps + [str(ROOT / "installer/uninstall.ps1")] + tail + ["-Plugins", ALL])
        self.check_removed()


class TestReleaseFiles(unittest.TestCase):
    def test_skill_documents_exist_in_both_languages(self):
        for s in SKILLS:
            ko, en = ((ROOT / "skills" / s / n).read_text(encoding="utf-8") for n in ("SKILL.md", "SKILL.en.md"))
            self.assertIn("name: " + s, en)
            fences = [t.count("```") for t in (ko, en)]
            heads = [sum(1 for line in t.split("\n") if line.startswith("#")) for t in (ko, en)]
            rows = [sum(1 for line in t.split("\n") if line.startswith("|")) for t in (ko, en)]
            self.assertEqual((fences[0], heads[0], rows[0]), (fences[1], heads[1], rows[1]), s + ": the two languages differ in structure")

    def test_the_search_server_bundle_is_complete(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("bundle_ue", str(ROOT / "tools" / "bundle_ue.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.check(), [])


if __name__ == "__main__":
    unittest.main()
