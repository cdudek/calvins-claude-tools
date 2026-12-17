"""`factory watch` (D9): off by default, runs only when called.

Picks up open `factory:ready` issues with no open blocker (the tracker's `list_ready`), one at a
time, and exits when there are none unless `--follow`. An issue that was picked once is not picked
again by this process, so a run that ends without changing the label cannot spin.

"One at a time" is a flock on `watch.lock`, a sibling of the 1.x heavy lock, held for the whole
run. It is deliberately not the heavy lock itself: the run is a child process whose suites steps
(the `suites` steps) take the heavy lock, and a flock is not re-entrant across processes, so
holding it here would deadlock the child. Two watchers never run two issues together; the suites
inside a run still queue on the heavy lock with every other run on the machine.
"""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from factory_engine.intake import Host, check_intake
from factory_engine.trackers import Tracker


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
    """Returns the ids it started. `run_issue` runs one issue to the end of its run. With a
    `host`, each issue first passes the duplicate-work gate: a stop is skipped, a merged fix goes
    to `verify_only` instead of a build."""
    tried: set[str] = set()
    started: list[str] = []
    while True:
        ready = [i for i in tracker.list_ready() if i.id not in tried]
        if not ready:
            if not follow:
                return started
            sleep(interval)
            continue
        issue = ready[0].id
        tried.add(issue)
        with watch_lock(lock):
            # another watcher may have run it while this one waited for the lock
            if tracker.get(issue).state != "ready":
                continue
            if host is not None:
                gate = check_intake(tracker, issue, host)
                if gate.outcome == "stop":
                    continue
                if gate.outcome == "verify-only":
                    if verify_only is not None:
                        verify_only(issue)
                    continue
            run_issue(issue)
        started.append(issue)
