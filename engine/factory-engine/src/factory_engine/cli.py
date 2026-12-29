"""`factory validate | graph | walk | run`. Exit code 2 means the flow is invalid."""

from __future__ import annotations

import argparse
import sys
import time
from contextlib import nullcontext
from pathlib import Path

import yaml

from factory_engine import (
    calibrate,
    cleanup,
    cli_doctor,
    cli_evidence,
    cli_go,
    cli_heavy,
    cli_owner,
    cli_plan,
    cli_style,
    cli_verify,
    close,
    leftovers,
    sleepguard,
)
from factory_engine.config import load_roles, stations_off
from factory_engine.context import RunContext
from factory_engine.end import free_folders, hold_folders
from factory_engine.events import EventLog
from factory_engine.executor import Executor, walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.graph import mermaid
from factory_engine.holdouts import sweep
from factory_engine.loader import (
    SHIPPED,
    apply_off,
    load_merged,
    load_stepdefs,
    resolve_flow_path,
)
from factory_engine.pin import PINNED, check_pin
from factory_engine.portset import PortSet, bind_token, dry_run
from factory_engine.record import RunRecord
from factory_engine.schema import SchemaError, StepDef
from factory_engine.settings import launched_from
from factory_engine.store import GitRefStore
from factory_engine.validator import validate_file


def _defs(extra: list[str]) -> dict[str, StepDef]:
    return load_stepdefs(SHIPPED / "steps", *(Path(d) for d in extra))


def _run(args: argparse.Namespace, defs: dict[str, StepDef]) -> int:
    path = resolve_flow_path(args.flow)
    repo = Path(args.repo).resolve()
    run_id = args.run_id or f"{path.stem}-{time.strftime('%Y%m%dT%H%M%S')}"
    cleanup.own_temp(repo, run_id)  # before the context copies the environment
    ctx = RunContext(
        repo=repo,
        run_id=run_id,
        roles=load_roles(repo),
        worktree=Path(args.worktree).resolve() if args.worktree else None,
        step_dirs=(repo / ".factory" / "steps", *(Path(d) for d in args.steps), SHIPPED / "steps"),
        holdouts=Path(args.holdouts).resolve() if args.holdouts else None,
        record_ref=f"refs/factory/{run_id}/run",
        off=stations_off(repo),
    )
    flow = apply_off(load_merged(path)[0], defs, ctx.off)
    if args.dry_run:
        print(*dry_run(flow, defs, ctx), sep="\n")
        return 0
    plan = yaml.safe_load(Path(args.plan).read_text()) if args.plan else {}
    store = GitRefStore(repo, run_id)
    events = EventLog(ctx.runs / "events.jsonl")
    ex = Executor(flow, defs, store, PortSet.real(ctx, plan, defs), events, run_id=run_id,
                  after_run=cli_owner.owner_hook(repo, store))  # fmt: skip
    ex.start(plan, {"id": args.issue} if args.issue else None)
    store.update(lambda r: setattr(r, "off", sorted(ctx.off)))
    hold_folders(repo, run_id, ctx.worktree)
    bind_token(store, ctx)
    sweep(ctx.runs)
    rec = ex.run(resume=True)
    if rec.status == "done":
        free_folders(repo, run_id)
    _report(rec)
    return 0 if rec.status == "done" else 1


def _report(rec: RunRecord) -> None:
    print(f"{rec.run_id}: {rec.status}")
    if rec.reason and rec.status != "done":
        print(f"{rec.status}: {rec.reason}")
    for item in rec.items:
        print(f"item: {item['step']}: {item['reason']}")


