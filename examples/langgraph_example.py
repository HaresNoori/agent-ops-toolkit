"""A LangGraph graph whose side effect waits for a digest-bound human approval.

    pip install langgraph
    python examples/langgraph_example.py

The graph plans an action, proposes it to the gate, pauses with interrupt(),
and resumes with the human's decision. Only an approval that names the shown
digest runs the action, and only once.
"""
from __future__ import annotations

import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any, TypedDict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentops.adapters.langgraph_gate import add_gated_action  # noqa: E402
from agentops.gate import ApprovalGate  # noqa: E402

try:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command
except ImportError:
    print("This example needs LangGraph: pip install langgraph")
    raise SystemExit(0)


class State(TypedDict, total=False):
    action: dict
    digest: str
    decision: str
    result: Any


def plan(state: State) -> dict:
    # in a real graph an LLM node decides this; here it is fixed
    return {"action": {"tool": "create_ticket", "args": {"title": "tailings pump pressure alarm", "priority": "high"}}}


def run_tool(tool: str, args: dict) -> dict:
    print(f"  >> executing {tool}({args})")
    return {"ticket_id": 101, **args}


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        gate = ApprovalGate(Path(td) / "gate", key=secrets.token_bytes(32))
        b = StateGraph(State)
        b.add_node("plan", plan)
        b.add_edge(START, "plan")
        add_gated_action(b, gate, run_tool, after="plan", then=END)
        graph = b.compile(checkpointer=InMemorySaver())
        cfg = {"configurable": {"thread_id": "demo"}}

        paused = graph.invoke({}, cfg)["__interrupt__"][0].value
        print("Paused for review:", paused["package"]["tool"], paused["package"]["args"])
        print("Digest shown to the human:", paused["digest"][:16], "...")

        decision = {"digest": paused["digest"], "approved": True, "approved_by": "control room lead",
                    "quote": "yes, raise it"}
        final = graph.invoke(Command(resume=decision), cfg)
        print("Decision:", final["decision"], "| result:", final["result"])
        print("Gate status:", gate.status(paused["digest"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
