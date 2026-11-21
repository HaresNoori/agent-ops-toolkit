"""The human approver's command line. Agents get no tool that reaches this.

    python -m agentops.gate.cli --root GATE --key-file KEY init-key
    python -m agentops.gate.cli --root GATE --key-file KEY list
    python -m agentops.gate.cli --root GATE --key-file KEY show DIGEST
    python -m agentops.gate.cli --root GATE --key-file KEY approve DIGEST --by NAME --quote "yes, send it" --check 1a2b3c4d
    python -m agentops.gate.cli --root GATE --key-file KEY reject DIGEST --by NAME --reason "wrong recipient"

`approve` requires `--check`, the first 8 characters of
the digest, retyped from the `show` output. That forces the approver to look at
the exact action they are approving, and stops a pasted "approve all" loop.
"""
from __future__ import annotations

import argparse
import json
import sys

from .store import ApprovalGate, GateError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="approve or reject agent actions held by an ApprovalGate")
    ap.add_argument("--root", required=True)
    ap.add_argument("--key-file", required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-key")
    sub.add_parser("list")
    s = sub.add_parser("show")
    s.add_argument("digest")
    a = sub.add_parser("approve")
    a.add_argument("digest")
    a.add_argument("--by", required=True)
    a.add_argument("--quote", required=True, help="the approver's own words, verbatim")
    a.add_argument("--check", required=True, help="first 8 characters of the digest, retyped")
    r = sub.add_parser("reject")
    r.add_argument("digest")
    r.add_argument("--by", required=True)
    r.add_argument("--reason", default="")
    o = ap.parse_args(argv)
    try:
        if o.cmd == "init-key":
            print(f"created {ApprovalGate.new_key_file(o.key_file)} (keep it away from agent processes)")
            return 0
        gate = ApprovalGate(o.root, key_file=o.key_file)
        if o.cmd == "list":
            for p in gate.list_pending():
                print(f"{p['digest'][:8]}  {p['status']:<9} {p['package'].get('upstream', 'local')}:{p['package'].get('tool', 'package')}  "
                      f"proposed {p['proposed_at']}")
        elif o.cmd == "show":
            print(json.dumps(gate.pending(o.digest), indent=2, ensure_ascii=False))
        elif o.cmd == "approve":
            if o.check != o.digest[:8]:
                raise GateError("--check does not match the first 8 characters of the digest")
            rec = gate.approve(o.digest, o.by, o.quote)
            print(f"approved {o.digest[:8]} by {rec['approved_by']} at {rec['approved_at']}")
        elif o.cmd == "reject":
            gate.reject(o.digest, o.by, o.reason)
            print(f"rejected {o.digest[:8]}")
        return 0
    except (GateError, OSError, ValueError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
