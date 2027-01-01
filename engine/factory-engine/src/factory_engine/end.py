"""`factory end <run> --reason`: the owner drops a run. Its engine and everything it started stop,
the run leaves `status` and `questions`, its open PRs lose auto-merge, and nothing takes it up
again. Its branches stay, and every folder that holds something not committed."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

from factory_engine import cleanup, ledger, leftovers, repos
from factory_engine.record import RunRecord
from factory_engine.runs import find_run, list_runs
from factory_engine.schema import BLOCKED, DONE
from factory_engine.stepkit import publish
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.store import GitRefStore
from factory_engine.trackers import Tracker, TrackerError


def ended(repo: Path, run_id: str) -> str:
    """Why the owner ended this run (its root holds it), else ""."""
    root = GitRefStore(repo, run_id.split("/")[0]).load()
    return str(root.issue.get("ended") or "") if root else ""


def hold_folders(repo: Path, run_id: str, worktree: Path | None) -> None:
    """The run works from here: lock its folders. Its log folder comes first: it is what tells
    `free_folders` that this run is here too, when another run holds the lock."""
    (repo / ".factory" / "runs" / run_id).mkdir(parents=True, exist_ok=True)
    for folder in {repo, worktree or repo}:
        leftovers.lock(folder, run_id)
    cleanup.clear(repo, run_id)  # what an earlier stop or crash left


def free_folders(repo: Path, run_id: str) -> None:
    """The run is over: its folders go (`cleanup`), and those that stay lose the lock the engine set
    for it. A folder another run
    that is not over also works from (its logs are there, or in a worktree below it) is locked for
    that one instead. A child that is over frees nothing: its run goes on."""
    if "/" in run_id:
        return
    cleanup.clear(repo, run_id, over=True)
    for folder in leftovers.unlock(repo, run_id):
        if other := cleanup.lodger(folder, run_id, list_runs(repo)):
            leftovers.lock(folder, other)


def _engine(repo: Path, rec: RunRecord, names: set[str]) -> int | None:
    """The pid of the engine `rec`'s lease names on this machine, only when that can be shown: the
    start time matches, or (a lease with none) the process was there when the run's log was last
    written and its command is the factory on one of `names`. `lease_alive` says True when it
    cannot tell, which is no ground to signal anything."""
    lease = rec.lease
    if not lease or (lease.get("machine") or repos.machine()) != repos.machine():
        return None
    log = repo / ".factory" / "runs" / rec.run_id / "events.jsonl"
    if not repos.lease_alive(lease, log.stat().st_mtime if log.is_file() else None):
        return None
    pid = int(lease["pid"])
    if "started" in lease and repos.process_start(pid) is None:
        return None
    if "started" not in lease:
        said = subprocess.run(
            ["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True
        ).stdout.split()
        factory = "factory_engine.cli" in said or "factory" in (Path(a).name for a in said)
        if not factory or not any(a in names or names & set(Path(a).parts) for a in said):
            return None
    return pid


def _branches(runs: list[tuple[str, RunRecord]]) -> list[str]:
    """The branches this run's PRs come from, as its plan names them."""
    out: set[str] = set()
    for _, rec in runs:
        slug = str((rec.plan.get("change") or {}).get("slug") or "")
        if not slug:
            continue
        ship = rec.plan.get("shipping") or {}
        release = ship.get("integration") or ship.get("releaseBranch") or f"release/{slug}"
        ids = [str(m["id"]) for m in rec.plan.get("milestones") or [] if m.get("id")]
        out |= {str(release), *(f"milestone/{slug}-{m}" for m in ids)}
    return sorted(out)


def _disarm(repo: Path, branches: list[str]) -> list[str]:
    """Turn auto-merge off on the open PRs from `branches`; what could not be, in plain words."""
    kit = Kit(cast(Any, None), repo, RealShell())  # gh needs only the shell and the cwd
    left: list[str] = []
    for branch in branches:
        rc, out = publish.gh_run(
            kit,
            ["gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number"],
            repo,
        )  # fmt: skip
        try:
            rows = json.JSONDecoder().raw_decode(out.lstrip())[0] if rc == 0 else None
        except ValueError:
            rows = None
        if rows is None:
            left.append(f"cannot list the PRs from {branch}: {out.strip()[-200:]}")
            continue
        left += [why for r in rows if (why := publish.disarm(kit, str(r["number"])))]
    return left


