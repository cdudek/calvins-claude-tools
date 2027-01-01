"""`factory old-runs`: the unfinished runs on this machine that still need an old reader.

A run keeps what the engine that started it wrote. The readers and repairs for such records may go
only when no unfinished run needs them, so this lists, for every repository the factory has worked
in, which runs were started before which change. It reads and changes nothing."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from factory_engine import repos
from factory_engine.holdouts import _main_checkout
from factory_engine.record import RunRecord
from factory_engine.runs import current_runs, list_runs
from factory_engine.schema import DONE
from factory_engine.store import StoreError

# since which engine a record is written the new way -> the reader or repair older ones need
# 2.25.61 is the first engine for real builds with all of the plan of 2026-12-28 in it. Raise it
# when main gets a later version before that plan does: such an engine writes the old forms too.
READERS = (
    ("2.12.0", "open questions get the offer of a fix round"),
    ("2.22.0", "the commit of a change's delta under its old subject"),
    ("2.25.7", "a lease that does not say when its process started"),
    ("2.25.18", "tasks accepted without being built are built"),
    ("2.25.19", "a fix round without a start is known by its file grant"),
    ("2.25.22", "findings closed before their review are opened again"),
    ("2.25.25", "passes that do not say whether they were carried over"),
    ("2.25.61", "a requirement's state is worked out from its rows"),
    ("2.25.61", "issues without the engine's hidden mark"),
    ("2.25.61", "fix rounds and charges that name no visit"),
    ("2.25.61", "agent visits without a row in the ledger"),
    ("2.25.61", "stops that do not say what they wait for"),
    ("2.25.51", "a failed check's answer without the engine's own mark"),
)


def version(text: str) -> tuple[int, ...]:
    """`2.25.44+abc` -> (2, 25, 44); a record that names no engine is older than any."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def needs(rec: RunRecord) -> list[str]:
    return [what for since, what in READERS if version(rec.engine) < version(since)]


def unfinished(repo: Path) -> list[tuple[str, RunRecord]]:
    """The runs that are not over; a run's own milestones go with it."""
    runs = current_runs(list_runs(repo))
    roots = {i for i, _ in runs}
    return [(i, r) for i, r in runs
            if r.status != DONE and ("/" not in i or i.split("/")[0] not in roots)]  # fmt: skip


def cmd(known: list[Path], unread: int = 0) -> int:
    """0: no unfinished run needs an old reader; 1: some do; 2: something could not be read."""
    seen: set[Path] = set()
    old = 0
    for repo in known:
        if not (repo / ".git").exists():
            continue
        try:
            if (git := _main_checkout(repo).resolve()) in seen:
                continue  # another checkout of the same repository shows the same runs
            seen.add(git)
            runs = unfinished(repo)
        except (StoreError, OSError, ValueError, TypeError) as e:
            print(f"{repo}: unknown: {e}", file=sys.stderr)
            unread += 1
            continue
        for run_id, rec in runs:
            if what := needs(rec):
                old += 1
                print(f"{repo.name} {run_id}: {rec.status}, started by engine {rec.engine or '?'}")
                print("".join(f"  - {w}\n" for w in what), end="")
    if old:
        print(f"{old} unfinished run(s) need an old reader")
    elif not unread:
        print("no unfinished run needs an old reader")
    if unread:
        print("not everything could be read: there may be more", file=sys.stderr)
    return 2 if unread else int(bool(old))


def main(here: Path) -> int:
    """Every repository the factory has worked in, and the one it is called from."""
    try:
        repos.registry().read_text()
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        print(f"{repos.registry()}: unknown: {e}", file=sys.stderr)
        return cmd([here], unread=1)
    return cmd([*repos.read(), here])
