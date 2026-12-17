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


def _fit2(runs: list[tuple[str, str]], claim: str) -> tuple[str, str]:
    notes = ChangeNotes(requirements={"req-1": claim}, kinds={"req-1": "perf"})
    ev: dict[str, Any] = {"command": runs[-1][0], "observed": ""}
    return proof._fit("perf", "req-1", ev, notes, runs, Path("."), runs)


def test_compatible_units_are_normalised() -> None:
    runs = [("hyperfine ./b", "mean 1.2 s"), SWITCH, ("hyperfine ./b", "mean 800 ms")]
    assert _fit("perf", runs) == ""
    worse = [("hyperfine ./b", "mean 800 ms"), SWITCH, ("hyperfine ./b", "mean 1.2 s")]
    assert _fit("perf", worse)


def test_a_loose_word_in_the_claim_does_not_flip_the_direction() -> None:
    runs = [("hyperfine ./b", "mean 100 ms"), SWITCH, ("hyperfine ./b", "mean 150 ms")]
    assert _fit("perf", runs, "avoid higher latency")


def test_the_check_declares_its_direction_and_unit() -> None:
    runs = [("benchmark x", "score 10 ms"), SWITCH, ("benchmark x", "score 12 ms")]
    assert _fit("perf", runs, "direction: higher") == ""
    bare = [("benchmark x", "120"), SWITCH, ("benchmark x", "100")]
    assert _fit2(bare, "unit: ms, direction: lower") == ("", "")
    assert _fit2(bare[::-1], "unit: ms, direction: lower")[0]


def test_a_bare_number_without_a_declaration_is_flagged_not_judged() -> None:
    bare = [("benchmark x", "120"), SWITCH, ("benchmark x", "100")]
    why, flag = _fit2(bare, "faster")
    assert why == "" and flag


def _data(runs: list[tuple[str, str]]) -> tuple[str, str]:
    notes = ChangeNotes(requirements={"req-1": "stores it"}, kinds={"req-1": "data"})
    ev: dict[str, Any] = {"command": runs[-1][0], "observed": ""}
    return proof._fit("data", "req-1", ev, notes, runs, Path("."), runs)


FILE_POST = "curl -X POST localhost:3000/orders -d @payload.json"


def test_a_failed_write_never_proves_storage() -> None:
    runs = [
        (FILE_POST, "HTTP/1.1 500 Internal Server Error"),
        ("curl localhost:3000/orders", "404"),
    ]
    assert _data(runs)[0]
    assert _data([(POST, "500"), ("curl localhost:3000/orders", '[{"order": 42}]')])[0]


def test_a_write_with_no_identifiable_value_is_flagged_not_passed() -> None:
    runs = [(FILE_POST, "201 Created"), ("curl localhost:3000/orders", "[]")]
    why, flag = _data(runs)
    assert why == "" and flag


def test_a_passing_round_trip_test_run_proves_storage() -> None:
    runs = [
        (FILE_POST, "201"),
        ("pytest tests/test_store.py::test_orders_round_trip", "1 passed"),
    ]
    assert _data(runs) == ("", "")
    red = [(FILE_POST, "201"), ("pytest tests/test_store.py::test_orders_round_trip", "1 failed")]
    assert _data(red)[0]


def test_a_projection_is_compared_by_value_not_field_name() -> None:
    runs = [
        ("curl -X PUT localhost:3000/users/1 -d 'name=alice'", "200"),
        ("curl localhost:3000/users/1/name", "alice"),
    ]
    assert _data(runs) == ("", "")
    wrong = [runs[0], ("curl localhost:3000/users/1/name", "bob")]
    assert _data(wrong)[0]


def test_one_command_that_measures_base_and_candidate_is_flagged_not_refused() -> None:
    out = (
        "Benchmark 1: ./base\n  Time (mean): 120.3 ms\nBenchmark 2: ./cand\n  Time (mean): 98.1 ms"
    )
    why, flag = _fit2([("hyperfine ./base ./cand", out)], "faster")
    assert why == "" and flag
    assert _fit2([("hyperfine ./base", "Time (mean): 120 ms")], "faster")[0]
