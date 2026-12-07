"""MCP surface exposed to an orchestrator (Claude Code, Codex, OpenCode, ...)."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from .config import Settings
from .manager import Manager, ManagerError
from .permissions import trusted_summary
from .store import TERMINAL


INSTRUCTIONS = """\
Relaygent runs OpenCode/RAIN coding agents as background subagents. A typical
workflow is: spawn_agent for each independent piece of work, wait_for_agents,
then get_result. Use continue_agent to send a follow-up to an agent's exact
session. Agents run in the workspace you name and are independent processes.

Workers start with read and write access to their workspace only. Pass
read_paths, write_paths, shell_allowlist, or auto_approve to narrow or extend
that plan. Write paths also grant reads. The local owner's config.json `trusted`
block sets the outer boundary; a coordinator request outside it is rejected.
`auto_approve` defaults to true and only settles OpenCode permission prompts; it
never overrides an explicit deny. These are OpenCode permission rules, not an OS
sandbox: shell commands run with the host user's authority.

If a worker is denied, ask it for the DENIED report (attempted operation,
resource, necessity, minimum permission) and use continue_agent with revised
permissions only when the additional grant is genuinely needed.

Jobs live only as long as this MCP server. When the orchestrator exits the
server, running jobs are cancelled. Do not spawn work you expect to outlive
the session.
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
        version="0.2.0",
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
        read_paths: list[str] | None = None,
        write_paths: list[str] | None = None,
        auto_approve: bool | None = None,
        shell_allowlist: list[str] | None = None,
    ) -> dict[str, Any]:
        """Start a subagent in the background and return its job ID immediately.

        The prompt is delivered on stdin. `model` must be one of list_models.
        `workspace` defaults to the configured default workspace.

        Permissions default to read and write for the workspace. `read_paths`
        and `write_paths` are directory paths (absolute, or relative to the
        workspace); write paths also grant reads. `shell_allowlist` is a list of
        OpenCode shell command patterns such as "pytest *"; it is always capped
        by the local owner's trusted.shell_allowlist. `auto_approve` defaults to
        the local configuration (true unless changed) and only settles
        OpenCode prompts; it never overrides an explicit deny. Requests outside
        the trusted boundaries in config.json are rejected.

        These are OpenCode permission rules, not an OS sandbox. A worker can
        still use any shell command the local owner allows, and shell commands
        run with the host user's authority.
        """
        try:
            return await manager.spawn(
                prompt=prompt, model=model, label=label,
                workspace=workspace, timeout_seconds=timeout_seconds,
                read_paths=read_paths, write_paths=write_paths,
                auto_approve=auto_approve, shell_allowlist=shell_allowlist,
            )
        except ManagerError as error:
            raise guard(error) from None

    @server.tool()
    async def continue_agent(
        agent_id: str,
        prompt: str,
        timeout_seconds: int | None = None,
        read_paths: list[str] | None = None,
        write_paths: list[str] | None = None,
        auto_approve: bool | None = None,
        shell_allowlist: list[str] | None = None,
    ) -> dict[str, Any]:
        """Send a follow-up prompt to a finished agent's exact provider session.

        The original agent must have reported a session ID. This starts a new
        job that reuses that session; the same session is never run twice at
        once.

        Omitted permission arguments reuse the parent job's effective policy.
        Supplying any of them requests a revised policy, which is validated
        against the local trusted boundaries and recorded in job history. A
        worker cannot authorize permissions; only the coordinator can.
        """
        try:
            return await manager.continue_job(
                agent_id, prompt, timeout_seconds,
                read_paths=read_paths, write_paths=write_paths,
                auto_approve=auto_approve, shell_allowlist=shell_allowlist,
            )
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
        """Show settings, trusted permission boundaries, running count and startup reconciliation."""
        return {
            "home": str(settings.home),
            "default_model": settings.default_model,
            "default_workspace": str(settings.default_workspace),
            "default_timeout_seconds": settings.default_timeout_seconds,
            "max_concurrent": settings.max_concurrent,
            "auto_approve": settings.auto_approve,
            "trusted": trusted_summary(settings),
            "running": len(manager.tasks),
            "interrupted_on_startup": manager.interrupted,
            "logs_dir": str(settings.logs_dir),
        }

    return server
