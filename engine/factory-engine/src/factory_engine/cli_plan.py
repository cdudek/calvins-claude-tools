"""`factory plan --issue <file or url> --slug <slug>`: an issue to a committed change folder (L9).

The plan flow runs one agent visit (the `plan` step) in a checkout of a new branch `plan/<slug>`.
Code writes `changes/<slug>/` there, runs the native plan checks and commits it; the holdout
scenarios go to the holdout store outside the repo and nowhere else. The command ends by printing
the plan summary and the exact `factory go` line. It never runs GO itself: the approval is the
human's, except on the light path (owner decision 2026-12-13): intake (code) gives an issue that
names no high-tier kind the tier `normal`, and that run has no planner at all: code commits a stub
change folder and goes straight to GO ("the PR is the approval"); the builder writes change.md.
The eval harness sets FACTORY_EVAL_AUTO_APPROVE=1 and passes `--then-go`; a heavy plan it runs is
recorded as approved by the eval harness.

The run record lives in memory and the run's folder is deleted at the end: the planner's answer
holds the scenarios, and neither a ref nor a log under `.factory/` may keep them.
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
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from factory_engine import ci_bootstrap, cli_go, holdouts, light, worktype
from factory_engine.config import load_design, load_risk, load_roles
from factory_engine.context import FACTORY_EMAIL, FACTORY_NAME, RunContext
from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.intake import check_issue_url
from factory_engine.loader import SHIPPED, load_merged, resolve_flow_path
from factory_engine.plancheck import check_plan
from factory_engine.ports import AgentPort
from factory_engine.portset import PortSet
from factory_engine.profiles import architecture_file
from factory_engine.record import RunRecord
from factory_engine.schema import SchemaError, StepDef
from factory_engine.stepkit import design as design_step
from factory_engine.stepkit.app import repo_config
from factory_engine.store import GitRefStore, MemoryStore, stamp_intake
from factory_engine.trackers import TrackerError
from factory_engine.validator import validate_file

COMMANDS = ("plan", "worktype")
EVAL_ENV = "FACTORY_EVAL_AUTO_APPROVE"
APPROVED_BY_HARNESS = "approved by the eval harness"
APPROVED_BY_TIER = "approved by tier (light): the PR is the approval, owner decision 2026-12-13"
QUESTIONS_EXIT = 3  # the agent left questions only a person may answer
_SLUG = re.compile(r"[a-z0-9][a-z0-9-]*")
_ISSUE_URL = re.compile(r"https://[^/\s]+/[^/\s]+/[^/\s]+/issues/\d+")


class PlanError(Exception):
    """A precondition failed before any agent ran; the message is the whole explanation."""


def read_issue(ref: str) -> str:
    """The issue as filed: a file, or a GitHub issue URL read with `gh`."""
    if Path(ref).is_file():
        return Path(ref).read_text()
    if not _ISSUE_URL.fullmatch(ref):
        raise PlanError(f"--issue is neither a file nor an issue URL: {ref}")
    p = subprocess.run(
        ["gh", "issue", "view", ref, "--json", "url,title,body"], capture_output=True, text=True
    )
    if p.returncode != 0:
        raise PlanError(f"cannot read {ref}: {p.stderr.strip() or 'gh failed'}")
    d = json.loads(p.stdout)
    return f"{d['url']}\n\n# {d['title']}\n\n{d['body']}\n"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def preflight(repo: Path, slug: str, base: str) -> str:
    """Everything that can fail before an agent is paid for; returns the base commit."""
    if not _SLUG.fullmatch(slug):
        raise PlanError(f"--slug `{slug}` must be lowercase words joined by hyphens")
    head = _git(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if head.returncode != 0:
        raise PlanError(f"{base} is not a commit of {repo}")
    sha = head.stdout.strip()
    if not architecture_file(lambda *a: _git(repo, *a).stdout, sha):
        raise PlanError(
            f"no ARCHITECTURE.md at the root or in docs/ of {base}: GO needs it, so write it first"
        )
    if _git(repo, "cat-file", "-e", f"{sha}:changes/{slug}").returncode == 0:
        raise PlanError(f"changes/{slug} already exists in {base}: pick another --slug")
    if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/plan/{slug}").returncode == 0:
        raise PlanError(f"branch plan/{slug} exists: {_left_behind(repo, slug)}")
    if GitRefStore(repo, slug).load() is not None:
        raise PlanError(f"{slug} already went GO: pick another --slug")
    store = holdouts.store_dir(repo, slug)
    if store.exists() and any(store.iterdir()):
        raise PlanError(f"the holdout store already has scenarios for {slug}: pick another --slug")
    return sha


def base_branch(repo: Path, base: str) -> str:
    """The branch name the plan ships against: `--base` when given, else the branch the command
    runs on, when origin has it; a branch origin does not have ships against its upstream's
    name (a local branch cut from origin/main ships against main). "" on a detached HEAD."""
    if base != "HEAD":
        return base.removeprefix("origin/").removeprefix("refs/heads/")
    name = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if name == "HEAD":
        return ""
    if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}").returncode:
        up = _git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
        if up.returncode == 0 and up.stdout.strip().startswith("origin/"):
            return up.stdout.strip().removeprefix("origin/")
    return name


def checkout_path(repo: Path, slug: str) -> Path:
    return repo / ".factory" / "plans" / slug


def _left_behind(repo: Path, slug: str) -> str:
    """What to do about a plan branch that is there already, as a command: a light plan is whole
    with its one commit and goes GO (again: GO makes only what is missing). Of any other, only
    the person knows whether planning said it was ready: its hidden scenarios come after it."""
    branch = f"refs/heads/plan/{slug}"
    head = _git(repo, "rev-parse", branch).stdout.strip()
    path = checkout_path(repo, slug)
    listed = _git(repo, "worktree", "list", "--porcelain").stdout.split("\n\n")
    for one in listed:  # planned from another checkout of this repository
        if f"branch {branch}" in one.splitlines():
            path = Path(one.splitlines()[0].removeprefix("worktree "))
    again = go_line(slug, path, head)
    drop = "\n".join([
        shlex.join(["git", "-C", str(repo), "worktree", "remove", "--force", str(path)]),
        shlex.join(["git", "-C", str(repo), "branch", "-D", f"plan/{slug}"]),
    ])  # fmt: skip
    text = _git(repo, "show", f"{head}:changes/{slug}/plan.md")
    if text.returncode:
        return ("it holds no plan. If no planning runs in it, delete it and plan again (or pick "
                f"another --slug):\n{drop}")  # fmt: skip
    if re.search(r'"light":\s*true', text.stdout):
        return f"it holds a light plan. To go on with it:\n{again}"
    return ("it holds a plan. If `factory plan` said it is ready and you approve it, run:\n"
            f"  {again}\nIf planning was cut off, it may lack hidden scenarios: plan again "
            f"after:\n{drop}")


def _drop_checkout(repo: Path, slug: str) -> None:
    """Remove the plan's checkout and branch: a failed or parked plan leaves nothing behind."""
    _git(repo, "worktree", "remove", "--force", str(checkout_path(repo, slug)))
    _git(repo, "branch", "-D", f"plan/{slug}")


