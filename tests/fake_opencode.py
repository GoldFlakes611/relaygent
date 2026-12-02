#!/usr/bin/env python3
"""Deterministic stand-in for `opencode run --format json`."""

import json
import os
import sys
import time


def emit(record):
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


def main() -> int:
    args = sys.argv[1:]
    session = None
    if "--session" in args:
        session = args[args.index("--session") + 1]
    session = session or "ses_fake_0001"
    prompt = sys.stdin.read()

    emit({"type": "step_start", "timestamp": 1, "sessionID": session, "part": {"type": "step_start"}})
    if "FAIL" in prompt:
        print("synthetic failure", file=sys.stderr)
        emit({"type": "error", "timestamp": 2, "sessionID": session,
              "error": {"type": "unknown", "message": "synthetic provider failure"}})
        return 7
    if "SLOW" in prompt:
        print("slow worker ready", file=sys.stderr)
        time.sleep(30)
    for piece in ("Hello", " ", "world"):
        emit({"type": "text", "timestamp": 2, "sessionID": session,
              "part": {"type": "text", "text": piece, "sessionID": session}})
    emit({"type": "tool_use", "timestamp": 3, "sessionID": session,
          "part": {"type": "tool", "tool": "read", "sessionID": session,
                   "state": {"status": "completed", "input": {"path": "a.txt"},
                             "output": "file contents"}}})
    emit({"type": "step_finish", "timestamp": 4, "sessionID": session,
          "part": {"type": "step_finish", "reason": "stop",
                   "cost": 0.001, "tokens": {"input": 10, "output": 3}}})
    print("fake agent finished", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
