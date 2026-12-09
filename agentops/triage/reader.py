"""Read exported messages: a folder of .eml files, an .mbox file or a JSON file.

Everything is opened read-only ('rb') and nothing is written, moved, deleted or marked. The mbox file is split here
rather than with the `mailbox` module, because `mailbox.mbox` opens the file for writing and takes a lock.
Attachment content is never read: only the file name is kept. This module imports no network module.
"""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import email.utils
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

from .textutil import BODY_CHAR_CAP, html_to_text

HTML_CHAR_CAP = 4 * BODY_CHAR_CAP   # markup is cut to this before it is parsed

DEFAULT_MAX_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_MESSAGES = 20_000
DEFAULT_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_HEADER_VALUE_CAP = 1000
_HEADER_COUNT_CAP = 300
JSON_FIELDS = {"message_id", "from", "to", "cc", "subject", "date", "body", "html", "headers", "attachments"}


class InputError(Exception):
    """The input as a whole cannot be used (not one message). The CLI exits with status 2."""


@dataclass
class Msg:
    source: str
    index: int
    message_id: str = ""
    date: dt.datetime | None = None
    date_text: str = ""
    from_name: str = ""
    from_addr: str = ""
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    subject: str = ""
    headers: dict[str, str] = field(default_factory=dict)   # lower-case name -> first value
    body: str = ""
    attachments: list[str] = field(default_factory=list)
    is_calendar: bool = False
    warnings: list[str] = field(default_factory=list)

    def fingerprint(self) -> str:
        """Hash of what the message says, used to tell a true duplicate from a reused Message-ID."""
        h = hashlib.sha256()
        for part in (self.from_addr, ",".join(self.to), ",".join(self.cc), self.date_text, self.subject, self.body,
                     ",".join(self.attachments)):
            h.update(part.encode("utf-8", "replace"))
            h.update(b"\x00")
        return h.hexdigest()


@dataclass
class ReadResult:
    messages: list[Msg] = field(default_factory=list)
    errors: list[tuple[str, str, str]] = field(default_factory=list)   # (source, kind, text); kind is 'error' or 'warning'


# ---------- small helpers ----------

def read_capped(path: Path, cap: int) -> bytes:
    """Read a regular file read-only. Raises InputError when it is over the cap (checked before and while reading)."""
    size = path.stat().st_size
    if size > cap:
        raise InputError(f"{path.name} is {size} bytes, over the {cap} byte cap. Split it or raise --max-bytes.")
    with open(path, "rb") as f:
        data = f.read(cap + 1)
    if len(data) > cap:
        raise InputError(f"{path.name} grew past the {cap} byte cap while being read. Raise --max-bytes.")
    return data


def _addresses(values: list[str]) -> list[tuple[str, str]]:
    return [(n.strip(), a.strip().lower()) for n, a in email.utils.getaddresses(values) if a.strip()]


def _parse_date(text: str) -> dt.datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        pass
    try:
        return dt.datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
    except ValueError:
        return None


def _html_body(msg: Msg, markup: str) -> str:
    if len(markup) > HTML_CHAR_CAP:
        msg.warnings.append(f"html cut to the first {HTML_CHAR_CAP} characters before reading")
        markup = markup[:HTML_CHAR_CAP]
    return html_to_text(markup)


def _cap_body(msg: Msg, text: str) -> str:
    if len(text) > BODY_CHAR_CAP:
        msg.warnings.append(f"body cut to the first {BODY_CHAR_CAP} characters")
        return text[:BODY_CHAR_CAP]
    return text


def _decode(payload: bytes, charset: str | None) -> str:
    try:
        return payload.decode(charset or "utf-8", "replace")
    except LookupError:
        return payload.decode("utf-8", "replace")


# ---------- one e-mail message ----------

