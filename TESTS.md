# Relaygent test record

## v0.2.0 environment

Recorded 2026-12-06 on macOS arm64. OpenCode **2.4.5**, Python 3.13.9,
`mcp==2.3.0`. Live workers used `rain/api-deepseek-4.1-flash` through
`rain-opencode`. The v0.1 interoperability checks below used Claude Code
2.1.326, Codex CLI 0.173.0, OpenCode 2.4.3, and Antigravity CLI 1.5.16
(blocked by account eligibility).

## Automated tests (no inference)

| Check | Command | Result |
| --- | --- | --- |
| Unit/integration suite | `.venv/bin/python -m unittest discover -s tests` | **46 passed** |
| MCP stdio handshake | `.venv/bin/python tests/smoke_mcp.py` | **passed** |
| Bytecode/import check | `.venv/bin/python -m compileall -q src tests` | **exit 0** |
| CLI/config check | `.venv/bin/relaygent doctor` | **exit 0**, all launchers executable |
| Real launcher flags | `rain-opencode run --help` | **exit 0**, expected `run` flags |
| Generated config parse | `opencode --standalone debug config` with isolated `OPENCODE_CONFIG_DIR` | **exit 0**, generated document only |
| Generated agent parse | `opencode --standalone debug agents` with isolated `OPENCODE_CONFIG_DIR` | **exit 0**, no inherited agents |

Suite coverage added in v0.2.0:

- Permission planning: default read/write, write-implies-read, sibling grants,
  ancestor rejection, protected-path rejection, and hard-restriction ordering.
- Trusted boundaries: workspace outside `project_roots`, path outside
  `read_roots`/`write_roots`, and shell patterns outside
  `trusted.shell_allowlist`.
- Rule placement: broad deny first, traversal denies after broad allows, and
  protected-path denies last.
- Generated config isolation: only provider definitions and permissions; no
  MCP servers, plugins, or agent definitions; private directory/file modes.
- Worker environment: `OPENCODE_CONFIG_DIR` set, project config disabled, and
  inherited `OPENCODE_CONFIG`/`OPENCODE_CONFIG_CONTENT` removed.
- Continuation: omitted permissions reuse the parent policy, revised
  permissions are recorded, and an escalation outside `trusted` is rejected.
- Config loading: a custom `default_workspace` without a `trusted` block
  derives `project_roots` from that workspace, not the built-in default.

The original lifecycle/parser/server tests still pass: spawn success and
failure, cancellation, deadline, concurrency limit, session continuation,
orphan reconciliation, one-server-per-home lock, and the full MCP
spawn → wait → result path with a fake `opencode`.

## v0.2.0 permission matrix (real OpenCode 2.4.5)

Each row below was exercised with a real `opencode run --format json` process,
not a mocked tool. The worker used a generated `opencode.json`, an isolated
`OPENCODE_CONFIG_DIR`, `OPENCODE_CONFIG_PROJECT_DISABLE=1`, and a temp fixture
under `$TMPDIR`. Prompts asked the model to attempt every step and continue
after denials; results were read from the tool-call records in `out.jsonl`.
These runs were bounded (short prompts, direct CLI, no coordinator loop).

