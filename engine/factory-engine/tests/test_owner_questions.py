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
    assert title.endswith(f"[R1-Q1] - {q['text']}")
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


def test_an_answer_takes_effect_only_once_the_ledger_holds_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine import ledger
    from factory_engine.questions import comment_answers

    store, t = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    real = ledger._write

    def full(*a: Any) -> bool:
        raise OSError("No space left on device")

    monkeypatch.setattr(ledger, "_write", full)
    t.comment("2", "a")
    # the watcher hears it, says it was recorded, and so starts the resume
    assert comment_answers(store, t, "1", "owner")[0] == ["stop-1=a"]
    with pytest.raises(OSError, match="No space"):
        apply_answers(store)
    now = store.load()
    assert now and now.status == "park" and not now.questions[0]["applied"]
    monkeypatch.setattr(ledger, "_write", real)
    assert apply_answers(store).status == "running"
    rows = [r for r in ledger.read(repo, "chg") if r["t"] == "answer"]
    assert [(r["q"], r["key"], r["by"]) for r in rows] == [("stop-1", "a", "owner")]
    # stopped between the ledger's write and the mark on the question: written once all the same
    store.update(lambda r: r.questions[0].update(recorded=False))
    apply_answers(store)
    assert len([r for r in ledger.read(repo, "chg") if r["t"] == "answer"]) == 1
    assert q["id"] == "stop-1"


def test_an_answer_the_ledger_lacks_decides_nothing_anywhere(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine import ledger, questions
    from factory_engine.stepkit.risk import approved_tier

    store, _ = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    record_answer(store, q["id"], "a", q["digest"])
    now = store.load()
    assert now and questions.unwritten(now.questions[0])
    # what a running release reads: an accepted item, an accepted tier
    item = {"id": "item-1", "kind": "item", "status": "answered", "answer": "a",
            "recorded": False, "options": [{"key": "a", "action": "accept"}]}  # fmt: skip
    now.questions, now.items = [item], [{"id": "item-1", "kind": "tier-approval", "tier": "high"}]
    assert questions.accepted_ids(now) == set() and approved_tier(now) == ""
    item["recorded"] = True
    assert questions.accepted_ids(now) == {"item-1"} and approved_tier(now) == "high"

    # the owner chose again while the first choice was being written: the second is not marked
    real = ledger.append

    def slow(*a: Any) -> Any:
        done = real(*a)
        store.update(lambda r: r.questions[0].update(answer="b"))
        return done

    monkeypatch.setattr(ledger, "append", slow)
    questions.note_answers(store)
    assert questions.unwritten(store.load().questions[0])  # type: ignore[union-attr]
    monkeypatch.setattr(ledger, "append", real)
    questions.note_answers(store)
    assert [r["key"] for r in ledger.read(repo, "chg") if r["t"] == "answer"] == ["a", "b"]


def test_an_older_engines_ledger_row_is_not_written_twice(repo: Path) -> None:
    from factory_engine import ledger, questions

    store, _ = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    record_answer(store, q["id"], "a", q["digest"])
    act = next(o["action"] for o in q["options"] if o["key"] == "a")
    run = store.load().run_id  # type: ignore[union-attr]
    ledger.add(repo, "chg", {"t": "answer", "run": run, "q": q["id"], "key": "a", "by": "owner",
                             "act": act, "members": list(q.get("members") or [])})  # fmt: skip
    questions.note_answers(store)
    assert len([r for r in ledger.read(repo, "chg") if r["t"] == "answer"]) == 1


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
    assert "**Now:** Waiting for you: 1 question (#2)" in text
    assert "<details><summary>Raw state</summary>" in text and "- State: park" in text
    t.statuses.clear()
    surfacer(store, t)(store.load())  # type: ignore[arg-type]
    assert t.statuses == {}  # nothing changed: no second write


# ---- factory questions ----


def test_questions_json_has_the_pinned_shape_and_lists_open_questions_only(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from factory_engine.cli import main

    store, _ = asked(repo)
    GitRefStore(repo, "done").init(RunRecord(run_id="done", flow="f", status="done"))
    assert main(["questions", "--json", "--repo", str(repo)]) == 0
    (row,) = json.loads(capsys.readouterr().out)
    q = store.load().questions[0]  # type: ignore[union-attr]
    assert set(row) == {"repo", "run", "issue", "questionIssue", "id", "digest", "text", "reason",
                        "step", "milestone", "options", "defaulted", "url"}  # fmt: skip
    assert (row["run"], row["issue"], row["questionIssue"], row["id"], row["digest"]) == (
        "r", "1", "2", "stop-1", q["digest"])  # fmt: skip
    assert row["repo"] == str(repo.resolve()) and row["defaulted"] is None
    assert set(row["options"][0]) == {"key", "label", "leads", "recommended", "why"}
    record_answer(store, "stop-1", "a", q["digest"])
    assert main(["questions", "--json", "--repo", str(repo)]) == 0
    assert json.loads(capsys.readouterr().out) == []  # answered by the owner: no longer waiting


def test_a_defaulted_question_is_listed_with_the_option_the_engine_took(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from factory_engine.cli import main

    store, _ = asked(repo)
    q = store.load().questions[0]  # type: ignore[union-attr]
    record_answer(store, "stop-1", "a", q["digest"], by="default")
    main(["questions", "--json", "--repo", str(repo)])
    (row,) = json.loads(capsys.readouterr().out)
    assert row["defaulted"] == {"key": "a", "by": "default"}


def test_all_reads_every_registered_repo_and_the_registry_has_no_duplicates(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from factory_engine import repos
    from factory_engine.cli import main

    asked(repo)
    other = tmp_path_factory.mktemp("other")
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    for r in (repo, other, repo):
        repos.add(r)
    assert repos.read() == [repo.resolve(), other.resolve()]
    main(["questions", "--all", "--json", "--repo", str(other)])
    assert [r["repo"] for r in json.loads(capsys.readouterr().out)] == [str(repo.resolve())]
    main(["questions", "--all", "--repo", str(other)])  # the text form is a block per question
    text = capsys.readouterr().out
    assert "stop-1:" in text and "Leads to:" in text and "factory answer 1 stop-1=<option>" in text


def test_factory_go_registers_the_repo(repo: Path) -> None:
    from factory_engine import cli_go, repos

    cli_go.go(repo, "changes/none", tracker=FakeTracker(), defs={})  # fails fast, still registered
    assert repos.read() == [repo.resolve()]


def test_factory_run_registers_the_repo(repo: Path) -> None:
    from factory_engine import repos
    from factory_engine.cli_owner import cmd_run_issue
    from factory_engine.trackers import TrackerConfig

    GitRefStore(repo, "r").init(RunRecord(run_id="r", flow="f", status="done"))
    cmd_run_issue(repo, "r", defs={}, tracker=None, cfg=TrackerConfig())
    assert repos.read() == [repo.resolve()]
