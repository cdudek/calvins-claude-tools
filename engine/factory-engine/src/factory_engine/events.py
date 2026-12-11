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
        """One span: `model`, `tokens`, `cost`, `log` and `note` go in `extra` when known."""
        event = {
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
