"""Pre-send guard. Every outbound message passes through `check` before any send.

Checks, in order:
  1. safety sources load (policy files, sent ledger); if not, FAIL closed
  2. the HTML is byte-identical to the builder's output for this body
  3. format lint
  4. sender is on the allowlist
  5. each recipient: well-formed, not do-not-contact, screened IN, not already
     contacted (sent-ledger dedup), not a forbidden Bcc
  6. a human approval record matches the exact package digest

Result: PASS (send may proceed), NEEDS_APPROVAL (clean, awaiting a human), FAIL.

    python -m agentops.mail.guard --policy DIR --ledger sent.jsonl --body body.txt --html out.html \
        --from ops@example.test --to someone@example.com --subject "..." [--approval approval.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..ledger import LedgerError, SentLedger, norm
from . import approval as A
from .builder import DEMO_SIGNATURE, Signature, build_html
from .lint import lint_html
from .policy import ADDR_RE, Policy, PolicyError, load_policy


@dataclass
class Draft:
    sender: str
    to: list[str]
    subject: str
    body_text: str
    html: str
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    optout: bool = False

    def package(self) -> dict:
        return A.package(self.sender, self.to, self.cc, self.bcc, self.subject, self.html)

    def digest(self) -> str:
        return A.package_digest(self.package())


def check(draft: Draft, policy: Policy | str | Path, ledger: SentLedger, signature: Signature,
          approval: dict | None = None, log_path: str | Path | None = None) -> dict:
    fails: list[str] = []
    digest = draft.digest()
    try:
        if not isinstance(policy, Policy):
            policy = load_policy(policy)
        sent_rows = ledger.entries()
    except (PolicyError, LedgerError) as exc:
        return _finish({"result": "FAIL", "fails": [f"safety source unavailable: {exc}"], "digest": digest}, log_path)

    try:
        rebuilt = build_html(draft.body_text, signature, draft.optout)
        if rebuilt.encode("utf-8") != draft.html.encode("utf-8"):
            fails.append("HTML is not the builder output for this body (typed, pasted or hand-edited)")
    except ValueError as exc:
        fails.append(f"builder could not build the body: {exc}")
    fails += ["lint: " + p for p in lint_html(draft.html)]

    if norm(draft.sender) not in policy.allowed_senders:
        fails.append(f"sender not allowlisted: {draft.sender}")
    if not draft.to:
        fails.append("no To recipient")
    if not draft.subject.strip():
        fails.append("empty subject")
    already = {norm(x) for r in sent_rows for x in r.get("to", []) + r.get("cc", [])}
    for role, lst in (("To", draft.to), ("Cc", draft.cc), ("Bcc", draft.bcc)):
        for addr in lst:
            a = norm(addr)
            if not ADDR_RE.fullmatch(a):
                fails.append(f"malformed recipient in {role}: {addr}")
                continue
            hit = policy.dnc_hit(a)
            if hit:
                fails.append(f"do-not-contact match in {role}: {a} ({hit})")
            if role == "Bcc":
                if a in policy.forbidden_bcc:
                    fails.append(f"forbidden Bcc: {a}")
                continue
            v = policy.verdict(a)
            if v != "IN":
                fails.append(f"recipient {v} in screening register: {a}")
            if a in already:
                fails.append(f"already contacted (sent ledger): {a}")

    rec = {"result": "FAIL" if fails else "PASS", "fails": fails, "digest": digest}
    if not fails:
        try:
            A.verify(approval, digest)
        except A.ApprovalError as exc:
            if approval:  # a record was supplied but does not match: that is a failure, not a wait
                rec.update(result="FAIL", fails=[f"approval: {exc}"])
            else:
                rec.update(result="NEEDS_APPROVAL", next="show the exact copy to a human; record their words against this digest")
    return _finish(rec, log_path, draft)


def _finish(rec: dict, log_path, draft: Draft | None = None) -> dict:
    rec["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if draft is not None:
        rec.update(sender=norm(draft.sender), to=[norm(x) for x in draft.to], cc=[norm(x) for x in draft.cc],
                   bcc=[norm(x) for x in draft.bcc], subject=draft.subject)
    if log_path:
        with open(log_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pre-send guard")
    ap.add_argument("--policy", required=True)
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--body", required=True)
    ap.add_argument("--html", required=True)
    ap.add_argument("--from", dest="sender", required=True)
    ap.add_argument("--to", action="append", default=[])
    ap.add_argument("--cc", action="append", default=[])
    ap.add_argument("--bcc", action="append", default=[])
    ap.add_argument("--subject", required=True)
    ap.add_argument("--optout", action="store_true")
    ap.add_argument("--approval")
    ap.add_argument("--log")
    a = ap.parse_args(argv)
    d = Draft(a.sender, a.to, a.subject, Path(a.body).read_text(encoding="utf-8"),
              Path(a.html).read_text(encoding="utf-8"), a.cc, a.bcc, a.optout)
    appr = json.loads(Path(a.approval).read_text(encoding="utf-8")) if a.approval else None
    rec = check(d, a.policy, SentLedger(a.ledger), DEMO_SIGNATURE, appr, a.log)
    print(json.dumps(rec, indent=1))
    return 0 if rec["result"] == "PASS" else 2 if rec["result"] == "NEEDS_APPROVAL" else 1


if __name__ == "__main__":
    sys.exit(main())
