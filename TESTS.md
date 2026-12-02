# Relaygent test record

Recorded 2026-12-02 on macOS arm64. Model used for live checks:
`rain/api-deepseek-4.1-flash` via `rain-opencode`. OpenCode 2.4.3, Python
3.13.9, `mcp==2.3.0`.

## Automated tests (no inference)

| Check | Command | Result |
| --- | --- | --- |
| Unit/integration suite | `.venv/bin/python -m unittest discover -s tests -v` | **18 passed** |
| MCP stdio handshake | `.venv/bin/python tests/smoke_mcp.py` | **passed** |
| Bytecode/import check | `.venv/bin/python -m compileall -q src tests` | **passed** |
| CLI/config check | `.venv/bin/relaygent doctor` | **exit 0**, all launchers executable |
| Real launcher flags | `rain-opencode run --help` | **exit 0**, expected `run` flags |

Suite coverage:

- OpenCode JSONL parsing: text deltas, tools, step usage, errors, reasoning,
  unknown records, malformed records.
- Spawn success, provider failure, cancellation, deadline timeout.
- Concurrency limit, unknown model, missing workspace, empty prompt.
- Session continuation with a reused session ID.
- Server shutdown cancels running jobs; clean restart marks orphaned jobs
  `interrupted`.
- One-server-per-home lock rejects a second server.
- MCP tool registration and full spawn → wait → result path with a fake
  `opencode`.

## Live tests (authorized, spent quota)

| Run | Path exercised | Prompt | Result | Usage |
| --- | --- | --- | --- | --- |
| 1 | `Manager` directly | “Reply with exactly: relaygent ok” | `succeeded`, exit 0, output `relaygent ok` | 9,170 in / 6 out, $0.00230 |
| 2 | Full MCP stdio client → `relaygent serve` | “Reply with exactly: relaygent mcp ok” | `succeeded`, exit 0, output `relaygent mcp ok` | 3,455 in / 8 out, $0.00098 |
| 3 | Same, clean rerun | same | `succeeded`, exit 0, output `relaygent mcp ok` | 3,455 in / 8 out, $0.00098 |

Run 2 is the same successful call as run 3. Its first harness exited 1 because
the test script raised `SystemExit` inside an async context manager; the
Relaygent call itself had already returned `succeeded`. Run 3 exited cleanly.

**Total live cost:** about **$0.0043**.

All three runs produced a provider session ID and parsed `step_finish` usage.
Raw evidence: `~/.relaygent/logs/<job-id>.jsonl` and `.stderr`.

## Verified end to end

- RAIN Keychain launcher works without Relaygent reading the credential.
- Prompts are delivered on stdin, not argv.
- OpenCode JSONL text, step, session and usage records parse correctly.
- Jobs persist in SQLite and results are readable after completion.
- MCP tools work over a real stdio client and the server shuts down cleanly.
- No jobs remained `queued`/`running` after the checks.

## Not tested live

- `continue_agent` against a real provider session (mock only).
- Cancellation and deadline behavior against a real OpenCode run (mock only).
- Parallel live agents and `max_concurrent` under real load.
- Non-RAIN providers, `auto_approve: true`, and other MCP hosts.
- Behavior under SIGKILL or a hard-crash recovery scenario.

## Reproduce

```sh
cd /Users/justin/agent-tools/relaygent
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tests/smoke_mcp.py
RELAYGENT_LIVE=1 .venv/bin/python tests/live_smoke.py
```

See [GUIDE.md](GUIDE.md#12-testing) for setup and live-test options.
