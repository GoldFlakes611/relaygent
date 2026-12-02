# Relaygent

A small MCP server that lets **Claude Code act as a coordinator** and run
**OpenCode / RAIN models as subagents**.

It exposes nine MCP tools for spawning background coding agents, waiting on
them, reading results, following up in the same provider session, and
cancelling them. State is a single SQLite file; logs are plain JSONL. There is
no daemon, broker, custom IPC layer, or verifier gate.

This is a deliberate rewrite of an earlier, heavily over-engineered attempt.
That version was blocked at its P2 gate and had no MCP or real adapters yet; it
was removed after this implementation replaced it.

**New here? Read [GUIDE.md](GUIDE.md) for the full setup, workflows and tool
reference.** This README is the quick reference.

## How it works

```
Claude Code (MCP client)
        |
        | stdio MCP
        v
relaygent serve  ── owns ──> opencode run --format json --model rain/...
                                    |
                                    +──> one process group per subagent
```

- The MCP server process is the single owner of its subagents.
- Each agent is one `opencode run` process (through the configured launcher).
  The prompt is written to stdin, never to argv.
- OpenCode's JSONL records are parsed into text, tool, step, usage and error
  events. Final text and usage are stored with the job.
- Jobs run concurrently, up to `max_concurrent`.
- `continue_agent` starts a new run with `--session <observed-id>`.
- A clean server shutdown cancels running agents. If the server dies, the next
  start marks unfinished jobs `interrupted`; jobs are never auto-rerun.
- There is intentionally no detached execution: a subagent cannot outlive the
  MCP server.

## Install

```sh
cd /Users/justin/agent-tools/relaygent
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/relaygent init      # writes ~/.relaygent/config.json
.venv/bin/relaygent doctor    # checks launchers and paths
```

`pip install -e .` is the only install step; the runtime dependency is the
official MCP Python SDK (`mcp==2.3.0`).

## Configure

`~/.relaygent/config.json` (override the directory with `RELAYGENT_HOME`):

```json
{
  "default_model": "rain/api-deepseek-4.1-flash",
  "default_workspace": "~/relaygent-workspace",
  "default_timeout_seconds": 1800,
  "max_concurrent": 4,
  "auto_approve": false,
  "models": {
    "rain/api-glm-5.3-flash": ["~/.local/bin/rain-opencode"],
    "rain/api-deepseek-4.1-flash": ["~/.local/bin/rain-opencode"],
    "rain/api-muse-glimmer-30b": ["~/.local/bin/rain-opencode"],
    "anthropic/claude-sonnet-4-5": ["opencode"]
  }
}
```

- `models` is an allowlist. A model ID not listed here is rejected.
- Each value is the argv prefix used to launch OpenCode. `rain-opencode`
  already adds `--standalone`; a plain `opencode` launcher gets it
  automatically.
- Add any other OpenCode provider/model the same way.
- `default_workspace` is where agents run unless a tool call names another
  directory.

## Register with Claude Code

```sh
claude mcp add relaygent -- /Users/justin/agent-tools/relaygent/.venv/bin/relaygent serve
```

Use `-s user` to make it available in every project. If you use a non-default
home:

```sh
claude mcp add relaygent -e RELAYGENT_HOME=/path/to/home -- \
  /Users/justin/agent-tools/relaygent/.venv/bin/relaygent serve
```

Check it:

```sh
claude mcp list
```

## Tools

| Tool | Purpose |
| --- | --- |
| `spawn_agent` | Start a background agent. Returns its ID immediately. |
| `list_agents` | List jobs, newest first; optional status filter. |
| `get_agent` | Status, session ID, usage, recent events, optional output tail. |
| `wait_for_agents` | Wait for all/any specified (or all unfinished) agents. |
| `get_result` | Final text, outcome, exit code, usage for a finished agent. |
| `continue_agent` | Follow-up prompt in the same OpenCode session. |
| `cancel_agent` | SIGTERM the agent's process group, then SIGKILL. |
| `list_models` | Configured model allowlist. |
| `server_status` | Limits, paths, running count, startup reconciliation. |

Typical coordinator loop in Claude Code:

1. Split the work into independent pieces.
2. Call `spawn_agent` once per piece with `label` and `model`.
3. Call `wait_for_agents` in bounded calls (60 seconds each; repeat if it
   times out).
4. Call `get_result` for each, then `list_agents` for anything still running.
5. Use `continue_agent` only when the agent reported a session ID.

## Storage and logs

```
~/.relaygent/
  config.json          # trusted configuration
  relaygent.db         # jobs, events, output, usage (SQLite, WAL)
  logs/<job>.jsonl     # raw OpenCode output, capped at 10 MB
  logs/<job>.stderr    # capped at 2 MB
```

`get_agent` returns summarized events; the raw JSONL is always in `logs/` for
debugging.

## Limitations and safety

- **Not a sandbox.** The configured workspace only selects the child's working
  directory. An agent with shell tools can still read or write anything your
  user can. Use trusted scratch workspaces.
- **Environment inheritance.** Subagents inherit the server's environment,
  including any provider credentials already exported there. RAIN credentials
  stay inside `rain-opencode` and its Keychain lookup; Relaygent never reads or
  logs them.
- **Session continuation is best-effort.** OpenCode accepts `--session` and can
  create a missing session with that ID. Relaygent only passes IDs it observed,
  but a provider-side deleted session is not detectable in advance.
- **Permission prompts are rejected by default.** Relaygent passes no
  `--auto` flag unless `"auto_approve": true` is set in trusted configuration.
  OpenCode's headless mode auto-rejects permission requests, so an agent
  cannot perform an action that needs interactive approval. `auto_approve`
  is a deliberate bypass of those prompts; use it only in trusted scratch
  workspaces. Configure a vetted OpenCode worker profile for finer control.
- **Clean shutdown only.** Killing the MCP server with SIGKILL leaves child
  processes. The next start marks their jobs `interrupted` but cannot safely
  kill or adopt them.
- No automatic retries, recursive agent spawning, or peer-to-peer messaging.

## Tests

All tests use a fake `opencode` and spend no inference quota:

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tests/smoke_mcp.py   # real MCP stdio handshake
```

A live OpenCode/RAIN smoke test is intentionally separate and spends quota:

```sh
RELAYGENT_LIVE=1 .venv/bin/python tests/live_smoke.py
```

Live checks were run on 2026-12-02 with `rain/api-deepseek-4.1-flash`,
including one full MCP stdio round trip; both returned the expected text with
exit 0. Full details: [TESTS.md](TESTS.md).
