"""The compiler crashed: the machine, never the code. One rerun by itself, then a person looks, for a
file of the project can be what crashes it. The words are those of a real run of an iOS app."""

from __future__ import annotations

from pathlib import Path

from factory_engine import waits
from factory_engine.stepkit import checks, gate
from tests.test_check_order import _place, ran  # noqa: F401 - _place is a fixture
from tests.test_checks_first import candidate, look, review
from tests.test_gate_run import Fixture, suite
from tests.test_incidents_env import executor, failed

SWIFT = """Please submit a bug report (https://swift.org/contributing/#reporting-bugs) and include the crash backtrace.
Stack dump:
0.\tProgram arguments: swift-frontend -frontend -c Library.swift
"""
DUMP = SWIFT + "".join(f"{n}  swift-frontend  0x0000 frame\n" for n in range(1, 200))
TEXT = DUMP + "Command SwiftCompile failed with a nonzero exit code\n** TEST FAILED **\n"


def smoke(tmp: Path, when: str) -> Fixture:
    """A suite that crashes the compiler while `when` holds, and notes each run of itself."""
    (tmp / "crash.txt").write_text(TEXT)
    cmd = f"echo run >> {tmp}/ran; if {when}; then cat {tmp}/crash.txt; exit 65; fi"
    f = Fixture(tmp, [suite(cmd, "smoke")])
    f.commit("b.txt")
    return f


def test_a_crash_that_does_not_come_back_costs_one_rerun_and_nothing_else(tmp_path: Path) -> None:
    f = smoke(tmp_path, f"[ $(wc -l < {tmp_path}/ran) -eq 1 ]")
    out = gate.suites_run(f.doc, f.kit)
    assert gate.suites_eval(out, f.kit)["outcome"] == "passed"
    assert ran(tmp_path) == ["run", "run"]
    assert not [r for r in f.leg.records() if r["t"] == "attempt"]  # no budget was charged


def test_a_crash_that_comes_back_goes_to_a_person_and_to_no_builder(tmp_path: Path) -> None:
    f = smoke(tmp_path, "true")
    out = gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == ["run", "run"]  # twice on the candidate, never compared with the base
    said = gate.suites_eval(out, f.kit)
    log = f"{out['log']}\n{said['log']}"
    ex, ports = executor({"suites": [failed(log)], "fix": []})
    rec = ex.run()
    assert rec.status == "park" and rec.current == "suites" and checks.COMPILER_CRASH in rec.reason
    assert not [c for c in ports.agent_calls() if c.step == "fix"]
    wait = waits.of(rec)
    assert wait["kind"] == waits.ENVIRONMENT and not waits.itself(wait)  # the owner is asked


def test_after_the_answer_it_runs_once_and_asks_again(tmp_path: Path) -> None:
    f = smoke(tmp_path, "true")
    gate.suites_run(f.doc, f.kit)
    ran(tmp_path)
    out = gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == ["run"] and checks.COMPILER_CRASH in out["log"]


def test_a_crash_on_the_base_is_no_comparison(tmp_path: Path) -> None:
    """Red on the candidate by a test, crashed on the base: the base runs once more."""
    (tmp_path / "crash.txt").write_text(TEXT)
    cmd = (f"if [ -e b.txt ]; then echo 'FAILED t.py::a - boom'; exit 1; fi; "
           f"echo base >> {tmp_path}/ran; cat {tmp_path}/crash.txt; exit 65")  # fmt: skip
    f = Fixture(tmp_path, [suite(cmd, "smoke")])
    f.commit("b.txt")
    out = gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == ["base", "base"] and checks.COMPILER_CRASH in out["log"]


def test_a_crash_in_the_projects_checks_is_no_bug_of_the_code(tmp_path: Path) -> None:
    (tmp_path / "crash.txt").write_text(TEXT)
    f = candidate(tmp_path, f"cat {tmp_path}/crash.txt; exit 65")
    assert look(f)["outcome"] == "clear"
    got = review(f)
    assert got["outcome"] == "unverified" and checks.environment(got["log"])  # the run parks


def test_an_ordinary_compile_error_is_still_the_codes(tmp_path: Path) -> None:
    f = candidate(tmp_path, "echo 'a.swift:3:1: error: cannot find x in scope'; "
                  "echo 'Command SwiftCompile failed with a nonzero exit code'; exit 65")  # fmt: skip
    assert look(f)["outcome"] == "bug"


def test_a_code_failure_beside_a_crash_stays_the_builders_in_verify(tmp_path: Path) -> None:
    (tmp_path / "crash.txt").write_text(TEXT)
    f = candidate(tmp_path, f"cat {tmp_path}/crash.txt; exit 65", "echo 'a.ts:1: wrong'; exit 1")
    got = review(f)
    assert got["outcome"] == "bug" and "a.ts:1: wrong" in got["log"]
    assert not checks.environment(got["log"])
