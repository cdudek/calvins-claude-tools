"""The two ways to fill `Ports`: real children for a run, scripted fakes for tests and `walk`.

`dry_run` lists what a flow would start, one entry per flow step at visit 1, without starting
anything and without walking the flow (routing needs outcomes). Secrets never print: the run
token, and the value of any variable whose name says token, secret, key, password or credential.
"""

from __future__ import annotations

import hashlib
import re
import shlex
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from factory_engine import gate_run, holdouts, ledger, leftovers, repos
from factory_engine.agents.once import Once
from factory_engine.agents.port import AgentRouter, plan
from factory_engine.agents.scripts import CommandPort, argv_for
from factory_engine.change import Change
from factory_engine.context import VERIFIER, RunContext, token_hash
from factory_engine.events import EventLog
from factory_engine.executor import Executor
from factory_engine.fakes import ScriptedPorts
from factory_engine.holdouts import mount_path
from factory_engine.loader import SHIPPED, apply_off, load_merged, resolve_flow_path
from factory_engine.ports import AgentPort, Ports, StepCall
from factory_engine.questions import hear_answers, milestone_round
from factory_engine.record import RunRecord
from factory_engine.runs import list_runs
from factory_engine.schema import Flow, StepDef, digest
from factory_engine.settings import settings_file
from factory_engine.stepkit import app, publish, receipts
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.stepkit.native import NativeEnv, NativeRouter, Subflow
from factory_engine.store import GitRefStore, Store

REDACTED = "<redacted>"
_SECRET_NAME = re.compile(r"token|secret|key|passw|credential", re.I)
_ASSIGNED = re.compile(r"(?i)\b([A-Za-z_]*(?:token|secret|key|passw\w*|credential\w*))=(\S+)")
_BEARER = re.compile(r"(?i)(bearer\s+)\S+")


PAID_REVIEWS = ("security-review", "final-verify", "standards-review")
# what the reviews themselves write to the ledger (and the mark of a resume): anything else that is
# new there, such as an owner's answer or a builder's proof, may change what a review is asked
REVIEW_ROWS = {"verify", "owner-check", "proof", "attempt", "resume", "deviations", "visit", "out"}


def review_candidate(ctx: RunContext, plan: dict[str, Any], uses: str) -> str:
    """What a paid review judges, as one text: the commit of a clean checkout and its base, the
    documents that lie beside it, the repo's settings and own steps, the hidden checks and the
    ledger but for the reviews' own rows. For the hidden tests' writer: the approved commit.
    "" when it cannot be told, or for any other step."""
    if uses not in PAID_REVIEWS and uses != "holdout-write":
        return ""
    change = plan.get("change") or {}
    if not all(change.get(k) for k in ("slug", "planPath", "approved")):
        return ""

    def git(*args: str) -> str | None:
        code, out = RealShell().run(["git", *args], ctx.cwd)
        return out.strip() if code == 0 else None

    if uses == "holdout-write":  # it reads the issue and the base app only
        return git("rev-parse", "--verify", f"{change['approved']}^{{commit}}") or ""

    if git("status", "--porcelain", "--untracked-files=no") != "" or not (
        head := git("rev-parse", "HEAD")
    ):
        return ""
    base = str((plan.get("shipping") or {}).get("base") or "main")
    loose = (git("ls-files", "--others", "--", "*.md", ":(exclude)changes") or "").splitlines()
    files = [
        settings_file(ctx.cwd), ctx.cwd / "changes" / str(change["slug"]) / "change.md",
        *(ctx.cwd / f for f in loose),
        *(f for d in ctx.step_dirs if d != SHIPPED / "steps" for f in sorted(d.rglob("*"))),
    ]  # fmt: skip
    port = Change.from_inputs(change, ctx.repo)
    rows = [r for r in port.records()
            if r.get("t") not in REVIEW_ROWS and r.get("kind") != "checks"]  # fmt: skip
    return digest([
        head, [git("rev-parse", "--verify", "--quiet", f"{b}{base}") for b in ("origin/", "")],
        [[str(f), hashlib.sha256(f.read_bytes()).hexdigest()] for f in files if f.is_file()],
        holdouts.digest(ctx.holdouts) if ctx.holdouts else port.holdout_digest(), rows,
    ])  # fmt: skip


