"""The plain-words status comments and the timeline, from engine state, on the fake tracker."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger, progress
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers.fake import FakeTracker

SLUG = "2026-12-20-demo"
PLAN = "### M1 ui: First screen\n### M2 ui: Second screen\n\n- **T1:** Draw it. More.\n"


class World:
    def __init__(self, repo: Path) -> None:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / "changes" / SLUG).mkdir(parents=True)
        (repo / "changes" / SLUG / "plan.md").write_text(PLAN)
        self.repo, self.t = repo, FakeTracker()
        self.t.separate_questions = True
        run = self.t.create("run", "b")
        kids = {m: self.t.create_child(run, m, "b") for m in ("M1", "M2")}
        ms = [{"id": "M1", "tasks": [{"id": "T1"}]}, {"id": "M2", "tasks": []}]
        rec = RunRecord(
            run_id=SLUG, flow="change", status="running", started=1.0,
            plan={"change": {"slug": SLUG}, "milestones": ms},
            issue={"id": run, "children": kids},
        )  # fmt: skip
        self.store = GitRefStore(repo, SLUG)
        self.store.init(rec)
        self.run, self.kids = run, kids

    def _put(self, run_id: str, flow: str, **fields: Any) -> None:
        store = GitRefStore(self.repo, run_id)
        store.init(RunRecord(run_id=run_id, flow=flow, started=1.0))
        store.update(lambda r: r.__dict__.update(fields))

    def child(self, m: str, status: str, current: str | None = None, **kw: Any) -> None:
        self._put(f"{SLUG}/{m}", "milestone", status=status, current=current, **kw)

    def release(self, current: str, visits: dict[str, int], open_items: int) -> None:
        data = {"triage": {"output": {"items": list(range(open_items))}}}
        self._put(f"{SLUG}/release", "release", status="park", current=current,
                  visits=visits, data=data)  # fmt: skip

    def refresh(self) -> str:
        progress.refresh(self.store, self.t, self.store.load(), self.run)  # type: ignore[arg-type]
        return self.t.statuses[self.run]

    def comments(self) -> list[str]:
        return [c.body for c in self.t.comments(self.run)]


@pytest.fixture
def w(tmp_path: Path) -> World:
    return World(tmp_path)


def stop(r: RunRecord) -> None:
    r.status, r.current = "park", "release"
    r.reason = "`release` -> parked: `release-pr` -> refused: verify: no PASS"
    r.questions.append({"id": "stop-1", "kind": "stop", "status": "open", "posted": True,
                        "issue": "9", "text": "Take it up again?"})  # fmt: skip


def test_run_comment_has_the_plain_sections_in_milestone_order(w: World) -> None:
    w.child("M1", "done")
    w.child("M2", "running", "build")
    text = w.refresh()
    assert "**Now:** Building M2: Second screen" in text
    assert "- 1 of 2 milestones built" in text
    assert text.index("✓ M1: First screen") < text.index("▶ M2: Second screen")
    assert "**Needs you**\n- nothing" in text and "**Updated:** " in text
    assert text.rstrip().endswith("</details>") and "- State: running" in text


def test_a_stopped_run_with_open_questions_says_what_it_waits_for(w: World) -> None:
    w.child("M1", "done")
    w.child("M2", "park", "verify", reason="`verify` -> parked: no PASS")
    w.store.update(stop)
    text = w.refresh()
    assert "**Now:** Waiting for you: 1 question (#9)" in text
    assert "- Take it up again? (#9)" in text and "⏸ M2" in text


def test_a_stop_with_no_question_is_said_plainly(w: World) -> None:
    w.store.update(lambda r: r.__dict__.update(status="park", current="release",
                   reason="`release` -> parked: `release-pr` -> refused: verify: no PASS"))  # fmt: skip
    assert "**Now:** Stopped: while preparing the release: verify: no PASS" in w.refresh()


def test_the_release_line_names_the_round_and_the_findings_then_the_was(w: World) -> None:
    w.child("M1", "done")
    w.child("M2", "done")
    w.release("final-verify", {"fix-all": 2}, 9)
    assert "Release: the final check, fix round 2, 9 findings open" in w.refresh()
    w.release("final-verify", {"fix-all": 3}, 6)
    assert "fix round 3, 6 findings open (was 9)" in w.refresh()


def test_fixing_now_says_how_many_findings_and_which_round(w: World) -> None:
    w.child("M1", "done")
    w.child("M2", "done")
    w.store.update(lambda r: r.visits.update(release=1))
    w.release("fix-all", {"fix-all": 2}, 6)
    assert "**Now:** Fixing 6 findings from the final check (round 3 of the release)" in w.refresh()


def test_milestone_issues_get_their_own_comment_and_an_in_progress_status(w: World) -> None:
    w.child("M1", "done", outcomes={"verify": "passed"})
    w.child("M2", "running", "build")
    w.refresh()
    m1, m2 = w.t.statuses[w.kids["M1"]], w.t.statuses[w.kids["M2"]]
    assert "✓ T1: Draw it" in m1 and "**Verify:** passed" in m1
    assert "Merged into the run; waiting for the release" in m1
    assert "**Where:** Now: building" in m2
    assert w.t.status_set == {w.kids["M1"]: "in_progress", w.kids["M2"]: "in_progress"}


def test_nothing_changed_writes_nothing_again(w: World) -> None:
    w.child("M1", "running", "build")
    w.refresh()
    w.t.statuses.clear()
    progress.refresh(w.store, w.t, w.store.load(), w.run)  # type: ignore[arg-type]
    assert w.t.statuses == {}


def test_a_run_that_predates_the_timeline_is_not_flooded(w: World) -> None:
    w.child("M1", "done")
    ledger.add(w.repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": "a"})
    w.refresh()
    assert w.comments() == []  # M1's merge is history: seen, not announced


def test_timeline_comments_only_for_events_and_each_once(w: World) -> None:
    w.child("M1", "running", "build")
    w.refresh()  # the baseline
    w.child("M1", "done")
    ledger.add(w.repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": "a"})
    w.refresh()
    w.refresh()
    assert w.comments() == ["M1 built and merged (First screen): 1 of 2."]
    ledger.add(w.repo, SLUG, {"t": "handoff", "final": True, "pr": "7", "url": "https://x/pull/7"})
    w.refresh()
    assert w.comments()[-1] == "Release PR opened: https://x/pull/7"
    assert "Release: PR #7 opened" in w.t.statuses[w.run]


def test_a_fix_round_posts_when_it_starts_and_when_it_ends(w: World) -> None:
    w.child("M1", "done")
    w.child("M2", "done")
    w.release("final-verify", {"fix-all": 2}, 9)
    w.refresh()  # the baseline
    w.release("fix-all", {"fix-all": 2}, 9)
    w.refresh()
    w.release("final-verify", {"fix-all": 3}, 6)
    w.refresh()
    assert w.comments() == [
        "Release fix round 3 started: 9 findings to fix.",
        "Release fix round 3 ended: 3 fixed, 6 left.",
    ]


def test_a_stop_for_the_owner_is_one_timeline_comment(w: World) -> None:
    w.refresh()  # the baseline
    w.store.update(stop)
    w.refresh()
    w.refresh()
    assert w.comments() == ["Stopped: verify: no PASS. Waiting for you: #9."]


def test_plain_reason_drops_the_arrows_and_backticks() -> None:
    raw = "`release` -> parked: `release-pr` -> refused: verify: no verifier PASS for req-20"
    assert progress.plain_reason(raw, "release-pr") == (
        "while opening the release PR: verify: no verifier PASS for req-20"
    )
