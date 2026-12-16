"""req-7: an interaction test (double submit, retry, cancel, ...) exists only where the issue states
that guarantee in a sentence the writer quotes; otherwise none, so an ordinary save never gets one."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import holdouts
from factory_engine.stepkit import native
from tests.test_native import STORY, TEST, FakeTasks, Writer, call, env

ORDINARY = "- A saved note shows in the list\n- Saving a note with no text is refused\n"
STATED = ORDINARY + "- Submitting the form twice saves the note once.\n"
DOUBLE = {**TEST, "requirement": "a double submit writes once",
          "code": "raise SystemExit(0)"}  # fmt: skip


def ask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, issue: str, *tests: dict[str, Any]) -> Any:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    answer = {
        "scenarios": [STORY],
        "statesNone": "the issue names no state",
        "tests": [TEST, *tests],
    }
    res = native.holdout_write(
        call("p", issue=issue, change={"slug": "x"}), env(Writer(answer), FakeTasks(), tmp_path)
    )
    return res, holdouts.tests(holdouts.store_dir(tmp_path, "x"))


def double(quote: str) -> dict[str, Any]:
    return {**DOUBLE, "interaction": {"kind": "double-submit", "quote": quote}}


def test_an_ordinary_save_issue_yields_no_double_submit_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for cited in (
        "A saved note shows in the list",
        "Submitting the form twice saves the note once.",
    ):
        res, files = ask(tmp_path / cited[:3], monkeypatch, ORDINARY, double(cited))
        assert (
            len(files) == 1 and "double" not in files[0].read_text()
        )  # the quote is not in the issue, or does not state it
        assert res.output["written"] == 1
        assert any("double-submit" in f and "does not state" in f for f in res.output["flagged"])


def test_an_issue_that_states_the_guarantee_keeps_the_interaction_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, files = ask(
        tmp_path, monkeypatch, STATED, double("Submitting the form twice saves the note once.")
    )
    assert len(files) == 2 and "flagged" not in res.output


def test_a_fragment_of_a_sentence_is_not_the_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, files = ask(tmp_path, monkeypatch, STATED, double("twice"))
    assert len(files) == 1 and res.output["flagged"]


def test_a_test_with_no_interaction_label_is_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, files = ask(tmp_path, monkeypatch, ORDINARY, DOUBLE)
    assert len(files) == 2
