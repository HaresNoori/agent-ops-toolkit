"""Minimal MCP mail bridge (JSON-RPC 2.0 over stdio, newline-delimited).

Tools exposed to any MCP client:
  mail_status        mode, allowlist, backend health
  mail_create_draft  build + lint + guard, save a draft, return its digest   (mode: drafts | full)
  mail_send          send exactly the reviewed draft for a digest           (mode: full)

Safety properties, each enforced in code and covered by tests:
  * Mode flag. read_only < drafts < full, re-read from config.json on every
    call, so an operator can drop the bridge to read_only without a restart.
  * Allowlist. Only configured sender identities can draft or send.
  * Digest-bound send. The digest is the SHA-256 of the exact package
    (sender, recipients, subject, HTML). A human approves that digest; send
    needs digest + confirm=true + a matching approval.
  * Where the approval comes from. In gate mode ("approval_gate" in
    config.json) the approval is read from an HMAC-signed record that only the
    operator's CLI can write, and anything the caller passes is ignored. In
    legacy mode the caller passes the approval record itself, which binds *what*
    was approved but not *who* approved it: an agent holding the digest could
    write its own. Use gate mode whenever the agent is not fully trusted
    (THREAT_MODEL.md, T1).
  * Single use. A digest sends once. A refusal for mode or drift does not
    consume it, so nothing is lost by a refused attempt.
  * Drift check. Before sending, the draft is reloaded from the backend and
    re-hashed; if the client would send anything other than what was reviewed,
    the send is refused.
  * Send-time guard. DNC, screening and sent-ledger dedup run again at send
    time, because another agent may have contacted the recipient since drafting.
  * One sender per channel (optional). If <home>/channels.json exists, only the
    registered sender agent (AGENTOPS_AGENT) may send on the bridge's channel.
  * Journal. Every write attempt, ok or refused, is appended to journal.jsonl.

    python -m agentops.bridge.server --home DIR     (AGENTOPS_AGENT=<name> identifies the calling agent)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

from .. import __version__
from ..ledger import SentLedger, norm
from ..mail import approval as A
from ..mail.builder import Signature, build_html, html_to_text
from ..mail.guard import Draft, check
from ..mail.lint import lint_html
from ..mail.policy import load_policy
from ..coord.channels import ChannelRegistry
from ..gate import ApprovalGate
from .backend import MockMailBackend

PROTOCOL = "2024-11-05"
SERVER_INFO = {"name": "agentops-mail-bridge", "version": __version__}
MODES = ("read_only", "drafts", "full")
WRITE_TOOLS = {"mail_create_draft", "mail_send"}


class Refused(ValueError):
    pass


class MailBridge:
    def __init__(self, home: str | Path, backend=None, agent: str | None = None, channel_registry=None):
        self.home = Path(home)
        self.state = self.home / "state"
        (self.state / "pending").mkdir(parents=True, exist_ok=True)
        (self.state / "used").mkdir(parents=True, exist_ok=True)
        self.backend = backend or make_backend(self.home)
        self.agent = agent or os.environ.get("AGENTOPS_AGENT", "unnamed-agent")
        self.channels = channel_registry

    # -- configuration (re-read every call) ---------------------------------
    def config(self) -> dict:
        c = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        mode = c.get("mode", "read_only")
        if mode not in MODES:
            mode = "read_only"  # unknown mode fails safe
        return {"mode": mode, "allow": [norm(x) for x in c.get("allow_senders", [])],
                "channel": c.get("channel", "email"), "ledger": self.home / c.get("ledger", "ledger.jsonl")}

    def signature(self) -> Signature:
        return Signature(**json.loads((self.home / "signature.json").read_text(encoding="utf-8")))

    def ledger(self) -> SentLedger:
        return SentLedger(self.config()["ledger"])

    def gate(self) -> ApprovalGate | None:
        """Gate mode: if config.json has "approval_gate": {"root": ..., "key_file": ...}, approvals come only
        from the operator's signed gate records and any approval passed by the caller is ignored."""
        g = json.loads((self.home / "config.json").read_text(encoding="utf-8")).get("approval_gate")
        if not g:
            return None
        key_file = self.home / g["key_file"]
        if not key_file.exists():
            raise Refused("approval_gate is configured but its key file is missing (fail closed)")
        return ApprovalGate(self.home / g["root"], key_file=key_file, ttl_seconds=int(g.get("ttl_seconds", 86400)))

    def _need(self, mode: str) -> dict:
        c = self.config()
        if MODES.index(c["mode"]) < MODES.index(mode):
            raise Refused(f"bridge mode is '{c['mode']}'; this tool needs '{mode}'")
        return c

    def journal(self, row: dict) -> None:
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "agent": self.agent, **row}
        with (self.state / "journal.jsonl").open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")

    # -- tools -------------------------------------------------------------
    def mail_status(self, _: dict) -> dict:
        c = self.config()
        return {"mode": c["mode"], "allow_senders": c["allow"], "channel": c["channel"], "agent": self.agent,
                "backend": self.backend.health(), "pending_digests": len(list((self.state / "pending").glob("*.json")))}

    def mail_create_draft(self, a: dict) -> dict:
        c = self._need("drafts")
        sender = norm(str(a.get("sender", "")))
        if sender not in c["allow"]:
            raise Refused(f"sender '{sender}' is not allowlisted")
        to, cc, bcc = _list(a.get("to")), _list(a.get("cc")), _list(a.get("bcc"))
        body, subject, optout = str(a.get("body_text", "")), str(a.get("subject", "")), bool(a.get("optout", False))
        html = build_html(body, self.signature(), optout)
        probs = lint_html(html)
        if probs:
            raise Refused("format lint FAIL: " + "; ".join(probs))
        draft = Draft(sender, to, subject, body, html, cc, bcc, optout)
        g = check(draft, load_policy(self.home / "policy"), self.ledger(), self.signature())
        if g["result"] == "FAIL":
            raise Refused("pre-send guard FAIL: " + "; ".join(g["fails"]))
        details = {"sender": sender, "to": to, "cc": cc, "bcc": bcc, "subject": subject, "html": html}
        pkg = A.package(sender, to, cc, bcc, subject, html)
        digest = A.package_digest(pkg)
        gate = self.gate()
        draft_id = self.backend.save_draft(details)
        if gate is not None:
            gate.propose_package(pkg, meta={"draft_id": draft_id, "tool": "mail_send"})
        pending = {"digest": digest, "draft_id": draft_id, "body_text": body, "optout": optout,
                   "lead_id": a.get("lead_id"), **details}
        (self.state / "pending" / f"{digest}.json").write_text(json.dumps(pending, sort_keys=True), encoding="utf-8")
        return {"digest": digest, "draft_id": draft_id, "from": sender, "to": to, "cc": cc, "bcc": bcc,
                "subject": subject, "preview_text": html_to_text(html),
                "next": "Show a human the exact copy. Send only after their explicit OK, recorded against this digest."}

    def mail_send(self, a: dict) -> dict:
        d = str(a.get("digest", ""))
        if not re.fullmatch(r"[0-9a-f]{64}", d):
            raise Refused("digest must be the 64-hex value returned by mail_create_draft")
        if a.get("confirm") is not True:
            raise Refused("confirm must be true")
        pfile = self.state / "pending" / f"{d}.json"
        if not pfile.exists():
            raise Refused("unknown or already-used digest")
        c = self._need("full")  # refusal here keeps the digest
        p = json.loads(pfile.read_text(encoding="utf-8"))
        if p["sender"] not in c["allow"]:
            raise Refused("sending identity is no longer allowlisted (digest kept)")
        if self.channels is not None:
            self.channels.require_sender(self.agent, c["channel"])
        gate = self.gate()
        if gate is not None:  # the caller's approval is never trusted in gate mode
            rec = gate.verified_approval(d)
            approval = A.make_record(d, rec["approved_by"], rec["quote"], rec["approved_at"])
        else:
            approval = a.get("approval")
        A.verify(approval, d)
        live =self.backend.load_draft(p["draft_id"])  # what would actually go out
        live_digest = A.package_digest(A.package(live["sender"], live["to"], live.get("cc", []), live.get("bcc", []),
                                                 live["subject"], live["html"]))
        if live_digest != d:
            raise Refused("draft changed since review: composed message does not match the approved digest (digest kept)")
        g = check(Draft(p["sender"], p["to"], p["subject"], p["body_text"], live["html"], p["cc"], p["bcc"], p["optout"]),
                  load_policy(self.home / "policy"), self.ledger(), self.signature(), approval)
        if g["result"] != "PASS":
            raise Refused("send-time guard " + g["result"] + ": " + "; ".join(g["fails"]) + " (digest kept)")
        ledger = self.ledger()
        row = {"to": p["to"], "cc": p["cc"], "bcc": p["bcc"], "channel": c["channel"], "sender": p["sender"],
               "package_sha256": d, "lead_id": p.get("lead_id")}
        # write-ahead: the contact is in the ledger before anything can leave, so a crash at any later
        # point leaves a `pending` row that blocks every agent until a human reconciles it
        ledger.record(**row, message_id="PENDING (write-ahead)", status="pending")
        # then consume: a crash after this point can never cause a second send of the same digest
        if gate is not None:
            gate.consume(d)
        pfile.replace(self.state / "used" / f"{d}.json")
        try:
            message_id = self.backend.send(p["draft_id"], expected=live)
        except Exception as e:  # the digest stays consumed: a retry must be a new, re-approved draft
            if getattr(e, "maybe_sent", True):  # unknown outcome: the contact stays recorded so nobody re-sends
                ledger.record(**row, message_id=f"UNCONFIRMED ({type(e).__name__})", status="unconfirmed")
                raise Refused(f"send outcome unknown ({e}); recorded as contacted in the ledger; "
                              "a human must reconcile against the Sent folder") from None
            ledger.record(**row, message_id=f"NOT SENT ({type(e).__name__})", status="not_sent")
            raise Refused(f"send failed before anything left ({e}); digest consumed, re-draft to retry") from None
        ledger.record(**row, message_id=message_id, status="sent")
        warnings = list(getattr(self.backend, "last_warnings", None) or [])
        return {"sent": True, "digest": d, "message_id": message_id, "to": p["to"], "warnings": warnings,
                "next": "run the post-send auditor against the Sent folder"}

    # -- MCP plumbing --------------------------------------------------------
    def tools(self) -> list[tuple[str, Callable[[dict], Any], str, dict, list]]:
        S, L = {"type": "string"}, {"type": "array", "items": {"type": "string"}}
        return [
            ("mail_status", self.mail_status, "Bridge health: mode, allowlisted senders, backend.", {}, []),
            ("mail_create_draft", self.mail_create_draft,
             "Build, lint and guard a message from plain body text, save it as a draft and return its digest. Needs mode drafts.",
             {"sender": S, "to": L, "cc": L, "bcc": L, "subject": S, "body_text": S, "optout": {"type": "boolean"}, "lead_id": S},
             ["sender", "to", "subject", "body_text"]),
            ("mail_send", self.mail_send,
             "Send exactly the reviewed draft for a digest. Needs mode full, confirm=true and a human approval for that digest (from the approval gate, or an approval record in legacy mode).",
             {"digest": S, "confirm": {"type": "boolean"}, "approval": {"type": "object"}}, ["digest", "confirm"]),
        ]

    def dispatch(self, msg: dict) -> dict | None:
        m, rid = msg.get("method"), msg.get("id")
        ok = lambda result: {"jsonrpc": "2.0", "id": rid, "result": result}  # noqa: E731
        if m == "initialize":
            return ok({"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO})
        if m == "ping":
            return ok({})
        if m == "tools/list":
            return ok({"tools": [{"name": n, "description": d, "inputSchema": {"type": "object", "properties": p,
                                  "required": r, "additionalProperties": False}} for n, _, d, p, r in self.tools()]})
        if m == "tools/call":
            params = msg.get("params") or {}
            name, args = params.get("name"), params.get("arguments") or {}
            fn = {n: f for n, f, *_ in self.tools()}.get(name)
            if not fn:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "unknown tool"}}
            try:
                out = fn(args)
                if name in WRITE_TOOLS:
                    self.journal({"tool": name, "ok": True, "digest": out.get("digest"), "to": out.get("to"),
                                  "warnings": out.get("warnings") or []})
                return ok({"content": [{"type": "text", "text": json.dumps(out, indent=1)}], "isError": False})
            except Exception as e:  # report, never crash the server
                if name in WRITE_TOOLS:
                    self.journal({"tool": name, "ok": False, "digest": args.get("digest"), "error": f"{type(e).__name__}: {e}"})
                return ok({"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True})
        if rid is not None and not str(m).startswith("notifications/"):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}
        return None

    def call(self, name: str, **arguments) -> dict:
        """In-process convenience: one tools/call, returning the parsed result or raising Refused."""
        r = self.dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})
        res = r["result"]
        text = res["content"][0]["text"]
        if res["isError"]:
            raise Refused(text)
        return json.loads(text)