def main(argv: list[str] | None = None) -> int:
    leftovers.mark()  # what this process starts may be stopped with its worktree
    ap = argparse.ArgumentParser(prog="factory")
    ap.add_argument("--steps", action="append", default=[], metavar="DIR",
                    help="extra step definition directory (repeatable)")  # fmt: skip
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="check flows").add_argument("flows", nargs="+")
    sub.add_parser("graph", help="print a Mermaid flowchart").add_argument("flow")
    w = sub.add_parser("walk", help="run a flow against scripted outcomes")
    w.add_argument("flow")
    w.add_argument("--script", required=True, help="YAML with `outcomes` per step and a `plan`")
    r = sub.add_parser("run", help="run a flow with real agents (or --dry-run it)")
    r.add_argument("flow", help="a flow name or file, or the issue (or run id) `factory go` set up")
    r.add_argument("--dry-run", action="store_true", help="print the planned commands, run nothing")
    r.add_argument("--repo", default=".", help="the repository that holds .factory/")
    r.add_argument("--run-id", help="default: <flow>-<timestamp>")
    r.add_argument("--issue", help="the tracker issue: a stopped run asks its question there")
    r.add_argument("--plan", help="YAML file with the plan the flow reads")
    r.add_argument("--worktree", help="the checkout the steps work in (default: the repo)")
    r.add_argument("--holdouts", help="this change's folder in the holdout store")
    m = sub.add_parser("metrics", help="cost, human interventions and the fate of the release PR")
    m.add_argument("--repo", default=".")
    m.add_argument("--since", metavar="DATE", help="only runs that went GO on or after YYYY-MM-DD")
    m.add_argument("--last", type=int, default=10, metavar="N",
                   help="judge a step's yield on its last N visits (default 10)")  # fmt: skip
    m.add_argument("--json", action="store_true")
    i = sub.add_parser("improve", help="rank failure patterns across runs; --propose drafts fixes")
    i.add_argument("--repo", default=".")
    i.add_argument("--since", metavar="DATE", help="only runs that went GO on or after YYYY-MM-DD")
    i.add_argument("--json", action="store_true")
    i.add_argument("--propose", type=int, default=0, metavar="N", help="draft a fix for the top N")
    pr = sub.add_parser("prune", help="list expired notes, gone-code and duplicate open items")
    pr.add_argument("--repo", default=".")
    pr.add_argument("--apply", action="store_true", help="write `pruned` ledger records")
    sw = sub.add_parser("sweep", help="drift sweep: review the whole repo at HEAD, write a report")
    sw.add_argument("--repo", default=".")
    sw.add_argument("--issue", action="store_true", help="also write input text for `factory plan`")
    sa = sub.add_parser("sample", help="sampled PRs the owner has not read yet; --done closes one")
    sa.add_argument("--repo", default=".")
    sa.add_argument("--days", type=int, default=30)
    sa.add_argument("--done", metavar="PR", help="label the PR factory:sampled")
    sa.add_argument("--clean", action="store_true", help="with --done: no misses found")
    mi = sub.add_parser(
        "miss", help="file an `Add a check` issue for something a sampled PR missed"
    )
    mi.add_argument("pr")
    mi.add_argument("what", help="what was missed")
    mi.add_argument("--repo", default=".")
    mi.add_argument("--level", choices=("lint", "types", "test", "runtime", "prose"))
    mi.add_argument("--reason", help="level prose: why no check can catch it")
    ca = sub.add_parser("check-added", help="optional: pin the closure check for an issue")
    ca.add_argument("issue")
    ca.add_argument("check", help="the command that fails on the miss and passes on main")
    ca.add_argument("--file", action="append", default=[], help="a file of the check (repeatable)")
    ca.add_argument("--repo", default=".")
    wk = sub.add_parser(
        "weekly", help="Friday pass: prune, upkeep, metrics, top-5 issues, closures"
    )
    wk.add_argument("--repo", default=".")
    cli_owner.register(sub)
    cli_go.add_parsers(sub)
    cli_plan.add_parsers(sub)
    cli_verify.add_parsers(sub)
    cli_doctor.add_parsers(sub)
    sub.add_parser("old-runs", help="unfinished runs that still need an old reader; reads only")
    cli_evidence.add_parsers(sub)
    close.add_parsers(sub)
    cleanup.add_parsers(sub)
    cli_heavy.add_parsers(sub)
    cli_style.add_parsers(sub)
    calibrate.add_parsers(sub)
    args = ap.parse_args(argv)
    if args.cmd in PINNED and (refusal := check_pin(Path(getattr(args, "repo", ".")).resolve())):
        print(f"refused: {refusal}", file=sys.stderr)
        return 2
    if sleepguard.wanted(args.cmd, bool(getattr(args, "then_go", False))):
        sleepguard.hold()  # a sleeping laptop freezes the whole run

    # the checkout the owner launched from holds the settings, whatever commit the run builds on
    repo = getattr(args, "repo", None)
    with launched_from(Path(repo).resolve()) if repo else nullcontext():
        return _dispatch(args)


