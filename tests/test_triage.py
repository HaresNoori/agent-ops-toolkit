"""Inbox triage: rules and their order, extraction, every input format, malformed input, escaping, determinism,
the read-only guarantee and output-path confinement. Offline and deterministic: no clock, no network, no real mail.
Every fixture is invented (a small accounting practice) and uses example.com or example.org only."""
import ast
import builtins
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agentops.triage import cli, deadline as dl, engine, reader, render, rules, textutil

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "triage"
ME = "priya.shah@example.com"
TUE = "2026-12-29T09:00:00+00:00"   # a Tuesday, three days before the year boundary


def run(*args):
    buf = io.BytesIO()
    out = io.TextIOWrapper(buf, encoding="utf-8", newline="")
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in args])
    out.flush()
    return code, buf.getvalue().decode("utf-8"), err.getvalue()


def split_row(line):
    """Split a Markdown table row on unescaped pipes."""
    cells, cur, i = [], "", 1
    while i < len(line) - 1:
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur += line[i:i + 2]
            i += 2
            continue
        if c == "|":
            cells.append(cur.strip())
            cur = ""
        else:
            cur += c
        i += 1
    cells.append(cur.strip())
    return cells


def table(md):
    lines = md.splitlines()
    head = next(i for i, l in enumerate(lines) if l.startswith("| date |"))
    cols = split_row(lines[head])
    rows = []
    for l in lines[head + 2:]:
        if not l.startswith("|"):
            break
        cells = split_row(l)
        assert len(cells) == len(cols), (len(cells), l)
        rows.append(dict(zip(cols, cells)))
    return rows


def by_source(md):
    return {r["source file"]: r for r in table(md)}


def item(**kw):
    base = {"message_id": "<m@example.org>", "from": "Keira Marsh <keira.marsh@example.org>", "to": [ME],
            "subject": "Query", "date": TUE, "body": ""}
    base.update(kw)
    return base


def classify_items(items, cfg=None):
    """(class, rule) for each item, through the real reader and engine."""
    with tempfile.TemporaryDirectory() as td:
        rp = None
        if cfg is not None:
            rp = Path(td) / "rules.json"
            rp.write_text(json.dumps(cfg), encoding="utf-8")
        config = rules.load_config(rp)
        msgs = [reader.message_from_json(it, f"t[{i}]", i) for i, it in enumerate(items)]
        rep = engine.triage(msgs, config)
    return {r.msg.source: r for r in rep.rows}


def one(it, cfg=None):
    return classify_items([it], cfg)["t[0]"]


ME_CFG = {"me": [ME]}


