"""A fix round, a merge repair, an architecture fix and the owner's retry are each one piece of
work: a visit the engine was stopped in finds what it had written and never does or charges it
twice, and only the process that began the work last may write its result."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.context import RunContext
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.stepkit import native
from factory_engine.stepkit.kit import RealShell
from factory_engine.stepkit.native import NativeEnv
from factory_engine.store import MemoryStore
from tests.test_executor import custom
from tests.test_interrupted_round import Builder, Killed, attempts, commit, w  # noqa: F401
from tests.test_native import FakeAgent, call
from tests.test_tasks import M1, SLUG, World, git


def env_of(w: World, agent: Any) -> NativeEnv:  # noqa: F811
    # each one a new process: its token is its own
    ctx = RunContext(repo=w.main, run_id="r", worktree=w.ms)
    return NativeEnv(ctx=ctx, agent=agent, plan=w.plan, shell=RealShell(),
                     make_tasks=lambda *a: w.t)  # fmt: skip


def rows(w: World, **match: Any) -> list[dict[str, Any]]:  # noqa: F811
    recs = ledger.read(w.main, SLUG)
    return [r for r in recs if all(r.get(k) == v for k, v in match.items())]


def again(c: StepCall) -> StepCall:
    """The same visit, taken up after a stop: a new number, and where the row of cuts began."""
    return replace(c, visit=c.visit + 1, since=c.visit)


def review() -> StepCall:
    todo = [{"id": "item-1", "text": "verify: major src/a.ts:1 is broken"}]
    return call("x", milestone=M1, kind="review", log="major src/a.ts:1 broken", todo=todo)


def test_a_round_stopped_right_after_its_charge_is_charged_once(
    w: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    def stop(*a: Any, **k: Any) -> None:
        raise Killed

    with monkeypatch.context() as m, pytest.raises(Killed):
        m.setattr(w.t, "grant", stop)
        native.builder_fix(review(), env_of(w, Builder()))
    assert attempts(w) == 1
    res = native.builder_fix(again(review()), env_of(w, Builder(commit("src/a.ts", "a2\n"))))
    assert res.output is not None and res.output["status"] == "done", res.log
    assert attempts(w) == 1 and res.output["attempt"] == 1
    native.builder_fix(replace(review(), visit=3), env_of(w, Builder()))  # a round of its own
    assert attempts(w) == 2


def test_a_process_that_lost_the_round_to_another_writes_no_result(w: World) -> None:  # noqa: F811
    class Slept(Builder):
        def run(self, c: StepCall) -> Result:
            res = super().run(c)  # while this one's builder worked, another took the run over
            w.t.add({"t": "round", "M": "M1", "T": "M1-gap1", "state": "begun", "driver": "two"})
            return res

    with pytest.raises(ledger.Superseded, match="another process drives M1-gap1"):
        native.builder_fix(review(), env_of(w, Slept(commit("src/a.ts", "a2\n"))))
    assert rows(w, t="round", state="ended") == []


# ---- a base merge the builder concludes ----


class Merger(FakeAgent):
    def __init__(self, repo: Path, text: str = "both\n") -> None:
        super().__init__()
        self.repo, self.text = repo, text

    def run(self, c: StepCall) -> Result:
        super().run(c)
        (self.repo / "src/a.ts").write_text(self.text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "merge")
        return Result(output={"status": "built"})


def conflict(w: World) -> StepCall:  # noqa: F811
    git(w.ms, "checkout", "-q", "-b", "theirs")
    commit("src/a.ts", "theirs\n")(w.ms)
    git(w.ms, "checkout", "-q", "-")
    commit("src/a.ts", "ours\n")(w.ms)
    assert subprocess.run(["git", "merge", "-q", "theirs"], cwd=w.ms, capture_output=True).returncode
    return call("x", milestone=M1, kind="conflict", log="conflict", conflicted=["src/a.ts"])


def test_a_merge_concluded_before_the_stop_is_judged_and_not_repaired_again(
    w: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    def stop(*a: Any) -> str:
        raise Killed

    c, first = conflict(w), Merger(w.ms)
    with monkeypatch.context() as m, pytest.raises(Killed):
        m.setattr(native, "merge_problems", stop)
        native.builder_fix(c, env_of(w, first))
    second = Merger(w.ms)
    res = native.builder_fix(again(c), env_of(w, second))
    assert (len(first.calls), len(second.calls)) == (1, 0)
    assert res.output is not None and res.output["status"] == "done", res.log
    # and stopped once more, after its result was written: the same answer
    assert native.builder_fix(again(again(c)), env_of(w, second)).output == res.output
    assert second.calls == [] and attempts(w) == 0


# ---- the architecture fix ----


class Architect(FakeAgent):
    def __init__(self, repo: Path) -> None:
        super().__init__()
        self.repo = repo

    def run(self, c: StepCall) -> Result:
        super().run(c)
        (self.repo / "ARCHITECTURE.md").write_text("# parts\n")
        return Result(output={"status": "built"})


def test_an_architecture_fix_committed_before_the_stop_is_not_done_again(
    w: World, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:  # fmt: skip
    def stop(*a: Any, **k: Any) -> None:
        raise Killed

    c = StepCall("fix-architecture", "run", "architecture_fix", 1, 1, {"milestone": M1})
    with monkeypatch.context() as m, pytest.raises(Killed):
        m.setattr(w.t, "grant", stop)
        native.architecture_fix(c, env_of(w, Architect(w.ms)))
    late = Architect(w.ms)
    res = native.architecture_fix(again(c), env_of(w, late))
    assert late.calls == [] and res.output is not None and res.output["status"] == "done"
    [ended] = rows(w, t="round", state="ended")
    assert ended["landed"] == git(w.ms, "rev-parse", "HEAD")
    assert native.architecture_fix(again(again(c)), env_of(w, late)).output == res.output
    assert late.calls == [] and len(rows(w, t="round", state="ended")) == 1


# ---- the owner's retry ----


def test_a_retry_the_engine_was_stopped_in_still_reaches_the_step_that_records_it() -> None:
    flow, defs = custom(
        {"builder-fix": {"outcomes": ["done", "exhausted"], "run": ("prompt", "f.md")},
         "check": {"outcomes": ["passed", "failed"]}},
        [{"id": "check", "uses": "check", "next": {"passed": "done", "failed": "fix"}},
         {"id": "fix", "uses": "builder-fix", "agent": "b",
          "next": {"done": "check", "exhausted": "park"}}],
    )  # fmt: skip
    asked: list[Any] = []

    class Dying(ScriptedPorts):
        def run(self, c: Any) -> Any:
            if c.step == "fix" and c.phase == "run":
                asked.append(c.inputs.get("retry"))
                if len(asked) == 1:
                    raise KeyboardInterrupt
            return super().run(c)

    store = MemoryStore()
    ports = Dying({"fix": ["done", "done"], "check": ["failed", "passed"]})
    ex = Executor(flow, defs, store, ports.ports)
    ex.start({})

    def parked(r: RunRecord) -> None:
        r.status, r.reason, r.current = "park", "budget spent", "fix"
        r.visits["fix"] = 1

    store.update(parked)
    with pytest.raises(KeyboardInterrupt):
        ex.run(resume=True)
    rec = Executor(flow, defs, store, ports.ports).run(resume=True)  # a new process
    assert rec.status == "done" and asked == [True, True, None]  # once per decision, not per fix
