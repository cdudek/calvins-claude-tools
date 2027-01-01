"""A fix round the engine was stopped in never counts as done with an earlier round's answer: it is
taken up again on its own branch, so its commits go through the normal integrity check and merge."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.context import RunContext
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.schema import StepDef
from factory_engine.stepkit import native
from factory_engine.stepkit.kit import RealShell
from factory_engine.stepkit.native import NativeEnv
from factory_engine.store import MemoryStore
from tests.test_executor import custom
from tests.test_native import FakeAgent, call
from tests.test_tasks import M1, SLUG, World, git

GAP1, GAP2 = "M1-gap1", "M1-gap2"


# ---- the executor: a visit that never ended has no answer ----


def fix_flow(cap: int | None = None) -> tuple[Any, dict[str, StepDef]]:
    fix: dict[str, Any] = {"id": "fix", "uses": "fix", "agent": "b",
                           "next": {"done": "check", "exhausted": "park"}}  # fmt: skip
    if cap:
        fix |= {"maxVisits": cap, "onExhausted": "park"}
    return custom(
        {"check": {"outcomes": ["passed", "failed"]},
         "fix": {"outcomes": ["done", "exhausted"], "run": ("prompt", "f.md"), "eval": "e"}},
        [{"id": "check", "uses": "check", "next": {"passed": "done", "failed": "fix"}}, fix],
    )  # fmt: skip


def stopped_in_round_two(ports: ScriptedPorts, status: str, cap: int | None = None) -> Any:
    flow, defs = fix_flow(cap)
    store = MemoryStore()
    ex = Executor(flow, defs, store, ports.ports)
    ex.start({})

    def cut(r: RunRecord) -> None:
        r.status, r.reason = status, "" if status == "running" else "changed at GO"
        r.current, r.inflight = "fix", "fix"
        r.visits.update(check=2, fix=2)
        r.outcomes.update(check="failed", fix="done")  # round 1's
        r.data["fix"] = {"output": {"status": "done"}, "log": "round 1", "commits": []}

    store.update(cut)
    return ex


@pytest.mark.parametrize("status", ["running", "blocked"])
def test_an_interrupted_visit_is_never_judged_by_the_answer_before_it(status: str) -> None:
    ports = ScriptedPorts({"fix": ["done"], "check": ["passed"]})
    ports.current["fix"] = {"outcome": "done"}  # what the eval says of round 1
    rec = stopped_in_round_two(ports, status).run(resume=True)
    assert [c.step for c in ports.agent_calls()] == ["fix", "check"]  # a builder ran, no check before it
    assert rec.status == "done" and rec.outcomes["fix"] == "done"


def test_an_interrupted_last_round_is_not_spent(status: str = "running") -> None:
    ports = ScriptedPorts({"fix": ["done"], "check": ["passed"]})
    rec = stopped_in_round_two(ports, status, cap=2).run(resume=True)
    assert rec.status == "done" and [c.step for c in ports.agent_calls()] == ["fix", "check"]


def test_a_full_disk_before_the_next_round_never_replays_the_last_one() -> None:
    ports = ScriptedPorts({"check": ["failed", "failed", "passed"], "fix": ["done", "done"]})
    ports.current["fix"] = {"outcome": "done"}
    flow, defs = fix_flow()
    ex = Executor(flow, defs, MemoryStore(), ports.ports)
    ex.start({})
    real, seen = ex._disk, []

    def disk(rec: RunRecord) -> RunRecord:
        seen.append(rec.current)
        if seen.count("fix") == 2 and rec.status == "running" and len(seen) == 4:
            return ex.store.update(lambda r: ex._stop_environment(r, "low disk", r.current))
        return real(rec)

    ex._disk = disk  # type: ignore[method-assign]
    assert ex.run().status == "park"
    assert ex.run(resume=True).status == "done"
    assert [c.step for c in ports.agent_calls()] == ["check", "fix"] * 2 + ["check"]


def test_a_step_blocked_for_stopping_the_engine_is_not_judged_by_an_older_answer() -> None:
    class Dying(ScriptedPorts):
        def run(self, call: Any) -> Any:
            if call.step == "fix" and call.phase == "run":
                raise KeyboardInterrupt
            return super().run(call)

    ports = Dying({"check": ["failed", "passed"]})
    ports.current["fix"] = {"outcome": "done"}
    ex = stopped_in_round_two(ports, "running")
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            ex.run(resume=True)
    while (rec := ex.run(resume=True)).status != "blocked":
        pass
    assert "stopped inside `fix`" in rec.reason
    assert ex.run(resume=True).status == "blocked" and not ports.agent_calls()


# ---- the round itself, on real git ----


class Builder(FakeAgent):
    """Runs `work` in its worktree and reports every item with the worktree's head."""

    def __init__(self, work: Callable[[Path], None] = lambda wt: None) -> None:
        super().__init__()
        self.work = work

    def run(self, c: StepCall) -> Result:
        super().run(c)
        wt = Path(c.inputs["worktree"])
        self.work(wt)
        sha = git(wt, "rev-parse", "HEAD")
        rows = [{"id": i["id"], "status": "fixed", "commit": sha} for i in c.inputs["items"]]
        return Result(output={"status": "built", "commits": [sha], "report": rows})


