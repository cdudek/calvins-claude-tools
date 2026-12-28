"""The light path's proof round: an unproven requirement goes back to the builder once per round
(not to a park), and a later visit's weaker evidence never erases an earlier visit's PASS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.stepkit import simple, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.test_flows import SHIPPED_OK, VALID, run
from tests.test_light_path import evidence, final
from tests.test_proof_carry import ev
from tests.test_stepkit import M1, SHA, doc, kit

# ---- defect A: unproven on the light path is a proof round, on the heavy path a park ----


def unproven_row(tmp: Path, tier: str, light_plan: bool = True) -> dict[str, Any]:
    (tmp / "changes" / "x").mkdir(parents=True)
    (tmp / "changes" / "x" / "change.md").write_text(
        "## Requirements\n- req-1 [other]: when x, shall y.\n- req-2 [api]: when z, shall w.\n"
    )
    out, leg = final(tmp, [ev("req-1", "PASS", "v1")], None, tier=tier)
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp)
    d = doc(out["output"], milestones=[M1], scope="final", tier=tier, lightPlan=light_plan)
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
        d = doc(rep, expected=exp, scope="final", tier=tier, lightPlan=True)
        assert verify.evaluate(d, kit(FakeChange(code="c0de"), tmp=tmp_path))["outcome"] == outcome


def triage(**ins: Any) -> dict[str, Any]:
    d = {"inputs": {"milestone": {"id": "M1"}, **ins}}
    out = simple.triage_run(d, None)["output"]  # type: ignore[arg-type]
    return {**simple.triage_eval({"output": out}, None), **out}  # type: ignore[arg-type]


def rows(*ids: str) -> dict[str, Any]:
    return {"requirements": [{"id": i, "result": "UNVERIFIED"} for i in ids]}


def test_triage_sends_a_proof_round_to_the_builder_with_the_reasons() -> None:
    why = {"req-2": "req-2 (api): why"}
    out = {**rows("req-2"), "proofReasons": why}
    got = triage(verify="proof", verifyLog="free text", verifyOut=out)
    assert got["outcome"] == "proof" and got["log"] == "req-2 (api): why"
    assert got["proofIds"] == ["req-2"] and got["proofRounds"] == 1


def test_triage_goes_on_after_a_proof_round_that_proved_nothing_new_naming_what_is_unproven() -> (
    None
):
    why = {"req-2": "req-2 (api): why", "req-3": "req-3 (other): later"}
    ins = {"verify": "proof", "verifyOut": {**rows("req-2", "req-3"), "proofReasons": why}}
    one = triage(**ins)
    two = triage(**ins, previous=one)
    assert two["outcome"] == "done" and "req-2" in two["note"]
    assert two["unproven"] == [{"id": "req-2", "reason": "req-2 (api): why"},
                               {"id": "req-3", "reason": "req-3 (other): later"}]  # fmt: skip


def test_a_proof_round_that_proved_what_it_was_asked_goes_on_with_what_its_change_reopened() -> (
    None
):
    """The round changed product code, so an earlier proof has to be shown again: it did prove
    something, and the round cap still ends the loop. A waived requirement is none it proved."""
    one = triage(verify="proof", verifyLog="l", verifyOut=rows("req-2"))
    left = rows("req-1", "req-3")
    done = {"requirements": [*left["requirements"], {"id": "req-2", "result": "PASS"}]}
    two = triage(verify="proof", verifyLog="l", verifyOut=done, previous=one)
    assert two["outcome"] == "proof" and two["proofIds"] == ["req-1", "req-3"]
    back = {"requirements": [*rows("req-2")["requirements"], {"id": "req-1", "result": "PASS"}]}
    three = triage(verify="proof", verifyLog="l", verifyOut=back, previous=two)
    assert three["outcome"] == "done" and "rounds spent" in three["note"]
    waived = triage(verify="proof", verifyLog="l", verifyOut=left, previous=one)
    assert waived["outcome"] == "done" and "newly proved" in waived["note"]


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


def test_the_release_goes_on_to_the_pr_after_a_proof_round_that_left_the_same_gaps() -> None:
    out = {**SETTLED, "final-verify": [PROOF] * 2, "fix-proof": ["unchanged"]}
    rec, path = run("release", out)
    assert rec.status == "done", rec.reason
    assert path.count("fix-proof") == 1 and path.count("final-verify") == 2  # w90: not four rounds
    assert path[-2:] == ["ship", "release-pr"] or "release-pr" in path


def test_release_pr_is_given_what_stayed_unproven() -> None:
    from factory_engine.loader import SHIPPED, load_merged

    step = load_merged(SHIPPED / "flows" / "release.yaml")[0].by_id()["release-pr"]
    assert step.with_["unproven"] == "steps.triage.output.unproven"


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


# ---- the PR: unproven requirements are listed, excused from the receipts and never auto-merged ----


def test_an_unproven_requirement_is_excused_by_the_release_receipts_only_when_named() -> None:
    from factory_engine.stepkit import receipts
    from tests.test_stepkit import full_release_ledger

    args = (full_release_ledger(), [M1], ["req-1", "req-9"], "c0de", None, True)
    assert any("req-9" in m for m in receipts.release_missing(*args))
    assert not any("req-9" in m for m in receipts.release_missing(*args, unproven=["req-9"]))


def test_the_release_pr_lists_each_unproven_requirement_and_is_never_auto_merged() -> None:
    from factory_engine.stepkit import publish
    from tests.test_publish import Gh
    from tests.test_stepkit import full_release_ledger, release_doc

    unproven = [{"id": "req-9", "reason": "req-9 (api): no builder PASS evidence"}]
    assert publish.vetoed({"unproven": unproven}) and not publish.vetoed({"unproven": []})
    sh = Gh(listed=(0, ""), create=(0, "https://x/pull/7"))
    leg = FakeChange(recs=full_release_ledger(), holdout="d1")
    ins = release_doc(requirements=["req-1", "req-2", "req-9"], unproven=unproven)
    out = publish.release_pr_run(ins, kit(leg, sh))["output"]
    assert out["status"] == "handoff", out
    create = next(c for c in sh.calls if c[:3] == ["gh", "pr", "create"])
    body = create[create.index("--body") + 1]
    assert "- **Open item:** unproven: req-9 (api): no builder PASS evidence" in body
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in sh.calls)


def test_a_requirement_nothing_can_capture_is_named_once_and_never_a_proof_round(
    tmp_path: Path,
) -> None:
    (tmp_path / "changes" / "x").mkdir(parents=True)
    (tmp_path / "changes" / "x" / "change.md").write_text(
        "## Requirements\n- req-1 [other]: when x, shall y.\n- req-2 [api]: when z, shall w.\n"
    )
    out, leg = final(tmp_path, [], None, tier="normal")
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp_path)
    d = doc(out["output"], milestones=[M1], scope="final", tier="normal", lightPlan=True)
    got = verify.evaluate(d, k)
    assert got["outcome"] == "proof"
    rep = got["output"]
    assert rep["notCapturable"] == {"req-1": "req-1 (other): not provable by capture"}
    assert "req-1" not in rep["proofReasons"] and "req-2" in rep["proofReasons"]
    only = {"requirements": [{"id": "req-1", "result": "UNVERIFIED"}],
            "notCapturable": rep["notCapturable"]}  # fmt: skip
    done = triage(verify="proof", verifyOut=only)
    assert done["status"] == "done" and done["unproven"][0]["id"] == "req-1"


def test_an_other_requirement_with_a_stored_command_is_not_exempt_from_a_proof_round(
    tmp_path: Path,
) -> None:
    (tmp_path / "changes" / "x").mkdir(parents=True)
    (tmp_path / "changes" / "x" / "change.md").write_text(
        "## Requirements\n- req-1 [other]: when x, shall y.\n"
    )
    out, leg = final(tmp_path, [evidence("req-1", "INCONCLUSIVE")], None, tier="normal")
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp_path)
    d = doc(out["output"], milestones=[M1], scope="final", tier="normal", lightPlan=True)
    got = verify.evaluate(d, k)
    assert got["outcome"] == "proof" and "req-1" in got["output"]["proofReasons"]
    assert "req-1" not in got["output"]["notCapturable"]


# w100/w101: the proof check worded every gap differently each round, so an equal-text guard never
# matched and three rounds ran (309 s, 360 s). Only the ids carry a signal.

W100 = [  # the gap ids of w100's triage visits 1-3, with their real changing texts
    {
        "req-12": "no proof from state loading; the side effect `curl` was not run",
        "req-13": "no builder PASS evidence",
        "req-14": "the side effect `curl` was not run",
    },
    {
        "req-12": "no proof from state loading",
        "req-13": "the start-state read `agent-browser eval` was not run after `record start`",
        "req-14": "the start-state read `agent-browser eval` was not run; `curl` is not a driver",
    },
    {"req-12": "no proof from state loading", "req-14": "the start-state read was not run"},
]


def w_visit(gaps: dict[str, str], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    asked = (previous or {}).get("proofIds") or []  # a report has a row for what is proved, too
    done = [{"id": i, "result": "PASS"} for i in asked if i not in gaps]
    seen = [*rows(*gaps)["requirements"], *done]
    out = {"verify": "proof", "verifyOut": {"requirements": seen, "proofReasons": gaps}}
    return triage(**out, previous=previous) if previous else triage(**out)


def test_w100_replay_the_same_ids_with_new_text_end_the_loop_after_one_round() -> None:
    first = w_visit(W100[0])
    assert first["outcome"] == "proof"
    second = w_visit(W100[1], first)  # the text changed, the ids did not
    assert second["outcome"] == "done"
    assert [u["id"] for u in second["unproven"]] == ["req-12", "req-13", "req-14"]


def test_shrinking_ids_keep_the_loop_going_until_the_cap() -> None:
    first = w_visit(W100[0])
    second = w_visit(W100[2], first)  # req-13 proved: progress
    assert second["outcome"] == "proof" and second["proofIds"] == ["req-12", "req-14"]
    shrunk = w_visit({"req-14": "still"}, second)
    assert shrunk["outcome"] == "done"  # cap: two rounds spent, even though ids shrank again


def test_the_cap_is_two_proof_rounds_whatever_the_progress() -> None:
    ids = ["req-1", "req-2", "req-3"]
    one = w_visit({i: "a" for i in ids})
    two = w_visit({i: "a" for i in ids[:2]}, one)
    assert one["outcome"] == "proof" and two["outcome"] == "proof"
    three = w_visit({"req-1": "a"}, two)
    assert three["outcome"] == "done" and [u["id"] for u in three["unproven"]] == ["req-1"]
    assert "2 proof rounds" in three["note"]