def _dispatch(args: argparse.Namespace) -> int:
    try:
        if args.cmd == "style":
            return cli_style.run(args.port, args.name, args.out, Path(args.cwd), args.script)
        if args.cmd == "evidence-prune":
            return cli_evidence.run(args)
        if args.cmd in ("close-merged", "rename-issues"):
            return close.run(args)
        if args.cmd == "heavy":
            return cli_heavy.run(args)
        if args.cmd == "clean":
            return cleanup.cmd_clean(args)
        if args.cmd == "calibrate":
            return calibrate.cmd(args)
        if args.cmd == "old-runs":
            from factory_engine import old_runs

            return old_runs.main(Path.cwd())
        if args.cmd == "doctor":
            return cli_doctor.run(args.port, Path(args.cwd))
        if args.cmd in cli_verify.COMMANDS:
            return cli_verify.dispatch(args)
        if args.cmd == "metrics":
            from factory_engine.metrics import cmd_metrics

            return cmd_metrics(Path(args.repo).resolve(), args.since, args.json, last=args.last)
        if args.cmd in ("sample", "miss"):
            from factory_engine import sample

            repo = Path(args.repo).resolve()
            try:
                if args.cmd == "sample":
                    return sample.cmd_sample(repo, args.days, args.done, args.clean)
                tracker = cli_go.open_tracker(repo)
                if tracker is None:
                    return 2
                return sample.cmd_miss(repo, args.pr, args.what, args.level, args.reason, tracker)
            except sample.SampleError as e:
                print(f"factory {args.cmd}: {e}", file=sys.stderr)
                return 2
        if args.cmd == "check-added":
            from factory_engine import sample as _sample

            return _sample.cmd_check(Path(args.repo).resolve(), args.issue, args.check, args.file)
        if args.cmd == "weekly":
            from factory_engine.weekly import cmd_weekly

            return cmd_weekly(Path(args.repo).resolve())
        if args.cmd == "prune":
            from factory_engine.prune import prune

            try:
                return prune(Path(args.repo).resolve(), args.apply)
            except OSError as e:  # a ledger git cannot read or list is not "nothing to prune"
                print(f"prune: {e}", file=sys.stderr)
                return 2
        if args.cmd == "sweep":
            from factory_engine.sweep import cmd_sweep

            return cmd_sweep(Path(args.repo).resolve(), args.issue)
        if args.cmd == "improve":
            from factory_engine.improve import cmd_improve

            return cmd_improve(Path(args.repo).resolve(), args.since, args.json, args.propose)
        if args.cmd in cli_owner.COMMANDS:
            return cli_owner.run(args, lambda: _defs(args.steps))
        if args.cmd == "run" and not resolve_flow_path(args.flow).is_file():
            if args.plan:  # an issue runs the plan GO froze into its record
                print("refused: `run <issue>` takes its plan from the GO record", file=sys.stderr)
                return 2
            return cli_owner.run(args, lambda: _defs(args.steps))
        defs = _defs(args.steps)
        if args.cmd in cli_go.COMMANDS:
            return cli_go.dispatch(args, defs)
        if args.cmd in cli_plan.COMMANDS:
            return cli_plan.dispatch(args, defs)
        if args.cmd == "validate":
            bad = False
            for ref in args.flows:
                path = resolve_flow_path(ref)
                problems = validate_file(path, defs)
                bad |= bool(problems)
                print(*problems, sep="\n") if problems else print(f"{path}: ok")
            return 2 if bad else 0

        if args.cmd == "run":
            problems = validate_file(resolve_flow_path(args.flow), defs)
            if problems:
                print(*problems, sep="\n", file=sys.stderr)
                return 2
            return _run(args, defs)

        path = resolve_flow_path(args.flow)
        if args.cmd == "graph":
            print(mermaid(load_merged(path)[0], defs), end="")
            return 0

        problems = validate_file(path, defs)
        if problems:
            print(*problems, sep="\n", file=sys.stderr)
            return 2
        ports, plan = ScriptedPorts.from_file(Path(args.script))
        rec, trail = walk(load_merged(path)[0], defs, ports.ports, plan)
        print(" > ".join(trail), "->", rec.status)
        if rec.reason and rec.status != "done":
            print(f"{rec.status}: {rec.reason}")
        for item in rec.items:
            print(f"item: {item['step']}: {item['reason']}")
        return 0 if rec.status == "done" else 1
    except (SchemaError, LookupError) as e:
        print(f"{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
