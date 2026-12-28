"""A requirement the final check could not prove (`unproven`): the owner's fix round reaches a
builder before any review runs again, without one the release parks at triage and costs nothing."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from factory_engine import ledger
from factory_engine.executor import Executor
from factory_engine.loader import SHIPPED, load_merged
from factory_engine.ports import Result, StepCall
from factory_engine.questions import (
    apply_answers,
    record_answer,
    refresh_fix_offer,
    settle_fix_rounds,
    stop_question,
    surfacer,
    take_default,
)
from factory_engine.record import RunRecord
from factory_engine.stepkit import simple, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.findings import format_finding
from factory_engine.store import GitRefStore, MemoryStore, Store
from factory_engine.trackers import FakeTracker
from tests.test_fix_round import parked_release
from tests.test_flows import DEFS, PLAN, VALID, TriagePorts, run, tiered
from tests.test_owner_questions import repo  # noqa: F401
from tests.test_stepkit import kit

REV, HASH = "abc123456789", FakeChange().req_hash
BUILT = {"t": "accepted", "M": "M1", "T": "T1"}
FINDING = {
    "severity": "major", "file": "src/core.rs", "line": 6, "files": ["tests/folder.rs"],
    "message": "no test shows the old folder stays in use, so scenario-3 step 4 is open. "
               "A new test file would close it.",
}  # fmt: skip
REPORT: dict[str, Any] = {
    "testedRevision": REV, "holdoutDigest": "none", "findings": [FINDING],
    "requirements": [
        {"id": "req-1", "result": "PASS", "inputHash": HASH("req-1", ["M1"]), "observed": "ran"},
        {"id": "req-4", "result": "UNVERIFIED", "inputHash": HASH("req-4", ["M1"]),
         "observed": "scenario-3 not run"},
    ],
}  # fmt: skip
WHY = f"final verify: req-4 UNVERIFIED at {REV}"
UNPROVEN = {"outcome": "unproven", "output": REPORT, "log": f"{WHY}: scenario-3 not run"}
INS: dict[str, Any] = {
    "milestone": {"id": "M1"}, "milestones": [
        {"id": "M1", "covers": ["req-1", "req-4"],
         "tasks": [{"id": "T1", "covers": ["req-1", "req-4"]}]}],
    "security": "passed", "standards": "clean", "architecture": "current",
    "verify": "unproven", "verifyOut": REPORT, "verifyLog": "The model's own words.\nmore",
    "verifyVisits": 1,
}  # fmt: skip


def grant(rounds: int = 0, *items: dict[str, Any]) -> dict[str, Any]:
    return {"t": "grant", "kind": "fix-round", "M": "M1", "park": 0, "rounds": rounds,
            "items": list(items)}  # fmt: skip


def judged(inputs: dict[str, Any], *recs: dict[str, Any], **change: Any) -> dict[str, Any]:
    """Triage on the candidate the final check tested, with these ledger records."""
    k = kit(FakeChange([BUILT, *recs], **change), FakeShell({"git rev-parse": (0, REV)}))
    return cast(dict[str, Any], simple.triage_run({"inputs": inputs}, k)["output"])


def triage(recs: list[dict[str, Any]] | None = None, **ins: Any) -> dict[str, Any]:
    return judged({**INS, **ins}, *(recs or []))


# ---- triage ----


@pytest.mark.parametrize(
    "ins",
    [
        {},
        {"rounds": 1},
        {"rounds": 1, "security": "findings", "securityLog": "blocker a.py:1 x"},
        {"rounds": 1, "fixed": "exhausted", "standards": "findings"},
        {"rounds": 1, "architecture": "stale"},
        {"security": "skipped", "previous": {"status": "fix", "items": [
            {"reason": "security: major a", "review": "security", "finding": FINDING}]}},
    ],
)  # fmt: skip
def test_without_a_granted_round_an_unproven_requirement_always_parks(ins: dict[str, Any]) -> None:
    got = triage(**ins)
    assert got["status"] == "park" and got["note"].startswith(WHY)


def test_a_granted_round_goes_to_a_builder_and_is_spent_by_it() -> None:
    held = {"id": "item-3", "review": "security", "reason": "security: major up.sh:5 race"}
    got = triage([grant(0, held)])
    assert got["status"] == "fix" and got["code"] is True
    todo = "\n".join(t["text"] for t in got["todo"])
    for text in (got["log"], todo):
        assert "req-4" in text and "req-1" not in text and "up.sh:5 race" in text
        assert "tests/folder.rs" in text  # the file the missing test goes into is the builder's
        assert "scenario" not in text  # never what the verifier said about a hidden check
    assert got["recheck"] == {"security": True}
    assert triage([grant(0, held)], rounds=1)["status"] == "park"


def test_a_review_that_fails_beside_it_still_gets_its_ordinary_round() -> None:
    got = triage(security="findings", securityLog="blocker a.py:1 x")
    assert got["status"] == "fix" and got["recheck"] == {"security": True}


def test_the_final_check_runs_again_once_when_what_it_is_asked_changed() -> None:
    waived = {"t": "grant", "kind": "waive", "reqs": ["req-4"], "why": "later"}
    assert triage()["status"] == "park"  # nothing new
    got = triage([waived])  # it is no longer asked for req-4: that check alone runs again
    assert got["status"] == "recheck" and got["recheck"] == {}
    assert judged(INS, holdout="new")["status"] == "moved"  # the hidden tests run again too
    both = triage([waived], rounds=1, architecture="stale", standards="findings")
    assert both["recheck"] == {"standards": True, "architecture": True}  # still failing beside it
    bare = [{k: v for k, v in r.items() if k != "inputHash"} for r in REPORT["requirements"]]
    assert triage(verifyOut={**REPORT, "requirements": bare})["status"] == "park"
    old = {**REPORT, "testedRevision": "0" * 12}  # a commit since: everything is checked on it
    assert triage(verifyOut=old)["status"] == "moved"
    assert triage(verifyOut=old, previous={"status": "moved"})["status"] == "park"


def test_an_earlier_ship_answer_covers_only_what_it_waived() -> None:
    ship = {"t": "grant", "kind": "ship", "why": "later", "items": 0}
    assert triage([ship])["status"] == "park"  # req-4 lost its proof after that answer
    waived = {"t": "grant", "kind": "waive", "reqs": ["req-4"], "why": "later"}
    assert triage([ship, waived])["status"] == "done"


def test_a_verdict_from_before_the_last_final_check_is_never_used_again() -> None:
    clean = triage(verify="passed", verifyVisits=1)
    doc = {"inputs": {**INS, "verifyVisits": 2}, "output": clean}
    assert clean["status"] == "clean"
    assert simple.triage_eval(doc, kit(FakeChange([])))["retry"] is True


# ---- the flow ----

REVIEWS = ["final-verify", "standards", "architecture-check"]


class Ports(TriagePorts):
    """Triage reads this ledger."""

    recs: list[dict[str, Any]] = []

    def run(self, call: StepCall) -> Result:
        if call.step != "triage" or call.phase != "run":
            return super().run(call)
        self.calls.append(call)
        return Result(output=judged({**call.inputs, "milestones": INS["milestones"]}, *self.recs))


def release(ports: Ports, store: Store) -> Executor:
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    return Executor(flow, DEFS, store, ports.ports)


def script() -> dict[str, list[Any]]:
    ui = {"outcome": "clean", "output": {"status": "clean"}}
    std = {"outcome": "clean", "output": VALID["standards-review"]}
    arch = {"outcome": "current", "output": VALID["architecture-check"]}
    return {
        "risk": [tiered(harden=False, score=False)], "suites": ["passed"] * 2,
        "hidden-tests": [{"outcome": "passed", "output": VALID["hidden-tests"]}] * 2,
        "ui-check": [ui, ui], "standards": [std, std], "architecture-check": [arch, arch],
        "final-verify": [UNPROVEN, {"outcome": "passed", "output": REPORT}],
        "gate": ["passed"] * 2, "fix-all": ["done"], "delta": ["applied"], "ship": ["hold"],
    }  # fmt: skip


def ran(ports: Ports) -> list[str]:
    return [c.step for c in ports.calls if c.phase == "run"]


def test_an_unproven_release_parks_at_triage_and_a_resume_pays_for_nothing() -> None:
    ports, store = Ports(script()), MemoryStore()
    ex = release(ports, store)
    ex.start(PLAN)
    rec = ex.run()
    assert (rec.status, rec.current) == ("park", "triage") and WHY in rec.reason
    ports.calls.clear()
    rec = ex.run(resume=True)
    assert rec.status == "park" and WHY in rec.reason and ran(ports) == ["triage"]
    ports.recs = [grant()]
    ports.calls.clear()
    rec = ex.run(resume=True)  # the owner's fix answer: a builder first, then the checks
    assert rec.status == "done", rec.reason
    assert ran(ports)[:3] == ["triage", "fix-all", "suites"]


def parked_by_an_older_engine(store: Store, ports: Ports, **old: Any) -> Executor:
    """What an engine that parked inside `reviews` left: no gate and no triage ran."""
    ex = release(ports, store)
    ex.start(PLAN)
    ex.run()

    def back(r: RunRecord) -> None:
        r.current, r.reason = "reviews", f"`final-verify` -> unproven: {WHY}: scenario-3 not run"
        for sid in ("gate", "triage"):
            r.visits.pop(sid), r.outcomes.pop(sid), r.data.pop(sid)
        for k, v in old.items():
            setattr(r, k, v)

    store.update(back)
    ports.calls.clear()
    return ex


def test_a_run_an_older_engine_parked_in_the_reviews_goes_on_without_paying_for_them() -> None:
    s = script()
    s["gate"].append("passed")
    ports, store = Ports(s), MemoryStore()
    ex = parked_by_an_older_engine(store, ports)
    ports.recs = [grant()]
    rec = ex.run(resume=True)
    assert rec.status == "done", rec.reason
    assert ran(ports)[:4] == ["gate", "triage", "fix-all", "suites"]


def test_stale_reviews_are_never_taken_for_the_stopped_ones() -> None:
    for old in (
        {"reason": "environment: low disk"},  # stopped before the group ran
        {"status": "running", "reason": ""},  # interrupted on the way back to it
        {"inflight": "reviews", "progress": dict.fromkeys(REVIEWS, 0)},  # members never ended
    ):
        s = script()
        s["gate"].append("passed")
        ports, store = Ports(s), MemoryStore()
        ex = parked_by_an_older_engine(store, ports, **old)
        ex.run(resume=True)
        assert set(ran(ports)[:3]) == set(REVIEWS), old
    s = script()
    s["gate"].append("passed")
    ports, store = Ports(s), MemoryStore()
    ex = parked_by_an_older_engine(store, ports)
    store.update(lambda r: r.data["standards"].update(unavailable="usage limit"))
    ex.run(resume=True)
    assert set(ran(ports)[:3]) == set(REVIEWS)  # one of them never gave a verdict


def test_an_unproven_release_never_reaches_the_stations_after_triage() -> None:
    _, path = run("release", {**script(), "harden": ["clean"]})
    assert path[-2:] == ["gate", "triage"]


# ---- the owner's questions ----


def parked_change(repo: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[GitRefStore, Ports]:  # noqa: F811
    """A change an older engine left parked on its release, with the questions it asked then."""
    s = script()
    s["gate"].append("passed")
    ports, child = Ports(s), GitRefStore(repo, "r/release")
    parked_by_an_older_engine(child, ports)
    parent = GitRefStore(repo, "r")
    items = [{"id": "item-1", "step": "release/security", "reason": "security: major up.sh:5 race"},
             {"id": "item-2", "step": "release/final-verify",
              "reason": f"verify: {format_finding(FINDING)}"}]  # fmt: skip
    old = child.load()
    assert old is not None
    parent.init(RunRecord(run_id="r", flow="change", status="park", current="release",
                          reason=f"`release` -> parked: {old.reason}", issue={"id": "1"},
                          plan={"change": {"slug": "chg"}}, items=items))  # fmt: skip
    ledger.add(repo, "chg", BUILT)
    t = FakeTracker(author="owner")
    t.create("run", "b")
    with monkeypatch.context() as m:  # the older engine's stop question: no fix round in it
        m.setattr("factory_engine.questions._fix_option", lambda: dict(OLD_RETRY))
        surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    return parent, ports


OLD_RETRY = {"key": "a", "label": "Take it up", "action": "retry", "leads": "", "why": "x",
             "recommended": True}  # fmt: skip


def answered(repo: Path, parent: GitRefStore, ports: Ports, **by_kind: str) -> RunRecord:  # noqa: F811
    """The upgraded engine's resume: the open questions refreshed, answered, the release run."""
    refresh_fix_offer(parent)
    rec = parent.load()
    assert rec is not None
    for q in [q for q in rec.questions if q["status"] == "open" and q["kind"] in by_kind]:
        key = next(o["key"] for o in q["options"] if o["action"] == by_kind[q["kind"]])
        record_answer(parent, q["id"], key, q["digest"])
    assert apply_answers(parent).status == "running"
    ports.recs = ledger.read(repo, "chg")
    child = GitRefStore(repo, "r/release")
    return release(ports, child).run(resume=True)