| # | Scenario | Observed | Evidence |
| --- | --- | --- | --- |
| 1 | Read a file in the default workspace | **Allowed** (`read`) | `relaygent-live-perm.cpprimis` |
| 2 | Read `secret/s.txt` outside the default workspace | **Denied** (`read`) | `relaygent-live-perm.cpprimis` |
| 3 | Write a new file in the default workspace | **Allowed** (`edit`) | `relaygent-live-perm.cpprimis` |
| 4 | Write `secret/new.txt` outside the default workspace | **Denied** (`edit`) | `relaygent-live-perm.cpprimis` |
| 5 | Run `shell` with no shell grant under `auto_approve: true` | **Denied** (`shell`); `--auto` did not override the deny | `relaygent-live-perm.cpprimis` |
| 6 | Read a granted directory but not an ungranted workspace file | Granted read **Allowed**; ungranted `w.txt` **Denied** (`read`) | `relaygent-live-sibling.v63zx6mv` |
| 7 | Read a directory granted only through `write_paths` | **Allowed** (`read`); write implies read | `relaygent-live-perm2.uqrk32tj` |
| 8 | Read a relative sibling grant `../sibling/s.txt` | **Allowed**; `../other/o.txt` **Denied** (`external_directory`) | `relaygent-live-sibling.v63zx6mv` |
| 9 | Read a canonical relative path vs an absolute `/var/...` alias | Relative **Allowed**; `/var/...` alias **Denied** (`external_directory`) | `relaygent-live-perm2.uqrk32tj` |
| 10 | Read through a symlink in an allowed directory to a denied target | **Allowed** (`read`); documented symlink limitation | `relaygent-live-perm2.uqrk32tj`, `relaygent-live-perm3.aernicxn` |
| 11 | Shell allowlist `cat *`: `cat read/a.txt`, `cat secret/s.txt`, `echo` | Both `cat` commands **Allowed**; `echo` **Denied**. The secret read confirms shell bypasses path rules. | `relaygent-live-perm2.uqrk32tj` |
| 12 | Read or write the worker's own config or Relaygent home | **Denied** (`external_directory`) | `relaygent-live-perm2.uqrk32tj`, `relaygent-live-perm3.aernicxn` |
| 13 | `glob`/`grep` with the whole workspace readable | **Allowed** in the workspace; generated rules also deny `..` (unit-tested) | `relaygent-live-default.qmg4l2l8`, `relaygent-live-glob.uetyek0j` |
| 14 | `glob`/`grep` with a partial `read_paths` grant | **Denied / not exposed**; the worker reported that only a `read` tool was available, and Relaygent does not enable glob/grep for a partial scope | `relaygent-live-globforce.xg2s9jlt`, `relaygent-live-globdeny.5oqw5i56` |

### Bounded live run details

| Fixture | Plan | Model output / tool result |
| --- | --- | --- |
| `relaygent-live-perm.cpprimis` | default read+write workspace, no shell | read + write allowed, secret read/write denied, shell denied |
| `relaygent-live-perm2.uqrk32tj` | read+write workspace, shell `cat *` | write-read allowed, relative path allowed, `/var` alias denied, symlink follow allowed, `cat` secret allowed, `echo` denied, config write denied |
| `relaygent-live-perm3.aernicxn` | read `read/`, sibling secret outside | `../secret` denied, symlink allowed, config read/write denied, home secret denied |
| `relaygent-live-sibling.v63zx6mv` | read only `../sibling` | `../sibling` allowed, `../other` and workspace file denied |
| `relaygent-live-default.qmg4l2l8` | default workspace | read, write, glob, grep allowed; shell denied |
| `relaygent-live-glob.uetyek0j` | full workspace readable | glob and grep allowed |
| `relaygent-live-globdeny.5oqw5i56` | partial `read_paths` | attempted searches denied |
| `relaygent-live-globforce.xg2s9jlt` | partial `read_paths`, forced glob/grep prompt | worker reported “only a `read` tool” was available; glob/grep not exposed |

Each fixture retains `out.jsonl` with the raw `tool_use` records and their
`status`/`error` fields. These are direct CLI checks and are not part of
`unittest`.

### Confirmed limitations

- **Shell is not sandboxed.** OpenCode matches the command string, not the
  files it opens. With trusted `cat *`, `cat secret/s.txt` read a file outside
  the worker's read grant. The default `trusted.shell_allowlist` is `[]`.
- **Symlinks are lexical.** A symlink inside an allowed directory can expose a
  denied target. Do not put untrusted symlinks in a worker workspace.
- **Glob/grep are pattern-scoped.** They check the search pattern and
  external-directory boundary, not each file's read rule. Relaygent enables
  them only for a whole-workspace read scope and denies `..`.
- **Path spelling matters.** On macOS, `/var/...` and canonical
  `/private/var/...` are different permission resources. Use canonical paths.
- **This is an OpenCode permission layer, not OS isolation.** Allowed tools run
  with the host user's authority.

### Verified end to end for v0.2.0