def parse_email(data: bytes, source: str, index: int) -> Msg:
    """Parse raw RFC 822 bytes. Raises ValueError when there is nothing recognisable to triage."""
    parsed = email.message_from_bytes(data, policy=email.policy.default)
    if not any(parsed.get(h) for h in ("From", "Subject", "Date", "Message-ID", "To")):
        raise ValueError("no From, To, Subject, Date or Message-ID header found")
    m = Msg(source=source, index=index)
    headers: dict[str, str] = {}
    for name, value in list(parsed.items())[:_HEADER_COUNT_CAP]:
        headers.setdefault(name.lower(), str(value)[:_HEADER_VALUE_CAP])
    m.headers = headers
    m.message_id = headers.get("message-id", "").strip()
    m.subject = headers.get("subject", "").strip()
    m.date_text = headers.get("date", "").strip()
    m.date = _parse_date(m.date_text)
    if m.date_text and m.date is None:
        m.warnings.append(f"date header could not be read: {m.date_text[:60]!r}")
    senders = _addresses([headers.get("from", "")])
    if senders:
        m.from_name, m.from_addr = senders[0]
    else:
        m.warnings.append("no readable sender address")
    m.to = [a for _, a in _addresses([str(v) for v in parsed.get_all("To", [])])]
    m.cc = [a for _, a in _addresses([str(v) for v in parsed.get_all("Cc", [])])]

    plain: list[str] = []
    markup: list[str] = []

    def walk(part):
        if part.get_content_maintype() == "multipart" and part.is_multipart():
            for sub in part.iter_parts():
                walk(sub)
            return
        ctype = part.get_content_type()
        filename = part.get_filename()
        disposition = part.get_content_disposition()
        if ctype in ("text/calendar", "application/ics"):
            m.is_calendar = True
        if ctype.startswith("message/"):
            m.attachments.append(filename or "(embedded message)")
        elif filename or disposition == "attachment" or not ctype.startswith("text/"):
            m.attachments.append(filename or "(unnamed attachment)")       # name only: the content is never decoded
        elif ctype == "text/plain":
            plain.append(_decode(part.get_payload(decode=True) or b"", part.get_content_charset()))
        elif ctype == "text/html":
            markup.append(_decode(part.get_payload(decode=True) or b"", part.get_content_charset()))

    walk(parsed)
    if plain:
        body = "\n".join(plain)
    elif markup:
        body = _html_body(m, "\n".join(markup))
    else:
        body = ""
    m.body = _cap_body(m, body)
    return m


# ---------- folder, mbox, JSON ----------

def split_mbox(data: bytes) -> tuple[list[bytes], bool]:
    """Split an mbox into raw messages. A 'From ' line starts a message when it is the first line or follows a blank
    line. One leading '>' is removed from '>From ' lines (mboxrd). Returns (messages, text_before_first_separator)."""
    chunks: list[list[bytes]] = []
    current: list[bytes] | None = None
    prev_blank = True
    stray = False
    for line in data.split(b"\n"):
        if line.startswith(b"From ") and prev_blank:
            current = []
            chunks.append(current)
        elif current is not None:
            current.append(line[1:] if re.match(rb">+From ", line) else line)
        elif line.strip():
            stray = True
        prev_blank = not line.rstrip(b"\r")
    return [b"\n".join(c) for c in chunks], stray


def read_folder(folder: Path, max_bytes: int, max_messages: int, max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES) -> ReadResult:
    res = ReadResult()
    total = 0
    names = sorted(n for n in os.listdir(folder) if n.lower().endswith(".eml"))
    for i, n in enumerate(names):
        if i >= max_messages:
            res.errors.append((n, "error", f"stopped: more than {max_messages} files; raise --max-messages"))
            break
        path = folder / n
        try:
            mode = os.lstat(path).st_mode
            if not stat.S_ISREG(mode):
                res.errors.append((n, "error", "skipped: not a regular file (links and special files are not followed)"))
                continue
            size = os.lstat(path).st_size
            if size > max_bytes:
                raise InputError(f"{n} is {size} bytes, over the {max_bytes} byte cap. Split it or raise --max-bytes.")
            if total + size > max_total_bytes:
                res.errors.append((n, "error", f"stopped: the files read so far plus {n} would pass {max_total_bytes} bytes in total; "
                                               "split the folder or raise --max-total-bytes"))
                break
            data = read_capped(path, max_bytes)
            total += len(data)
        except InputError as e:
            res.errors.append((n, "error", f"skipped: {e}"))
            continue
        except OSError as e:
            res.errors.append((n, "error", f"skipped: cannot read ({e.strerror or type(e).__name__})"))
            continue
        _add(res, data, n, 1)
    return res


def read_mbox(path: Path, max_bytes: int, max_messages: int) -> ReadResult:
    res = ReadResult()
    chunks, stray = split_mbox(read_capped(path, max_bytes))
    if not chunks:
        raise InputError(f"{path.name} has no 'From ' separator line, so it is not an mbox file")
    if stray:
        res.errors.append((path.name, "warning", "text before the first 'From ' line was ignored"))
    for i, raw in enumerate(chunks, 1):
        if i > max_messages:
            res.errors.append((path.name, "error", f"stopped after {max_messages} messages; raise --max-messages"))
            break
        _add(res, raw, f"{path.name}#{i}", i)
    return res


