"""Codex round 13: an unavailable agent stops native steps and the run, a resume re-runs a visit
that never completed, role settings merge over the defaults, the verifier knows what code checks,
and the light path wording."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from factory_engine import cli_go, config
from factory_engine.agents.parse import AgentRun
from factory_engine.agents.port import _result
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import load_flow
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.stepkit import native, publish, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell, FakeTasks
from factory_engine.store import MemoryStore
from factory_engine.tasks import Out
from tests.conftest import M1
from tests.test_executor import plan, with_evals
from tests.test_native import MS, SHA, FakeAgent, call, env
from tests.test_stepkit import doc, kit

LIMIT = "hit your 5-hour limit"


class Gone(FakeAgent):
    """An agent whose account is out of quota for the given roles."""

    def __init__(self, roles: set[str], outputs: dict[str, dict[str, Any] | None] | None = None):
        super().__init__(outputs)
        self.roles = roles

    def run(self, call: StepCall) -> Result:
        res = super().run(call)
        return Result(output=None, unavailable=LIMIT) if call.role in self.roles else res


# ---- 1. quota stops the whole run ----


def test_result_classifies_only_the_cli_error_never_stderr_or_text() -> None:
    quoted = AgentRun(text="case not logged in failed", error=None)
    assert _result(quoted, 0, "").unavailable == ""
    stderr = AgentRun(error="claude reported error_during_execution: boom")
    assert _result(stderr, 1, "FAIL: case not logged in failed").unavailable == ""
    assert _result(AgentRun(text="", error=None), 1, "Not logged in").unavailable == ""


def test_build_tasks_stops_at_an_unavailable_builder_without_finish(tmp_path: Path) -> None:
    tasks = FakeTasks({"runnable": Out(True, "T1")})
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "wt")
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    res = native.build_tasks(call("x", milestone=ms), env(Gone({"builder"}), tasks, tmp_path))
    assert res.unavailable == LIMIT and res.output is None
    assert "finish" not in tasks.cmds()


def test_builder_fix_stops_at_an_unavailable_builder_without_finish(tmp_path: Path) -> None:
    tasks = FakeTasks()
    tasks.replies["start"] = Out(True, "t", "started", tmp_path / "wt")
    res = native.builder_fix(
        call("x", milestone=MS, kind="builder", log="boom"), env(Gone({"builder"}), tasks, tmp_path)
    )
    assert res.unavailable == LIMIT and "finish" not in tasks.cmds()


CUT = "T1 could not be checked: stopped after 900 s: `npm test`"


@pytest.mark.parametrize("session", [False, True])
def test_a_hand_back_cut_off_stops_the_build_and_never_returns_to_the_builder(
    tmp_path: Path, session: bool
) -> None:
    tasks, agent = FakeTasks({"runnable": Out(True, "T1")}), FakeAgent()
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "wt")
    tasks.replies["finish"] = tasks.replies["finish_session"] = Out(False, CUT, "unavailable")
    tasks.replies["session_tasks"] = Out(True, "T1")
    ms = {"id": "M1", "tasks": [{"id": "T1", "files": ["a"]}], "session": session}
    res = native.build_tasks(call("x", milestone=ms), env(agent, tasks, tmp_path))
    assert res.unavailable == CUT and res.output is None  # the task stays open, nothing is judged
    assert len(agent.calls) == 1


def test_security_review_has_no_fallback_reviewer_for_an_unavailable_one(tmp_path: Path) -> None:
    agent = Gone({"security-codex"}, {"security-claude": {"sha": SHA, "findings": []}})
    res = native.security_review(call("x", milestone=MS), env(agent, FakeTasks(), tmp_path))
    assert res.unavailable == LIMIT
    assert len([c for c in agent.calls if c.role == "security-claude"]) == 1


def _blocked_for_quota() -> RunRecord:
    why = f"`build`: the agent is unavailable ({LIMIT}); resume the run then"
    return RunRecord(run_id="M2", flow="milestone", status="blocked", reason=why)


def test_a_milestone_blocked_for_quota_stops_the_run_with_no_partial_release(
    tmp_path: Path,
) -> None:
    ms = [{"id": "M1", "tasks": [{"id": "T1"}]}, {"id": "M2", "tasks": [{"id": "T2"}]}]

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        if key == "M2":
            return _blocked_for_quota()
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": ms, "continueOnOpen": True},
            subflow=sub, shell=FakeShell())  # fmt: skip
    res = native.run_flow(call("run_flow", flow="milestone"), e)
    assert res.unavailable == LIMIT and res.outcome is None  # not `partial`


def test_a_release_child_blocked_for_quota_blocks_the_parent(tmp_path: Path) -> None:
    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        return _blocked_for_quota()

    plan_ = {"milestones": [{"id": "M1"}], "shipping": {"integration": "integ"}}
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan_, subflow=sub, shell=FakeShell())
    res = native.run_flow(call("run_flow", flow="release"), e)
    assert res.unavailable == LIMIT and res.outcome is None


# ---- 2. resume re-runs a visit the quota interrupted ----


def test_resume_reruns_the_agent_of_a_visit_that_never_completed(defs: Any) -> None:
    gone = {"output": None, "unavailable": LIMIT}
    ports = ScriptedPorts({"build": ["done"], "suites": [gone, "passed"], "gate": ["passed"],
                           "verify": ["passed"], "ship": ["local"],
                           "refresh": ["clean"]})  # fmt: skip  # a built milestone takes the tip first
    ex = Executor(load_flow(M1 / "flows" / "milestone.yaml"), with_evals(defs), MemoryStore(),
                  ports.ports)  # fmt: skip
    ex.start(plan())
    assert ex.run().status == "blocked"
    ports.current["suites"] = {"outcome": "passed"}  # an eval that would say `holds` on nothing
    rec = ex.run(resume=True)
    assert rec.status == "done"
    assert len([c for c in ports.agent_calls() if c.step == "suites"]) == 2


# ---- 3. role defaults merge field by field ----


def test_the_roles_factory_init_writes_keep_the_default_models() -> None:
    roles = config.parse_roles(yaml.safe_load(cli_go.init_text("github")))
    assert roles["builder"].model == config.DEFAULT_ROLES["builder"].model == "sonnet"
    assert roles["security-codex"].kind == "codex" and roles["security-codex"].model is None


def test_a_lone_timeout_or_kind_keeps_the_default_model() -> None:
    roles = config.parse_roles({"roles": {"planner": {"deadline": 99}, "builder": {}}})
    assert roles["planner"].model == "opus" and roles["planner"].deadline == 99.0
    assert roles["builder"].model == "sonnet"
    own = config.parse_roles({"roles": {"builder": {"model": "opus"}}})
    assert own["builder"].model == "opus"


# ---- 4. the verifier knows what code checks ----


def test_the_verifier_gets_the_check_commands_and_the_changed_paths_none_covers(
    tmp_path: Path,
) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(
        "checks:\n  - {command: npm test, when: web}\n"
    )
    shell = FakeShell({"git rev-parse": (0, SHA + "\n"),
                       "git diff": (0, "web/a.ts\npipeline/p.py\nchanges/x/plan.md\n")})  # fmt: skip
    ins = verify.prepare(doc(milestones=[MS]), kit(FakeChange(), shell, tmp_path))
    got = ins["output"]["inputs"]
    assert got["checks"] == ["npm test"] and got["uncovered"] == ["pipeline/p.py"]
    assert "inputs.uncovered" in _prompt()


def _prompt() -> str:
    return (Path(verify.__file__).parent.parent / "steps" / "verifier" / "prompt.md").read_text()


# ---- 5. light path ----


def test_the_release_line_names_the_skipped_stations_and_promises_no_sampling() -> None:
    rel = {"tier": "low", "run": {"standards": False, "harden": False}}
    assert publish.skipped_line(rel) == "Not run on the low tier: harden, standards"


def test_architecture_check_stays_on_for_every_tier() -> None:
    low = config.DEFAULT_RISK["stations"]["low"]
    assert low["architecture-check"] == "on" and low["security"] == "off"