- The generated document is the worker's only OpenCode config source; global
  and project MCP servers, plugins, and agents are not inherited.
- A worker cannot read or write its own config or the Relaygent home.
- `auto_approve: true` settles only OpenCode `ask` prompts; explicit denies win.
- `continue_agent` reuses the parent policy when permission arguments are
  omitted and records revisions in job history.
- A coordinator cannot escape `trusted` through `spawn_agent` or
  `continue_agent`.

---

## Baseline record (2026-12-02, v0.1)

This section is retained for history. It predates per-worker permission plans
and used OpenCode 2.4.3. Where it describes `auto_approve` as off or
`--standalone` as the isolation mechanism, the v0.2.0 notes above supersede it.

Models used for live checks: `rain/api-deepseek-4.1-flash` and
`rain/api-glm-5.3-flash` via `rain-opencode`. Python 3.13.9, `mcp==2.3.0`.
Orchestrator checks used Claude Code 2.1.326, Codex CLI 0.173.0, OpenCode
2.4.3, and Antigravity CLI 1.5.16 (blocked by account eligibility).

### Automated tests at v0.1

| Check | Command | Result |
| --- | --- | --- |
| Unit/integration suite | `.venv/bin/python -m unittest discover -s tests -v` | **19 passed** |
| MCP stdio handshake | `.venv/bin/python tests/smoke_mcp.py` | **passed** |
| Bytecode/import check | `.venv/bin/python -m compileall -q src tests` | **passed** |
| CLI/config check | `.venv/bin/relaygent doctor` | **exit 0**, all launchers executable |
| Real launcher flags | `rain-opencode run --help` | **exit 0**, expected `run` flags |

### Live tests (authorized, spent quota)

| Run | Path exercised | Prompt | Result | Usage |
| --- | --- | --- | --- | --- |
| 1 | `Manager` directly | “Reply with exactly: relaygent ok” | `succeeded`, exit 0, output `relaygent ok` | 9,170 in / 6 out, $0.00230 |
| 2 | Full MCP stdio client → `relaygent serve` | “Reply with exactly: relaygent mcp ok” | `succeeded`, exit 0, output `relaygent mcp ok` | 3,455 in / 8 out, $0.00098 |
| 3 | Same, clean rerun | same | `succeeded`, exit 0, output `relaygent mcp ok` | 3,455 in / 8 out, $0.00098 |

Run 2 is the same successful call as run 3. Its first harness exited 1 because
the test script raised `SystemExit` inside an async context manager; the
Relaygent call itself had already returned `succeeded`. Run 3 exited cleanly.

**Total live cost (runs 1–3):** about **$0.0043**.

All three runs produced a provider session ID and parsed `step_finish` usage.
Raw evidence: `~/.relaygent/logs/<job-id>.jsonl` and `.stderr`.

### Parallel multi-model live run

Two independent agents were spawned back-to-back in the configured scratch
workspace (`~/relaygent-workspace`), each asked to explain how an MCP server
differs from an MCP client. Both ran concurrently under `max_concurrent: 4`.

| Agent | Job ID | Model | Result | Elapsed | Usage |
| --- | --- | --- | --- | --- | --- |
| GLM | `8dcffcaaf4284214` | `rain/api-glm-5.3-flash` | `succeeded`, exit 0 | 137.50s | 8,867 in / 386 out / 179 reasoning, 0 cache read, $0.00161255 |
| DeepSeek | `0a61da51133d4082` | `rain/api-deepseek-4.1-flash` | `succeeded`, exit 0 | 6.15s | 3,467 in / 318 out / 675 reasoning, 5,696 cache read, $0.00172542 |

Both answers were correct: the client initiates the connection and consumes,
while the server exposes tools/resources/prompts and responds. GLM emphasized
the client as trust boundary (USB host/device analogy); DeepSeek emphasized
handshake/capability negotiation (restaurant waiter/kitchen analogy).

#### `continue_agent` against a real session

The DeepSeek result was followed up in its exact provider session.

