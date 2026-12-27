"""`milestones.maxParallel` caps the milestones one run builds at once; the commit subject of a
task merge is a Conventional Commit and both its forms are read."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine.config import milestones_max_parallel
from factory_engine.integrity import merge_subjects, merged_task
from factory_engine.ports import StepCall
from factory_engine.record import RunRecord
from factory_engine.schema import SchemaError
from factory_engine.stepkit import native
from factory_engine.stepkit.fake import FakeTasks

from .test_native import FakeAgent, env


def _repo(tmp_path: Path, yaml_text: str | None) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    if yaml_text is not None:
        (tmp_path / ".factory").mkdir()
        (tmp_path / ".factory" / "factory.yaml").write_text(yaml_text)


def _peak(
    tmp_path: Path, milestones: list[dict[str, Any]], expect: int, hold: float = 0
) -> tuple[int, list[str]]:
    """The most milestones at work at once; each waits (at most 30 s) until `expect` are, or all have started."""
    lock, now, peak, started = threading.Lock(), [0], [0], []

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        with lock:
            now[0] += 1
            peak[0] = max(peak[0], now[0])
            started.append(key)
        deadline = time.monotonic() + 30
        while now[0] < expect and len(started) < len(milestones) and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(hold)  # stays at work a while, so a second one that may start overlaps it
        with lock:
            now[0] -= 1
        return RunRecord(run_id=key, flow=flow, status="done", reason="")

    plan = {"milestones": milestones, "continueOnOpen": True}
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan, subflow=sub)
    res = native.run_flow(StepCall("s", "run", "run_flow", 1, 1, {"flow": "milestone"}), e)
    assert res.outcome in ("done", "parked"), res.log
    return peak[0], started


MS = [{"id": f"M{n}", "risky": True, "covers": [], "tasks": [{"id": f"T{n}", "files": [f"f{n}"]}]} for n in range(1, 6)]


def test_without_a_cap_milestones_start_one_at_a_time(tmp_path: Path) -> None:
    _repo(tmp_path, None)  # `maxParallel` unset means 1 (2.22); a large number lifts the cap
    assert _peak(tmp_path, MS, 1, hold=0.1)[0] == 1


def test_the_cap_holds_milestones_back_until_an_earlier_one_finishes(tmp_path: Path) -> None:
    _repo(tmp_path, "milestones:\n  maxParallel: 2\n")
    peak, started = _peak(tmp_path, MS, 2)
    assert peak == 2 and sorted(started) == [m["id"] for m in MS]


def test_the_cap_still_respects_needs(tmp_path: Path) -> None:
    _repo(tmp_path, "milestones:\n  maxParallel: 3\n")
    ms = [
        {"id": "M1", "risky": True, "covers": [], "tasks": [{"id": "T1", "files": ["a"]}]},
        {"id": "M2", "risky": True, "covers": [], "tasks": [{"id": "T2", "files": ["b"], "needs": ["T1"]}]},
    ]
    assert _peak(tmp_path, ms, 1) == (1, ["M1", "M2"])


@pytest.mark.parametrize("bad", ["0", "-1", "two", "true", "1.5"])
def test_a_bad_cap_is_refused(tmp_path: Path, bad: str) -> None:
    _repo(tmp_path, f"milestones:\n  maxParallel: {bad}\n")
    with pytest.raises(SchemaError, match="milestones.maxParallel"):
        milestones_max_parallel(tmp_path)


def test_a_task_merge_is_read_in_the_new_and_the_old_form() -> None:
    assert merge_subjects("x-M1-T1") == ("chore(factory): merge x-M1-T1", "factory-merge: x-M1-T1")
    for subject in merge_subjects("x-M1-T1"):
        assert merged_task(subject) == "x-M1-T1"
    assert merged_task("chore(factory): sync the base into the release candidate") is None
