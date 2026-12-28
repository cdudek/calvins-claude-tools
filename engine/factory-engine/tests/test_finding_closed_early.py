"""A finding the owner granted a fix round for is closed only by its own review, on a candidate that
holds what the round landed: never because the round was sent, was stopped or landed nothing."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.executor import Executor
from factory_engine.loader import SHIPPED, load_merged
from factory_engine.ports import Result, StepCall
from factory_engine.questions import (
    apply_answers,
    record_answer,
    reopen_unjudged,
    settle_fix_rounds,
    surfacer,
)
from factory_engine.record import RunRecord
from factory_engine.stepkit import simple
from factory_engine.stepkit.fake import FakeChange
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_flows import DEFS, PLAN, VALID, TriagePorts, tiered
from tests.test_owner_questions import repo  # noqa: F401
from tests.test_stepkit import kit
from tests.test_tasks import git

RACE = {"severity": "major", "file": "up.sh", "line": 5, "message": "race"}
LEAK = {"severity": "major", "file": "src/a.ts", "line": 3, "message": "leak"}
RULE = {"severity": "major", "file": "src/b.ts", "line": 7, "message": "rule 4"}
ITEMS = [
    {"id": "item-1", "step": "release/security", "reason": "security: major up.sh:5 race"},
    {"id": "item-2", "step": "release/final-verify", "reason": "verify: major src/a.ts:3 leak"},
    {"id": "item-3", "step": "release/standards", "reason": "standards: major src/b.ts:7 rule 4"},
]
QUOTA = {"unavailable": "usage limit, resets 18:00"}


class Ports(TriagePorts):
    """Triage reads the run's own ledger."""

    repo: Path

    def run(self, call: StepCall) -> Result:
        if call.step != "triage" or call.phase != "run":
            return super().run(call)
        self.calls.append(call)
        k = kit(FakeChange(ledger.read(self.repo, "chg")))
        return Result(output=simple.triage_run({"inputs": call.inputs}, k)["output"])


def commit(repo: Path, name: str) -> str:  # noqa: F811
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD")


def security(sha: str, *found: dict[str, Any]) -> dict[str, Any]:
    said = [{"reviewer": r, "sha": sha, "findings": list(found)} for r in ("a", "b")]
    return {"outcome": "passed", "output": {"sha": sha, "reviews": said, "findings": list(found)}}


def verify(sha: str, *found: dict[str, Any], outcome: str = "passed") -> dict[str, Any]:
    out = {**VALID["final-verify"], "testedRevision": sha, "findings": list(found)}
    return {"outcome": outcome, "output": out}


def standards(sha: str, *found: dict[str, Any]) -> dict[str, Any]:
    return {"outcome": "clean", "output": {"findings": list(found), "report": "r", "sha": sha}}


def landed(sha: str) -> dict[str, Any]:
    return {"outcome": "done", "output": {"status": "done", "task": "M1-gap1", "landed": sha}}


class Release:
    """A release whose reviews passed with three findings left as advice, parked after triage; the
    owner lets a builder fix them. `resume` runs it on with the next scripted answers."""

    def __init__(self, repo: Path) -> None:  # noqa: F811
        self.repo, self.old = repo, commit(repo, "old")
        self.ports = Ports({})
        self.ports.repo = repo
        self.child, self.parent = GitRefStore(repo, "r/release"), GitRefStore(repo, "r")
        flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
        self.ex = Executor(flow, DEFS, self.child, self.ports.ports)
        self.ex.start({**PLAN, "risky": True})
        self.resume(
            risk=[tiered(harden=False, score=False, security=True)], **self.checks(),
            **self.reviews(self.old, RACE, LEAK, RULE), delta=["conflict"],
        )  # fmt: skip
        self.child.update(lambda r: (setattr(r, "current", "triage"),
                                     r.data["triage"].update(unavailable="reopened")) and None)  # fmt: skip
        self.parent.init(RunRecord(run_id="r", flow="change", status="park", current="release",
                                   reason="`release` -> parked", issue={"id": "1"}, items=ITEMS,
                                   plan={"change": {"slug": "chg"}}))  # fmt: skip
        self.tracker = FakeTracker(author="owner")
        self.tracker.create("run", "b")
        self.surface()
        for q in [q for q in self.record().questions if q["status"] == "open"]:
            key = next((o["key"] for o in q["options"] if o["action"] == "fix-round"), None)
            if key:
                record_answer(self.parent, q["id"], key, q["digest"])
        apply_answers(self.parent)
        assert [i.get("fixRound") for i in self.record().items] == [1, 1, 1]

    def record(self) -> RunRecord:
        rec = self.parent.load()
        assert rec is not None
        return rec

    def surface(self) -> None:
        surfacer(self.parent, self.tracker)(self.record())

    @staticmethod
    def checks() -> dict[str, list[Any]]:
        ui = {"outcome": "clean", "output": {"status": "clean"}}
        hidden = {"outcome": "passed", "output": VALID["hidden-tests"]}
        return {"suites": ["passed"], "hidden-tests": [hidden], "ui-check": [ui]}

    @staticmethod
    def reviews(
        sha: str, sec: Any = None, ver: Any = None, std: Any = None
    ) -> dict[str, list[Any]]:
        arch = {"outcome": "current", "output": VALID["architecture-check"]}
        return {
            "security": [security(sha, *[sec] if sec else [])],
            "final-verify": [verify(sha, *[ver] if ver else [])],
            "standards": [standards(sha, *[std] if std else [])],
            "architecture-check": [arch], "gate": ["passed"],
        }  # fmt: skip

    def resume(self, **script: list[Any]) -> RunRecord:
        self.ports.queues = {k: deque(v) for k, v in script.items()}
        return self.ex.run(resume=True)

    def stopped(self) -> None:
        """The release stopped again: the change's run stops with it and asks the owner."""
        self.parent.update(lambda r: setattr(r, "status", "blocked"))
        self.surface()

    def closed(self) -> list[bool]:
        return [bool(i.get("closed")) for i in self.record().items]

    def pending(self) -> bool:
        rec = self.record()
        asked = [q for q in rec.questions if q["status"] == "open" and q["kind"] == "item"]
        return all(i.get("fixRound") == 1 for i in rec.items) and not asked


