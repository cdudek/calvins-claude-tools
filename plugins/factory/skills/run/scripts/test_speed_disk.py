"""1.9.0: the machine-wide heavy lock, narrow hand-back tests, cloned dependencies, the wider clean sweep."""
import fcntl
import json
import os
import shutil
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import pytest

import test_task_step as T
from test_task_step import SLUG, TS, add_wt, build, gated, git, milestone_repo, nearby_finish, ok, plan_with_tests, report, step, two_ms_plan, wt_repo


# ---- 1. heavy lock ----

def spawn(tmp_path, name, cmd, heavy, **kw):
    jd = tmp_path / "jobs" / name
    TS.launch_job(jd, cmd, jd.parent, heavy, **kw)
    return jd


def wait_for(pred, secs=15):
    end = time.time() + secs
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def lock(tmp_path, monkeypatch):
    path = tmp_path / "cache" / "heavy.lock"
    monkeypatch.setattr(TS, "HEAVY_LOCK", path)
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(path))  # the detached runner is a new process
    return path


def test_a_heavy_job_queues_behind_the_holder_and_never_times_out_while_waiting(tmp_path, lock):
    a = spawn(tmp_path, "a", "touch a-started; while [ ! -e release ]; do sleep 0.05; done", {"repo": "/r1", "suite": "unit candidate"})
    assert wait_for(lambda: (tmp_path / "jobs" / "a-started").exists())
    b = spawn(tmp_path, "b", "touch b-started", {"repo": "/r2", "suite": "e2e candidate"})
    assert wait_for(lambda: TS.job_state(b)[0] == "queued")
    assert TS.job_state(a)[0] == "running" and "unit candidate in /r1" in TS.heavy_holder()
    assert "unit candidate in /r1" in json.loads((b / "queued").read_text())["behind"]
    assert not (tmp_path / "jobs" / "b-started").exists()
    (tmp_path / "jobs" / "release").write_text("")
    assert wait_for(lambda: TS.job_state(b)[0] == "done")
    assert json.loads((b / "result.json").read_text()) == {"rc": 0, "timedOut": False}
    assert (tmp_path / "jobs" / "b-started").exists() and TS.job_state(a)[0] == "done"
    assert wait_for(lambda: TS.heavy_holder() == "another run")  # the holder file goes with the run


def test_a_job_without_the_heavy_flag_ignores_the_lock(tmp_path, lock):
    jd = spawn(tmp_path, "plain", "true", None)
    assert wait_for(lambda: TS.job_state(jd)[0] == "done") and not lock.exists()


def test_the_timeout_starts_after_the_slot_is_taken(tmp_path, lock, monkeypatch):
    monkeypatch.setattr(TS, "TEST_TIMEOUT", 1)
    a = spawn(tmp_path, "a", "touch a-started; sleep 1.5", {"repo": "r", "suite": "s"})
    assert wait_for(lambda: (tmp_path / "jobs" / "a-started").exists())
    b = spawn(tmp_path, "b", "true", {"repo": "r", "suite": "t"})  # waits longer than its own 1 s limit
    assert wait_for(lambda: TS.job_state(b)[0] == "done")
    assert json.loads((b / "result.json").read_text())["timedOut"] is False
    assert json.loads((a / "result.json").read_text())["timedOut"] is True


def test_admission_pauses_on_critical_memory_pressure_with_a_stated_reason_and_resumes_after_calm(tmp_path, lock, monkeypatch):
    level = tmp_path / "pressure"
    level.write_text("critical")
    monkeypatch.setenv("FACTORY_PRESSURE_FILE", str(level))
    monkeypatch.setenv("FACTORY_PRESSURE_POLL", "0.05")
    a = spawn(tmp_path, "a", "touch a-started", {"repo": "r", "suite": "a candidate"})
    assert wait_for(lambda: TS.job_state(a)[0] == "queued" and (a / "queued").exists() and "reason" in (a / "queued").read_text())
    assert json.loads((a / "queued").read_text())["reason"] == "memory pressure is critical" and not (tmp_path / "jobs" / "a-started").exists()
    level.write_text("normal")
    assert wait_for(lambda: TS.job_state(a)[0] == "done")


