import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path

from agentops import fixtures as F
from agentops.coord import Agent, LeadInbox, Role
from agentops.coord.a2a import task_view

HAS_SDK = importlib.util.find_spec("mcp") is not None


class A2AView(unittest.TestCase):
    def test_lead_lifecycle_maps_to_a2a_states(self):
        with tempfile.TemporaryDirectory() as td:
            inbox = LeadInbox(td)
            w = Agent("worker-1", Role.WORKER)
            lid = inbox.add(Agent("finder", Role.FINDER), F.LEAD_A, "demo")
            seen = [task_view(inbox, lid)["status"]["state"]]
            inbox.claim(w, lid)
            for st in ("qualified", "drafted", "sent"):
                inbox.mark(w, lid, st)
                seen.append(task_view(inbox, lid)["status"]["state"])
            self.assertEqual(seen, ["submitted", "working", "input-required", "completed"])
            self.assertEqual(task_view(inbox, lid)["metadata"]["owner"], "worker-1")


@unittest.skipUnless(HAS_SDK, "official MCP SDK not installed (optional: pip install mcp)")
class SdkServer(unittest.TestCase):
    def test_sdk_app_wraps_the_same_bridge(self):
        from agentops.bridge.sdk_server import build_app
        with tempfile.TemporaryDirectory() as td:
            app = build_app(F.make_home(Path(td) / "home"))
            self.assertEqual(app.bridge.call("mail_status")["mode"], "drafts")
            tools = asyncio.run(app.list_tools())
            self.assertEqual({t.name for t in tools}, {"mail_status", "mail_create_draft", "mail_send"})


if __name__ == "__main__":
    unittest.main()
