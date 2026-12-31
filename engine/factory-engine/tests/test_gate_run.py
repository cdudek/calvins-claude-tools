"""The native gate (P4): detached jobs, the heavy lock, checkpoints, candidate against base, the
environment-failure routing and the receipt. Real git repos and real detached workers; the only
fake is the 1.x integrity call, which P3 replaces."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run
from factory_engine.change import Change
from factory_engine.gate_run import ENV_FAIL, Gate, GateResult
from factory_engine.loader import load_merged
from factory_engine.stepkit import gate
from factory_engine.stepkit.checks import environment
from factory_engine.stepkit.kit import Kit
from factory_engine.tasks import env_failure

M1: dict[str, Any] = {"id": "M1", "tasks": [{"id": "T1", "files": ["a.txt"]}]}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip


def wait_for(pred: Callable[[], bool], secs: float = 20) -> bool:
    end = time.time() + secs
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture(autouse=True)
def lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "cache" / "heavy.lock"
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(path))  # the detached worker is a new process
    return path


# ---- detached jobs and the heavy lock (1.9.0, from S/test_speed_disk.py) ----


def spawn(tmp: Path, name: str, cmd: str, heavy: dict[str, str] | None, **kw: Any) -> Path:
    jd = tmp / "jobs" / name
    assert gate_run.launch_job(jd, cmd, jd.parent, heavy, **kw)
    return jd


def test_a_heavy_job_queues_behind_the_holder_and_never_times_out_while_waiting(
    tmp_path: Path,
) -> None:
    a = spawn(tmp_path, "a", "touch a-started; while [ ! -e release ]; do sleep 0.05; done",
              {"repo": "/r1", "suite": "unit candidate"})  # fmt: skip
    assert wait_for(lambda: (tmp_path / "jobs" / "a-started").exists())
    b = spawn(tmp_path, "b", "touch b-started", {"repo": "/r2", "suite": "e2e candidate"})
    assert wait_for(lambda: gate_run.job_state(b)[0] == "queued")
    assert gate_run.job_state(a)[0] == "running"
    assert "unit candidate in /r1" in gate_run.heavy_holder()
    assert "unit candidate in /r1" in json.loads((b / "queued").read_text())["behind"]
    assert not (tmp_path / "jobs" / "b-started").exists()
    (tmp_path / "jobs" / "release").write_text("")
    assert wait_for(lambda: gate_run.job_state(b)[0] == "done")
    done = json.loads((b / "result.json").read_text())
    done.pop("load", None)  # this machine's load, when it is high
    assert done == {"rc": 0, "timedOut": False}
    assert (tmp_path / "jobs" / "b-started").exists()
    assert wait_for(lambda: gate_run.heavy_holder() == "another run")  # the holder goes with it


def test_a_job_without_the_heavy_flag_ignores_the_lock(tmp_path: Path, lock: Path) -> None:
    jd = spawn(tmp_path, "plain", "true", None)
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "done") and not lock.exists()


def test_the_timeout_starts_after_the_slot_is_taken(tmp_path: Path) -> None:
    a = spawn(tmp_path, "a", "touch a-started; sleep 1.5", {"repo": "r", "suite": "s"}, timeout=1)
    assert wait_for(lambda: (tmp_path / "jobs" / "a-started").exists())
    b = spawn(tmp_path, "b", "true", {"repo": "r", "suite": "t"}, timeout=1)  # waits past 1 s
    assert wait_for(lambda: gate_run.job_state(b)[0] == "done")
    assert json.loads((b / "result.json").read_text())["timedOut"] is False
    assert wait_for(lambda: gate_run.job_state(a)[0] == "done")
    assert json.loads((a / "result.json").read_text())["timedOut"] is True


def test_admission_pauses_on_critical_memory_pressure_and_resumes_after_calm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    level = tmp_path / "pressure"
    level.write_text("critical")
    monkeypatch.setenv("FACTORY_PRESSURE_FILE", str(level))
    monkeypatch.setenv("FACTORY_PRESSURE_POLL", "0.05")
    a = spawn(tmp_path, "a", "touch a-started", {"repo": "r", "suite": "a candidate"})
    assert wait_for(lambda: (a / "queued").exists() and "reason" in (a / "queued").read_text())
    assert json.loads((a / "queued").read_text())["reason"] == "memory pressure is critical"
    assert gate_run.job_state(a)[0] == "queued" and not (tmp_path / "jobs" / "a-started").exists()
    level.write_text("normal")
    assert wait_for(lambda: gate_run.job_state(a)[0] == "done")


def test_two_callers_never_launch_the_same_run_twice(tmp_path: Path) -> None:
    jd = tmp_path / "jobs" / "k"
    jd.parent.mkdir()
    claim = open(jd.with_name("k.claim"), "a+")
    fcntl.flock(claim, fcntl.LOCK_EX)  # another caller is launching
    assert gate_run.launch_job(jd, "true", jd.parent) is False and not (jd / "job.json").exists()
    claim.close()  # a launcher that died: its claim goes with it
    assert gate_run.launch_job(jd, "true", jd.parent) is True
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "done")


def test_liveness_is_the_worker_lock_and_a_crashed_runs_suite_is_killed_before_the_relaunch(
    tmp_path: Path,
) -> None:
    jd = tmp_path / "jobs" / "c"
    jd.mkdir(parents=True)
    (jd / "job.json").write_text("{}")
    (jd / "pid").write_text(str(os.getpid()))  # a live pid proves nothing
    live = open(jd / "live", "a+")
    assert gate_run.job_state(jd)[0] == "lost"  # nobody holds the live lock
    fcntl.flock(live, fcntl.LOCK_EX)
    assert gate_run.job_state(jd)[0] == "running"
    assert gate_run.launch_job(jd, "true", jd.parent) is False  # the worker lives
    (jd / "queued").write_text("{}")
    assert gate_run.job_state(jd)[0] == "queued"
    live.close()
    orphan = subprocess.Popen(["sleep", "60"], start_new_session=True)
    (jd / "pgid").write_text(str(orphan.pid))
    (jd / "queued").unlink()
    assert gate_run.job_state(jd)[0] == "lost"
    assert gate_run.launch_job(jd, "true", jd.parent) is True
    assert orphan.wait(timeout=10) != 0  # killed by the reap
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "done")


def test_a_run_for_other_code_is_stale_and_never_certifies(tmp_path: Path) -> None:
    jd = spawn(tmp_path, "s", "touch ran", None, sha="0" * 40)  # the checkout is not at that code
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "done")
    assert json.loads((jd / "result.json").read_text())["stale"] is True
    assert not (tmp_path / "jobs" / "ran").exists()


def test_a_live_run_is_never_relaunched(tmp_path: Path) -> None:
    jd = spawn(tmp_path, "live", "while [ ! -e release ]; do sleep 0.05; done", None)
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "running")
    assert gate_run.launch_job(jd, "true", tmp_path, None) is False
    (tmp_path / "jobs" / "release").write_text("")
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "done")
    assert not (jd / "result.json.tmp").exists()


def test_every_job_leaves_a_timing_line_outside_the_ledger(tmp_path: Path) -> None:
    timing = {"dir": str(tmp_path / "state"), "change": "c", "M": "M1", "digest": "abc",
              "name": "unit"}  # fmt: skip
    jd = spawn(tmp_path, "t", "true", {"repo": "r", "suite": "unit candidate"}, timing=timing)
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "done")
    assert wait_for(lambda: (tmp_path / "state" / "timings.jsonl").exists())
    rec = json.loads((tmp_path / "state" / "timings.jsonl").read_text().splitlines()[0])
    assert rec["kind"] == "job" and rec["suite"] == "unit candidate" and rec["heavy"] is True
    assert rec["enqueue"] <= rec["start"] <= rec["end"]
    assert (rec["change"], rec["M"], rec["digest"]) == ("c", "M1", "abc")


def test_a_suite_runs_headless_with_no_bytecode_so_the_tree_stays_clean(tmp_path: Path) -> None:
    jd = spawn(tmp_path, "env", 'echo "$PYTHONDONTWRITEBYTECODE $CI"', None)  # defect 49
    assert wait_for(lambda: gate_run.job_state(jd)[0] == "done")
    assert (jd / "out.txt").read_text().split()[0] == "1"


# ---- the gate over a real repo ----


class Fixture:
    def __init__(
        self,
        tmp: Path,
        suites: list[dict[str, str]],
        setup: str = "true",
        files: dict[str, str] | None = None,
        ignore_in_tree: bool = True,
    ) -> None:
        self.repo = tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        plan = {"change": "x", "base": "main", "setup": setup, "tests": {"suites": suites},
                "milestones": [M1]}  # fmt: skip
        (self.repo / "changes/x").mkdir(parents=True)
        (self.repo / "changes/x/plan.md").write_text(
            "# plan\n\n```json factory\n" + json.dumps(plan) + "\n```\n"
        )
        ignore = ".factory/\n.worktrees/\n__pycache__/\n"
        if ignore_in_tree:
            (self.repo / ".gitignore").write_text(ignore)
        else:  # a base with no code at all, a greenfield app's
            (self.repo / ".git/info/exclude").write_text(ignore)
        for name, text in (files or {}).items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")
        self.target = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.target)
        state = self.repo / ".factory/state"
        state.mkdir(parents=True)
        (state / "M1.json").write_text(
            json.dumps({"target": self.target, "tasks": {"T1": {"empty": True}}})
        )
        self.leg = Change(self.repo, "changes/x/plan.md", self.target, "x")
        self.kit = Kit(change=self.leg, cwd=self.repo)
        self.doc = {"inputs": {"change": {"planPath": "changes/x/plan.md", "approved": self.target,
                                          "slug": "x"}, "milestone": M1}}  # fmt: skip

    def gate(self) -> Gate:
        return Gate.from_doc(self.doc, self.kit)

    def commit(self, name: str) -> None:
        (self.repo / name).write_text("x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", f"add {name}")

    def merge_task(self) -> None:
        """A `factory-merge:` commit on the milestone branch: what `finish` leaves."""
        git(self.repo, "checkout", "-q", "-b", "task", self.target)
        (self.repo / "a.txt").write_text("work\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "T1 work")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "--no-ff", "-q", "-m", "factory-merge: x-M1-T1", "task")
        (self.repo / ".factory/state/M1.json").write_text(
            json.dumps({"target": self.target, "tasks": {}})
        )

    def wait_jobs(self) -> None:
        """Wait for the detached jobs of the gate, the way a flow's poll interval does."""
        jobs = self.gate().jobs_dir
        assert wait_for(
            lambda: (
                not jobs.is_dir()
                or all(
                    gate_run.job_state(d)[0] in ("done", "none")
                    for d in jobs.iterdir()
                    if d.is_dir()
                )
            )
        )

    def drive(self, max_polls: int = 12) -> GateResult:
        """Poll the gate until nothing is pending."""
        res = gate_run.evaluate(self.gate())
        for _ in range(max_polls):
            if not res.pending:
                return res
            self.wait_jobs()
            res = gate_run.evaluate(self.gate())
        raise AssertionError(f"still pending after {max_polls} polls: {res.lines}")