def test_a_queued_job_returns_pending_at_once_and_counts_as_running(tmp_path, lock, monkeypatch):
    repo, sha = milestone_repo(tmp_path / "r", plan_with_tests(suites=[{"name": "unit", "cmd": "true"}]))
    monkeypatch.chdir(repo)
    spawn(tmp_path, "a", "touch a-started; while [ ! -e release ]; do sleep 0.05; done", {"repo": "/r1", "suite": "other candidate"})
    assert wait_for(lambda: (tmp_path / "jobs" / "a-started").exists())
    c = TS.Ctx(T.P, "M1", sha)
    t0 = time.time()
    assert TS.checkpoint(c, "unit", "true", "candidate", repo, wait=True, launch=True, heavy=True) is None
    for _ in range(100):
        if TS.queue_note(c, "unit"):
            break
        time.sleep(0.05)
    assert time.time() - t0 < 20 and "queued behind other candidate in /r1" in TS.queue_note(c, "unit")
    assert TS.queue_note(c, "nope") == "" and TS.jobs_running(c)
    assert "heavy=other candidate in /r1" in step(repo, "status", T.P, "M1", "--approved", sha)[1]
    (tmp_path / "jobs" / "release").write_text("")


def test_two_callers_never_launch_the_same_run_twice(tmp_path):
    jd = tmp_path / "jobs" / "k"
    jd.parent.mkdir()
    claim = open(jd.with_name("k.claim"), "a+")
    fcntl.flock(claim, fcntl.LOCK_EX)  # another caller is launching
    assert TS.launch_job(jd, "true", jd.parent) is False and not (jd / "job.json").exists()
    claim.close()  # a launcher that died: its claim goes with it
    assert TS.launch_job(jd, "true", jd.parent) is True
    assert wait_for(lambda: TS.job_state(jd)[0] == "done")


def test_liveness_is_the_worker_lock_not_a_pid_and_a_crashed_runs_suite_is_killed_before_the_relaunch(tmp_path):
    jd = tmp_path / "jobs" / "c"
    jd.mkdir(parents=True)
    (jd / "job.json").write_text("{}")
    (jd / "pid").write_text(str(os.getpid()))  # a live pid proves nothing
    live = open(jd / "live", "a+")
    assert TS.job_state(jd)[0] == "lost"  # nobody holds the live lock
    fcntl.flock(live, fcntl.LOCK_EX)
    assert TS.job_state(jd)[0] == "running" and TS.launch_job(jd, "true", jd.parent) is False  # the worker lives: nobody relaunches
    (jd / "queued").write_text("{}")
    assert TS.job_state(jd)[0] == "queued"
    live.close()
    orphan = subprocess.Popen(["sleep", "60"], start_new_session=True)
    (jd / "pgid").write_text(str(orphan.pid))
    (jd / "queued").unlink()
    assert TS.job_state(jd)[0] == "lost" and TS.launch_job(jd, "true", jd.parent) is True
    assert orphan.wait(timeout=10) != 0  # killed by the reap
    assert wait_for(lambda: TS.job_state(jd)[0] == "done")


def test_a_run_for_other_code_is_stale_and_never_certifies(tmp_path, lock):
    jd = spawn(tmp_path, "s", "touch ran", None, sha="0" * 40)  # the checkout is not at that code
    assert wait_for(lambda: TS.job_state(jd)[0] == "done")
    assert json.loads((jd / "result.json").read_text())["stale"] is True and not (tmp_path / "jobs" / "ran").exists()


def test_checkpoint_drops_a_stale_result_without_recording_it(tmp_path, lock, monkeypatch):
    repo, sha = milestone_repo(tmp_path / "r", plan_with_tests(suites=[{"name": "unit", "cmd": "true"}]))
    monkeypatch.chdir(repo)
    c = TS.Ctx(T.P, "M1", sha)
    monkeypatch.setattr(TS, "START", time.time())  # the call's clock: a suite that has run for long must still leave this call its wait
    move = "git -c user.email=t@t -c user.name=t commit -q --allow-empty -m moved"  # HEAD moves while the run is going
    assert TS.checkpoint(c, "moving", move, "candidate", repo, wait=True, launch=True) is None
    assert not [r for r in c.recs(fresh=True) if r["t"] == "checkpoint" and r["suite"] == "moving"]
    assert not [d for d in TS.jobs_dir(c).iterdir() if d.is_dir()]  # the job dir is gone: the next call starts it again


