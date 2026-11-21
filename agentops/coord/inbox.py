"""Lead inbox with claim-before-work.

* leads.jsonl is append-only and written only by finders. A target already in the
  inbox is not added twice (intake dedup).
* A worker must claim a lead before touching it. Claims are files created with
  O_CREAT | O_EXCL, so when several workers race for one lead exactly one wins,
  across processes, with no lock server.
* Status changes (qualified, drafted, sent, dropped) go to an append-only events
  log, and only the claim owner may write them.
* A claim is never silently reassigned. The system agent may release a stale
  claim only if the sent ledger shows no send to that target. If something may
  have gone out, a human reconciles first.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from ..ledger import SentLedger, norm
from .roles import Agent, Role, RoleError

STATUSES = {"qualified", "drafted", "sent", "dropped"}


class LeadInbox:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        (self.root / "claims").mkdir(parents=True, exist_ok=True)
        self.leads_path = self.root / "leads.jsonl"
        self.events_path = self.root / "events.jsonl"

    @staticmethod
    def lead_id(target: str) -> str:
        return hashlib.sha256(norm(target).encode("utf-8")).hexdigest()[:12]

    def _append(self, path: Path, row: dict) -> None:
        with path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    def leads(self) -> list[dict]:
        if not self.leads_path.exists():
            return []
        return [json.loads(x) for x in self.leads_path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def get(self, lead_id: str) -> dict:
        for r in self.leads():
            if r["id"] == lead_id:
                return r
        raise KeyError(lead_id)

    # finder ---------------------------------------------------------------
    def add(self, actor: Agent, target: str, source: str, note: str = "") -> str:
        actor.require(Role.FINDER)
        lid = self.lead_id(target)
        if any(r["id"] == lid for r in self.leads()):
            return lid  # already in the inbox: no duplicate row
        self._append(self.leads_path, {"id": lid, "target": norm(target), "source": source, "note": note,
                                       "found_by": actor.name, "ts": _now()})
        return lid

    # worker ---------------------------------------------------------------
    def claim(self, actor: Agent, lead_id: str) -> bool:
        actor.require(Role.WORKER)
        self.get(lead_id)
        try:
            fd = os.open(self.root / "claims" / f"{lead_id}.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"lead_id": lead_id, "owner": actor.name, "ts": _now()}, f)
        self._append(self.events_path, {"lead_id": lead_id, "event": "claimed", "by": actor.name, "ts": _now()})
        return True

    def owner(self, lead_id: str) -> str | None:
        p = self.root / "claims" / f"{lead_id}.json"
        return json.loads(p.read_text(encoding="utf-8"))["owner"] if p.exists() else None

    def require_claim(self, actor: Agent, lead_id: str) -> None:
        actor.require(Role.WORKER)
        owner = self.owner(lead_id)
        if owner is None:
            raise RoleError(f"lead {lead_id} is unclaimed; claim it before any work")
        if owner != actor.name:
            raise RoleError(f"lead {lead_id} is claimed by {owner}; {actor.name} may not work it")

    def mark(self, actor: Agent, lead_id: str, status: str, evidence: str = "") -> None:
        if status not in STATUSES:
            raise ValueError(f"status must be one of {sorted(STATUSES)}")
        self.require_claim(actor, lead_id)
        self._append(self.events_path, {"lead_id": lead_id, "event": status, "by": actor.name,
                                        "evidence": evidence, "ts": _now()})

    def status(self, lead_id: str) -> str:
        st = "new"
        if self.events_path.exists():
            for x in self.events_path.read_text(encoding="utf-8").splitlines():
                e = json.loads(x)
                if e["lead_id"] == lead_id:
                    st = e["event"]
        return st

    # system ---------------------------------------------------------------
    def release_stale(self, actor: Agent, lead_id: str, ledger: SentLedger, reason: str) -> None:
        actor.require(Role.SYSTEM)
        target = self.get(lead_id)["target"]
        if ledger.contacted(target) or self.status(lead_id) == "sent":
            raise RoleError(f"lead {lead_id} may already have been contacted; reconcile evidence before reassigning")
        (self.root / "claims" / f"{lead_id}.json").unlink(missing_ok=True)
        self._append(self.events_path, {"lead_id": lead_id, "event": "released", "by": actor.name,
                                        "evidence": reason, "ts": _now()})


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
