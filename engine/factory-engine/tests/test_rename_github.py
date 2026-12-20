"""The naming repair with no local checkout: runs are read from issue titles and markers."""

from __future__ import annotations

import json
from pathlib import Path

from factory_engine import rename_github
from factory_engine.trackers.fake import FakeTracker

SLUG = "2026-12-03-e4-redesign"
PLAN = f"changes/{SLUG}/plan.md"


class Shell:
    def __init__(self, issues: list[dict[str, object]], plan: str) -> None:
        self.issues, self.plan = issues, plan
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append(argv)
        if argv[:3] == ["gh", "issue", "list"]:
            return 0, json.dumps(self.issues)
        assert argv[:2] == ["gh", "api"] and "ref=abc1234" in argv[-1] and PLAN in argv[-1]
        return 0, self.plan


def world() -> tuple[FakeTracker, Shell]:
    approved = f"Plan `{PLAN}`, approved at `abc1234`."
    rows = [
        (SLUG, f"## Intent\nx\n\n## Milestones\n- M1a\n\n## Approval\n{approved}", []),
        (f"{SLUG} M1a", f"M1a (ui): covers req-1; tasks T1\n\n{approved}", []),
        (f"{SLUG} M2c", f"M2c (ui): covers req-2; tasks T2\n\n{approved}", []),
        (
            "Take release up again?",
            f"<!-- factory:question run={SLUG} id=stop-7 rev=x -->\n## Q",
            [],
        ),
        (
            f"Follow-up of {SLUG}: 3 requirements left",
            f"<!-- factory:followup run={SLUG} ship=s -->",
            [],
        ),
        ("Add a check: no unused exports", "b", [{"name": "factory"}]),
        ("Unrelated bug", "b", []),
    ]
    t = FakeTracker()
    issues = []
    for n, (title, body, labels) in enumerate(rows, start=1):
        t.create(title, body)
        issues.append({"number": n, "title": title, "body": body, "labels": labels})
    plan = "### M1a ui: first piece\n### M2c ui: sub milestone piece\n"
    return t, Shell(issues, plan)


def test_dry_run_lists_every_factory_issue_and_writes_nothing() -> None:
    t, sh = world()
    rows = rename_github.rename("o/chords", t, sh, dry_run=True)
    new = {i: n for i, _, n in rows}
    assert new["1"] == "[E4 redesign] - [Run] - [R1] - E4 redesign"
    assert new["2"] == "[E4 redesign] - [Milestone] - [R1-M1a] - First piece"
    assert new["3"] == "[E4 redesign] - [Milestone] - [R1-M2c] - Sub milestone piece"
    assert new["4"] == "[E4 redesign] - [Question] - [R1-Q1] - Take release up again?"
    assert new["5"] == "[E4 redesign] - [Follow-up] - [R1-F1] - 3 requirements left"
    assert new["6"] == "[chords] - [Check] - no unused exports"
    assert "7" not in new  # not the factory's
    assert t.get("1").title == SLUG and t.get("1").labels == ()


def test_rename_writes_titles_and_labels_and_is_idempotent() -> None:
    t, sh = world()
    rename_github.rename("o/chords", t, sh)
    assert t.get("3").title == "[E4 redesign] - [Milestone] - [R1-M2c] - Sub milestone piece"
    assert {"change:e4-redesign", "factory:milestone"} <= set(t.get("3").labels)
    # the second pass reads what the first wrote
    done = [{"number": int(i), "title": t.get(i).title, "body": str(x["body"]),
             "labels": [{"name": n} for n in t.get(i).labels]}
            for i, x in ((str(r["number"]), r) for r in sh.issues)]  # fmt: skip
    sh.issues = done
    assert rename_github.rename("o/chords", t, sh, dry_run=True) == []


def test_question_numbers_run_1_to_n_in_issue_order_and_never_collide() -> None:
    t = FakeTracker()
    rows = [("a?", "stop-4"), ("b?", "item-4"), ("c?", "stop-5")]
    issues = []
    for n, (title, qid) in enumerate(rows, start=1):
        body = f"<!-- factory:question run={SLUG} id={qid} rev=x -->"
        t.create(title, body)
        issues.append({"number": n, "title": title, "body": body, "labels": []})
    sh = Shell(issues, "")
    got = [new for _, _, new in rename_github.rename("o/r", t, sh, dry_run=True)]
    assert [x.split(" - ")[2] for x in got] == ["[R1-Q1]", "[R1-Q2]", "[R1-Q3]"]


def test_milestone_without_a_plan_falls_back_to_the_issue_body() -> None:
    class NoPlan(Shell):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            if argv[:2] == ["gh", "api"]:
                return 1, "404"  # the approved commit was never pushed
            return super().run(argv, cwd)

    t = FakeTracker()
    body = (
        f"M1a (backend): covers req-128, req-129; tasks T1\n\nPlan `{PLAN}`, approved at `abc1234`."
    )
    t.create(f"{SLUG} M1a", body)
    sh = NoPlan([{"number": 1, "title": f"{SLUG} M1a", "body": body, "labels": []}], "")
    (row,) = rename_github.rename("o/r", t, sh, dry_run=True)
    assert row[2] == "[E4 redesign] - [Milestone] - [R1-M1a] - Backend: covers req-128, req-129"
