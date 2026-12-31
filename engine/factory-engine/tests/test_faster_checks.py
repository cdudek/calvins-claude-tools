"""Failed checks first, the cheap ones before all, a fair line in which nobody waits for itself, and
one repeat for a suite whose sides cannot be compared. Each rule has a test for the way it could
turn a red check green."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_go, gate_run, new_check, turn
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.progress import milestone_comment
from factory_engine.record import RunRecord
from factory_engine.runs import line
from factory_engine.stepkit import checks, delta, gate, native, publish, told, verify
from factory_engine.stepkit.kit import RealShell
from tests.test_gate_run import Fixture, git, suite, wait_for

PY = sys.executable
HEAVY = f"{PY} -m factory_engine.cli heavy --wait 60 --"
FROZEN_BY_53 = {
    "milestone": "b3bed0d29c8749c3437615eeae47110c6089c64cd1e599c71d4517515951d59d",
    "release": "bd42ab0a3b2f066f10abd10776437466b10db45a4bb288ae2d65581cfee8c085",
}


@pytest.fixture(autouse=True)
def _place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = str(Path(gate_run.__file__).resolve().parents[1])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([src, os.environ.get("PYTHONPATH", "")]))
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(tmp_path / "cache" / "heavy.lock"))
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


def test_a_result_is_not_used_again_when_any_file_of_the_commit_changed(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    f.commit("b.txt")
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"]
    assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == []
    # code_sha leaves all of these out, the change's own requirement too
    for name in ("specs/s.md", "changes/other/plan.md", "changes/x/delta.md"):
        (f.repo / name).parent.mkdir(parents=True, exist_ok=True)
        f.commit(name)
        assert gate_run.settle(f.gate()).code == 0 and ran(tmp_path) == ["a"], name


def test_what_did_not_run_is_said_in_status_and_pull_request() -> None:
    said = {"a": "passed", "b": "failed", "c": "not run", "d": "passed (repeated: its limit)"}
    rec = RunRecord(run_id="r/M1", flow="milestone")
    rec.current, rec.data = "fix-suites", {"suites": {"output": {"checks": said}}}
    text = line("app", "r/M1", rec, time.time())
    assert "not run: c" in text and "repeated: d" in text
    text = milestone_comment("M1", {}, rec, {}, RunRecord(run_id="r", flow="change"), "now")
    assert "**Suites:** a passed; b failed; c not run; d passed (repeated: its limit)" in text
    row = {"commit": "a" * 40, "target": "b" * 40,
           "repo": {"commands": ["lint"], "result": "PASS", "knownRed": []},
           "suites": {"d": {"cmd": "x", "result": said["d"]},
                      "e": {"cmd": "y", "result": "not run"}}}  # fmt: skip
    lines = publish.proof_lines([], [], "c0de", gate=row)
    assert "- **Suite e:** not run" in lines and "- **Suite d:** " + said["d"] in lines
    assert "- **Repo checks:** PASS (lint)" in lines
    assert f"- **Checked commit:** {'a' * 12}, compared with {'b' * 12}" in lines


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
    # its receipt is refused, whatever the suites say when they are asked alone
    doc = {**f.doc, "inputs": {**f.doc["inputs"], "suites": out["output"]}}
    got = gate.receipt_run(doc, f.kit)["output"]
    assert got["code"] is None and got["reopenAt"] == "suites" and ran(tmp_path) == []
    assert not [r for r in f.leg.records() if r["t"] == "gate"]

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


# ---- 3: nobody waits for itself ----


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


def test_a_stopped_one_is_passed_over_and_has_its_place_again_when_it_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(gate_run, "STILL", 1.0)
    lock = gate_run.heavy_lock()
    lock.parent.mkdir(parents=True)
    with gate_run.heavy_slot(tmp_path, "now"):
        still = subprocess.Popen(["sh", "-c", f"{HEAVY} true"], start_new_session=True)
        assert wait_for(lambda: list(lock.with_name(lock.name + ".line").glob("*-*")) != [])
        os.killpg(still.pid, signal.SIGSTOP)
    try:
        place = gate_run.Place(lock, time.time())
        assert not place.first()  # it has only just looked
        assert wait_for(place.first)
        place.leave()
    finally:
        os.killpg(still.pid, signal.SIGCONT)
    assert still.wait(30) == 0


def test_what_a_turn_started_and_left_running_never_overlaps_another_turns_job(
    tmp_path: Path,
) -> None:
    gate_run.heavy_lock().parent.mkdir(parents=True)
    inner = f"{HEAVY} sh -c 'echo in >> {tmp_path}/ran; sleep 2; echo out >> {tmp_path}/ran'"
    code = f"import subprocess; subprocess.Popen(['sh', '-c', {inner!r}], start_new_session=True)"
    outer = f"{PY} -c {shlex.quote(code)}; until [ -e {tmp_path}/ran ]; do sleep 0.05; done"
    subprocess.run(["sh", "-c", f"{HEAVY} sh -c {shlex.quote(outer)}"], check=True)
    assert done(job(tmp_path, "other", "echo other >> ran"))["rc"] == 0
    assert ran(tmp_path) == ["in", "out", "other"]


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


# ---- 6: one repeat for a suite in the whole run, and it is named ----

SLOW_ONCE = "if [ ! -e {t}/{m} ]; then touch {t}/{m}; sleep 20; fi"


def limited(cmd: str, name: str = "slow") -> dict[str, Any]:
    return {"name": name, "cmd": cmd, "timeout": 2}


def test_a_time_limit_is_repeated_once_in_the_whole_run_and_named(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [limited(SLOW_ONCE.format(t=tmp_path, m="$(git rev-parse HEAD)"))])
    f.commit("b.txt")
    why = "passed (repeated: its limit of 2 s ran out)"
    assert gate_run.settle(f.gate()).checks == {"slow": why}
    assert gate_run.settle(f.gate()).checks == {"slow": why}  # also when it is read again

    f.commit("c.txt")  # the second time in this run: no repeat, in another milestone or not
    f.doc["inputs"]["milestone"] = {**f.doc["inputs"]["milestone"], "id": "M2"}
    (f.repo / ".factory/state/M2.json").write_text((f.repo / ".factory/state/M1.json").read_text())
    f.leg.add({"t": "resume", "M": "M1"})
    res = gate_run.settle(f.gate())
    assert res.code == 1 and res.checks == {"slow": "failed"}


def test_no_side_runs_a_third_time_whatever_the_reasons(tmp_path: Path) -> None:
    # the candidate has no readable names, the base runs into its limit: one repeat for both
    f = Fixture(tmp_path, [limited(f"if [ -e b.txt ]; then echo cand >> {tmp_path}/ran; exit 1; fi;"
                                   f" echo base >> {tmp_path}/ran; sleep 20")])  # fmt: skip
    f.commit("b.txt")
    res = gate_run.settle(f.gate())
    assert res.code == 1 and "repeated: " in res.lines[-1]
    assert sorted(ran(tmp_path)) == ["base", "base", "cand", "cand"]


# ---- one record for merging and publishing ----


def checked(f: Fixture, line: str) -> dict[str, Any]:
    (f.repo / ".factory/factory.yaml").write_text(json.dumps({"checks": [{"command": line}]}))
    git(f.repo, "add", "-fA", ".factory/factory.yaml")
    git(f.repo, "commit", "-qm", f"checks: {line}")
    return {"inputs": {**f.doc["inputs"]}}


def test_the_record_names_commit_base_checks_and_results_and_holds_for_that_tree_only(
    tmp_path: Path,
) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    doc = checked(f, "true")
    got = gate.certify(doc, f.kit)["gate"]
    assert got["commit"] == git(f.repo, "rev-parse", "HEAD") and got["target"] == f.target
    assert got["repo"] == {"commands": ["true"], "result": "PASS", "knownRed": []}
    assert got["suites"]["a"]["result"] == "passed" and ran(tmp_path) == ["a"]
    assert gate.certify(doc, f.kit)["gate"]["n"] == got["n"] and ran(tmp_path) == []  # read
    # the settings alone make a check red: the code sha is the same, the record is not used
    assert "gate" not in gate.certify(checked(f, "false"), f.kit)


def test_a_record_of_the_old_form_means_the_checks_run_again(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)])
    doc = checked(f, "true")
    old = {"t": "gate", "M": "M1", "codeSha": f.leg.code_sha("HEAD", f.repo), "target": f.target}
    f.leg.add(old)
    ins = {**doc["inputs"], "shipping": {"integration": "i"}}
    assert publish.uncertified(f.kit, ins, ins["milestone"], None) is None
    assert ran(tmp_path) == ["a"] and ins["gate"]["tree"]


def test_a_milestones_record_is_not_the_releases_and_the_release_runs_e2e(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)], files={
        "package.json": json.dumps({"scripts": {"test:e2e": f"echo e2e >> {tmp_path}/ran"}})})
    doc = checked(f, "true")
    gate.certify(doc, f.kit)
    assert ran(tmp_path) == ["a"]
    doc["inputs"]["milestones"] = [doc["inputs"]["milestone"]]
    got = gate.certify(doc, f.kit)["gate"]  # the very same commit
    assert got["scope"] == "release" and set(got["suites"]) == {"a", "e2e"}
    assert ran(tmp_path) == ["e2e"]


def test_a_record_is_read_for_its_own_base_and_only_when_every_suite_ran(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [counted("a", red("old"), tmp_path)])  # fails on the base too
    doc = checked(f, "true")
    row = gate.certify(doc, f.kit)["gate"]
    assert row["suites"]["a"]["result"] == "fails as on the base"
    assert gate.certify(doc, f.kit)["gate"]["n"] == row["n"]
    # the base moves to the candidate's own first commit, the tree stays
    git(f.repo, "update-ref", "refs/factory/x/cut", "HEAD")
    f.commit("b.txt")
    row = gate.certify(doc, f.kit)["gate"]
    git(f.repo, "update-ref", "refs/factory/x/cut", f.target)
    (f.repo / ".factory/state/M1.json").write_text(json.dumps({"target": f.target, "tasks": {}}))
    f.leg.add({"t": "nochange", "M": "M1", "T": "T1"})
    assert gate.certify(doc, f.kit)["gate"]["target"] == f.target != row["target"]
    held = {**row, "target": f.target, "suites": {"a": {"cmd": "x", "result": "not run"}}}
    f.leg.add({k: v for k, v in held.items() if k not in ("n", "at")})  # of documentation alone
    assert gate.certify(doc, f.kit)["gate"]["suites"]["a"]["result"] == "fails as on the base"


DELTA = """## specs/a.md
### ADDED Requirements
- req-1: When a, the system shall b
- req-2: When c, the system shall d
"""


def test_what_the_engine_writes_after_the_gate_is_checked_and_is_nobodys_breach(
    tmp_path: Path,
) -> None:
    """The delta (one id renumbered, one requirement waived) and the UI baseline are commits after
    the gate: every release takes this way."""
    f = Fixture(tmp_path, [counted("a", "true", tmp_path)], files={
        "specs/a.md": "- req-1: taken by another change\n", "changes/x/delta.md": DELTA})
    doc = checked(f, "true")
    f.target = git(f.repo, "rev-parse", "HEAD")  # the settings are older than the milestone
    git(f.repo, "update-ref", "refs/remotes/origin/main", f.target)
    f.merge_task()
    f.leg.add({"t": "accepted", "M": "M1", "T": "T1"})
    ins = doc["inputs"]
    ms = {**ins["milestone"], "covers": ["req-1", "req-2"]}
    ins.update(milestone=ms, milestones=[ms], requirements=[])
    assert "gate" in gate.certify(doc, f.kit, again=True)
    ran(tmp_path)
    f.leg.add({"t": "grant", "kind": "waive", "reqs": ["req-2"], "why": "later"})
    assert delta.run(doc, f.kit)["output"]["files"] == ["specs/a.md"]
    for n in (1, 2):  # a second visit of the same step writes a newer baseline
        shot = f.repo / ".factory/ui-baseline/home.style.json"
        shot.parent.mkdir(exist_ok=True)
        shot.write_text(f"[{n}]")
        git(f.repo, "add", "-f", str(shot))
        git(f.repo, "commit", "-qm", "chore: ui baseline")
        bad = publish.uncertified(f.kit, ins, ms, [ms])
        assert bad is None and ran(tmp_path) == ["a"], bad
    # whoever builds has no such right: the ordinary gate still names both
    shown = gate.suites_run(doc, f.kit)["log"]
    assert "specs/a.md" in shown and "ui-baseline" in shown


def test_a_red_check_on_what_would_be_pushed_goes_to_a_repair(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [])
    ins = {**checked(f, "echo types are broken; exit 1")["inputs"], "shipping": {}}
    bad = publish.uncertified(f.kit, ins, ins["milestone"], None)
    assert bad and not bad["stop"] and "types are broken" in bad["log"] and "gate" not in ins


def test_a_pass_belongs_to_the_folder_and_the_base_it_was_made_with(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [], files={"one/ok": "", "two/no": ""})
    cmd = f"echo ran >> {tmp_path}/ran; test -e ok"
    rows = [{"command": cmd, "dir": d, "when": d} for d in ("one", "two")]
    (f.repo / ".factory/factory.yaml").write_text(json.dumps({"checks": rows}))
    git(f.repo, "add", "-fA", ".factory/factory.yaml")
    git(f.repo, "commit", "-qm", "checks")
    bases = [git(f.repo, "rev-parse", "HEAD")]
    for path in ("two/x", "one/x", "one/y"):
        f.commit(path)
        bases.append(git(f.repo, "rev-parse", "HEAD"))
    start, only_one, last, head = bases

    def look(since: str) -> bool:
        out = checks.run_checks(f.kit, head, since)
        if out.ok:
            f.leg.add(verify.checks_record(out, f.kit, "M1", head, "", since))
        return out.ok

    assert look(only_one) and ran(tmp_path) == ["ran"]
    assert look(only_one) and ran(tmp_path) == []  # the same question
    assert look(last) and ran(tmp_path) == ["ran"]  # another base
    assert not look(start) and ran(tmp_path)  # the same command, in two/ as well
    (f.repo / ".factory/factory.yaml").write_text(json.dumps({"checks": [{**rows[1], "when": ""}]}))
    assert not look(last) and ran(tmp_path)  # and in two/ alone, with a base that is on record


def test_a_moved_base_is_recorded_before_the_cheap_checks_can_stop(tmp_path: Path) -> None:
    f = Fixture(tmp_path, [])
    doc = checked(f, "false")
    new = git(f.repo, "rev-parse", "HEAD")
    git(f.repo, "update-ref", "refs/factory/x/cut", new)
    assert gate.suites_run(doc, f.kit)["output"]["failed"] == ["checks"]
    assert gate_run.state(f.gate())["target"] == new  # the repair does not find it moved again


def test_the_longer_output_is_read_and_widens_no_right() -> None:
    out = checks.Outcome(False, failed=[("lint", 1, "src/early.py:1: bad\n" + "x\n" * 2000)])
    assert "src/early.py" in out.said() and "src/early.py" not in out.tails()
    files, _ = native.round_files({"tasks": [{"files": ["a.py"]}]}, None, out.said(), Path("/r"))
    assert files == ["a.py"]
    order = told.order(f"the checker's words\n{told.CHECKS_FAILED} {out.said()}", [], "M1")
    files, _ = native.round_files({"tasks": [{"files": ["a.py"]}]}, None, order, Path("/r"))
    assert files == ["a.py"] and "src/early.py" in order  # and as a failed verify hands it on
    near = checks.Outcome(False, failed=[("lint", 1, "src/late.py:1: bad")])
    files, _ = native.round_files({"tasks": [{"files": ["a.py"]}]}, None, near.said(), Path("/r"))
    assert files == ["a.py", "src/late.py"]  # as before


def test_a_run_with_its_own_unchanged_flow_goes_on_after_the_update(tmp_path: Path) -> None:
    """A repo's own flow is frozen with the shipped one it extends, and is never frozen anew: a
    changed shipped flow stops such a run. These are the digests that 2.25.53 froze."""
    own = tmp_path / ".factory" / "flows"
    own.mkdir(parents=True)
    for name in FROZEN_BY_53:
        (own / f"{name}.yaml").write_text(f"version: 1\nentry: ''\nextends: {name}\nsteps: []\n")
    rec = RunRecord(run_id="r", flow="change")
    rec.frozen = {"flows": dict(FROZEN_BY_53)}
    assert cli_go.frozen_changes(tmp_path, rec, load_stepdefs(SHIPPED / "steps")) == []
