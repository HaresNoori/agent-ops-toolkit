# agent-ops-toolkit

**AI operations guardrails for mining and resources teams.** You can let AI agents run business development outreach and back-office operations without the duplicate emails, unsafe sends and agent collisions that usually come with it.

## 60-second quickstart

```bash
git clone https://github.com/HaresNoori/agent-ops-toolkit
cd agent-ops-toolkit
python demo/run_demo.py
```

Run the three lines one after another (this works in a POSIX shell and in Windows PowerShell 5.1; a single line joined with `&&` does not work in PowerShell 5.1). On some Linux and macOS hosts the command is `python3`. Needs Python 3.10 or newer. Nothing to install, no network, no real mailbox: the demo writes only to a temporary folder. It walks a mail workflow through every step and prints each as `OK` or `REFUSED`, with the reason. It should end with this line (the lines above vary a little, for example which of two racing workers wins):

```
Summary: 23 checks, 0 unexpected; messages actually sent: 1; bridge journal rows: 17
```

"0 unexpected" means every refusal the demo expects happened and exactly one message went out. If you would rather have a virtual environment set up for you, run `./install.sh` (Linux, macOS) or `powershell -ExecutionPolicy Bypass -File .\install.ps1` (Windows) from the repository folder: it creates `.venv` there, installs the package, runs the same demo and prints next steps. pip is its only network use, and it needs no administrator rights.

> **Limits, up front.** Read these before you judge it. The full list is in [THREAT_MODEL.md](THREAT_MODEL.md).
>
> - **The agent must run as a different OS user (or in a container)** from the gateway, the approver and the key. If it runs as the same user, it can read the approver key and the file-based controls can be bypassed (assumptions A1 and A2, risk R1). The demos run everything as one user in one process, so they show the logic, not the isolation.
> - **Approver judgement is not checked.** The toolkit proves what was approved and that it ran once. It does not tell the approver whether approving it was wise: a look-alike domain or a persuasive message can still be approved (R2, R3).
> - **Upstream behaviour is not checked.** A tool that keeps its description but changes what it does is not detected (R4).
> - **One host, local filesystem.** No multi-host deployment or distributed locking (A4).
> - **machine_guard is Windows-only** and reduces accidents on a shared PC. It is not a sandbox or a security boundary.

Mining is a small industry with long memories. A junior's CFO who gets the same pitch twice from two of your agents, or an investor who asked not to be contacted and hears from you anyway, is a reputational cost you can't take back. This toolkit makes each of those failures fail closed by construction: the unsafe send is refused, not merely discouraged. That holds under a few deployment assumptions, which [THREAT_MODEL.md](THREAT_MODEL.md) states up front along with what it does not protect against.

It is the generic, open-source form of a design I run in production with a multi-vendor agent team. The code is written fresh. It uses the Python standard library only; `psutil` is optional and is imported by one module, the Windows RAM governor. It runs offline against a mock mailbox, or against a real one over IMAP/SMTP. All examples are fictional.

*Author: Hares Noori. Contact: hares.noori777@gmail.com*

---

## The problems it solves

