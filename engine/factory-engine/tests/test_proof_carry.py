"""A later builder visit's weaker evidence (INCONCLUSIVE) never erases an earlier visit's PASS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import light
from factory_engine.stepkit import proof, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from tests.test_light_path import RECS, StaleChange, evidence, final
from tests.test_stepkit import M1, SHA, doc, kit


def ev(req: str, result: str, log: str) -> dict[str, Any]:
    return {**evidence(req, result), "log": log}


def latest(tmp: Path, recs: list[dict[str, Any]]) -> dict[str, str]:
    k = kit(FakeChange(recs=[*RECS, *recs]), FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp)
    got = verify.builder_evidence(doc(milestones=[{"id": "M1"}], scope="final"), k)
    return {e["req"]: f"{e['result']}@{e['log']}" for e in got}


def test_a_later_inconclusive_keeps_the_earlier_pass(tmp_path: Path) -> None:
    recs = [ev("req-1", "PASS", "v1"), ev("req-1", "INCONCLUSIVE", "v2")]
    assert latest(tmp_path, recs) == {"req-1": "PASS@v1"}


def test_a_later_fail_or_pass_still_wins(tmp_path: Path) -> None:
    assert latest(tmp_path, [ev("req-1", "PASS", "v1"), ev("req-1", "FAIL", "v2")]) == {
        "req-1": "FAIL@v2"}  # fmt: skip
    assert latest(tmp_path, [ev("req-1", "PASS", "v1"), ev("req-1", "PASS", "v2")]) == {
        "req-1": "PASS@v2"}  # fmt: skip
    assert latest(tmp_path, [ev("req-1", "INCONCLUSIVE", "v1"), ev("req-1", "PASS", "v2")]) == {
        "req-1": "PASS@v2"}  # fmt: skip


def test_w63_shape_the_first_visits_proof_is_carried_into_the_final_check(tmp_path: Path) -> None:
    recs = [ev("req-1", "PASS", "v1"), ev("req-2", "PASS", "v1"),
            ev("req-1", "INCONCLUSIVE", "v2"), ev("req-2", "INCONCLUSIVE", "v2")]  # fmt: skip
    out, _ = final(tmp_path, recs, None, tier="normal")
    assert [(r["id"], r["result"]) for r in out["output"]["requirements"]] == [
        ("req-1", "PASS"), ("req-2", "PASS")]  # fmt: skip


def test_an_earlier_pass_on_other_code_is_not_carried(tmp_path: Path) -> None:
    leg = StaleChange(recs=[*RECS, ev("req-1", "PASS", "v1"), ev("req-1", "INCONCLUSIVE", "v2")])
    # an unreadable diff is never a minor fix, so the other code's pass is not carried
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n"), "git diff": (1, "")}), tmp_path)
    out = verify.prepare(doc(milestones=[M1], scope="final", tier="normal", lightPlan=True), k)
    assert out["output"]["requirements"][0]["result"] == "UNVERIFIED"


def test_a_later_fail_is_never_carried_over_the_earlier_pass(tmp_path: Path) -> None:
    out, _ = final(
        tmp_path, [ev("req-1", "PASS", "v1"), ev("req-1", "FAIL", "v2"), ev("req-2", "PASS", "v1")],
        None, tier="normal")  # fmt: skip
    got = {r["id"]: r["result"] for r in out["output"]["requirements"]}
    assert got == {"req-1": "UNVERIFIED", "req-2": "PASS"}


def test_the_kept_pass_must_still_fit_its_kind_against_its_own_visit() -> None:
    notes = light.parse("## Requirements\n- req-1 [api]: when x, shall y.\n")
    e = {"req": "req-1", "command": "curl /a", "observed": "200 ok", "result": "PASS", "log": "v1"}
    cwd = Path(".")
    saw = {"v1": [("curl /a", "HTTP 200 ok")], "v2": []}
    assert proof.check(notes, [e], saw["v1"], cwd, visits=saw).fits["req-1"].ok
    bare = {"v1": [("curl /b", "nothing")], "v2": [("curl /a", "200 ok")]}  # v2 ran it, v1 did not
    assert not proof.check(notes, [e], bare["v1"] + bare["v2"], cwd, visits=bare).fits["req-1"].ok


def test_a_refused_visits_evidence_is_kept_for_the_resumed_visit_to_build_on(
    tmp_path: Path,
) -> None:
    """w63: finish refused the first visit for a stray file, the resumed visit reported only
    INCONCLUSIVE, and the first visit's live proof was never recorded at all."""
    from factory_engine import risk
    from factory_engine.stepkit import native
    from factory_engine.stepkit.fake import FakeTasks
    from factory_engine.tasks import Out
    from tests.test_light_path import UI, ProbingAgent
    from tests.test_native import call, env

    answers = iter([
        {"status": "built", "evidence": [{"req": "req-1", "command": "curl /a", "observed": "200",
                                          "result": "PASS"}]},
        {"status": "built", "evidence": [{"req": "req-1", "command": "ls", "observed": "x",
                                          "result": "INCONCLUSIVE"}]},
    ])  # fmt: skip

    class Agent(ProbingAgent):
        def run(self, c: Any) -> Any:
            res = super().run(c)
            return type(res)(output=next(answers))

    tasks = FakeTasks()
    tasks.replies["session_tasks"] = [Out(True, "T1 T2 T3"), Out(True, "T1 T2 T3"), Out(True, "")]
    verdicts = iter([Out(False, "refused: AGENTS.md", "refused"), Out(True, "OK", "accepted")])
    tasks.replies["finish_session"] = lambda order: next(verdicts)
    native.build_tasks(call("x", milestone=risk.collapse(UI)), env(Agent(), tasks, tmp_path))
    got = [r["result"] for r in tasks.recs if r.get("t") == "evidence"]
    assert got == ["PASS", "INCONCLUSIVE"]  # builder_evidence then keeps the PASS


def test_evidence_is_kept_per_state_not_per_requirement(tmp_path: Path) -> None:
    """Two passing captures of one requirement (default and error state) both reach the check."""
    recs = [{**ev("req-1", "PASS", "v1"), "state": "default"},
            {**ev("req-1", "PASS", "v1"), "state": "error"}]  # fmt: skip
    k = kit(FakeChange(recs=[*RECS, *recs]), FakeShell({"git rev-parse": (0, SHA + "\n")}),
            tmp_path)  # fmt: skip
    got = verify.builder_evidence(doc(milestones=[{"id": "M1"}], scope="final"), k)
    assert sorted(e["state"] for e in got) == ["default", "error"]
