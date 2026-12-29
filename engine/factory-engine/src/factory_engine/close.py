"""Close what a release shipped, and name the issues of a change.

A milestone issue is `done` once its milestone merged into the run's integration branch, and
closes with the release that holds it; the run issue closes when its release PR merges. On GitHub
the release PR body carries `Closes #N` lines, so the merge closes them natively; `sweep` is the
backstop for every tracker (and the label the native close leaves behind). It runs on `factory
status`, `resume`, `watch` and `weekly`, and as `factory close-merged` (with `--dry-run`) for runs
that finished before it existed. A release PR closed without merging leaves the run issue open,
labelled parked. A run whose issue was closed any other way (the owner retired or replaced it)
is marked `closed`, so `status` and `questions` leave it out; reopening the issue brings it back.
Every step is idempotent: an issue that is closed and `done` is left alone.

`rename_issues` (`factory rename-issues`) brings the titles and labels of past runs to the
convention in `naming.py`. Follow-up issues (`factory:followup`) are not closed here: the engine
does not link one to the run that takes it up, so the owner closes them.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any

from factory_engine import board, cleanup, ledger, naming
from factory_engine.record import RunRecord
from factory_engine.schema import PARK
from factory_engine.stepkit import standing
from factory_engine.stepkit.kit import RealShell, Shell, json_head
from factory_engine.stepkit.receipts import PR_URL, WAITING_FOR_MERGE
from factory_engine.store import GitRefStore
from factory_engine.trackers import IssueNotFound, Tracker, TrackerError
from factory_engine.trackers.port import Status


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
    """The number of the run's release PR: the last final hand-off in its ledger, or the merge the
    owner made before there was one, else ''."""
    found = [
        r for r in ledger.read(repo, slug)
        if (r.get("t") == "handoff" and r.get("final"))
        or (r.get("t") == "merged" and r.get("kind") == "release" and r.get("pr"))
    ]  # fmt: skip
    return str(found[-1].get("pr") or "") if found else ""


def _pr(shell: Shell, repo: Path, number: str) -> dict[str, Any]:
    rc, out = shell.run(["gh", "pr", "view", number, "--json", "state,url,mergedAt"], repo)
    try:
        data = json_head(out) if rc == 0 else {}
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


def _saw(state: str, rec: RunRecord) -> None:
    rec.issue["pr"] = state


def _withheld(run_id: str, runs: dict[str, RunRecord]) -> set[str]:
    """The milestones a partial release left out (`release` child run): they stay open."""
    release = runs.get(f"{run_id}/release")
    return set((release.plan.get("withheldMilestones") or {}) if release else {})


def _release(
    tracker: Tracker, rec: RunRecord, run_id: str, runs: dict[str, RunRecord], url: str, dry: bool
) -> list[str]:
    """Close the run issue and every milestone issue the release holds."""
    fid = str(rec.issue.get("followup") or "")
    follow = f" Follow-up: #{fid}." if fid else ""
    lines, out = [], _withheld(run_id, runs)
    for mid, cid in (rec.issue.get("children") or {}).items():
        child = runs.get(f"{run_id}/{mid}")
        left = child is not None and child.status != "done"
        if left and not fid and rec.status != "done":
            continue  # unfinished, nothing carries it and the run did not finish: it stays open
        if mid in out and not fid:
            continue  # the release named it as left out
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


def _done(rec: RunRecord) -> None:
    rec.status = "done"


def _settle(
    repo: Path, run_id: str, rec: RunRecord, runs: dict[str, RunRecord], dry: bool
) -> list[str]:
    """A finished run's milestone left blocked or parked shipped with its open items: its issue is
    closed, so its record is done too, or `factory status` keeps asking the owner about it."""
    if rec.status != "done":
        return []
    lines, out = [], _withheld(run_id, runs)
    for mid in rec.issue.get("children") or {}:
        child = runs.get(f"{run_id}/{mid}")
        if mid in out or child is None or child.status not in ("blocked", "park"):
            continue
        lines.append(f"milestone {mid} record: {child.status} -> done")
        if not dry:
            GitRefStore(repo, f"{run_id}/{mid}").update(_done)
    return lines


def _closed(repo: Path, tracker: Tracker, rec: RunRecord, issue: str) -> bool:
    """The run issue was closed and no process is driving the run (beads closes an epic by itself
    when its last child closes). An issue the tracker does not know leaves the run shown."""
    from factory_engine.cli_owner import _lease_held

    try:
        return tracker.get(issue).closed and not _lease_held(rec, repo)
    except IssueNotFound:
        return False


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
        if "/" in run_id or not issue:
            continue
        if rec.issue.get("released"):  # shipped before this fix existed: settle what it left
            lines += _settle(repo, run_id, rec, all_runs, dry_run)
            continue
        slug = str((rec.plan.get("change") or {}).get("slug") or run_id)
        try:
            number = release_pr(repo, slug)
            info = _pr(shell, repo, number) if number else {}
            seen = str(info.get("state") or board.PR_UNKNOWN) if number else ""
            if number and seen != rec.issue.get("pr") and not dry_run:  # `factory status` says it
                rec = GitRefStore(repo, run_id).update(partial(_saw, seen))
            if number and not info:  # no answer is not "not merged": nothing is redrawn from it
                lines.append(f"run {issue}: release PR {number}: unknown, GitHub gave no answer")
                continue
            if not info.get("mergedAt"):  # a merged release closes its issues below
                closed = _closed(repo, tracker, rec, issue)
                if closed != bool(rec.issue.get("closed")):
                    what = "closed, run no longer shown" if closed else "open again, run shown"
                    lines.append(f"run {issue}: issue {what}")
                    if not dry_run:
                        GitRefStore(repo, run_id).update(
                            lambda r, c=closed: r.issue.update(closed=c)
                        )
                        if closed:
                            cleanup.clear(repo, run_id, over=True)
                if closed:
                    continue  # nothing of a closed run is reopened or relabelled
            if moved := _waiting(repo, tracker, shell, rec, run_id, all_runs, dry_run):
                lines += moved
                rec = GitRefStore(repo, run_id).load() or rec  # it goes on: no longer parked
            lines += _milestones_done(repo, tracker, rec, slug, dry_run)
            lines += _run_shown(repo, tracker, rec, issue, slug, dry_run)
            if not number:
                continue
            if info.get("mergedAt"):
                done = _release(tracker, rec, run_id, all_runs, str(info.get("url") or ""), dry_run)
                lines += done
                lines += _settle(repo, run_id, rec, all_runs, dry_run)
                if not dry_run:
                    GitRefStore(repo, run_id).update(lambda r, n=number: r.issue.update(released=n))
            elif info.get("state") == "CLOSED" and not tracker.get(issue).closed:
                if tracker.get(issue).state != "parked":
                    lines.append(f"run {issue}: release PR {number} closed unmerged, parked")
                    if not dry_run:
                        tracker.set_state(issue, "parked")  # back In progress, with the label
                        _status_all(tracker, rec, "in_progress")
            elif info.get("state") == "OPEN" and not dry_run and not tracker.get(issue).closed:
                _status_all(tracker, rec, "in_review")  # waiting for the owner to merge it
        except TrackerError as e:
            lines.append(f"{run_id}: {e}")
    return lines


def _waiting(
    repo: Path,
    tracker: Tracker,
    shell: Shell,
    rec: RunRecord,
    run_id: str,
    runs: dict[str, RunRecord],
    dry: bool,
) -> list[str]:
    """A run parked for the owner's merge of a milestone PR: the milestone's issue shows In review
    while the PR is open; once every PR it names is merged the run is reopened as an owner's
    retry would reopen it, so the next resume goes on without a question."""
    urls = PR_URL.findall(rec.reason)
    if rec.status != PARK or WAITING_FOR_MERGE not in rec.reason or not urls:
        return []
    states = [_pr(shell, repo, u.rpartition("/")[2]) for u in urls]
    if all(s.get("mergedAt") for s in states):
        if not dry:

            def reopen(r: RunRecord) -> None:
                for q in r.questions:
                    if q["kind"] == "stop" and q["status"] == "open":
                        q["status"] = "superseded"
                r.status, r.reason, r.reopened = "running", "", True

            GitRefStore(repo, run_id).update(reopen)
        return [f"run {run_id}: {', '.join(urls)} merged, {'would resume' if dry else 'resumed'}"]
    if dry:
        return []
    for mid, cid in (rec.issue.get("children") or {}).items():
        child = runs.get(f"{run_id}/{mid}")
        if child and WAITING_FOR_MERGE in child.reason and not tracker.get(str(cid)).closed:
            tracker.set_status(str(cid), "in_review")  # the owner's merge is what it waits for
    return []


def _status_all(tracker: Tracker, rec: RunRecord, status: Status) -> None:
    """The run issue and its open milestone issues show `status` (a view; never fails)."""
    for iid in (rec.issue.get("id"), *(rec.issue.get("children") or {}).values()):
        if iid and not tracker.get(str(iid)).closed:
            tracker.set_status(str(iid), status)


def _run_shown(
    repo: Path, tracker: Tracker, rec: RunRecord, issue: str, slug: str, dry: bool
) -> list[str]:
    """The run issue shows where the run ended, also when the engine stopped right before it said
    so. One that a process drives, or that did not end, is that process's to show."""
    from factory_engine.cli_owner import _lease_held

    if rec.status not in ("done", "blocked", PARK) or _lease_held(rec, repo):
        return []
    release = board.release_of(rec, ledger.read(repo, slug))
    state, now = board.run_state(rec, release), tracker.get(issue)
    # any other label was put there on purpose: `ready` starts it again, `parked` says its PR was
    # closed unmerged. An older engine said `done` of a held release
    left: tuple[str | None, ...] = ("running",)
    if rec.status == "done":
        left = ("running", None, "done") if release.state == standing.HELD else ("running", None)
    if state is None or now.closed or now.state == state or now.state not in left:
        return []
    if not dry:
        tracker.set_state(issue, state)
    return [f"run {issue}: {'would show' if dry else 'shown'} as {state}"]


