"""End-to-end MCP stdio smoke test using the fake launcher."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
FAKE = str(ROOT / "tests" / "fake_opencode.py")


async def main() -> int:
    temp = tempfile.TemporaryDirectory()
    home = Path(temp.name) / "home"
    work = Path(temp.name) / "work"
    home.mkdir()
    work.mkdir()
    (home / "config.json").write_text(json.dumps({
        "default_model": "fake/model",
        "default_workspace": str(work),
        "default_timeout_seconds": 30,
        "max_concurrent": 2,
        "models": {"fake/model": [sys.executable, FAKE]},
    }))
    env = dict(os.environ, RELAYGENT_HOME=str(home), PYTHONUNBUFFERED="1")
    params = StdioServerParameters(
        command=str(ROOT / ".venv" / "bin" / "python"),
        args=["-m", "relaygent", "serve"],
        env=env,
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            print("tools:", names)
            assert names == sorted([
                "spawn_agent", "continue_agent", "list_agents", "get_agent",
                "wait_for_agents", "get_result", "cancel_agent", "list_models",
                "server_status",
            ])
            spawn = await session.call_tool("spawn_agent", {"prompt": "hi", "label": "smoke"})
            print("spawn:", spawn.structured_content)
            agent_id = spawn.structured_content["id"]
            wait = await session.call_tool(
                "wait_for_agents", {"agent_ids": [agent_id], "timeout_seconds": 20},
            )
            print("wait:", wait.structured_content["timed_out"])
            result = await session.call_tool("get_result", {"agent_id": agent_id})
            print("result:", json.dumps(result.structured_content))
            assert result.structured_content["output"] == "Hello world"
    temp.cleanup()
    print("MCP smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
