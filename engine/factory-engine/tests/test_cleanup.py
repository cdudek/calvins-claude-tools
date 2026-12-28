"""What a run made on the disk goes when nothing needs it, and nothing that exists only there does."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cleanup, cli, end, gate_run, ledger, leftovers, repos
from factory_engine.context import RunContext
from factory_engine.record import RunRecord
from factory_engine.stepkit import native
from factory_engine.stepkit.kit import RealShell, write_evidence
from factory_engine.store import GitRefStore
from tests.test_native import FakeAgent, NativeEnv, _commit, _git, call

GENERATED = "src-tauri/gen/schema.json"


class Run:
    """The run `x` with the milestones M1 to M3, each with its checkout and its record."""

    def __init__(self, tmp: Path, run: str = "x") -> None:
        self.repo, self.run = tmp / "repo", run
        if not self.repo.exists():
            self.repo.mkdir()
            _git(self.repo, "init", "-q", "-b", "main")
            _git(self.repo, "config", "user.name", "t")
            _git(self.repo, "config", "user.email", "t@t")
            _commit(self.repo, {"a.txt": "1", ".gitignore": "node_modules/\n"}, "first")
        self.env = NativeEnv(ctx=RunContext(repo=self.repo, run_id=run, worktree=self.repo),
                             agent=FakeAgent(), plan={}, shell=RealShell())  # fmt: skip
        plan = {"milestones": [
            {"id": f"M{n}", "risky": True, "tasks": [{"id": "T1", "files": [f"f{n}.py"]}]}
            for n in (1, 2, 3)  # risky: the engine would build them as one otherwise
        ]}  # fmt: skip
        GitRefStore(self.repo, run).init(RunRecord(run, "change", "running", "milestones", plan=plan))

    def folder(self, key: str, status: str = "done", merged: bool = True) -> Path:
        wt = native.ensure_worktree(self.env, self.run, key, "main")
        head = _commit(wt, {f"{self.run}-{key}.txt": key}, key)
        self.child(key, status)
        (wt / ".factory/state").mkdir(parents=True, exist_ok=True)
        (wt / ".factory/state/.gitignore").write_text("*\n")
        state = {"target": "abc", "tasks": {"T1": {}}, "setup": {"milestone": []}}
        (wt / f".factory/state/{key}.json").write_text(json.dumps(state))
        (wt / "node_modules").mkdir()
        (wt / "node_modules/big.js").write_text("x" * 5000)
        if merged:
            row = {"t": "merged", "kind": "pr", "M": key, "headSha": head}
            ledger.add(self.repo, self.run, row)
        return wt

    def child(self, key: str, status: str, **lease: Any) -> None:
        rec = RunRecord(f"{self.run}/{key}", "milestone", status, "ship", lease=lease)
        GitRefStore(self.repo, f"{self.run}/{key}").init(rec)

    def clear(self, over: bool = False) -> None:
        cleanup.clear(self.repo, self.run, over)


@pytest.fixture
def x(tmp_path: Path) -> Run:
    return Run(tmp_path)


def test_a_landed_milestone_loses_its_folder_and_keeps_its_branch(x: Run) -> None:
    landed, last = x.folder("M1"), x.folder("M2")
    running = x.folder("M3", "running", merged=False)
    x.clear()
    assert not landed.exists() and str(landed) not in _git(x.repo, "worktree", "list")
    assert _git(x.repo, "show", "milestone/x-M1:x-M1.txt") == "M1"
    assert last.exists()  # the release works in the last one's checkout
    assert running.exists()


def test_its_tasks_and_baseline_folders_go_with_it(x: Run) -> None:
    x.folder("M1"), x.folder("M2")
    base = x.repo / ".worktrees/x-M1-baseline"
    _git(x.repo, "worktree", "add", "-q", "--detach", str(base), "main")
    mine = x.repo / ".worktrees/x-notes"  # not one the engine names
    mine.mkdir()
    x.clear()
    assert not base.exists() and mine.exists()


@pytest.mark.parametrize("how", ["not merged", "work after the merge", "reopened"])
def test_a_milestone_that_did_not_land_as_it_stands_keeps_its_folder(x: Run, how: str) -> None:
    wt = x.folder("M1", merged=how != "not merged")
    x.folder("M2")
    if how == "work after the merge":
        _commit(wt, {"more.txt": "1"}, "a fix")
    if how == "reopened":
        ledger.add(x.repo, "x", {"t": "reopen", "M": "M1", "T": "T1", "why": "audit"})
    x.clear()
    assert wt.exists()


def test_taken_up_again_it_gets_its_folder_and_state_anew(x: Run) -> None:
    wt = x.folder("M1")
    x.folder("M2")
    x.clear()
    assert not wt.exists()
    assert native.ensure_worktree(x.env, "x", "M1", "main") == wt
    assert (wt / "x-M1.txt").read_text() == "M1"
    state = json.loads((wt / ".factory/state/M1.json").read_text())
    assert state == {"target": "abc", "tasks": {"T1": {}}}  # no `setup`: nothing is installed here
    assert _git(wt, "status", "--porcelain") == ""


def test_a_change_not_committed_keeps_the_folder_and_is_named_once(
    x: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    one, two = x.folder("M1"), x.folder("M2")
    (one / "idea.txt").write_text("only here")
    (two / "a.txt").write_text("changed")
    x.clear(over=True)
    said = capsys.readouterr().out
    assert f"kept {one}: not committed: idea.txt" in said
    assert f"kept {two}: not committed: a.txt" in said
    x.clear(over=True)
    assert "kept" not in capsys.readouterr().out
    assert (one / "idea.txt").read_text() == "only here"


def test_what_the_projects_own_commands_write_does_not_keep_it(x: Run) -> None:
    clean = x.repo / ".worktrees/checks"
    _git(x.repo, "worktree", "add", "-q", "--detach", str(clean), "main")
    for name in (GENERATED, "test-results/run-1/log", "test-results/run-2/log"):
        (clean / name).parent.mkdir(parents=True, exist_ok=True)
        (clean / name).write_text("made")
    leftovers.note_generated(clean)
    one, two = x.folder("M1"), x.folder("M2")
    for name in (GENERATED, "test-results/run-7/log"):  # its files have other names each time
        (one / name).parent.mkdir(parents=True, exist_ok=True)
        (one / name).write_text("made again")
    (two / "src-tauri/gen").mkdir(parents=True)
    (two / "src-tauri/mine.rs").write_text("beside it")
    (one / "test-results/notes.txt").write_text("a person's, among the output")
    x.clear(over=True)
    assert not one.exists() and two.exists()
    kept = x.repo / ".factory/kept/x-M1/test-results/notes.txt"
    assert kept.read_text() == "a person's, among the output"


def test_a_command_is_only_charged_with_what_it_added(x: Run) -> None:
    (x.repo / "draft.txt").write_text("a person's")
    before = leftovers.untracked(x.repo)
    (x.repo / "out.log").write_text("the command's")
    leftovers.note_generated(x.repo, before)
    assert leftovers.generated(x.repo) == {"out.log"}


def test_the_projects_checks_teach_what_is_build_output(
    x: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine.stepkit import checks
    from factory_engine.stepkit.kit import Kit

    body = "checks:\n  - command: mkdir -p gen && echo 1 > gen/a && echo 2 > gen/b\n"
    (x.repo / ".factory").mkdir(exist_ok=True)
    (x.repo / ".factory/factory.yaml").write_text(body)
    monkeypatch.setattr(checks, "_passed_before", lambda *a: None)
    kit = Kit(None, x.repo, RealShell())  # type: ignore[arg-type]
    assert checks._run_checks(kit, "main").ok
    assert leftovers.generated(x.repo) == {"gen/"}


def test_another_run_keeps_its_folders(tmp_path: Path, x: Run) -> None:
    other = Run(tmp_path, "x-M1")  # its name starts like a milestone's folder of `x`
    theirs = other.folder("M1")
    x.folder("M1"), x.folder("M2")
    x.clear(over=True)
    assert theirs.exists()
    assert sorted(p.name for p in (x.repo / ".worktrees").iterdir()) == ["x-M1-M1"]


def test_a_milestone_another_process_drives_is_left_alone(x: Run) -> None:
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        x.child("M1", "done", **{**repos.lease(), "pid": p.pid,
                                 "started": repos.process_start(p.pid)})  # fmt: skip
        wt = x.folder("M1")
        x.clear(over=True)
        assert wt.exists()
    finally:
        p.kill()
        p.wait()


def test_one_a_person_locked_stays(x: Run) -> None:
    wt = x.folder("M1")
    leftovers.unlock(x.repo, "x", wt)
    _git(x.repo, "worktree", "lock", "--reason", "mine", str(wt))
    x.clear(over=True)
    assert wt.exists()


def test_a_delete_that_was_cut_off_is_finished_at_the_next_start(
    x: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = x.folder("M1")
    x.folder("M2")

    def killed(folder: Path) -> None:
        (folder / "a.txt").unlink()
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(leftovers, "delete", killed)
        with pytest.raises(KeyboardInterrupt):
            x.clear()
    assert not wt.exists()  # nothing half deleted stands where the next run looks
    (half,) = (x.repo / ".worktrees").glob("x-M1.gone-*")
    end.hold_folders(x.repo, "x", None)
    assert not half.exists()
    assert native.ensure_worktree(x.env, "x", "M1", "main") == wt
    assert (wt / "a.txt").read_text() == "1"


def test_write_protected_folders_go_too(x: Run) -> None:
    wt = x.folder("M1")
    cache = wt / "node_modules/cache"
    cache.mkdir()
    (cache / "f").write_text("1")
    cache.chmod(0o500)
    x.clear(over=True)
    assert not wt.exists() and not list((x.repo / ".worktrees").iterdir())


def test_a_folder_git_forgot_goes_only_when_all_of_it_is_committed(x: Run) -> None:
    x.folder("M1")
    top = x.repo / ".worktrees"
    for name, files in {
        "x-M1-T1": {},
        "x-M1-T2": {"a.txt": "1"},
        "x-M1-T3": {"a.txt": "never committed"},
    }.items():
        (top / name / "web").mkdir(parents=True)
        for f, text in files.items():
            (top / name / f).write_text(text)
            (top / name / ".git").write_text(f"gitdir: {x.repo}/.git/worktrees/{name}\n")
    x.clear(over=True)
    assert [p.name for p in top.iterdir()] == ["x-M1-T3"]


def test_a_dead_task_folder_goes_once_its_milestone_merged(x: Run) -> None:
    x.folder("M1"), x.folder("M2", "running", merged=False)
    for name in ("x-M1-T1", "x-M2-T1"):
        (x.repo / ".worktrees" / name).mkdir()
        (x.repo / ".worktrees" / name / "a.txt").write_text("1")
    _git(x.repo, "branch", "-m", "milestone/x-M1", "renamed")
    x.clear()
    assert [p.name for p in sorted((x.repo / ".worktrees").glob("*T1"))] == ["x-M2-T1"]


def test_the_proof_stays_when_the_folder_goes(x: Run) -> None:
    wt = x.folder("M1")
    (x.repo / ".git/info/exclude").write_text(".factory/\n")
    (wt / ".factory/verify-evidence/one").mkdir(parents=True)
    (wt / ".factory/verify-evidence/one/shot.png").write_text("png")
    write_evidence(wt, "changes/x/evidence/M1/ux-report.md", "seen")
    x.clear(over=True)
    assert not wt.exists()
    assert (x.repo / ".factory/verify-evidence/x-M1/factory/one/shot.png").read_text() == "png"
    assert (x.repo / ".factory/verify-evidence/x-M1/x/M1/ux-report.md").read_text() == "seen"


def test_a_folder_another_live_run_works_from_stays(tmp_path: Path, x: Run) -> None:
    wt = x.folder("M1")
    Run(tmp_path, "y")
    (wt / ".factory/runs/y").mkdir(parents=True)
    (wt / ".factory/runs/.gitignore").write_text("*\n")
    x.clear(over=True)
    assert wt.exists()


def test_a_clone_of_its_own_beside_them_stays(x: Run) -> None:
    x.folder("M1")
    clone = x.repo / ".worktrees/x-M1-notes"
    _git(x.repo, "clone", "-q", str(x.repo), str(clone))
    x.clear(over=True)
    assert clone.exists()


def test_a_baseline_git_does_not_know_is_not_dropped(tmp_path: Path) -> None:
    g = gate_run.Gate.__new__(gate_run.Gate)
    g.top = g.root = tmp_path
    g.slug, g.ms = "x", {"id": "M1"}
    base = gate_run.baseline_path(g)
    base.mkdir(parents=True)
    (base / "note.txt").write_text("only here")
    gate_run.drop_baseline(g)
    assert (base / "note.txt").exists()


def test_a_file_saved_after_the_look_keeps_the_folder(x: Run) -> None:
    wt = x.folder("M1")
    todo = cleanup.plan(x.repo, "x", cleanup.list_runs(x.repo), over=True)
    assert [p for p, _ in todo.go] == [wt]
    (wt / "late.txt").write_text("just saved")
    assert not cleanup.remove(x.repo, "x", wt) and wt.exists()


def test_an_empty_remnant_of_a_running_milestone_does_not_stop_it(x: Run) -> None:
    x.folder("M1", "running", merged=False)
    task = x.repo / ".worktrees/x-M1-T1"
    (task / "web").mkdir(parents=True)
    cleanup.clear(x.repo, "x", idle=False)  # it may be in the making
    assert task.exists()
    end.hold_folders(x.repo, "x", None)
    assert not task.exists()


def test_a_folder_made_anew_without_its_state_gets_it_at_the_next_start(
    x: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = x.folder("M1")
    x.folder("M2")
    x.clear()
    with monkeypatch.context() as m:
        m.setattr(cleanup, "restore_state", lambda *a: None)  # stopped right before it
        native.ensure_worktree(x.env, "x", "M1", "main")
    assert not (wt / ".factory/state/M1.json").exists()
    native.ensure_worktree(x.env, "x", "M1", "main")
    assert json.loads((wt / ".factory/state/M1.json").read_text())["target"] == "abc"


def test_what_setup_left_does_not_keep_a_folder(x: Run) -> None:
    wt = x.folder("M1")
    state = {"target": "abc", "setup": {"milestone": ["?? made-by-setup.txt"]}}
    (wt / ".factory/state/M1.json").write_text(json.dumps(state))
    (wt / "made-by-setup.txt").write_text("1")
    x.clear(over=True)
    assert not wt.exists()


def test_the_folder_of_a_landed_milestone_goes_while_the_next_one_is_built(x: Run) -> None:
    seen: dict[str, list[str]] = {}

    def subflow(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen[key] = sorted(p.name for p in (x.repo / ".worktrees").iterdir())
        x.folder(key)
        rec = GitRefStore(x.repo, f"x/{key}").load()
        assert rec
        return rec

    root = GitRefStore(x.repo, "x").load()
    assert root
    ms = root.plan["milestones"]
    x.env.plan = {"milestones": ms, "change": {"slug": "x"}, "shipping": {"base": "main"}}
    x.env.subflow = subflow
    res = native.run_flow(call("run_flow", flow="milestone"), x.env)
    assert res.outcome == "done", res.log
    assert seen["M3"] == ["x-M2", "x-M3"]


# ---- temp folders ----


def test_the_temp_folders_of_a_process_and_its_steps_go_when_it_ends(tmp_path: Path) -> None:
    step = "import tempfile; from factory_engine.stepkit import entry; "
    step += "\ntry: entry.main('x', 'x')\nexcept Exception: print(tempfile.mkdtemp())"
    code = (
        "import subprocess, sys, tempfile; from pathlib import Path\n"
        "from factory_engine import cleanup\n"
        "cleanup.own_temp(Path('.'), 'x'); cleanup.own_temp(Path('.'), 'x')\n"
        "print(tempfile.mkdtemp(), flush=True)\n"
        f"subprocess.run([sys.executable, '-c', {step!r}], stdin=subprocess.DEVNULL)"
    )
    env = {**os.environ, "TMPDIR": str(tmp_path), "FACTORY_TEMP": ""}
    said = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    made = [Path(p) for p in said.stdout.split()]
    assert len(made) == 2 and len({p.parent for p in made}) == 1, said
    assert made[0].parent.parent == tmp_path and not list(tmp_path.iterdir())


def test_the_temp_folders_of_a_killed_process_go_at_the_next_start(
    x: Run, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    place = tmp_path / "t"
    place.mkdir()
    monkeypatch.setattr(cleanup, "_temp_places", lambda: {place})
    dead = subprocess.Popen([sys.executable, "-c", ""])
    lease = {**repos.lease(), "pid": dead.pid}
    dead.wait()
    for name, run, held in (
        ("fac-dead", "x", lease), ("fac-live", "x", repos.lease()), ("fac-other", "y", lease)
    ):  # fmt: skip
        (place / name).mkdir()
        owner = {"run": run, "repo": str(x.repo), "lease": held}
        (place / name / cleanup.OWNER).write_text(json.dumps(owner))
    wt = place / "fac-dead/factory-checks-abcdefgh"
    _git(x.repo, "worktree", "add", "-q", "--detach", str(wt), "main")
    x.clear()
    assert sorted(p.name for p in place.iterdir()) == ["fac-live", "fac-other"]
    assert "factory-checks" not in _git(x.repo, "worktree", "list")


def test_unmarked_temp_folders_count_as_left_only_when_old_and_the_engines(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cleanup, "_temp_places", lambda: {tmp_path})
    old = time.time() - 2 * cleanup.STALE
    for name in ("factory-scrub.abcd1234", "factory-checks-abcd1234", "factory-notes", "fac-new_4567"):
        (tmp_path / name).mkdir()
        if name != "fac-new_4567":
            os.utime(tmp_path / name, (old, old))
    monkeypatch.setattr(
        leftovers, "working_folders", lambda: [tmp_path / "factory-checks-abcd1234/web"]
    )
    assert [p.name for p in cleanup.dead_temp()] == ["factory-scrub.abcd1234"]
    monkeypatch.setattr(leftovers, "working_folders", list)  # it cannot be told who works where
    assert cleanup.dead_temp() == []


# ---- `factory clean` ----


def test_clean_lists_sizes_first_and_removes_only_with_apply(
    tmp_path: Path, x: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    wt, dirty = x.folder("M1"), x.folder("M2")
    (dirty / "idea.txt").write_text("only here")
    live = Run(tmp_path, "y").folder("M1")
    GitRefStore(x.repo, "x").update(lambda r: setattr(r, "status", "done"))
    assert cli.main(["clean", "--repo", str(x.repo)]) == 0
    said = capsys.readouterr().out
    assert f"KB  {wt}" in said and "Nothing was removed" in said
    assert f"stays  {dirty}: not committed: idea.txt" in said and str(live) not in said
    assert wt.exists()
    assert cli.main(["clean", "--repo", str(x.repo), "--apply"]) == 0
    assert not wt.exists() and dirty.exists() and live.exists()
