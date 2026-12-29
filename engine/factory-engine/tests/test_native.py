"""Native steps with a fake agent and a fake 1.x port: the fan-out, the fix visit, the two
reviewers, and the milestone scheduler."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine.config import Role
from factory_engine.context import RunContext
from factory_engine.loader import SHIPPED, load_merged
from factory_engine.ports import Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeShell, FakeTasks
from factory_engine.stepkit.native import NativeEnv, NativeRouter
from factory_engine.stepkit.told import CHECKS_FAILED
from factory_engine.tasks import Out

SHA = "a" * 40
PLAN: dict[str, Any] = {"change": {"slug": "x", "planPath": "changes/x/plan.md"}}


class FakeAgent:
    def __init__(self, outputs: dict[str, dict[str, Any] | None] | None = None) -> None:
        self.calls: list[StepCall] = []
        self.outputs = outputs or {}
        self.lock = threading.Lock()
        self.live = 0
        self.peak = 0

    def run(self, call: StepCall) -> Result:
        with self.lock:
            self.calls.append(call)
            self.live += 1
            self.peak = max(self.peak, self.live)
        try:
            return Result(output=self.outputs.get(call.role or "", {"status": "built"}))
        finally:
            with self.lock:
                self.live -= 1


def env(agent: FakeAgent, tasks: FakeTasks, tmp: Path, **kw: Any) -> NativeEnv:
    def make(cwd: Path, plan: dict[str, Any], ms: str, m: dict[str, Any] | None) -> FakeTasks:
        tasks.asked.append((str(cwd), ms))
        return tasks

    return NativeEnv(
        ctx=RunContext(repo=tmp, run_id="r", worktree=tmp),
        agent=agent,
        plan={**PLAN, **kw.pop("plan", {})},
        shell=kw.pop("shell", FakeShell({"git rev-parse": (0, SHA)})),
        make_tasks=make,
        **kw,
    )


def call(name: str, **inputs: Any) -> StepCall:
    return StepCall("s", "run", name, 1, 1, inputs)


FAILED = CHECKS_FAILED
MS = {"id": "M1", "tasks": [{"id": f"T{n}", "files": [f"f{n}.py"]} for n in range(1, 5)]}


def test_build_tasks_runs_three_at_a_time_and_records_each_task_outcome(tmp_path: Path) -> None:
    tasks = FakeTasks()
    rounds = ["T1 T2 T3 T4", "T4", ""]
    tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / f"wt-{t}")

    def finish(t: str) -> Out:
        kind = "accepted" if t != "T2" else "nochange"
        tasks.recs.append({"t": kind, "M": "M1", "T": t})
        return Out(True, f"{t} done", kind)

    tasks.replies["finish"] = finish
    agent = FakeAgent()
    res = native.build_tasks(call("build_tasks", milestone=MS), env(agent, tasks, tmp_path))
    assert res.output is not None
    assert res.output["status"] == "done"
    assert res.output["tasks"] == {
        "T1": "accepted", "T2": "nochange", "T3": "accepted", "T4": "accepted",
    }  # fmt: skip
    assert len(agent.calls) == 4 and agent.peak <= native.PARALLEL
    assert {c.cwd for c in agent.calls} == {f"{tmp_path}/wt-T{n}" for n in range(1, 5)}
    assert all(c.role == "builder" for c in agent.calls)
    assert tasks.asked[0][1] == "M1" and "target" in tasks.cmds()


def test_a_task_the_gate_hands_to_the_owner_is_not_built_again(tmp_path: Path) -> None:
    tasks = FakeTasks({"runnable": Out(True, "T1")})  # integrity keeps it runnable
    tasks.replies["finish"] = Out(
        False,
        "T1 integrity: owner decision needed\nINTEGRITY FAIL protected path changed: x",
        "owner",
    )
    agent = FakeAgent()
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    res = native.build_tasks(call("x", milestone=ms), env(agent, tasks, tmp_path))
    assert len(agent.calls) == 1
    assert res.output is not None and "T1" in res.output["owner"]
    assert res.log.startswith("owner decision needed: T1: INTEGRITY FAIL protected path changed")


def test_a_blocked_builder_parks_the_task_with_its_reason_and_is_not_retried(
    tmp_path: Path,
) -> None:
    tasks = FakeTasks({"runnable": Out(True, "T1")})
    tasks.replies["finish"] = Out(
        False, "T1 blocked: the builder said blocked and committed nothing: needs M2", "blocked"
    )
    blocked = {"status": "blocked", "commits": [], "notes": "needs M2"}
    agent = FakeAgent({"builder": blocked})
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    res = native.build_tasks(call("x", milestone=ms), env(agent, tasks, tmp_path))
    assert len(agent.calls) == 1  # the same base blocks it again: no second visit
    assert tasks.said == [blocked]  # finish judges the builder's own word
    assert res.output is not None and res.output["status"] == "none"
    assert res.output["tasks"] == {"T1": "open"} and "needs M2" in res.output["blocked"]["T1"]
    assert "blocked, nothing built: T1 blocked" in res.log


def test_a_refused_pass_goes_back_to_the_builder_with_the_reason(tmp_path: Path) -> None:
    tasks = FakeTasks()
    rounds = ["T1", "T1", ""]
    tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))
    why = "T1 refused (retry 1 of 3):\nINTEGRITY FAIL outside task T1: x.tsbuildinfo"
    tasks.replies["finish"] = [Out(False, why, "refused"), Out(True, "T1 done", "accepted")]
    agent = FakeAgent()
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    res = native.build_tasks(call("x", milestone=ms), env(agent, tasks, tmp_path))
    assert len(agent.calls) == 2 and "refused" not in agent.calls[0].inputs  # defect 33
    assert "outside task T1: x.tsbuildinfo" in agent.calls[1].inputs["refused"]
    assert res.output is not None and res.output["owner"] == {}


def test_build_tasks_reports_partial_and_none_from_the_ledger(tmp_path: Path) -> None:
    tasks = FakeTasks({"runnable": Out(True, "")}, recs=[{"t": "accepted", "M": "M1", "T": "T1"}])
    res = native.build_tasks(call("x", milestone=MS), env(FakeAgent(), tasks, tmp_path))
    assert res.output is not None and res.output["status"] == "partial"
    assert res.log.startswith("T2 is still open, its last visit: none")
    assert res.output["reopenAt"] == "build"
    empty = FakeTasks({"runnable": Out(True, "")})
    res = native.build_tasks(call("x", milestone=MS), env(FakeAgent(), empty, tmp_path))
    assert res.output is not None and res.output["status"] == "none"


def test_the_stop_names_the_open_task_and_never_quotes_a_command(tmp_path: Path) -> None:
    said = "T2 refused:\nwaiting for your merge of https://github.com/o/r/pull/1"
    tasks = FakeTasks({"runnable": Out(True, "T2"), "finish": Out(False, said, "refused")},
                      recs=[{"t": "accepted", "M": "M1", "T": "T1"}])  # fmt: skip
    res = native.build_tasks(call("x", milestone=MS), env(FakeAgent(), tasks, tmp_path))
    assert res.output is not None and res.output["status"] == "partial"
    assert res.log.splitlines()[0] == "T2 is still open, its last visit: failed"
    assert "pull/1" in res.log  # below, for whoever reads the log


@pytest.mark.parametrize(("ready", "status"), [("", "waiting"), ("T2", "partial")])
def test_a_rest_that_only_waits_for_a_merge_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: str, status: str
) -> None:
    url = "https://github.com/o/r/pull/7"
    monkeypatch.setattr(native, "sync_needs", lambda *a: [url])
    tasks = FakeTasks({"runnable": Out(True, ready), "finish": Out(False, "T2 refused", "refused")},
                      recs=[{"t": "accepted", "M": "M1", "T": "T1"}])  # fmt: skip
    res = native.build_tasks(call("x", milestone=MS), env(FakeAgent(), tasks, tmp_path))
    assert res.output is not None and res.output["status"] == status
    assert (url in res.log.splitlines()[0]) == (status == "waiting")


def test_a_build_with_open_tasks_says_where_the_retry_starts(tmp_path: Path) -> None:
    open_ = FakeTasks({"runnable": Out(True, "")})
    res = native.build_tasks(call("x", milestone=MS), env(FakeAgent(), open_, tmp_path))
    assert res.output is not None and res.output["reopenAt"] == "build"
    done = FakeTasks({"runnable": Out(True, "")}, recs=[{"t": "accepted", "M": "M1", "T": "T1"}])
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    res = native.build_tasks(call("x", milestone=ms), env(FakeAgent(), done, tmp_path))
    assert res.output is not None and res.output["status"] == "done"
    assert "reopenAt" not in res.output


def test_a_retried_build_marks_the_retry_for_a_fresh_fix_budget(tmp_path: Path) -> None:
    tasks = FakeTasks({"runnable": Out(True, "")})
    native.build_tasks(call("x", milestone=MS, retry=True), env(FakeAgent(), tasks, tmp_path))
    assert {"t": "retry", "M": "M1"} in tasks.recs


def test_a_task_that_never_settles_is_not_dispatched_forever(tmp_path: Path) -> None:
    tasks = FakeTasks({"runnable": Out(True, "T1"), "finish": Out(False, "T1 refused", "refused")})
    agent = FakeAgent()
    native.build_tasks(call("x", milestone=MS), env(agent, tasks, tmp_path))
    assert len(agent.calls) == 2  # the same refusal came back: no third pass

    n = iter("abcdefgh")  # a different refusal each time still gets every try
    tasks.replies["finish"] = lambda t: Out(False, f"T1 refused: {next(n)}", "refused")
    agent = FakeAgent()
    native.build_tasks(call("x", milestone=MS), env(agent, tasks, tmp_path))
    assert len(agent.calls) == native.TASK_TRIES


def test_builder_fix_charges_the_budget_then_reports_exhausted(tmp_path: Path) -> None:
    spent = [{"t": "attempt", "kind": "gap", "M": "M1"}] * 6  # verify charged six failures
    tasks = FakeTasks(recs=list(spent))
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=MS, kind="gap", log="req-1 fails"), env(agent, tasks, tmp_path)
    )
    assert res.output is not None and res.output["status"] == "exhausted"
    assert agent.calls == [] and tasks.cmds() == []  # a verify failure is charged by verify, once
    tasks = FakeTasks({"attempt": Out(False, "builder failure 4", n=4, spent=True)})
    res = native.builder_fix(call("x", milestone=MS, kind="suites"), env(agent, tasks, tmp_path))
    assert res.output is not None and res.output["status"] == "exhausted"
    assert tasks.calls[0][1][0] == "builder"  # a failing suite is charged here, as the builder kind


def test_a_gate_failure_that_is_only_stale_suites_evidence_runs_no_builder(tmp_path: Path) -> None:
    tasks = FakeTasks()
    agent = FakeAgent()
    stale = f"{native.receipts.STALE_SUITES} bf2820cf"
    res = native.builder_fix(call("x", milestone=MS, kind="gate", log=stale),
                             env(agent, tasks, tmp_path))  # fmt: skip
    assert res.output is not None and res.output["status"] == "done" and res.output["attempt"] == 0
    assert agent.calls == [] and not any(c[0] == "attempt" for c in tasks.calls)  # none charged


def test_an_owner_retry_gives_the_next_fix_a_fresh_budget(tmp_path: Path) -> None:
    spent = [{"t": "attempt", "kind": "gap", "M": "M1"}] * 6  # exhausted before the retry
    tasks = FakeTasks(recs=[*spent, {"t": "retry", "M": "M1"}])
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=MS, kind="gap", log="req-1 fails"), env(agent, tasks, tmp_path)
    )
    assert res.log != "gap: budget spent" and len(agent.calls) == 1  # a builder turn ran


def test_a_retried_fix_step_records_the_retry_itself_where_no_build_step_runs(
    tmp_path: Path,
) -> None:
    """r3's release has no build or refresh step: an owner retry reached fix-suites, which kept
    charging the spent budget. The fix step now records the retry it was handed."""
    spent = [{"t": "attempt", "kind": "suites", "M": "M1"}] * 6
    tasks = FakeTasks(recs=list(spent))
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=MS, kind="suites", log="rust-fmt fails", retry=True),
        env(agent, tasks, tmp_path),
    )
    assert {"t": "retry", "M": "M1"} in tasks.recs
    assert res.log != "suites: budget spent" and len(agent.calls) == 1


def test_every_bug_round_is_charged_so_the_loop_parks_when_the_budget_is_spent(
    tmp_path: Path,
) -> None:
    # verify records a `gap` attempt for a bug; the repair must charge its own kind every round
    tasks = FakeTasks()

    def attempt(kind: str, what: str, task: str | None) -> Out:
        n = 1 + sum(1 for r in tasks.recs if r.get("kind") == kind)
        tasks.recs.append({"t": "attempt", "kind": kind, "M": "M1"})
        return Out(
            n <= native.RETRY_LIMIT[kind], f"{kind} {n}", n=n, spent=n > native.RETRY_LIMIT[kind]
        )

    tasks.replies["attempt"] = attempt
    agent = FakeAgent()
    statuses = []
    for _ in range(native.RETRY_LIMIT["builder"] + 1):
        tasks.recs.append({"t": "attempt", "kind": "gap", "M": "M1"})  # what verify writes
        res = native.builder_fix(
            call("x", milestone=MS, kind="bug", log="req-1 fails"), env(agent, tasks, tmp_path)
        )
        assert res.output is not None
        statuses.append(res.output["status"])
    assert statuses[-1] == "exhausted" and "exhausted" not in statuses[:-1]


def test_the_brief_marks_a_requirement_a_check_proves_as_needing_no_test(tmp_path: Path) -> None:
    marks = ["req-1 needs a test", "req-3 proved by the check `ci --cheap`: write no test for it"]
    tasks = FakeTasks()
    rounds = ["T1", ""]
    tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))
    tasks.replies["start"] = Out(True, "T1", "started", tmp_path / "wt", marks)
    agent = FakeAgent()
    native.build_tasks(call("x", milestone={"id": "M1", "tasks": [{"id": "T1"}]}),
                       env(agent, tasks, tmp_path))  # fmt: skip
    assert agent.calls[0].inputs["requirements"] == marks
    assert agent.calls[0].cwd == f"{tmp_path}/wt"


def test_builder_fix_runs_a_builder_in_a_gap_task_worktree(tmp_path: Path) -> None:
    tasks = FakeTasks(recs=[{"t": "attempt", "kind": "gap", "M": "M1"}] * 2)
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "g")
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=MS, kind="gap", log=f"{FAILED} req-1 fails"), env(agent, tasks, tmp_path)
    )
    assert res.output is not None
    # no round exists yet: the first is 1, whatever verify charged (integrity wants 1..n)
    assert res.output["task"] == "M1-gap1" and res.output["status"] == "done"
    files = ["f1.py", "f2.py", "f3.py", "f4.py"]  # the round's grant is a ledger record
    assert tasks.grants == [("gap", files, f"gap: {FAILED} req-1 fails", "M1-gap1")]
    tasks.round = 2  # the ledger now knows round 1
    again = native.builder_fix(
        call("x", milestone=MS, kind="gap", log="req-1 still fails"), env(agent, tasks, tmp_path)
    )
    assert again.output is not None and again.output["task"] == "M1-gap2"
    assert tasks.cmds() == ["start", "finish"] * 2  # verify had charged the gap rounds
    assert agent.calls[0].role == "builder" and agent.calls[0].cwd == f"{tmp_path}/g"
    tasks.replies["attempt"] = Out(True, "conflict failure 2", n=2)
    conflict = native.builder_fix(
        call("x", milestone=MS, kind="conflict"),
        env(agent, tasks, tmp_path, shell=FakeShell({"git rev-parse": (1, "")})),  # no MERGE_HEAD
    )
    assert conflict.output is not None and conflict.output["task"] == "M1-repair2"
    assert len(tasks.grants) == 2  # a conflict repair grants nothing


def test_a_fix_that_changes_nothing_stops_instead_of_looping(tmp_path: Path) -> None:
    tasks = FakeTasks({"finish": Out(True, "M1-gap1 no changes", "nochange")})
    res = native.builder_fix(
        call("x", milestone=MS, kind="bug", log=f"{FAILED} CHEAP FAIL: biome failed\nmore"),
        env(FakeAgent(), tasks, tmp_path),
    )
    assert res.output is not None and res.output["status"] == "exhausted"
    assert "changed nothing" in res.log and "CHEAP FAIL: biome failed" in res.log


def test_a_hidden_fix_that_changes_nothing_is_one_round_without_progress(tmp_path: Path) -> None:
    tasks = FakeTasks({"finish": Out(True, "M1-gap1 no changes", "nochange")})
    res = native.builder_fix(
        call("x", milestone=MS, kind="hidden", log="- hidden acceptance check failed: req-1"),
        env(FakeAgent(), tasks, tmp_path),
    )  # the flow re-runs the failed tests; hidden-tests parks after two rounds with no progress
    assert res.output is not None and res.output["status"] == "done"
    assert "changed nothing" in res.log


def test_a_review_fix_that_changes_nothing_goes_on_when_the_code_moved_since_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run nymphes-desktop-v1: the star bug was fixed by hand after final verify failed it. The
    builder found nothing to change, the round stopped, and the stale verdict parked the release."""
    verdict = [{"t": "verify", "M": "M1", "req": "req-1", "result": "FAIL", "codeSha": "old"}]
    for head, status in (("old", "exhausted"), ("new", "done")):
        monkeypatch.setattr(native, "code_sha", lambda *a, h=head: h)
        tasks = FakeTasks(
            {"finish": Out(True, "M1-gap1 no changes", "nochange")}, recs=list(verdict)
        )
        res = native.builder_fix(
            call("x", milestone=MS, kind="review", log="verify: req-1 fails"),
            env(FakeAgent(), tasks, tmp_path),
        )
        assert res.output is not None and res.output["status"] == status


