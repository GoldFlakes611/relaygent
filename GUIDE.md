# Relaygent user guide

Relaygent is a small MCP server that lets one agent coordinate several
OpenCode agents. The intended setup is:

- **Claude Code** is the coordinator. It talks to Relaygent over MCP.
- **Relaygent** owns the subagent processes, state and logs.
- **OpenCode** runs each subagent, using either a normal OpenCode provider or
  a RAIN model through `rain-opencode`.

The coordinator asks Relaygent to start work, waits for it, reads results, and
can send follow-ups. Relaygent does not do inference itself.

---

## 1. Requirements

- macOS or Linux
- Python 3.11+
- OpenCode 2.x (`opencode` on `PATH`)
- For RAIN models: the `rain-opencode` launcher, normally at
  `~/.local/bin/rain-opencode`
- Claude Code, for the coordinator experience

Everything is local. There is no network listener, account, or service to run.

---

## 2. Install

```sh
cd /Users/justin/agent-tools/relaygent
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/relaygent init
.venv/bin/relaygent doctor
```

`init` creates:

```
~/.relaygent/config.json        # trusted configuration
~/relaygent-workspace/          # default scratch workspace
```

`doctor` prints the resolved paths, model launchers and whether each launcher
is executable. It exits non-zero if a launcher is missing.

If you prefer a different home:

```sh
export RELAYGENT_HOME=/path/to/relaygent-home
.venv/bin/relaygent init
```

`RELAYGENT_HOME` must also be set when Claude Code launches the server.

---

## 3. Configure

Edit `~/.relaygent/config.json`:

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

| Key | Meaning |
| --- | --- |
| `default_model` | Model used when `spawn_agent` omits one. Must exist in `models`. |
| `default_workspace` | Working directory for agents when a call omits one. |
| `default_timeout_seconds` | Per-agent deadline. 1800 = 30 minutes. |
| `max_concurrent` | Maximum simultaneously running agents. |
| `auto_approve` | Passes `--auto` to OpenCode. Off by default. |
| `models` | Allowlist mapping model ID to launcher argv. |

**Important:** `models` is an allowlist, not a discovery mechanism. Adding a
model means adding its provider/model ID here. Entries beginning with
`rain/` normally use `rain-opencode`; other OpenCode providers use `opencode`.

`rain-opencode` already adds `--standalone`. If you point an entry at a plain
`opencode` binary, Relaygent adds `--standalone` automatically so workers do
not share the background server.

### About `auto_approve`

By default Relaygent passes no `--auto`. OpenCode's non-interactive mode
auto-rejects permission requests, so an agent cannot perform an action that
needs interactive approval.

Set `"auto_approve": true` only in a trusted scratch workspace. It lets the
agent approve its own permission requests. This is a real reduction in
safety; it is not needed for read-only research or analysis.

---

## 4. Register with Claude Code

```sh
claude mcp add relaygent -- \
  /Users/justin/agent-tools/relaygent/.venv/bin/relaygent serve
```

Add `-s user` to make it available in every project:

```sh
claude mcp add -s user relaygent -- \
  /Users/justin/agent-tools/relaygent/.venv/bin/relaygent serve
```

With a custom home:

```sh
claude mcp add relaygent \
  -e RELAYGENT_HOME=/path/to/relaygent-home -- \
  /Users/justin/agent-tools/relaygent/.venv/bin/relaygent serve
```

Verify:

```sh
claude mcp list
```

Inside Claude Code, `/mcp` should show `relaygent` and its nine tools.

> The MCP server is started by Claude Code. When that server exits, its
> running subagents are cancelled. Do not expect work to survive closing the
> Claude Code session.

---

## 5. First delegation

Ask Claude Code for parallel work explicitly. For example:

> Use relaygent. Spawn two agents:
> 1. Read `src/auth/` and summarize how login works.
> 2. Read `src/billing/` and list every call into the payment provider.
>
> Run both at the same time, wait for them, then give me a combined summary.

Claude Code will typically:

1. Call `list_models` (optional) and `server_status`.
2. Call `spawn_agent` twice, once per task.
3. Call `wait_for_agents` with both IDs (bounded, repeated if needed).
4. Call `get_result` for each agent.
5. Synthesize the answers itself.

Relaygent does not merge answers itself. The coordinator owns synthesis.

### A good spawn prompt

A subagent does not see the coordinator's conversation. Include everything it
needs:

- the exact workspace/task,
- files or directories to inspect,
- the required output format,
- constraints ("do not modify files", "report file:line evidence"),
- what "done" looks like.

Bad: `"look at the bug"`

