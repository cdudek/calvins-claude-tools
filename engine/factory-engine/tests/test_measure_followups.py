"""M2 follow-ups: heavy-lock wait per step kind, and run records readable across versions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from factory_engine import gate_run, metrics
from tests.test_metrics import START, FakeGh, pr_view, repo  # noqa: F401


def test_the_gate_writes_the_step_that_launched_a_job_into_its_timing_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_gate_run import Fixture, wait_for

    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(tmp_path / "heavy.lock"))
    f = Fixture(tmp_path, [])
    f.doc["step"] = "gate"  # the stdin document of a script step names its flow step
    g = f.gate()
    assert g.step == "gate"
    assert gate_run.checkpoint(g, "unit", "true", "candidate", f.repo, f.target) is None  # launched
    timings = g.state_dir / "timings.jsonl"
    assert wait_for(lambda: timings.exists())
    assert json.loads(timings.read_text().splitlines()[0])["step"] == "gate"


def test_heavy_wait_is_summed_per_step_kind_and_unattributed_waits_are_unknown(
    repo: Path,  # noqa: F811
) -> None:
    state = repo / ".factory" / "state"
    state.mkdir(parents=True)
    job = {"kind": "job", "change": "chg", "heavy": True, "enqueue": START}
    jobs = [
        {**job, "step": "build", "start": START + 40},
        {**job, "step": "build", "start": START + 2},
        {**job, "step": "ghost", "start": START + 11},  # no span of its own: still listed
        {**job, "start": START + 7},  # a line from before the step id was written
        {**job, "step": "standards", "start": START + 3, "change": "other"},
    ]
    (state / "timings.jsonl").write_text("".join(json.dumps(j) + "\n" for j in jobs))
    data = metrics.collect(repo, shell=FakeGh(pr_view()))
    waits = {s["step"]: s["heavyWaitSeconds"] for s in data["steps"]}
    assert waits["build"] == 42 and waits["ghost"] == 11 and waits["unknown"] == 7
    assert waits["standards"] == 0  # another change's wait is not this one's
    assert data["runs"][0]["heavyWaitSeconds"] == 60  # the per-run total stays
    assert "unknown" in metrics.render(data)