def test_a_release_fix_round_owns_every_task_of_every_milestone(tmp_path: Path) -> None:
    # live run r12: final verify found a bug in M1/T1's next.config.ts; the round of the last
    # milestone owned only M2's files, so the builder made no commit and the release parked
    m1 = {"id": "M1", "tasks": [{"id": "T1", "files": ["next.config.ts"]}]}
    m2 = {"id": "M2", "tasks": [{"id": "T3", "files": ["app/page.tsx"]}]}
    tasks = FakeTasks()
    agent = FakeAgent()
    native.builder_fix(
        call("x", milestone=m2, milestones=[m1, m2], kind="bug",
             log=f"{FAILED} next.config.ts is wrong"),
        env(agent, tasks, tmp_path),
    )
    assert agent.calls[0].inputs["owned"] == ["app/page.tsx", "next.config.ts"]
    assert tasks.grants[0][:2] == ("gap", ["app/page.tsx", "next.config.ts"])
    alone = FakeAgent()  # a milestone run's round keeps its own milestone's files
    native.builder_fix(call("x", milestone=m2, kind="bug", log="x"), env(alone, tasks, tmp_path))
    assert alone.calls[0].inputs["owned"] == ["app/page.tsx"]


def test_every_release_builder_fix_gets_every_milestone() -> None:
    import yaml

    flow = Path(native.__file__).parents[1] / "flows/release.yaml"
    steps = yaml.safe_load(flow.read_text())["steps"]
    fixes = [s for s in steps if s.get("uses") == "builder-fix"]  # a parallel group has no `uses`
    assert fixes and all(s["with"].get("milestones") == "plan.milestones" for s in fixes)


