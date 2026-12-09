"""Deadline extraction. Finds a date phrase in the sender's own words and resolves it against the message date.

Rules, in short (the full list is in docs/TRIAGE.md):
  * The original phrase is always kept.
  * A bare or 'by'/'on'/'this' weekday is the first such weekday strictly after the message date.
  * 'next <weekday>' is that weekday in the week after the message week (weeks start on Monday).
  * A date without a year is its next occurrence on or after the message date.
  * 03/04 style dates with both parts 12 or under (and different) are ambiguous: both readings are reported and none is chosen.
  * Nothing found, or no message date to resolve against: said so, never guessed.
"""
from __future__ import annotations

import calendar
import datetime as dt
import re
from dataclasses import dataclass, field

RESOLVED, AMBIGUOUS, UNRESOLVED, NONE = "resolved", "ambiguous", "unresolved", "none"

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_NUMBER_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}

_MON = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_WD = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|tues|weds|thurs)"
_CUE = re.compile(r"\b(?:by|before|until|till|due|deadline|no later than|on or before|end of|eod|eom|eow|eoy|within|ahead of|prior to|cob)\b", re.I)
_PRE = r"(?:(?:by|before|on|until|till|due(?:\s+on)?|no later than|on or before)\s+)?"
_PAST_PREFIX = re.compile(r"\b(?:last|previous|every|each)\s+$", re.I)


@dataclass
class Deadline:
    status: str = NONE
    date: str | None = None            # ISO date when resolved
    phrase: str | None = None          # the sender's own words
    readings: list[str] = field(default_factory=list)   # both ISO readings when ambiguous
    note: str = ""

    def cell(self) -> str:
        if self.status == RESOLVED:
            return f'{self.date} (from "{self.phrase}"){"; " + self.note if self.note else ""}'
        if self.status == AMBIGUOUS:
            return f'AMBIGUOUS "{self.phrase}": {self.readings[0]} (day first) or {self.readings[1]} (month first); not resolved'
        if self.status == UNRESOLVED:
            return f'unresolved "{self.phrase}": {self.note}'
        return "none found"

    def as_dict(self) -> dict:
        return {"status": self.status, "date": self.date, "phrase": self.phrase, "readings": list(self.readings), "note": self.note}


def _last_day(y: int, m: int) -> int:
    return calendar.monthrange(y, m)[1]


def _add_months(d: dt.date, n: int) -> tuple[int, int]:
    idx = d.year * 12 + (d.month - 1) + n
    return idx // 12, idx % 12 + 1


def _next_occurrence(day: int, month: int, base: dt.date) -> dt.date | None:
    """First date with this day and month on or after base (Feb 29 waits for a leap year)."""
    for y in range(base.year, base.year + 9):
        try:
            cand = dt.date(y, month, day)
        except ValueError:
            continue
        if cand >= base:
            return cand
    return None


def _strictly_after(base: dt.date, weekday: int) -> dt.date:
    delta = (weekday - base.weekday()) % 7 or 7
    return base + dt.timedelta(days=delta)


def _business_days(base: dt.date, n: int) -> dt.date:
    d = base
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def _num(token: str) -> int:
    t = token.lower()
    return _NUMBER_WORDS[t] if t in _NUMBER_WORDS else int(t)


