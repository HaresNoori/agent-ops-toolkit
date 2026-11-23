"""Mail backends for the bridge.

`MockMailBackend` stands in for a real mail client (a desktop client add-on,
IMAP/SMTP, or a provider API). It stores drafts as JSON and writes each sent
message as a MIME .eml into a Sent directory, which the post-send auditor reads.
A real backend implements the same four methods.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path

from ..mail.builder import html_to_text


class BackendRefused(ValueError):
    """Raised before anything is sent."""
    maybe_sent = False


class MockMailBackend:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        (self.root / "drafts").mkdir(parents=True, exist_ok=True)
        (self.root / "sent").mkdir(parents=True, exist_ok=True)

    def health(self) -> dict:
        return {"backend": "mock", "root_exists": self.root.exists()}

    def save_draft(self, details: dict) -> str:
        draft_id = uuid.uuid4().hex[:12]
        (self.root / "drafts" / f"{draft_id}.json").write_text(json.dumps(details, sort_keys=True), encoding="utf-8")
        return draft_id

    def load_draft(self, draft_id: str) -> dict:
        """What the client would actually send now. It may differ from what was reviewed."""
        return json.loads((self.root / "drafts" / f"{draft_id}.json").read_text(encoding="utf-8"))

    def send(self, draft_id: str, expected: dict | None = None) -> str:
        d = self.load_draft(draft_id)
        if expected is not None and d != expected:
            raise BackendRefused("draft changed between verification and send")
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = d["sender"], ", ".join(d["to"]), d["subject"]
        if d.get("cc"):
            msg["Cc"] = ", ".join(d["cc"])
        if d.get("bcc"):
            msg["Bcc"] = ", ".join(d["bcc"])  # kept on the sender's Sent copy, as real clients do
        msg["Date"] = format_datetime(datetime.now(timezone.utc))
        msg["Message-ID"] = make_msgid(domain="mock.invalid")
        msg.set_content(html_to_text(d["html"]))
        msg.add_alternative(d["html"], subtype="html")
        n = len(list((self.root / "sent").glob("*.eml"))) + 1
        (self.root / "sent" / f"{n:05d}.eml").write_bytes(bytes(msg))
        (self.root / "drafts" / f"{draft_id}.json").unlink()
        return msg["Message-ID"]
