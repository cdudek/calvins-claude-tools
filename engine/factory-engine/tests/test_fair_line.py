"""One line for heavy work (issue 411): builds first, then who asked first; a longest turn; and a
process is only passed over or stopped when it is surely the one written down. Every test has a lock
folder of its own (`conftest._heavy_lock`)."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run, repos
from factory_engine.node_pin import TURN, node_env
from factory_engine.stepkit import checks, proof, publish
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.tasks import Tasks
from tests.test_gate_run import Fixture, suite
from tests.test_native import _commit, _git

HEAVY = [sys.executable, "-m", "factory_engine.cli", "heavy"]


@pytest.fixture(autouse=True)
def _own_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(Path(gate_run.__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    monkeypatch.delenv(gate_run.WAITS, raising=False)
    monkeypatch.delenv(TURN, raising=False)
    monkeypatch.chdir(tmp_path)
    assert ".cache/factory" not in str(gate_run.heavy_lock())


def until(what: Callable[[], Any], secs: float = 30) -> Any:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if got := what():
            return got
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


def heavy(line: str, *opts: str, build: bool = False) -> subprocess.Popen[str]:
    env = {**os.environ, **({gate_run.WAITS: os.devnull} if build else {})}
    return subprocess.Popen([*HEAVY, "--wait", "60", *opts, "--", line], env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # fmt: skip


def waits(n: int) -> None:
    until(lambda: len(gate_run.in_line()) == n)


def there(pid: int) -> bool:
    said = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return said.stdout.strip()[:1] not in ("", "Z")


def ticket(name: str, age: float, build: bool, pid: int = 0, **row: Any) -> Path:
    pid = pid or os.getpid()
    row = {"pid": pid, "started": repos.process_start(pid), "repo": "r", "suite": name,
           "alternates": True, **row}  # fmt: skip
    return gate_run._write("line", name, {**row, "since": time.time() - age, "build": build})


def names() -> list[str]:
    return [r["suite"] for r in gate_run.in_line()]


# ---- the order ----


def test_three_that_wait_run_in_the_order_they_asked(tmp_path: Path) -> None:
    runs = []
    with gate_run.heavy_slot(tmp_path, "holder"):
        for n, name in enumerate("abc", 1):
            runs.append(heavy(f"echo {name} >> log; sleep 0.3"))
            waits(n)
    assert [p.wait(60) for p in runs] == [0, 0, 0]
    assert (tmp_path / "log").read_text().split() == ["a", "b", "c"]


def test_a_build_goes_before_a_single_job_that_asked_earlier(tmp_path: Path) -> None:
    engine = ("from pathlib import Path; from factory_engine.gate_run import heavy_slot\n"
              "with heavy_slot(Path('.'), 'x'): open('log', 'a').write('engine\\n')\n")  # fmt: skip
    with gate_run.heavy_slot(tmp_path, "holder"):
        runs: list[subprocess.Popen[str]] = [heavy("echo single >> log")]
        waits(1)
        runs.append(subprocess.Popen([sys.executable, "-c", engine], text=True))
        waits(2)
        runs.append(heavy("echo builder >> log", build=True))  # a builder's check in a run
        waits(3)
    assert [p.wait(60) for p in runs] == [0, 0, 0]
    assert (tmp_path / "log").read_text().split() == ["engine", "builder", "single"]


def test_a_single_job_moves_up_after_60_minutes() -> None:
    single = ticket("single", 59 * 60, build=False)
    ticket("build", 30 * 60, build=True)
    ticket("older build", 90 * 60, build=True)
    assert names() == ["older build", "build", "single"]
    single.unlink()
    ticket("single", 61 * 60, build=False)
    assert names() == ["older build", "single", "build"]


def take(name: str, log: list[str], single: bool) -> threading.Thread:
    """`name` asks for a turn in a thread of its own and writes itself down in it."""

    def turn_of() -> None:
        with gate_run.heavy_slot(Path("."), name, single=single):
            log.append(name)

    n = len(gate_run.in_line())
    (t := threading.Thread(target=turn_of)).start()
    waits(n + 1)
    return t


@pytest.mark.parametrize("builds", [1, 2])
def test_old_single_jobs_take_turns_with_the_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, builds: int
) -> None:
    monkeypatch.setattr(gate_run, "MOVES_UP", 0)  # every single job is an old one
    monkeypatch.setenv("FACTORY_PRESSURE_FILE", os.devnull)
    log: list[str] = []
    with gate_run.heavy_slot(tmp_path, "a build"):
        asked = [take(f"s{n}", log, True) for n in range(1, 10)]
        asked += [take(f"b{n}", log, False) for n in range(1, builds + 1)]
        shown = names()  # what --list shows
    for t in asked:
        t.join(60)
    rest = {1: "s2 s3 s4 s5 s6 s7 s8 s9", 2: "s2 b2 s3 s4 s5 s6 s7 s8 s9"}[builds]
    assert log == shown == f"s1 b1 {rest}".split()


@pytest.mark.parametrize(
    ("last", "order"),
    [
        ("old", "b1 s1 b2 s2 young"),
        ("build", "s1 b1 s2 b2 young"),
        ("single", "b1 s1 b2 s2 young"),  # neither had it: who asked first
    ],
)
def test_the_kind_that_had_the_last_turn_waits(last: str, order: str) -> None:
    for name, minutes in (("b1", 90), ("b2", 80), ("s1", 70), ("s2", 65), ("young", 59)):
        ticket(name, minutes * 60, build=name[0] == "b")
    gate_run._write("last", "turn", {"kind": last})
    assert names() == order.split()


def test_a_killed_job_had_its_turn_and_one_that_leaves_had_none(tmp_path: Path) -> None:
    job = ("import time; from pathlib import Path; from factory_engine import gate_run as g\n"
           "g.MOVES_UP = 0\n"
           "with g.heavy_slot(Path('.'), 'x', single=True): print(1, flush=True); time.sleep(60)")  # fmt: skip
    p = subprocess.Popen([sys.executable, "-c", job], stdout=subprocess.PIPE, text=True)
    assert p.stdout and p.stdout.readline() == "1\n"
    ticket("s1", 90 * 60, build=False)
    ticket("s2", 80 * 60, build=False)
    gone = ticket("b1", 21 * 60, build=True)
    assert names() == ["b1", "s1", "s2"]  # it still runs
    p.kill()
    p.wait()
    assert names() == ["b1", "s1", "s2"]
    gone.unlink()
    assert names() == ["s1", "s2"]
    ticket("b2", 0, build=True)  # the turn the builds are owed is still theirs
    assert names() == ["b2", "s1", "s2"]


@pytest.mark.parametrize("older", ["build", "single"])
def test_all_keep_the_previous_order_while_an_older_engine_waits(older: str) -> None:
    """It waits for the first of that order. In another one it would be first itself and not know."""
    ticket("single", 90 * 60, build=False, alternates=older != "single")
    ticket("build", 21 * 60, build=True, alternates=older != "build")
    ticket("young", 30 * 60, build=False, alternates=True)
    gate_run._write("last", "turn", {"kind": "old"})
    assert names() == ["single", "build", "young"]


def test_an_older_engine_that_cannot_be_first_changes_nothing() -> None:
    ticket("single", 90 * 60, build=False)
    ticket("build", 21 * 60, build=True)
    ticket("young", 30 * 60, build=False, alternates=False)
    gate_run._write("last", "turn", {"kind": "old"})
    assert names() == ["build", "single", "young"]


# ---- who may be passed over ----


def test_a_killed_waiter_does_not_hold_up_the_next(tmp_path: Path) -> None:
    with gate_run.heavy_slot(tmp_path, "holder"):
        dead = heavy("echo dead >> log")
        waits(1)
        dead.kill()
        dead.wait()
        file = Path(gate_run.in_line()[0]["file"])
        os.utime(file, (0, 0))  # its last touch is long ago
        following = heavy("echo next >> log")
        until(lambda: not file.exists())
    assert following.wait(60) == 0 and (tmp_path / "log").read_text() == "next\n"


def test_only_a_gone_or_stopped_process_loses_its_place() -> None:
    sleeper = subprocess.Popen(["sleep", "60"])
    try:
        for name, pid in (("me", 0), ("sleeper", sleeper.pid)):
            os.utime(ticket(name, 60, build=True, pid=pid), (0, 0))
        # the machine slept: no file is fresh, both processes live
        assert names() == ["me", "sleeper"]
        sleeper.send_signal(signal.SIGSTOP)
        until(lambda: names() == ["me"])
        sleeper.send_signal(signal.SIGCONT)  # it goes on, in its old place
        until(lambda: names() == ["me", "sleeper"])
        os.utime(ticket("reused", 90, build=True, started=1.0), (0, 0))  # the number lives on
        assert names() == ["me", "sleeper"]
    finally:
        sleeper.kill()
        sleeper.wait()


def reads_off(monkeypatch: pytest.MonkeyPatch, by: int) -> None:
    """From now on `ps` names another second, as on Linux once the clock was set."""
    real = repos.process_start
    monkeypatch.setattr(repos, "process_start", lambda pid: (real(pid) or 0.0) + by)


@pytest.mark.parametrize("by", [-1, 1])
def test_a_start_time_a_second_off_costs_nobody_the_place(
    monkeypatch: pytest.MonkeyPatch, by: int
) -> None:
    os.utime(ticket("me", 60, build=True), (0, 0))
    reads_off(monkeypatch, by)
    assert names() == ["me"]


def test_a_wait_that_ends_in_an_error_leaves_no_place_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its process lives on, so nobody else would ever pass it over."""

    def broken() -> bool:
        raise OSError("no space left on device")

    monkeypatch.setattr(gate_run, "pressure_critical", broken)
    with pytest.raises(OSError), gate_run.heavy_slot(tmp_path, "suite"):
        pass
    assert gate_run.in_line() == []


