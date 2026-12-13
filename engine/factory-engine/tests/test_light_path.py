"""The light path (owner 2026-12-13): a normal change runs ONE builder session and ONE final check
on its critical path. Tier by kind, no UX visit below high, a final check that takes only the
holdouts and the requirements the builders did not prove, the builder proving in the running app,
one builder session for every milestone, and the rules assigned at plan time."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_go, config, ledger, risk
from factory_engine.agents.scripts import parse_stdout
from factory_engine.config import DEFAULT_RISK, TIERS
from factory_engine.context import RunContext
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.ports import Ports, Result, StepCall
from factory_engine.record import RunRecord
from factory_engine.schema import SchemaError
from factory_engine.stepkit import native, receipts, rules, verify
from factory_engine.stepkit import plan as plan_step
from factory_engine.stepkit.fake import FakeChange, FakeShell, FakeTasks
from factory_engine.stepkit.kit import RealShell
from factory_engine.stepkit.native import NativeEnv, NativeRouter
from factory_engine.store import MemoryStore
from factory_engine.tasks import SESSION, Out
from tests import test_plan
from tests.test_app import HEALTH, SERVE, answers
from tests.test_flows import run, tiered
from tests.test_native import FakeAgent, call, env
from tests.test_stepkit import M1, SHA, accepted, doc, kit
from tests.test_tasks import SLUG, World, git

# ---- 1: tier by kind, not size ----


def test_a_1114_line_ui_change_is_normal_and_a_migration_is_high() -> None:
    paths = ("src/ui/list.tsx", "src/ui/list.css")
    ui = risk.Signals(lines=1114, files=25, history=6, paths=paths)
    assert risk.classify(ui, DEFAULT_RISK)[0] == "normal"  # size and history stop at normal
    migration = risk.Signals(lines=3, files=1, paths=("db/migrate/20261213_add_column.rb",))
    assert risk.classify(migration, DEFAULT_RISK)[0] == "high"


@pytest.mark.parametrize(
    ("path", "flag"),
    [
        ("db/migrate/20261213_add.rb", {}), ("pnpm-lock.yaml", {}), (".github/workflows/ci.yml", {}),
        ("src/auth/login.ts", {}), ("src/a.ts", {"risky": True}), ("src/a.ts", {"guards": True}),
    ],
)  # fmt: skip
def test_high_comes_from_a_category_or_a_flag(path: str, flag: dict[str, bool]) -> None:
    sig = risk.Signals(lines=1, files=1, paths=(path,), **flag)
    assert risk.classify(sig, DEFAULT_RISK)[0] == "high"


def test_a_repo_cannot_give_the_size_rules_a_high_bound(tmp_path: Path) -> None:
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("risk:\n  lines: {high: 500}\n")
    with pytest.raises(SchemaError, match="risk.lines.high"):
        config.load_risk(tmp_path)


def test_the_plan_tier_is_read_from_flags_and_task_files_before_building() -> None:
    def plan(path: str, **flags: bool) -> list[dict[str, Any]]:
        return [{"id": "M1", **flags, "tasks": [{"id": "T1", "files": [path]}]}]

    assert risk.plan_tier(plan("src/ui/a.tsx"), [], DEFAULT_RISK) != "high"
    assert risk.plan_tier(plan("db/migrate/1.rb"), [], DEFAULT_RISK) == "high"
    assert risk.plan_tier(plan("src/a.ts", risky=True), [], DEFAULT_RISK) == "high"
    assert risk.plan_tier(plan("legacy/billing.ts"), ["legacy/*"], DEFAULT_RISK) == "high"


# ---- 2: no UX visit below high; one final check ----


def test_the_ux_station_runs_on_the_high_tier_only() -> None:
    assert [risk.stations_run(t, DEFAULT_RISK)["ux"] for t in TIERS] == [False, False, True]
    assert not risk.stations_run("normal", DEFAULT_RISK)["harden"]  # light: no mutation visit


def test_a_ui_milestone_runs_no_ux_visit_on_normal_and_one_on_high() -> None:
    ui = {"id": "M1", "risky": False, "guards": False, "ui": True}
    base = {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
            "ship": ["local"]}  # fmt: skip
    _, path = run("milestone", {**base, "risk": [tiered("normal", ux=False)]}, milestone=ui)
    assert "ux(skipped)" in path and "ux" not in path
    _, path = run("milestone", {**base, "ux": ["passed"], "risk": [tiered("high")]}, milestone=ui)
    assert "ux" in path


def evidence(req: str, result: str = "PASS") -> dict[str, Any]:
    return {"t": "evidence", "M": "M1", "T": "T1", "req": req, "command": f"curl /{req}",
            "observed": f"{req} answered 200", "result": result, "sha": "abc1234"}  # fmt: skip


RECS = [accepted("M1", "T1"), accepted("M1", "T2")]


def final(
    tmp: Path, recs: list[dict[str, Any]], holdout: str | None, **ins: Any
) -> tuple[dict[str, Any], FakeChange]:
    leg = FakeChange(recs=[*RECS, *recs], holdout=holdout)
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp)
    return verify.prepare(doc(milestones=[M1], scope="final", **ins), k), leg


def test_the_light_final_check_carries_what_the_builders_proved_and_runs_no_agent(
    tmp_path: Path,
) -> None:
    out, leg = final(tmp_path, [evidence("req-1"), evidence("req-2")], None, tier="normal")
    assert out["skip"] is True and "builders" in out["log"]  # nothing left: no agent visit
    rows = out["output"]["requirements"]
    assert [(r["id"], r["result"], r["label"]) for r in rows] == [
        ("req-1", "PASS", "builder"), ("req-2", "PASS", "builder")]  # fmt: skip
    assert rows[0]["command"] == "curl /req-1" and rows[0]["observed"] == "req-1 answered 200"
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), tmp_path)
    res = verify.evaluate(doc(out["output"], milestones=[M1], scope="final", tier="normal"), k)
    assert res["outcome"] == "passed", res
    marks = [r["label"] for r in leg.recs if r.get("t") == "verify" and r["req"] != "*report*"]
    assert marks == ["builder", "builder"]
    # the receipts integrate, delta and release-pr read: a builder-labelled PASS is a PASS
    assert all(receipts.verified(leg.recs, r, "c0de", None) for r in ("req-1", "req-2"))


def test_the_light_final_check_still_runs_for_the_holdouts() -> None:
    out, _ = final(Path("."), [evidence("req-1"), evidence("req-2")], "d1", tier="normal")
    exp = out["output"]["inputs"]["expected"]
    assert "skip" not in out and exp["light"] is True and exp["scenariosOwed"] is True
    assert [c["id"] for c in exp["carried"]] == ["req-1", "req-2"] and exp["recheck"] == []


@pytest.mark.parametrize("result", ["FAIL", "INCONCLUSIVE", None])
def test_a_requirement_without_builder_pass_evidence_goes_to_the_final_check(
    result: str | None,
) -> None:
    recs = [evidence("req-1"), *([evidence("req-2", result)] if result else [])]
    out, _ = final(Path("."), recs, None, tier="normal")
    exp = out["output"]["inputs"]["expected"]
    assert "skip" not in out
    assert [c["id"] for c in exp["carried"]] == ["req-1"] and exp["recheck"] == ["req-2"]


def test_a_builders_pass_never_clears_a_failure_the_last_final_report_found() -> None:
    from tests.test_stepkit import OLD, good_report, request

    prev = good_report(request())
    prev["testedRevision"] = OLD
    for r in prev["requirements"]:
        r["candidate"] = OLD
    prev["requirements"][1]["result"] = "FAIL"  # the verifier saw req-2 FAIL; a fix round passed it
    out, _ = final(
        Path("."), [evidence("req-1"), evidence("req-2")], "d1", tier="normal", previous=prev
    )
    exp = out["output"]["inputs"]["expected"]
    assert [c["id"] for c in exp["carried"]] == ["req-1"] and exp["recheck"] == ["req-2"]


@pytest.mark.parametrize("tier", ["high", None])
def test_a_high_tier_final_check_re_verifies_everything(tier: str | None) -> None:
    ins = {"tier": tier} if tier else {}
    out, _ = final(Path("."), [evidence("req-1"), evidence("req-2")], None, **ins)
    assert "carried" not in out["output"]["inputs"]["expected"]


# ---- 3: the builder proves in the running app ----


class ProbingAgent(FakeAgent):
    """Records what the builder was given, and whether the app answered during its visit."""

    def __init__(self) -> None:
        super().__init__()
        self.briefs: list[dict[str, Any]] = []
        self.up: list[bool] = []

    def run(self, call: StepCall) -> Result:
        app = call.inputs.get("app")
        self.briefs.append(call.inputs)
        self.up.append(bool(app) and answers(app["url"]))
        return super().run(call)


def one_task(tmp: Path, path: Path) -> FakeTasks:
    tasks = FakeTasks()
    rounds = ["T1", ""]
    tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))
    tasks.replies["start"] = Out(True, "T1", "started", path)
    return tasks


def test_a_builder_visit_gets_the_running_app_and_the_app_is_stopped_after(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    agent = ProbingAgent()
    plan = {"start": SERVE, "health": HEALTH}
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    tasks = one_task(tmp_path, wt)
    native.build_tasks(call("x", milestone=ms), env(agent, tasks, tmp_path, plan=plan))
    app = agent.briefs[0]["app"]
    assert set(app) == {"url", "port", "log"} and agent.up == [True]
    assert not answers(app["url"])  # the visit is over: code stopped it
    fix = native.builder_fix(
        call("x", milestone=ms, kind="suites", log="red"), env(agent, tasks, tmp_path, plan=plan)
    )
    assert fix.output is not None and agent.up == [True, True]
    assert not answers(agent.briefs[1]["app"]["url"])


def test_a_repo_without_an_app_gives_the_builder_no_app_keys(tmp_path: Path) -> None:
    agent = ProbingAgent()
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    native.build_tasks(call("x", milestone=ms), env(agent, one_task(tmp_path, tmp_path), tmp_path))
    assert "app" not in agent.briefs[0] and "appError" not in agent.briefs[0]


# ---- 4: one builder session per change ----

UI = [
    {"id": "M1", "covers": ["req-1"], "ui": True, "tasks": [
        {"id": "T1", "files": ["src/ui/a.tsx"], "covers": ["req-1"]},
        {"id": "T2", "files": ["src/ui/b.tsx"], "needs": ["T1"]}]},
    {"id": "M2", "covers": ["req-2"], "tasks": [
        {"id": "T3", "files": ["src/ui/c.tsx"], "covers": ["req-2"], "needs": ["T2"]}]},
]  # fmt: skip


def seen_plans(tmp_path: Path, milestones: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen[f"{flow}:{key}"] = plan
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": milestones}, subflow=sub,
            shell=FakeShell())  # fmt: skip
    native.run_flow(call("run_flow", flow="milestone"), e)
    native.run_flow(call("run_flow", flow="release", runs={milestones[-1]["id"]: "done"}), e)
    return seen


def test_a_normal_change_runs_as_one_milestone_in_one_session(tmp_path: Path) -> None:
    seen = seen_plans(tmp_path, UI)
    assert sorted(seen) == ["milestone:M2", "release:release"]  # one milestone run, then release
    one = seen["milestone:M2"]["milestone"]
    assert one["session"] is True and one["id"] == "M2" and one["covers"] == ["req-1", "req-2"]
    assert [t["id"] for t in one["tasks"]] == ["T1", "T2", "T3"]  # every task, in plan order
    assert [m["id"] for m in seen["release:release"]["milestones"]] == ["M2"]


def test_a_high_change_keeps_its_milestones(tmp_path: Path) -> None:
    high = [UI[0], {**UI[1], "tasks": [{"id": "T3", "files": ["db/migrate/1.rb"]}]}]
    seen = seen_plans(tmp_path, high)
    assert sorted(seen) == ["milestone:M1", "milestone:M2", "release:release"]
    assert "session" not in seen["milestone:M1"]["milestone"]


def test_one_builder_visit_builds_the_tasks_of_both_milestones(tmp_path: Path) -> None:
    one = risk.collapse(UI)
    tasks = FakeTasks()
    tasks.replies["session_tasks"] = [Out(True, "T1 T2 T3"), Out(True, "")]

    def finish(order: list[str]) -> Out:
        tasks.recs += [{"t": "accepted", "M": "M2", "T": t} for t in order]
        return Out(True, "INTEGRITY OK", "accepted")

    tasks.replies["finish_session"] = finish
    agent = ProbingAgent()
    res = native.build_tasks(call("x", milestone=one), env(agent, tasks, tmp_path))
    assert len(agent.briefs) == 1  # ONE builder visit for the whole change
    assert [t["id"] for t in agent.briefs[0]["tasks"]] == ["T1", "T2", "T3"]
    assert res.output is not None and res.output["status"] == "done"
    assert tasks.cmds().count("finish_session") == 1 and "finish" not in tasks.cmds()


def commit(path: Path, files: dict[str, str], message: str) -> None:
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    git(path, "add", "-A")
    git(path, "commit", "-qm", message)


def test_a_session_merges_the_tested_head_as_one_unit_with_one_receipt(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    started = w.t.start(SESSION)
    assert started.ok and started.path and started.reqs == ["req-1 needs a test"]
    commit(started.path, {"src/a.ts": "a2\n"}, "feat: a")
    commit(started.path, {"src/b.ts": "b2\n", "src/c.ts": "c\n"}, "feat: b and c")  # no trailer
    fin = w.t.finish_session(["T1", "T2", "T3"])
    assert fin.ok and fin.kind == "accepted", fin.text
    recs = [r for r in ledger.read(w.main, SLUG) if r["t"] == "accepted"]
    assert [r["T"] for r in recs] == ["T1", "T2", "T3"]
    assert len({r["merged"] for r in recs}) == 1  # one merge, one receipt for the session
    assert git(w.ms, "log", "--first-parent", "--format=%s", "-2").splitlines() == [
        f"factory-merge: {SLUG}-M1-{SESSION}",
        "base",
    ]
    assert w.t.session_tasks() == []
    dropped = w.t.drop("T3")  # drop works per change: the whole session reverts
    assert dropped.ok, dropped.text
    assert {r["T"] for r in ledger.read(w.main, SLUG) if r["t"] == "dropped"} == {"T1", "T2", "T3"}


def test_a_session_refuses_an_edit_to_an_existing_test(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    started = w.t.start(SESSION)
    assert started.path
    commit(started.path, {"src/a.ts": "a2\n", "src/a.test.ts": "weaker\n"}, "feat: a")
    fin = w.t.finish_session(["T1", "T2"])
    assert not fin.ok and fin.kind == "refused"
    assert not [r for r in ledger.read(w.main, SLUG) if r["t"] == "accepted"]  # nothing merged


def test_a_new_file_the_builder_never_added_is_not_deleted_as_no_change(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    started = w.t.start(SESSION)
    assert started.path
    (started.path / "src" / "new.ts").write_text("only copy\n")  # untracked, nothing committed
    fin = w.t.finish_session(["T1", "T2"])
    assert not fin.ok and "src/new.ts" in fin.text
    assert (started.path / "src" / "new.ts").read_text() == "only copy\n"
    assert not [r for r in ledger.read(w.main, SLUG) if r["t"] in ("nochange", "accepted")]


def test_a_held_task_holds_the_whole_session(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.t.add({"t": "open", "id": "i1", "M": "M1", "T": "T1", "what": "owner call"})
    assert w.t.session_tasks() == []  # T2 needs T1: it is not built around the hold


# ---- 5: rules at plan time ----


def test_the_plan_flow_runs_the_rules_step() -> None:
    plan_flow = load_merged(SHIPPED / "flows" / "plan.yaml")[0]
    assert [s.id for s in plan_flow.steps] == ["plan", "rules"]
    assert plan_flow.by_id()["rules"].agent == "rules-planner"
    assert plan_flow.by_id()["rules"].with_["write"] is True
    assert not hasattr(plan_step, "rules_errs")  # the planner may leave rules to this step


repo, home, issue = test_plan.repo, test_plan.home, test_plan.issue  # the plan tests' fixtures
defs = test_plan.defs


CONFLICT = {
    "task": "M1/T1", "source": "AGENTS.md", "rule": "Document every endpoint in docs/api.md.",
    "plan": "keep the filters", "why": "the rule needs the docs file", "files": ["docs/api.md"],
}  # fmt: skip


def test_a_plan_step_output_carries_rules_and_go_runs_no_rules_agent(
    repo: Path, home: Path, issue: str, defs: Any
) -> None:
    (repo / "AGENTS.md").write_text((repo / "AGENTS.md").read_text() + f"- {CONFLICT['rule']}\n")
    test_plan.git(repo, "commit", "-qam", "a second rule")
    norules = test_plan.with_plan(
        test_plan.good(), lambda b: b["milestones"][0]["tasks"][0].pop("rules")
    )
    given = [{"source": "AGENTS.md", "rule": test_plan.RULE}]
    answer = {"tasks": [{"task": "M1/T1", "rules": given}], "conflicts": [CONFLICT]}
    agent = test_plan.FakeAgent(norules, answer)
    code, lines = test_plan.plan(repo, issue, defs, agent)
    assert code == 0, lines
    assert [c.role for c in agent.calls] == ["planner", "rules-planner"]
    assert any("plan contradicts repo rule" in ln for ln in lines)  # the approver sees it
    sha = test_plan.git(repo, "rev-parse", f"plan/{test_plan.SLUG}")
    assert test_plan.git(repo, "log", "-1", "--format=%s", sha) == (
        f"plan({test_plan.SLUG}): rules assigned"
    )
    text = test_plan.git(repo, "show", f"{sha}:changes/{test_plan.SLUG}/plan.md")
    assert test_plan.RULE in text  # the approved plan carries the rules
    plan_path = f"changes/{test_plan.SLUG}/plan.md"
    change = {"slug": test_plan.SLUG, "approved": sha, "planPath": plan_path}
    plan = cli_go.engine_plan(cli_go.read_block(text), change)
    at_go = rules.prepare(
        {"inputs": {"change": change, "milestones": plan["milestones"],
                    "conflicts": plan["ruleConflicts"]}},
        kit(FakeChange(), RealShell(), repo),
    )  # fmt: skip
    assert at_go["skip"] is True and at_go["outcome"] == "skipped"  # GO: no rules agent visit
    # the conflict found at plan time still reaches the release plan, with its granted file
    seen: dict[str, Any] = {}

    def sub(flow: str, p: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen[flow] = p
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(FakeAgent(), FakeTasks(), repo, plan=plan, subflow=sub, shell=FakeShell())
    native.run_flow(call("run_flow", flow="release", rules=at_go["output"]), e)
    got = seen["release"]
    assert got["ruleConflicts"][0]["grantedTo"] == "M1/T1"
    assert got["ruleConflicts"][0]["files"] == ["docs/api.md"]
    assert "docs/api.md" in got["milestones"][0]["tasks"][0]["files"]


# ---- the walk: a two-milestone normal change, agent visits on the critical path ----

CHANGE = {"slug": "x", "approved": "b" * 40, "planPath": "changes/x/plan.md"}
DEFS = load_stepdefs(SHIPPED / "steps")
USES = {
    s.id: s.uses
    for f in ("change", "milestone", "release")
    for s in load_merged(SHIPPED / "flows" / f"{f}.yaml")[0].steps
}
REAL = {"verify": verify, "final-verify": verify, "rules": rules}  # prepare and eval run for real


class Walk(ScriptedPorts):
    """Scripted outcomes for what code decides, and the real prepare and eval of the steps that
    decide whether an agent is visited at all. `visits` is every agent visit, in order."""

    def __init__(self, script: dict[str, list[Any]], k: Any, visits: list[str]) -> None:
        super().__init__(script)
        self.k, self.visits = k, visits

    def run(self, call: StepCall) -> Result:
        mod = REAL.get(call.step)
        if mod is not None and call.phase in ("prepare", "eval"):
            fn = {"prepare": "prepare", "eval": "evaluate"}[call.phase]
            d = getattr(mod, fn)({"inputs": call.inputs, "output": call.output}, self.k)
            got = parse_stdout(
                json.dumps(d, default=str)
            )  # as the script port turns it into a Result
            assert got is not None
            return got
        if call.step == "build" and call.phase == "eval":
            return Result(outcome=native.build_eval_outcome(call.output))
        if call.step == "score" and call.phase in ("prepare", "eval"):  # opt-in, off by default
            return Result(output={"skip": True, "output": {"scores": []}}, outcome="skipped")
        if call.phase == "run" and DEFS[USES[call.step]].run.kind == "prompt":
            self.visits.append(call.step)
        return super().run(call)


def walk_change(tmp: Path, holdout: str | None) -> tuple[RunRecord, list[str]]:
    visits: list[str] = []
    chg = FakeChange(holdout=holdout)
    shell = FakeShell({"git rev-parse": (0, SHA + "\n")})
    k = kit(chg, shell, tmp)
    tasks = FakeTasks(recs=chg.recs)
    tasks.replies["session_tasks"] = [Out(True, "T1 T2 T3"), Out(True, "")]

    def finish(order: list[str]) -> Out:
        tasks.recs += [{"t": "accepted", "M": "M2", "T": t} for t in order]
        return Out(True, "INTEGRITY OK", "accepted")

    tasks.replies["finish_session"] = finish

    class Builder(FakeAgent):
        def run(self, call: StepCall) -> Result:
            visits.append("builder")
            proof = [{"req": r, "command": f"curl /{r}", "observed": "200", "result": "PASS"}
                     for r in ("req-1", "req-2")]  # fmt: skip
            return Result(output={"status": "built", "evidence": proof})

    paths = ("src/ui/a.tsx", "src/ui/b.tsx")
    stage = risk.decide(risk.Signals(lines=1114, files=14, paths=paths), DEFAULT_RISK)
    assert stage["tier"] == "normal"
    scored = {"outcome": "tiered", "output": stage}
    script: dict[str, list[Any]] = {
        "preflight": ["passed"], "risk": [scored, scored], "suites": ["passed"] * 2,
        "gate": ["passed"] * 2, "ship": ["integrate"] * 2, "integrate": ["merged"],
        "architecture-check": [{"outcome": "current",
                                "output": {"stale": [], "missing": [], "report": "r"}}],
        "triage": ["clean"], "delta": ["applied"], "sync": ["current"], "release-pr": ["handoff"],
    }  # fmt: skip
    if holdout:
        rep = {"testedRevision": SHA, "holdoutDigest": holdout, "requirements": [],
               "scenarios": [{"id": "s1", "result": "PASS"}]}  # fmt: skip
        script["final-verify"] = [{"outcome": "passed", "output": rep}]
    walker = Walk(script, k, visits)
    plan = {
        "change": CHANGE, "cadence": "lean", "milestones": UI, "requirements": ["req-1", "req-2"],
        "shipping": {"base": "main"}, "securityVisits": 3, "gapRounds": 2, "uxCommands": [],
        "hardenerCommands": [], "setup": "", "start": "", "health": "",
    }  # fmt: skip

    def subflow(flow: str, p: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        child = Executor(load_merged(SHIPPED / "flows" / f"{flow}.yaml")[0], DEFS, MemoryStore(),
                         ports, run_id=key)  # fmt: skip
        child.start(p)
        return child.run()

    ne = NativeEnv(ctx=RunContext(repo=tmp, run_id="r", worktree=tmp), agent=Builder(), plan=plan,
                   shell=shell, make_tasks=lambda cwd, p, ms, m: tasks, subflow=subflow)  # fmt: skip
    ports = Ports(agent=walker, script=walker, shell=walker, native=NativeRouter(ne))
    top = Executor(load_merged(SHIPPED / "flows" / "change.yaml")[0], DEFS, MemoryStore(), ports)
    top.start(plan)
    return top.run(), visits


def test_a_two_milestone_normal_change_visits_a_builder_then_the_final_check(
    tmp_path: Path,
) -> None:
    rec, visits = walk_change(tmp_path, "d1")
    assert rec.status == "done", rec.reason
    # one builder session for both milestones; then final verify with its holdouts, beside the
    # architecture check, the only review the light path keeps; no rules, ux, harden or standards
    assert visits[0] == "builder" and len(visits) == 3, visits
    assert set(visits[1:]) == {"final-verify", "architecture-check"}  # one group: any order


def test_with_no_holdouts_and_every_requirement_proved_there_is_no_final_agent(
    tmp_path: Path,
) -> None:
    rec, visits = walk_change(tmp_path, None)
    assert rec.status == "done", rec.reason
    assert visits == ["builder", "architecture-check"], visits


# ---- review fixes ----


def test_the_builders_app_never_sees_production_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BILLING_PROD_KEY", "s3cret")
    wt = tmp_path / "wt"
    wt.mkdir()
    agent = ProbingAgent()
    plan = {"start": f'echo "key=${{BILLING_PROD_KEY:-unset}}"; exec {SERVE}', "health": HEALTH}
    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    native.build_tasks(
        call("x", milestone=ms), env(agent, one_task(tmp_path, wt), tmp_path, plan=plan)
    )
    log = Path(agent.briefs[0]["app"]["log"])  # the app stopped with the visit; its log stays
    assert "key=unset" in log.read_text()


def test_a_start_script_that_backgrounds_its_server_and_exits_leaks_nothing(tmp_path: Path) -> None:
    from factory_engine.stepkit import app as appmod

    pidfile = tmp_path / "pid"
    got = appmod.launch(
        tmp_path, f"sleep 300 & echo $! > {pidfile}; exit 0", "http://127.0.0.1:9/", 5,
        tmp_path / "log",
    )  # fmt: skip
    assert isinstance(got, str)
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    raise AssertionError("the backgrounded server survived a failed start")


def test_owed_holdout_scenarios_must_be_in_the_report() -> None:
    from tests.test_stepkit import good_report, request

    exp = {**request(), "scenariosOwed": True}
    assert any("scenarios are owed" in p for p in report_check(good_report(exp), exp))
    ok = {**good_report(exp), "scenarios": [{"id": "s1", "result": "PASS"}]}
    assert not report_check(ok, exp)
    again = {**request(), "recheckScenarios": ["s2"], "carriedScenarios": []}
    assert any("s2" in p for p in report_check(ok, again))


def report_check(rep: dict[str, Any], exp: dict[str, Any]) -> list[str]:
    from factory_engine.stepkit import report

    return report.check(rep, exp).problems


def test_the_digest_is_of_the_folder_the_verifier_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine import holdouts
    from factory_engine.change import Change

    (tmp_path / "s1.md").write_text("scenario")
    monkeypatch.setenv("FACTORY_HOLDOUTS", str(tmp_path))
    leg = Change(repo=tmp_path, plan_path="p", approved="a", slug="never-written")
    assert leg.holdout_digest() == holdouts.digest(tmp_path) is not None


def test_a_builder_is_told_the_failing_requirement_never_the_verifiers_log() -> None:
    from factory_engine.stepkit import simple

    recs = [{"t": "verify", "M": "M1", "req": "req-2", "codeSha": "c0de", "result": "FAIL"},
            {"t": "verify", "M": "M1", "req": "*report*", "codeSha": "c0de", "result": "FAIL"}]  # fmt: skip
    k = kit(FakeChange(recs=recs))
    leak = "scenario hidden-login-7 observed HTTP 500 body=secret"
    out = simple.triage_run(doc(verify="bug", verifyLog=leak, rounds=0), k)["output"]
    assert (
        "req-2" in out["log"] and "hidden-login-7" not in out["log"] and "secret" not in out["log"]
    )


class StaleChange(FakeChange):
    """Code SHAs differ by revision: the builder's evidence was taken on other code."""

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return "new" if rev == SHA else "old"


