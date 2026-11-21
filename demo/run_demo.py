"""End-to-end demo: finder -> claim race -> guarded draft -> human approval ->
digest-bound send -> post-send audit, plus every refusal on the way.

    python demo/run_demo.py            (from the repo root; writes only to a temp dir)

All identities are fictional and use reserved example domains. No network, no real mail.
"""
from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentops import fixtures as F  # noqa: E402
from agentops.bridge.server import MailBridge, Refused  # noqa: E402
from agentops.coord import Agent, ChannelRegistry, LeadInbox, Role, RoleError  # noqa: E402
from agentops.mail import approval as A  # noqa: E402
from agentops.mail.auditor import scan_once  # noqa: E402
from agentops.mail.policy import load_policy  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def step(label: str, expect_refusal: bool, fn):
    try:
        out = fn()
        ok = not expect_refusal
        print(f"  {'OK     ' if ok else 'UNEXPECTED'} {label}")
        RESULTS.append((label, ok))
        return out
    except AssertionError:
        print(f"  UNEXPECTED {label}")
        RESULTS.append((label, False))
        return None
    except (Refused, RoleError, ValueError) as e:
        ok = expect_refusal
        print(f"  {'REFUSED' if ok else 'ERROR  '} {label}\n           -> {str(e).splitlines()[0][:150]}")
        RESULTS.append((label, ok))
        return None


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        home = F.make_home(Path(td) / "bridge", mode="drafts")
        inbox = LeadInbox(Path(td) / "inbox")
        channels = ChannelRegistry(Path(td) / "channels.json")
        finder = Agent("finder-1", Role.FINDER)
        w1, w2 = Agent("worker-1", Role.WORKER), Agent("worker-2", Role.WORKER)
        system = Agent("system", Role.SYSTEM)
        bridge = MailBridge(home, agent="worker-1", channel_registry=channels)
        bridge2 = MailBridge(home, agent="worker-2", channel_registry=channels)

        print("\n1. Roles and intake")
        channels.assign(system, "email", "worker-1")
        print("  OK      system registers worker-1 as the only email sender")
        ids = {t: inbox.add(finder, t, source="public filing (demo)") for t in (F.LEAD_A, F.LEAD_B, F.LEAD_C, F.LEAD_D)}
        step("finder adds the same target twice -> one row", False,
             lambda: inbox.add(finder, F.LEAD_A, "duplicate tip") == ids[F.LEAD_A] and len(inbox.leads()) == 4 or _boom())
        step("finder tries to claim a lead", True, lambda: inbox.claim(finder, ids[F.LEAD_A]))

        print("\n2. Claim-before-work")
        winners: list[str] = []
        barrier = threading.Barrier(2)

        def race(agent):
            barrier.wait()
            if inbox.claim(agent, ids[F.LEAD_D]):
                winners.append(agent.name)
        ts = [threading.Thread(target=race, args=(a,)) for a in (w1, w2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        step(f"two workers race for one lead -> exactly one wins ({winners})", False,
             lambda: len(winners) == 1 or _boom())
        loser = w2 if winners == ["worker-1"] else w1
        step(f"{loser.name} tries to work the lead it lost", True, lambda: inbox.mark(loser, ids[F.LEAD_D], "qualified"))
        step("worker-1 drafts on an unclaimed lead", True, lambda: inbox.mark(w1, ids[F.LEAD_A], "drafted"))
        inbox.claim(w1, ids[F.LEAD_A])
        inbox.mark(w1, ids[F.LEAD_A], "qualified", "screened IN; live trigger confirmed (demo)")
        print("  OK      worker-1 claims and qualifies lead A")

        print("\n3. Guarded drafting (build -> lint -> guard)")
        draft_args = dict(sender=F.SENDER, subject="Independent review before your next update (demo)", body_text=F.DEMO_BODY)
        step("draft to a do-not-contact domain", True, lambda: bridge.call("mail_create_draft", to=[F.LEAD_C], **draft_args))
        step("draft to someone already in the sent ledger", True, lambda: bridge.call("mail_create_draft", to=[F.LEAD_B], **draft_args))
        step("draft to an unscreened recipient", True, lambda: bridge.call("mail_create_draft", to=[F.LEAD_E], **draft_args))
        step("draft with a forbidden Bcc", True,
             lambda: bridge.call("mail_create_draft", to=[F.LEAD_A], bcc=[F.FORBIDDEN_BCC], **draft_args))
        step("draft from a non-allowlisted sender", True,
             lambda: bridge.call("mail_create_draft", to=[F.LEAD_A], **{**draft_args, "sender": "intern@advisory.example.test"}))
        d = step("clean draft to lead A", False,
                 lambda: bridge.call("mail_create_draft", to=[F.LEAD_A], lead_id=ids[F.LEAD_A], **draft_args))
        inbox.mark(w1, ids[F.LEAD_A], "drafted", d["digest"])
        d3 = bridge.call("mail_create_draft", to=["second-contact@alpha.example.com"], cc=[F.LEAD_A], **draft_args)
        print("  OK      a second, overlapping draft (Cc lead A) is also created before anything is sent")
        print(f"           digest {d['digest'][:16]}... shown to the human with the exact copy")

        print("\n4. Digest-bound send")
        human = A.make_record(d["digest"], approved_by="operator (demo)", quote="yes, send that exact copy")
        step("send while bridge is in 'drafts' mode (digest kept)", True,
             lambda: bridge.call("mail_send", digest=d["digest"], confirm=True, approval=human))
        F.set_mode(home, "full")
        print("  OK      operator switches bridge to 'full' for this send")
        step("send with no approval record", True, lambda: bridge.call("mail_send", digest=d["digest"], confirm=True, approval={}))
        step("send without confirm=true", True, lambda: bridge.call("mail_send", digest=d["digest"], confirm=False, approval=human))
        step("worker-2 (not the channel sender) sends", True,
             lambda: bridge2.call("mail_send", digest=d["digest"], confirm=True, approval=human))
        step("approval for a different digest", True,
             lambda: bridge.call("mail_send", digest=d["digest"], confirm=True, approval={**human, "package_sha256": "f" * 64}))
        sent = step("worker-1 sends the approved digest", False,
                    lambda: bridge.call("mail_send", digest=d["digest"], confirm=True, approval=human))
        inbox.mark(w1, ids[F.LEAD_A], "sent", sent["message_id"])
        step("replay the same digest", True, lambda: bridge.call("mail_send", digest=d["digest"], confirm=True, approval=human))

        print("\n5. Drift and send-time dedup")
        d2 = bridge.call("mail_create_draft", to=["ops-lead@gamma.example.net"], **draft_args)
        appr2 = A.make_record(d2["digest"], "operator (demo)", "yes")
        draft_file = home / "mailbox" / "drafts" / f"{d2['draft_id']}.json"
        draft_file.write_text(draft_file.read_text(encoding="utf-8").replace("20 minutes", "an hour"), encoding="utf-8")
        step("draft edited in the client after approval", True,
             lambda: bridge.call("mail_send", digest=d2["digest"], confirm=True, approval=appr2))
        step("overlapping draft sent after lead A was contacted (send-time ledger check)", True,
             lambda: bridge.call("mail_send", digest=d3["digest"], confirm=True,
                                 approval=A.make_record(d3["digest"], "operator (demo)", "yes")))
        F.set_mode(home, "drafts")
        print("  OK      bridge back to 'drafts'")

        print("\n6. System reconciliation and post-send audit")
        step("system releases lead A's claim although it was sent", True,
             lambda: inbox.release_stale(system, ids[F.LEAD_A], bridge.ledger(), "timeout"))
        res = scan_once(home / "mailbox" / "sent", load_policy(home / "policy"), Path(td) / "audit_state.json",
                        Path(td) / "audit.jsonl", Path(td) / "alerts.jsonl")
        step(f"auditor re-checks the Sent copy: {[r['result'] for r in res]}", False,
             lambda: (len(res) == 1 and res[0]["result"] == "PASS") or _boom())
        step("auditor second pass audits nothing new", False,
             lambda: scan_once(home / "mailbox" / "sent", load_policy(home / "policy"), Path(td) / "audit_state.json",
                               Path(td) / "audit.jsonl", Path(td) / "alerts.jsonl") == [] or _boom())
        sent_count = len(list((home / "mailbox" / "sent").glob("*.eml")))
        journal = (home / "state" / "journal.jsonl").read_text(encoding="utf-8").splitlines()

    bad = [lbl for lbl, ok in RESULTS if not ok]
    print(f"\nSummary: {len(RESULTS)} checks, {len(bad)} unexpected; messages actually sent: {sent_count}; "
          f"bridge journal rows: {len(journal)}")
    for lbl in bad:
        print("  UNEXPECTED:", lbl)
    return 1 if bad or sent_count != 1 else 0


def _boom():
    raise AssertionError("expectation not met")


if __name__ == "__main__":
    raise SystemExit(main())
