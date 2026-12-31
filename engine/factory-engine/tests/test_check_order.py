"""On a milestone comes an early look at the cheap checks, then the suite that failed last, then the
others. Each rule has a test for the way it could turn a
red check green, or change what a repair may do."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run
from factory_engine.stepkit import checks, gate, native, told, verify
from tests.test_cross_task_test import MS, call, env
from tests.test_gate_run import Fixture, git, suite
from tests.test_native import FakeAgent, FakeTasks


@pytest.fixture(autouse=True)
def _place(monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(Path(gate_run.__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    monkeypatch.setattr(gate_run, "LOOKS", (0.05, 0.2))


def counted(name: str, rest: str, tmp: Path) -> dict[str, str]:
    return suite(f"echo {name} >> {tmp}/ran; {rest}", name)


def ran(tmp: Path) -> list[str]:
    file = tmp / "ran"
    text = file.read_text().split() if file.exists() else []
    file.unlink(missing_ok=True)
    return text


def with_checks(f: Fixture, command: str) -> None:
    (f.repo / ".factory/factory.yaml").write_text(json.dumps({"checks": [{"command": command}]}))


# ---- 1: the cheap checks before any suite ----


def test_a_red_cheap_check_stops_before_any_suite_and_is_no_result_a_receipt_takes(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    noise = "for i in $(seq 400); do echo line $i of the reason; done"
    with_checks(f, f"echo cheap >> {tmp_path}/ran; [ ! -e BAD ] || {{ {noise}; exit 1; }}")
    f.commit("BAD")
    # a pass on record, of this code but of other files, is not taken for one
    f.leg.add({"t": "evidence", "kind": "checks", "M": "M1", "result": "PASS", "knownRed": [],
               "codeSha": f.leg.code_sha("HEAD", f.repo), "setup": "true",
               "command": checks.configured(f.repo)[0]["command"]})  # fmt: skip
    out = gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == ["cheap"]
    assert gate.suites_eval(out, f.kit)["outcome"] == "failed"
    log = out["log"]
    assert log.startswith(told.CHECKS_FAILED) and len(log) < checks.TAIL + 100  # as `verify` says
    assert "line 400 of" in log and "line 1 of" not in log
    whole = (f.repo / checks.output_file("x", "M1")).read_text()
    assert whole.startswith(git(f.repo, "rev-parse", "HEAD")) and "line 1 of" in whole
    doc = {**f.doc, "inputs": {**f.doc["inputs"], "suites": out["output"]}}
    got = gate.receipt_run(doc, f.kit)["output"]
    assert got["code"] is None and got["reopenAt"] == "suites" and ran(tmp_path) == []

    git(f.repo, "rm", "-q", "BAD")
    git(f.repo, "commit", "-qm", "repair")
    out = gate.suites_run(f.doc, f.kit)
    assert out["output"]["code"] == 0 and ran(tmp_path) == ["cheap", "a"]


def review(f: Fixture) -> dict[str, Any]:
    """What `verify` says of the project's checks on the exact commit."""
    exp = {"candidate": git(f.repo, "rev-parse", "HEAD"), "requirements": []}
    return verify.evaluate({"inputs": {**f.doc["inputs"], "expected": exp, "setup": "true"}}, f.kit)


def test_the_early_look_proves_nothing_the_review_checks_the_exact_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    with_checks(f, "test ! -e BAD")
    f.commit("b.txt")
    settle = gate_run.settle

    def moved(g: gate_run.Gate) -> Any:  # a commit between the early look and the suites
        f.commit("BAD")
        return settle(g)

    monkeypatch.setattr(gate_run, "settle", moved)
    out = gate.suites_run(f.doc, f.kit)
    assert gate.suites_eval(out, f.kit)["outcome"] == "passed"
    assert "GATE checks OK: early look; the review checks again" in out["log"]
    assert not [r for r in f.leg.records() if r.get("kind") == "checks"]  # nothing to rely on
    got = review(f)
    assert got["outcome"] == "bug" and "test ! -e BAD" in got["log"]


