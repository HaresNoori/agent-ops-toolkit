# Worked example: an AI agent on a small accounting practice's work queue

A fictional five-person accounting practice. The agent reads the practice's work queue
and proposes new work items, but nothing that changes the queue happens until the
practice manager has approved that exact request.

```bash
python examples/practice_desk_demo.py
```

It uses only the standard library, runs offline and writes to a temporary directory. The
upstream is the toy `examples/ticket_server.py`, standing in for a real practice-management
system. In real use you point the gateway at your own MCP server (see "Adapting it" below).

## What you will see

| Step | What happens | Why it matters to the business |
|---|---|---|
| Agent lists work items | Runs immediately | Reading is low risk, so the agent is useful from day one |
| Agent proposes a work item for a client with missing bank statements | Held. Returns a digest, nothing created | The agent can suggest but cannot act |
| Agent tries to execute without approval | Refused | Nothing runs on the agent's say-so |
| Agent calls `close_ticket`, which the upstream wrongly labels read-only | Held for approval, not run | A mislabelled tool cannot slip through |
| Agent calls `purge_all` | Refused outright | The operator can remove dangerous tools entirely |
| Manager approves the digest | Approval is signed with an HMAC key | The agent's own call cannot approve it |
| Agent executes | Runs once | Exactly the approved action happened |
| Agent retries | Refused: digest already used | A retry or replay cannot create a second item |
| Agent changes one field and reuses the approval | Different digest, no approval, refused | You approve content, not a vague intention |

The last line is `side effects that actually ran: 1`. The script exits non-zero if anything other than the approved action ran, so you can use it as a smoke test after changing your gateway configuration.

## What the key arrangement is in this demo, and what a real deployment must do

**In this demo one HMAC key file is read by both the gateway and the approver.** Both run in one process, as one OS user, and the key file sits in the same temporary folder. The gateway needs the key to *verify* approvals, and the approver needs it to *sign* them. So in the demo the agent is not kept away from the key by anything but the structure of the code: the agent-facing tools take a digest and nothing else. That demonstrates the approval logic. It does not demonstrate isolation, and a program with a shell running as the same user could read the key and forge an approval.

A real deployment has to put the separation in the operating system (THREAT_MODEL.md, assumptions A1 to A3):

- Run the agent as a different OS user (or in a container) from the gateway and the approver.
- The gateway, the gate folder and the key belong to an operator account the agent cannot read or write. On Windows, set the ACL yourself: the `0600` mode the toolkit applies has no effect there (R5).
- The agent's only connection is the gateway's MCP interface. It never gets a path to the gate folder or the key.
- The approver runs the approve command as the operator account, not as the agent.
- Even then, the gateway and the approver share one symmetric key. Anyone who compromises the gateway process can forge approvals. Separating them behind a service with an API and a keystore is a stricter design that this toolkit does not provide (R1).

I have not run or tested a two-user deployment. What is tested is the logic, and (see below) that the gateway and the approver work as separate processes.

## Adapting it to your own system

Run these from the repository root (shown for a Unix shell; on Windows use `New-Item -ItemType Directory state` and `Copy-Item` for step 1, and put each command on one line). They are the same steps `tests/test_practice_desk_example.py` runs, using the toy server in place of yours.

1. **Copy the gateway config** and point it at your MCP server:

   ```bash
   mkdir -p state
   cp examples/practice_desk/gateway.json state/gateway.json
   ```

   In `state/gateway.json`, replace the `command` list with the command that starts your own stdio MCP server. The first element of the shipped `command` is the bare name `python`, which must be an interpreter on your `PATH`; on many Linux and macOS hosts outside a virtual environment it is `python3` instead, so edit it, or give the full path to the interpreter you installed the package with (for example `.venv/bin/python`, or `.venv\Scripts\python.exe` on Windows). The gateway starts that command as given. The default runs the toy server and writes its side-effect log to `state/effects.log`. Relative paths are resolved from the folder you start the gateway in.

2. **Decide what is safe to run unattended.** List only those tools in `pass_through`. Every other tool the server offers is held for approval by default. Put tools that must never run in `deny`; they are hidden from the agent and refused if called. Tool names must match what your server reports: the gateway does not warn about a name it does not know.

3. **Create the approver key**, once, as the account that will approve:

   ```bash
   python -m agentops.gate.cli --root state/gate --key-file state/secret/approver.key init-key
   ```

4. **Start the gateway.** This is the command to put in your agent's MCP client configuration as the server to launch (the agent must run as another user, as described above):

   ```bash
   python -m agentops.adapters.mcp_gateway --config state/gateway.json --gate-root state/gate --key-file state/secret/approver.key
   ```

5. **Approve held actions** as the operator, from a separate terminal. `list` prints only the first 8 characters of each digest, which is enough to spot a request. `show` and `approve` need the **full 64-character digest**, so get it first. It is the file name of the held request in `state/gate/pending/` (`state/gate/pending/<64 characters>.json`; look with `ls state/gate/pending` or, in PowerShell, `dir state\gate\pending`). Pick the file whose name starts with the 8 characters `list` showed, and use the name without `.json` as `DIGEST` below. (It is also the `digest` field of the gateway's `approval_required` reply to the agent, but read it from the folder: the approver should not rely on what the agent reports.) `show` prints the exact action. `approve` also needs the first 8 characters retyped as `FIRST8`, so you have to look at it:

   ```bash
   python -m agentops.gate.cli --root state/gate --key-file state/secret/approver.key list
   python -m agentops.gate.cli --root state/gate --key-file state/secret/approver.key show DIGEST
   python -m agentops.gate.cli --root state/gate --key-file state/secret/approver.key approve DIGEST --by "practice manager" --quote "yes, raise it" --check FIRST8
   ```

   The agent then calls `gate_execute` with the digest. A repeat of an action that has already run is refused, so a legitimate repeat must differ in its arguments, for example by carrying a date (THREAT_MODEL.md, R10).

`state/` is in `.gitignore`.

## What this example does not show

- **No isolation between agent, gateway and approver.** See above. The demo runs everything as one user in one process.
- **It does not judge whether the approver is right.** If the manager approves a bad request, it runs. The toolkit proves what was approved and that it ran once. It records the name the approver typed; it does not verify who that person is.
- **It does not inspect what the upstream server really does.** A tool that does something other than its description says is out of scope; the gateway only detects that the tool's *definition* changed after approval.
- **The mail path** (draft, guard, approval, send, audit) has its own walkthrough: `python demo/run_demo.py`.
