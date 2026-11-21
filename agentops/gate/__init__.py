"""Generic approval gate for any side-effecting agent action (not only email).

See `agentops.gate.store.ApprovalGate` and THREAT_MODEL.md.
"""
from .store import ApprovalGate, GateError, action_digest, action_package, canonical_json

__all__ = ["ApprovalGate", "GateError", "action_digest", "action_package", "canonical_json"]
