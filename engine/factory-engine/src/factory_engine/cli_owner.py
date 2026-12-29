"""The owner's commands: `factory answer | resume | status | ui | watch` (D9).

`register` adds the parsers to cli.py's subparsers; `run` handles them.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory_engine import cleanup, cli_go, ledger, models, repos, ui
from factory_engine.config import load_roles
from factory_engine.context import RunContext
from factory_engine.end import cmd_end, ended, free_folders, hold_folders
from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.holdouts import store_dir, sweep
from factory_engine.intake import repo_host
from factory_engine.loader import SHIPPED, apply_off, load_merged, resolve_flow_path
from factory_engine.ports import AgentPort, Ports
from factory_engine.portset import PortSet, bind_token, dry_run
from factory_engine.questions import (
    ANSWERED,
    DEFAULT,
    FIX_ROUND,
    OPEN,
    WAIVE,
    AnswerError,
    after_answer,
    apply_answers,
    comment_answers,
    dedupe_questions,
    file_findings,
    guard_key,
    poll_answers,
    post_open,
    rebuild_never_built,
    record_answer,
    refresh_fix_offer,
    reopen_defaulted_items,
    reopen_unjudged,
    rescope_fix_rounds,
    start_fix_round,
    surfacer,
    unposted,
    unwritten,
)
from factory_engine.record import READY, RUNNING, RunRecord, engine_revision
from factory_engine.runs import (
    beyond,
    current_runs,
    find_run,
    line,
    list_runs,
    milestone_of,
    open_question,
    resume_command,
    status_json,
)
from factory_engine.schema import PARK, Flow, StepDef
from factory_engine.start import start_run
from factory_engine.stepkit.checks import environment_park
from factory_engine.store import GitRefStore, Store, StoreError
from factory_engine.trackers import (
    Tracker,
    TrackerConfig,
    TrackerError,
    create_tracker,
    load_tracker_config,
)
from factory_engine.trackers.port import IssueNotFound
from factory_engine.watch import install_plist, start_resume, watch, watch_answers

COMMANDS = (
    "answer",
    "finding",
    "resume",
    "status",
    "questions",
    "ui",
    "watch",
    "top",
    "end",
)  # `run <issue>` is routed by cli.py
COMMENT_TRACKERS = ("github", "linear", "beads")  # beans: only the local command counts


def register(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    def add(name: str, help: str) -> argparse.ArgumentParser:  # noqa: A002
        p: argparse.ArgumentParser = sub.add_parser(name, help=help)
        p.add_argument("--repo", default=".", help="the repository that holds .factory/")
        return p

    e = add("end", "end a run you dropped: stop it, keep its work, take it off the active list")
    e.add_argument("issue", help="the issue (or run id)")
    e.add_argument("--reason", required=True)
    a = add("answer", "answer a question the run asked on its issue")
    a.add_argument("issue", help="the issue (or run id)")
    a.add_argument("answer", metavar="ITEM=OPTION", help="for example stop-1=a")
    a.add_argument("--rev", required=True, help="the digest printed with the question")
    f = add("finding", "file findings of your own on a parked run and grant the fix round for them")
    f.add_argument("issue", help="the issue (or run id)")
    f.add_argument("--from", dest="source", metavar="FILE.md",
                   help="markdown: `## <blocker|major> <file[:line]> <title>` each")  # fmt: skip
    f.add_argument("--severity", help="blocker or major")
    f.add_argument("--file", action="append", default=[],
                   help="file[:line]; each further --file is touched by the fix too")  # fmt: skip
    f.add_argument("--title")
    f.add_argument("--body", default="")
    r = add("resume", "apply recorded answers, re-run the step's check and go on")
    r.add_argument("issue")
    r.add_argument("--worktree", help="the checkout the steps work in (default: the repo)")
    r.add_argument("--holdouts", help="this change's folder in the holdout store")
    r.add_argument(
        "--detach",
        action="store_true",
        help="run it in its own session, so it outlives this terminal; output goes to a log",
    )
    s = add("status", "one line per run")
    s.add_argument("issue", nargs="?")
    s.add_argument("--json", action="store_true", help="band, board and stats")
    qs = add("questions", "the questions waiting for the owner, with their options")
    qs.add_argument("--all", action="store_true", help="every repository the factory has worked in")
    qs.add_argument("--json", action="store_true", help="one JSON list, shape in the plan")
    t = add("top", "runs and open questions on one screen, answer from the keyboard")
    t.add_argument("--all", action="store_true", help="every repository the factory has worked in")
    t.add_argument("--interval", type=float, default=5.0, help="seconds between refreshes")
    t.add_argument("--once", action="store_true", help="print one plain frame and exit")
    u = add("ui", "write the run timeline and serve it on 127.0.0.1")
    u.add_argument("issue")
    u.add_argument("--port", type=int, default=0)
    u.add_argument("--no-serve", action="store_true", help="only write ui.html")
    w = add("watch", "run every factory:ready issue, one at a time (off unless called)")
    w.add_argument("--follow", action="store_true", help="keep waiting for new ready issues")
    w.add_argument("--interval", type=float, help="seconds between polls (30; 60 for --answers)")
    w.add_argument("--answers", action="store_true", help="resume stopped runs when replies land")
    w.add_argument(
        "--all", action="store_true",
        help="with --answers: every registered repository, and start its factory:ready issues",
    )  # fmt: skip
    w.add_argument(
        "--install",
        action="store_true",
        help="with --answers: write the launchd agent and print how to load it",
    )


def tracker_for(repo: Path) -> tuple[Tracker | None, TrackerConfig]:
    cfg = load_tracker_config(repo)
    try:
        return create_tracker(cfg, repo), cfg
    except TrackerError as e:  # no key, no CLI: the record still works without its mirror
        print(f"note: no tracker ({e})", file=sys.stderr)
        return None, cfg


def owner_hook(
    repo: Path,
    store: Store,
    tracker: Tracker | None = None,
    cfg: TrackerConfig | None = None,
) -> Callable[[RunRecord], RunRecord]:
    """The `after_run` every executor of a run that works on an issue must get (`factory run`,
    `factory resume` and M5's `factory go` pass it): when the run stops it posts the owner's
    question on the issue and labels it. It does nothing for a record without an issue, and it
    reads the tracker config only when there is something to post."""

    def hook(rec: RunRecord) -> RunRecord:
        if not rec.issue.get("id"):
            return rec
        t, c = (tracker, cfg) if tracker is not None and cfg is not None else tracker_for(repo)
        if t is None:
            return rec
        return surfacer(store, t, comment_answers=c.type in COMMENT_TRACKERS and bool(c.owner))(rec)

    return hook


def _comment_tracker(repo: Path) -> tuple[Tracker | None, TrackerConfig]:
    """The tracker of a registered repo, only where replies in comments count."""
    tracker, cfg = tracker_for(repo)
    return (tracker if cfg.type in COMMENT_TRACKERS else None), cfg


def listener(
    store: Store, tracker: Tracker | None, cfg: TrackerConfig
) -> Callable[[], bool] | None:
    """What an executor calls between steps to hear the owner's replies on the tracker."""
    if tracker is None or cfg.type not in COMMENT_TRACKERS or not cfg.owner:
        return None
    return lambda: poll_answers(store, tracker, cfg.owner)


def _lease_held(rec: RunRecord, repo: Path) -> bool:
    """A running record, or a stopped one a resume has claimed, whose lease names a live process
    (any process on another machine). A lease with no start time is judged by the run's log in
    `repo` too, as `status` judges it."""
    if not rec.lease or (rec.status != RUNNING and not rec.lease.get("resuming")):
        return False
    log = repo / ".factory" / "runs" / rec.run_id / "events.jsonl"
    return repos.lease_alive(rec.lease, log.stat().st_mtime if log.is_file() else None)


def default_holdouts(repo: Path, rec: RunRecord, given: Path | None) -> Path | None:
    """`--holdouts`, else the store folder the plan skill writes:
    ~/.factory/scenarios/<repo>/<slug>, when it exists."""
    if given is not None:
        return given
    slug = str((rec.plan.get("change") or {}).get("slug") or "")
    store = store_dir(repo, slug)  # named by the main checkout: `repo` may be one of its worktrees
    return store if slug and store.is_dir() else None


def mark_resume(ex: Executor, repo: Path, rec: RunRecord, why: str) -> None:
    """The owner steps in: an event for the metrics, and a ledger record the gate reads, so a
    failure it cached before now runs again (the owner may have fixed the environment)."""
    ex.events.mark("owner.resume", at=time.time(), step=rec.current, why=why)
    if slug := str((rec.plan.get("change") or {}).get("slug") or ""):
        ledger.add(repo, slug, {"t": "resume", "why": why})


def cmd_run_issue(
    repo: Path,
    ident: str,
    *,
    defs: dict[str, StepDef],
    tracker: Tracker | None,
    cfg: TrackerConfig,
    ports: Ports | None = None,
    worktree: Path | None = None,
    holdouts: Path | None = None,
    steps: tuple[Path, ...] = (),
    agent: AgentPort | None = None,
) -> int:
    """`factory run <issue>`: run what `factory go` set up, from its record and nothing else."""
    run_id, rec = find_run(repo, ident)
    repos.add(repo)
    if rec.status == "done":
        free_folders(repo, run_id)  # a stop between the end and the unlock left it locked
        if tracker is not None:  # ...or its issues as they were before the end
            from factory_engine.close import sweep_quiet  # late, as in `run`

            sweep_quiet(repo, tracker)
        print(f"{run_id}: already done")
        return 0
    if rec.status in ("blocked", PARK):
        print(f"{run_id}: {rec.status}: {rec.reason}; answer it, then: factory resume {ident}")
        return 1
    if _lease_held(rec, repo):
        print(f"{run_id}: already running (pid {rec.lease.get('pid')})", file=sys.stderr)
        return 1
    made, wanted = rec.issue.get("children") or {}, rec.plan.get("milestones") or []
    if rec.status == READY and len(made) < len(wanted):
        from factory_engine.cli_plan import checkout_path

        change = rec.plan.get("change") or rec.plan.get("legacy") or {}
        folder = checkout_path(repo, run_id)
        at = str(folder if folder.exists() else repo)
        plan = str(Path(str(change.get("planPath") or f"changes/{run_id}/plan.md")).parent)
        again = shlex.join(["factory", "go", plan, "--repo", at,
                            "--approved", str(change.get("approved") or "")])  # fmt: skip
        print(f"{run_id}: it was cut off before every issue was made; run it again (a change taken "
              f"over from version 1: its `factory adopt` instead):\n{again}")  # fmt: skip
        return 1
    if any(map(unwritten, rec.questions)):  # the last process could not note this answer
        rec = apply_answers(GitRefStore(repo, run_id), tracker)
        if rec.status in ("blocked", PARK):
            print(f"{run_id}: {rec.status}: {rec.reason}")
            return 1
    if changed := cli_go.frozen_changes(repo, rec, defs):
        print(f"refused: {run_id} is frozen at GO; " + "; ".join(changed), file=sys.stderr)
        return 1
    holdouts = default_holdouts(repo, rec, holdouts)
    store = GitRefStore(repo, run_id)
    off = frozenset(rec.off)
    flow = apply_off(load_merged(resolve_flow_path(rec.flow))[0], defs, off)
    # held until the `finally` below, also while this process still deals with a stop
    me = {**repos.lease(), "resuming": "driving"}

    def start(r: RunRecord) -> None:
        if _lease_held(r, repo) and r.lease != me:  # lost the race to another `run`
            raise LookupError(f"{run_id} is already running")
        if r.status == READY:
            r.status, r.current = RUNNING, flow.entry
        r.lease = me

    started = rec.status != READY  # a first start is no intervention; a restart is
    store.update(start)
    hold_folders(repo, run_id, worktree)
    cleanup.own_temp(repo, run_id)
    ctx = RunContext(
        repo=repo,
        run_id=run_id,
        roles=load_roles(repo),
        worktree=worktree,
        step_dirs=(repo / ".factory" / "steps", *steps, SHIPPED / "steps"),
        holdouts=holdouts,
        record_ref=f"refs/factory/{run_id}/run",
        off=frozenset(rec.off),
    )
    cli_go.refreeze_shipped(repo, store, rec, defs, EventLog(ctx.runs / "events.jsonl"))
    after = owner_hook(repo, store, tracker, cfg) if tracker is not None else None
    ex = Executor(
        flow, defs, store, ports or PortSet.real(ctx, rec.plan, defs, agent),
        EventLog(ctx.runs / "events.jsonl"), run_id=run_id, after_run=after,
        listen=listener(store, tracker, cfg),
    )  # fmt: skip
    if ports is None:
        bind_token(store, ctx)
        sweep(ctx.runs)
    issue = str(rec.issue.get("id") or "")
    if tracker is not None and issue:
        try:
            tracker.set_state(issue, "running")
        except TrackerError as e:
            print(f"note: could not label the issue running ({e})", file=sys.stderr)
    if started:
        mark_resume(ex, repo, rec, "factory run again")
    try:
        rec = ex.run(resume=True)
    finally:
        store.update(lambda r: r.lease.clear() if r.lease == me else None)
    if rec.status == "done":
        free_folders(repo, run_id)
    print(f"{run_id}: {rec.status}" + (f": {rec.reason}" if rec.status != "done" else ""))
    return 0 if rec.status == "done" else 1


def cmd_answer(repo: Path, ident: str, pair: str, rev: str, tracker: Tracker | None = None) -> int:
    run_id, _ = find_run(repo, ident)
    qid, _, key = pair.partition("=")
    store = GitRefStore(repo, run_id)
    try:
        q = record_answer(store, qid, key, rev)
    except AnswerError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    after_answer(store, tracker)
    chosen = next(o for o in q["options"] if o["key"] == key)
    print(f"recorded {qid}={key} ({chosen['label']}); next: factory resume {ident}")
    return 0


def cmd_finding(repo: Path, args: argparse.Namespace, tracker: Tracker | None = None) -> int:
    """File the owner's own findings on a parked run: the release's fix round covers them (see
    `questions.file_findings`)."""
    from factory_engine import owner_findings

    try:
        if args.source:
            found = owner_findings.parse(Path(args.source).read_text())
        elif args.file and args.severity and args.title:
            first, *more = args.file
            found = [owner_findings.finding(args.severity, first, args.title, args.body,
                                            tuple(more))]  # fmt: skip
        else:
            print(
                "refused: give --from FILE.md, or --severity, --file and --title", file=sys.stderr
            )
            return 2
    except (OSError, owner_findings.FindingError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    run_id, _ = find_run(repo, args.issue)
    try:
        ids = file_findings(GitRefStore(repo, run_id), found, tracker)
    except AnswerError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(f"filed {len(ids)} finding(s) ({', '.join(ids)}) and granted the fix round for them; "
          f"next: factory resume {args.issue}")  # fmt: skip
    return 0


def parked_on(repo: Path, run_id: str) -> str:
    """The engine the run last ended on, from its event log ("" when it never ended)."""
    last = ""
    try:
        with (repo / ".factory" / "runs" / run_id / "events.jsonl").open() as log:
            for ln in log:
                if '"run.end"' in ln:
                    last = str(json.loads(ln).get("engine") or "")
    except (OSError, ValueError):
        return ""
    return last


def retry_on_new_engine(repo: Path, run_id: str, store: Store, rec: RunRecord) -> str:
    """A park the owner has not answered, on an older engine: the new engine is the fix, so its
    retry option is taken without asking. Once per engine: the retry ends on the new one."""
    q, now = open_question(rec), engine_revision()
    was = parked_on(repo, run_id)
    retry = next((o for o in (q or {}).get("options", []) if o.get("action") == "retry"), None)
    if q is None or retry is None or not was or was == now or guard_key(rec, q) in rec.defaulted:
        return ""  # a default already went on this stop: one per stop, whichever comes first
    if q.get("never") or any(o["action"] in (FIX_ROUND, WAIVE) for o in q["options"]):
        return ""  # the owner's real choices (a paid round, shipping without a requirement)
    try:
        record_answer(store, q["id"], retry["key"], q["digest"], by=DEFAULT)
    except AnswerError:
        return ""

    def mark(r: RunRecord) -> None:
        r.defaulted.append(guard_key(r, q))
        next(x for x in r.questions if x["id"] == q["id"])["engine"] = True

    store.update(mark)
    return f"{run_id}: engine {was} -> {now}: took {q['id']}={retry['key']} ({retry['label']})"


def _tracker_gone(rec: RunRecord, tracker: Tracker | None) -> str:
    """The park reason when the tracker no longer holds a record the run record names (a worktree
    or tracker cleanup removed them), else "". A tracker that cannot answer is not a reason."""
    if tracker is None or not rec.issue.get("id"):
        return ""
    named = {str(rec.issue["id"]): "run"}
    named |= {str(c): str(m) for m, c in (rec.issue.get("children") or {}).items()}
    gone = []
    try:
        tracker.probe()
        for ident, what in named.items():
            try:
                tracker.get(ident)
            except IssueNotFound:
                gone.append(f"{ident} ({what})")
    except TrackerError as e:
        print(f"note: could not check the tracker's records ({e})", file=sys.stderr)
        return ""
    if not gone:
        return ""
    return (
        f"tracker: the run record names records the tracker no longer holds: {', '.join(gone)}; "
        "recreate them or restore the tracker, then `factory resume`"
    )


def cmd_resume(
    repo: Path,
    ident: str,
    *,
    defs: dict[str, StepDef],
    tracker: Tracker | None,
    cfg: TrackerConfig,
    ports: Ports | None = None,
    flow: Flow | None = None,
    worktree: Path | None = None,
    holdouts: Path | None = None,
    steps: tuple[Path, ...] = (),
) -> int:
    """Take a stopped run up again. The run is claimed first, in the write that checks nobody else
    holds it, so a watcher's resume and a manual one never both answer, repair or drive it."""
    run_id, _ = find_run(repo, ident)
    store = GitRefStore(repo, run_id)
    # `resuming`: the claim counts before the record says running. It says `answers` until this
    # resume has taken them, then `driving`: from then on a later one may hear new ones
    me = {**repos.lease(), "resuming": "answers"}

    def hold(r: RunRecord) -> None:
        if _lease_held(r, repo) and r.lease != me:
            raise LookupError(f"already running (pid {r.lease.get('pid')})")
        r.lease = dict(me)  # whole: a dead engine's start time never sits beside this pid

    try:
        store.update(hold)
    except LookupError as e:
        # answers still reach a run its engine drives; another resume sees to them itself
        if not (rec := store.load()) or rec.lease.get("resuming") != "answers":
            _take_answers(repo, run_id, store, tracker, cfg)
        print(f"{run_id}: {e.args[0]}", file=sys.stderr)
        return 1
    code, going = 1, False

    def release(r: RunRecord) -> None:
        nonlocal going
        if not (mine := repos.same_holder(r.lease, me)) or not going or r.status != RUNNING:
            going = False
            if mine:
                r.lease.clear()

    try:
        # again when a refused resume's answer set the run going after this one had judged it
        for _ in range(3):
            going = False
            rec = _take_answers(repo, run_id, store, tracker, cfg)
            store.update(lambda r: r.lease.update(resuming="driving"))
            code = _resume_claimed(repo, ident, run_id, rec, store, defs, tracker, cfg, ports,
                                   flow, worktree, holdouts, steps)  # fmt: skip
            going = True
            store.update(release)
            if not going:
                break
        return code
    finally:
        going = False
        store.update(release)


def _take_answers(
    repo: Path, run_id: str, store: GitRefStore, tracker: Tracker | None, cfg: TrackerConfig
) -> RunRecord:
    """The owner's answers and the state of the questions; drives nothing."""
    if (rec := store.load()) is None:
        raise LookupError(f"no run `{run_id}` in {repo}")
    issue = str(rec.issue.get("id") or "")
    by_comment = tracker is not None and cfg.type in COMMENT_TRACKERS
    if tracker is not None and issue and unposted(rec):
        # a stop between posting a question and writing that down: its replies are read below
        rec = post_open(store, tracker, comment_answers=by_comment and bool(cfg.owner)) or rec
    if tracker is not None and issue and by_comment:
        if not cfg.owner:
            print("note: no `owner:` under `tracker:` in factory.yaml; comment answers are ignored")
        done, refused = comment_answers(store, tracker, issue, cfg.owner)
        for d in done:
            print(f"recorded from the issue: {d}")
        for m in refused:
            print(f"refused: {m}", file=sys.stderr)
    if n := reopen_defaulted_items(store):
        print(f"{run_id}: {n} item questions an older engine accepted by default are asked again")
        if tracker is not None and issue:
            post_open(store, tracker, comment_answers=by_comment and bool(cfg.owner))
    if n := dedupe_questions(store):
        print(f"{run_id}: {n} earlier question(s) about the same step are replaced by its newest")
        if tracker is not None and issue:
            post_open(store, tracker, comment_answers=by_comment and bool(cfg.owner))
    if n := refresh_fix_offer(store):
        print(
            f"{run_id}: {n} open question(s) about the release's findings now offer "
            "one more fix round"
        )
        if tracker is not None and issue:
            post_open(store, tracker, comment_answers=by_comment and bool(cfg.owner))
    if n := rescope_fix_rounds(store):
        print(f"{run_id}: {n} granted fix round(s) now cover only what their own question covers")
    if n := reopen_unjudged(store):
        print(f"{run_id}: {n} finding(s) closed before a review saw the fix are open again")
        if tracker is not None and issue:
            post_open(store, tracker, comment_answers=by_comment and bool(cfg.owner))
    rec = apply_answers(store, tracker)
    if rec.status == PARK and (moved := retry_on_new_engine(repo, run_id, store, rec)):
        print(moved)
        after_answer(store, tracker)
        rec = apply_answers(store, tracker)
    return rec


def _resume_claimed(
    repo: Path,
    ident: str,
    run_id: str,
    rec: RunRecord,
    store: GitRefStore,
    defs: dict[str, StepDef],
    tracker: Tracker | None,
    cfg: TrackerConfig,
    ports: Ports | None,
    flow: Flow | None,
    worktree: Path | None,
    holdouts: Path | None,
    steps: tuple[Path, ...],
) -> int:
    issue = str(rec.issue.get("id") or "")
    holdouts = default_holdouts(repo, rec, holdouts)
    for drift in models.resume_notes(rec.plan):
        print(f"note: {drift}")
    if rec.status == READY:
        print(f"{run_id}: not started: factory run {ident}")
        return 1
    if rec.status != "done" and (why := _tracker_gone(rec, tracker)):

        def park(r: RunRecord) -> None:
            r.status, r.reason = PARK, why

        store.update(park)
        print(f"{run_id}: parked: {why}")
        return 1
    if rec.status == PARK and not (environment_park(rec.reason) and not open_question(rec)):
        print(f"{run_id}: parked: {rec.reason}")
        if q := open_question(rec):
            print(f"answer it first: factory answer {ident} {q['id']}=<option> --rev {q['digest']}")
        return 1
    if rec.status == "done":
        free_folders(repo, run_id)  # a stop between the end and the unlock left it locked
        print(f"{run_id}: already done")
        return 0
    if tasks := rebuild_never_built(store):
        names = ", ".join(tasks)
        print(f"{run_id}: {names} built nothing and is built now, before the release")
    if start_fix_round(store):
        print(f"{run_id}: the granted fix round starts: the release goes back to its reviews")
    return _resume_run(repo, ident, run_id, rec, store, issue, defs, tracker, cfg, ports,
                       flow, worktree, holdouts, steps)  # fmt: skip


def _resume_run(
    repo: Path,
    ident: str,
    run_id: str,
    rec: RunRecord,
    store: Store,
    issue: str,
    defs: dict[str, StepDef],
    tracker: Tracker | None,
    cfg: TrackerConfig,
    ports: Ports | None,
    flow: Flow | None,
    worktree: Path | None,
    holdouts: Path | None,
    steps: tuple[Path, ...],
) -> int:
    hold_folders(repo, run_id, worktree)
    cleanup.own_temp(repo, run_id)
    ctx = RunContext(
        repo=repo,
        run_id=run_id,
        roles=load_roles(repo),
        worktree=worktree,
        step_dirs=(repo / ".factory" / "steps", *steps, SHIPPED / "steps"),
        holdouts=holdouts,
        record_ref=f"refs/factory/{run_id}/run",
        off=frozenset(rec.off),
    )
    cli_go.refreeze_shipped(repo, store, rec, defs, EventLog(ctx.runs / "events.jsonl"))
    flow = apply_off(flow or load_merged(resolve_flow_path(rec.flow))[0], defs, ctx.off)
    after = owner_hook(repo, store, tracker, cfg) if tracker is not None else None
    ex = Executor(
        flow, defs, store, ports or PortSet.real(ctx, rec.plan, defs),
        EventLog(ctx.runs / "events.jsonl"), run_id=run_id, after_run=after,
        listen=listener(store, tracker, cfg),
    )  # fmt: skip
    if ports is None:
        bind_token(store, ctx)
        sweep(ctx.runs)
    if tracker is not None and issue:
        try:
            tracker.set_state(issue, "running")
        except TrackerError as e:
            print(f"note: could not label the issue running ({e})", file=sys.stderr)
    mark_resume(ex, repo, rec, "factory resume")
    rec = ex.run(resume=True)
    if rec.status == "done":
        free_folders(repo, run_id)
    print(f"{run_id}: {rec.status}" + (f": {rec.reason}" if rec.status != "done" else ""))
    return 0 if rec.status == "done" else 1


def cmd_status(repo: Path, ident: str | None, as_json: bool, now: float | None = None) -> int:
    now = now or time.time()
    try:
        runs = list_runs(repo)
    except StoreError as e:  # not "no runs"
        print(f"unknown: {e}", file=sys.stderr)
        return 1
    if ident:
        runs = [
            (i, r) for i, r in runs
            if ident in (i, str(r.issue.get("id") or "")) or i.startswith(f"{ident}/")
        ]  # fmt: skip
    else:
        runs = current_runs(runs)
    if as_json:
        print(json.dumps(status_json(repo, runs, now), indent=1))
    else:
        project = repo.resolve().name
        for i, r in runs:
            print(line(project, i, r, now, resume_command(repo, i, r), beyond(repo, i, r)))
    return 0


def _question_rows(repo: Path) -> list[dict[str, Any]]:
    """Every question of the repo's runs that waits for the owner: open ones, and ones the engine
    decided by default that no owner has confirmed (`defaulted` says which option it took)."""
    cfg = load_tracker_config(repo)
    base = f"https://github.com/{cfg.repo}/issues/" if cfg.type == "github" and cfg.repo else ""
    rows = []
    for run_id, rec in current_runs(list_runs(repo)):
        for q in rec.questions:
            taken = q["status"] == ANSWERED and q.get("by") == DEFAULT and not q.get("confirmed")
            if q["status"] != OPEN and not taken:
                continue
            where = str(q.get("issue") or rec.issue.get("id") or "")
            rows.append({
                "repo": str(repo.resolve()), "run": run_id,
                "issue": str(rec.issue["id"]) if rec.issue.get("id") else None,
                "questionIssue": str(q["issue"]) if q.get("issue") else None,
                "id": q["id"], "digest": q["digest"], "text": q["text"], "reason": q["reason"],
                "step": q["step"], "milestone": milestone_of(run_id) or None,
                "options": [{k: o[k] for k in ("key", "label", "leads", "recommended", "why")}
                            for o in q["options"]],
                "defaulted": {"key": q["answer"], "by": DEFAULT} if taken else None,
                "url": f"{base}{where}" if base and where else None,
            })  # fmt: skip
    return rows


def cmd_questions(repo: Path, every: bool, as_json: bool) -> int:
    rows = []
    for r in repos.read() if every else [repo]:
        if (r / ".git").exists():
            rows += _question_rows(r)
    if as_json:
        print(json.dumps(rows, indent=1))
        return 0
    for row in rows:
        print(f"{Path(row['repo']).name} {row['run']} {row['id']}: {row['text']}")
        if row["reason"]:
            print(f"  why you: {row['reason']}")
        for o in row["options"]:
            star = " (recommended)" if o["recommended"] else ""
            print(f"  {o['key']}{star}: {o['label']}. Leads to: {o['leads']}")
        cmd = f"factory answer {row['issue'] or row['run']} {row['id']}=<option>"
        print(f"  answer: {cmd} --rev {row['digest']} --repo {row['repo']}")
        if row["defaulted"]:
            print(f"  taken by default: {row['defaulted']['key']}")
        if row["url"]:
            print(f"  {row['url']}")
        print()
    return 0


def cmd_ui(repo: Path, ident: str, port: int, serve: bool) -> int:
    run_id, rec = find_run(repo, ident)
    out = ui.write(repo, run_id, rec)
    print(out)
    if not serve:
        return 0
    server = ui.serve(out.parent, port)
    print(f"http://127.0.0.1:{server.server_address[1]}/  (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _plan_issue(repo: Path, tracker: Tracker, issue: str) -> int:
    """An issue GO never set up (a fuzz finding, a hand-filed one) goes through planning and its
    approval path first; the watcher parks it with a pointer once the plan landed."""
    slug = f"issue-{re.sub(r'[^a-z0-9]+', '-', issue.lower()).strip('-')}"
    row = tracker.get(issue)
    with tempfile.TemporaryDirectory() as tmp:
        ref = (
            row.url if re.fullmatch(r"https://[^/\s]+/[^/\s]+/[^/\s]+/issues/\d+", row.url) else ""
        )
        if not ref:
            file = Path(tmp) / "issue.md"
            file.write_text(f"# {row.title}\n\n{row.body}\n")
            ref = str(file)
        code = subprocess.run(
            [sys.executable, "-m", "factory_engine.cli", "plan", "--issue", ref, "--slug", slug,
             "--repo", str(repo)]
        ).returncode  # fmt: skip
    if code == 0:
        tracker.block(
            issue, f"planned as changes/{slug} (branch plan/{slug}): approve it with the "
            "`factory go` line `factory plan` printed"
        )  # fmt: skip
    return code


def sweep_ready(
    repo_list: list[Path],
    running: dict[tuple[str, str], Any],
    told: dict[tuple[str, str], str],
    tracker_of: Callable[[Path], Tracker | None] = lambda r: tracker_for(r)[0],
    start: Callable[[Path, str], tuple[str, str, Any]] = start_run,
) -> list[tuple[Path, str]]:
    """One pass of `watch --all`: each registered repository's ready issues go through the same
    `watch` logic (duplicate-work gate, merged fix to verify-only), but the run is started detached,
    so one long run never blocks the loop or another repository. An issue GO never set up is left
    to the owner's approval; a run still alive or failing preflight is not started again."""
    out: list[tuple[Path, str]] = []
    for repo in repo_list:
        tracker = tracker_of(repo) if (repo / ".git").exists() else None
        if tracker is None:
            continue

        def go(issue: str, repo: Path = repo) -> int:
            key = (str(repo), issue)
            if (p := running.get(key)) is not None and p.poll() is None:
                return 1
            try:
                find_run(repo, issue)
            except LookupError:
                return 1  # not planned and approved yet: the owner's gate
            state, line, proc = start(repo, issue)
            if state == "started":
                running[key] = proc
                return 0
            if told.get(key) != line:  # say a refusal once, not every round
                told[key] = line
                print(f"watch: {repo.name} {issue}: {line}", flush=True)
            return 1

        def verify(issue: str, repo: Path = repo, tracker: Tracker = tracker) -> None:
            from factory_engine.cli_verify_issue import verify_issue

            verify_issue(repo, issue, tracker, repo_host(repo))

        try:
            got = watch(tracker, go, host=repo_host(repo), verify_only=verify)
        except TrackerError:
            continue
        out += [(repo, i) for i in got]
    return out


def cmd_watch(repo: Path, tracker: Tracker, follow: bool, interval: float) -> int:
    def go(issue: str) -> int:  # GO is the owner's gate; the watcher runs what GO set up
        try:
            find_run(repo, issue)
        except LookupError:
            return _plan_issue(repo, tracker, issue)
        return subprocess.run(
            [sys.executable, "-m", "factory_engine.cli", "run", issue, "--repo", str(repo)]
        ).returncode

    host = repo_host(repo)

    def verify_only(issue: str) -> None:  # a merged PR fixed it: check it, build nothing
        from factory_engine.cli_verify_issue import verify_issue

        verify_issue(repo, issue, tracker, host)

    try:
        started = watch(tracker, go, follow=follow, interval=interval, host=host,
                        verify_only=verify_only)  # fmt: skip
    except KeyboardInterrupt:
        return 0
    except TrackerError as e:
        print(f"watch: {e}", file=sys.stderr)
        return 2
    print(f"watch: {len(started)} issue(s) run" + (": " + ", ".join(started) if started else ""))
    return 0


def run(args: argparse.Namespace, load_defs: Callable[[], dict[str, StepDef]]) -> int:
    """The command, with the close sweep before it and, for a resume, after it (a release that
    merged since the last visit closes its run and milestone issues)."""
    from factory_engine.close import sweep_quiet

    repo = Path(args.repo).resolve()
    visits = args.cmd in ("status", "resume", "questions") or (
        args.cmd == "watch" and not args.install
    )
    if visits:
        every = args.cmd == "questions" and args.all
        for r in repos.read() if every else [repo]:
            sweep_quiet(r)
    rc = _run(args, load_defs)
    if args.cmd == "resume":
        sweep_quiet(repo)
    return rc


def _run(args: argparse.Namespace, load_defs: Callable[[], dict[str, StepDef]]) -> int:
    repo = Path(args.repo).resolve()
    if args.cmd in ("resume", "run") and not getattr(args, "dry_run", False):
        ident = args.issue if args.cmd == "resume" else args.flow
        if why := ended(repo, find_run(repo, ident)[0]):
            print(f"{ident}: ended: {why}")
            return 1
    match args.cmd:
        case "end":
            return cmd_end(repo, args.issue, args.reason, tracker_for(repo)[0])
        case "answer":
            return cmd_answer(repo, args.issue, args.answer, args.rev, tracker_for(repo)[0])
        case "finding":
            return cmd_finding(repo, args, tracker_for(repo)[0])
        case "status":
            return cmd_status(repo, args.issue, args.json)
        case "questions":
            return cmd_questions(repo, args.all, args.json)
        case "top":
            from factory_engine.top import cmd_top

            return cmd_top(repo, args.all, args.interval, args.once)
        case "ui":
            return cmd_ui(repo, args.issue, args.port, not args.no_serve)
        case "run" if getattr(args, "dry_run", False):  # read-only: no lease, no state, no steps
            run_id, rec = find_run(repo, args.flow)
            given = Path(args.holdouts).resolve() if args.holdouts else None
            extra = tuple(Path(d) for d in args.steps)
            ctx = RunContext(
                repo=repo, run_id=run_id, roles=load_roles(repo),
                worktree=Path(args.worktree).resolve() if args.worktree else None,
                step_dirs=(repo / ".factory" / "steps", *extra, SHIPPED / "steps"),
                holdouts=default_holdouts(repo, rec, given),
                record_ref=f"refs/factory/{run_id}/run",
            )  # fmt: skip
            flow = load_merged(resolve_flow_path(rec.flow))[0]
            print(*dry_run(flow, load_defs(), ctx), sep="\n")
            return 0
        case "run":
            tracker, cfg = tracker_for(repo)
            return cmd_run_issue(
                repo, args.flow, defs=load_defs(), tracker=tracker, cfg=cfg,
                worktree=Path(args.worktree).resolve() if args.worktree else None,
                holdouts=Path(args.holdouts).resolve() if args.holdouts else None,
                steps=tuple(Path(d) for d in args.steps),
            )  # fmt: skip
        case "resume" if args.detach:
            run_id, rec = find_run(repo, args.issue)
            if _lease_held(rec, repo):
                print(f"{run_id}: already running (pid {rec.lease.get('pid')})", file=sys.stderr)
                return 1
            if args.worktree or args.holdouts or args.steps:
                print("refused: --detach takes no --worktree, --holdouts or --steps",
                      file=sys.stderr)  # fmt: skip
                return 2
            proc = start_resume(repo, args.issue)
            log = repo / ".factory" / "logs" / f"resume-{args.issue}.log"
            print(f"resuming {args.issue} on its own (pid {getattr(proc, 'pid', '?')}), log {log}")
            return 0
        case "resume":
            tracker, cfg = tracker_for(repo)
            return cmd_resume(
                repo, args.issue, defs=load_defs(), tracker=tracker, cfg=cfg,
                worktree=Path(args.worktree).resolve() if args.worktree else None,
                holdouts=Path(args.holdouts).resolve() if args.holdouts else None,
                steps=tuple(Path(d) for d in args.steps),
            )  # fmt: skip
        case "watch" if args.install:
            plist = install_plist(Path(shutil.which("factory") or sys.argv[0]).resolve())
            print(f"wrote {plist}\nload it once:\nlaunchctl bootstrap gui/{os.getuid()} {plist}")
            return 0
        case "watch" if args.answers:
            running: dict[tuple[str, str], Any] = {}
            told: dict[tuple[str, str], str] = {}
            try:
                watch_answers(
                    _comment_tracker, registry=repos.read, interval=args.interval or 60.0,
                    also=(lambda: sweep_ready(repos.read(), running, told)) if args.all else None,
                )  # fmt: skip
            except KeyboardInterrupt:
                pass
            return 0
        case _:
            tracker, _ = tracker_for(repo)
            if tracker is None:
                print("watch needs a tracker", file=sys.stderr)
                return 2
            return cmd_watch(repo, tracker, args.follow, args.interval or 30.0)
