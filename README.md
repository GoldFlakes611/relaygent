# Relaygent

A small MCP server that lets **any MCP-capable orchestrator** (Claude Code,
Codex CLI, OpenCode, Antigravity, or another stdio client) run
**OpenCode / RAIN models as subagents**.

It exposes nine MCP tools for spawning background coding agents, waiting on
them, reading results, following up in the same provider session, and
cancelling them. Each worker gets a generated OpenCode permission policy with
read/write directory grants that the local owner can bound. State is a single
SQLite file; logs are plain JSONL. There is no daemon, broker, custom IPC
layer, or verifier gate.

This is a deliberate rewrite of an earlier, heavily over-engineered attempt.
That version was blocked at its P2 gate and had no MCP or real adapters yet; it
was removed after this implementation replaced it.

**New here? Read [GUIDE.md](GUIDE.md) for the full setup, workflows and tool
reference.** This README is the quick reference.

## How it works

```
Claude Code / Codex / OpenCode (MCP client)
        |
        | stdio MCP
        v
relaygent serve  ── owns ──> opencode run --format json --model rain/...
                                    |
                                    +──> per-job OpenCode config + process group
```

- The MCP server process is the single owner of its subagents.
- Before launch, Relaygent writes `~/.relaygent/workers/<job>/opencode.json`
  with an ordered permission policy for that job. The worker runs with
  `OPENCODE_CONFIG_DIR` pointing there and project config disabled, so it does
  not inherit your global MCP servers or agents.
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
.venv/bin/relaygent doctor    # checks launchers, paths and trusted boundaries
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
  "auto_approve": true,
  "trusted": {
    "project_roots": ["~/relaygent-workspace"],
    "read_roots": [],
    "write_roots": [],
    "protected_paths": [
      "~/.ssh", "~/.aws", "~/.gnupg", "~/.netrc",
      "~/.config/opencode", "~/.local/share/opencode",
      "~/.relaygent", "~/Library/Keychains", "/etc"
    ],
    "shell_allowlist": []
  },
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
  automatically. A custom wrapper must add `--standalone` itself, because the
  per-worker config isolation depends on it.
- `default_workspace` is where agents run unless a tool call names another
  directory. If you change it after `relaygent init`, update
  `trusted.project_roots` too; an explicit `trusted` block is not re-derived
  from the new workspace.
- `auto_approve` defaults to `true` in a fresh config. It passes `--auto`,
  which settles OpenCode `ask` prompts only; it never overrides an explicit
  deny. An existing config with `"auto_approve": false` keeps that value until
  you change it.
- `trusted` is the local owner's outer boundary. `project_roots` limits which
  workspaces may be used; an empty list removes that outer workspace
  restriction, so keep it non-empty. `read_roots` and `write_roots` narrow the
  directories a coordinator may grant; leave them empty to use `project_roots`.
  `protected_paths` are always denied and cannot be granted, even if they sit
  inside a root. `shell_allowlist` is the maximum set of shell patterns a
  coordinator may grant; `[]` disables shell access entirely.

### Per-worker permissions

`spawn_agent` accepts `read_paths`, `write_paths`, `auto_approve`, and
`shell_allowlist`.

- The default is read **and** write access to the workspace, no shell.
- Paths are existing directories, absolute or relative to the workspace. Write
  paths also grant reads. Pass `[]` to grant none.
- Requests outside `trusted` roots, ancestors of the workspace, or overlapping
  a protected path are rejected before the worker starts.
- The generated document starts with a broad deny and adds only the requested
  paths and tools. OpenCode evaluates the ordered list last-match-wins.
- Relaygent also allows `todowrite`, and enables `glob`/`grep` only when the
  whole workspace is readable. It never copies MCP servers, plugins, or agent
  definitions into the worker config.
- A denied worker is instructed to report the attempted operation, resource,
  necessity, and minimum additional permission. Use `continue_agent` to grant a
  revised policy; omitted permission arguments reuse the parent's effective
  policy. Revisions are re-validated and recorded in job history.

