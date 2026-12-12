"""The verifier's typed report, checked against the request (A1-6).

The request (`expected`) is built by the step's prepare phase from the repo, never from the
agent: `{candidate, holdoutDigest, requirements: [{id, inputHash}]}`. The report must name the
revision it tested, the holdout digest and every expected requirement id; a PASS row only counts
when it carries that requirement's input hash and the candidate SHA. A missing id fails the report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from factory_engine.stepkit.findings import findings_of, is_blocking

RESULTS = ("PASS", "FAIL", "UNVERIFIED")
NO_DIGEST = "none"
_RANK = {"FAIL": 1, "UNVERIFIED": 2, "PASS": 3}


def invalid(rows: Any) -> list[str]:
    """One problem per row whose result is not PASS, FAIL or UNVERIFIED: the report is malformed.
    Read before normalization or a check's proof, so an unknown result never hides a FAIL."""
    return [
        f"requirement {r.get('id')} has result {r.get('result')!r}"
        for r in rows or [] if isinstance(r, dict) and r.get("result") not in RESULTS
    ]  # fmt: skip


def normalized(rows: Any) -> list[dict[str, Any]]:
    """One row per requirement id, in first-seen order. Of duplicate rows the worst result wins
    whatever their order (an observed FAIL over UNVERIFIED over PASS), the first of equals: every
    reader (check, the outcome, the evidence file) sees the same row. A row with an unknown result
    is dropped (`invalid` reports it), so it can never outrank a FAIL."""
    best: dict[Any, dict[str, Any]] = {}
    for r in rows or []:
        if not isinstance(r, dict) or r.get("result") not in RESULTS:
            continue
        rid, rank = r.get("id"), _RANK[r["result"]]
        if rid not in best or rank < _RANK[best[rid]["result"]]:
            best[rid] = r
    return list(best.values())


@dataclass
class Checked:
    problems: list[str] = field(default_factory=list)
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)  # accepted rows by id
    scenarios: list[dict[str, Any]] = field(default_factory=list)  # `{id, result}` per holdout run
    findings: list[dict[str, Any]] = field(default_factory=list)  # neighbouring-flow findings

    @property
    def ok(self) -> bool:
        return not self.problems


def check(report: dict[str, Any] | None, expected: dict[str, Any]) -> Checked:
    out = Checked()
    if not isinstance(report, dict):
        out.problems.append("the report is not a JSON object")
        return out
    cand = str(expected["candidate"])
    if not _same_rev(str(report.get("testedRevision", "")), cand):
        out.problems.append(
            f"testedRevision {report.get('testedRevision')!r} is not the candidate {cand}"
        )
    want = expected.get("holdoutDigest") or NO_DIGEST
    if str(report.get("holdoutDigest") or NO_DIGEST) != want:
        out.problems.append(f"holdoutDigest {report.get('holdoutDigest')!r} is not {want}")
    out.problems += invalid(report.get("requirements"))
    rows = {r.get("id"): r for r in normalized(report.get("requirements"))}
    for req in expected["requirements"]:
        rid, row = req["id"], rows.get(req["id"])
        if row is None:
            out.problems.append(f"requirement {rid} is missing from the report")
            continue
        if row["result"] == "PASS" and (
            row.get("inputHash") != req["inputHash"]
            or not _same_rev(str(row.get("candidate", "")), cand)
        ):
            out.problems.append(
                f"PASS for {rid} does not carry its input hash and the candidate SHA"
            )
            continue
        out.rows[rid] = row
    for sc in report.get("scenarios") or []:
        if not isinstance(sc, dict) or sc.get("result") not in RESULTS:
            out.problems.append(
                f"scenario {sc.get('id') if isinstance(sc, dict) else sc!r} has no result"
            )
        else:
            out.scenarios.append(sc)
    out.findings = findings_of(report) or []
    return out


def _same_rev(a: str, b: str) -> bool:
    return len(a) >= 7 and (b.startswith(a) or a.startswith(b))


def to_legacy_markdown(report: dict[str, Any], expected: dict[str, Any]) -> str:
    """The `verify --report` file the 1.x ledger reads, written from the checked rows."""
    rev = str(expected["candidate"])
    lines = []
    rows = {r.get("id"): r for r in normalized(report["requirements"])}
    for req in expected["requirements"]:
        row = rows.get(req["id"])
        if row is None:
            continue
        label = f" | {row['label']}" if row.get("result") == "FAIL" and row.get("label") else ""
        lines.append(
            f"{req['id']} | {row.get('expected', '-')} | {row.get('observed', '-')} | "
            f"{row['result']} | {row.get('command', 'see the log')} {rev}{label}"
        )
        lines += [f"  - instance: {i}" for i in row.get("instances", [])]
    digest = expected.get("holdoutDigest") or NO_DIGEST
    scope = "Scope: narrowed\n" if report.get("narrow") else ""
    return (
        scope + "\n".join(lines) + f"\nTested revision: {rev}\nHoldout digest: {digest}\n"
        f"VERDICT: {verdict_of(report, expected)}\n"
    )


def verdict_of(report: dict[str, Any], expected: dict[str, Any]) -> str:
    """Computed, never read from the report: PASS iff the report names the candidate and the
    holdout digest, every expected requirement and every scenario is PASS, no finding blocks."""
    chk = check(report, expected)
    if not chk.ok:
        return "FAIL"
    return "PASS" if outcome_of(chk.rows, chk.scenarios, chk.findings) == "passed" else "FAIL"


def outcome_of(
    rows: dict[str, dict[str, Any]],
    scenarios: list[dict[str, Any]] = (),  # type: ignore[assignment]
    findings: list[dict[str, Any]] = (),  # type: ignore[assignment]
) -> str:
    """passed | bug | gap | unverified from the accepted rows, scenarios and findings. A FAIL
    without a label is a bug; a failed scenario or a blocking finding is a bug."""
    fails = [r for r in rows.values() if r.get("result") == "FAIL"]
    if any(s.get("result") == "FAIL" for s in scenarios) or any(is_blocking(f) for f in findings):
        return "bug"
    if fails:
        return "bug" if any(r.get("label", "bug") != "gap" for r in fails) else "gap"
    unverified = [*rows.values(), *scenarios]
    return "unverified" if any(r.get("result") == "UNVERIFIED" for r in unverified) else "passed"
