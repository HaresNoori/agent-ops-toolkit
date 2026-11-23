"""IMAP/SMTP mail backend for the bridge (standard library only).

Drafts live in the mailbox's Drafts folder, so a human can open and review them
in any mail client. That is also why the drift check matters: `load_draft`
returns what is in the Drafts folder *now*, including edits made in the client
after approval, and the bridge refuses to send if that no longer matches the
approved digest.

    draft    IMAP APPEND to Drafts, flagged \\Draft, tagged X-Agentops-Draft-Id
    load     IMAP UID SEARCH by that header, FETCH the full message, parse it
    send     SMTP: envelope recipients To + Cc + Bcc; the Bcc header is removed
             from the transmitted copy. Then APPEND the full copy (Bcc kept) to
             Sent, and delete the draft.

Safety choices:
  * The password is read from an environment variable named in the config, at
    the moment it is needed. It is never stored, logged or returned.
  * TLS by default (IMAPS/SMTPS, or STARTTLS). Plaintext is refused unless the
    host is loopback AND `allow_insecure_loopback` is set, which exists only for
    local test servers.
  * Both parts are base64 transfer-encoded, so the HTML survives the IMAP round
    trip byte for byte and the drift check compares like with like.
  * Exactly one draft must match a draft id. Zero or several is an error, never
    a guess.

Config (inside the bridge's config.json):
    "backend": {"type": "imap_smtp", "imap_host": "mail.example.com", "imap_port": 993,
                "smtp_host": "mail.example.com", "smtp_port": 465, "username": "ops@example.com",
                "password_env": "AGENTOPS_MAIL_PASSWORD", "security": "ssl",
                "drafts_folder": "Drafts", "sent_folder": "Sent"}
    security: "ssl" (implicit TLS), "starttls", or "plain" (loopback test servers only)
"""
from __future__ import annotations

import email
import imaplib
import ipaddress
import os
import re
import smtplib
import ssl
import time
import uuid
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid

from ..mail.builder import html_to_text

DRAFT_HEADER = "X-Agentops-Draft-Id"
ID_RE = re.compile(r"[0-9a-f]{32}")
SECURITY = ("ssl", "starttls", "plain")


class MailBackendError(RuntimeError):
    """A backend failure. Messages never include the password or message bodies.

    `maybe_sent` is False only when the failure certainly happened before any byte
    reached the SMTP server's DATA phase; the bridge then knows nothing went out."""

    def __init__(self, message: str, maybe_sent: bool = False):
        super().__init__(message)
        self.maybe_sent = maybe_sent


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _q(mailbox: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9 ._/-]{1,100}", mailbox):
        raise MailBackendError("folder names may use letters, digits, space, . _ / - only")
    return '"' + mailbox + '"'