class PortSet:
    @staticmethod
    def real(
        ctx: RunContext,
        plan: dict[str, Any] | None = None,
        defs: dict[str, StepDef] | None = None,
        agent: AgentPort | None = None,
    ) -> Ports:
        """`plan` is the run's plan dict (native steps read the milestones from it); with `defs`
        a native step can start child runs (a milestone per plan milestone, the release). `agent`
        replaces every agent, native steps' and children's too (the dry walk's scripted one)."""
        override = agent
        change = (plan or {}).get("change")
        approved = gate_run.approved_plan(ctx.repo, change if isinstance(change, dict) else {})
        ctx = replace(ctx, longer=max(ctx.longer, gate_run.longer(approved)))
        agent = agent or AgentRouter(ctx)
        if slug := str(change.get("slug") or "") if isinstance(change, dict) else "":

            def judged(uses: str) -> str:  # every reader of the checkout judges what these do
                known = (*PAID_REVIEWS, "holdout-write")
                return review_candidate(ctx, plan or {}, uses if uses in known else known[0])

            agent = Once(agent, ctx, slug, judged)
        env = NativeEnv(ctx=ctx, agent=agent, plan=plan or {}, shell=RealShell())
        if defs is not None:  # a child builds its own router: its logs go to its own run folder
            env.subflow = make_subflow(ctx, defs, override)
            env.reopen = make_reopen(ctx)
        return Ports(
            agent=agent,
            script=CommandPort(ctx, "script"),
            shell=CommandPort(ctx, "shell"),
            native=NativeRouter(env),
            cleanup=lambda ins: app.end(ins, ctx.cwd),
            candidate=lambda uses: review_candidate(ctx, plan or {}, uses),
        )

    @staticmethod
    def scripted(script: dict[str, list[Any]]) -> Ports:
        return ScriptedPorts(script).ports


LEASE_POLL = 5.0  # seconds between looks at a child another process is driving


def claim_child(store: GitRefStore, repo: Path, me: dict[str, Any] | None = None) -> None:
    """One driver per child run: wait while another live process (a manual `factory resume
    <run>/<milestone>`) holds the child's lease, then take it as `me`: a manual resume refuses in
    turn, also while the child's record still says parked."""
    from factory_engine.cli_owner import _lease_held  # late: cli_owner imports us

    me = me or repos.lease()

    def take(r: RunRecord) -> None:
        if _lease_held(r, repo) and r.lease != me:
            raise LookupError("held")
        r.lease = dict(me)

    while store.load() is not None:
        try:
            store.update(take)
            return
        except LookupError:
            time.sleep(LEASE_POLL)


def make_subflow(
    ctx: RunContext, defs: dict[str, StepDef], agent: AgentPort | None = None
) -> Subflow:
    """Runs a shipped flow as a child run: its own run record (a ref under the parent's run id),
    its own checkout and plan. Imported late: the executor does not know ports of this kind."""

    def subflow(flow_name: str, plan: dict[str, Any], key: str, worktree: Path | None) -> RunRecord:
        store = GitRefStore(ctx.repo, f"{ctx.run_id}/{key}")
        me = {**repos.lease(), "resuming": True}
        claim_child(store, ctx.repo, me)
        try:
            return drive(flow_name, plan, key, worktree, me)
        finally:  # nobody drives it from here on: a manual resume may
            if store.load() is not None:
                store.update(lambda r: r.lease.clear() if r.lease == me else None)

    def drive(
        flow_name: str, plan: dict[str, Any], key: str, worktree: Path | None, me: dict[str, Any]
    ) -> RunRecord:
        child = replace(ctx, run_id=f"{ctx.run_id}/{key}", worktree=worktree or ctx.worktree)
        flow = apply_off(load_merged(resolve_flow_path(flow_name))[0], defs, ctx.off)
        store = GitRefStore(ctx.repo, child.run_id)
        ex = Executor(
            flow, defs, store, PortSet.real(child, plan, defs, agent),
            EventLog(child.runs / "events.jsonl"), run_id=child.run_id,
        )  # fmt: skip
        rec = ex.start(plan)
        claim_child(store, ctx.repo, me)  # a new record: it was not there to claim before
        refit(rec, store, flow, plan)
        if flow_name == "milestone":
            reopen_unbuilt(store, flow, ctx.repo, plan)
        if parent := GitRefStore(ctx.repo, ctx.run_id).load():  # the owner's answers are there
            hear_answers(parent, store)
            if flow_name == "milestone":
                milestone_round(parent, store, key)
        see_merge(store, flow, child)
        bind_token(store, child)
        rec = ex.run(resume=True)
        if wt := child.worktree:  # the milestone ended: what its tasks left running ends with it
            roots = {i.split("/")[0] for i, _ in list_runs(ctx.repo)}
            for path in leftovers.folders_of(wt, key, ctx.run_id.split("/")[0], roots):
                leftovers.stop_in_worktree(ctx.repo, path)
        return rec

    return subflow