def suite(cmd: str, name: str = "unit") -> dict[str, str]:
    return {"name": name, "cmd": cmd}


def test_a_green_suite_passes_and_the_receipt_names_code_target_and_base(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("true")])
    f.commit("b.txt")
    res = f.drive()
    assert (res.code, res.failed) == (0, []) and "GATE tests OK unit" in res.lines
    rec = gate_run.record_gate(f.gate())
    assert rec["t"] == "gate" and rec["M"] == "M1" and rec["target"] == f.target
    assert rec["codeSha"] == f.leg.code_sha("HEAD", f.repo) and rec["baseOid"] == f.target
    cps = [r for r in f.leg.records() if r["t"] == "checkpoint"]
    assert [(c["side"], c["result"]) for c in cps] == [("candidate", "PASS")]  # base never ran
    # a poll of the same code costs nothing: no second job, the checkpoint answers
    before = len(f.leg.records())
    assert gate_run.evaluate(f.gate()).code == 0 and len(f.leg.records()) == before


FLAKY_RED = "if [ -e NEWBAD ]; then echo 'FAILED t.py::test_new - boom'; fi; "
FLAKY_RED += "echo 'FAILED t.py::test_old - old'; exit 1"


def test_a_failure_the_base_already_has_is_pre_existing_and_does_not_fail_the_gate(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [suite(FLAKY_RED)])
    f.commit("b.txt")  # the candidate adds nothing red
    res = f.drive()
    assert res.code == 0 and "GATE tests PRE-EXISTING unit" in res.lines
    assert {c["side"] for c in f.leg.records() if c["t"] == "checkpoint"} == {"candidate", "base"}
    assert not (f.repo / ".worktrees/x-M1-baseline").exists()  # the baseline goes with the gate