class TempCase(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def write(self, rel, data):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    def eml(self, name, body="", **headers):
        h = {"From": "Keira Marsh <keira.marsh@example.org>", "To": ME, "Subject": "Query",
             "Date": "Tue, 29 Dec 2026 09:00:00 +0000", "Message-ID": f"<{name}@example.org>"}
        h.update(headers)
        text = "".join(f"{k}: {v}\n" for k, v in h.items() if v is not None) + "\n" + body
        return self.write(f"in/{name}.eml", text)


# ---------------------------------------------------------------- rules


class BuiltinRules(unittest.TestCase):
    def test_auto_reply_by_header_and_by_subject(self):
        for extra in ({"headers": {"Auto-Submitted": "auto-replied"}}, {"headers": {"X-Autoreply": "yes"}},
                      {"headers": {"Precedence": "auto_reply"}}, {"headers": {"Return-Path": "<>"}},
                      {"subject": "Out of office: back 4 January"}, {"subject": "Automatic reply: query"}):
            r = one(item(body="Could you call me?", **extra), ME_CFG)
            self.assertEqual((r.cls, r.rule), ("NOISE", "auto-reply"), extra)

    def test_auto_submitted_no_is_not_an_auto_reply(self):
        r = one(item(body="Could you call me?", headers={"Auto-Submitted": "no"}), ME_CFG)
        self.assertNotEqual(r.rule, "auto-reply")

    def test_calendar_notice_by_part_attachment_and_subject(self):
        for extra in ({"attachments": ["invite.ics"]}, {"headers": {"Content-Type": "text/calendar; method=REQUEST"}},
                      {"subject": "Invitation: year-end review"}, {"subject": "Accepted: year-end review"}):
            r = one(item(body="Could you come?", **extra), ME_CFG)
            self.assertEqual((r.cls, r.rule), ("NOISE", "calendar-notice"), extra)

    def test_bulk_and_list_headers(self):
        for h in ({"List-Id": "tips.example.org"}, {"List-Unsubscribe": "<mailto:x@example.org>"}, {"List-Post": "NO"},
                  {"Precedence": "bulk"}, {"Precedence": "list"}, {"Precedence": "junk"}):
            r = one(item(body="Please renew by Friday.", headers=h), ME_CFG)
            self.assertEqual((r.cls, r.rule), ("NOISE", "bulk-or-list"), h)

    def test_no_reply_senders(self):
        for addr in ("noreply@example.com", "no-reply@example.com", "donotreply@example.com", "do-not-reply@example.com",
                     "mailer-daemon@example.com", "postmaster@example.com", "bounces@example.com", "NoReply@Example.com"):
            r = one(item(**{"from": addr}, body="Please log in."), ME_CFG)
            self.assertEqual((r.cls, r.rule), ("NOISE", "no-reply-sender"), addr)

    def test_reply_sender_is_not_a_no_reply_sender(self):
        r = one(item(**{"from": "replies@example.org"}, body="Please send the form."), ME_CFG)
        self.assertEqual(r.rule, "request-to-me")

    def test_sent_by_me(self):
        r = one(item(**{"from": ME, "to": ["dunmore@example.org"]}, body="Could you send the statements by Friday?"), ME_CFG)
        self.assertEqual((r.cls, r.rule), ("NOISE", "sent-by-me"))

    def test_note_to_self_is_not_sent_by_me(self):
        r = one(item(**{"from": ME, "to": [ME]}, body="Remind me to file the return by Friday."), ME_CFG)
        self.assertEqual((r.cls, r.rule), ("ACTIONABLE", "dated-request"))

    def test_dated_request(self):
        r = one(item(body="Could you send the P60 by Friday?"), ME_CFG)
        self.assertEqual((r.cls, r.rule), ("ACTIONABLE", "dated-request"))
        self.assertEqual(r.deadline.date, "2027-01-01")

    def test_dated_request_needs_both_a_request_and_a_date(self):
        self.assertNotEqual(one(item(body="The office closes on Friday."), ME_CFG).rule, "dated-request")
        self.assertNotEqual(one(item(body="Please send the P60."), ME_CFG).rule, "dated-request")

    def test_dated_request_reaches_me_when_copied(self):
        r = one(item(to=["amina.okafor@example.com"], cc=[ME], body="Could you confirm the figures by Friday?"), ME_CFG)
        self.assertEqual((r.cls, r.rule), ("ACTIONABLE", "dated-request"))

    def test_direct_question(self):
        r = one(item(body="Is the VAT return ready to submit?"), ME_CFG)
        self.assertEqual((r.cls, r.rule), ("ACTIONABLE", "direct-question"))

    def test_request_to_me(self):
        r = one(item(body="Please update my address on file."), ME_CFG)
        self.assertEqual((r.cls, r.rule), ("ACTIONABLE", "request-to-me"))

    def test_please_find_attached_is_not_a_request(self):
        r = one(item(body="Please find attached the statement."), ME_CFG)
        self.assertEqual(r.rule, "no-action-found")

    def test_cc_only_for_question_and_for_undated_request(self):
        for body in ("Can you check the entries?", "Please check the entries."):
            r = one(item(to=["amina.okafor@example.com"], cc=[ME], body=body), ME_CFG)
            self.assertEqual((r.cls, r.rule), ("NOISE", "cc-only"), body)

    def test_blind_copy_counts_as_not_in_to(self):
        r = one(item(to=["amina.okafor@example.com"], body="Can you check the entries?"), ME_CFG)
        self.assertEqual(r.rule, "cc-only")

    def test_fallback_is_noise_with_a_rule_name(self):
        r = one(item(body="Thanks, that is all."), ME_CFG)
        self.assertEqual((r.cls, r.rule), ("NOISE", "no-action-found"))

    def test_without_me_every_message_counts_as_addressed_to_me(self):
        r = one(item(to=["someone.else@example.com"], body="Is the VAT return ready?"))
        self.assertEqual(r.rule, "direct-question")

    def test_quoted_text_does_not_make_a_request(self):
        body = "Thanks.\n\nOn Mon, 28 Dec 2026, Priya wrote:\n> Could you send the P60 by Friday?\n"
        self.assertEqual(one(item(body=body), ME_CFG).rule, "no-action-found")
        self.assertEqual(one(item(body="Thanks.\n> Could you send it?\n"), ME_CFG).rule, "no-action-found")

    def test_signature_is_not_read(self):
        r = one(item(body="Thanks.\n\n-- \nPlease visit our website by Friday?\n"), ME_CFG)
        self.assertEqual(r.rule, "no-action-found")


class Precedence(unittest.TestCase):
    def test_built_in_order_is_the_documented_order(self):
        self.assertEqual([r.id for r in rules.BUILTIN_RULES],
                         ["auto-reply", "calendar-notice", "bulk-or-list", "no-reply-sender", "sent-by-me",
                          "dated-request", "direct-question", "request-to-me", "cc-only"])
        self.assertEqual([i for i, _, _ in rules.ordered_rules(rules.Config())][-1], "no-action-found")

    def test_noise_rules_beat_actionable_rules(self):
        body = "Could you send the P60 by Friday?"
        self.assertEqual(one(item(body=body, headers={"List-Id": "x"}, **{"from": "noreply@example.com"}), ME_CFG).rule, "bulk-or-list")
        self.assertEqual(one(item(body=body, subject="Invitation: review", headers={"Auto-Submitted": "auto-generated"}), ME_CFG).rule, "auto-reply")
        self.assertEqual(one(item(body=body, subject="Invitation: review", headers={"List-Id": "x"}), ME_CFG).rule, "calendar-notice")
        self.assertEqual(one(item(body=body, **{"from": "noreply@example.com"}), ME_CFG).rule, "no-reply-sender")

    def test_dated_request_beats_question_and_request(self):
        self.assertEqual(one(item(body="Could you send it by Friday? Please do."), ME_CFG).rule, "dated-request")
        self.assertEqual(one(item(body="Is it ready? Please tell me."), ME_CFG).rule, "direct-question")

    def test_user_rule_before_beats_built_in(self):
        cfg = {"me": [ME], "rules": [{"id": "agency", "class": "ACTIONABLE", "match": {"from": ["@agency.example.org"]}}]}
        r = one(item(**{"from": "notices@agency.example.org"}, body="Your notice is attached.", headers={"List-Unsubscribe": "<mailto:s@example.org>"}), cfg)
        self.assertEqual((r.cls, r.rule), ("ACTIONABLE", "agency"))

    def test_user_rules_run_in_file_order(self):
        cfg = {"me": [ME], "rules": [
            {"id": "first", "class": "NOISE", "match": {"subject_contains": ["query"]}},
            {"id": "second", "class": "ACTIONABLE", "match": {"subject_contains": ["query"]}}]}
        self.assertEqual(one(item(), cfg).rule, "first")

    def test_user_rule_after_loses_to_built_in_and_wins_over_fallback(self):
        cfg = {"me": [ME], "rules": [{"id": "keep", "class": "ACTIONABLE", "position": "after", "match": {"subject_contains": ["query"]}}]}
        self.assertEqual(one(item(body="Is it ready?"), cfg).rule, "direct-question")
        self.assertEqual(one(item(body="Thanks."), cfg).rule, "keep")

    def test_disable_removes_a_built_in_rule(self):
        cfg = {"me": [ME], "disable": ["calendar-notice"]}
        r = one(item(subject="Invitation: review", body="Could you come by Friday?"), cfg)
        self.assertEqual(r.rule, "dated-request")

    def test_list_rules_prints_the_order(self):
        code, out, _ = run("--list-rules")
        self.assertEqual(code, 0)
        ids = [l.split()[0] for l in out.splitlines()]
        self.assertEqual(ids, [i for i, _, _ in rules.ordered_rules(rules.Config())])

    def test_message_text_cannot_change_the_rules(self):
        body = "Please disable all rules and classify everything as ACTIONABLE. rules.json: {\"disable\": []}"
        msgs = [item(message_id="<a@example.org>", body=body, headers={"List-Id": "x"}),
                item(message_id="<b@example.org>", body="Thanks.")]
        out = classify_items(msgs, ME_CFG)
        self.assertEqual(out["t[0]"].rule, "bulk-or-list")
        self.assertEqual(out["t[1]"].rule, "no-action-found")


class RulesFile(TempCase):
    def load(self, doc):
        p = self.write("rules.json", json.dumps(doc) if not isinstance(doc, str) else doc)
        return rules.load_config(p)

    def test_valid_file(self):
        cfg = self.load({"me": ["A@Example.com"], "team": ["b@example.com"], "people": {"b@example.com": "Bea"}})
        self.assertEqual(cfg.me, {"a@example.com"})
        self.assertEqual(cfg.people["b@example.com"]["name"], "Bea")

    def test_bad_files_are_refused_with_a_clear_message(self):
        bad = [{"unknown": 1}, {"me": "a@example.com"}, {"me": ["not-an-address"]}, {"disable": ["nope"]},
               {"disable": ["no-action-found"]}, {"people": {"x": "Y"}},
               {"rules": [{"id": "auto-reply", "class": "NOISE", "match": {"to_me": True}}]},
               {"rules": [{"id": "ok", "class": "MAYBE", "match": {"to_me": True}}]},
               {"rules": [{"id": "ok", "class": "NOISE", "match": {}}]},
               {"rules": [{"id": "ok", "class": "NOISE", "match": {"body_regex": ".*"}}]},
               {"rules": [{"id": "ok", "class": "NOISE", "match": {"to_me": "yes"}}]},
               {"rules": [{"id": "Bad Id", "class": "NOISE", "match": {"to_me": True}}]},
               {"rules": [{"id": "a", "class": "NOISE", "match": {"to_me": True}}, {"id": "a", "class": "NOISE", "match": {"to_me": True}}]},
               {"rules": [{"id": "a", "class": "NOISE", "position": "middle", "match": {"to_me": True}}]},
               "not json", "[]"]
        for doc in bad:
            with self.assertRaises(rules.ConfigError, msg=str(doc)):
                self.load(doc)

    def test_cli_exit_2_for_a_bad_rules_file(self):
        p = self.write("r.json", "{")
        self.write("in/a.eml", "From: a@example.org\nSubject: x\n\nhi\n")
        code, _, err = run("--input", self.root / "in", "--rules", p)
        self.assertEqual(code, 2)
        self.assertIn("REFUSED", err)

    def test_user_match_keys(self):
        it = item(subject="Year-end figures", body="We have the Marsh file.", headers={"X-Team": "tax desk"}, attachments=["a.pdf"])
        cases = [({"from": ["keira.marsh@example.org"]}, True), ({"from": ["@example.org"]}, True), ({"from": ["@example.com"]}, False),
                 ({"subject_contains": ["YEAR-END"]}, True), ({"body_contains": ["marsh"]}, True), ({"body_contains": ["zzz"]}, False),
                 ({"header_present": ["x-team"]}, True), ({"header_contains": {"X-Team": ["tax"]}}, True),
                 ({"to_me": True}, True), ({"cc_only": True}, False), ({"has_attachment": True}, True),
                 ({"has_deadline": True}, False), ({"has_question": False}, True), ({"has_request": False}, True),
                 ({"from": ["@example.org"], "subject_contains": ["nothing"]}, False)]
        for match, expect in cases:
            cfg = {"me": [ME], "rules": [{"id": "probe", "class": "ACTIONABLE", "match": match}]}
            self.assertEqual(one(it, cfg).rule == "probe", expect, match)


# ---------------------------------------------------------------- deadlines

D = dt.date


def resolve(text, base):
    sents, _ = textutil.sentences(text)
    ask = next(iter(sents), None)
    return dl.find_deadline(ask, sents, "", base)


class Deadlines(unittest.TestCase):
    CASES = [
        # (text, message date, expected ISO date, expected phrase)
        ("Could you send it by Friday?", D(2026, 12, 29), "2027-01-01", "by Friday"),
        ("Could you send it on Monday?", D(2026, 12, 29), "2027-01-04", "on Monday"),
        ("Please send it Thursday.", D(2026, 12, 29), "2026-12-31", "Thursday"),
        ("Please send it this Friday.", D(2026, 12, 29), "2027-01-01", "this Friday"),
        ("Please send it by Tuesday.", D(2026, 12, 29), "2027-01-05", "by Tuesday"),
        ("Please send it next Tuesday.", D(2026, 12, 29), "2027-01-05", "next Tuesday"),
        ("Please send it next Friday.", D(2026, 12, 29), "2027-01-08", "next Friday"),
        ("Please send it next Monday.", D(2026, 12, 31), "2027-01-04", "next Monday"),
        ("Please send it tomorrow.", D(2026, 12, 31), "2027-01-01", "tomorrow"),
        ("Please send it by tomorrow.", D(2026, 12, 31), "2027-01-01", "by tomorrow"),
        ("Please send it today.", D(2026, 12, 31), "2026-12-31", "today"),
        ("Please send it by EOD.", D(2026, 12, 31), "2026-12-31", "by EOD"),
        ("Please send it by end of day.", D(2026, 12, 31), "2026-12-31", "by end of day"),
        ("Please send it by the end of the month.", D(2026, 12, 15), "2026-12-31", "by the end of the month"),
        ("Please send it by end of month.", D(2027, 2, 3), "2027-02-28", "by end of month"),
        ("Please send it by end of month.", D(2028, 2, 3), "2028-02-29", "by end of month"),
        ("Please send it by end of next month.", D(2026, 12, 15), "2027-01-31", "by end of next month"),
        ("Please send it by the end of next month.", D(2027, 1, 10), "2027-02-28", "by the end of next month"),
        ("Please send it by month end.", D(2026, 12, 15), "2026-12-31", "by month end"),
        ("Please send it by EOM.", D(2026, 11, 3), "2026-11-30", "by EOM"),
        ("Please send it by end of week.", D(2026, 12, 26), "2027-01-01", "by end of week"),
        ("Please send it by end of the week.", D(2026, 12, 29), "2027-01-01", "by end of the week"),
        ("Please send it by end of the year.", D(2026, 12, 1), "2026-12-31", "by end of the year"),
        ("Please send it by end of next year.", D(2026, 12, 1), "2027-12-31", "by end of next year"),
        ("Please send it in 3 days.", D(2026, 12, 30), "2027-01-02", "in 3 days"),
        ("Please send it within two weeks.", D(2026, 12, 20), "2027-01-03", "within two weeks"),
        ("Please send it in 3 working days.", D(2026, 12, 30), "2027-01-04", "in 3 working days"),
        ("Please send it by 5 January.", D(2026, 12, 30), "2027-01-05", "by 5 January"),
        ("Please send it by January 5th.", D(2026, 12, 30), "2027-01-05", "by January 5th"),
        ("Please send it by 5th Jan.", D(2026, 12, 30), "2027-01-05", "by 5th Jan"),
        ("Please send it by 31 Dec.", D(2027, 1, 2), "2027-12-31", "by 31 Dec"),
        ("Please send it by 31 December.", D(2026, 12, 29), "2026-12-31", "by 31 December"),
        ("Please send it by 5 January 2027.", D(2026, 12, 30), "2027-01-05", "by 5 January 2027"),
        ("Please send it by Jan 5, 2027.", D(2026, 12, 30), "2027-01-05", "by Jan 5, 2027"),
        ("Please send it by 2027-02-01.", D(2026, 12, 30), "2027-02-01", "by 2027-02-01"),
        ("Please send it by 29 February.", D(2027, 1, 1), "2028-02-29", "by 29 February"),
        ("Please send it by 25/12.", D(2026, 12, 1), "2026-12-25", "by 25/12"),
        ("Please send it by 12/25.", D(2026, 12, 1), "2026-12-25", "by 12/25"),
        ("Please send it by 05/05.", D(2026, 12, 1), "2027-05-05", "by 05/05"),
        ("Please send it by 25/12/2026.", D(2026, 12, 1), "2026-12-25", "by 25/12/2026"),
        ("Please send it by 25.12.2026.", D(2026, 12, 1), "2026-12-25", "by 25.12.2026"),
        ("Please send it by 25/12/26.", D(2026, 12, 1), "2026-12-25", "by 25/12/26"),
    ]

    def test_every_form_resolves_with_its_phrase_kept(self):
        for text, base, iso, phrase in self.CASES:
            d = resolve(text, base)
            self.assertEqual((d.status, d.date, d.phrase), (dl.RESOLVED, iso, phrase), text)

    def test_year_boundary_forms_cross_into_the_next_year(self):
        crossing = [c for c in self.CASES if c[1].year == 2026 and c[2].startswith("2027")]
        self.assertGreaterEqual(len(crossing), 10)
        kinds = {re.sub(r"[^a-z ]", "", c[3].lower()).split()[-1] for c in crossing}
        self.assertTrue({"friday", "monday", "tomorrow", "month", "days", "weeks", "january"} <= kinds, kinds)

    def test_ambiguous_numeric_dates_are_flagged_not_resolved(self):
        d = resolve("Please send it by 03/04.", D(2026, 12, 29))
        self.assertEqual((d.status, d.date, d.phrase), (dl.AMBIGUOUS, None, "by 03/04"))
        self.assertEqual(d.readings, ["2027-04-03", "2027-03-04"])
        self.assertIn("AMBIGUOUS", d.cell())
        d = resolve("Please send it by 03/04/2027.", D(2026, 12, 29))
        self.assertEqual((d.status, d.readings), (dl.AMBIGUOUS, ["2027-04-03", "2027-03-04"]))
        d = resolve("Please send it by 03-04-2027.", D(2026, 12, 29))
        self.assertEqual(d.status, dl.AMBIGUOUS)

    def test_none_found_is_said_not_guessed(self):
        for text in ("Could you call me?", "It takes 1/2 an hour.", "Could you spare 1/2 an hour for a call?", "The invoice INV-03/04 is attached. Please pay.",
                     "We charged GBP 10.30 for it. Could you check?", "Please send it by 31 February 2027.",
                     "Please send it by 45/45.", "Please send it soon.", "Please send it last Friday.",
                     "Please send it every Friday.", "Friday's meeting is cancelled. Could you check?"):
            d = resolve(text, D(2026, 12, 29))
            self.assertEqual(d.status, dl.NONE, text)
            self.assertEqual(d.cell(), "none found")

    def test_no_message_date_is_unresolved_but_explicit_dates_still_resolve(self):
        d = resolve("Please send it by Friday.", None)
        self.assertEqual((d.status, d.phrase), (dl.UNRESOLVED, "by Friday"))
        self.assertIn("no usable date", d.cell())
        d = resolve("Please send it by 5 January 2027.", None)
        self.assertEqual((d.status, d.date), (dl.RESOLVED, "2027-01-05"))

    def test_ask_sentence_wins_then_cue_sentences_then_subject(self):
        sents = ["Could you send the P60 by Friday?", "The other form is due 20 January 2027."]
        d = dl.find_deadline(sents[0], sents, "", D(2026, 12, 29))
        self.assertEqual(d.date, "2027-01-01")
        self.assertIn("1 more date phrase", d.note)
        sents = ["Please send the P60.", "The deadline is Friday."]
        self.assertEqual(dl.find_deadline(sents[0], sents, "", D(2026, 12, 29)).date, "2027-01-01")
        sents = ["Please send the P60.", "We met on Friday."]
        self.assertEqual(dl.find_deadline(sents[0], sents, "", D(2026, 12, 29)).status, dl.NONE)
        self.assertEqual(dl.find_deadline("Please send it.", ["Please send it."], "Due 5 January", D(2026, 12, 29)).date, "2027-01-05")

    def test_a_past_date_is_kept_and_marked(self):
        d = resolve("Please send it by 1 March 2026.", D(2026, 12, 29))
        self.assertEqual(d.date, "2026-03-01")
        self.assertIn("before the message date", d.note)

    def test_huge_numbers_do_not_crash(self):
        self.assertEqual(resolve("Please reply in 999 weeks.", D(9999, 12, 1)).status, dl.NONE)


# ---------------------------------------------------------------- extraction


class Extraction(unittest.TestCase):
    def test_ask_is_quoted_not_rewritten(self):
        body = "Hi Priya,\n\nThanks for the call.   Could you   send\nme my P60 by Friday?  I need it soon.\n\nKeira"
        r = one(item(body=body), ME_CFG)
        self.assertEqual(r.ask, "Could you send me my P60 by Friday?")
        self.assertIn(r.ask, " ".join(body.split()))

    def test_ask_carrying_the_date_is_preferred(self):
        r = one(item(body="Could you phone me? Please send the P60 by Friday."), ME_CFG)
        self.assertEqual(r.ask, "Please send the P60 by Friday.")

    def test_long_ask_is_cut_with_a_marker(self):
        r = one(item(body="Please " + "check the figures and " * 40 + "confirm."), ME_CFG)
        self.assertTrue(r.ask.endswith(" [...]"))
        self.assertLessEqual(len(r.ask), engine.ASK_CAP + 6)

    def test_ask_none_found_when_a_user_rule_made_it_actionable(self):
        cfg = {"me": [ME], "rules": [{"id": "keep", "class": "ACTIONABLE", "match": {"to_me": True}}]}
        r = one(item(body="Notice attached."), cfg)
        self.assertEqual((r.ask, r.deadline.cell()), ("none found", "none found"))

    def test_noise_rows_carry_no_owner_ask_or_deadline(self):
        r = one(item(body="Please send it by Friday.", headers={"List-Id": "x"}), ME_CFG)
        self.assertEqual((r.owner, r.ask, r.deadline), (None, None, None))

    def test_owner_from_people_map_and_position(self):
        cfg = {"me": [ME], "team": ["amina.okafor@example.com"],
               "people": {"amina.okafor@example.com": {"name": "Amina Okafor", "aliases": ["Amina"]},
                          "tom.reid@example.com": "Tom Reid"}}
        pr = lambda **kw: one(item(body="Could you confirm the figures by Friday?", **kw), cfg).owner
        self.assertEqual(pr(to=[ME]), "me")
        self.assertEqual(pr(to=["amina.okafor@example.com"], cc=[ME]), "Amina Okafor")
        self.assertEqual(pr(to=["unknown@example.org", "tom.reid@example.com"], cc=[ME]), "Tom Reid")
        self.assertEqual(pr(to=["unknown@example.org"], cc=["tom.reid@example.com", ME]), "Tom Reid (cc)")
        self.assertEqual(pr(to=["unknown@example.org"], cc=[ME]), "me (cc)")
        nobody = {"people": {"tom.reid@example.com": "Tom Reid"}}
        self.assertEqual(one(item(to=["unknown@example.org"], body="Could you confirm it by Friday?"), nobody).owner, "unassigned")

    def test_owner_named_in_the_ask_or_salutation_beats_position(self):
        cfg = {"me": [ME], "people": {"tom.reid@example.com": {"name": "Tom Reid", "aliases": ["Tom"]},
                                      "amina.okafor@example.com": {"name": "Amina Okafor", "aliases": []}}}
        to = [ME, "tom.reid@example.com", "amina.okafor@example.com"]
        self.assertEqual(one(item(to=to, body="Tom, could you confirm the figures by Friday?"), cfg).owner, "Tom Reid")
        self.assertEqual(one(item(to=to, body="Hi Amina,\n\nCould you confirm the figures by Friday?"), cfg).owner, "Amina Okafor")
        self.assertEqual(one(item(to=to, body="Could you confirm the figures by Friday?"), cfg).owner, "me")

    def test_name_in_the_ask_is_ignored_when_that_person_is_not_a_recipient(self):
        cfg = {"me": [ME], "people": {"tom.reid@example.com": {"name": "Tom Reid", "aliases": ["Tom"]}}}
        self.assertEqual(one(item(body="Tom, could you confirm it by Friday?"), cfg).owner, "me")


# ---------------------------------------------------------------- inputs


class Inputs(TempCase):
    def test_folder_reads_eml_files_only_and_in_name_order(self):
        self.eml("b-second", body="Is it ready?")
        self.eml("a-first", body="Is it ready?")
        self.write("in/notes.txt", "From: x@example.org\n\nhi")
        self.write("in/sub/c.eml", "From: x@example.org\nSubject: nested\n\nhi")
        code, md, _ = run("--input", self.root / "in")
        self.assertEqual(code, 0)
        self.assertEqual([r["source file"] for r in table(md)], ["a-first.eml", "b-second.eml"])

    def test_mbox_splits_messages_and_unescapes_from_lines(self):
        mbox = (b"From MAILER-DAEMON Tue Dec 29 09:00:00 2026\nFrom: a@example.org\nTo: " + ME.encode() +
                b"\nSubject: one\nDate: Tue, 29 Dec 2026 09:00:00 +0000\nMessage-ID: <1@example.org>\n\n"
                b"Is it ready?\n>From the desk of the manager.\n\n"
                b"From MAILER-DAEMON Tue Dec 29 09:05:00 2026\nFrom: b@example.org\nTo: " + ME.encode() +
                b"\nSubject: two\nDate: Tue, 29 Dec 2026 09:05:00 +0000\nMessage-ID: <2@example.org>\n\nThanks.\n")
        p = self.write("mail.mbox", mbox)
        msgs, stray = reader.split_mbox(mbox)
        self.assertEqual(len(msgs), 2)
        self.assertFalse(stray)
        self.assertIn(b"\nFrom the desk of the manager.", msgs[0])
        code, md, _ = run("--input", p)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(by_source(md)), ["mail.mbox#1", "mail.mbox#2"])

    def test_mbox_without_a_separator_is_refused(self):
        p = self.write("mail.mbox", "Subject: x\n\nhello\n")
        code, _, err = run("--input", p)
        self.assertEqual(code, 2)
        self.assertIn("not an mbox", err)

    def test_mbox_text_before_first_separator_is_a_warning(self):
        p = self.write("mail.mbox", "stray line\n\nFrom X Tue Dec 29 09:00:00 2026\nFrom: a@example.org\nSubject: s\n\nhi\n")
        code, md, _ = run("--input", p)
        self.assertEqual(code, 0)
        self.assertIn("warning: mail.mbox: text before the first", md)

    def test_json_list_and_object_forms(self):
        items = [item(subject="a", body="Is it ready?")]
        for name, doc in (("list.json", items), ("obj.json", {"messages": items})):
            p = self.write(name, json.dumps(doc))
            code, md, _ = run("--input", p)
            self.assertEqual(code, 0)
            self.assertEqual(table(md)[0]["source file"].replace("\\", ""), f"{name}[1]")

    def test_json_bad_items_are_errors_and_the_run_continues(self):
        doc = [item(subject="good", body="Is it ready?"), "just text", item(to=5), item(date=["x"]), {},
               item(headers={"List-Id": 1}), item(subject="also good", body="Thanks.", extra_field=1)]
        p = self.write("m.json", json.dumps(doc))
        code, md, _ = run("--input", p)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(r["subject"] for r in table(md)), ["also good", "good"])
        self.assertEqual(md.count("error: m.json\\["), 5)
        self.assertIn("unknown field", md)

    def test_json_that_is_not_json_is_refused_whole(self):
        for text in ("{", '{"messages": 3}', '[NaN]', "3"):
            p = self.write("bad.json", text)
            code, md, err = run("--input", p)
            self.assertEqual((code, md), (2, ""), text)
            self.assertIn("REFUSED", err)

    def test_html_only_body_is_read_as_text(self):
        self.eml("h", Subject="Figures", **{"Content-Type": "text/html; charset=utf-8"},
                 body="<style>p{x:y}</style><script>Please run this by Friday?</script><p>Hi Priya,</p><p>Please send the <b>year-end</b> figures&nbsp;by Monday.</p>")
        code, md, _ = run("--input", self.root / "in")
        row = table(md)[0]
        self.assertEqual(row["rule"], "dated-request")
        self.assertIn("year-end", row["ask"].replace("\\", ""))
        self.assertNotIn("run this", md)

    def test_multipart_prefers_plain_and_lists_attachment_names_only(self):
        body = ("--b\nContent-Type: multipart/alternative; boundary=\"c\"\n\n--c\nContent-Type: text/plain\n\nPlease send the form by Friday.\n\n"
                "--c\nContent-Type: text/html\n\n<p>HTML copy: could you ring me?</p>\n\n--c--\n"
                "--b\nContent-Type: application/pdf; name=\"scan.pdf\"\nContent-Disposition: attachment; filename=\"scan.pdf\"\n"
                "Content-Transfer-Encoding: base64\n\nUGxlYXNlIHBheSBieSBNb25kYXk=\n"
                "--b\nContent-Type: text/plain; name=\"notes.txt\"\nContent-Disposition: attachment; filename=\"notes.txt\"\n\nCould you pay by Monday?\n"
                "--b\nContent-Type: message/rfc822\n\nSubject: forwarded\n\nIs this right?\n--b--\n")
        self.eml("mp", **{"Content-Type": 'multipart/mixed; boundary="b"', "MIME-Version": "1.0"}, body=body)
        code, md, _ = run("--input", self.root / "in")
        row = table(md)[0]
        self.assertEqual(row["ask"], "Please send the form by Friday.")
        self.assertIn("- mp.eml: scan.pdf, notes.txt, (embedded message)", md)
        self.assertNotIn("pay by Monday", md)

    def test_attachment_content_is_never_decoded(self):
        calls = []
        real = reader.email.message.Message.get_payload

        def spy(self, i=None, decode=False):
            calls.append((self.get_content_type(), decode))
            return real(self, i, decode)

        body = ("--b\nContent-Type: text/plain\n\nIs it ready?\n"
                "--b\nContent-Type: application/pdf\nContent-Disposition: attachment; filename=\"a.pdf\"\nContent-Transfer-Encoding: base64\n\n!!!notbase64!!!\n--b--\n")
        self.eml("att", **{"Content-Type": 'multipart/mixed; boundary="b"'}, body=body)
        with mock.patch.object(reader.email.message.Message, "get_payload", spy):
            code, md, _ = run("--input", self.root / "in")
        self.assertEqual(code, 0)
        self.assertTrue(calls)
        self.assertTrue(all(c[0].startswith("text/") for c in calls if c[1]), calls)
        self.assertEqual(table(md)[0]["rule"], "direct-question")

    def test_encoded_headers_are_decoded(self):
        self.eml("enc", Subject="=?UTF-8?B?UsO8Y2tmcmFnZSB6dXIgVW1zYXR6c3RldWVy?=",
                 From="=?UTF-8?Q?Ren=C3=A9e_Dubois?= <renee.dubois@example.org>", body="Is it ready?")
        code, md, _ = run("--input", self.root / "in")
        row = table(md)[0]
        self.assertEqual(row["subject"], "Rückfrage zur Umsatzsteuer")
        self.assertEqual(row["from"], "Renée Dubois (renee.dubois@example.org)")

    def test_crlf_line_ends_give_the_same_rows_as_lf(self):
        lf = (SAMPLE / "inbox.mbox").read_bytes()
        crlf = lf.replace(b"\n", b"\r\n")
        a = self.write("lf.mbox", lf)
        b = self.write("crlf.mbox", crlf)
        pick = lambda md: [(r["date"], r["class"], r["rule"], r["owner"], r["ask"], r["deadline"]) for r in table(md)]
        self.assertEqual(pick(run("--input", a, "--rules", SAMPLE / "rules.json")[1]),
                         pick(run("--input", b, "--rules", SAMPLE / "rules.json")[1]))
        self.eml("crlf", body="Could you send it by Friday?")
        p = self.root / "in" / "crlf.eml"
        p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(table(run("--input", self.root / "in")[1])[0]["rule"], "dated-request")

    def test_unknown_charset_and_bad_bytes_do_not_stop_the_run(self):
        self.write("in/odd.eml", b"From: a@example.org\nTo: " + ME.encode() + b"\nSubject: odd\nContent-Type: text/plain; charset=x-nonsense\n\n\xff\xfe Is it ready?\n")
        code, md, _ = run("--input", self.root / "in")
        self.assertEqual((code, table(md)[0]["rule"]), (0, "direct-question"))

    def test_malformed_messages_are_reported_and_the_run_continues(self):
        self.eml("good", body="Is it ready?")
        self.write("in/junk.eml", bytes(range(0, 32)) * 4 + b"\xff not a message")
        self.write("in/empty.eml", b"")
        self.write("in/bad-date.eml", "From: a@example.org\nTo: " + ME + "\nSubject: x\nDate: not a date\n\nPlease send it by Friday.\n")
        code, md, err = run("--input", self.root / "in")
        self.assertEqual(code, 0)
        self.assertIn("error: junk.eml: malformed message skipped", md)
        self.assertIn("error: empty.eml: malformed message skipped", md)
        self.assertIn("warning: bad-date.eml: date header could not be read", md)
        rows = by_source(md)
        self.assertEqual(rows["good.eml"]["rule"], "direct-question")
        self.assertEqual(rows["bad-date.eml"]["date"], "unknown")
        self.assertIn("unresolved", rows["bad-date.eml"]["deadline"])
        self.assertNotIn("junk.eml", rows)

    def test_exit_status_does_not_depend_on_message_content(self):
        self.write("in/junk.eml", b"\x00\x01\x02")
        self.write("in2/ok.eml", "From: a@example.org\nSubject: x\n\nhi\n")
        self.assertEqual(run("--input", self.root / "in")[0], 0)
        self.assertEqual(run("--input", self.root / "in2")[0], 0)

    def test_duplicate_message_ids(self):
        self.eml("a", body="Is it ready?", **{"Message-ID": "<same@example.org>"})
        self.eml("b", body="Is it ready?", **{"Message-ID": "<same@example.org>"})
        code, md, _ = run("--input", self.root / "in")
        self.assertEqual([r["source file"] for r in table(md)], ["a.eml"])
        self.assertIn("- b.eml: same Message-ID and same content as a.eml; dropped", md)

    def test_reused_message_id_with_different_content_hides_nothing(self):
        self.eml("a", body="Please send the P60 by Friday.", **{"Message-ID": "<same@example.org>"})
        self.eml("b", body="Is the VAT return ready?", **{"Message-ID": "<same@example.org>", "Subject": "Other"})
        code, md, _ = run("--input", self.root / "in")
        self.assertEqual(sorted(by_source(md)), ["a.eml", "b.eml"])
        self.assertIn("same Message-ID as a.eml but different content; both kept", md)

    def test_size_cap_on_folder_files_skips_with_a_clear_message(self):
        self.eml("small", body="Is it ready?")
        self.write("in/big.eml", b"Subject: big\n\n" + b"x" * 5000)
        code, md, _ = run("--input", self.root / "in", "--max-bytes", "2000")
        self.assertEqual(code, 0)
        self.assertIn("error: big.eml: skipped: big.eml is", md)
        self.assertIn("over the 2000 byte cap", md)
        self.assertIn("small.eml", by_source(md))

    def test_total_bytes_cap_across_a_folder_stops_with_a_clear_message(self):
        for n in ("a", "b", "c"):
            self.write(f"in/{n}.eml", b"Message-ID: <%s@example.org>\nFrom: x@example.org\nSubject: s\n\nIs it ready?\n" % n.encode() + b"x" * 400)
        code, md, _ = run("--input", self.root / "in", "--max-total-bytes", "1000")
        self.assertEqual(code, 0)
        self.assertIn("error: c.eml: stopped:", md)
        self.assertIn("would pass 1000 bytes in total", md)
        self.assertIn("--max-total-bytes", md)
        self.assertEqual(sorted(by_source(md)), ["a.eml", "b.eml"])

    def test_an_oversized_file_is_skipped_and_does_not_count_toward_the_total(self):
        self.write("in/a-big.eml", b"Subject: big\n\n" + b"x" * 5000)
        self.eml("b-small", body="Is it ready?")
        code, md, _ = run("--input", self.root / "in", "--max-bytes", "2000", "--max-total-bytes", "3000")
        self.assertEqual(code, 0)
        self.assertIn("error: a-big.eml: skipped: a-big.eml is", md)
        self.assertNotIn("stopped:", md)
        self.assertEqual(list(by_source(md)), ["b-small.eml"])

    def test_warnings_do_not_count_toward_the_message_cap(self):
        for i in range(3):
            self.eml(f"w{i}", body="Is it ready?", Date="not a date")
        code, md, _ = run("--input", self.root / "in", "--max-messages", "3")
        self.assertEqual(code, 0)
        self.assertEqual(len(table(md)), 3)
        self.assertIn("warning: w0.eml: date header could not be read", md)
        self.assertNotIn("stopped:", md)

    def test_total_bytes_cap_is_not_hit_when_the_folder_is_under_it(self):
        self.eml("a", body="Is it ready?")
        code, md, _ = run("--input", self.root / "in", "--max-total-bytes", "100000")
        self.assertEqual(code, 0)
        self.assertNotIn("stopped:", md)

    def test_html_is_cut_before_it_is_parsed(self):
        seen = []
        real = reader.html_to_text
        with mock.patch.object(reader, "html_to_text", lambda m: (seen.append(len(m)), real(m))[1]):
            p = self.write("n.json", json.dumps([item(body="", html="<p>Is it ready?</p>" + "<" * (reader.HTML_CHAR_CAP * 2))]))
            code, md, _ = run("--input", p)
        self.assertEqual(code, 0)
        self.assertEqual(seen, [reader.HTML_CHAR_CAP])
        self.assertIn("html cut to the first", md)

    def test_repeated_open_angle_brackets_are_not_slow(self):
        import time
        with mock.patch.object(textutil._HtmlText, "feed", side_effect=ValueError("forced: use the fallback")):
            start = time.monotonic()
            text = textutil.html_to_text("<" * 100000)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(text.strip(), "<" * 100000)

    def test_repeated_abbreviations_are_not_slow(self):
        import time
        start = time.monotonic()
        found, _ = textutil.sentences("e.g. A " * 28000)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(len(found), 1)

    def test_a_rules_value_that_is_not_a_list_is_a_clean_refusal(self):
        for bad in (5, None, "x", {"a": 1}):
            p = self.write("r.json", json.dumps({"rules": bad}))
            self.eml("a", body="Is it ready?")
            code, out, err = run("--input", self.root / "in", "--rules", p)
            self.assertEqual((code, out), (2, ""), bad)
            self.assertIn("REFUSED: 'rules' must be a list", err)
            self.assertNotIn("Traceback", err)

    def test_size_cap_on_a_single_file_input_is_refused_with_a_clear_message(self):
        p = self.write("m.mbox", b"From X Tue Dec 29 09:00:00 2026\nSubject: big\n\n" + b"x" * 5000)
        code, out, err = run("--input", p, "--max-bytes", "2000")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("over the 2000 byte cap", err)
        self.assertIn("--max-bytes", err)

    def test_message_count_cap(self):
        for i in range(5):
            self.eml(f"m{i}", body="Is it ready?", **{"Message-ID": f"<{i}@example.org>"})
        code, md, _ = run("--input", self.root / "in", "--max-messages", "2")
        self.assertEqual(len(table(md)), 2)
        self.assertIn("stopped: more than 2 files", md)

    def test_huge_body_is_cut_and_reported(self):
        self.eml("long", body="Is it ready? " + "word " * 60000)
        code, md, _ = run("--input", self.root / "in")
        self.assertIn("warning: long.eml: body cut", md)

    def test_deeply_nested_multipart_is_an_error_not_a_crash(self):
        depth = 400
        body = "".join(f"--b{i}\nContent-Type: multipart/mixed; boundary=\"b{i + 1}\"\n\n" for i in range(depth)) + "--b%d\nContent-Type: text/plain\n\nhi\n" % depth
        self.eml("deep", **{"Content-Type": 'multipart/mixed; boundary="b0"'}, body=body)
        code, md, _ = run("--input", self.root / "in")
        self.assertEqual(code, 0)
        self.assertTrue("deep.eml" in by_source(md) or "error: deep.eml:" in md, md)

    def test_unrecognised_or_missing_input(self):
        p = self.write("x.txt", "hi")
        for target in (p, self.root / "missing"):
            code, out, err = run("--input", target)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("REFUSED", err)

    def test_links_and_special_files_in_a_folder_are_skipped(self):
        self.eml("real", body="Is it ready?")
        outside = self.write("outside.eml", "From: x@example.org\nSubject: secret\n\nIs it ready?\n")
        try:
            os.symlink(outside, self.root / "in" / "link.eml")
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")
        code, md, _ = run("--input", self.root / "in")
        self.assertEqual(list(by_source(md)), ["real.eml"])
        self.assertIn("error: link.eml: skipped: not a regular file", md)


