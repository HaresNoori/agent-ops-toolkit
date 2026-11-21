"""LangGraph adapter: logic tests with a stand-in interrupt, plus real-LangGraph tests when it is installed."""
import importlib.util
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from typing import Any, TypedDict

from agentops.adapters.langgraph_gate import add_gated_action, gated_action_nodes
from agentops.gate import ApprovalGate, GateError

HAS_LANGGRAPH = importlib.util.find_spec("langgraph") is not None


class Pause(Exception):
    def __init__(self, value):
        self.value = value


class FakeInterrupt:
    """Mimics LangGraph: the first call pauses; after resume the node re-runs and the call returns the value."""

    def __init__(self):
        self.resume = None
        self.shown = []

    def __call__(self, value):
        self.shown.append(value)
        if self.resume is None:
            raise Pause(value)
        return self.resume


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.gate = ApprovalGate(Path(self.td.name) / "gate", key=secrets.token_bytes(32))
        self.calls = []

    def tearDown(self):
        self.td.cleanup()

    def executor(self, tool, args):
        self.calls.append((tool, args))
        return {"ok": True, "tool": tool}

    def events(self):
        f = Path(self.td.name) / "gate" / "journal.jsonl"
        return [json.loads(x)["event"] for x in f.read_text().splitlines()]


