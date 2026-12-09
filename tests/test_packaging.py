"""Packaging metadata stays consistent: one version source, a valid licence string, working entry points."""
import importlib
import re
import sys
import unittest
from pathlib import Path

import agentops

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = (ROOT / "pyproject.toml").read_text(encoding="utf-8")


try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # Python 3.10: the standard library has no TOML parser; fall back to text checks
    tomllib = None
META = tomllib.loads(PYPROJECT) if tomllib else None


class Packaging(unittest.TestCase):
    def test_version_is_a_plain_release_number(self):
        self.assertRegex(agentops.__version__, r"^\d+\.\d+\.\d+$")

    def test_version_has_one_source(self):
        # pyproject must read the version from the package, never carry its own copy
        if tomllib:
            self.assertEqual(META["project"]["dynamic"], ["version"])
            self.assertNotIn("version", META["project"])
            self.assertEqual(META["tool"]["setuptools"]["dynamic"]["version"], {"attr": "agentops.__version__"})
        else:
            self.assertIn('dynamic = ["version"]', PYPROJECT)
            self.assertIn('version = { attr = "agentops.__version__" }', PYPROJECT)
            self.assertIsNone(re.search(r'^version\s*=\s*"', PYPROJECT, re.M))

    def test_servers_report_the_package_version(self):
        from agentops.adapters import mcp_gateway
        from agentops.bridge import server
        self.assertEqual(mcp_gateway.SERVER_INFO["version"], agentops.__version__)
        self.assertEqual(server.SERVER_INFO["version"], agentops.__version__)

    def test_licence_is_an_spdx_string(self):
        if tomllib:
            self.assertEqual(META["project"]["license"], "MIT")
        else:
            self.assertRegex(PYPROJECT, r'(?m)^license = "MIT"$')
        self.assertTrue((ROOT / "LICENSE").exists())

    def test_template_ships_as_package_data(self):
        from agentops.mail.builder import TEMPLATE_PATH
        self.assertTrue(Path(TEMPLATE_PATH).exists())
        if tomllib:
            self.assertEqual(META["tool"]["setuptools"]["package-data"]["agentops.mail"], ["template.html"])
        else:
            self.assertIn('"agentops.mail" = ["template.html"]', PYPROJECT)

    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11+")
    def test_metadata_parses_and_entry_points_resolve(self):
        meta = META["project"]
        self.assertEqual(meta["dependencies"], [])  # standard library only
        self.assertIn("psutil>=5.9", meta["optional-dependencies"]["machine_guard"])
        for name, target in meta["scripts"].items():
            mod, func = target.split(":")
            self.assertTrue(callable(getattr(importlib.import_module(mod), func)), name)

    def test_readme_sample_summary_lines_agree(self):
        lines = [l for l in (ROOT / "docs" / "USAGE.md").read_text(encoding="utf-8").splitlines() if l.startswith("Summary: ")]
        self.assertGreaterEqual(len(lines), 2)
        self.assertEqual(len(set(lines)), 1, lines)


if __name__ == "__main__":
    unittest.main()
