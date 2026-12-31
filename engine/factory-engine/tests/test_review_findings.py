"""One test per finding of the 2.25.11 review (lease, sweep and gate corners)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli, cli_owner, leftovers, portset, repos
from factory_engine.record import RunRecord
from factory_engine.runs import resume_command
from factory_engine.stepkit import publish, receipts
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.native import same_refusal
from factory_engine.store import GitRefStore
from factory_engine.tasks import TEST_EDIT_REQUEST
from tests.conftest import gate_row
from tests.test_child_lease import stub_sleep
from tests.test_met_milestone import NoPr, released
from tests.test_publish import real_kit
from tests.test_stepkit import doc
from tests.test_tasks import SLUG, World, git

SLEEP = "import time; time.sleep(3600)"  # `procs` ends it


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


@pytest.fixture
def procs() -> Iterator[list[subprocess.Popen[bytes]]]:
    out: list[subprocess.Popen[bytes]] = []
    yield out
    for p in out:
        p.kill()
        p.wait()


def sleeper(procs: list, cwd: Path, *args: str, env: dict | None = None) -> subprocess.Popen[bytes]:
    p = subprocess.Popen([sys.executable, "-c", SLEEP, *args], cwd=cwd, start_new_session=True,
                         stdin=subprocess.DEVNULL, env=env)  # fmt: skip
    procs.append(p)
    time.sleep(0.3)
    return p


def rec(repo: Path, run_id: str, lease: dict[str, Any] | None = None, **kw: Any) -> GitRefStore:
    store = GitRefStore(repo, run_id)
    fields = {"run_id": run_id, "flow": "change", "status": "running", "current": "build", **kw}
    store.init(RunRecord(lease=lease or {}, **fields))
    return store


def old_log(repo: Path, run_id: str) -> None:
    """The run's log was last written a day ago."""
    log = repo / ".factory" / "runs" / run_id / "events.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("{}\n")
    os.utime(log, (time.time() - 86400,) * 2)


def end(repo: Path, run_id: str) -> None:
    assert cli.main(["end", run_id, "--reason", "dropped", "--repo", str(repo)]) == 0
    time.sleep(0.3)


# -- 4: ending a run never reaches into a run named like it
def test_end_leaves_runs_named_like_its_release_or_milestone(repo: Path, procs: list) -> None:
    rec(repo, "x")
    rec(repo, "x/M1")
    rec(repo, "x-M1-notes")
    ps = []
    engine = {**os.environ, leftovers.MARK: "1"}
    for name in ("x-release-notes-M1", "x-M1-notes-M1"):
        wt = repo / ".worktrees" / name
        wt.mkdir(parents=True)
        ps.append(sleeper(procs, wt, env=engine))
    end(repo, "x")
    assert [p.poll() for p in ps] == [None, None]


# -- 5: a lease with no start time is judged by the log, and the command must name this run
def test_end_spares_a_reused_pid_that_only_mentions_the_factory(repo: Path, procs: list) -> None:
    p = sleeper(procs, repo, "/src/factory-engine/notes.md")
    old_log(repo, "x")
    rec(repo, "x", {"pid": p.pid, "host": "h", "machine": repos.machine()})
    end(repo, "x")
    assert p.poll() is None


@pytest.mark.parametrize(
    ("args", "killed"),
    [
        (["-m", "factory_engine.cli", "resume", "x"], True),
        (["/usr/local/bin/factory", "go", "changes/x/plan.md"], True),
        (["-m", "factory_engine.cli", "resume", "y"], False),
        (["/src/factory-engine/x"], False),
    ],
)
def test_end_signals_an_old_lease_only_for_this_runs_engine(
    repo: Path, procs: list, args: list[str], killed: bool
) -> None:
    p = sleeper(procs, repo, *args)
    rec(repo, "x", {"pid": p.pid, "host": "h", "machine": repos.machine()})
    end(repo, "x")
    assert (p.poll() is not None) == killed


