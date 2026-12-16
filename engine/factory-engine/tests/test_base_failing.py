"""req-8: per requirement, how many hidden tests fail on the base; a requirement for new behaviour
with none gets one rewrite by the writer, then a flag for sampling. Never a block."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine.stepkit import hidden, native
from tests.test_native import STORY, TEST, FakeTasks, Writer, call, env

AC = [{"id": "ac-1", "text": "A saved note shows in the list"},
      {"id": "ac-2", "text": "Existing notes still show"},
      {"id": "ac-3", "text": "Nobody tests this"}]  # fmt: skip
TESTS = [{"covers": ["ac-1"]}, {"covers": ["ac-1", "ac-2"]}, {"covers": ["ac-2"]}]


def test_the_count_is_per_requirement_over_the_tests_that_cover_it() -> None:
    assert hidden.base_failing(AC, TESTS, {"test-2"}) == {"ac-1": 1, "ac-2": 1}
    assert hidden.base_failing(AC, TESTS, set()) == {"ac-1": 0, "ac-2": 0}  # ac-3: no test at all


def test_new_behaviour_with_no_failing_test_is_vacuous_but_a_keep_item_is_not() -> None:
    assert [a["id"] for a in hidden.vacuous(AC, TESTS, set())] == ["ac-1"]  # ac-2 says "still"
    assert hidden.vacuous(AC, TESTS, {"test-1"}) == []


def answer(code: str) -> dict[str, Any]:
    return {"scenarios": [STORY], "statesNone": "the issue names no state",
            "tests": [{**TEST, "code": code}]}  # fmt: skip


def run_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_runs: list[set[str]], agent: Writer
):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    runs = iter(base_runs)

    def fake(
        files: Any, ins: Any, cwd: Any, same: Any, past: Any, shot: Any, failed: Any, **kw: Any
    ) -> dict:  # type: ignore[type-arg]
        failed.update(next(runs))
        past.update({"test-1"})
        return {}

    monkeypatch.setattr(native.hidden, "broken_at_base", fake)
    return native.holdout_write(
        call("p", issue="- a note shows in the list\n", change={"slug": "x"}),
        env(agent, FakeTasks(), tmp_path),
    )


def test_a_requirement_no_test_fails_on_is_rewritten_once_then_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(answer("x = 1\n"), answer("y = 2\n"))
    res = run_write(tmp_path, monkeypatch, [set(), set()], agent)
    assert len(agent.calls) == 2 and "passes on the unchanged app" in (
        agent.calls[1].correction or ""
    )
    assert "ac-1: a note shows in the list" in (agent.calls[1].correction or "")
    assert res.outcome == "written"
    assert res.output["flagged"] == [
        "hidden checks: no test for ac-1 fails on the unchanged app, so none shows the change is "
        "what makes it pass"
    ]


def test_the_rewrite_that_fails_on_the_base_clears_the_flag_and_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(answer("x = 1\n"), answer("y = 2\n"))
    res = run_write(tmp_path, monkeypatch, [set(), {"test-1"}], agent)
    assert "flagged" not in res.output and res.output["baseFailing"] == {"ac-1": 1}


def test_a_requirement_that_already_fails_on_the_base_costs_no_extra_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(answer("x = 1\n"))
    res = run_write(tmp_path, monkeypatch, [{"test-1"}], agent)
    assert len(agent.calls) == 1 and res.output["baseFailing"] == {"ac-1": 1}


def test_a_base_app_that_did_not_start_decides_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(native.hidden, "broken_at_base", lambda *a: {})
    agent = Writer(answer("x = 1\n"))
    res = native.holdout_write(
        call("p", issue="- a note shows in the list\n", change={"slug": "x"}),
        env(agent, FakeTasks(), tmp_path),
    )
    assert len(agent.calls) == 1 and "flagged" not in res.output
