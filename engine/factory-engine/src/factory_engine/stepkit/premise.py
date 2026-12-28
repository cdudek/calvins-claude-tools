"""premise-check: the verdict is computed here, never decided by the model (B5)."""

from __future__ import annotations

from typing import Any

from factory_engine.stepkit.kit import Kit

BLOCKING = ("fixed", "false-premise")


def premise_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    verdict = str(out.get("verdict") or "unclear")
    evidence = [
        e
        for e in out.get("evidence") or []
        if isinstance(e, dict) and str(e.get("command") or "").strip() and e.get("result")
    ]
    if verdict in BLOCKING and evidence:
        proof = "; ".join(f"{e['command']} -> {str(e['result'])[:120]}" for e in evidence)
        # `fixed` is settled by the milestone's own checks, not by asking: the build goes on, and
        # every receipt is still owed. `false-premise` is the owner's call.
        outcome = "holds" if verdict == "fixed" else "blocked"
        return {"outcome": outcome, "log": f"premise {verdict}: {proof}"}
    note = f"premise {verdict} without evidence: not blocking" if verdict in BLOCKING else ""
    return {"outcome": "holds", "log": note}
