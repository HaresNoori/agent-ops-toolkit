"""Mail bridge in gate mode: approvals come only from the operator's signed gate records."""
import json
import tempfile
import unittest
from pathlib import Path

from agentops import fixtures as F
from agentops.bridge.server import MailBridge, Refused
from agentops.gate import ApprovalGate
from agentops.mail import approval as A

ARGS = dict(sender=F.SENDER, subject="Demo subject", body_text=F.DEMO_BODY)


class GateMode(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.home = F.make_home(Path(self._td.name) / "home", mode="full")
        ApprovalGate.new_key_file(self.home / "secret" / "approver.key")
        cfg = json.loads((self.home / "config.json").read_text())
        cfg["approval_gate"] = {"root": "gate", "key_file": "secret/approver.key"}
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.human = ApprovalGate(self.home / "gate", key_file=self.home / "secret" / "approver.key")
        self.b = MailBridge(self.home, agent="worker-1")

    def tearDown(self):
        self._td.cleanup()

    def sent(self):
        return list((self.home / "mailbox" / "sent").glob("*.eml"))

    def test_self_written_approval_is_ignored(self):
        d = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)["digest"]
        self.assertEqual(self.human.status(d), "pending")
        with self.assertRaisesRegex(Refused, "no approval recorded"):
            self.b.call("mail_send", digest=d, confirm=True, approval=A.make_record(d, "worker-1", "I approve"))
        self.assertEqual(self.sent(), [])

    def test_operator_approval_sends_once(self):
        d = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)["digest"]
        self.human.approve(d, "ops lead", "yes, send this one")
        self.assertTrue(self.b.call("mail_send", digest=d, confirm=True)["sent"])
        self.assertEqual(self.human.status(d), "used")
        with self.assertRaises(Refused):
            self.b.call("mail_send", digest=d, confirm=True)
        self.assertEqual(len(self.sent()), 1)

    def test_gate_digest_equals_mail_package_digest(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        pending = self.human.pending(r["digest"])
        self.assertEqual(A.package_digest(pending["package"]), r["digest"])

    def test_missing_key_fails_closed(self):
        d = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)["digest"]
        self.human.approve(d, "ops lead", "yes")
        (self.home / "secret" / "approver.key").unlink()
        with self.assertRaisesRegex(Refused, "key file is missing"):
            self.b.call("mail_send", digest=d, confirm=True)
        self.assertEqual(self.sent(), [])

    def test_drift_refusal_keeps_gate_approval(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        self.human.approve(r["digest"], "ops lead", "yes")
        draft = self.b.backend.load_draft(r["draft_id"])
        draft["subject"] = "Changed in the client"
        f = next((self.home / "mailbox" / "drafts").glob("*.json"))
        f.write_text(json.dumps(draft))
        with self.assertRaisesRegex(Refused, "draft changed"):
            self.b.call("mail_send", digest=r["digest"], confirm=True)
        self.assertEqual(self.human.status(r["digest"]), "approved")
        self.assertEqual(self.sent(), [])


if __name__ == "__main__":
    unittest.main()
