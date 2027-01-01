"""`factory watch` (D9): off by default, runs only when called.

Picks up open `factory:ready` issues with no open blocker (the tracker's `list_ready`), one at a
time, and exits when there are none unless `--follow`. An issue this process ran is not run
again, so a run that ends without changing the label cannot spin; one it skipped (an open PR, a
claim, a verify-only pass) is asked again after the polling interval.

"One at a time" is a flock on `watch.lock`, a sibling of the 1.x heavy lock, held for the whole
run. It is deliberately not the heavy lock itself: the run is a child process whose suites steps
(the `suites` steps) take the heavy lock, and a flock is not re-entrant across processes, so
holding it here would deadlock the child. Two watchers never run two issues together; the suites
inside a run still queue on the heavy lock with every other run on the machine.
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from factory_engine import end, waits
from factory_engine.intake import Host, check_intake
from factory_engine.questions import (
    OPEN,
    STOP,
    may_retry,
    poll_answers,
    post_open,
    since_of,
    unposted,
    unwritten,
    watched,
)
from factory_engine.record import RUNNING, RunRecord
from factory_engine.runs import current_runs, list_runs
from factory_engine.schema import BLOCKED, PARK
from factory_engine.store import GitRefStore, StoreError
from factory_engine.trackers import Tracker, TrackerConfig, TrackerError


def watch_lock_path() -> Path:
    heavy = Path(os.environ.get("FACTORY_HEAVY_LOCK") or Path.home() / ".cache/factory/heavy.lock")
    return heavy.with_name("watch.lock")


@contextmanager
def watch_lock(path: Path | None = None) -> Iterator[None]:
    """One flock on one file; it goes with the process."""
    path = path or watch_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def watch(
    tracker: Tracker,
    run_issue: Callable[[str], object],
    *,
    follow: bool = False,
    interval: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    lock: Path | None = None,
    host: Host | None = None,
    verify_only: Callable[[str], object] | None = None,
) -> list[str]:
    """Returns the ids it started. `run_issue` runs one issue to the end of its run; a nonzero
    return (the child's exit code) is not a start. With a
    `host`, each issue first passes the duplicate-work gate: a stop is skipped, a merged fix goes
    to `verify_only` instead of a build."""
    ran: set[str] = set()  # dispatched by this process: never again, so a run that ends with the
    # label unchanged cannot spin
    deferred: set[str] = set()  # gated, claimed or put back: asked again after one interval
    started: list[str] = []
    while True:
        ready = [i for i in tracker.list_ready() if i.id not in ran | deferred]
        if not ready:
            if not follow:
                return started
            sleep(interval)
            deferred.clear()
            continue
        issue = ready[0].id
        with watch_lock(lock):
            # another watcher may have run it while this one waited for the lock
            if tracker.get(issue).state != "ready":
                deferred.add(issue)
                continue
            if host is not None:
                gate = check_intake(tracker, issue, host)
                if gate.outcome == "stop":
                    deferred.add(issue)
                    continue
                if gate.outcome == "verify-only":
                    if verify_only is not None:
                        verify_only(issue)
                    deferred.add(issue)  # a failed check puts it back to ready: not at once
                    continue
            ran.add(issue)
            if run_issue(issue) not in (None, 0):  # a child that failed started nothing
                continue
        started.append(issue)


# ---- `factory watch --answers`: the owner's replies between runs ----

LABEL = "com.factory.watch-answers"
PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.factory.watch-answers</string>
  <key>ProgramArguments</key>
  <array>
    <string>__FACTORY__</string>
    <string>watch</string>
    <string>--all</string>
    <string>--follow</string>
    <string>--answers</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>__HOME__/Library/Logs/factory-watch-answers.log</string>
  <key>StandardErrorPath</key>
  <string>__HOME__/Library/Logs/factory-watch-answers.log</string>
</dict>
</plist>
"""  # the same text lives in plugins/factory/launchd/; a test keeps them equal


def install_plist(factory: Path, home: Path | None = None) -> Path:
    """Write the launchd agent with the absolute `factory` path filled in; nothing is loaded."""
    home = home or Path.home()
    out = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(PLIST.replace("__FACTORY__", str(factory)).replace("__HOME__", str(home)))
    return out


def start_resume(repo: Path, issue: str) -> subprocess.Popen[bytes]:
    """`factory resume <issue>` on its own, so it outlives the watcher; its output goes to
    `.factory/logs/resume-<issue>.log`."""
    logs = repo / ".factory" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    with (logs / f"resume-{issue}.log").open("ab") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "factory_engine.cli", "resume", issue, "--repo", str(repo)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )  # fmt: skip


def merged(url: str) -> bool:
    """The pull request is merged, as GitHub says now; no answer is a no."""
    try:
        p = subprocess.run(["gh", "pr", "view", url, "--json", "mergedAt", "-q", ".mergedAt"],
                           capture_output=True, text=True, timeout=30)  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    return p.returncode == 0 and bool(re.match(r"\d{4}-", p.stdout.strip()))


STARTED = "started"  # what is noted once a run that was set going is driven