# ---- the longest turn ----


def pids(tmp_path: Path) -> list[int]:
    file = tmp_path / "pids"
    return [int(x) for x in file.read_text().split()] if file.exists() else []


def test_a_turn_ends_at_its_limit_with_its_whole_process_group(tmp_path: Path) -> None:
    child = "python3 -c 'import os,time; print(os.getpid(), flush=True); time.sleep(60)' >> pids & "
    stubborn = ("python3 -c 'import os,signal,time; signal.signal(15, signal.SIG_IGN); "
                "print(os.getpid(), flush=True); time.sleep(60)' >> pids; true")  # fmt: skip
    p = heavy(child + stubborn, "--turn", "0.04")
    _, err = p.communicate(timeout=60)
    assert p.returncode == 124 and "HEAVY LIMIT: stopped after 0.04 minutes" in err
    assert len(pids(tmp_path)) == 2 and not any(map(there, pids(tmp_path)))
    assert not gate_run.lock_held(gate_run.heavy_lock())


def test_waiting_costs_nothing_of_the_turn(tmp_path: Path) -> None:
    with gate_run.heavy_slot(tmp_path, "holder"):
        p = heavy("sleep 0.2; echo ran", "--turn", "0.03")  # 1.8 seconds
        waits(1)
        time.sleep(2.5)
    assert p.communicate(timeout=60)[0] == "ran\n" and p.returncode == 0


