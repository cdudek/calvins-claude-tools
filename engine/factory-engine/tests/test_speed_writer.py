"""Speed pass, hidden-test writer: a top-up asks only for what is missing, each attempt has its
own log, and a transient state is never required coverage."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import design, native
from tests.test_worktype_review import REAL_REQS, Scripted, writer_answer, writer_env

EMPTY_REQ = "On the guestbook page the empty state says there are no entries."
ERROR_REQ = "On the guestbook page the form error shows the topic message."
MISSING = [EMPTY_REQ, ERROR_REQ]  # the design states the first answer left out


def test_a_design_gap_asks_only_for_the_missing_tests_and_merges_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Scripted(writer_answer(REAL_REQS), writer_answer(MISSING))
    e, c = writer_env(tmp_path, agent, monkeypatch)
    res = native.holdout_write(c, e)
    assert "ONLY" in agent.calls[1].correction and "empty" in agent.calls[1].correction
    assert res.output["written"] == 6  # the first four stay, the top-up adds two
    assert "flagged" not in res.output  # the gap is closed


def test_a_top_up_that_breaks_the_answer_keeps_the_first_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Scripted(writer_answer(REAL_REQS), {"scenarios": "none", "tests": []})
    e, c = writer_env(tmp_path, agent, monkeypatch)
    res = native.holdout_write(c, e)
    assert res.outcome == "written" and res.output["written"] == 4
    assert any("empty" in f for f in res.output["flagged"])


class Logging(Scripted):
    """Writes the log of every call, like a real agent port does."""

    ctx: Any = None

    def run(self, call: StepCall) -> Result:
        log = self.ctx.log_path(call)
        log.parent.mkdir(parents=True, exist_ok=True)
        assert not log.exists(), "an attempt opened the log of an earlier one"
        log.write_text("x")
        return super().run(call)


def test_every_writer_attempt_has_its_own_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Logging(writer_answer(REAL_REQS), writer_answer(MISSING))
    e, c = writer_env(tmp_path, agent, monkeypatch)
    agent.ctx = e.ctx
    native.holdout_write(c, e)
    assert [x.inputs.get("attempt") for x in agent.calls] == [None, 2]


@pytest.mark.parametrize(
    "name", ["loading", "Submitting", "saving", "loading spinner", "sending state"]
)
def test_a_transient_state_is_never_required_coverage(name: str) -> None:
    assert design.transient(name)
    out = {**writer_answer(REAL_REQS), "mainAction": "submit", "states": [name]}
    assert native._writer_error(out, {"ac-1"}, None) is None  # no main-action test needed


@pytest.mark.parametrize("name", ["load error", "error (load)", "sending failed", "empty",
                                  "pending", "in progress", "saving failed"])  # fmt: skip
def test_an_error_empty_or_business_state_is_never_transient(name: str) -> None:
    assert not design.transient(name)


def test_an_error_or_empty_state_still_needs_its_main_action_test() -> None:
    out = {**writer_answer(REAL_REQS), "mainAction": "submit", "states": ["error"]}
    assert "no test takes the main action" in (native._writer_error(out, {"ac-1"}, None) or "")


UX_ROWS = """## States

| Screen | State | Shown when | Copy | Covers |
|---|---|---|---|---|
| Inbox | loading | the request is pending | "Loading..." | ac-1 |
| Inbox | empty | no mail | "Nothing here" | ac-1 |
"""


def test_a_transient_design_state_is_not_testable_and_has_no_proof_state() -> None:
    from types import SimpleNamespace

    rows = design.ux_states(UX_ROWS)
    assert {r["state"]: r["testable"] for r in rows} == {"loading": False, "empty": True}
    notes = SimpleNamespace(requirements=["req-1"], kind=lambda r: "ui-flow", states={},
                            acs={"req-1": ["ac-1"]})  # fmt: skip
    design.add_states(notes, UX_ROWS)
    assert notes.states == {"req-1": ["empty"]}


def test_the_design_prompt_limits_states_and_marks_transient_ones() -> None:
    from factory_engine.loader import SHIPPED

    text = (SHIPPED / "steps" / "design" / "prompt.md").read_text()
    assert "empty and error state each NEW screen needs" in text.replace("default, ", "")
    assert "not testable" in text


def test_a_malformed_top_up_falls_back_to_the_first_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = {"scenarios": [{"text": "s"}], "tests": [None]}
    agent = Scripted(writer_answer(REAL_REQS), bad)
    e, c = writer_env(tmp_path, agent, monkeypatch)
    res = native.holdout_write(c, e)
    assert res.outcome == "written" and res.output["written"] == 4


def test_a_qualifier_makes_a_transient_word_another_state() -> None:
    assert not design.transient("saving (failed)") and not design.transient("loading (error)")


def test_plan_validation_ignores_states_the_design_marks_not_testable() -> None:
    from factory_engine.stepkit import plan

    ux = UX_ROWS.replace('"Loading..."', "none (not testable)")
    assert plan.state_errs(ux, [{"text": "the inbox shows the empty state"}]) == []
    assert (
        plan.state_errs(UX_ROWS, [{"text": "the inbox shows the empty state"}]) == []
    )  # loading row is testable=False by name too


def test_the_writer_is_told_an_empty_state_needs_a_scope_it_owns() -> None:
    from factory_engine.loader import SHIPPED

    text = (SHIPPED / "steps" / "holdout-write" / "prompt.md").read_text()
    assert "never depends on the whole app being empty" in text
    assert "a scope it owns" in text and "before it writes anything of its own" in text
