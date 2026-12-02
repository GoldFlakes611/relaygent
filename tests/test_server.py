import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

from relaygent.config import Settings
from relaygent.manager import Manager
from relaygent.server import build_server


FAKE = str(Path(__file__).with_name("fake_opencode.py"))


class ServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        home = Path(self.temp.name) / "home"
        workspace = Path(self.temp.name) / "work"
        home.mkdir()
        workspace.mkdir()
        self.settings = Settings(
            home=home,
            models={"fake/model": (sys.executable, FAKE)},
            default_model="fake/model",
            default_workspace=workspace,
            default_timeout_seconds=30,
            max_concurrent=4,
        )
        self.manager = Manager(self.settings)
        self.server = build_server(self.manager, self.settings)

    async def asyncTearDown(self):
        await self.manager.shutdown()
        self.temp.cleanup()

    async def test_tool_names(self):
        names = {tool.name for tool in await self.server.list_tools()}
        self.assertEqual(names, {
            "spawn_agent", "continue_agent", "list_agents", "get_agent",
            "wait_for_agents", "get_result", "cancel_agent", "list_models",
            "server_status",
        })

    async def test_spawn_and_result_via_tools(self):
        spawned = await self.server.call_tool(
            "spawn_agent", {"prompt": "hello", "label": "beta"},
        )
        payload = spawned.structured_content or {}
        result = payload.get("result", payload)
        agent_id = result["id"]
        waited = await self.server.call_tool(
            "wait_for_agents", {"agent_ids": [agent_id], "timeout_seconds": 20},
        )
        waited_payload = waited.structured_content or {}
        self.assertFalse(waited_payload.get("result", waited_payload)["timed_out"])
        got = await self.server.call_tool("get_result", {"agent_id": agent_id})
        got_payload = got.structured_content or {}
        final = got_payload.get("result", got_payload)
        self.assertEqual(final["output"], "Hello world")
        self.assertEqual(final["status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
