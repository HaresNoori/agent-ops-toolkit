"""IMAP/SMTP backend against local fake servers (127.0.0.1, ephemeral ports). No real mail account is used."""
import email
import json
import os
import secrets
import smtplib
import tempfile
import unittest
from email import policy
from pathlib import Path
from unittest.mock import patch

from agentops import fixtures as F
from agentops.bridge.imap_smtp import DRAFT_HEADER, ImapSmtpBackend, MailBackendError
from agentops.bridge.server import MailBridge, Refused, make_backend
from agentops.mail import approval as A
from agentops.mail.auditor import audit_message
from agentops.mail.policy import load_policy

from tests.fake_mail_servers import FakeIMAP, FakeSMTP

ARGS = dict(sender=F.SENDER, subject="Demo subject", body_text=F.DEMO_BODY)
PW_ENV = "AGENTOPS_TEST_MAIL_PASSWORD"


class Servers(unittest.TestCase):
    def setUp(self):
        self.pw = secrets.token_hex(16)  # generated per run, never a real credential
        self.imap = FakeIMAP(F.SENDER, self.pw).start()
        self.smtp = FakeSMTP(F.SENDER, self.pw).start()
        self.addCleanup(self.imap.stop)
        self.addCleanup(self.smtp.stop)
        env = patch.dict(os.environ, {PW_ENV: self.pw})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = {"type": "imap_smtp", "imap_host": "127.0.0.1", "imap_port": self.imap.port,
                    "smtp_host": "127.0.0.1", "smtp_port": self.smtp.port, "username": F.SENDER,
                    "password_env": PW_ENV, "security": "plain", "allow_insecure_loopback": True, "timeout": 10}
        self.be = ImapSmtpBackend.from_config(self.cfg)

    def details(self, **kw):
        from agentops.mail.builder import Signature, build_html
        d = {"sender": F.SENDER, "to": [F.LEAD_A], "cc": [], "bcc": [],
             "subject": "Demo subject", "html": build_html(F.DEMO_BODY, Signature(**F.SIGNATURE))}
        d.update(kw)
        return d


