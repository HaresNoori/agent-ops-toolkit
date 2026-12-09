# Threat model: approval-gated agent workflows

This document covers the toolkit's approval gate (`agentops/gate`), the MCP gateway (`agentops/adapters/mcp_gateway.py`), the LangGraph adapter (`agentops/adapters/langgraph_gate.py`), the MCP mail bridge (`agentops/bridge`) and the coordination layer (`agentops/coord`). It says what the toolkit defends against, how, where in the code, and which test proves it. It also says plainly what it does not defend against.

Version 0.3 (draft), November 2026. Corrections are welcome as issues.

## 1. What is being protected

| Asset | Why it matters |
|---|---|
| **The approver's intent.** "Yes, do *this*" | An action that runs without a human's yes, or after a yes given to something else, is the core failure |
| **Irreversible side effects.** Sent email, created tickets, changed records | They can't be recalled, so prevention has to happen before execution |
| **Contact policy.** Do-not-contact list, screening, one contact per person | Breaching it costs reputation and can break the law (unsolicited marketing rules) |
| **The audit trail.** Journals, ledger, gate records | Without it nobody can reconstruct what happened or reconcile an ambiguous failure |

## 2. Trust assumptions (read these first)

The guarantees below hold only if these are true. Each is a deployment duty, not something the code can enforce by itself.

- **A1. The agent can't write to the gate root, the bridge home, policy files, the ledger or claims.** All of these are plain files. An agent with a shell or file-write access to them can change its mode, delete a DNC line or remove a used marker. Run agents as a separate OS user or in a container, and give them only the MCP connection.
- **A2. The agent can't read the approver key.** Approvals are HMAC-signed. Anyone who can read the key can forge approvals. The gateway process needs the key to *verify*, so it must run outside the agent's sandbox.
- **A3. The approval path is separate from the agent.** The human approves through `python -m agentops.gate.cli` or a review UI that calls `ApprovalGate.approve`. No MCP tool or model output reaches that function. In LangGraph, the resume value comes from the application, and a model can't issue `Command(resume=...)`.
- **A4. One host, local filesystem.** Atomic claims rely on `O_CREAT|O_EXCL` and `os.replace` on a local filesystem. Network filesystems with weak exclusive-create semantics are out of scope.
- **A5. The human reads what they approve.** The toolkit makes the approved thing exact. It can't make the human careful (see residual risk R2).

## 3. Who might cause harm

| Actor | Example |
|---|---|
| **Confused agent** | It retries a send after a timeout, drafts to the wrong person, or re-uses an old digest |
| **Manipulated agent** | A prompt injection in an inbound email or web page tells it to send data out, approve itself, or call a destructive tool |
| **Competing agents** | Two workers, or two vendors' agents, pick up the same lead and both contact the person |
| **Malicious or compromised upstream MCP server** | It mislabels a destructive tool as read-only, or changes a tool's description after it was approved |
| **Operator mistake** | A policy file is deleted, a mode is left at `full`, or a typo in config |

## 4. Threats and mitigations

Each row names the enforcing code and at least one test. Test names are `file::Class::test`.

