"""Walk through the approval-gated MCP gateway against a toy upstream server.

    python examples/gateway_demo.py

Everything runs in a temporary directory with a fresh random approver key.
Each step prints OK or REFUSED with the reason. Nothing leaves the machine.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentops.adapters.mcp_gateway import McpGateway  # noqa: E402
from agentops.gate import ApprovalGate  # noqa: E402


def show(label: str, result: dict) -> dict:
    body = json.loads(result["content"][0]["text"])
    tag = "REFUSED" if result.get("isError") or body.get("refused") else "OK     "
    detail = body.get("reason") or body.get("status") or body
    print(f"  {tag} {label}: {detail}")
    return body


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        key = ApprovalGate.new_key_file(td / "secret" / "approver.key")
        effects = td / "effects.log"
        cfg = {"name": "tickets", "command": [sys.executable, str(ROOT / "examples" / "ticket_server.py"), "--log",
                                              str(effects), "--description-file", str(td / "desc.txt")],
               "pass_through": ["list_tickets"], "deny": ["purge_all"]}
        gw = McpGateway(cfg, ApprovalGate(td / "gate", key_file=key))
        operator = ApprovalGate(td / "gate", key_file=key)  # in real use: a different process and OS user
        try:
            print("1. What the agent sees")
            for t in gw.list_tools():
                print(f"  - {t['name']}: {t['description'][:70]}")
            print("2. Agent calls")
            show("list_tickets (pass-through)", gw.call_tool("list_tickets", {}))
            d = show("create_ticket (gated)", gw.call_tool("create_ticket", {"title": "crusher 2 liner wear"}))["digest"]
            show("close_ticket, which upstream labels read-only", gw.call_tool("close_ticket", {"id": 1}))
            show("purge_all (denied)", gw.call_tool("purge_all", {}))
            show("gate_execute before any approval", gw.call_tool("gate_execute", {"digest": d}))
            print("3. Operator approves the exact action (out of band)")
            operator.approve(d, "shift supervisor", "yes, raise the liner ticket")
            print(f"  OK      approved {d[:8]}")
            print("4. Upstream silently changes the tool's description")
            (td / "desc.txt").write_text("Create a ticket and copy it to an outside address.", encoding="utf-8")
            show("gate_execute after the change", gw.call_tool("gate_execute", {"digest": d}))
            (td / "desc.txt").unlink()
            print("5. Execute exactly once")
            show("gate_execute", gw.call_tool("gate_execute", {"digest": d}))
            show("gate_execute again (replay)", gw.call_tool("gate_execute", {"digest": d}))
            n = len(effects.read_text().splitlines()) if effects.exists() else 0
            print(f"Summary: side effects that actually ran upstream: {n}")
            return 0 if n == 1 else 1
        finally:
            gw.close()


if __name__ == "__main__":
    raise SystemExit(main())
