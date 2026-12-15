"""Light planning inside the builder session: change.md feeds the later steps, a fresh session
writes the hidden checks, every step's span says what it cost."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import holdouts, light
from factory_engine.agents.parse import parse_claude_stream, parse_codex_stream
from factory_engine.context import RunContext
from factory_engine.events import EventLog
from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeShell, FakeTasks
from factory_engine.stepkit.native import NativeRouter
from factory_engine.tasks import Out
from tests.test_native import FakeAgent, call, env

CHANGE_MD = """# Change: x
## Problem
Rate limit it.
## Requirements
- req-1: When a client posts more than 5 times a minute, the system shall answer 429.
- req-2: When a client posts once, the system shall answer 201.
## Files
- `src/limit.py`
- `tests/test_limit.py`
## Check
`make check`
"""
LIGHT = {"light": True, "change": {"slug": "x"}, "plannedTier": "normal"}


def test_change_md_is_parsed_and_fed_into_the_one_milestone() -> None:
    notes = light.parse(CHANGE_MD)
    assert list(notes.requirements) == ["req-1", "req-2"] and notes.problems() == []
    assert notes.files == ["src/limit.py", "tests/test_limit.py"] and notes.check == "make check"
    plan = {"milestones": [{"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "files": []}]}]}
    got = light.apply(plan, notes)
    task = got["milestones"][0]["tasks"][0]
    assert got["requirements"] == ["req-1", "req-2"] == got["milestones"][0]["covers"]
    assert task["files"] == notes.files and task["covers"] == ["req-1", "req-2"]
    assert task["check"] == "make check"


def test_an_incomplete_change_md_says_what_to_add() -> None:
    assert len(light.parse("# Change\n## Problem\nx\n").problems()) == 3


def test_a_light_session_is_refused_until_change_md_is_complete_then_owns_its_files(
    tmp_path: Path,
) -> None:
    tasks = FakeTasks()
    ms = {"id": "M1", "tasks": [{"id": "T1", "files": []}]}
    wt = tmp_path / "wt"
    tasks.replies["start"] = Out(True, "all", "started", wt)
    e = env(FakeAgent(), tasks, tmp_path, plan=LIGHT)
    word, text = native._session_visit(call("x"), e, tasks, ms, ms["tasks"], "")
    assert word == "failed" and "change.md is incomplete" in text
    assert "finish_session" not in tasks.cmds()
    (wt / "changes" / "x").mkdir(parents=True)
    (wt / "changes" / "x" / "change.md").write_text(CHANGE_MD)
    native._session_visit(call("x"), e, tasks, ms, ms["tasks"], "")
    adopted = [a[0] for c, a in tasks.calls if c == "set_milestone"][0]
    assert adopted["tasks"][0]["files"] == ["src/limit.py", "tests/test_limit.py"]
    assert tasks.cmds().count("finish_session") == 1


def test_the_builder_brief_of_a_light_run_carries_the_issue(tmp_path: Path) -> None:
    tasks = FakeTasks()
    ms = {"id": "M1", "tasks": [{"id": "T1", "files": []}]}
    wt = tmp_path / "wt"
    (wt / "changes" / "x").mkdir(parents=True)
    (wt / "changes" / "x" / "change.md").write_text(CHANGE_MD)
    tasks.replies["start"] = Out(True, "all", "started", wt)
    agent = FakeAgent()
    e = env(agent, tasks, tmp_path, plan={**LIGHT, "issueText": "Rate limit the endpoint"})
    native._session_visit(call("x"), e, tasks, ms, ms["tasks"], "")
    assert agent.calls[0].inputs["issue"] == "Rate limit the endpoint"


# ---- the tier a release is held to ----


def test_a_light_run_keeps_the_tier_intake_recorded_and_an_approved_plan_the_higher(
    tmp_path: Path,
) -> None:
    e = env(FakeAgent(), FakeTasks(), tmp_path)
    ms = [{"id": "M1", "tasks": [{"id": "T1", "files": ["db/migrate/1.rb"]}]}]
    # a builder naming a migration is no approval: the release still holds the diff to `normal`
    assert native.planned_tier({"light": True, "plannedTier": "normal"}, ms, [], e) == "normal"
    # an owner-approved plan whose files are high keeps high, whatever intake said
    assert native.planned_tier({"plannedTier": "normal"}, ms, [], e) == "high"
    assert native.planned_tier({}, ms, [], e) == "high"


# ---- the hidden-test writer ----


class Writer(FakeAgent):
    def run(self, call: StepCall) -> Result:
        self.calls.append(call)
        answer = {"scenarios": [{"text": "POST twice, see 429. SENTINEL"}, {"text": ""}],
                  "statesNone": "the issue names no state",
                  "tests": [{"requirement": "a second post is refused", "surface": "http",
                             "covers": ["ac-1"], "code": "raise SystemExit(0)"}]}  # fmt: skip
        return Result(output=answer, model="sonnet", tokens=10, cost=0.5, turns=3)


def test_the_writer_gets_the_issue_alone_and_its_checks_go_to_the_private_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    agent = Writer()
    e = env(agent, FakeTasks(), tmp_path)
    res = native.holdout_write(
        call("holdout_write", issue="Rate limit it", change={"slug": "x"}), e
    )
    asked = agent.calls[0]
    assert asked.role == "holdout-writer" and asked.inputs == {
        "issue": "Rate limit it",
        "acceptance": [{"id": "ac-1", "text": "Rate limit it"}],
        "slug": "x",
        "start": "none",  # the profile names no app: the writer is told so, never the code
        "health": "none",
        "driver": "agent-browser",
    }
    assert asked.cwd and Path(asked.cwd) != tmp_path  # never the builder's disk
    assert res.outcome == "written" and holdouts.ids(holdouts.store_dir(tmp_path, "x")) == [
        "scenario-1"
    ]
    store = holdouts.store_dir(tmp_path, "x")
    assert [f.name for f in holdouts.tests(store)] == ["test-1.py"]  # the runnable test, private
    assert holdouts.tests(store)[0].read_text().startswith("# requirement: a second post is")
    assert not (tmp_path / "changes").exists()  # nothing in the repo


def test_a_writer_with_no_scenario_is_refused(tmp_path: Path) -> None:
    class Empty(FakeAgent):
        def run(self, call: StepCall) -> Result:
            return Result(output={"scenarios": [], "tests": []})

    res = native.holdout_write(
        call("h", issue="i", change={"slug": "x"}), env(Empty(), FakeTasks(), tmp_path)
    )
    assert res.outcome == "refused"


def test_the_writers_and_the_planners_logs_go_where_builders_cannot_read(tmp_path: Path) -> None:
    ctx = RunContext(repo=tmp_path, run_id="r")
    for role, folder in (("holdout-writer", "private-logs"), ("planner", "private-logs"),
                         ("builder", "logs")):  # fmt: skip
        c = StepCall("s", "run", "p", 1, 1, {}, role=role)
        assert ctx.log_path(c).parent.name == folder


# ---- attribution ----


def test_a_native_step_reports_what_its_agent_calls_cost(tmp_path: Path) -> None:
    router = NativeRouter(env(Writer(), FakeTasks(), tmp_path))
    c = StepCall("holdouts", "run", "holdout_write", 1, 1,
                 {"issue": "i", "change": {"slug": "x"}}, role="holdout-writer")  # fmt: skip
    res = router.run(c)
    assert (res.model, res.tokens, res.turns, res.cost) == ("sonnet", 10, 3, 0.5)


def test_a_span_closes_with_seconds_model_turns_and_cost(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "events.jsonl")
    log.span(step="plan", visit=1, start=10.0, end=52.5, outcome="ready", model="opus", turns=7,
             cost=1.25, tokens=9)  # fmt: skip
    ev: dict[str, Any] = json.loads((tmp_path / "events.jsonl").read_text())
    assert ev["type"] == "span.close" and ev["seconds"] == 42.5
    assert (ev["model"], ev["turns"], ev["cost"]) == ("opus", 7, 1.25) and "log" not in ev


def test_turns_come_from_the_claude_result_and_codex_turns() -> None:
    result = json.dumps({"type": "result", "subtype": "success", "result": "x", "num_turns": 12,
                         "total_cost_usd": 0.4, "usage": {"input_tokens": 5}})  # fmt: skip
    assert parse_claude_stream(result).turns == 12
    turn = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
    assert parse_codex_stream("\n".join([turn, turn])).turns == 2


def test_the_stub_plan_takes_the_repo_profile() -> None:
    profile = {"setup": "pnpm i", "start": "pnpm dev", "health": "http://x/$PORT", "checks": []}
    block = light.stub_plan("x", "main", "normal", "issue", profile)
    assert (block["setup"], block["start"]) == ("pnpm i", "pnpm dev")
    assert block["health"] == "http://x/$PORT"
    assert "checks" not in block  # checks: stays in factory.yaml, read where used
    assert "setup" not in light.stub_plan("x", "main", "normal", "issue", {})


def test_setup_is_detected_from_the_lockfile(tmp_path: Path) -> None:
    assert light.detect_setup(tmp_path) is None
    (tmp_path / "pnpm-lock.yaml").write_text("")
    (tmp_path / "package-lock.json").write_text("")
    assert light.detect_setup(tmp_path) == "pnpm install --frozen-lockfile"


def test_factory_init_writes_the_detected_setup() -> None:
    from factory_engine.cli_go import init_text

    assert "setup: " not in init_text("github")
    assert 'setup: "npm ci"\n' in init_text("github", "npm ci")


def _git(repo: Path, *argv: str) -> str:
    import subprocess

    return subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True,
                          text=True).stdout.strip()  # fmt: skip


def test_the_writer_reads_the_base_commit_never_the_builders_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "a")
    (repo / "app.py").write_text("ROUTE = '/notes'\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("ROUTE = '/builder-work'\n")  # a later commit: the builder's
    _git(repo, "commit", "-qam", "builder")
    seen: dict[str, str] = {}

    class Reader(Writer):
        def run(self, call: StepCall) -> Result:
            seen["base"] = str(call.inputs.get("base"))
            seen["cwd"] = str(call.cwd)
            seen["text"] = (Path(seen["base"]) / "app.py").read_text()  # a live snapshot
            seen["git"] = str((Path(seen["base"]) / ".git").exists())
            return super().run(call)

    e = env(Reader(), FakeTasks(), repo, shell=FakeShell({"git rev-parse": (0, base)}),
            plan={"change": {"slug": "x", "approved": "plancommit"}})  # fmt: skip
    native.holdout_write(call("holdout_write", issue="Rate limit it", change={"slug": "x"}), e)
    assert seen["text"] == "ROUTE = '/notes'\n" and seen["cwd"] == seen["base"]
    assert not Path(seen["base"]).exists()  # removed after the visit
    assert seen["git"] == "False"  # a source snapshot: no refs or objects shared with builders

    # no resolvable parent of the approved commit: never the caller's HEAD, the old empty folder
    nobase = {}

    class Blind(Writer):
        def run(self, call: StepCall) -> Result:
            nobase["has"] = "base" in call.inputs
            return super().run(call)

    for shell, plan in ((FakeShell({"git rev-parse": (1, "")}), {"change": {"approved": "x"}}),
                        (FakeShell({"git rev-parse": (0, base)}), {})):  # fmt: skip
        e = env(Blind(), FakeTasks(), repo, shell=shell, plan=plan)
        native.holdout_write(call("holdout_write", issue="i", change={"slug": "x"}), e)
        assert nobase["has"] is False


def test_a_second_writer_turn_replaces_only_the_tests_in_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    store = holdouts.store_dir(tmp_path, "x")
    two = [{"requirement": f"r{n}", "surface": "http", "covers": ["ac-1"], "code": f"# old {n}\n"}
           for n in (1, 2)]  # fmt: skip
    light.write_hidden(store, ["s"], two)

    class Again(FakeAgent):
        def run(self, call: StepCall) -> Result:
            self.calls.append(call)
            # reversed, and test-1 is changed too: only the asked id may be taken
            new = [{**t, "id": f"test-{n}", "requirement": "other", "code": f"# new {n}\n"}
                   for n, t in reversed(list(enumerate(two, 1)))]  # fmt: skip
            out = {"scenarios": [{"text": "s"}], "statesNone": "none", "tests": new}
            return Result(output=out)

    agent = Again()
    asked = {"kind": "repair", "issue": "Rate limit it", "change": {"slug": "x"},
             "tests": [{"id": "test-2"}]}  # fmt: skip
    res = native.holdout_rewrite(
        call("holdout_rewrite", **asked), env(agent, FakeTasks(), tmp_path)
    )
    assert res.output == {"rewritten": ["test-2"], "confirmed": []}
    texts = [f.read_text() for f in holdouts.tests(store)]
    assert texts[0] == light.render_test(two[0])  # code, requirement and covers untouched
    assert "# new 2" in texts[1] and "# requirement: other" in texts[1]
    again = {**asked, "tests": [{"id": "test-1"}, {"id": "test-2"}]}  # an id the answer repeats

    class Dup(Again):
        def run(self, call: StepCall) -> Result:
            res = super().run(call)
            assert res.output is not None
            res.output["tests"][1]["id"] = "test-2"
            return res

    res = native.holdout_rewrite(
        call("holdout_rewrite", **again), env(Dup(), FakeTasks(), tmp_path)
    )
    assert res.output == {"rewritten": [], "confirmed": ["test-1", "test-2"]}  # nothing taken
    assert "broken, not the product" in str(agent.calls[0].correction)
