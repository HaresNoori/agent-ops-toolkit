# agent-ops-toolkit

**AI operations guardrails for mining and resources teams.** You can let AI agents run business development outreach and back-office operations without the duplicate emails, unsafe sends and agent collisions that usually come with it.

Mining is a small industry with long memories. A junior's CFO who gets the same pitch twice from two of your agents, or an investor who asked not to be contacted and hears from you anyway, is a reputational cost you can't take back. This toolkit makes those failures structurally impossible rather than merely unlikely.

It is the generic, open-source form of a design I run in production with a multi-vendor agent team. The code is written fresh, has no dependencies beyond the Python standard library, and runs offline against a mock mailbox. All examples are fictional.

*Author: Hares Noori. Contact: hares.noori777@gmail.com*

---

## The problems it solves

| Failure you have seen (or will) | What stops it here |
|---|---|
| Two agents email the same prospect, or one agent emails them twice | A **sent ledger** checked when drafting *and again at send time*, **claim-before-work** on every lead, and **one accountable sender per channel** |
| An agent emails someone who asked not to be contacted | A **do-not-contact list** (domain, subdomain and address) enforced by the pre-send guard *and* re-checked by the post-send auditor |
| A message goes out that the human never actually approved | The approval is bound to the **SHA-256 of the exact package** (sender, recipients, subject, HTML). Change one character, add a Cc, or edit the draft in the mail client, and the send is refused |
| "Approved" drafts get sent twice after a retry | **Single-use digests.** A refused attempt (wrong mode, drift) keeps the digest; a successful one consumes it *before* the send call |
| Emails that look broken in Outlook: collapsed paragraphs, hard wraps, double sign-offs | A **deterministic HTML builder** plus a **format linter**. The guard rebuilds the HTML and byte-compares, so hand-pasted bodies are rejected |
| Agents with mail access doing more than they should | A **mode flag** (`read_only` < `drafts` < `full`) re-read on every call, plus a **sender allowlist** |
| A safety file goes missing and everything quietly passes | **Fail closed.** A missing or malformed DNC list, screening register, allowlist or ledger blocks the send |
| An agent approves its own action, or a tool changes after approval | **Out-of-band, HMAC-signed approvals**: the agent-facing tools take a digest only. The **MCP gateway** hashes each upstream tool's definition into the digest and refuses if it changes before execution |
| An MCP server's destructive tool is labelled read-only | **Default deny**: every upstream tool is gated unless the operator lists it as pass-through; upstream hints are not trusted |
| Nobody knows what actually left the building | A **post-send auditor** re-checks the server's Sent copy (format, DNC, Bcc, attachment hashes, tracking-pixel images), plus append-only journals for every attempt |

## Architecture

```mermaid
flowchart LR
  subgraph Agents
    F[Finder agent<br/>append-only] -->|add lead| IN[(Lead inbox)]
    W1[Worker agent A] -->|claim O_EXCL| IN
    W2[Worker agent B] -.->|claim lost| IN
    S[System agent] -->|assign one sender per channel<br/>reconcile stale claims| REG[(Channel registry)]
  end
  W1 -->|mail_create_draft| BR
  subgraph BR[MCP mail bridge]
    B[builder] --> L[lint] --> G[pre-send guard]
  end
  G -->|digest| H{{Human approves<br/>exact copy + digest}}
  H -->|approval record| SEND[mail_send<br/>mode=full, confirm, digest,<br/>drift check, send-time guard]
  SEND --> MB[(Mail backend<br/>mock or real)]
  SEND --> LED[(Sent ledger)]
  LED -.->|dedup| G
  MB --> AUD[post-send auditor] --> AL[(audit + alerts)]
  POL[(Policy: DNC, allowlist,<br/>screening, Bcc, attachments)] -.-> G & AUD
```

```
finder ──add──▶ lead inbox ◀──claim── worker ──draft──▶ [build → lint → guard] ──digest──▶ human
                                                                                  │
                     sent ledger ◀── record ── mail_send(digest, confirm, approval) ◀┘
                          │                         │  mode=full · allowlist · single-use
                          └──── dedup ──▶ guard     │  drift check · send-time guard
                                                    ▼
                                            mailbox (Sent) ──▶ post-send auditor ──▶ alerts
```