def make_backend(home: str | Path):
    """The backend named in config.json "backend" ({"type": "mock"} by default, or "imap_smtp")."""
    home = Path(home)
    full = json.loads((home / "config.json").read_text(encoding="utf-8"))
    cfg = full.get("backend", {"type": "mock"}) if isinstance(full, dict) else None
    if not isinstance(cfg, dict) or not isinstance(cfg.get("type"), str):
        raise Refused("backend config must be an object with a 'type' (fail closed)")
    kind = cfg["type"]
    if kind == "mock":
        return MockMailBackend(home / "mailbox")
    if kind == "imap_smtp":
        from .imap_smtp import ImapSmtpBackend
        return ImapSmtpBackend.from_config(cfg)
    raise Refused(f"unknown backend type '{kind}' (fail closed)")


def _list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = v.split(",")
    return [norm(x) for x in v if str(x).strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="agentops MCP mail bridge (stdio)")
    ap.add_argument("--home", required=True)
    a = ap.parse_args(argv)
    reg_path = Path(a.home) / "channels.json"
    bridge = MailBridge(a.home, channel_registry=ChannelRegistry(reg_path) if reg_path.exists() else None)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        r = bridge.dispatch(msg) if isinstance(msg, dict) else None
        if r is not None:
            sys.stdout.write(json.dumps(r) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