def _add(res: ReadResult, data: bytes, source: str, index: int) -> None:
    try:
        msg = parse_email(data, source, index)
    except Exception as e:   # one bad message never stops the run
        res.errors.append((source, "error", f"malformed message skipped: {type(e).__name__}: {str(e)[:120]}"))
        return
    res.messages.append(msg)
    for w in msg.warnings:
        res.errors.append((source, "warning", w))


def _str_list(value, name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise ValueError(f"'{name}' must be a string or a list of strings")


def message_from_json(item, source: str, index: int) -> Msg:
    if not isinstance(item, dict):
        raise ValueError("message must be a JSON object")
    m = Msg(source=source, index=index)
    for key, kind in (("message_id", str), ("from", str), ("subject", str), ("date", str), ("body", str), ("html", str)):
        if key in item and item[key] is not None and not isinstance(item[key], kind):
            raise ValueError(f"'{key}' must be a string")
    for key in sorted(set(item) - JSON_FIELDS):
        m.warnings.append(f"unknown field {key[:40]!r} ignored")
    m.message_id = (item.get("message_id") or "").strip()
    m.subject = (item.get("subject") or "").strip()
    m.date_text = (item.get("date") or "").strip()
    m.date = _parse_date(m.date_text)
    if m.date_text and m.date is None:
        m.warnings.append(f"date could not be read: {m.date_text[:60]!r}")
    senders = _addresses([item.get("from") or ""])
    if senders:
        m.from_name, m.from_addr = senders[0]
    else:
        m.warnings.append("no readable sender address")
    m.to = [a for _, a in _addresses(_str_list(item.get("to"), "to"))]
    m.cc = [a for _, a in _addresses(_str_list(item.get("cc"), "cc"))]
    headers = item.get("headers") or {}
    if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
        raise ValueError("'headers' must be an object of strings")
    for k in sorted(headers)[:_HEADER_COUNT_CAP]:
        m.headers.setdefault(k.lower(), headers[k][:_HEADER_VALUE_CAP])
    m.attachments = _str_list(item.get("attachments"), "attachments")
    if any(a.lower().endswith((".ics", ".ical")) for a in m.attachments) or "text/calendar" in m.headers.get("content-type", "").lower():
        m.is_calendar = True
    if item.get("body"):
        body = item["body"]
    elif item.get("html"):
        body = _html_body(m, item["html"])
    else:
        body = ""
    m.body = _cap_body(m, body)
    if not (m.message_id or m.subject or m.date_text or m.from_addr or m.to or m.body):
        raise ValueError("message has no usable fields")
    return m


def read_json(path: Path, max_bytes: int, max_messages: int) -> ReadResult:
    data = read_capped(path, max_bytes)

    def refuse_constant(name):
        raise ValueError(f"{name} is not valid JSON")

    try:
        doc = json.loads(data.decode("utf-8-sig"), parse_constant=refuse_constant)
    except (ValueError, RecursionError, UnicodeDecodeError) as e:
        raise InputError(f"{path.name} is not readable JSON: {str(e)[:120]}") from None
    items = doc.get("messages") if isinstance(doc, dict) else doc
    if not isinstance(items, list):
        raise InputError(f'{path.name}: expected a list of messages, or an object with a "messages" list')
    res = ReadResult()
    for i, item in enumerate(items, 1):
        if i > max_messages:
            res.errors.append((path.name, "error", f"stopped after {max_messages} messages; raise --max-messages"))
            break
        source = f"{path.name}[{i}]"
        try:
            msg = message_from_json(item, source, i)
        except Exception as e:
            res.errors.append((source, "error", f"malformed message skipped: {str(e)[:120]}"))
            continue
        res.messages.append(msg)
        for w in msg.warnings:
            res.errors.append((source, "warning", w))
    return res


def read_input(path: Path, max_bytes: int = DEFAULT_MAX_BYTES, max_messages: int = DEFAULT_MAX_MESSAGES,
               max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES) -> ReadResult:
    if not path.exists():
        raise InputError(f"input not found: {path}")
    if path.is_dir():
        return read_folder(path, max_bytes, max_messages, max_total_bytes)
    suffix = path.suffix.lower()
    if suffix in (".mbox", ".mbx"):
        return read_mbox(path, max_bytes, max_messages)
    if suffix == ".json":
        return read_json(path, max_bytes, max_messages)
    raise InputError("input must be a folder of .eml files, an .mbox file or a .json file")
