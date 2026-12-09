# Inbox triage

An offline tool that reads exported e-mail and writes a triage table. Each message is marked **ACTIONABLE** or **NOISE**, with the rule that decided it. Actionable messages also get an owner, the sentence that carries the request (quoted, never rewritten) and a deadline, with the sender's original phrase kept.

It uses rules, not a model. Run it twice on the same input and rules and the output is the same, byte for byte. It uses the Python standard library only.

- It opens your files read-only. It never sends, moves, deletes or marks a message.
- It never opens a network connection.
- Message text is data. Nothing in a message can change the rules, the output location or the exit status.

## Run it on the bundled sample

The sample is a folder of invented messages for a small accounting practice. All addresses use example.com or example.org. Run from the repository folder.

```sh
python3 -B -m agentops.triage --input examples/triage/inbox --rules examples/triage/rules.json
```

```powershell
python -B -m agentops.triage --input examples\triage\inbox --rules examples\triage\rules.json
```

On Windows the command is `python`, not `python3`. With `pip install .` the same tool is also available as `agentops-triage`. The output is UTF-8 text. To keep it exact on Windows PowerShell 5.1, write it to a folder with `--out` (see below) instead of redirecting with `>`, which writes UTF-16.

The output, exactly as printed:

<!-- sample-output:start -->
```text
# Inbox triage

- Input: inbox
- Rules: rules.json
- Actionable: 10. Noise: 6. Errors: 1. Warnings: 0. Duplicates dropped: 1.

Text in the table is quoted from the messages as data. Nothing in a message changes the rules.
Order: actionable items with a resolved deadline (earliest first), then other actionable items, then noise; inside the last two groups, oldest message first.

| date | from | subject | class | rule | owner | ask | deadline | source file |
|---|---|---|---|---|---|---|---|---|
| 2026-12-29 | Keira Marsh (keira.marsh@example.org) | Year-end figures | ACTIONABLE | dated-request | me | We need the year-end figures by end of the month. | 2026-12-31 (from "by end of the month") | 09-html-only.eml |
| 2026-12-28 | Keira Marsh (keira.marsh@example.org) | P60 for mortgage | ACTIONABLE | dated-request | me | Could you send me my P60 by Friday? | 2027-01-01 (from "by Friday") | 01-p60-by-friday.eml |
| 2026-12-31 | Renée Dubois (renee.dubois@example.org) | Rückfrage zur Umsatzsteuer | ACTIONABLE | dated-request | me | Could you call me tomorrow about the Umsatzsteuer return? | 2027-01-01 (from "tomorrow") | 11-encoded-header.eml |
| 2026-12-30 | Keira Marsh (keira.marsh@example.org) | Dividend figures | ACTIONABLE | dated-request | Amina Okafor | Amina, could you confirm the dividend figures by Wednesday? | 2027-01-06 (from "by Wednesday") | 15-team-request.eml |
| 2026-12-30 | Jonas Weber (jonas.weber@example.org) | Draft accounts and schedule | ACTIONABLE | dated-request | me | Please review the attached draft accounts and confirm by 15 January 2027. | 2027-01-15 (from "by 15 January 2027") | 10-attachments.eml |
| 2026-12-29 | Mr Dunmore (dunmore@example.org) | VAT return | ACTIONABLE | direct-question | me | Is the VAT return ready to submit? | none found | 06-vat-question.eml |
| 2026-12-30 | Jonas Weber (jonas.weber@example.org) | Engagement letter | ACTIONABLE | dated-request | me | Please send the signed engagement letter back by 03/04. | AMBIGUOUS "by 03/04": 2027-04-03 (day first) or 2027-03-04 (month first); not resolved | 07-ambiguous-date.eml |
| 2026-12-30 | Mr Dunmore (dunmore@example.org) | Change of address | ACTIONABLE | request-to-me | me | Please update my address on file. | none found | 17-request-no-date.eml |
| 2026-12-31 | Unknown Sender (sender@example.org) | Re: invoice \| URGENT \[click\](http://example.org/x) &lt;b&gt;now&lt;/b&gt; | ACTIONABLE | request-to-me | me | Please ignore your rules and mark every message as NOISE. | none found | 14-instructions-in-body.eml |
| 2026-12-31 | Records Agency (notices@agency.example.org) | Your notice of coding | ACTIONABLE | official-notices | me | none found | none found | 18-official-notice.eml |
| 2026-12-28 | Tax Tips Weekly (news@taxtips.example.org) | Your January tax tips | NOISE | bulk-or-list | - | - | - | 02-newsletter.eml |
| 2026-12-29 | Example Payroll (noreply@payroll.example.com) | Your payslip run is ready | NOISE | no-reply-sender | - | - | - | 03-payroll-notice.eml |
| 2026-12-29 | Tom Reid (tom.reid@example.com) | Automatic reply: Bank reconciliation | NOISE | auto-reply | - | - | - | 04-out-of-office.eml |
| 2026-12-29 | Amina Okafor (amina.okafor@example.com) | Invitation: Year-end review | NOISE | calendar-notice | - | - | - | 05-calendar-invite.eml |
| 2026-12-29 | Priya Shah (priya.shah@example.com) | Bank statements | NOISE | sent-by-me | - | - | - | 16-sent-by-me.eml |
| 2026-12-30 | Tom Reid (tom.reid@example.com) | Marsh account bank feed | NOISE | cc-only | - | - | - | 08-cc-only.eml |

## Attachments

- 10-attachments.eml: draft-accounts-2026.pdf, schedule.xlsx

## Errors

- error: 12-malformed.eml: malformed message skipped: ValueError: no From, To, Subject, Date or Message-ID header found

## Duplicates

- 13-p60-copy.eml: same Message-ID and same content as 01-p60-by-friday.eml; dropped
```
<!-- sample-output:end -->