def test_a_live_run_is_never_relaunched(tmp_path, lock):
    jd = spawn(tmp_path, "live", "while [ ! -e release ]; do sleep 0.05; done", None)
    assert wait_for(lambda: TS.job_state(jd)[0] == "running")
    assert TS.launch_job(jd, "true", tmp_path, None) is False
    (tmp_path / "jobs" / "release").write_text("")
    assert wait_for(lambda: TS.job_state(jd)[0] == "done") and not (jd / "result.json.tmp").exists()


def test_every_job_and_step_leaves_a_timing_line_under_the_main_checkout_outside_the_ledger(tmp_path, lock):
    jd = spawn(tmp_path, "t", "true", {"repo": "r", "suite": "unit candidate"}, timing={"dir": str(tmp_path / "state"), "change": "c", "M": "M1", "task": "T1", "digest": "abc", "name": "unit"})
    assert wait_for(lambda: TS.job_state(jd)[0] == "done")
    assert wait_for(lambda: (tmp_path / "state" / "timings.jsonl").exists())
    rec = json.loads((tmp_path / "state" / "timings.jsonl").read_text().splitlines()[0])
    assert rec["kind"] == "job" and rec["suite"] == "unit candidate" and rec["enqueue"] <= rec["start"] <= rec["end"] and rec["heavy"] is True
    assert (rec["change"], rec["M"], rec["task"], rec["digest"]) == ("c", "M1", "T1", "abc")
    repo, sha = milestone_repo(tmp_path / "r")
    wt = add_wt(repo, "side", "side")  # a disposable worktree: the line still lands in the main checkout
    ok(repo, sha, "target")
    lines = [json.loads(x) for x in (repo / ".factory" / "state" / "timings.jsonl").read_text().splitlines()]
    assert lines[-1]["kind"] == "step" and lines[-1]["cmd"] == "target" and lines[-1]["M"] == "M1" and lines[-1]["change"] == SLUG and lines[-1]["start"] <= lines[-1]["end"]
    assert not (wt / ".factory" / "state" / "timings.jsonl").exists() and git(repo, "status", "--porcelain") == ""


def test_the_heavy_command_is_no_longer_needed(tmp_path):
    assert TS.suite_cmd({"name": "e2e", "cmd": "npm run e2e", "lock": True}) == "npm run e2e"


# ---- 3. narrow hand-back tests ----

def test_the_tasks_own_tests_win_over_the_related_command(tmp_path):
    code, out = nearby_finish(tmp_path, "src/pkg/mod.py", {"tests/test_mod.py": "x\n"}, unit="true {tests}", related="exit 1")
    assert code == 0 and "FINISH tests OK 1 commands (nearby tests)" in out, out


def test_without_a_file_runner_related_keeps_the_changed_sources_and_never_gets_test_paths(tmp_path):
    code, out = nearby_finish(tmp_path, "src/pkg/mod.py", {"tests/test_mod.py": "x\n", "tests/test_other.py": "x\n"}, unit=None,
                              related="test \"{files}\" = src/pkg/mod.py")
    assert code == 0 and "FINISH tests OK 1 commands (related)" in out, out


def test_related_is_the_fallback_only_for_the_sources_with_no_test(tmp_path):
    plan = plan_with_tests(unit="test \"{tests}\" = tests/test_mod.py", related="test \"{files}\" = src/pkg/lone.py")
    plan["milestones"][0]["tasks"][0]["files"] = ["src/pkg/mod.py", "src/pkg/lone.py"]
    repo, sha = milestone_repo(tmp_path, plan, {"tests/test_mod.py": "x\n"})
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/pkg/mod.py")
    build(wt, "src/pkg/lone.py")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "FINISH tests OK 2 commands (nearby tests + related)" in out, out


# ---- 5. cloned dependencies ----

def deps_repo(tmp_path, lock_in_worktree="same\n", installed="1.0.0"):
    root = tmp_path / "main"
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "index.js").write_text("x\n")
    lock = json.dumps({"lockfileVersion": 3, "packages": {"": {}, "node_modules/pkg": {"version": "1.0.0"}, "node_modules/opt": {"version": "2.0.0", "optional": True}}})
    (root / "package-lock.json").write_text(lock)
    (root / "node_modules" / ".package-lock.json").write_text(json.dumps({"packages": {"node_modules/pkg": {"version": installed}}}))
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "package-lock.json").write_text(lock if lock_in_worktree == "same\n" else lock_in_worktree)
    return SimpleNamespace(root=root, plan={"cloneDeps": True}), wt