# -- 6: a resume replaces a dead engine's lease, it never merges into it
def test_resume_drops_the_dead_engines_start_time(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec(repo, "x", {"pid": 999999, "host": "h", "machine": repos.machine(), "started": 1000.0})
    monkeypatch.setattr(repos, "process_start", lambda pid: None)  # no `ps`
    seen: list[dict[str, Any]] = []

    def resumed(*_: Any) -> int:
        seen.append(dict(GitRefStore(repo, "x").load().lease))  # type: ignore[union-attr]
        return 0

    monkeypatch.setattr(cli_owner, "_resume_run", resumed)
    assert cli.main(["resume", "x", "--repo", str(repo)]) == 0
    assert seen and seen[0]["pid"] == os.getpid() and "started" not in seen[0]


# -- 7: every reader of a lease judges an old one by the run's log
class Waited(Exception):
    pass


def test_claim_child_takes_an_old_lease_whose_pid_was_reused(
    repo: Path, procs: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = sleeper(procs, repo)
    old_log(repo, "x/M1")
    store = rec(repo, "x/M1", {"pid": p.pid, "host": "h", "machine": repos.machine()})

    def nap(_: float) -> None:
        raise Waited

    stub_sleep(monkeypatch, nap)
    portset.claim_child(store, repo)
    assert store.load().lease["pid"] == os.getpid()  # type: ignore[union-attr]


# -- 3: a dropped run's PRs never merge themselves later
def fake_gh(tmp: Path, monkeypatch: pytest.MonkeyPatch, repo: Path, refuse: bool) -> Path:
    """A `gh` with one armed PR from the run's milestone branch and one from a look-alike."""
    log, bin_ = tmp / "gh.log", tmp / "bin"
    bin_.mkdir()
    merge = 'echo "GraphQL: not allowed" >&2; exit 1' if refuse else "exit 0"
    (bin_ / "gh").write_text(f"""#!/bin/sh
echo "$*" >> {log}
case "$1 $2" in
  "pr list") case "$4" in milestone/x-M1) echo '[{{"number":7}}]';; *) echo '[]';; esac;;
  "pr view") echo '{{"autoMergeRequest":{{"enabledAt":"now"}}}}';;
  "pr merge") git -C {repo} cat-file blob refs/factory/x/run:run.json >> {log}; {merge};;
esac
""")
    (bin_ / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    return log


@pytest.mark.parametrize("refuse", [False, True])
def test_end_disarms_the_runs_open_prs(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], refuse: bool,
) -> None:  # fmt: skip
    log = fake_gh(tmp_path_factory.mktemp("gh"), monkeypatch, repo, refuse)
    plan = {"change": {"slug": "x"}, "shipping": {"base": "main"}, "milestones": [{"id": "M1"}]}
    rec(repo, "x", plan=plan)
    code = cli.main(["end", "x", "--reason", "dropped", "--repo", str(repo)])
    said = log.read_text()
    assert "pr merge 7 --disable-auto" in said and "release/x" in said
    # ended before GitHub is asked: nothing resumes the run while it answers
    assert '"ended": "dropped"' in said.split("pr merge 7")[1]
    err = capsys.readouterr().err
    assert (code, "PR 7" in err and "not allowed" in err) == ((1, True) if refuse else (0, False))


# -- 9: a tracked file setup edits does not keep the task's worktree for ever
def test_a_worktree_whose_setup_edits_a_tracked_file_is_removed(tmp_path: Path) -> None:
    w = World(tmp_path, setup="echo x >> AGENTS.md")
    assert w.t.target().ok
    wt = w.t.start("T1").path
    assert wt
    (wt / "src/a.ts").write_text("mine\n")
    git(wt, "add", "src/a.ts")
    git(wt, "commit", "-qm", "work")
    out = w.t.finish("T1")
    assert out.ok, out.text
    assert not wt.exists()


# -- 10: an untracked nested repository keeps the worktree
def test_a_nested_repository_keeps_the_worktree(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.ts": "mine\n"})
    git(wt, "init", "-q", "sub")
    (wt / "sub/w.txt").write_text("work\n")
    git(wt / "sub", "add", "-A")
    git(wt / "sub", "commit", "-qm", "w")
    (wt / "notes.txt").write_text("kept in place\n")
    assert not w.t.remove("T1", wt)
    assert (wt / "sub/w.txt").read_text() == "work\n" and (wt / "notes.txt").exists()


# -- 13: an approval with no delta.md is judged on the issue: a misquote is retried, not parked
def test_a_misquote_without_a_delta_is_an_ordinary_refusal(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert w.t.target().ok
    wt = w.build("T1", {"src/a.test.ts": "it('a', () => { expect(2) })\n"})
    ask = {"test": "src/a.test.ts", "block": "a", "quote": "no such sentence here at all"}
    (wt / TEST_EDIT_REQUEST).write_text(json.dumps(ask))
    out = w.t.finish("T1")
    assert out.kind == "refused" and "is not a sentence" in out.text, out.text


# -- 11: a refusal whose counts or requirements changed is progress, not the same refusal
def test_same_refusal_keeps_counts_and_requirement_ids() -> None:
    head = "T1 refused (retry 1 of 3):\ntests fail: npm test\n"
    again = head.replace("retry 1", "retry 2")
    a = head + "5 failed, 1 passed: req-1"
    assert same_refusal(a) != same_refusal(again + "1 failed, 5 passed: req-2")
    assert same_refusal(head + "at 09:41:07, 2 failed in 3.2s, 5 failed in 812 ms at 1a2b3c4d") == (
        same_refusal(again + "at 09:55:00, 2 failed in 4s, 5 failed in 90 ms at 9f8e7d6c")
    )


# -- 12: a child with a dead lease is not interrupted while its root's engine lives
def test_a_dead_child_lease_under_a_live_root_is_not_interrupted(repo: Path) -> None:
    rec(repo, "x", repos.lease())
    child = rec(repo, "x/M1", {**repos.lease(), "pid": 999999}).load()
    assert child and resume_command(repo, "x/M1", child) == ""


# -- 1: a met milestone closes only on a checkout that holds the base as origin has it now
def test_a_base_that_dropped_the_work_is_stale_not_met(tmp_path: Path) -> None:
    class Moved(NoPr):
        """origin's main loses done.txt after the milestone was cut; nobody has fetched it."""

        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            peer = tmp_path / "peer"
            if not peer.exists():
                git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(peer))
                git(peer, "rm", "-q", "done.txt")
                git(peer, "commit", "-qm", "revert")
                git(peer, "push", "-q", "origin", "main")
            return super().run(argv, cwd)

    out, leg = released(tmp_path, "test -f done.txt", Moved())
    assert out["status"] == "stale", out
    assert not receipts.merged(leg.recs, "M1")


# -- a run whose last milestone closed empty finishes: its release has nothing left to push
@pytest.mark.parametrize("earlier", [False, True])
def test_a_release_with_everything_already_on_base_hands_off(tmp_path: Path, earlier: bool) -> None:
    released(tmp_path, "test -f done.txt")  # M1 closes empty; the checkout stays on its branch
    repo = tmp_path / "repo"
    ids = ["M0", "M1"] if earlier else ["M1"]
    task = {"id": "T1", "covers": ["req-1"], "check": "test -f done.txt"}
    ms = [{"id": i, "covers": ["req-1"], "tasks": [task]} for i in ids]
    recs: list[dict[str, Any]] = []
    for i in ids:
        built = "nochange" if i == "M1" else "accepted"  # M0 was built and merged by its PR
        recs += [
            {"t": built, "M": i, "T": "T1", "said": "done"},
            {"t": "merged", "kind": "empty" if i == "M1" else "pr", "M": i},
        ]
    recs += [
        gate_row(scope="release"),
        {"t": "verify", "req": "req-1", "codeSha": "c0de", "result": "PASS", "digest": "d1",
         "M": "M1"},
    ]  # fmt: skip
    leg = FakeChange(holdout="d1", recs=recs)
    d = doc(shipping={"base": "main"}, milestones=ms, milestone=ms[-1], requirements=["req-1"])
    out = publish.release_pr_run(d, real_kit(repo, leg, NoPr()))
    assert out["output"]["status"] == "handoff" and out["output"]["pr"] == "", out


# -- 2: a ref the builder can move never decides what is the builder's own work
@pytest.mark.parametrize("kind", ["cut", "integration"])
def test_finish_ignores_a_ref_the_builder_moved(tmp_path: Path, kind: str) -> None:
    ship = {"base": "main", **({"integration": "integration/x"} if kind == "integration" else {})}
    w = World(tmp_path, shipping=ship)
    ref = f"refs/factory/{SLUG}/{kind}"
    if kind == "integration":
        git(w.main, "update-ref", ref, "HEAD")
    assert w.t.target().ok
    wt = w.t.start("T1").path
    assert wt
    (wt / "lib").mkdir()
    (wt / "lib/sneaked.ts").write_text("never reviewed\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-qm", "x")
    git(wt, "update-ref", ref, "HEAD")
    (wt / "src/a.ts").write_text("mine\n")
    git(wt, "commit", "-qam", "y")
    out = w.t.finish("T1")
    assert not out.ok and "lib/sneaked.ts" in out.text, out.text
    assert w.t.start("T1").ok  # a retry records nothing new
    out = w.t.finish("T1")
    assert not out.ok and "lib/sneaked.ts" in out.text, out.text


# -- 8: only what the engine started is stopped
def test_a_process_the_engine_did_not_start_is_left_in_the_worktree(
    repo: Path, procs: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a suite that runs under `factory heavy` is itself started by the engine, and all below it
    real, us = leftovers._marked, leftovers._ours(leftovers._table())
    monkeypatch.setattr(leftovers, "_marked", lambda pids: real(pids) - us)
    wt = repo / ".worktrees" / "x-M1"
    wt.mkdir(parents=True)
    bare = {k: v for k, v in os.environ.items() if k != leftovers.MARK}
    owners = sleeper(procs, wt, env=bare)  # no terminal, like a GUI app
    engines = sleeper(procs, wt, env={**bare, leftovers.MARK: "1"})
    leftovers.stop_in_worktree(repo, wt)
    time.sleep(0.3)
    assert owners.poll() is None and engines.poll() is not None


def test_the_cli_marks_everything_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(leftovers.MARK, "")
    assert cli.main(["graph", "milestone"]) == 0
    assert os.environ[leftovers.MARK] == "1"