def test_builder_evidence_from_other_code_is_a_recheck_not_a_pass() -> None:
    leg = StaleChange(recs=[*RECS, evidence("req-1"), evidence("req-2")])
    k = kit(leg, FakeShell({"git rev-parse": (0, SHA + "\n")}), Path("."))
    out = verify.prepare(doc(milestones=[M1], scope="final", tier="normal"), k)
    exp = out["output"]["inputs"]["expected"]
    assert exp["carried"] == [] and exp["recheck"] == ["req-1", "req-2"]


def test_a_failure_a_check_proves_is_never_carried(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import Kit
    from tests.test_stepkit import _check_repo, _previous

    prev = _previous()
    prev["requirements"][1].update(result="FAIL")
    root, _ = _check_repo(
        tmp_path, "#!/usr/bin/env bash\ntrue\n",
        "checks:\n  - command: scripts/ci-local\n    proves: [req-2]\n",
    )  # fmt: skip
    leg = FakeChange(recs=[accepted("M1", "T1"), accepted("M1", "T2")], holdout="d1")
    k = Kit(change=leg, cwd=root, shell=RealShell())
    out = verify.prepare(doc(milestones=[M1], scope="final", previous=prev), k)
    assert "skip" not in out and out["output"]["inputs"]["expected"]["recheck"] == ["req-2"]


def test_an_approved_test_edit_on_a_sensitive_path_makes_the_plan_high() -> None:
    ms = [{"id": "M1", "tasks": [{"id": "T1", "files": [],
                                  "allowTestEdits": ["src/auth/login.test.ts"]}]}]  # fmt: skip
    assert risk.plan_tier(ms, [], DEFAULT_RISK) == "high"


def test_a_resumed_builder_gets_the_refusal_and_the_new_url_as_feedback(tmp_path: Path) -> None:
    seen: list[StepCall] = []

    class Spy(FakeAgent):
        def run(self, c: StepCall) -> Result:
            seen.append(c)
            return super().run(c)

    ms = {"id": "M1", "tasks": [{"id": "T1"}]}
    e = env(Spy(), FakeTasks(), tmp_path, plan={"start": SERVE, "health": HEALTH})
    native._builder_visit(
        call("x", milestone=ms), e, ms, tmp_path, "builder-fix/prompt.md",
        {"refused": "tests fail: x"}, "sid",
    )  # fmt: skip
    fb = seen[0].feedback or ""
    assert "tests fail: x" in fb and "http://127.0.0.1:" in fb