def _milestones_done(
    repo: Path, tracker: Tracker, rec: RunRecord, slug: str, dry: bool
) -> list[str]:
    """A milestone issue is `done` while its milestone's merge into the integration branch stands:
    one that was reopened shows as open again."""
    recs = ledger.read(repo, slug)
    lines = []
    for mid, cid in (rec.issue.get("children") or {}).items():
        now = standing.milestone(recs, mid)
        done = board.milestone_state(now) == "done"
        if not done and now.state not in (standing.REOPENED, standing.HANDED):
            continue
        issue = tracker.get(str(cid))
        if not done:
            if issue.state != "done":  # only the engine says that, and the merge was taken back
                continue
            lines.append(f"milestone {mid} {cid}: {'would show' if dry else 'shown'} as open again")
            if not dry:
                if issue.closed:
                    tracker.reopen(str(cid))
                tracker.set_state(str(cid), "running")
            continue
        if issue.closed or issue.state in ("done", "parked"):  # `parked`: a person's word
            continue
        lines.append(f"milestone {mid} {cid}: {'would mark' if dry else 'marked'} done")
        if not dry:
            tracker.set_state(str(cid), "done")
            tracker.unblock(str(cid))  # built and merged: nothing waits for it, so no `Blocked`
    return lines


def sweep_quiet(repo: Path, tracker: Tracker | None = None) -> None:
    """`sweep` for the commands that only visit (status, resume, watch, weekly): never fails the
    command, says only what it changed, stays silent where there is no tracker."""
    try:
        from factory_engine.trackers import create_tracker, load_tracker_config

        tracker = tracker or create_tracker(load_tracker_config(repo), repo)
        for line in sweep(repo, tracker):
            print(f"close: {line}", file=sys.stderr)
    except Exception:  # noqa: BLE001  # the record still works without its mirror
        return


