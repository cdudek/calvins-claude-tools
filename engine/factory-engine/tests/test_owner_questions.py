"""Owner questions: real options per cause, the actions they lead to, GitHub mirror and listening."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine.questions import (
    apply_answers,
    record_answer,
    stop_question,
    surfacer,
)
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def parked(**kw: Any) -> RunRecord:
    return RunRecord(run_id="r", flow="change", status="park", reason="M1 stopped", **kw)


# ---- real options per cause ----


def test_a_park_at_the_milestones_offers_to_accept_the_open_item() -> None:
    q = stop_question(parked(current="milestones"), 1)
    assert [o["action"] for o in q["options"]] == ["retry", "accept-open", "park"]
    assert [o["key"] for o in q["options"]] == ["a", "b", "c"]
    assert sum(o["recommended"] for o in q["options"]) == 1
    assert all(o["leads"] for o in q["options"])


def test_a_park_elsewhere_keeps_retry_or_park() -> None:
    q = stop_question(parked(current="build"), 1)
    assert [o["action"] for o in q["options"]] == ["retry", "park"]


def test_undetailed_milestones_with_a_finished_one_offer_shipping_what_is_done() -> None:
    plan = {"milestones": [{"id": "M1", "tasks": {"t": 1}}, {"id": "M2"}]}
    rec = parked(current="milestones", plan=plan)
    rec.reason = "M2 without tasks: the detailed milestones are done"
    assert [o["action"] for o in stop_question(rec, 1)["options"]] == ["park", "park"]
    rec.data["milestones"] = {"output": {"runs": {"M1": "done"}}}
    assert [o["action"] for o in stop_question(rec, 1)["options"]] == ["park", "park", "ship-done"]


# ---- the new actions have real effects ----


def milestone_parent(repo: Path, action_key: str) -> tuple[GitRefStore, GitRefStore]:
    parent = GitRefStore(repo, "r")
    parent.init(parked(current="milestones"))
    parent.update(lambda r: r.questions.append(stop_question(r, 1)))
    child = GitRefStore(repo, "r/M1")
    child.init(RunRecord(run_id="r/M1", flow="milestone", status="park", reason="suites fail"))
    q = parent.load().questions[0]  # type: ignore[union-attr]
    record_answer(parent, "stop-1", action_key, q["digest"])
    return parent, child


def test_accept_open_closes_the_stopped_milestone_as_an_open_item_and_goes_on(repo: Path) -> None:
    parent, child = milestone_parent(repo, "b")
    rec = apply_answers(parent)
    assert rec.status == "running" and rec.reason == "" and rec.recent == []
    done = child.load()
    assert done is not None and done.status == "done"
    assert done.items[0]["reason"] == "accepted as an open item by the owner: suites fail"


def test_a_retry_leaves_the_stopped_milestone_alone(repo: Path) -> None:
    parent, child = milestone_parent(repo, "a")
    apply_answers(parent)
    assert child.load().status == "park"  # type: ignore[union-attr]


def test_ship_done_lets_the_milestones_step_release_what_finished(repo: Path) -> None:
    store = GitRefStore(repo, "r")
    rec = parked(current="milestones", plan={"milestones": [{"id": "M1", "tasks": {"t": 1}}]})
    rec.reason = "M2 without tasks: x"
    rec.plan["milestones"].append({"id": "M2"})
    rec.data["milestones"] = {"output": {"runs": {"M1": "done"}}}
    store.init(rec)
    store.update(lambda r: r.questions.append(stop_question(r, 1)))
    q = store.load().questions[0]  # type: ignore[union-attr]
    record_answer(store, "stop-1", "c", q["digest"])
    after = apply_answers(store)
    assert after.status == "running" and after.plan["shipDone"] is True


def test_the_surfaced_question_lists_every_option_with_what_it_leads_to(repo: Path) -> None:
    t = FakeTracker()
    t.create("run", "b")
    store = GitRefStore(repo, "r")
    store.init(parked(current="milestones"))
    store.update(lambda r: r.issue.update(id="1"))
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    (c,) = t.comments("1")
    assert c.body.count("Leads to:") == 3 and "Accept it as an open item" in c.body


def test_run_flow_ships_the_finished_milestones_when_the_owner_chose_ship_done(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit import native
    from factory_engine.stepkit.fake import FakeTasks
    from tests.test_native import FakeAgent, call, env

    ms = [{"id": "M1", "tasks": [{"id": "T1"}]}, {"id": "M2"}]

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        return RunRecord(run_id=key, flow=flow, status="done")

    for ship, outcome in ((False, "parked"), (True, "partial")):
        e = env(FakeAgent(), FakeTasks(), tmp_path, subflow=sub,
                plan={"milestones": ms, "shipDone": ship})  # fmt: skip
        assert native.run_flow(call("run_flow", flow="milestone"), e).outcome == outcome


# ---- the tracker mirror ----


def asked(repo: Path, *, separate: bool = True) -> tuple[GitRefStore, FakeTracker]:
    t = FakeTracker(author="owner")
    t.create("run", "b")
    t.separate_questions = separate
    store = GitRefStore(repo, "r")
    store.init(parked(current="build"))
    store.update(lambda r: r.issue.update(id="1"))
    store.update(lambda r: r.plan.update(change={"slug": "chg"}))
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    return store, t


def test_a_question_becomes_an_issue_with_a_hidden_marker_and_is_stored_on_the_question(
    repo: Path,
) -> None:
    store, t = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert q["issue"] == "2" and q["posted"]
    (title, body) = t.asks[0]
    assert title == q["text"]
    assert body.startswith(f"<!-- factory:question run=r id=stop-1 rev={q['digest']} -->")
    assert "**Recommendation:** a, because" in body and "Reply with" in body
    assert t.comments("1") == []  # the run issue keeps only the status


def test_the_option_the_run_recommends_is_listed_first(repo: Path) -> None:
    rec = parked(current="fix-bug", data={"fix-bug": {"output": {"commits": [], "refuted": [
        {"finding": "x fails", "reason": "not in my files"}]}}})  # fmt: skip
    opts = stop_question(rec, 1)["options"]
    assert [o["action"] for o in opts] == ["park", "retry"] and opts[0]["recommended"]
    assert [o["key"] for o in opts] == ["a", "b"]


def test_an_answer_is_mirrored_and_the_question_issue_closed(repo: Path) -> None:
    from factory_engine.cli_owner import cmd_answer

    store, t = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert cmd_answer(repo, "1", "stop-1=a", q["digest"], t) == 0
    assert t.get("2").closed
    assert [c.body for c in t.comments("2")] == ["Decided: Take it up again (by owner)"]
    done = store.load().questions[0]  # type: ignore[union-attr]
    assert done["by"] == "owner" and done["mirrored"]
    from factory_engine import ledger

    (rec,) = [r for r in ledger.read(repo, "chg") if r["t"] == "answer"]
    assert (rec["q"], rec["key"], rec["by"]) == ("stop-1", "a", "owner")


def test_a_failed_mirror_is_retried_at_the_next_surface(repo: Path) -> None:
    from factory_engine.questions import after_answer
    from factory_engine.trackers import TrackerError

    store, t = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    record_answer(store, "stop-1", "a", q["digest"])
    real = t.decided

    def down(*a: str) -> None:
        raise TrackerError("down")

    t.decided = down  # type: ignore[method-assign]
    after_answer(store, t)
    assert not store.load().questions[0].get("mirrored")  # type: ignore[union-attr]
    t.decided = real  # type: ignore[method-assign]
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    assert store.load().questions[0]["mirrored"] and t.get("2").closed  # type: ignore[union-attr]


def test_a_late_different_answer_gets_one_already_decided_reply(repo: Path) -> None:
    from factory_engine.questions import after_answer, comment_answers

    store, t = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    t.comment("1", f"/answer stop-1=a --rev {q['digest']}")
    assert comment_answers(store, t, "1", "owner")[0] == ["stop-1=a"]
    after_answer(store, t)
    t.comment("1", f"/answer stop-1=b --rev {q['digest']}")
    for _ in range(3):  # read again at every resume: the reply is sent once
        comment_answers(store, t, "1", "owner")
    replies = [c.body for c in t.comments("2") if c.body.startswith("Already decided")]
    assert len(replies) == 1 and "(by owner)" in replies[0]


def test_a_default_decision_is_no_human_intervention(repo: Path) -> None:
    from factory_engine.metrics import _answers

    store, _ = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    record_answer(store, "stop-1", "a", q["digest"], by="default")
    assert _answers([("r", store.load())]) == []  # type: ignore[list-item]
    store2 = GitRefStore(repo, "r2")
    store2.init(parked(current="build"))
    store2.update(lambda r: r.questions.append(stop_question(r, 1)))
    record_answer(store2, "stop-1", "a", store2.load().questions[0]["digest"])  # type: ignore[union-attr]
    assert len(_answers([("r2", store2.load())])) == 1  # type: ignore[list-item]


def test_the_status_comment_is_written_once_per_change(repo: Path) -> None:
    store, t = asked(repo)
    text = t.statuses["1"]
    assert "**State:** park" in text and "**Asks you:**" in text and "(#2)" in text
    t.statuses.clear()
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    assert t.statuses == {}  # nothing changed: no second write