def test_a_base_with_no_code_runs_its_side_and_compares(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite(FLAKY_RED)], ignore_in_tree=False)
    f.commit("NEWBAD")
    res = f.drive()
    assert res.code == 1 and res.failed == ["tests"]  # test_new is new against the empty base
    assert {c["side"] for c in f.leg.records() if c["t"] == "checkpoint"} == {"candidate", "base"}


def test_a_suite_whose_project_does_not_exist_yet_is_pre_existing_on_an_empty_base(
    tmp_path: Path,
) -> None:
    # a greenfield app's crate that a later milestone creates: both sides fail the same way
    f = Fixture(tmp_path, [suite("echo 'FAILED t.py::test_x - no project'; exit 1")],
                ignore_in_tree=False)  # fmt: skip
    f.commit("b.txt")
    res = f.drive()
    assert res.code == 0 and "GATE tests PRE-EXISTING unit" in res.lines


def test_a_suite_with_no_project_on_either_side_reads_pre_existing(tmp_path: Path) -> None:
    msg = "ERR_PNPM_NO_IMPORTER_MANIFEST_FOUND  No package.json was found in /home"
    f = Fixture(tmp_path, [suite(f"echo '{msg}'; exit 1")], ignore_in_tree=False)
    f.commit("b.txt")
    res = f.drive()
    assert res.code == 0 and "GATE tests PRE-EXISTING unit" in res.lines


