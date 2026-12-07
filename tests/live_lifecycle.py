"""Opt-in live check for cancellation and deadline enforcement.

This spends a small amount of inference quota and is never run by the normal
test suite:

    RELAYGENT_LIVE=1 .venv/bin/python tests/live_lifecycle.py

The check uses two deliberately long prompts:

* one job is cancelled while it is running;
* one job is given a two-second deadline and must end as ``timed_out``.

Both jobs use the configured default model and workspace. The manager is the
same one the MCP server uses, so process-group termination is exercised for
real. The configured ``auto_approve`` value and generated permission plan are
used unchanged; the prompts do not use tools.
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relaygent.config import load  # noqa: E402
from relaygent.manager import Manager  # noqa: E402

LONG_PROMPT = (
    "Write a detailed technical essay about distributed systems. Keep writing "
    "until you have produced at least 2000 words. Do not use any tools."
)

FINAL_STATUSES = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}


async def _wait_for_status(manager: Manager, job_id: str, statuses: set[str],
                           timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        job = manager.snapshot(job_id)
        if job["status"] in statuses:
            return job
        if time.monotonic() >= deadline:
            return job
        await asyncio.sleep(0.2)


def _record(kind: str, job: dict, started: float) -> dict:
    return {
        "kind": kind,
        "id": job["id"],
        "status": job["status"],
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "error": job["error"],
        "usage": job.get("usage"),
    }


async def main() -> int:
    if os.environ.get("RELAYGENT_LIVE") != "1":
        print("refusing to spend quota without RELAYGENT_LIVE=1", file=sys.stderr)
        return 2

    settings = load()
    model = os.environ.get("RELAYGENT_LIVE_MODEL", settings.default_model)
    manager = Manager(settings)
    results: list[dict] = []
    try:
        # Deadline: a two-second limit must terminate the process group.
        deadline_job = await manager.spawn(
            prompt=LONG_PROMPT, model=model, label="live-deadline",
            timeout_seconds=2,
        )
        started = time.monotonic()
        deadline_final = await _wait_for_status(
            manager, deadline_job["id"], FINAL_STATUSES, timeout=60,
        )
        results.append(_record("deadline", deadline_final, started))

        # Cancellation: wait until the process is actually running, then cancel.
        cancel_job = await manager.spawn(
            prompt=LONG_PROMPT, model=model, label="live-cancel",
            timeout_seconds=300,
        )
        await _wait_for_status(
            manager, cancel_job["id"], {"running"}, timeout=15,
        )
        started = time.monotonic()
        await manager.cancel(cancel_job["id"])
        cancel_final = await _wait_for_status(
            manager, cancel_job["id"], FINAL_STATUSES, timeout=60,
        )
        results.append(_record("cancel", cancel_final, started))
    finally:
        await manager.shutdown()

    print(json.dumps(results, indent=2))
    ok = (
        results[0]["status"] == "timed_out"
        and results[1]["status"] == "cancelled"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
