"""MCP surface exposed to the coordinator (for example Claude Code)."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from .config import Settings
from .manager import Manager, ManagerError
from .store import TERMINAL


INSTRUCTIONS = """\
Relaygent runs OpenCode/RAIN coding agents as background subagents. A typical
workflow is: spawn_agent for each independent piece of work, wait_for_agents,
then get_result. Use continue_agent to send a follow-up to an agent's exact
session. Agents run in the workspace you name and are independent processes.

Jobs live only as long as this MCP server. When Claude Code exits the server,
running jobs are cancelled. Do not spawn work you expect to outlive the
session.
"""


def _status_summary(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": job["id"],
        "label": job["label"],
        "status": job["status"],
        "model": job["model"],
        "session_id": job["session_id"],
        "exit_code": job["exit_code"],
        "error": job["error"],
    }


def build_server(manager: Manager, settings: Settings) -> MCPServer:
    server = MCPServer(
        "relaygent",
        instructions=INSTRUCTIONS,
        version="0.1.0",
    )

    def guard(error: ManagerError) -> ValueError:
        return ValueError(str(error))

    @server.tool()
    async def spawn_agent(
        prompt: str,
        model: str | None = None,
        label: str | None = None,
        workspace: str | None = None,
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Start a subagent in the background and return its job ID immediately.

        The prompt is delivered on stdin. `model` must be one of list_models.
        `workspace` defaults to the configured default workspace. Use
        wait_for_agents or get_result to collect the answer.
        """
        try:
            return await manager.spawn(
                prompt=prompt, model=model, label=label,
                workspace=workspace, timeout_seconds=timeout_seconds,
            )
        except ManagerError as error:
            raise guard(error) from None

    @server.tool()
    async def continue_agent(
        agent_id: str,
        prompt: str,
        timeout_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Send a follow-up prompt to a finished agent's exact provider session.

        The original agent must have reported a session ID. This starts a new
        job that reuses that session; the same session is never run twice at
        once.
        """
        try:
            return await manager.continue_job(agent_id, prompt, timeout_seconds)
        except ManagerError as error:
            raise guard(error) from None

    @server.tool()
    async def list_agents(
        status: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """List subagent jobs, newest first. Optionally filter by status.

        Statuses: queued, running, succeeded, failed, cancelled, timed_out,
        interrupted.
        """
        if status and status not in TERMINAL and status not in ("queued", "running"):
            raise ValueError("unknown status filter")
        agents = manager.list(status=status, limit=limit)
        return {"agents": agents, "count": len(agents)}

    @server.tool()
    async def get_agent(
        agent_id: str,
        event_limit: int = 20,
        output_chars: int = 0,
    ) -> dict[str, Any]:
        """Return one agent's status, session, usage, recent events and error.

        Set output_chars above zero to include the final text (the last N
        characters). Events summarize tools, steps and provider errors; raw
        JSONL is in the log file under the Relaygent home directory.
        """
        try:
            if output_chars < 0 or output_chars > 1_000_000:
                raise ValueError("output_chars must be between 0 and 1000000")
            return manager.snapshot(agent_id, events=event_limit, output_chars=output_chars)
        except ManagerError as error:
            raise guard(error) from None

    @server.tool()
    async def wait_for_agents(
        agent_ids: list[str] | None = None,
        timeout_seconds: int = 60,
        mode: str = "all",
    ) -> dict[str, Any]:
        """Wait until all (or any) selected agents finish, or the timeout expires.

        With no agent_ids, waits for every currently unfinished agent. Returns
        `timed_out` plus the current status of each agent. Calls are bounded
        (60 seconds by default); call again to keep waiting.
        """
        try:
            return await manager.wait(agent_ids, timeout_seconds, mode)
        except ManagerError as error:
            raise guard(error) from None

    @server.tool()
    async def get_result(
        agent_id: str,
        max_chars: int = 20000,
    ) -> dict[str, Any]:
        """Return a finished agent's final text and outcome.

        `max_chars` keeps the tail of long output. The result also includes
        status, exit code, error, usage and session ID.
        """
        if max_chars < 1 or max_chars > 1_000_000:
            raise ValueError("max_chars must be between 1 and 1000000")
        try:
            snapshot = manager.snapshot(agent_id, events=10, output_chars=max_chars)
        except ManagerError as error:
            raise guard(error) from None
        if snapshot["status"] not in TERMINAL:
            raise ValueError(f"agent is still {snapshot['status']}; wait for it first")
        return snapshot

    @server.tool()
    async def cancel_agent(agent_id: str) -> dict[str, Any]:
        """Ask an agent to stop. Sends SIGTERM to its process group, then SIGKILL."""
        try:
            return await manager.cancel(agent_id)
        except ManagerError as error:
            raise guard(error) from None

    @server.tool()
    async def list_models() -> dict[str, Any]:
        """List configured model IDs and the command used to launch each."""
        return {
            "default_model": settings.default_model,
            "models": {
                name: {"launcher": argv[0], "argv": list(argv)}
                for name, argv in settings.models.items()
            },
        }

    @server.tool()
    async def server_status() -> dict[str, Any]:
        """Show Relaygent settings, running job count and startup reconciliation."""
        return {
            "home": str(settings.home),
            "default_model": settings.default_model,
            "default_workspace": str(settings.default_workspace),
            "default_timeout_seconds": settings.default_timeout_seconds,
            "max_concurrent": settings.max_concurrent,
            "auto_approve": settings.auto_approve,
            "running": len(manager.tasks),
            "interrupted_on_startup": manager.interrupted,
            "logs_dir": str(settings.logs_dir),
        }

    return server
