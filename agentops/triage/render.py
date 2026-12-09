"""Markdown and JSON output. Deterministic: no clock, no absolute paths, no randomness, fixed sort and key order.

Message text is untrusted. Every table cell and list line goes through `cell()`: control and bidirectional
characters are removed, line breaks become spaces, and the characters that Markdown or HTML would act on are escaped.
"""
from __future__ import annotations

import json
import re

from . import deadline as dl
from .engine import Report, Row
from .rules import ACTIONABLE

COLUMNS = ["date", "from", "subject", "class", "rule", "owner", "ask", "deadline", "source file"]
_LIMITS = {"from": 120, "subject": 200, "source file": 120, "owner": 80, "deadline": 240}
_STRIP = re.compile("[\x00-\x08\x0e-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad\u061c\u180e\ud800-\udfff]")
_BREAKS = re.compile("[\t\n\x0b\x0c\r\x85\u2028\u2029]+")
_ESCAPE = {"\\": "\\\\", "|": "\\|", "`": "\\`", "*": "\\*", "_": "\\_", "[": "\\[", "]": "\\]", "~": "\\~",
           "<": "&lt;", ">": "&gt;", "&": "&amp;"}


def clean(text: str, limit: int | None = None) -> str:
    text = _BREAKS.sub(" ", _STRIP.sub("", text or ""))
    text = re.sub(" {2,}", " ", text).strip()
    if limit and len(text) > limit:
        text = text[:limit].rstrip() + "..."
    return text


def cell(text: str, limit: int | None = None) -> str:
    return "".join(_ESCAPE.get(c, c) for c in clean(text, limit)) or "-"


def _who(m) -> str:
    if m.from_name and m.from_addr:
        return f"{m.from_name} ({m.from_addr})"
    return m.from_addr or m.from_name or "unknown sender"


def _date(m) -> str:
    return m.date.date().isoformat() if m.date else "unknown"


def summary(report: Report, errors: list) -> dict:
    return {"actionable": sum(r.cls == ACTIONABLE for r in report.rows),
            "noise": sum(r.cls != ACTIONABLE for r in report.rows),
            "errors": sum(k == "error" for _, k, _ in errors),
            "warnings": sum(k == "warning" for _, k, _ in errors),
            "duplicates_dropped": sum(d["kept"] is False for d in report.duplicates),
            "shared_message_ids": sum(d["kept"] is True for d in report.duplicates)}


def to_markdown(report: Report, errors: list, input_name: str, rules_name: str) -> str:
    s = summary(report, errors)
    out = ["# Inbox triage", "",
           f"- Input: {cell(input_name)}", f"- Rules: {cell(rules_name)}",
           f"- Actionable: {s['actionable']}. Noise: {s['noise']}. Errors: {s['errors']}. Warnings: {s['warnings']}. "
           f"Duplicates dropped: {s['duplicates_dropped']}.", "",
           "Text in the table is quoted from the messages as data. Nothing in a message changes the rules.",
           "Order: actionable items with a resolved deadline (earliest first), then other actionable items, then noise; "
           "inside the last two groups, oldest message first.", "",
           "| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
    for r in report.rows:
        m = r.msg
        act = r.cls == ACTIONABLE
        cells = [cell(_date(m)), cell(_who(m), _LIMITS["from"]), cell(m.subject or "(no subject)", _LIMITS["subject"]),
                 cell(r.cls), cell(r.rule), cell(r.owner if act else "-", _LIMITS["owner"]),
                 cell(r.ask if act else "-"), cell(r.deadline.cell() if act and r.deadline else "-", _LIMITS["deadline"]),
                 cell(m.source, _LIMITS["source file"])]
        out.append("| " + " | ".join(cells) + " |")
    out += ["", "## Attachments", ""]
    with_att = [r for r in report.rows if r.msg.attachments]
    out += [f"- {cell(r.msg.source)}: {', '.join(cell(a, 100) for a in r.msg.attachments[:20])}"
            f"{' and ' + str(len(r.msg.attachments) - 20) + ' more' if len(r.msg.attachments) > 20 else ''}" for r in with_att] or ["none"]
    out += ["", "## Errors", ""]
    out += [f"- {k}: {cell(src)}: {cell(text)}" for src, k, text in errors] or ["none"]
    out += ["", "## Duplicates", ""]
    out += [(f"- {cell(d['source'])}: same Message-ID and same content as {cell(d['duplicate_of'])}; dropped" if d["same_content"]
             else f"- {cell(d['source'])}: same Message-ID as {cell(d['duplicate_of'])} but different content; both kept")
            for d in report.duplicates] or ["none"]
    return "\n".join(out) + "\n"


def to_json(report: Report, errors: list, input_name: str, rules_name: str) -> str:
    items = []
    for r in report.rows:
        m = r.msg
        act = r.cls == ACTIONABLE
        items.append({
            "date": _date(m), "from": clean(m.from_addr), "from_name": clean(m.from_name), "subject": clean(m.subject),
            "class": r.cls, "rule": r.rule, "rule_reason": r.reason,
            "owner": r.owner if act else None, "ask": r.ask if act else None,
            "deadline": r.deadline.as_dict() if act and r.deadline else None,
            "source": clean(m.source), "message_id": clean(m.message_id), "attachments": [clean(a) for a in m.attachments],
        })
    doc = {"input": clean(input_name), "rules_file": clean(rules_name),
           "rule_order": [{"id": i, "class": c, "reason": t} for i, c, t in report.rules],
           "summary": summary(report, errors), "items": items,
           "errors": [{"source": clean(s), "kind": k, "text": clean(t)} for s, k, t in errors],
           "duplicates": report.duplicates}
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
