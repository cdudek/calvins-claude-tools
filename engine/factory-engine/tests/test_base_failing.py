"""req-8: per requirement, how many hidden tests fail on the base. A requirement the writer calls new
whose tests all pass there gets one targeted rewrite (only those tests, replaced by id, the rest and
their base results untouched); what is still unproven, uncovered or unchecked is flagged for
sampling. Never a block."""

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


def gaps(
    ac: list[dict[str, str]],
    tests: list[dict[str, Any]],
    failed: set[str],
    past: set[str],
    new: set[str],
) -> tuple[list[str], dict[str, str]]:
    got = hidden.base_gaps(ac, tests, failed, past, new)
    return [a["id"] for a in got["rewrite"]], got["sample"]


def test_a_requirement_is_rewritten_only_when_the_writer_says_it_is_new_and_all_its_tests_pass() -> (
    None
):
    ac = [{"id": "ac-1", "text": "Existing notes can now be archived"},
          {"id": "ac-2", "text": "The page title is visible"}]  # fmt: skip
    tests = [{"covers": ["ac-1"]}, {"covers": ["ac-2"]}]
    past = {"test-1", "test-2"}
    # the reviewer's pair: "existing" does not make a new requirement a keep item, and a keep item
    # worded without a keyword is not rewritten either
    rewrite, sample = gaps(ac, tests, set(), past, {"ac-1"})
    assert rewrite == ["ac-1"] and set(sample) == {"ac-2"}  # ac-2: not said to be new, sampled
    rewrite, sample = gaps(ac, tests, set(), past, set())
    assert rewrite == [] and set(sample) == {"ac-1", "ac-2"}  # none said to be new: sampled
    assert (
        gaps([{"id": "ac-2", "text": "Notes still show"}], tests[1:], set(), {"test-1"}, set())[1]
        == {}
    )


def test_what_the_base_run_did_not_show_is_sampled_never_assumed_to_pass() -> None:
    ac = [{"id": "ac-1", "text": "A note is archived"}, {"id": "ac-2", "text": "A note is pinned"},
          {"id": "ac-3", "text": "A note is shared"}, {"id": "ac-4", "text": "A note is starred"}]  # fmt: skip
    tests = [{"covers": ["ac-1"]}, {"covers": ["ac-2"]}, {"covers": ["ac-3", "ac-4"]}]
    # test-1 failed (shows the change), test-2 errored or never ran, test-3 passed; ac-4 shares it
    rewrite, sample = gaps(ac, tests, {"test-1"}, {"test-1", "test-3"}, {"ac-1", "ac-2", "ac-3"})
    assert rewrite == ["ac-3"]  # known new, every covering test passed
    assert "could not be checked" in sample["ac-2"]
    assert list(sample) == ["ac-2", "ac-4"] and "may be new" in sample["ac-4"]
    assert "no test covers" in gaps(ac, tests[:1], set(), {"test-1"}, set())[1]["ac-2"]


def answer(code: str, *more: dict[str, Any], new: list[str] | None = None) -> dict[str, Any]:
    return {"scenarios": [STORY], "statesNone": "the issue names no state",
            **({"newBehaviour": new} if new is not None else {}),
            "tests": [{**TEST, "code": code}, *more]}  # fmt: skip


class Base:
    """A scripted base run: per call (failed, past[, crashes]); records the tests it was given."""

    def __init__(
        self, *runs: tuple[set[str], set[str]] | tuple[set[str], set[str], dict[str, str]]
    ):
        self.runs, self.seen = list(runs), []  # type: list[Any], list[tuple[list[str], Any]]

    def __call__(self, files: Any, ins: Any, cwd: Any, same: Any, past: Any, shot: Any,
                 failed: Any, **kw: Any) -> dict[str, str]:  # fmt: skip
        self.seen.append(([f.stem for f in files], kw.get("fresh", True)))
        run = self.runs.pop(0)
        failed.update(run[0])
        past.update(run[1])
        return run[2] if len(run) > 2 else {}