def test_a_blocked_fix_carries_the_builders_reason_into_the_park(tmp_path: Path) -> None:
    tasks = FakeTasks({"finish": Out(True, "M1-gap1 no changes", "nochange")})
    said = {"status": "blocked", "commits": [], "notes": "needs next.config.ts, not owned"}
    res = native.builder_fix(
        call("x", milestone=MS, kind="bug", log="the finding"),
        env(FakeAgent({"builder": said}), tasks, tmp_path),
    )
    assert res.output is not None and res.output["status"] == "exhausted"
    assert "changed nothing" in res.log and "(blocked): needs next.config.ts, not owned" in res.log


def test_a_round_past_five_starts_like_any_other_the_flow_budgets_the_rounds(
    tmp_path: Path,
) -> None:  # defects 37 and 59: the number is the ledger's, the cap is the flow's maxVisits
    tasks = FakeTasks()
    tasks.round = 6
    res = native.builder_fix(
        call("x", milestone=MS, kind="gap", log="req-1 fails"), env(FakeAgent(), tasks, tmp_path)
    )
    assert res.output is not None and res.output["task"] == "M1-gap6"
    assert res.output["status"] == "done" and ("start", ("M1-gap6",)) in tasks.calls


def test_security_review_runs_both_reviewers_on_one_sha_in_parallel(tmp_path: Path) -> None:
    ok = {"sha": SHA, "findings": []}
    agent = FakeAgent({"security-claude": ok, "security-codex": ok})
    res = native.security_review(call("x", milestone=MS), env(agent, FakeTasks(), tmp_path))
    assert res.output is not None
    assert [r["reviewer"] for r in res.output["reviews"]] == list(native.REVIEWERS)
    assert {c.role for c in agent.calls} == set(native.REVIEWERS)
    assert all(c.inputs["candidate"] == SHA for c in agent.calls)


def test_security_review_falls_back_to_claude_and_voids_a_moved_tree(tmp_path: Path) -> None:
    agent = FakeAgent({"security-claude": {"sha": SHA, "findings": []}, "security-codex": None})
    res = native.security_review(call("x", milestone=MS), env(agent, FakeTasks(), tmp_path))
    assert res.output is not None
    codex = res.output["reviews"][1]
    assert (
        codex["findings"] == []
        and len([c for c in agent.calls if c.role == "security-claude"]) == 2
    )

    class Moving(FakeShell):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            self.calls.append(argv)
            return 0, f"{len(self.calls)}\n"

    res = native.security_review(
        call("x", milestone=MS), env(FakeAgent({}), FakeTasks(), tmp_path, shell=Moving())
    )
    assert res.output is not None and all(r["sha"] is None for r in res.output["reviews"])


def test_deps_follow_explicit_needs_and_task_needs() -> None:
    ms = [
        {"id": "M1", "tasks": [{"id": "T1"}]},
        {"id": "M2", "tasks": [{"id": "T2", "needs": ["T1"]}]},
        {"id": "M3", "tasks": [{"id": "T3"}]},
        {"id": "M4", "needs": ["M3"], "tasks": []},
    ]
    assert native.deps_of(ms) == {"M1": set(), "M2": {"M1"}, "M3": set(), "M4": {"M3"}}


def test_run_flow_runs_independent_milestones_together_and_dependents_after(tmp_path: Path) -> None:
    ms = [
        {"id": "M1", "tasks": [{"id": "T1"}]},
        {"id": "M2", "tasks": [{"id": "T2", "needs": ["T1"]}]},
        {"id": "M3", "risky": True, "tasks": [{"id": "T3"}]},  # high: the milestones stay apart
    ]
    ran: list[str] = []
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("milestones:\n  maxParallel: 2\n")
    both = threading.Barrier(2, timeout=5)  # M1 and M3 must be live at the same time

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        if key in ("M1", "M3"):
            both.wait()
        ran.append(key)
        assert plan["milestone"]["id"] == key
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(
        FakeAgent(),
        FakeTasks(),
        tmp_path,
        plan={"milestones": ms, "continueOnOpen": True},
        subflow=sub,
    )
    res = native.run_flow(call("run_flow", flow="milestone"), e)
    assert res.outcome == "done"
    assert ran.index("M2") > ran.index("M1") and sorted(ran) == ["M1", "M2", "M3"]


def test_run_flow_runs_the_detailed_prefix_then_parks_on_the_untasked_tail(tmp_path: Path) -> None:
    ms = [{"id": "M1", "tasks": [{"id": "T1"}]}, {"id": "M2"}, {"id": "M3", "tasks": []}]
    ran: list[str] = []

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        ran.append(key)
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": ms}, subflow=sub)
    res = native.run_flow(call("run_flow", flow="milestone"), e)
    assert ran == ["M1"] and res.outcome == "parked"  # never done: that would go on to the release
    assert res.log.splitlines()[0].startswith("M2, M3 without tasks")


def test_the_release_plan_carries_the_tier_the_plan_was_approved_at_and_no_rule_fields(
    tmp_path: Path,
) -> None:
    ms = [
        {"id": "M1", "tasks": [{"id": "T1", "files": ["a.py"], "rules": "none: old plan"}]},
        {"id": "M2", "risky": True, "tasks": [{"id": "T3", "files": ["b.py"]}]},  # high
    ]
    seen: dict[str, dict[str, Any]] = {}

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen[key] = plan
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": ms, "continueOnOpen": True},
            subflow=sub, shell=FakeShell())  # fmt: skip
    native.run_flow(call("run_flow", flow="release"), e)
    assert seen["release"]["plannedTier"] == "high" and "ruleConflicts" not in seen["release"]
    light = [{"id": "M1", "tasks": [{"id": "T1", "files": ["a.py"]}]}]
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": light}, subflow=sub,
            shell=FakeShell())  # fmt: skip
    native.run_flow(call("run_flow", flow="release"), e)
    assert seen["release"]["plannedTier"] != "high"