class Backend(Servers):
    def test_health_logs_in_and_sees_drafts(self):
        h = self.be.health()
        self.assertTrue(h["drafts_folder_ok"])
        self.assertNotIn(self.pw, json.dumps(h))

    def test_draft_round_trips_exactly(self):
        d = self.details(cc=["cc@alpha.example.com"], bcc=["bcc@alpha.example.com"])
        draft_id = self.be.save_draft(d)
        self.assertEqual(self.be.load_draft(draft_id), d)
        stored = self.imap.boxes["Drafts"][0]
        self.assertIn("\\Draft", stored["flags"])

    def test_send_delivers_once_strips_bcc_on_wire_and_files_sent_copy(self):
        d = self.details(bcc=["bcc@alpha.example.com"])
        draft_id = self.be.save_draft(d)
        mid = self.be.send(draft_id, expected=d)
        self.assertEqual(len(self.smtp.messages), 1)
        wire = self.smtp.messages[0]
        self.assertEqual(sorted(wire["rcpts"]), sorted([F.LEAD_A, "bcc@alpha.example.com"]))
        on_wire = email.message_from_bytes(wire["data"], policy=policy.default)
        self.assertIsNone(on_wire["Bcc"])
        self.assertIsNone(on_wire[DRAFT_HEADER])
        self.assertEqual(on_wire["Message-ID"], mid)
        self.assertEqual(self.imap.boxes["Drafts"], [])
        sent = email.message_from_bytes(self.imap.boxes["Sent"][0]["data"], policy=policy.default)
        self.assertEqual(sent["Bcc"], "bcc@alpha.example.com")
        self.assertNotIn(b"bcc@alpha.example.com", wire["data"])  # nowhere in the transmitted bytes
        self.assertEqual(self.be.last_warnings, [])

    def test_headers_and_parts_added_in_client_are_not_transmitted(self):
        d = self.details()
        draft_id = self.be.save_draft(d)
        stored = self.imap.boxes["Drafts"][0]
        msg = email.message_from_bytes(stored["data"], policy=policy.SMTP)
        msg["Reply-To"] = "elsewhere@outside.example.net"  # the checked fields are unchanged
        msg.add_attachment(b"unapproved", maintype="application", subtype="octet-stream", filename="x.bin")
        msg.replace_header("Message-ID", "<client-chosen@outside.example.net>")
        stored["data"] = msg.as_bytes()
        self.be.send(draft_id, expected=d)
        wire = self.smtp.messages[0]["data"]
        self.assertNotIn(b"elsewhere@outside.example.net", wire)
        self.assertNotIn(b"outside.example.net", wire)
        self.assertNotIn(b"x.bin", wire)
        self.assertEqual(email.message_from_bytes(wire, policy=policy.default).get_body(("html",)).get_content(),
                         d["html"])

    def test_tidy_up_failure_after_send_is_reported_not_raised(self):
        draft_id = self.be.save_draft(self.details())
        self.imap.fail.add("STORE")
        self.be.send(draft_id)
        self.assertEqual(len(self.smtp.messages), 1)
        self.assertTrue(any("flag the sent draft deleted failed" in w for w in self.be.last_warnings))

    def test_expunge_removes_only_the_sent_draft(self):
        keep = self.be.save_draft(self.details(subject="Keep me"))
        self.imap.boxes["Drafts"][0]["flags"] += " \\Deleted"  # flagged by the user, not by us
        self.be.send(self.be.save_draft(self.details()))
        self.assertEqual([m["uid"] for m in self.imap.boxes["Drafts"]], [1])
        self.assertTrue(keep)

    def test_unreadable_draft_counts_as_not_sent(self):
        draft_id = self.be.save_draft(self.details())
        self.imap.fail.add("FETCH")
        with self.assertRaises(MailBackendError) as e:
            self.be.send(draft_id)
        self.assertFalse(e.exception.maybe_sent)
        self.assertEqual(self.smtp.messages, [])

    def test_edit_between_check_and_send_refused(self):
        d = self.details()
        draft_id = self.be.save_draft(d)
        with self.assertRaises(MailBackendError) as e:
            self.be.send(draft_id, expected=dict(d, subject="something else"))
        self.assertFalse(e.exception.maybe_sent)
        self.assertEqual(self.smtp.messages, [])

    def test_wrong_password_fails_without_leaking_it(self):
        wrong = "wrong-" + secrets.token_hex(8)
        with patch.dict(os.environ, {PW_ENV: wrong}):
            with self.assertRaises(MailBackendError) as e:
                self.be.health()
        chain, exc = [], e.exception
        while exc is not None:
            chain += [str(exc), repr(exc)]
            exc = exc.__cause__ or exc.__context__
        for text in chain:
            self.assertNotIn(wrong, text)
            self.assertNotIn(self.pw, text)
        self.assertIsNone(e.exception.__cause__)

    def test_unknown_config_key_refused(self):
        with self.assertRaisesRegex(MailBackendError, "invalid backend config"):
            ImapSmtpBackend.from_config(dict(self.cfg, sent_foler="Sent"))

    def test_missing_password_fails_closed(self):
        with patch.dict(os.environ, {PW_ENV: ""}):
            with self.assertRaisesRegex(MailBackendError, "not set"):
                self.be.save_draft(self.details())
        self.assertEqual(self.imap.boxes["Drafts"], [])

    def test_unknown_or_duplicate_draft_id_refused(self):
        with self.assertRaisesRegex(MailBackendError, "found 0"):
            self.be.load_draft("0" * 32)
        with self.assertRaisesRegex(MailBackendError, "malformed"):
            self.be.load_draft("../x")
        draft_id = self.be.save_draft(self.details())
        self.imap.boxes["Drafts"].append(dict(self.imap.boxes["Drafts"][0], uid=999))
        with self.assertRaisesRegex(MailBackendError, "found 2"):
            self.be.load_draft(draft_id)

    def test_all_recipients_refused_means_not_sent(self):
        self.smtp.refuse.add(F.LEAD_A)
        draft_id = self.be.save_draft(self.details())
        with self.assertRaises(MailBackendError) as e:
            self.be.send(draft_id)
        self.assertFalse(e.exception.maybe_sent)

    def test_partial_refusal_is_flagged_as_maybe_sent(self):
        self.smtp.refuse.add("cc@alpha.example.com")
        draft_id = self.be.save_draft(self.details(cc=["cc@alpha.example.com"]))
        with self.assertRaises(MailBackendError) as e:
            self.be.send(draft_id)
        self.assertTrue(e.exception.maybe_sent)
        self.assertEqual(len(self.smtp.messages), 1)