def run_plan(
    repo: Path, slug: str, issue: str, base_sha: str, defs: dict[str, StepDef],
    agent: AgentPort | None = None, base: str = "", tier: str = "high",
    work: worktype.WorkType | None = None, design_tool: str = "builtin",
) -> tuple[RunRecord, Path]:  # fmt: skip
    """Run the plan flow in a new checkout of `plan/<slug>`; the record stays in memory."""
    path = checkout_path(repo, slug)
    made = _git(repo, "worktree", "add", "-q", "-b", f"plan/{slug}", str(path), base_sha)
    if made.returncode != 0:
        raise PlanError(f"cannot create the checkout {path}: {made.stderr.strip()}")
    plan: dict[str, Any] = {"issueText": issue, "slug": slug, "base": base, "tier": tier}
    if work is not None:  # code decides the type and the design documents, never the agent
        plan |= {"workType": work.type, "designParts": list(work.design),
                 "designTool": design_tool}  # fmt: skip
    try:
        return run_flow_in(repo, slug, path, "plan", plan, defs, agent), path
    except BaseException:
        _drop_checkout(repo, slug)
        raise


def run_flow_in(
    repo: Path, slug: str, path: Path, flow: str, plan: dict[str, Any],
    defs: dict[str, StepDef], agent: AgentPort | None = None,
) -> RunRecord:  # fmt: skip
    """Run a shipped flow with the checkout `path` as its worktree; the record stays in memory."""
    ctx = RunContext(
        repo=repo, run_id=f"plan-{slug}", roles=load_roles(repo), worktree=path,
        step_dirs=(repo / ".factory" / "steps", SHIPPED / "steps"),
        holdouts=holdouts.store_dir(repo, slug),
    )  # fmt: skip
    try:
        flow_path = resolve_flow_path(flow)
        if problems := validate_file(flow_path, defs):
            raise PlanError(f"the {flow} flow is invalid:\n" + "\n".join(str(p) for p in problems))
        ports = PortSet.real(ctx, plan, defs)
        if agent is not None:
            ports = replace(ports, agent=agent)
        ex = Executor(load_merged(flow_path)[0], defs, MemoryStore(), ports,
                      EventLog(ctx.runs / "events.jsonl"), run_id=ctx.run_id)  # fmt: skip
        ex.start(plan)
        return ex.run()
    finally:  # the spans and the private logs stay (what ran, how long); the rest goes
        for kept in ctx.runs.glob("*"):
            if kept.name in ("events.jsonl", "private-logs"):
                continue
            if kept.is_dir():
                shutil.rmtree(kept, ignore_errors=True)
            else:
                kept.unlink()