def test_flaky_reruns_after_a_resume_count_by_ledger_position_not_their_own_n() -> None:
    recs = [{"t": "resume"}] * 47 + [{"t": "resume"}]  # the resume is record 48
    recs += [{"t": "attempt", "kind": "flaky", "M": "M4", "name": "types", "n": 1}]
    assert (
        gate_run.flaky_count(recs, "M4", "types", gate_run.resumed([{"t": "resume", "n": 48}])) == 1
    )


def test_pnpm_missing_binary_is_an_environment_failure() -> None:
    assert gate_run.ENV_FAIL.search(' ERR_PNPM_RECURSIVE_EXEC_FIRST_FAIL  Command "tsc" not found')


def test_a_new_failure_against_the_base_fails_the_gate_and_names_it(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite(FLAKY_RED)])
    f.commit("NEWBAD")
    res = f.drive()
    assert res.code == 1 and res.failed == ["tests"]
    assert any("new failing tests: t.py::test_new" in ln for ln in res.lines)


def test_integrity_and_the_rule_test_fail_the_gate_before_the_suites_matter(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [suite("true")])
    f.merge_task()
    f.commit("b.txt")  # a file no task of M1 owns, next to the task's own a.txt
    res = f.drive()
    assert res.failed == ["integrity"]
    assert "INTEGRITY FAIL outside milestone M1: b.txt" in res.lines
    assert not any(ln.startswith("NEXT:") for ln in res.lines)
    git(f.repo, "reset", "-q", "--hard", "HEAD~1")
    assert f.drive().code == 0
    ruled = {
        **f.doc["inputs"],
        "milestone": {**M1, "tasks": [{**M1["tasks"][0], "ruleTest": True}]},
    }
    f.doc = {"inputs": ruled}
    assert f.drive().code == 0  # the rule test merged: it counts
    f.doc = {
        "inputs": {
            **ruled,
            "milestone": {
                "id": "M1",
                "tasks": [{"id": "T9", "files": ["a.txt"], "ruleTest": True}],
            },
        }
    }
    res = f.drive()
    assert res.failed == ["ruletest"]


def test_a_gate_with_no_target_or_no_finished_task_says_which(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("true")])
    (f.repo / ".factory/state/M1.json").write_text(json.dumps({"target": None, "tasks": {}}))
    res = gate_run.evaluate(f.gate())
    assert res.failed == ["target"] and res.code == 1
    (f.repo / ".factory/state/M1.json").write_text(json.dumps({"target": f.target, "tasks": {}}))
    res = gate_run.evaluate(f.gate())
    assert res.failed == ["integrity"] and "no task has passed `finish`" in res.lines[0]


def test_a_release_candidate_on_the_integration_tip_has_no_merge_left_to_check(
    tmp_path: Path,
) -> None:
    """Run nymphes-desktop-v1: every milestone merged into the integration ref and was checked
    there; the release candidate sits on that tip, so no `factory-merge` lies above the target."""
    f = Fixture(tmp_path, [suite("true")])
    (f.repo / ".factory/state/M1.json").write_text(json.dumps({"target": f.target, "tasks": {}}))
    f.doc["inputs"]["release"] = True
    assert "integrity" not in gate_run.evaluate(f.gate()).failed
    del f.doc["inputs"]["release"]  # the receipt step after a restart: the ledger holds the merge
    assert "integrity" in gate_run.evaluate(f.gate()).failed
    f.leg.add({"t": "merged", "kind": "milestone", "M": "M1", "sha": f.target})
    assert "integrity" not in gate_run.evaluate(f.gate()).failed


# ---- a suite's own time and milestones ----


def test_a_suite_runs_as_long_as_the_plan_says(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [{**suite("sleep 3"), "timeout": 1}])  # type: ignore[dict-item]
    f.commit("b.txt")
    gate_run.evaluate(f.gate())
    f.wait_jobs()
    gate_run.evaluate(f.gate())
    (row,) = [r for r in f.leg.records() if r["t"] == "checkpoint"]
    assert row["result"] == "TIMEOUT"
    # the plan gives it more time: the old TIMEOUT is no answer any more
    g = f.gate()
    g.plan["tests"]["suites"][0]["timeout"] = 30
    assert gate_run.evaluate(g).lines[-1] == "GATE tests PENDING unit"
    specs = [json.loads(x.read_text()) for x in g.jobs_dir.glob("*/job.json")]
    assert {x["timeout"] for x in specs} == {1, 30}
    f.wait_jobs()
    assert "GATE tests OK unit" in gate_run.evaluate(g).lines