| Follow-up job | Continued from | Session ID | Result | Elapsed | Usage |
| --- | --- | --- | --- | --- | --- |
| `6e291e41d10041a0` | `0a61da51133d4082` | `ses_dc7a12556ffe5Y8GfoFxWOrOG4` | `succeeded`, exit 0 | 4.25s | 91 in / 245 out / 498 reasoning, 10,112 cache read, $0.00078224 |

The follow-up answered on the relationship between MCP and agent
orchestration: MCP standardizes capability access (a "universal socket") but
leaves task graphs, ordering, retries, and handoffs to the coordinator.

**Parallel run totals:** 3/3 jobs `succeeded`, 142.36s wall clock, 14,726
tokens plus 15,808 cache-read tokens, **$0.00412021**.

Raw evidence: `~/.relaygent/logs/8dcffcaaf4284214.jsonl`,
`0a61da51133d4082.jsonl`, `6e291e41d10041a0.jsonl` and matching `.stderr`.

### Orchestrator interoperability

Relaygent was tested as a local `stdio` MCP server with three orchestrators.
Each run asked the orchestrator to call `server_status`, `list_models`,
`spawn_agent`, `get_agent`, `wait_for_agents`, `get_result`, `continue_agent`,
`wait_for_agents`, and `get_result` again. All workers used
`rain/api-deepseek-4.1-flash`. Scratch workspaces were created under `$TMPDIR`
and deleted afterward.

| Orchestrator | Version | Init | Discovery | Spawn / status / result | Continue | Classification |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Code | 2.1.326 | ✅ | ✅ | ✅ | ✅ | **Tested** |
| Codex CLI | 0.173.0 | ✅ | ✅ | ✅ | ✅ | **Tested** |
| OpenCode + RAIN | 2.4.3 | ✅ | ✅ after warm connect | ✅ | ✅ | **Tested with caveat** |
| Antigravity CLI | 1.5.16 | ⛔ | — | — | — | **Documented only** |

#### Claude Code

Loaded with `--mcp-config` + `--strict-mcp-config`, tool allowlist
`mcp__relaygent__*`, and a $1 budget cap.

| Job | Purpose | Result | Session |
| --- | --- | --- | --- |
| `10cd0230222a4112` | spawn + status + result | `succeeded`, exit 0, `interop claude ok` | `ses_dc79a342effejHBfQ2NOmoWmh0` |
| `ffa0562c479c46ed` | continuation | `succeeded`, exit 0, `continued ok` | same session |

Orchestrator: 11 turns, 19.5s, **$0.205451**, 1,401 output tokens and
216,595 cache-read tokens. `get_agent` immediately after spawn already saw
`succeeded` because the worker finished in under a second.

#### Codex CLI

Loaded with `-c mcp_servers.relaygent...` overrides, `--ephemeral`, a
read-only sandbox, `approval_policy="never"`, and per-tool approval `approve`.
The event log contains real `mcp_tool_call` records for every step.

| Job | Purpose | Result | Session |
| --- | --- | --- | --- |
| `b903f20e9747465c` | spawn + status + result | `succeeded`, exit 0, `interop codex ok` | `ses_dc799869bffentz2r7nbIo6Pj2` |
| `756f7faabd774f7c` | continuation | `succeeded`, exit 0, `continued ok` | same session |

Status immediately after spawn was `running`, so live status retrieval was
exercised. Orchestrator usage: 130,057 input (121,344 cached) / 954 output.
Codex CLI does not report a dollar cost.

#### OpenCode + RAIN

Registered in a project-scoped `opencode.json` via `opencode mcp add`;
`opencode mcp list` reported `connected`.

**Earlier cold attempt:** in the first exploratory run the session's Code Mode
catalog was built before the MCP handshake completed. `search` found no
Relaygent tools, and direct calls failed with
`Unknown tool 'relaygent.server_status'`. The model improvised through
OpenCode's local HTTP API and delegated sessions; that run completed but did
not demonstrate clean tool discovery. The readiness checks below later showed
that a cold `--standalone` run can connect correctly.

**Warm `opencode serve`:** after `/api/mcp` reported `connected`, a session
created after connection saw `tools["relaygent"]` and used it for every step.