def _output(rec: RunRecord) -> dict[str, Any]:
    return dict((rec.data.get("plan") or {}).get("output") or {})


def plan_light(
    repo: Path,
    slug: str,
    issue: str,
    base_sha: str,
    base: str,
    tier: str,
    why: str,
    defs: dict[str, StepDef],
    out: Callable[[str], None],
    work: worktype.WorkType,
    tool: str = "builtin",
    agent: AgentPort | None = None,
) -> int:
    """The light path: no planner. Code commits the stub change folder on `plan/<slug>` and goes
    straight to GO; the builder's first act is change.md, the hidden checks come from a fresh
    session beside the build (the `change` flow's `holdouts` step). A change that touches a schema,
    the architecture or a new screen gets its design decided first by the `design` flow and
    committed into the folder: the PR shows its decisions, the PR with proof is the approval."""
    kind = work.type
    if question := light.clarify(issue, kind):  # the seam: nothing is made before it asks
        out(f"plan {slug}: one question before the build:\n- {question}")
        out("answer it in the issue and run `factory plan` again")
        return QUESTIONS_EXIT
    path = checkout_path(repo, slug)
    made = _git(repo, "worktree", "add", "-q", "-b", f"plan/{slug}", str(path), base_sha)
    if made.returncode != 0:
        raise PlanError(f"cannot create the checkout {path}: {made.stderr.strip()}")
    try:
        folder = path / "changes" / slug
        folder.mkdir(parents=True)
        profile = repo_config(repo)
        profile = {**profile, "setup": profile.get("setup") or light.detect_setup(repo)}
        docs = light.stub_documents(slug, issue, base_branch(repo, base), tier, profile, kind)
        for name, text in docs.items():
            (folder / name).write_text(text)
        touched: list[str] = []
        if work.design:
            plan = {
                "issueText": issue, "slug": slug, "base": base_branch(repo, base),
                "workType": kind, "designParts": list(work.design), "designTool": tool,
            }  # fmt: skip
            rec = run_flow_in(repo, slug, path, "design", plan, defs, agent)
            if rec.status != "done":
                raise PlanError(f"the design step ended {rec.status}: {rec.reason}")
            designed = dict((rec.data.get("design") or {}).get("output") or {})
            touched = design_step.write_design(path, slug, designed)
        ident = ["-c", f"user.name={FACTORY_NAME}", "-c", f"user.email={FACTORY_EMAIL}"]
        _git(path, "add", "-A", "--", f"changes/{slug}", *touched)
        done = subprocess.run(
            ["git", *ident, "-C", str(path), "commit", "-q", "-m", f"docs({slug}): light plan"],
            capture_output=True, text=True,
        )  # fmt: skip
        if done.returncode != 0:
            raise PlanError(f"cannot commit the stub change folder: {done.stderr.strip()}")
    except BaseException:
        _drop_checkout(repo, slug)
        raise
    if work.design:
        out(f"design: {', '.join(work.design)} ({tool}), decided and recorded in changes/{slug}/")
    out(f"plan {slug}: {kind}, light path ({why}): no planner")
    out(f"the builder writes changes/{slug}/change.md")
    return _then_go(repo, path, slug, _git(path, "rev-parse", "HEAD").stdout.strip(), defs,
                    APPROVED_BY_TIER)  # fmt: skip