def withdraw(repo: Path, run_id: str) -> None:
    """A run that stops before it is done takes back what it asked GitHub to merge. A PR that was
    handed off keeps the request while it is at the checked commit. A child leaves a sibling alone
    that still waits for its checks."""
    rec = GitRefStore(repo, run_id).load()
    slug = (rec.plan.get("change") or {}).get("slug") if rec else None
    if rec is None or rec.status == DONE or not slug:
        return
    own = {str((d.get("output") or {}).get("pr")) for d in rec.data.values()}
    kit = Kit(cast(Any, None), repo, RealShell())
    for pr, (sha, over) in publish.armed(ledger.read(repo, str(slug))).items():
        if "/" in run_id and not over and pr not in own:
            continue
        if not (why := publish.disarm(kit, pr, sha if over else "")):
            continue
        print(f"WARNING: {run_id} stopped and {why}. That PR may still merge on its own: disable "
              "auto-merge or close it on GitHub", file=sys.stderr)  # fmt: skip


def cmd_end(repo: Path, ident: str, reason: str, tracker: Tracker | None) -> int:
    root_id = find_run(repo, ident)[0].split("/")[0]
    runs = [(i, r) for i, r in list_runs(repo) if i.split("/")[0] == root_id]
    for run_id, rec in runs:
        other = rec.lease.get("machine")
        driven = rec.status == "running" or rec.lease.get("resuming")
        if driven and other and other != repos.machine():
            host = rec.lease.get("host") or "another machine"
            print(f"refused: {run_id} is driven on {host}: end it there", file=sys.stderr)
            return 1
    stopped: list[int] = []
    # what an engine of this run can have been started with: its ids and its tracker issues
    names = {i for i, _ in runs} | {str(r.issue["id"]) for _, r in runs if r.issue.get("id")}
    for pid in sorted({p for _, rec in runs if (p := _engine(repo, rec, names))}):
        stopped += leftovers.stop_tree(pid)
    # this run's milestones only: `<run>-*` would also match another run named like it
    root = dict(runs).get(root_id)
    keys = {i.partition("/")[2] for i, _ in runs if "/" in i} | {"release"}
    keys |= set((root.issue.get("children") or {}) if root else {})
    roots = {i.split("/")[0] for i, _ in list_runs(repo)}
    for key in sorted(keys):
        own = repo / ".worktrees" / f"{root_id}-{key}"
        for wt in leftovers.folders_of(own, key, root_id, roots):
            if wt.is_dir():
                stopped += leftovers.stop(wt)

    before = {i: rec.lease for i, rec in runs}

    def close(r: RunRecord) -> None:
        if r.lease and not repos.same_holder(r.lease, before[r.run_id]):
            raise LookupError(f"{r.run_id} was taken up meanwhile on {r.lease.get('host')}")
        if r.status != "done":
            r.status, r.reason = BLOCKED, f"ended: {reason}"
        r.lease.clear()
        for q in r.questions:
            if q["status"] == "open":
                q["status"] = "superseded"
        if r.run_id == root_id:
            r.issue["ended"] = reason

    try:
        for run_id, _ in sorted(runs, key=lambda x: x[0] != root_id):  # the run itself first
            GitRefStore(repo, run_id).update(close)
    except LookupError as e:
        print(f"refused: {e.args[0]}: end it again", file=sys.stderr)
        return 1
    free_folders(repo, root_id)
    # engines gone (a live one would arm its PR again) and the run marked ended first, so no resume
    # takes it up while GitHub answers
    armed = _disarm(repo, _branches(runs))
    root = GitRefStore(repo, root_id).load()
    issue = str((root.issue if root else {}).get("id") or "")
    if tracker is not None and issue and root:
        ids = [issue, *map(str, (root.issue.get("children") or {}).values())]
        try:
            for i in ids:  # `parked`: the watcher starts only what is labelled ready
                if not tracker.get(i).closed:
                    tracker.set_state(i, "parked")
            tracker.comment(issue, f"The owner ended this run: {reason}")
        except TrackerError as e:
            print(f"note: the tracker was not updated ({e}): close or unlabel the issues there")
    print(f"{root_id}: ended: {reason}. Stopped {len(set(stopped))} process(es); its "
          "branches are kept, and every folder with something not committed")  # fmt: skip
    for why in armed:
        print(f"WARNING: {why}. That PR may still merge on its own: disable auto-merge or close "
              "it on GitHub", file=sys.stderr)  # fmt: skip
    return 1 if armed else 0
