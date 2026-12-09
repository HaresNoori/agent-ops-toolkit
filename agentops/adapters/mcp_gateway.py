"""Approval-gated MCP gateway: put any stdio MCP server behind a human approval gate.

    MCP client (agent)  <-- stdio -->  McpGateway  <-- stdio -->  upstream MCP server

The gateway re-publishes the upstream server's tools. Tools the operator lists
as `pass_through` are forwarded unchanged. Every other tool is *gated*: calling
it does not run it, it records a proposal and returns a digest. A human
approves that digest out of band (`python -m agentops.gate.cli ... approve`),
and only then can the agent run it, once, with `gate_execute(digest)`.

Design points (THREAT_MODEL.md has the full list):
  * Default deny. A tool is gated unless the operator explicitly lists it as
    pass-through. Upstream `readOnlyHint` annotations are not trusted, because
    the upstream server is outside the trust boundary.
  * The agent never supplies an approval. `gate_execute` takes a digest only.
  * The digest binds the upstream identity, the tool name, the canonical
    arguments and a hash of the tool's definition at proposal time. Before
    executing, the gateway re-reads the upstream tool list; if the definition
    changed (a "rug pull"), execution is refused and the digest is kept.
  * Consume before execute: a crash or upstream error after the claim can
    never cause a second execution. The outcome is journalled for a human to
    reconcile.
  * `deny` tools are hidden from the agent and refused outright.

Config (JSON):
    {"name": "tickets", "command": ["python", "server.py"], "pass_through": ["list_tickets"],
     "deny": ["drop_database"], "timeout_seconds": 30}

    python -m agentops.adapters.mcp_gateway --config gateway.json --gate-root GATE --key-file KEY
"""
from __future__ import annotations

import argparse
import json
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from .. import __version__
from ..gate import ApprovalGate, GateError, action_digest, action_package

PROTOCOL = "2025-06-18"
SERVER_INFO = {"name": "agentops-mcp-gateway", "version": __version__}
GATE_TOOLS = ("gate_execute", "gate_status")


class UpstreamError(RuntimeError):
    pass


class StdioClient:
    """A small newline-delimited JSON-RPC client for one stdio MCP server process."""

    def __init__(self, command: list[str], timeout: float = 30.0, env: dict | None = None, cwd: str | None = None):
        self.timeout = timeout
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     encoding="utf-8", env=env, cwd=cwd, bufsize=1)
        self._q: queue.Queue = queue.Queue()
        self._next = 0
        self._lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            line = line.strip()
            if line:
                try:
                    self._q.put(json.loads(line))
                except json.JSONDecodeError:
                    continue
        self._q.put(None)  # EOF

    def request(self, method: str, params: dict | None = None) -> dict:
        with self._lock:
            self._next += 1
            rid = self._next
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
            while True:
                try:
                    msg = self._q.get(timeout=self.timeout)
                except queue.Empty:
                    raise UpstreamError(f"upstream did not answer {method} within {self.timeout}s") from None
                if msg is None:
                    raise UpstreamError("upstream server exited")
                if msg.get("id") == rid:
                    if "error" in msg:
                        raise UpstreamError(f"upstream error: {msg['error']}")
                    return msg.get("result", {})

    def notify(self, method: str, params: dict | None = None) -> None:
        with self._lock:
            self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def _send(self, msg: dict) -> None:
        if self.proc.poll() is not None:
            raise UpstreamError("upstream server is not running")
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001 - best effort, then force
            self.proc.kill()
            self.proc.wait(timeout=5)
        finally:
            if self.proc.stdout:
                self.proc.stdout.close()