def summary(repo: Path, slug: str, sha: str, rec: RunRecord, path: Path) -> list[str]:
    """What the human approves, and the one line that approves it."""
    res = check_plan(repo, f"changes/{slug}/plan.md", sha)
    out = _output(rec)
    lines = [
        f"plan {slug}: {res.milestones} milestone(s), {res.tasks} task(s), "
        f"{len(out.get('scenarios') or [])} hidden scenario(s) kept outside the repo",
        f"branch plan/{slug} at {sha[:12]}, checkout {path}",
    ]
    if assumed := out.get("assumptions") or []:
        lines += ["assumptions the plan took:", *(f"- {a}" for a in assumed)]
    if decided := out.get("decisions") or []:
        lines += ["decided by default, recorded in decisions.md:", *(f"- {d}" for d in decided)]
    lines += [*(f"note: {n}" for n in res.notes)]
    if res.order:
        lines.append(f"order: {res.order}")
    lines += ["approve it by running:", go_line(slug, path, sha)]
    return lines


def go_line(slug: str, checkout: Path, sha: str) -> str:
    return shlex.join(["factory", "go", f"changes/{slug}", "--repo", str(checkout),
                       "--approved", sha])  # fmt: skip


def _stopped(repo: Path, slug: str, rec: RunRecord, out: Callable[[str], None]) -> int:
    """The plan did not land: say why, and leave no branch or checkout behind."""
    if rec.status == "park":
        qs = _output(rec).get("questions") or []
        out(f"plan {slug}: {len(qs)} question(s) only a person can answer:")
        for q in qs:
            out(f"- [{q.get('category')}] {q.get('question')}")
            out(f"  readings: {'; '.join(str(r) for r in q.get('readings') or [])}")
            out(f"  would pick: {q.get('pick')}")
        out("answer them in the issue and run `factory plan` again")
        code = QUESTIONS_EXIT
    else:
        out(f"plan {slug}: {rec.status}: {rec.reason}")
        code = 1
    _drop_checkout(repo, slug)
    return code


def _then_go(
    repo: Path,
    checkout: Path,
    slug: str,
    sha: str,
    defs: dict[str, StepDef],
    by: str = APPROVED_BY_HARNESS,
) -> int:
    tracker = cli_go.open_tracker(repo)
    if tracker is None:
        return 2
    code = cli_go.go(checkout, f"changes/{slug}", tracker=tracker, defs=defs, approved=sha)
    if code == 0:
        GitRefStore(checkout, slug).update(
            lambda r: r.plan.setdefault("change", {}).update(approvedBy=by)
        )
    return code


def route(issue: str, repo: Path, work_type: str | None) -> tuple[str, str, worktype.WorkType]:
    """(tier, why, work) of an issue: intake's risk rules, then the work-type template; the one
    decision `factory plan` acts on and `factory worktype` previews."""
    tier, why = light.intake(issue, load_risk(repo))
    work = worktype.classify(issue, work_type)
    if work.path == "heavy" and tier != "high":  # the template (project, migration) raises it
        tier, why = "high", work.why
    return tier, why, work


