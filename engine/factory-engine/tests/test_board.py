"""The issue board and `factory status` show the facts `stepkit/standing.py` reads (`board.py`)."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import board, cli_owner, close, ledger, progress, runs, watch
from factory_engine.record import RunRecord
from factory_engine.stepkit import standing
from factory_engine.store import GitRefStore, StoreError
from factory_engine.trackers import FakeTracker, TrackerError
from factory_engine.trackers._cli import RunResult
from tests.test_close import SLUG, Gh, World
from tests.trackers.test_github import issue_json, out, tracker

SHA = "a" * 40
HANDOFF = {"t": "handoff", "final": True, "pr": "22", "url": "https://x/pull/22"}
MERGED = {"t": "merged", "kind": "release", "M": None, "sha": "a"}


def rec(status: str = "done", hold: bool = False, **issue: Any) -> RunRecord:
    plan = {"change": {"slug": "r"}, "shipping": {"hold": hold}}
    return RunRecord(run_id="r", flow="change", status=status, plan=plan, issue=issue)


@pytest.mark.parametrize(
    ("run", "recs", "stands", "label", "said"),
    [
        (rec("running"), [], standing.OPEN, "running", ""),
        (rec("park"), [HANDOFF], standing.HANDED, "parked", ""),
        (rec("blocked"), [], standing.OPEN, "blocked", ""),
        (rec("ready"), [], standing.OPEN, None, ""),
        (rec(), [], standing.OPEN, "done", "done"),  # shipped without a pull request
        (rec(), [HANDOFF], standing.HANDED, "done", "waits for your merge: https://x/pull/22"),
        (rec(), [HANDOFF, MERGED], standing.MERGED, "done", "released"),
        (rec(released="22"), [HANDOFF], standing.MERGED, "done", "released"),
        (rec(pr="CLOSED"), [HANDOFF], standing.HANDED, "done", "was closed and not merged"),
        (rec(pr="unknown"), [HANDOFF], standing.HANDED, "done", "unknown whether"),
        (rec(hold=True), [], standing.HELD, "parked", "release held"),
        (rec("running", ended="replaced"), [], standing.OPEN, "parked", ""),
    ],
)
def test_a_release_that_waits_one_that_is_merged_and_a_held_one_look_different(
    run: RunRecord, recs: list[dict[str, Any]], stands: str, label: str | None, said: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    now = board.release_of(run, recs)
    assert now.state == stands and board.run_state(run, now) == label
    monkeypatch.setattr(ledger, "read", lambda repo, slug: recs)
    line = runs.line("p", "r", run, time.time(), beyond=runs.beyond(Path("."), "r", run))
    assert said in line


def test_a_reopened_milestone_shows_as_open_until_it_merges_again(tmp_path: Path) -> None:
    w = World(tmp_path)
    gh = Gh("OPEN", merged=False)
    close.sweep(tmp_path, w.t, gh)
    assert w.t.get(w.kids["M1"]).state == "done"
    for task in ("T1", "T2"):
        ledger.add(tmp_path, SLUG, {"t": "reopen", "M": "M1", "T": task})
    assert any("as open again" in x for x in close.sweep(tmp_path, w.t, gh, dry_run=True))
    assert w.t.get(w.kids["M1"]).state == "done"  # a dry run writes nothing
    close.sweep(tmp_path, w.t, gh)
    assert w.t.get(w.kids["M1"]).state == "running"
    ledger.add(tmp_path, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": "b"})
    close.sweep(tmp_path, w.t, gh)
    assert w.t.get(w.kids["M1"]).state == "done"


def test_a_label_the_engine_did_not_get_to_write_is_put_right(tmp_path: Path) -> None:
    w = World(tmp_path)  # the run is done, its issue still says `running`
    gh = Gh("OPEN", merged=False)
    assert f"run {w.run}: shown as done" in close.sweep(tmp_path, w.t, gh)
    assert w.t.get(w.run).state == "done" and close.sweep(tmp_path, w.t, gh) == []
    for label in ("ready", "parked"):  # put there on purpose
        w.t.set_state(w.run, label)  # type: ignore[arg-type]
        assert close.sweep(tmp_path, w.t, gh) == [] and w.t.get(w.run).state == label


def test_a_label_of_a_run_that_somebody_drives_is_left_to_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = World(tmp_path)
    monkeypatch.setattr(cli_owner, "_lease_held", lambda r, repo: True)
    close.sweep(tmp_path, w.t, Gh("OPEN", merged=False))
    assert w.t.get(w.run).state == "running"


def test_no_answer_from_github_is_unknown_and_changes_nothing(tmp_path: Path) -> None:
    w = World(tmp_path)

    class Down(Gh):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            return 1, "HTTP 502"

    lines = close.sweep(tmp_path, w.t, Down())
    assert lines == [f"run {w.run}: release PR 22: unknown, GitHub gave no answer"]
    assert w.t.get(w.run).state == "running" and w.t.get(w.kids["M1"]).state is None
    now = GitRefStore(tmp_path, SLUG).load()
    assert now is not None and "unknown whether" in runs.beyond(tmp_path, SLUG, now)
    close.sweep(tmp_path, w.t, Gh("CLOSED", merged=False))
    now = GitRefStore(tmp_path, SLUG).load()
    assert now is not None and "closed and not merged" in runs.beyond(tmp_path, SLUG, now)


def test_runs_that_cannot_be_listed_are_not_no_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert runs.list_runs(tmp_path) == []  # no repository: there are none
    World(tmp_path)
    (tmp_path / ".git" / "HEAD").write_text("broken")
    with pytest.raises(StoreError, match="cannot list the runs"):
        runs.list_runs(tmp_path)
    assert cli_owner.cmd_status(tmp_path, None, False) == 1
    said = capsys.readouterr()
    assert "unknown" in said.err and said.out == ""


def test_an_issue_made_before_a_stop_is_taken_up_and_not_made_twice() -> None:
    t = FakeTracker()
    body = f"{board.issue_mark('r', 'M1', SHA)}\n\nwords"
    made, there = board.once(t, body, lambda: t.create("M1", body))
    assert not there and board.once(t, body, lambda: t.create("M1", body)) == (made, True)
    other = f"{board.issue_mark('r', 'M10', SHA)}\n\nwords"
    assert board.once(t, other, lambda: t.create("M10", other))[1] is False
    t.close(made)  # one that is over belongs to an earlier run of that name
    assert board.once(t, body, lambda: t.create("M1", body))[1] is False


def test_github_reads_the_mark_from_the_list_and_finishes_the_links() -> None:
    mark = board.issue_mark("r", "M2", SHA)
    rows = [{"number": 8, "body": "x"}, {"number": 9, "body": f"{mark}\nbody"}]
    t, gh = tracker(
        ("issue list -R o/r --label factory --state open", out(rows)),
        ("api repos/o/r/issues/9/parent", RunResult(1, "", "gh: Not Found (HTTP 404)")),
        ("issue view 9", out(issue_json(9))),
        ("api repos/o/r/issues/9/dependencies/blocked_by?per_page=100", out([])),
        ("api repos/o/r/issues/9/dependencies/blocked_by", out(issue_json(3))),
        ("api repos/o/r/issues/3", out({"id": 3003})),
        ("api repos/o/r/issues/9", out({"id": 9009})),
        ("api repos/o/r/issues/1/sub_issues", out(issue_json(9))),
    )
    assert t.made(mark) == "9" and t.made(board.issue_mark("r", "M3", SHA)) is None
    t.link_child("9", "1", ["3"])
    wrote = [x for x in gh.lines() if "--method POST" in x]
    assert [x.split(" -F ")[1] for x in wrote] == ["sub_issue_id=9009", "issue_id=3003"]


def test_a_tracker_that_cannot_say_whether_it_was_asked_is_not_asked_again() -> None:
    from factory_engine import questions
    from factory_engine.store import MemoryStore

    class Deaf(FakeTracker):
        def comments(self, issue_id: str) -> Any:
            raise TrackerError("no answer")

    t, store = Deaf(), MemoryStore()
    run = t.create("run", "")
    item = {"id": "item-1", "step": "release/triage", "reason": "a finding"}
    store.init(RunRecord(run_id="chg", flow="change", status="park", issue={"id": run},
                         items=[item], questions=[questions.item_question(item)]))  # fmt: skip
    questions.post_open(store, t)
    got = store.load()
    assert got is not None and t.asks == []
    assert not got.questions[0]["posted"] and got.questions[0]["post_error"] == "no answer"


def test_the_status_json_says_where_the_release_stands(tmp_path: Path) -> None:
    World(tmp_path)
    got = runs.status_json(tmp_path, runs.list_runs(tmp_path), time.time())
    cards = {c["run"]: c for c in got["board"]["done"]}
    assert "waits for your merge" in cards[SLUG]["standing"]
    assert "standing" not in cards[f"{SLUG}/M1"] and json.dumps(got)
    GitRefStore(tmp_path, SLUG).update(lambda r: r.issue.update(released="22"))
    got = runs.status_json(tmp_path, runs.list_runs(tmp_path), time.time())
    assert next(c for c in got["board"]["done"] if c["run"] == SLUG)["standing"] == "released"


def test_a_milestone_reopened_after_its_run_said_done_is_not_done_anywhere(tmp_path: Path) -> None:
    w = World(tmp_path)
    ledger.add(tmp_path, SLUG, {"t": "reopen", "M": "M1", "T": "T1", "why": "a file is owed"})
    found = runs.list_runs(tmp_path)
    child = dict(found)[f"{SLUG}/M1"]
    assert runs.beyond(tmp_path, f"{SLUG}/M1", child) == "reopened: a file is owed"
    got = runs.status_json(tmp_path, found, time.time())
    assert f"{SLUG}/M1" in [c["run"] for c in got["board"]["running"]]
    text = progress.milestone_comment("M1", {}, child, {}, rec(), "now", "a file is owed")
    assert "Reopened: a file is owed" in text and "Merged into the run" not in text
    # adoption closed its issue; and a new pull request can wait already when the sweep looks
    w.t.close(w.kids["M1"])
    ledger.add(tmp_path, SLUG, {"t": "handoff", "M": "M1", "pr": "9"})
    close.sweep(tmp_path, w.t, Gh("OPEN", merged=False))
    got_ = w.t.get(w.kids["M1"])
    assert not got_.closed and got_.state == "running"


def test_a_partial_release_leaves_the_milestones_it_names_open(tmp_path: Path) -> None:
    w = World(tmp_path, child_status="park")
    left = {"milestone": {"id": "M1"}, "withheldMilestones": {"M2": "park"}}
    GitRefStore(tmp_path, f"{SLUG}/release").init(
        RunRecord(run_id=f"{SLUG}/release", flow="release", status="done", plan=left)
    )
    close.sweep(tmp_path, w.t, Gh())
    assert w.t.get(w.kids["M1"]).closed and not w.t.get(w.kids["M2"]).closed
    child = GitRefStore(tmp_path, f"{SLUG}/M2").load()
    assert child is not None and child.status == "park"


def test_a_release_the_owner_merged_before_its_handoff_ends_the_run(tmp_path: Path) -> None:
    w = World(tmp_path)
    real = ledger.read(tmp_path, SLUG)
    rows = [r for r in real if not r.get("final")]
    ledger.add(tmp_path, SLUG, {**MERGED, "pr": "23"})
    assert close.release_pr(tmp_path, SLUG) == "23" and rows
    close.sweep(tmp_path, w.t, Gh())
    assert runs.current_runs(runs.list_runs(tmp_path)) == [] and w.t.get(w.run).closed


def test_a_held_release_an_older_engine_called_done_is_shown_as_held(tmp_path: Path) -> None:
    w = World(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "update-ref", "-d",
                    f"refs/factory/{SLUG}/ledger"], check=True)  # fmt: skip
    GitRefStore(tmp_path, SLUG).update(lambda r: r.plan.update(shipping={"hold": True}))
    w.t.set_state(w.run, "done")
    close.sweep(tmp_path, w.t, Gh())
    assert w.t.get(w.run).state == "parked"


def test_a_question_found_after_a_stop_keeps_the_reply_it_got_meanwhile() -> None:
    from factory_engine import questions
    from factory_engine.store import MemoryStore

    t, store = FakeTracker(author="owner"), MemoryStore()
    t.separate_questions = True
    run = t.create("run", "")
    item = {"id": "item-1", "step": "release/triage", "reason": "a finding"}
    q = {**questions.item_question(item), "at": time.time() - 60}
    store.init(RunRecord(run_id="chg", flow="change", status="park", issue={"id": run},
                         items=[item], questions=[q]))  # fmt: skip
    where = t.ask(run, "q", questions.marker(q, "chg"))  # the engine stopped right here
    t.comment(where, q["options"][0]["key"])
    questions.post_open(store, t)
    got = store.load()
    assert got is not None and got.questions[0]["issue"] == where and len(t.asks) == 1
    assert questions.poll_answers(store, t, "owner", apply=False)


def test_the_same_question_of_another_repository_is_not_ours() -> None:
    t = FakeTracker()
    t.separate_questions = True
    ours, theirs = t.create("run", ""), t.create("run", "")
    mark = "<!-- factory:question run=r id=stop-1 rev=x -->"
    where = t.ask(theirs, "q", mark)
    assert t.asked(ours, mark) is None and t.asked(theirs, mark) == where


def test_one_repository_that_cannot_be_read_does_not_stop_the_answers_of_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from factory_engine.trackers import TrackerConfig

    bad, good = tmp_path / "bad", tmp_path / "good"
    bad.mkdir(), good.mkdir()
    World(bad), World(good)
    (bad / ".git" / "HEAD").write_text("broken")
    asked: list[Path] = []

    def tracker_for(repo: Path) -> tuple[Any, TrackerConfig]:
        asked.append(repo)
        return FakeTracker(), TrackerConfig(type="github", owner="owner")

    assert watch.sweep_answers([bad, good], tracker_for, print, {}) == [] and asked == [bad, good]
    assert "unknown" in capsys.readouterr().err
