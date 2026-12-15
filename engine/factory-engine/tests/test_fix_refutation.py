"""A fix builder's refutation survives a second visit of the same round and reaches the writer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.loader import SHIPPED
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.tasks import Out
from tests.test_native import MS, FakeAgent, call, env

FINDING = "hidden acceptance check failed: requirement 2. Observed: a thing"
REFUTED = {"status": "built", "commits": [], "refuted": [{"finding": FINDING, "reason": "no", "req": "req-1"}],
           "evidence": [{"req": "req-1", "command": "curl /x", "observed": "shown", "result": "PASS"}]}  # fmt: skip
LATER = {"status": "built", "commits": ["abc"], "refuted": [], "evidence": []}


class Seq(FakeAgent):
    """Answers each builder visit with the next scripted output."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        super().__init__()
        self.answers = list(answers)

    def run(self, c: Any) -> Any:
        res = super().run(c)
        return type(res)(output=self.answers.pop(0), log=res.log)


def test_a_later_visit_of_the_round_keeps_the_earlier_refutation_and_its_evidence(
    tmp_path: Path,
) -> None:
    tasks = FakeTasks()
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "g")
    finishes = iter([Out(False, "refused: AGENTS.md", "refused"), Out(True, "OK", "accepted")])
    tasks.replies["finish"] = lambda t: next(finishes)
    res = native.builder_fix(
        call("x", milestone=MS, kind="hidden", log=FINDING),
        env(Seq(REFUTED, LATER), tasks, tmp_path),
    )
    assert res.output is not None
    assert [r["finding"] for r in res.output["refuted"]] == [FINDING]
    assert res.output["evidence"] == [
        {"req": "req-1", "command": "curl /x", "observed": "shown", "result": "PASS"}
    ]


def test_a_commit_round_hands_its_evidence_to_hidden_tests(tmp_path: Path) -> None:
    tasks = FakeTasks()
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "g")
    out = {**REFUTED, "commits": ["abc"]}
    res = native.builder_fix(
        call("x", milestone=MS, kind="hidden", log=FINDING), env(Seq(out), tasks, tmp_path)
    )
    assert res.output is not None and res.output["evidence"] == [
        {"req": "req-1", "command": "curl /x", "observed": "shown", "result": "PASS"}]  # fmt: skip


def test_the_fix_prompt_says_how_to_report_a_failure_it_could_not_reproduce() -> None:
    text = (SHIPPED / "steps" / "builder-fix" / "prompt.md").read_text()
    assert "could not reproduce" in text and "never guess at a fix" in text


def test_the_writer_prompt_waits_for_a_condition_instead_of_reading_once() -> None:
    text = (SHIPPED / "steps" / "holdout-write" / "prompt.md").read_text()
    assert "poll until" in text and "both" in text and "settled" in text


def test_the_accepted_visits_observation_wins_over_the_refused_visits(tmp_path: Path) -> None:
    tasks = FakeTasks()
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "g")
    finishes = iter([Out(False, "refused: AGENTS.md", "refused"), Out(True, "OK", "accepted")])
    tasks.replies["finish"] = lambda t: next(finishes)
    stale = {**REFUTED, "evidence": [{"req": "req-1", "command": "curl /x", "observed": "old",
                                       "result": "FAIL"}]}  # fmt: skip
    res = native.builder_fix(
        call("x", milestone=MS, kind="hidden", log=FINDING),
        env(Seq(stale, REFUTED), tasks, tmp_path),
    )
    assert res.output is not None
    assert [(e["observed"], e["result"]) for e in res.output["evidence"]] == [("shown", "PASS")]