## Beyond email: gate any agent action

The same pattern works for any side-effecting tool, not only mail.

- **`agentops/gate`**: a generic approval gate. `propose` → human `approve` (signed, out of band) → `consume` exactly once. It also covers expiry, final rejection and an append-only journal.
- **MCP gateway** (`agentops/adapters/mcp_gateway.py`): put *any* stdio MCP server behind the gate. Pass-through tools run, gated tools return a digest, and `gate_execute(digest)` runs an approved call once. Stdlib only.
- **LangGraph adapter** (`agentops/adapters/langgraph_gate.py`): propose, then `interrupt()` for human review, then execute, with the resume value bound to the digest shown. Tested against LangGraph 1.2.24.
- **[THREAT_MODEL.md](THREAT_MODEL.md)**: the assets, trust assumptions, 15 threats each mapped to code and tests, and residual risks stated plainly.

```bash
python examples/gateway_demo.py          # propose, refuse, approve, rug-pull refused, execute once
python examples/langgraph_example.py     # needs: pip install langgraph
python -m agentops.gate.cli --root GATE --key-file KEY list    # the human approver's side
```

## What's in the box

```
agentops/
  ledger.py            append-only sent ledger (fails closed on corruption)
  fixtures.py          fake-but-labelled demo environment (reserved example domains only)
  mail/
    builder.py         deterministic plain-text → HTML email builder (Outlook-safe)
    template.html      the single email template
    lint.py            format linter for HTML drafts and raw sent messages
    policy.py          DNC list, sender allowlist, screening register, Bcc and attachment rules
    approval.py        approval records bound to the package digest
    guard.py           pre-send guard: PASS / NEEDS_APPROVAL / FAIL
    auditor.py         incremental post-send auditor with alerts
  bridge/
    server.py          MCP server (JSON-RPC over stdio): mail_status, mail_create_draft, mail_send
    sdk_server.py      optional: the same bridge served through the official MCP Python SDK
    backend.py         mock mail backend (drafts + Sent folder as .eml)
  gate/
    store.py           generic approval gate: propose / approve (HMAC, out of band) / consume once
    cli.py             the approver's command line (list, show, approve with retyped digest prefix, reject)
  adapters/
    mcp_gateway.py     approval-gated proxy in front of any stdio MCP server
    langgraph_gate.py  LangGraph propose -> interrupt review -> execute nodes
  coord/
    roles.py           finder / worker / system role split
    inbox.py           lead inbox: intake dedup, atomic claims, owner-only status, safe stale release
    channels.py        one sender per channel
    a2a.py             lead status exposed as Agent2Agent (A2A) task states
demo/run_demo.py       end-to-end mail walkthrough: happy path plus every refusal
examples/              gateway demo, toy upstream MCP server, LangGraph example
THREAT_MODEL.md        threats, mitigations (code + test for each), residual risks
docs/INTEGRATIONS.md   what it builds on (MCP, A2A), how it plugs into LangGraph/CrewAI, prior art and the gap
tests/                 107 unit and integration tests (5 need optional LangGraph or the MCP SDK and skip without them)
```

## Run it

Requires Python 3.10+. No dependencies. LangGraph and the MCP SDK are optional.

```bash
python demo/run_demo.py
```

```bash
python -m unittest discover -s tests -t .
```

The demo writes only to a temporary directory. It runs a finder, two racing workers and a system agent through the full flow, then prints each step as `OK` or `REFUSED`, with the reason:

```
2. Claim-before-work
  OK      two workers race for one lead -> exactly one wins (['worker-2'])
  REFUSED worker-1 tries to work the lead it lost
3. Guarded drafting (build -> lint -> guard)
  REFUSED draft to a do-not-contact domain
  REFUSED draft to someone already in the sent ledger
  ...
4. Digest-bound send
  REFUSED send while bridge is in 'drafts' mode (digest kept)
  REFUSED worker-2 (not the channel sender) sends
  OK      worker-1 sends the approved digest
  REFUSED replay the same digest
5. Drift and send-time dedup
  REFUSED draft edited in the client after approval
  REFUSED overlapping draft sent after lead A was contacted (send-time ledger check)
Summary: 23 checks, 0 unexpected; messages actually sent: 1
```

