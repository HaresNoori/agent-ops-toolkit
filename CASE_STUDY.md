# Case study: safe multi-agent outreach for a resources-sector team

*The design is in daily production use with a small advisory practice. To protect that client, this page contains no client names, contacts, message content, rules or figures from its systems. The scenario below is a fictional composite, and you can reproduce it yourself with `python demo/run_demo.py`.*

## The situation

A five-person team sells technical services to junior mining companies and their financiers. It runs business development with AI agents from more than one vendor:

- One agent scans public filings and news for live triggers, such as a new drilling programme, a financing or a study milestone.
- Others qualify those leads and draft outreach.
- A coordinator keeps the pipeline moving.

Everyone shares one mailbox route and one prospect list. Without guardrails, the same failures come back every week:

- **Duplicate contact.** Two agents pick up the same CFO from the same announcement and both email them.
- **Contacting someone who said no.** A do-not-contact request lives in one person's head, or in one agent's memory.
- **Sending something nobody approved.** A principal approves a draft, an agent "tidies" it in the mail client, and the edited version goes out.
- **Broken-looking email.** Paragraphs collapse in Outlook, lines wrap mid-sentence, or the sign-off appears twice. To an investor-relations inbox this looks careless.
- **No audit trail.** Nobody can say what actually left, to whom, or on whose approval.

## What was put in place

1. **One send route.** It runs build → lint → pre-send guard → human approval of the exact copy → digest-bound send through an MCP bridge → post-send audit of the Sent folder.
2. **A shared lead inbox.** Finders append leads, workers claim a lead before touching it, and each channel has one accountable sender.
3. **Policy in plain files.** The do-not-contact list, recipient screening and Bcc rules are files the principals can read and edit themselves.
4. **Append-only journals.** Every draft, send attempt, refusal and audit result is logged.

## What changes for the team

- **A lead is worked once.** The claim is an atomic file. A second agent is refused, and so is any agent that isn't the channel's sender.
- **"Approve" means approving these exact bytes.** Any edit after review is caught when the draft is re-hashed, just before sending. One replayed approval cannot send twice.
- **Do-not-contact is enforced twice:** before the send by the guard, and after it by the auditor reading the server's Sent copy.
- **The format is the same every time.** The body is built from plain text, so agents can't paste in broken HTML.
- **If a safety file goes missing, sending stops.** It does not silently pass.

## Who this is for

Mining and resources companies, advisory firms, brokers and service providers who want agents to handle BD outreach and operations without risking their reputation in a small industry, where everyone knows everyone.

**Hares Noori**, hares.noori777@gmail.com