def _can_clone(tmp_path):
    """True when this filesystem supports copy-on-write clones (APFS, btrfs, xfs); ext4 CI runners do not, and clone_deps then falls back by design."""
    (tmp_path / "probe").write_text("p")
    cp = ["cp", "-c"] if os.uname().sysname == "Darwin" else ["cp", "--reflink=always"]
    return subprocess.run([*cp, str(tmp_path / "probe"), str(tmp_path / "probe2")], capture_output=True).returncode == 0


def test_clone_deps_copies_node_modules_when_the_install_matches_the_identical_lockfile(tmp_path):
    if not _can_clone(tmp_path):
        pytest.skip("no copy-on-write clones on this filesystem")
    c, wt = deps_repo(tmp_path)
    assert TS.clone_deps(c, wt) == ["node_modules"]
    assert (wt / "node_modules" / "pkg" / "index.js").read_text() == "x\n" and not list(wt.glob(".node_modules.cloning-*"))


def test_clone_deps_falls_back_for_every_unverified_source(tmp_path):
    c, wt = deps_repo(tmp_path / "a", lock_in_worktree="other\n")  # the lockfile differs
    assert TS.clone_deps(c, wt) == [] and not (wt / "node_modules").exists()
    c, wt = deps_repo(tmp_path / "b", installed="0.9.0")  # the lockfile pins what the installed tree does not hold (HeyDiff: vitest 5.1.0 vs 4.1.12)
    assert TS.clone_deps(c, wt) == [] and not (wt / "node_modules").exists()
    c, wt = deps_repo(tmp_path / "c")
    shutil.rmtree(c.root / "node_modules")
    assert TS.clone_deps(c, wt) == []  # the main checkout has no deps
    c, wt = deps_repo(tmp_path / "d")
    real = tmp_path / "d" / "real"
    (c.root / "node_modules").rename(real)
    (c.root / "node_modules").symlink_to(real)
    assert TS.clone_deps(c, wt) == []  # a symlinked source is never cloned
    c, wt = deps_repo(tmp_path / "e")
    assert TS.clone_deps(SimpleNamespace(root=wt, plan={"cloneDeps": True}), wt) == []  # the main checkout itself
    c, wt = deps_repo(tmp_path / "f")
    (c.root / "package-lock.json").unlink()
    (wt / "package-lock.json").unlink()
    assert TS.clone_deps(c, wt) == []  # no lockfile, nothing to verify against


def test_clone_deps_is_opt_in_and_never_trusts_a_lock_without_a_packages_map(tmp_path):
    c, wt = deps_repo(tmp_path / "a")
    c.plan = {}
    assert TS.clone_deps(c, wt) == [] and not (wt / "node_modules").exists()  # no `cloneDeps: true`: today's behaviour
    for n, lock in (("b", {"lockfileVersion": 1, "dependencies": {}}), ("c", {"lockfileVersion": 3, "packages": {}})):
        c, wt = deps_repo(tmp_path / n)
        for base in (c.root, wt):
            (base / "package-lock.json").write_text(json.dumps(lock))
        assert TS.clone_deps(c, wt) == []  # a v1 lock, or an empty map, must not match vacuously


def test_a_failed_clone_leaves_no_partial_output(tmp_path, monkeypatch):
    c, wt = deps_repo(tmp_path)

    def fake(cmd, **kw):
        Path(cmd[-1]).mkdir()  # a half-written copy
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(TS.subprocess, "run", fake)
    assert TS.clone_deps(c, wt) == []
    assert not (wt / "node_modules").exists() and not list(wt.glob(".node_modules.cloning-*"))


def deps_start(tmp_path, clone):
    plan = json.loads(json.dumps(T.PLAN))
    plan["setup"] = 'touch .setup-ran; echo "$FACTORY_DEPS_CLONED" > .deps-cloned'
    if clone:
        plan["cloneDeps"] = True
    lock = json.dumps({"lockfileVersion": 3, "packages": {"node_modules/dep": {"version": "1.0.0"}}})
    repo, sha = milestone_repo(tmp_path, plan, {"package-lock.json": lock})
    (repo / ".git/info/exclude").write_text(".worktrees/\n.setup-ran\n.deps-cloned\nnode_modules/\n")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "dep.js").write_text("d\n")
    (repo / "node_modules" / ".package-lock.json").write_text(json.dumps({"packages": {"node_modules/dep": {"version": "1.0.0"}}}))
    ok(repo, sha, "target")
    assert ok(repo, sha, "start", "T1")[0] == 0
    return repo / ".worktrees" / f"{SLUG}-M1-T1"


