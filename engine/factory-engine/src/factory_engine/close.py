"""Close what a release shipped.

A milestone issue is `done` once its milestone merged into the run's integration branch, and
closes with the release that holds it; the run issue closes when its release PR merges. On GitHub
the release PR body carries `Closes #N` lines, so the merge closes them natively; `sweep` is the
backstop for every tracker (and the label the native close leaves behind). It runs on `factory
status`, `resume`, `watch` and `weekly`, and as `factory close-merged` (with `--dry-run`) for runs
that finished before it existed. A release PR closed without merging leaves the run issue open,
labelled parked. Every step is idempotent: an issue that is closed and `done` is left alone.

Follow-up issues (`factory:followup`) are not closed here: the engine
does not link one to the run that takes it up, so the owner closes them.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.record import RunRecord
from factory_engine.stepkit.kit import RealShell, Shell
from factory_engine.store import GitRefStore
from factory_engine.trackers import Tracker, TrackerError


def closes_of(repo: Path, run_id: str, milestones: Sequence[dict[str, Any]]) -> list[str]:
    """The numbered issues the release PR body closes: the run's and each shipped milestone's.
    Other trackers have no `Closes` keyword; `sweep` closes theirs."""
    try:
        rec = GitRefStore(repo, run_id).load()
    except Exception:  # noqa: BLE001  # a body without Closes lines beats no release PR
        return []
    if rec is None:
        return []
    kids = rec.issue.get("children") or {}
    ids = [rec.issue.get("id"), *(kids.get(str(m.get("id"))) for m in milestones)]
    return [str(i) for i in ids if i and str(i).isdigit()]


def release_pr(repo: Path, slug: str) -> str:
    """The number of the run's release PR: the last final hand-off in its ledger, else ''."""
    found = [r for r in ledger.read(repo, slug) if r.get("t") == "handoff" and r.get("final")]
    return str(found[-1].get("pr") or "") if found else ""


def _pr(shell: Shell, repo: Path, number: str) -> dict[str, Any]:
    rc, out = shell.run(["gh", "pr", "view", number, "--json", "state,url,mergedAt"], repo)
    try:
        data = json.loads(out) if rc == 0 else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _close(tracker: Tracker, issue_id: str, comment: str, dry: bool, what: str) -> str | None:
    """Close one issue and leave it `done` (this also clears running and parked). A line for the
    report, None when there was nothing to do."""
    issue = tracker.get(issue_id)
    if issue.closed and issue.state == "done":
        return None
    if not dry:
        if issue.closed:  # closed natively by the PR: the label and the comment are still owed
            tracker.comment(issue_id, comment)
            tracker.set_state(issue_id, "done")
        else:
            tracker.close(issue_id, comment)
    verb = "close" if not issue.closed else "mark done"
    return f"{what} {issue_id}: {f'would {verb}' if dry else verb.replace('close', 'closed')}"


def _release(
    tracker: Tracker, rec: RunRecord, run_id: str, runs: dict[str, RunRecord], url: str, dry: bool
) -> list[str]:
    """Close the run issue and every milestone issue the release holds."""
    fid = str(rec.issue.get("followup") or "")
    follow = f" Follow-up: #{fid}." if fid else ""
    lines = []
    for mid, cid in (rec.issue.get("children") or {}).items():
        child = runs.get(f"{run_id}/{mid}")
        left = child is not None and child.status != "done"
        if left and not fid and rec.status != "done":
            continue  # unfinished, nothing carries it and the run did not finish: it stays open
        note = (
            f" What it left open is carried by follow-up #{fid}."
            if left and fid
            else " It shipped with its open items." * left
        )
        said = f"Released in {url}.{note}"
        lines.append(_close(tracker, str(cid), said, dry, f"milestone {mid}"))
    run = str(rec.issue.get("id"))
    lines.append(_close(tracker, run, f"Released in {url}.{follow}", dry, "run"))
    return [x for x in lines if x]


def sweep(
    repo: Path, tracker: Tracker, shell: Shell | None = None, dry_run: bool = False
) -> list[str]:
    """One line per change made (or, with `dry_run`, per change that would be made)."""
    from factory_engine.runs import list_runs

    shell = shell or RealShell()
    all_runs = dict(list_runs(repo))
    lines: list[str] = []
    for run_id, rec in all_runs.items():
        issue = str(rec.issue.get("id") or "")
        if "/" in run_id or not issue or rec.issue.get("released"):
            continue
        slug = str((rec.plan.get("change") or {}).get("slug") or run_id)
        try:
            lines += _milestones_done(repo, tracker, rec, slug, dry_run)
            number = release_pr(repo, slug)
            if not number:
                continue
            info = _pr(shell, repo, number)
            if info.get("mergedAt"):
                done = _release(tracker, rec, run_id, all_runs, str(info.get("url") or ""), dry_run)
                lines += done
                if not dry_run:
                    GitRefStore(repo, run_id).update(lambda r, n=number: r.issue.update(released=n))
            elif info.get("state") == "CLOSED" and not tracker.get(issue).closed:
                if tracker.get(issue).state != "parked":
                    lines.append(f"run {issue}: release PR {number} closed unmerged, parked")
                    if not dry_run:
                        tracker.set_state(issue, "parked")
        except TrackerError as e:
            lines.append(f"{run_id}: {e}")
    return lines


def _milestones_done(
    repo: Path, tracker: Tracker, rec: RunRecord, slug: str, dry: bool
) -> list[str]:
    """A milestone issue is `done` once its milestone merged into the integration branch."""
    merged = {r["M"] for r in ledger.read(repo, slug) if r.get("t") == "merged" and r.get("M")}
    lines = []
    for mid, cid in (rec.issue.get("children") or {}).items():
        if mid not in merged:
            continue
        issue = tracker.get(str(cid))
        if issue.closed or issue.state == "done":
            continue
        lines.append(f"milestone {mid} {cid}: {'would mark' if dry else 'marked'} done")
        if not dry:
            tracker.set_state(str(cid), "done")
    return lines


def sweep_quiet(repo: Path) -> None:
    """`sweep` for the commands that only visit (status, resume, watch, weekly): never fails the
    command, says only what it changed, stays silent where there is no tracker."""
    try:
        from factory_engine.trackers import create_tracker, load_tracker_config

        tracker = create_tracker(load_tracker_config(repo), repo)
        for line in sweep(repo, tracker):
            print(f"close: {line}", file=sys.stderr)
    except Exception:  # noqa: BLE001  # the record still works without its mirror
        return


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("close-merged", help="close the run and milestone issues of merged releases")
    p.add_argument("--repo", default=".")
    p.add_argument("--dry-run", action="store_true", help="show the changes, make none")


def run(args: argparse.Namespace) -> int:
    from factory_engine.trackers import create_tracker, load_tracker_config

    repo = Path(args.repo).resolve()
    try:
        tracker = create_tracker(load_tracker_config(repo), repo)
        print(*(sweep(repo, tracker, dry_run=args.dry_run) or ["nothing to close"]), sep="\n")
    except TrackerError as e:
        print(f"factory {args.cmd}: {e}", file=sys.stderr)
        return 1
    return 0
