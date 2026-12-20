"""`factory rename-issues --statuses`: set GitHub's native issue status of the issues the
factory made, from their labels and open or closed state (`trackers/github_status.py` holds the
table). Runs, milestones, questions, follow-ups and checks are told apart as `rename_github` does.
An open run issue marked `done` shows In progress here: whether its release PR is open is not in
its labels, and `factory status` moves it to In review (a status already In review is kept).
It also drops the `blocked by` links that point at a milestone merged into its run: those
issues stay open until the release, and GitHub shows `Blocked` while a blocker is open.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from typing import Any

from factory_engine.rename_github import _classify
from factory_engine.stepkit.kit import Shell
from factory_engine.trackers import TrackerError
from factory_engine.trackers.github import GitHubTracker
from factory_engine.trackers.github_status import status_for
from factory_engine.trackers.port import state_of


def repair(
    repo: str, tracker: GitHubTracker, shell: Shell, dry_run: bool = False,
    out: Callable[[str], Any] = print,
) -> tuple[Counter[str], int, int]:  # fmt: skip
    """(issues per target status, how many of them change, how many stale `blocked by` links of
    merged milestones go) for every factory issue of `repo`; with `dry_run=False` the changes
    are made."""
    rc, text = shell.run(["gh", "issue", "list", "-R", repo, "--state", "all", "--limit", "5000",
                          "--json", "number,title,body,labels,state"])  # fmt: skip
    if rc != 0:
        raise TrackerError(f"gh issue list failed: {text.strip()[-200:]}")
    counts: Counter[str] = Counter()
    changed = links = 0
    for i in sorted(json.loads(text), key=lambda i: int(i["number"])):
        found = _classify(i)
        if found is None:
            continue
        labels = [str(x["name"]) for x in i.get("labels") or []]
        state, closed = state_of(labels), str(i["state"]).upper() == "CLOSED"
        target = status_for(found[0], state, closed)
        if target is None:
            continue
        num = str(i["number"])
        now = (tracker.status_of(num) or "").lower()
        # a status the labels cannot say stays: In review (the release PR is open, `factory
        # status` set it) over a `done` label, and In progress on a milestone with no label
        if (now == "in review" and target == "in_progress") or (
            state is None and target == "todo" and now not in ("", "backlog")
        ):
            target = now.replace(" ", "_")  # type: ignore[assignment]
        counts[target] += 1
        if found[0] == "milestone" and state == "done" and not closed:  # merged into the run
            try:  # a link is a view of the build: never fails the repair
                freed = tracker.blocking(num)
                links += len(freed)
                if freed and not dry_run:
                    tracker.unblock(num)
            except TrackerError:
                pass
        if now == target.replace("_", " "):
            continue
        changed += 1
        if not dry_run:
            tracker.set_status(num, target)
    return counts, changed, links
