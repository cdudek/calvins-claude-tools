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
from factory_engine.stepkit import receipts, simple
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.findings import format_finding
from factory_engine.stepkit.kit import RealShell
from factory_engine.stepkit.review import security_prepare, standards_eval, standards_prepare
from factory_engine.stepkit.risk import in_round
from factory_engine.stepkit.verify import owner_findings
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
GAVE_UP = {"outcome": "exhausted", "output": {"status": "exhausted"}}
DONE = {"delta": ["applied"], "ship": ["hold"]}


class Ports(TriagePorts):
    """Triage reads the run's own ledger, and the steps leave in it what the real ones do."""

    repo: Path

    def run(self, call: StepCall) -> Result:
        if call.step == "triage" and call.phase == "run":
            self.calls.append(call)
            k = kit(FakeChange(ledger.read(self.repo, "chg")))
            return Result(output=simple.triage_run({"inputs": call.inputs}, k)["output"])
        res = super().run(call)
        out = self.current.get(call.step, {}).get("output") or {}
        if call.step == "fix-all" and call.phase == "run":  # the round's file grant and its merge
            n = sum(r.get("kind") == "gap" for r in ledger.read(self.repo, "chg")) + 1
            row = {"M": "M1", "T": f"M1-gap{n}"}
            self.add({"t": "grant", "kind": "gap", "why": "review: x", **row})
            if out.get("sha"):
                self.add({"t": "accepted", "merged": out["sha"], **row})
        if call.step == "final-verify" and call.phase == "eval" and res.outcome != "unverified":
            still = {format_finding(f) for f in out["findings"]}
            for x in in_round(kit(FakeChange([]), tmp=self.repo), "r/release", "final-verify"):
                bad = x["finding"].removeprefix("verify: ") in still
                self.add({"t": "owner-check", "id": x["id"], "result": "FAIL" if bad else "PASS"})
        return res

    def add(self, rec: dict[str, Any]) -> None:
        ledger.add(self.repo, "chg", rec)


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
    out = {"findings": list(found), "report": "r", "reviewedAt": sha}
    return {"outcome": "clean", "output": out}


def landed(sha: str) -> dict[str, Any]:
    return {"outcome": "done", "output": {"status": "done", "sha": sha}}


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

        def at_triage(r: RunRecord) -> None:
            r.current = "triage"
            r.data["triage"]["unavailable"] = "reopened"

        self.child.update(at_triage)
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

    def closed_by_an_older_engine(self) -> None:
        def older(r: RunRecord) -> None:
            for i in r.items:
                i.pop("fixRound", None)
                i["closed"] = "Fixed in round 1"

        self.parent.update(older)


@pytest.fixture
def rel(repo: Path) -> Release:  # noqa: F811
    return Release(repo)


@pytest.mark.parametrize("stop", ["fix-all", "suites", "security", "final-verify", "standards"])
def test_a_round_that_was_stopped_closes_nothing_and_goes_on(rel: Release, stop: str) -> None:
    fix = commit(rel.repo, "fix")
    script = {"fix-all": [landed(fix)], **rel.checks(), **rel.reviews(fix)}
    rec = rel.resume(**{**script, stop: [QUOTA]})
    assert rec.status == "blocked" and "unavailable" in rec.reason
    rel.stopped()
    assert rel.closed() == [False] * 3 and rel.pending()  # nothing asked twice either
    assert rel.resume(**script, **DONE).status == "done"
    rel.stopped()
    assert rel.closed() == [True] * 3


def test_a_round_that_landed_nothing_closes_nothing(rel: Release) -> None:
    """No review runs after it, and none of them fails on advice: triage says `clean`."""
    assert rel.resume(**{"fix-all": [GAVE_UP]}, **DONE).status == "done"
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
    unsure = {**rel.reviews(fix), "final-verify": [verify(fix, outcome="unverified")] * 2}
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


def test_a_later_round_that_gives_up_takes_no_proof_away(rel: Release) -> None:
    """Security cleared its finding on the fix; the next round, for a requirement, landed nothing."""
    fix = commit(rel.repo, "fix")
    rel.child.update(lambda r: r.visits.update({"fix-all": 0}))
    reviews = {**rel.reviews(fix), "final-verify": [verify(fix, LEAK, outcome="gap")]}
    rec = rel.resume(**{"fix-all": [landed(fix), GAVE_UP]}, **rel.checks(), **reviews)
    assert rec.status == "park" and rec.visits["fix-all"] == 2, rec.reason
    rel.stopped()
    assert rel.closed() == [True, False, True]


def test_a_finding_said_again_with_another_severity_line_or_label_is_the_same(rel: Release) -> None:
    was = "security: major up.sh:5 race (no repro: advice)"
    rel.parent.update(lambda r: r.items[0].update(reason=was))
    fix = commit(rel.repo, "fix")
    again = rel.reviews(fix, sec={**RACE, "severity": "blocker", "line": 9, "reproduced": True})
    rel.resume(**{"fix-all": [landed(fix)]}, **rel.checks(), **again, **DONE)
    rel.stopped()
    assert rel.closed() == [False, True, True]