class Killed(BaseException):
    """The process ended."""


def commit(name: str, text: str) -> Callable[[Path], None]:
    def work(wt: Path) -> None:
        (wt / name).parent.mkdir(exist_ok=True)
        (wt / name).write_text(text)
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", f"fix {name}")

    return work


def killed(work: Callable[[Path], None]) -> Callable[[Path], None]:
    def run(wt: Path) -> None:
        work(wt)
        raise Killed

    return run


@pytest.fixture
def w(tmp_path: Path) -> World:
    world = World(tmp_path)
    assert world.t.target().ok
    return world


def fix(w: World, agent: Builder, item: str = "item-1", file: str = "src/a.ts") -> Result:
    env = NativeEnv(ctx=RunContext(repo=w.main, run_id="r", worktree=w.ms), agent=agent,
                    plan=w.plan, shell=RealShell(), make_tasks=lambda *a: w.t)  # fmt: skip
    todo = [{"id": item, "text": f"verify: major {file}:1 {item} is broken"}]
    return native.builder_fix(
        call("x", milestone=M1, kind="review", log=f"major {file}:1 broken", todo=todo), env
    )


def rounds(w: World) -> list[str]:
    return [r["T"] for r in ledger.read(w.main, SLUG) if r["t"] == "accepted"]


def attempts(w: World) -> int:
    return sum(r["t"] == "attempt" for r in ledger.read(w.main, SLUG))


def test_a_round_whose_process_ended_goes_on_with_its_own_commits(w: World) -> None:
    with pytest.raises(Killed):
        fix(w, Builder(killed(commit("src/a.ts", "a2\n"))))
    agent = Builder(commit("src/b.ts", "b2\n"))
    res = fix(w, agent, "item-2", "src/b.ts")
    assert res.output is not None and res.output["status"] == "done", res.log
    assert rounds(w) == [GAP1] and res.output["task"] == GAP1
    assert (w.ms / "src/a.ts").read_text() == "a2\n" and (w.ms / "src/b.ts").read_text() == "b2\n"
    assert "fix src/a.ts" in agent.calls[0].inputs["interrupted"]  # it is told what is there
    assert attempts(w) == 1  # one round, charged once
    ended = next(r for r in ledger.read(w.main, SLUG) if r.get("state") == "ended")
    assert ended["landed"] == git(w.ms, "rev-parse", "HEAD")  # what a review must have seen


def test_a_round_stopped_after_a_refusal_goes_on_too(w: World) -> None:
    n = iter(range(9))

    def work(wt: Path) -> None:
        if next(n) == 0:
            commit("other/x.ts", "x\n")(wt)  # refused: outside the round
        else:
            git(wt, "rm", "-q", "other/x.ts")
            commit("src/a.ts", "a2\n")(wt)
            raise Killed

    with pytest.raises(Killed):
        fix(w, Builder(work))
    res = fix(w, Builder())
    assert rounds(w) == [GAP1] and (w.ms / "src/a.ts").read_text() == "a2\n", res.log


