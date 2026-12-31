"""Failed checks first, the cheap ones before all, a fair line in which nobody waits for itself, and
one repeat for a failure the machine caused. Each rule has a test for the way it could turn a red
check green."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run, new_check, turn
from factory_engine.progress import milestone_comment
from factory_engine.record import RunRecord
from factory_engine.runs import line
from factory_engine.stepkit import gate, publish
from factory_engine.stepkit.kit import RealShell
from tests.test_gate_run import Fixture, git, suite, wait_for

PY = sys.executable
HEAVY = f"{PY} -m factory_engine.cli heavy --wait 60 --"


@pytest.fixture(autouse=True)
def _place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(Path(gate_run.__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(tmp_path / "cache" / "heavy.lock"))
    monkeypatch.setenv("FACTORY_LOAD_POLL", "0.05")
    monkeypatch.setattr(gate_run, "LOOKS", (0.05, 0.2))


def counted(name: str, rest: str, tmp: Path) -> dict[str, str]:
    return suite(f"echo {name} >> {tmp}/ran; {rest}", name)


def ran(tmp: Path) -> list[str]:
    file = tmp / "ran"
    text = file.read_text().split() if file.exists() else []
    file.unlink(missing_ok=True)
    return text


def red(name: str) -> str:
    return f"echo 'FAILED t.py::{name} - boom'; exit 1"


# ---- 1: what failed before runs first ----


def test_after_a_repair_the_failed_check_runs_first_and_the_others_only_when_it_passes(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path),
                           counted("b", f"if [ -e BAD ]; then {red('b')}; fi", tmp_path),
                           counted("c", "true", tmp_path)])  # fmt: skip
    f.commit("BAD")
    first = gate_run.settle(f.gate())
    assert first.checks == {"a": "passed", "b": "failed", "c": "passed"}
    assert sorted(ran(tmp_path)) == ["a", "b", "b", "c"]  # b on the base too

    f.commit("no-repair")
    res = gate_run.settle(f.gate())
    assert ran(tmp_path) == ["b"]
    assert res.code == 1 and res.checks == {"a": "not run", "b": "failed", "c": "not run"}
    assert "GATE tests NOT RUN a: what failed before comes first" in res.lines
    assert not [x for x in res.lines if x.startswith("GATE tests OK")]

    git(f.repo, "rm", "-q", "BAD")
    git(f.repo, "commit", "-qm", "repair")
    waiting = gate_run.evaluate(f.gate())  # green is only what ran on this very code
    assert waiting.code == 3 and waiting.checks["a"] == waiting.checks["c"] == "not run"
    res = gate_run.settle(f.gate())
    assert res.code == 0 and set(res.checks.values()) == {"passed"}
    names = ran(tmp_path)
    assert names[0] == "b" and sorted(names) == ["a", "b", "c"]


def test_a_result_is_not_used_again_when_a_spec_or_the_settings_changed(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    f.commit("b.txt")
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"]
    (f.repo / "changes/x/log.md").write_text("the run's own log\n")
    git(f.repo, "add", "-A")
    git(f.repo, "commit", "-qm", "log")
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == []
    for name in ("specs/s.md", "changes/other/plan.md"):
        (f.repo / name).parent.mkdir(parents=True)
        (f.repo / name).write_text("new\n")
        git(f.repo, "add", "-A")
        git(f.repo, "commit", "-qm", name)
        assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"], name


def test_what_did_not_run_is_said_in_status_and_pull_request() -> None:
    said = {"a": "passed", "b": "failed", "c": "not run", "d": "passed (repeated: its limit)"}
    rec = RunRecord(run_id="r/M1", flow="milestone")
    rec.current, rec.data = "fix-suites", {"suites": {"output": {"checks": said}}}
    text = line("app", "r/M1", rec, time.time())
    assert "not run: c" in text and "repeated: d" in text
    text = milestone_comment("M1", {}, rec, {}, RunRecord(run_id="r", flow="change"), "now")
    assert "**Suites:** a passed; b failed; c not run; d passed (repeated: its limit)" in text
    rows = [{"t": "gate", "M": "M1", "codeSha": "c0de", "checks": said}]
    lines = publish.proof_lines(rows, [], "c0de")
    assert "- **Suite c:** not run" in lines and "- **Suite d:** " + said["d"] in lines
    assert publish.proof_lines(rows, [], "other") == []


# ---- 2: the cheap checks before anything heavy ----


def test_the_cheap_checks_run_before_any_suite_and_their_failure_stops_there(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    noise = "for i in $(seq 200); do echo line $i of the reason; done"
    check = f"echo cheap >> {tmp_path}/ran; [ ! -e BAD ] || {{ {noise}; exit 1; }}"
    (f.repo / ".git/info/exclude").write_text("")
    (f.repo / ".factory/factory.yaml").write_text(json.dumps({"checks": [{"command": check}]}))
    f.commit("BAD")
    out = gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == ["cheap"]  # no suite
    assert gate.suites_eval(out, f.kit)["outcome"] == "failed"
    assert "line 1 of the reason" in out["log"] and "line 200 of the reason" in out["log"]
    assert out["output"]["checks"] == {gate.CHECKS: "failed", "a": "not run"}

    git(f.repo, "rm", "-q", "BAD")
    git(f.repo, "commit", "-qm", "repair")
    out = gate.suites_run(f.doc, f.kit)
    assert gate.suites_eval(out, f.kit)["outcome"] == "passed" and ran(tmp_path) == ["cheap", "a"]
    gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == []  # the same code: both results stand


def test_cheap_checks_that_cannot_run_stop_for_the_environment(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    (f.repo / ".factory/factory.yaml").write_text("checks: [{command: no-such-tool-here}]\n")
    f.commit("b.txt")
    out = gate.suites_run(f.doc, f.kit)
    assert gate.suites_eval(out, f.kit)["outcome"] == "environment" and ran(tmp_path) == []


# ---- 3: waiting costs nothing, and nobody waits for itself ----


def job(tmp: Path, name: str, cmd: str, heavy: bool = True, **kw: Any) -> Path:
    where = {"repo": "r", "suite": name} if heavy else None
    assert gate_run.launch_job(tmp / "jobs" / name, cmd, tmp, where, **kw)
    return tmp / "jobs" / name


def done(jobdir: Path) -> dict[str, Any]:
    assert wait_for(lambda: gate_run.job_state(jobdir)[0] == "done", 60)
    return gate_run.job_state(jobdir)[1]


def test_a_command_that_has_its_turn_asks_again_through_a_script_and_just_runs(
    tmp_path: Path,
) -> None:
    (tmp_path / "again.sh").write_text(f"exec {HEAVY} 'echo inner >> ran'\n")
    res = done(job(tmp_path, "outer", f"{HEAVY} 'sh again.sh'", timeout=30))
    assert res["rc"] == 0 and not res["timedOut"] and ran(tmp_path) == ["inner"]
    with gate_run.heavy_slot(tmp_path, "a step"):  # the engine's own shell too
        assert RealShell().run(["sh", "again.sh"], tmp_path)[0] == 0
    assert ran(tmp_path) == ["inner"]


def test_only_what_the_holder_started_has_its_turn_and_only_while_it_lasts(
    tmp_path: Path,
) -> None:
    ask = f"{PY} -m factory_engine.cli heavy --wait 0.2 -- true"
    got: list[int] = []
    with gate_run.heavy_slot(tmp_path, "one thread"):
        mark = turn.env()
        # a builder another thread of the engine starts meanwhile
        shell = RealShell()
        run = lambda: got.append(shell.run(["sh", "-c", ask], tmp_path)[0])  # noqa: E731
        t = threading.Thread(target=run)
        t.start()
        t.join()
    assert got == [75] and mark
    with gate_run.heavy_slot(tmp_path, "the next one"):
        old = subprocess.run(["sh", "-c", ask], env={**os.environ, **mark}, capture_output=True)
    assert old.returncode == 75


def test_a_suites_clock_stands_still_only_while_somebody_else_has_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = subprocess.Popen(["sleep", "60"])
    try:
        says = "echo $$ {holder} > $FACTORY_WAITS; sleep 3; rm $FACTORY_WAITS"
        ok = job(tmp_path, "waits", says.format(holder=other.pid), timeout=1)
        assert done(ok)["timedOut"] is False
        # it says it waits, and nobody but itself has the turn: it is running
        assert done(job(tmp_path, "alone", says.format(holder=""), timeout=1))["timedOut"] is True
        assert done(job(tmp_path, "itself", says.format(holder="$$"), timeout=1))["timedOut"]
        # the standing still has an end of its own
        waits = tmp_path / "w"
        waits.write_text(f"{other.pid} {other.pid}")
        clock = gate_run.Clock(100, waits)
        monkeypatch.setattr(gate_run, "WAIT_LIMIT", 50)
        for _ in range(3):
            clock.last -= 40
            clock.tick(0)
        assert clock.waited >= 80 and clock.left < 61
    finally:
        other.kill()
        other.wait()


# ---- 4: a fair line ----


def test_the_line_goes_by_the_time_of_asking_and_a_dead_one_loses_its_place(
    tmp_path: Path,
) -> None:
    lock = gate_run.heavy_lock()
    lock.parent.mkdir(parents=True)
    with gate_run.heavy_slot(tmp_path, "now"):
        gone = subprocess.Popen(["sh", "-c", f"{HEAVY} true"], start_new_session=True)
        line_ = lock.with_name(lock.name + ".line")
        assert wait_for(lambda: len(list(line_.glob("*-*"))) == 1)
        jobs = []
        for i in range(5):
            jobs.append(job(tmp_path, f"j{i}", f"echo j{i} >> ran"))
            time.sleep(0.05)
        assert wait_for(lambda: len(list(line_.glob("*-*"))) == 6)
        os.killpg(gone.pid, 9)
        gone.wait()
    assert all(done(j)["rc"] == 0 for j in jobs)
    assert ran(tmp_path) == [f"j{i}" for i in range(5)]
    assert not list(line_.glob("*-*"))


# ---- 5: a check the base does not know ----


def test_a_check_with_an_option_the_base_does_not_know_is_new_and_never_runs_there(
    tmp_path: Path,
) -> None:
    pack = json.dumps({"scripts": {"look": "sh look.sh"}})
    script = f'echo look >> {tmp_path}/ran; case "$*" in *{{}}*) {{}};; esac; echo "Unknown option"; exit 1\n'
    f = Fixture(tmp_path, [suite("npm run look -- --numbers", "look")],
                files={"package.json": pack, "look.sh": script.format("only", "exit 0")})  # fmt: skip
    # red on both sides with the same words: a comparison would call it "as before"
    (f.repo / "look.sh").write_text(script.format("--numbers", "echo Unknown option; exit 1"))
    f.commit("b.txt")
    res = gate_run.settle(f.gate())
    assert res.code == 1 and ran(tmp_path) == ["look"]
    assert "GATE tests FAIL look (new, no comparison: the base lacks the option `--numbers`)" in (
        res.lines
    )
    (f.repo / "look.sh").write_text(script.format("--numbers", "exit 0"))
    f.commit("repair.txt")
    assert gate_run.settle(f.gate()).code == 0


def test_the_first_answer_of_the_base_says_new_where_the_files_do_not(tmp_path: Path) -> None:
    red_there = "if [ -e b.txt ]; then echo 32 wrong; else echo 'Unknown option --n'; fi; exit 1"
    f = Fixture(tmp_path, [counted("look", red_there, tmp_path)])
    f.commit("b.txt")
    res = gate_run.settle(f.gate())
    assert res.code == 1 and "new, no comparison" in res.lines[0]
    assert ran(tmp_path) == ["look", "look"]  # one look at the base, no second round for both


@pytest.mark.parametrize("said", ["Unknown option '--numbers'", 'npm error Missing script: "look"'])
def test_a_check_that_neither_side_knows_is_no_pass(tmp_path: Path, said: str) -> None:
    f = Fixture(tmp_path, [suite(f"printf '%s\\n' {shlex.quote(said)}; exit 1", "look")])
    f.commit("b.txt")
    res = gate_run.settle(f.gate())
    assert res.code == 1 and "new, no comparison" in res.lines[0], res.lines


def test_what_is_new_is_read_from_the_files_alone(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [], files={"package.json": '{"scripts": {"old": "sh old.sh"}}',
                                     "old.sh": "--pkg"})  # fmt: skip
    (f.repo / "package.json").write_text('{"scripts": {"old": "sh old.sh", "new": "true"}}')
    f.commit("new.sh")

    def why(cmd: str) -> str:
        return new_check.why(f.repo, cmd, f.target)

    assert why("npm run new") == "the script `new`" and why("true && sh new.sh") == "`new.sh`"
    for known in ("npm run old", "npm run old -- --pkg ui", "sh old.sh --elsewhere", "npm run gone",
                  "if [ -e new.sh ]; then false; fi", "echo 'open quote"):  # fmt: skip
        assert why(known) == "", known


# ---- 6: one repeat for what the machine caused ----

SLOW_ONCE = "if [ ! -e {t}/{m} ]; then touch {t}/{m}; sleep 20; fi"


def limited(cmd: str, name: str = "slow") -> dict[str, Any]:
    return {"name": name, "cmd": cmd, "timeout": 2}


def test_a_time_limit_is_repeated_once_and_shown(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [limited(SLOW_ONCE.format(t=tmp_path, m="$(git rev-parse HEAD)"))])
    f.commit("b.txt")
    res = gate_run.settle(f.gate())
    why = "passed (repeated: its limit of 2 s ran out)"
    assert res.code == 0 and res.checks == {"slow": why}
    assert gate_run.settle(f.gate()).checks == {"slow": why}  # also when it is read again
    assert gate_run.record_gate(f.gate(), res.checks)["checks"] == {"slow": why}

    f.commit("c.txt")  # green only on repeat for the second time in this run: a finding
    res = gate_run.settle(f.gate())
    assert res.code == 1 and "green only when repeated, twice in this run" in res.lines[0]
    assert gate_run.settle(f.gate()).code == 1  # it stays one
    f.leg.add({"t": "resume", "M": "M1"})  # also after the owner's resume on the same code
    assert gate_run.settle(f.gate()).code == 1


def test_a_repeated_pass_is_still_shown_as_one_after_a_resume(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [limited(SLOW_ONCE.format(t=tmp_path, m="m"))])
    f.commit("b.txt")
    while gate_run.evaluate(f.gate()).pending and not list(tmp_path.glob("m")):
        f.wait_jobs()
    f.wait_jobs()
    gate_run.evaluate(f.gate())  # the limit is on record and the repeat was asked for
    f.leg.add({"t": "resume", "M": "M1"})
    f.wait_jobs()
    res = gate_run.settle(f.gate())
    assert res.code == 0 and "repeated" in res.checks["slow"]


def test_the_second_time_limit_counts_and_gets_no_third_run(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [limited(f"echo slow >> {tmp_path}/ran; sleep 20")])
    f.commit("b.txt")
    res = gate_run.settle(f.gate())
    assert res.code == 1 and "its limit of 2 s ran out twice" in res.lines[0]
    assert ran(tmp_path) == ["slow", "slow"]


def test_critical_memory_pressure_earns_a_repeat_and_a_high_load_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    level = tmp_path / "pressure"
    level.write_text("normal")
    monkeypatch.setenv("FACTORY_PRESSURE_FILE", str(level))
    monkeypatch.setenv("FACTORY_PRESSURE_POLL", "0.05")
    press = f"echo critical > {level}; sleep 1.5; echo normal > {level}; {red('x')}"
    f = Fixture(tmp_path, [counted("a", f"if [ -e b.txt ]; then {press}; fi", tmp_path)])
    f.commit("b.txt")
    assert gate_run.settle(f.gate()).code == 1
    assert ran(tmp_path) == ["a", "a", "a"]  # twice here, then the base

    load = gate_run.Load()
    monkeypatch.setattr(os, "getloadavg", lambda: (900.0, 0.0, 0.0))
    load.look()
    assert "load 900" in load.said()["load"] and "pressure" not in load.said()
    g = f.gate()
    row = {"suite": "a", "side": "candidate", "result": "FAIL", **load.said()}
    assert gate_run.repeat_once(g, row, 900) is False
