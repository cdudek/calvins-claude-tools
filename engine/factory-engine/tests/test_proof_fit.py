"""F5: a storage proof reads back the object and value written; a speed proof compares one
workload and unit, in the direction the claim names."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.light import ChangeNotes
from factory_engine.stepkit import proof

POST = "curl -X POST localhost:3000/orders -d '{\"order\": 42}'"


def _fit(kind: str, runs: list[tuple[str, str]], claim: str = "faster") -> str:
    notes = ChangeNotes(requirements={"req-1": claim}, kinds={"req-1": kind})
    ev: dict[str, Any] = {"command": runs[-1][0], "observed": ""}
    return proof._fit(kind, "req-1", ev, notes, runs, Path("."), runs)[0]


def test_storage_round_trip_of_the_same_object_and_value_fits() -> None:
    assert _fit("data", [(POST, "ok"), ("curl localhost:3000/orders", '[{"order": 42}]')]) == ""


def test_storage_read_of_another_object_is_refused() -> None:
    assert _fit("data", [(POST, "ok"), ("curl localhost:3000/health", '{"order": 42}')])


def test_storage_read_without_the_written_value_is_refused() -> None:
    assert _fit("data", [(POST, "ok"), ("curl localhost:3000/orders", '[{"order": 7}]')])


SWITCH = ("git checkout base", "Switched to branch 'base'")  # the revision changes here


def test_speed_improvement_of_one_workload_fits() -> None:
    runs = [("hyperfine ./bench", "mean 120 ms"), SWITCH, ("hyperfine ./bench", "mean 100 ms")]
    assert _fit("perf", runs) == ""


def test_two_runs_on_one_revision_prove_nothing() -> None:
    """A warm cache on one checkout is not a before and after."""
    runs = [("hyperfine ./bench", "mean 120 ms"), ("hyperfine ./bench", "mean 100 ms")]
    assert "revision" in _fit("perf", runs)


def test_a_worktree_or_rev_parse_change_binds_each_run_to_its_revision() -> None:
    a = [("git rev-parse HEAD", "a" * 40), ("hyperfine ./bench", "mean 120 ms")]
    b = [("git rev-parse HEAD", "b" * 40), ("hyperfine ./bench", "mean 100 ms")]
    assert _fit("perf", a + b) == ""
    c = [("cd ../base && hyperfine ./bench", "mean 120 ms")]
    assert _fit("perf", c + [("hyperfine ./bench", "mean 100 ms")]) == ""


def test_slower_claimed_faster_is_refused() -> None:
    runs = [("hyperfine ./bench", "mean 100 ms"), SWITCH, ("hyperfine ./bench", "mean 120 ms")]
    assert _fit("perf", runs)


def test_different_workloads_are_refused() -> None:
    runs = [("hyperfine ./bench a", "mean 120 ms"), SWITCH, ("hyperfine ./bench b", "mean 100 ms")]
    assert _fit("perf", runs)


def test_a_throughput_claim_needs_the_number_to_rise() -> None:
    up = [("benchmark x", "900 req/s"), SWITCH, ("benchmark x", "1200 req/s")]
    assert _fit("perf", up, "raise throughput") == ""
    down = [("benchmark x", "1200 req/s"), SWITCH, ("benchmark x", "900 req/s")]
    assert _fit("perf", down, "raise throughput")
