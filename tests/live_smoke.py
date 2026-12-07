"""Opt-in live check against a real OpenCode/RAIN model.

This spends inference quota and is never run by the normal test suite:

    RELAYGENT_LIVE=1 .venv/bin/python tests/live_smoke.py

Optional environment:
    RELAYGENT_LIVE_MODEL=rain/api-deepseek-4.1-flash
    RELAYGENT_LIVE_WORKSPACE=/path/to/scratch
    RELAYGENT_LIVE_PROMPT="Reply with exactly: relaygent ok"

An optional workspace must be inside the config's trusted.project_roots; the
generated permission plan rejects anything outside that boundary.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from relaygent.config import load  # noqa: E402
from relaygent.manager import Manager  # noqa: E402


async def main() -> int:
    if os.environ.get("RELAYGENT_LIVE") != "1":
        print("refusing to spend quota without RELAYGENT_LIVE=1", file=sys.stderr)
        return 2
    settings = load()
    model = os.environ.get("RELAYGENT_LIVE_MODEL", settings.default_model)
    workspace = os.environ.get("RELAYGENT_LIVE_WORKSPACE", str(settings.default_workspace))
    prompt = os.environ.get(
        "RELAYGENT_LIVE_PROMPT",
        "Reply with exactly: relaygent ok. Do not use any tools.",
    )
    manager = Manager(settings)
    try:
        job = await manager.spawn(
            prompt=prompt, model=model, label="live-smoke", workspace=workspace,
            timeout_seconds=300,
        )
        print("spawned", job["id"], "model", model, "workspace", workspace)
        result = await manager.wait([job["id"]], 300)
        final = manager.snapshot(job["id"], events=20, output_chars=20_000)
        print(json.dumps(final, indent=2))
        if result["timed_out"] or final["status"] != "succeeded":
            return 1
        if "relaygent ok" not in (final.get("output") or "").lower():
            print("unexpected output", file=sys.stderr)
            return 1
        return 0
    finally:
        await manager.shutdown()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