class TransportPolicy(Servers):
    base = dict(imap_host="127.0.0.1", smtp_host="127.0.0.1", username=F.SENDER, password_env=PW_ENV)

    def test_plaintext_refused_off_loopback(self):
        with self.assertRaisesRegex(MailBackendError, "loopback"):
            ImapSmtpBackend(**dict(self.base, imap_host="mail.example.com"), security="plain",
                            allow_insecure_loopback=True)

    def test_plaintext_needs_explicit_opt_in_even_on_loopback(self):
        with self.assertRaisesRegex(MailBackendError, "loopback"):
            ImapSmtpBackend(**self.base, security="plain")

    def test_tls_is_the_default(self):
        be = ImapSmtpBackend(**dict(self.base, imap_host="mail.example.com", smtp_host="mail.example.com"))
        self.assertEqual((be.security, be.imap_port, be.smtp_port), ("ssl", 993, 465))

    def test_tls_modes_refuse_a_server_without_tls(self):
        # The fake servers speak plaintext only: SSL must fail the handshake, STARTTLS must refuse a
        # server that does not offer it. Neither may fall back to plaintext or send anything.
        for mode in ("ssl", "starttls"):
            with self.subTest(mode=mode):
                be = ImapSmtpBackend.from_config(dict(self.cfg, security=mode, allow_insecure_loopback=False,
                                                      timeout=5))
                with self.assertRaises(MailBackendError):
                    be.health()
                with self.assertRaises(MailBackendError):
                    be._smtp()
        self.assertEqual(self.smtp.messages, [])

    def test_password_env_must_be_a_variable_name(self):
        with self.assertRaisesRegex(MailBackendError, "password_env"):
            ImapSmtpBackend(**dict(self.base, password_env="not a name"))

    def test_folder_names_are_restricted(self):
        with self.assertRaisesRegex(MailBackendError, "folder"):
            ImapSmtpBackend(**self.base, security="ssl", drafts_folder='Drafts" DELETE "INBOX')