# Each pattern: (regex, kind). The match is turned into a candidate by _candidate().
_PATTERNS = [
    (re.compile(_PRE + r"(?<![\d-])(?P<y>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})(?![\d-])"), "iso"),
    (re.compile(_PRE + rf"(?<!\w)(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+(?P<mon>{_MON})\b\.?(?:,?\s+(?P<y>\d{{4}})(?!\d))?", re.I), "dmy_name"),
    (re.compile(_PRE + rf"(?<!\w)(?P<mon>{_MON})\b\.?\s+(?P<d>\d{{1,2}})(?!\d)(?:st|nd|rd|th)?(?:,?\s+(?P<y>\d{{4}})(?!\d))?", re.I), "mdy_name"),
    (re.compile(_PRE + r"(?<![\w/.\-])(?P<a>\d{1,2})(?P<sep>[/.\-])(?P<b>\d{1,2})(?P=sep)(?P<y>\d{4})(?![\w/])"), "num_year"),
    (re.compile(_PRE + r"(?<![\w/.\-])(?P<a>\d{1,2})/(?P<b>\d{1,2})/(?P<y>\d{2})(?![\w/])"), "num_year2"),
    (re.compile(r"\b(?:by|before|until|on|due|deadline|no later than)\s+(?P<a>\d{1,2})/(?P<b>\d{1,2})(?![\d/])", re.I), "num_noyear"),
    (re.compile(rf"\b(?:(?P<pre>by|before|on|this|next|until|till)\s+)?(?:the\s+)?(?P<wd>{_WD})\b(?!['’]s)", re.I), "weekday"),
    (re.compile(r"\b(?:(?:by|before|until|for)\s+)?(?P<rel>today|tomorrow|tonight)\b", re.I), "relday"),
    (re.compile(r"\b(?:(?:by|before)\s+(?:the\s+)?)?(?:end of (?:the )?day|close of business|cob|eod)\b", re.I), "eod"),
    (re.compile(r"\b(?:(?:by|before)\s+(?:the\s+)?)?(?:end of (?:the )?week|eow)\b", re.I), "eow"),
    (re.compile(r"\b(?:(?:by|before)\s+(?:the\s+)?)?(?:end of (?:the )?(?P<nm>next )?month|(?:by|before)\s+month[- ]end|eom)\b", re.I), "eom"),
    (re.compile(r"\b(?:(?:by|before)\s+(?:the\s+)?)?(?:end of (?:the )?(?P<ny>next )?year|(?:by|before)\s+year[- ]end|eoy)\b", re.I), "eoy"),
    (re.compile(r"\b(?:in|within)\s+(?P<n>\d{1,3}|a|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?P<unit>working day|business day|day|week)s?\b", re.I), "in_n"),
]


@dataclass
class _Cand:
    start: int
    end: int
    phrase: str
    status: str
    dates: list[dt.date]
    note: str = ""


def _candidate(kind: str, m: re.Match, text: str, base: dt.date | None) -> _Cand | None:
    phrase = m.group(0).strip().rstrip(".,;:")
    start = m.start() + (len(m.group(0)) - len(m.group(0).lstrip()))
    end = start + len(phrase)
    g = m.groupdict()

    def ok(*dates, status=RESOLVED, note=""):
        return _Cand(start, end, phrase, status, list(dates), note)

    def needs_base(note="message has no usable date"):
        return _Cand(start, end, phrase, UNRESOLVED, [], note)

    if kind == "weekday" and _PAST_PREFIX.search(text[max(0, m.start() - 12):m.start()]):
        return None
    try:
        if kind == "iso":
            return ok(dt.date(int(g["y"]), int(g["m"]), int(g["d"])))
        if kind in ("dmy_name", "mdy_name"):
            month, day = _MONTHS[g["mon"].lower()[:3]], int(g["d"])
            if g["y"]:
                return ok(dt.date(int(g["y"]), month, day))
            if not (1 <= day <= 31):
                return None
            if base is None:
                return needs_base()
            cand = _next_occurrence(day, month, base)
            return ok(cand) if cand else None
        if kind in ("num_year", "num_year2", "num_noyear"):
            a, b = int(g["a"]), int(g["b"])
            year = g.get("y")
            year = None if year is None else (int(year) if len(year) == 4 else 2000 + int(year))
            if a > 12 and b > 12:
                return None
            if a > 12 or b > 12 or a == b:
                day, month = (a, b) if a > 12 or a == b else (b, a)
                if year is not None:
                    return ok(dt.date(year, month, day))
                if base is None:
                    return needs_base()
                cand = _next_occurrence(day, month, base)
                return ok(cand) if cand else None
            # both readings possible: report both, choose neither
            if year is not None:
                return ok(dt.date(year, b, a), dt.date(year, a, b), status=AMBIGUOUS)
            if base is None:
                return needs_base()
            first, second = _next_occurrence(a, b, base), _next_occurrence(b, a, base)
            return ok(first, second, status=AMBIGUOUS) if first and second else None
        if kind == "weekday":
            wd = _WEEKDAYS[g["wd"].lower()[:3]]
            if base is None:
                return needs_base()
            pre = (g["pre"] or "").lower()
            if pre == "next":
                monday_next = base + dt.timedelta(days=7 - base.weekday())
                return ok(monday_next + dt.timedelta(days=wd), note="'next' read as the week after this one")
            return ok(_strictly_after(base, wd))
        if base is None:
            return needs_base()
        if kind == "relday":
            rel = g["rel"].lower()
            return ok(base + dt.timedelta(days=1) if rel == "tomorrow" else base)
        if kind == "eod":
            return ok(base)
        if kind == "eow":
            return ok(base + dt.timedelta(days=(4 - base.weekday()) % 7))
        if kind == "eom":
            y, mo = _add_months(base, 1 if g.get("nm") else 0)
            return ok(dt.date(y, mo, _last_day(y, mo)))
        if kind == "eoy":
            return ok(dt.date(base.year + (1 if g.get("ny") else 0), 12, 31))
        if kind == "in_n":
            n = _num(g["n"])
            unit = g["unit"].lower()
            if unit.endswith("day") and unit != "day":
                return ok(_business_days(base, n), note="weekends skipped, bank holidays not")
            return ok(base + dt.timedelta(days=n * (7 if unit == "week" else 1)))
    except (ValueError, OverflowError):
        return None
    return None


