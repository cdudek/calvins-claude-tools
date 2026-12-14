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
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from factory_engine import cli_go, holdouts, light
from factory_engine.config import load_risk, load_roles
from factory_engine.context import FACTORY_EMAIL, FACTORY_NAME, RunContext
from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.loader import SHIPPED, load_merged, resolve_flow_path
from factory_engine.plancheck import check_plan
from factory_engine.ports import AgentPort
from factory_engine.portset import PortSet
from factory_engine.profiles import architecture_file
from factory_engine.record import RunRecord
from factory_engine.schema import SchemaError, StepDef
from factory_engine.stepkit.app import repo_config
from factory_engine.store import GitRefStore, MemoryStore
from factory_engine.validator import validate_file

COMMANDS = ("plan",)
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
    if _git(repo, "rev-parse", "--verify", "--quiet", f"plan/{slug}").returncode == 0:
        raise PlanError(f"branch plan/{slug} exists: delete it or pick another --slug")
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


def _drop_checkout(repo: Path, slug: str) -> None:
    """Remove the plan's checkout and branch: a failed or parked plan leaves nothing behind."""
    _git(repo, "worktree", "remove", "--force", str(checkout_path(repo, slug)))
    _git(repo, "branch", "-D", f"plan/{slug}")


def run_plan(
    repo: Path, slug: str, issue: str, base_sha: str, defs: dict[str, StepDef],
    agent: AgentPort | None = None, base: str = "", tier: str = "high",
) -> tuple[RunRecord, Path]:  # fmt: skip
    """Run the plan flow in a new checkout of `plan/<slug>`; the record stays in memory."""
    path = checkout_path(repo, slug)
    made = _git(repo, "worktree", "add", "-q", "-b", f"plan/{slug}", str(path), base_sha)
    if made.returncode != 0:
        raise PlanError(f"cannot create the checkout {path}: {made.stderr.strip()}")
    ctx = RunContext(
        repo=repo, run_id=f"plan-{slug}", roles=load_roles(repo), worktree=path,
        step_dirs=(repo / ".factory" / "steps", SHIPPED / "steps"),
        holdouts=holdouts.store_dir(repo, slug),
    )  # fmt: skip
    try:
        flow_path = resolve_flow_path("plan")
        if problems := validate_file(flow_path, defs):
            raise PlanError("the plan flow is invalid:\n" + "\n".join(str(p) for p in problems))
        plan = {"issueText": issue, "slug": slug, "base": base, "tier": tier}
        ports = PortSet.real(ctx, plan, defs)
        if agent is not None:
            ports = replace(ports, agent=agent)
        ex = Executor(load_merged(flow_path)[0], defs, MemoryStore(), ports,
                      EventLog(ctx.runs / "events.jsonl"), run_id=ctx.run_id)  # fmt: skip
        ex.start(plan)
        return ex.run(), path
    except BaseException:
        _drop_checkout(repo, slug)
        raise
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
) -> int:
    """The light path: no planner. Code commits the stub change folder on `plan/<slug>` and goes
    straight to GO; the builder's first act is change.md, the hidden checks come from a fresh
    session beside the build (the `change` flow's `holdouts` step)."""
    path = checkout_path(repo, slug)
    made = _git(repo, "worktree", "add", "-q", "-b", f"plan/{slug}", str(path), base_sha)
    if made.returncode != 0:
        raise PlanError(f"cannot create the checkout {path}: {made.stderr.strip()}")
    try:
        folder = path / "changes" / slug
        folder.mkdir(parents=True)
        profile = repo_config(repo)
        profile = {**profile, "setup": profile.get("setup") or light.detect_setup(repo)}
        docs = light.stub_documents(slug, issue, base_branch(repo, base), tier, profile)
        for name, text in docs.items():
            (folder / name).write_text(text)
        ident = ["-c", f"user.name={FACTORY_NAME}", "-c", f"user.email={FACTORY_EMAIL}"]
        _git(path, "add", "--", f"changes/{slug}")
        done = subprocess.run(
            ["git", *ident, "-C", str(path), "commit", "-q", "-m", f"plan({slug}): light path"],
            capture_output=True, text=True,
        )  # fmt: skip
        if done.returncode != 0:
            raise PlanError(f"cannot commit the stub change folder: {done.stderr.strip()}")
    except BaseException:
        _drop_checkout(repo, slug)
        raise
    out(f"plan {slug}: light path ({why}): no planner; the builder writes changes/{slug}/change.md")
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
    lines += ["approve it by running:", go_line(slug, path, sha)]
    return lines


def go_line(slug: str, checkout: Path, sha: str) -> str:
    return f"factory go changes/{slug} --repo {checkout} --approved {sha}"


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
) -> int:
    if then_go and (os.environ if env is None else env).get(EVAL_ENV) != "1":
        print(f"factory plan: --then-go is for the eval harness only and needs {EVAL_ENV}=1: "
              "a person approves with `factory go`", file=sys.stderr)  # fmt: skip
        return 2
    try:
        issue = read_issue(issue_ref)
        base_sha = preflight(repo, slug, base)
        start = time.time()
        tier, why = light.intake(issue, load_risk(repo))
        EventLog(RunContext(repo=repo, run_id=f"plan-{slug}").runs / "events.jsonl").span(
            step="intake", visit=1, start=start, end=time.time(), outcome=tier, note=why
        )
        if tier != "high":
            return plan_light(repo, slug, issue, base_sha, base, tier, why, defs, out)
        rec, path = run_plan(
            repo, slug, issue, base_sha, defs, agent, base_branch(repo, base), tier
        )
    except (PlanError, SchemaError) as e:
        print(f"factory plan: {e}", file=sys.stderr)
        return 1
    if rec.status != "done":
        return _stopped(repo, slug, rec, out)
    sha = _git(path, "rev-parse", "HEAD").stdout.strip()
    out(f"intake: tier {tier} ({why})")
    for line in summary(repo, slug, sha, rec, path):
        out(line)
    return _then_go(repo, path, slug, sha, defs) if then_go else 0


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("plan", help="plan from an issue: write and check changes/<slug>, stop")
    p.add_argument("--issue", required=True, help="a file with the issue, or a GitHub issue URL")
    p.add_argument("--slug", required=True, help="the change folder's name: lowercase-words")
    p.add_argument("--repo", default=".")
    p.add_argument("--base", default="HEAD", help="the commit the plan branch starts from")
    p.add_argument("--then-go", action="store_true",
                   help=f"EVAL ONLY: run GO on the plan; refused unless {EVAL_ENV}=1")  # fmt: skip


def dispatch(args: argparse.Namespace, defs: dict[str, StepDef]) -> int:
    return plan_issue(Path(args.repo).resolve(), args.issue, args.slug, defs, base=args.base,
                      then_go=args.then_go)  # fmt: skip
