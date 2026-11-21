"""Map inbox lead status to Agent2Agent (A2A) task states.

A2A (https://github.com/a2aproject/A2A, a Linux Foundation project) standardises
how agents hand tasks to each other and report progress. The inbox here solves a
narrower problem: making sure only one agent works a given lead. Exposing each
lead as an A2A-style task state lets an A2A-speaking orchestrator watch the
pipeline without learning this toolkit's vocabulary.

The mapping is deliberately conservative. "drafted" maps to input-required,
because a drafted message is waiting on a human approval, not on more agent work.
"""
from __future__ import annotations

A2A_STATE = {
    "new": "submitted",
    "claimed": "working",
    "qualified": "working",
    "drafted": "input-required",  # waiting on a human approval of the exact copy
    "sent": "completed",
    "dropped": "canceled",
    "released": "submitted",      # back in the queue after reconciliation
}


def task_view(inbox, lead_id: str) -> dict:
    """A minimal A2A-shaped task object for one lead (id, contextId, status.state)."""
    st = inbox.status(lead_id)
    return {"kind": "task", "id": lead_id, "contextId": "lead-inbox",
            "status": {"state": A2A_STATE.get(st, "unknown")},
            "metadata": {"inbox_status": st, "owner": inbox.owner(lead_id)}}
