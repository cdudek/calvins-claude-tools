"""The light path's proof round: an unproven requirement goes back to the builder once per round
(not to a park), and a later visit's weaker evidence never erases an earlier visit's PASS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.stepkit import simple, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.test_flows import SHIPPED_OK, VALID, run
from tests.test_light_path import final
from tests.test_proof_carry import ev
from tests.test_stepkit import M1, SHA, doc, kit

# ---- defect A: unproven on the light path is a proof round, on the heavy path a park ----


def unproven_row(tmp: Path, tier: str) -> dict[str, Any]:
    (tmp / "changes" / "x").mkdir(parents=True)
    (tmp / "changes" / "x" / "change.md").write_text(
        "## Requirements\n- req-1 [other]: when x, shall y.\n- req-2 [api]: when z, shall w.\n"
    )
    out, leg = final(tmp, [ev("req-1", "PASS", "v1")], None, tier=tier)
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp)
    d = doc(out["output"], milestones=[M1], scope="final", tier=tier)
    return verify.evaluate(d, k)


def test_a_light_unproven_requirement_is_a_proof_round_naming_kind_and_reason(
    tmp_path: Path,
) -> None:
    got = unproven_row(tmp_path, "normal")
    assert got["outcome"] == "proof"
    assert "req-2 (api)" in got["log"] and "req-1" not in got["log"]
    assert "no builder PASS evidence" in got["log"]  # the proof check's own reason


def test_a_high_tier_unproven_requirement_still_parks(tmp_path: Path) -> None:
    from tests.test_stepkit import good_report, request

    exp = request()
    rep = good_report(exp)
    rep["requirements"][1].update(result="UNVERIFIED", observed="no live run")
    for tier, outcome in (("high", "unproven"), ("normal", "proof")):
        d = doc(rep, expected=exp, scope="final", tier=tier)
        assert verify.evaluate(d, kit(FakeChange(code="c0de"), tmp=tmp_path))["outcome"] == outcome


def triage(**ins: Any) -> dict[str, Any]:
    d = {"inputs": {"milestone": {"id": "M1"}, **ins}}
    out = simple.triage_run(d, None)["output"]  # type: ignore[arg-type]
    return {**simple.triage_eval({"output": out}, None), **out}  # type: ignore[arg-type]


def rows(*ids: str) -> dict[str, Any]:
    return {"requirements": [{"id": i, "result": "UNVERIFIED"} for i in ids]}


def test_triage_sends_a_proof_round_to_the_builder_with_the_reasons() -> None:
    got = triage(verify="proof", verifyLog="req-2 (api): why", verifyOut=rows("req-2"))
    assert got["outcome"] == "proof" and got["log"] == "req-2 (api): why"
    assert got["proofIds"] == ["req-2"] and got["stalled"] == 0


def test_triage_parks_after_two_proof_rounds_that_proved_nothing_new() -> None:
    ins = {"verify": "proof", "verifyLog": "l", "verifyOut": rows("req-2")}
    one = triage(**ins)
    two = triage(**ins, previous=one)
    assert two["outcome"] == "proof" and two["stalled"] == 1
    three = triage(**ins, previous=two)
    assert three["outcome"] == "park" and "req-2" in three["note"]


def test_progress_resets_the_stall_count() -> None:
    first = triage(verify="proof", verifyLog="l", verifyOut=rows("req-1", "req-2"))
    stalled = triage(
        verify="proof", verifyLog="l", verifyOut=rows("req-1", "req-2"), previous=first
    )
    assert stalled["stalled"] == 1
    gained = triage(verify="proof", verifyLog="l", verifyOut=rows("req-2"), previous=stalled)
    assert gained["outcome"] == "proof" and gained["stalled"] == 0


def test_a_proof_round_that_ends_proven_goes_on_clean() -> None:
    first = triage(verify="proof", verifyLog="l", verifyOut=rows("req-2"))
    assert triage(verify="passed", previous=first)["outcome"] == "clean"


# the flow: final-verify -> gate -> triage -> fix-proof -> (suites | reviews) -> final-verify

PROOF = {"outcome": "proof", "output": {**VALID["verifier"], **rows("req-2")}, "log": "req-2 (api)"}
SETTLED = {**SHIPPED_OK, "harden": ["clean"], "suites": ["passed"] * 3, "gate": ["passed"] * 3,
           "standards": ["clean"] * 3, "architecture-check": ["current"] * 3}  # fmt: skip


def test_the_release_runs_a_proof_round_then_suites_then_final_verify() -> None:
    out = {**SETTLED, "final-verify": [PROOF, "passed"], "fix-proof": ["done"]}
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-proof")
    assert path[at - 2 : at + 3] == ["gate", "triage", "fix-proof", "suites", "hidden-tests"]
    assert path.count("final-verify") == 2


def test_a_proof_round_that_changed_no_code_skips_the_suites() -> None:
    out = {**SETTLED, "final-verify": [PROOF, "passed"], "fix-proof": ["unchanged"]}
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    at = path.index("fix-proof")
    assert "suites" not in path[at:] and path.count("suites") == 1


def test_the_release_parks_after_two_proof_rounds_that_proved_nothing_new() -> None:
    out = {**SETTLED, "final-verify": [PROOF] * 3, "fix-proof": ["unchanged"] * 2}
    rec, path = run("release", out)
    assert rec.status == "park" and "req-2" in rec.reason, rec.reason
    assert path.count("fix-proof") == 2 and path.count("final-verify") == 3


# ---- the builder's proof visit ----

ANSWER = {"status": "built", "commits": [], "notes": "ran it", "evidence": [
    {"req": "req-2", "command": "curl /x", "observed": "200", "result": "PASS"}]}  # fmt: skip


def test_a_proof_round_that_changes_nothing_records_its_evidence_and_is_unchanged(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit import native
    from factory_engine.stepkit.fake import FakeTasks
    from factory_engine.tasks import Out
    from tests.test_native import MS, FakeAgent, call, env

    tasks = FakeTasks({"finish": Out(True, "M1-gap1 no changes", "nochange")})
    agent = FakeAgent({"builder": ANSWER})
    res = native.builder_fix(
        call("x", milestone=MS, kind="proof", log="req-2 (api): no builder PASS evidence"),
        env(agent, tasks, tmp_path, plan={"light": True}),
    )
    assert res.output is not None and res.output["status"] == "unchanged"
    assert [r["req"] for r in tasks.recs if r.get("t") == "evidence"] == ["req-2"]
    assert agent.calls[0].inputs["log"].startswith("req-2 (api)")
    assert "*" in agent.calls[0].inputs["owned"]  # a defect the proof shows may need a new file


def test_a_proof_round_that_commits_a_fix_is_done_and_goes_through_the_suites(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit import native
    from factory_engine.stepkit.fake import FakeTasks
    from tests.test_native import MS, FakeAgent, call, env

    res = native.builder_fix(
        call("x", milestone=MS, kind="proof", log="req-2 (api): why"),
        env(FakeAgent({"builder": ANSWER}), FakeTasks(), tmp_path),
    )
    assert res.output is not None and res.output["status"] == "done"


def test_the_proof_step_declares_the_unchanged_outcome_and_the_proof_kind() -> None:
    from factory_engine.loader import SHIPPED, load_stepdefs

    assert "unchanged" in load_stepdefs(SHIPPED / "steps")["proof-fix"].outcomes
    assert "proof" in load_stepdefs(SHIPPED / "steps")["final-verify"].outcomes
    assert "proof" in load_stepdefs(SHIPPED / "steps")["review-triage"].outcomes