class McpGateway:
    def __init__(self, config: dict, gate: ApprovalGate, client: StdioClient | None = None):
        self.cfg = config
        self.gate = gate
        self.name = str(config.get("name", "upstream"))
        self.pass_through = set(config.get("pass_through", []))
        self.deny = set(config.get("deny", []))
        self.client = client or StdioClient(list(config["command"]), timeout=float(config.get("timeout_seconds", 30)),
                                            cwd=config.get("cwd"))
        init = self.client.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                  "clientInfo": SERVER_INFO})
        self.client.notify("notifications/initialized")
        info = init.get("serverInfo") or {}
        # the upstream identity a human approves against: operator-chosen name plus what the server reports
        self.upstream_id = f"{self.name}:{info.get('name', '?')}@{info.get('version', '?')}"
        self.upstream_tools = self._fetch_tools()
        clash = [t for t in self.upstream_tools if t in GATE_TOOLS]
        if clash:
            raise UpstreamError(f"upstream tool names clash with gateway tools: {clash}")

    def _fetch_tools(self) -> dict[str, dict]:
        tools = self.client.request("tools/list").get("tools", [])
        return {t["name"]: t for t in tools if isinstance(t, dict) and "name" in t}

    @staticmethod
    def _definition(tool: dict) -> dict:
        # what gets hashed: everything that tells the model what the tool does
        return {k: tool.get(k) for k in ("name", "title", "description", "inputSchema", "annotations")}

    def is_gated(self, name: str) -> bool:
        return name not in self.pass_through

    # -- tools exposed to the agent ----------------------------------------------
    def list_tools(self) -> list[dict]:
        out = []
        for name, t in self.upstream_tools.items():
            if name in self.deny:
                continue
            t = dict(t)
            if self.is_gated(name):
                t["description"] = ("[approval required: returns a digest; a human approves it; then call "
                                    "gate_execute] " + str(t.get("description", "")))
            out.append(t)
        S = {"type": "object", "properties": {"digest": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
             "required": ["digest"], "additionalProperties": False}
        out.append({"name": "gate_execute", "inputSchema": S,
                    "description": "Run an action a human has approved, exactly once. Takes only the digest."})
        out.append({"name": "gate_status", "inputSchema": S,
                    "description": "Status of a proposed action: pending, approved, used, rejected or unknown."})
        return out

    def call_tool(self, name: str, args: dict) -> dict:
        """Returns an MCP CallToolResult dict. Refusals come back as isError results, never exceptions."""
        try:
            if name == "gate_status":
                return _text({"digest": args.get("digest"), "status": self.gate.status(str(args.get("digest", "")))})
            if name == "gate_execute":
                return self._execute(str(args.get("digest", "")))
            if name in self.deny or name not in self.upstream_tools:
                raise GateError(f"tool '{name}' is not available through this gateway")
            if not self.is_gated(name):
                return self.client.request("tools/call", {"name": name, "arguments": args})
            d = self.gate.propose(name, args, self.upstream_id, self._definition(self.upstream_tools[name]),
                                  meta={"gateway": self.name})
            return _text({"status": "approval_required", "digest": d, "tool": name, "arguments": args,
                          "upstream": self.upstream_id,
                          "next": "Show a human this exact action. After they approve the digest out of band, "
                                  "call gate_execute with it."})
        except (GateError, UpstreamError) as e:
            return _text({"refused": True, "reason": str(e)}, error=True)
        except Exception as e:  # noqa: BLE001 - malformed input or state must never take the gateway down
            return _text({"refused": True, "reason": f"{type(e).__name__}: {e}"}, error=True)

    def _execute(self, digest: str) -> dict:
        if self.gate.status(digest) == "used":
            raise GateError("digest already used")
        p = self.gate.pending(digest)["package"]
        self.gate.verified_approval(digest)
        if p.get("upstream") != self.upstream_id or "tool" not in p or "args" not in p:
            raise GateError(f"digest was not proposed through this gateway ({self.upstream_id})")
        if p["tool"] in self.deny:  # config may have changed since the proposal
            raise GateError("tool is denied by current gateway config (digest kept)")
        live = self._fetch_tools().get(p["tool"])  # re-read: catches a tool redefined after approval
        if live is None:
            raise GateError("tool no longer offered by upstream (digest kept)")
        if action_digest(action_package(p["tool"], p["args"], p["upstream"], self._definition(live))) != digest:
            raise GateError("upstream tool definition changed since approval (digest kept)")
        pkg = self.gate.consume(digest)  # the single-use claim happens here, before the side effect
        try:
            result = self.client.request("tools/call", {"name": pkg["tool"], "arguments": pkg["args"]})
        except UpstreamError as e:
            self.gate.record_outcome(digest, False, str(e))
            raise GateError(f"digest consumed but the upstream call failed ({e}); a human must reconcile") from None
        self.gate.record_outcome(digest, not result.get("isError", False))
        return result

    # -- JSON-RPC server side -------------------------------------------------------
    def dispatch(self, msg: dict) -> dict | None:
        m, rid = msg.get("method"), msg.get("id")
        ok = lambda r: {"jsonrpc": "2.0", "id": rid, "result": r}  # noqa: E731
        if m == "initialize":
            return ok({"protocolVersion": (msg.get("params") or {}).get("protocolVersion", PROTOCOL),
                       "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO})
        if m == "ping":
            return ok({})
        if m == "tools/list":
            return ok({"tools": self.list_tools()})
        if m == "tools/call":
            p = msg.get("params") or {}
            args = p.get("arguments") or {}
            if not isinstance(args, dict):
                return ok(_text({"refused": True, "reason": "arguments must be an object"}, error=True))
            return ok(self.call_tool(str(p.get("name")), args))
        if rid is not None and not str(m).startswith("notifications/"):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}}
        return None

    def close(self) -> None:
        self.client.close()


def _text(obj: Any, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(obj, indent=1, ensure_ascii=False)}], "isError": error}


def serve(gateway: McpGateway, stdin=None, stdout=None) -> None:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        r = gateway.dispatch(msg) if isinstance(msg, dict) else None
        if r is not None:
            stdout.write(json.dumps(r) + "\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="approval-gated MCP gateway (stdio)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--gate-root", required=True)
    ap.add_argument("--key-file", required=True, help="approver HMAC key; keep it unreadable by the agent")
    a = ap.parse_args(argv)
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    gw = McpGateway(cfg, ApprovalGate(a.gate_root, key_file=a.key_file))
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    try:
        serve(gw)
    finally:
        gw.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