def test_start_clones_the_dependencies_when_the_plan_opts_in_and_still_runs_the_plan_setup(tmp_path):
    if not _can_clone(tmp_path):
        pytest.skip("no copy-on-write clones on this filesystem")
    wt = deps_start(tmp_path, True)
    assert (wt / "node_modules" / "dep.js").read_text() == "d\n" and (wt / ".setup-ran").exists()
    assert (wt / ".deps-cloned").read_text().strip() == "node_modules"


def test_start_without_the_opt_in_is_exactly_today(tmp_path):
    wt = deps_start(tmp_path, False)
    assert not (wt / "node_modules").exists() and (wt / ".setup-ran").exists() and (wt / ".deps-cloned").read_text().strip() == ""


def test_start_runs_the_plan_setup_when_there_is_nothing_to_clone(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    assert (repo / ".worktrees" / f"{SLUG}-M1-T1" / ".setup-ran").exists()


# ---- 6. cleanup ----

def test_an_integrated_milestone_worktree_goes_without_waiting_for_the_next_milestone(tmp_path):
    repo = wt_repo(tmp_path)
    m1 = add_wt(repo, f"milestone/{SLUG}-M1", "ms1")
    git(repo, "update-ref", f"refs/factory/{SLUG}/integration", f"milestone/{SLUG}-M1")
    code, out = step(repo, "clean", SLUG)
    assert m1.exists() and "the next milestone is not cut yet" in out  # contained, but `integrate` never recorded it
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": git(repo, "rev-parse", f"milestone/{SLUG}-M1")})
    code, out = step(repo, "clean", SLUG)
    assert not m1.exists() and "removed 1" in out
    assert git(repo, "branch", "--list", f"milestone/{SLUG}-M1")


def test_a_plan_revision_worktree_goes_once_a_newer_decided_revision_contains_it(tmp_path):
    repo = wt_repo(tmp_path)
    rev1 = add_wt(repo, f"plan/{SLUG}-rev1", "plan1")
    build(rev1, "plan.md")  # its own commit: no other branch holds it
    rev2 = add_wt(repo, f"plan/{SLUG}-rev2", "plan2", f"plan/{SLUG}-rev1")
    build(rev2, "plan2.md")
    code, out = step(repo, "clean", SLUG)
    assert rev1.exists() and rev2.exists()
    TS.ledger.add(repo, SLUG, {"t": "decide", "id": "d1", "M": "M1", "what": "w", "why": "y", "revisionSha": git(rev2, "rev-parse", "HEAD")})
    code, out = step(repo, "clean", SLUG)
    assert not rev1.exists() and rev2.exists() and "removed 1" in out


def test_clean_matches_exact_factory_names_never_a_prefix(tmp_path):
    repo = wt_repo(tmp_path)
    other_plan = add_wt(repo, f"plan/{SLUG}more-rev1", "p-other")
    other_task = add_wt(repo, f"{SLUG}-more-M1-T1", "t-other")
    mine = add_wt(repo, f"plan/{SLUG}-rev1", "p-mine")
    code, out = step(repo, "clean", SLUG)
    assert other_plan.exists() and other_task.exists() and not mine.exists()


def test_clean_keeps_a_worktree_a_running_job_or_another_sessions_lease_uses(tmp_path):
    repo = wt_repo(tmp_path)
    busy = add_wt(repo, f"{SLUG}-M1-T1", "busy")
    leased = add_wt(repo, f"milestone/{SLUG}-M2", "ms2")
    git(repo, "update-ref", f"refs/factory/{SLUG}/integration", f"milestone/{SLUG}-M2")
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M2", "sha": git(repo, "rev-parse", f"milestone/{SLUG}-M2")})
    TS.ledger.add(repo, SLUG, {"t": "lease", "M": "M2", "session": "someone-else", "until": int(time.time()) + 900})
    job = repo / ".factory" / "state" / "jobs" / "j"
    job.mkdir(parents=True)
    (job / "job.json").write_text(json.dumps({"cmd": "x", "cwd": str(busy)}))
    live = open(job / "live", "a+")
    fcntl.flock(live, fcntl.LOCK_EX)  # a worker holds it
    code, out = step(repo, "clean", SLUG)
    assert busy.exists() and "a running job uses it" in out
    assert leased.exists() and "leased by another live session" in out
    live.close()  # the worker died
    TS.ledger.add(repo, SLUG, {"t": "lease", "M": "M2", "session": "someone-else", "until": 0})
    code, out = step(repo, "clean", SLUG)
    assert not busy.exists() and not leased.exists()


def test_clean_only_removes_milestone_and_plan_worktrees_directly_under_dot_worktrees_and_never_forces_them(tmp_path):
    repo = wt_repo(tmp_path)
    nested = add_wt(repo, f"plan/{SLUG}-rev1", "nested/p1")
    code, out = step(repo, "clean", SLUG)
    assert nested.exists() and "not directly under .worktrees" in out
    flat = add_wt(repo, f"plan/{SLUG}-rev2", "p2")
    (flat / "notes.txt").write_text("mine\n")  # untracked: git refuses without --force, so it stays
    code, out = step(repo, "clean", SLUG)
    assert flat.exists() and "kept" in out


def test_finish_sweeps_quietly_and_leaves_task_worktrees_alone(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    ok(repo, sha, "start", "T2")  # a builder may be working here: no commit past the milestone head
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    plan_rev = add_wt(repo, f"plan/{SLUG}-rev1", "p1")  # merged work: removable
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and out.count("CLEAN") == 1 and "CLEAN removed 1" in out and not plan_rev.exists(), out
    assert (repo / ".worktrees" / f"{SLUG}-M1-T2").exists()
    code, out = ok(repo, sha, "finish", "T2")
    assert "CLEAN" not in out  # nothing to remove: no line


def test_integrate_sweeps_quietly(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan(integration="integration/x", continueOnOpen=True))
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    gated(repo)
    add_wt(repo, f"plan/{SLUG}-rev1", "p1")
    code, out = ok(repo, sha, "integrate")
    assert code == 0 and "INTEGRATE OK" in out and "CLEAN removed 1" in out, out


# ---- 11. the file runner derived from `related` ----

HEYDIFF = "npx vitest related --run --passWithNoTests --exclude 'test/server/db/smoke.test.ts' --exclude 'test/tooling/new-module.test.ts' {files}"


def test_the_file_runner_is_derived_from_the_related_command():
    assert TS.derive_unit(HEYDIFF) == "npx vitest run --passWithNoTests --exclude 'test/server/db/smoke.test.ts' --exclude 'test/tooling/new-module.test.ts' {tests}"
    assert TS.derive_unit("npx vitest related --passWithNoTests {files}") == "npx vitest run --passWithNoTests {tests}"
    assert TS.derive_unit("npx jest --passWithNoTests --findRelatedTests {files}") == "npx jest --passWithNoTests {tests}"
    assert TS.derive_unit("pnpm exec vitest related --run {files}") == "pnpm exec vitest run {tests}"
    for none in ("pytest {files}", "npx vitest related {files} --reporter dot", "true", None):
        assert TS.derive_unit(none) is None


def test_a_related_only_plan_narrows_through_the_derived_runner(tmp_path):
    plan = plan_with_tests(related="echo derived related {files}")  # not a vitest/jest string: no derivation, today's behaviour
    plan["milestones"][0]["tasks"][0]["files"] = ["src/pkg/mod.py"]
    repo, sha = milestone_repo(tmp_path, plan, {"tests/test_mod.py": "x\n"})
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/pkg/mod.py")
    assert "(related)" in ok(repo, sha, "finish", "T1")[1]


def test_the_derived_runner_runs_the_nearby_tests_and_related_the_bare_sources(tmp_path, monkeypatch):
    # a stand-in `vitest` on PATH records what it was asked to run
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "npx").write_text('#!/bin/sh\necho "$@" >> "$FACTORY_NPX_LOG"\n')
    (bin_ / "npx").chmod(0o755)
    log = tmp_path / "npx.log"
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("FACTORY_NPX_LOG", str(log))
    plan = plan_with_tests(related="npx vitest related --run --passWithNoTests {files}")
    plan["milestones"][0]["tasks"][0]["files"] = ["src/mod.ts", "src/lone.ts"]
    repo, sha = milestone_repo(tmp_path / "r", plan, {"test/mod.test.ts": "x\n"})
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/mod.ts")
    build(wt, "src/lone.ts")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "(nearby tests + related)" in out, out
    assert log.read_text().splitlines() == ["vitest run --passWithNoTests test/mod.test.ts", "vitest related --run --passWithNoTests src/lone.ts"]