def test_a_parked_milestone_parks_only_itself_and_its_dependents(tmp_path: Path) -> None:
    ms = [
        {"id": "M1", "tasks": [{"id": "T1"}]},
        {"id": "M2", "tasks": [{"id": "T2", "needs": ["T1"]}]},
        {"id": "M3", "risky": True, "tasks": [{"id": "T3"}]},  # high: the milestones stay apart
    ]

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        return RunRecord(run_id=key, flow=flow, status="park" if key == "M1" else "done")

    e = env(
        FakeAgent(),
        FakeTasks(),
        tmp_path,
        plan={"milestones": ms, "continueOnOpen": True},
        subflow=sub,
    )
    res = native.run_flow(call("run_flow", flow="milestone"), e)
    assert res.outcome == "parked"  # the release waits for every milestone
    assert res.output is not None
    assert res.output["runs"] == {"M1": "park", "M2": "skipped", "M3": "done"}
    e = env(FakeAgent(), FakeTasks(), tmp_path, subflow=sub,
            plan={"milestones": ms, "continueOnOpen": True, "shipDone": True})  # fmt: skip
    assert native.run_flow(call("run_flow", flow="milestone"), e).outcome == "partial"


def test_release_runs_in_a_checkout_of_the_candidate_with_the_last_milestone(
    tmp_path: Path,
) -> None:
    seen: dict[str, Any] = {}

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen.update(flow=flow, milestone=plan["milestone"]["id"], key=key)
        return RunRecord(run_id=key, flow=flow, status="park")

    plan = {"milestones": [{"id": "M1"}, {"id": "M2"}], "shipping": {"integration": "integ"}}
    sh = FakeShell()
    tasks = FakeTasks()
    e = env(FakeAgent(), tasks, tmp_path, plan=plan, subflow=sub, shell=sh)
    res = native.run_flow(call("run_flow", flow="release"), e)
    assert tasks.cmds() == ["target"] and tasks.asked[0][1] == "M2"  # the release checkout's target
    assert res.outcome == "parked" and seen == {
        "flow": "release",
        "milestone": "M2",
        "key": "release",
    }
    assert any("refs/factory/x/integration" in a for c in sh.calls for a in c)


def test_a_release_after_a_parked_milestone_ships_only_the_finished_ones(tmp_path: Path) -> None:
    """f5: M2 parked, the release still keyed its receipts on M2 and failed on a branch that held
    M1 only. Now it releases M1 with M1's requirements; with nothing finished it parks."""
    seen: dict[str, Any] = {}

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen.update(milestone=plan["milestone"]["id"], reqs=plan["requirements"],
                    ids=[m["id"] for m in plan["milestones"]],
                    held=plan.get("withheldMilestones"))  # fmt: skip
        return RunRecord(run_id=key, flow=flow, status="done")

    plan = {"milestones": [{"id": "M1", "covers": ["req-1"]}, {"id": "M2", "covers": ["req-2"]}],
            "requirements": ["req-1", "req-2"], "shipping": {"integration": "integ"}}  # fmt: skip
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan, subflow=sub, shell=FakeShell())
    runs = {"M1": "done", "M2": "park"}
    res = native.run_flow(call("run_flow", flow="release", runs=runs), e)
    assert res.outcome == "done"
    assert seen["milestone"] == "M1" and seen["reqs"] == ["req-1"] and seen["ids"] == ["M1"]
    assert seen["held"] == {"M2": "park"}  # the PR body names what is left out, and why
    none = native.run_flow(
        call("run_flow", flow="release", runs={"M1": "park", "M2": "skipped"}), e
    )
    assert none.outcome == "parked"


def test_a_child_runs_open_items_reach_the_parent(tmp_path: Path) -> None:  # defect 65
    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        items = [{"id": "item-1", "step": "standards", "reason": "major a.ts:8 CQ-11"}]
        return RunRecord(run_id=key, flow=flow, status="done", items=items)

    plan = {
        "milestones": [{"id": "M1", "tasks": [{"id": "T1"}]}],
        "shipping": {"integration": "integ"},
    }
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan, subflow=sub, shell=FakeShell())
    for flow, key in (("release", "release"), ("milestone", "M1")):
        res = native.run_flow(call("run_flow", flow=flow), e)
        assert res.items == [{"step": f"{key}/standards", "reason": "major a.ts:8 CQ-11"}]


def test_the_router_dispatches_by_name_and_reports_an_unknown_step(tmp_path: Path) -> None:
    r = NativeRouter(env(FakeAgent(), FakeTasks(), tmp_path))
    assert "no native step" in r.run(call("ghost")).log


# ---- architecture-fix (D12) ----


def arch_call() -> StepCall:
    return StepCall(
        "fix-architecture", "run", "architecture_fix", 1, 1,
        {"milestone": MS, "findings": {"stale": ["Modules"], "missing": []}}, role="builder",
    )  # fmt: skip


def test_architecture_fix_commits_only_architecture_files_with_a_narrow_brief(
    tmp_path: Path,
) -> None:
    status = " M ARCHITECTURE.md\n?? docs/adr/0003-a-queue.md\n M src/app.py\n"
    shell = FakeShell({"git status": (0, status)})
    agent = FakeAgent()
    res = native.architecture_fix(arch_call(), env(agent, FakeTasks(), tmp_path, shell=shell))
    assert res.output is not None and res.output["status"] == "done"
    assert res.output["files"] == ["ARCHITECTURE.md", "docs/adr/0003-a-queue.md"]
    assert res.output["stray"] == ["src/app.py"]  # never committed
    brief = agent.calls[0].inputs
    assert brief["editOnly"] == [
        "ARCHITECTURE.md", "docs/ARCHITECTURE.md", "architecture.md", "docs/architecture.md",
        "AGENTS.md", "CLAUDE.md", "**/AGENTS.md", "**/CLAUDE.md", "docs/adr/**",
    ]  # fmt: skip
    assert agent.calls[0].role == "builder" and agent.calls[0].cwd == str(tmp_path)
    add = next(c for c in shell.calls if c[3:5] == ["add", "--"] or c[:2] == ["git", "add"])
    assert add[-2:] == ["ARCHITECTURE.md", "docs/adr/0003-a-queue.md"]
    assert any("commit" in c for c in shell.calls)


def test_architecture_fix_that_changes_nothing_is_exhausted_and_adds_no_item(
    tmp_path: Path,
) -> None:  # the executor keeps the check's findings, one item each (defect 74)
    shell = FakeShell({"git status": (0, " M src/app.py\n")})
    res = native.architecture_fix(arch_call(), env(FakeAgent(), FakeTasks(), tmp_path, shell=shell))
    assert res.output is not None and res.output["status"] == "exhausted"
    assert res.items == [] and "changed no architecture file" in res.log
    assert not any("commit" in c for c in shell.calls)


def _git(cwd: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_the_first_milestone_is_cut_from_the_approval_after_seeding_the_integration_ref(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit.kit import RealShell

    origin, repo = tmp_path / "origin", tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(repo))
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "seed",
    )
    _git(repo, "push", "-q", "origin", "main")
    approved = _git(repo, "rev-parse", "HEAD")
    e = NativeEnv(
        ctx=RunContext(repo=repo, run_id="r", worktree=repo),
        agent=FakeAgent(),
        plan={},
        shell=RealShell(),
    )
    ship = {"base": "main", "integration": "integration/x"}
    assert native.cut_ref(e, "s", ship, approved) == approved
    assert _git(repo, "rev-parse", "refs/factory/s/integration") == approved
    wt = native.ensure_worktree(e, "s", "M1", approved)
    assert (wt / ".git").exists()
    with pytest.raises(RuntimeError, match="failed"):
        native.ensure_worktree(e, "s", "M2", "refs/does/not/exist")


def test_without_continue_on_open_every_earlier_milestone_comes_first() -> None:
    ms = [{"id": "M1", "tasks": [{"id": "T1"}]}, {"id": "M2", "tasks": [{"id": "T2"}]}]
    assert native.deps_of(ms) == {"M1": set(), "M2": set()}
    assert native.deps_of(ms, ordered=True) == {"M1": set(), "M2": {"M1"}}