def _slug(rec: RunRecord, run_id: str) -> str:
    return str((rec.plan.get("change") or {}).get("slug") or run_id)


def _plan_text(repo: Path, rec: RunRecord, slug: str) -> str:
    """The run's plan.md: the checkout's copy, else the one GO approved (a run whose change
    folder lives on a branch that is not checked out)."""
    try:
        return (repo / "changes" / slug / "plan.md").read_text()
    except OSError:
        pass
    change = rec.plan.get("change") or {}
    ref = f"{change.get('approved')}:{change.get('planPath')}"
    shown = subprocess.run(
        ["git", "-C", str(repo), "show", ref], capture_output=True, text=True, check=False
    )
    return shown.stdout if shown.returncode == 0 else ""


def _questions(rec: RunRecord, issue: str) -> list[dict[str, Any]]:
    """The questions of a run that have an issue of their own."""
    return [q for q in rec.questions if q.get("issue") and str(q["issue"]) != issue]


def rename_issues(
    repo: Path, tracker: Tracker, dry_run: bool = False, out: Callable[[str], Any] = print
) -> list[tuple[str, str, str]]:
    """Rename the issues the engine made for past runs (the run's, its milestones', its
    questions' and its follow-up) to the convention and add the change label. Returns
    (id, old title, new title) for each rename, in a dry run too."""
    from factory_engine.runs import list_runs

    done: list[tuple[str, str, str]] = []

    def put(issue_id: str, title: str, slug: str, kind: str) -> None:
        try:
            old = tracker.get(issue_id)
            if old.title != title:
                done.append((issue_id, old.title, title))
                if not dry_run:
                    tracker.set_title(issue_id, title)
            wanted = {naming.label(slug), naming.TYPES[kind][1]}
            if not dry_run and not wanted <= set(old.labels):
                naming.tag(tracker, issue_id, slug, kind)
        except TrackerError as e:
            out(f"{issue_id}: {e}")

    for run_id, rec in list_runs(repo):
        issue = str(rec.issue.get("id") or "")
        if "/" in run_id or not issue:
            continue
        slug = _slug(rec, run_id)
        plan_text = _plan_text(repo, rec, slug)
        text, titles = naming.headings(plan_text), naming.task_titles(plan_text)
        plan_ms = {str(m["id"]): m for m in rec.plan.get("milestones") or []}
        put(issue, naming.run_title(slug, rec.plan), slug, "run")
        for mid, cid in (rec.issue.get("children") or {}).items():
            ids = [str(t.get("id")) for t in plan_ms.get(str(mid), {}).get("tasks", [])]
            try:
                body = tracker.get(str(cid)).body
            except TrackerError:
                body = ""
            subject = naming.milestone_subject(text.get(str(mid), ""), ids, titles, body)
            title = naming.milestone_title(slug, str(mid), subject, rec.plan)
            put(str(cid), title, slug, "milestone")
        nums = naming.question_numbers(rec.questions, (), issue)
        for q in _questions(rec, issue):
            title = naming.question_title(slug, nums.get(q["id"], 0), q["text"], rec.plan)
            put(str(q["issue"]), title, slug, "question")
        filed = [rec.issue.get("followup"), *(q.get("followup") for q in rec.questions)]
        for n, fid in enumerate((str(f) for f in filed if f), start=1):
            try:
                old = tracker.get(fid).title
            except TrackerError:
                continue
            what = naming.subject_of(old)  # a title already in the convention
            if what.startswith("Follow-up") and ": " in what:
                what = what.split(": ", 1)[1]
            put(fid, naming.followup_title(slug, what, n, rec.plan), slug, "followup")
    _rename_checks(repo, tracker, dry_run, done, out)
    return done


