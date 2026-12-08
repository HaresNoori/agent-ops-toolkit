"""Append-only sent ledger shared by the guard, the bridge and the coordination layer.

It is the single source of truth for "have we already contacted this person?".
It fails closed in three ways:

- A missing ledger file raises instead of reading as empty. Create it once with
  ``SentLedger(path).init()`` (or ``python -m agentops.ledger init PATH``), so a
  deleted or mis-pointed ledger blocks sends rather than clearing every contact.
- A malformed line raises instead of being skipped.
- The bridge writes a ``pending`` row *before* the message is handed to the
  transport and an outcome row after it. A crash in between leaves the
  ``pending`` row, which counts as contacted until a human reconciles it.

Each row may carry a ``status``: ``pending``, ``sent``, ``unconfirmed`` or
``not_sent``. Rows without one (older ledgers) count as ``sent``. Rows sharing a
``package_sha256`` describe one attempt; the latest row wins. An attempt whose
latest status is ``not_sent`` (certainly nothing left) does not count as contact.
To, Cc and Bcc recipients are all recorded and all checked.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

STATUSES = ("pending", "sent", "unconfirmed", "not_sent")


class LedgerError(RuntimeError):
    pass


def norm(addr: str) -> str:
    addr = addr.strip()
    if "<" in addr and addr.endswith(">"):
        addr = addr.rsplit("<", 1)[1][:-1]
    return addr.strip().lower()


def recipients(row: dict) -> list[str]:
    return [norm(x) for x in row.get("to", []) + row.get("cc", []) + row.get("bcc", [])]


class SentLedger:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)

    def init(self) -> None:
        """Create an empty ledger. Refuses to touch an existing one."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.path.open("x", encoding="utf-8"):
                pass
        except FileExistsError:
            raise LedgerError(f"{self.path} already exists; not overwriting a ledger") from None

    def _require(self) -> None:
        if not self.path.is_file():
            raise LedgerError(f"ledger {self.path} is missing; create it once with SentLedger.init() "
                              "(a missing ledger blocks sends, it never reads as empty)")

    def entries(self) -> list[dict]:
        self._require()
        out = []
        with self.path.open(encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    row["to"]  # noqa: B018  (required field)
                    if row.get("status", "sent") not in STATUSES:
                        raise ValueError(f"unknown status {row.get('status')!r}")
                except (ValueError, KeyError, TypeError) as exc:
                    raise LedgerError(f"{self.path.name} line {n} is malformed: {exc}") from exc
                out.append(row)
        return out

    def contact_rows(self) -> list[dict]:
        """Rows that count as contact: every attempt except those whose latest status is not_sent."""
        rows = self.entries()
        latest: dict[str, str] = {}
        for r in rows:
            if r.get("package_sha256"):
                latest[r["package_sha256"]] = r.get("status", "sent")
        return [r for r in rows if r.get("status", "sent") != "not_sent"
                and latest.get(r.get("package_sha256"), "sent") != "not_sent"]

    def contacted_addresses(self) -> set[str]:
        return {a for r in self.contact_rows() for a in recipients(r)}

    def contacted(self, addr: str) -> list[dict]:
        a = norm(addr)
        return [r for r in self.contact_rows() if a in recipients(r)]

    def record(self, *, to: list[str], cc: list[str], channel: str, sender: str,
               package_sha256: str, message_id: str, lead_id: str | None = None,
               bcc: list[str] | None = None, status: str = "sent") -> dict:
        if status not in STATUSES:
            raise LedgerError(f"unknown status {status!r}")
        self._require()
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "channel": channel, "sender": sender,
               "to": [norm(x) for x in to], "cc": [norm(x) for x in cc], "bcc": [norm(x) for x in bcc or []],
               "package_sha256": package_sha256, "message_id": message_id, "lead_id": lead_id, "status": status}
        with self.path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return row


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "init":
        sys.exit("usage: python -m agentops.ledger init PATH")
    SentLedger(sys.argv[2]).init()
    print(f"created empty ledger {sys.argv[2]}")
