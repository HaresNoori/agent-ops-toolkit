"""Optional: serve the same bridge through the official MCP Python SDK (FastMCP).

The stdlib server in `server.py` has no dependencies. If you already use the
official SDK (https://github.com/modelcontextprotocol/python-sdk, MIT licence),
this module wraps the same `MailBridge` in FastMCP so you get the SDK's transports
(stdio, streamable HTTP) and schema generation, while every safety check stays in
`MailBridge`. Works with SDK 2.x (`mcp.server.mcpserver.MCPServer`, tested with
2.1.1) and falls back to the 1.x name (`mcp.server.fastmcp.FastMCP`):

    pip install mcp
    python -m agentops.bridge.sdk_server --home DIR
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..coord.channels import ChannelRegistry
from .server import MailBridge, Refused


def build_app(home: str | Path):
    try:  # optional dependency, imported lazily
        from mcp.server.mcpserver import MCPServer as Server  # SDK 2.x
        from mcp.server.mcpserver.exceptions import ToolError
    except ImportError:
        from mcp.server.fastmcp import FastMCP as Server  # SDK 1.x
        from mcp.server.fastmcp.exceptions import ToolError

    reg_path = Path(home) / "channels.json"
    bridge = MailBridge(home, channel_registry=ChannelRegistry(reg_path) if reg_path.exists() else None)
    app = Server("agentops-mail-bridge")

    def run(name: str, **args) -> str:
        try:
            return json.dumps(bridge.call(name, **{k: v for k, v in args.items() if v is not None}), indent=1)
        except Refused as e:
            raise ToolError(str(e)) from None  # an expected refusal: returned to the client as isError, not a crash

    @app.tool()
    def mail_status() -> str:
        """Bridge health: mode, allowlisted senders, backend."""
        return run("mail_status")

    @app.tool()
    def mail_create_draft(sender: str, to: list[str], subject: str, body_text: str, cc: list[str] | None = None,
                          bcc: list[str] | None = None, optout: bool = False, lead_id: str | None = None) -> str:
        """Build, lint and guard a message from plain body text; save a draft; return its digest. Needs mode drafts."""
        return run("mail_create_draft", sender=sender, to=to, subject=subject, body_text=body_text, cc=cc, bcc=bcc,
                   optout=optout, lead_id=lead_id)

    @app.tool()
    def mail_send(digest: str, confirm: bool, approval: dict | None = None) -> str:
        """Send exactly the reviewed draft for a digest. Needs mode full, confirm=true and a human approval (gate mode) or a matching approval record."""
        return run("mail_send", digest=digest, confirm=confirm, approval=approval)

    app.bridge = bridge  # for tests and embedding
    return app


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="agentops mail bridge via the official MCP SDK")
    ap.add_argument("--home", required=True)
    build_app(ap.parse_args(argv).home).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