| Failure you have seen (or will) | What stops it here |
|---|---|
| Two agents email the same prospect, or one agent emails them twice | A **sent ledger** checked when drafting *and again at send time*, **claim-before-work** on every lead, and **one accountable sender per channel** |
| An agent emails someone who asked not to be contacted | A **do-not-contact list** (domain, subdomain and address) enforced by the pre-send guard *and* re-checked by the post-send auditor |
| A message goes out that the human never actually approved | The approval is bound to the **SHA-256 of the exact package** (sender, recipients, subject, HTML). Change one character, add a Cc, or edit the draft in the mail client, and the send is refused. In **gate mode** only an operator-signed approval counts; in legacy mode the caller supplies the record, which binds *what* was approved but not *who* (THREAT_MODEL T1) |
| "Approved" drafts get sent twice after a retry | **Single-use digests.** A refused attempt (wrong mode, drift) keeps the digest; a successful one consumes it *before* the send call. The contact is written to the ledger as `pending` before the digest is consumed, so a crash at any later point still blocks a re-send. If the outcome is unknown (connection dropped mid-transfer), the row stays as contact; a human reconciles |
| Emails that look broken in Outlook: collapsed paragraphs, hard wraps, double sign-offs | A **deterministic HTML builder** plus a **format linter**. The guard rebuilds the HTML and byte-compares, so hand-pasted bodies are rejected |
| Agents with mail access doing more than they should | A **mode flag** (`read_only` < `drafts` < `full`) re-read on every call, plus a **sender allowlist** |
| A safety file goes missing and everything quietly passes | **Fail closed.** A missing or malformed DNC list, screening register, allowlist or ledger blocks the send |
| An agent approves its own action, or a tool changes after approval | **Out-of-band, HMAC-signed approvals** (the approval gate, the MCP gateway and the mail bridge in gate mode): the agent-facing tools take a digest only. The **MCP gateway** hashes each upstream tool's definition into the digest and refuses if it changes before execution |
| An MCP server's destructive tool is labelled read-only | **Default deny**: every upstream tool is gated unless the operator lists it as pass-through; upstream hints are not trusted |
| Nobody knows what actually left the building | A **post-send auditor** re-checks the server's Sent copy (format, DNC, Bcc, attachment hashes, tracking-pixel images), plus append-only journals for every attempt |

## Before you deploy