def test_a_round_whose_tests_were_cut_off_goes_on_uncharged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = World(tmp_path, tests={"related": "test -f ../fast || sleep 5 # {files}"})
    assert w.t.target().ok
    monkeypatch.setattr("factory_engine.tasks.TIMEOUT", 0.3)
    agent = Builder(commit("src/a.ts", "a2\n"))
    res = fix(w, agent)
    assert "could not be checked" in res.unavailable and res.output is None
    assert len(agent.calls) == 1 and rounds(w) == [] and attempts(w) == 1  # the round's own charge
    monkeypatch.setattr("factory_engine.tasks.TIMEOUT", 60)
    (w.t.worktree(GAP1).parent / "fast").touch()
    res = fix(w, Builder())  # nothing left to build
    assert res.output is not None and res.output["status"] == "done", res.log
    assert rounds(w) == [GAP1] and attempts(w) == 1


def test_the_branch_an_older_engine_orphaned_is_taken_up_by_the_next_round(w: World) -> None:
    """The older engine wrote no mark: the round's grant is the last word on it."""
    w.t.grant("gap", ["src/a.ts"], "review: x", GAP1)
    w.build(GAP1, {"src/a.ts": "a2\n"})
    agent = Builder()  # nothing left to build
    res = fix(w, agent)
    assert res.output is not None and res.output["status"] == "done", res.log
    assert rounds(w) == [GAP1] and (w.ms / "src/a.ts").read_text() == "a2\n"


def test_the_orphaned_commits_still_pass_the_integrity_check(w: World) -> None:
    w.t.grant("gap", ["src/a.ts"], "review: x", GAP1)
    w.build(GAP1, {"other/x.ts": "x\n"})
    res = fix(w, Builder())
    assert res.output is not None and res.output["status"] != "done"
    assert rounds(w) == [] and not (w.ms / "other/x.ts").exists()


def test_a_round_that_ended_is_never_reopened(w: World) -> None:
    fix(w, Builder(commit("src/a.ts", "a2\n")))
    passes = iter("xy")
    fix(w, Builder(lambda wt: commit("other/x.ts", next(passes))(wt)))  # ends refused twice
    res = fix(w, Builder(commit("src/a.ts", "a3\n")))
    assert rounds(w) == [GAP1, "M1-gap3"], res.log


