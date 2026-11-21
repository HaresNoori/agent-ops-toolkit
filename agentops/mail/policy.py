"""Send policy: do-not-contact list, sender allowlist, recipient screening register.

Policy lives in a directory of plain files so non-engineers can review it:

    dnc.txt        one domain (example.test) or address (a@example.test) per line; # comments
    senders.txt    sending identities allowed to send
    screening.csv  target,verdict   (target = address or @domain; verdict IN | OUT | HOLD)
    audit.json     optional: {"forbidden_bcc": [...], "approved_attachment_sha256": [...]}

Missing or malformed required files raise PolicyError. Callers treat that as FAIL.
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..ledger import norm

VERDICTS = {"IN", "OUT", "HOLD"}
ADDR_RE = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+")


class PolicyError(RuntimeError):
    pass


@dataclass
class Policy:
    dnc_domains: set[str] = field(default_factory=set)
    dnc_addresses: set[str] = field(default_factory=set)
    allowed_senders: set[str] = field(default_factory=set)
    screening: dict[str, str] = field(default_factory=dict)
    forbidden_bcc: set[str] = field(default_factory=set)
    approved_attachment_sha256: set[str] = field(default_factory=set)

    def dnc_hit(self, addr: str) -> str | None:
        a = norm(addr)
        d = a.rsplit("@", 1)[-1]
        if a in self.dnc_addresses:
            return a
        for x in self.dnc_domains:
            if d == x or d.endswith("." + x):
                return x
        return None

    def verdict(self, addr: str) -> str:
        a = norm(addr)
        d = a.rsplit("@", 1)[-1]
        if a in self.screening:
            return self.screening[a]
        parts = d.split(".")
        for i in range(len(parts) - 1):  # most specific domain first
            v = self.screening.get("@" + ".".join(parts[i:]))
            if v:
                return v
        return "UNSCREENED"


def _lines(path: Path) -> list[str]:
    if not path.exists():
        raise PolicyError(f"required policy file missing: {path.name}")
    return [ln.split("#", 1)[0].strip().lower() for ln in path.read_text(encoding="utf-8").splitlines()
            if ln.split("#", 1)[0].strip()]


def load_policy(root: str | Path) -> Policy:
    root = Path(root)
    p = Policy()
    try:
        for item in _lines(root / "dnc.txt"):
            (p.dnc_addresses if "@" in item else p.dnc_domains).add(item)
        p.allowed_senders = set(_lines(root / "senders.txt"))
        sc = root / "screening.csv"
        if not sc.exists():
            raise PolicyError("required policy file missing: screening.csv")
        with sc.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        for n, r in enumerate(rows, 2):
            target, verdict = (r.get("target") or "").strip().lower(), (r.get("verdict") or "").strip().upper()
            if not target or verdict not in VERDICTS:
                raise PolicyError(f"screening.csv line {n}: bad row {r!r}")
            p.screening[target] = verdict
        audit = root / "audit.json"
        if audit.exists():
            cfg = json.loads(audit.read_text(encoding="utf-8"))
            p.forbidden_bcc = {norm(x) for x in cfg.get("forbidden_bcc", [])}
            p.approved_attachment_sha256 = set(cfg.get("approved_attachment_sha256", []))
    except (OSError, UnicodeError, ValueError, csv.Error) as exc:
        raise PolicyError(f"policy unreadable: {exc}") from exc
    if not p.allowed_senders:
        raise PolicyError("senders.txt is empty: no identity may send")
    return p
