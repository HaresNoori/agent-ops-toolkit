"""Worked example for a small service business: an AI agent on a small accounting practice's work queue.

    python examples/practice_desk_demo.py

Scenario (fictional): a five-person accounting practice lets an AI agent read its
work queue freely, but any action that changes the queue needs the practice
manager's approval of the exact request. The toy ticket server stands in for a
real practice-management system.

Everything runs in a temporary directory. Nothing leaves the machine. Exit code 0
only if exactly one approved action ran upstream and nothing else did.

Read this before trusting the picture: in this demo the gateway and the approver
share ONE HMAC key file, and everything runs as one OS user in one process. That
shows the approval logic. It does not show isolation. docs/WORKED_EXAMPLE_SME.md
says what a real deployment must do differently.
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


def call(gw: McpGateway, label: str, tool: str, args: dict) -> dict:
    result = gw.call_tool(tool, args)
    body = json.loads(result["content"][0]["text"])
    refused = bool(result.get("isError") or body.get("refused"))
    detail = body.get("reason") or body.get("status") or body
    print(f"  {'REFUSED' if refused else 'OK     '} {label}: {detail}")
    return body


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        key = ApprovalGate.new_key_file(td / "secret" / "approver.key")
        effects = td / "effects.log"
        cfg = {"name": "work-queue",
               "command": [sys.executable, str(ROOT / "examples" / "ticket_server.py"), "--log", str(effects)],
               "pass_through": ["list_tickets"], "deny": ["purge_all"]}
        gw = McpGateway(cfg, ApprovalGate(td / "gate", key_file=key))
        # DEMO ONLY: the approver reads the same key file as the gateway, in this same process.
        manager = ApprovalGate(td / "gate", key_file=key)
        try:
            print("NOTE: demo only. Gateway and approver share one key file in one process (see the docs).")
            print("Morning: the agent reads the work queue (read-only, no approval needed)")
            call(gw, "list work items", "list_tickets", {})

            print("A client's bank statements are missing before a VAT deadline; the agent proposes a work item")
            job = {"title": "Client 14 (fictional): VAT return due 7 Feb, Oct-Dec bank statements missing",
                   "priority": "high"}
            d = call(gw, "agent proposes the work item", "create_ticket", job)["digest"]
            call(gw, "agent tries to run it without approval", "gate_execute", {"digest": d})

            print("The agent also tries things it should never do")
            call(gw, "close another work item (upstream calls this read-only; held for approval, not run)",
                 "close_ticket", {"id": 7})
            call(gw, "wipe the work queue", "purge_all", {})

            print("Practice manager reviews the exact request and approves it")
            manager.approve(d, "practice manager", "yes, raise it and assign it to Priya")
            print(f"  OK      approved {d[:8]}")

            print("Agent runs the approved item, once")
            call(gw, "execute", "gate_execute", {"digest": d})
            call(gw, "execute again (retry or replay)", "gate_execute", {"digest": d})

            print("Agent changes one word and tries to reuse the approval")
            job2 = dict(job, priority="low")
            d2 = call(gw, "agent proposes a different request", "create_ticket", job2)["digest"]
            print(f"  OK      different content gives a different digest: {d2 != d}")
            call(gw, "execute the new request on the old approval's authority", "gate_execute", {"digest": d2})

            ran = [json.loads(x) for x in effects.read_text().splitlines()] if effects.exists() else []
            print(f"Summary: side effects that actually ran: {len(ran)} ({[r['op'] for r in ran]})")
            ok = len(ran) == 1 and ran[0]["op"] == "create" and ran[0]["title"] == job["title"] and d2 != d
            return 0 if ok else 1
        finally:
            gw.close()


if __name__ == "__main__":
    raise SystemExit(main())