def candidates(text: str, base: dt.date | None) -> list[_Cand]:
    """All non-overlapping date phrases in the text, earliest first (longest wins an overlap)."""
    found: list[_Cand] = []
    for regex, kind in _PATTERNS:
        for m in regex.finditer(text):
            c = _candidate(kind, m, text, base)
            if c:
                found.append(c)
    found.sort(key=lambda c: (c.start, -(c.end - c.start)))
    out: list[_Cand] = []
    for c in found:
        if not out or c.start >= out[-1].end:
            out.append(c)
    return out


def _to_deadline(c: _Cand, base: dt.date | None, extra: int = 0) -> Deadline:
    note = c.note
    if c.status == RESOLVED:
        if base is not None and c.dates[0] < base:
            note = (note + "; " if note else "") + "before the message date"
        d = Deadline(RESOLVED, c.dates[0].isoformat(), c.phrase, [], note)
    elif c.status == AMBIGUOUS:
        d = Deadline(AMBIGUOUS, None, c.phrase, [x.isoformat() for x in c.dates], "")
    else:
        d = Deadline(UNRESOLVED, None, c.phrase, [], note)
    if extra:
        d.note = (d.note + "; " if d.note else "") + f"{extra} more date phrase(s) in the message"
    return d


def _key(c: _Cand) -> tuple:
    return (c.status, tuple(c.dates), c.phrase.lower())


def find_deadline(ask: str | None, sentence_list: list[str], subject: str, base: dt.date | None) -> Deadline:
    """Deadline for one message. Search order: the ask sentence (any date phrase), other sentences that carry a
    deadline cue word, then the subject (cue word needed). Other distinct dates are counted in the note."""
    chosen: _Cand | None = None
    others: set = set()
    scopes = []
    if ask:
        scopes.append((ask, False))
    scopes += [(s, True) for s in sentence_list if s != ask]
    scopes.append((subject or "", True))
    for text, needs_cue in scopes:
        if needs_cue and not _CUE.search(text):
            continue
        for c in candidates(text, base):
            if chosen is None:
                chosen = c
            elif _key(c) != _key(chosen):
                others.add(_key(c))
    if chosen is None:
        return Deadline()
    return _to_deadline(chosen, base, len(others))