class BridgeOverImap(Servers):
    """The full bridge flow with drafts held in a (fake) IMAP mailbox."""

    def setUp(self):
        super().setUp()
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.home = F.make_home(Path(td.name) / "home", mode="full")
        cfg = json.loads((self.home / "config.json").read_text())
        cfg["backend"] = self.cfg
        (self.home / "config.json").write_text(json.dumps(cfg))
        self.b = MailBridge(self.home, agent="worker-1")

    def test_config_selects_imap_backend(self):
        self.assertIsInstance(make_backend(self.home), ImapSmtpBackend)
        self.assertEqual(self.b.call("mail_status")["backend"]["backend"], "imap_smtp")

    def test_unknown_backend_fails_closed(self):
        cfg = json.loads((self.home / "config.json").read_text())
        cfg["backend"] = {"type": "carrier-pigeon"}
        (self.home / "config.json").write_text(json.dumps(cfg))
        with self.assertRaisesRegex(Refused, "unknown backend"):
            make_backend(self.home)
        for bad in ({}, None, "", False, ["imap_smtp"]):
            with self.subTest(backend=bad):
                cfg["backend"] = bad
                (self.home / "config.json").write_text(json.dumps(cfg))
                with self.assertRaisesRegex(Refused, "fail closed"):
                    make_backend(self.home)

    def test_draft_approve_send_once_then_audit_sent_copy(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        self.assertEqual(len(self.imap.boxes["Drafts"]), 1)
        appr = A.make_record(r["digest"], "op", "yes")
        self.assertTrue(self.b.call("mail_send", digest=r["digest"], confirm=True, approval=appr)["sent"])
        with self.assertRaises(Refused):
            self.b.call("mail_send", digest=r["digest"], confirm=True, approval=appr)
        self.assertEqual(len(self.smtp.messages), 1)
        audit = audit_message(self.imap.boxes["Sent"][0]["data"], "1", load_policy(self.home / "policy"))
        self.assertEqual(audit["result"], "PASS", audit)

    def test_edit_in_mail_client_after_approval_is_refused(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        stored = self.imap.boxes["Drafts"][0]
        msg = email.message_from_bytes(stored["data"], policy=policy.SMTP)
        msg.replace_header("To", "someone-else@alpha.example.com")  # a human edits the draft in their client
        stored["data"] = msg.as_bytes()
        with self.assertRaisesRegex(Refused, "draft changed"):
            self.b.call("mail_send", digest=r["digest"], confirm=True, approval=A.make_record(r["digest"], "op", "y"))
        self.assertEqual(self.smtp.messages, [])

    def test_unknown_send_outcome_is_recorded_as_contacted(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        with patch("smtplib.SMTP.sendmail", side_effect=OSError("connection dropped during DATA")):
            with self.assertRaisesRegex(Refused, "outcome unknown"):
                self.b.call("mail_send", digest=r["digest"], confirm=True,
                            approval=A.make_record(r["digest"], "op", "yes"))
        self.assertTrue(self.b.ledger().contacted(F.LEAD_A))
        with self.assertRaises(Refused):  # a second agent cannot now contact the same person
            self.b.call("mail_create_draft", to=[F.LEAD_A], **dict(ARGS, subject="Retry"))

    def test_failure_before_send_is_not_recorded(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        with patch("smtplib.SMTP.login", side_effect=smtplib.SMTPAuthenticationError(535, b"denied")):
            with self.assertRaisesRegex(Refused, "before anything left"):
                self.b.call("mail_send", digest=r["digest"], confirm=True,
                            approval=A.make_record(r["digest"], "op", "yes"))
        self.assertFalse(self.b.ledger().contacted(F.LEAD_A))
        self.assertEqual(self.smtp.messages, [])

    def test_mailbox_unreachable_at_send_keeps_the_digest(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        appr = A.make_record(r["digest"], "op", "yes")
        with patch.dict(os.environ, {PW_ENV: "wrong-" + secrets.token_hex(4)}):
            with self.assertRaises(Refused):
                self.b.call("mail_send", digest=r["digest"], confirm=True, approval=appr)
        self.assertTrue(self.b.call("mail_send", digest=r["digest"], confirm=True, approval=appr)["sent"])
        self.assertEqual(len(self.smtp.messages), 1)

    def test_tidy_up_warnings_reach_the_caller(self):
        r = self.b.call("mail_create_draft", to=[F.LEAD_A], **ARGS)
        self.imap.fail.add("EXPUNGE")
        out = self.b.call("mail_send", digest=r["digest"], confirm=True, approval=A.make_record(r["digest"], "op", "yes"))
        self.assertTrue(out["sent"])
        self.assertTrue(out["warnings"])
        self.assertTrue(self.b.ledger().contacted(F.LEAD_A))


if __name__ == "__main__":
    unittest.main()
