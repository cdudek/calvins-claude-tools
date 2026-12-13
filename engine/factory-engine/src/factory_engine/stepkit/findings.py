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


# exit codes that say the command did not run or did not finish, not that the defect exists
NOT_A_REPRODUCTION = (0, 124, 126, 127)


def reproduced(f: dict[str, Any]) -> bool:
    """Code ran the finding's `reproCommand` on the candidate (`checks.reproduce` records the
    result as `reproduction`) and it exited non-zero: the defect is there."""
    rep = f.get("reproduction")
    code = rep.get("exit") if isinstance(rep, dict) else None
    return isinstance(code, int) and code not in NOT_A_REPRODUCTION


def blocks(f: dict[str, Any]) -> bool:
    """A blocker or major blocks a security or standards review only when its `reproCommand` was
    run by code and failed on the candidate. Prose in `repro` blocks nothing: it is advice."""
    return is_blocking(f) and reproduced(f)


def why_advice(f: dict[str, Any]) -> str:
    rep = f.get("reproduction")
    if not str(f.get("reproCommand") or "").strip():
        return "no reproCommand"
    if not isinstance(rep, dict):
        return "reproCommand not run"
    if rep.get("timeout"):
        return "reproCommand timed out"
    return "reproCommand passed" if rep.get("exit") == 0 else "reproCommand could not run"


def advice(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The blockers and majors of a review whose reproduction did not fail, as open items."""
    return [
        {"reason": f"{format_finding(f)} ({why_advice(f)}: advice)", "finding": f}
        for f in findings
        if is_blocking(f) and not blocks(f)
    ]


def format_finding(f: dict[str, Any]) -> str:
    """`severity file:line message`, one line, for eval logs and comments."""
    line = f":{f['line']}" if f.get("line") is not None else ""
    more = [p for p in finding_files(f) if p != f["file"]]
    fix = f" (the fix touches {', '.join(more)})" if more else ""
    return f"{f['severity']} {f['file']}{line} {f['message']}{fix}"


def finding_files(f: dict[str, Any]) -> list[str]:
    """Every path a finding points at: its `file`, then the other paths its fix touches."""
    extra = [p for p in f.get("files") or [] if isinstance(p, str) and p]
    return list(dict.fromkeys([f["file"], *extra]))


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


def open_items(output: Any, schema: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """What a review left unfixed, as open items: its blocking findings, and each entry of an
    output field its own schema declares with `openItem: <label>` (the architecture check's
    stale sections and decisions without an ADR). An entry with a `verdict` (a UX check) counts
    only when it is FAIL."""
    items = [{"reason": format_finding(f), "finding": f}
             for f in findings_of(output) or [] if is_blocking(f)]  # fmt: skip
    props = (schema or {}).get("properties") or {}
    if isinstance(output, dict):
        for key, spec in props.items():
            if (
                isinstance(spec, dict)
                and spec.get("openItem")
                and isinstance(output.get(key), list)
            ):
                items += [
                    {"reason": f"{spec['openItem']}: {_entry(x)}"}
                    for x in output[key]
                    if not (isinstance(x, dict) and x.get("verdict", "FAIL") != "FAIL")
                ]
    return items


def _entry(x: Any) -> str:
    if isinstance(x, dict) and "check" in x:
        where = f" ({x['file']})" if x.get("file") else ""
        return f"{x['check']}{where}: {x.get('evidence', '')}"
    return str(x)


NOT_A_REVIEW = "the output is not a review (no findings array)"
