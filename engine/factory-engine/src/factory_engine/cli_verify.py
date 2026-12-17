"""`factory verify-setup` and `factory fuzz`: the runtime-verification layer's two commands.

Both run a one-step flow in a worktree the command makes under `.factory/runs/<id>/wt`, so the
owner's checkout is never touched. `verify-setup` commits the skill folder (and only it) on a
branch and opens one PR (`--no-pr` stops at the commit). `fuzz` files each accepted regression as
an issue in the configured tracker and fixes nothing. See stepkit/verify_skill for what code checks.
"""

from __future__ import annotations

import shutil
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_engine.config import DEFAULT_ROLES, load_roles
from factory_engine.context import RunContext
from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs, resolve_flow_path
from factory_engine.ports import AgentPort
from factory_engine.portset import PortSet
from factory_engine.profiles import VERIFY_SKILL
from factory_engine.record import RunRecord
from factory_engine.stepkit import verify_skill as vs
from factory_engine.stepkit.kit import RealShell, Shell
from factory_engine.store import MemoryStore
from factory_engine.trackers import Tracker, TrackerError
from factory_engine.validator import validate_file

COMMANDS = ("verify-setup", "fuzz", "verify-issue")
DEFAULT_MINUTES = 10


def add_parsers(sub: Any) -> None:
    v = sub.add_parser(
        "verify-setup", help="write the repo's verify skill and feature map, prove it"
    )
    v.add_argument("--repo", default=".")
    v.add_argument("--no-pr", action="store_true", help="stop at the commit on a branch")
    v.add_argument("--force", action="store_true", help="write it again over an existing skill")
    vi = sub.add_parser("verify-issue", help="check an issue a merged PR fixed, without building")
    vi.add_argument("issue", help="the tracker issue id")
    vi.add_argument("--repo", default=".")
    f = sub.add_parser("fuzz", help="drive a release build like a user, file the regressions")
    f.add_argument("--repo", default=".")
    f.add_argument("--ref", default="HEAD", help="the release build (a tag, branch or sha)")
    f.add_argument("--minutes", type=int, default=DEFAULT_MINUTES, help="the agent's time budget")


def dispatch(args: Any) -> int:
    repo = Path(args.repo).resolve()
    if args.cmd == "verify-issue":
        from factory_engine.cli_go import open_tracker
        from factory_engine.cli_verify_issue import verify_issue
        from factory_engine.intake import repo_host

        tracker = open_tracker(repo)
        return 2 if tracker is None else verify_issue(repo, args.issue, tracker, repo_host(repo))
    if args.cmd == "verify-setup":
        return cmd_verify_setup(repo, pr=not args.no_pr, force=args.force)
    return cmd_fuzz(repo, args.ref, args.minutes)


def run_flow(
    repo: Path, name: str, plan: dict[str, Any], run_id: str, wt: Path,
    agent: AgentPort | None = None, deadline: float | None = None, role: str = "",
) -> RunRecord:  # fmt: skip
    defs = load_stepdefs(SHIPPED / "steps", repo / ".factory" / "steps")
    path = resolve_flow_path(name)
    if problems := validate_file(path, defs):
        raise RuntimeError(f"the {name} flow is invalid:\n" + "\n".join(map(str, problems)))
    roles = load_roles(repo)
    if deadline and role:  # a longer visit than the default hour: the agent's own time budget
        base = roles.get(role) or DEFAULT_ROLES[role]
        roles[role] = replace(base, deadline=deadline, idle_timeout=max(base.idle_timeout, 900.0))
    ctx = RunContext(
        repo=repo, run_id=run_id, roles=roles, worktree=wt,
        step_dirs=(repo / ".factory" / "steps", SHIPPED / "steps"),
    )  # fmt: skip
    ports = PortSet.real(ctx, plan, defs, agent)
    ex = Executor(load_merged(path)[0], defs, MemoryStore(), ports, EventLog(), run_id=run_id)
    ex.start(plan)
    return ex.run()


def _sha(shell: Shell, cwd: Path) -> str:
    return shell.run(["git", "rev-parse", "HEAD"], cwd)[1].strip()


# ---- verify-setup ----


def cmd_verify_setup(
    repo: Path, pr: bool = True, force: bool = False, agent: AgentPort | None = None,
    shell: Shell | None = None,
) -> int:  # fmt: skip
    shell = shell or RealShell()
    if (repo / VERIFY_SKILL / "SKILL.md").is_file() and not force:
        print(f"{VERIFY_SKILL}/ exists: `factory sweep` keeps it current (--force writes it again)")
        return 1
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    run_id, branch = f"verify-setup-{stamp}", f"factory/verify-setup-{stamp}"
    runs = repo / ".factory" / "runs" / run_id
    wt, base = runs / "wt", vs.current_branch(shell, repo)
    if why := vs.add_worktree(shell, repo, wt, branch):
        print(f"verify-setup: could not make a worktree: {why}", file=sys.stderr)
        return 2
    done = False
    try:
        rec = run_flow(repo, "verify-setup", {}, run_id, wt, agent)
        if rec.status != "done":
            print(f"verify-setup {rec.status}: {rec.reason}")
            return 1
        done = True
        kept = repo / ".factory" / "verify-evidence" / run_id  # the worktree goes, the proof stays
        if (wt / vs.EVIDENCE).is_dir():
            shutil.copytree(wt / vs.EVIDENCE, kept, dirs_exist_ok=True)
        if why := vs.commit_skill(shell, wt, "factory: add the verify skill and feature map"):
            print(f"verify-setup: could not commit: {why}", file=sys.stderr)
            return 1
        print(f"verify-setup: the handover gate passed; commit {_sha(shell, wt)[:12]} on {branch}")
        print(f"files: {', '.join(vs.changed_files(shell, wt))}")
        print(f"evidence kept in {kept.relative_to(repo)}")
        if not pr:
            return 0
        body = (
            "## What\n\n- **Verify skill:** `SKILL.md` (launch, doctor, drive, evidence, cleanup, "
            "isolation)\n- **Feature map:** `references/features/`\n\n"
            "## Proof\n\n- **Handover gate:** launch, doctor, one feature driven, evidence kept "
            "after cleanup, checked by code against the agent's own run"
        )
        url, why = vs.open_pr(shell, wt, branch, base, "factory: add the verify skill", body)
        print(f"pr: {url}" if url else f"verify-setup: no PR ({why}); the branch is {branch}")
        return 0 if url else 1
    finally:
        _leave(shell, repo, wt, runs, done)