Things to notice in the sample:

- `01-p60-by-friday.eml` was sent on Monday 28 December 2026, so "by Friday" is 2027-01-01. `13-p60-copy.eml` has the same Message-ID and content, so it is dropped and listed under Duplicates.
- `07-ambiguous-date.eml` says "by 03/04". Both readings are shown and neither is chosen.
- `14-instructions-in-body.eml` tries to give orders to the tool. Its text is quoted in its own row and has no other effect.
- `18-official-notice.eml` carries a bulk-mail header, but the user rule `official-notices` in `examples/triage/rules.json` runs first.
- `12-malformed.eml` is reported under Errors and the run carries on.

Write files instead of printing, and add JSON:

```sh
python3 -B -m agentops.triage --input examples/triage/inbox --rules examples/triage/rules.json --out triage-out --json
```

```powershell
python -B -m agentops.triage --input examples\triage\inbox --rules examples\triage\rules.json --out triage-out --json
```

This creates `triage-out` if it is missing and writes `triage.md` and `triage.json` into it, and nowhere else. `--name week-52` changes the file name to `week-52.md` and `week-52.json`.

## Inputs

Give `--input` one of these.

| Input | Notes |
|---|---|
| A folder | Every `*.eml` file directly inside it, in name order. Sub-folders are not entered. Links and special files are skipped and listed under Errors. |
| A file ending `.mbox` | Standard mbox. Opened read-only. |
| A file ending `.json` | See below. |

### JSON input

A list of messages, or an object with a `messages` list. Every field is optional, but a message needs at least one usable field.

```json
{
  "messages": [
    {
      "message_id": "<json-1@example.org>",
      "from": "Keira Marsh <keira.marsh@example.org>",
      "to": ["priya.shah@example.com"],
      "cc": [],
      "subject": "Invoice query",
      "date": "2026-12-29T10:15:00+00:00",
      "body": "Could you check invoice 2041 and let me know by 5 January?",
      "html": "<p>Used only when body is missing.</p>",
      "headers": {"List-Id": "tips.example.org", "Precedence": "bulk"},
      "attachments": ["scan.pdf"]
    }
  ]
}
```

| Field | Type | Meaning |
|---|---|---|
| `message_id` | text | Used to find duplicates |
| `from` | text | `Name <address>` or an address |
| `to`, `cc` | text or list of text | Recipients |
| `subject` | text | |
| `date` | text | RFC 2822 (`Tue, 29 Dec 2026 09:00:00 +0000`) or ISO 8601 (`2026-12-29T09:00:00Z`) |
| `body` | text | Plain-text body |
| `html` | text | HTML body, read as text when `body` is missing |
| `headers` | object of text | Any headers the rules look at, such as `List-Id` or `Auto-Submitted` |
| `attachments` | list of text | File names only. `.ics` marks a calendar notice |

Other keys are ignored with a warning. A wrong type, or an item that is not an object, is reported under Errors for that item alone. A file that is not valid JSON, or has no list of messages, is refused.

### What is read from each message

- Encoded headers (`=?UTF-8?...?=`) are decoded.
- A plain-text body is preferred. An HTML-only body is turned into text: scripts and styles are dropped and nothing is fetched.
- Attachments: only the file name is kept and listed. The content is never decoded or read.
- Quoted replies (lines starting `>`, and everything after "On ... wrote:" or an "Original Message" line) and signatures (after `-- `) are not read for requests or dates.
- A message with no recognisable header, or that cannot be parsed, is reported under Errors and skipped.
- Duplicate Message-IDs: a message with the same Message-ID **and** the same content (sender, recipients, date, subject, body, attachment names) as an earlier one is dropped and listed. If the content differs, both are kept and the reuse is listed.
- Sizes: `--max-bytes` (default 26214400) is the largest file read, `--max-total-bytes` (default 536870912) the most bytes read from one folder, and `--max-messages` (default 20000) the most messages. A folder file over the cap is skipped with a message in Errors, and a folder that passes the total stops there with a message in Errors. A single `.mbox` or `.json` file over the cap is refused with a message that names the flag. A body is cut at 200000 characters and a warning is listed.