def test_a_wrapper_that_is_asked_to_end_takes_its_command_along(tmp_path: Path) -> None:
    p = heavy("echo $$ >> pids; sleep 60")
    until(lambda: pids(tmp_path))
    p.terminate()
    assert p.wait(60) == 128 + signal.SIGTERM and not any(map(there, pids(tmp_path)))


# ---- a killed wrapper (issue 394) ----


def test_the_command_of_a_killed_wrapper_keeps_the_turn_until_it_ends(tmp_path: Path) -> None:
    first = heavy("echo $$ >> pids; sleep 3; echo first >> log")
    until(lambda: pids(tmp_path))
    first.kill()
    first.wait()
    second = heavy("echo second >> log")
    waits(1)
    time.sleep(0.5)
    assert there(pids(tmp_path)[0]) and not (tmp_path / "log").exists()
    assert second.wait(60) == 0 and (tmp_path / "log").read_text().split() == ["first", "second"]


def test_the_next_one_stops_it_once_its_turn_is_over(tmp_path: Path) -> None:
    first = heavy("echo $$ >> pids; sleep 60; echo first >> log", "--turn", "0.05")
    until(lambda: pids(tmp_path))
    first.kill()
    first.wait()
    assert heavy("echo second >> log").wait(60) == 0
    assert not there(pids(tmp_path)[0]) and (tmp_path / "log").read_text() == "second\n"