class AdapterLogic(Base):
    def run_flow(self, resume_for):
        fi = FakeInterrupt()
        propose, review, execute = gated_action_nodes(self.gate, self.executor, interrupt_fn=fi)
        state = {"action": {"tool": "create_ticket", "args": {"title": "x"}}}
        state.update(propose(state))
        with self.assertRaises(Pause) as p:
            review(state)
        self.assertEqual(p.exception.value["digest"], state["digest"])
        self.assertEqual(p.exception.value["package"]["args"], {"title": "x"})
        fi.resume = resume_for(state["digest"])
        state.update(review(state))  # LangGraph re-runs the node from the top on resume
        state.update(execute(state))
        return state

    def test_approve_executes_once(self):
        s = self.run_flow(lambda d: {"digest": d, "approved": True, "approved_by": "ops", "quote": "yes"})
        self.assertEqual(s["decision"], "approved")
        self.assertEqual(self.calls, [("create_ticket", {"title": "x"})])
        self.assertEqual(self.gate.status(s["digest"]), "used")

    def test_reject_never_executes(self):
        s = self.run_flow(lambda d: {"digest": d, "approved": False, "approved_by": "ops", "quote": "no, wrong site"})
        self.assertEqual(s["decision"], "rejected")
        self.assertIsNone(s["result"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.gate.status(s["digest"]), "rejected")

    def test_resume_for_a_different_digest_refused(self):
        with self.assertRaisesRegex(GateError, "echo the digest"):
            self.run_flow(lambda d: {"digest": "0" * 64, "approved": True, "approved_by": "ops", "quote": "yes"})
        self.assertEqual(self.calls, [])

    def test_bare_true_resume_refused(self):
        with self.assertRaises(GateError):
            self.run_flow(lambda d: True)
        self.assertEqual(self.calls, [])

    def test_execute_node_rerun_does_not_double_execute(self):
        fi = FakeInterrupt()
        propose, review, execute = gated_action_nodes(self.gate, self.executor, interrupt_fn=fi)
        s = {"action": {"tool": "t", "args": {}}}
        s.update(propose(s))
        fi.resume = {"digest": s["digest"], "approved": True, "approved_by": "ops", "quote": "yes"}
        s.update(review(s))
        execute(s)
        with self.assertRaises(GateError):
            execute(s)
        self.assertEqual(len(self.calls), 1)

    def test_executor_failure_is_journalled_and_digest_stays_used(self):
        def boom(tool, args):
            raise RuntimeError("downstream timeout")
        fi = FakeInterrupt()
        propose, review, execute = gated_action_nodes(self.gate, boom, interrupt_fn=fi)
        s = {"action": {"tool": "t", "args": {}}}
        s.update(propose(s))
        fi.resume = {"digest": s["digest"], "approved": True, "approved_by": "ops", "quote": "yes"}
        s.update(review(s))
        with self.assertRaises(RuntimeError):
            execute(s)
        self.assertEqual(self.gate.status(s["digest"]), "used")
        self.assertEqual(self.events()[-1], "execution_failed")

    def test_external_approval_mode_needs_operator_record(self):
        fi = FakeInterrupt()
        propose, review, execute = gated_action_nodes(self.gate, self.executor, interrupt_fn=fi, record_approval=False)
        s = {"action": {"tool": "t", "args": {}}}
        s.update(propose(s))
        fi.resume = {"digest": s["digest"], "approved": True, "approved_by": "ops", "quote": "yes"}
        with self.assertRaisesRegex(GateError, "no approval"):
            review(s)
        self.gate.approve(s["digest"], "ops", "yes via CLI")
        s.update(review(s))
        s.update(execute(s))
        self.assertEqual(len(self.calls), 1)

    def test_add_gated_action_wires_edges(self):
        class Builder:
            def __init__(self):
                self.nodes, self.edges = {}, []

            def add_node(self, n, f):
                self.nodes[n] = f

            def add_edge(self, a, b):
                self.edges.append((a, b))

        b = Builder()
        names = add_gated_action(b, self.gate, self.executor, after="plan", then="done", interrupt_fn=FakeInterrupt())
        self.assertEqual(set(b.nodes), set(names))
        self.assertEqual(b.edges, [(names[0], names[1]), (names[1], names[2]), ("plan", names[0]), (names[2], "done")])


if HAS_LANGGRAPH:
    class State(TypedDict, total=False):
        action: dict
        digest: str
        decision: str
        result: Any


@unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed (optional: pip install langgraph)")
class RealLangGraph(Base):
    def build(self):
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.graph import END, START, StateGraph
        self.plans = 0

        def plan(state):
            self.plans += 1
            return {"action": {"tool": "create_ticket", "args": {"title": "haul road dust complaint"}}}

        b = StateGraph(State)
        b.add_node("plan", plan)
        b.add_edge(START, "plan")
        add_gated_action(b, self.gate, self.executor, after="plan", then=END)
        return b.compile(checkpointer=InMemorySaver())

    def test_interrupt_resume_approve(self):
        from langgraph.types import Command
        g, cfg = self.build(), {"configurable": {"thread_id": "t1"}}
        out = g.invoke({}, cfg)
        shown = out["__interrupt__"][0].value
        d = shown["digest"]
        self.assertEqual(shown["package"]["args"], {"title": "haul road dust complaint"})
        self.assertEqual(self.calls, [])
        final = g.invoke(Command(resume={"digest": d, "approved": True, "approved_by": "ops", "quote": "yes"}), cfg)
        self.assertEqual(final["decision"], "approved")
        self.assertEqual(final["result"]["ok"], True)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.plans, 1)
        self.assertEqual(self.events(), ["proposed", "approved", "consumed", "executed"])  # propose ran once

    def test_interrupt_resume_reject(self):
        from langgraph.types import Command
        g, cfg = self.build(), {"configurable": {"thread_id": "t2"}}
        d = g.invoke({}, cfg)["__interrupt__"][0].value["digest"]
        final = g.invoke(Command(resume={"digest": d, "approved": False, "approved_by": "ops", "quote": "no"}), cfg)
        self.assertEqual(final["decision"], "rejected")
        self.assertEqual(self.calls, [])

    def test_resume_with_wrong_digest_raises(self):
        from langgraph.types import Command
        g, cfg = self.build(), {"configurable": {"thread_id": "t3"}}
        g.invoke({}, cfg)
        with self.assertRaises(GateError):
            g.invoke(Command(resume={"digest": "f" * 64, "approved": True, "approved_by": "x", "quote": "y"}), cfg)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
