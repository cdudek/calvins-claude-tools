"""The folder a run works from is locked in git until the run is over, so a clean-up of merged
worktrees cannot remove it. Only the engine's own lock for that run is ever taken off."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from factory_engine import cli, leftovers
from factory_engine.cli_owner import cmd_resume, cmd_run_issue
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import load_flow
from factory_engine.questions import record_answer
from factory_engine.record import RunRecord
from factory_engine.schema import StepDef
from factory_engine.stepkit import native
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker, TrackerConfig
from tests.conftest import M1
from tests.test_native import _adopted, _git
from tests.test_owner import stopped_run, with_evals

OURS = "factory run r1 works from this folder"


def locks(repo: Path) -> dict[str, str]:
    """worktree folder name -> why it is locked."""
    out, name = {}, ""
    for line in _git(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            name = Path(line[9:]).name
        elif line.startswith("locked"):
            out[name] = line[7:]
    return out


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """A linked worktree a run is started from."""
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "commit", "-q", "--allow-empty", "-m", "base")
    _git(main, "worktree", "add", "-q", "-b", "plan", str(tmp_path / "plan"))
    return tmp_path / "plan"


@pytest.fixture
def tracker() -> FakeTracker:
    t = FakeTracker(author="owner")
    t.create("Saved searches", "body")
    return t


def resume(
    folder: Path, tracker: FakeTracker, defs: dict[str, StepDef], script: dict[str, list[str]]
) -> int:
    ports = ScriptedPorts(script)
    ports.current["suites"] = {"outcome": "passed"}
    return cmd_resume(folder, "1", defs=with_evals(defs), tracker=tracker, cfg=TrackerConfig(),
                      ports=ports.ports, flow=load_flow(M1 / "flows" / "milestone.yaml"))  # fmt: skip


def answer(folder: Path, key: str) -> None:
    store = GitRefStore(folder, "r1")
    rec = store.load()
    assert rec is not None
    q = next(q for q in rec.questions if q["status"] == "open")
    record_answer(store, q["id"], key, q["digest"])


def test_a_resumed_run_holds_its_folder_until_it_is_done(
    folder: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    stopped_run(folder, tracker, defs)
    answer(folder, "a")
    blocked = {"gate": ["passed"], "verify": ["nonsense"]}
    assert resume(folder, tracker, defs, blocked) == 1
    assert locks(folder) == {"plan": OURS}  # stopped, not over
    gone = subprocess.run(["git", "worktree", "remove", "--force", str(folder)],
                          cwd=folder.parent / "main", capture_output=True, text=True)  # fmt: skip
    assert gone.returncode and "locked" in gone.stderr and folder.exists()
    answer(folder, "a")
    assert resume(folder, tracker, defs, {"verify": ["passed"], "ship": ["local"]}) == 0
    assert locks(folder) == {}


def test_somebody_elses_lock_and_the_main_checkout_are_left_alone(
    folder: Path, tracker: FakeTracker, defs: dict[str, StepDef]
) -> None:
    _git(folder, "worktree", "lock", "--reason", "mine", str(folder))
    stopped_run(folder, tracker, defs)
    answer(folder, "a")
    done = {"gate": ["passed"], "verify": ["passed"], "ship": ["local"]}
    assert resume(folder, tracker, defs, done) == 0
    assert locks(folder) == {"plan": "mine"}
    main = folder.parent / "main"
    leftovers.lock(main, "r1")
    assert leftovers.unlock(main, "r1") == [] and locks(main) == {"plan": "mine"}


def test_a_first_start_locks_and_a_finished_run_found_locked_is_freed(folder: Path) -> None:
    store = GitRefStore(folder, "r1")
    store.init(RunRecord(run_id="r1", flow="change", status="done"))
    leftovers.lock(folder, "r1")  # killed between its end and the unlock
    assert cmd_run_issue(folder, "r1", defs={}, tracker=None, cfg=TrackerConfig()) == 0
    assert locks(folder) == {}


def test_end_frees_every_folder_of_the_run_and_keeps_another_runs(folder: Path) -> None:
    for run in ("r1", "r2"):
        GitRefStore(folder, run).init(RunRecord(run_id=run, flow="change", status="park"))
        (folder / ".factory" / "runs" / run).mkdir(parents=True)
    _git(folder, "worktree", "add", "-q", "-b", "m", str(folder / ".worktrees" / "r1-M1"))
    leftovers.lock(folder, "r1")
    leftovers.lock(folder, "r2")  # it was locked for r1 already
    leftovers.lock(folder / ".worktrees" / "r1-M1", "r1")
    assert locks(folder) == {"plan": OURS, "r1-M1": OURS}
    main = folder.parent / "main"  # ended from another checkout
    assert cli.main(["end", "r1", "--reason", "dropped", "--repo", str(main)]) == 0
    assert locks(folder) == {"plan": OURS.replace("r1", "r2")}  # r2 is parked and lives there


def test_a_milestone_checkout_is_locked_and_the_engine_can_still_replace_it(
    tmp_path: Path,
) -> None:
    e, _, _ = _adopted(tmp_path, {"c.txt": "c"})
    repo = e.ctx.repo
    want = f"factory run {e.ctx.run_id.partition('/')[0]} works from this folder"
    wt = native.ensure_worktree(e, "x", "M7", "main")
    assert locks(repo)[wt.name] == want
    shutil.rmtree(wt)  # deleted outside git: its record is locked, by us
    assert native.ensure_worktree(e, "x", "M7", "main") == wt and (wt / ".git").exists()
    assert locks(repo)[wt.name] == want