class ImapSmtpBackend:
    def __init__(self, *, imap_host: str, smtp_host: str, username: str, password_env: str,
                 imap_port: int | None = None, smtp_port: int | None = None, security: str = "ssl",
                 drafts_folder: str = "Drafts", sent_folder: str = "Sent", allow_insecure_loopback: bool = False,
                 timeout: float = 30.0, ssl_context: ssl.SSLContext | None = None):
        if security not in SECURITY:
            raise MailBackendError(f"security must be one of {SECURITY}")
        if security == "plain" and not (allow_insecure_loopback and _is_loopback(imap_host) and _is_loopback(smtp_host)):
            raise MailBackendError("plaintext is allowed only to loopback test servers with allow_insecure_loopback")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,63}", password_env or ""):
            raise MailBackendError("password_env must name an environment variable (UPPER_CASE)")
        self.imap_host, self.smtp_host, self.username = imap_host, smtp_host, username
        self.security, self.password_env, self.timeout = security, password_env, timeout
        self.imap_port = imap_port or (993 if security == "ssl" else 143)
        self.smtp_port = smtp_port or {"ssl": 465, "starttls": 587, "plain": 25}[security]
        self.drafts, self.sent = _q(drafts_folder), _q(sent_folder)
        self.ctx = ssl_context or ssl.create_default_context()

    @classmethod
    def from_config(cls, cfg: dict) -> "ImapSmtpBackend":
        try:  # unknown keys (a typo such as "sent_foler") are refused, not silently ignored
            return cls(**{k: v for k, v in cfg.items() if k != "type"})
        except TypeError as e:
            raise MailBackendError(f"invalid backend config: {e}") from None

    # -- connections ---------------------------------------------------------
    def _password(self) -> str:
        pw = os.environ.get(self.password_env)
        if not pw:
            raise MailBackendError(f"mail password not set in ${self.password_env} (fail closed)")
        return pw

    def _imap(self) -> imaplib.IMAP4:
        pw = self._password()  # fail closed before opening any socket
        m = None
        try:
            if self.security == "ssl":
                m = imaplib.IMAP4_SSL(self.imap_host, self.imap_port, ssl_context=self.ctx, timeout=self.timeout)
            else:
                m = imaplib.IMAP4(self.imap_host, self.imap_port, timeout=self.timeout)
                if self.security == "starttls":
                    m.starttls(ssl_context=self.ctx)
            m.login(self.username, pw)
            return m
        except (imaplib.IMAP4.error, OSError) as e:
            if m is not None:
                _close_imap(m)
            raise MailBackendError(f"IMAP connection or login failed: {type(e).__name__}") from None

    def _smtp(self) -> smtplib.SMTP:
        pw = self._password()
        s = None
        try:
            if self.security == "ssl":
                s = smtplib.SMTP_SSL(self.smtp_host, self.smtp_port, context=self.ctx, timeout=self.timeout)
            else:
                s = smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=self.timeout)
                if self.security == "starttls":
                    s.starttls(context=self.ctx)
            s.login(self.username, pw)
            return s
        except (smtplib.SMTPException, OSError) as e:
            if s is not None:
                s.close()
            raise MailBackendError(f"SMTP connection or login failed: {type(e).__name__}") from None

    @staticmethod
    def _ok(typ: str, what: str) -> None:
        if typ != "OK":
            raise MailBackendError(f"IMAP {what} failed")

    # -- the four backend methods -------------------------------------------------
    def health(self) -> dict:
        m = self._imap()
        try:
            typ, _ = m.select(self.drafts, readonly=True)
            return {"backend": "imap_smtp", "imap": self.imap_host, "drafts_folder_ok": typ == "OK",
                    "security": self.security}
        finally:
            _logout(m)

    def save_draft(self, details: dict) -> str:
        draft_id = uuid.uuid4().hex
        msg = _compose(details)
        msg[DRAFT_HEADER] = draft_id
        m = self._imap()
        try:
            typ, _ = m.append(self.drafts, r"(\Draft \Seen)", imaplib.Time2Internaldate(time.time()),
                              msg.as_bytes(policy=policy.SMTP))
            self._ok(typ, "APPEND to Drafts")
        finally:
            _logout(m)
        return draft_id

    def _find(self, m: imaplib.IMAP4, draft_id: str) -> tuple[bytes, bytes]:
        if not ID_RE.fullmatch(draft_id):
            raise MailBackendError("malformed draft id")
        self._ok(m.select(self.drafts)[0], "SELECT Drafts")
        typ, data = m.uid("SEARCH", None, "HEADER", DRAFT_HEADER, draft_id)
        self._ok(typ, "SEARCH")
        uids = (data[0] or b"").split()
        if len(uids) != 1:
            raise MailBackendError(f"expected exactly one draft for this id, found {len(uids)}")
        typ, data = m.uid("FETCH", uids[0], "(BODY.PEEK[])")
        self._ok(typ, "FETCH")
        raw = next((part[1] for part in data if isinstance(part, tuple)), None)
        if raw is None:
            raise MailBackendError("draft body not returned by server")
        return uids[0], raw

    def load_draft(self, draft_id: str) -> dict:
        """What the client would send now, parsed from the Drafts folder."""
        m = self._imap()
        try:
            _, raw = self._find(m, draft_id)
        finally:
            _logout(m)
        return _parse(raw)

    def send(self, draft_id: str, expected: dict | None = None) -> str:
        """Send the draft. If `expected` is given (what the caller just verified), the fetched draft must
        still equal it, which closes the window between the caller's drift check and this send."""
        self.last_warnings: list[str] = []
        m = self._imap()
        try:
            try:  # everything before SMTP: any failure here certainly sent nothing
                uid, raw = self._find(m, draft_id)
                d = _parse(raw)
                if expected is not None and any(d[k] != expected.get(k, [] if k in ("cc", "bcc") else None)
                                                for k in ("sender", "to", "cc", "bcc", "subject", "html")):
                    raise MailBackendError("draft changed between verification and send")
                rcpts = d["to"] + d["cc"] + d["bcc"]
                if not rcpts:
                    raise MailBackendError("draft has no recipients")
                # The transmitted message is rebuilt from the verified fields only, never the raw draft: a
                # header or MIME part added in the client (Reply-To, an attachment, its Message-ID) cannot ride
                # along. The plain-text part is regenerated from the verified HTML.
                msg = _compose(d)
                sent_copy = msg.as_bytes(policy=policy.SMTP)  # Bcc kept on the sender's copy
                del msg["Bcc"]
                wire = msg.as_bytes(policy=policy.SMTP)
            except MailBackendError:
                raise
            except Exception as e:  # noqa: BLE001 - nothing has reached SMTP yet, so this is certainly not sent
                raise MailBackendError(f"could not read the draft: {type(e).__name__}") from None
            s = self._smtp()  # a connection or login failure here: nothing has been sent
            try:
                refused = s.sendmail(d["sender"], rcpts, wire)
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as e:
                raise MailBackendError(f"SMTP refused the envelope: {type(e).__name__}", maybe_sent=False) from None
            except (smtplib.SMTPException, OSError) as e:  # e.g. dropped during DATA: outcome unknown
                raise MailBackendError(f"SMTP send failed: {type(e).__name__}", maybe_sent=True) from None
            finally:
                try:
                    s.quit()
                except (smtplib.SMTPException, OSError):
                    pass
            if refused:
                raise MailBackendError(f"server refused {len(refused)} of {len(rcpts)} recipient(s); the others "
                                       "were sent", maybe_sent=True)
            # The message is out. Tidy-up failures are returned as warnings (the bridge reports and journals
            # them), never raised, so nothing here can trigger a resend.
            for step, fn in (
                ("copy to Sent", lambda: m.append(self.sent, r"(\Seen)", imaplib.Time2Internaldate(time.time()),
                                                  sent_copy)),
                ("select Drafts", lambda: m.select(self.drafts)),
                ("flag the sent draft deleted", lambda: m.uid("STORE", uid, "+FLAGS", r"(\Deleted)")),
                # UID EXPUNGE (RFC 4315) removes only this draft, never other messages the user flagged
                ("remove the sent draft", lambda: m.uid("EXPUNGE", uid)),
            ):
                try:
                    typ = fn()[0]
                except (imaplib.IMAP4.error, OSError) as e:
                    typ = type(e).__name__
                if typ != "OK":
                    self.last_warnings.append(f"{step} failed ({typ}): check the mailbox; the sent draft may still "
                                              "be in Drafts and must not be sent again from the client")
                    break
            return str(msg["Message-ID"])
        finally:
            _logout(m)


