"""OpenCode 2.x non-interactive adapter.

The relevant output contract is the JSONL emitter in
`packages/cli/src/run/noninteractive.ts` at tag v2.4.3. Every record is
`{type, timestamp, sessionID, ...}`. Text arrives as deltas in
`part.text`; tool and step records carry a `part` object.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any


MAX_LINE = 1_048_576


class ProtocolError(ValueError):
    pass


@dataclass(frozen=True)
class Parsed:
    kind: str
    session_id: str | None = None
    text: str | None = None
    meta: dict[str, Any] | None = None


def _clip(value: Any, limit: int = 2_000) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


def _part(record: dict) -> dict:
    part = record.get("part")
    return part if isinstance(part, dict) else {}


def parse_line(line: str) -> Parsed | None:
    """Parse one JSONL record. Unknown or malformed records are ignored."""
    if len(line) > MAX_LINE:
        raise ProtocolError("record exceeds the line limit")
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        raise ProtocolError("record is not valid JSON") from None
    if not isinstance(record, dict):
        raise ProtocolError("record is not an object")

    kind = record.get("type")
    part = _part(record)
    session_id = record.get("sessionID") or part.get("sessionID")
    if not isinstance(session_id, str):
        session_id = None

    if kind == "text":
        text = part.get("text")
        if not isinstance(text, str):
            raise ProtocolError("text record without text")
        return Parsed("text", session_id, text)

    if kind == "reasoning":
        return None

    if kind == "tool_use":
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        tool = part.get("tool") or "tool"
        status = state.get("status") or "unknown"
        detail = state.get("error") if status == "error" else state.get("title")
        text = f"{tool} [{status}]"
        if detail:
            text += f": {_clip(detail, 300)}"
        meta = {
            "tool": tool,
            "status": status,
            "input": _clip(json.dumps(state.get("input"), default=str), 2_000)
            if state.get("input") is not None else None,
            "output": _clip(state.get("output")),
        }
        return Parsed("tool", session_id, text, meta)

    if kind in ("step_start", "step_finish"):
        meta: dict[str, Any] = {}
        for key in ("reason", "cost", "tokens"):
            if key in part:
                meta[key] = part[key]
        return Parsed(kind, session_id, None, meta or None)

    if kind == "error":
        error = record.get("error") if isinstance(record.get("error"), dict) else {}
        message = error.get("message") or "unknown provider error"
        return Parsed("error", session_id, _clip(message), {"type": error.get("type")})

    if kind == "background_wait":
        jobs = record.get("jobs")
        count = len(jobs) if isinstance(jobs, list) else 0
        return Parsed("background_wait", session_id, f"waiting for {count} background job(s)")

    if kind == "retry":
        attempt = record.get("attempt")
        error = record.get("error") if isinstance(record.get("error"), dict) else {}
        message = error.get("message") or "retrying"
        return Parsed("retry", session_id, f"retry {attempt}: {_clip(message, 300)}")

    return None


def usage_from(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    if not meta:
        return None
    usage: dict[str, Any] = {}
    if "cost" in meta:
        usage["cost"] = meta["cost"]
    if "tokens" in meta:
        usage["tokens"] = meta["tokens"]
    return usage or None