def make_reopen(ctx: RunContext) -> Callable[[dict[str, Any], str], None]:
    """Sends milestone `key`'s finished child record back to build when tasks are owed."""

    def reopen(plan: dict[str, Any], key: str) -> None:
        flow = load_merged(resolve_flow_path("milestone"))[0]
        store = GitRefStore(ctx.repo, f"{ctx.run_id}/{key}")
        reopen_unbuilt(store, flow, ctx.repo, plan)

    return reopen


def refit(rec: RunRecord, store: Store, flow: Flow, plan: dict[str, Any]) -> None:
    """A stopped child kept its plan; a retry that now ships other milestones than it was built
    for (a release after parked milestones were taken up again) starts it over on the new plan."""
    ids = [m.get("id") for m in plan.get("milestones") or []]
    if rec.status != "done" and ids != [m.get("id") for m in rec.plan.get("milestones") or []]:
        store.update(lambda r: (setattr(r, "plan", plan), setattr(r, "current", flow.entry)))
    elif rec.status != "done" and rec.plan.get("shipping") != plan.get("shipping"):
        # the owner revised how the run ships: the child goes on under the new shipping, and a
        # stopped one is routed through `ship` again (its PR step ran under the old route)
        again = "ship" if any(s.id == "ship" for s in flow.steps) else rec.current
        store.update(lambda r: (setattr(r, "plan", plan), setattr(r, "current", again)))
    elif rec.status != "done" and _approved(rec.plan) != _approved(plan):
        # an owner-approved gate revision (`adopt --gate-only`): the stopped child reads the new
        # plan and its suites run again on the code it already has
        again = "suites" if any(s.id == "suites" for s in flow.steps) else rec.current
        store.update(lambda r: (setattr(r, "plan", plan), setattr(r, "current", again)))


def _approved(plan: dict[str, Any]) -> str:
    return str((plan.get("change") or {}).get("approved") or "")


def reopen_unbuilt(store: Store, flow: Flow, repo: Path, plan: dict[str, Any]) -> None:
    """A milestone recorded done whose tasks are no longer all settled (a recovery reopened an
    empty task nothing vouched for) builds again: its record goes back to the build step, whose
    stored output must not be reused."""
    m = plan.get("milestone") or {}
    slug = str((plan.get("change") or {}).get("slug") or "")
    recs = ledger.read(repo, slug)
    owed = [t for t in m.get("tasks") or [] if receipts.outcome(recs, m["id"], t["id"]) is None]
    build = next((s.id for s in flow.steps if s.uses == "build-tasks"), None)
    rec = store.load()
    if not (rec and rec.status == "done" and owed and build):
        return

    def back(r: RunRecord) -> None:
        r.status, r.reason, r.current = "running", "", build
        r.data.setdefault(build, {})["unavailable"] = "reopened"  # no reuse
        r.recent, r.stall = [], {}

    store.update(back)