def _close_imap(m: imaplib.IMAP4) -> None:
    try:
        m.shutdown()
    except (imaplib.IMAP4.error, OSError):
        pass


def _logout(m: imaplib.IMAP4) -> None:
    try:
        m.logout()
    except (imaplib.IMAP4.error, OSError):
        pass


def _compose(d: dict) -> EmailMessage:
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"], msg["To"], msg["Subject"] = d["sender"], ", ".join(d["to"]), d["subject"]
    if d.get("cc"):
        msg["Cc"] = ", ".join(d["cc"])
    if d.get("bcc"):
        msg["Bcc"] = ", ".join(d["bcc"])
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    msg["Message-ID"] = make_msgid(domain=d["sender"].split("@")[-1] or "localhost")
    # bytes + base64: no line-ending rewriting, so the HTML round-trips exactly
    msg.set_content(html_to_text(d["html"]).encode("utf-8"), maintype="text", subtype="plain", cte="base64",
                    params={"charset": "utf-8"})
    msg.add_alternative(d["html"].encode("utf-8"), maintype="text", subtype="html", cte="base64",
                        params={"charset": "utf-8"})
    return msg


def _parse(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw, policy=policy.default)

    def addrs(h: str) -> list[str]:
        return [a.strip().lower() for _, a in getaddresses(msg.get_all(h, [])) if a.strip()]

    html_part = msg.get_body(preferencelist=("html",))
    if html_part is None:
        raise MailBackendError("draft has no HTML part")
    sender = addrs("From")
    return {"sender": sender[0] if sender else "", "to": addrs("To"), "cc": addrs("Cc"), "bcc": addrs("Bcc"),
            "subject": str(msg.get("Subject", "")), "html": html_part.get_content()}
