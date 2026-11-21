"""Read-only email format linter.

Catches the defects that make a professional email look broken in the
recipient's client: unstyled paragraphs that collapse in Outlook, plain-text-only
messages that render hard-wrapped mid-sentence, large gaps, duplicated sign-offs,
leftover template placeholders and box-drawing signature rules.

    python -m agentops.mail.lint --html draft.html
    python -m agentops.mail.lint --eml sent_message.eml
Exit code 1 on any FAIL.
"""
from __future__ import annotations

import argparse
import email
import re
import sys
from email.message import Message


def _unquoted(html_body: str) -> str:
    return html_body.split("wrote:", 1)[0]  # ignore quoted reply history


def lint_html(html_body: str) -> list[str]:
    probs: list[str] = []
    body = _unquoted(html_body)
    ps = re.findall(r"<p\b([^>]*)>", body, re.I)
    if not ps:
        probs.append("no <p> paragraphs: body is not structured HTML")
    bare = [a for a in ps if "margin" not in a.lower()]
    if bare:
        probs.append(f"{len(bare)} <p> without inline margin (collapses in Outlook)")
    if "━" in body or "─" in body:
        probs.append("signature rule drawn with box characters; use a styled table/div")
    if re.search(r">\s*--\s*<br", body):
        probs.append('"--" signature separator present')
    if re.search(r"(<br\s*/?>\s*){3,}", body, re.I):
        probs.append("3+ consecutive <br> (large gap)")
    if re.search(r"(<p[^>]*>\s*(&nbsp;|<br\s*/?>)?\s*</p>\s*){2,}", body, re.I):
        probs.append("2+ empty paragraphs in a row (large gap)")
    if len(re.findall(r"\b(kind|best|warm)\s+regards\b", body, re.I)) > 1:
        probs.append("duplicate sign-off (more than one 'regards')")
    if re.search(r"\{\{[A-Z_]+\}\}", body):
        probs.append("unreplaced template placeholder")
    return probs


def lint_plain(text: str) -> list[str]:
    if re.search(r"\n\s*\n\s*\n", _unquoted(text).replace("\r", "")):
        return ["double blank lines in plain-text part"]
    return []


def lint_message(raw: bytes) -> tuple[Message, list[str]]:
    msg = email.message_from_bytes(raw)
    probs: list[str] = []
    if "text/html" not in [p.get_content_type() for p in msg.walk()]:
        probs.append("plain-text only (no HTML part): renders hard-wrapped mid-sentence")
    for part in msg.walk():
        if part.get_content_disposition() == "attachment":
            continue
        ct = part.get_content_type()
        if ct in ("text/html", "text/plain"):
            text = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
            probs += lint_html(text) if ct == "text/html" else lint_plain(text)
    return msg, probs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--html")
    g.add_argument("--eml")
    a = ap.parse_args(argv)
    if a.html:
        with open(a.html, encoding="utf-8") as f:
            probs = lint_html(f.read())
        name = a.html
    else:
        with open(a.eml, "rb") as f:
            _, probs = lint_message(f.read())
        name = a.eml
    print("PASS" if not probs else "FAIL", name, "|", "; ".join(probs))
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
