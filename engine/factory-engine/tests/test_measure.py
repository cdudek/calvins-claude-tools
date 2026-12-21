"""M2 measurement: the owner clock (F6), per-step cost and yield (P4), first-turn context (P5) and
the engine revision on every record."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from factory_engine import metrics
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore, read_intake, stamp_intake
from tests.test_metrics import START, FakeGh, git, pr_view, repo  # noqa: F401


def test_intake_is_stamped_once_and_survives_a_second_stamp(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    assert read_intake(tmp_path, "chg") is None
    assert stamp_intake(tmp_path, "chg", 100.5) == 100.5
    assert stamp_intake(tmp_path, "chg", 999.0) == 100.5  # a re-plan or retry never moves it
    assert read_intake(tmp_path, "chg") == 100.5


def test_the_owner_clock_runs_from_intake_to_the_last_merge(repo: Path) -> None:  # noqa: F811
    store = GitRefStore(repo, "chg")
    store.update(lambda r: setattr(r, "intake", START - 600))  # 10 minutes of planning
    child = GitRefStore(repo, "chg/release")
    other = "https://github.com/o/r/pull/8"
    child.update(
        lambda r: r.data.update(
            {"second": {"output": {"status": "handoff", "url": other, "verifiedHead": "h" * 40}}}
        )
    )

    class TwoPrs(FakeGh):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            if argv[1:3] == ["pr", "view"]:
                late = "pull/8" in argv[3]  # staggered: +100 s and +300 s after GO
                self.view = pr_view(mergedAt="1970-01-12T14:30:00Z")
                self.view["mergedAt"] = _iso(START + (300 if late else 100))
            return super().run(argv, cwd)

    row = metrics.collect(repo, shell=TwoPrs(None))["runs"][0]
    assert row["secondsToMerge"] == 100  # the GO-based figure stays, as the first merge
    assert row["ownerSecondsToMerge"] == 900  # 600 planning + the LAST merge at +300
    assert metrics.collect(repo, shell=TwoPrs(None))["totals"]["medianOwnerSecondsToMerge"] == 900


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def test_a_record_without_intake_falls_back_to_go(repo: Path) -> None:  # noqa: F811
    row = metrics.collect(repo, shell=FakeGh(pr_view()))["runs"][0]
    assert row["intake"] == START and row["ownerSecondsToMerge"] == row["secondsToMerge"]


def test_a_record_carries_intake_through_json() -> None:
    rec = RunRecord(run_id="r", flow="change", intake=12.0)
    assert RunRecord.from_json(rec.to_json()).intake == 12.0
    assert RunRecord.from_json('{"run_id": "r", "flow": "change"}').intake == 0.0


def test_go_carries_the_intake_stamp_into_the_record_and_keeps_it_on_rerun(tmp_path: Path) -> None:
    from factory_engine.loader import SHIPPED, load_stepdefs
    from factory_engine.trackers import FakeTracker
    from tests import test_go

    git(tmp_path, "init", "-q")
    test_go.write_change(tmp_path, test_go.BLOCK)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "approved plan")
    stamp_intake(tmp_path, test_go.SLUG, 42.0)  # planning began long before GO
    defs, t = load_stepdefs(SHIPPED / "steps"), FakeTracker()
    assert test_go.run_go(tmp_path, t, defs)[0] == 0
    rec = GitRefStore(tmp_path, test_go.SLUG).load()
    assert rec is not None and rec.intake == 42.0 and rec.started > 42.0
    assert test_go.run_go(tmp_path, t, defs)[0] == 0  # a second GO
    rec = GitRefStore(tmp_path, test_go.SLUG).load()
    assert rec is not None and rec.intake == 42.0


# ---- P4: per-step cost and yield ----


def span(step: str, outcome: str | None, n: int, secs: float = 10, tokens: int = 100) -> dict:  # type: ignore[type-arg]
    return {"step": step, "visit": 1, "start": float(n), "end": n + secs, "outcome": outcome,
            "tokens": tokens}  # fmt: skip


def test_a_step_that_never_catches_anything_in_its_last_n_runs_is_flagged() -> None:
    proceed = {"review": "clean", "gate": "passed"}
    spans = [span("review", "findings", 0)]  # an old catch: outside the last 3
    spans += [span("review", "clean", n) for n in range(1, 4)]
    spans += [span("gate", "passed", 1), span("gate", "failed", 2), span("gate", "passed", 3)]
    rows = {r["step"]: r for r in metrics.step_yield(spans, proceed, last=3)}
    assert rows["review"]["caughtNothing"] is True and rows["review"]["visits"] == 4
    assert rows["gate"]["caughtNothing"] is False  # one failure inside the window
    assert rows["review"]["seconds"] == 40 and rows["review"]["tokens"] == 400


def test_too_few_runs_are_not_enough_to_flag_and_a_blocked_step_is_flagged() -> None:
    proceed = {"review": "clean", "build": "done"}
    spans = [span("review", "clean", 1), span("build", "done", 1), span("build", None, 2),
             span("build", "refused", 3)]  # fmt: skip
    rows = {r["step"]: r for r in metrics.step_yield(spans, proceed, last=10)}
    assert rows["review"]["caughtNothing"] is False  # 1 run of 10: no verdict yet
    assert rows["build"]["blocked"] == 2 and rows["build"]["caughtNothing"] is False


def test_collect_lists_steps_with_seconds_tokens_and_the_heavy_lock_wait(repo: Path) -> None:  # noqa: F811
    import json

    state = repo / ".factory" / "state"
    state.mkdir(parents=True)
    jobs = [
        {"kind": "job", "change": "chg", "heavy": True, "enqueue": START, "start": START + 40},
        {"kind": "job", "change": "chg", "heavy": True, "enqueue": START, "start": START + 5},
        {"kind": "job", "change": "chg", "heavy": False, "enqueue": START, "start": START + 9},
        {"kind": "job", "change": "other", "heavy": True, "enqueue": START, "start": START + 99},
    ]
    (state / "timings.jsonl").write_text("".join(json.dumps(j) + "\n" for j in jobs))
    data = metrics.collect(repo, shell=FakeGh(pr_view()))
    steps = {s["step"]: s for s in data["steps"]}
    assert steps["build"]["seconds"] == 60 and steps["build"]["tokens"] == 100
    assert steps["standards"]["seconds"] == 600
    assert data["runs"][0]["heavyWaitSeconds"] == 45  # only this change's heavy jobs
    assert "heavy-lock wait: 45s" in metrics.render(data)


# ---- P5: first-turn context per headless span ----


def test_the_first_turn_input_is_read_from_the_stream() -> None:
    import json

    from factory_engine.agents.parse import parse_claude_stream, parse_codex_stream

    lines = [
        {"type": "system", "subtype": "init", "session_id": "s", "model": "m"},
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "text", "text": "a"}],
                "usage": {
                    "input_tokens": 3,
                    "cache_creation_input_tokens": 9000,
                    "cache_read_input_tokens": 500,
                    "output_tokens": 4,
                },
            },
        },
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "text", "text": "b"}],
                "usage": {"input_tokens": 1, "cache_read_input_tokens": 9600, "output_tokens": 4},
            },
        },
        {"type": "result", "subtype": "success", "result": "x", "usage": {"input_tokens": 4}},
    ]
    run = parse_claude_stream("\n".join(json.dumps(x) for x in lines))
    assert run.first_turn == 3 + 9000 + 500  # the later turn's re-read context is not counted
    codex = [
        {"type": "turn.completed", "usage": {"input_tokens": 70, "output_tokens": 1}},
        {"type": "turn.completed", "usage": {"input_tokens": 90, "output_tokens": 1}},
    ]
    assert parse_codex_stream("\n".join(json.dumps(x) for x in codex)).first_turn == 70
    assert parse_claude_stream("{}").first_turn is None


def test_a_span_records_first_turn_and_metrics_reports_it_per_step() -> None:
    from factory_engine.ports import Result

    assert Result(first_turn=123).first_turn == 123
    rows = {
        r["step"]: r
        for r in metrics.step_yield(
            [
                {**span("build", "done", 1), "firstTurn": 9000},
                {**span("build", "done", 2), "firstTurn": 11000},
                span("gate", "passed", 3),
            ],
            {},
        )
    }
    assert rows["build"]["firstTurnMedian"] == 10000 and rows["gate"]["firstTurnMedian"] is None


def test_the_executor_writes_first_turn_into_the_span() -> None:
    from factory_engine.events import EventLog
    from factory_engine.executor import Executor
    from factory_engine.loader import load_flow, load_stepdefs
    from factory_engine.store import MemoryStore
    from tests.test_executor import M1, ScriptedPorts, plan

    script = {
        "build": [
            {"outcome": "done", "first_turn": 8000},
        ],
        "suites": ["passed"],
        "gate": ["passed"],
        "verify": ["passed"],
        "ship": ["local"],
    }
    events = EventLog()
    ex = Executor(
        load_flow(M1 / "flows" / "milestone.yaml"),
        load_stepdefs(M1 / "steps"),
        MemoryStore(),
        ScriptedPorts(script).ports,
        events,
    )
    ex.start(plan())
    ex.run()
    assert events.events[0]["firstTurn"] == 8000


# ---- every run record carries the engine ----


def test_the_engine_sha_comes_from_the_install_when_there_is_no_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    from importlib import metadata

    from factory_engine import record

    monkeypatch.setattr(
        record.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 128, "", "not a git repository"),
    )  # an installed copy: no .git above the package
    direct = json.dumps(
        {"url": "https://x/y.git", "vcs_info": {"vcs": "git", "commit_id": "ab" * 20}}
    )

    class Dist:
        version = "2.4.1"

        def read_text(self, name: str) -> str | None:
            return direct if name == "direct_url.json" else None

    monkeypatch.setattr(metadata, "distribution", lambda name: Dist())
    rev = record.engine_revision.__wrapped__()  # not the cached value of this process
    assert rev.endswith("+" + "ab" * 6) and rev[0].isdigit()  # 12 chars, like the checkout form


def test_a_run_end_mark_and_the_metrics_row_name_the_engine(repo: Path) -> None:  # noqa: F811
    from factory_engine.events import EventLog
    from factory_engine.executor import Executor
    from factory_engine.loader import load_flow, load_stepdefs
    from factory_engine.record import engine_revision
    from factory_engine.store import MemoryStore
    from tests.test_executor import M1, ScriptedPorts, plan

    log = repo / "events.jsonl"
    script = {
        "build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
        "ship": ["local"],
    }  # fmt: skip
    ex = Executor(
        load_flow(M1 / "flows" / "milestone.yaml"),
        load_stepdefs(M1 / "steps"),
        MemoryStore(),
        ScriptedPorts(script).ports,
        EventLog(log),
    )
    ex.start(plan())
    ex.run()
    ends = [json.loads(x) for x in log.read_text().splitlines() if '"run.end"' in x]
    assert ends and ends[-1]["engine"] == engine_revision()
    assert metrics.collect(repo, shell=FakeGh(None))["runs"][0]["engine"].startswith("2.")


# ---- records stay readable across versions ----


def test_a_record_written_by_a_newer_engine_is_still_read() -> None:
    rec = RunRecord(run_id="r", flow="change", intake=5.0)
    newer = {**json.loads(rec.to_json()), "fromTheFuture": {"x": 1}}
    again = RunRecord.from_json(json.dumps(newer))
    assert again.run_id == "r" and again.intake == 5.0
    assert not hasattr(again, "fromTheFuture")
    with pytest.raises(TypeError):  # the required keys are still required
        RunRecord.from_json(json.dumps({"flow": "change", "extra": 1}))


def test_a_builder_that_delivers_every_time_is_not_reported_as_catching_nothing() -> None:
    proceed = {"build": "done", "standards": "clean", "dropper": "dropped"}
    spans = [span(s, o, n) for n in range(3) for s, o in
             (("build", "done"), ("standards", "clean"), ("dropper", "dropped"))]  # fmt: skip
    rows = {r["step"]: r for r in metrics.step_yield(spans, proceed, last=3)}
    assert rows["build"]["caughtNothing"] is False  # `done` is delivery, not a no-finding verdict
    assert rows["dropper"]["caughtNothing"] is False
    assert rows["standards"]["caughtNothing"] is True  # an evaluator's explicit `clean`


def test_the_native_meter_keeps_the_first_turn_of_the_underlying_visits(tmp_path: Path) -> None:
    from factory_engine.context import RunContext
    from factory_engine.ports import Result, StepCall
    from factory_engine.stepkit import native

    class Agent:
        def __init__(self) -> None:
            self.reads = iter([9000, 12000])

        def run(self, call: StepCall) -> Result:
            return Result(output={}, tokens=5, first_turn=next(self.reads))

    def step(call: StepCall, env: native.NativeEnv) -> Result:
        env.agent.run(call)
        env.agent.run(call)
        return Result(output={"x": 1})

    native.NATIVE["_probe"] = step
    try:
        ctx = RunContext(repo=tmp_path, run_id="r", worktree=tmp_path)
        env = native.NativeEnv(ctx=ctx, agent=Agent(), plan={}, shell=None)  # type: ignore[arg-type]
        call = StepCall(step="s", phase="run", name="_probe", visit=1, iteration=1, inputs={})
        res = native.NativeRouter(env).run(call)
    finally:
        del native.NATIVE["_probe"]
    assert res.first_turn == 9000 and res.tokens == 10  # the first visit's context cost


def test_heavy_waits_are_read_from_the_main_checkout_journal_of_a_linked_worktree(
    repo: Path,  # noqa: F811
) -> None:
    import subprocess

    state = repo / ".factory" / "state"
    state.mkdir(parents=True)
    job = {"kind": "job", "change": "chg", "heavy": True, "enqueue": START, "start": START + 30}
    (state / "timings.jsonl").write_text(json.dumps(job) + "\n")
    wt = repo.parent / "linked"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(wt)],
                   capture_output=True, check=True)  # fmt: skip
    assert metrics.heavy_waits(wt, "chg") == {"unknown": 30.0}
    assert metrics.heavy_waits(repo, "chg") == {"unknown": 30.0}


def test_the_timing_journal_is_read_once_per_collection(
    repo: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    GitRefStore(repo, "chg2").init(RunRecord(run_id="chg2", flow="change", status="done",
                                             started=START))  # fmt: skip
    reads: list[Path] = []
    real = Path.read_text

    def spy(self: Path, *a: object, **k: object) -> str:
        if self.name == "timings.jsonl":
            reads.append(self)
        return real(self, *a, **k)  # type: ignore[arg-type]

    state = repo / ".factory" / "state"
    state.mkdir(parents=True)
    (state / "timings.jsonl").write_text("")
    monkeypatch.setattr(Path, "read_text", spy)
    metrics.collect(repo, shell=FakeGh(pr_view()))
    assert len(reads) == 1