| # | Threat | Mitigation | Code | Tests |
|---|---|---|---|---|
| **T1** | **Agent approves its own action.** It writes or passes an approval record for a digest it holds | The agent-facing surface takes a digest only. Approvals are HMAC-signed records written only by the operator path. A forged, altered or wrong-key record is refused. In gate mode the mail bridge ignores any approval the caller passes. (In **legacy mode** the mail bridge accepts a caller-supplied record, which binds *what* but not *who*. Use gate mode when the agent isn't fully trusted.) | `gate/store.py: ApprovalGate.verified_approval, approve`; `adapters/mcp_gateway.py: McpGateway.list_tools, _execute`; `bridge/server.py: MailBridge.gate, mail_send` | `test_gate::GateCore::test_forged_approval_file_refused`, `::test_approval_signed_with_another_key_refused`, `::test_altered_approval_refused`; `test_mcp_gateway::Gateway::test_agent_cannot_pass_an_approval`; `test_bridge_gate_mode::GateMode::test_self_written_approval_is_ignored` |
| **T2** | **Approval reused for a different action.** A yes for one message or call is applied to another | The digest is SHA-256 over canonical JSON of the whole package: tool, arguments, upstream identity and tool-definition hash, or for mail the sender, recipients, subject and HTML hash. Approvals name their digest. A copied approval is refused | `gate/store.py: action_package, action_digest, verified_approval`; `mail/approval.py: package, verify` | `test_gate::GateCore::test_digest_binds_tool_args_upstream_and_definition`, `::test_approval_copied_to_other_digest_refused`; `test_mcp_gateway::Gateway::test_different_arguments_need_a_new_approval`, `::test_digest_from_another_upstream_refused`; `test_bridge::Bridge::test_send_needs_matching_approval` |
| **T3** | **Replay or double execution.** A retry, a crash-and-restart, or two consumers run one approved action twice | Single use: the gate claims `used/<digest>` with `O_EXCL` *before* the side effect, and the mail bridge moves the pending record before `send`. A crash after the claim can't cause a second run. Re-proposing an already-executed identical action is refused | `gate/store.py: consume, propose_package`; `bridge/server.py: mail_send` | `test_gate::GateCore::test_happy_path_then_replay_refused`, `::test_concurrent_consumers_execute_once`, `::test_identical_action_cannot_be_reproposed_after_use`; `test_mcp_gateway::Gateway::test_approved_executes_exactly_once`; `test_langgraph_adapter::AdapterLogic::test_execute_node_rerun_does_not_double_execute`; `test_bridge::Bridge::test_digest_is_single_use` |
| **T4** | **Content changes after approval.** The draft is edited in the mail client, or the pending record is tampered with | Mail: the draft is reloaded from the backend and re-hashed just before sending. Gate: the pending package must hash to its digest. Both refusals keep the digest | `bridge/server.py: mail_send`; `gate/store.py: consume` | `test_bridge::Bridge::test_drift_after_review_refused`; `test_bridge_gate_mode::GateMode::test_drift_refusal_keeps_gate_approval`; `test_gate::GateCore::test_tampered_pending_package_refused` |
| **T5** | **Tool "rug pull."** An upstream MCP server changes what a tool does or says after the human approved a call to it | The tool definition (name, title, description, input schema, annotations) is hashed into the digest at proposal time. Before executing, the gateway re-reads the upstream tool list and refuses on any change. The digest is kept so a human can decide | `adapters/mcp_gateway.py: McpGateway._definition, _execute` | `test_mcp_gateway::Gateway::test_tool_redefined_after_approval_refused_and_digest_kept` |
| **T6** | **Mislabelled destructive tool.** The upstream server marks a side-effecting tool `readOnlyHint: true` | Default deny: every tool is gated unless the operator lists it in `pass_through`. Upstream annotations are never trusted. `deny` tools are hidden and refused, and the deny list is re-checked at execute time, so denying a tool also blocks digests that were already approved | `adapters/mcp_gateway.py: McpGateway.is_gated, list_tools, call_tool` | `test_mcp_gateway::Gateway::test_readonly_hint_from_upstream_is_not_trusted`, `::test_denied_and_unknown_tools_refused`, `::test_tool_list_marks_gated_hides_denied_adds_gate_tools`, `::test_tool_denied_after_approval_is_refused_and_digest_kept` |
| **T7** | **Stale approval.** A yes given days ago is used after circumstances changed | Approvals expire after `ttl_seconds` (default 24 h). A rejection is final and can't be flipped into an approval | `gate/store.py: verified_approval, reject` | `test_gate::GateCore::test_expired_approval_refused`, `::test_rejection_is_final` |
| **T8** | **Approval detached from the shown item (LangGraph).** A resume value meant for another thread, or a bare `True`, approves this one | The resume value must echo the digest that was shown. A side-effect-free review node means the re-run on resume can't repeat work. Propose, review and execute are separate nodes | `adapters/langgraph_gate.py: gated_action_nodes` | `test_langgraph_adapter::AdapterLogic::test_resume_for_a_different_digest_refused`, `::test_bare_true_resume_refused`; `::RealLangGraph::test_interrupt_resume_approve` (asserts propose ran once), `::test_resume_with_wrong_digest_raises` |
| **T9** | **Duplicate contact across agents.** Two agents, two drafts or two vendors contact the same person | A sent ledger covering To, Cc and Bcc, checked at draft time *and* at send time. Claim-before-work on each lead via `O_EXCL`. One registered sender per channel | `ledger.py: SentLedger`; `mail/guard.py: check`; `coord/inbox.py: LeadInbox.claim`; `coord/channels.py: ChannelRegistry` | `test_bridge::Bridge::test_send_time_ledger_dedup`, `::test_send_records_bcc_and_blocks_recontact`, `::test_one_sender_per_channel`; `test_mail_pipeline::Guard::test_bcc_recipient_is_deduped_both_ways`; `test_coord::Coordination::test_thread_race_has_one_winner`, `::test_process_race_has_one_winner` |
| **T10** | **Contacting someone who opted out, or the wrong audience** | Do-not-contact (address, domain, subdomain) and a screening register, enforced by the pre-send guard, re-run at send time, and re-checked on the Sent copy by the post-send auditor | `mail/policy.py`; `mail/guard.py: check`; `mail/auditor.py: audit_message` | `test_bridge::Bridge::test_send_time_dnc_update`; `test_mail_pipeline::Guard::test_recipient_rules`; `test_mail_pipeline::Auditor::test_flags` |
| **T11** | **Missing or corrupt safety files pass silently** | Fail closed: a missing or malformed policy file, ledger, approver key or gate record refuses the action. An unknown bridge mode falls back to `read_only` | `mail/policy.py: load_policy`; `ledger.py: SentLedger.entries`; `gate/store.py: _sign`; `bridge/server.py: config, gate` | `test_gate::GateCore::test_no_key_fails_closed`; `test_bridge_gate_mode::GateMode::test_missing_key_fails_closed`; `test_bridge::Bridge::test_unknown_mode_fails_safe`; `test_mail_pipeline::Guard::test_fails_closed_on_missing_policy_file`, `::test_fails_closed_on_malformed_screening`, `::test_fails_closed_on_corrupt_ledger`, `::test_fails_closed_on_missing_ledger`, `::test_unknown_ledger_status_fails_closed` |
| **T12** | **Path traversal through a digest argument** | A digest must match `^[0-9a-f]{64}$` before it is used in any path | `gate/store.py: ApprovalGate._p`; `bridge/server.py: mail_send` | `test_gate::GateCore::test_malformed_digest_refused`; `test_bridge::Bridge::test_send_needs_confirm_and_valid_digest` |
| **T13** | **Approver fatigue: approving without looking** | The CLI makes the approver retype the first 8 characters of the digest from the `show` output. An approval needs a name and the approver's own words | `gate/cli.py: main`; `gate/store.py: approve` | `test_gate::GateCli::test_cli_requires_retyped_digest_prefix`; `test_gate::GateCore::test_approval_needs_name_and_words` |
| **T14** | **Ambiguous failure after the claim.** The upstream call errors or times out after the digest was consumed | Not retried automatically. The digest stays used, and the failure is journalled (`execution_failed`) for a human to reconcile. This is deliberate: a timeout isn't evidence that nothing happened | `gate/store.py: record_outcome`; `adapters/mcp_gateway.py: _execute`; `adapters/langgraph_gate.py: execute` | `test_langgraph_adapter::AdapterLogic::test_executor_failure_is_journalled_and_digest_stays_used` |
| **T15** | **Malformed input or state crashes the gateway** (a `NaN` argument, a corrupt pending file, a foreign package in a shared gate root), which takes oversight down with it | Every tool call is wrapped: unexpected errors come back as `isError` results, and the gateway keeps serving. Canonical JSON refuses `NaN` and `Infinity` | `adapters/mcp_gateway.py: McpGateway.call_tool, _execute`; `gate/store.py: canonical_json` | `test_mcp_gateway::Gateway::test_nan_argument_refused_without_crashing`, `::test_corrupt_pending_record_refused_without_crashing`, `::test_foreign_package_in_shared_gate_root_refused` |
| **T16** | **Mail credentials exposed in transit or at rest** | The IMAP/SMTP backend defaults to TLS. Plaintext is refused unless both hosts are loopback *and* the operator opts in (test servers only). The password is read from a named environment variable at use time; it is never written to config, logs, errors or tool results | `bridge/imap_smtp.py: ImapSmtpBackend.__init__, _password, _imap, _smtp` | `test_imap_smtp::TransportPolicy::test_plaintext_refused_off_loopback`, `::test_plaintext_needs_explicit_opt_in_even_on_loopback`, `::test_tls_is_the_default`, `::test_tls_modes_refuse_a_server_without_tls`; `test_imap_smtp::Backend::test_wrong_password_fails_without_leaking_it`, `::test_missing_password_fails_closed` |
| **T17** | **Draft edited between the drift check and the send** (a human or another client changes it in the Drafts folder in that window) | `send` receives the draft the bridge just verified and refuses unless the message it fetches to transmit is identical on the checked fields (sender, recipients, subject, HTML). The message transmitted is then rebuilt from those verified fields alone, so headers, attachments or a Message-ID added in a mail client are never sent. A draft id must match exactly one message | `bridge/imap_smtp.py: ImapSmtpBackend.send, _find, _compose`; `bridge/backend.py: MockMailBackend.send`; `bridge/server.py: mail_send` | `test_imap_smtp::Backend::test_edit_between_check_and_send_refused`, `::test_headers_and_parts_added_in_client_are_not_transmitted`, `::test_unknown_or_duplicate_draft_id_refused`; `test_imap_smtp::BridgeOverImap::test_edit_in_mail_client_after_approval_is_refused` |
| **T18** | **Unknown send outcome invites a duplicate** (the SMTP connection drops during transfer, or only some recipients are accepted) | The backend classifies failures: certainly-not-sent (login failed, envelope refused) versus maybe-sent. Before the digest is consumed the bridge writes a `pending` ledger row, so a crash mid-send still counts as contact. On maybe-sent it appends an `unconfirmed` row; on certainly-not-sent a `not_sent` row, which clears the contact; so dedup blocks every agent from re-sending, and a human reconciles. Failures after delivery (copy to Sent, draft clean-up) are returned as `warnings` in the send result and the journal, never raised; a draft that cannot be read counts as not sent | `bridge/imap_smtp.py: MailBackendError, send`; `bridge/server.py: mail_send` | `test_imap_smtp::BridgeOverImap::test_unknown_send_outcome_is_recorded_as_contacted`, `test_bridge::Bridge::test_crash_during_transport_leaves_a_blocking_write_ahead_row`, `test_mail_pipeline::Guard::test_pending_counts_as_contact_and_not_sent_clears_it`, `::test_failure_before_send_is_not_recorded`, `::test_mailbox_unreachable_at_send_keeps_the_digest`, `::test_tidy_up_warnings_reach_the_caller`; `test_imap_smtp::Backend::test_partial_refusal_is_flagged_as_maybe_sent`, `::test_all_recipients_refused_means_not_sent`, `::test_tidy_up_failure_after_send_is_reported_not_raised`, `::test_unreadable_draft_counts_as_not_sent` |

## 5. Residual risks

These are known and **not** solved here.

- **R1. A same-host agent with a shell.** If assumptions A1 and A2 break (for example, a coding agent running as the same user as the gateway), every file-based control can be bypassed. The HMAC stops forgery by an agent that can write files but can't read the key. It doesn't stop one that can read the key. A stricter design would run the gate as a separate service with an API, holding the key in an OS keystore or hardware token.
- **R2. The human approves the wrong thing.** Exactness doesn't stop rubber-stamping, a look-alike recipient domain (`rn` where `m` should be), or a persuasive but harmful message. The retyped-prefix check and the verbatim quote add friction, not judgement. Showing recipient-domain diffs against the screening register is planned.
- **R3. Content risk inside an approved action.** The gate binds an action; it doesn't judge whether the content is true, lawful or wise. Prompt-injected text the human doesn't notice can still go out once approved.
- **R4. Upstream behaviour isn't its description.** The definition hash detects a changed *description*. A server that keeps its description and changes its *behaviour* is undetectable at this layer. Pin and review upstream server versions.
- **R5. Approval-key handling.** The key file is created `0600`, but on Windows that mode has no effect, so set the ACL yourself. There is no key rotation. Rotating today means a new key, which invalidates every outstanding approval. That fails safe, but it's disruptive.
- **R6. TTL and clock.** Expiry uses the local clock. A host clock moved backwards extends approvals.
- **R7. Legacy-mode mail bridge.** Without `approval_gate` configured, `mail_send` trusts the approval record the caller passes (T1). It's kept for simple single-operator setups and the demo, and it is documented as weaker.
- **R8. Journals are append-only by convention, not cryptographically chained.** Anyone with write access can edit history. Ship the journal to write-once storage if you need tamper evidence.
- **R10. Legitimate repeats are refused.** An action identical to one already executed can never be proposed again, because that is how the gate stops double sends. A real repeat (the same call tomorrow) must differ in its arguments, for example by carrying a date or a request id.
- **R11. Test servers are not real servers.** The IMAP/SMTP backend is tested against small loopback servers that implement only what the standard-library clients send. Real servers differ (header search, line endings, folder names, rate limits). Run a supervised send to a mailbox you control before letting an agent use a new provider.
- **R12. Ledger reconciliation is manual.** A `pending` or `unconfirmed` row blocks the recipient until a human checks the Sent folder and appends a `sent` or `not_sent` row for that digest. There is no reconcile command yet. Since v0.3.1 Bcc recipients are recorded and deduplicated like To and Cc; ledgers written before then hold no Bcc data.
- **R9. Pass-through tools are trusted by configuration.** Listing a tool in `pass_through` is an operator decision. A tool that is really read-only can still leak data to the agent.

## 6. Out of scope

- Network attackers against the agent side. The bridge and gateway use local stdio and open no listening socket. The IMAP/SMTP backend makes outbound TLS connections only (T16).
- Multi-host deployments and distributed locking.
- Model alignment, refusal training, or detecting prompt injection in content.
- The security of real mail providers, and authentication between the agent and its MCP client.

## 7. How to check these claims yourself

```bash
python -m unittest discover -s tests -t .      # every test named above
python demo/run_demo.py                         # mail flow: happy path plus each refusal
python examples/gateway_demo.py                 # MCP gateway: propose, refuse, approve, execute once
python -m unittest tests.test_imap_smtp         # real IMAP/SMTP code against loopback test servers
```

## 8. machine_guard (resource accidents, not approvals)

`agentops/machine_guard` is separate from the approval workflow above, and the threats and residual risks numbered here do not cover it.

**It helps against** accidents on one shared Windows PC:

- a wrapped heavy job taking more CPU, runtime, log space or disk than its limits allow;
- an agent's hooked shell tool running a `python -` heredoc, a bulk Python kill or an unwrapped heavy job, in the command shapes the patterns recognise;
- free RAM falling below your floor while the governor is running (best effort: it acts only on processes your config lists);
- a stuck-looking REPL or a very large growing log going unnoticed, when the watchdog is run (it only alerts).

**It does not protect against** a hostile or determined agent: the hook matches text and is not a sandbox or security boundary. Nothing guards processes started outside the hook or the wrapper. Job memory is not capped, temperature is not measured and device health is not guaranteed. An agent that can edit the governor config or the hook settings can change or disable these controls. A `close_allowed` rule that matches too much can kill an application and lose unsaved work.

Setup, tests and untested items: [docs/MACHINE_GUARD.md](docs/MACHINE_GUARD.md).

## 9. triage (reading exported mail, not approvals)

`agentops/triage` is separate from the approval workflow above, and the threats and residual risks numbered here do not cover it. It reads exported messages (a folder of `.eml` files, an `.mbox` file or a JSON file) and writes a table. Message content is untrusted input.

**It helps against:**

- **Network use or sending.** The triage code imports no network or process module.
- **Changes to the mail it reads.** Input is opened `rb`; bytes, modification times and names are unchanged after a run.
- **A message changing the rules, the output path or the exit status.** Rules come only from the built-in set and the rules file, paths only from the command line, and the exit status only from how the run went.
- **A message breaking or forging table rows.** Pipes, backslashes, line breaks, HTML, Markdown link and image syntax (bare URLs still autolink), control and bidirectional characters are neutralised, so every row keeps nine cells.
- **A message hiding another through a copied Message-ID.** Only a message with the same ID and the same content is dropped.
- **Writing outside the named output folder**, through a link, or over the input.
- **Oversized or broken input stopping the run.** Size and message caps, malformed messages, bad encodings and deep nesting end in an Errors entry or a one-line refusal.

**It does not protect against:** wrong classification (a sender can word a message to look like a request, or avoid request words, or copy bulk-mail headers); forged senders (the `From` header is not authenticated; there is no SPF, DKIM or DMARC check); readable hostile text in the table (it is escaped, not removed); malicious attachments (names only, nothing is opened or scanned); parser denial of service beyond the size caps (Python's `email` and `html.parser` handle the bytes and no time limit is enforced); a rules file that is wrong or hostile; a local attacker who can write to the input or output folders; and date misreadings (time zones, bank holidays, other languages).
