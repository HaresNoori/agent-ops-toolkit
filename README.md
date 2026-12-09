# agent-ops-toolkit

**Let AI agents run outreach and back-office work without duplicate emails, unsafe sends or agent collisions.**

## Who it is for

- Teams putting AI agents on business development, investor mailings or supplier coordination.
- Operations leads who want a named person to approve each outgoing message or action.
- Engineers adding approval and audit steps to MCP or LangGraph agent stacks.

## What you get

- One message per contact: agents do not email the same person twice or work the same lead together.
- Do-not-contact names respected before a send and checked again afterwards.
- A person approves the exact message or action, and an edited message needs fresh approval.
- A readable record of what went out, kept as plain files.
- Runs offline against a mock mailbox, or against a real one over IMAP and SMTP.
- An offline inbox triage that marks exported messages as needing action or not, with the rule that decided it.

## Proof

The demo walks a mail workflow step by step and prints each step as `OK` or `REFUSED`. It ends with this line, which the repository's tests check against the documentation:

```
Summary: 23 checks, 0 unexpected; messages actually sent: 1; bridge journal rows: 17
```

The threat model is in [THREAT_MODEL.md](THREAT_MODEL.md).

## Quick start

```bash
git clone https://github.com/HaresNoori/agent-ops-toolkit
cd agent-ops-toolkit
python demo/run_demo.py
```

Run the three lines one after another. On some Linux and macOS hosts the command is `python3`. Python 3.10 or newer; no network and no real mailbox. Installation, mailbox set-up, the gateway and the examples are in [docs/USAGE.md](docs/USAGE.md).

## Work with us

MinEx Associates (https://minex.org) or Hares Noori, Mining Specialist (https://haresnoori.github.io).

## Licence

MIT. See [LICENSE](LICENSE). Names, addresses and organisations in the demo and tests are fictional.
