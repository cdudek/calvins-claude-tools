"""Fixes of the second independent review of the proof-integrity work (codex review 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import risk
from factory_engine.context import call_name
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.tasks import Out
from tests.test_light_path import UI, ProbingAgent
from tests.test_native import call, env


def _agent(answers: list[dict[str, Any]], ctx_holder: list[Any]) -> Any:
    it = iter(answers)

    class Agent(ProbingAgent):
        def run(self, c: Any) -> Any:
            ctx_holder[0].log_path(c).parent.mkdir(parents=True, exist_ok=True)
            ctx_holder[0].log_path(c).write_text("x")  # the log the child process would open
            return type(super().run(c))(output=next(it))

    return Agent()


def _evidence(result: str) -> dict[str, Any]:
    return {"status": "built", "evidence": [
        {"req": "req-1", "command": "curl /a", "observed": "200", "result": result}]}  # fmt: skip


def _build(tmp: Path, finishes: list[Out], answers: list[dict[str, Any]]) -> FakeTasks:
    holder: list[Any] = [None]
    tasks = FakeTasks()
    tasks.replies["session_tasks"] = [Out(True, "T1 T2 T3"), Out(True, "T1 T2 T3"), Out(True, "")]
    it = iter(finishes)
    tasks.replies["finish_session"] = lambda order: next(it)
    e = env(_agent(answers, holder), tasks, tmp)
    holder[0] = e.ctx
    native.build_tasks(call("x", milestone=risk.collapse(UI)), e)
    return tasks


def test_a_refused_dirty_tree_records_no_evidence(tmp_path: Path) -> None:
    """The proof ran against uncommitted work that the retry may discard: HEAD never held it."""
    dirty = Out(False, "refused: uncommitted or untracked changes: x", "refused", dirty=True)
    tasks = _build(tmp_path, [dirty, Out(True, "OK", "accepted")],
                   [_evidence("PASS"), _evidence("INCONCLUSIVE")])  # fmt: skip
    assert [r["result"] for r in tasks.recs if r.get("t") == "evidence"] == ["INCONCLUSIVE"]


def test_each_builder_invocation_has_its_own_log_id(tmp_path: Path) -> None:
    clean = Out(False, "refused: AGENTS.md", "refused")
    tasks = _build(tmp_path, [clean, Out(True, "OK", "accepted")],
                   [_evidence("PASS"), _evidence("INCONCLUSIVE")])  # fmt: skip
    logs = [r["log"] for r in tasks.recs if r.get("t") == "evidence"]
    assert len(logs) == 2 and logs[0] != logs[1]


def test_call_name_numbers_a_retry_only() -> None:
    c = call("x", attempt=1)
    assert call_name(c) == "s-v1-i1" and call_name(call("x", attempt=2)) == "s-v1-i1-a2"


def test_a_failed_pr_lookup_before_a_vetoed_push_stops_the_push() -> None:
    """The armed PR could not be read, so it could not be disarmed: nothing is pushed."""
    from tests.test_overfit_1214 import ARMED, CI, OPEN
    from tests.test_publish import Gh, ship_it

    class Flaky(Gh):
        def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
            if (
                argv[:3] == ["gh", "pr", "list"]
                and "merged" not in argv
                and not any(c[:3] == argv[:3] and "merged" not in c for c in self.calls)
            ):
                self.calls.append(argv)
                return 1, "HTTP 401: Bad credentials"  # transient errors are retried
            return super().run(argv, cwd)

    sh = Flaky(view=ARMED, checks=[])
    out, _ = ship_it(sh, ci=CI, triageItems=[OPEN])
    assert out["output"]["status"] == "refused" and "look up" in out["output"]["why"]
    assert not any(c[:2] == ["git", "push"] for c in sh.calls)


def test_the_proof_round_brief_never_carries_the_verifiers_text() -> None:
    from tests.test_proof_round import rows, triage

    secret = "scenario hs-4 expected 42 observed 41"
    why = {"req-2": "req-2 (api): no builder PASS evidence"}
    got = triage(verify="proof", verifyLog=secret, verifyOut={**rows("req-2"), "proofReasons": why})
    assert got["log"] == "req-2 (api): no builder PASS evidence" and secret not in str(got)
    bare = triage(verify="proof", verifyLog=secret, verifyOut=rows("req-2"))  # no engine reason
    assert secret not in str(bare) and "req-2" in bare["log"]


def test_the_verify_eval_hands_triage_only_the_engines_reasons(tmp_path: Path) -> None:
    from tests.test_proof_round import unproven_row

    got = unproven_row(tmp_path, "normal")
    assert got["output"]["proofReasons"]["req-2"].startswith("req-2 (api): no builder PASS")


def test_a_residual_review_finding_does_not_skip_the_proof_round() -> None:
    from tests.test_overfit_1214 import OPEN
    from tests.test_proof_round import rows, triage

    ins = {"verify": "proof", "verifyOut": rows("req-2"), "standards": "findings",
           "standardsOut": {"findings": [OPEN["finding"]]}, "rounds": 1}  # fmt: skip
    one = triage(**ins)
    assert one["outcome"] == "proof" and one["carried"] and not one.get("items")
    stuck = triage(**ins, previous=one)  # the gap ids did not shrink: the guard ends the loop
    assert stuck["outcome"] == "done" and [u["id"] for u in stuck["unproven"]] == ["req-2"]
    assert any("standards" in i["reason"] for i in stuck["items"])  # both go to the owner


def test_a_proof_fix_that_changed_code_runs_the_reviews_again_and_an_evidence_visit_does_not() -> (
    None
):
    from tests.test_flows import run
    from tests.test_proof_round import PROOF, SETTLED

    def path_after(fix: Any) -> list[str]:
        out = {**SETTLED, "final-verify": [PROOF, "passed"], "fix-proof": [fix]}
        rec, path = run("release", out)
        assert rec.status == "done", rec.reason
        return path[path.index("fix-proof") :]

    landed = path_after({"outcome": "done", "output": {"changed": True}})
    assert "architecture-check" in landed and "standards" in landed
    assert "architecture-check" not in path_after("unchanged")


def test_a_heavy_plan_never_gets_the_proof_round_whatever_its_final_diff_measures(
    tmp_path: Path,
) -> None:
    from tests.test_proof_round import unproven_row

    assert unproven_row(tmp_path, "normal", light_plan=False)["outcome"] == "unproven"


def test_fresh_proof_resolves_an_unverified_row_but_never_an_observed_fail() -> None:
    from factory_engine.stepkit import verify

    exp = {"candidate": "abc1234", "requirements": [{"id": "req-2", "inputHash": "h"}]}
    own = [{"req": "req-2", "result": "PASS", "sha": "s", "observed": "ok", "command": "c"}]

    def carried(result: str) -> list[str]:
        row = {"id": "req-2", "result": result, "inputHash": "h", "observed": "x", "command": "c",
               "expected": "e", "candidate": "abc1234"}  # fmt: skip
        got = verify.light_carry({}, exp, own, {"requirements": [row]})
        return [c["id"] for c in got["carried"]]

    assert carried("UNVERIFIED") == ["req-2"] and carried("FAIL") == []


def test_an_observed_only_state_needs_no_transition_test() -> None:
    from tests.test_proof_integrity import states_answer

    done = {"name": "completed", "observedOnly": True}
    got = {**states_answer("error"), "states": ["error", done]}
    assert native._writer_error(got) is None  # a terminal state has no action out of it
    plain = {**states_answer("error"), "states": ["error", {"name": "completed"}]}
    assert "state completed: no test takes the main action" in str(native._writer_error(plain))


def test_a_state_name_may_have_spaces_but_no_other_punctuation_and_stays_short() -> None:
    from tests.test_proof_integrity import states_answer

    def err(name: str) -> str | None:
        done = {"name": name, "observedOnly": True}
        return native._writer_error({**states_answer("error"), "states": ["error", done]})

    assert err("awaiting payment") is None
    assert "short label" in str(err("awaiting: payment")) and "short label" in str(err("x" * 33))
