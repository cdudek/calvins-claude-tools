"""M6: questions on the issue, answer, resume, status, ui, watch. No network, no model."""

from __future__ import annotations

import copy
import json
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ui
from factory_engine.cli import main
from factory_engine.cli_owner import cmd_answer, cmd_resume, owner_hook
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import load_flow
from factory_engine.questions import (
    MAX_WORDS,
    AnswerError,
    comment_answers,
    record_answer,
    surfacer,
)
from factory_engine.record import RunRecord, engine_revision
from factory_engine.runs import find_run, line
from factory_engine.schema import StepDef
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker, TrackerConfig
from factory_engine.watch import watch
from tests.conftest import M1

PLAN: dict[str, Any] = {
    "securityRounds": 2,
    "gapRounds": 1,
    "milestone": {"risky": False, "guards": False, "ui": False},
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


@pytest.fixture
def tracker() -> FakeTracker:
    t = FakeTracker(author="owner")
    t.create("Saved searches", "body")  # issue "1"
    t.set_state("1", "running")
    return t


def with_evals(defs: dict[str, StepDef]) -> dict[str, StepDef]:
    out = copy.deepcopy(defs)
    out["gate-suites"].eval = "eval-suites"
    return out


def stopped_run(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef], *, by_comment: bool = False
) -> tuple[GitRefStore, Executor]:
    """A run that died inside its suites visit and stopped blocked, with its question posted."""
    store = GitRefStore(repo, "r1")
    ports = ScriptedPorts({})
    ex = Executor(
        load_flow(M1 / "flows" / "milestone.yaml"), with_evals(defs), store, ports.ports,
        run_id="r1", after_run=surfacer(store, tracker, comment_answers=by_comment),
    )  # fmt: skip
    ex.start(PLAN, {"id": "1"})

    def crash(r: RunRecord) -> None:
        r.current, r.visits["suites"], r.inflight = "suites", 1, "suites"
        r.status, r.reason = "blocked", "the machine went to sleep."

    store.update(crash)
    ex.run()  # blocked: nothing moves, the question is posted
    return store, ex


# ---- questions on the issue ----


