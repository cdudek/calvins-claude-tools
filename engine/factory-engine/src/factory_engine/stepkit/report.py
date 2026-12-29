"""The verifier's typed report, checked against the request (A1-6).

The request (`expected`) is built by the step's prepare phase from the repo, never from the
agent: `{candidate, holdoutDigest, requirements: [{id, inputHash}]}`. The report must name the
revision it tested, the holdout digest and every expected requirement id; a PASS row only counts
when it carries that requirement's input hash and the candidate SHA. A missing id fails the report.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from factory_engine.stepkit.findings import findings_of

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


def _sid(ident: Any) -> str:
    """A hidden check's id as the verifier may write it: `scenario-1` or `path/scenario-1.md`."""
    return str(ident).rsplit("/", 1)[-1].removesuffix(".md")


def check(
    report: dict[str, Any] | None, expected: dict[str, Any], scenario_ids: Iterable[str] = ()
) -> Checked:
    """`scenario_ids`: every hidden check the private store holds that this report must answer
    (the final verify). Derived by code from the store, never from the report or the request."""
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
    ran = {s.get("id") for s in out.scenarios}
    answered = {
        _sid(i) for i in ran | {s.get("id") for s in expected.get("carriedScenarios") or []}
    }
    if unanswered := [i for i in scenario_ids if _sid(i) not in answered]:
        out.problems.append(f"no result for hidden check(s) {', '.join(unanswered)}")
    told = {_sid(i) for i in ran}
    owed = [str(i) for i in expected.get("recheckScenarios") or [] if _sid(i) not in told]
    if owed:
        out.problems.append(
            f"scenario(s) {', '.join(owed)} failed before and are not in the report"
        )
    again = [str(s["id"]) for s in expected.get("againScenarios") or []]
    if owed := [i for i in again if _sid(i) not in told]:
        out.problems.append(
            f"scenario(s) {', '.join(owed)} passed on earlier code and are not in the report"
        )
    out.findings = findings_of(report) or []
    return out


def _same_rev(a: str, b: str) -> bool:
    return len(a) >= 7 and (b.startswith(a) or a.startswith(b))


def verdict_of(
    report: dict[str, Any], expected: dict[str, Any], scenario_ids: Iterable[str] = ()
) -> str:
    """Computed, never read from the report: PASS iff the report names the candidate and the
    holdout digest and every expected requirement and every scenario is PASS. A finding never
    fails it (it is a follow-up item): only a failing run does."""
    chk = check(report, expected, scenario_ids)
    if not chk.ok:
        return "FAIL"
    return "PASS" if outcome_of(chk.rows, chk.scenarios) == "passed" else "FAIL"


def outcome_of(
    rows: dict[str, dict[str, Any]],
    scenarios: list[dict[str, Any]] = (),  # type: ignore[assignment]
) -> str:
    """passed | bug | gap | unverified from the accepted rows and scenarios: bug or gap only for a
    failing run (a requirement row or a scenario that is FAIL). A FAIL without a label is a bug; a
    failed scenario is a bug. Findings never decide it."""
    fails = [r for r in rows.values() if r.get("result") == "FAIL"]
    if any(s.get("result") == "FAIL" for s in scenarios):
        return "bug"
    if fails:
        return "bug" if any(r.get("label", "bug") != "gap" for r in fails) else "gap"
    unverified = [*rows.values(), *scenarios]
    return "unverified" if any(r.get("result") == "UNVERIFIED" for r in unverified) else "passed"