def _rename_checks(
    repo: Path,
    tracker: Tracker,
    dry_run: bool,
    done: list[tuple[str, str, str]],
    out: Callable[[str], Any],
) -> None:
    """The `Add a check:` issues the sample log knows (a miss, a could-be-a-check) become
    `[repo] [Check] ...`. They belong to no run, so the log is where they are found."""
    from factory_engine.sample import shared_root

    log = shared_root(repo) / ".factory" / "sample" / "log.jsonl"
    rows = [json.loads(x) for x in log.read_text().splitlines()] if log.is_file() else []
    for iid in dict.fromkeys(str(r["issue"]) for r in rows if r.get("issue")):
        try:
            old = tracker.get(iid).title
            if not old.startswith("Add a check:"):
                continue
            new = naming.check_title(
                shared_root(repo).name, old.removeprefix("Add a check:").strip()
            )
            done.append((iid, old, new))
            if not dry_run:
                tracker.set_title(iid, new)
        except TrackerError as e:
            out(f"{iid}: {e}")


def add_parsers(sub: Any) -> None:
    for name, help_ in (
        ("close-merged", "close the run and milestone issues of releases that merged"),
        ("rename-issues", "give the issues of past runs the naming convention and change label"),
    ):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--repo", default=".", help="a local checkout of the repository")
        p.add_argument("--dry-run", action="store_true", help="show the changes, make none")
        if name == "rename-issues":
            p.add_argument("--github", metavar="OWNER/REPO",
                           help="no checkout: read the runs from this repo's issues")  # fmt: skip
            p.add_argument("--statuses", action="store_true",
                           help="set GitHub's native issue statuses from the labels instead "
                           "of renaming")  # fmt: skip
            p.add_argument("--sample", type=int, metavar="N",
                           help="print only N of the renames, and the count")  # fmt: skip