### Use the bridge from an MCP client

Point any MCP client that speaks stdio at the server:

```json
{ "command": "python", "args": ["-m", "agentops.bridge.server", "--home", "/path/to/bridge-home"],
  "env": { "PYTHONPATH": "/path/to/agent-ops-toolkit", "AGENTOPS_AGENT": "worker-1" } }
```

For production, turn on **gate mode**. Add `"approval_gate": {"root": "gate", "key_file": "secret/approver.key"}` to `config.json`, create the key with `python -m agentops.gate.cli --root GATE --key-file KEY init-key`, and keep it unreadable by the agent. `mail_send` then ignores any approval the caller passes and accepts only operator-signed approvals. Without it (legacy mode), the caller passes the approval record, which binds *what* was approved but not *who* approved it.

The bridge home holds `config.json` (mode, allowed senders, channel), `signature.json`, a `policy/` folder and the ledger. If it also holds `channels.json`, only the registered sender for the channel (matched against `AGENTOPS_AGENT`) can call `mail_send`. `agentops/fixtures.py` builds a complete example. To go live, replace `MockMailBackend` with an adapter for your mail client or provider. It needs four methods: `health`, `save_draft`, `load_draft` and `send`.

### Use the pieces on their own

```bash
python -m agentops.mail.builder body.txt out.html
python -m agentops.mail.lint --html out.html
python -m agentops.mail.guard --policy policy/ --ledger sent.jsonl --body body.txt --html out.html \
    --from ops@advisory.example.test --to partner@alpha.example.com --subject "Hello"
python -m agentops.mail.auditor --sent mailbox/sent --policy policy/ --state st.json --audit audit.jsonl --alerts alerts.jsonl
```

## How it fits with what already exists

There are many open-source email MCP servers. Most send directly, some only write drafts, and a few gate sending behind a client dialog. Agent frameworks such as LangGraph and CrewAI give you a human-in-the-loop pause, but not what the pause should bind to. This toolkit is the missing safety layer:

- an approval bound to a content hash;
- sent-ledger dedup that holds across agents and vendors, checked at send time;
- do-not-contact policy enforced before the send and audited after it;
- claim-before-work coordination.

It speaks MCP, can gate any existing MCP server through the gateway, plugs into LangGraph's interrupt/resume, can run on the official MCP Python SDK, and reports lead status as A2A task states. See [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) for the survey, credits and integration recipes.

## Where it applies in mining and resources

- **BD outreach to juniors, financiers and offtakers.** Triggers come from filings and news, agents qualify and draft, a principal approves the exact copy, and one agent sends.
- **Investor-relations and stakeholder mailings.** Recipient screening plus do-not-contact plus post-send audit give compliance an evidence trail.
- **Contractor and supplier coordination.** Several agents work one queue of RFQs or site requests, each item is claimed once, and every status change is owned.

## Design choices worth arguing about

- **Humans approve digests, not vibes.** "Looks good, send it" only counts against one package hash. This is what makes it safe to let an agent hold the send button.
- **Consume before send.** If the process dies mid-send, the digest is already spent, so a retry can never double-send. The cost is that an ambiguous failure needs a human to reconcile it, and that is deliberate.
- **One writer per channel instead of distributed locks.** With a single accountable sender, the check-then-send against the ledger can't race, and the audit trail has one owner.
- **Claims are files created with `O_EXCL`.** They are atomic across threads and processes, need no lock server, and are easy to inspect with `ls`.
- **Stale claims are never auto-reassigned if anything may have gone out.** A timeout is not evidence that nothing happened.
- **Everything is plain files.** Policy is text and CSV that non-engineers can review. Logs are JSONL you can grep.

## Working with me

I design and run multi-agent AI operations for mining and resources firms, and I build these guardrails into existing agent stacks: MCP servers, mail and CRM bridges, approval flows and audit trails. I take freelance and contract work, including forward-deployed and applied-AI engagements, and AI-ops retainers. See [CASE_STUDY.md](CASE_STUDY.md) for how this works for a resources-sector team.

**Hares Noori**, hares.noori777@gmail.com

## License

MIT. See [LICENSE](LICENSE). All names, addresses and organisations in the demo and tests are fictional and use reserved example domains.
