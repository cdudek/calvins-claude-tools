"""A run that stopped after `nochange` records nothing vouched for (r3: the builders were blocked,
the engine took their empty passes as done) is reopened on resume, without a hand edit."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.loader import SHIPPED, load_merged
from factory_engine.ports import StepCall
from factory_engine.portset import reopen_unbuilt
from factory_engine.record import RunRecord
from factory_engine.stepkit import native, receipts
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.store import MemoryStore

from .test_native import FakeAgent, env

# the shape of r3: M2 a real build, M4 one real task and one empty (T1), M5 empty after M4
MS: list[dict[str, Any]] = [
    {"id": "M2", "risky": True, "covers": ["req-1"], "tasks": [{"id": "T19", "covers": ["req-1"]}]},
    {
        "id": "M4",
        "risky": True,
        "covers": ["req-2", "req-3"],
        "tasks": [{"id": "T1", "covers": ["req-2"]}, {"id": "T3", "covers": ["req-3"]}],
    },
    {
        "id": "M5",
        "covers": ["req-4"],
        "tasks": [{"id": "T4", "covers": ["req-4"], "needs": ["T1"]}],
    },
]
LEDGER: list[dict[str, Any]] = [
    {"t": "accepted", "M": "M2", "T": "T19"},
    {"t": "evidence", "M": "M2", "req": "req-1", "result": "PASS"},
    {"t": "merged", "kind": "milestone", "M": "M2", "sha": "a"},
    {"t": "nochange", "M": "M4", "T": "T1"},  # the builder was blocked: cargo was refused
    {"t": "evidence", "M": "M4", "req": "req-2", "result": "INCONCLUSIVE"},
    {"t": "accepted", "M": "M4", "T": "T3"},
    {"t": "evidence", "M": "M4", "req": "req-3", "result": "PASS"},
    {"t": "merged", "kind": "milestone", "M": "M4", "sha": "b"},
    {"t": "nochange", "M": "M5", "T": "T4"},
    {"t": "evidence", "M": "M5", "req": "req-4", "result": "INCONCLUSIVE"},
    {"t": "merged", "kind": "milestone", "M": "M5", "sha": "b"},
]


def test_only_the_empty_tasks_nothing_vouches_for_are_stale() -> None:
    assert receipts.stale_nochange(LEDGER, MS) == {"M4": ["T1"], "M5": ["T4"]}
    said = [{"t": "nochange", "M": "M4", "T": "T1", "said": "done"}, *LEDGER[4:]]
    assert "M4" not in receipts.stale_nochange([*LEDGER[:3], *said], MS)  # the builder said done
    proved = [*LEDGER, {"t": "evidence", "M": "M5", "req": "req-4", "result": "PASS"}]
    assert receipts.stale_nochange(proved, MS) == {"M4": ["T1"]}  # PASS evidence vouches for it


def test_a_reopen_withdraws_the_outcome_and_the_merge_of_that_milestone_only() -> None:
    recs = [*LEDGER, {"t": "reopen", "M": "M4", "T": "T1"}]
    assert receipts.outcome(recs, "M4", "T1") is None
    assert receipts.outcome(recs, "M4", "T3") == "accepted"  # the real task stays
    done = {s["id"]: s["done"] for s in receipts.milestone_states(MS, recs)}
    assert done == {"M2": True, "M4": False, "M5": True}
    again = [*recs, {"t": "nochange", "M": "M4", "T": "T1", "said": "done"}]
    assert not next(s for s in receipts.milestone_states(MS, again) if s["id"] == "M4")["done"]
    assert receipts.merged([*again, {"t": "merged", "M": "M4"}], "M4")  # it integrates again


def test_a_resumed_run_builds_the_reopened_milestones_in_order_and_leaves_the_real_ones(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rec in LEDGER:
        ledger.add(tmp_path, "x", rec)
    ran: list[str] = []

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        ran.append(key)
        return RunRecord(run_id=key, flow=flow, status="done")

    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": MS, "continueOnOpen": True},
            subflow=sub)  # fmt: skip
    res = native.run_flow(StepCall("s", "run", "run_flow", 1, 1, {"flow": "milestone"}), e)
    assert ran == ["M4", "M5"], ran  # M2 is a real merge; M5 waits for the M4 it needs
    assert res.outcome == "done"
    reopened = [(r["M"], r["T"]) for r in ledger.read(tmp_path, "x") if r["t"] == "reopen"]
    assert reopened == [("M4", "T1"), ("M5", "T4")]


def test_a_done_milestone_record_with_an_owed_task_goes_back_to_build(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rec in (*LEDGER, {"t": "reopen", "M": "M4", "T": "T1"}):
        ledger.add(tmp_path, "x", rec)
    flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
    store = MemoryStore()
    store.init(RunRecord(run_id="x/M4", flow="milestone", status="done", current="done"))
    plan = {"change": {"slug": "x"}, "milestone": MS[1]}
    reopen_unbuilt(store, flow, tmp_path, plan)
    rec = store.load()
    assert rec is not None and rec.status == "running" and rec.current == "build"
    assert rec.data["build"]["unavailable"] == "reopened"
    store.update(lambda r: setattr(r, "status", "done"))
    reopen_unbuilt(store, flow, tmp_path, {**plan, "milestone": MS[0]})  # nothing owed: stays done
    done = store.load()
    assert done is not None and done.status == "done"


# r3 on 2.9.1: M5 blocks again, its dependent M6 is never started, so its `done` record stayed
MS6: list[dict[str, Any]] = [
    *MS,
    {
        "id": "M6",
        "covers": ["req-5"],
        "tasks": [{"id": "T7", "covers": ["req-5"], "needs": ["T4"]}],
    },
]
LEDGER6: list[dict[str, Any]] = [
    *LEDGER,
    {"t": "nochange", "M": "M6", "T": "T7"},
    {"t": "evidence", "M": "M6", "req": "req-5", "result": "INCONCLUSIVE"},
    {"t": "merged", "kind": "milestone", "M": "M6", "sha": "b"},
]


def _resumed(tmp_path: Path, status: dict[str, str]) -> tuple[list[str], native.NativeEnv]:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rec in LEDGER6:
        ledger.add(tmp_path, "x", rec)
    events: list[str] = []

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        events.append(f"run {key}")
        return RunRecord(run_id=key, flow=flow, status=status.get(key, "done"), reason="r")

    def reopen(plan: dict[str, Any], key: str) -> None:
        events.append(f"reopen {key}")

    e = env(FakeAgent(), FakeTasks(), tmp_path, plan={"milestones": MS6, "continueOnOpen": True},
            subflow=sub, reopen=reopen)  # fmt: skip
    return events, e


def test_every_reopened_milestone_goes_back_to_build_before_any_starts(tmp_path: Path) -> None:
    events, e = _resumed(tmp_path, {"M5": "blocked"})  # M6 needs M5: the loop never starts it
    res = native.run_flow(StepCall("s", "run", "run_flow", 1, 1, {"flow": "milestone"}), e)
    assert events[:3] == ["reopen M4", "reopen M5", "reopen M6"], events
    assert "run M6" not in events and res.outcome == "partial"


def test_a_reopened_milestone_takes_the_integration_tip_before_it_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events, e = _resumed(tmp_path, {})
    monkeypatch.setattr(native, "cut_ref", lambda *a: "TIP")
    monkeypatch.setattr(
        native, "_bring_to", lambda env_, wt, branch, start: events.append(f"tip {branch} {start}")
    )
    native.run_flow(StepCall("s", "run", "run_flow", 1, 1, {"flow": "milestone"}), e)
    runs = [x for x in events if x.startswith("run") or x.endswith("TIP")]
    assert runs == [
        "tip milestone/x-M4 TIP", "run M4", "tip milestone/x-M5 TIP", "run M5",
        "tip milestone/x-M6 TIP", "run M6",
    ], runs  # fmt: skip


def test_the_release_refuses_while_a_reopen_has_no_later_merge(tmp_path: Path) -> None:
    events, e = _resumed(tmp_path, {})
    for r in ({"t": "reopen", "M": "M4", "T": "T1"}, {"t": "reopen", "M": "M5", "T": "T4"},
              {"t": "merged", "kind": "milestone", "M": "M5", "sha": "c"}):  # fmt: skip
        ledger.add(tmp_path, "x", r)
    res = native.run_flow(StepCall("s", "run", "run_flow", 1, 1, {"flow": "release"}), e)
    assert res.outcome == "parked" and "M4" in res.log and "M5" not in res.log
    assert events == [] and (res.output or {}).get("reopenAt") == "milestones"