def _statuses(args: argparse.Namespace, repo: Path) -> int:
    from factory_engine import statuses
    from factory_engine.trackers import create_tracker, load_tracker_config
    from factory_engine.trackers._cli import SubprocessRunner
    from factory_engine.trackers.github import GitHubTracker

    if args.github:
        tracker, name = GitHubTracker(SubprocessRunner(), repo=args.github), args.github
    else:
        tracker = create_tracker(load_tracker_config(repo), repo)  # type: ignore[assignment]
        if not isinstance(tracker, GitHubTracker):
            raise TrackerError("statuses: only the GitHub tracker has native issue statuses")
        name = tracker.repo_name()
    counts, changed, links = statuses.repair(name, tracker, RealShell(), args.dry_run)
    for status, n in sorted(counts.items()):
        print(f"{status}: {n}")
    verb = "would change" if args.dry_run else "changed"
    print(f"{changed} of {sum(counts.values())} status(es) {verb}")
    gone = "would be removed" if args.dry_run else "removed"
    print(f"{links} stale blocked-by link(s) of merged milestones {gone}")
    return 0


def run(args: argparse.Namespace) -> int:
    from factory_engine.trackers import create_tracker, load_tracker_config

    repo = Path(args.repo).resolve()
    try:
        if args.cmd == "close-merged":
            tracker = create_tracker(load_tracker_config(repo), repo)
            print(*(sweep(repo, tracker, dry_run=args.dry_run) or ["nothing to close"]), sep="\n")
            return 0
        if args.cmd == "rename-issues" and args.statuses:
            return _statuses(args, repo)
        if args.github:
            from factory_engine import rename_github
            from factory_engine.trackers._cli import SubprocessRunner
            from factory_engine.trackers.github import GitHubTracker

            gh = GitHubTracker(SubprocessRunner(), repo=args.github)
            rows = rename_github.rename(args.github, gh, RealShell(), args.dry_run)
        else:
            tracker = create_tracker(load_tracker_config(repo), repo)
            rows = rename_issues(repo, tracker, args.dry_run)
        for i, old, new in rows[: args.sample] if args.sample is not None else rows:
            print(f"{i}: {old} -> {new}")
        print(f"{len(rows)} title(s) {'would change' if args.dry_run else 'changed'}")
    except TrackerError as e:
        print(f"factory {args.cmd}: {e}", file=sys.stderr)
        return 1
    return 0
