"""A build that was stopped after any one of its writes ends as the undisturbed one. The whole sweep
is `python -m tests.interruptions`; here run the stops that once ended differently, or still do: a
gap that stays open names the milestone of `changes/2026-12-28-factory-one-place-for-each-fact`
that closes it."""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from factory_engine import ledger, questions
from factory_engine.close import _milestones_done
from factory_engine.record import RunRecord
from factory_engine.stepkit import receipts
from factory_engine.store import MemoryStore
from factory_engine.trackers import FakeTracker
from tests import interruptions as tool

LEDGER = "git update-ref refs/factory/rate-limit/ledger"
RUN = "git update-ref refs/factory/rate-limit/run"


def gap(why: str) -> pytest.MarkDecorator:
    # only a wrong end counts: a stop the tool could not find or restore is an error
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=why)


# (the write, which of its kind, counted from 1 or from the end)
STOPS = [
    pytest.param("git commit", 1, id="a plan is committed, not yet GO", marks=gap("own fix")),
    pytest.param("tracker create", 1, id="the run's issue is made", marks=gap("M3: a marker")),
    pytest.param("tracker add_label", 1, id="GO made one of two issues", marks=gap("own fix")),
    pytest.param("answer of holdout-writer holdouts", 1, id="the test writer answered",
                 marks=gap("M5: an answer is an operation")),
    pytest.param("git update-ref refs/factory/rate-limit/M1/run", -1, id="the writer is done, the "
                 "build goes on", marks=gap("own fix")),
    pytest.param("git merge", 1, id="a task is merged", marks=gap("own fix")),
    pytest.param("git worktree remove", 2, id="a task is accepted", marks=gap("own fix")),
    pytest.param("git merge", 2, id="a fix round is merged"),
    pytest.param(LEDGER, "ended", id="a fix round has ended", marks=gap("own fix")),
    pytest.param("git push", 1, id="the release is pushed"),
    pytest.param("gh pr create", 1, id="the pull request is open"),
    pytest.param(RUN, -3, id="the run is done, its issue not", marks=gap("M3: one view")),
]  # fmt: skip


@pytest.fixture(scope="module")
def recorded() -> Iterator[tuple[Path, tool.End]]:
    # not pytest's folder, which stays: a copy of the whole build for each write is much
    with tempfile.TemporaryDirectory(prefix="stops-", ignore_cleanup_errors=True) as d:
        root = Path(d).resolve() / "b"
        want = tool.record(root)
        assert want.status == "done", (want.reason, want.said)
        yield root, want


def test_the_undisturbed_build_pays_each_agent_once_and_asks_nothing(
    recorded: tuple[Path, tool.End],
) -> None:
    want = recorded[1]
    assert set(want.bill.values()) == {1} and len(want.bill) == 3 and want.questions == []
    assert want.pulls == (True, True, False) and "verify req-1 PASS" in want.proof
    kinds = {" ".join(w.split()[:2]) for w in want.writes}
    assert {"git merge", "git push", "gh pr", "tracker create", "answer of"} <= kinds


@pytest.mark.parametrize(("write", "which"), STOPS)
def test_a_build_stopped_after_one_write_ends_the_same(
    recorded: tuple[Path, tool.End], write: str, which: int | str
) -> None:
    root, want = recorded
    n = tool.number(root, want.writes, write, which)
    after, got = tool.stopped(root, n)
    if after != write:
        pytest.fail(f"stopped after {after}, not {write}")
    assert tool.compare(want, got) == [], got.said


# ---- histories of the audit of 2026-12-28 that the small build does not go through ----


@gap("M3: the board has its own rule for merged")
def test_a_milestone_reopened_after_its_merge_is_open_on_the_board_too(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for row in ({"t": "merged", "M": "M1", "kind": "milestone"}, {"t": "reopen", "M": "M1"}):
        ledger.add(tmp_path, "chg", row)
    t = FakeTracker()
    run = t.create("run", "")
    rec = RunRecord(run_id="chg", flow="change", issue={"id": run, "children": {
        "M1": t.create_child(run, "M1", "", [])}})  # fmt: skip
    assert not receipts.merged(ledger.read(tmp_path, "chg"), "M1")
    assert _milestones_done(tmp_path, t, rec, "chg", dry=True) == []


@gap("M3: a marker")
def test_a_question_posted_before_a_stop_is_not_posted_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t, store = FakeTracker(), MemoryStore()
    t.separate_questions = True
    run = t.create("run", "")
    item = {"id": "item-1", "step": "release/triage", "reason": "a finding"}
    store.init(RunRecord(run_id="chg", flow="change", status="park", issue={"id": run},
                         items=[item], questions=[questions.item_question(item)]))  # fmt: skip
    mark = questions._mark

    def cut(*a: object, **k: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(questions, "_mark", cut)
    with pytest.raises(KeyboardInterrupt):
        questions.post_open(store, t)
    monkeypatch.setattr(questions, "_mark", mark)
    questions.post_open(store, t)
    assert len(t.asks) == 1
