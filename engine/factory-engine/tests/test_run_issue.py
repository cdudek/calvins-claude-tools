"""`factory run <issue>` runs what GO set up: the whole owner path on a temp repo, in memory."""

from __future__ import annotations

import copy
import os
import socket
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_owner, repos
from factory_engine.cli_go import init
from factory_engine.cli_owner import cmd_answer, cmd_resume, cmd_run_issue, cmd_status
from factory_engine.context import RunContext
from factory_engine.end import cmd_end
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.portset import make_subflow
from factory_engine.record import RunRecord
from factory_engine.schema import StepDef
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker, TrackerConfig
from tests.test_go import BLOCK, SLUG, git, run_go, write_change

CFG = TrackerConfig(type="github", owner="owner")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    write_change(tmp_path, BLOCK)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "approved plan")
    return tmp_path


@pytest.fixture
def sdefs() -> dict[str, StepDef]:
    return load_stepdefs(SHIPPED / "steps")


def status_lines(repo: Path, capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    cmd_status(repo, None, False)
    return capsys.readouterr().out


def test_the_owner_path_from_init_to_done(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    t = FakeTracker(author="owner")
    out: list[str] = []
    init(repo, "github", env={}, which=lambda tool: f"/bin/{tool}", out=out.append)
    assert (repo / ".factory" / "factory.yaml").is_file()

    code, lines = run_go(repo, t, sdefs)  # the parent and the milestone issues are ready
    assert code == 0 and lines[-1] == "factory run 1"
    assert t.get("1").state == "ready"
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and (rec.status, rec.current, rec.issue["id"]) == ("ready", None, "1")
    assert f"{repo.name} · ready" in status_lines(repo, capsys)

    seen: list[tuple[str, str | None, str | None]] = []
    ports = ScriptedPorts({
        "preflight": ["passed"],
        "milestones": ["blocked", "done"],  # the first visit is the scripted stop
        "release": ["done"],
    })  # fmt: skip
    real_run = ports.run

    def spy(call):  # type: ignore[no-untyped-def]
        now = GitRefStore(repo, SLUG).load()
        assert now is not None
        seen.append((now.status, now.current, t.get("1").state))
        return real_run(call)

    ports.run = spy  # type: ignore[method-assign]
    assert cmd_run_issue(repo, "1", defs=sdefs, tracker=t, cfg=CFG, ports=ports.ports) == 1
    assert seen[0] == ("running", "preflight", "running")  # started: running, labelled running
    stopped = GitRefStore(repo, SLUG).load()
    assert stopped is not None and stopped.status == "blocked" and not stopped.lease
    (q,) = stopped.questions
    assert q["posted"] and "--rev " + q["digest"] in t.comments("1")[0].body
    assert t.get("1").state == "blocked"
    assert "❗" in status_lines(repo, capsys)

    assert cmd_answer(repo, "1", "stop-1=a", q["digest"]) == 0
    assert cmd_resume(repo, "1", defs=sdefs, tracker=t, cfg=CFG, ports=ports.ports) == 0
    final = GitRefStore(repo, SLUG).load()
    assert final is not None and final.status == "done"
    assert status_lines(repo, capsys).strip() == f"{repo.name} · done"


def test_run_refuses_a_repo_flow_that_changed_since_go_and_names_it(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    flows = repo / ".factory" / "flows"
    flows.mkdir(parents=True)
    (flows / "extra.yaml").write_text((SHIPPED / "flows" / "change.yaml").read_text())
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    store.update(lambda r: r.frozen["flows"].update(extra="0" * 64))
    ports = ScriptedPorts({})
    assert cmd_run_issue(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 1
    err = capsys.readouterr().err
    assert "flow `extra` changed since GO" in err
    rec = store.load()
    assert rec is not None and rec.status == "ready" and ports.calls == []


def test_run_again_applies_a_block_the_last_process_could_not_note(
    repo: Path, sdefs: dict[str, StepDef]
) -> None:
    """The run was still going when the owner said block and the ledger could not be written."""
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    q = {"id": "item-1", "kind": "item", "status": "answered", "answer": "a", "applied": False,
         "recorded": False, "by": "owner", "at": 0.0, "reason": "r", "text": "t", "step": "x",
         "digest": "d", "options": [{"key": "a", "label": "Block", "action": "block"}]}  # fmt: skip
    store.update(lambda r: (setattr(r, "status", "running"), r.questions.append(q)))
    ports = ScriptedPorts({})
    assert cmd_run_issue(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 1
    rec = store.load()
    assert rec is not None and rec.status == "blocked" and ports.calls == []


def test_run_refuses_a_held_lease_and_takes_over_a_dead_one(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    host = socket.gethostname()
    store.update(lambda r: (setattr(r, "status", "running"),
                            r.lease.update(pid=os.getpid(), host=host)))  # fmt: skip
    ports = ScriptedPorts({})
    assert cmd_run_issue(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 1
    assert "already running" in capsys.readouterr().err and ports.calls == []

    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    store.update(lambda r: r.lease.update(pid=dead.pid))
    store.update(lambda r: setattr(r, "current", "preflight"))
    live = ScriptedPorts(
        {
            "preflight": ["passed"],
            "milestones": ["done"],
            "release": ["done"],
        }
    )
    assert cmd_run_issue(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=live.ports) == 0


def test_run_does_not_start_a_blocked_or_finished_run(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    ports = ScriptedPorts({})
    store.update(lambda r: setattr(r, "status", "blocked"))
    assert cmd_run_issue(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 1
    assert "factory resume 1" in capsys.readouterr().out
    store.update(lambda r: setattr(r, "status", "done"))
    assert cmd_run_issue(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 0
    assert ports.calls == []


def test_resume_does_not_start_a_ready_run(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    ports = ScriptedPorts({})
    assert cmd_resume(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 1
    assert "not started: factory run 1" in capsys.readouterr().out and ports.calls == []


def test_go_records_the_issue_and_a_ready_record_without_starting_anything(
    repo: Path, sdefs: dict[str, StepDef]
) -> None:
    t = FakeTracker()
    run_go(repo, t, sdefs)
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None
    assert rec.issue["id"] == "1" and rec.status == "ready" and rec.current is None
    assert rec.started > 0 and rec.visits == {} and not rec.lease
    assert set(t.get("1").labels) == {
        "factory:ready",
        "change:search",
        "factory:run",
    }  # nothing labelled it running


def test_a_record_survives_a_round_trip_with_its_lease() -> None:
    from factory_engine.record import RunRecord

    rec = RunRecord(run_id="x", flow="change", lease={"pid": 1, "host": "h"})
    assert RunRecord.from_json(rec.to_json()) == copy.deepcopy(rec)


def test_watch_runs_the_issue_with_run_not_go(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t = FakeTracker()
    t.create("one", "")
    t.set_state("1", "ready")
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if argv[0] == "gh":  # the intake PR lookup: no PR names the issue
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        t.set_state("1", "running")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(cli_owner.subprocess, "run", fake_run)
    monkeypatch.setattr(cli_owner, "find_run", lambda r, i: ("x", None))  # GO set it up
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(repo / "heavy.lock"))
    assert cli_owner.cmd_watch(repo, t, False, 0) == 0
    assert [a[3:] for a in calls if a[0] != "gh"] == [["run", "1", "--repo", str(repo)]]


def test_watch_plans_an_issue_that_has_no_run_and_parks_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = FakeTracker()
    t.create("fuzz abc: search: 404", "- the search answers 200\n")  # filed by fuzz: no GO yet
    t.set_state("1", "ready")
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        out = "[]" if argv[0] == "gh" else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(cli_owner.subprocess, "run", fake_run)
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(repo / "heavy.lock"))
    assert cli_owner.cmd_watch(repo, t, False, 0) == 0
    (plan,) = [a for a in calls if "factory_engine.cli" in a]
    assert plan[3:5] == ["plan", "--issue"] and plan[plan.index("--slug") + 1] == "issue-1"
    assert t.get("1").state == "blocked" and "changes/issue-1" in t.comments("1")[-1].body


def test_watch_counts_only_a_successful_dispatch_as_a_start(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    t = FakeTracker()
    t.create("one", "")
    t.set_state("1", "ready")
    monkeypatch.setattr(
        cli_owner.subprocess, "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "[]" if argv[0] == "gh" else "", ""),
    )  # fmt: skip
    monkeypatch.setattr(cli_owner, "find_run", lambda r, i: ("x", None))
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(repo / "heavy.lock"))
    assert cli_owner.cmd_watch(repo, t, False, 0) == 0
    assert "watch: 0 issue(s) run" in capsys.readouterr().out


def test_watch_skips_an_issue_another_watcher_already_took(tmp_path: Path) -> None:
    from factory_engine.watch import watch

    t = FakeTracker()
    t.create("one", "")
    t.set_state("1", "ready")
    ran: list[str] = []
    real = t.list_ready

    def stale() -> list:  # type: ignore[type-arg]
        issues = real()
        t.set_state("1", "running")  # the other watcher starts it after this one listed it
        return issues

    t.list_ready = stale  # type: ignore[method-assign]
    assert watch(t, ran.append, lock=tmp_path / "w.lock") == []
    assert ran == []


def test_status_json_puts_a_ready_run_in_its_own_bucket(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    run_go(repo, FakeTracker(), sdefs)
    capsys.readouterr()
    cmd_status(repo, None, True)
    data = json.loads(capsys.readouterr().out)
    assert [c["run"] for c in data["board"]["ready"]] == [SLUG]
    assert data["board"]["running"] == [] and data["band"] == [f"{repo.name} · ready"]


def test_a_dry_run_of_an_issue_starts_nothing_and_changes_no_state(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    t = FakeTracker(author="owner")
    init(repo, "github", env={}, which=lambda tool: f"/bin/{tool}", out=lambda _: None)
    assert run_go(repo, t, sdefs)[0] == 0
    before = GitRefStore(repo, SLUG).load()
    args = argparse.Namespace(
        cmd="run", repo=str(repo), flow="1", dry_run=True, worktree=None, holdouts=None, steps=[]
    )
    assert cli_owner.run(args, lambda: sdefs) == 0
    assert "preflight" in capsys.readouterr().out
    assert GitRefStore(repo, SLUG).load() == before


def test_holdouts_default_to_the_store_folder_of_the_slug(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.record import RunRecord

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    rec = RunRecord(run_id=SLUG, flow="change", plan={"change": {"slug": SLUG}})
    assert cli_owner.default_holdouts(repo, rec, None) is None
    store = tmp_path / "home" / ".factory" / "scenarios" / repo.name / SLUG
    store.mkdir(parents=True)
    assert cli_owner.default_holdouts(repo, rec, None) == store
    assert cli_owner.default_holdouts(repo, rec, tmp_path) == tmp_path


def test_holdouts_default_to_the_main_checkouts_store_when_the_run_is_in_a_worktree(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """r3: the app repo is an Orca worktree named `create-the-app`; the plan skill wrote the store
    under the main checkout's name, so the verifier was never given its scenarios."""
    import subprocess

    from factory_engine.record import RunRecord

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "c"],
        check=True,
    )  # fmt: skip
    wt = tmp_path / "create-the-app"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", "-b", "wt", str(wt)], check=True
    )
    store = tmp_path / "home" / ".factory" / "scenarios" / repo.name / SLUG
    store.mkdir(parents=True)
    rec = RunRecord(run_id=SLUG, flow="change", plan={"change": {"slug": SLUG}})
    assert cli_owner.default_holdouts(wt, rec, None) == store


def _while_it_starts(monkeypatch: pytest.MonkeyPatch, act: Callable[[], None]) -> None:
    """`act` happens after a resume has read the record and before it writes its own lease."""
    real = cli_owner.repos.lease

    def lease() -> dict[str, Any]:
        act()
        return real()

    monkeypatch.setattr(cli_owner.repos, "lease", lease)


@pytest.mark.parametrize("status", ["running", "park"])
def test_a_resume_that_loses_the_race_changes_nothing(
    repo: Path, sdefs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], status: str,
) -> None:  # fmt: skip
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    store.update(lambda r: (setattr(r, "status", status), setattr(r, "current", "preflight"),
                            setattr(r, "reason", "environment: no space")))  # fmt: skip
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    theirs = {**cli_owner.repos.lease(), "pid": other.pid, "resuming": "answers",
              "started": cli_owner.repos.process_start(other.pid)}  # fmt: skip
    try:
        _while_it_starts(monkeypatch, lambda: store.update(lambda r: setattr(r, "lease", theirs)))
        ports, touched = ScriptedPorts({}), []
        for work in ("apply_answers", "rebuild_never_built", "start_fix_round"):
            monkeypatch.setattr(cli_owner, work, lambda *a, **k: touched.append(a))
        args = {"defs": sdefs, "tracker": None, "cfg": CFG, "ports": ports.ports}
        assert cmd_resume(repo, "1", **args) == 1
        assert f"already running (pid {other.pid})" in capsys.readouterr().err
        rec = store.load()
        assert rec is not None and rec.lease == theirs and ports.calls == [] and touched == []
        assert cmd_resume(repo, "1", **args) == 1  # and one that comes a moment later
        assert ports.calls == []
    finally:
        other.kill()
        other.wait()


def test_a_resume_judges_the_record_it_claimed(
    repo: Path, sdefs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    store.update(lambda r: (setattr(r, "status", "running"), setattr(r, "current", "release")))
    _while_it_starts(monkeypatch, lambda: store.update(lambda r: setattr(r, "status", "done")))
    ports = ScriptedPorts({})
    assert cmd_resume(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ports.ports) == 0
    rec = store.load()  # another resume had finished it: nothing is driven a second time
    assert rec is not None and rec.status == "done" and not rec.lease and ports.calls == []


def test_an_answer_that_comes_while_a_resume_lets_go_is_not_left_without_a_driver(
    repo: Path, sdefs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    store.update(lambda r: (setattr(r, "status", "park"), setattr(r, "reason", "why")))
    real, judged = cli_owner._resume_claimed, []

    def claimed(*a: Any) -> int:
        judged.append(a[3].status)
        if len(judged) > 1:
            store.update(lambda r: setattr(r, "status", "done"))
            return 0
        code = real(*a)
        store.update(lambda r: setattr(r, "status", "running"))  # a refused resume's answer
        return code

    monkeypatch.setattr(cli_owner, "_resume_claimed", claimed)
    assert cmd_resume(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=None) == 0
    rec = store.load()
    assert judged == ["park", "running"] and rec is not None and not rec.lease


def test_a_failed_write_of_the_phase_leaves_no_claim_behind(
    repo: Path, sdefs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_go(repo, FakeTracker(), sdefs)

    def fails(*a: Any) -> RunRecord:
        raise OSError("disk full")

    monkeypatch.setattr(cli_owner, "_take_answers", fails)
    with pytest.raises(OSError):
        cmd_resume(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=None)
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and not rec.lease


def test_end_leaves_a_run_that_was_taken_up_while_it_worked(
    repo: Path, sdefs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    far = {"pid": 1, "machine": "elsewhere", "host": "far", "resuming": "answers"}

    def folders(*a: Any) -> list[Path]:
        store.update(lambda r: setattr(r, "lease", dict(far)))
        return []

    monkeypatch.setattr("factory_engine.end.leftovers.folders_of", folders)
    assert cmd_end(repo, "1", "dropped", None) == 1
    rec = store.load()
    assert rec is not None and rec.lease == far and not rec.issue.get("ended")


def test_a_run_that_just_stopped_is_its_drivers_until_it_lets_go(
    repo: Path, sdefs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store, held = GitRefStore(repo, SLUG), []

    def run(self: Executor, *, resume: bool = False) -> RunRecord:
        rec = store.update(lambda r: setattr(r, "status", "blocked"))
        held.append(cli_owner._lease_held(rec, repo))  # its owner hook may still send it on
        return rec

    monkeypatch.setattr(Executor, "run", run)
    cmd_run_issue(repo, "1", defs=sdefs, tracker=None, cfg=CFG, ports=ScriptedPorts({}).ports)
    rec = store.load()
    assert held == [True] and rec is not None and not rec.lease


def test_a_claim_written_without_a_start_time_still_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(repos, "process_start", lambda pid: None)  # `ps` failed just then
        held = repos.lease()
    assert repos.lease_alive(held, last_write=0.0)  # the run's log is from long before the claim
    assert not repos.lease_alive({**held, "at": 0.0})  # a later process that was given the pid


def test_end_refuses_a_run_a_resume_elsewhere_has_claimed(
    repo: Path, sdefs: dict[str, StepDef], capsys: pytest.CaptureFixture[str]
) -> None:
    run_go(repo, FakeTracker(), sdefs)
    store = GitRefStore(repo, SLUG)
    far = {"pid": 1, "machine": "elsewhere", "host": "far", "resuming": True}
    store.update(lambda r: (setattr(r, "status", "park"), setattr(r, "lease", far)))
    assert cmd_end(repo, "1", "dropped", None) == 1
    assert "is driven on far" in capsys.readouterr().err
    rec = store.load()
    assert rec is not None and rec.lease == far


def test_a_parent_holds_its_milestone_while_it_drives_it_and_no_longer(
    repo: Path, sdefs: dict[str, StepDef], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = RunContext(repo=repo, run_id=SLUG, roles={}, step_dirs=(SHIPPED / "steps",))
    store, seen = GitRefStore(repo, f"{SLUG}/M1"), []

    def run(self: Executor, *, resume: bool = False) -> RunRecord:
        rec = store.load()
        assert rec is not None
        store.update(lambda r: setattr(r, "status", "park"))
        parked = store.load()
        assert parked is not None
        seen.append(cli_owner._lease_held(rec, repo) and cli_owner._lease_held(parked, repo))
        return parked

    monkeypatch.setattr(Executor, "run", run)
    drive = make_subflow(ctx, sdefs)
    plan = {"change": {"slug": SLUG}, "milestone": {"id": "M1"}, "milestones": [{"id": "M1"}]}
    for _ in range(2):  # a new milestone, and one that is taken up again
        rec = drive("milestone", plan, "M1", repo)
        after = store.load()
        assert rec.status == "park" and after is not None and not after.lease
    assert seen == [True, True]
