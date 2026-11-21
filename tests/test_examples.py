"""The shipped examples run end to end and keep their promises."""
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(script):
    return subprocess.run([sys.executable, str(ROOT / "examples" / script)], capture_output=True, text=True,
                          timeout=120, cwd=ROOT)


class Examples(unittest.TestCase):
    def test_gateway_demo_runs_one_side_effect(self):
        p = run("gateway_demo.py")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("REFUSED gate_execute after the change", p.stdout)
        self.assertIn("REFUSED gate_execute again (replay): digest already used", p.stdout)
        self.assertIn("side effects that actually ran upstream: 1", p.stdout)

    @unittest.skipUnless(importlib.util.find_spec("langgraph"), "langgraph not installed")
    def test_langgraph_example(self):
        p = run("langgraph_example.py")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Gate status: used", p.stdout)


if __name__ == "__main__":
    unittest.main()
