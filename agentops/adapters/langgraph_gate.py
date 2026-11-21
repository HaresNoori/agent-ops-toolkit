"""LangGraph adapter: propose -> human review (interrupt) -> execute, bound to a digest.

LangGraph pauses a graph with `interrupt()` and resumes it with
`Command(resume=...)`. That gives you a pause, but nothing ties the human's
"yes" to the exact action that was shown. This adapter does:

    propose  computes the action digest and stores the proposal (no side effects)
    review   interrupts with the exact package; on resume, checks that the human's
             decision names the same digest, then records the approval or rejection
    execute  consumes the digest once and runs the action; replays are refused

The three steps are separate nodes on purpose. LangGraph re-runs an interrupted
node from the top when it resumes, so the review node does nothing before its
`interrupt()` call except read state, and the side effect lives in a later node.

State keys used (add them to your state schema):
    action:   {"tool": str, "args": dict}   set by your agent node
    digest:   str                            set by propose
    decision: "approved" | "rejected"        set by review
    result:   Any                            set by execute

The resume value must be {"digest": <the digest shown>, "approved": bool,
"approved_by": str, "quote": str}. It comes from your application (the review
UI), never from model output: a model cannot issue `Command(resume=...)`.

With `record_approval=False` the review node does not write approvals at all;
it only checks, after resume, that an operator approved the digest through the
separate CLI. Use that when the graph process should not hold the approver key.

LangGraph is an optional dependency. It is imported only when a node runs
without an injected `interrupt_fn`. Tested with langgraph 1.2.24.
"""
from __future__ import annotations

from typing import Any, Callable

from ..gate import ApprovalGate, GateError

Executor = Callable[[str, dict], Any]


def _default_interrupt(value):
    from langgraph.types import interrupt  # optional dependency
    return interrupt(value)


def gated_action_nodes(gate: ApprovalGate, executor: Executor, *, upstream: str = "langgraph",
                       tool_defs: dict[str, dict] | None = None, record_approval: bool = True,
                       interrupt_fn: Callable[[Any], Any] | None = None):
    """Return (propose, review, execute) node functions for a StateGraph."""
    tool_defs = tool_defs or {}
    ask = interrupt_fn or _default_interrupt

    def propose(state: dict) -> dict:
        action = state.get("action") or {}
        tool, args = action.get("tool"), action.get("args") or {}
        if not tool:
            raise GateError("state.action.tool is required")
        return {"digest": gate.propose(tool, args, upstream, tool_defs.get(tool), meta={"via": "langgraph"})}

    def review(state: dict) -> dict:
        d = state["digest"]
        package = gate.pending(d)["package"]  # read-only before the pause
        decision = ask({"digest": d, "package": package,
                        "instructions": "resume with {digest, approved, approved_by, quote}"})
        if not isinstance(decision, dict) or decision.get("digest") != d:
            raise GateError("resume value must echo the digest that was shown to the human")
        if decision.get("approved") is not True:
            gate.reject(d, str(decision.get("approved_by", "reviewer")), str(decision.get("quote", "")))
            return {"decision": "rejected"}
        if record_approval:
            gate.approve(d, str(decision.get("approved_by", "")), str(decision.get("quote", "")))
        else:
            gate.verified_approval(d)  # approval must already exist from the operator's CLI
        return {"decision": "approved"}

    def execute(state: dict) -> dict:
        if state.get("decision") != "approved":
            return {"result": None}
        d = state["digest"]
        pkg = gate.consume(d)  # single-use claim before the side effect
        try:
            result = executor(pkg["tool"], pkg["args"])
        except Exception as e:
            gate.record_outcome(d, False, f"{type(e).__name__}: {e}")
            raise
        gate.record_outcome(d, True)
        return {"result": result}

    return propose, review, execute


def add_gated_action(builder, gate: ApprovalGate, executor: Executor, *, prefix: str = "gate",
                     after: str | None = None, then: str | None = None, **kwargs) -> tuple[str, str, str]:
    """Wire the three nodes into a StateGraph builder: [after] -> propose -> review -> execute -> [then].

    Returns the node names. Uses only `add_node` and `add_edge`, so any builder with
    that interface works."""
    names = (f"{prefix}_propose", f"{prefix}_review", f"{prefix}_execute")
    for name, fn in zip(names, gated_action_nodes(gate, executor, **kwargs)):
        builder.add_node(name, fn)
    builder.add_edge(names[0], names[1])
    builder.add_edge(names[1], names[2])
    if after:
        builder.add_edge(after, names[0])
    if then:
        builder.add_edge(names[2], then)
    return names