Better: `"In /path/to/repo, inspect src/auth/session.py and tests/test_auth.py.
Explain why expired sessions are still accepted. Do not modify files. Report
file:line evidence and a proposed fix."`

---

## 6. Common workflows

### Parallel exploration

```
spawn_agent(prompt=..., label="auth-reader", workspace="/repo")
spawn_agent(prompt=..., label="billing-reader", workspace="/repo")
wait_for_agents(agent_ids=[a, b], timeout_seconds=60)
get_result(agent_id=a)
get_result(agent_id=b)
```

### Wait for whichever finishes first

```
wait_for_agents(agent_ids=[a, b, c], mode="any", timeout_seconds=60)
```

Use this to stream progress: wait `any`, read the finished one, then wait again
for the rest.

### Follow-up in the same session

```
continue_agent(agent_id=a, prompt="Now check the refresh-token path too.")
```

This starts a new job that reuses the original OpenCode session ID. The new
job has its own ID and its own result; `continued_from` points at the parent.
Only one run may use a given session at a time.

### Cancel

```
cancel_agent(agent_id=a)
```

Relaygent sends SIGTERM to the agent's process group, then SIGKILL after three
seconds. A cancelled job keeps its partial output and events.

### Implementation plus review

A practical two-stage pattern:

1. Spawn an implementer in a scratch copy or dedicated worktree.
2. Wait for success.
3. Spawn a reviewer in the same workspace with a different model.
4. Compare their reports in the coordinator.

Do not run two agents that edit the same files concurrently unless you have
arranged separate worktrees. Relaygent does not lock workspaces.

---

## 7. Tool reference

### `spawn_agent`

| Argument | Type | Notes |
| --- | --- | --- |
| `prompt` | string | Required. Delivered on stdin. |
| `model` | string | Optional. Must be in the allowlist. |
| `label` | string | Optional human-readable name. |
| `workspace` | string | Optional directory. Defaults to config. |
| `timeout_seconds` | integer | Optional deadline, 1–86400. |

Returns immediately with a job snapshot (`id`, `status: "queued"`, ...).

### `list_agents`

Arguments: optional `status`, `limit` (default 50).
Statuses: `queued`, `running`, `succeeded`, `failed`, `cancelled`,
`timed_out`, `interrupted`.

### `get_agent`

Arguments: `agent_id`, optional `event_limit` (default 20), optional
`output_chars` (default 0).

Returns status, model, workspace, session ID, exit code, error, usage, log
paths and summarized events. Set `output_chars` to include a tail of the final
text.

### `wait_for_agents`

Arguments: optional `agent_ids`, `timeout_seconds` (default 60), `mode`
(`"all"` or `"any"`).

If `agent_ids` is omitted, waits for every unfinished agent. Always check
`timed_out`; a timeout is not a failure, just a still-running job.

### `get_result`

Arguments: `agent_id`, optional `max_chars` (default 20000).

Requires a finished job. Returns the final text plus outcome and usage. Use
`get_agent` while the job is still running.

### `continue_agent`

Arguments: `agent_id`, `prompt`, optional `timeout_seconds`.

Requires a finished agent with a session ID and no other active run on that
session. Creates a new job.

### `cancel_agent`

Argument: `agent_id`. Idempotent for already-finished jobs.

### `list_models`

Returns the configured allowlist and each launcher argv.

### `server_status`

Returns home, paths, default model/workspace/timeout, concurrency limit,
number of running jobs, and how many orphaned jobs were marked interrupted at
startup.

---

## 8. Reading results

`get_result` returns:

```json
{
  "status": "succeeded",
  "output": "relaygent ok",
  "session_id": "ses_...",
  "exit_code": 0,
  "usage": {"cost": 0.002297, "tokens": {"input": 9170, "output": 6}},
  "log_path": "~/.relaygent/logs/<id>.jsonl",
  "stderr_path": "~/.relaygent/logs/<id>.stderr"
}
```

- `output` is the assistant's text, reconstructed from OpenCode's text deltas.
- `events` is a summary of steps, tools and errors, not the full transcript.
- `log_path` is the raw JSONL from `opencode run --format json`.
- `usage.cost` and `usage.tokens` come from OpenCode's `step_finish` record.
  Cost is provider-reported; treat it as measured, not guaranteed.

Empty output with a non-zero exit code usually means a provider or
configuration error; check `error` and `stderr_path`.

---

## 9. Sessions and continuation

Relaygent records the session ID from the first OpenCode record that carries
one. `continue_agent` passes that ID back via `--session`.

Limits:

- OpenCode can create a missing session with a supplied ID. Relaygent only
  passes IDs it observed, but it cannot detect a provider-side deleted session
  before launching.