@pytest.mark.parametrize("what", ["tool", "setup", "time", "base", "crash"])
def test_a_look_that_could_not_run_stops_nothing_and_the_review_still_catches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, capfd: pytest.CaptureFixture[str]
) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    command = {"tool": "no-such-tool", "time": "sleep 5; exit 1",
               "base": "test -e b.txt || sleep 30; exit 1"}  # quick here, slow on the base
    with_checks(f, command.get(what, "exit 1"))
    f.commit("b.txt")
    real = checks.run_checks
    with monkeypatch.context() as mp:
        if what == "setup":
            mp.setattr(gate, "setup_command", lambda plan: "echo ENOSPC; exit 1")
        elif what == "time":
            mp.setattr(gate, "LOOK", 0.5)
        elif what == "base":  # known to be red there, but the time ends before that is seen
            mp.setattr(gate, "LOOK", 4.0)
            mp.setattr(gate.verify, "known_red_of", lambda *a: [{"command": command["base"]}])
        elif what == "crash":
            mp.setattr(gate.checks, "run_checks", lambda *a, **k: 1 / 0)
        out = gate.suites_run(f.doc, f.kit)
    assert checks.run_checks is real
    assert gate.suites_eval(out, f.kit)["outcome"] == "passed" and ran(tmp_path) == ["a"]
    assert "GATE checks NOT RUN" in out["log"] and "the review checks again" in out["log"]
    assert not checks.environment(out["log"])  # the reason is in the step's log file only
    assert "early look: " in capfd.readouterr().err
    assert review(f)["outcome"] == ("unverified" if what == "tool" else "bug")


def test_the_early_look_takes_no_heavy_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent that holds the turn waits for this step: the step must not wait for the turn."""
    f = Fixture(tmp_path, [])
    with_checks(f, "exit 1")
    f.commit("b.txt")
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(tmp_path / "turn.lock"))
    monkeypatch.setattr(gate_run, "take_heavy", lambda *a, **k: pytest.fail("it took the turn"))
    with (tmp_path / "turn.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert gate.suites_run(f.doc, f.kit)["output"]["failed"] == ["checks"]


def test_a_release_has_no_early_look(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    with_checks(f, "exit 1")
    f.commit("c.txt")
    f.doc["inputs"]["release"] = True
    out = gate.suites_run(f.doc, f.kit)
    assert out["output"]["code"] == 0 and ran(tmp_path) == ["a"] and "early" not in out["log"]


def test_the_repair_of_a_cheap_check_is_the_one_verify_asks_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same files and the same budget, whatever the whole output names; only more to read."""
    monkeypatch.setattr(native, "task_head", lambda env, wt: "c0de")
    file = tmp_path / checks.output_file("x", "M1")
    file.parent.mkdir(parents=True)
    file.write_text(f"c0de\n{told.CHECKS_FAILED} src/early.ts:1: wrong\n")
    log = f"{told.CHECKS_FAILED} $ lint (exit 1)\nsrc/late.ts:3: wrong"
    deferred = {"t": "deferred", "M": "M1", "T": "T1", "files": ["src/z.test.ts"], "why": "w",
                "names": ["t"]}  # fmt: skip

    def fix(kind: str) -> tuple[Any, ...]:
        tasks, agent = FakeTasks(recs=[dict(deferred)]), FakeAgent()
        ins = {"milestone": MS, "milestones": [MS], "kind": kind, "log": log, "change": {"slug": "x"}}
        native.builder_fix(call("x", **ins), env(agent, tasks, tmp_path))
        budget = [c for c in tasks.calls if c[0] == "attempt"]
        return (tasks.grants, budget), agent.calls[0].inputs["log"]

    (now, brief), (before, short) = fix("suites"), fix("bug")
    assert now == before and "src/late.ts" in str(now)
    assert "src/early.ts" not in str(now) and "src/z.test.ts" not in str(now)
    assert brief.startswith(short) and "src/early.ts:1" in brief
    file.write_text("0ld\nof another commit")
    assert fix("suites")[1] == short


# ---- 2: what failed last comes first ----


