"""install.sh and install.ps1 keep their promises: pip is the only network use, no elevation, nothing outside the folder.

The static checks always run. The real install (which needs PyPI for pip) runs only when
AGENTOPS_TEST_INSTALL=1 and bash is available, because it creates a virtual environment and downloads setuptools.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SH = ROOT / "install.sh"
PS1 = ROOT / "install.ps1"

# anything that reaches the network other than pip, or raises rights
FORBIDDEN = [r"\bcurl\b", r"\bwget\b", r"Invoke-WebRequest", r"Invoke-RestMethod", r"\biwr\b", r"\birm\b",
             r"\bsudo\b", r"\bsu\b -", r"RunAs", r"Start-BitsTransfer", r"New-Object\s+Net\.WebClient", r"\bnc\b",
             r"\bSet-ExecutionPolicy\b", r"HKLM:|HKCU:", r"\bsetx\b", r"\bchmod\s+[0-7]*7[0-7]*\s+/", r"\brm\s+-rf\s+/(?!\S)"]


def code_lines(path):
    """Script text without comment-only lines, so the header may describe what is not done."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("#"):
            continue
        out.append(line)
    return "\n".join(out)


class StaticChecks(unittest.TestCase):
    def test_gitattributes_pins_script_line_endings(self):
        text = (ROOT / ".gitattributes").read_text(encoding="utf-8").split()
        self.assertIn("*.sh", text)
        self.assertIn("*.ps1", text)
        lines = [l.split() for l in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertIn(["*.sh", "text", "eol=lf"], lines)
        self.assertIn(["*.ps1", "text", "eol=crlf"], lines)

    def test_no_network_use_other_than_pip_and_no_elevation(self):
        for path in (SH, PS1):
            text = code_lines(path)
            for pat in FORBIDDEN:
                self.assertIsNone(re.search(pat, text), f"{path.name}: matches {pat}")

    def test_pip_is_called_without_a_cache_and_installs_the_repo_folder(self):
        self.assertRegex(SH.read_text(), r"pip install --no-cache-dir .*--editable \.")
        self.assertIn("'--no-cache-dir'", PS1.read_text())
        self.assertIn("'--editable'", PS1.read_text())

    def test_pip_cache_is_disabled_for_nested_pip_too(self):
        # --no-cache-dir alone is not enough: the pip that pip starts for the build environment would still cache
        self.assertIn("PIP_NO_CACHE_DIR=1", SH.read_text())
        self.assertIn("PIP_NO_CACHE_DIR = '1'", PS1.read_text())

    def test_both_scripts_check_for_python_3_10_and_run_the_demo(self):
        for path in (SH, PS1):
            text = path.read_text()
            self.assertIn("(3, 10)", text)
            self.assertIn("run_demo.py", text)
            self.assertIn(".venv", text)

    def test_next_steps_name_files_that_exist(self):
        for path in (SH, PS1):
            for rel in re.findall(r"(?:examples|docs|demo)[\\/][\w./\\-]+\.(?:py|md)", path.read_text()):
                self.assertTrue((ROOT / rel.replace("\\", "/")).exists(), f"{path.name} mentions missing {rel}")

    def test_next_steps_use_the_venv_python_and_do_not_need_an_activation_script(self):
        # Activate.ps1 fails under the default Restricted execution policy, so neither script sends the reader there
        for path in (SH, PS1):
            self.assertNotIn("activate", path.read_text().lower(), path.name)
        self.assertIn(r".\.venv\Scripts\python.exe examples\gateway_demo.py", PS1.read_text())
        self.assertIn(".venv/bin/python examples/gateway_demo.py", SH.read_text())

    def test_ps1_restores_session_state_and_cleans_up_in_finally(self):
        text = PS1.read_text()
        self.assertIn("Push-Location", text)
        finally_block = text[text.index("finally {"):text.index("if ($failed) { exit 1 }")]
        for needle in ("Pop-Location", "$env:TEMP = $oldTemp", "$env:TMP = $oldTmp", ".tmp-demo", "Remove-Item"):
            self.assertIn(needle, finally_block.replace("$tmpDir", ".tmp-demo"))
        self.assertIn("$createdVenv", finally_block)
        # TEMP/TMP are changed only after the saved copies exist
        self.assertLess(text.index("$oldTemp = $env:TEMP"), text.index("$env:TEMP = $tmpDir"))

    def test_sh_cleans_up_a_half_made_venv(self):
        self.assertIn("CREATED_VENV", SH.read_text())
        self.assertIn('rm -rf "$HERE/.venv"', SH.read_text())

    @unittest.skipUnless(os.name == "posix" and shutil.which("bash"),
                         "shell syntax is checked on POSIX hosts only (on Windows `bash` may be the WSL stub)")
    def test_install_sh_has_valid_syntax(self):
        p = subprocess.run(["bash", "-n", str(SH)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell (pwsh) not available")
    def test_install_ps1_parses(self):
        cmd = ("$e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               f"'{PS1}',[ref]$null,[ref]$e); if($e){{$e; exit 1}}")
        p = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "needs a POSIX host with bash")
class FailedInstall(unittest.TestCase):
    def test_failed_venv_creation_leaves_no_venv_and_no_temp_folder(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            copy, bindir = td / "repo", td / "bin"
            bindir.mkdir()
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", "*.egg-info", "build"))
            # a stand-in `python3`: passes the version probe, then fails half-way through creating the venv
            fake = bindir / "python3"
            fake.write_text("#!/bin/sh\n"
                            'if [ "$1" = "-c" ]; then exit 0; fi\n'
                            'if [ "$1" = "--version" ]; then echo "Python 3.99.0"; exit 0; fi\n'
                            'if [ "$1 $2" = "-m venv" ]; then mkdir -p "$3/lib"; exit 1; fi\n'
                            "exit 1\n", encoding="utf-8", newline="\n")
            fake.chmod(0o755)
            env = {"PATH": f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(td), "LANG": "C.UTF-8"}
            p = subprocess.run(["bash", str(copy / "install.sh")], capture_output=True, text=True, env=env, timeout=60,
                               cwd=td)
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertFalse((copy / ".venv").exists())
            self.assertFalse((copy / ".tmp-demo").exists())


@unittest.skipUnless(os.environ.get("AGENTOPS_TEST_INSTALL") == "1" and shutil.which("bash") and os.name == "posix",
                     "set AGENTOPS_TEST_INSTALL=1 to run the real install.sh (needs PyPI for pip)")
class RealInstall(unittest.TestCase):
    def test_install_sh_in_a_scratch_copy_touches_nothing_outside_it(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            copy, home = td / "repo", td / "home"
            home.mkdir()
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", "*.egg-info", "build"))
            env = {"PATH": os.environ["PATH"], "HOME": str(home), "LANG": "C.UTF-8"}
            for k in ("HTTPS_PROXY", "https_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT", "PIP_INDEX_URL",
                      "PIP_CONFIG_FILE"):
                if k in os.environ:
                    env[k] = os.environ[k]
            p = subprocess.run(["bash", str(copy / "install.sh")], capture_output=True, text=True, env=env,
                               timeout=600, cwd=td)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertIn("0 unexpected", p.stdout)
            self.assertIn("Next steps", p.stdout)
            self.assertTrue((copy / ".venv" / "bin" / "python").exists())
            self.assertFalse((copy / ".tmp-demo").exists())              # temporary demo folder cleaned up
            # nothing written to the home directory beyond what a bare `python3 -m venv` writes there on this host
            bare_home = td / "bare-home"
            bare_home.mkdir()
            subprocess.run([shutil.which("python3", path=env["PATH"]) or sys.executable, "-m", "venv", str(td / "bare-venv")],
                           env={**env, "HOME": str(bare_home)}, capture_output=True, timeout=120, cwd=td)
            self.assertEqual(sorted(x.name for x in home.iterdir()), sorted(x.name for x in bare_home.iterdir()))
            self.assertEqual(sorted(x.name for x in td.iterdir()), ["bare-home", "bare-venv", "home", "repo"])  # nothing else beside the copy
            again = subprocess.run(["bash", str(copy / "install.sh")], capture_output=True, text=True, env=env,
                                   timeout=600, cwd=td)
            self.assertEqual(again.returncode, 0, again.stdout + again.stderr)  # safe to run twice


if __name__ == "__main__":
    unittest.main()