def test_the_release_runs_in_the_last_milestone_checkout_when_it_holds_the_candidate(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit.kit import RealShell

    origin, repo = tmp_path / "origin", tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(repo))
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "s",
    )
    tip = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/factory/s/integration", tip)
    _git(
        repo,
        "worktree",
        "add",
        "-q",
        "-b",
        "milestone/s-M2",
        str(repo / ".worktrees" / "s-M2"),
        tip,
    )
    tasks = FakeTasks()
    e = NativeEnv(
        ctx=RunContext(repo=repo, run_id="r", worktree=repo),
        agent=FakeAgent(),
        plan={},
        shell=RealShell(),
        make_tasks=lambda cwd, plan, ms, m: tasks,
    )
    c = call("run_flow", flow="release")
    assert native.release_checkout(e, c, "s", "M2", "refs/factory/s/integration") == (
        repo / ".worktrees" / "s-M2"
    )
    assert tasks.calls == []  # its own state stays: no new target
    # the release fixed something in that checkout: a resume keeps it (run 8 lost its doc fix)
    own = repo / ".worktrees" / "s-M2"
    _git(own, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty",
         "-m", "factory: update ARCHITECTURE.md and ADRs")  # fmt: skip
    assert native.release_checkout(e, c, "s", "M2", "refs/factory/s/integration") == own
    assert tasks.calls == []


# ---- builder-fix on a base merge in progress (defect 63) ----


