"""A Claude stream-json run log from (command, output) pairs."""

from __future__ import annotations

import json


def log_of(runs: list[tuple[str, str]]) -> str:
    lines = []
    for i, (cmd, out) in enumerate(runs):
        use = {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}
        res = {"type": "tool_result", "tool_use_id": f"t{i}", "content": out}
        lines.append(json.dumps({"type": "assistant", "message": {"content": [use]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [res]}}))
    return "\n".join(lines) + "\n"