def _leave(shell: Shell, repo: Path, wt: Path, runs: Path, done: bool) -> None:
    """Drop the worktree; the run's logs go too, unless the run failed: they say why."""
    vs.drop_worktree(shell, repo, wt)
    if done:
        shutil.rmtree(runs, ignore_errors=True)
    else:
        print(f"logs kept in {runs.relative_to(repo)}/logs")


# ---- fuzz ----


def issue_body(r: dict[str, Any], ref: str, sha: str) -> str:
    steps = "\n".join(f"{i}. {s}" for i, s in enumerate(r.get("steps") or [], 1)) or "-"
    repro = r.get("repro") or {}
    return (
        f"## What\n\n- **Feature:** {r.get('feature', '?')}\n"
        f"- **Release build:** {ref} ({sha[:12]})\n"
        f"- **Found by:** `factory fuzz`, a user-like drive; nothing was fixed\n\n"
        f"## Steps\n\n{steps}\n\n"
        f"## Expected and actual\n\n- **Expected:** {r.get('expected', '-')}\n"
        f"- **Actual:** {r.get('actual', '-')}\n\n"
        f"## Repro\n\n```\n{repro.get('command', '')}\n```\n\n"
        f"- **Printed:** {repro.get('observed', '')}\n"
    )


def cmd_fuzz(
    repo: Path, ref: str = "HEAD", minutes: int = DEFAULT_MINUTES, agent: AgentPort | None = None,
    tracker: Tracker | None = None, shell: Shell | None = None,
) -> int:  # fmt: skip
    shell = shell or RealShell()
    if not (repo / VERIFY_SKILL / "SKILL.md").is_file():
        print("fuzz: the repo has no verify skill: run `factory verify-setup` first")
        return 1
    run_id = f"fuzz-{int(time.time())}"
    runs = repo / ".factory" / "runs" / run_id
    wt = runs / "wt"
    if why := vs.add_worktree(shell, repo, wt, None, ref):
        print(f"fuzz: could not check out {ref}: {why}", file=sys.stderr)
        return 2
    done = False
    try:
        sha = _sha(shell, wt)
        plan = {"fuzzMinutes": minutes}
        rec = run_flow(repo, "fuzz", plan, run_id, wt, agent, minutes * 60 + 600.0, "fuzzer")
        if rec.status != "done":
            print(f"fuzz {rec.status}: {rec.reason}")
            return 1
        done = True
        out = dict((rec.data.get("fuzz") or {}).get("output") or {})
    finally:
        _leave(shell, repo, wt, runs, done)
    rows = [r for r in out.get("regressions") or [] if isinstance(r, dict)]
    taken = [r for r in rows if r.get("accepted")]
    folder = repo / ".factory" / "fuzz"
    folder.mkdir(parents=True, exist_ok=True)
    report = folder / f"{datetime.now(UTC):%Y-%m-%d}-{sha[:7]}.md"
    report.write_text(
        f"# Fuzz {ref} ({sha[:12]})\n\nCoverage: {out.get('coverage')}, build {out.get('build')}, "
        f"unreachable: {', '.join(out.get('unreachable') or []) or 'none'}\n\n"
        f"{out.get('report', '')}\n\n## Accepted ({len(taken)})\n"
        + "".join(f"- {r.get('feature')}: {r.get('title')}\n" for r in taken)
        + f"\n## Not filed ({len(rows) - len(taken)})\n"
        + "".join(f"- {r.get('title')} ({r.get('why')})\n" for r in rows if not r.get("accepted"))
    )
    print(f"fuzz: {len(taken)} regression(s) accepted, {len(rows) - len(taken)} not filed")
    print(f"wrote {report.relative_to(repo)}")
    if not taken:
        return 0
    if tracker is None:
        from factory_engine.cli_go import open_tracker

        tracker = open_tracker(repo)
    if tracker is None:
        print("fuzz: no tracker to file in; the report holds the regressions", file=sys.stderr)
        return 2
    for r in taken:
        try:
            title = f"fuzz {sha[:7]}: {r.get('feature')}: {r.get('title')}"
            issue = tracker.create(title, issue_body(r, ref, sha))
            tracker.set_state(issue, "ready")  # like `sample miss`: watch and plan pick it up
            print(f"filed {issue}: {r.get('title')}")
        except TrackerError as e:
            print(f"fuzz: could not file `{r.get('title')}`: {e}", file=sys.stderr)
            return 2
    return 0