class Resolver(FakeAgent):
    """A builder that writes `files` into the checkout and commits the merge."""

    def __init__(self, files: dict[str, str]) -> None:
        super().__init__()
        self.files = files

    def run(self, call: StepCall) -> Result:
        cwd = Path(call.cwd or ".")
        for name, text in self.files.items():
            (cwd / name).write_text(text)
        _git(cwd, "add", "-A")
        _git(cwd, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--no-edit")
        return super().run(call)


def _conflicted_merge(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    (repo / "app.py").write_text("x = 1\n")
    (repo / "lib").mkdir()
    (repo / "lib/other.py").write_text("y = 1\n")
    _git(repo, "add", "-A")
    _git(repo, *ident, "commit", "-qm", "base")
    _git(repo, "checkout", "-qb", "candidate")
    (repo / "app.py").write_text("x = 2\n")
    _git(repo, *ident, "commit", "-qam", "candidate")
    _git(repo, "checkout", "-q", "main")
    (repo / "app.py").write_text("x = 3\n")
    _git(repo, *ident, "commit", "-qam", "moved")
    _git(repo, "checkout", "-q", "candidate")
    import subprocess

    subprocess.run(["git", "-C", str(repo), *ident, "merge", "-q", "main"], capture_output=True)
    return repo


@pytest.mark.parametrize(
    ("files", "status"),
    [
        ({"app.py": "x = 3\n"}, "done"),
        ({"app.py": "x = 3\n", "lib/other.py": "y = 2\n"}, "failed"),  # beyond the conflict
    ],
)
def test_a_base_merge_is_resolved_in_place_and_code_checks_the_result(
    tmp_path: Path, files: dict[str, str], status: str
) -> None:
    from factory_engine.stepkit.kit import RealShell

    repo = _conflicted_merge(tmp_path)
    tasks = FakeTasks()
    e = env(Resolver(files), tasks, repo, shell=RealShell())
    c = StepCall("fix-sync", "run", "builder_fix", 1, 1,
                 {"milestone": {"id": "M1", "tasks": []}, "kind": "conflict", "log": "conflicts",
                  "conflicted": ["app.py"]}, cwd=str(repo))  # fmt: skip
    res = native.builder_fix(c, e)
    assert res.output is not None and res.output["status"] == status, res.log
    assert tasks.calls == []  # no attempt, start or finish: the flow's maxVisits is the budget


def test_a_base_merge_left_open_is_not_done(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    repo = _conflicted_merge(tmp_path)
    c = StepCall("fix-sync", "run", "builder_fix", 1, 1,
                 {"milestone": {"id": "M1"}, "kind": "conflict"}, cwd=str(repo))  # fmt: skip
    res = native.builder_fix(c, env(FakeAgent(), FakeTasks(), repo, shell=RealShell()))
    assert res.output is not None and res.output["status"] == "failed"
    assert "still in progress" in res.log


def test_the_prompt_tells_the_builder_to_read_the_agent_files_of_its_folders() -> None:
    text = (SHIPPED / "steps/build-tasks/prompt.md").read_text()
    assert "brief's `agentFiles`" in text and "follow them" in text


# ---- C2: finding-scoped repair files, the ARCH-FIX signal ----

TWO = [
    {"id": "M1", "tasks": [{"id": "T1", "files": ["src/a.ts", "lib/"]}]},
    {"id": "M2", "tasks": [{"id": "T2", "files": ["src/c.ts"]}]},
]


def test_a_release_round_owns_its_own_files_plus_the_paths_the_findings_name(
    tmp_path: Path,
) -> None:
    files, note = native.round_files(
        TWO[1], TWO, "bug: src/a.ts:12 returns 0; see lib/x.ts", tmp_path
    )
    assert files == ["lib/", "lib/x.ts", "src/a.ts", "src/c.ts"] and note == ""  # T1, whole


def test_a_finding_owns_the_whole_task_that_owns_the_path_it_names(tmp_path: Path) -> None:
    ms = [
        {"id": "M1", "tasks": [{"id": "T1", "files": ["src/x.ts", "package.json", "pnpm-lock.yaml"]},
                               {"id": "T2", "files": ["src/y.ts"]}]},
        {"id": "M2", "tasks": [{"id": "T3", "files": ["src/c.ts"]}]},
    ]  # fmt: skip
    files, _ = native.round_files(ms[1], ms, "major src/x.ts:3 parses nothing", tmp_path)
    assert files == ["package.json", "pnpm-lock.yaml", "src/c.ts", "src/x.ts"]  # not T2's file


def test_a_round_whose_findings_name_no_path_falls_back_to_its_own_files_and_says_so(
    tmp_path: Path,
) -> None:
    files, note = native.round_files(TWO[1], TWO, "the page is blank", tmp_path)
    assert files == ["src/c.ts"] and "own files only" in note


def test_a_milestone_run_keeps_its_own_files_without_a_note(tmp_path: Path) -> None:
    assert native.round_files(TWO[0], None, "src/c.ts is wrong", tmp_path) == (
        ["lib/", "src/a.ts"],
        "",
    )


def test_architecture_fix_grants_the_files_it_changed_in_the_ledger_not_the_plan(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "changes" / "x" / "plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("# plan\n")
    shell = FakeShell({"git status": (0, " M ARCHITECTURE.md\n M AGENTS.md\n")})
    tasks = FakeTasks()
    e = env(FakeAgent(), tasks, tmp_path, shell=shell)
    native.architecture_fix(arch_call(), e)
    assert [g[:2] for g in tasks.grants] == [("arch", ["ARCHITECTURE.md", "AGENTS.md"])]
    assert plan.read_text() == "# plan\n"  # the engine never writes plan.md during a run
    assert not any(str(plan) in " ".join(c) for c in shell.calls)


def test_a_finding_that_names_a_file_no_task_owns_grants_it_in_a_milestone_run(
    tmp_path: Path,
) -> None:  # eval: the header had to be set at the routing layer, which no task owned
    plan = [*TWO, {"id": "M3", "tasks": [{"id": "T4", "files": ["src/z.ts"]}]}]
    log = "major src/routes.ts:12 sets no header\nminor src/z.ts:3 unused"
    files, note = native.round_files(TWO[0], None, log, tmp_path, plan)
    assert files == ["lib/", "src/a.ts", "src/routes.ts"] and note == ""
    # src/z.ts belongs to another milestone's task: a milestone run does not get it


def test_the_fix_touches_entries_of_a_finding_are_named_files_too(tmp_path: Path) -> None:
    log = "major src/a.ts:4 no header (the fix touches src/routes.ts, config/app.yml)"
    files, _ = native.round_files(TWO[0], None, log, tmp_path, TWO)
    assert files == ["config/app.yml", "lib/", "src/a.ts", "src/routes.ts"]


def test_free_text_and_globs_grant_nothing(tmp_path: Path) -> None:
    log = "the page is blank, see src/routes.ts\nmajor src/*.ts:1 everything\nmajor ../x.ts a"
    files, _ = native.round_files(TWO[0], None, log, tmp_path, TWO)
    assert files == ["lib/", "src/a.ts"]


def test_every_review_log_shape_reaches_the_same_rule() -> None:
    from factory_engine.stepkit.findings import format_finding

    f = {
        "severity": "major",
        "file": "src/routes.ts",
        "line": 9,
        "message": "x",
        "files": ["a/b.ts"],
    }
    assert native.explicit_files(format_finding(f)) == ["src/routes.ts", "a/b.ts"]
    assert native.explicit_files("req-1 FAIL: src/routes.ts is wrong") == []


# ---- C2: baseMoved ignores a base that only moved the run's own folder and specs/ ----


def _moved(tmp: Path, *files: str) -> bool:
    import subprocess

    def git(*a: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=tmp, check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip

    tmp.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main")
    (tmp / "a.txt").write_text("a")
    git("add", ".")
    git("commit", "-qm", "base")
    fork = git("rev-parse", "HEAD")
    for f in files:
        (tmp / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp / f).write_text("x")
    git("add", ".")
    git("commit", "-qm", "moved", "--allow-empty")
    from factory_engine.stepkit.kit import RealShell

    e = env(FakeAgent(), FakeTasks(), tmp, shell=RealShell(), plan={"change": {"slug": "x"}})
    return native.base_moved(e, {"base": "main"}, fork)


def test_a_base_that_moved_only_the_runs_own_evidence_does_not_run_the_premise_check(
    tmp_path: Path,
) -> None:
    assert _moved(tmp_path, "changes/x/evidence/M1/v.md", "changes/x/notes.md") is False


def test_a_base_that_moved_specs_a_delta_or_the_plan_still_runs_the_premise_check(
    tmp_path: Path,
) -> None:
    assert _moved(tmp_path / "a", "specs/s.md") is True  # a spec can be a runtime contract
    assert _moved(tmp_path / "b", "changes/x/delta.md") is True
    assert _moved(tmp_path / "c", "changes/x/plan.md") is True  # no readable same plan block
    assert _moved(tmp_path / "d", "changes/x/evidence/v.md", "specs/s.md") is True


def test_a_base_that_moved_code_or_another_changes_folder_still_does(tmp_path: Path) -> None:
    assert _moved(tmp_path / "a", "changes/x/plan.md", "src/app.py") is True
    assert _moved(tmp_path / "b", "changes/other/plan.md") is True


def test_a_milestone_is_cut_on_its_own_branch_from_a_base_only_origin_has(tmp_path: Path) -> None:
    """f5: for a branch only origin has, `git worktree add -b` checked out a local copy of the base
    itself, and the milestone's merges landed on the base branch."""
    import subprocess
    from types import SimpleNamespace

    from factory_engine.stepkit.kit import RealShell

    def git(cwd: Path, *a: str) -> str:
        return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True,
                              check=True).stdout.strip()  # fmt: skip

    up, down = tmp_path / "up", tmp_path / "down"
    up.mkdir()
    git(up, "init", "-q")
    git(up, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a")
    git(up, "branch", "eval/base")
    git(tmp_path, "clone", "-q", str(up), str(down))
    git(down, "switch", "-q", "-c", "eval/run-base", "origin/eval/base")
    env = SimpleNamespace(ctx=SimpleNamespace(repo=down, run_id="r"), shell=RealShell())
    wt = native.ensure_worktree(env, "s", "M1", "eval/base")  # type: ignore[arg-type]
    assert git(wt, "branch", "--show-current") == "milestone/s-M1"
    assert not git(down, "branch", "--list", "eval/base")  # no local copy of the base was made


def test_the_plan_ships_against_the_branch_it_runs_on_when_origin_has_it(tmp_path: Path) -> None:
    """f5: a run base pushed under its own name was planned against its upstream instead."""
    import subprocess

    from factory_engine.cli_plan import base_branch

    def git(cwd: Path, *a: str) -> None:
        subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True)

    up, down = tmp_path / "up", tmp_path / "down"
    up.mkdir()
    git(up, "init", "-q", "-b", "main")
    git(up, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "a")
    git(up, "branch", "eval/base")
    git(tmp_path, "clone", "-q", str(up), str(down))
    git(down, "switch", "-q", "-c", "eval/run-base", "origin/eval/base")
    assert base_branch(down, "HEAD") == "eval/base"  # origin has no eval/run-base yet
    git(down, "push", "-q", "origin", "HEAD:refs/heads/eval/run-base")
    assert base_branch(down, "HEAD") == "eval/run-base"
    git(down, "switch", "-q", "main")
    assert base_branch(down, "HEAD") == "main"
    assert base_branch(down, "origin/release") == "release"


GOOD = {"req": "req-1", "command": "curl -s :8080/x", "observed": "200 ok", "result": "pass"}


def test_a_built_task_records_its_valid_evidence_and_drops_malformed_entries(
    tmp_path: Path,
) -> None:
    tasks = FakeTasks()
    tasks.replies["runnable"] = lambda *a: Out(True, "T1" if not tasks.recs else "")

    shell = FakeShell({"git rev-parse": (0, SHA)})

    def finish(t: str) -> Out:  # an accepted task's worktree is gone afterwards
        tasks.recs.append({"t": "accepted", "M": "M1", "T": t})
        shell.replies["git rev-parse"] = (1, "[Errno 2] No such file or directory")
        return Out(True, "done", "accepted")

    tasks.replies["finish"] = finish
    bad = [{"req": "req-2", "command": "x", "observed": "", "result": "PASS"}, "junk",
           {**GOOD, "result": "MAYBE"}]  # fmt: skip
    agent = FakeAgent({"builder": {"status": "built", "evidence": [GOOD, *bad]}})
    res = native.build_tasks(
        call("x", milestone={"id": "M1", "tasks": [{"id": "T1"}]}),
        env(agent, tasks, tmp_path, shell=shell),
    )
    ev = [r for r in tasks.recs if r["t"] == "evidence"]
    assert len(ev) == 1 and ev[0]["result"] == "PASS" and ev[0]["T"] == "T1"
    assert ev[0]["sha"] == SHA  # the task head, read before finish removed the worktree
    assert "evidence: 1 recorded, 3 dropped" in res.log


def test_a_missing_evidence_list_is_recorded_as_none_and_never_fails(tmp_path: Path) -> None:
    tasks = FakeTasks({"runnable": Out(True, "")})
    tasks.recs.clear()
    assert "none from the builder" in native.record_evidence(
        tasks, {"evidence": []}, "M1", "T1", SHA
    )
    assert tasks.recs == []


def test_the_release_is_risky_when_any_released_milestone_is_not_only_the_last(
    tmp_path: Path,
) -> None:
    seen: list[Any] = []

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen.append(plan["risky"])
        return RunRecord(run_id=key, flow=flow, status="done")

    def release(milestones: list[dict[str, Any]]) -> None:
        plan = {"milestones": milestones, "shipping": {"integration": "integ"}}
        e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan, subflow=sub, shell=FakeShell())
        native.run_flow(call("run_flow", flow="release"), e)

    release([{"id": "M1", "risky": True}, {"id": "M2"}])
    release([{"id": "M1"}, {"id": "M2", "guards": [{"pattern": "x"}]}])
    release([{"id": "M1", "guards": []}, {"id": "M2", "risky": False}])
    assert seen == [True, True, False]


def test_the_security_review_is_briefed_with_every_released_milestones_rule_and_guards(
    tmp_path: Path,
) -> None:
    ok = {"sha": SHA, "findings": []}
    agent = FakeAgent({"security-claude": ok, "security-codex": ok})
    guards = [{"pattern": "eval\\("}]
    milestones = [{"id": "M1", "rule": "no-eval", "guards": guards, "tasks": [{"id": "T1"}]},
                  {"id": "M2", "tasks": []},
                  {"id": "M3", "risky": True, "rule": "authz"}]  # fmt: skip
    native.security_review(
        call("x", milestone=milestones[-1], milestones=milestones),
        env(agent, FakeTasks(), tmp_path),
    )
    briefed = agent.calls[0].inputs["milestones"]
    assert briefed == [{"id": "M1", "rule": "no-eval", "guards": guards},
                       {"id": "M3", "rule": "authz"}]  # fmt: skip


@pytest.mark.parametrize(
    "config, expected",
    [
        ("", False),
        ("tests: {namesRequirement: true}", True),
        ("tests: {namesRequirement: false}", False),
    ],
)
def test_the_builder_briefs_carry_names_requirement_from_factory_yaml(
    tmp_path: Path, config: str, expected: bool
) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text(config + "\n")
    leg = FakeTasks({"runnable": Out(True, "T1"), "finish": Out(False, "T1 x", "owner")})
    agent = FakeAgent()
    native.build_tasks(
        call("x", milestone={"id": "M1", "tasks": [{"id": "T1", "files": ["a.py"]}]}),
        env(agent, leg, tmp_path),
    )
    assert agent.calls[0].inputs["namesRequirement"] is expected
    fix_tasks = FakeTasks()
    fix_tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "g")
    fix = FakeAgent()
    native.builder_fix(
        call("x", milestone=MS, kind="gap", log="req-1 fails"), env(fix, fix_tasks, tmp_path)
    )
    assert fix.calls[0].inputs["namesRequirement"] is expected


def test_a_refused_fix_pass_is_retried_once_with_the_refusal_and_lands(tmp_path: Path) -> None:
    tasks = FakeTasks()
    why = "M1-gap1 refused (retry 1 of 3):\nINTEGRITY FAIL outside task M1-gap1: ARCHITECTURE.md"
    tasks.replies["finish"] = [Out(False, why, "refused", n=1), Out(True, "done", "accepted")]
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=MS, kind="review", log="fix it"), env(agent, tasks, tmp_path)
    )
    assert len(agent.calls) == 2 and "refused" not in agent.calls[0].inputs
    assert "outside task M1-gap1: ARCHITECTURE.md" in agent.calls[1].inputs["refused"]
    assert res.output is not None and res.output["status"] == "done"