def go_on(repo: Path, run_id: str, rec: RunRecord, merged: Callable[[str], bool]) -> str:
    """What changed so that this stopped run may go on by itself, "" when it waits on or is the
    owner's to decide. `_started` writes it down once the run is started: each change starts it
    once, and a watcher that ends in between loses none."""
    asked = [q for q in rec.questions if q["status"] == OPEN and q["kind"] == STOP]
    if rec.status == RUNNING:
        change = STARTED  # merged and set going already, but nobody drives it
    elif asked:  # only the owner or a new engine answers, and that one only a park
        mine = rec.status == PARK and all(may_retry(rec, q) for q in asked)
        change = waits.new_engine(rec.waits) if mine else ""
    else:
        fresh = waits.itself(rec.waits) and not waits.again(rec)
        change = waits.met(repo, rec.waits, merged) if fresh else ""
        if fresh and not change and rec.waits.get("kind") == waits.MERGE:
            end.withdraw(repo, run_id)  # it follows that PR: still at the checked commit?
    if not change or waits.key(rec.waits, change) in rec.went_on:
        return ""
    if rec.waits.get("kind") == waits.MERGE and rec.status == PARK and not asked:

        def reopen(r: RunRecord) -> None:
            if r.status != PARK or r.waits != rec.waits:
                raise LookupError("it moved on")
            waits.reopen_merged(r)

        try:
            GitRefStore(repo, run_id).update(reopen)
        except LookupError:
            return ""
        return STARTED
    return change


def _started(repo: Path, run_id: str, w: dict[str, Any], change: str) -> None:
    GitRefStore(repo, run_id).update(lambda r: r.went_on.append(waits.key(w, change)))


def sweep_answers(
    repos: list[Path],
    tracker_for: Callable[[Path], tuple[Tracker | None, TrackerConfig]],
    spawn: Callable[[Path, str], Any],
    running: dict[tuple[str, str], Any],
) -> list[tuple[Path, str]]:
    """One pass over the registered repositories: for each stopped run with a question waiting,
    read the owner's replies (one `comments_since` call per repository), record them, and start
    `factory resume` for a run an answer landed on. `running` holds the resumes this process
    started; a run whose resume is still alive is never started twice, and a run whose record
    says it is running listens for itself. Returns the (repo, issue) pairs it started."""
    from factory_engine.cli_owner import _lease_held  # late: cli_owner imports us

    started: list[tuple[Path, str]] = []
    for repo in repos:
        if not (repo / ".git").exists():
            continue
        tracker, cfg = tracker_for(repo)
        if tracker is None or not cfg.owner:
            continue
        try:
            found = current_runs(list_runs(repo))
        except StoreError as e:  # the other repositories are still heard; the next pass looks again
            print(f"{repo}: unknown: {e}", file=sys.stderr)
            continue
        stops = [(i, r) for i, r in found
                 if "/" not in i and r.status in (BLOCKED, PARK)
                 and (watched(r) or any(map(unwritten, r.questions)) or unposted(r))]  # fmt: skip
        # a stop between posting a question and writing that down; an engine that is still at it
        # holds the lease
        stops = [
            (i, post_open(GitRefStore(repo, i), tracker, comment_answers=True) or r)
            if unposted(r) and not _lease_held(r, repo)
            else (i, r)
            for i, r in stops
        ]
        waiting = [(i, r) for i, r in found
                   if "/" not in i and r.waits and (
                       r.status in (BLOCKED, PARK)
                       # a look at the status took it up again already; nobody drives it yet
                       or (r.reopened and r.waits.get("kind") == waits.MERGE))]  # fmt: skip
        if not stops and not waiting:
            continue
        for run_id, rec in waiting:
            key = (str(repo), run_id)
            if _lease_held(rec, repo) or (
                (proc := running.get(key)) is not None and proc.poll() is None
            ):
                continue
            if change := go_on(repo, run_id, rec, merged):
                issue = str(rec.issue.get("id") or run_id)
                print(f"{run_id}: {change}: it goes on by itself", file=sys.stderr)
                running[key] = spawn(repo, issue)
                _started(repo, run_id, rec.waits, change)
                started.append((repo, issue))
                break  # one in a pass: a new engine must not wake every run at once
        ids = sorted({w for _, r in stops for w in watched(r)})
        try:
            since = min((since_of(r) for _, r in stops if watched(r)), default="")
            rows = tracker.comments_since(since, ids) if ids else []
        except TrackerError:
            continue
        for run_id, rec in stops:
            key = (str(repo), run_id)
            if (proc := running.get(key)) is not None and proc.poll() is None:
                continue  # its last resume is still going: read the reply after it ended
            new = poll_answers(GitRefStore(repo, run_id), tracker, cfg.owner, incoming=rows,
                               apply=False)  # fmt: skip
            # an answer the ledger could not take last time: its resume stopped on that
            if not new and not any(map(unwritten, rec.questions)):
                continue
            issue = str(rec.issue.get("id") or run_id)
            running[key] = spawn(repo, issue)
            started.append((repo, issue))
    return started


def watch_answers(
    tracker_for: Callable[[Path], tuple[Tracker | None, TrackerConfig]],
    *,
    registry: Callable[[], list[Path]],
    interval: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    spawn: Callable[[Path, str], Any] = start_resume,
    rounds: int | None = None,
    also: Callable[[], list[tuple[Path, str]]] | None = None,
) -> None:
    """Sweep every `interval` seconds (`rounds` times; forever by default). `also` is one more
    pass per round (start the `factory:ready` issues); it must never block on a run."""
    running: dict[tuple[str, str], Any] = {}
    n = 0
    while rounds is None or n < rounds:
        for repo, issue in sweep_answers(registry(), tracker_for, spawn, running):
            print(f"watch: answer on {repo.name} {issue}: resuming", flush=True)
        for repo, issue in also() if also else []:
            print(f"watch: ready {repo.name} {issue}: started", flush=True)
        n += 1
        if rounds is None or n < rounds:
            sleep(interval)
