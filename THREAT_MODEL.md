# Threat model: approval-gated agent workflows

This document covers the toolkit's approval gate (`agentops/gate`), the MCP gateway (`agentops/adapters/mcp_gateway.py`), the LangGraph adapter (`agentops/adapters/langgraph_gate.py`), the MCP mail bridge (`agentops/bridge`) and the coordination layer (`agentops/coord`). It says what the toolkit defends against, how, where in the code, and which test proves it. It also says plainly what it does not defend against.

Version 0.2, November 2026. Corrections are welcome as issues.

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
| **T9** | **Duplicate contact across agents.** Two agents, two drafts or two vendors contact the same person | A sent ledger checked at draft time *and* at send time. Claim-before-work on each lead via `O_EXCL`. One registered sender per channel | `ledger.py: SentLedger`; `mail/guard.py: check`; `coord/inbox.py: LeadInbox.claim`; `coord/channels.py: ChannelRegistry` | `test_bridge::Bridge::test_send_time_ledger_dedup`, `::test_one_sender_per_channel`; `test_coord::Coordination::test_thread_race_has_one_winner`, `::test_process_race_has_one_winner` |
| **T10** | **Contacting someone who opted out, or the wrong audience** | Do-not-contact (address, domain, subdomain) and a screening register, enforced by the pre-send guard, re-run at send time, and re-checked on the Sent copy by the post-send auditor | `mail/policy.py`; `mail/guard.py: check`; `mail/auditor.py: audit_message` | `test_bridge::Bridge::test_send_time_dnc_update`; `test_mail_pipeline::Guard::test_recipient_rules`; `test_mail_pipeline::Auditor::test_flags` |
| **T11** | **Missing or corrupt safety files pass silently** | Fail closed: a missing or malformed policy file, ledger, approver key or gate record refuses the action. An unknown bridge mode falls back to `read_only` | `mail/policy.py: load_policy`; `ledger.py: SentLedger.entries`; `gate/store.py: _sign`; `bridge/server.py: config, gate` | `test_gate::GateCore::test_no_key_fails_closed`; `test_bridge_gate_mode::GateMode::test_missing_key_fails_closed`; `test_bridge::Bridge::test_unknown_mode_fails_safe`; `test_mail_pipeline::Guard::test_fails_closed_on_missing_policy_file`, `::test_fails_closed_on_malformed_screening`, `::test_fails_closed_on_corrupt_ledger` |
| **T12** | **Path traversal through a digest argument** | A digest must match `^[0-9a-f]{64}$` before it is used in any path | `gate/store.py: ApprovalGate._p`; `bridge/server.py: mail_send` | `test_gate::GateCore::test_malformed_digest_refused`; `test_bridge::Bridge::test_send_needs_confirm_and_valid_digest` |
| **T13** | **Approver fatigue: approving without looking** | The CLI makes the approver retype the first 8 characters of the digest from the `show` output. An approval needs a name and the approver's own words | `gate/cli.py: main`; `gate/store.py: approve` | `test_gate::GateCli::test_cli_requires_retyped_digest_prefix`; `test_gate::GateCore::test_approval_needs_name_and_words` |
| **T14** | **Ambiguous failure after the claim.** The upstream call errors or times out after the digest was consumed | Not retried automatically. The digest stays used, and the failure is journalled (`execution_failed`) for a human to reconcile. This is deliberate: a timeout isn't evidence that nothing happened | `gate/store.py: record_outcome`; `adapters/mcp_gateway.py: _execute`; `adapters/langgraph_gate.py: execute` | `test_langgraph_adapter::AdapterLogic::test_executor_failure_is_journalled_and_digest_stays_used` |
| **T15** | **Malformed input or state crashes the gateway** (a `NaN` argument, a corrupt pending file, a foreign package in a shared gate root), which takes oversight down with it | Every tool call is wrapped: unexpected errors come back as `isError` results, and the gateway keeps serving. Canonical JSON refuses `NaN` and `Infinity` | `adapters/mcp_gateway.py: McpGateway.call_tool, _execute`; `gate/store.py: canonical_json` | `test_mcp_gateway::Gateway::test_nan_argument_refused_without_crashing`, `::test_corrupt_pending_record_refused_without_crashing`, `::test_foreign_package_in_shared_gate_root_refused` |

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
- **R9. Pass-through tools are trusted by configuration.** Listing a tool in `pass_through` is an operator decision. A tool that is really read-only can still leak data to the agent.

## 6. Out of scope

- Network attackers. Everything here is local stdio, and there is no listening socket.
- Multi-host deployments and distributed locking.
- Model alignment, refusal training, or detecting prompt injection in content.
- The security of real mail providers, and authentication between the agent and its MCP client.

## 7. How to check these claims yourself

```bash
python -m unittest discover -s tests -t .      # every test named above
python demo/run_demo.py                         # mail flow: happy path plus each refusal
python examples/gateway_demo.py                 # MCP gateway: propose, refuse, approve, execute once
```
