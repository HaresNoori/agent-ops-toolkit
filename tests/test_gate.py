import json
import secrets
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from agentops.gate import ApprovalGate, GateError, action_digest, action_package
from agentops.gate import cli

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class GateCore(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.key = secrets.token_bytes(32)
        self.clock = Clock()
        self.gate = ApprovalGate(self.td.name, key=self.key, clock=self.clock, ttl_seconds=3600)

    def tearDown(self):
        self.td.cleanup()

    def propose(self, **args):
        return self.gate.propose("create_ticket", args or {"title": "hello"}, "toy")

    def test_digest_is_canonical_over_argument_order(self):
        a = action_digest(action_package("t", {"a": 1, "b": [1, 2]}))
        b = action_digest(action_package("t", {"b": [1, 2], "a": 1}))
        self.assertEqual(a, b)

    def test_digest_binds_tool_args_upstream_and_definition(self):
        base = action_digest(action_package("t", {"a": 1}, "up", {"description": "x"}))
        for other in (action_package("u", {"a": 1}, "up", {"description": "x"}),
                      action_package("t", {"a": 2}, "up", {"description": "x"}),
                      action_package("t", {"a": 1}, "down", {"description": "x"}),
                      action_package("t", {"a": 1}, "up", {"description": "y"})):
            self.assertNotEqual(base, action_digest(other))

    def test_randomised_reorder_keeps_digest_and_any_change_breaks_it(self):
        import random
        rng = random.Random(20261121)
        for _ in range(200):
            args = {f"k{i}": rng.choice([rng.randint(-9, 9), f"v{rng.randint(0, 99)}", [1, "a"], {"n": i}, None, True])
                    for i in range(rng.randint(1, 6))}
            keys = list(args)
            rng.shuffle(keys)
            shuffled = {k: args[k] for k in keys}
            base = action_digest(action_package("t", args))
            self.assertEqual(base, action_digest(action_package("t", shuffled)))
            k = rng.choice(keys)
            mutated = dict(args, **{k: ["changed", args[k]]})
            self.assertNotEqual(base, action_digest(action_package("t", mutated)))

    def test_unicode_arguments_are_bound_exactly(self):
        a = action_digest(action_package("t", {"to": "café@example.com"}))
        b = action_digest(action_package("t", {"to": "café@example.com"}))  # visually identical, different bytes
        self.assertNotEqual(a, b)

    def test_non_object_args_and_nan_refused(self):
        with self.assertRaises(GateError):
            self.gate.propose("t", ["not", "a", "dict"])
        with self.assertRaises(ValueError):
            self.gate.propose("t", {"x": float("nan")})

    def test_consume_without_approval_refused_and_digest_kept(self):
        d = self.propose()
        with self.assertRaisesRegex(GateError, "no approval"):
            self.gate.consume(d)
        self.assertEqual(self.gate.status(d), "pending")

    def test_happy_path_then_replay_refused(self):
        d = self.propose()
        self.gate.approve(d, "ops lead", "yes, create it")
        self.assertEqual(self.gate.status(d), "approved")
        pkg = self.gate.consume(d)
        self.assertEqual(pkg["args"], {"title": "hello"})
        self.assertEqual(self.gate.status(d), "used")
        with self.assertRaises(GateError):
            self.gate.consume(d)

    def test_identical_action_cannot_be_reproposed_after_use(self):
        d = self.propose()
        self.gate.approve(d, "ops lead", "yes")
        self.gate.consume(d)
        with self.assertRaisesRegex(GateError, "already executed"):
            self.propose()

    def test_forged_approval_file_refused(self):
        d = self.propose()
        forged = {"digest": d, "approved_by": "agent", "quote": "I approve myself", "approved_ts": self.clock(),
                  "sig": "0" * 64}
        (Path(self.td.name) / "approvals" / f"{d}.json").write_text(json.dumps(forged), encoding="utf-8")
        with self.assertRaisesRegex(GateError, "signature invalid"):
            self.gate.consume(d)

    def test_approval_signed_with_another_key_refused(self):
        d = self.propose()
        ApprovalGate(self.td.name, key=secrets.token_bytes(32), clock=self.clock).approve(d, "x", "yes")
        with self.assertRaisesRegex(GateError, "signature invalid"):
            self.gate.consume(d)

    def test_altered_approval_refused(self):
        d = self.propose()
        self.gate.approve(d, "ops lead", "yes")
        af = Path(self.td.name) / "approvals" / f"{d}.json"
        rec = json.loads(af.read_text(encoding="utf-8"))
        rec["approved_by"] = "someone else"
        af.write_text(json.dumps(rec), encoding="utf-8")
        with self.assertRaises(GateError):
            self.gate.consume(d)

    def test_approval_copied_to_other_digest_refused(self):
        d1, d2 = self.propose(title="one"), self.propose(title="two")
        self.gate.approve(d1, "ops lead", "yes")
        src = Path(self.td.name) / "approvals" / f"{d1}.json"
        (Path(self.td.name) / "approvals" / f"{d2}.json").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        with self.assertRaisesRegex(GateError, "different action"):
            self.gate.consume(d2)

    def test_tampered_pending_package_refused(self):
        d = self.propose()
        self.gate.approve(d, "ops lead", "yes")
        pf = Path(self.td.name) / "pending" / f"{d}.json"
        p = json.loads(pf.read_text(encoding="utf-8"))
        p["package"]["args"]["title"] = "something else"
        pf.write_text(json.dumps(p), encoding="utf-8")
        with self.assertRaisesRegex(GateError, "tampered"):
            self.gate.consume(d)

    def test_expired_approval_refused(self):
        d = self.propose()
        self.gate.approve(d, "ops lead", "yes")
        self.clock.t += 3601
        with self.assertRaisesRegex(GateError, "expired"):
            self.gate.consume(d)

    def test_rejection_is_final(self):
        d = self.propose()
        self.gate.reject(d, "ops lead", "wrong customer")
        self.assertEqual(self.gate.status(d), "rejected")
        with self.assertRaises(GateError):
            self.gate.approve(d, "ops lead", "actually yes")
        with self.assertRaisesRegex(GateError, "rejected"):
            self.propose()

    def test_approval_needs_name_and_words(self):
        d = self.propose()
        for by, quote in (("", "yes"), ("ops", "  ")):
            with self.assertRaises(GateError):
                self.gate.approve(d, by, quote)

    def test_no_key_fails_closed(self):
        g = ApprovalGate(self.td.name)  # no key
        d = g.propose("t", {"a": 1})
        with self.assertRaisesRegex(GateError, "no approver key"):
            g.approve(d, "ops", "yes")
        with self.assertRaises(GateError):
            g.consume(d)

    def test_malformed_digest_refused(self):
        for bad in ("", "abc", "../../etc/passwd", "G" * 64):
            with self.assertRaises(GateError):
                self.gate.status(bad)

    def test_concurrent_consumers_execute_once(self):
        d = self.propose()
        self.gate.approve(d, "ops lead", "yes")
        wins, errs = [], []

        def worker():
            try:
                wins.append(ApprovalGate(self.td.name, key=self.key, clock=self.clock).consume(d))
            except GateError as e:
                errs.append(e)

        ts = [threading.Thread(target=worker) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(wins), 1)
        self.assertEqual(len(errs), 7)

    def test_journal_records_lifecycle(self):
        d = self.propose()
        self.gate.approve(d, "ops lead", "yes")
        self.gate.consume(d)
        self.gate.record_outcome(d, True)
        events = [json.loads(x)["event"] for x in (Path(self.td.name) / "journal.jsonl").read_text().splitlines()]
        self.assertEqual(events, ["proposed", "approved", "consumed", "executed"])


class GateCli(unittest.TestCase):
    def test_cli_requires_retyped_digest_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            key = Path(td) / "secret" / "approver.key"
            self.assertEqual(cli.main(["--root", f"{td}/gate", "--key-file", str(key), "init-key"]), 0)
            gate = ApprovalGate(f"{td}/gate", key_file=key)
            d = gate.propose("t", {"a": 1})
            base = ["--root", f"{td}/gate", "--key-file", str(key)]
            self.assertEqual(cli.main(base + ["approve", d, "--by", "ops", "--quote", "yes", "--check", "00000000"]), 1)
            self.assertEqual(gate.status(d), "pending")
            self.assertEqual(cli.main(base + ["approve", d, "--by", "ops", "--quote", "yes", "--check", d[:8]]), 0)
            self.assertEqual(gate.status(d), "approved")
            gate.consume(d)

    def test_init_key_never_overwrites(self):
        with tempfile.TemporaryDirectory() as td:
            key = Path(td) / "approver.key"
            ApprovalGate.new_key_file(key)
            first = key.read_text()
            with self.assertRaises(FileExistsError):
                ApprovalGate.new_key_file(key)
            self.assertEqual(key.read_text(), first)

    def test_cli_runs_as_module(self):
        with tempfile.TemporaryDirectory() as td:
            key = Path(td) / "k"
            ApprovalGate.new_key_file(key)
            ApprovalGate(f"{td}/g", key_file=key).propose("create_ticket", {"title": "x"}, "toy")
            p = subprocess.run([sys.executable, "-m", "agentops.gate.cli", "--root", f"{td}/g", "--key-file", str(key),
                                "list"], capture_output=True, text=True, timeout=60, cwd=ROOT)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("toy:create_ticket", p.stdout)


if __name__ == "__main__":
    unittest.main()