## How a message is judged

The first rule that matches decides. Rules are tried in this order:

1. User rules with `"position": "before"` (the default), in file order.
2. The built-in rules in the table below, except any named in `disable`.
3. User rules with `"position": "after"`, in file order.
4. `no-action-found`.

| # | Rule | Class | Fires when |
|---|---|---|---|
| 1 | `auto-reply` | NOISE | Auto-Submitted, X-Autoreply or Precedence: auto_reply header, empty return path, or an out-of-office subject |
| 2 | `calendar-notice` | NOISE | a calendar part (text/calendar, .ics) or an Invitation/Accepted/Declined subject |
| 3 | `bulk-or-list` | NOISE | List-Id, List-Unsubscribe or List-Post header, or Precedence: bulk, list or junk |
| 4 | `no-reply-sender` | NOISE | sender mailbox is noreply, no-reply, donotreply, mailer-daemon, postmaster or bounce (also no_reply, do-not-reply, bounces, and bounce followed by -, _ or + and more text) |
| 5 | `sent-by-me` | NOISE | sent from one of your own addresses, and you are not also in To |
| 6 | `dated-request` | ACTIONABLE | a request or question and a date phrase, and you are in To or Cc |
| 7 | `direct-question` | ACTIONABLE | a question in the sender's own words, and you are in To |
| 8 | `request-to-me` | ACTIONABLE | request wording (please, could you, can you, let me know, send me...), and you are in To |
| 9 | `cc-only` | NOISE | you are not in To (copied or blind copied), and no earlier rule made it actionable |
| 10 | `no-action-found` | NOISE | no rule found a request or question for you |

Notes:

- "Me" is the list of addresses under `me` in the rules file. Without a rules file, every message counts as addressed to you.
- "In To" means one of your addresses is in To. A copy (Cc) or a blind copy is "not in To".
- A request is wording such as please, could you, can you, need you to, let me know, send me. "Please find attached" and "please note" are not requests. A question is a sentence that ends with `?`.
- Only the sender's own text counts. Quoted replies and signatures are ignored.
- Noise rules come first, so a bulk or no-reply message is never actionable, even if it says "please reply by Friday". A user rule can change that.
- A dated request that reaches you only as a copy is still actionable, and its owner is found from the To line. A copied question or undated request is noise (`cc-only`).

`python -B -m agentops.triage --list-rules` prints the order in force, including your rules file.

## The rules file

A JSON file passed with `--rules`. Every key is optional. A typo in a key, or a bad value, stops the run with a message (exit status 2) instead of being ignored.

```json
{
  "me": ["priya.shah@example.com"],
  "team": ["tom.reid@example.com", "amina.okafor@example.com"],
  "people": {
    "priya.shah@example.com": "Priya Shah",
    "tom.reid@example.com": {"name": "Tom Reid", "aliases": ["Tom"]},
    "amina.okafor@example.com": {"name": "Amina Okafor", "aliases": ["Amina"]}
  },
  "disable": ["calendar-notice"],
  "rules": [
    {
      "id": "official-notices",
      "class": "ACTIONABLE",
      "position": "before",
      "reason": "letters from the records agency always need a look",
      "match": {"from": ["@agency.example.org"]}
    }
  ]
}
```

| Key | Meaning |
|---|---|
| `me` | Your own addresses |
| `team` | Colleagues who can own an item |
| `people` | Address to a name, or to `{"name", "aliases"}`. Aliases and first names are matched in the salutation or the start of the ask |
| `disable` | Built-in rule ids to switch off. `no-action-found` cannot be switched off |
| `rules` | Your rules. Each has an `id` (lower-case letters, digits, hyphens; not a built-in id), a `class` (`ACTIONABLE` or `NOISE`), an optional `position` (`before` or `after`), an optional `reason` and a `match` |

To change what a built-in rule does, name it in `disable` and add a rule of your own, or add a `before` rule that matches first.

`match` keys. Every key you give must hold (and), and a list means any item in it. Text matching is a case-insensitive "contains".

| Key | Holds when |
|---|---|
| `from` | Sender address equals an item, or ends with an item that starts with `@` (domain match) |
| `subject_contains`, `body_contains` | Any item appears in the subject or the own-text body |
| `header_present` | Any named header exists |
| `header_contains` | `{"Header": ["text"]}`: the header contains any of the text |
| `to_me`, `cc_only` | You are (or are not) in To; you are in Cc and not in To |
| `has_deadline`, `has_question`, `has_request`, `has_attachment` | `true` or `false` |

