"""An agent's finished answer is used after a stop, never paid for again (`agents.once`)."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.agents.once import Once, answer_in
from factory_engine.context import RunContext
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.ports import Result, StepCall
from factory_engine.store import MemoryStore
from tests.interruptions import write_transcript
from tests.test_executor import custom

SLUG = "chg"


def git(cwd: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    return subprocess.run(["git", "-C", str(cwd), *who, *args], check=True, capture_output=True,
                          text=True).stdout.strip()  # fmt: skip


class Agent:
    """Answers as told and keeps a bill; `stop` ends the engine once the answer is in the log."""

    def __init__(self, ctx: RunContext, stop: bool = False, out: Any = None) -> None:
        self.ctx, self.stop, self.out = ctx, stop, out or {"n": 1}
        self.bill: list[StepCall] = []

    def run(self, call: StepCall) -> Result:
        self.bill.append(call)
        res = Result(output={**self.out, "call": len(self.bill)})
        write_transcript(self.ctx.log_path(call), res)
        if self.stop:
            raise KeyboardInterrupt
        return res


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    return tmp_path


def port(repo: Path, stop: bool = False, judges: str = "same") -> tuple[Once, Agent]:
    ctx = RunContext(repo=repo, run_id=SLUG)  # a new process: its token is its own
    agent = Agent(ctx, stop)
    return Once(agent, ctx, SLUG, lambda uses: judges), agent


def ask(visit: int = 1, since: int = 0, role: str = "builder", **inputs: Any) -> StepCall:
    return StepCall("s", "run", "final-verify/prompt.md", visit, 1, {"task": "T1", **inputs},
                    role=role, since=since)  # fmt: skip


def rows(repo: Path) -> list[str]:
    return [r["state"] for r in ledger.read(repo, SLUG) if r["t"] == "visit"]


@pytest.mark.parametrize("role", ["builder", "verifier"])
@pytest.mark.parametrize("stop", [True, False])
def test_a_finished_answer_is_used_after_a_stop(repo: Path, role: str, stop: bool) -> None:
    first, _ = port(repo, stop)
    try:
        first.run(ask(role=role, port=4001, app={"url": "http://localhost:4001"}))
    except KeyboardInterrupt:
        pass  # the engine was stopped before it read the answer
    assert rows(repo) == (["asked"] if stop else ["asked", "answered"])
    late, agent = port(repo)
    again = ask(2, 1, role, port=4002, app={"url": "http://localhost:4002"})
    res = late.run(again)
    assert agent.bill == [] and res.output == {"n": 1, "call": 1}
    # its transcript is there under the name of the call that asks now
    assert answer_in(late.ctx.log_path(again)) == res


def test_an_answer_found_in_the_log_is_on_record_from_then_on(repo: Path) -> None:
    with pytest.raises(KeyboardInterrupt):
        port(repo, stop=True)[0].run(ask())
    port(repo)[0].run(ask(2, 1))
    assert rows(repo) == ["asked", "asked", "answered"]
    late, agent = port(repo)
    assert late.recall(ask(3, 1)) and agent.bill == []


def test_edits_a_builder_left_uncommitted_must_still_be_there(repo: Path) -> None:
    file = repo / "ARCHITECTURE.md"
    file.write_text("old\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "doc")
    first, agent = port(repo)
    real = agent.run

    def edit(call: StepCall) -> Result:
        file.write_text("new\n")
        return real(call)

    agent.run = edit  # type: ignore[method-assign]
    first.run(ask())
    late, agent = port(repo)
    assert late.run(ask(2, 1)).output and agent.bill == []
    git(repo, "checkout", "-q", "--", ".")
    late, agent = port(repo)
    late.run(ask(3, 1))
    assert len(agent.bill) == 1


@pytest.mark.parametrize("what", ["prompt", "app", "picture"])
def test_what_the_agent_reads_is_part_of_what_is_asked(repo: Path, what: str) -> None:
    prompt, shot = repo / "steps" / "final-verify" / "prompt.md", repo / "shot.png"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("check it")
    shot.write_text("before")
    app: dict[str, Any] = {"app": {"url": "http://localhost:4001", "port": 4001, "log": "a"}}

    def go(visit: int, since: int, **ins: Any) -> int:
        ctx = RunContext(repo=repo, run_id=SLUG, step_dirs=(repo / "steps",))
        agent = Agent(ctx)
        once = Once(agent, ctx, SLUG, lambda uses: "same")
        once.run(ask(visit, since, "verifier", rows=[{"shot": str(shot)}], **ins))
        return len(agent.bill)

    assert go(1, 0, **app) == 1
    assert go(2, 1, app={"url": "http://localhost:4002", "port": 4002, "log": "b"}) == 0
    if what == "prompt":
        prompt.write_text("check it twice")
    elif what == "picture":
        shot.write_text("after")
    else:
        app = {"appError": "it did not start"}
    assert go(3, 1, **app) == 1


def test_the_ledger_never_holds_what_an_agent_said(repo: Path) -> None:
    once, agent = port(repo)
    agent.out = {"n": "the hidden scenario"}
    once.run(ask(role="verifier", log="the hidden scenario"))
    assert "hidden scenario" not in str(ledger.read(repo, SLUG))


def test_asked_again_when_something_else_is_asked_or_the_visit_was_not_stopped(repo: Path) -> None:
    port(repo)[0].run(ask())
    for call in (ask(2), ask(4, 3), ask(2, 1, log="other"), replace(ask(2, 1), feedback="more"),
                 ask(2, 1, "verifier")):  # fmt: skip
        late, agent = port(repo)
        late.run(call)
        assert len(agent.bill) == 1, call


def test_a_review_of_other_code_and_one_of_unknown_code_is_asked_again(repo: Path) -> None:
    port(repo)[0].run(ask(role="verifier"))
    late, agent = port(repo, judges="moved")
    late.run(ask(2, 1, "verifier"))
    assert len(agent.bill) == 1
    port(repo, judges="")[0].run(ask(5, role="verifier"))
    late, agent = port(repo, judges="")
    late.run(ask(6, 5, "verifier"))
    assert len(agent.bill) == 1


def test_a_builder_whose_commits_are_gone_builds_again(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    first, agent = port(repo)
    real = agent.run

    def build(call: StepCall) -> Result:
        git(repo, "commit", "-q", "--allow-empty", "-m", "work")
        return real(call)

    agent.run = build  # type: ignore[method-assign]
    first.run(ask())
    built = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "-q", "--allow-empty", "-m", "a later pass")
    late, agent = port(repo)
    assert late.run(ask(2, 1)).output and agent.bill == []  # still in its checkout
    git(repo, "checkout", "-q", base)
    late, agent = port(repo)
    late.run(ask(2, 1))
    assert len(agent.bill) == 1 and built != base


@pytest.mark.parametrize("log", ["", "$ claude -p\n", "$ claude -p\nhalf an ans",
                                 "gone", "killed", "failed", "codex", "changed"])  # fmt: skip
def test_an_answer_that_is_not_whole_is_asked_for_again(repo: Path, log: str) -> None:
    first, _ = port(repo)
    first.run(ask())
    file = first.ctx.log_path(ask())
    if log == "gone":
        file.unlink()
    elif log == "killed":
        file.write_text(file.read_text() + "[engine] killed: idle timeout\n")
    elif log == "failed":
        file.write_text(file.read_text() + "[engine] exit 1\n")
    elif log == "codex":  # its last word before it was cut off
        said = {"type": "item.completed", "item": {"type": "agent_message",
                                                   "text": "<result>{}</result>"}}  # fmt: skip
        file.write_text(f"$ codex exec\n{json.dumps(said)}\n")
    elif log == "changed":
        write_transcript(file, Result(output={"n": 9}))
    else:
        file.write_text(log)
    late, agent = port(repo)
    late.run(ask(2, 1))
    assert len(agent.bill) == 1


def test_the_same_question_twice_in_one_visit_has_two_answers(repo: Path) -> None:
    first, _ = port(repo)
    want = [first.run(replace(ask(), inputs={"task": "T1", "attempt": n})).output for n in (1, 2)]
    late, agent = port(repo)
    got = [late.run(replace(ask(2, 1), inputs={"task": "T1", "attempt": n})).output for n in (1, 2)]
    assert got == want and want[0] != want[1] and agent.bill == []


def test_a_process_that_lost_the_run_records_no_answer(repo: Path) -> None:
    slept, agent = port(repo)
    real = agent.run

    def sleeps(call: StepCall) -> Result:
        res = real(call)
        port(repo)[0].run(call)  # another process took the run over and asked
        return res

    agent.run = sleeps  # type: ignore[method-assign]
    with pytest.raises(ledger.Superseded):
        slept.run(ask())


def test_an_answer_stopped_before_its_judging_is_judged_and_not_asked_for_again(repo: Path) -> None:
    flow, defs = custom(
        {"judge": {"outcomes": ["ok"], "run": ("prompt", "final-verify/prompt.md"), "eval": "e"}},
        [{"id": "judge", "uses": "judge", "agent": "verifier", "next": {"ok": "done"}}],
    )
    store, bills = MemoryStore(), []

    def drive(stop: bool) -> Any:
        ports = ScriptedPorts({"judge": ["ok"]})
        once, agent = port(repo)
        bills.append(agent.bill)
        ports.ports.agent = once
        script = ports.ports.script

        class Script:
            def run(self, call: StepCall) -> Result:
                if stop:
                    raise KeyboardInterrupt
                assert call.output == {"n": 1, "call": 1}
                return Result(outcome="ok")

        ports.ports.script = Script()
        assert script
        return Executor(flow, defs, store, ports.ports)

    ex = drive(stop=True)
    ex.start({})
    with pytest.raises(KeyboardInterrupt):
        ex.run()
    assert drive(stop=False).run(resume=True).status == "done"
    assert [len(b) for b in bills] == [1, 0]
