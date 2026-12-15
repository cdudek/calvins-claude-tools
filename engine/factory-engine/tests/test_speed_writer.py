"""Speed pass, hidden-test writer: a top-up asks only for what is missing, each attempt has its
own log, and a transient state is never required coverage."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import native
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


@pytest.mark.parametrize("name", ["loading", "Submitting", "saving", "in progress"])
def test_a_transient_state_is_never_required_coverage(name: str) -> None:
    assert native.transient(name)
    out = {**writer_answer(REAL_REQS), "mainAction": "submit", "states": [name]}
    assert native._writer_error(out, {"ac-1"}, None) is None  # no main-action test needed


def test_an_error_or_empty_state_still_needs_its_main_action_test() -> None:
    assert not native.transient("empty") and not native.transient("error")
    out = {**writer_answer(REAL_REQS), "mainAction": "submit", "states": ["error"]}
    assert "no test takes the main action" in (native._writer_error(out, {"ac-1"}, None) or "")
