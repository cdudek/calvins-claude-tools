"""The retro record of one run, written by code when the run ends: no model, no parsing of logs.

`factory improve` and `factory weekly` read it from the run record (`rec.retro`).
"""

from __future__ import annotations

from typing import Any

from factory_engine.questions import ITEM
from factory_engine.record import RunRecord


def failure_mode(rec: RunRecord) -> str:
    """A short label: `none` for a done run, else the exhausted step, else where it stopped."""
    if rec.status == "done":
        return "none"
    if step := next((s for s, o in rec.outcomes.items() if o == "exhausted"), None):
        return f"exhausted:{step}"
    return f"{rec.status}:{rec.current or '?'}"


def build(rec: RunRecord, now: float) -> dict[str, Any]:
    return {
        "outcome": rec.status,
        "failureMode": failure_mode(rec),
        "reason": rec.reason,
        "seconds": round(max(now - rec.started, 0.0), 1),
        "visits": sum(rec.visits.values()),
        "rejections": sum(rec.rejections.values()),
        "fixRounds": sum(n for s, n in rec.visits.items() if s.startswith("fix")),
        "parks": sum(
            1
            for q in rec.questions
            if q.get("kind") != ITEM and str(q.get("text", "")).startswith("Take ")
        ),
        "openItems": len(rec.items),
    }