- A session is never run by two jobs at once. Relaygent rejects a continuation
  while the same session has an active run.
- Continuation is only available if the original job reported a session ID.
  A provider error before the first record leaves no session to continue.

---

## 10. Safety and resource limits

- **Not a sandbox.** The workspace argument sets the child's working directory
  only. A coding agent with shell tools can still access anything your user
  can. Use a scratch directory or disposable worktree.
- **Credential inheritance.** Subagents inherit the server environment. RAIN
  credentials remain inside `rain-opencode`'s Keychain lookup and are never
  read or logged by Relaygent.
- **No detached work.** The server owns the process groups. A clean exit
  cancels them; a SIGKILL can leave children. The next start marks their jobs
  `interrupted` but does not kill or adopt them.
- **One server per home.** An OS file lock prevents two Relaygent servers from
  sharing `~/.relaygent`. A second server gets an explicit error.
- **Bounded output.** Each job retains up to 1,000,000 characters of text,
  500 events, and logs capped at 10 MB (stderr 2 MB).
- **No retries or recursion.** Relaygent does not retry failed jobs and does
  not give subagents access to Relaygent's own MCP tools.

---

## 11. Troubleshooting

### `another Relaygent server is already using ...`

Another process holds the lock for that home. Stop the other Claude Code
session using Relaygent, or use a different `RELAYGENT_HOME`.

### `launcher is not executable`

Run `.venv/bin/relaygent doctor`. Check the path in `models`, and make sure
`rain-opencode` has its executable bit.

### Agent status is `interrupted`

The previous server exited while the job was running. Relaygent never reruns
it automatically. Spawn a new job, or inspect the log to see how far it got.

### `permission requested ... auto-rejecting`

The agent tried to do something requiring approval. Configure a vetted
OpenCode worker profile, or set `"auto_approve": true` in a trusted scratch
workspace.

### `agent is still running; wait for it first`

`get_result` requires a terminal status. Use `wait_for_agents`, or `get_agent`
for a live snapshot.

### `this agent session already has an active run`

A continuation is already using that session. Wait for it to finish or cancel
it before continuing again.

### `unknown model`

The model is not in `models`. Add it to `~/.relaygent/config.json` and restart
the MCP server (restart Claude Code or reconnect the MCP server).

### Empty or odd output

Open the JSONL log. Relaygent ignores unknown record types by design; a
provider change may introduce new event shapes. Malformed records are counted
in the job's `error` field.

---

## 12. Testing

Automated tests use a fake OpenCode and spend no quota:

```sh
cd /Users/justin/agent-tools/relaygent
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tests/smoke_mcp.py
```

Opt-in live test (spends inference quota):

```sh
RELAYGENT_LIVE=1 .venv/bin/python tests/live_smoke.py
```

Environment overrides:

```sh
RELAYGENT_LIVE_MODEL=rain/api-deepseek-4.1-flash
RELAYGENT_LIVE_WORKSPACE=/path/to/scratch
RELAYGENT_LIVE_PROMPT="Reply with exactly: relaygent ok"
```

Verified on 2026-12-02:

- Manager-level live test with `rain/api-deepseek-4.1-flash` returned
  `relaygent ok` with exit 0 and parsed session/usage records.
- Full MCP stdio test with a real client returned `relaygent mcp ok` with
  status `succeeded`, exit 0, a session ID, and measured usage
  (~$0.001 per short prompt).

No live test result is fabricated: the raw JSONL for each run is kept under
`~/.relaygent/logs/`. The complete record is in [TESTS.md](TESTS.md).

---

## 13. Files

```
src/relaygent/
  cli.py        init / doctor / serve
  config.py     config loading and defaults
  manager.py    process lifecycle, cancellation, waiting
  opencode.py   OpenCode 2.x JSONL parser
  store.py      SQLite jobs and events
  server.py     MCP tool definitions

tests/
  fake_opencode.py   deterministic JSONL emitter
  test_*.py          unit and integration tests
  smoke_mcp.py       real MCP stdio handshake, fake worker
  live_smoke.py      opt-in real inference check
```

Runtime:

```
~/.relaygent/
  config.json
  relaygent.db
  relaygent.lock
  logs/<job-id>.jsonl
  logs/<job-id>.stderr
```

---

## 14. Design notes

Relaygent is intentionally small:

- No daemon, Unix socket, mailbox, or custom RPC.
- No campaign/task DAG; the coordinator owns planning.
- No automatic retries or recursive agent spawning.
- No proprietary conversation state; only portable job records and logs.
- The MCP server is the single owner of its child processes.

This is enough for the main pattern: a coordinator decomposes work, fans it
out to independent CLI agents, and collects results.