def test_the_suite_that_failed_last_runs_first_and_the_step_passes_only_when_all_have(
    tmp_path: Path,
) -> None:
    red = "if [ -e BAD ]; then echo 'FAILED t.py::b - boom'; exit 1; fi"
    f = Fixture(tmp_path, [counted("a", "true", tmp_path), counted("b", red, tmp_path),
                           counted("c", "true", tmp_path)])  # fmt: skip
    f.commit("BAD")
    assert gate_run.settle(f.gate()).code == 1
    assert sorted(ran(tmp_path)) == ["a", "b", "b", "c"]  # all of them; b on the base too

    f.commit("no-repair")
    out = gate.suites_run(f.doc, f.kit)
    assert ran(tmp_path) == ["b"] and gate.suites_eval(out, f.kit)["outcome"] == "failed"
    assert "GATE tests NOT RUN a: what failed last comes first" in out["log"]
    assert "GATE tests OK" not in out["log"]

    git(f.repo, "rm", "-q", "BAD")
    git(f.repo, "commit", "-qm", "repair")
    waiting = gate_run.evaluate(f.gate())
    assert waiting.code == 3 and sum("NOT RUN" in x for x in waiting.lines) == 2
    assert gate_run.settle(f.gate()).code == 0
    names = ran(tmp_path)
    assert names[0] == "b" and sorted(names) == ["a", "b", "c"]


def test_a_round_that_ran_every_suite_says_what_each_came_to(tmp_path: Path) -> None:
    red = "[ ! -e BAD ] || {{ echo 'FAILED t.py::{0} - boom'; exit 1; }}"
    f = Fixture(tmp_path, [suite(red.format(n), n) for n in ("a", "b")] + [suite("true", "c")])
    f.commit("BAD")
    lines = [x[:17] for x in gate_run.settle(f.gate()).lines if x.startswith("GATE")]
    assert sorted(lines) == ["GATE tests FAIL a", "GATE tests FAIL b", "GATE tests OK c"]


def test_a_result_counts_only_for_the_same_files_base_and_definition(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    f.commit("b.txt")
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"]
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == []
    # files outside the code count too, the change's own requirement as well
    for name in ("specs/s.md", "changes/x/delta.md"):
        (f.repo / name).parent.mkdir(parents=True, exist_ok=True)
        f.commit(name)
        assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"], name
    git(f.repo, "update-ref", "refs/factory/x/cut", "HEAD~1")  # a newer base, which HEAD holds
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"]
    g = f.gate()
    g.plan["tests"]["suites"][0]["cmd"] += "; true"
    assert gate_run.settle(g).code == 0 and ran(tmp_path) == ["a"]


@pytest.mark.parametrize("when", ["before it starts", "while it runs"])
def test_a_result_of_another_commit_is_never_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Red and green differ only in the change's own folder: the code SHA is the same."""
    f = Fixture(tmp_path, [suite("test -e changes/x/good.md", "a")])
    f.commit("b.txt")
    red = git(f.repo, "rev-parse", "HEAD")
    f.commit("changes/x/good.md")
    green = git(f.repo, "rev-parse", "HEAD")
    to = lambda sha: git(f.repo, "checkout", "-q", "--detach", sha)  # noqa: E731
    to(red)
    if when == "before it starts":
        launch = gate_run.launch_job

        def moved(*a: Any, **k: Any) -> bool:
            to(green)
            monkeypatch.setattr(gate_run, "launch_job", launch)
            return launch(*a, **k)

        monkeypatch.setattr(gate_run, "launch_job", moved)
        gate_run.evaluate(f.gate())
        f.wait_jobs()
    else:  # a worker that did not notice: its result still names the tree that ran
        gate_run.evaluate(f.gate())
        f.wait_jobs()
        (file,) = f.gate().jobs_dir.glob("*/result.json")
        tree = git(f.repo, "rev-parse", f"{green}^{{tree}}")
        file.write_text(json.dumps({"rc": 0, "timedOut": False, "tree": tree}))
    to(red)
    assert gate_run.settle(f.gate()).code == 1
