"""M3 Decide and go on: safe questions are decided by default, once per stop; the owner can
still change them, before or after the work merged."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.cli_owner import retry_on_new_engine
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.questions import (
    apply_answers,
    item_question,
    poll_answers,
    record_answer,
    stop_question,
    surfacer,
)
from factory_engine.record import RunRecord, engine_revision
from factory_engine.store import GitRefStore, MemoryStore
from factory_engine.trackers import FakeTracker
from tests.test_executor import custom
from tests.test_owner_questions import parked, repo  # noqa: F401

pytestmark = pytest.mark.defaults


def stopped(repo: Path, **kw: Any) -> tuple[GitRefStore, FakeTracker]:  # noqa: F811
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    store = GitRefStore(repo, "r")
    store.init(RunRecord(run_id="r", flow="change", status="park",
                         **({"reason": "M1 stopped", "current": "build"} | kw)))  # fmt: skip
    store.update(lambda r: r.issue.update(id="1"))
    store.update(lambda r: r.plan.update(change={"slug": "chg"}))
    return store, t


def surface(store: GitRefStore, t: FakeTracker) -> RunRecord:
    return surfacer(store, t)(store.load())  # type: ignore[arg-type]


# ---- 6. a safe question is decided at once ----


def test_a_safe_question_is_decided_by_default_and_the_run_goes_on(repo: Path) -> None:  # noqa: F811
    store, t = stopped(repo, recent=[["build", "d1"]])
    rec = surface(store, t)
    (q,) = rec.questions
    assert (q["status"], q["answer"], q["by"], q["applied"]) == ("answered", "a", "default", True)
    assert rec.status == "running" and rec.reason == ""
    # the loop guard stays; the resume still reads the step's `reopenAt` like an owner's retry
    assert rec.recent == [["build", "d1"]] and rec.reopened is True
    assert t.asks == [] and q["posted"] and q["issue"] == "1"  # nobody is asked
    (line,) = [c.body for c in t.comments("1") if "Went on by itself" in c.body]
    assert "**Went on by itself: Take it up again.** M1 stopped" in line
    assert f"`/answer stop-1=b --rev {q['digest']}` keep it parked" in line
    assert t.get("1").state == "running"
    (rec_ledger,) = [r for r in ledger.read(repo, "chg") if r["t"] == "answer"]
    assert (rec_ledger["q"], rec_ledger["by"]) == ("stop-1", "default")


def test_a_default_says_nothing_more_when_the_run_finishes(repo: Path) -> None:  # noqa: F811
    store, t = stopped(repo)
    surface(store, t)
    store.update(lambda r: setattr(r, "status", "done"))
    surface(store, t)
    assert not [c.body for c in t.comments("1") if c.body.startswith("Decided")]
    assert not t.get("1").closed


@pytest.mark.parametrize(
    "kw",
    [
        {"reason": "needs a new money decision: scope grew"},
        {"current": "milestones", "plan": {"milestones": [{"id": "M2"}]},
         "reason": "M2 without tasks: the detailed milestones are done"},
        {"current": "fix-bug", "data": {"fix-bug": {"output": {"commits": [], "refuted": [
            {"finding": "x fails", "reason": "not in my files"}]}}}},
    ],
)  # fmt: skip
def test_questions_only_the_owner_may_decide_are_never_defaulted(
    repo: Path,  # noqa: F811
    kw: dict[str, Any],
) -> None:
    # the last: its recommended option parks, which is a wait and not a way forward
    store, t = stopped(repo, **kw)
    out = surface(store, t)
    assert [q["status"] for q in out.questions] == ["open"] and out.status == "park"


@pytest.mark.parametrize(
    "item",
    [
        {"id": "item-1", "step": "milestones", "kind": "owner-approval", "reason": "protected"},
        {"id": "item-1", "step": "plan", "kind": "tier-approval", "tier": "high", "reason": "x"},
        {"id": "item-1", "step": "preflight", "kind": "credential", "reason": "no token"},
        {"id": "item-1", "step": "x", "category": "money", "reason": "pays"},
    ],
)
def test_approval_credential_and_owner_category_items_are_never_defaulted(
    item: dict[str, Any],
) -> None:
    from factory_engine.questions import take_default

    r = RunRecord(run_id="r", flow="f", status="park")
    q = item_question(item)
    assert take_default(r, q) is False and q["status"] == "open" and r.defaulted == []
    plain = item_question({"id": "item-2", "step": "ux", "reason": "cap"})
    assert take_default(r, plain) is False and plain["status"] == "open"  # no item is defaulted


def test_open_items_of_a_running_run_all_wait_for_the_owner(repo: Path) -> None:  # noqa: F811
    store, t = stopped(repo)
    store.update(lambda r: (setattr(r, "status", "running"), setattr(r, "reason", "")))
    items = [
        {"id": f"item-{n}", "step": "release/security", "reason": f"finding {n}"} for n in (1, 2)
    ] + [{"id": "item-3", "step": "release/standards", "reason": "cap"}]
    store.update(lambda r: r.items.extend(items))
    rec = surface(store, t)
    assert {q["status"] for q in rec.questions} == {"open"} and rec.defaulted == []


def test_a_stop_with_no_recommended_option_is_never_defaulted() -> None:
    from factory_engine.questions import take_default

    r = parked(current="build")
    q = stop_question(r, 1)
    for o in q["options"]:
        o["recommended"] = False
    assert take_default(r, q) is False


# ---- 7. no loops ----


def test_a_park_then_default_retry_then_the_same_park_waits_for_the_owner() -> None:
    flow, defs = custom(
        {"chk": {"outcomes": ["passed", "failed"]}, "fix": {"outcomes": ["done", "exhausted"]}},
        [{"id": "chk", "uses": "chk", "next": {"passed": "done", "failed": "fix"}},
         {"id": "fix", "uses": "fix", "next": {"done": "chk", "exhausted": "park"}}],
    )  # fmt: skip
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    store = MemoryStore()
    ports = ScriptedPorts({"chk": ["failed", "failed"], "fix": ["exhausted", "exhausted"]})
    ex = Executor(flow, defs, store, ports.ports, run_id="r",
                  after_run=surfacer(store, t))  # fmt: skip
    ex.start({}, {"id": "1"})
    rec = ex.run()
    assert rec.status == "park"  # not a third attempt: it waits
    first, second = rec.questions
    assert (first["status"], first["by"]) == ("answered", "default")
    assert second["status"] == "open" and second["posted"] and "by" not in second
    assert len(rec.defaulted) == 1 and len(t.asks) == 1 and not t.get("2").closed


def test_a_check_cut_off_again_after_one_retry_waits_for_the_owner() -> None:
    flow, defs = custom({"build": {"outcomes": ["done"]}},
                        [{"id": "build", "uses": "build", "next": {"done": "done"}}])  # fmt: skip
    t = FakeTracker(author="owner")
    t.create("run", "b")
    store = MemoryStore()
    cut = {"output": None, "unavailable": "T1 could not be checked: stopped after 900 s: `x`"}
    ports = ScriptedPorts({"build": [cut, cut, "done"]})
    ex = Executor(flow, defs, store, ports.ports, run_id="r",
                  after_run=surfacer(store, t))  # fmt: skip
    ex.start({}, {"id": "1"})
    rec = ex.run()
    assert rec.status == "blocked" and "could not be checked" in rec.reason
    assert [(q["status"], q.get("by")) for q in rec.questions] == [
        ("answered", "default"), ("open", None)
    ]  # fmt: skip
    assert len(ports.agent_calls()) == 2  # no third build by itself


def test_a_default_retry_does_not_clear_the_guard_but_an_owner_retry_does(repo: Path) -> None:  # noqa: F811
    store, t = stopped(repo, recent=[["build", "d1"], ["build", "d1"]])
    assert surface(store, t).recent == [["build", "d1"], ["build", "d1"]]
    other = GitRefStore(repo, "o")
    other.init(parked(current="build", recent=[["build", "d1"]]))
    other.update(lambda r: r.questions.append(stop_question(r, 1)))
    record_answer(other, "stop-1", "a", other.load().questions[0]["digest"])  # type: ignore[union-attr]
    rec = apply_answers(other)
    assert rec.recent == [] and rec.reopened is True


def log_engine(repo: Path, was: str) -> None:  # noqa: F811
    log = repo / ".factory/runs/r/events.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"type": "run.end", "outcome": "park", "engine": was}) + "\n")


def test_a_retry_on_a_new_engine_is_not_taken_when_a_default_already_went(repo: Path) -> None:  # noqa: F811
    store, t = stopped(repo)
    assert surface(store, t).defaulted  # the default took this stop
    store.update(lambda r: r.__dict__.update(status="park", reason="M1 stopped"))  # the same stop
    store.update(lambda r: r.questions.append(stop_question(r, 2)))
    log_engine(repo, "0.0.1")
    rec = store.load()
    assert rec is not None and rec.questions[1]["status"] == "open"
    assert retry_on_new_engine(repo, "r", store, rec) == ""


def test_a_default_is_not_taken_when_the_engine_retry_already_went(repo: Path) -> None:  # noqa: F811
    store, t = stopped(repo)
    store.update(lambda r: r.questions.append(stop_question(r, 1)))
    log_engine(repo, "0.0.1")
    rec = store.load()
    assert rec is not None and engine_revision()
    assert retry_on_new_engine(repo, "r", store, rec) != ""
    store.update(lambda r: r.__dict__.update(status="park", reason="M1 stopped"))
    store.update(lambda r: r.questions.append(stop_question(r, 2)))
    out = surface(store, t)
    assert [q["status"] for q in out.questions if q["id"] == "stop-2"] == ["open"]


# ---- 8. the owner changes a default ----


def defaulted(repo: Path) -> tuple[GitRefStore, FakeTracker]:  # noqa: F811
    store, t = stopped(repo)
    surface(store, t)
    return store, t


def choose(store: Any, t: FakeTracker, key: str) -> None:
    """The owner answers what the engine had decided by itself, where its line says how."""
    q = store.load().questions[0]
    t.comment("1", f"/answer {q['id']}={key} --rev {q['digest']}")


def test_the_owner_confirming_the_default_closes_the_question_and_changes_nothing(
    repo: Path,  # noqa: F811
) -> None:
    store, t = defaulted(repo)
    choose(store, t, "a")
    assert poll_answers(store, t, "owner") is False
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert q["confirmed"] and q["by"] == "default"
    from factory_engine.cli_owner import _question_rows

    assert _question_rows(repo) == []  # nothing is left waiting for the owner
    assert poll_answers(store, t, "owner") is False  # no longer watched


def test_the_owner_choosing_another_option_applies_from_the_next_step(repo: Path) -> None:  # noqa: F811
    store, t = defaulted(repo)
    assert store.load().status == "running"  # type: ignore[union-attr]
    choose(store, t, "b")  # "Keep it parked"
    assert poll_answers(store, t, "owner") is True
    rec = store.load()
    assert rec is not None
    q = rec.questions[0]
    assert (q["answer"], q["by"], q["overrode"], q["applied"]) == ("b", "owner", "a", True)
    assert rec.status == "park" and "parked by the owner" in rec.reason
    assert t.comments("1")[-1].body == "Decided: Keep it parked (by owner)"
    owner_answers = [r for r in ledger.read(repo, "chg") if r["t"] == "answer"]
    assert [(r["key"], r["by"]) for r in owner_answers] == [("a", "default"), ("b", "owner")]


def test_a_different_answer_after_the_merge_files_one_followup_and_rewinds_nothing(
    repo: Path,  # noqa: F811
) -> None:
    store, t = defaulted(repo)
    store.update(lambda r: setattr(r, "status", "done"))
    surface(store, t)
    choose(store, t, "b")
    for _ in range(3):
        poll_answers(store, t, "owner")
    rec = store.load()
    assert rec is not None and rec.status == "done"
    q = rec.questions[0]
    assert (q["answer"], q["by"], q["followup"]) == ("a", "default", "2")
    follow = t.get("2")
    assert "[Follow-up] - [R1-F1] - " in follow.title and "factory:followup" in follow.labels
    assert "Taken by default:** Take it up again" in follow.body and "Keep it parked" in follow.body
    links = [c.body for c in t.comments("1") if "Follow-up filed: #2" in c.body]
    assert len(links) == 1 and t.get("1").closed is False
    assert not [i for i in range(3, 9) if str(i) in t._rows]  # only one follow-up


def test_an_owner_override_to_park_during_the_run_stays_parked_and_is_not_defaulted_again() -> None:
    from factory_engine.questions import poll_answers

    flow, defs = custom(
        {"chk": {"outcomes": ["passed", "failed"]}, "fix": {"outcomes": ["done", "exhausted"]}},
        [{"id": "chk", "uses": "chk", "next": {"passed": "done", "failed": "fix"}},
         {"id": "fix", "uses": "fix", "next": {"done": "chk", "exhausted": "park"}}],
    )  # fmt: skip
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = True
    store = MemoryStore()
    said: list[int] = []

    def listen() -> bool:
        if store.load().defaulted and not said:  # type: ignore[union-attr]
            said.append(1)  # the owner answers the engine's own decision: park
            choose(store, t, "b")
        return poll_answers(store, t, "owner")

    ticks = iter(range(0, 100_000, 100))
    ex = Executor(flow, defs, store, ScriptedPorts({"chk": ["failed"] * 3, "fix": ["exhausted"] * 3}).ports,
                  run_id="r", after_run=surfacer(store, t), listen=listen,
                  clock=lambda: float(next(ticks)))  # fmt: skip
    ex.start({}, {"id": "1"})
    rec = ex.run()
    assert rec.status == "park" and "parked by the owner" in rec.reason
    assert [(q["id"], q["status"], q.get("by")) for q in rec.questions] == [
        ("stop-1", "answered", "owner"), ("stop-2", "open", None)]  # fmt: skip
    assert len(rec.defaulted) == 1  # the owner's park is not a stop to take a default on


def test_a_question_posted_before_postedat_existed_reads_from_when_it_was_asked(
    repo: Path,  # noqa: F811
) -> None:
    from factory_engine.questions import comment_answers, since_of

    store, t = stopped(repo)
    t.comment("1", "old note, before any question")
    surface_open = GitRefStore(repo, "old")
    surface_open.init(RunRecord(run_id="old", flow="f", status="park", reason="x", current="b"))
    surface_open.update(lambda r: r.issue.update(id="1"))
    surface_open.update(lambda r: r.questions.append(stop_question(r, 1)))
    surface_open.update(lambda r: r.questions[0].update(posted=True, issue="1"))
    rec = surface_open.load()
    assert rec is not None and since_of(rec).startswith("20")  # an ISO time, never empty
    surface_open.update(lambda r: r.questions[0].update(at=4_000_000_000.0))  # asked in 2096
    assert comment_answers(surface_open, t, "1", "owner") == ([], [])  # the older "a" is no answer
    t.comment("1", "a")
    assert comment_answers(surface_open, t, "1", "owner") == ([], [])


def test_a_stop_after_the_owners_own_answer_and_another_milestone_are_told_apart() -> None:
    from factory_engine.questions import guard_key

    r = RunRecord(run_id="r", flow="f", status="park")
    one = {"reason": "M1 stopped: suites fail at 0f3a9c1d2e (2 of 9)"}
    again = {"reason": "M1 stopped: suites fail at 77aa00bb11 (3 of 9)"}
    other = {"reason": "M2 stopped: suites fail at 0f3a9c1d2e (2 of 9)"}
    assert guard_key(r, one) == guard_key(r, again) != guard_key(r, other)
