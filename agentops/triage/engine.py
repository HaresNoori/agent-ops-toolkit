"""Turn messages into triage rows: facts, classification, then owner, ask and deadline for actionable items."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from . import deadline as dl
from .reader import Msg
from .rules import ACTIONABLE, Config, Facts, NOISE, classify, ordered_rules
from .textutil import has_request_language, is_question, sentences

ASK_CAP = 300
NONE_FOUND = "none found"


@dataclass
class Row:
    msg: Msg
    cls: str
    rule: str
    reason: str
    owner: str | None
    ask: str | None
    deadline: dl.Deadline | None
    order: int = 0          # position in reading order: the final tie-break, so output never depends on the source name


@dataclass
class Report:
    rows: list[Row] = field(default_factory=list)
    duplicates: list[dict] = field(default_factory=list)
    rules: list[tuple[str, str, str]] = field(default_factory=list)


def _ask_sentence(sents: list[str], base: dt.date | None) -> str | None:
    cands = [s for s in sents if is_question(s) or has_request_language(s)]
    for s in cands:                      # prefer the request that carries a date phrase
        if dl.candidates(s, base):
            return s
    return cands[0] if cands else None


def _owner(msg: Msg, cfg: Config, salutation: str | None, ask: str | None) -> str:
    """Who has to act. Order: a person named in the salutation or at the start of the ask (people map aliases or
    first names, and only if they are a recipient); else the first To recipient we know; else the first Cc recipient
    we know; else 'unassigned'."""
    known = cfg.me | cfg.team | set(cfg.people)

    def label(addr: str, suffix: str = "") -> str:
        if addr in cfg.me:
            return "me" + suffix
        return cfg.people.get(addr, {}).get("name", addr) + suffix

    recipients = [a for a in msg.to + msg.cc if a in known]
    probes = [t.lower() for t in (salutation, (ask or "")[:80]) if t]
    for addr in recipients:
        names = {n.lower() for n in cfg.people.get(addr, {}).get("aliases", [])}
        names |= {cfg.people[addr]["name"].split()[0].lower()} if addr in cfg.people else set()
        for probe in probes:
            head = probe.replace(",", " ").replace(":", " ").split()
            if head[:1] and head[0] in {"hi", "hello", "hey", "dear"}:
                head = head[1:]
            head = [t.strip(".!?'\"") for t in head]
            if any(head[:len(n.split())] == n.split() for n in names):
                return label(addr)
    for addr in msg.to:
        if addr in known:
            return label(addr)
    for addr in msg.cc:
        if addr in known:
            return label(addr, " (cc)")
    return "unassigned"


def _facts(msg: Msg, cfg: Config, sents: list[str]) -> tuple[Facts, str | None, dl.Deadline]:
    base = msg.date.date() if msg.date else None
    ask = _ask_sentence(sents, base)
    dead = dl.find_deadline(ask, sents, msg.subject, base)
    me_known = bool(cfg.me)
    facts = Facts(
        msg=msg, me_known=me_known,
        to_me=(not me_known) or any(a in cfg.me for a in msg.to),
        cc_me=me_known and any(a in cfg.me for a in msg.cc),
        has_question=any(is_question(s) for s in sents),
        has_request=any(has_request_language(s) for s in sents),
        deadline_found=dead.status != dl.NONE,
    )
    return facts, ask, dead


def triage(messages: list[Msg], cfg: Config) -> Report:
    report = Report(rules=ordered_rules(cfg))
    seen: dict[str, list[tuple[str, str]]] = {}
    for order, msg in enumerate(messages):
        if msg.message_id:
            fp = msg.fingerprint()
            earlier = seen.setdefault(msg.message_id, [])
            same = next((src for src, f in earlier if f == fp), None)
            if same:
                report.duplicates.append({"source": msg.source, "duplicate_of": same, "message_id": msg.message_id,
                                          "same_content": True, "kept": False})
                continue
            if earlier:
                report.duplicates.append({"source": msg.source, "duplicate_of": earlier[0][0], "message_id": msg.message_id,
                                          "same_content": False, "kept": True})
            earlier.append((msg.source, fp))
        sents, salutation = sentences(msg.body)
        facts, ask, dead = _facts(msg, cfg, sents)
        cls, rule, reason = classify(facts, cfg)
        if cls == ACTIONABLE:
            quoted = ask
            if quoted and len(quoted) > ASK_CAP:
                quoted = quoted[:ASK_CAP].rstrip() + " [...]"
            report.rows.append(Row(msg, cls, rule, reason, _owner(msg, cfg, salutation, ask), quoted or NONE_FOUND, dead, order))
        else:
            report.rows.append(Row(msg, cls, rule, reason, None, None, None, order))
    report.rows.sort(key=_sort_key)
    return report


def _sort_key(row: Row) -> tuple:
    """Group 0: actionable with a resolved deadline (earliest deadline first). Group 1: other actionable items.
    Group 2: noise. Inside groups 1 and 2: oldest message first, undated last. Ties: reading order (sorted file names, mbox order, JSON order)."""
    d = row.msg.date.date().isoformat() if row.msg.date else "9999-99-99"
    if row.cls == ACTIONABLE and row.deadline and row.deadline.status == dl.RESOLVED:
        return (0, row.deadline.date, d, row.order)
    return (1 if row.cls == ACTIONABLE else 2, "", d, row.order)