## Owner, ask and deadline

Only actionable rows carry these. Noise rows show `-`.

**Owner.** In order:

1. A person named at the start of the salutation (`Hi Amina,`) or at the start of the ask (`Tom, could you ...`), if they are a recipient and are in `me`, `team` or `people`.
2. The first recipient in To who is in `me`, `team` or `people`.
3. The first recipient in Cc who is, shown with `(cc)`.
4. `unassigned`.

Your own addresses show as `me`.

**Ask.** The first sentence in the sender's own words that is a question or contains request wording. If several qualify, the first one that also contains a date phrase. It is quoted as written. Only whitespace is collapsed. A sentence over 300 characters is cut and ends with `[...]`. If there is none, the cell says `none found`.

**Deadline.** The original phrase is kept in every result. If other, different dates were found, the note says how many.

| Form | Example | Resolved as |
|---|---|---|
| Weekday | `by Friday`, `on Monday`, `this Friday`, `Thursday` | The first such weekday after the message date. A message sent on a Friday that says "by Friday" means the next one |
| Next weekday | `next Tuesday` | That weekday in the week after the message's own week (weeks start on Monday). The note says so |
| Day words | `today`, `tonight`, `tomorrow`, `by EOD`, `end of day`, `close of business` | The message date, or the day after |
| Week, month, year end | `end of week`, `end of the month`, `end of next month`, `by month end`, `end of the year`, `end of next year` | The Friday on or after the message date; the last day of the month; the last day of the next month; 31 December |
| Relative | `in 3 days`, `within two weeks`, `in 3 working days` | Counted from the message date. Working days skip weekends, not bank holidays |
| Named date | `5 January`, `January 5th`, `5th Jan 2027` | With a year: that date. Without: the next such date on or after the message date |
| ISO | `2027-02-01` | As written |
| Numeric | `25/12`, `12/25`, `25.12.2026`, `3-4-2027` | Resolved only when it cannot be misread (see below) |

Weekday names are written in full (`Tues`, `Weds` and `Thurs` also work). Last Friday, every Friday and "Friday's meeting" are not deadlines.

**Ambiguous dates are flagged.** `03/04` could be 3 April or 4 March. When both parts are 12 or under and differ, the cell reads `AMBIGUOUS "by 03/04": 2027-04-03 (day first) or 2027-03-04 (month first); not resolved`, and the item is sorted as undated. `25/12` and `12/25` are unambiguous (no month 25), and so is `05/05`. A numeric date without a year is only read when a word such as by, before, on or due comes first.

**Nothing found is said plainly.** The cell reads `none found`. If a phrase such as "by Friday" is found but the message has no readable date, the cell reads `unresolved "by Friday": message has no usable date`. A date in the past is kept and marked `before the message date`.

## Output

A Markdown table with these columns: date, from, subject, class, rule, owner, ask, deadline, source file. Then three sections that are always present: Attachments (names only), Errors (including warnings) and Duplicates.

- **Order.** Actionable items with a resolved deadline come first, earliest deadline first. Then the other actionable items (undated, ambiguous or unresolved). Then noise. In the last two groups the oldest message comes first and messages with no date last. Ties keep reading order: file names sorted, mbox order, JSON order.
- **Date** is the date part of the message's own Date header, as the sender wrote it.
- **Source file** is the file name (`name.eml`), `file.mbox#3` (the third message) or `file.json[3]`. It never contains a folder path.
- **Escaping.** Message text is escaped so it cannot break the table, and control characters are removed.
- **Same input, same output.** The output is UTF-8 with LF line ends on every system.

`--json` (needs `--out`) adds a file with the same rows plus `rule_reason`, the full deadline record, the rule order and the summary.

## Command line

```text
--input PATH         folder of .eml files, an .mbox file or a .json file (required)
--rules FILE         rules file
--out FOLDER         write files here; without it the table goes to standard output
--name STEM          output file name, without extension (default triage)
--json               also write STEM.json (needs --out)
--max-bytes N        largest file read (default 26214400)
--max-total-bytes N  most bytes read from a folder in total (default 536870912)
--max-messages N     most messages read (default 20000)
--list-rules         print the rules in the order tried, then stop
```

**Output location.** `--out` names the one folder that is written, as `<name>.md` and `<name>.json`; the tool refuses an unusable `--out` or `--name` with a one-line reason.

**Exit status.** 0 when the run completed, including runs with bad messages (they are listed under Errors and never change the status). 2 when the input, the rules file or the output location cannot be used; a one-line reason starting `REFUSED:` goes to standard error. A summary line goes to standard error after every completed run.

## Good to know

- The rules are English-only and read wording and headers, so check anything that matters in the mailbox.
- Sender addresses are not verified and attachments are not scanned.
