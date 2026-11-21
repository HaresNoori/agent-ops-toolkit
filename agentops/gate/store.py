"""A file-backed approval gate for side-effecting agent actions.

The lifecycle of one action:

    propose(tool, args)   agent side      -> digest (SHA-256 of the canonical action package)
    approve(digest, ...)  HUMAN side only -> signed approval record (HMAC with the approver key)
    consume(digest)       agent side      -> the exact approved package, exactly once

The split matters. The agent-facing surface (`propose`, `consume`, `status`)
never accepts an approval from the caller, so an agent that holds a digest
cannot approve its own action. Approvals are written only through `approve`,
which the operator reaches through a separate path (the `agentops.gate.cli`
command, a review UI, or a graph-resume handler). Each approval is signed with
an HMAC key that the agent process must not be able to read, so a forged
approval file is rejected even if the agent can write to the approvals folder.

Properties (each covered by tests/test_gate.py):
  * Content binding. The digest covers the tool, canonical JSON arguments, the
    upstream identity and a hash of the tool definition.
  * Single use. `consume` claims a `used/<digest>` marker with O_EXCL before it
    returns, so two concurrent consumers cannot both run the action, and a
    crash after consume can never cause a second execution.
  * No silent repeat. Proposing an action identical to one already executed is
    refused, which doubles as dedup for "send the same thing twice".
  * Expiry. Approvals older than `ttl_seconds` are refused.
  * Rejection is final. A rejected digest cannot later be approved.
  * Fail closed. A missing key, a malformed record or a bad signature refuses.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

DIGEST_RE = re.compile(r"[0-9a-f]{64}")


class GateError(PermissionError):
    """Raised for every refusal. The message says why; the digest state is unchanged unless stated."""


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def action_package(tool: str, args: dict, upstream: str = "local", tool_def: dict | None = None) -> dict:
    """The exact thing a human approves. `tool_def` is the tool's published definition
    (name, description, input schema); hashing it catches a tool that changes after approval."""
    if not isinstance(args, dict):
        raise GateError("action arguments must be a JSON object")
    return {"upstream": upstream, "tool": tool, "args": json.loads(canonical_json(args)),
            "tool_def_sha256": hashlib.sha256(canonical_json(tool_def or {}).encode("utf-8")).hexdigest()}


def action_digest(pkg: dict) -> str:
    return hashlib.sha256(canonical_json(pkg).encode("utf-8")).hexdigest()


def _now() -> float:
    return time.time()


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class ApprovalGate:
    """`root` holds pending/, approvals/, used/, rejected/ and journal.jsonl.

    `key` is the approver HMAC key. Pass it explicitly, or keep it in a file the
    agent cannot read and point `key_file` at it. The agent side only needs a key
    to *verify*; deployments that want a strict split can give the agent process a
    verify-only service instead (see THREAT_MODEL.md, residual risks)."""

    def __init__(self, root: str | Path, key: bytes | None = None, key_file: str | Path | None = None,
                 ttl_seconds: int = 24 * 3600, clock=_now):
        self.root = Path(root)
        for sub in ("pending", "approvals", "used", "rejected"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        if key is None and key_file is not None:
            kp = Path(key_file)
            key = bytes.fromhex(kp.read_text(encoding="ascii").strip()) if kp.exists() else None
        self._key = key
        self.ttl = ttl_seconds
        self.clock = clock

    @staticmethod
    def new_key_file(path: str | Path) -> Path:
        """Create a fresh random approver key (never commit it; never give the agent read access)."""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(secrets.token_hex(32))
        return p

    # -- helpers -------------------------------------------------------------
    def _p(self, sub: str, digest: str) -> Path:
        if not DIGEST_RE.fullmatch(str(digest)):
            raise GateError("digest must be 64 lowercase hex characters")
        return self.root / sub / f"{digest}.json"

    def _sign(self, record: dict) -> str:
        if not self._key:
            raise GateError("no approver key configured: approvals cannot be signed or verified (fail closed)")
        body = canonical_json({k: v for k, v in record.items() if k != "sig"}).encode("utf-8")
        return hmac.new(self._key, body, hashlib.sha256).hexdigest()

    def journal(self, row: dict) -> None:
        row = {"ts": _iso(self.clock()), **row}
        with (self.root / "journal.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write(canonical_json(row) + "\n")

    # -- agent side ----------------------------------------------------------
    def propose(self, tool: str, args: dict, upstream: str = "local", tool_def: dict | None = None,
                meta: dict | None = None) -> str:
        return self.propose_package(action_package(tool, args, upstream, tool_def), meta)

    def propose_package(self, pkg: dict, meta: dict | None = None) -> str:
        """Propose a pre-built package (any JSON object). Its digest is SHA-256 of its canonical JSON,
        which is the same digest the mail bridge computes for a message package."""
        if not isinstance(pkg, dict):
            raise GateError("package must be a JSON object")
        d = action_digest(pkg)
        tool, upstream = pkg.get("tool", "package"), pkg.get("upstream", "local")
        if self._p("used", d).exists():
            raise GateError("an identical action was already executed; refusing to propose it again")
        if self._p("rejected", d).exists():
            raise GateError("an identical action was rejected by the approver")
        pf = self._p("pending", d)
        if not pf.exists():
            pf.write_text(canonical_json({"digest": d, "package": pkg, "meta": meta or {},
                                          "proposed_at": _iso(self.clock())}), encoding="utf-8")
            self.journal({"event": "proposed", "digest": d, "tool": tool, "upstream": upstream})
        return d

    def pending(self, digest: str) -> dict:
        try:
            return json.loads(self._p("pending", digest).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise GateError("unknown digest (never proposed, already used, or rejected)") from None

    def status(self, digest: str) -> str:
        for state in ("used", "rejected"):
            if self._p(state, digest).exists():
                return state
        if self._p("approvals", digest).exists():
            return "approved"
        if self._p("pending", digest).exists():
            return "pending"
        return "unknown"

    def verified_approval(self, digest: str) -> dict:
        """Return the approval record for `digest` if it is present, signed, matching and fresh."""
        af = self._p("approvals", digest)
        if not af.exists():
            raise GateError("no approval recorded for this digest")
        try:
            rec = json.loads(af.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise GateError(f"approval record unreadable: {e}") from None
        if not isinstance(rec, dict) or not hmac.compare_digest(str(rec.get("sig", "")), self._sign(rec)):
            raise GateError("approval signature invalid (record forged or altered)")
        if rec.get("digest") != digest:
            raise GateError("approval is for a different action")
        if not str(rec.get("approved_by", "")).strip() or not str(rec.get("quote", "")).strip():
            raise GateError("approval needs approved_by and the approver's verbatim words")
        if self.clock() - float(rec.get("approved_ts", 0)) > self.ttl:
            raise GateError("approval expired; ask the approver again")
        return rec

    def consume(self, digest: str) -> dict:
        """Claim the approved action exactly once and return its package. Refusals keep the digest."""
        if self._p("used", digest).exists():
            raise GateError("digest already used")
        p = self.pending(digest)
        if action_digest(p["package"]) != digest:
            raise GateError("pending record does not hash to its digest (tampered)")
        rec = self.verified_approval(digest)
        try:  # the atomic claim: only one caller can create the used marker
            fd = os.open(self._p("used", digest), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise GateError("digest already used") from None
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(canonical_json({"digest": digest, "package": p["package"], "approval": rec,
                                    "consumed_at": _iso(self.clock())}))
        try:  # tidy-up only: the used marker above is the claim (Windows may briefly hold the file open)
            self._p("pending", digest).unlink(missing_ok=True)
        except OSError:
            pass
        self.journal({"event": "consumed", "digest": digest, "tool": p["package"].get("tool", "package")})
        return p["package"]

    def record_outcome(self, digest: str, ok: bool, detail: str = "") -> None:
        self.journal({"event": "executed" if ok else "execution_failed", "digest": digest, "detail": detail[:500]})

    # -- human side ----------------------------------------------------------
    def approve(self, digest: str, approved_by: str, quote: str) -> dict:
        """Record a human's approval of one digest. Call this only from the operator's path."""
        self.pending(digest)  # must exist and not be used or rejected
        if self._p("rejected", digest).exists():
            raise GateError("digest was rejected; propose a new action instead")
        if not approved_by.strip() or not quote.strip():
            raise GateError("approval needs approved_by and the approver's verbatim words")
        rec = {"digest": digest, "approved_by": approved_by, "quote": quote, "approved_ts": self.clock(),
               "approved_at": _iso(self.clock())}
        rec["sig"] = self._sign(rec)
        self._p("approvals", digest).write_text(canonical_json(rec), encoding="utf-8")
        self.journal({"event": "approved", "digest": digest, "approved_by": approved_by})
        return rec

    def reject(self, digest: str, rejected_by: str, reason: str = "") -> None:
        p = self.pending(digest)
        self._p("rejected", digest).write_text(canonical_json({**p, "rejected_by": rejected_by, "reason": reason,
                                                               "rejected_at": _iso(self.clock())}), encoding="utf-8")
        self._p("pending", digest).unlink(missing_ok=True)
        self._p("approvals", digest).unlink(missing_ok=True)
        self.journal({"event": "rejected", "digest": digest, "rejected_by": rejected_by})

    def list_pending(self) -> list[dict]:
        out = []
        for f in sorted((self.root / "pending").glob("*.json")):
            p = json.loads(f.read_text(encoding="utf-8"))
            p["status"] = self.status(p["digest"])
            out.append(p)
        return out
