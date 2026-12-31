"""The 18 rounds of suites of a real milestone (run 153), replayed through the real gate: what each
round found is what the record says, only the jobs do not run. It shows which jobs the gate starts,
and so how long the checks take.

What the record does not hold: round 7 (it was stopped and has no end), the load of the machine, and
a repeat after a time limit where the old gate made none (taken as a pass of the suite's usual
length). The base never moves here, so its results are read again where the record ran them again.
The repairs are taken as they were, and that makes the time after a best case: a suite that is held
back can hide a failure, which would come up one round later. The test counts those."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

import pytest

from factory_engine import gate_run
from factory_engine.stepkit import checks, gate
from tests.test_gate_run import Fixture

ROUNDS = json.loads((Path(__file__).parent / "fixtures" / "recorded_rounds.json").read_text())[
    "rounds"
]
CHEAP = 8.3  # minutes of the project's own checks with their setup: the longest one on record
SLEPT = 180.0  # one job "ran" 194 minutes under a limit of 15: its Mac slept
SUITES = ("sound", "parts-a", "parts-b", "screens", "journeys-a", "journeys-b")


def usual(suite: str) -> float:
    return mean(j["minutes"] for r in ROUNDS for j in r["jobs"]
                if j["suite"] == suite and j["result"] == "pass" and j["minutes"] < 60)  # fmt: skip


class Replay:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # `--numbers` is the option the change itself brings
        suites = [{"name": s, "cmd": f"npm run {s}"} for s in SUITES if s != "screens"]
        suites.insert(3, {"name": "screens", "cmd": "npm run screens -- --numbers"})
        scripts = {s: f"node {s}.mjs" for s in SUITES}
        files = {"package.json": json.dumps({"scripts": scripts}), "screens.mjs": "// --only\n"}
        self.f = Fixture(tmp, suites, files=files)
        (self.f.repo / "screens.mjs").write_text("// --only --numbers\n")
        self.f.commit("start")
        self.round: dict[str, Any] = {}
        self.left: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.ran: dict[int, list[tuple[str, str]]] = defaultdict(list)
        self.minutes: dict[int, float] = defaultdict(float)
        self.later: dict[int, list[str]] = {}  # red on record, not started here
        self.passed_cheap = False
        monkeypatch.setattr(gate_run, "launch_job", self.launch)
        monkeypatch.setattr(gate_run, "run_setup", lambda *a: True)
        if hasattr(gate, "cheap_first"):
            monkeypatch.setattr(gate.verify, "repo_checks", self.cheap)

    def cheap(self, *a: Any) -> checks.Outcome:
        if self.passed_cheap:
            return checks.Outcome()  # this very code passed them already
        self.minutes[self.round["round"]] += CHEAP
        if self.round.get("cheapChecks") == "fail":
            return checks.Outcome(ok=False, ran=True, failed=[("cheap", 1, "error: types")])
        self.passed_cheap = True
        return checks.Outcome()

    def launch(self, jobdir: Path, cmd: str, cwd: Path, heavy: Any, **kw: Any) -> bool:
        suite, side = heavy["suite"].split()
        recorded = self.left[suite, side]
        job = recorded.pop(0) if recorded else {"minutes": usual(suite), "result": "pass"}
        self.ran[self.round["round"]].append((suite, side))
        self.minutes[self.round["round"]] += job["minutes"]
        text = f"FAILED {suite}::one - broken" if side == "candidate" else "Unknown option"
        jobdir.mkdir(parents=True)
        (jobdir / "job.json").write_text("{}")
        (jobdir / "out.txt").write_text("" if job["result"] == "pass" else text)
        (jobdir / "result.json").write_text(
            json.dumps({"rc": int(job["result"] != "pass"), "timedOut": job["result"] == "limit"})
        )
        return True

    def play(self, r: dict[str, Any]) -> str:
        self.round, self.left = r, defaultdict(list)
        for j in r["jobs"]:
            self.left[j["suite"], j["side"]].append(dict(j))
        if r.get("resume"):
            self.f.leg.add({"t": "resume", "M": "M1"})
        if not r.get("sameCodeAs"):
            self.f.commit(f"repair-{r['round']}")
            self.passed_cheap = False
        out = gate.suites_run(self.f.doc, self.f.kit)
        seen = {s for s, _ in self.ran[r["round"]]}
        red = {j["suite"] for j in r["jobs"] if j["side"] == "candidate" and j["result"] != "pass"}
        self.later[r["round"]] = sorted(red - seen)
        return str(gate.suites_eval(out, self.f.kit)["outcome"])


def test_the_recorded_rounds_cost_a_third_less_and_none_turns_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gate_run, "LOOKS", (0.0, 0.0))
    replay = Replay(tmp_path, monkeypatch)
    came = {r["round"]: replay.play(r) for r in ROUNDS if r["jobs"] or r.get("sameCodeAs")}
    before = sum(j["minutes"] for r in ROUNDS for j in r["jobs"])
    after = sum(replay.minutes.values())
    with capsys.disabled():
        print(f"\nrun time of the checks: {before / 60:.1f} h before, {after / 60:.1f} h after; "
              f"without the sleep {(before - SLEPT) / 60:.1f} h and {(after - SLEPT) / 60:.1f} h")  # fmt: skip
        for r in ROUNDS:
            n, was = r["round"], sum(j["minutes"] for j in r["jobs"])
            print(f"  round {n}: {was:.0f} -> {replay.minutes[n]:.0f} min, {came.get(n)}"
                  + (f"; not seen yet: {hid}" if (hid := replay.later.get(n)) else ""))
    was = {r["round"]: r["outcome"] for r in ROUNDS}
    greener = [n for n, o in came.items() if o == "passed" and was[n] != "passed"]
    assert not greener
    assert round(before / 60, 1) == 22.3 and after < before * 0.7
    assert replay.ran[6] == [("screens", "candidate")]  # it failed before: nothing else starts
    assert not any(side == "base" and s == "screens" for v in replay.ran.values() for s, side in v)
    assert not replay.ran[12] and not replay.ran[18]  # the cheap checks were red