def test_a_suite_runs_at_its_milestones_and_every_one_at_the_release(tmp_path: Path) -> None:
    late = {**suite("true", "slow"), "milestones": ["M2"]}
    f = Fixture(tmp_path, [suite("true"), late])  # type: ignore[list-item]

    def names() -> list[str]:
        return [s["name"] for s in gate_run.suites_of(f.gate())]

    assert names() == ["unit"]
    f.doc["inputs"]["milestone"] = {**M1, "id": "M2"}
    assert names() == ["unit", "slow"]
    f.doc["inputs"] |= {"milestone": M1, "release": True}
    assert names() == ["unit", "slow"]
    f.doc["inputs"] |= {"release": None, "milestones": [M1]}  # the release's receipt
    assert names() == ["unit", "slow"]


def test_a_step_around_a_long_suite_gets_its_time_too(tmp_path: Path) -> None:
    """The run's record has no suites: the time comes from the plan the owner approved."""
    from factory_engine.cli_go import engine_plan
    from factory_engine.context import RunContext
    from factory_engine.portset import PortSet

    def limits(name: str, **more: Any) -> tuple[Any, Any]:
        (tmp_path / name).mkdir()
        f = Fixture(tmp_path / name, [{**suite("true"), **more}, suite("true", "v")])
        plan = engine_plan(f.gate().plan, f.doc["inputs"]["change"])
        assert "tests" not in plan
        got = PortSet.real(RunContext(repo=f.repo, run_id="r"), plan)
        verifier = got.agent.ctx.role("verifier")  # type: ignore[attr-defined]
        script = got.script.ctx.role(None)  # type: ignore[attr-defined]
        return (verifier.deadline, verifier.idle_timeout), script.deadline

    assert limits("a") == limits("b", timeout=300) == ((3600, 900), 3600)
    assert limits("c", timeout=2700) == ((7200, 2700), 7200)  # on the candidate and on the base


# ---- waiting for a suite inside the step ----


def test_a_long_suite_is_waited_for_with_few_looks_and_the_checks_run_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the audit one build looked 10,478 times, each time with every check around the suite."""
    f = Fixture(tmp_path, [suite("sleep 3"), suite("sleep 1", "lint")])
    f.commit("b.txt")
    looked, slept, real, nap = [], [], gate_run.evaluate, time.sleep
    monkeypatch.setattr(gate_run, "evaluate", lambda g: looked.append(1) or real(g))
    monkeypatch.setattr(gate_run.time, "sleep", lambda s: slept.append(s) or nap(s))
    waits = tmp_path / "waits"
    monkeypatch.setenv(gate_run.WAITS, str(waits))
    res = gate_run.settle(f.gate())
    assert res.code == 0 and {"GATE tests OK unit", "GATE tests OK lint"} <= set(res.lines)
    assert len(looked) == 2 and not waits.exists()
    assert slept == sorted(slept) and slept[-1] > 5 * slept[0]  # less often the longer it takes


def test_a_failure_waits_for_the_base_too_and_a_step_without_suites_does_not_wait(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [suite(FLAKY_RED)])
    f.commit("NEWBAD")
    assert gate_run.settle(f.gate()).failed == ["tests"]
    (tmp_path / "2").mkdir()
    assert gate_run.settle(Fixture(tmp_path / "2", []).gate()).code == 0


def test_a_resume_finds_the_job_and_waits_on(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("echo x >> ../ran; sleep 2")])
    f.commit("b.txt")
    assert gate_run.evaluate(f.gate()).pending  # the engine stopped right after this
    assert gate_run.settle(f.gate()).code == 0
    assert (tmp_path / "ran").read_text() == "x\n"


def test_a_killed_job_starts_again_once_and_then_stops_the_run(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("echo x >> ../ran; sleep 30")])
    f.commit("b.txt")

    def kill() -> None:
        assert wait_for(lambda: list(f.gate().jobs_dir.glob("*/pgid")) != [])
        (job,) = [d for d in f.gate().jobs_dir.iterdir() if d.is_dir()]
        os.kill(int((job / "pid").read_text()), signal.SIGKILL)
        os.killpg(int((job / "pgid").read_text()), signal.SIGKILL)
        assert wait_for(lambda: gate_run.job_state(job)[0] == "lost")

    assert gate_run.evaluate(f.gate()).pending
    kill()
    assert gate_run.evaluate(f.gate()).pending  # started again
    kill()
    res = gate_run.settle(f.gate())
    assert res.code == 1 and not res.pending
    assert environment("\n".join(res.lines)) is not None  # parks, and no builder is sent
    assert (tmp_path / "ran").read_text() == "x\nx\n"
    assert gate_run.evaluate(f.gate()).pending  # the owner's resume starts it afresh
    kill()


def test_a_dead_job_is_counted_once_however_many_look(tmp_path: Path) -> None:
    job = tmp_path / "jobs" / "k"
    job.mkdir(parents=True)
    (job / "job.json").write_text("{}")
    (job / "pid").write_text("1111111")
    assert gate_run.job_state(job)[0] == "lost"
    assert [gate_run.died_twice(job) for _ in range(3)] == [False] * 3  # one death, three callers
    (job / "pid").write_text("2222222")  # it was started again, and that one died as well
    assert gate_run.died_twice(job) and not job.exists()


def test_a_death_stops_the_run_also_while_another_suite_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = Fixture(tmp_path, [suite("true"), suite("sleep 2", "slow")])
    f.commit("b.txt")
    real = gate_run.check_one

    def one(g: Gate, name: str, *a: Any) -> Any:
        return ("died", "candidate", [gate_run.DIED_TWICE]) if name == "unit" else real(g, name, *a)

    monkeypatch.setattr(gate_run, "check_one", one)
    res = gate_run.settle(f.gate())
    assert res.code == 1 and not res.pending and "ended twice" in "".join(res.lines)
    f.wait_jobs()


def test_a_resume_waits_for_the_job_that_still_runs(tmp_path: Path) -> None:
    """The resume's own ledger row used to give the suite a second job beside the first."""
    f = Fixture(tmp_path, [suite("echo x >> ../ran; sleep 2")])
    f.commit("b.txt")
    f.leg.add({"t": "resume"})
    assert gate_run.evaluate(f.gate()).pending
    f.leg.add({"t": "resume"})
    assert gate_run.settle(f.gate()).code == 0
    assert (tmp_path / "ran").read_text() == "x\n"


