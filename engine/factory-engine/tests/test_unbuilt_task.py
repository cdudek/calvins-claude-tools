"""A task is accepted only for a change of its own: one that waits for a person parks the build
with its question, one the code already satisfies is shown to, and silence is neither."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.ports import Result, StepCall
from factory_engine.questions import (
    apply_answers,
    rebuild_never_built,
    record_answer,
    stop_question,
    take_default,
)
from factory_engine.record import RunRecord
from factory_engine.stepkit import native, receipts
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.store import GitRefStore
from factory_engine.tasks import SESSION, Out, Tasks, never_built, own_work
from tests.test_native import FakeAgent, call, env
from tests.test_tasks import M1, PLAN, SLUG, World, git

ASK = "Please run the test on the phone and send its result"
WAITS = {"status": "built", "waiting": [{"task": "T3", "question": ASK}]}


def commit(wt: Path, files: dict[str, str], *trailers: str) -> None:
    for name, text in files.items():
        (wt / name).parent.mkdir(parents=True, exist_ok=True)
        (wt / name).write_text(text)
    git(wt, "add", "-A")
    body = "\n".join(f"Factory-Task: {t}" for t in trailers)
    git(wt, "commit", "-qm", f"feat: work\n\n{body}")


def session(tmp_path: Path, **t3: Any) -> tuple[World, Path]:
    """A session of T1, T2 and T3 in which T1 and T2 were built, each in its own commit."""
    tasks = [*M1["tasks"][:2], {**M1["tasks"][2], "covers": ["req-3"], "needs": [], **t3}]
    w = World(tmp_path, milestones=[{**M1, "covers": ["req-1", "req-3"], "tasks": tasks}])
    assert w.t.target().ok
    wt = w.t.start(SESSION).path
    assert wt
    commit(wt, {"src/a.ts": "a2\n"}, "T1")
    commit(wt, {"src/b.ts": "b2\n"}, "T2")
    return w, wt


def outcomes(w: World) -> dict[str, str | None]:
    recs = ledger.read(w.main, SLUG)
    return {t: receipts.outcome(recs, "M1", t) for t in ("T1", "T2", "T3")}


# ---- finish ----


def test_a_task_that_waits_for_a_person_is_not_accepted_with_the_others(tmp_path: Path) -> None:
    w, _ = session(tmp_path)
    fin = w.t.finish_session(["T1", "T2", "T3"], WAITS)
    assert not fin.ok and fin.kind == "waiting" and fin.waiting == {"T3": ASK}
    assert outcomes(w) == {"T1": "accepted", "T2": "accepted", "T3": None}
    assert w.t.session_tasks() == ["T3"]  # the next pass builds it alone, on what is merged
    wt = w.t.start(SESSION).path
    assert wt and (wt / "src/a.ts").read_text() == "a2\n"
    commit(wt, {"src/c.ts": "c\n"}, "T3")
    assert w.t.finish_session(["T3"], {"status": "built"}).ok
    assert outcomes(w)["T3"] == "accepted"


def test_a_start_on_a_waiting_task_or_a_task_that_needs_it_is_not_accepted(tmp_path: Path) -> None:
    w, wt = session(tmp_path)
    commit(wt, {"src/c.ts": "half\n"}, "T3")
    fin = w.t.finish_session(["T1", "T2", "T3"], WAITS)  # it would merge with T1 and T2
    assert fin.kind == "refused" and "T3 cannot be finished yet" in fin.text
    assert set(outcomes(w).values()) == {None}
    git(wt, "-c", "user.name=t", "-c", "user.email=t@t", "revert", "--no-edit", "HEAD")
    assert w.t.finish_session(["T1", "T2", "T3"], WAITS).kind == "waiting"
    assert outcomes(w) == {"T1": "accepted", "T2": "accepted", "T3": None}
    (tmp_path / "two").mkdir()
    w, wt = session(tmp_path / "two", needs=["T2"])
    said = {"status": "built", "waiting": [{"task": "T2", "question": ASK}]}
    git(wt, "-c", "user.name=t", "-c", "user.email=t@t", "revert", "--no-edit", "HEAD")
    fin = w.t.finish_session(["T1", "T2", "T3"], said)
    assert fin.waiting == {"T2": ASK, "T3": "it needs T2"}
    assert outcomes(w) == {"T1": "accepted", "T2": None, "T3": None}


def test_a_task_with_no_change_and_no_word_about_it_goes_back_to_the_builder(
    tmp_path: Path,
) -> None:
    w, wt = session(tmp_path, check="true")
    fin = w.t.finish_session(["T1", "T2", "T3"], {"status": "built", "notes": "T3 not built"})
    assert fin.kind == "refused" and "T3 has no change of its own" in fin.text
    assert set(outcomes(w).values()) == {None}  # nothing merged: the same worktree goes on
    git(wt, "commit", "-q", "--allow-empty", "-m", "feat: x\n\nFactory-Task: T3")
    assert not w.t.finish_session(["T1", "T2", "T3"], {"status": "built"}).ok  # an empty commit


@pytest.mark.parametrize(
    ("check", "result", "passes"), [("true", "PASS", True), ("true", "INCONCLUSIVE", False),
                                    ("false", "PASS", False)])  # fmt: skip
def test_a_task_the_code_already_satisfies_passes_only_with_proof(
    tmp_path: Path, check: str, result: str, passes: bool
) -> None:
    w, _ = session(tmp_path, check=check)
    said = {"status": "built", "unchanged": [{"task": "T3", "why": "already so"}],
            "evidence": [{"req": "req-3", "command": "x", "observed": "y", "result": result}]}  # fmt: skip
    fin = w.t.finish_session(["T1", "T2", "T3"], said)
    assert fin.ok is passes, fin.text
    want = ("accepted", "accepted", "nochange") if passes else (None, None, None)
    assert tuple(outcomes(w).values()) == want


def test_an_unfinished_pass_keeps_the_worktree_and_its_commits(tmp_path: Path) -> None:
    w, wt = session(tmp_path)
    said = {"status": "blocked", "unchanged": [{"task": "T3", "why": "already so"}]}
    assert w.t.finish_session(["T1", "T2", "T3"], said).kind == "refused"
    assert (wt / "src/a.ts").read_text() == "a2\n"


def test_a_shared_file_is_a_tasks_own_change_only_by_its_trailer(tmp_path: Path) -> None:
    shared = {"files": ["src/"]}
    w, wt = session(tmp_path, **shared)
    git(wt, "reset", "-q", "--hard", "HEAD~1")
    commit(wt, {"src/a.ts": "a3\n"}, "T3")  # the newest commit, in a file T1 lists too
    base = git(wt, "merge-base", "HEAD", "main")
    tasks = w.plan["milestones"][0]["tasks"]
    ids = ["T1", "T2", "T3"]
    assert own_work(wt, base, "HEAD", ids, tasks) == {"T1", "T3"}
    assert own_work(wt, base, "HEAD~1", ids, tasks) == {"T1"}
    # the last task owed takes no credit for a change in a finished one's file
    git(wt, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--amend", "-m", "x")
    assert own_work(wt, "HEAD~1", "HEAD", ["T2"], tasks) == set()


def test_dropping_a_task_reverts_every_merge_of_the_session(tmp_path: Path) -> None:
    w, _ = session(tmp_path)
    assert w.t.finish_session(["T1", "T2", "T3"], WAITS).kind == "waiting"
    wt = w.t.start(SESSION).path
    assert wt
    commit(wt, {"src/c.ts": "c\n"}, "T3")
    assert w.t.finish_session(["T3"], {"status": "built"}).ok
    out = w.t.drop("T1")
    assert out.ok, out.text
    assert (w.ms / "src/a.ts").read_text() == "a\n" and not (w.ms / "src/c.ts").exists()
    gone = [r["T"] for r in ledger.read(w.main, SLUG) if r["t"] == "dropped"]
    assert gone == ["T1", "T2", "T3"]


def test_a_follow_up_that_only_corrects_evidence_does_not_take_waiting_back() -> None:
    later = {"status": "built", "evidence": []}
    assert native.still_said(WAITS, later) == {**later, "waiting": WAITS["waiting"]}
    assert native.still_said(WAITS, {**later, "waiting": []})["waiting"] == []  # type: ignore[index]
    assert native.still_said({"status": "built"}, later) is later


def test_a_session_or_a_task_that_only_waits_settles_nothing(tmp_path: Path) -> None:
    w = World(tmp_path)
    wt = w.t.start(SESSION).path if w.t.target().ok else None
    assert wt
    said: dict[str, Any] = {"status": "built", "waiting": [{"task": "T1", "question": ASK}]}
    fin = w.t.finish_session(["T1", "T2", "T3"], said)
    assert fin.kind == "refused" and "T2 has no change of its own" in fin.text
    fin = w.t.finish_session(["T1", "T2", "T3"], {**said, "unchanged": [{"task": "T2"}]})
    assert fin.waiting == {"T1": ASK, "T3": "it needs T1"}
    assert outcomes(w) == {"T1": None, "T2": "nochange", "T3": None}
    w.build("T1", {"src/a.ts": "half\n"})  # a task of its own builder, with a start on it
    fin = w.t.finish("T1", said)
    assert fin.kind == "waiting" and fin.waiting == {"T1": ASK} and outcomes(w)["T1"] is None
    kept = w.t.start("T1").path
    assert kept and (kept / "src/a.ts").read_text() == "half\n"  # its start is not lost


# ---- the build step and the owner's question ----


class Waiting(FakeAgent):
    def run(self, call: StepCall) -> Result:
        super().run(call)
        return Result(output=WAITS)


@pytest.mark.parametrize("one_session", [True, False])
def test_the_build_parks_with_the_question_and_starts_no_second_builder(
    tmp_path: Path, one_session: bool
) -> None:
    ms = {"id": "M1", "tasks": [{"id": "T1"}, {"id": "T3"}], "session": one_session}
    tasks, agent = FakeTasks(recs=[{"t": "accepted", "M": "M1", "T": "T1"}]), Waiting()
    for cmd in ("session_tasks", "runnable"):
        tasks.replies[cmd] = Out(True, "T3")
    for cmd in ("finish_session", "finish"):
        tasks.replies[cmd] = Out(False, "x", "waiting", waiting={"T3": ASK})
    res = native.build_tasks(call("x", milestone=ms), env(agent, tasks, tmp_path))
    assert res.output is not None and len(agent.calls) == 1
    assert res.output["status"] == "none" and res.output["reopenAt"] == "build"
    assert res.output["tasks"] == {"T1": "accepted", "T3": "open"}
    assert res.log.splitlines()[0] == f"waits for a person: T3: {ASK}"


@pytest.mark.defaults
def test_the_owner_is_asked_and_the_engine_never_answers_for_them() -> None:
    why = f"`milestones` -> parked: M1 park: `build` -> none: waits for a person: T3: {ASK}"
    rec = RunRecord(run_id="r", flow="change", status="park", current="milestones", reason=why)
    q = stop_question(rec, 1)
    rec.questions = [q]
    assert ASK in q["reason"] and not any(o["recommended"] for o in q["options"])
    assert [o["action"] for o in q["options"]] == ["retry", "accept-open", "park"]
    assert not take_default(rec, q)


# ---- a run an older engine left ----


def older(tmp_path: Path) -> World:
    """T3 built nothing and was accepted with the merge of T1 and T2; the release found out."""
    w, wt = session(tmp_path)
    built = git(wt, "rev-parse", "HEAD")
    git(w.ms, "merge", "-q", "--no-ff", "-m", "merge", built)
    merged = git(w.ms, "rev-parse", "HEAD")
    for t in ("T1", "T2", "T3"):
        ledger.add(w.main, SLUG, {"t": "accepted", "M": "M1", "T": t, "builder": built,
                                  "merged": merged})  # fmt: skip
    for req, result in (("req-1", "PASS"), ("req-3", "FAIL")):
        ledger.add(w.main, SLUG, {"t": "verify", "M": "M1", "req": req, "result": result})
    return w


def test_only_a_task_with_no_change_and_a_failing_requirement_was_never_built(
    tmp_path: Path,
) -> None:
    w = older(tmp_path)
    recs, ms = ledger.read(w.main, SLUG), w.plan["milestones"]
    assert never_built(w.main, recs, ms) == [("M1", "T3")]
    proved = [*recs, {"t": "verify", "M": "M1", "req": "req-3", "result": "PASS"}]
    assert never_built(w.main, proved, ms) == []
    waived = [*recs, {"t": "grant", "kind": "waive", "reqs": ["req-3"]}]
    assert never_built(w.main, waived, ms) == []  # the owner ships without it
    again = [
        *recs,
        {"t": "accepted", "M": "M1", "T": "T3", "builder": "f" * 40, "merged": "e" * 40},
    ]
    assert never_built(w.main, again, ms) == []  # built since, with a merge of its own
    broke = [*recs, {"t": "verify", "M": "M1", "req": "req-1", "result": "FAIL"}]
    assert never_built(w.main, broke, ms) == [("M1", "T3")]  # T1 has a change: a fix round's


def test_the_owners_retry_builds_it_before_the_release_goes_on(tmp_path: Path) -> None:
    w = older(tmp_path)
    store = GitRefStore(w.main, SLUG)
    store.init(RunRecord(run_id=SLUG, flow="change", status="park", current="release",
                         reason="`release` -> parked: `triage` -> park: x", plan=w.plan))  # fmt: skip
    assert rebuild_never_built(store) == []  # not before the owner answered

    def ask(r: RunRecord) -> None:
        r.questions.append(stop_question(r, 1))

    q = store.update(ask).questions[0]
    record_answer(store, "stop-1", next(o["key"] for o in q["options"] if o["action"] == "retry"),
                  q["digest"])  # fmt: skip
    apply_answers(store)
    assert rebuild_never_built(store) == ["T3"] and rebuild_never_built(store) == []
    rec = store.load()
    assert rec is not None and rec.data["release"]["output"]["reopenAt"] == "milestones"
    assert outcomes(w) == {"T1": "accepted", "T2": "accepted", "T3": None}
    assert Tasks(w.ms, w.plan, "M1").session_tasks() == ["T3"]


def test_a_rebuilt_milestone_without_an_integration_branch_lets_the_release_go_on(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    ms = [{**PLAN["milestones"][0]}]
    recs: list[dict[str, Any]] = [{"t": "accepted", "M": "M1", "T": t} for t in ("T1", "T2", "T3")]
    recs.append({"t": "reopen", "M": "M1", "T": "T3"})
    assert receipts.reopened(recs, ms) == ["M1"]  # open: the release waits for it
    recs.append({"t": "accepted", "M": "M1", "T": "T3"})
    assert receipts.reopened(recs, ms) == []  # no merge was ever recorded, so none is owed
    recs.insert(3, {"t": "merged", "kind": "milestone", "M": "M1"})
    assert receipts.reopened(recs, ms) == ["M1"]  # the merge it withdrew must be made again
