"""Review findings and the rule for which ones block (a port of sous's review/findings.ts).

A review reports findings in one fixed shape; code decides the outcome. An output with no
`findings` array is not a review, never a clean one.
"""

from __future__ import annotations

from typing import Any

BLOCKING_SEVERITIES = frozenset({"blocker", "major"})
SEVERITIES = ("blocker", "major", "minor", "nit")


def is_blocking(finding: dict[str, Any]) -> bool:
    return finding["severity"] in BLOCKING_SEVERITIES


def format_finding(f: dict[str, Any]) -> str:
    """`severity file:line message`, one line, for eval logs and comments."""
    line = f":{f['line']}" if f.get("line") is not None else ""
    return f"{f['severity']} {f['file']}{line} {f['message']}"


def _is_finding(v: Any) -> bool:
    return isinstance(v, dict) and all(
        isinstance(v.get(k), str) for k in ("severity", "file", "message")
    )


def findings_of(output: Any) -> list[dict[str, Any]] | None:
    """Recognises a review by shape: any output with a `findings` array. Entries that are not
    findings are dropped; None means not a review output."""
    if not isinstance(output, dict) or not isinstance(output.get("findings"), list):
        return None
    return [f for f in output["findings"] if _is_finding(f)]


NOT_A_REVIEW = "the output is not a review (no findings array)"