def test_a_failure_from_before_a_resume_runs_again(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("echo x >> ../ran; test -e ../fixed")])
    f.commit("b.txt")
    gate_run.settle(f.gate())
    before = (tmp_path / "ran").read_text().count("x")
    (tmp_path / "fixed").write_text("")
    f.leg.add({"t": "resume"})
    assert gate_run.settle(f.gate()).code == 0
    assert (tmp_path / "ran").read_text().count("x") == before + 1


def test_a_baseline_an_interrupted_run_left_at_another_base_is_made_anew(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("true")])
    f.commit("b.txt")
    assert gate_run.ensure_baseline(f.gate(), f.target)[1] is None
    newer = git(f.repo, "rev-parse", "HEAD")
    path, why = gate_run.ensure_baseline(f.gate(), newer)
    assert why is None and git(path, "rev-parse", "HEAD") == newer
    assert gate_run.ensure_baseline(f.gate(), newer) == (path, None)


def test_a_failed_check_starts_no_suite(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("true")])
    f.commit("b.txt")
    (f.repo / ".factory/state/M1.json").write_text(json.dumps({"target": f.target, "tasks": {}}))
    res = gate_run.settle(f.gate())
    assert res.failed == ["integrity"] and not f.gate().jobs_dir.exists()


def test_a_step_whose_engine_is_gone_does_not_wait_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = Fixture(tmp_path, [suite("sleep 5")])
    f.commit("b.txt")
    ids = iter([1, 1])
    monkeypatch.setattr(gate_run.os, "getppid", lambda: next(ids, 2))
    with pytest.raises(SystemExit, match="is gone"):
        gate_run.settle(f.gate())
    f.wait_jobs()  # the job itself went on
    assert gate_run.evaluate(f.gate()).code == 0


# ---- environment failures never reach a builder (defects 23, 31) ----

NO_MODULE = "echo \"Error: Cannot find module 'left-pad'\"; exit 1"


def test_a_missing_environment_gets_one_setup_retry_then_parks_instead_of_going_to_a_builder(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [suite(NO_MODULE)], setup="touch setup-ran")
    f.commit("b.txt")
    first = gate_run.evaluate(f.gate())
    assert first.pending and not first.environment  # the candidate run was launched
    out = gate.suites_run(f.doc, f.kit)["output"]
    for _ in range(12):  # the flow's poll: pending until the jobs are done
        if not out["pending"]:
            break
        f.wait_jobs()
        out = gate.suites_run(f.doc, f.kit)["output"]
    assert out["environment"] is True and out["code"] == 1 and out["failed"] == ["tests"]
    assert (f.repo / "setup-ran").exists()  # the plan's setup ran again before giving up
    assert gate.suites_eval({"output": out}, f.kit)["outcome"] == "environment"  # not `failed`
    # the failure is no result of the code: it is never read back as a checkpoint
    cps = [r for r in f.leg.records() if r["t"] == "checkpoint"]
    assert cps and all(r["env"] for r in cps)
    key = (cps[0]["suite"], cps[0]["side"], cps[0]["codeSha"], cps[0]["inputHash"], cps[0]["nonce"])
    assert gate_run.find_checkpoint(f.leg.records(), key) is None


