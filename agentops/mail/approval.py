"""Approval records bound to the exact message package.

A human approves what they saw: sender, recipients, subject and the exact HTML.
The record stores a SHA-256 of that canonical package. Change one character of
the body, add a Cc, or swap the subject, and the approval no longer verifies.
The same digest is what the mail bridge uses as its single-use send token.
"""
from __future__ import annotations

import hashlib
import json
import time

from ..ledger import norm


class ApprovalError(ValueError):
    pass


def package(sender: str, to: list[str], cc: list[str], bcc: list[str], subject: str, html: str) -> dict:
    return {"sender": norm(sender), "to": sorted(norm(x) for x in to), "cc": sorted(norm(x) for x in cc),
            "bcc": sorted(norm(x) for x in bcc), "subject": subject,
            "html_sha256": hashlib.sha256(html.encode("utf-8")).hexdigest()}


def package_digest(pkg: dict) -> str:
    return hashlib.sha256(json.dumps(pkg, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def make_record(digest: str, approved_by: str, quote: str, ts: str | None = None) -> dict:
    """Record a human's approval of one digest. `quote` is their words, verbatim."""
    return {"package_sha256": digest, "approved_by": approved_by, "quote": quote,
            "ts": ts or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def verify(record: dict | None, digest: str) -> None:
    if not record:
        raise ApprovalError("no approval record")
    if not str(record.get("approved_by", "")).strip() or not str(record.get("quote", "")).strip():
        raise ApprovalError("approval record needs approved_by and a verbatim quote")
    if record.get("package_sha256") != digest:
        raise ApprovalError("approval is for a different package (copy, recipients or subject changed)")