@pytest.fixture
def rel(repo: Path) -> Release:  # noqa: F811
    return Release(repo)


DONE = {"delta": ["applied"], "ship": ["hold"]}


@pytest.mark.parametrize(
    "stop", ["fix-all", "suites", "security", "final-verify", "standards"]
)  # fmt: skip
def test_a_round_that_was_stopped_closes_nothing_and_goes_on(rel: Release, stop: str) -> None:
    fix = commit(rel.repo, "fix")
    script = {"fix-all": [landed(fix)], **rel.checks(), **rel.reviews(fix)}
    stopped = {**script, stop: [QUOTA]}
    if stop in ("security", "final-verify", "standards"):
        del stopped["gate"]
    rec = rel.resume(**stopped)
    assert rec.status == "blocked" and "unavailable" in rec.reason
    rel.stopped()
    assert rel.closed() == [False] * 3 and rel.pending()  # nothing asked twice either
    assert rel.resume(**script, **DONE).status == "done"
    rel.stopped()
    assert rel.closed() == [True] * 3


def test_a_round_that_landed_nothing_closes_nothing(rel: Release) -> None:
    """No review runs after it, and none of them fails on advice: triage says `clean`."""
    gave_up = {"outcome": "exhausted", "output": {"status": "exhausted"}}
    assert rel.resume(**{"fix-all": [gave_up]}, **DONE).status == "done"
    rel.parent.update(lambda r: setattr(r, "status", "blocked"))
    settle_fix_rounds(rel.parent)
    assert rel.closed() == [False] * 3
    assert not any("fixRound" in i for i in rel.record().items)  # asked again


def test_a_review_that_says_it_again_or_saw_older_code_closes_nothing(rel: Release) -> None:
    fix = commit(rel.repo, "fix")
    again = {**rel.reviews(fix, sec=RACE), "standards": [standards(rel.old)]}
    rel.resume(**{"fix-all": [landed(fix)]}, **rel.checks(), **again, **DONE)
    rel.stopped()
    assert rel.closed() == [False, True, False]


def test_a_check_that_reached_no_verdict_closes_nothing(rel: Release) -> None:
    fix = commit(rel.repo, "fix")
    unsure = {**rel.reviews(fix), "final-verify": [verify(fix, outcome="unverified")]}
    unsure["final-verify"] *= 2
    unsure["gate"] *= 2
    half = security(fix)
    half["output"]["reviews"][1]["findings"] = None
    unsure["security"] = [half]
    rel.resume(**{"fix-all": [landed(fix)]}, **rel.checks(), **unsure, **DONE)
    rel.stopped()
    assert rel.closed() == [False, False, True]


def test_a_review_that_judged_the_fix_counts_after_a_later_merge_skips_it(rel: Release) -> None:
    fix = commit(rel.repo, "fix")
    rel.resume(**{"fix-all": [landed(fix)]}, **rel.checks(), **rel.reviews(fix), **DONE)
    commit(rel.repo, "base merge")
    rel.child.update(lambda r: r.outcomes.update(security="skipped", standards="skipped"))
    rel.stopped()
    assert rel.closed() == [True] * 3


def test_a_round_an_older_engine_landed_is_known_from_the_ledger(rel: Release) -> None:
    fix = commit(rel.repo, "fix")
    old = {"outcome": "done", "output": {"status": "done", "task": "M1-gap1"}}
    ledger.add(rel.repo, "chg", {"t": "accepted", "M": "M1", "T": "M1-gap1", "merged": fix})
    rel.resume(**{"fix-all": [old]}, **rel.checks(), **rel.reviews(fix), **DONE)
    rel.stopped()
    assert rel.closed() == [True] * 3


def test_a_finding_an_older_engine_closed_with_the_round_unjudged_is_open_again(
    rel: Release,
) -> None:
    def older(r: RunRecord) -> None:
        for i in r.items:
            i.pop("fixRound")
            i["closed"] = "Fixed in round 1"

    rel.resume(**{"fix-all": [QUOTA]})
    rel.parent.update(older)
    assert reopen_unjudged(rel.parent) == 3 and rel.pending() and rel.closed() == [False] * 3
    assert reopen_unjudged(rel.parent) == 0
    fix = commit(rel.repo, "fix")
    rel.resume(**{"fix-all": [landed(fix)]}, **rel.checks(), **rel.reviews(fix), **DONE)
    rel.stopped()
    assert rel.closed() == [True] * 3
    assert reopen_unjudged(rel.parent) == 0  # judged: it stays closed
