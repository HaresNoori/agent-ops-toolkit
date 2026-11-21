# Integrations and prior art

This toolkit is a safety layer, not an agent framework. It is meant to sit under whatever your agents already run on. This page covers what it builds on, what it plugs into, and the gap it fills.

## Built on

| Project | How it is used | Licence |
|---|---|---|
| [Model Context Protocol](https://modelcontextprotocol.io) | The bridge speaks MCP (JSON-RPC 2.0 over stdio), so any MCP client can call it | Spec: open |
| [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) | Optional `agentops/bridge/sdk_server.py` serves the same bridge through the SDK server class (MCPServer in 2.x, tested with 2.1.1; FastMCP in 1.x). The default server is stdlib-only, so nothing is required | MIT |
| [Agent2Agent (A2A)](https://github.com/a2aproject/A2A) | `agentops/coord/a2a.py` exposes each lead as an A2A-style task state (submitted → working → input-required → completed), so an A2A orchestrator can watch the pipeline | Apache-2.0 |
| Python standard library `email`, `os.O_EXCL`, `hashlib` | MIME build and parse, atomic claims, package digests | PSF |

No third-party code is vendored. If you add an optional dependency, its licence applies to that dependency only.

## Plugs into

**LangGraph or LangChain human-in-the-loop.** LangGraph pauses a graph with `interrupt()` and resumes it with a `Command` that carries the human's decision ([docs](https://docs.langchain.com/oss/python/langgraph/human-in-the-loop)). That maps directly onto this flow:

1. A node calls `mail_create_draft` and receives `digest` and `preview_text`.
2. The node calls `interrupt({"digest": digest, "preview": preview_text})`.
3. The human approves, and you resume with `Command(resume=make_record(digest, approved_by, quote))`.
4. The next node calls `mail_send(digest, confirm=True, approval=<that record>)`.

LangGraph gives you the pause. This toolkit makes the pause binding: the resumed approval only works for the exact package that was shown.

**CrewAI and other role-based crews.** Map crew roles onto `Role.FINDER`, `Role.WORKER` and `Role.SYSTEM`, and give each crew member an `Agent` identity. Claim-before-work and one sender per channel then hold across crews and across vendors, because they live in files, not in one framework's memory.

**HTML tooling.** If your templates use `<style>` blocks, run a CSS inliner such as [premailer](https://github.com/peterbe/premailer) inside your builder. The linter's paragraph-margin check then confirms the inlining worked.

**Real mailboxes.** Implement `health`, `save_draft`, `load_draft` and `send` over IMAP/SMTP, a provider API, or a desktop mail client add-on. `load_draft` must return what the client would actually send, because the drift check depends on it.

## Prior art and the gap

There are many open-source email MCP servers. They tend to fall into three groups:

- **Direct send.** A `send_email` tool that sends immediately, often alongside draft tools. Examples include [jdickey1/imap-email-mcp](https://github.com/jdickey1/imap-email-mcp), [codefuturist/email-mcp](https://github.com/codefuturist/email-mcp) and [boutquin/mcp-server-email](https://pkg.go.dev/github.com/boutquin/mcp-server-email).
- **Drafts only.** The agent writes to Drafts and a human sends, as in [ni-c/imap-mcp](https://github.com/ni-c/imap-mcp). This is safe, but it doesn't scale.
- **Approval-gated.** The message is validated, frozen and sent after a client dialog or outbox approval. [carstenkiefer/imap-mcp](https://github.com/carstenkiefer/imap-mcp) is the closest prior art.

Descriptions above are from each project's README at the time of writing.

What none of those cover, and this toolkit adds:

1. **Approval bound to a content hash.** The approval is tied to the exact sender, recipients, subject and HTML, and the draft is re-hashed from the mail client right before sending, so edits made in the client are caught.
2. **A shared sent ledger checked at send time,** so two agents, two drafts or two vendors can't contact the same person.
3. **Do-not-contact, recipient screening and forbidden-Bcc policy** in reviewable plain files, enforced before the send and re-checked after it.
4. **A post-send auditor** that checks the server's Sent copy, not the agent's intention.
5. **Multi-agent coordination primitives** (claim-before-work, one sender per channel, safe stale-claim release) that agent frameworks leave to you.