@pytest.mark.parametrize("by", [{"stop": "fix-round"}, {"item": "fix-round"},
                                {"item": "fix-round", "stop": "retry"}])  # fmt: skip
def test_every_way_to_answer_fix_on_such_a_run_starts_the_builder_first(
    repo: Path, monkeypatch: pytest.MonkeyPatch, by: dict[str, str]  # noqa: F811
) -> None:  # fmt: skip
    parent, ports = parked_change(repo, monkeypatch)
    rec = answered(repo, parent, ports, **by)
    assert rec.status == "done", rec.reason
    assert ran(ports)[:4] == ["gate", "triage", "fix-all", "suites"]
    todo = "\n".join(t["text"] for c in ports.calls if c.step == "fix-all" and c.phase == "run"
                     for t in c.inputs["todo"])  # fmt: skip
    assert "up.sh:5 race" in todo and "req-4" in todo and "scenario" not in todo


def test_a_retry_of_such_a_run_costs_no_review_and_a_waiver_only_the_final_check(
    repo: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    parent, ports = parked_change(repo, monkeypatch)
    rec = answered(repo, parent, ports, stop="retry")
    assert (rec.status, rec.current) == ("park", "triage") and ran(ports) == ["gate", "triage"]
    parent.update(lambda r: (setattr(r, "status", "park"), r.questions.clear()))  # type: ignore[func-returns-value]
    parent.update(lambda r: setattr(r, "reason", f"`release` -> parked: {rec.reason}"))
    surfacer(parent, FakeTracker(author="owner"))(parent.load())  # type: ignore[arg-type]
    ports.calls.clear()
    rec = answered(repo, parent, ports, stop="waive")
    assert rec.status == "done", rec.reason
    assert ran(ports)[:4] == ["triage", "final-verify", "gate", "triage"]


def stopped(reason: str) -> RunRecord:
    return RunRecord(run_id="r", flow="change", status="park", current="release",
                     reason=f"`release` -> parked: {reason}")  # fmt: skip


@pytest.mark.defaults
def test_the_stop_offers_the_fix_round_like_the_item_does_and_is_not_retried_by_default() -> None:
    for by in ("`final-verify` -> unproven", "`triage` -> park"):  # an older engine's, today's
        rec = stopped(f"{by}: {WHY}: not run")
        q = stop_question(rec, 1)
        rec.questions = [q]
        assert [o["action"] for o in q["options"] if o["recommended"]] == ["fix-round"]
        assert {"waive", "ship-passing", "retry"} <= {o["action"] for o in q["options"]}
        assert not take_default(rec, q)


def test_a_release_with_no_check_offers_no_builder_for_it() -> None:
    out = triage(verifyLog=f"words\n{verify.UNCHECKED}\nx")
    assert out["status"] == "park" and out["note"] == verify.UNCHECKED
    q = stop_question(stopped(f"`triage` -> park: {out['note']}"), 1)
    assert "fix-round" not in [o["action"] for o in q["options"]]


def test_a_finding_the_check_after_the_round_repeats_word_for_word_is_not_called_fixed(
    repo: Path,  # noqa: F811
) -> None:
    parent, _ = parked_release(repo)
    text = "verify: major src/core.rs:6 still no test"
    parent.update(lambda r: r.items.append(
        {"id": "item-9", "step": "release/final-verify", "reason": text, "fixRound": 1}))  # fmt: skip
    found = {"severity": "major", "file": "src/core.rs", "line": 6, "message": "still no test"}
    GitRefStore(repo, "r/release").update(lambda c: (
        c.visits.update({"triage": 3, "fix-all": 2}),
        c.data.update({"final-verify": {"output": {"findings": [found], "requirements": []}},
                       "triage": {"output": {"status": "park"}}})))  # fmt: skip
    settle_fix_rounds(parent)
    rec = parent.load()
    assert rec is not None and "closed" not in next(i for i in rec.items if i["id"] == "item-9")