def test_a_round_that_landed_before_the_stop_runs_no_builder_again(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stop(*a: Any, **k: Any) -> str:
        raise Killed

    with monkeypatch.context() as m, pytest.raises(Killed):
        m.setattr(native, "record_evidence", stop)
        fix(w, Builder(commit("src/a.ts", "a2\n")))
    agent = Builder()
    res = fix(w, agent)
    assert agent.calls == [] and rounds(w) == [GAP1]
    assert res.output is not None and res.output["status"] == "done"


def test_a_round_stopped_between_its_merge_and_the_record_of_it_has_landed(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = w.t.add

    def add(rec: dict[str, Any]) -> Any:
        if rec["t"] == "accepted":
            raise Killed
        return real(rec)

    with monkeypatch.context() as m, pytest.raises(Killed):
        m.setattr(w.t, "add", add)
        fix(w, Builder(commit("src/a.ts", "a2\n")))
    agent = Builder()
    res = fix(w, agent)
    assert agent.calls == [] and res.output is not None and res.output["status"] == "done", res.log


def test_a_round_that_cannot_take_the_milestone_starts_again_and_names_its_branch(
    w: World,
) -> None:
    with pytest.raises(Killed):
        fix(w, Builder(killed(commit("src/a.ts", "a2\n"))))
    commit("src/a.ts", "moved\n")(w.ms)
    res = fix(w, Builder(commit("src/a.ts", "a3\n")))
    assert rounds(w) == [GAP2] and f"{SLUG}-{GAP1}" in res.log
    assert git(w.main, "log", "-1", "--format=%s", f"{SLUG}-{GAP1}") == "fix src/a.ts"  # kept
    assert any(f"{SLUG}-{GAP1}" in r.get("why", "") for r in ledger.read(w.main, SLUG)
               if r["t"] == "round")  # fmt: skip


def test_a_setup_that_fails_once_never_gives_the_interrupted_round_up(tmp_path: Path) -> None:
    ready = tmp_path / "ready"
    w = World(tmp_path, setup=f"test -e {ready}")
    ready.touch()
    assert w.t.target().ok
    w.t.grant("gap", ["src/a.ts"], "review: x", GAP1)
    w.build(GAP1, {"src/a.ts": "a2\n"})
    w.t.state_file.unlink()  # the checkout was made anew: setup is due again
    assert w.t.target().ok
    ready.unlink()
    agent = Builder()
    res = fix(w, agent)
    assert res.output is not None and res.output["status"] == "failed" and agent.calls == []
    recs = ledger.read(w.main, SLUG)
    assert not any(r.get("T") == GAP2 or r.get("state") == "ended" for r in recs), res.log
    ready.touch()
    fix(w, agent)
    assert rounds(w) == [GAP1] and (w.ms / "src/a.ts").read_text() == "a2\n"


def test_a_half_done_cherry_pick_is_no_conflict_with_the_milestone(w: World) -> None:
    w.t.grant("gap", ["src/a.ts"], "review: x", GAP1)
    wt = w.build(GAP1, {"src/a.ts": "a2\n"})
    git(wt, "checkout", "-q", "-b", "side", "HEAD~1")
    commit("src/a.ts", "side\n")(wt)
    git(wt, "checkout", "-q", f"{SLUG}-{GAP1}")
    with pytest.raises(subprocess.CalledProcessError):
        git(wt, "cherry-pick", "side")
    commit("src/b.ts", "b2\n")(w.ms)  # the milestone moved on elsewhere
    out = w.t.start(GAP1)
    assert not out.ok and out.kind != "conflict", out.text
    assert git(wt, "diff", "--name-only", "--diff-filter=U") == "src/a.ts"  # left as it was


def test_a_setup_that_failed_in_a_new_worktree_runs_again(tmp_path: Path) -> None:
    ready = tmp_path / "ready"
    ready.touch()
    w = World(tmp_path, setup=f"test -e {ready}")
    assert w.t.target().ok
    wt = w.build(GAP1, {"src/a.ts": "a2\n"})  # its setup is on record
    git(w.main, "worktree", "remove", "--force", str(wt))
    ready.unlink()
    assert "setup" in w.t.start(GAP1).text
    assert not w.t.start(GAP1).ok  # never handed out without its setup


def test_a_visit_stopped_after_its_round_ended_answers_what_the_round_did(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from factory_engine.ports import Result
    from factory_engine.stepkit import native
    from tests.test_native import FakeAgent, FakeTasks, call, env

    tasks = FakeTasks()
    paid: list[int] = []
    said = {"status": "exhausted", "task": "M1-gap", "refuted": [{"req": "req-1"}], "left": ["x"]}

    def round_(c, *_a):  # type: ignore[no-untyped-def]
        paid.append(c.visit)
        tasks.add({"t": "round", "M": "M1", "T": "M1-gap", "state": "begun"})
        return Result(output=said, outcome="exhausted", log="one is left")

    monkeypatch.setattr(native, "_fix_round", round_)
    e = env(FakeAgent(), tasks, tmp_path)
    first = call("builder_fix", milestone={"id": "M1", "tasks": []})
    want = native.builder_fix(first, e)
    tasks.add({"t": "round", "M": "M2", "T": "M1-gap", "state": "begun"})  # another milestone's
    again = native.builder_fix(replace(first, visit=2, since=1), e)
    assert paid == [1] and again == want and again.output == said
    native.builder_fix(replace(first, visit=2), e)  # not stopped: a round of its own
    assert paid == [1, 2]