def test_a_file_missing_outside_the_checkout_is_the_tests_failure(tmp_path: Path) -> None:
    """Run components-and-layouts: one test ran a script in its own temp clone, the script was not
    there, and 2,844 passing tests did not keep the milestone from parking as `environment`."""

    def says(path: str) -> bool:
        text = f"Error: Cannot find module '{path}'\n  code: 'MODULE_NOT_FOUND',"
        return env_failure(ENV_FAIL, text, tmp_path)

    assert not says("/somewhere/else/move-x1/tools/move.mjs")
    assert says("left-pad") and says("./generated/client")
    assert says(f"{tmp_path}/dist/made-by-setup.js")
    assert says("/hoisted/node_modules/left-pad/index.js")
    both = "Cannot find module '/else/a.mjs'\nCannot find module 'left-pad'"
    assert env_failure(ENV_FAIL, both, tmp_path)
    assert env_failure(ENV_FAIL, "Cannot find module '/else/a'\nsh: pnpm: command not found", tmp_path)


def test_both_flows_park_an_environment_failure_instead_of_fixing_it() -> None:
    root = Path(gate.__file__).parents[1] / "flows"
    for name in ("milestone", "release"):
        step = load_merged(root / f"{name}.yaml")[0].by_id()["suites"]
        assert step.next["environment"] == "park", name
        assert step.next["failed"] == "fix-suites"  # a real failure still goes to a builder


# ---- a comparison that cannot be made reruns once, then asks ----


def test_an_inconclusive_comparison_reruns_both_sides_once_then_opens_an_item(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [suite("exit 1")])  # red with no readable test names, on both sides
    f.commit("b.txt")
    res = f.drive(max_polls=20)
    assert res.code == 1 and res.failed == ["tests"]
    assert res.items == [
        {"kind": "suite", "reason": "unit: no failing test names could be read from the output"}
    ]
    flaky = [r for r in f.leg.records() if r["t"] == "attempt" and r["kind"] == "flaky"]
    assert len(flaky) == 1 and flaky[0]["name"] == "unit"


def test_a_checkout_that_moved_under_the_run_records_nothing(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [])
    g = f.gate()
    move = "git -c user.email=t@t -c user.name=t commit -q --allow-empty -m moved"
    assert gate_run.checkpoint(g, "moving", move, "candidate", f.repo) is None  # launched
    jobs = list(g.jobs_dir.iterdir())
    assert wait_for(lambda: gate_run.job_state(next(d for d in jobs if d.is_dir()))[0] == "done")
    assert gate_run.checkpoint(g, "moving", move, "candidate", f.repo) is None  # stale: dropped
    assert not [r for r in f.leg.records() if r["t"] == "checkpoint"]
    assert not [d for d in g.jobs_dir.iterdir() if d.is_dir()]  # the next call starts it again


def test_judge_orders_its_verdicts() -> None:
    ok = {"result": "PASS", "ids": {}}
    red = {"result": "FAIL", "ids": {"test:a": 1}}
    assert gate_run.judge(ok, red) == ("ok", "")
    assert gate_run.judge(red, ok) == ("fail", "")
    assert gate_run.judge(red, red) == ("pre", "")
    assert gate_run.judge({**red, "ids": {"test:a": 2}}, red)[0] == "fail"  # one more of the same
    assert gate_run.judge(red, {"result": "TIMEOUT", "ids": {}})[0] == "inconclusive"
    assert gate_run.judge({**red, "partial": True}, red)[0] == "inconclusive"
    assert gate_run.judge({"result": "FAIL", "ids": {"goname:T": 1}}, red)[0] == "inconclusive"


# ---- the same non-test failure on the base is pre-existing; a resume reruns cached failures ----

FIXTURES = Path(__file__).parent / "fixtures"


def build_ckpt(side: str, root: str) -> dict[str, Any]:
    text = (FIXTURES / f"next-build-{side}.txt").read_text()
    from factory_engine import compare

    return {"result": "FAIL", "ids": dict(compare.diagnostics(text, root)),
            "errs": compare.error_lines(text, root)}  # fmt: skip


def test_the_same_build_error_on_both_checkouts_is_pre_existing() -> None:
    cand, base = build_ckpt("candidate", "/work/c"), build_ckpt("base", "/work/b")
    assert cand["ids"] == {} and base["ids"] == {} and cand["errs"]
    assert gate_run.judge(cand, base)[0] == "pre"
    assert gate_run.judge(base, cand)[0] == "pre"


def test_a_candidate_error_line_the_base_lacks_stays_inconclusive() -> None:
    cand, base = build_ckpt("candidate", "/work/c"), build_ckpt("base", "/work/b")
    cand["errs"] = [*cand["errs"], "Error: Module not found: Can't resolve 'left-pad'"]
    assert gate_run.judge(cand, base)[0] == "inconclusive"
    assert gate_run.judge({**cand, "errs": []}, base)[0] == "inconclusive"  # nothing to compare


