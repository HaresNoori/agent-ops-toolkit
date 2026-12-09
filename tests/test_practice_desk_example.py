"""The practice-desk worked example: the demo keeps its promise, and the documented 'Adapting' steps work
when run as separate processes (gateway, approver CLI, agent client)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
TEMPLATE = ROOT / "examples" / "practice_desk" / "gateway.json"


def run(*args, **kw):
    return subprocess.run([PY, "-B", *args], capture_output=True, text=True, timeout=120, cwd=ROOT, **kw)


class Demo(unittest.TestCase):
    def test_demo_runs_one_approved_action_and_refuses_the_rest(self):
        p = run("examples/practice_desk_demo.py")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for line in ("REFUSED agent tries to run it without approval",
                     "REFUSED wipe the work queue",
                     "REFUSED execute again (retry or replay): digest already used",
                     "REFUSED execute the new request on the old approval's authority",
                     "side effects that actually ran: 1 (['create'])"):
            self.assertIn(line, p.stdout)
        self.assertIn("Gateway and approver share one key file", p.stdout)


class Template(unittest.TestCase):
    def test_template_matches_the_toy_upstream(self):
        cfg = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        self.assertTrue((ROOT / cfg["command"][1]).exists())
        offered = {"list_tickets", "create_ticket", "close_ticket", "purge_all"}
        self.assertLessEqual(set(cfg["pass_through"]) | set(cfg["deny"]), offered)
        self.assertEqual(cfg["pass_through"], ["list_tickets"])


class AdaptingSteps(unittest.TestCase):
    """Follows docs/WORKED_EXAMPLE_SME.md 'Adapting it to your own system', step by step."""

    def rpc(self, gw, rid, method, params=None):
        gw.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}) + "\n")
        gw.stdin.flush()
        reply = json.loads(gw.stdout.readline())
        return reply["result"]

    def call(self, gw, rid, tool, args):
        r = self.rpc(gw, rid, "tools/call", {"name": tool, "arguments": args})
        return r, json.loads(r["content"][0]["text"])

    def test_documented_steps_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            gate, keyf, log = td / "gate", td / "secret" / "approver.key", td / "effects.log"
            # step 1: copy the config and point `command` at the server (here: the toy server, absolute paths)
            cfg = json.loads(TEMPLATE.read_text(encoding="utf-8"))
            cfg["command"] = [PY, str(ROOT / "examples" / "ticket_server.py"), "--log", str(log)]
            (td / "gateway.json").write_text(json.dumps(cfg), encoding="utf-8")
            # step 3: create the key with the documented command
            p = run("-m", "agentops.gate.cli", "--root", str(gate), "--key-file", str(keyf), "init-key")
            self.assertEqual(p.returncode, 0, p.stderr)
            # step 4: start the gateway with the documented command
            gw = subprocess.Popen([PY, "-B", "-m", "agentops.adapters.mcp_gateway", "--config", str(td / "gateway.json"),
                                   "--gate-root", str(gate), "--key-file", str(keyf)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8", cwd=ROOT)
            try:
                self.rpc(gw, 1, "initialize", {"protocolVersion": "2024-11-05"})
                names = {t["name"] for t in self.rpc(gw, 2, "tools/list")["tools"]}
                self.assertNotIn("purge_all", names)                      # step 2: deny hides the tool
                self.assertTrue({"list_tickets", "create_ticket", "gate_execute"} <= names)
                r, body = self.call(gw, 3, "list_tickets", {})            # step 2: pass_through runs at once
                self.assertFalse(r["isError"])
                r, body = self.call(gw, 4, "create_ticket", {"title": "Client 3: missing statements"})
                digest = body["digest"]
                self.assertEqual(body["status"], "approval_required")
                r, _ = self.call(gw, 5, "gate_execute", {"digest": digest})
                self.assertTrue(r["isError"])                             # not approved yet
                self.assertFalse(log.exists())
                # step 5: the approver, in a separate process: list, show, approve with the retyped prefix
                base = ["-m", "agentops.gate.cli", "--root", str(gate), "--key-file", str(keyf)]
                lst = run(*base, "list")
                self.assertIn(digest[:8], lst.stdout)
                # the doc's route to the full digest, using only what the doc shows: `list` gives the first 8
                # characters, the folder state/gate/pending holds one file named <64 characters>.json per request
                first8 = lst.stdout.split()[0]
                names = [f.name[:-5] for f in (gate / "pending").iterdir() if f.name.startswith(first8)]
                self.assertEqual(len(names), 1)
                self.assertEqual(len(names[0]), 64)
                self.assertEqual(names[0], digest)
                digest_from_doc = names[0]
                shown = run(*base, "show", digest_from_doc)
                self.assertIn("Client 3: missing statements", shown.stdout)
                wrong = run(*base, "approve", digest_from_doc, "--by", "manager", "--quote", "yes", "--check", "00000000")
                self.assertNotEqual(wrong.returncode, 0)                  # a wrong retyped prefix is refused
                ok = run(*base, "approve", digest_from_doc, "--by", "manager", "--quote", "yes, raise it",
                         "--check", first8)
                self.assertEqual(ok.returncode, 0, ok.stderr)
                r, _ = self.call(gw, 6, "gate_execute", {"digest": digest})
                self.assertFalse(r["isError"])
                r, body = self.call(gw, 7, "gate_execute", {"digest": digest})
                self.assertTrue(r["isError"])                             # replay refused
                self.assertIn("already used", body["reason"])
                rows = [json.loads(x) for x in log.read_text().splitlines()]
                self.assertEqual([x["op"] for x in rows], ["create"])
            finally:
                gw.stdin.close()
                gw.wait(timeout=30)
                gw.stdout.close()
                gw.stderr.close()


if __name__ == "__main__":
    unittest.main()