The guarantees assume the agent cannot write to the bridge home, gate, policy files or ledger, and cannot read the approver key. Run agents as a separate OS user or in a container and give them only the MCP connection. These and the other assumptions are in [THREAT_MODEL.md section 2](THREAT_MODEL.md#2-trust-assumptions-read-these-first), and the residual risks are in section 5.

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
- **[THREAT_MODEL.md](THREAT_MODEL.md)**: the assets, trust assumptions, 18 threats each mapped to code and tests, and residual risks stated plainly.

```bash
python examples/gateway_demo.py          # propose, refuse, approve, rug-pull refused, execute once
python examples/langgraph_example.py     # needs: pip install langgraph
python -m agentops.gate.cli --root GATE --key-file KEY list    # the human approver's side
```

## Keep the agents' PC running (machine_guard)

A resources team often runs its AI agents on one office PC, next to a geospatial export, a block-model script or a long Python job. Agents start processes freely, so that PC can run out of memory, sit at full CPU or fill its disk. These four Windows tools are for that.

- **RAM floor governor** (`ram_governor`): keeps a set share of RAM free by trimming, then demoting, then closing only the apps your config marks closeable.
- **Heavy-job wrapper** (`guarded_run`): runs one heavy job at a time under a CPU cap, a runtime budget, and log and disk limits.
- **Runaway watchdog** (`runaway_watchdog`): alerts on stuck-looking Python REPLs and very large growing logs; it stops nothing.
- **Stdin-heredoc blocker** (`block_python_stdin`): a pre-tool hook that refuses `python -` heredocs, bulk Python kills and unwrapped heavy jobs.

`psutil` is optional and only the RAM governor needs it (`pip install psutil`, or `pip install ".[machine_guard]"` from a checkout). The tests also need `pytest` (`pip install ".[test]"`):

```bash
python -B -m pytest tests/machine_guard -q
```

Read [docs/MACHINE_GUARD.md](docs/MACHINE_GUARD.md) before relying on it: it covers setup, limits and what is untested.

## Triage an exported inbox (triage)

`agentops/triage` reads a folder of `.eml` files, an `.mbox` file or a JSON file and writes a Markdown table that marks each message ACTIONABLE or NOISE, with the rule that decided it. For actionable messages it also gives an owner, the sentence that carries the request (quoted, not rewritten) and a deadline resolved against the message date, with the original phrase kept. A date such as `03/04` is flagged as ambiguous, not guessed.

It is offline and rule-based: no model, no network, standard library only. It opens input read-only and never sends, moves, deletes or marks a message. Two runs on the same input give byte-identical output. Message text is treated as data, and output files are confined to the one folder you name.

```sh
python3 -B -m agentops.triage --input examples/triage/inbox --rules examples/triage/rules.json
```

```powershell
python -B -m agentops.triage --input examples\triage\inbox --rules examples\triage\rules.json
```

The sample is a small accounting practice's inbox with invented people on example.com and example.org. [docs/TRIAGE.md](docs/TRIAGE.md) shows its real output, the rules file, the JSON input shape, and the exact rule order.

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
    imap_smtp.py       real mailbox backend: drafts in the IMAP Drafts folder, send over SMTP, copy to Sent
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
  machine_guard/       Windows only: RAM floor governor, heavy-job wrapper, runaway watchdog, pre-tool hook
  triage/              offline inbox triage: .eml folder, .mbox or JSON in; rule-based ACTIONABLE/NOISE table out
demo/run_demo.py       end-to-end mail walkthrough: happy path plus every refusal
examples/              gateway demo, practice-desk worked example, toy upstream MCP server, LangGraph example, machine_guard configs, triage sample inbox and rules
THREAT_MODEL.md        threats, mitigations (code + test for each), residual risks
docs/WORKED_EXAMPLE_SME.md  worked example for a small service business, with its limits
docs/TRIAGE.md         inbox triage: sample run, rules file, JSON input
docs/INTEGRATIONS.md   what it builds on (MCP, A2A), how it plugs into LangGraph/CrewAI, prior art and the gap
tests/                 unit and integration tests (a few need optional LangGraph or the MCP SDK and skip without them)
  machine_guard/       pytest suite for machine_guard; the Windows-only tests skip elsewhere
pyproject.toml         packaging; version is read from agentops/__init__.py
install.sh, install.ps1  create .venv here, install, run the demo (pip is the only network use)
.github/workflows/ci.yml   test matrix, Windows job and wheel check
```

## Run it

Requires Python 3.10+. Standard library only; `psutil` is optional (RAM governor only), as are LangGraph and the MCP SDK.

```bash
python demo/run_demo.py
```

```bash
python -m unittest discover -s tests -t .
```

The machine_guard tests use pytest, so the whole suite in one go is `pip install ".[test]"` and then `python -m pytest tests -q`.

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
Summary: 23 checks, 0 unexpected; messages actually sent: 1; bridge journal rows: 17
```

### Use the bridge from an MCP client

Point any MCP client that speaks stdio at the server:

```json
{ "command": "python", "args": ["-m", "agentops.bridge.server", "--home", "/path/to/bridge-home"],
  "env": { "PYTHONPATH": "/path/to/agent-ops-toolkit", "AGENTOPS_AGENT": "worker-1" } }
```

For production, turn on **gate mode**. Add `"approval_gate": {"root": "gate", "key_file": "secret/approver.key"}` to `config.json`, create the key with `python -m agentops.gate.cli --root GATE --key-file KEY init-key`, and keep it unreadable by the agent. `mail_send` then ignores any approval the caller passes and accepts only operator-signed approvals. Without it (legacy mode), the caller passes the approval record, which binds *what* was approved but not *who* approved it.

The bridge home holds `config.json` (mode, allowed senders, channel), `signature.json`, a `policy/` folder and the ledger. If it also holds `channels.json`, only the registered sender for the channel (matched against `AGENTOPS_AGENT`) can call `mail_send`. `agentops/fixtures.py` builds a complete example. Create the ledger once with `python -m agentops.ledger init <home>/ledger.jsonl`: a missing ledger blocks every send rather than reading as "nobody contacted yet".

### Connect a real mailbox (IMAP/SMTP)

Add a `backend` block to `config.json`:

```json
"backend": {"type": "imap_smtp", "imap_host": "mail.example.com", "smtp_host": "mail.example.com",
            "username": "ops@example.com", "password_env": "AGENTOPS_MAIL_PASSWORD", "security": "ssl"}
```

- The password is read from the named environment variable when it is needed. It is never stored in config, logged or returned.
- TLS is the default (`ssl`, or `starttls`). Plaintext is refused unless the host is loopback and `allow_insecure_loopback` is set, which exists only for local test servers.
- Drafts sit in the mailbox's Drafts folder, so a human can read them in any mail client. Edits made there after approval are caught by the drift check, and again by a second comparison inside `send`.
- `send` rebuilds the message from the verified fields only (anything else added in a mail client, including a plain-text edit, is dropped), delivers to To, Cc and Bcc with no Bcc header on the wire, then attempts to file the full copy in Sent and delete the draft; if either step fails the send result carries a warning. Point the post-send auditor at an export of the Sent folder, or call `agentops.mail.auditor.audit_message` on the fetched bytes.
- The tests run this backend against small IMAP and SMTP servers on 127.0.0.1 (`tests/fake_mail_servers.py`). No real account is used.

Any other backend needs the same four methods: `health`, `save_draft`, `load_draft` and `send`.

### Use the pieces on their own

```bash
python -m agentops.mail.builder body.txt out.html
python -m agentops.mail.lint --html out.html
python -m agentops.mail.guard --policy policy/ --ledger sent.jsonl --body body.txt --html out.html \
    --from ops@advisory.example.test --to partner@alpha.example.com --subject "Hello"
python -m agentops.mail.auditor --sent mailbox/sent --policy policy/ --state st.json --audit audit.jsonl --alerts alerts.jsonl
```

## Install and CI

```bash
pip install .                      # standard library only; adds the agentops-gate, agentops-bridge, agentops-gateway and agentops-triage commands
pip install ".[machine_guard]"     # optional: psutil, for the RAM governor
pip install ".[test]"              # optional: pytest
```

The version is written once, in `agentops/__init__.py`; `pyproject.toml` reads it from there.

GitHub Actions (`.github/workflows/ci.yml`) is set up to run on every push to `main` and every pull request:

- on Ubuntu, for Python 3.10, 3.11, 3.12, 3.13 and 3.14: the whole suite with pytest (including `tests/machine_guard`; its Windows-only tests are skipped on Linux), then `unittest` discovery, then both demos;
- on Windows, for Python 3.14: the same, with `psutil` installed, so the Windows-only machine_guard tests run there;
- a separate job that builds the wheel, installs it, and checks that the email template is inside it.

Python 3.10 is the declared minimum; it is past its upstream end of life and is kept in the matrix so that the stated minimum is tested. What CI does not show: the Windows-only machine_guard tests use mocked process and API calls for the parts that would be destructive (see [docs/MACHINE_GUARD.md](docs/MACHINE_GUARD.md)), and nothing in CI runs against a real mailbox or a two-user deployment.

## How it fits with what already exists

There are many open-source email MCP servers. Most send directly, some only write drafts, and a few gate sending behind a client dialog. Agent frameworks such as LangGraph and CrewAI give you a human-in-the-loop pause, but not what the pause should bind to. This toolkit is the missing safety layer:

- an approval bound to a content hash;
- sent-ledger dedup that holds across agents and vendors, checked at send time;
- do-not-contact policy enforced before the send and audited after it;
- claim-before-work coordination.

It speaks MCP, can gate any existing MCP server through the gateway, plugs into LangGraph's interrupt/resume, can run on the official MCP Python SDK, and reports lead status as A2A task states. See [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md) for the survey, credits and integration recipes.

## Worked example for a small service business

[docs/WORKED_EXAMPLE_SME.md](docs/WORKED_EXAMPLE_SME.md) walks through an AI agent on a small accounting practice's work queue: reads run freely, every change needs the practice manager's approval of the exact request, a retry cannot run twice, and one edited field voids the approval. It runs offline with `python examples/practice_desk_demo.py`. The document says plainly that the demo's gateway and approver share one key file in one process, what a real deployment must do differently, and what the example does not prove. It also gives the steps for pointing the gateway at your own MCP server; those steps are tested.

## Where it applies in mining and resources

- **BD outreach to juniors, financiers and offtakers.** Triggers come from filings and news, agents qualify and draft, a principal approves the exact copy, and one agent sends.
- **Investor-relations and stakeholder mailings.** Recipient screening plus do-not-contact plus post-send audit give compliance an evidence trail.
- **Contractor and supplier coordination.** Several agents work one queue of RFQs or site requests, each item is claimed once, and every status change is owned.

## Design choices worth arguing about

- **Humans approve digests, not vibes.** "Looks good, send it" only counts against one package hash. With gate mode on, that approval can only come from the operator's side, which is what makes it safe to let an agent hold the send button.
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
