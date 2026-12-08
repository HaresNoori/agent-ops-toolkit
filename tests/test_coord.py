import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from agentops.coord import Agent, ChannelRegistry, LeadInbox, Role, RoleError
from agentops.ledger import SentLedger

ROOT = Path(__file__).resolve().parents[1]
FINDER, SYSTEM = Agent("finder", Role.FINDER), Agent("system", Role.SYSTEM)
W = [Agent(f"worker-{i}", Role.WORKER) for i in range(8)]


class Coordination(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.inbox = LeadInbox(self.root / "inbox")
        self.lid = self.inbox.add(FINDER, "Lead@Alpha.Example.com", "demo source")

    def tearDown(self):
        self._td.cleanup()

    def test_intake_dedup(self):
        self.assertEqual(self.inbox.add(FINDER, "lead@alpha.example.com", "again"), self.lid)
        self.assertEqual(len(self.inbox.leads()), 1)

    def test_role_split(self):
        with self.assertRaises(RoleError):
            self.inbox.add(W[0], "x@alpha.example.com", "worker cannot add")
        with self.assertRaises(RoleError):
            self.inbox.claim(FINDER, self.lid)
        with self.assertRaises(RoleError):
            self.inbox.claim(SYSTEM, self.lid)
        with self.assertRaises(RoleError):
            ChannelRegistry(self.root / "c.json").assign(W[0], "email", "worker-0")

    def test_thread_race_has_one_winner(self):
        wins, barrier = [], threading.Barrier(len(W))

        def go(a):
            barrier.wait()
            if self.inbox.claim(a, self.lid):
                wins.append(a.name)
        ts = [threading.Thread(target=go, args=(a,)) for a in W]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(wins), 1)
        self.assertEqual(self.inbox.owner(self.lid), wins[0])

    def test_process_race_has_one_winner(self):
        code = ("import sys; from agentops.coord import Agent, LeadInbox, Role;"
                "print(LeadInbox(sys.argv[1]).claim(Agent(sys.argv[2], Role.WORKER), sys.argv[3]))")
        procs = [subprocess.Popen([sys.executable, "-c", code, str(self.root / "inbox"), f"proc-{i}", self.lid],
                                  stdout=subprocess.PIPE, text=True, cwd=ROOT) for i in range(6)]
        outs = [p.communicate(timeout=60)[0].strip() for p in procs]
        self.assertEqual(outs.count("True"), 1, outs)

    def test_claim_before_work(self):
        with self.assertRaisesRegex(RoleError, "unclaimed"):
            self.inbox.mark(W[0], self.lid, "qualified")
        self.inbox.claim(W[0], self.lid)
        with self.assertRaisesRegex(RoleError, "claimed by worker-0"):
            self.inbox.mark(W[1], self.lid, "qualified")
        self.inbox.mark(W[0], self.lid, "qualified", "screened")
        self.assertEqual(self.inbox.status(self.lid), "qualified")
        with self.assertRaises(ValueError):
            self.inbox.mark(W[0], self.lid, "bogus")

    def test_stale_release_requires_no_send_evidence(self):
        ledger = SentLedger(self.root / "ledger.jsonl")
        ledger.init()
        self.inbox.claim(W[0], self.lid)
        self.inbox.release_stale(SYSTEM, self.lid, ledger, "worker timed out before drafting")
        self.assertIsNone(self.inbox.owner(self.lid))
        self.assertTrue(self.inbox.claim(W[1], self.lid))
        ledger.record(to=["lead@alpha.example.com"], cc=[], channel="email", sender="ops@advisory.example.test",
                      package_sha256="0" * 64, message_id="<x@mock.invalid>")
        with self.assertRaisesRegex(RoleError, "reconcile"):
            self.inbox.release_stale(SYSTEM, self.lid, ledger, "timeout")
        self.assertEqual(self.inbox.owner(self.lid), "worker-1")

    def test_channel_registry_one_sender(self):
        reg = ChannelRegistry(self.root / "channels.json")
        with self.assertRaisesRegex(RoleError, "no registered sender"):
            reg.require_sender("worker-0", "email")
        reg.assign(SYSTEM, "email", "worker-0")
        reg.require_sender("worker-0", "email")
        with self.assertRaisesRegex(RoleError, "not the sender"):
            reg.require_sender("worker-1", "email")
        with self.assertRaisesRegex(RoleError, "already has sender"):
            reg.assign(SYSTEM, "email", "worker-1")
        reg.assign(SYSTEM, "email", "worker-1", replace=True)
        self.assertEqual(reg.sender("email"), "worker-1")


class Demo(unittest.TestCase):
    def test_demo_runs_clean(self):
        p = subprocess.run([sys.executable, "demo/run_demo.py"], capture_output=True, text=True, encoding="utf-8",
                           cwd=ROOT, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("0 unexpected; messages actually sent: 1", p.stdout)


if __name__ == "__main__":
    unittest.main()
