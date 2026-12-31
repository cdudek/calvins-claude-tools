"""The lean test cadence: the default. `cadence: full` in .factory/factory.yaml is today's."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import risk
from factory_engine.cli_go import engine_plan
from factory_engine.config import DEFAULT_RISK, load_cadence
from factory_engine.schema import SchemaError
from factory_engine.stepkit import publish, receipts, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.conftest import gate_row

from .test_flows import PLAN, SHIPPED_OK, run
from .test_stepkit import M1, SHA, doc, kit, request

LEAN = {"cadence": "lean", "full": False}
LOW = {"cadence": "lean", "run": {"verify": False}}
HIGH = {"cadence": "lean", "run": {"verify": True}}


def test_the_default_is_lean_and_full_is_a_switch(tmp_path: Path) -> None:
    assert load_cadence(tmp_path) == "lean"
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("cadence: full\n")
    assert load_cadence(tmp_path) == "full"
    (tmp_path / ".factory" / "factory.yaml").write_text("cadence: sometimes\n")
    with pytest.raises(SchemaError):
        load_cadence(tmp_path)
    block = {"milestones": [{"id": "M1"}]}
    assert engine_plan(block, {})["cadence"] == "lean" and not engine_plan(block, {})["full"]
    plan = engine_plan(block, {}, "full")
    assert plan["cadence"] == "full" and plan["full"] is True  # recorded in the run record


# ---- the milestone: an agent verifier on a high tier only ----


def test_no_tier_gets_the_milestone_verifier_by_default_and_a_repo_can_keep_it() -> None:
    """Owner, 2026-12-12: the builder proves each change and the release verifies the PR head
    once; the milestone's own agent verifier ran 3 times in r28 for nothing the final one missed."""

    def runs(rules: dict[str, Any], **sig: Any) -> bool:
        return bool(risk.decide(risk.Signals(**sig), rules)["run"]["verify"])

    for sig in ({"lines": 3, "files": 1}, {"lines": 150, "files": 2}, {"lines": 900, "files": 2},
                {"risky": True}, {"guards": True}):  # fmt: skip
        assert not runs(DEFAULT_RISK, **sig), sig
    kept = {**DEFAULT_RISK, "stations": {**DEFAULT_RISK["stations"],
            "high": {**DEFAULT_RISK["stations"]["high"], "verify": "on"}}}  # fmt: skip
    assert runs(kept, risky=True) and not runs(kept, lines=3, files=1)


def test_lean_prepare_skips_the_agent_on_low_and_keeps_it_on_high_and_under_full(
    tmp_path: Path,
) -> None:
    k = kit(FakeChange(), FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp_path)
    assert verify.prepare(doc(milestones=[M1], **LOW), k)["skip"] is True
    for keep in (HIGH, {"cadence": "full", "run": {"verify": False}}, {}):
        assert "skip" not in verify.prepare(doc(milestones=[M1], **keep), k)


def test_a_lean_milestone_is_proved_by_its_checks_in_code_and_a_failing_check_is_a_bug(
    tmp_path: Path,
) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("checks:\n  - command: make check\n")
    change = FakeChange(code="c0de")
    d = doc({}, expected=request(), **LOW)
    ok = verify.evaluate(d, kit(change, FakeShell({"git diff": (0, "src/a.py\n")}), tmp_path))
    assert ok["outcome"] == "passed" and "no agent verify" in str(ok["log"])
    assert not [r for r in change.recs if r["t"] == "verify"]  # no verifier receipt is claimed
    bad = FakeShell({"git diff": (0, "src/a.py\n"), "bash -c": (1, "boom")})
    other = FakeChange(code="beef")  # the same code would not run its passing checks again
    assert verify.evaluate(d, kit(other, bad, tmp_path))["outcome"] == "bug"


def test_integrate_wants_a_verifier_receipt_only_where_a_verifier_ran() -> None:
    recs = [
        {"t": "accepted", "M": "M1", "T": "T1"}, {"t": "accepted", "M": "M1", "T": "T2"},
        gate_row(),
    ]  # fmt: skip
    assert receipts.verify_runs(LOW) is False
    assert receipts.verify_runs(HIGH) and receipts.verify_runs({**LOW, "cadence": "full"})
    assert receipts.verify_runs({})  # unknown: the strict reading
    assert not receipts.milestone_missing(recs, M1, "c0de", None, verify=False)
    assert any("verify" in m for m in receipts.milestone_missing(recs, M1, "c0de", None))


