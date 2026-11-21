"""Post-send auditor: re-checks what actually left, from the Sent folder copy.

The pre-send guard checks what we meant to send. The auditor checks the server's
copy of what was sent: format, recipients against the do-not-contact list,
forbidden Bcc, and attachments against approved hashes (images such as tracking
pixels or pasted placeholders are flagged). Results go to an audit log; FAILs
also go to an alerts log for a human. It is incremental: each message is audited
once, tracked in a state file.

Here the "Sent folder" is a directory of .eml files (the mock backend writes
one per send). Swap `iter_sent` for an IMAP fetch in production.

    python -m agentops.mail.auditor --sent DIR --policy DIR --state state.json --audit audit.jsonl --alerts alerts.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from email.header import decode_header, make_header
from email.utils import getaddresses
from pathlib import Path

from .lint import lint_message
from .policy import Policy, load_policy


def _dec(v) -> str:
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:  # undecodable header: keep raw
        return str(v or "")


def attachments(msg) -> list[dict]:
    out = []
    for part in msg.walk():
        if part.get_content_disposition() in ("attachment", "inline") and part.get_content_maintype() != "multipart" \
                and (part.get_filename() or part.get_content_maintype() != "text"):
            data = part.get_payload(decode=True) or b""
            out.append({"filename": _dec(part.get_filename()), "type": part.get_content_type(),
                        "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return out


def audit_message(raw: bytes, msg_id: str, policy: Policy) -> dict:
    msg, lint_probs = lint_message(raw)
    fails = ["lint: " + p for p in lint_probs]
    warns: list[str] = []
    atts = attachments(msg)
    for a in atts:
        name = a["filename"].lower()
        if a["type"].startswith("image/") or name.endswith((".gif", ".png", ".jpg", ".jpeg")):
            fails.append(f"image attachment {a['filename'] or a['type']} (tracking pixel or pasted placeholder?)")
        elif a["sha256"] not in policy.approved_attachment_sha256:
            fails.append(f"attachment {a['filename'] or a['type']} is not an approved file (sha256 {a['sha256'][:12]}...)")
    roles = {h: [(n, a.lower()) for n, a in getaddresses(msg.get_all(h, []))] for h in ("To", "Cc", "Bcc")}
    for role, lst in roles.items():
        for _, a in lst:
            hit = policy.dnc_hit(a)
            if hit:
                fails.append(f"do-not-contact match in {role}: {a} ({hit})")
            if role == "Bcc" and a in policy.forbidden_bcc:
                fails.append(f"forbidden Bcc: {a}")
            if role != "Bcc" and policy.verdict(a) != "IN":
                warns.append(f"{role} recipient not screened IN: {a}")
    return {"id": msg_id, "date": msg.get("Date"), "from": _dec(msg.get("From")), "subject": _dec(msg.get("Subject")),
            "to": [a for _, a in roles["To"]], "cc": [a for _, a in roles["Cc"]], "bcc": [a for _, a in roles["Bcc"]],
            "attachments": atts, "lint": "FAIL" if lint_probs else "PASS", "fails": fails, "warns": warns,
            "result": "FAIL" if fails else "WARN" if warns else "PASS"}


def iter_sent(sent_dir: Path):
    for p in sorted(Path(sent_dir).glob("*.eml")):
        yield p.name, p.read_bytes()


def scan_once(sent_dir, policy: Policy, state_path, audit_path, alerts_path) -> list[dict]:
    state_path = Path(state_path)
    seen = set(json.loads(state_path.read_text(encoding="utf-8")).get("seen", [])) if state_path.exists() else set()
    results = []
    for msg_id, raw in iter_sent(Path(sent_dir)):
        if msg_id in seen:
            continue
        rec = audit_message(raw, msg_id, policy)
        results.append(rec)
        with open(audit_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
        if rec["result"] == "FAIL":
            with open(alerts_path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"id": msg_id, "fails": rec["fails"]}, sort_keys=True) + "\n")
        seen.add(msg_id)
    state_path.write_text(json.dumps({"seen": sorted(seen)}), encoding="utf-8", newline="\n")
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Post-send auditor (one pass)")
    for k in ("--sent", "--policy", "--state", "--audit", "--alerts"):
        ap.add_argument(k, required=True)
    a = ap.parse_args(argv)
    res = scan_once(a.sent, load_policy(a.policy), a.state, a.audit, a.alerts)
    for r in res:
        print(r["result"], r["id"], "|", "; ".join(r["fails"] + r["warns"]))
    print(f"audited {len(res)} new message(s)")
    return 1 if any(r["result"] == "FAIL" for r in res) else 0


if __name__ == "__main__":
    sys.exit(main())