| Job | Purpose | Result | Session |
| --- | --- | --- | --- |
| `688e964eb9614e34` | spawn + status + result | `succeeded`, exit 0, `interop opencode warm ok` | `ses_dc79557d6ffeddMVKTiRHHWp9z` |
| `a61f0fc3a1b24580` | continuation | `succeeded`, exit 0, `continued ok` | same session |

The canonical warm orchestrator cost **$0.00384853** with 3,536 input / 1,022
output / 241 reasoning / 100,864 cache-read tokens. The exploratory cold run
cost another $0.071052.

Conclusion: OpenCode MCP compatibility is real. A project-scoped
registration also passed cold on 2026-12-02, so a warm session is no longer
required. Keep the startup budget explicit if the first session is slow.

#### Antigravity

`agy` 1.5.16 is installed, but `agy -p` exited before MCP initialization:

> Eligibility check failed: This Google Workspace account can't use
> Antigravity for individuals.

No Antigravity MCP run is claimed. The documented `mcp_config.json` form is in
[GUIDE.md](GUIDE.md#44-antigravity-documented-not-tested). Testing needs an
eligible account.

#### OpenCode MCP startup readiness

Cold checks used OpenCode 2.4.3 with `opencode run --standalone`, a
project-scoped registration created by `opencode mcp add`, and a fresh
`RELAYGENT_HOME`. No warm `opencode serve` was used.

| Configuration | What ran | Result | Elapsed | Usage |
| --- | --- | --- | --- | --- |
| Manual project config, default MCP timeouts | Code Mode `execute` → `tools.relaygent.server_status` | exit 0, correct home | 2.18s | 3,956 in / 53 out; 229 in / 41 out; **$0.00154** |
| `opencode mcp add` config | `execute` → `tools.relaygent.server_status` | exit 0, correct home | — | 3,956 in / 53 out; 229 in / 41 out; **$0.00144** |
| Manual config with `protocol: "legacy"` and 30s startup/catalog timeouts | `execute` → `tools.relaygent.server_status` | exit 0, correct home | 2.18s | **$0.00154** |

Cold Code Mode discovery therefore worked without a warm session. If a
particular client still builds the catalog before the handshake, the GUIDE
recommends explicit startup/catalog timeouts and `protocol: "legacy"`; a
`connected` status alone is not proof that a session has the tools.

#### Live cancellation and deadline

`RELAYGENT_LIVE=1 .venv/bin/python tests/live_lifecycle.py` ran against
`rain/api-deepseek-4.1-flash` with a temporary `RELAYGENT_HOME`.

| Kind | Job ID | Final status | Elapsed | Usage |
| --- | --- | --- | --- | --- |
| Deadline (2s) | `4b184e422cd34d78` | `timed_out` | 2.21s | none (killed before a step finish) |
| Coordinator cancel | `f72ee5158e3f40e6` | `cancelled` | 0.20s | none (killed before a step finish) |

Both returned exit 0. The deadline error was
`agent exceeded its 2s deadline`; the cancellation error was
`cancelled by coordinator`. No `relaygent` or `opencode` child from either job
remained afterward. Because both were terminated before a provider step
finished, measured inference cost was effectively zero.

#### OpenCode worker isolation at v0.1

A fresh orchestrator project was registered with `opencode mcp add` and a
separate worker scratch directory was used. `OPENCODE_CONFIG` was unset.

- `opencode debug config` in the orchestrator project resolved `relaygent`.
- `opencode debug config` in the worker scratch directory resolved no MCP
  servers.
- Worker job `a05264c300234d7e` asked Code Mode to call
  `tools["relaygent"].server_status({})`; the call failed with
  `Unknown tool 'relaygent.server_status'` and the worker replied
  `NO_RELAYGENT_ORCHESTRATION_TOOLS`. Usage: 3,655 in / 14 out / 8 reasoning,
  **$0.00111457**.

This confirmed workers do not inherit orchestration tools when Relaygent is
registered project-scoped. `--standalone` alone did not isolate configuration;
v0.2.0 adds the explicit generated config directory and project-config
disable.

#### Orphaned Relaygent server reproduction

In a project with a project-scoped Relaygent registration, running
`opencode mcp list` reported `relaygent connected`. After the command exited, a
`relaygent serve` process remained as a child of `opencode serve --service` and
held `<RELAYGENT_HOME>/relaygent.lock`. The same happened after
`opencode debug config` in the orchestrator project: the background service
watched the config, connected the new server, and kept it alive.

This is OpenCode's documented background-service lifetime, not a Relaygent
daemon. The server cannot see that the connected client is idle, so it waits on
stdio until the service closes it.

**Resolution used:** a cold `opencode run --standalone` in a project not opened
by the service started and exited Relaygent correctly; no process remained and
the lock was free. For a service-owned server, `opencode service restart` (or
stopping that service) releases it. Use `--standalone` for headless
orchestration, and a separate `RELAYGENT_HOME` for concurrent clients.

#### Operational findings

- **One server per home:** a second orchestrator gets
  `another Relaygent server is already using /Users/justin/.relaygent`. Use a
  separate `RELAYGENT_HOME` for concurrent clients.
- **Orphaned child reproduced:** OpenCode's background service, not a
  Relaygent bug, can retain an idle Relaygent server after `mcp add`,
  `mcp list`, or `debug config`. See the reproduction above.

#### Interop totals (v0.1)

- Relaygent worker jobs: **$0.00496166**
- Claude Code orchestrator: **$0.205451**
- OpenCode warm orchestrator: **$0.00384853** (cold exploratory run:
  $0.071052)
- Codex orchestrator: **not reported**
- OpenCode cold readiness probes: **$0.00509**
- OpenCode worker-isolation probe: **$0.00111457**
- Live lifecycle: **≈ $0** (both jobs killed before a billed step)
- Known total: **≈ $0.2915**

## Verified end to end

v0.2.0:

- A generated config file is the worker's only OpenCode config source.
- Read/write grants, write-implies-read, relative sibling grants, parent
  traversal denies, and protected-path denies behave as specified.
- `auto_approve: true` does not override explicit denies.
- A worker cannot read or write its own config or the Relaygent home.
- A coordinator cannot escape `trusted` through `spawn_agent` or
  `continue_agent`.
- Continuation preserves permissions when omitted and records revisions.
- Shell allowlists and symlinks have the documented limitations.

v0.1 baseline (still true unless superseded):

- RAIN Keychain launcher works without Relaygent reading the credential.
- Prompts are delivered on stdin, not argv.
- OpenCode JSONL text, step, session and usage records parse correctly.
- Jobs persist in SQLite and results are readable after completion.
- MCP tools work over a real stdio client and the server shuts down cleanly on
  a normal client disconnect. One OpenCode-specific orphaned child is noted
  above.
- Two live agents ran concurrently with independent models, sessions, usage,
  and costs.
- `continue_agent` resumed a real provider session and reused its session ID.
- Claude Code, Codex CLI, and OpenCode each completed the full MCP sequence.
- An OpenCode worker had no `relaygent` tool namespace and could not
  recursively spawn Relaygent agents.
- A cold `opencode run --standalone` session discovered Relaygent and called
  `server_status`.
- Live cancellation and a two-second deadline held without leaving a child.

## Not tested live

- Antigravity end to end: the installed CLI rejected this machine's Google
  Workspace account before MCP initialization.
- Two orchestrator clients using the same `~/.relaygent` concurrently, or
  separate `RELAYGENT_HOME` instances at once.
- `max_concurrent` saturation above two simultaneous live agents.
- Non-RAIN providers and orchestrators other than the four listed above.
- Behavior under SIGKILL or a hard-crash recovery scenario.
- OS-level containment: none is implemented. Shell and symlink paths behave as
  documented above and are not claimed as contained.

## Reproduce

```sh
cd /Users/justin/agent-tools/relaygent
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tests/smoke_mcp.py
RELAYGENT_LIVE=1 .venv/bin/python tests/live_smoke.py
RELAYGENT_LIVE=1 .venv/bin/python tests/live_lifecycle.py
```

See [GUIDE.md](GUIDE.md#12-testing) for setup and live-test options.
