"""Append-only spans in .factory/runs/<id>/events.jsonl. Nothing reads them to decide anything."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class EventLog:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.events: list[dict[str, Any]] = []  # also kept in memory, for tests and `walk`

    def span(
        self,
        *,
        step: str,
        visit: int,
        start: float,
        end: float,
        outcome: str | None,
        **extra: Any,
    ) -> None:
        """One `span.close`: seconds, then `model`, `tokens`, `turns`, `cost` and `note` in `extra`
        when known. A span is the line with an `end`; the log stays in its own file."""
        event = {
            "type": "span.close",
            "seconds": round(end - start, 3),
            "step": step,
            "visit": visit,
            "start": start,
            "end": end,
            "outcome": outcome,
            **{k: v for k, v in extra.items() if v is not None},
        }
        self.events.append(event)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps(event, sort_keys=True) + "\n")

    def mark(self, type: str, **fields: Any) -> None:
        """A point event (`span.open`, `run.end`) with a `type`: file only, `events` stays spans."""
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps({"type": type, **fields}, sort_keys=True) + "\n")
