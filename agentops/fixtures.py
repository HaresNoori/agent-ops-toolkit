"""Fake-but-labelled demo environment. Every address uses reserved domains
(example.com / .org / .net, .test, .invalid) and every person is fictional."""
from __future__ import annotations

import json
from pathlib import Path

SENDER = "ops@advisory.example.test"
SIGNATURE = {"name": "Alex Example", "title": "Operations Lead (demo)", "org": "Example Advisory Ltd (fictional)"}
FORBIDDEN_BCC = "manager@advisory.example.test"

LEAD_A = "partner@alpha.example.com"      # screened IN, never contacted
LEAD_B = "info@beta.example.com"          # screened IN, already in the sent ledger
LEAD_C = "hello@blocked.example.org"      # on the do-not-contact list
LEAD_D = "cfo@gamma.example.net"          # screened IN, raced by two workers
LEAD_E = "someone@unscreened.example.net" # never screened

DEMO_BODY = """Dear Jordan,

Thank you for your note about the new operations hire and the review planned for next quarter.

We help small teams set up the processes and checks that make that kind of review straightforward. A short call could show whether that would be useful before your next board meeting.

Would 20 minutes next week suit?

Kind regards,
Alex Example"""


def make_home(root: str | Path, mode: str = "drafts") -> Path:
    home = Path(root)
    (home / "policy").mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"mode": mode, "allow_senders": [SENDER], "channel": "email",
                                                  "ledger": "ledger.jsonl"}, indent=1), encoding="utf-8")
    (home / "signature.json").write_text(json.dumps(SIGNATURE), encoding="utf-8")
    (home / "policy" / "dnc.txt").write_text("# do-not-contact (demo)\nblocked.example.org\nonce-asked-us-to-stop@example.net\n",
                                             encoding="utf-8")
    (home / "policy" / "senders.txt").write_text(SENDER + "\n", encoding="utf-8")
    (home / "policy" / "screening.csv").write_text(
        "target,verdict\n@alpha.example.com,IN\n@beta.example.com,IN\n@gamma.example.net,IN\n"
        "@blocked.example.org,IN\n@out-of-scope.example.com,OUT\n@paused.example.com,HOLD\n", encoding="utf-8")
    (home / "policy" / "audit.json").write_text(json.dumps({"forbidden_bcc": [FORBIDDEN_BCC],
                                                            "approved_attachment_sha256": []}), encoding="utf-8")
    seed = {"ts": "2026-01-05T09:00:00Z", "channel": "email", "sender": SENDER, "to": [LEAD_B], "cc": [],
            "package_sha256": "0" * 64, "message_id": "<seed@mock.invalid>", "lead_id": None}
    (home / "ledger.jsonl").write_text(json.dumps(seed, sort_keys=True) + "\n", encoding="utf-8")
    return home


def set_mode(home: str | Path, mode: str) -> None:
    p = Path(home) / "config.json"
    c = json.loads(p.read_text(encoding="utf-8"))
    c["mode"] = mode
    p.write_text(json.dumps(c, indent=1), encoding="utf-8")
