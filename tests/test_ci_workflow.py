"""The CI workflow keeps its exit codes: no step runs several commands in one multi-line `run:` block.

On the Windows job the default shell is PowerShell, which reports only the last command's exit code from such a block,
so an earlier failing command would pass unnoticed.
"""
import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


@unittest.skipUnless(WORKFLOW.exists(), "workflow file not present (for example in an installed copy)")
class Workflow(unittest.TestCase):
    def test_every_run_step_is_a_single_command(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"^\s*run:\s*[|>]", text, re.M), "multi-line run block found")
        self.assertGreaterEqual(len(re.findall(r"^\s*run:", text, re.M)), 8)

    def test_windows_job_still_present(self):
        self.assertIn("windows-latest", WORKFLOW.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