def test_a_blocked_run_posts_one_question_with_ids_and_digest(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store, ex = stopped_run(repo, tracker, defs, by_comment=True)
    ex.run()  # a second stop does not ask again
    rec = store.load()
    assert rec is not None
    (q,) = rec.questions
    assert (q["id"], q["kind"], q["status"], q["posted"]) == ("stop-1", "stop", "open", True)
    assert len(q["text"].split()) <= MAX_WORDS and 2 <= len(q["options"]) <= 3
    assert [o["recommended"] for o in q["options"]] == [True, False]
    (c,) = tracker.comments("1")
    assert q["text"] in c.body and f"--rev {q['digest']}" in c.body
    assert "(recommended)" in c.body and "Reason:" in c.body and "Leads to:" in c.body
    assert f"/answer stop-1=<option> --rev {q['digest']}" in c.body
    assert tracker.get("1").state == "blocked"


def test_a_parked_run_recommends_a_retry_and_labels_the_issue(
    repo: Path, tracker: FakeTracker
) -> None:
    store = GitRefStore(repo, "r2")
    store.init(RunRecord(run_id="r2", flow="f", status="park", reason="no tasks", current="build"))
    store.update(lambda r: r.issue.update(id="1"))
    surfacer(store, tracker)(store.load())  # type: ignore[arg-type]
    (c,) = tracker.comments("1")
    assert "**a (recommended):** Take it up again" in c.body
    assert "/answer" not in c.body  # no comment answers without an owner-checked tracker
    assert tracker.get("1").state == "parked"


def test_a_park_after_a_refuted_fix_carries_the_diagnosis_and_recommends_parking(
    repo: Path, tracker: FakeTracker
) -> None:
    store = GitRefStore(repo, "r3")
    store.init(RunRecord(run_id="r3", flow="f", status="park", reason="`fix-bug` used its 2 visits",
                         current="fix-bug"))  # fmt: skip
    store.update(lambda r: r.issue.update(id="1"))
    store.update(lambda r: r.data.update({"fix-bug": {
        "log": "bug: the fix changed nothing; stopped.",
        "output": {"status": "exhausted", "commits": [], "refuted": [
            {"finding": "pnpm check:schema fails", "reason": "the script is broken on main. Not in my files."}
        ]},
    }}))  # fmt: skip
    surfacer(store, tracker)(store.load())  # type: ignore[arg-type]
    (c,) = tracker.comments("1")
    assert (
        "pnpm check:schema fails" in c.body
        and "the script is broken on main; Not in my files" in c.body
    )
    assert "**a (recommended):** Keep it parked. Reason: a retry would repeat" in c.body
    assert "(recommended):** Take it up again" not in c.body


def test_an_open_item_asks_too_but_not_on_a_finished_run(repo: Path, tracker: FakeTracker) -> None:
    store = GitRefStore(repo, "r3")
    store.init(RunRecord(run_id="r3", flow="f", status="running", issue={"id": "1"}))
    store.update(lambda r: r.items.append({"id": "item-1", "step": "security", "reason": "cap"}))
    rec = surfacer(store, tracker)(store.load())  # type: ignore[arg-type]
    (q,) = rec.questions
    assert q["id"] == "item-1" and q["kind"] == "item" and q["posted"]
    assert tracker.get("1").state == "running"  # an item does not label the issue
    store.update(lambda r: setattr(r, "status", "done"))
    store.update(lambda r: r.items.append({"id": "item-2", "step": "ux", "reason": "cap"}))
    # "block the run" would do nothing on a finished run: no question is asked for it
    assert [x["id"] for x in surfacer(store, tracker)(store.load()).questions] == ["item-1"]  # type: ignore[arg-type]


def test_a_new_stop_supersedes_the_open_question_and_its_digest_is_refused(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store, _ = stopped_run(repo, tracker, defs)
    first = store.load()
    assert first is not None
    old = first.questions[0]["digest"]
    store.update(lambda r: setattr(r, "status", "running"))  # resumed without an answer ...

    def stop_at_gate(r: RunRecord) -> None:  # ... and stopped somewhere else
        r.status, r.current, r.reason = "blocked", "gate", "the gate failed."

    store.update(stop_at_gate)
    rec = surfacer(store, tracker)(store.load())  # type: ignore[arg-type]
    assert [(q["id"], q["status"]) for q in rec.questions] == [
        ("stop-1", "superseded"), ("stop-2", "open")
    ]  # fmt: skip
    assert len(tracker.comments("1")) == 2
    with pytest.raises(AnswerError, match=r"no longer asked.*`stop-2` \"Run gate again\?\""):
        record_answer(store, "stop-1", "a", old)
    # the same stop twice is not a new question
    assert len(surfacer(store, tracker)(store.load()).questions) == 2  # type: ignore[arg-type]


def test_the_owner_hook_posts_for_any_executor_and_is_silent_without_an_issue(
    repo: Path, tracker: FakeTracker
) -> None:
    store = GitRefStore(repo, "r4")
    store.init(RunRecord(run_id="r4", flow="f", status="blocked", reason="x", current="build"))
    hook = owner_hook(repo, store, tracker, TrackerConfig(type="github", owner="owner"))
    assert hook(store.load()).questions == []  # type: ignore[arg-type]  # no issue, nothing to ask
    store.update(lambda r: r.issue.update(id="1"))
    rec = hook(store.load())  # type: ignore[arg-type]
    assert rec.questions[0]["posted"] and "/answer stop-1=" in tracker.comments("1")[0].body
    assert tracker.get("1").state == "blocked"
    other = GitRefStore(repo, "r5")
    other.init(RunRecord(run_id="r5", flow="f", status="blocked", issue={"id": "1"}))
    owner_hook(repo, other, tracker, TrackerConfig(type="beans", owner="owner"))(other.load())  # type: ignore[arg-type]
    assert "/answer stop-1=" not in tracker.comments("1")[-1].body  # beans: the CLI only


# ---- answer ----


def test_answer_refuses_a_stale_digest_and_names_the_question(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    stopped_run(repo, tracker, defs)
    assert cmd_answer(repo, "1", "stop-1=a", "deadbeef0000") == 1
    err = capsys.readouterr().err
    assert "changed since your digest deadbeef0000" in err and "Run suites again?" in err
    assert find_run(repo, "1")[1].questions[0]["status"] == "open"


def test_answer_refuses_an_unknown_option_and_records_a_good_one(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store, _ = stopped_run(repo, tracker, defs)
    rec = store.load()
    assert rec is not None
    rev = rec.questions[0]["digest"]
    with pytest.raises(AnswerError, match="no option `z`"):
        record_answer(store, "stop-1", "z", rev)
    assert cmd_answer(repo, "1", "stop-1=a", rev) == 0
    with pytest.raises(AnswerError, match="already answered with `a`"):
        record_answer(store, "stop-1", "b", rev)


def test_the_first_answer_wins_a_race(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store, _ = stopped_run(repo, tracker, defs)
    rec = store.load()
    assert rec is not None
    rev = rec.questions[0]["digest"]
    barrier, results = threading.Barrier(2), {}

    def answer(key: str) -> None:
        mine = GitRefStore(repo, "r1")  # its own store: two writers on one ref
        barrier.wait()
        try:
            record_answer(mine, "stop-1", key, rev)
            results[key] = "won"
        except AnswerError:
            results[key] = "lost"

    threads = [threading.Thread(target=answer, args=(k,)) for k in "ab"]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results.values()) == ["lost", "won"]
    winner = next(k for k, v in results.items() if v == "won")
    final = store.load()
    assert final is not None and final.questions[0]["answer"] == winner


def test_comment_answers_count_only_from_the_configured_owner(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store, _ = stopped_run(repo, tracker, defs, by_comment=True)
    rec = store.load()
    assert rec is not None
    cmd = f"/answer stop-1=b --rev {rec.questions[0]['digest']}"
    tracker._author = "mallory"
    tracker.comment("1", cmd)
    assert comment_answers(store, tracker, "1", "owner") == ([], [])
    assert comment_answers(store, tracker, "1", None) == ([], [])
    tracker._author = "owner"
    tracker.comment("1", cmd.replace("=b", "=a"))
    tracker.comment("1", f"/answer stop-1=b --rev {rec.questions[0]['digest']}")
    done, refused = comment_answers(store, tracker, "1", "owner")
    assert done == ["stop-1=a"] and refused == []  # the first valid one wins, the later is dropped
    final = store.load()
    assert final is not None and final.questions[0]["answer"] == "a"


@pytest.mark.parametrize("kind", ["beans", "beads"])
def test_beans_and_beads_take_no_answer_from_comments(
    kind: str, repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store, _ = stopped_run(repo, tracker, defs)
    rec = store.load()
    assert rec is not None
    tracker.comment("1", f"/answer stop-1=b --rev {rec.questions[0]['digest']}")  # by the owner
    # `b` parks: had the comment counted, resume would stop. It runs the step's check instead.
    ports = ScriptedPorts({"gate": ["passed"], "verify": ["passed"], "ship": ["local"]})
    ports.current["suites"] = {"outcome": "passed"}
    code = cmd_resume(
        repo, "1", defs=with_evals(defs), tracker=tracker,
        cfg=TrackerConfig(type=kind, owner="owner"), ports=ports.ports,
        flow=load_flow(M1 / "flows" / "milestone.yaml"),
    )  # fmt: skip
    after = store.load()
    assert code == 0 and after is not None and after.status == "done"
    assert after.questions[0]["status"] != "answered"  # the comment was not an answer


# ---- resume ----


def test_resume_applies_the_answer_and_skips_the_agent_when_the_eval_passes(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store, _ = stopped_run(repo, tracker, defs, by_comment=True)
    rec = store.load()
    assert rec is not None
    tracker.comment("1", f"/answer stop-1=a --rev {rec.questions[0]['digest']}")  # owner's comment
    ports = ScriptedPorts({"gate": ["passed"], "verify": ["passed"], "ship": ["local"]})
    ports.current["suites"] = {"outcome": "passed"}  # the eval sees the repaired repo as green
    code = cmd_resume(
        repo, "1", defs=with_evals(defs), tracker=tracker,
        cfg=TrackerConfig(type="github", owner="owner"), ports=ports.ports,
        flow=load_flow(M1 / "flows" / "milestone.yaml"),
    )  # fmt: skip
    final = store.load()
    assert code == 0 and final is not None and final.status == "done"
    assert not [c for c in ports.calls if c.step == "suites" and c.phase == "run"]
    assert final.questions[0]["status"] == "answered" and final.questions[0]["applied"]
    assert final.visits["suites"] == 1
    assert tracker.get("1").state == "done"  # a finished run no longer says `factory:running`


def test_a_parked_answer_keeps_resume_from_running_anything(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    store, _ = stopped_run(repo, tracker, defs)
    rec = store.load()
    assert rec is not None
    record_answer(store, "stop-1", "b", rec.questions[0]["digest"])
    ports = ScriptedPorts({})
    code = cmd_resume(
        repo, "1", defs=with_evals(defs), tracker=tracker, cfg=TrackerConfig(),
        ports=ports.ports, flow=load_flow(M1 / "flows" / "milestone.yaml"),
    )  # fmt: skip
    assert code == 1 and ports.calls == []
    assert "parked by the owner" in capsys.readouterr().out


def parked_on_old_engine(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef], was: str
) -> GitRefStore:
    store, _ = stopped_run(repo, tracker, defs)
    store.update(lambda r: setattr(r, "status", "park"))
    log = repo / ".factory/runs/r1/events.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"type": "run.end", "outcome": "park", "engine": was}) + "\n")
    return store


def test_a_park_on_an_older_engine_is_taken_up_again_without_an_answer(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    store = parked_on_old_engine(repo, tracker, defs, "0.0.1")
    ports = ScriptedPorts({"gate": ["passed"], "verify": ["passed"], "ship": ["local"]})
    ports.current["suites"] = {"outcome": "passed"}
    code = cmd_resume(
        repo, "1", defs=with_evals(defs), tracker=tracker, cfg=TrackerConfig(),
        ports=ports.ports, flow=load_flow(M1 / "flows" / "milestone.yaml"),
    )  # fmt: skip
    final = store.load()
    assert code == 0 and final is not None and final.status == "done"
    assert final.questions[0]["answer"] == "a"
    assert "engine 0.0.1 -> " in capsys.readouterr().out


def test_a_park_on_the_same_engine_still_waits_for_the_owner(
    repo: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    store = parked_on_old_engine(repo, tracker, defs, engine_revision())
    ports = ScriptedPorts({})
    code = cmd_resume(
        repo, "1", defs=with_evals(defs), tracker=tracker, cfg=TrackerConfig(),
        ports=ports.ports, flow=load_flow(M1 / "flows" / "milestone.yaml"),
    )  # fmt: skip
    final = store.load()
    assert code == 1 and ports.calls == [] and final is not None and final.status == "park"


# ---- status ----


def seed(repo: Path) -> None:
    ask = {"id": "stop-1", "text": "Run suites again?", "digest": "abc123", "status": "open",
           "options": [], "at": 1000.0}  # fmt: skip
    GitRefStore(repo, "rel").init(
        RunRecord(
            run_id="rel",
            flow="release",
            status="blocked",
            current="suites",
            started=100.0,
            visits={"suites": 2},
            questions=[ask],
            issue={"id": "7"},
        )  # fmt: skip
    )
    GitRefStore(repo, "rel/m1").init(
        RunRecord(
            run_id="rel/m1",
            flow="milestone",
            current="verify",
            started=1000.0,
            visits={"verify": 1},
        )  # fmt: skip
    )
    GitRefStore(repo, "old").init(RunRecord(run_id="old", flow="milestone", status="done"))


def test_status_lines_and_the_ask_marker(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seed(repo)
    name = repo.resolve().name
    runs = [(i, GitRefStore(repo, i).load()) for i in ("rel", "rel/m1", "old")]
    now = 1000.0 + 14 * 60
    assert line(name, "rel", runs[0][1], now) == f"{name} · suites #2 · ❗ Run suites again · 14m"  # type: ignore[arg-type]
    assert line(name, "rel/m1", runs[1][1], now) == f"{name} m1 · verify #1 · 14m"  # type: ignore[arg-type]
    assert line(name, "old", runs[2][1], now) == f"{name} · done"  # type: ignore[arg-type]
    assert main(["status", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 3 and out[1].startswith(f"{name} · suites #2 · ❗")
    assert main(["status", "7", "--repo", str(repo)]) == 0
    assert capsys.readouterr().out.count("\n") == 1


def test_status_json_has_band_board_and_stats(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(repo)
    events = repo / ".factory" / "runs" / "rel"
    events.mkdir(parents=True)
    (events / "events.jsonl").write_text(
        json.dumps({"step": "suites", "visit": 1, "start": 1.0, "end": 4.0, "outcome": "failed",
                    "cost": 0.5, "tokens": 10}) + "\n"
    )  # fmt: skip
    assert main(["status", "--json", "--repo", str(repo)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert len(doc["band"]) == 2  # the finished run is not in the band
    assert [c["run"] for c in doc["board"]["needsYou"]] == ["rel"]
    assert doc["board"]["needsYou"][0]["question"]["digest"] == "abc123"
    assert doc["board"]["done"][0]["run"] == "old"
    assert doc["stats"]["runs"] == 3 and doc["stats"]["cost"] == 0.5
    assert doc["stats"]["byStatus"] == {"blocked": 1, "done": 1, "running": 1}
    assert doc["stats"]["seconds"] == 3.0 and doc["stats"]["questionsOpen"] == 1


# ---- ui ----


def test_ui_escapes_every_run_string_and_links_only_public_logs(repo: Path) -> None:
    evil = "<script>alert(1)</script>"
    rec = RunRecord(run_id="u1", flow=evil, status="blocked", reason=evil)
    runs = repo / ".factory" / "runs" / "u1"
    (runs / "logs").mkdir(parents=True)
    (runs / "private-logs").mkdir()
    (runs / "logs" / "build-v1-i1-run.log").write_text("hello " + evil)
    (runs / "private-logs" / "verify-v1-i1-run.log").write_text("holdout text")
    events = [
        {"step": "build", "visit": 1, "start": 10.0, "end": 12.5, "outcome": "done",
         "model": evil, "cost": 0.0123, "note": evil},
        {"step": "verify", "visit": 1, "start": 13.0, "end": 20.0, "outcome": evil},
    ]  # fmt: skip
    (runs / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    page = ui.write(repo, "u1", rec).read_text()
    assert "<script" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert 'href="logs/build-v1-i1-run.log"' in page
    assert "verify-v1-i1" not in page and "private log" in page
    assert "$0.0123" in page and "2.5s" in page and "src=" not in page and "http" not in page

    server = ui.serve(runs, 0)
    ui.serve_in_thread(server)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert b"Run timeline" in urllib.request.urlopen(base + "/").read()
        assert b"hello" in urllib.request.urlopen(base + "/logs/build-v1-i1-run.log").read()
        for bad in ("/private-logs/verify-v1-i1-run.log", "/logs/../events.jsonl", "/run.json"):
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(base + bad)
            assert err.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


# ---- watch ----


def test_watch_runs_ready_issues_one_at_a_time_and_exits(tmp_path: Path) -> None:
    t = FakeTracker()
    for title in ("one", "two", "three"):
        t.create(title, "")
    t.set_state("1", "ready")
    t.set_state("2", "ready")
    t.set_state("3", "running")  # not ready
    ran: list[str] = []

    def run_issue(issue: str) -> None:
        ran.append(issue)
        t.set_state(issue, "running")

    assert watch(t, run_issue, lock=tmp_path / "heavy.lock") == ["1", "2"]
    assert ran == ["1", "2"]


def test_watch_does_not_pick_the_same_issue_twice_and_follow_waits(tmp_path: Path) -> None:
    t = FakeTracker()
    t.create("stuck", "")
    t.set_state("1", "ready")
    ran: list[str] = []
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        raise KeyboardInterrupt  # the owner stops the follower

    with pytest.raises(KeyboardInterrupt):
        watch(t, ran.append, follow=True, interval=5, sleep=sleep, lock=tmp_path / "h.lock")
    assert ran == ["1"] and slept == [5]  # the run left the label alone: not picked again
