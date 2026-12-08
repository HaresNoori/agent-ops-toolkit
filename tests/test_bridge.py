import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agentops import fixtures as F
from agentops.bridge.server import MailBridge, Refused
from agentops.coord import Agent, ChannelRegistry, Role
from agentops.mail import approval as A

ROOT = Path(__file__).resolve().parents[1]
ARGS = dict(sender=F.SENDER, subject="Demo subject", body_text=F.DEMO_BODY)


class Bridge(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.home = F.make_home(Path(self._td.name) / "home", mode="drafts")
        self.b = MailBridge(self.home, agent="worker-1")

    def tearDown(self):
        self._td.cleanup()

    def draft(self, to=(F.LEAD_A,), **kw):
        return self.b.call("mail_create_draft", to=list(to), **{**ARGS, **kw})

    def send(self, d, approval="auto", **kw):
        appr = A.make_record(d["digest"], "op", "yes") if approval == "auto" else approval
        return self.b.call("mail_send", **{"digest": d["digest"], "confirm": True, "approval": appr, **kw})

    def sent_files(self):
        return list((self.home / "mailbox" / "sent").glob("*.eml"))

    def test_read_only_refuses_drafts(self):
        F.set_mode(self.home, "read_only")
        with self.assertRaisesRegex(Refused, "needs 'drafts'"):
            self.draft()

    def test_unknown_mode_fails_safe(self):
        F.set_mode(self.home, "yolo")
        self.assertEqual(self.b.call("mail_status")["mode"], "read_only")

    def test_drafts_mode_refuses_send_and_keeps_digest(self):
        d = self.draft()
        with self.assertRaisesRegex(Refused, "needs 'full'"):
            self.send(d)
        F.set_mode(self.home, "full")
        self.assertTrue(self.send(d)["sent"])  # same digest still usable
        self.assertEqual(len(self.sent_files()), 1)

    def test_digest_is_single_use(self):
        F.set_mode(self.home, "full")
        d = self.draft()
        self.send(d)
        with self.assertRaisesRegex(Refused, "already-used"):
            self.send(d)
        self.assertEqual(len(self.sent_files()), 1)

    def test_send_needs_confirm_and_valid_digest(self):
        F.set_mode(self.home, "full")
        d = self.draft()
        with self.assertRaisesRegex(Refused, "confirm"):
            self.send(d, confirm=False)
        with self.assertRaisesRegex(Refused, "64-hex"):
            self.b.call("mail_send", digest="abc", confirm=True, approval={})
        with self.assertRaisesRegex(Refused, "unknown"):
            self.b.call("mail_send", digest="a" * 64, confirm=True, approval={})

    def test_send_needs_matching_approval(self):
        F.set_mode(self.home, "full")
        d = self.draft()
        with self.assertRaisesRegex(Refused, "no approval"):
            self.send(d, approval={})
        with self.assertRaisesRegex(Refused, "different package"):
            self.send(d, approval=A.make_record("b" * 64, "op", "yes"))
        self.assertEqual(self.sent_files(), [])

    def test_digest_equals_guard_package_digest(self):
        from agentops.mail.builder import Signature, build_html
        d = self.draft()
        html = build_html(F.DEMO_BODY, Signature(**F.SIGNATURE))
        self.assertEqual(d["digest"], A.package_digest(A.package(F.SENDER, [F.LEAD_A], [], [], "Demo subject", html)))

    def test_drift_after_review_refused(self):
        F.set_mode(self.home, "full")
        d = self.draft()
        p = self.home / "mailbox" / "drafts" / f"{d['draft_id']}.json"
        live = json.loads(p.read_text(encoding="utf-8"))
        live["to"].append("extra@alpha.example.com")
        p.write_text(json.dumps(live), encoding="utf-8")
        with self.assertRaisesRegex(Refused, "changed since review"):
            self.send(d)
        self.assertEqual(self.sent_files(), [])

    def test_send_time_ledger_dedup(self):
        F.set_mode(self.home, "full")
        d1, d2 = self.draft(), self.draft(to=["other@alpha.example.com"], cc=[F.LEAD_A])
        self.send(d1)
        with self.assertRaisesRegex(Refused, "already contacted"):
            self.send(d2)

    def test_crash_during_transport_leaves_a_blocking_write_ahead_row(self):
        F.set_mode(self.home, "full")
        d = self.draft()

        class Crash(BaseException):  # a process kill, not an ordinary exception the bridge handles
            pass

        def die(*_a, **_k):
            raise Crash()

        self.b.backend.send = die
        with self.assertRaises(Crash):
            self.send(d)
        rows = [json.loads(x) for x in (self.home / "ledger.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual((rows[-1]["status"], rows[-1]["package_sha256"]), ("pending", d["digest"]))
        fresh = MailBridge(self.home, agent="worker-2")  # another agent, after the crash
        with self.assertRaisesRegex(Refused, "already contacted"):
            fresh.call("mail_create_draft", to=[F.LEAD_A], **dict(ARGS, subject="Second try"))

    def test_send_records_bcc_and_blocks_recontact(self):
        F.set_mode(self.home, "full")
        self.send(self.draft(bcc=["quiet@alpha.example.com"]))
        last = [json.loads(x) for x in (self.home / "ledger.jsonl").read_text(encoding="utf-8").splitlines()][-1]
        self.assertEqual((last["bcc"], last["status"]), (["quiet@alpha.example.com"], "sent"))
        with self.assertRaisesRegex(Refused, "already contacted"):
            self.draft(to=["quiet@alpha.example.com"])

    def test_send_time_dnc_update(self):
        F.set_mode(self.home, "full")
        d = self.draft()
        with open(self.home / "policy" / "dnc.txt", "a", encoding="utf-8") as f:
            f.write("alpha.example.com\n")
        with self.assertRaisesRegex(Refused, "do-not-contact"):
            self.send(d)

    def test_sender_allowlist(self):
        with self.assertRaisesRegex(Refused, "not allowlisted"):
            self.draft(sender="intern@advisory.example.test")
        d = self.draft()
        cfg = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        cfg.update(mode="full", allow_senders=[])
        (self.home / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        with self.assertRaisesRegex(Refused, "no longer allowlisted"):
            self.send(d)

    def test_guard_runs_at_draft_time(self):
        for to in ([F.LEAD_B], [F.LEAD_C], [F.LEAD_E]):
            with self.subTest(to=to), self.assertRaisesRegex(Refused, "guard FAIL"):
                self.draft(to=to)

    def test_one_sender_per_channel(self):
        reg = ChannelRegistry(self.home / "channels.json")
        reg.assign(Agent("system", Role.SYSTEM), "email", "worker-1")
        F.set_mode(self.home, "full")
        other = MailBridge(self.home, agent="worker-2", channel_registry=reg)
        d = other.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        with self.assertRaisesRegex(Refused, "not the sender"):
            other.call("mail_send", digest=d["digest"], confirm=True, approval=A.make_record(d["digest"], "op", "yes"))
        mine = MailBridge(self.home, agent="worker-1", channel_registry=reg)
        self.assertTrue(mine.call("mail_send", digest=d["digest"], confirm=True,
                                  approval=A.make_record(d["digest"], "op", "yes"))["sent"])

    def test_journal_records_refusals_and_ledger_records_send(self):
        F.set_mode(self.home, "full")
        d = self.draft()
        with self.assertRaises(Refused):
            self.send(d, approval={})
        self.send(d)
        rows = [json.loads(x) for x in (self.home / "state" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(r["tool"], r["ok"]) for r in rows],
                         [("mail_create_draft", True), ("mail_send", False), ("mail_send", True)])
        last = [json.loads(x) for x in (self.home / "ledger.jsonl").read_text(encoding="utf-8").splitlines()][-1]
        self.assertEqual((last["to"], last["package_sha256"]), ([F.LEAD_A], d["digest"]))

    def test_stdio_server_enforces_channel_registry(self):
        ChannelRegistry(self.home / "channels.json").assign(Agent("system", Role.SYSTEM), "email", "worker-1")
        F.set_mode(self.home, "full")
        d = self.draft()
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "mail_send", "arguments": {
            "digest": d["digest"], "confirm": True, "approval": A.make_record(d["digest"], "op", "yes")}}}
        env = {**os.environ, "PYTHONPATH": str(ROOT), "AGENTOPS_AGENT": "worker-2"}
        p = subprocess.run([sys.executable, "-m", "agentops.bridge.server", "--home", str(self.home)],
                           input=json.dumps(call) + "\n", capture_output=True, text=True, encoding="utf-8",
                           env=env, timeout=60, cwd=ROOT)
        res = json.loads(p.stdout)["result"]
        self.assertTrue(res["isError"])
        self.assertIn("not the sender", res["content"][0]["text"])
        self.assertEqual(self.sent_files(), [])

    def test_stdio_mcp_roundtrip(self):
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "mail_status", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 4, "method": "bogus"}]
        env = {**os.environ, "PYTHONPATH": str(ROOT), "AGENTOPS_AGENT": "stdio-test"}
        p = subprocess.run([sys.executable, "-m", "agentops.bridge.server", "--home", str(self.home)],
                           input="\n".join(json.dumps(r) for r in reqs) + "\n", capture_output=True, text=True,
                           encoding="utf-8", env=env, timeout=60, cwd=ROOT)
        out = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual([o["id"] for o in out], [1, 2, 3, 4])  # notification gets no reply
        self.assertEqual({t["name"] for t in out[1]["result"]["tools"]}, {"mail_status", "mail_create_draft", "mail_send"})
        self.assertEqual(json.loads(out[2]["result"]["content"][0]["text"])["agent"], "stdio-test")
        self.assertEqual(out[3]["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