def test_a_second_refused_fix_pass_fails_with_no_third_call(tmp_path: Path) -> None:
    tasks = FakeTasks({"finish": Out(False, "refused again", "refused", n=1)})
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=MS, kind="review", log="fix it"), env(agent, tasks, tmp_path)
    )
    assert len(agent.calls) == 2 and tasks.cmds().count("finish") == 2
    assert res.output is not None and res.output["status"] == "failed"


# ---- the hidden-test writer: a bad answer never blocks the run ----

STORY = {"text": "Scenario 1: list.\n1. GET /things.\n2. The response is 200.\n3. It holds a list."}
TEST = {
    "requirement": "listing things answers 200",
    "surface": "http",
    "covers": ["ac-1"],
    "code": "raise SystemExit(0)",
}


class Writer(FakeAgent):
    def __init__(self, *answers: dict[str, Any] | None) -> None:
        super().__init__()
        self.answers = list(answers)

    def run(self, call: StepCall) -> Result:
        self.calls.append(call)
        return Result(output=self.answers.pop(0))


def write_hidden(agent: Writer, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> Result:
    monkeypatch.setenv("HOME", str(tmp / "home"))
    plan = {"change": {"slug": "x"}}
    return native.holdout_write(
        call("p", issue="an issue", change=plan["change"]), env(agent, FakeTasks(), tmp)
    )


def test_a_writer_that_returns_numbered_prose_scenarios_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(
        {
            "scenarios": [STORY, STORY],
            "statesNone": "the issue names no state",
            "tests": [TEST, TEST],
        }
    )
    res = write_hidden(agent, tmp_path, monkeypatch)
    assert (res.outcome, res.output) == ("written", {"written": 2})  # the count of runnable tests
    assert agent.calls[0].schema == native.WRITER_SCHEMA  # the writer is told its own shape


def test_a_writer_whose_tests_have_no_code_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = {
        "scenarios": [STORY],
        "statesNone": "the issue names no state",
        "tests": [{**TEST, "code": " "}],
    }
    agent = Writer(
        empty, {"scenarios": [STORY], "statesNone": "the issue names no state", "tests": [TEST]}
    )
    res = write_hidden(agent, tmp_path, monkeypatch)
    assert res.outcome == "written" and "no test has code" in (agent.calls[1].correction or "")


def test_an_invalid_writer_answer_is_asked_again_with_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer(
        {"scenarios": "none", "tests": []},
        {"scenarios": [STORY], "statesNone": "the issue names no state", "tests": [TEST]},
    )
    res = write_hidden(agent, tmp_path, monkeypatch)
    assert res.outcome == "written"
    assert "is not of type 'array'" in (agent.calls[1].correction or "")


def test_a_writer_invalid_twice_lets_the_run_go_on_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Writer({"scenarios": [], "tests": []}, {"checks": ["x"]})
    res = write_hidden(agent, tmp_path, monkeypatch)
    assert res.outcome == "refused" and len(agent.calls) == 2
    assert res.output is not None and res.output["failure"].startswith(
        "hidden checks: writer failed ("
    )


def test_a_refused_writer_routes_to_the_release_not_to_blocked() -> None:
    flow = load_merged(SHIPPED / "flows" / "change.yaml")[0]
    holdouts = next(s for s in flow.steps if s.id == "holdouts")
    assert holdouts.next["refused"] == "release"


def test_run_flow_does_not_rebuild_a_milestone_the_ledger_holds_merged(tmp_path: Path) -> None:
    """An adopted 1.x run: M1 was built and merged, so only M2 (which needs M1) starts."""
    import subprocess

    from factory_engine import ledger

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rec in (
        {"t": "accepted", "M": "M1", "T": "T1"},
        {"t": "merged", "kind": "milestone", "M": "M1", "sha": "abc"},
    ):
        ledger.add(tmp_path, "change", rec)
    ms = [
        {"id": "M1", "tasks": [{"id": "T1"}]},
        {"id": "M2", "needs": ["M1"], "tasks": [{"id": "T2"}]},
    ]
    ran: list[str] = []

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        ran.append(key)
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": ms}, subflow=sub)
    res = native.run_flow(call("run_flow", flow="milestone"), e)
    assert ran == ["M2"] and res.outcome == "done"


# ---- adopted 1.x runs: the cut with the approved code, branches 1.x left behind ----


def _commit(repo: Path, files: dict[str, str], msg: str) -> str:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _adopted(tmp_path: Path, approved_files: dict[str, str]) -> tuple[NativeEnv, str, str]:
    """main moved on after the approved commit was cut from the first one."""
    from factory_engine.stepkit.kit import RealShell

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    first = _commit(repo, {"a.txt": "1"}, "first")
    _git(repo, "checkout", "-q", "-b", "plan/x")
    approved = _commit(repo, approved_files, "approved")
    _git(repo, "checkout", "-q", "main")
    _commit(repo, {"b.txt": "2"}, "main moved")
    e = NativeEnv(
        ctx=RunContext(repo=repo, run_id="r", worktree=repo),
        agent=FakeAgent(),
        plan={},
        shell=RealShell(),
    )
    assert first
    return e, approved, repo.name


def test_an_approved_commit_with_code_is_merged_into_the_cut(tmp_path: Path) -> None:
    e, approved, _ = _adopted(tmp_path, {"scripts/run.sh": "x", "changes/x/plan.md": "p"})
    cut = native.cut_ref(e, "x", {"base": "main"}, approved)
    repo = e.ctx.repo
    assert cut != _git(repo, "rev-parse", "main")
    parents = _git(repo, "rev-list", "--parents", "-n1", cut).split()[1:]
    assert parents == [_git(repo, "rev-parse", "main"), approved]
    assert _git(repo, "show", f"{cut}:scripts/run.sh") == "x"
    assert _git(repo, "show", f"{cut}:b.txt") == "2"


def test_an_approved_commit_with_only_its_folder_cuts_from_the_base(tmp_path: Path) -> None:
    e, approved, _ = _adopted(tmp_path, {"changes/x/plan.md": "p", "docs/adr/1.md": "a"})
    assert native.cut_ref(e, "x", {"base": "main"}, approved) == "main"


def test_a_conflicting_approved_commit_names_the_files(tmp_path: Path) -> None:
    e, approved, _ = _adopted(tmp_path, {"b.txt": "other"})
    with pytest.raises(RuntimeError, match="b.txt"):
        native.cut_ref(e, "x", {"base": "main"}, approved)


def _left(e: NativeEnv, branch: str) -> None:
    _git(e.ctx.repo, "branch", branch, "HEAD~1")  # an ancestor of main's tip


def test_an_existing_branch_behind_the_cut_is_fast_forwarded(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    _left(e, "milestone/x-M2b")
    wt = native.ensure_worktree(e, "x", "M2b", "main")
    assert wt == e.ctx.repo / ".worktrees" / "x-M2b"
    assert _git(wt, "rev-parse", "HEAD") == _git(e.ctx.repo, "rev-parse", "main")


def test_an_existing_branch_keeps_its_own_commits_and_gains_the_cut(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    _left(e, "milestone/x-M5")
    _git(e.ctx.repo, "worktree", "add", "-q", str(tmp_path / "w"), "milestone/x-M5")
    mine = _commit(tmp_path / "w", {"t10.txt": "done"}, "factory-merge: x-M5-T10")
    _git(e.ctx.repo, "worktree", "remove", "--force", str(tmp_path / "w"))
    wt = native.ensure_worktree(e, "x", "M5", "main")
    assert _git(wt, "merge-base", "--is-ancestor", mine, "HEAD") == ""
    assert (wt / "t10.txt").exists() and (wt / "b.txt").exists()


def test_an_existing_branch_checked_out_elsewhere_is_reused_there(tmp_path: Path) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    _left(e, "milestone/x-M5")
    old = e.ctx.repo / ".worktrees" / "milestone-x-M5"
    _git(e.ctx.repo, "worktree", "add", "-q", str(old), "milestone/x-M5")
    wt = native.ensure_worktree(e, "x", "M5", "main")
    assert wt.resolve() == old.resolve()
    assert (wt / "b.txt").exists()
    (old / "dirty.txt").write_text("x")
    _git(e.ctx.repo, "branch", "milestone/x-M6", "HEAD~1")
    _git(
        e.ctx.repo, "worktree", "add", "-q", str(e.ctx.repo / ".worktrees" / "d"), "milestone/x-M6"
    )
    (e.ctx.repo / ".worktrees" / "d" / "dirty.txt").write_text("x")
    with pytest.raises(RuntimeError, match="uncommitted"):
        native.ensure_worktree(e, "x", "M6", "main")


def test_a_stopped_partial_release_sends_the_owners_retry_back_to_the_parked_milestones(
    tmp_path: Path,
) -> None:
    """r2: M1 shipped, M2 and M4 stayed parked through every retry of the release, which only
    reran the release. A release that stops while a milestone is parked reopens at `milestones`."""

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        return RunRecord(run_id=key, flow=flow, status=sub.status)  # type: ignore[attr-defined]

    plan = {"milestones": [{"id": "M1", "covers": ["req-1"]}, {"id": "M2", "covers": ["req-2"]}],
            "requirements": ["req-1", "req-2"], "shipping": {"integration": "integ"}}  # fmt: skip
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan, subflow=sub, shell=FakeShell())
    runs = {"M1": "done", "M2": "park"}
    sub.status = "park"  # type: ignore[attr-defined]
    stopped = native.run_flow(call("run_flow", flow="release", runs=runs), e)
    assert stopped.output is not None and stopped.output["reopenAt"] == "milestones"
    sub.status = "done"  # type: ignore[attr-defined]
    shipped = native.run_flow(call("run_flow", flow="release", runs=runs), e)
    assert shipped.output is not None and "reopenAt" not in shipped.output
    sub.status = "park"  # type: ignore[attr-defined]
    whole = native.run_flow(call("run_flow", flow="release", runs={"M1": "done", "M2": "done"}), e)
    assert whole.output is not None and "reopenAt" not in whole.output


def test_a_granted_finding_makes_every_file_it_names_the_fix_rounds(tmp_path: Path) -> None:
    from factory_engine.questions import public_reason
    from tests.test_fix_round_scope import ITEM_123

    ms = [{"id": "M1", "tasks": [{"id": "T1", "files": ["src/app/App.tsx", "src/app/main.tsx"]}]},
          {"id": "M2", "tasks": [{"id": "T2", "files": ["src/ui/patterns/AppHeader/AppHeader.tsx"]}]}]  # fmt: skip
    files, _ = native.round_files(ms[1], ms, public_reason(ITEM_123), tmp_path, ms)
    assert "src/app/App.tsx" in files and "src/screens/panel/Panel.tsx" in files
    # a file:line the message cites is named too, and a file no task owns is granted by it
    log = "major src/a.ts:1 the live header is the inline one in src/app/Shell.tsx:74, not this"
    files, _ = native.round_files(ms[1], ms, log, tmp_path, ms)
    assert "src/app/Shell.tsx" in files


def test_the_fix_brief_points_at_the_boards_the_change_names(tmp_path: Path) -> None:
    from types import SimpleNamespace

    (tmp_path / "docs/design").mkdir(parents=True)
    (tmp_path / "docs/design/Panel.dc.html").write_text("<p>board</p>")
    (tmp_path / "changes/chg").mkdir(parents=True)
    (tmp_path / "changes/chg/ux.md").write_text("see docs/design/Panel.dc.html and gone.html")
    plan = {"change": {"slug": "chg"}}
    env: Any = SimpleNamespace(plan=plan, ctx=SimpleNamespace(repo=tmp_path))
    assert native.board_paths(env) == ["docs/design/Panel.dc.html"]


def test_a_run_with_existing_milestone_checkouts_still_seeds_the_integration_ref(
    tmp_path: Path,
) -> None:  # a sha base: the refresh of a resumed milestone merged a branch origin never had
    from factory_engine.stepkit.kit import RealShell

    origin, repo = tmp_path / "origin", tmp_path / "repo"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(repo))
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "s",
    )
    _git(repo, "push", "-q", "origin", "main")
    sha = _git(repo, "rev-parse", "HEAD")
    plan = {"change": {"slug": "s", "approved": sha}, "milestones": [],
            "shipping": {"base": sha, "integration": "integration/x"}}  # fmt: skip
    seen: list[str] = []

    def subflow(*a: Any) -> Any:
        seen.append(a[0])
        raise AssertionError("no milestone to run")

    e = NativeEnv(ctx=RunContext(repo=repo, run_id="r", worktree=repo), agent=FakeAgent(),
                  plan=plan, shell=RealShell(), subflow=subflow)  # fmt: skip
    native.run_flow(StepCall("milestones", "run", "run_flow", 1, 1, {"flow": "milestone"}), e)
    assert _git(repo, "rev-parse", "refs/factory/s/integration") == sha


