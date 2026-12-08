import json
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

from agentops import fixtures as F
from agentops.ledger import SentLedger
from agentops.mail import approval as A
from agentops.mail.auditor import audit_message, scan_once
from agentops.mail.builder import Signature, build_html, html_to_text
from agentops.mail.guard import Draft, check
from agentops.mail.lint import lint_html, lint_message
from agentops.mail.policy import PolicyError, load_policy

SIG = Signature(**F.SIGNATURE)


class TempHome(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.home = F.make_home(Path(self._td.name) / "home")
        self.policy = load_policy(self.home / "policy")
        self.ledger = SentLedger(self.home / "ledger.jsonl")

    def tearDown(self):
        self._td.cleanup()

    def draft(self, to=(F.LEAD_A,), body=F.DEMO_BODY, **kw):
        return Draft(F.SENDER, list(to), kw.pop("subject", "Hello (demo)"), body, build_html(body, SIG), **kw)


class BuilderLint(unittest.TestCase):
    def test_built_html_passes_lint(self):
        self.assertEqual(lint_html(build_html(F.DEMO_BODY, SIG)), [])
        self.assertEqual(lint_html(build_html(F.DEMO_BODY, SIG, optout=True)), [])

    def test_builder_is_deterministic(self):
        self.assertEqual(build_html(F.DEMO_BODY, SIG), build_html(F.DEMO_BODY, SIG))

    def test_typed_signoff_is_dropped_not_duplicated(self):
        html = build_html(F.DEMO_BODY, SIG)
        self.assertEqual(html.lower().count("regards"), 1)
        self.assertEqual(html.count("Alex Example"), 1)

    def test_html_is_escaped_and_hard_wraps_unwrapped(self):
        html = build_html("Hi,\n\nA <script> & line\nbroken mid sentence.", SIG)
        self.assertIn("A &lt;script&gt; &amp; line broken mid sentence.", html)

    def test_plain_part_has_no_hard_wraps(self):
        txt = html_to_text(build_html("Hi,\n\nOne two\nthree.", SIG))
        self.assertIn("One two three.", txt)

    def test_lint_catches_each_defect(self):
        cases = {
            "<p>Hi</p>": "without inline margin",
            "<div>no paragraphs</div>": "no <p> paragraphs",
            '<p style="margin:0">a</p><br><br><br>': "3+ consecutive <br>",
            '<p style="margin:0">Kind regards</p><p style="margin:0">Best regards</p>': "duplicate sign-off",
            '<p style="margin:0">{{GREETING}}</p>': "placeholder",
            '<p style="margin:0">━━━</p>': "box characters",
        }
        for html, needle in cases.items():
            with self.subTest(needle=needle):
                self.assertTrue(any(needle in p for p in lint_html(html)), lint_html(html))

    def test_plain_only_message_fails(self):
        m = EmailMessage()
        m.set_content("Hard wrapped\ntext")
        _, probs = lint_message(bytes(m))
        self.assertTrue(any("plain-text only" in p for p in probs))


class Guard(TempHome):
    def test_clean_draft_needs_approval(self):
        r = check(self.draft(), self.policy, self.ledger, SIG)
        self.assertEqual(r["result"], "NEEDS_APPROVAL", r)

    def test_matching_approval_passes(self):
        d = self.draft()
        r = check(d, self.policy, self.ledger, SIG, A.make_record(d.digest(), "op", "yes"))
        self.assertEqual(r["result"], "PASS", r)

    def test_approval_for_other_copy_fails(self):
        d = self.draft()
        appr = A.make_record(d.digest(), "op", "yes")
        changed = self.draft(body=F.DEMO_BODY.replace("20 minutes", "an hour"))
        r = check(changed, self.policy, self.ledger, SIG, appr)
        self.assertEqual(r["result"], "FAIL")
        self.assertIn("different package", r["fails"][0])

    def test_approval_needs_quote(self):
        d = self.draft()
        r = check(d, self.policy, self.ledger, SIG, {"package_sha256": d.digest(), "approved_by": "op", "quote": ""})
        self.assertEqual(r["result"], "FAIL")

    def test_adding_a_cc_invalidates_approval(self):
        d = self.draft()
        appr = A.make_record(d.digest(), "op", "yes")
        r = check(self.draft(cc=["x@alpha.example.com"]), self.policy, self.ledger, SIG, appr)
        self.assertEqual(r["result"], "FAIL")

    def test_hand_edited_html_fails(self):
        d = self.draft()
        d.html = d.html.replace("next week", "tomorrow")
        r = check(d, self.policy, self.ledger, SIG)
        self.assertTrue(any("not the builder output" in f for f in r["fails"]))

    def _fails(self, **kw):
        return " | ".join(check(self.draft(**kw), self.policy, self.ledger, SIG)["fails"])

    def test_recipient_rules(self):
        self.assertIn("do-not-contact", self._fails(to=[F.LEAD_C]))
        self.assertIn("do-not-contact", self._fails(to=["a@sub.blocked.example.org"]))  # subdomain
        self.assertIn("do-not-contact", self._fails(to=["once-asked-us-to-stop@example.net"]))  # address
        self.assertIn("already contacted", self._fails(to=[F.LEAD_B]))
        self.assertIn("already contacted", self._fails(to=["Info <INFO@Beta.Example.com>"]))  # normalised
        self.assertIn("UNSCREENED", self._fails(to=[F.LEAD_E]))
        self.assertIn("OUT", self._fails(to=["a@out-of-scope.example.com"]))
        self.assertIn("HOLD", self._fails(to=["a@paused.example.com"]))
        self.assertIn("malformed", self._fails(to=["not-an-address"]))
        self.assertIn("forbidden Bcc", self._fails(bcc=[F.FORBIDDEN_BCC]))
        self.assertIn("no To", self._fails(to=[]))

    def test_sender_must_be_allowlisted(self):
        d = self.draft()
        d.sender = "intern@advisory.example.test"
        self.assertIn("not allowlisted", " ".join(check(d, self.policy, self.ledger, SIG)["fails"]))

    def test_fails_closed_on_missing_policy_file(self):
        (self.home / "policy" / "dnc.txt").unlink()
        r = check(self.draft(), self.home / "policy", self.ledger, SIG)
        self.assertEqual(r["result"], "FAIL")
        self.assertIn("safety source unavailable", r["fails"][0])

    def test_fails_closed_on_malformed_screening(self):
        (self.home / "policy" / "screening.csv").write_text("target,verdict\n@a.example.com,MAYBE\n", encoding="utf-8")
        with self.assertRaises(PolicyError):
            load_policy(self.home / "policy")
        self.assertEqual(check(self.draft(), self.home / "policy", self.ledger, SIG)["result"], "FAIL")

    def test_fails_closed_on_empty_sender_allowlist(self):
        (self.home / "policy" / "senders.txt").write_text("# nobody\n", encoding="utf-8")
        self.assertEqual(check(self.draft(), self.home / "policy", self.ledger, SIG)["result"], "FAIL")

    def test_fails_closed_on_corrupt_ledger(self):
        with open(self.home / "ledger.jsonl", "a", encoding="utf-8") as f:
            f.write("{not json\n")
        r = check(self.draft(), self.policy, self.ledger, SIG)
        self.assertEqual(r["result"], "FAIL")

    def test_fails_closed_on_missing_ledger(self):
        (self.home / "ledger.jsonl").unlink()
        r = check(self.draft(), self.policy, self.ledger, SIG)
        self.assertEqual(r["result"], "FAIL")
        self.assertIn("ledger", r["fails"][0])

    def test_ledger_init_creates_empty_and_never_overwrites(self):
        fresh = SentLedger(self.home / "new" / "ledger.jsonl")
        fresh.init()
        self.assertEqual(fresh.entries(), [])
        from agentops.ledger import LedgerError
        with self.assertRaises(LedgerError):
            self.ledger.init()  # the seeded ledger survives
        self.assertTrue(self.ledger.contacted(F.LEAD_B))

    def test_bcc_recipient_is_deduped_both_ways(self):
        self.ledger.record(to=["x@alpha.example.com"], cc=[], bcc=[F.LEAD_A], channel="email",
                           sender=F.SENDER, package_sha256="1" * 64, message_id="<b@mock.invalid>")
        self.assertIn("already contacted (sent ledger) in To", self._fails(to=[F.LEAD_A]))
        self.assertIn("already contacted (sent ledger) in Bcc", self._fails(bcc=[F.LEAD_B]))

    def test_pending_counts_as_contact_and_not_sent_clears_it(self):
        row = dict(to=[F.LEAD_A], cc=[], channel="email", sender=F.SENDER, package_sha256="2" * 64)
        self.ledger.record(**row, message_id="PENDING", status="pending")
        self.assertTrue(self.ledger.contacted(F.LEAD_A))
        self.ledger.record(**row, message_id="NOT SENT", status="not_sent")
        self.assertFalse(self.ledger.contacted(F.LEAD_A))

    def test_unknown_ledger_status_fails_closed(self):
        with open(self.home / "ledger.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"to": ["a@alpha.example.com"], "status": "maybe"}) + "\n")
        self.assertEqual(check(self.draft(), self.policy, self.ledger, SIG)["result"], "FAIL")

    def test_guard_log_written(self):
        log = self.home / "guard.jsonl"
        check(self.draft(), self.policy, self.ledger, SIG, log_path=log)
        row = json.loads(log.read_text(encoding="utf-8"))
        self.assertEqual(row["result"], "NEEDS_APPROVAL")
        self.assertEqual(len(row["digest"]), 64)


class Auditor(TempHome):
    def msg(self, to=F.LEAD_A, html=None, bcc=None, attach=None):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = F.SENDER, to, "Demo"
        if bcc:
            m["Bcc"] = bcc
        html = html or build_html(F.DEMO_BODY, SIG)
        m.set_content(html_to_text(html))
        m.add_alternative(html, subtype="html")
        if attach:
            m.add_attachment(attach[1], maintype=attach[2].split("/")[0], subtype=attach[2].split("/")[1], filename=attach[0])
        return bytes(m)

    def test_clean_message_passes(self):
        self.assertEqual(audit_message(self.msg(), "1", self.policy)["result"], "PASS")

    def test_flags(self):
        self.assertEqual(audit_message(self.msg(html="<p>bare</p>"), "1", self.policy)["lint"], "FAIL")
        self.assertIn("do-not-contact", " ".join(audit_message(self.msg(to=F.LEAD_C), "1", self.policy)["fails"]))
        self.assertIn("forbidden Bcc", " ".join(audit_message(self.msg(bcc=F.FORBIDDEN_BCC), "1", self.policy)["fails"]))
        self.assertIn("image attachment", " ".join(
            audit_message(self.msg(attach=("blocked.gif", b"GIF89a", "image/gif")), "1", self.policy)["fails"]))
        self.assertIn("not an approved file", " ".join(
            audit_message(self.msg(attach=("deck.pdf", b"%PDF-1.4 x", "application/pdf")), "1", self.policy)["fails"]))
        self.assertEqual(audit_message(self.msg(to=F.LEAD_E), "1", self.policy)["result"], "WARN")

    def test_approved_attachment_passes(self):
        import hashlib
        data = b"%PDF-1.4 approved brochure (demo)"
        self.policy.approved_attachment_sha256 = {hashlib.sha256(data).hexdigest()}
        r = audit_message(self.msg(attach=("deck.pdf", data, "application/pdf")), "1", self.policy)
        self.assertEqual(r["result"], "PASS", r)

    def test_scan_is_incremental_and_alerts(self):
        sent = self.home / "sent"
        sent.mkdir()
        (sent / "00001.eml").write_bytes(self.msg())
        (sent / "00002.eml").write_bytes(self.msg(to=F.LEAD_C))
        args = (sent, self.policy, self.home / "st.json", self.home / "audit.jsonl", self.home / "alerts.jsonl")
        self.assertEqual([r["result"] for r in scan_once(*args)], ["PASS", "FAIL"])
        self.assertEqual(scan_once(*args), [])
        self.assertEqual(len((self.home / "alerts.jsonl").read_text(encoding="utf-8").splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
