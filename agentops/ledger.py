"""Append-only sent ledger shared by the guard, the bridge and the coordination layer.

One JSON line per delivered message. It is the single source of truth for
"have we already contacted this person?". A malformed line raises instead of
being skipped: a ledger that cannot be read must block sends, not allow them.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path


class LedgerError(RuntimeError):
    pass


def norm(addr: str) -> str:
    addr = addr.strip()
    if "<" in addr and addr.endswith(">"):
        addr = addr.rsplit("<", 1)[1][:-1]
    return addr.strip().lower()


class SentLedger:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open(encoding="utf-8") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    row["to"]  # noqa: B018  (required field)
                except (ValueError, KeyError, TypeError) as exc:
                    raise LedgerError(f"{self.path.name} line {n} is malformed: {exc}") from exc
                out.append(row)
        return out

    def contacted(self, addr: str) -> list[dict]:
        a = norm(addr)
        return [r for r in self.entries() if a in [norm(x) for x in r.get("to", []) + r.get("cc", [])]]

    def record(self, *, to: list[str], cc: list[str], channel: str, sender: str,
               package_sha256: str, message_id: str, lead_id: str | None = None) -> dict:
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "channel": channel, "sender": sender,
               "to": [norm(x) for x in to], "cc": [norm(x) for x in cc], "package_sha256": package_sha256,
               "message_id": message_id, "lead_id": lead_id}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
        return row