def test_a_resume_drops_cached_failures_but_keeps_passes() -> None:
    key = ("build", "candidate", "sha", "inputs", 0)
    fail = {"t": "checkpoint", "suite": "build", "side": "candidate", "codeSha": "sha",
            "inputHash": "inputs", "nonce": 0, "result": "FAIL", "n": 1}  # fmt: skip
    ok = {**fail, "result": "PASS", "n": 2}
    resume = {"t": "resume", "n": 3}
    assert gate_run.find_checkpoint([fail], key) == fail
    assert gate_run.find_checkpoint([fail, resume], key) is None
    assert gate_run.find_checkpoint([fail, ok, resume], key) == ok
    assert gate_run.find_checkpoint([fail, resume, {**fail, "n": 4}], key)["n"] == 4
    flaky = {"t": "attempt", "kind": "flaky", "M": "M1", "name": "build", "n": 2}
    assert gate_run.flaky_count([flaky, resume], "M1", "build") == 1  # the nonce keeps it
    assert gate_run.flaky_count([flaky, resume], "M1", "build", gate_run.resumed([resume])) == 0


def test_a_failed_suite_runs_again_after_a_resume(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite("test -e fixed || exit 1")])
    f.commit("b.txt")
    first = f.drive(max_polls=20)
    assert first.code == 1  # red on both sides, nothing readable: inconclusive, then failed
    (f.repo / "fixed").write_text("")  # the owner fixes the environment
    f.leg.add({"t": "resume", "why": "factory resume"})
    res = f.drive(max_polls=20)
    assert res.code == 0 and "GATE tests OK unit" in res.lines


# ---- the python tier, on real pytest (S/test_e2e_tiers.py, the gate's half) ----

PY = {
    "src/calc/add.py": "def add(a, b):\n    return a + b\n",
    "src/calc/mul.py": "def mul(a, b):\n    return a * b\n",
    "tests/test_add.py": "from src.calc.add import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
    "tests/test_mul.py": "from src.calc.mul import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n",
    "tests/test_old.py": "def test_old():\n    assert 1 == 2\n",  # red on the base too
}
PYTEST = f"{sys.executable} -m pytest -q -p no:cacheprovider"


def marked(name: str, cmd: str) -> dict[str, str]:
    return suite(f'echo x >> "$MARK_DIR/{name}" && {cmd}', name)


@pytest.fixture
def marks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "marks"
    d.mkdir()
    monkeypatch.setenv("MARK_DIR", str(d))
    return d


def test_python_gate_runs_each_suite_once_and_a_red_test_the_base_has_is_excused(
    tmp_path: Path, marks: Path
) -> None:
    suites = [marked("unit", f"{PYTEST} tests"), marked("again", f"{PYTEST} tests/test_add.py")]
    f = Fixture(tmp_path, suites, files=PY)
    (f.repo / "src/calc/add.py").write_text("def add(a, b):\n    return sum((a, b))\n")
    git(f.repo, "commit", "-qam", "refactor add")
    res = f.drive()
    assert res.code == 0, res.lines
    assert "GATE tests PRE-EXISTING unit" in res.lines and "GATE tests OK again" in res.lines
    assert (marks / "unit").read_text().split() == ["x", "x"]  # candidate and base: once each
    assert (marks / "again").read_text().split() == ["x"]  # green on the candidate: base never ran


def test_python_gate_blocks_a_change_that_breaks_another_test(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [suite(f"{PYTEST} tests")], files=PY)
    (f.repo / "src/calc/mul.py").write_text("def mul(a, b):\n    return a + b\n")
    git(f.repo, "commit", "-qam", "break mul")
    res = f.drive()
    assert res.code == 1 and res.failed == ["tests"]
    assert any("new failing tests: tests/test_mul.py::test_mul" in ln for ln in res.lines)


def test_integrity_runs_once_per_tree_and_a_failure_is_never_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = Fixture(tmp_path, [suite("true")])
    f.merge_task()
    calls: list[int] = []
    real = gate_run.check

    def counted(*a: Any, **k: Any) -> Any:
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(gate_run, "check", counted)
    assert f.drive().code == 0 and len(calls) == 1
    assert gate_run.evaluate(f.gate()).code == 0  # the receipt's own evaluate: no second check
    assert len(calls) == 1
    f.commit("b.txt")  # new tree, and a file no task owns: runs again, fails, is not kept
    assert gate_run.evaluate(f.gate()).failed == ["integrity"] and len(calls) == 2
    assert gate_run.evaluate(f.gate()).failed == ["integrity"] and len(calls) == 3
