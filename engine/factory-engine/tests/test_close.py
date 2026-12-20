"""Run and milestone issues close when their release merges; past runs are repaired."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from factory_engine import close, ledger
from factory_engine.record import RunRecord
from factory_engine.stepkit import publish
from factory_engine.store import GitRefStore
from factory_engine.trackers.fake import FakeTracker

SLUG = "2026-12-19-nymphes-editor-v1-r3"


class Gh:
    """`gh pr view` answers with a fixed PR; anything else is an error."""

    def __init__(self, state: str = "MERGED", merged: bool = True, hint: bool = False) -> None:
        self.hint = hint  # `gh pr view` prints a "wait for this PR" hint on stderr
        self.reply = {"state": state, "url": "https://x/pull/22",
                      "mergedAt": "2026-12-19T11:41:27Z" if merged else None}  # fmt: skip
        self.calls = 0

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        assert argv[:3] == ["gh", "pr", "view"]
        self.calls += 1
        hint = "\nhint: use gh event listen --resource https://x/pull/22\n" if self.hint else ""
        return 0, json.dumps(self.reply) + hint


class World:
    def __init__(self, tmp_path: Path, child_status: str = "done", followup: str = "") -> None:
        self.repo = tmp_path
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        self.t = FakeTracker()
        self.run = self.t.create("old", "b")
        self.t.set_state(self.run, "running")
        self.kids = {m: self.t.create_child(self.run, f"old {m}", "b") for m in ("M1", "M2")}
        issue = {
            "id": self.run,
            "children": self.kids,
            **({"followup": followup} if followup else {}),
        }
        rec = RunRecord(run_id=SLUG, flow="change", status="done", plan={"change": {"slug": SLUG}},
                        started=1.0, issue=issue)  # fmt: skip
        GitRefStore(tmp_path, SLUG).init(rec)
        for m, status in (("M1", "done"), ("M2", child_status)):
            GitRefStore(tmp_path, f"{SLUG}/{m}").init(
                RunRecord(
                    run_id=f"{SLUG}/{m}", flow="milestone", status=status, plan={}, started=1.0
                )
            )
        ledger.add(tmp_path, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": "a"})
        ledger.add(tmp_path, SLUG, {"t": "handoff", "final": True, "pr": "22", "M": None})


def test_milestone_is_done_when_it_merges_into_the_integration_branch(tmp_path: Path) -> None:
    w = World(tmp_path)
    lines = close.sweep(tmp_path, w.t, Gh("OPEN", merged=False))
    assert w.t.get(w.kids["M1"]).state == "done" and not w.t.get(w.kids["M1"]).closed
    assert w.t.get(w.kids["M2"]).state is None  # not merged: untouched
    assert any("milestone M1" in x for x in lines)


def test_merged_release_closes_the_run_and_its_milestones(tmp_path: Path) -> None:
    w = World(tmp_path)
    close.sweep(tmp_path, w.t, Gh())
    for i in (w.run, *w.kids.values()):
        got = w.t.get(i)
        assert got.closed and got.state == "done"
        assert "Released in https://x/pull/22" in w.t.comments(i)[-1].body


def test_second_sweep_does_nothing(tmp_path: Path) -> None:
    w = World(tmp_path)
    gh = Gh()
    close.sweep(tmp_path, w.t, gh)
    n = len(w.t.comments(w.run))
    assert close.sweep(tmp_path, w.t, gh) == [] and len(w.t.comments(w.run)) == n
    assert gh.calls == 1  # the run is marked released: no more PR lookups


def test_issue_closed_natively_by_the_pr_still_gets_the_label_and_a_comment(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.t._rows[w.run].closed = True  # `Closes #N` closed it, leaving factory:running behind
    close.sweep(tmp_path, w.t, Gh())
    assert w.t.get(w.run).state == "done"
    assert "Released in" in w.t.comments(w.run)[-1].body


def test_unmerged_release_pr_leaves_the_run_open_and_parked(tmp_path: Path) -> None:
    w = World(tmp_path)
    close.sweep(tmp_path, w.t, Gh("CLOSED", merged=False))
    got = w.t.get(w.run)
    assert not got.closed and got.state == "parked"
    assert not w.t.get(w.kids["M1"]).closed


def test_open_release_pr_shows_in_review_and_a_dropped_one_goes_back_in_progress(
    tmp_path: Path,
) -> None:
    w = World(tmp_path)
    ids = (w.run, *w.kids.values())
    close.sweep(tmp_path, w.t, Gh("OPEN", merged=False), dry_run=True)
    assert w.t.status_set == {}
    close.sweep(tmp_path, w.t, Gh("OPEN", merged=False))
    assert {i: w.t.status_set[i] for i in ids} == dict.fromkeys(ids, "in_review")
    close.sweep(tmp_path, w.t, Gh("CLOSED", merged=False))
    assert {i: w.t.status_set[i] for i in ids} == dict.fromkeys(ids, "in_progress")


def test_gh_hint_after_the_json_does_not_hide_an_open_release_pr(tmp_path: Path) -> None:
    w = World(tmp_path)  # the live r3 run: 2.13.3 read `{...}\\nhint: ...` as no PR at all
    close.sweep(tmp_path, w.t, Gh("OPEN", merged=False, hint=True))
    ids = (w.run, *w.kids.values())
    assert {i: w.t.status_set[i] for i in ids} == dict.fromkeys(ids, "in_review")


def test_unfinished_milestone_stays_open_when_the_run_did_not_finish(tmp_path: Path) -> None:
    w = World(tmp_path, child_status="park")
    GitRefStore(tmp_path, SLUG).update(lambda r: setattr(r, "status", "park"))
    close.sweep(tmp_path, w.t, Gh())
    assert w.t.get(w.kids["M1"]).closed and not w.t.get(w.kids["M2"]).closed
    assert w.t.get(w.run).closed


def test_finished_run_closes_a_parked_milestone_it_shipped_open(tmp_path: Path) -> None:
    w = World(tmp_path, child_status="park")  # the run itself is done
    close.sweep(tmp_path, w.t, Gh())
    assert w.t.get(w.kids["M2"]).closed
    assert "open items" in w.t.comments(w.kids["M2"])[-1].body


def _status(tmp: Path, mid: str) -> str:
    rec = GitRefStore(tmp, f"{SLUG}/{mid}").load()
    assert rec is not None
    return rec.status


def test_a_shipped_parked_milestone_record_is_done_so_status_stops_asking(tmp_path: Path) -> None:
    w = World(tmp_path, child_status="park")
    close.sweep(tmp_path, w.t, Gh(), dry_run=True)
    assert _status(tmp_path, "M2") == "park"  # a dry run changes nothing
    close.sweep(tmp_path, w.t, Gh())
    assert _status(tmp_path, "M2") == "done"


def test_a_release_merged_before_the_fix_still_settles_its_parked_milestone(tmp_path: Path) -> None:
    w = World(tmp_path, child_status="park")
    GitRefStore(tmp_path, SLUG).update(lambda r: r.issue.update(released="22"))
    close.sweep(tmp_path, w.t, Gh())
    assert _status(tmp_path, "M2") == "done"


def test_unfinished_run_keeps_its_parked_milestone_record(tmp_path: Path) -> None:
    World(tmp_path, child_status="park")
    GitRefStore(tmp_path, SLUG).update(lambda r: setattr(r, "status", "park"))
    close.sweep(tmp_path, FakeTracker(), Gh())
    assert _status(tmp_path, "M2") == "park"


def test_open_item_milestone_closes_with_a_comment_naming_the_followup(tmp_path: Path) -> None:
    w = World(tmp_path, child_status="park", followup="99")
    close.sweep(tmp_path, w.t, Gh())
    assert w.t.get(w.kids["M2"]).closed
    assert "follow-up #99" in w.t.comments(w.kids["M2"])[-1].body
    assert "Follow-up: #99" in w.t.comments(w.run)[-1].body


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    w = World(tmp_path)
    lines = close.sweep(tmp_path, w.t, Gh(), dry_run=True)
    assert lines and not w.t.get(w.run).closed and w.t.comments(w.run) == []
    assert GitRefStore(tmp_path, SLUG).load().issue.get("released") is None  # type: ignore[union-attr]


def test_release_body_carries_closes_lines() -> None:
    body = publish.pr_body("x", closes=["8", "9"])
    assert "Closes #8" in body and "Closes #9" in body
    assert "## Closes" not in publish.pr_body("x")


def test_closes_of_lists_only_numbered_issues_of_shipped_milestones(tmp_path: Path) -> None:
    w = World(tmp_path)
    got = close.closes_of(tmp_path, SLUG, [{"id": "M1"}])
    assert got == [w.run, w.kids["M1"]]
    assert close.closes_of(tmp_path, "nope", [{"id": "M1"}]) == []


def test_rename_issues_repairs_titles_and_labels(tmp_path: Path) -> None:
    w = World(tmp_path)
    plan = tmp_path / "changes" / SLUG
    plan.mkdir(parents=True)
    (plan / "plan.md").write_text("### M1 backend: settings and menu\n### M2 ui: the editor\n")
    rows = close.rename_issues(tmp_path, w.t, dry_run=True)
    assert (w.run, "old", "[Nymphes v1] - [Run] - [R3] - Nymphes editor v1") in rows
    assert w.t.get(w.run).title == "old"  # a dry run renames nothing
    close.rename_issues(tmp_path, w.t)
    assert w.t.get(w.run).title == "[Nymphes v1] - [Run] - [R3] - Nymphes editor v1"
    assert w.t.get(w.kids["M1"]).title == "[Nymphes v1] - [Milestone] - [R3-M1] - Settings and menu"
    assert {"change:nymphes-editor-v1", "factory:milestone"} <= set(w.t.get(w.kids["M2"]).labels)
    assert close.rename_issues(tmp_path, w.t) == []  # idempotent


def test_rename_issues_also_renames_check_issues_from_the_sample_log(tmp_path: Path) -> None:
    w = World(tmp_path)
    check = w.t.create("Add a check: no unused exports", "b")
    log = tmp_path / ".factory" / "sample" / "log.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps({"t": "miss", "issue": check}) + "\n")
    close.rename_issues(tmp_path, w.t)
    assert w.t.get(check).title == f"[{tmp_path.name}] - [Check] - no unused exports"


@pytest.mark.parametrize("state", ["running", "parked"])
def test_close_clears_running_and_parked(tmp_path: Path, state: str) -> None:
    w = World(tmp_path)
    w.t.set_state(w.run, state)  # type: ignore[arg-type]
    close.sweep(tmp_path, w.t, Gh())
    assert w.t.get(w.run).state == "done"


def test_sweep_through_the_github_tracker_with_a_stubbed_gh(tmp_path: Path) -> None:
    """The r2 symptom: #8 stayed labelled running after its release merged. The stub `gh` holds
    one run issue, open and running; the sweep comments, labels it done and closes it."""
    from factory_engine.trackers._cli import RunResult
    from factory_engine.trackers.github import GitHubTracker

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    GitRefStore(tmp_path, SLUG).init(
        RunRecord(
            run_id=SLUG,
            flow="change",
            status="done",
            plan={"change": {"slug": SLUG}},
            started=1.0,
            issue={"id": "8"},
        )  # fmt: skip
    )
    ledger.add(tmp_path, SLUG, {"t": "handoff", "final": True, "pr": "22", "M": None})
    calls: list[str] = []

    def gh(argv: object, stdin: str | None = None) -> RunResult:
        line = " ".join(argv)  # type: ignore[call-overload]
        calls.append(line)
        if line.startswith("gh issue view 8"):
            data = {"number": 8, "title": "r2", "body": "", "state": "OPEN", "url": "u",
                    "labels": [{"name": "factory:running"}]}  # fmt: skip
            return RunResult(0, json.dumps(data), "")
        return RunResult(0, "", "")

    close.sweep(tmp_path, GitHubTracker(gh, repo="o/r"), Gh())
    assert any(c.startswith("gh issue comment 8") for c in calls)
    assert any("--add-label factory:done --remove-label factory:running" in c for c in calls)
    assert "gh issue close 8 -R o/r" in calls


def test_rename_numbers_a_runs_questions_one_to_n_like_the_live_posting(tmp_path: Path) -> None:
    w = World(tmp_path)
    ids = [w.t.create("Take it up again?", "b") for _ in range(2)]

    def ask(r: RunRecord) -> None:
        r.questions = [
            {"id": "item-4", "at": 20.0, "posted": True, "issue": ids[1], "text": "Accept it?"},
            {"id": "stop-4", "at": 10.0, "posted": True, "issue": ids[0], "text": "Take it up?"},
        ]

    GitRefStore(tmp_path, SLUG).update(ask)
    close.rename_issues(tmp_path, w.t)
    assert w.t.get(ids[0]).title == "[Nymphes v1] - [Question] - [R3-Q1] - Take it up?"
    assert w.t.get(ids[1]).title == "[Nymphes v1] - [Question] - [R3-Q2] - Accept it?"


def test_a_milestone_merged_into_the_run_stops_blocking_the_ones_after_it(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.t._rows[w.kids["M2"]].blocked_by = [w.kids["M1"]]  # M2 waits for M1, as `go` linked them
    assert w.t.blockers(w.kids["M2"]) == [w.kids["M1"]]
    close.sweep(tmp_path, w.t, Gh("OPEN", merged=False), dry_run=True)
    assert w.t.blockers(w.kids["M2"]) == [w.kids["M1"]]  # a dry run changes nothing
    close.sweep(tmp_path, w.t, Gh("OPEN", merged=False))  # M1 is merged in the ledger
    assert w.t.blockers(w.kids["M2"]) == []
