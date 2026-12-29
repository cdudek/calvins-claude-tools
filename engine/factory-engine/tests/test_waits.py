"""A stop says what it waits for as data; what ends by itself is no question, the run goes on once
for each change, and one decision is one question whatever its words."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import waits, watch
from factory_engine.questions import (
    comment_answers,
    decision,
    may_retry,
    record_answer,
    stop_question,
    surfacer,
)
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker, TrackerConfig
from tests.test_defaults import stopped, surface
from tests.test_owner_questions import repo  # noqa: F401

DISK = "environment: low disk (3.0 GiB free)"
LOGIN = "environment: agent login; fix: claude auth login, then `factory resume`"
MERGE = "`milestones` -> parked: waiting for your merge of https://github.com/o/r/pull/7"


@pytest.mark.parametrize(
    ("kw", "kind", "until"),
    [
        ({"reason": DISK}, "environment", ["disk"]),
        ({"reason": LOGIN}, "environment", ["login"]),
        ({"reason": "environment: EADDRINUSE; fix: stop it"}, "environment", []),
        ({"reason": MERGE}, "merge", ["https://github.com/o/r/pull/7"]),
        ({"reason": "protected", "items": [{"id": "item-1", "step": "x", "reason": "x",
                                            "kind": "owner-approval"}]}, "permission", []),
        ({"reason": "`triage` -> park"}, "decision", []),
    ],
)  # fmt: skip
def test_each_stop_names_its_kind_and_what_ends_it(
    kw: dict[str, Any], kind: str, until: list[str]
) -> None:
    w = waits.of(RunRecord(run_id="r", flow="f", status="park", current="build", **kw))
    assert (w["kind"], w["until"]) == (kind, until)
    assert waits.of(RunRecord(run_id="r", flow="f")) == {}


class Watch:
    """The watcher over one repository; `ok` is what a look at the condition says."""

    def __init__(self, repo: Path, t: FakeTracker, m: pytest.MonkeyPatch) -> None:  # noqa: F811
        self.repo, self.t, self.ok, self.engine = repo, t, False, ""
        self.started: list[str] = []
        real = waits.met

        def met(repo: Path, w: dict[str, Any], merged: Any) -> str:  # noqa: F811
            return real(repo, w, lambda url: self.ok, lambda argv: self.ok,
                        lambda p: 1 << 50 if self.ok else 0)  # fmt: skip

        m.setattr(waits, "met", met)
        m.setattr(waits, "new_engine", lambda w: f"engine {self.engine}" if self.engine else "")

    def sweep(self) -> list[str]:
        cfg = TrackerConfig(type="github", owner="owner")
        watch.sweep_answers([self.repo], lambda r: (self.t, cfg),
                            lambda r, i: self.started.append(i), {})  # fmt: skip
        return self.started


@pytest.mark.parametrize("reason", [DISK, LOGIN, MERGE])
def test_a_stop_that_ends_by_itself_asks_nobody_and_starts_once(
    repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    store, t = stopped(repo, reason=reason)
    rec = surface(store, t)
    assert rec.questions == [] and t.asks == [] and rec.status == "park"
    assert rec.waits["kind"] in waits.ITSELF
    w = Watch(repo, t, monkeypatch)
    assert w.sweep() == []  # nothing has changed
    w.ok = True
    assert w.sweep() == ["1"] and w.sweep() == ["1"]  # once, also when the start came to nothing
    # the same stop again, after it had gone on: now it is the owner's
    store.update(lambda r: r.__dict__.update(status="park", reason=reason, reopened=False))
    rec = surface(store, t)
    assert [q["status"] for q in rec.questions] == ["open"] and len(t.asks) == 1
    assert w.sweep() == ["1"]


def test_a_new_engine_takes_up_a_stop_it_may_retry_and_no_other(
    repo: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    store, t = stopped(repo, reason="money: a paid plan is needed")
    assert surface(store, t).questions[0]["status"] == "open"
    w = Watch(repo, t, monkeypatch)
    w.engine = "9.9.9"
    assert w.sweep() == []  # the owner's alone

    def other(r: RunRecord) -> None:
        r.reason, r.questions, r.waits = "the build stopped", [], {}

    store.update(other)
    store.update(lambda r: r.questions.append(stop_question(r, 1)))
    store.update(lambda r: r.questions[0].update(posted=True, issue="2"))
    store.update(lambda r: setattr(r, "waits", waits.of(r)))
    assert w.sweep() == ["1"] and w.sweep() == ["1"]


def test_a_run_the_owner_parked_is_never_started(
    repo: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    store, t = stopped(repo, reason="parked by the owner (stop-1)")
    store.update(lambda r: setattr(r, "waits", waits.of(r)))
    w = Watch(repo, t, monkeypatch)
    w.engine = "9.9.9"
    assert w.sweep() == []


def test_one_new_engine_starts_one_run_in_a_pass(
    repo: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    store, t = stopped(repo, reason="the build stopped")
    two = GitRefStore(repo, "s")
    two.init(RunRecord(run_id="s", flow="change", status="park", reason="the build stopped",
                       current="build"))  # fmt: skip
    two.update(lambda r: r.issue.update(id="1"))
    for one in (store, two):
        one.update(lambda r: r.questions.append(stop_question(r, 1)))
        one.update(lambda r: r.questions[0].update(posted=True, issue="2"))
        one.update(lambda r: setattr(r, "waits", waits.of(r)))
    w = Watch(repo, t, monkeypatch)
    w.engine = "9.9.9"
    assert len(w.sweep()) == 1 and len(w.sweep()) == 2 and len(w.sweep()) == 2


def test_new_words_for_the_same_decision_change_the_question_and_ask_no_second(
    repo: Path,  # noqa: F811
) -> None:
    first = "`milestones` -> parked: M1 park: `fix-gate` -> exhausted: secret 2 of 5 checks fail"
    store, t = stopped(repo, reason=first, current="milestones")
    t.separate_questions = True
    q = surface(store, t).questions[0]
    assert q["status"] == "open" and len(t.asks) == 1
    store.update(lambda r: setattr(r, "reason", first.replace("2 of 5", "the last of 5")))
    rec = surface(store, t)
    assert [x["id"] for x in rec.questions] == [q["id"]] and len(t.asks) == 1
    assert "the last of 5" in t.get(rec.questions[0]["issue"]).body
    # another milestone's stop is another decision
    store.update(lambda r: setattr(r, "reason", first.replace("M1", "M2")))
    rec = surface(store, t)
    assert [x["status"] for x in rec.questions] == ["superseded", "open"] and len(t.asks) == 2


def test_what_an_answer_named_is_not_asked_again() -> None:
    r = RunRecord(run_id="r", flow="f", status="park", current="release",
                  reason="final verify: req-1, req-2 UNVERIFIED at abc")  # fmt: skip
    q = stop_question(r, 1)
    assert q["waive"] == ["req-1", "req-2"]
    key = next(o["key"] for o in q["options"] if o["action"] == "waive")
    r.questions.append({**q, "status": "answered", "answer": key, "by": "owner"})
    r.reason = "final verify: req-2, req-3 UNVERIFIED at def"
    assert stop_question(r, 2)["waive"] == ["req-3"]


def test_an_open_question_of_an_older_engine_keeps_its_id_and_a_merge_wait_is_closed(
    repo: Path,  # noqa: F811
) -> None:
    store, t = stopped(repo, reason="a secret is missing")
    store.update(lambda r: r.questions.append(stop_question(r, 1)))
    store.update(lambda r: r.questions[0].pop("place"))
    rec = surfacer(store, t)(store.load())  # type: ignore[arg-type]
    assert [q["id"] for q in rec.questions] == ["stop-1"]
    old, t2 = stopped_other(repo)
    rec = surfacer(old, t2)(old.load())  # type: ignore[arg-type]
    assert [q["status"] for q in rec.questions] == ["superseded"]
    assert t2.get("2").closed and "goes on by itself" in t2.comments("2")[-1].body


def stopped_other(repo: Path) -> tuple[GitRefStore, FakeTracker]:  # noqa: F811
    t = FakeTracker(author="owner")
    t.separate_questions = True
    t.create("run", "b")
    t.create("question", "b")
    store = GitRefStore(repo, "old")
    store.init(RunRecord(run_id="old", flow="change", status="park", reason=MERGE,
                         current="milestones", issue={"id": "1"}))  # fmt: skip
    store.update(lambda r: r.questions.append(
        {**stop_question(r, 1), "posted": True, "issue": "2"}))  # fmt: skip
    return store, t


def test_the_owner_answers_a_machine_question_and_it_is_never_decided_by_default() -> None:
    from factory_engine.questions import take_default

    r = RunRecord(run_id="r", flow="f", status="park", current="build", reason=DISK)
    r.went_on.append(waits.key(waits.of(r), "disk"))
    q = stop_question(r, 1)
    assert waits.again(r) and take_default(r, q) is False
    assert [o["action"] for o in q["options"]] == ["retry", "park"]


def park(reason: str, **kw: Any) -> RunRecord:
    return RunRecord(run_id="r", flow="f", status="park", reason=reason,
                     **{"current": "build", **kw})  # fmt: skip


@pytest.mark.parametrize("reason", [DISK, MERGE])
def test_a_start_that_was_lost_is_made_again(
    repo: Path, reason: str, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    store, t = stopped(repo, reason=reason)
    surface(store, t)
    w = Watch(repo, t, monkeypatch)
    w.ok = True
    with monkeypatch.context() as m:
        m.setattr(watch, "_started", lambda *a: None)  # the watcher ends before it notes it
        assert w.sweep() == ["1"]
    assert w.sweep() == ["1", "1"] and w.sweep() == ["1", "1"]


def test_a_new_engine_does_not_use_up_the_merge_a_run_waits_for(
    repo: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    store, t = stopped(repo, reason=MERGE)
    surface(store, t)
    w = Watch(repo, t, monkeypatch)
    w.engine = "9.9.9"
    assert w.sweep() == []
    w.ok = True
    assert w.sweep() == ["1"]
    rec = store.load()
    assert rec is not None and rec.status == "running" and rec.reopened


def test_a_machine_problem_no_look_can_tell_the_end_of_is_asked(
    repo: Path,  # noqa: F811
) -> None:
    store, t = stopped(repo, reason="environment: EADDRINUSE; fix: stop it, then `factory resume`")
    rec = surface(store, t)
    assert [q["status"] for q in rec.questions] == ["open"]
    assert not waits.holds(rec)  # and a plain `factory resume` still goes on


def test_a_merge_stop_that_came_back_is_asked_and_another_pull_request_is_another_stop() -> None:
    r = park(MERGE, current="milestones")
    assert [o["action"] for o in stop_question(r, 1)["options"]] == ["park"]
    waits.reopen_merged(r)
    assert r.status == "running" and r.reopened
    r.status, r.reason = "park", MERGE.replace("pull/7", "pull/8")
    assert not waits.again(r)
    r.reason = MERGE
    assert waits.again(r)
    assert [o["action"] for o in stop_question(r, 1)["options"]] == ["retry", "park"]


def test_another_measurement_is_another_decision() -> None:
    why = "`build` -> parked: waits for a person: {}: hold the device"
    one, two = (stop_question(park(why.format(t)), 1) for t in ("T1", "T2"))
    assert one["digest"] == two["digest"] and decision(one) != decision(two)


def test_a_new_engine_leaves_what_is_the_owners() -> None:
    def may(r: RunRecord) -> bool:
        return may_retry(r, stop_question(r, 1))

    assert may(park("the build stopped"))
    assert not may(park("parked by the owner (stop-1)"))
    assert not may(park("spend cap: 9 step visits and retries reached maxDispatches 9"))
    item = {"id": "item-1", "step": "build", "reason": "package.json is protected",
            "kind": "owner-approval", "paths": ["package.json"], "milestone": "M1"}  # fmt: skip
    assert not may(park("package.json is protected", items=[item]))


def test_an_old_command_does_not_change_what_the_engine_decided(
    repo: Path,  # noqa: F811
) -> None:
    store, t = stopped(repo, reason="the build stopped")
    store.update(lambda r: r.questions.append(stop_question(r, 1)))
    rec = store.load()
    assert rec is not None
    q = rec.questions[0]
    yes, no = (next(o["key"] for o in q["options"] if o["action"] == a) for a in ("retry", "park"))
    record_answer(store, "stop-1", yes, q["digest"], by="default")
    for rev, want in (("deadbeef0000", yes), (q["digest"], no)):
        t.comment("1", f"/answer stop-1={no} --rev {rev}")
        comment_answers(store, t, "1", "owner")
        rec = store.load()
        assert rec is not None and rec.questions[0]["answer"] == want


def test_a_question_about_a_finding_does_not_hold_a_run_that_waits_for_its_machine() -> None:
    r = park(DISK)
    r.questions.append({"kind": "item", "status": "open"})
    assert not waits.holds(r)
    r.reason = "the build stopped"
    assert waits.holds(r)