def test_a_wrapper_killed_before_its_command_is_noted_leaves_none_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without that note nobody could ever stop the command."""
    (ps := tmp_path / "bin" / "ps").parent.mkdir()
    # once the wrapper has the turn, it asks `ps` only for the note: there it stands still
    ps.write_text('#!/bin/sh\nls "$FACTORY_HEAVY_LOCK".holders/*.json >/dev/null 2>&1 ||'
                  ' exec /bin/ps "$@"\ntouch asked\nexec sleep 9\n')  # fmt: skip
    ps.chmod(0o755)
    monkeypatch.setenv("PATH", f"{ps.parent}{os.pathsep}{os.environ['PATH']}")
    first = heavy("echo $$ >> pids; sleep 9")
    until((tmp_path / "asked").exists)
    first.kill()
    first.wait()
    until(lambda: not gate_run.lock_held(gate_run.heavy_lock()), 5)
    assert not pids(tmp_path)


@pytest.mark.parametrize("by", [-1, 1])
def test_a_start_time_a_second_off_keeps_no_command_alive(
    monkeypatch: pytest.MonkeyPatch, by: int
) -> None:
    left = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        row = {"pid": left.pid, "started": repos.process_start(left.pid), "repo": "r", "suite": "s",
               "since": 0, "until": time.time() - 60, "wrapper": [os.getpid(), 1.0]}  # fmt: skip
        gate_run._write("holders", "1", row)
        reads_off(monkeypatch, by)
        gate_run._stop_overdue()
        assert not there(left.pid)
    finally:
        left.kill()
        left.wait()


@pytest.mark.parametrize("why", ["another start time", "its turn runs", "its wrapper lives", "old"])
def test_nobody_else_is_ever_stopped(why: str) -> None:
    victim = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        row: dict[str, Any] = {
            "pid": victim.pid, "started": repos.process_start(victim.pid), "repo": "r",
            "suite": "s", "since": 0, "until": time.time() - 60, "wrapper": [os.getpid(), 1.0],
        }  # fmt: skip
        if why == "another start time":
            row["started"] -= 5
        if why == "its turn runs":
            row["until"] = time.time() + 60
        if why == "its wrapper lives":
            row["wrapper"] = [os.getpid(), repos.process_start(os.getpid())]
        if why == "old":  # as an older engine writes it
            row = {k: row[k] for k in ("pid", "repo", "suite", "since")}
        gate_run._write("holders", "1", row)
        gate_run._stop_overdue()
        assert there(victim.pid)
    finally:
        victim.kill()
        victim.wait()


def test_a_server_left_behind_on_purpose_does_not_keep_the_turn(tmp_path: Path) -> None:
    assert heavy("sleep 60 > /dev/null 2>&1 & echo $! >> pids").wait(60) == 0
    (server,) = pids(tmp_path)
    try:
        assert there(server) and not gate_run.lock_held(gate_run.heavy_lock())
    finally:
        os.kill(server, signal.SIGKILL)


# ---- an older engine ----

OLD = """
import fcntl, json, os, sys, time
f = open(sys.argv[1], "a+")
fcntl.flock(f, fcntl.LOCK_EX)
d = sys.argv[1] + ".holders"; os.makedirs(d, exist_ok=True)
json.dump({"pid": os.getpid(), "repo": "/old", "suite": "old suite", "since": int(time.time())},
          open(f"{d}/{os.getpid()}.json", "w"))
