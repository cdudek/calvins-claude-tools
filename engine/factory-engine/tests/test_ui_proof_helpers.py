"""A Claude stream-json run log from (command, output) pairs."""

from __future__ import annotations

import json

from factory_engine.stepkit import proof


def log_of(runs: list[tuple[str, str]]) -> str:
    lines = []
    for i, (cmd, out) in enumerate(runs):
        use = {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}
        res = {"type": "tool_result", "tool_use_id": f"t{i}", "content": out}
        lines.append(json.dumps({"type": "assistant", "message": {"content": [use]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [res]}}))
    return "\n".join(lines) + "\n"


def strict(seen: proof.Check, req: str) -> proof.Fit:
    """The requirement's fit with the advisory capture gaps counted: ok only when the gate passes
    and nothing was flagged for sampling (a capture gap never blocks; this is the complete view)."""
    fit, flag = seen.fits[req], seen.flags.get(req, "")
    return proof.Fit(fit.ok and not flag, fit.why or flag)