def run_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    base: Base,
    agent: Writer,
    issue: str = "- a note shows in the list\n- the page title still shows\n",
):  # type: ignore[no-untyped-def]
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(native.hidden, "broken_at_base", base)
    return native.holdout_write(
        call("p", issue=issue, change={"slug": "x"}), env(agent, FakeTasks(), tmp_path)
    )


KEEP = {**TEST, "covers": ["ac-2"], "requirement": "the page title is visible",
        "code": "KEEPME = 1\n"}  # fmt: skip


def replacement(code: str, ident: str = "test-1") -> dict[str, Any]:
    return {"tests": [{**TEST, "id": ident, "code": code}]}


def stored(tmp_path: Path) -> dict[str, str]:
    from factory_engine import holdouts

    files = holdouts.tests(holdouts.store_dir(tmp_path, "x"))
    return {f.stem: f.read_text() for f in files}


def test_only_the_deficient_requirements_tests_go_back_and_the_others_stay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = Base(({"test-2"}, {"test-1", "test-2"}), ({"test-1"}, {"test-1"}))
    agent = Writer(answer("x = 1\n", KEEP, new=["ac-1"]), replacement("y = 2\n"))
    res = run_write(tmp_path, monkeypatch, base, agent)
    ask = agent.calls[1].correction or ""
    assert "test-1" in ask and "x = 1" in ask and "KEEPME" not in ask and "test-2" not in ask
    assert base.seen == [(["test-1", "test-2"], True), (["test-1"], False)]  # only the changed one
    files = stored(tmp_path)
    assert "y = 2" in files["test-1"] and "KEEPME" in files["test-2"] and len(files) == 2
    assert "flagged" not in res.output and res.output["baseFailing"] == {"ac-1": 1, "ac-2": 1}


def test_a_replacement_that_still_passes_on_the_base_is_flagged_for_sampling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = Base((set(), {"test-1", "test-2"}), (set(), {"test-1"}), (set(), {"test-1"}))
    agent = Writer(answer("x = 1\n", KEEP, new=["ac-1"]), replacement("y = 2\n"))
    res = run_write(tmp_path, monkeypatch, base, agent)
    assert res.output["flagged"] == [
        "hidden checks: no test for ac-1 fails on the unchanged app, so none shows the change is "
        "what makes it pass"
    ]


def test_a_replacement_that_crashes_on_the_base_is_put_back_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = Base(
        (set(), {"test-1", "test-2"}), (set(), set(), {"test-1": "Traceback"}), (set(), {"test-1"})
    )
    agent = Writer(answer("x = 1\n", KEEP, new=["ac-1"]), replacement("y = 2\n"))
    res = run_write(tmp_path, monkeypatch, base, agent)
    assert "x = 1" in stored(tmp_path)["test-1"] and "y = 2" not in stored(tmp_path)["test-1"]
    assert len(res.output["flagged"]) == 1 and res.output["written"] == 2


def test_a_requirement_the_writer_does_not_call_new_is_sampled_not_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(answer("x = 1\n", KEEP))
    res = run_write(tmp_path, monkeypatch, Base((set(), {"test-1", "test-2"})), agent)
    assert len(agent.calls) == 1
    assert (
        len(res.output["flagged"]) == 1 and "ac-1" in res.output["flagged"][0]
    )  # ac-2 reads \"still\": a keep
    assert "may be new behaviour" in res.output["flagged"][0]


def test_a_requirement_that_already_fails_on_the_base_costs_no_extra_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(answer("x = 1\n", KEEP, new=["ac-1"]))
    res = run_write(tmp_path, monkeypatch, Base(({"test-1"}, {"test-1", "test-2"})), agent)
    assert len(agent.calls) == 1 and res.output["baseFailing"] == {"ac-1": 1, "ac-2": 0}


def test_a_base_app_that_did_not_start_decides_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(answer("x = 1\n", KEEP, new=["ac-1"]))
    res = run_write(tmp_path, monkeypatch, Base(((set()), set())), agent)
    assert len(agent.calls) == 1 and "flagged" not in res.output