def test_a_risky_release_keeps_its_security_review_under_lean() -> None:
    _, path = run("release", {"harden": ["clean"], **SHIPPED_OK, "security": ["passed"]},
                  risky=True, **LEAN)  # fmt: skip
    assert "security" in path and "security(skipped)" not in path


def test_lean_and_full_walk_the_same_milestone_visits() -> None:
    flow = {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
            "ship": ["integrate"], "integrate": ["merged"]}  # fmt: skip
    assert run("milestone", flow, **LEAN)[1] == run("milestone", flow)[1]  # the agent is the gap


# ---- the release ----

REL = {"harden": ["clean"], **SHIPPED_OK}


def test_lean_release_verifies_once_with_every_scenario_before_it_publishes() -> None:
    rec, path = run("release", REL, **LEAN)
    assert rec.status == "done"
    assert path.count("final-verify") == 1 and path.index("final-verify") < path.index("release-pr")
    assert rec.plan["cadence"] == "lean"


def test_a_same_code_sync_reuses_the_gate_receipt_under_lean_and_regates_under_full() -> None:
    out = {**REL, "sync": ["same-code"], "regate": ["passed"]}
    _, lean = run("release", out, **LEAN)
    assert lean[lean.index("sync") + 1 :] == ["regate(skipped)", "release-pr"]
    assert lean.count("suites") == 1  # no suite run, no second verify
    _, full = run("release", out)
    assert full[full.index("sync") + 1 :] == ["regate", "release-pr"]


def test_a_candidate_with_failing_suites_never_ships_under_lean() -> None:
    rec, path = run("release", {**REL, "suites": ["failed"], "fix-suites": ["exhausted"]}, **LEAN)
    assert rec.status == "park" and "release-pr" not in path
    # and a milestone's record, or one of other code, is none for the release: the checks run again
    for row in (gate_row(), gate_row(scope="release", tree="0ld")):
        assert receipts.gate([row], "M1", "release", "b" * 40, "c0de", "") is None


def test_the_release_candidate_needs_a_pass_for_every_requirement_whatever_the_cadence() -> None:
    built = [{"t": "accepted", "M": "M1", "T": "T1"}, {"t": "accepted", "M": "M1", "T": "T2"}]
    missing = receipts.release_missing(built, [M1], ["req-1", "req-2"], "c0de", None, False)
    assert any("verify: no verifier PASS at the release candidate for req-1, req-2" in m
               for m in missing)  # fmt: skip


def test_the_pr_body_names_the_cadence() -> None:
    assert "- **Test cadence:** lean" in publish.pr_body("x", cadence="lean")
    assert "Test cadence" not in publish.pr_body("x")


def test_the_walk_plan_is_full_for_the_existing_flow_tests() -> None:
    assert PLAN["cadence"] == "full"


# ---- nothing built is never done ----


def _empty_run() -> list[dict[str, Any]]:
    return [
        {"t": "nochange", "M": "M1", "T": "T1"}, {"t": "nochange", "M": "M1", "T": "T2"},
        gate_row(),
    ]  # fmt: skip


def test_a_milestone_that_built_nothing_is_refused_without_pass_evidence_even_when_lean() -> None:
    recs = _empty_run()
    inconclusive = {"t": "evidence", "M": "M1", "req": "req-1", "result": "INCONCLUSIVE"}
    for seen in (recs, [*recs, inconclusive]):  # INCONCLUSIVE never counts
        for verify_on in (False, True):
            missing = receipts.milestone_missing(seen, M1, "c0de", None, verify=verify_on)
            assert any(m.startswith("proof: M1 built nothing for req-1") for m in missing)
        assert any(m.startswith("proof:") for m in receipts.release_missing(
            [*seen, {"t": "merged", "M": "M1"}], [M1], [], "c0de", None, True))  # fmt: skip


def test_pass_evidence_for_the_requirement_lets_a_no_change_milestone_through() -> None:
    proof = [{"t": "evidence", "M": "M1", "req": r, "result": "PASS"} for r in ("req-1", "req-2")]
    missing = receipts.milestone_missing([*_empty_run(), *proof], M1, "c0de", None, verify=False)
    assert not [m for m in missing if m.startswith("proof:")]
    after = {**proof[0], "result": "FAIL"}  # the latest row wins
    again = receipts.milestone_missing([*_empty_run(), *proof, after], M1, "c0de", None, False)
    assert any(m.startswith("proof:") for m in again)
