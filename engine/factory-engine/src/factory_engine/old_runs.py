"""`factory old-runs`: the unfinished runs on this machine that still need an old reader.

A run keeps what the engine that started it wrote. The readers and repairs for such records may go
only when no unfinished run needs them, so this lists, for every repository the factory has worked
in, which runs were started before which change. It reads and changes nothing."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from factory_engine import repos
from factory_engine.record import RunRecord
from factory_engine.runs import current_runs, list_runs
from factory_engine.schema import DONE
from factory_engine.store import StoreError

# since which engine a record is written the new way -> the reader or repair older ones need
READERS = (
    ("2.9.5", "item questions accepted by default are asked again"),
    ("2.12.0", "open questions get the offer of a fix round"),
    ("2.12.3", "granted fix rounds are narrowed to their question"),
    ("2.25.18", "tasks accepted without being built are built"),
    ("2.25.19", "a fix round without a start is known by its file grant"),
    ("2.25.22", "findings closed before their review are opened again"),
    ("2.25.42", "a requirement's state is worked out from its rows"),
    ("2.25.43", "issues without the engine's hidden mark"),
    ("2.25.44", "fix rounds and charges that name no visit"),
    ("2.25.45", "agent visits without a row in the ledger"),
    ("2.25.48", "stops that do not say what they wait for"),
)


def version(text: str) -> tuple[int, ...]:
    """`2.25.44+abc` -> (2, 25, 44); a record that names no engine is older than any."""
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, m.groups())) if m else (0, 0, 0)


def needs(rec: RunRecord) -> list[str]:
    return [what for since, what in READERS if version(rec.engine) < version(since)]


def unfinished(repo: Path) -> list[tuple[str, RunRecord]]:
    return [(i, r) for i, r in current_runs(list_runs(repo)) if "/" not in i and r.status != DONE]


def cmd(known: list[Path]) -> int:
    """0: no unfinished run needs an old reader; 1: some do; 2: a repository could not be read."""
    seen: set[Path] = set()
    old, unread = 0, 0
    for repo in known:
        if not (repo / ".git").exists() or repo.resolve() in seen:
            continue
        seen.add(repo.resolve())
        try:
            runs = unfinished(repo)
        except StoreError as e:
            print(f"{repo}: unknown: {e}", file=sys.stderr)
            unread += 1
            continue
        for run_id, rec in runs:
            if what := needs(rec):
                old += 1
                print(f"{repo.name} {run_id}: {rec.status}, started by engine {rec.engine or '?'}")
                print("".join(f"  - {w}\n" for w in what), end="")
    print(f"{old} unfinished run(s) need an old reader" if old else
          "no unfinished run needs an old reader")  # fmt: skip
    return 2 if unread else int(bool(old))


def main() -> int:
    return cmd(repos.read())