**These are OpenCode permission rules, not an OS sandbox.** See
[Limitations and safety](#limitations-and-safety).

## Register with a coordinator

Claude Code:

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

Codex CLI, OpenCode (`opencode mcp add`, project-scoped) and Antigravity
(`mcp_config.json`) work too. Tested: Claude Code 2.1.326 and Codex CLI 0.173.0
end to end, OpenCode 2.4.x cold (`opencode run --standalone`) and warm (2.4.3
interop baseline; 2.4.5 for the v0.2.0 permission checks).
Antigravity is documented but untested because the CLI rejected this machine's
account. Full per-client instructions, the OpenCode startup and lifecycle
notes, and worker isolation notes are in
[GUIDE.md](GUIDE.md#4-register-with-an-orchestrator).

### OpenCode lifecycle note

OpenCode 2.x keeps a background service alive across CLI invocations. Commands
such as `opencode mcp add`, `opencode mcp list`, or `opencode debug config` in
an orchestrator project can connect Relaygent through that service and leave
the server running after the command returns, holding the
`~/.relaygent/relaygent.lock`. This is OpenCode's process lifetime, not a
Relaygent daemon. Headless orchestration with `opencode run --standalone` exits
cleanly and releases the lock. If a status check leaves a server behind, run
`opencode service restart` (or stop the project that owns it) before starting
another Relaygent server.

## Tools

| Tool | Purpose |
| --- | --- |
| `spawn_agent` | Start a background agent with an optional permission plan. Returns its ID immediately. |
| `list_agents` | List jobs, newest first; optional status filter. |
| `get_agent` | Status, session ID, usage, effective permissions, recent events, optional output tail. |
| `wait_for_agents` | Wait for all/any specified (or all unfinished) agents. |
| `get_result` | Final text, outcome, exit code, usage for a finished agent. |
| `continue_agent` | Follow-up prompt in the same OpenCode session, optionally revising permissions. |
| `cancel_agent` | SIGTERM the agent's process group, then SIGKILL. |
| `list_models` | Configured model allowlist. |
| `server_status` | Limits, paths, trusted boundaries, running count, startup reconciliation. |

Typical coordinator loop:

1. Split the work into independent pieces.
2. Call `spawn_agent` once per piece with `label`, `model`, and only the
   permissions that piece needs.
3. Call `wait_for_agents` in bounded calls (60 seconds each; repeat if it
   times out).
4. Call `get_result` for each, then `list_agents` for anything still running.
5. Use `continue_agent` only when the agent reported a session ID or needs a
   permission revision after a denial.

## Storage and logs

```
~/.relaygent/
  config.json                    # trusted configuration
  relaygent.db                   # jobs, events, output, usage, permissions
  relaygent.lock                 # one server per home
  workers/<job>/opencode.json    # generated, isolated worker config
  logs/<job>.jsonl               # raw OpenCode output, capped at 10 MB
  logs/<job>.stderr              # capped at 2 MB
```

`get_agent` returns summarized events and the effective permission payload; the
raw JSONL is always in `logs/` for debugging.

## Limitations and safety

- **Not a sandbox.** The permission policy is enforced by OpenCode inside the
  worker; it is not an OS-level sandbox. A worker with any shell grant runs with
  your full user authority.
- **Shell allowlists bypass path rules.** OpenCode checks the shell command
  string, not every file the command touches. If the owner allows `cat *`, a
  worker can `cat` a file outside its granted read paths. Keep the trusted shell
  allowlist narrow; `[]` (the default) disables shell.
- **Glob/grep are pattern-scoped.** OpenCode checks the search pattern and
  external-directory boundary, not each result file's read rule. Relaygent only
  enables them when the whole workspace is readable and denies `..` patterns.
- **Symlinks are followed lexically.** A symlink inside an allowed directory
  can point outside the granted tree; OpenCode does not resolve the target
  before matching the path rule. Avoid untrusted symlinks in workspaces. This
  was confirmed with a live worker.
- **Path spelling matters.** Relative paths are supported, but aliases such as
  `/var/...` versus the canonical `/private/var/...` on macOS may be treated as
  external and denied. Use canonical paths when you grant or request them.
- **Environment inheritance.** Subagents inherit the server's environment,
  including any provider credentials already exported there. RAIN credentials
  stay inside `rain-opencode` and its Keychain lookup; Relaygent never reads or
  logs them.
- **Session continuation is best-effort.** OpenCode accepts `--session` and can
  create a missing session with that ID. Relaygent only passes IDs it observed,
  but a provider-side deleted session is not detectable in advance.
- **Clean shutdown only.** Killing the MCP server with SIGKILL leaves child
  processes. The next start marks their jobs `interrupted` but cannot safely
  kill or adopt them. OpenCode's background service can also keep an MCP
  server alive after the CLI command that started it exits; see the lifecycle
  note above.
- No automatic retries, recursive agent spawning, or peer-to-peer messaging.

## Tests

All default tests use a fake `opencode` and spend no inference quota. The
v0.2.0 suite has **46 tests**:

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tests/smoke_mcp.py   # real MCP stdio handshake
.venv/bin/python -m compileall -q src tests
.venv/bin/relaygent doctor
```

Live OpenCode/RAIN checks are intentionally separate and spend quota:

```sh
RELAYGENT_LIVE=1 .venv/bin/python tests/live_smoke.py
RELAYGENT_LIVE=1 .venv/bin/python tests/live_lifecycle.py
```

`live_lifecycle.py` exercises a real cancellation and a two-second deadline.
Both are bounded and use the configured model/workspace.

The v0.2.0 permission model was verified with real OpenCode 2.4.5 tool calls
and temp fixtures. Full results, including the shell and symlink gaps above,
are in [TESTS.md](TESTS.md).
