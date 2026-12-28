"""Bad builder proof goes back to the still-open session before the pass is accepted."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from factory_engine.context import RunContext
from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeShell, FakeTasks
from tests.test_native import FakeAgent, env
from tests.test_ui_proof_helpers import log_of

CHANGE = "## Requirements\n- req-1 [api]: x\n- req-2: y\n## Files\n- `a.py`\n## Check\n`true`\n"
CALL = StepCall("build", "run", "x", 1, 1, {})
BRIEF = {"task": {"id": "T1"}, "refused": "old"}


def row(req: str, observed: str, command: str = "curl /x") -> dict[str, str]:
    return {"req": req, "command": command, "observed": observed, "result": "PASS"}


class Redoer(FakeAgent):
    """Answers a resumed visit: writes the transcript of its own log, returns `answer`."""

    def __init__(self, ctx: RunContext, runs: list[tuple[str, str]], answer: dict[str, Any]):
        super().__init__()
        self.ctx, self.runs, self.answer = ctx, runs, answer

    def run(self, call: StepCall) -> Result:
        super().run(call)
        log = self.ctx.log_path(call)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(log_of(self.runs))
        return Result(output=self.answer, session="s2")


def world(tmp: Path, agent_for: Any) -> tuple[native.NativeEnv, Path, Result]:
    wt = tmp / "wt"
    (wt / "changes" / "x").mkdir(parents=True)
    (wt / "changes" / "x" / "change.md").write_text(CHANGE)
    ctx = RunContext(repo=tmp, run_id="x", worktree=tmp)
    first = ctx.log_path(replace(CALL, inputs={"task": {"id": "T1"}}))
    first.parent.mkdir(parents=True)
    first.write_text(log_of([("curl /x", '{"ok":1}')]))  # the first visit's own transcript
    agent = agent_for(ctx)
    e = replace(env(agent, FakeTasks(), tmp), ctx=ctx)
    said = Result(
        output={"evidence": [row("req-1", '{"ok":...}'), row("req-2", "fine", "whatever")]},
        session="s1", log_name=first.name.removesuffix("-run.log"),
    )  # fmt: skip
    return e, wt, said


def test_a_row_that_does_not_fit_goes_back_once_and_the_redone_row_replaces_it(
    tmp_path: Path,
) -> None:
    good = [row("req-1", '{"ok":1}')]
    e, wt, said = world(
        tmp_path, lambda ctx: Redoer(ctx, [("curl /x", '{"ok":1}')], {"evidence": good})
    )
    out = native.checked_visit(CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, said)
    [asked] = e.agent.calls  # type: ignore[attr-defined]
    assert asked.session == "s1" and "req-1" in (asked.feedback or "")
    assert "contiguous" in (asked.feedback or "") and "refused: old" not in (asked.feedback or "")
    assert out.output is not None
    by_req = {r["req"]: r for r in out.output["evidence"]}
    assert by_req["req-1"]["observed"] == '{"ok":1}' and by_req["req-1"]["log"].endswith("-a2")
    assert by_req["req-2"]["log"] == said.log_name  # the fine row is kept, not restated


def test_a_kept_row_says_the_code_it_was_seen_on_when_the_follow_up_commits(tmp_path: Path) -> None:
    """The follow-up commits a fix and answers only what it was asked: the other row was not shown
    on that code, so it keeps the commit it was shown on."""
    good = {"evidence": [row("req-1", '{"ok":1}')]}
    e, wt, said = world(tmp_path, lambda ctx: Redoer(ctx, [("curl /x", '{"ok":1}')], good))
    shell = FakeShell()
    shell.run = lambda argv, cwd=None: (0, "bbb" if e.agent.calls else "aaa")  # type: ignore
    e = replace(e, shell=shell)
    out = native.checked_visit(CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, said)
    tasks = FakeTasks()
    native.record_evidence(tasks, out.output, "M1", "T1", "ccc")
    assert {r["req"]: r["sha"] for r in tasks.recs} == {"req-1": "bbb", "req-2": "aaa"}


def test_proof_that_fits_is_never_sent_back(tmp_path: Path) -> None:
    e, wt, said = world(tmp_path, lambda ctx: Redoer(ctx, [], {}))
    said.output["evidence"][0]["observed"] = '{"ok":1}'  # type: ignore[index]
    out = native.checked_visit(CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, said)
    assert e.agent.calls == [] and out.output is not None  # type: ignore[attr-defined]


def test_without_a_transcript_of_the_visit_nothing_is_judged(tmp_path: Path) -> None:
    e, wt, said = world(tmp_path, lambda ctx: Redoer(ctx, [], {}))
    out = native.checked_visit(
        CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, replace(said, log_name="nope")
    )
    assert e.agent.calls == [] and out.output is not None  # type: ignore[attr-defined]


def test_both_builder_prompts_say_how_to_record_evidence_and_run_each_check_once() -> None:
    from factory_engine.loader import SHIPPED

    for name in ("build-tasks", "builder-fix"):
        text = (SHIPPED / "steps" / name / "prompt.md").read_text()
        for rule in ("never chained", "contiguous excerpt", "never restate an earlier pass",
                     "INCONCLUSIVE", "Never run the same check twice"):  # fmt: skip
            assert rule in text, (name, rule)


def test_a_requirement_with_no_pass_row_goes_back_to_the_open_session(tmp_path: Path) -> None:
    """The data requirement the app cannot seed: asked while the builder is warm, so no cold
    proof round ends `unchanged` later."""
    unit = [row("req-2", "1 passed", "pytest tests/test_x.py")]
    e, wt, said = world(
        tmp_path,
        lambda ctx: Redoer(ctx, [("pytest tests/test_x.py", "1 passed")], {"evidence": unit}),
    )
    said.output["evidence"] = [row("req-1", '{"ok":1}')]  # type: ignore[index]
    out = native.checked_visit(
        CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, said, proved=set()
    )
    [asked] = e.agent.calls  # type: ignore[attr-defined]
    assert asked.session == "s1" and "req-2" in (asked.feedback or "")
    assert "own test file alone" in (asked.feedback or "")
    assert out.output is not None
    assert {r["req"] for r in out.output["evidence"]} == {"req-1", "req-2"}


def test_a_requirement_an_earlier_pass_proved_is_not_asked_again(tmp_path: Path) -> None:
    e, wt, said = world(tmp_path, lambda ctx: Redoer(ctx, [], {}))
    said.output["evidence"] = [row("req-1", '{"ok":1}')]  # type: ignore[index]
    native.checked_visit(
        CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, said, proved={"req-2"}
    )
    assert e.agent.calls == []  # type: ignore[attr-defined]


def test_the_build_prompt_proves_an_undrivable_data_requirement_by_its_own_test() -> None:
    from factory_engine.loader import SHIPPED

    text = (SHIPPED / "steps" / "build-tasks" / "prompt.md").read_text()
    assert "its own test file alone in ONE Bash call" in text


def test_a_pass_row_missing_its_observed_text_does_not_count_as_proof(tmp_path: Path) -> None:
    e, wt, said = world(tmp_path, lambda ctx: Redoer(ctx, [], {"evidence": [row("req-2", "x")]}))
    said.output["evidence"] = [row("req-1", '{"ok":1}'), {**row("req-2", ""), "observed": ""}]  # type: ignore[index]
    native.checked_visit(
        CALL, e, {"id": "M1"}, wt, "build-tasks/prompt.md", BRIEF, said, proved=set()
    )
    [asked] = e.agent.calls  # type: ignore[attr-defined]
    assert "req-2" in (asked.feedback or "")


def test_the_data_proof_the_prompt_asks_for_is_one_the_gate_accepts(tmp_path: Path) -> None:
    from factory_engine import light
    from factory_engine.stepkit import proof

    notes = light.parse("## Requirements\n- req-1 [data]: x\n")
    cmd = "uv run pytest tests/test_store.py -q"
    ev = {"req": "req-1", "command": cmd, "observed": "1 passed", "result": "PASS"}
    seen = proof.check(notes, [ev], [(cmd, "1 passed in 0.1s")], tmp_path)
    assert seen.fits["req-1"].ok


def test_a_ui_pass_with_no_driver_read_is_refused(tmp_path: Path) -> None:
    from factory_engine import light
    from factory_engine.stepkit import proof

    notes = light.parse("## Requirements\n- req-1 [ui-flow]: x\n")
    runs = [("factory doctor --port 1", "DOCTOR OK abc123def456\n"), ("git status", "clean tree")]
    ev = {"req": "req-1", "command": "git status", "observed": "clean tree", "result": "PASS"}
    seen = proof.check(notes, [ev], runs, tmp_path)
    assert not seen.fits["req-1"].ok and "driver" in seen.fits["req-1"].why


def test_an_earlier_pass_superseded_by_a_fail_is_not_proved() -> None:
    recs = [{"t": "evidence", "req": "req-1", "result": "PASS"},
            {"t": "evidence", "req": "req-1", "result": "FAIL"},
            {"t": "evidence", "req": "req-2", "result": "PASS"}]  # fmt: skip
    assert native.proved_reqs(recs) == {"req-2"}