def test_a_pass_from_before_the_fix_landed_closes_nothing() -> None:
    ask = {"t": "grant", "kind": "fix-round", "park": 1, "items": [{"id": "item-1"}]}
    ok = {"t": "owner-check", "id": "item-1", "result": "PASS"}
    task = {"t": "grant", "kind": "gap", "T": "M1-gap1", "why": "review: x"}
    fix = {"t": "accepted", "T": "M1-gap1", "merged": "c1"}
    assert receipts.owner_passed([ask, ok, task, fix]) == set()
    assert receipts.owner_passed([ask, ok, task, fix, ok]) == {"item-1"}
    later = [{**task, "T": "M1-gap2"}, {**fix, "T": "M1-gap2"}]  # a round for something else
    assert receipts.owner_passed([ask, task, fix, ok, *later]) == {"item-1"}


def test_a_round_that_began_before_the_grant_is_no_fix_for_it() -> None:
    """The owner files B while the builder of an earlier round is paused; that round lands first."""
    a = {"t": "grant", "kind": "fix-round", "park": 1, "items": [{"id": "item-1"}]}
    b = {"t": "grant", "kind": "fix-round", "park": 2, "items": [{"id": "item-2"}]}
    one = {"t": "grant", "kind": "gap", "T": "M1-gap1", "why": "review: x"}
    two = {**one, "T": "M1-gap2"}
    ok = {"t": "owner-check", "id": "item-2", "result": "PASS"}
    recs = [a, one, b, one, {"t": "accepted", "T": "M1-gap1", "merged": "c1"}, ok, two]
    assert receipts.fixes(recs, "item-1", 1) == ["c1"] and receipts.fixes(recs, "item-2", 2) == []
    recs.append({"t": "accepted", "T": "M1-gap2", "merged": "c2"})
    assert receipts.fixes(recs, "item-2", 2) == ["c2"] and receipts.owner_passed(recs) == set()


def test_each_review_is_asked_about_its_own_granted_findings(rel: Release) -> None:
    k = kit(FakeChange([]), RealShell(), rel.repo)
    doc: dict[str, Any] = {"run": "r/release", "inputs": {}}
    asked = security_prepare(doc, k)["output"]["inputs"]["granted"]
    assert asked == [{"id": "item-1", "finding": "security: major up.sh:5 race"}]
    got = standards_prepare(doc, k)["output"]["inputs"]
    assert [x["id"] for x in got["granted"]] == ["item-3"]
    assert [x["id"] for x in owner_findings(doc, k)] == ["item-2"]

    def seen_at(revision: str) -> Any:
        out = {"findings": [], "report": f"Reviewed revision: {revision}"}
        return standards_eval({"inputs": got, "output": out}, k)["output"].get("reviewedAt")

    assert seen_at(got["candidate"]) == git(rel.repo, "rev-parse", "HEAD")
    assert seen_at("**0123456789**") is None  # the report is about something else
    commit(rel.repo, "moved")
    assert seen_at(got["candidate"]) is None  # the checkout moved under the reviewer


# ---- a run an older engine left ----


def test_a_finding_closed_with_its_round_unjudged_waits_for_its_review_again(rel: Release) -> None:
    rel.resume(**{"fix-all": [QUOTA]})
    rel.closed_by_an_older_engine()
    assert reopen_unjudged(rel.parent) == 3 and rel.pending() and rel.closed() == [False] * 3
    assert reopen_unjudged(rel.parent) == 0
    fix = commit(rel.repo, "fix")
    rel.resume(**{"fix-all": [landed(fix)]}, **rel.checks(), **rel.reviews(fix), **DONE)
    rel.stopped()
    assert rel.closed() == [True] * 3
    assert reopen_unjudged(rel.parent) == 0  # judged: it stays closed


def test_a_finding_closed_although_its_round_landed_nothing_is_asked_again(rel: Release) -> None:
    rel.resume(**{"fix-all": [GAVE_UP]}, delta=["conflict"])
    rel.closed_by_an_older_engine()
    assert reopen_unjudged(rel.parent) == 3 and rel.closed() == [False] * 3
    assert not any("fixRound" in i for i in rel.record().items)
    open_ = [q for q in rel.record().questions if q["status"] == "open" and q["kind"] == "item"]
    assert len(open_) == 3  # the run stays parked: the owner has them in front of them


def test_a_finding_an_older_engine_closed_although_its_review_says_it_is_asked_again(
    rel: Release,
) -> None:
    fix = commit(rel.repo, "fix")
    again = rel.reviews(fix, sec=RACE)
    rel.resume(**{"fix-all": [landed(fix)]}, **rel.checks(), **again, delta=["conflict"])
    rel.closed_by_an_older_engine()
    assert reopen_unjudged(rel.parent) == 1 and rel.closed() == [False, True, True]


def test_a_finding_its_review_cleared_stays_closed_when_the_gate_stops_after(rel: Release) -> None:
    fix = commit(rel.repo, "fix")
    script = {"fix-all": [landed(fix)], **rel.checks(), **rel.reviews(fix)}
    assert rel.resume(**{**script, "gate": [QUOTA]}).status == "blocked"
    rel.closed_by_an_older_engine()
    assert reopen_unjudged(rel.parent) == 0