print("held", flush=True); sys.stdin.read(); open("log", "a").write("old\\n")
"""


def test_an_older_engine_that_holds_the_lock_is_waited_for(tmp_path: Path) -> None:
    lock = gate_run.heavy_lock()
    old = subprocess.Popen([sys.executable, "-c", OLD, str(lock)], text=True,
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE)  # fmt: skip
    assert old.stdout and old.stdin and old.stdout.readline() == "held\n"
    new = heavy("echo new >> log")
    waits(1)
    time.sleep(0.6)
    assert old.poll() is None and not (tmp_path / "log").exists()
    shown = subprocess.run([*HEAVY, "--list"], capture_output=True, text=True).stdout.splitlines()
    assert "turn: old suite in /old" in shown[0] and shown[1].startswith("1: echo new >> log in")
    old.stdin.close()
    assert new.wait(60) == 0 and (tmp_path / "log").read_text().split() == ["old", "new"]


# ---- inside a turn ----

# a call that would neither wait nor last: it only works when it knows that it is inside
NESTED = f"{shlex.join(HEAVY)} --wait 0 --turn 0.001 -- 'sleep 0.4; echo ran >> {{}}'"


def _repo(at: Path, line: str) -> Path:
    at.mkdir()
    _git(at, "init", "-q", "-b", "main")
    _git(at, "config", "user.name", "t")
    _git(at, "config", "user.email", "t@t")
    yaml = f"checks:\n  - command: {json.dumps(line)}\nci: {{local: {json.dumps(line)}}}\n"
    _commit(at, {".factory/factory.yaml": yaml}, "first")
    return at


@pytest.mark.parametrize("where", ["suite", "project check", "setup", "local CI"])
def test_a_call_inside_a_turn_runs_at_once_and_is_never_cut_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """So no check or suite of the engine is red because of the limit of a single job."""
    log = tmp_path / "log"
    line = NESTED.format(log)
    repo = _repo(tmp_path / "one", line)
    if where == "suite":
        job = tmp_path / "jobs" / "j"
        assert gate_run.launch_job(job, line, repo, {"repo": "r", "suite": "s"})
        until(lambda: gate_run.job_state(job)[0] == "done")
        _, res, text = gate_run.job_state(job)
        assert (res["rc"], res["timedOut"]) == (0, False), text
    elif where == "project check":
        monkeypatch.setattr(checks, "_passed_before", lambda *a: None)
        out = checks._run_checks(Kit(None, repo, RealShell()), "main")  # type: ignore[arg-type]
        assert out.ok, out.failed
    elif where == "setup":
        assert Tasks(repo, {"setup": line}, "M1").run_setup(repo)
    else:

        class Shell(RealShell):
            def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
                return (0, "") if argv[0] == "gh" else super().run(argv, cwd)

        kit = Kit(FakeChange(), repo, Shell())
        head = publish.head_of(kit)
        assert publish.run_local_ci(kit, "7", "main", "", head, line) is None
    assert log.read_text() == "ran\n"


def test_another_thread_of_the_holder_is_not_inside(tmp_path: Path) -> None:
    seen: list[bool] = []
    with gate_run.heavy_slot(tmp_path, "suite"):
        mark = node_env({}, tmp_path)[TURN]
        t = threading.Thread(target=lambda: seen.append(TURN in node_env({}, tmp_path)))
        t.start()
        t.join()
    assert seen == [False] and TURN not in node_env({}, tmp_path)
    # what outlives the turn is no longer inside it
    p = subprocess.run([*HEAVY, "--turn", "0.01", "--", "sleep 5"], env={**os.environ, TURN: mark})
    assert p.returncode == 124


# ---- a run that was cut off says nothing about the code ----


def test_a_run_cut_off_at_the_limit_is_never_the_failing_test_before_a_fix() -> None:
    test = "pytest tests/test_x.py"
    cut = (f"factory heavy -- '{test}'", "1 failed\nHEAVY LIMIT: stopped after 30 minutes.")
    red, commit, green = (test, "1 failed"), ("git commit -m fix", ""), (test, "1 passed")
    assert proof._bugfix([red, commit, green], test) == ""
    assert proof._bugfix([cut, commit, green], test)
    assert proof._bugfix([red, commit, (cut[0], "1 passed\nHEAVY LIMIT: stopped")], test)


def test_nor_does_it_prove_that_something_works() -> None:
    trip = "pytest -k round_trip"
    assert proof._data([(trip, "5 passed")]) == ("", "")
    assert proof._data([(trip, "5 passed\nHEAVY LIMIT: stopped after 30 minutes.")])[0]


def test_a_suite_cut_off_at_its_own_limit_names_no_failing_test(tmp_path: Path) -> None:
    f = Fixture(
        tmp_path, [{**suite("test ! -e b.txt || { echo 1 failed; sleep 60; }"), "timeout": 1}]
    )
    f.commit("b.txt")  # the base has no such file and passes at once
    for _ in range(8):  # each look starts what is missing: both sides, and the one rerun
        got = gate_run.evaluate(f.gate())
        f.wait_jobs()
    rows = [r for r in f.leg.records() if r["t"] == "checkpoint" and r["side"] == "candidate"]
    assert rows and {r["result"] for r in rows} == {"TIMEOUT"}
    (said,) = [x for x in got.lines if " unit" in x]  # it holds the gate, and blames no test
    assert said == "GATE tests FAIL unit: a run timed out, so the failures cannot be compared"
