"""One heavy suite at a time on the whole machine, whoever starts it: the engine's gates, its own
check runs, or a builder's shell. Waiting for the turn costs a step none of its time."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from factory_engine import gate_run
from factory_engine.agents.proc import run_child
from factory_engine.stepkit import checks, readiness
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_native import _commit, _git
from tests.test_tasks import World


def _repo(at: Path, line: str) -> Path:
    at.mkdir()
    _git(at, "init", "-q", "-b", "main")
    _git(at, "config", "user.name", "t")
    _git(at, "config", "user.email", "t@t")
    _commit(at, {".factory/factory.yaml": f"checks:\n  - command: {line}\n"}, "first")
    return at


CHECKS = """
import sys
from pathlib import Path
from factory_engine.stepkit import checks
from factory_engine.stepkit.kit import Kit, RealShell
checks._passed_before = lambda *a: None
sys.exit(not checks._run_checks(Kit(None, Path(sys.argv[1]), RealShell()), "main").ok)
"""


def test_the_checks_of_two_repositories_never_run_at_the_same_time(tmp_path: Path) -> None:
    log = tmp_path / "log"
    line = f"echo begin >> {log}; sleep 0.4; echo end >> {log}"
    repos = [_repo(tmp_path / name, line) for name in ("one", "two", "three")]
    runs = [subprocess.Popen([sys.executable, "-c", CHECKS, str(r)]) for r in repos]
    shell = [sys.executable, "-m", "factory_engine.cli", "heavy", "--wait", "60", "--", line]
    runs.append(subprocess.Popen(shell, cwd=tmp_path))
    assert [p.wait(timeout=60) for p in runs] == [0] * 4
    assert log.read_text().split() == ["begin", "end"] * 4


def _busy() -> bool:
    out: list[bool] = []

    def look() -> None:  # another thread: the lock of this one would let it through
        try:
            with gate_run.heavy_slot(Path("."), "look", within=0):
                out.append(False)
        except gate_run.Busy:
            out.append(True)

    t = threading.Thread(target=look)
    t.start()
    t.join()
    return out[0]


def test_every_place_the_engine_runs_a_suite_holds_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: dict[str, bool] = {}

    class Shell(RealShell):
        def run(self, argv, cwd, *a, **k):  # type: ignore[no-untyped-def,override]
            if argv[0] == "bash":
                held[argv[-1]] = _busy()
            return super().run(argv, cwd, *a, **k)

    repo = _repo(tmp_path / "one", "echo check")
    kit = Kit(None, repo, Shell())  # type: ignore[arg-type]
    monkeypatch.setattr(checks, "_passed_before", lambda *a: None)
    assert checks._run_checks(kit, "main", setup="echo setup").ok
    readiness.check_readiness(kit, "main", setup="touch made")
    assert held == {"echo check": True, "echo setup": True, "touch made": True}

    (tmp_path / "w").mkdir()
    w = World(tmp_path / "w")
    seen: list[bool] = []
    monkeypatch.setattr(w.t, "_hand_back", lambda *a: seen.append(_busy()))
    w.t.hand_back("T1", w.ms, ["true"])
    assert seen == [True] and not _busy()


def test_a_block_inside_another_has_the_lock_already() -> None:
    with gate_run.heavy_slot(Path("."), "outer"):
        with gate_run.heavy_slot(Path("."), "inner", within=0):
            assert _busy()
        assert _busy()
    assert not _busy()


def test_waiting_for_the_turn_costs_a_step_none_of_its_time(tmp_path: Path) -> None:
    code = (
        "from pathlib import Path; from factory_engine.gate_run import heavy_slot\n"
        "with heavy_slot(Path('.'), 'x'): print('ran')\n"
    )
    waits = tmp_path / "waits"

    def child(deadline: float, file: Path | None) -> str | None:
        return run_child(
            [sys.executable, "-c", code], stdin="", cwd=tmp_path,
            env={**os.environ, gate_run.WAITS: str(waits)}, log_path=tmp_path / "log",
            idle=deadline, deadline=deadline, waits=file,
        ).timeout  # fmt: skip

    def after(seconds: float, deadline: float, file: Path | None) -> str | None:
        with gate_run.heavy_slot(Path("."), "long suite"):
            out: list[str | None] = []
            t = threading.Thread(target=lambda: out.append(child(deadline, file)))
            t.start()
            time.sleep(seconds)
        t.join()
        return out[0]

    assert after(9, 6, waits) is None and not waits.exists()
    assert after(9, 6, None) == "deadline"  # without it the wait alone would have ended the step


def test_a_dead_waiter_does_not_stop_the_clock(tmp_path: Path) -> None:
    dead = subprocess.Popen([sys.executable, "-c", ""])
    dead.wait()
    (tmp_path / "waits").write_text(str(dead.pid))
    res = run_child(["sleep", "30"], stdin="", cwd=tmp_path, env=os.environ, idle=1, deadline=1,
                    log_path=tmp_path / "log", waits=tmp_path / "waits")  # fmt: skip
    assert res.timeout


def test_a_builders_check_gives_way_instead_of_waiting_for_long(tmp_path: Path) -> None:
    cmd = [sys.executable, "-m", "factory_engine.cli", "heavy", "--wait", "0.3", "--"]
    with gate_run.heavy_slot(tmp_path, "suite of another build"):
        p = subprocess.run([*cmd, "touch", "ran"], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 75 and "HEAVY BUSY: not run, suite of another build in" in p.stderr
    assert not (tmp_path / "ran").exists()
    p = subprocess.run([*cmd, "touch ran && exit 3"], cwd=tmp_path)
    assert p.returncode == 3 and (tmp_path / "ran").exists()
