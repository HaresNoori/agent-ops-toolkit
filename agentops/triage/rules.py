"""Classification rules: the built-in set, the user rules file, and the order they are tried in.

Order (first match wins, and the rule that fired is reported):
  1. user rules with "position": "before" (the default), in file order
  2. built-in rules, in the order of BUILTIN_RULES, except any named in "disable"
  3. user rules with "position": "after", in file order
  4. 'no-action-found' (NOISE), when nothing fired

Rules never use a model, a network call or a regular expression from the rules file.
Message content is matched as data: it cannot add, remove or reorder a rule.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .reader import Msg, read_capped

ACTIONABLE, NOISE = "ACTIONABLE", "NOISE"
RULES_FILE_CAP = 1024 * 1024
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_TOP_KEYS = {"me", "team", "people", "disable", "rules"}
_RULE_KEYS = {"id", "class", "position", "match", "reason"}
_LIST_MATCH = {"from", "subject_contains", "body_contains", "header_present"}
_BOOL_MATCH = {"to_me", "cc_only", "has_deadline", "has_question", "has_request", "has_attachment"}
_MATCH_KEYS = _LIST_MATCH | _BOOL_MATCH | {"header_contains"}


class ConfigError(Exception):
    """The rules file is unusable. The CLI exits with status 2."""


@dataclass
class Facts:
    """Everything a rule may look at, computed once per message from its content."""
    msg: Msg
    me_known: bool
    to_me: bool          # me is in To (always true when no 'me' is configured)
    cc_me: bool          # me is in Cc
    has_question: bool
    has_request: bool
    deadline_found: bool  # a date phrase was found (resolved, ambiguous or unresolved)


# ---------- built-in rules ----------

def _local(addr: str) -> str:
    return addr.split("@", 1)[0].lower()


_NOREPLY = re.compile(r"^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer-daemon|postmaster|bounces?(?:[-_+].*)?)$")
_AUTO_SUBJECT = re.compile(r"^\s*(?:automatic reply|auto[- ]?reply|autoreply|out of office|undeliverable|delivery status notification)\b", re.I)
_CAL_SUBJECT = re.compile(r"^\s*(?:invitation|updated invitation|canceled event|cancelled event|accepted|declined|tentatively accepted|tentative)\s*:", re.I)


def _auto_reply(f: Facts) -> bool:
    h = f.msg.headers
    auto = h.get("auto-submitted", "no").strip().lower()
    return bool((auto and auto != "no") or "x-autoreply" in h or "x-autorespond" in h
                or h.get("precedence", "").strip().lower() == "auto_reply"
                or h.get("return-path", "").strip() == "<>"
                or _AUTO_SUBJECT.match(f.msg.subject))


def _calendar(f: Facts) -> bool:
    return f.msg.is_calendar or bool(_CAL_SUBJECT.match(f.msg.subject))


def _bulk(f: Facts) -> bool:
    h = f.msg.headers
    return bool("list-id" in h or "list-unsubscribe" in h or "list-post" in h
                or h.get("precedence", "").strip().lower() in ("bulk", "list", "junk"))


def _no_reply(f: Facts) -> bool:
    return bool(_NOREPLY.match(_local(f.msg.from_addr)))


@dataclass(frozen=True)
class Rule:
    id: str
    cls: str
    reason: str
    test: object = None   # callable(Facts) -> bool; None for the fallback


BUILTIN_RULES: list[Rule] = [
    Rule("auto-reply", NOISE, "Auto-Submitted, X-Autoreply or Precedence: auto_reply header, empty return path, or an out-of-office subject", _auto_reply),
    Rule("calendar-notice", NOISE, "a calendar part (text/calendar, .ics) or an Invitation/Accepted/Declined subject", _calendar),
    Rule("bulk-or-list", NOISE, "List-Id, List-Unsubscribe or List-Post header, or Precedence: bulk, list or junk", _bulk),
    Rule("no-reply-sender", NOISE, "sender mailbox is noreply, no-reply, donotreply, mailer-daemon, postmaster or bounce (also no_reply, do-not-reply, bounces, and bounce followed by -, _ or + and more text)", _no_reply),
    Rule("sent-by-me", NOISE, "sent from one of your own addresses, and you are not also in To", None),   # test bound in evaluate()
    Rule("dated-request", ACTIONABLE, "a request or question and a date phrase, and you are in To or Cc", lambda f: (f.has_request or f.has_question) and f.deadline_found and (f.to_me or f.cc_me)),
    Rule("direct-question", ACTIONABLE, "a question in the sender's own words, and you are in To", lambda f: f.has_question and f.to_me),
    Rule("request-to-me", ACTIONABLE, "request wording (please, could you, can you, let me know, send me...), and you are in To", lambda f: f.has_request and f.to_me),
    Rule("cc-only", NOISE, "you are not in To (copied or blind copied), and no earlier rule made it actionable", lambda f: not f.to_me),
]
FALLBACK = Rule("no-action-found", NOISE, "no rule found a request or question for you")
BUILTIN_IDS = {r.id for r in BUILTIN_RULES} | {FALLBACK.id}


# ---------- user rules file ----------

@dataclass
class Config:
    me: set[str] = field(default_factory=set)
    team: set[str] = field(default_factory=set)
    people: dict[str, dict] = field(default_factory=dict)   # address -> {"name": str, "aliases": [str]}
    disable: set[str] = field(default_factory=set)
    before: list[dict] = field(default_factory=list)
    after: list[dict] = field(default_factory=list)
    source: str = "built-in rules only"


def _addr_list(value, name: str) -> set[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and "@" in v for v in value):
        raise ConfigError(f"'{name}' must be a list of e-mail addresses")
    return {v.strip().lower() for v in value}


def _check_rule(rule, n: int) -> dict:
    where = f"rules[{n}]"
    if not isinstance(rule, dict) or set(rule) - _RULE_KEYS:
        raise ConfigError(f"{where}: must be an object with only these keys: {sorted(_RULE_KEYS)}")
    rid = rule.get("id")
    if not isinstance(rid, str) or not _ID.match(rid):
        raise ConfigError(f"{where}: 'id' must be lower-case letters, digits and hyphens (up to 40)")
    if rid in BUILTIN_IDS:
        raise ConfigError(f"{where}: id '{rid}' is a built-in rule; disable it and use a new id")
    if rule.get("class") not in (ACTIONABLE, NOISE):
        raise ConfigError(f"{where}: 'class' must be ACTIONABLE or NOISE")
    if rule.get("position", "before") not in ("before", "after"):
        raise ConfigError(f"{where}: 'position' must be 'before' or 'after'")
    if "reason" in rule and not isinstance(rule["reason"], str):
        raise ConfigError(f"{where}: 'reason' must be text")
    match = rule.get("match")
    if not isinstance(match, dict) or not match or set(match) - _MATCH_KEYS:
        raise ConfigError(f"{where}: 'match' must be a non-empty object using only: {sorted(_MATCH_KEYS)}")
    for k, v in match.items():
        if k in _LIST_MATCH and not (isinstance(v, list) and v and all(isinstance(x, str) and x for x in v)):
            raise ConfigError(f"{where}: match.{k} must be a non-empty list of text")
        if k in _BOOL_MATCH and not isinstance(v, bool):
            raise ConfigError(f"{where}: match.{k} must be true or false")
        if k == "header_contains" and not (isinstance(v, dict) and v and all(
                isinstance(h, str) and isinstance(x, list) and x and all(isinstance(s, str) and s for s in x) for h, x in v.items())):
            raise ConfigError(f"{where}: match.header_contains must map header names to non-empty lists of text")
    return rule


def load_config(path: Path | None) -> Config:
    cfg = Config()
    if path is None:
        return cfg
    try:
        raw = read_capped(path, RULES_FILE_CAP)
        doc = json.loads(raw.decode("utf-8-sig"))
    except OSError as e:
        raise ConfigError(f"cannot read rules file: {e.strerror or e}") from None
    except Exception as e:
        raise ConfigError(f"rules file is not readable JSON: {str(e)[:120]}") from None
    if not isinstance(doc, dict) or set(doc) - _TOP_KEYS:
        raise ConfigError(f"rules file must be an object with only these keys: {sorted(_TOP_KEYS)}")
    cfg.source = path.name
    cfg.me = _addr_list(doc.get("me", []), "me")
    cfg.team = _addr_list(doc.get("team", []), "team")
    people = doc.get("people", {})
    if not isinstance(people, dict):
        raise ConfigError("'people' must map e-mail addresses to names")
    for addr, entry in people.items():
        if "@" not in addr:
            raise ConfigError(f"people key {addr[:40]!r} is not an e-mail address")
        if isinstance(entry, str):
            entry = {"name": entry}
        if not (isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"].strip()
                and set(entry) <= {"name", "aliases"}
                and isinstance(entry.get("aliases", []), list) and all(isinstance(a, str) and a.strip() for a in entry.get("aliases", []))):
            raise ConfigError(f"people[{addr[:40]!r}] must be a name, or an object with 'name' and optional 'aliases'")
        cfg.people[addr.strip().lower()] = {"name": entry["name"].strip(), "aliases": [a.strip() for a in entry.get("aliases", [])]}
    disable = doc.get("disable", [])
    if not isinstance(disable, list) or not all(isinstance(d, str) for d in disable):
        raise ConfigError("'disable' must be a list of built-in rule ids")
    unknown = sorted(set(disable) - BUILTIN_IDS)
    if unknown:
        raise ConfigError(f"'disable' names unknown rules: {unknown}")
    if FALLBACK.id in disable:
        raise ConfigError("'no-action-found' cannot be disabled")
    cfg.disable = set(disable)
    seen = set()
    rule_list = doc.get("rules", [])
    if not isinstance(rule_list, list):
        raise ConfigError("'rules' must be a list of rules")
    for n, rule in enumerate(rule_list):
        rule = _check_rule(rule, n)
        if rule["id"] in seen:
            raise ConfigError(f"rules[{n}]: duplicate id '{rule['id']}'")
        seen.add(rule["id"])
        (cfg.after if rule.get("position") == "after" else cfg.before).append(rule)
    return cfg


# ---------- evaluation ----------

def _from_matches(addr: str, patterns: list[str]) -> bool:
    addr = addr.lower()
    for p in patterns:
        p = p.strip().lower()
        if (p.startswith("@") and addr.endswith(p) and addr.count("@") == 1) or addr == p:
            return True
    return False


def _user_match(match: dict, f: Facts, body_lower: str) -> bool:
    m = f.msg
    for key, want in match.items():
        if key == "from":
            ok = _from_matches(m.from_addr, want)
        elif key == "subject_contains":
            ok = any(s.lower() in m.subject.lower() for s in want)
        elif key == "body_contains":
            ok = any(s.lower() in body_lower for s in want)
        elif key == "header_present":
            ok = any(h.lower() in m.headers for h in want)
        elif key == "header_contains":
            ok = any(s.lower() in m.headers.get(h.lower(), "").lower() for h, subs in want.items() for s in subs)
        elif key == "to_me":
            ok = f.to_me == want
        elif key == "cc_only":
            ok = (f.cc_me and not f.to_me) == want
        elif key == "has_deadline":
            ok = f.deadline_found == want
        elif key == "has_question":
            ok = f.has_question == want
        elif key == "has_request":
            ok = f.has_request == want
        elif key == "has_attachment":
            ok = bool(m.attachments) == want
        else:   # unreachable: the file was validated on load
            ok = False
        if not ok:
            return False
    return True


def ordered_rules(cfg: Config) -> list[tuple[str, str, str]]:
    """(id, class, reason) in the order they are tried, ending with the fallback."""
    out = [(r["id"], r["class"], r.get("reason", "user rule")) for r in cfg.before]
    out += [(r.id, r.cls, r.reason) for r in BUILTIN_RULES if r.id not in cfg.disable]
    out += [(r["id"], r["class"], r.get("reason", "user rule")) for r in cfg.after]
    out.append((FALLBACK.id, FALLBACK.cls, FALLBACK.reason))
    return out


def classify(f: Facts, cfg: Config) -> tuple[str, str, str]:
    """Return (class, rule id, reason) for one message."""
    body_lower = f.msg.body.lower()
    for rule in cfg.before:
        if _user_match(rule["match"], f, body_lower):
            return rule["class"], rule["id"], rule.get("reason", "user rule")
    for r in BUILTIN_RULES:
        if r.id in cfg.disable:
            continue
        if r.id == "sent-by-me":
            hit = f.me_known and f.msg.from_addr in cfg.me and not f.to_me
        else:
            hit = r.test(f)
        if hit:
            return r.cls, r.id, r.reason
    for rule in cfg.after:
        if _user_match(rule["match"], f, body_lower):
            return rule["class"], rule["id"], rule.get("reason", "user rule")
    return FALLBACK.cls, FALLBACK.id, FALLBACK.reason