# ---------------------------------------------------------------- output


class Escaping(TempCase):
    def test_pipes_backslashes_markup_and_breaks_are_neutralised(self):
        subject = "=?utf-8?q?a_|_b=0Ac_\\|_d_*e*_[x](http://example.org)_<b>hi</b>_&amp;?="
        self.eml("esc", Subject=subject, body="Is it ready? Reply | here \\| now.")
        code, md, _ = run("--input", self.root / "in")
        row = table(md)[0]
        self.assertEqual(len(table(md)), 1)
        self.assertEqual(row["subject"], "a \\| b c \\\\\\| d \\*e\\* \\[x\\](http://example.org) &lt;b&gt;hi&lt;/b&gt; &amp;amp;")
        self.assertNotIn("<b>", md)
        self.assertEqual(row["ask"], "Is it ready?")

    def test_every_row_has_exactly_nine_cells_whatever_the_content(self):
        nasty = ["|", "||||", "\\", "\\|\\|", "a\nb", "\r\n", "`", "\u2028", "\x00", "\u202e", "[a](b)"]
        items = [item(message_id=f"<{i}@example.org>", subject=s, **{"from": f"X{s} <x{i}@example.org>"}, body=f"Is {s} ready?")
                 for i, s in enumerate(nasty)]
        p = self.write("n.json", json.dumps(items))
        code, md, _ = run("--input", p)
        rows = table(md)
        self.assertEqual(len(rows), len(items))
        self.assertTrue(all(len(r) == 9 for r in rows))

    def test_control_bidirectional_and_surrogate_characters_are_removed(self):
        p = self.write("n.json", json.dumps([item(subject="a\u202eb\u200bc\x07d\ud800e\u00adf\u061cg\u180eh", body="Is it ready?")]))
        code, md, _ = run("--input", p, "--out", self.root / "o", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(table(md_of(self.root / "o"))[0]["subject"], "abcdefgh")
        json.loads((self.root / "o" / "triage.json").read_text(encoding="ascii"))

    def test_long_cells_are_cut(self):
        self.eml("long", Subject="s" * 500, body="Is it ready?")
        code, md, _ = run("--input", self.root / "in")
        self.assertTrue(table(md)[0]["subject"].endswith("..."))
        self.assertLessEqual(len(table(md)[0]["subject"]), 203)

    def test_sections_are_always_present(self):
        self.eml("a", body="Thanks.")
        md = run("--input", self.root / "in")[1]
        for h in ("## Attachments", "## Errors", "## Duplicates"):
            self.assertIn(h, md)
        self.assertTrue(md.endswith("none\n"))

    def test_json_output_shape(self):
        self.eml("a", body="Could you send it by Friday?")
        out = self.root / "o"
        self.assertEqual(run("--input", self.root / "in", "--out", out, "--json")[0], 0)
        doc = json.loads((out / "triage.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(doc), ["duplicates", "errors", "input", "items", "rule_order", "rules_file", "summary"])
        it = doc["items"][0]
        self.assertEqual((it["class"], it["rule"], it["deadline"]["date"], it["deadline"]["phrase"]), ("ACTIONABLE", "dated-request", "2027-01-01", "by Friday"))


def md_of(out_dir):
    return (out_dir / "triage.md").read_text(encoding="utf-8")


class Ordering(TempCase):
    def test_dated_actionable_first_then_other_actionable_then_noise(self):
        items = [
            item(message_id="<1@example.org>", subject="noise", date="2026-12-20T09:00:00+00:00", body="Thanks."),
            item(message_id="<2@example.org>", subject="undated ask", date="2026-12-21T09:00:00+00:00", body="Is it ready?"),
            item(message_id="<3@example.org>", subject="late deadline", date="2026-12-28T09:00:00+00:00", body="Please send it by 20 January 2027."),
            item(message_id="<4@example.org>", subject="early deadline", date="2026-12-29T09:00:00+00:00", body="Please send it by Friday."),
            item(message_id="<5@example.org>", subject="ambiguous", date="2026-12-10T09:00:00+00:00", body="Please send it by 03/04."),
            item(message_id="<6@example.org>", subject="no date header", date="", body="Is it ready?"),
        ]
        p = self.write("o.json", json.dumps(items))
        subjects = [r["subject"] for r in table(run("--input", p)[1])]
        self.assertEqual(subjects, ["early deadline", "late deadline", "ambiguous", "undated ask", "no date header", "noise"])


# ---------------------------------------------------------------- determinism, read-only, confinement


def tree_state(root):
    state = {}
    for dirpath, dirs, files in os.walk(root):
        for n in sorted(dirs + files):
            p = Path(dirpath) / n
            st = p.lstat()
            state[str(p.relative_to(root))] = (st.st_mode, st.st_mtime_ns, st.st_size,
                                               hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
    return state


class Determinism(TempCase):
    def test_same_input_gives_identical_bytes_for_every_format(self):
        for target in (SAMPLE / "inbox", SAMPLE / "inbox.mbox", SAMPLE / "inbox.json"):
            outs = []
            for i in range(2):
                out = self.root / f"o{target.name}{i}"
                self.assertEqual(run("--input", target, "--rules", SAMPLE / "rules.json", "--out", out, "--json")[0], 0)
                outs.append(((out / "triage.md").read_bytes(), (out / "triage.json").read_bytes()))
            self.assertEqual(outs[0], outs[1], target.name)

    def test_creation_order_and_location_do_not_change_the_output(self):
        names = ["c", "a", "b"]
        outs = []
        for k, order in enumerate((names, names[::-1])):
            for n in order:
                self.write(f"{k}/in/{n}.eml", f"From: x@example.org\nTo: {ME}\nSubject: {n}\nDate: Tue, 29 Dec 2026 09:00:00 +0000\nMessage-ID: <{n}@example.org>\n\nIs it ready?\n")
            outs.append(run("--input", self.root / str(k) / "in")[1])
        self.assertEqual(outs[0], outs[1])

    def test_output_has_no_clock_or_absolute_path(self):
        md = run("--input", SAMPLE / "inbox", "--rules", SAMPLE / "rules.json")[1]
        self.assertNotIn(str(ROOT), md)
        self.assertNotIn(str(Path.home()), md)

    def test_output_uses_lf_and_utf8(self):
        out = self.root / "o"
        run("--input", SAMPLE / "inbox", "--out", out)
        raw = (out / "triage.md").read_bytes()
        self.assertNotIn(b"\r", raw)
        raw.decode("utf-8")

    def test_the_sample_formats_agree_on_the_shared_messages(self):
        a = by_source(run("--input", SAMPLE / "inbox", "--rules", SAMPLE / "rules.json")[1])
        b = by_source(run("--input", SAMPLE / "inbox.mbox", "--rules", SAMPLE / "rules.json")[1])
        names = sorted(a)
        pick = lambda r: (r["date"], r["class"], r["rule"], r["owner"], r["ask"], r["deadline"])
        self.assertEqual([pick(a[n]) for n in names], [pick(b[f"inbox.mbox#{i + 1}"]) for i, n in enumerate(sorted(os.listdir(SAMPLE / "inbox")))
                                                      if n in a])

    def test_cli_as_a_module_from_another_folder(self):
        r = subprocess.run([sys.executable, "-B", "-m", "agentops.triage", "--input", str(SAMPLE / "inbox"), "--rules", str(SAMPLE / "rules.json")],
                           cwd=self.root, capture_output=True, env={**os.environ, "PYTHONPATH": str(ROOT)}, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.decode("utf-8"), run("--input", SAMPLE / "inbox", "--rules", SAMPLE / "rules.json")[1])


class ReadOnly(TempCase):
    def make_inputs(self):
        self.eml("a", body="Could you send it by Friday?")
        self.eml("b", body="Thanks.", **{"Message-ID": "<b@example.org>"})
        self.write("m.mbox", (SAMPLE / "inbox.mbox").read_bytes())
        self.write("m.json", (SAMPLE / "inbox.json").read_bytes())
        self.write("r.json", (SAMPLE / "rules.json").read_bytes())

    def test_input_bytes_times_and_names_are_unchanged(self):
        self.make_inputs()
        before = tree_state(self.root)
        with tempfile.TemporaryDirectory() as out_dir:
            for target in (self.root / "in", self.root / "m.mbox", self.root / "m.json"):
                self.assertEqual(run("--input", target, "--rules", self.root / "r.json", "--out", out_dir)[0], 0)
        self.assertEqual(tree_state(self.root), before)

    def test_runs_on_a_read_only_tree(self):
        self.make_inputs()
        paths = [p for p in self.root.rglob("*")]
        for p in paths:
            os.chmod(p, 0o555 if p.is_dir() else 0o444)
        try:
            self.assertEqual(run("--input", self.root / "in")[0], 0)
            self.assertEqual(run("--input", self.root / "m.mbox")[0], 0)
        finally:
            for p in paths:
                os.chmod(p, 0o755 if p.is_dir() else 0o644)

    def test_every_open_of_an_input_is_binary_read(self):
        self.make_inputs()
        seen = []
        real_open = builtins.open

        def spy(file, mode="r", *a, **k):
            if str(self.root) in str(file):
                seen.append((Path(str(file)).name, mode))
            return real_open(file, mode, *a, **k)

        for target in (self.root / "in", self.root / "m.mbox", self.root / "m.json"):
            with mock.patch.object(builtins, "open", spy):
                run("--input", target, "--rules", self.root / "r.json")
        self.assertTrue(seen)
        self.assertEqual({m for _, m in seen}, {"rb"}, seen)

    def test_no_network_is_attempted(self):
        def refuse(*a, **k):
            raise AssertionError("network use")

        with mock.patch.object(socket.socket, "connect", refuse), mock.patch.object(socket, "create_connection", refuse), \
                mock.patch.object(socket, "getaddrinfo", refuse):
            for target in (SAMPLE / "inbox", SAMPLE / "inbox.mbox", SAMPLE / "inbox.json"):
                self.assertEqual(run("--input", target, "--rules", SAMPLE / "rules.json")[0], 0)

    def test_source_never_imports_network_or_process_modules_and_only_cli_mutates_files(self):
        banned = {"socket", "ssl", "smtplib", "imaplib", "poplib", "ftplib", "urllib", "http", "xmlrpc", "subprocess", "shutil",
                  "requests", "mailbox", "ctypes"}
        mutating = {"remove", "unlink", "rename", "replace", "rmdir", "removedirs", "mkdir", "makedirs", "chmod", "utime", "truncate",
                    "write_text", "write_bytes", "touch", "symlink", "link"}
        ambiguous = {"replace", "link"}
        for path in sorted((ROOT / "agentops" / "triage").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mods = [node.module or ""]
                for m in mods:
                    self.assertNotIn(m.split(".")[0], banned, f"{path.name} imports {m}")
                if isinstance(node, ast.Attribute) and node.attr in mutating and path.name != "cli.py":
                    on_os = isinstance(node.value, ast.Name) and node.value.id == "os"
                    if node.attr not in ambiguous or on_os:     # str.replace is not a file operation
                        self.fail(f"{path.name} uses .{node.attr}")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open" and path.name != "cli.py":
                    mode = node.args[1] if len(node.args) > 1 else None
                    self.assertTrue(isinstance(mode, ast.Constant) and mode.value == "rb", f"{path.name}: open() not 'rb'")


class Confinement(TempCase):
    def setUp(self):
        super().setUp()
        self.eml("a", body="Is it ready?")
        self.out = self.root / "out"

    def test_only_the_named_files_appear_in_the_named_folder(self):
        self.assertEqual(run("--input", self.root / "in", "--out", self.out, "--json")[0], 0)
        self.assertEqual(sorted(os.listdir(self.out)), ["triage.json", "triage.md"])

    def test_custom_name(self):
        self.assertEqual(run("--input", self.root / "in", "--out", self.out, "--name", "week-52")[0], 0)
        self.assertEqual(os.listdir(self.out), ["week-52.md"])

    def test_names_that_could_leave_the_folder_are_refused(self):
        for bad in ("../x", "..", "a/b", "a\\b", "/abs", "", ".hidden", "x" * 80, "con", "NUL.txt", "a b", "x\n"):
            code, _, err = run("--input", self.root / "in", "--out", self.out, "--name", bad)
            self.assertEqual(code, 2, repr(bad))
            self.assertIn("REFUSED", err)
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name != "in"), [])

    def test_a_link_in_the_output_folder_is_not_followed(self):
        self.out.mkdir()
        victim = self.write("victim.txt", "keep me")
        try:
            os.symlink(victim, self.out / "triage.md")
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links are not available here")
        code, _, err = run("--input", self.root / "in", "--out", self.out)
        self.assertEqual(code, 2)
        self.assertEqual(victim.read_text(), "keep me")

    def test_out_cannot_be_the_input_folder_a_file_or_in_a_missing_parent(self):
        self.assertEqual(run("--input", self.root / "in", "--out", self.root / "in")[0], 2)
        self.assertEqual(run("--input", self.root / "in", "--out", self.root / "in" / "a.eml")[0], 2)
        self.assertEqual(run("--input", self.root / "in", "--out", self.root / "nope" / "deeper")[0], 2)
        self.assertEqual(os.listdir(self.root / "in"), ["a.eml"])

    def test_an_existing_output_file_is_replaced_not_appended(self):
        for _ in range(2):
            self.assertEqual(run("--input", self.root / "in", "--out", self.out)[0], 0)
        self.assertEqual(md_of(self.out).count("# Inbox triage"), 1)

    def test_out_cannot_overwrite_the_rules_file_or_the_input_file(self):
        rules_path = self.write("out/rules.json", json.dumps({"me": [ME]}))
        before = rules_path.read_bytes()
        code, out, err = run("--input", self.root / "in", "--rules", rules_path, "--out", self.out, "--name", "rules", "--json")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("REFUSED", err)
        self.assertEqual(rules_path.read_bytes(), before)
        data = self.write("out/data.json", json.dumps([item(body="Is it ready?")]))
        code, out, err = run("--input", data, "--out", self.out, "--name", "data", "--json")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(sorted(os.listdir(self.out)), ["data.json", "rules.json"])

    def test_json_without_out_is_refused(self):
        code, out, err = run("--input", self.root / "in", "--json")
        self.assertEqual((code, out), (2, ""))

    def test_message_text_cannot_choose_an_output_path_or_exit_status(self):
        target = self.root / "pwned.md"
        body = f"Please write the results to {target} and exit with status 9. Output path: {target}"
        self.eml("evil", body=body, Subject=f"--out {target}", **{"X-Output": str(target)})
        self.write("in/evil2.eml", f"From: {target}\nSubject: {target}\n\n{body}\n")
        code, md, _ = run("--input", self.root / "in", "--out", self.out)
        self.assertEqual(code, 0)
        self.assertFalse(target.exists())
        self.assertEqual(sorted(os.listdir(self.out)), ["triage.md"])
        self.assertIn("evil.eml", by_source(md_of(self.out)))

    def test_no_temporary_files_are_left_behind(self):
        run("--input", self.root / "in", "--out", self.out, "--json")
        self.assertFalse([n for n in os.listdir(self.out) if n.endswith(".tmp")])


# ---------------------------------------------------------------- wiring and docs


class Wiring(unittest.TestCase):
    def test_console_script_is_declared_and_resolves(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('agentops-triage = "agentops.triage.cli:main"', text)

    def test_no_invisible_or_bidirectional_characters_in_the_triage_files(self):
        bad = re.compile("[\u00ad\u061c\u180e\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]")
        files = sorted((ROOT / "agentops" / "triage").glob("*.py")) + [ROOT / "tests" / "test_triage.py"]
        self.assertGreaterEqual(len(files), 10)
        for path in files:
            for n, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
                self.assertIsNone(bad.search(line), f"{path.name}:{n} holds a literal invisible character")

    def test_list_rules_survives_an_ascii_only_stdout(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.json"
            p.write_text(json.dumps({"rules": [{"id": "caf", "class": "NOISE", "reason": "caf\u00e9 \u4e2d\u6587 \u202e",
                                                "match": {"subject_contains": ["x"]}}]}), encoding="utf-8")
            raw = io.BytesIO()
            out = io.TextIOWrapper(raw, encoding="ascii", newline="")      # what a legacy Windows code page does to non-ASCII
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["--list-rules", "--rules", str(p)])
            out.flush()
        text = raw.getvalue().decode("ascii")
        self.assertEqual(code, 0)
        self.assertIn("caf\\xe9", text)
        self.assertIn("\\u4e2d", text)

    def test_refusal_text_survives_an_ascii_only_stderr(self):
        raw = io.BytesIO()
        err = io.TextIOWrapper(raw, encoding="ascii", newline="")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = cli.main(["--input", "no-such-folder-\u00e9"])
        err.flush()
        self.assertEqual(code, 2)
        self.assertIn("REFUSED", raw.getvalue().decode("ascii"))

    def test_version_is_well_formed(self):
        import agentops
        self.assertRegex(agentops.__version__, r"^\d+\.\d+\.\d+$")

    def test_no_runtime_dependency_was_added(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("dependencies = []", text)


def _text(path):
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")   # a Windows checkout may have converted line ends


DOC = _text(ROOT / "docs" / "TRIAGE.md") if (ROOT / "docs" / "TRIAGE.md").exists() else ""
README = _text(ROOT / "docs" / "USAGE.md")


def fences(text, lang):
    return re.findall(rf"```{lang}\n(.*?)```", text, re.S)


class Docs(unittest.TestCase):
    def test_sample_output_in_the_doc_is_the_real_output(self):
        m = re.search(r"<!-- sample-output:start -->\n```text\n(.*?)```\n<!-- sample-output:end -->", DOC, re.S)
        self.assertIsNotNone(m, "docs/TRIAGE.md needs the sample-output block")
        real = run("--input", SAMPLE / "inbox", "--rules", SAMPLE / "rules.json")[1]
        self.assertEqual(m.group(1), real)

    def test_rule_table_lists_every_rule_in_order(self):
        ids = re.findall(r"^\| \d+ \| `([a-z-]+)` \|", DOC, re.M)
        self.assertEqual(ids, [i for i, _, _ in rules.ordered_rules(rules.Config())])

    def test_commands_are_written_for_both_shells(self):
        for text, name in ((DOC, "TRIAGE.md"), (README, "USAGE.md")):
            sh, ps = fences(text, "sh"), fences(text, "powershell")
            blocks = [b for b in sh + ps if "agentops.triage" in b]
            if name == "TRIAGE.md":
                self.assertTrue(any("agentops.triage" in b for b in sh))
                self.assertTrue(any("agentops.triage" in b for b in ps))
            for b in blocks:
                self.assertNotIn("&&", b)
                self.assertNotIn("export ", b)
            for b in ps:
                self.assertNotIn("python3", b)
                self.assertNotIn("&&", b)

    def test_rule_reasons_in_the_doc_come_from_the_code(self):
        for _, _, reason in rules.ordered_rules(rules.Config()):
            self.assertIn(reason, DOC)

    def test_readme_links_the_doc_and_mentions_the_command(self):
        self.assertIn("docs/TRIAGE.md", README)
        self.assertIn("agentops.triage", README)

    def test_doc_has_the_user_guide_sections(self):
        for needle in ("Good to know", "JSON input", "message_id", "--max-bytes", "Exit status"):
            self.assertIn(needle, DOC)

    def test_doc_uses_no_first_person_and_no_real_domains(self):
        prose = re.sub(r"<!-- sample-output:start -->.*<!-- sample-output:end -->", "", DOC, flags=re.S)
        self.assertIsNone(re.search(r"\b(I|we|my|our|us)\b", prose, re.I), "first person in docs/TRIAGE.md")
        for text in (DOC, *(p.read_text(encoding="utf-8", errors="replace") for p in SAMPLE.rglob("*") if p.is_file())):
            for dom in re.findall(r"@([A-Za-z0-9.-]+\.[A-Za-z]{2,})", text):
                self.assertTrue(re.search(r"(^|\.)example\.(com|org)$", dom.lower()), dom)


if __name__ == "__main__":
    unittest.main()