def test_a_native_step_leaves_a_log_of_what_it_said(tmp_path: Path) -> None:
    tasks = FakeTasks()
    tasks.replies["runnable"] = lambda *a: Out(True, "T1")
    tasks.replies["start"] = lambda t: Out(True, f"{t} already merged", "merged")
    c = StepCall("build-tasks", "run", "build_tasks", 1, 1, {"milestone": MS})
    res = NativeRouter(env(FakeAgent(), tasks, tmp_path)).run(c)
    assert res.output is not None
    log = (tmp_path / ".factory/runs/r/logs/build-tasks-v1-i1-native.log").read_text()
    assert "status=none" in log and "already merged" in log


def test_a_milestone_fix_round_owns_the_files_of_the_owners_open_findings() -> None:
    from types import SimpleNamespace

    from factory_engine.questions import OWNER_STEP

    items = [
        {"id": "item-1", "step": OWNER_STEP, "reason": "owner: blocker src/f.tsx dialog name",
         "finding": {"file": "src/f.tsx", "message": "x"}},
        {"id": "item-2", "step": OWNER_STEP, "reason": "owner: done", "closed": True,
         "finding": {"file": "src/old.tsx", "message": "y"}},
        {"id": "item-3", "step": "ux", "reason": "not the owner's"},
    ]  # fmt: skip
    env = SimpleNamespace(ctx=SimpleNamespace(run_id="r/M4", repo=None),
                          parent_record=lambda: SimpleNamespace(items=items))  # fmt: skip
    assert native.owner_findings(env) == (["src/f.tsx"], ["owner: blocker src/f.tsx dialog name"])


@pytest.mark.parametrize("kind", ["suites", "gate", "bug", "gap", "ux", "ui"])
def test_every_milestone_fix_round_gets_the_owners_files_and_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # a failing local check is a `bug` round: it left the file the owner had granted out, and parked
    said = (["config/list.json"], ["owner: blocker config/list.json add the row"])
    monkeypatch.setattr(native, "owner_findings", lambda env: said)
    agent = FakeAgent()
    native.builder_fix(call("x", milestone=MS, kind=kind, log="red"),
                       env(agent, FakeTasks(), tmp_path))  # fmt: skip
    brief = agent.calls[0].inputs
    assert "config/list.json" in brief["owned"] and said[1][0] in brief["log"]


def test_builders_of_parallel_milestones_share_one_run_wide_cap(tmp_path: Path) -> None:
    class Slow(FakeAgent):
        def run(self, call: StepCall) -> Result:
            with self.lock:
                self.live += 1
                self.peak = max(self.peak, self.live)
            time.sleep(0.05)
            with self.lock:
                self.live -= 1
            return Result(output={"status": "built"})

    agent = Slow()

    def milestone(mid: str) -> None:
        tasks = FakeTasks()
        rounds = ["T1 T2 T3", ""]
        tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))
        tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / f"{mid}-{t}")
        e = env(agent, tasks, tmp_path)
        e.ctx.roles = {"builder": Role(model="sonnet", max_parallel=2)}
        native.build_tasks(call("x", milestone={**MS, "id": mid}), e)

    threads = [threading.Thread(target=milestone, args=(m,)) for m in ("M1", "M2", "M3")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert agent.peak == 2