def see_merge(store: Store, flow: Flow, ctx: RunContext) -> None:
    """At the start of a resume: a milestone whose PR a person merged at the checked version goes
    straight to its PR step, which checks the receipts and records the merge. No test runs again."""
    rec, step = store.load(), next((s.id for s in flow.steps if s.uses == "release-pr"), "")
    if rec is None or rec.status == "done" or not rec.plan.get("milestone"):
        return
    if not rec.visits.get(step) or not ctx.cwd.is_dir():
        return
    if (rec.data.get(step, {}).get("output") or {}).get("missing"):
        return  # its receipts do not hold: only the tests make new ones
    kit = Kit(cast(Any, None), ctx.cwd, RealShell())  # git and gh need only the shell and the cwd
    rows = ledger.read(ctx.repo, str(rec.plan["change"]["slug"]))
    if not publish.merged_as_checked(kit, rec.plan, rows):
        return

    def back(r: RunRecord) -> None:
        r.status, r.reason, r.current, r.reopened = "running", "", step, False
        r.visits[step], r.pending = 0, None  # a visit of its own: no stored answer is reused
        r.recent, r.stall = [], {}

    store.update(back)


def bind_token(store: Store, ctx: RunContext) -> None:
    """Record the hash of this process's run token. The token itself is never stored: the record
    can be read from every worktree, and the guard only needs the hash to check an identity."""
    h = token_hash(ctx.token)
    store.update(lambda r: setattr(r, "token_hash", h))


def secret_values(ctx: RunContext) -> list[str]:
    values = [ctx.token] + [
        v for k, v in ctx.base_env.items() if _SECRET_NAME.search(k) and len(v) >= 4
    ]
    return sorted(set(values), key=len, reverse=True)


def redact(text: str, secrets: Iterable[str]) -> str:
    for s in secrets:
        text = text.replace(s, REDACTED)
    text = _ASSIGNED.sub(lambda m: f"{m.group(1)}={REDACTED}", text)
    return _BEARER.sub(lambda m: m.group(1) + REDACTED, text)


def dry_run(flow: Flow, defs: dict[str, StepDef], ctx: RunContext) -> list[str]:
    lines: list[str] = []
    secrets = secret_values(ctx)
    for step in flow.steps:
        if step.parallel is not None:  # a group starts nothing itself: its members are listed
            continue
        sd = defs[step.uses]
        kind, name = (sd.run.kind, sd.run.target) if sd.run else ("script", sd.name)
        phases = [("prepare", sd.prepare, "script")] if sd.prepare else []
        phases.append(("run", name, kind))
        if sd.eval:
            phases.append(("eval", sd.eval, "script"))
        for phase, target, how in phases:
            call = StepCall(step.id, phase, target, 1, 1, dict(step.with_), role=step.agent)
            if how == "native":
                lines.append(_line(call, "native", "", f"<native step {target}>", secrets))
                continue
            if how == "prompt":
                lines += _agent_lines(ctx, call, secrets)
                continue
            argv = argv_for(ctx, call, how)
            shown = shlex.join(argv) if isinstance(argv, list) else f"<{argv}>"
            lines.append(_line(call, how, "", shown, secrets))
    return lines


def _agent_lines(ctx: RunContext, call: StepCall, secrets: list[str]) -> list[str]:
    found = ctx.find(call.name)
    mount = mount_path(ctx.runs, call.step, 1) if call.role == VERIFIER and ctx.holdouts else None
    p = plan(ctx, call, mount, found.read_text() if found else "")
    env = f" env+=FACTORY_ROLE={VERIFIER} FACTORY_TOKEN={REDACTED}" if p.identity else ""
    note = "" if found else f" <prompt `{call.name}` not found>"
    out = [_line(call, p.kind, env, shlex.join(p.argv) + note, secrets)]
    if p.profile_path is not None:
        out.append(f"    settings: {p.profile_path}")
    return out


def _line(call: StepCall, kind: str, env: str, cmd: str, secrets: list[str]) -> str:
    role = f" [{call.role}]" if call.role else ""
    return redact(f"{call.step} {call.phase}{role} ({kind}){env}: {cmd}", secrets)