def plan_issue(
    repo: Path,
    issue_ref: str,
    slug: str,
    defs: dict[str, StepDef],
    *,
    base: str = "HEAD",
    then_go: bool = False,
    env: Mapping[str, str] | None = None,
    agent: AgentPort | None = None,
    out: Callable[[str], None] = print,
    work_type: str | None = None,
    home: Path | None = None,
) -> int:
    if then_go and (os.environ if env is None else env).get(EVAL_ENV) != "1":
        print(f"factory plan: --then-go is for the eval harness only and needs {EVAL_ENV}=1: "
              "a person approves with `factory go`", file=sys.stderr)  # fmt: skip
        return 2
    try:
        issue = read_issue(issue_ref)
        gate = check_issue_url(issue_ref)
        if gate.outcome != "proceed":
            out(f"intake: {gate.outcome}: {gate.reason}")
            if gate.outcome == "verify-only":
                out("check it without building: factory verify-issue <tracker issue id>")
            return 0 if gate.outcome == "verify-only" else 1
        base_sha = preflight(repo, slug, base)
        start = time.time()
        stamp_intake(repo, slug, start)  # the owner's clock starts here, once
        tier, why, work = route(issue, repo, work_type)
        EventLog(RunContext(repo=repo, run_id=f"plan-{slug}").runs / "events.jsonl").span(
            step="intake", visit=1, start=start, end=time.time(), outcome=tier, note=why
        )
        tool = "builtin"
        if work.design:
            tool, note = worktype.tool_for(
                load_design(repo), work, os.environ if env is None else env,
                home or Path.home(), repo,
            )  # fmt: skip
            if tier == "high":
                out(f"design: {', '.join(work.design)} ({tool}){'; ' + note if note else ''}")
            elif note:
                out(f"design: {note}")
        if tier != "high":
            return plan_light(repo, slug, issue, base_sha, base, tier, why, defs, out, work, tool,
                              agent)  # fmt: skip
        rec, path = run_plan(
            repo, slug, issue, base_sha, defs, agent, base_branch(repo, base), tier, work, tool
        )
    except (PlanError, SchemaError, TrackerError) as e:
        print(f"factory plan: {e}", file=sys.stderr)
        return 1
    if rec.status != "done":
        return _stopped(repo, slug, rec, out)
    sha = _git(path, "rev-parse", "HEAD").stdout.strip()
    out(f"intake: {work.type}, tier {tier} ({why})")
    for line in summary(repo, slug, sha, rec, path):
        out(line)
    return _then_go(repo, path, slug, sha, defs) if then_go else 0


def add_parsers(sub: Any) -> None:
    w = sub.add_parser("worktype", help="show the work type, path and design parts of an issue")
    w.add_argument("--issue", required=True, help="a file with the issue, or a GitHub issue URL")
    w.add_argument("--repo", default=".")
    w.add_argument("--type", choices=worktype.TYPES, dest="work_type")
    p = sub.add_parser("plan", help="plan from an issue: write and check changes/<slug>, stop")
    p.add_argument("--issue", required=True, help="a file with the issue, or a GitHub issue URL")
    p.add_argument("--slug", required=True, help="the change folder's name: lowercase-words")
    p.add_argument("--repo", default=".")
    p.add_argument("--base", default="HEAD", help="the commit the plan branch starts from")
    p.add_argument("--type", choices=worktype.TYPES, dest="work_type",
                   help="the work type; by default code reads it from the issue")  # fmt: skip
    p.add_argument("--then-go", action="store_true",
                   help=f"EVAL ONLY: run GO on the plan; refused unless {EVAL_ENV}=1")  # fmt: skip


def show_worktype(repo: Path, issue_ref: str, override: str | None) -> int:
    """`factory worktype`: what `factory plan` would decide for this issue, and nothing else."""
    try:
        tier, why, wt = route(read_issue(issue_ref), repo, override)
        tool, note = worktype.tool_for(load_design(repo), wt, os.environ, Path.home(), repo)
    except (PlanError, SchemaError, ValueError) as e:
        print(f"factory worktype: {e}", file=sys.stderr)
        return 1
    print(f"type: {wt.type}\npath: {'heavy' if tier == 'high' else wt.path} ({why})")
    print(f"design: {', '.join(wt.design) or 'none'} ({tool}{'; ' + note if note else ''})")
    print(f"auto-merge: {'never' if wt.no_auto_merge else 'by the repo rules'}")
    return 0


def dispatch(args: argparse.Namespace, defs: dict[str, StepDef]) -> int:
    if args.cmd == "worktype":
        return show_worktype(Path(args.repo).resolve(), args.issue, args.work_type)
    ci_bootstrap.ensure(Path(args.repo).resolve())  # CI and a protected default branch, reported
    return plan_issue(Path(args.repo).resolve(), args.issue, args.slug, defs, base=args.base,
                      then_go=args.then_go, work_type=args.work_type)  # fmt: skip
