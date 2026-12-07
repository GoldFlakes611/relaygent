# Relaygent user guide

Relaygent is a small MCP server that lets an MCP-capable orchestrator
coordinate several OpenCode agents. The intended setup is:

- **An MCP client** is the coordinator: Claude Code, Codex CLI, OpenCode, or
  another host that supports local `stdio` MCP servers.
- **Relaygent** owns the subagent processes, state and logs.
- **OpenCode** runs each subagent, using either a normal OpenCode provider or
  a RAIN model through `rain-opencode`.

The coordinator asks Relaygent to start work, waits for it, reads results, and
can send follow-ups. Relaygent does not do inference itself.

Tested orchestrators are listed in [section 4](#4-register-with-an-orchestrator).
Claude Code is the most exercised path; Codex CLI and OpenCode also passed
end-to-end tests. Antigravity is documented but not yet tested end to end.

---

## 1. Requirements

- macOS or Linux
- Python 3.11+
- OpenCode 2.x (`opencode` on `PATH`); tested with 2.4.5
- For RAIN models: the `rain-opencode` launcher, normally at
  `~/.local/bin/rain-opencode`
- An MCP-capable coordinator. Tested: Claude Code 2.1.326, Codex CLI 0.173.0,
  OpenCode 2.4.5. Antigravity CLI 1.5.16 has the same documented configuration
  but has not been tested end to end.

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

| Key | Meaning |
| --- | --- |
| `default_model` | Model used when `spawn_agent` omits one. Must exist in `models`. |
| `default_workspace` | Working directory for agents when a call omits one. |
| `default_timeout_seconds` | Per-agent deadline. 1800 = 30 minutes. |
| `max_concurrent` | Maximum simultaneously running agents. |
| `auto_approve` | Passes `--auto` to OpenCode. Defaults to true in a fresh config. |
| `trusted` | Local permission boundary; see [Permissions](#permissions). |
| `models` | Allowlist mapping model ID to launcher argv. |

**Important:** `models` is an allowlist, not a discovery mechanism. Adding a
model means adding its provider/model ID here. Entries beginning with
`rain/` normally use `rain-opencode`; other OpenCode providers use `opencode`.

`rain-opencode` already adds `--standalone`. If you point an entry at a plain
`opencode` binary, Relaygent adds `--standalone` automatically. A custom
wrapper must add `--standalone` itself: Relaygent relies on it to isolate the
generated per-worker config from the background service.

### Permissions

Relaygent generates one OpenCode config per job at
`~/.relaygent/workers/<job>/opencode.json` and starts the worker with
`OPENCODE_CONFIG_DIR` pointing there plus project config disabled. Provider
definitions are copied from your OpenCode config; MCP servers, plugins, and
agent definitions are not.

Defaults for every worker:

- read and write access to its workspace;
- no shell execution;
- everything else denied, including external directories, web access, and
  Relaygent's own tools;
- `auto_approve` from config (true unless an existing config says otherwise).

The `trusted` block is the local owner's outer boundary:

| Key | Meaning |
| --- | --- |
| `project_roots` | Workspaces a coordinator may use. An empty list removes this outer restriction, so keep it non-empty. If you change `default_workspace` after `relaygent init`, update this too; an explicit `trusted` block is not re-derived. |
| `read_roots` | Directories a coordinator may grant for reading. Empty uses `project_roots`. |
| `write_roots` | Directories a coordinator may grant for writing. Empty uses `project_roots`. |
| `protected_paths` | Always denied; never grantable, even inside a root. Relaygent home is always included. |
| `shell_allowlist` | Maximum shell patterns a coordinator may grant. `[]` disables shell. |

Per-call arguments extend or narrow that plan:

- `read_paths` and `write_paths` are existing directories, absolute or relative
  to the workspace. Write paths imply reads. Pass `[]` to grant none.
- A requested path outside the trusted roots, an ancestor of the workspace, or
  an overlap with a protected path is rejected before launch.
- `shell_allowlist` can only request patterns already covered by
  `trusted.shell_allowlist`.
- `auto_approve` only settles OpenCode `ask` prompts. It cannot turn an
  explicit deny into an allow.

`auto_approve` is not a substitute for permissions. Relaygent's generated
policy is deny-by-default, so allowed operations work with or without `--auto`;
the flag matters only for OpenCode's own prompt rules (for example a `.env`
ask that survives the policy).

If a worker is denied, it reports `DENIED`, the attempted operation, the
resource, why it needed it, and the minimum additional permission. The
coordinator can then call `continue_agent` with a revised policy. Omitted
permission arguments reuse the parent's effective policy; revisions are
validated again and recorded in job history. A worker cannot grant itself
anything.

---

## 4. Register with an orchestrator

Relaygent is a local `stdio` MCP server. Register it in the client that should
act as coordinator, using the absolute path to the virtualenv Python. Each
client launches its own server process, so registrations are per client.

| Client | Tested | Notes |
| --- | --- | --- |
| Claude Code 2.1.326 | ✅ end to end | `--mcp-config` or `claude mcp add` |
| Codex CLI 0.173.0 | ✅ end to end | `-c` overrides or `codex mcp add` |
| OpenCode 2.4.x | ✅ cold and warm | Warm interop on 2.4.3; v0.2.0 permission checks on 2.4.5. See startup/lifecycle notes |
| Antigravity CLI 1.5.16 | Documented only | Blocked by account eligibility in testing |

Only one Relaygent server may use a given `~/.relaygent` at a time. Do not run
two orchestrators against the same home concurrently; give each a separate
`RELAYGENT_HOME`, or run them sequentially.

### 4.1 Claude Code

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

For a temporary, self-contained test that does not edit Claude's config, use
`--mcp-config` with `--strict-mcp-config` and an explicit tool allowlist:

```sh
claude -p "Use relaygent to answer with exactly: ok" \
  --mcp-config /tmp/relaygent-mcp.json \
  --strict-mcp-config \
  --allowedTools "mcp__relaygent__*" \
  --max-budget-usd 1.00
```

Verify:

```sh
claude mcp list
```

Inside Claude Code, `/mcp` should show `relaygent` and its nine tools.

### 4.2 Codex CLI

For a bounded, ephemeral run, pass the server as configuration overrides:

```sh
codex exec --ephemeral --skip-git-repo-check --sandbox read-only \
  -c 'approval_policy="never"' \
  -c 'mcp_servers.relaygent.command="/Users/justin/agent-tools/relaygent/.venv/bin/python"' \
  -c 'mcp_servers.relaygent.args=["-m","relaygent","serve"]' \
  -c 'mcp_servers.relaygent.startup_timeout_sec=30' \
  -c 'mcp_servers.relaygent.default_tools_approval_mode="approve"' \
  "Use relaygent to answer with exactly: ok"
```

`--sandbox read-only` governs Codex's shell, not the Relaygent child. The
explicit approval mode is what lets Codex call the MCP tools without an
interactive prompt. For a persistent registration, use `codex mcp add`.

### 4.3 OpenCode

Register Relaygent in the **project** that will act as coordinator:

```sh
cd /path/to/orchestrator-project
opencode mcp add relaygent -- \
  /Users/justin/agent-tools/relaygent/.venv/bin/python -m relaygent serve
opencode mcp list
```

This writes `opencode.json` in that project. A project-scoped registration is
still the recommended pattern. Relaygent v0.2.0 isolates workers from global
and project MCP configuration by running each one with its own generated
config directory, but keeping the orchestration registration out of the global
config remains useful defense in depth when you launch OpenCode yourself.

When the server is connected, OpenCode exposes Relaygent in Code Mode as
`tools["relaygent"].<tool>`.

**Startup readiness.** On 2026-12-02 a cold `opencode run --standalone`
session, created from a project-scoped registration written by
`opencode mcp add`, called `tools.relaygent.server_status({})` successfully
with no warm-up server. The whole run took about 2.2 seconds. If your project
has a slow first launch, make the readiness window explicit:

```json
{
  "mcp": {
    "servers": {
      "relaygent": {
        "type": "local",
        "command": ["/Users/justin/agent-tools/relaygent/.venv/bin/python", "-m", "relaygent", "serve"],
        "protocol": "legacy",
        "timeout": {"startup": 30000, "catalog": 30000}
      }
    }
  }
}
```

`protocol: "legacy"` skips OpenCode's probe for the newer MCP revision, which
is useful for a classic stdio server. The `timeout` block gives startup and
catalog listing 30 seconds each. Do not treat `opencode mcp list` reporting
`connected` as proof that a particular session's tool catalog contains
Relaygent; verify with one real `server_status` call.

**Process lifetime.** OpenCode 2.x runs a background service that outlives CLI
commands. `opencode mcp add`, `opencode mcp list`, and `opencode debug config`
in an orchestrator project can connect Relaygent through that service and leave
the server running after the command returns, holding
`~/.relaygent/relaygent.lock`. This is OpenCode's service lifetime, not a
Relaygent daemon. Headless `opencode run --standalone` exits cleanly. After a
status/config check, release a service-owned server with
`opencode service restart` (or use a separate `RELAYGENT_HOME`) before starting
another Relaygent server.

### 4.4 Antigravity (documented, not tested)

Antigravity supports local `stdio` MCP servers through `mcp_config.json`.
Use a workspace config at `.agents/mcp_config.json`, or the global file at
`~/.gemini/config/mcp_config.json`:

```json
{
  "mcpServers": {
    "relaygent": {
      "command": "/Users/justin/agent-tools/relaygent/.venv/bin/python",
      "args": ["-m", "relaygent", "serve"],
      "cwd": "/Users/justin/agent-tools/relaygent",
      "timeoutSeconds": 600
    }
  }
}
```

Antigravity lazily loads MCP tools by default and runs unconfigured MCP tools
in Ask mode. Add an allow rule such as `mcp(relaygent/*)` for unattended use.

This configuration follows the published Antigravity MCP schema. It was not
exercised end to end: the installed `agy` 1.5.16 rejected this machine's Google
Workspace account during its eligibility check, before any MCP initialization.

> The MCP server is started by the orchestrator. When that server exits, its
> running subagents are cancelled. Do not expect work to survive closing the
> orchestrator session.

---

## 5. First delegation

Ask your coordinator for parallel work explicitly. For example:

> Use relaygent. Spawn two agents:
> 1. Read `src/auth/` and summarize how login works.
> 2. Read `src/billing/` and list every call into the payment provider.
>
> Run both at the same time, wait for them, then give me a combined summary.

The coordinator will typically:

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

### Read-only or narrowly scoped work

```
spawn_agent(
  prompt=...,
  workspace="/repo",
  read_paths=["/repo/src/auth"],
  write_paths=[],
)
```

`write_paths=[]` is required for read-only work: omitting both path arguments
keeps the default write access to the whole workspace. Write paths imply read,
so an implementer can use `write_paths=["/repo/src/auth"]` and read the same
tree.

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
| `read_paths` | list[string] | Optional read directories. Defaults to the workspace. `[]` grants none. |
| `write_paths` | list[string] | Optional write directories; they also grant reads. Defaults to the workspace. `[]` grants none. |
| `auto_approve` | boolean | Optional per-job override for OpenCode prompts. |
| `shell_allowlist` | list[string] | Optional shell patterns, capped by `trusted.shell_allowlist`. |

Returns immediately with a job snapshot (`id`, `status: "queued"`, effective
`permissions`, ...). Paths must be existing directories inside the trusted
roots; write paths imply reads. Requests outside the trusted boundary are
rejected before launch.

### `list_agents`

Arguments: optional `status`, `limit` (default 50).
Statuses: `queued`, `running`, `succeeded`, `failed`, `cancelled`,
`timed_out`, `interrupted`.

### `get_agent`

Arguments: `agent_id`, optional `event_limit` (default 20), optional
`output_chars` (default 0).

Returns status, model, workspace, session ID, exit code, error, usage,
effective permissions, log paths and summarized events. Set `output_chars` to
include a tail of the final text.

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

Arguments: `agent_id`, `prompt`, optional `timeout_seconds`, and the same
optional permission arguments as `spawn_agent` (`read_paths`, `write_paths`,
`auto_approve`, `shell_allowlist`).

Requires a finished agent with a session ID and no other active run on that
session. Creates a new job. Omitted permission arguments reuse the parent's
effective policy; supplied ones are validated against the trusted boundary and
recorded as a change in the new job's history. A worker cannot authorize a
revision itself.

### `cancel_agent`

Argument: `agent_id`. Idempotent for already-finished jobs.

### `list_models`

Returns the configured allowlist and each launcher argv.

### `server_status`

Returns home, paths, default model/workspace/timeout, `auto_approve`, the
effective `trusted` boundary, concurrency limit, number of running jobs, and
how many orphaned jobs were marked interrupted at startup.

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

- **Not a sandbox.** The policy is enforced by OpenCode's permission layer, not
  the operating system. A worker with any shell grant runs with your user's
  full filesystem, process, and network authority. Use a scratch directory or
  disposable worktree.
- **Shell allowlists bypass path rules.** OpenCode checks the command string,
  not every file the command touches. A trusted `cat *` pattern lets a worker
  read a file outside its granted read paths; this was confirmed live. Keep
  `trusted.shell_allowlist` narrow, or leave it empty (the default).
- **Glob/grep are pattern-scoped.** They check the search pattern and
  external-directory boundary, not each result file's read rule. Relaygent only
  enables them when the whole workspace is readable and denies `..` patterns.
- **Symlinks are followed lexically.** An allowed directory containing a
  symlink to an otherwise denied file can read that target, because OpenCode
  matches the requested path before resolving the link. This was confirmed
  live. Avoid untrusted symlinks in workspaces.
- **Relative and canonical paths.** Relative grants such as `../sibling` work
  and are scoped; parent traversal is otherwise denied. Absolute aliases such
  as `/var/...` versus `/private/var/...` on macOS can be treated as external
  and denied. Use canonical paths for grants and prompts.
- **Config isolation.** Each worker gets a generated config directory and
  project config is disabled, so global/project MCP servers and agents are not
  inherited. Relaygent's own home and the OpenCode config directories are hard
  denied, so a worker cannot edit its permission file. `--standalone` alone
  did not provide this isolation; v0.2.0 adds the explicit config directory.
- **Credential inheritance.** Subagents inherit the server environment. RAIN
  credentials remain inside `rain-opencode`'s Keychain lookup and are never
  read or logged by Relaygent.
- **No detached work.** The server owns the process groups. A clean exit
  cancels them; a SIGKILL can leave children. The next start marks their jobs
  `interrupted` but does not kill or adopt them.
- **One server per home.** An OS file lock prevents two Relaygent servers from
  sharing `~/.relaygent`. A second server gets an explicit error. OpenCode's
  background service can own the first server even after the CLI command that
  connected it exits; see the process-lifetime note in section 4.3.
- **Bounded output.** Each job retains up to 1,000,000 characters of text,
  500 events, and logs capped at 10 MB (stderr 2 MB).
- **No retries or recursion by default.** Relaygent does not retry failed jobs,
  and workers do not receive Relaygent's MCP tools.

---

## 11. Troubleshooting

### `another Relaygent server is already using ...`

Another process holds the lock for that home. Stop the other coordinator
session using Relaygent, or use a different `RELAYGENT_HOME`. If the holder is
a child of `opencode serve --service`, an earlier `opencode mcp add`,
`opencode mcp list`, or `opencode debug config` left it connected; run
`opencode service restart` to release it, or use `opencode run --standalone`
for headless work so the server exits with the command. A service restart
affects every OpenCode session using that service.

### `launcher is not executable`

Run `.venv/bin/relaygent doctor`. Check the path in `models`, and make sure
`rain-opencode` has its executable bit.

### Agent status is `interrupted`

The previous server exited while the job was running. Relaygent never reruns
it automatically. Spawn a new job, or inspect the log to see how far it got.

### A worker reports `DENIED`

Read its report: attempted operation, resource, necessity, and minimum
permission. If the task genuinely needs it, call `continue_agent` with a
revised `read_paths`, `write_paths`, or `shell_allowlist`. The revision is
validated against `trusted`; a worker cannot approve itself. Prefer granting
the narrowest directory or command, and remember that shell grants bypass path
rules once allowed.

### `... is outside trusted roots` or `overlaps protected path`

The coordinator asked for a workspace or path outside the local owner's
boundary. Change the request to a directory under `trusted.project_roots` (or
the narrower `read_roots`/`write_roots`), or ask the owner to widen the config.
Ancestors of the workspace and protected paths are always rejected.

### `shell access is disabled by trusted.shell_allowlist`

The local owner has not enabled shell access, and a coordinator cannot widen
that boundary. If the host owner wants specific commands available, add
patterns such as `"pytest *"` or `"git status"` to `trusted.shell_allowlist`.
Leaving it `[]` keeps shell off. Remember that any shell grant bypasses path
rules once allowed.

### `agent is still running; wait for it first`

`get_result` requires a terminal status. Use `wait_for_agents`, or `get_agent`
for a live snapshot.

### `this agent session already has an active run`

A continuation is already using that session. Wait for it to finish or cancel
it before continuing again.

### `unknown model`

The model is not in `models`. Add it to `~/.relaygent/config.json` and restart
the MCP server (restart the coordinator or reconnect the MCP server).

### Relaygent tools are missing in OpenCode

`opencode mcp list` can report `connected` while a headless session's Code Mode
catalog has no `relaygent` namespace. This is the startup race described in
[section 4.3](#43-opencode). Start `opencode serve`, wait for `/api/mcp` to
report `connected`, then create the session; or add the explicit startup and
catalog timeouts plus `protocol: "legacy"` shown there. Use
`opencode debug config` to confirm the project config includes the server.

### Antigravity exits with an eligibility error

A Google Workspace account may be rejected before MCP initialization. That is
an Antigravity account/plan restriction, not a Relaygent failure. Use an
eligible account or configure a Google Cloud project as Antigravity requires.
The config in [section 4.4](#44-antigravity-documented-not-tested) remains
untested until the CLI starts successfully.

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

The v0.2.0 suite has 46 tests: the original lifecycle/parser/server tests plus
targeted permission planning, trusted-boundary rejection, generated-config
isolation, continuation history, and the custom-workspace config regression.

Opt-in live tests (spend inference quota):

```sh
RELAYGENT_LIVE=1 .venv/bin/python tests/live_smoke.py
RELAYGENT_LIVE=1 .venv/bin/python tests/live_lifecycle.py
```

`live_lifecycle.py` cancels one running job and gives another a two-second
deadline; both use the configured model and workspace.

Environment overrides:

```sh
RELAYGENT_LIVE_MODEL=rain/api-deepseek-4.1-flash
RELAYGENT_LIVE_WORKSPACE=/path/to/scratch
RELAYGENT_LIVE_PROMPT="Reply with exactly: relaygent ok"
```

If you override `RELAYGENT_LIVE_WORKSPACE`, keep it inside
`trusted.project_roots`; v0.2.0 rejects a live workspace outside the trusted
boundary.

Verified on 2026-12-02 (v0.1 baseline):

- Manager-level live test with `rain/api-deepseek-4.1-flash` returned
  `relaygent ok` with exit 0 and parsed session/usage records.
- Full MCP stdio test with a real client returned `relaygent mcp ok` with
  status `succeeded`, exit 0, a session ID, and measured usage
  (~$0.001 per short prompt).
- Two-model parallel run (GLM 5.3 Flash and DeepSeek 4.1 Flash) completed
  concurrently; `continue_agent` resumed DeepSeek's real session.
- Orchestrator interoperability passed end to end with Claude Code 2.1.326 and
  Codex CLI 0.173.0, and with OpenCode 2.4.x. A cold `opencode run
  --standalone` session also discovered Relaygent and called `server_status`
  without a warm-up server. Antigravity 1.5.16 was blocked by account
  eligibility before MCP initialization.
- A worker started in the intended project-scoped setup could not see
  `tools["relaygent"]`; its call failed with
  `Unknown tool 'relaygent.server_status'` and it replied
  `NO_RELAYGENT_ORCHESTRATION_TOOLS`. The orchestrator directory resolved
  Relaygent; the worker scratch directory resolved none.
- Live cancellation and a two-second deadline both held: the cancelled job
  ended `cancelled` in 0.2s, the deadline job ended `timed_out` in 2.2s, and
  neither left a process behind.
- `opencode mcp list`/`debug config` in an orchestrator project was reproduced
  leaving a Relaygent server owned by OpenCode's background service; a cold
  `opencode run --standalone` did not.

Verified on 2026-12-06 (v0.2.0 permissions, OpenCode 2.4.5):

- `opencode debug config` and `debug agents` accepted the generated config
  under an isolated `OPENCODE_CONFIG_DIR`; the generated document was the only
  config source and listed no MCP servers.
- Default plan with a real worker allowed `read`, `write`, `glob`, and `grep`,
  denied `shell`, and used `auto_approve: true`; `todowrite` is allowed by the
  generated rules.
- A scoped plan allowed reads in `read_paths` and writes in `write_paths`,
  denied a sibling workspace directory, and denied reads/writes to an
  ungranted `secret/` directory.
- A sibling read grant (`../sibling/s.txt`) was allowed while `../other` and
  the ungranted workspace were denied. Relative grants and parent traversal
  denies both behaved as intended.
- Shell allowlist `cat *` allowed `cat read/a.txt`, allowed `cat secret/s.txt`
  despite the read restriction, and denied `echo`. This confirms the documented
  shell bypass.
- A symlink inside an allowed directory to a sibling secret was followed and
  read. This confirms the documented symlink limitation; it is not claimed as
  contained.
- Reads and writes against the generated config directory and Relaygent home
  were denied with `external_directory`; a worker cannot edit its own policy.
- Unit tests cover trusted-root, protected-path, ancestor, shell-boundary,
  continuation-preservation, and permission-change validation. The full suite
  is **46 tests**, and `tests/smoke_mcp.py` passes with a real MCP stdio
  handshake.

No live test result is fabricated: Manager/MCP-run JSONL is kept under
`~/.relaygent/logs/`, and the v0.2.0 permission fixtures retain their
`out.jsonl` under `$TMPDIR/relaygent-live-*`. The complete record, including
the 14-scenario matrix, job IDs, costs, and the interoperability matrix, is in
[TESTS.md](TESTS.md).

---

## 13. Files

```
src/relaygent/
  cli.py        init / doctor / serve
  config.py     config loading and defaults
  manager.py    process lifecycle, cancellation, waiting
  opencode.py   OpenCode 2.x JSONL parser
  permissions.py permission plans and isolated worker config
  store.py      SQLite jobs, events and permission history
  server.py     MCP tool definitions

tests/
  fake_opencode.py   deterministic JSONL emitter
  test_*.py          unit and integration tests
  smoke_mcp.py       real MCP stdio handshake, fake worker
  live_smoke.py      opt-in real inference check
  live_lifecycle.py  opt-in real cancellation and deadline check
```

Runtime:

```
~/.relaygent/
  config.json
  relaygent.db
  relaygent.lock
  workers/<job-id>/opencode.json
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
- One generated OpenCode permission document per job; no daemon or broker
  enforces it. OpenCode is the enforcement point, with the caveats above.

This is enough for the main pattern: a coordinator decomposes work, fans it
out to independent CLI agents, and collects results.
