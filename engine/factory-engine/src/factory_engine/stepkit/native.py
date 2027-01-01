"""Native steps: the ones that start agents or whole flows themselves.

They run in the engine's own process through `NativeRouter`, so every agent call goes through the
agent port (profiles, holdout isolation, logs), never around it:

* build-tasks: the fan-out. 2-3 builder visits at a time, each in its own task worktree; on the
  light path (a collapsed milestone) one builder visit builds every task in one worktree.
* builder-fix: one fix visit (per-task-and-kind budget from the ledger's `attempt` records).
* architecture-fix: one visit of a builder that may edit only ARCHITECTURE.md and docs/adr (D12).
* security-review: two reviewers (claude and codex roles) in parallel on one candidate SHA.
* run-flow: a flow of its own (a milestone per plan milestone, or the release) as a child run.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from fnmatch import fnmatch, fnmatchcase
from pathlib import Path
from typing import Any, cast

import jsonschema

from factory_engine import (
    cleanup,
    holdouts,
    integrate,
    ledger,
    leftovers,
    light,
    risk,
    spec_patch,
)
from factory_engine.basetip import change_doc
from factory_engine.close import closes_of
from factory_engine.config import (
    PARALLEL,
    TIERS,
    load_risk,
    milestones_max_parallel,
    names_requirement,
)
from factory_engine.context import RunContext, call_name, token_hash
from factory_engine.integrity import Violation, in_files
from factory_engine.ledger import code_sha
from factory_engine.plancheck import deps_of
from factory_engine.ports import AgentPort, Result, StepCall
from factory_engine.profiles import (
    ARCHITECTURE_EDITS,
    ARCHITECTURE_NAMES,
    PROTECTED,
    is_architecture_path,
)
from factory_engine.record import RunRecord, undetailed_ids, undetailed_reason
from factory_engine.scrub import scrubbed
from factory_engine.stepkit import (
    app,
    boards,
    hidden,
    itemreport,
    proof,
    publish,
    receipts,
    shots,
    standards,
    statechart,
    told,
    uicheck,
)
from factory_engine.stepkit import design as design_step
from factory_engine.stepkit.adr import write_index
from factory_engine.stepkit.app import free_port
from factory_engine.stepkit.checks import NOT_CODE, configured, spec_ids
from factory_engine.stepkit.findings import FIX_TOUCHES, blocks, finding_files, findings_of
from factory_engine.stepkit.kit import Kit, Shell, json_head, write_evidence
from factory_engine.stepkit.plan import next_requirement
from factory_engine.stepkit.receipts import KEPT, SETTLED, outcome
from factory_engine.stepkit.simple import only_evidence
from factory_engine.store import GitRefStore
from factory_engine.tasks import (
    ENGINE_ERROR,
    OWNER_PATHS,
    RETRIES,
    SESSION,
    Out,
    Tasks,
    TasksPort,
    approved_block,
    deferred,
    grant_files,
    mark_retry,
    ms_merged,
    open_round,
    same_visit,
    since_retry,
    waits_for,
)

# one set of builder slots per run: every milestone's thread shares the process
_SLOTS: dict[tuple[Path, int], threading.BoundedSemaphore] = {}
MAX_ROUNDS = 20
TASK_TRIES = 4  # 1.x allows 3 retries of a builder pass
KIND_MAP = {  # flow kind -> attempt kind (its budgets: builder 3, ux 3, gap 5)
    "builder": "builder", "suites": "builder", "gate": "builder", "bug": "builder",
    "tests": "builder", "ux": "ux", "gap": "gap",
    "conflict": "conflict", "release_fix": "release_fix", "standards": "builder",
    "review": "builder", "hidden": "hidden", "proof": "proof", "ui": "builder",
}  # fmt: skip
# The command that found the failure writes an `attempt` record itself: verify (gap),
# release-merge (a red check). builder-fix reads those, never adds one. A `bug` is not here:
# verify charges it as a `gap`, which the builder kind never counts, so every bug round
# charges its own budget here.
CHARGED_BY_FINDER = frozenset({"gap", "release_fix"})
# the fix rounds a milestone runs on its own code: each owns the files of the owner's findings
MILESTONE_FIXES = frozenset({"suites", "gate", "bug", "gap", "ux", "ui"})
RETRY_LIMIT = RETRIES
# one path segment; `(app)/` and `[id]` belong to it (route groups and dynamic routes)
ROUTE = r"\[{1,2}[\w.\-]+\]{1,2}(?=[/.])"
SEGMENT = rf"(?:\([\w.\-]+\)(?=/)|{ROUTE}|[\w@.+\-])+"
PATH_TOKEN = re.compile(rf"{SEGMENT}(?:/{SEGMENT})*")  # a repo path inside a finding's text
Subflow = Callable[[str, dict[str, Any], str, Path | None], RunRecord]


@dataclass
class NativeEnv:
    ctx: RunContext
    agent: AgentPort
    plan: dict[str, Any]
    shell: Shell
    subflow: Subflow | None = None
    make_tasks: Callable[[Path, dict[str, Any], str, dict[str, Any] | None], TasksPort] | None = (
        None
    )
    parent_record: Callable[[], RunRecord | None] | None = None  # the run that owns this child
    # sends a milestone's finished child record back to build when tasks are owed (a recovery)
    reopen: Callable[[dict[str, Any], str], None] | None = None

    def tasks(self, call: StepCall, ms: str, milestone: dict[str, Any] | None = None) -> TasksPort:
        """The task commands of milestone `ms`, run in the call's checkout."""
        cwd = Path(call.cwd) if call.cwd else self.ctx.cwd
        plan = {**self.plan, "change": call.inputs.get("change") or self.plan.get("change") or {}}
        if self.make_tasks:
            return self.make_tasks(cwd, plan, ms, milestone)
        with scrubbed(self.ctx.base_env, cwd) as env:
            return Tasks.for_run(
                cwd, plan, ms, milestone, dict(env)
            )  # the scrubbed env outlives it


class Metered:
    """The agent a native step sees: every call goes through, and its model, tokens, turns and
    cost are added up, so the step's span says what its agent visits cost."""

    def __init__(self, agent: AgentPort) -> None:
        self.agent = agent
        self.model: str | None = None
        self.tokens = self.turns = 0
        self.first_turn: int | None = None  # the first visit's: later ones resume its session
        self.cost = 0.0
        self.lock = threading.Lock()

    def run(self, call: StepCall) -> Result:
        res = self.agent.run(call)
        with self.lock:
            self.model = self.model or res.model
            self.tokens += res.tokens or 0
            self.turns += res.turns or 0
            self.first_turn = self.first_turn or res.first_turn
            self.cost += res.cost or 0.0
        return res


class NativeRouter:
    def __init__(self, env: NativeEnv) -> None:
        self.env = env

    def run(self, call: StepCall) -> Result:
        fn = NATIVE.get(call.name)
        if fn is None:
            return Result(log=f"no native step `{call.name}`")
        meter = Metered(self.env.agent)
        res = fn(call, replace(self.env, agent=meter))
        res.model = res.model or meter.model
        res.tokens = res.tokens or meter.tokens or None
        res.turns = res.turns or meter.turns or None
        res.first_turn = res.first_turn or meter.first_turn
        res.cost = res.cost or meter.cost or None
        self.write_log(call, res)
        return res

    def write_log(self, call: StepCall, res: Result) -> None:
        """A native step has no transcript of its own: its notes (what start and finish said per
        task) go to `<step>-v<n>-i<n>-native.log`, so a step that ends `none` leaves a trace."""
        status = res.output.get("status") if isinstance(res.output, dict) else None
        path = self.env.ctx.log_path(call).with_name(f"{call_name(call)}-native.log")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{call.name} status={status}\n{res.log}\n")
        except OSError:
            pass  # a log never fails a step


def cwd_of(call: StepCall, env: NativeEnv) -> Path:
    return Path(call.cwd) if call.cwd else env.ctx.cwd


def _agent_call(
    call: StepCall, prompt: str, inputs: dict[str, Any], role: str, cwd: Path | None
) -> StepCall:
    return StepCall(
        call.step,
        "run",
        prompt,
        call.visit,
        call.iteration,
        inputs,
        role=role,
        cwd=str(cwd) if cwd else None,
        schema=call.schema,
        since=call.since,
    )


def _fresh_log(env: NativeEnv, ask: StepCall) -> StepCall:
    """A retry, a resumed visit or a later round of the same step must not open the log of an
    earlier invocation (a retained PASS is checked against its own transcript): the first free
    `attempt` number names the call."""
    n = 1
    while env.ctx.log_path(replace(ask, inputs={**ask.inputs, "attempt": n})).exists():
        n += 1
    return replace(ask, inputs={**ask.inputs, "attempt": n}) if n > 1 else ask


def stopped(res: Result, log: str = "") -> Result:
    """The agent cannot run (usage limit, logged out): the native step stops at once with that
    reason, so the executor blocks the run (no finish, fallback or partial release follows)."""
    return Result(unavailable=res.unavailable, log=log or res.unavailable)


UNAVAILABLE_IN = re.compile(r"the agent is unavailable \(([^)]*)\)")


def child_unavailable(rec: RunRecord) -> str:
    """The reason a child run stopped because its agent cannot run (blocked, or parked for a
    login that expired), else ''."""
    found = UNAVAILABLE_IN.search(rec.reason or "") if rec.status in ("blocked", "park") else None
    return found.group(1) if found else ""


# ---- build-tasks ----


def _take_tip(call: StepCall, env: NativeEnv, m: dict[str, Any]) -> Result | None:
    """The owner's retry skips `refresh-from-tip`, so the moved base must reach the milestone
    branch here, before `target` records it: the same merge refresh does. A conflict stays in
    progress and parks the run with the files named; None when the branch has the tip."""
    change = dict(call.inputs.get("change") or env.plan.get("change") or {})
    cwd = Path(call.cwd) if call.cwd else env.ctx.cwd
    kit = Kit(cast(Any, None), cwd, env.shell)  # `integrate.update` needs only the shell and cwd
    ok, text = integrate.update(
        kit, dict(env.plan.get("shipping") or {}), str(change.get("slug", "")),
        str(change.get("planPath", "")),
    )  # fmt: skip
    if ok:
        return _take_cut(env, cwd, change, m)
    files = kit.shell.run(["git", "diff", "--name-only", "--diff-filter=U"], cwd)[1].split()
    return Result(
        output={"status": "none", "tasks": {}, "conflicted": files, "milestone": m},
        log=f"the base tip conflicts with {m['id']} in {', '.join(files) or 'the merge'}: "
        f"{text[-600:]}",
    )


def _take_cut(
    env: NativeEnv, cwd: Path, change: dict[str, Any], m: dict[str, Any]
) -> Result | None:
    """Origin may not hold the fix yet (it sits on the local base): the branch also takes the
    cut, as a fresh milestone would be cut from it. A conflict parks with the files named."""
    ship = dict(env.plan.get("shipping") or {})
    if ship.get("integration"):  # its tip is the local ref `integrate.update` already merged
        return None
    slug = str(change.get("slug", ""))
    try:
        cut = cut_ref(env, slug, ship, str(change.get("approved") or ""))
        _bring_to(env, cwd, f"milestone/{slug}-{m['id']}", cut)
    except RuntimeError as exc:
        return Result(output={"status": "none", "tasks": {}, "conflicted": [], "milestone": m},
                      log=str(exc))  # fmt: skip
    return None


def _builder_slot(env: NativeEnv) -> threading.BoundedSemaphore:
    """`roles.builder.maxParallel`: the task builders one run has at work, across its milestones."""
    size = env.ctx.role("builder").max_parallel
    return _SLOTS.setdefault((env.ctx.repo, size), threading.BoundedSemaphore(size))


def build_tasks(call: StepCall, env: NativeEnv) -> Result:
    m = dict(call.inputs["milestone"])
    tasks = env.tasks(call, m["id"], m)
    plan_tasks = {t["id"]: t for t in m.get("tasks", [])}
    tasks.settle_merged()
    approve_held(env, tasks, m["id"])  # the owner's answer to an earlier hold becomes a grant
    if call.inputs.get("retry"):  # the owner's retry: the fix steps get a fresh budget
        mark_retry(tasks, m["id"], call.inputs["retry"])
        if (stuck := _take_tip(call, env, m)) is not None:
            return stuck
    if m.get("session"):
        return build_session(call, env, tasks, m)
    tries: dict[str, int] = {}
    last: dict[str, str] = {}  # how each task's last visit ended, in one word
    notes: list[str] = []  # what start/finish said per task: the only trace of a refusal
    owner: dict[str, str] = {}  # tasks the gate hands to the owner, with the gate's line
    held: dict[str, list[dict[str, str]]] = {}  # and the protected paths each is held for
    blocked: dict[str, str] = {}  # tasks whose builder said blocked, with what it said
    waits: dict[str, str] = {}  # tasks that wait for a person, with the question
    refused: dict[str, str] = {}  # what finish said about a task's last pass, for its next one
    outside: dict[str, set[str]] = {}  # the files a task's last pass was refused for
    target = tasks.target()
    if not target.ok:
        notes.append(f"target: {target.text}")
    waiting = sync_needs(env, tasks, m, notes)
    rounds = 0
    for rounds in range(1, MAX_ROUNDS + 1):  # noqa: B007
        go = [t for t in tasks.runnable() if tries.get(t, 0) < TASK_TRIES]
        if not go:
            break
        batch = go[:PARALLEL]
        for t in batch:
            tries[t] = tries.get(t, 0) + 1

        def visit(t: str) -> tuple[str, str]:
            with _builder_slot(env):  # queued: no worktree or port is taken yet
                return _task_visit(
                    call, env, tasks, m, plan_tasks.get(t, {"id": t}), refused.get(t)
                )

        with ThreadPoolExecutor(len(batch)) as ex:
            said = list(ex.map(visit, batch))
        notes += [f"round {rounds} {t}: {w}: {n}" for t, (w, n) in zip(batch, said, strict=True)]
        if quota := next((n for w, n in said if w == "unavailable"), ""):
            return Result(unavailable=quota, log="\n".join(notes))
        for t, (word, text) in zip(batch, said, strict=True):
            last[t] = word
            again = word == "failed" and same_refusal(text) == same_refusal(refused.get(t, ""))
            refused[t] = "" if word == "accepted" else text
            if again:  # the builder was told exactly this and it came back: no third pass
                tries[t] = TASK_TRIES
                notes.append(f"{t}: refused twice for the same reason")
            gone = outside_files(text) if word == "failed" else set()
            if gone and gone == outside.get(
                t, set()
            ):  # the same files again: no builder will fix it
                tries[t] = TASK_TRIES
                notes.append(f"{t}: refused again for the same files: {', '.join(sorted(gone))}")
            outside[t] = gone
            if word == "owner":  # the owner's call: another builder visit changes nothing
                tries[t] = TASK_TRIES
                fails = [ln for ln in text.splitlines() if " FAIL " in ln]  # the gate's own reason
                owner[t] = fails[-1] if fails else text.splitlines()[0]
                held[t] = owner_paths(text)
            if word == "blocked":  # a missing prerequisite: the same base blocks it again
                tries[t] = TASK_TRIES
                blocked[t] = text
            if word == "waiting":
                tries[t] = TASK_TRIES
                waits[t] = text
    res = settled(tasks, m, plan_tasks, rounds, owner, notes, blocked, held, waits, m["id"], last)
    out = res.output or {}
    idle = not any(t in tries for t, o in (out.get("tasks") or {}).items() if o == "open")
    if waiting and res.output and (
        out["status"] == "none" or (out["status"] == "partial" and idle)
    ):  # fmt: skip
        res = replace(  # nothing could start: say whose merge it waits for, not a bare `none`
            res,
            output={**res.output, "status": "waiting", "pr": waiting},
            log=f"{receipts.WAITING_FOR_MERGE} {', '.join(waiting)}\n{res.log}",
        )
    return res


def sync_needs(
    env: NativeEnv, tasks: TasksPort, m: dict[str, Any], notes: list[str]
) -> list[str]:
    """An earlier milestone this one needs ships as its own PR, and the owner merges it (a squash
    merge leaves no commit of the milestone on the base, so the ledger's `merged` record is the
    only proof): record that merge once `gh` says the hand-off PR merged. Returns the URLs of
    the hand-off PRs still open, which the build then waits for. One at another commit than the
    checked one is not left to merge by itself, and `notes` says so."""
    recs = tasks.records()
    home = {t["id"]: x["id"] for x in env.plan.get("milestones") or [] for t in x.get("tasks", [])}
    needs = {home[n] for t in m.get("tasks", []) for n in t.get("needs", []) if n in home}
    open_prs: list[str] = []
    for nm in sorted(needs):
        hand = receipts.latest(recs, "handoff", M=nm)
        if nm == m["id"] or not hand or ms_merged(recs, nm):
            continue
        rc, out = env.shell.run(
            ["gh", "pr", "view", str(hand["pr"]), "--json",
             "state,url,headRefOid,baseRefName,mergeCommit"], env.ctx.repo)  # fmt: skip
        try:
            info = json_head(out) if rc == 0 else {}
        except ValueError:
            info = {}
        if info and hand.get("headSha") and info.get("headRefOid") != hand["headSha"]:
            why = f"PR {hand['pr']} of {nm} is not at the checked commit {hand['headSha'][:7]}"
            kit = Kit(cast(Any, None), env.ctx.repo, env.shell)
            left = publish.disarm(kit, str(hand["pr"])) if info.get("state") == "OPEN" else ""
            notes.append("; ".join(filter(None, [why, left])))
        if info.get("state") == "MERGED":
            tasks.add({"t": "merged", "kind": "pr", "M": nm, "pr": hand["pr"],
                       "headSha": info.get("headRefOid"), "base": info.get("baseRefName"),
                       "mergeSha": (info.get("mergeCommit") or {}).get("oid")})  # fmt: skip
        elif info.get("state") == "OPEN":
            open_prs.append(str(info.get("url") or hand.get("url") or hand["pr"]))
    return open_prs


def settled(
    tasks: TasksPort,
    m: dict[str, Any],
    plan_tasks: dict[str, Any],
    rounds: int,
    owner: dict[str, str],
    notes: list[str],
    blocked: dict[str, str] | None = None,
    held: dict[str, list[dict[str, str]]] | None = None,
    waits: dict[str, str] | None = None,
    ms: str = "",
    last: dict[str, str] | None = None,
) -> Result:
    """The build step's answer from what the ledger says each task came to. `milestone` is what
    every later step of the flow reads: on the light path the builder's change.md gave it its
    requirements and files."""
    ms = m["id"]
    recs = tasks.records()
    outcomes = {t: outcome(recs, ms, t) or "open" for t in plan_tasks}
    kept = [t for t, o in outcomes.items() if o in KEPT]
    done = bool(outcomes) and all(o in SETTLED for o in outcomes.values()) and bool(kept)
    status = "done" if done else "partial" if kept else "none"
    broken = any(ENGINE_ERROR in t for t in (blocked or {}).values())
    # the task stays open and no later step passes: park now (`none`)
    if owner or broken or waits:
        status = "none"
    reopen = {"reopenAt": "build"} if "open" in outcomes.values() else {}  # retry rebuilds
    head = [f"owner decision needed: {t}: {why}" for t, why in owner.items()]
    if waits:  # first: the owner's question reads it from the stop reason
        asks = "; ".join(f"{t}: {q}" for t, q in waits.items())
        head = [f"{receipts.WAITS_FOR_PERSON} {asks}", *head]
    head += [f"blocked, nothing built: {why}" for why in (blocked or {}).values()]
    if status == "partial" and not head:  # the stop reason, in the engine's words: a command's
        # output in it could read like another kind of stop. What was said is in the notes below
        head = [f"{t} is still open, its last visit: {(last or {}).get(t, 'none')}"
                for t, o in outcomes.items() if o not in SETTLED]  # fmt: skip
    return Result(
        output={
            "status": status,
            "tasks": outcomes,
            "rounds": rounds,
            "owner": owner,
            **({"blocked": blocked} if blocked else {}),
            **({"waits": waits} if waits else {}),
            "milestone": m,
            **reopen,
        },
        log="\n".join([*head, f"{status}: {outcomes}", *notes]),
        items=[owner_item(ms or m["id"], t, v) for t, v in (held or {}).items() if v],
    )


def build_session(call: StepCall, env: NativeEnv, tasks: TasksPort, m: dict[str, Any]) -> Result:
    """The light path: one builder visit builds every task of the change in plan order in one
    worktree. Code then checks the whole pass against the tasks' files and merges it as one unit
    (`finish_session`). A refusal goes back to the same builder in the same worktree."""
    plan_tasks = {t["id"]: t for t in m.get("tasks", [])}
    notes: list[str] = []
    owner: dict[str, str] = {}
    held: dict[str, list[dict[str, str]]] = {}
    blocked: dict[str, str] = {}
    waits: dict[str, str] = {}
    approve_held(env, tasks, m["id"])
    if not (target := tasks.target()).ok:
        notes.append(f"target: {target.text}")
    refused, rounds = "", 0
    for rounds in range(1, TASK_TRIES + 1):  # noqa: B007
        todo = tasks.session_tasks()
        if not todo:
            if env.plan.get("light") and rounds == 1:
                # it merged, and the engine stopped before this step's answer, the only place
                # that holds what change.md said, was stored
                if problem := adopt_change(env, tasks, m, cwd_of(call, env)):
                    blocked.update({t: problem for t in list(plan_tasks)[:1]})
            break
        with _builder_slot(env):
            owed = [plan_tasks[t] for t in todo]
            word, text = _session_visit(call, env, tasks, m, owed, refused, waits)
        notes.append(f"round {rounds}: {word}: {text}")
        if word == "unavailable":
            return Result(unavailable=text, log="\n".join(notes))
        if word in ("accepted", "waiting"):
            break
        again = word == "failed" and same_refusal(text) == same_refusal(refused)
        refused = text
        if again:
            notes.append("refused twice for the same reason")
            break
        if word == "blocked":  # a missing prerequisite: the same base blocks it again
            blocked.update({t: text for t in todo[:1]})
            break
        if word == "owner":  # the owner's call: another builder visit changes nothing
            fails = [ln for ln in text.splitlines() if " FAIL " in ln]
            owner.update({t: fails[-1] if fails else text.splitlines()[0] for t in todo[:1]})
            held.update({t: owner_paths(text) for t in todo[:1]})
            break
    return settled(tasks, m, plan_tasks, rounds, owner, notes, blocked, held, waits, ms=m["id"])


def _session_visit(
    call: StepCall,
    env: NativeEnv,
    tasks: TasksPort,
    m: dict[str, Any],
    todo: list[dict[str, Any]],
    refused: str,
    waits: dict[str, str] | None = None,
) -> tuple[str, str]:
    """One builder visit over every task still owed: (accepted | waiting | owner | failed |
    start-failed | unavailable, what finish said). `waits` takes the tasks that wait for a person,
    with the question of each."""
    started = tasks.start(SESSION)
    if not started.ok or started.path is None:
        return "start-failed", started.text[-400:]
    wt = started.path
    brief: dict[str, Any] = {"milestone": m, "tasks": todo, "worktree": str(wt),
                             "port": free_port(),
                             "namesRequirement": names_requirement(env.ctx.repo),
                             "checks": _checks(env), "setup": env.plan.get("setup"),
                             "baselines": _baselines(env),
                             "evidenceDir": evidence_dir(env),
                             "planDir": plan_dir(env)}  # fmt: skip
    if started.reqs:
        brief["requirements"] = started.reqs
    if call.inputs.get("divergence"):
        brief["divergence"] = call.inputs["divergence"]
    if refused:
        brief["refused"] = refused
    brief["agentFiles"] = {t["id"]: standards.agent_files(wt, owned_files(t)) for t in todo}
    if env.plan.get("light"):  # no plan: the builder writes change.md from the issue
        brief["issue"], brief["change"] = env.plan.get("issueText"), env.plan.get("change")
        brief["acceptance"] = light.acceptance(str(env.plan.get("issueText") or ""))
        brief["nextRequirement"] = next_requirement(wt)
    said = _builder_visit(call, env, m, wt, "build-tasks/prompt.md", brief)
    first = said.output
    latest = {
        str(r.get("req")): r.get("result") for r in tasks.records() if r.get("t") == "evidence"
    }  # the last word per requirement: a later FAIL wins
    proved = {req for req, result in latest.items() if result == "PASS"}
    said = checked_visit(call, env, m, wt, "build-tasks/prompt.md", brief, said, proved)
    if said.unavailable:
        return "unavailable", said.unavailable
    if env.plan.get("light") and (problem := adopt_change(env, tasks, m, wt)):
        return "failed", problem
    ids = [t["id"] for t in todo]
    gap = ""
    if set(ids) - set(waits_for(said.output, ids)):  # all wait: no fix whose test to judge yet
        said, gap = bug_gate(call, env, m, wt, "build-tasks/prompt.md", brief, said, tasks)
    if said.unavailable:
        return "unavailable", said.unavailable
    if gap:
        return "failed", gap
    said = replace(said, output=still_said(first, said.output))
    sha = task_head(env, wt)
    fin = tasks.finish_session(ids, said.output or {})
    word = _word(fin)
    if waits is not None:
        waits.update(fin.waiting)
    text = fin.text[-1500:]
    # a refused visit's live proof is kept too: the resumed visit may report less (its proof still
    # has to fit its own transcript and the final code to count)
    if not fin.dirty:  # uncommitted work is not what HEAD (and the release) holds
        seen = record_evidence(tasks, said.output, m["id"], SESSION, sha, said.log_name)
        text += "" if word == "unavailable" else seen  # that text is the run's stop reason
    return word, text


TEST_FILE = re.compile(
    r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*$|[._-](test|spec)\.[A-Za-z]+$"
)


def bug_gate(
    call: StepCall, env: NativeEnv, m: dict[str, Any], wt: Path, prompt: str,
    brief: dict[str, Any], said: Result, tasks: TasksPort | None = None,
) -> tuple[Result, str]:  # fmt: skip
    """A bug's fix goes back once when its regression test passes on the base; the gap that is
    left after that is returned for the caller to fail the visit with. A failure the gate cannot
    attribute to the new test is recorded for the owner's sample (the PR carries the label)."""

    def note(flag: str) -> None:
        if flag and tasks is not None:
            tasks.add({"t": "sample", "why": flag})

    gap, flag = bug_check(env, wt, m)
    if not gap or not said.session:
        note(flag)
        return said, gap
    again = _builder_visit(
        call, env, m, wt, prompt, {k: v for k, v in brief.items() if k != "refused"},
        said.session, gap,
    )  # fmt: skip
    if again.unavailable or again.output is None:
        return (again if again.unavailable else said), gap
    again = _seen_here(env, wt, again)
    gap, flag = bug_check(env, wt, m)
    note(flag)
    return again, gap


def evidence_dir(env: NativeEnv) -> str:
    """Where a builder saves screenshots: the change's evidence folder in the repo root, outside
    every worktree (an accepted task's worktree is removed), git-excluded like every report."""
    slug = str((env.plan.get("change") or {}).get("slug") or "change")
    folder = f"changes/{slug}/evidence"
    write_evidence(env.ctx.repo, f"{folder}/.keep", "")
    return str(env.ctx.repo / folder)


def plan_dir(env: NativeEnv) -> str:
    """The approved change folder (plan.md, delta.md, design notes) in the run repo. A normal
    plan is not on the base a task worktree is cut from, so the builder reads it here: the
    profile grants this one folder read-only, and the brief names it."""
    slug = str((env.plan.get("change") or {}).get("slug") or "change")
    return str(env.ctx.repo / "changes" / slug)


def change_notes(plan: dict[str, Any], root: Path) -> light.ChangeNotes:
    """The builder's `changes/<slug>/change.md` in `root`, parsed (empty when it is missing)."""
    slug = str((plan.get("change") or {}).get("slug") or "")
    file = root / "changes" / slug / "change.md"
    notes = light.parse(file.read_text()) if file.is_file() else light.ChangeNotes()
    notes.flag_cmd = str(proof.proof_config(root).get("flag") or "")  # a listed flag needs it
    approved = (plan.get("change") or {}).get("approved")
    if ux := change_doc(root, slug, approved, "ux.md"):  # the approved design's states join
        design_step.add_states(notes, ux)
    return notes


def adopt_change(env: NativeEnv, tasks: TasksPort, m: dict[str, Any], wt: Path) -> str:
    """The light path's feed: the requirement ids, files and check of the builder's change.md
    become the milestone's, so the session is checked against the files it said it would touch.
    "" when adopted, else what the builder must fix."""
    notes = change_notes(env.plan, wt)
    valid = {a["id"] for a in light.acceptance(str(env.plan.get("issueText") or ""))}
    taken = spec_ids(wt)  # a requirement id of the repo's specs belongs to the repo's own checks
    problems = [
        *notes.problems(),
        *notes.unknown(valid),
        *(f"{r}: the id is a requirement of the repo's specs; use the next free id"
          for r in notes.requirements if r in taken),
    ]  # fmt: skip
    if problems:
        slug = (env.plan.get("change") or {}).get("slug")
        return f"INTEGRITY FAIL changes/{slug}/change.md is incomplete: " + "; ".join(problems)
    adopted = light.apply({"milestones": [m]}, notes)["milestones"][0]
    tasks.set_milestone(adopted)
    m.update(adopted)  # the build step's output carries it: every later step reads that one
    return ""


def _builder_visit(
    call: StepCall,
    env: NativeEnv,
    m: dict[str, Any],
    wt: Path,
    prompt: str,
    brief: dict[str, Any],
    session: str | None = None,
    extra: str = "",
) -> Result:
    """One builder visit in `wt`. When the plan or repo config names a start command and a health
    URL, code starts the app in the worktree first and hands the builder `app` (or `appError`) to
    prove its change against; the app is stopped when the visit ends, whatever the builder did."""
    ins = {"change": call.inputs.get("change") or env.plan.get("change"), "milestone": m,
           "start": env.plan.get("start"), "health": env.plan.get("health")}  # fmt: skip
    with scrubbed(env.ctx.base_env, wt) as clean:  # the app never sees production credentials
        was = app.tracked_dirty(wt)
        brief = {**brief, **app.begin(ins, wt, clean)}
        # what the app start itself rewrote (a dev server touching AGENTS.md): not the builder's
        dirtied = app.tracked_dirty(wt) - was if "app" in brief else set()
        since = app.head(wt)
        try:
            ask = _fresh_log(env, _agent_call(call, prompt, brief, "builder", wt))
            if (
                session
            ):  # a resumed prompt omits its inputs: the refusal and the new URL go as feedback
                note = [f"refused: {brief['refused']}"] if brief.get("refused") else []
                if brief.get("granted"):
                    names = ", ".join(brief["granted"])
                    note.append(f"granted: these files are yours now, fix the cause there: {names}")
                note += [extra] * bool(extra)
                if "app" in brief:
                    note.append(
                        f"The app now runs at {brief['app']['url']}; the earlier URL is gone."
                    )
                ask = replace(ask, session=session, feedback="\n".join(note) or None)
            return withheld(replace(env.agent.run(ask), log_name=call_name(ask)))
        finally:
            app.end(ins, wt)
            if dirtied:
                listed = change_notes(env.plan, wt).files
                app.restore_app_dirt(
                    wt, dirtied, since, lambda p: any(fnmatch(p, g) for g in listed)
                )


def withheld(said: Result) -> Result:
    """A builder that says `blocked` after the engine's own permission profile refused it commands
    is not blocked: the engine withheld what it needed. That is an engine fault, never an answer,
    so the run stops naming the refused commands (a `blocked` row would otherwise stand as the
    item's exact reason and the owner be asked to accept it). One that names the files it `needs`
    is blocked by those, whatever else was refused (a clean-up `rm -rf` at the end of a visit)."""
    out = said.output or {}
    if not (said.denied and itemreport.claims_blocked(out)):
        return said
    if out.get("status") == "blocked" and out.get("needs"):
        return said
    refused = "; ".join(dict.fromkeys(said.denied[:5]))
    return replace(
        said,
        unavailable=f"the permission profile refused the builder commands, so its `blocked` is "
        f"not an answer, an engine fault: {refused}",
    )


def _rows(said: Result) -> list[Any]:
    """The visit's evidence rows, each dict stamped with the visit's own log: code names the
    transcript a row is judged against and recorded under, never the builder."""
    raw = (said.output or {}).get("evidence")
    if not isinstance(raw, list):
        return []
    return [{**e, "log": said.log_name} if isinstance(e, dict) else e for e in raw]


def _seen_here(env: NativeEnv, wt: Path, said: Result) -> Result:
    """A visit's answer with its evidence rows naming the commit the visit ended on: a later visit
    of the session may change the code, and the rows it does not restate were not seen on it."""
    if not (rows := _rows(said)) or not (head := task_head(env, wt)):
        return said
    rows = [{**r, "sha": head} if isinstance(r, dict) else r for r in rows]
    return replace(said, output={**(said.output or {}), "evidence": rows})


def unfit_evidence(env: NativeEnv, wt: Path, said: Result) -> dict[str, str]:
    """req -> why, for each PASS row of this visit whose proof does not fit its requirement's kind:
    the final check's own proof rule (`proof.check`), applied while the builder's session is open.
    Empty when there is no change.md or no transcript of this visit to judge by."""
    notes = change_notes(env.plan, wt)
    slug = str((env.plan.get("change") or {}).get("slug") or "")
    visits = proof.builder_visits(env.ctx.repo, slug) if slug else None
    rows = [
        r for r in _rows(said)
        if isinstance(r, dict) and str(r.get("result", "")).upper() == "PASS"
        and all(str(r.get(k) or "").strip() for k in ("req", "command", "observed"))
    ]  # fmt: skip
    if not (notes.requirements and rows and visits and said.log_name in visits):
        return {}
    runs = [r for v in visits.values() for r in v]
    gaps = proof.check(notes, rows, runs, wt, proof.drivers(env.ctx.repo), visits).gaps()
    return {
        str(r["req"]): gaps[str(r["req"])]
        for r in rows
        if gaps.get(str(r["req"])) and gaps[str(r["req"])] != proof.BOARDS_BY_VISION
    }


def proved_reqs(records: list[dict[str, Any]]) -> set[str]:
    """The requirements whose last recorded evidence is a PASS (a later FAIL supersedes it)."""
    latest = {str(r.get("req")): r.get("result") for r in records if r.get("t") == "evidence"}
    return {req for req, result in latest.items() if result == "PASS"}


def unproven(env: NativeEnv, wt: Path, said: Result, proved: set[str]) -> list[str]:
    """The requirements of change.md with no PASS row in this visit and none recorded by an
    earlier pass (`proved`): without one the final check opens a whole proof round for it."""
    need = ("req", "command", "observed")
    have = {str(r["req"]) for r in _rows(said) if isinstance(r, dict)
            and str(r.get("result", "")).upper() == "PASS"
            and all(str(r.get(k) or "").strip() for k in need)}  # fmt: skip
    return [r for r in change_notes(env.plan, wt).requirements if r not in have | proved]


UNFIT_ASK = (
    "Your evidence for these requirements does not fit, so the final check cannot credit it:\n"
    "{lines}\nRun each proof command again as ONE Bash call (never chained with `&&` or `;`), "
    "copy a contiguous excerpt of its output exactly into `observed` (never `...`), and answer "
    "again with the corrected `evidence` rows only: a row that was fine stays recorded."
)
LACKING_ASK = (
    "You gave no PASS evidence for: {reqs}. Prove each now, in this session, and answer with "
    "those `evidence` rows only. {data}."
)
DATA_PROOF = (
    "A requirement the live app cannot seed or drive (a data or unit-level one): run its own test "
    "file alone in ONE Bash call with the per-test reporter "
    "(`vitest run <file> --reporter=verbose`, `pytest -v <file>`) "
    "and quote the line naming the requirement (or the test) that shows it passed as `observed`: "
    "that row is PASS; a FAILED or SKIPPED line is never PASS"
)


def checked_visit(
    call: StepCall,
    env: NativeEnv,
    m: dict[str, Any],
    wt: Path,
    prompt: str,
    brief: dict[str, Any],
    said: Result,
    proved: set[str] | None = None,
) -> Result:
    """Bad or missing proof goes back before the pass is accepted: when a PASS row does not fit, or
    (with `proved`, the requirements an earlier pass already proved) a requirement has none, the
    still-open session gets the reasons once, so the builder runs the command and copies the
    output while it is warm (a proof round later costs a whole cold session). What it re-answers
    replaces those rows; every other row, and the proof round as the fallback, stay as they are."""
    if said.output is None or said.unavailable:
        return said
    said = replace(said, output={**said.output, "evidence": _rows(said)}) if _rows(said) else said
    bad = unfit_evidence(env, wt, said)
    said = _seen_here(env, wt, said)
    lacking = [] if proved is None else [r for r in unproven(env, wt, said, proved) if r not in bad]
    if not (bad or lacking) or not said.session:
        return said
    lines = "\n".join(f"- {req}: {why}" for req, why in bad.items())
    asks = [UNFIT_ASK.format(lines=lines)] * bool(bad)
    if lacking:
        asks.append(LACKING_ASK.format(reqs=", ".join(lacking), data=DATA_PROOF))
    again = _builder_visit(
        call, env, m, wt, prompt, {k: v for k, v in brief.items() if k != "refused"},
        said.session, "\n".join(asks),
    )  # fmt: skip
    if again.unavailable or again.output is None:
        return again if again.unavailable else said
    again = _seen_here(env, wt, again)
    redone = {proof.row_key(r) for r in _rows(again) if isinstance(r, dict)}
    kept = [r for r in _rows(said) if not (isinstance(r, dict) and proof.row_key(r) in redone)]
    merged = _round_said(said.output, again.output)
    return replace(again, output={**merged, "evidence": [*kept, *_rows(again)]})


OUTSIDE = re.compile(r"INTEGRITY FAIL outside [^:\n]+: (.+)")


# what differs between two runs of one failure: the retry count, a hash, a time of day, a duration
_VOLATILE = re.compile(
    r" [(]retry \d+ of \d+[)]"
    r"|\b(?=[a-f]*\d)(?=\d*[a-f])[0-9a-f]{7,}\b"
    r"|\b\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?\b"
    r"|\b\d+(?:\.\d+)? ?(?:ms|s|sec|seconds|min)\b"
)


def same_refusal(text: str) -> str:
    """What a refusal says, apart from what differs from run to run. Counts and requirement ids
    stay: "5 failed" then "1 failed" is progress."""
    return _VOLATILE.sub("#", text)


def outside_files(text: str) -> set[str]:
    """The files an integrity refusal names as outside the task."""
    return set(OUTSIDE.findall(text))


def _baselines(env: NativeEnv) -> list[str]:
    """The baseline files the plan declares: the one baseline edit a builder may make (shrink only,
    `integrity` refuses anything else)."""
    # the engine plan carries no `baselines`: the approved commit's block does, as in `for_run`
    plan = {**approved_block(env.ctx.repo, env.plan), **env.plan}
    return sorted(plan.get("baselines") or {})


def _is_closed(path: str, protected: Any, baselines: Any = ()) -> bool:
    """A path no grant may open: protected, or a baseline file the plan does not declare."""
    globs = [*PROTECTED, *(protected or [])]
    undeclared = path not in baselines and any(
        fnmatchcase(path, g) for g in (".fitness/*", "*baseline*.json")
    )
    return undeclared or any(fnmatchcase(path, g) for g in globs)


def _checks(env: NativeEnv) -> list[str]:
    """The repo's configured check commands: what a builder runs before it finishes."""
    return [str(c["command"]) for c in configured(env.ctx.repo)]


TEST_ASK = (
    "\n`needs` never opens an existing test or its stored output: {files}. When a sentence of the "
    "issue or approved delta requires the change, name each in `.factory-test-edit.json` with that "
    "sentence as its `quote` (a stored output file has no `block`), then update it."
)


def _task_visit(
    call: StepCall,
    env: NativeEnv,
    tasks: TasksPort,
    m: dict[str, Any],
    task: dict[str, Any],
    refused: str | None = None,
) -> tuple[str, str]:
    """One builder visit: (accepted | owner | failed | start-failed | unavailable, what finish
    said)."""
    started = tasks.start(task["id"])
    if started.kind == "merged":
        return "accepted", started.text
    if not started.ok or started.path is None:
        return "start-failed", started.text[-400:]
    wt = started.path
    brief: dict[str, Any] = {"milestone": m, "task": task, "worktree": str(wt), "port": free_port(),
                             "namesRequirement": names_requirement(env.ctx.repo),
                             "checks": _checks(env), "setup": env.plan.get("setup"),
                             "baselines": _baselines(env),
                             "evidenceDir": evidence_dir(env),
                             "planDir": plan_dir(env)}  # fmt: skip
    if started.reqs:
        brief["requirements"] = started.reqs
    if call.inputs.get("divergence"):  # what the premise check found false: build to the code
        brief["divergence"] = call.inputs["divergence"]
    if refused:
        brief["refused"] = refused
    if granted := grant_files(tasks.records(), m["id"], "widen", task["id"]):
        brief["granted"] = granted
    brief["agentFiles"] = {task["id"]: standards.agent_files(wt, owned_files(task))}
    said = _builder_visit(call, env, m, wt, "build-tasks/prompt.md", brief)
    first = said.output
    said = checked_visit(call, env, m, wt, "build-tasks/prompt.md", brief, said)
    if said.unavailable:  # no finish: the task stays open for the resumed run
        return "unavailable", said.unavailable
    said = replace(said, output=still_said(first, said.output))
    gap = ""
    if not waits_for(said.output, [task["id"]]):
        said, gap = bug_gate(call, env, m, wt, "build-tasks/prompt.md", brief, said, tasks)
    if said.unavailable:
        return "unavailable", said.unavailable
    if gap:
        return "failed", gap
    sha = task_head(env, wt)
    fin = tasks.finish(task["id"], said.output or {})
    word = _word(fin)
    if word == "waiting":
        return word, fin.waiting[task["id"]]
    text = fin.text[-1500:]
    if fin.ok:
        text += record_evidence(tasks, said.output, m["id"], task["id"], sha, said.log_name)
    elif word not in ("owner", "unavailable"):
        have = [*owned_files(task), *granted]
        asked = (said.output or {}).get("needs")
        names = [p for p in asked if isinstance(p, str)] if isinstance(asked, list) else []
        pinned = [p for p in names if TEST_FILE.search(p) and not in_files(p, have)]
        if pinned:
            text += TEST_ASK.format(files=", ".join(pinned))
        if more := free_files(env, said.output, have, tasks.records(), m["id"]):
            tasks.grant("widen", more, "nobody else works on the file", task["id"])
            return "failed", f"{text}\ngranted for the next pass: {', '.join(more)}"
    return word, text


def _word(fin: Out) -> str:
    """What a finish came to, for the build loop: accepted | owner | blocked | waiting |
    unavailable | failed."""
    known = ("owner", "blocked", "waiting", "unavailable")
    return "accepted" if fin.ok else fin.kind if fin.kind in known else "failed"


def build_eval_outcome(output: dict[str, Any] | None) -> str:
    return str((output or {}).get("status", "none"))


# ---- builder-fix ----


GATE_FAIL = re.compile(r"^GATE (\w+) FAIL", re.M)
OWNER_APPROVAL = "owner-approval"  # the item kind a milestone opens for protected changes


def approved_items(env: NativeEnv, ms: str) -> list[dict[str, Any]]:
    """The owner-approval items of milestone `ms` whose question the owner answered `accept`
    (with the question id as `qid`). A milestone runs as a child `<run>/<M>`; its items bubble
    up to the parent, which owns the questions, so the child reads the answer from the
    parent's record."""
    parent = env.ctx.run_id.rpartition("/")[0]
    if env.parent_record is None and not parent:
        return []  # not a child run: nobody above it to ask
    rec = (env.parent_record or GitRefStore(env.ctx.repo, parent).load)()
    if rec is None:
        return []
    out: list[dict[str, Any]] = []
    for q in rec.questions:
        if q.get("kind") != "item" or q.get("status") != "answered" or q.get("recorded") is False:
            continue  # `recorded` False: the ledger does not hold the answer yet
        accepted = any(o["key"] == q["answer"] and o["action"] == "accept" for o in q["options"])
        item = next((i for i in rec.items if i["id"] == q["id"]), None)
        if accepted and item and item.get("kind") == OWNER_APPROVAL and item.get("milestone") == ms:
            out.append({**item, "qid": q["id"]})
    return out


def owner_findings(env: NativeEnv) -> tuple[list[str], list[str]]:
    """The files and texts of the open findings the owner filed on the parent run
    (`factory finding`): a milestone's fix round owns those files and reads those texts, so a
    finding is not stranded until the release when the failure is in a milestone."""
    from factory_engine.questions import OWNER_STEP

    parent = env.ctx.run_id.rpartition("/")[0]
    if env.parent_record is None and not parent:
        return [], []
    rec = (env.parent_record or GitRefStore(env.ctx.repo, parent).load)()
    files: set[str] = set()
    texts: list[str] = []
    for item in rec.items if rec else []:
        if item.get("step") == OWNER_STEP and not item.get("closed") and item.get("finding"):
            f = item["finding"]
            files |= set(f.get("files") or [f["file"]])
            texts.append(str(item["reason"]))
    return sorted(files), texts


def owner_answer(env: NativeEnv, ms: str, paths: list[str]) -> str | None:
    """The id of the parent run's question the owner answered `accept` for exactly these paths of
    this milestone."""
    for item in approved_items(env, ms):
        if sorted(item.get("paths") or []) == paths:
            return str(item["qid"])
    return None


def owner_paths(text: str) -> list[dict[str, str]]:
    """The protected paths a build pass was held for: the `OWNER PATHS` line `finish` ends with."""
    for ln in reversed(text.splitlines()):
        if ln.startswith(OWNER_PATHS):
            try:
                return [x for x in json.loads(ln[len(OWNER_PATHS) :]) if x.get("path")]
            except ValueError:
                return []
    return []


def owner_item(ms: str, task: str, held: list[dict[str, str]]) -> dict[str, Any]:
    """The owner-approval item for a task the gate held for protected paths: the exact paths."""
    paths = sorted({h["path"] for h in held})
    what = "; ".join(
        _owner_line(Violation("owner", h["why"], h["path"])) for h in sorted(held, key=_by_path)
    )
    reason = f"{ms} task {task} changes files only you may approve: {what}"
    return {"kind": OWNER_APPROVAL, "milestone": ms, "task": task, "paths": paths,
            "reason": reason}  # fmt: skip


def _by_path(h: dict[str, str]) -> str:
    return h["path"]


def approve_held(env: NativeEnv, tasks: TasksPort, ms: str) -> None:
    """Record, once, the owner's accepted answer for a held task as an `owner` grant: the task's
    next build pass is checked with those paths approved."""
    have = set(grant_files(tasks.records(), ms, "owner"))
    for item in approved_items(env, ms):
        if item.get("task") and (new := [p for p in item.get("paths") or [] if p not in have]):
            tasks.grant("owner", new, f"owner approved: {item['qid']}", str(item["task"]))
            have |= set(new)


def _owner_line(v: Violation) -> str:
    what = v.why.split(":")[0] + (" (scripts)" if "the scripts of" in v.why else "")
    return f"{v.path} ({what})"


def owner_stop(
    env: NativeEnv, tasks: TasksPort, ms: str, kind: str, log: str
) -> tuple[Result | None, list[Violation]]:
    """A failing gate whose integrity lines the owner alone may approve. Only integrity failed and
    every violation is the owner's: no builder can fix it, so the milestone either records the
    owner's accepted answer as a grant, or stops and opens an `owner-approval` item. Mixed with
    anything a builder can fix, the owner lines are returned for the builder's brief."""
    if "INTEGRITY FAIL" not in log:
        return None, []
    found = tasks.integrity_now().violations
    owner = [v for v in found if v.kind == "owner"]
    if not owner:
        return None, []
    paths = sorted({v.path for v in owner})
    only = len(owner) == len(found) and all(v.path for v in owner) and (
        set(GATE_FAIL.findall(log)) == {"integrity"}
    )  # fmt: skip
    if not only:
        return None, owner
    if said := owner_answer(env, ms, paths):
        tasks.grant("owner", paths, f"owner approved: {said}")
        return Result(
            output={"status": "done", "kind": kind, "attempt": 0, "approved": said},
            log=f"{said}: the owner approved {', '.join(paths)}; the gate runs again",
        ), owner
    reason = f"{ms} changes files only you may approve: " + "; ".join(
        _owner_line(v) for v in sorted(owner, key=lambda v: v.path)
    )
    return Result(
        output={"status": "exhausted", "kind": kind, "attempt": 0, "owner": paths},
        log=f"{reason}. No builder can fix this; the run stops for your approval.",
        items=[{"kind": OWNER_APPROVAL, "milestone": ms, "paths": paths, "reason": reason}],
    ), owner


MERGE = "base-merge"  # the `round` row of a base merge a builder concludes, which has no task


def _by(call: StepCall, env: NativeEnv) -> list[Any]:
    return [env.ctx.run_id, call.step, call.visit]


def _same_visit(row: Mapping[str, Any] | None, call: StepCall, env: NativeEnv) -> bool:
    return same_visit(row, _by(call, env), call.since)


def _begin(
    call: StepCall, env: NativeEnv, tasks: TasksPort, ms: str, task: str, **more: Any
) -> None:
    tasks.add({"t": "round", "M": ms, "T": task, "state": "begun", "by": _by(call, env),
               "driver": token_hash(env.ctx.token)[:12], **more})  # fmt: skip


def _end(
    call: StepCall, env: NativeEnv, tasks: TasksPort, ms: str, task: str, res: Result | None,
    **more: Any,
) -> None:  # fmt: skip
    """The round's result on record, for the process that began it last and no other
    (`ledger.Superseded`)."""
    if res is not None:
        more["answer"] = {"output": res.output, "outcome": res.outcome, "log": res.log,
                          "items": res.items}  # fmt: skip
    tasks.add({"t": "round", "M": ms, "T": task, "state": "ended", "by": _by(call, env),
               "driver": token_hash(env.ctx.token)[:12], **more})  # fmt: skip


def builder_fix(call: StepCall, env: NativeEnv) -> Result:
    """One fix round. Its begin and its end are on record, so a round the engine was stopped in is
    taken up again (`open_round`) instead of leaving its commits on a branch nobody reads. The
    record names the visit (`by`) and holds what it answered: a visit the engine was stopped in
    after its round ended has that for its answer."""
    m = dict(call.inputs["milestone"])
    tasks = env.tasks(call, m["id"], m)
    mine = [r for r in tasks.records() if r.get("t") == "round" and r.get("M") == m["id"]]
    last = mine[-1] if mine else {}
    if last.get("answer") and _same_visit(last, call, env):
        return Result(**last["answer"])
    res = _fix_round(call, env, m, tasks)
    task = (res.output or {}).get("task")  # none: this visit ran no round, or its agent could not
    if task:  # its end is on record already when another process took it over: not this one's
        ledger.still_mine(tasks.records(), {"t": "round", "M": m["id"], "T": task, "state": "ended",
                                            "driver": token_hash(env.ctx.token)[:12]})  # fmt: skip
    if task and task == open_round(tasks.records(), m["id"]):
        # what a review must have looked at since, before it can close a finding of this round
        done = (res.output or {}).get("status") == "done"
        landed = {"landed": task_head(env, cwd_of(call, env))} if done else {}
        _end(call, env, tasks, m["id"], task, res, **landed)
    return res


def _landed(kind: str, task: str) -> Result:
    """A round whose code merged before the engine stopped: no builder again, every check next."""
    changed = {"changed": True} if kind == "proof" else {}
    return Result(output={"status": "done", "kind": kind, "attempt": 0, "task": task, **changed},
                  log=f"{task} had landed when the engine stopped")  # fmt: skip


def _fix_round(call: StepCall, env: NativeEnv, m: dict[str, Any], tasks: TasksPort) -> Result:
    ins, ms, cwd = call.inputs, m["id"], cwd_of(call, env)
    tasks.settle_merged()
    if ins.get("retry"):  # the owner's retry of a stopped fix: a fresh attempt budget (r3 release)
        mark_retry(tasks, ms, ins["retry"])
    kind = str(ins.get("kind", "builder"))
    log = ins.get("log")
    if kind in ("bug", "gap"):  # whatever the flow binds: the checker's own answer stays out
        log = told.order(str(log or ""), tasks.records(), ms)
    what = (log if isinstance(log, str) else str(log))[:200]
    owner: list[Violation] = []
    if kind in ("suites", "gate"):  # before any attempt is charged
        if tasks.target_moved():  # the gate re-pins its base itself: measure again, no builder
            return Result(output={"status": "done", "kind": kind, "attempt": 0, "moved": True},
                          log="the gate's base moved: measure again")  # fmt: skip
        stale = str(log).startswith(receipts.STALE_SUITES) and "; " not in str(log)
        if kind == "gate" and stale:  # not a code bug: the suites run again on this code
            return Result(output={"status": "done", "kind": kind, "attempt": 0, "stale": True},
                          log="the suites ran on other code: run them again")  # fmt: skip
        stopped_for_owner, owner = owner_stop(env, tasks, ms, kind, str(log))
        if stopped_for_owner:
            return stopped_for_owner
    if kind == "conflict":
        was = next((r for r in reversed(tasks.records()) if r.get("t") == "round"
                    and r.get("M") == ms and r.get("T") == MERGE), None)  # fmt: skip
        was = was if _same_visit(was, call, env) else None
        open_ = env.shell.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd)[0] == 0
        if open_ or was:
            return resolve_merge(call, env, cwd, m, log, tasks, was, open_)
    attempt = KIND_MAP.get(kind, "builder")
    going_on = open_round(tasks.records(), ms) if kind != "conflict" else None
    if going_on and (was := receipts.outcome(tasks.records(), ms, going_on)):
        built = next((r for r in reversed(tasks.records()) if r.get("t") == "round"
                      and r.get("T") == going_on and r.get("state") == "built"), None)  # fmt: skip
        if was == "accepted" or (was == "nochange" and built):
            _begin(call, env, tasks, ms, going_on)  # this process answers for it now
            if built is None:  # an older engine's: it landed, and the checks come next
                return _landed(kind, going_on)
            fin = Out(True, f"{going_on} had ended when the engine stopped", was)
            return _round_end(call, env, tasks, going_on, built["said"], fin)
        going_on = None
    n = 0
    # the failing command (verify, review, release-merge) charged it, or the round when it began
    if kind in CHARGED_BY_FINDER or going_on:
        n = sum(
            1 for r in since_retry(tasks.records(), ms)
            if r.get("t") == "attempt" and r.get("kind") == attempt and r.get("M") == ms
            and not r.get("T")
        )  # fmt: skip
        spent = n > RETRY_LIMIT[attempt]
    if n == 0:  # not charged yet (a step that found it, e.g. final-verify): charge it here
        charged = tasks.attempt(attempt, what, by=_by(call, env), since=call.since)
        n, spent = charged.n, charged.spent
    if spent:
        return Result(
            output={"status": "exhausted", "kind": kind, "attempt": n}, log=f"{kind}: budget spent"
        )
    # repair rounds are numbered 1..n per milestone across every kind: the next round follows the
    # highest one the ledger knows, not this kind's attempt count (defect 37). The flow's visit
    # budget bounds the rounds, not the number.
    task = f"{ms}-repair{n}" if kind == "conflict" else going_on or f"{ms}-gap{tasks.next_round()}"
    built = session_built(env, cwd) if env.plan.get("light") else []
    files, note = round_files(
        m, ins.get("milestones"), log, cwd, env.plan.get("milestones"), built,
        env.plan.get("protected"), _baselines(env),
    )  # fmt: skip
    if env.plan.get("light"):
        note = ""  # one milestone is the whole change: "no other milestone" hid the real reason
        if kind in ("hidden", "proof", "ui"):
            files = sorted({*files, "*"})  # a missing piece is a new file
    if kind in MILESTONE_FIXES:
        owned_by_owner, said_by_owner = owner_findings(env)
        files = sorted({*files, *owned_by_owner})
        if said_by_owner:
            log = f"{log}\n\nThe owner filed these findings; fix them in this round:\n" + "\n".join(
                said_by_owner
            )
    if kind in ("suites", "gap"):  # tests another task committed, left to these suites
        left = [r for r in deferred(tasks.records(), None if ins.get("milestones") else ms)]
        files = sorted({*files, *(f for r in left for f in r.get("files") or [])})
    if kind == "conflict" and call.since and receipts.outcome(
        tasks.records(), ms, task
    ) == "accepted":  # fmt: skip
        return _landed(kind, task)
    if kind != "conflict":
        files = sorted({*files, *scope_paths(env, ms)})  # what the owner approved for this one
        tasks.grant("gap", files, f"{kind}: {what}", task)
        _begin(call, env, tasks, ms, task)
    started = tasks.start(task)
    # only a conflict with the milestone ends the interrupted round: after any other failure (a
    # setup without network, a git lock) it stays open, and the next visit goes on with its work
    if going_on and started.kind == "conflict":
        slug = str((env.plan.get("change") or {}).get("slug") or "")
        note += (
            f"the interrupted round cannot go on ({started.text.splitlines()[0][:200]}); its work "
            f"stays on the branch {slug}-{task} and the round starts again. "
        )
        _end(call, env, tasks, ms, task, None, why=note.strip())
        going_on, task = None, f"{ms}-gap{tasks.next_round()}"
        tasks.grant("gap", files, f"{kind}: {what}", task)
        _begin(call, env, tasks, ms, task)
        started = tasks.start(task)
    # stopped between the merge and its record
    if (going_on or call.since) and started.kind == "merged":
        return _landed(kind, task)
    if not started.ok or started.path is None:
        return Result(
            output={"status": "failed", "kind": kind, "attempt": n}, log=started.text[-500:]
        )
    wt = started.path
    if owner:  # not the builder's to fix: only the owner may approve these
        log = f"{log}\n\nOnly the owner may approve these, leave them as they are: " + "; ".join(
            _owner_line(v) for v in owner
        )
    brief = {"milestone": m, "task": task, "kind": kind, "log": log, "worktree": str(wt),
             "owned": files, "port": free_port(),
             "namesRequirement": names_requirement(env.ctx.repo),
             "checks": _checks(env), "setup": env.plan.get("setup"),
                             "baselines": _baselines(env),
             "evidenceDir": evidence_dir(env),
             "planDir": plan_dir(env)}  # fmt: skip
    if going_on:
        have = env.shell.run(["git", "log", "--oneline", "HEAD", "--not", task_head(env, cwd)], wt)
        brief["interrupted"] = have[1].strip() or "no commit yet"
    if started.reqs:
        brief["requirements"] = started.reqs
    if env.plan.get("light"):
        brief["issue"] = env.plan.get("issueText")  # the whole change, in the issue's own words
    todo = _todo(ins) if kind == "review" else []
    if todo and (design := board_paths(env)):  # a UI requirement may live only on a board
        brief["boards"] = design
    parts = itemreport.groups(todo) or [[]]  # one builder per group, in order, on this branch
    if todo:
        brief = {**brief, "items": parts[0], "log": itemreport.text_of(parts[0])}
    said = _builder_visit(call, env, m, wt, "builder-fix/prompt.md", brief)
    said = checked_visit(call, env, m, wt, "builder-fix/prompt.md", brief, said)
    if said.unavailable:
        return stopped(said)
    more = free_files(env, said.output, files, tasks.records(), m["id"])
    if kind != "conflict" and more:
        tasks.grant("gap", more, f"{kind}: nobody else works on the file", task)
        files = sorted({*files, *more})
        brief = {**brief, "owned": files}
        asked = {**brief, "granted": more}
        said = _builder_visit(call, env, m, wt, "builder-fix/prompt.md", asked, said.session)
        said = checked_visit(call, env, m, wt, "builder-fix/prompt.md", asked, said)
        if said.unavailable:
            return stopped(said)
    undone: dict[str, str] = {}
    if todo:
        said, undone, n = cover_items(call, env, m, wt, brief, parts, todo, said, tasks, attempt, n)
        if said.unavailable:
            return stopped(said)
    sha = task_head(env, wt)
    earlier = said.output

    def account() -> dict[str, Any]:
        """What the round did, on record before its merge: a stop right after the merge must not
        turn a round that left something open into one that is done."""
        did = {"kind": kind, "n": n, "note": note, "log": str(log), "undone": undone, "sha": sha,
               "output": said.output, "earlier": earlier, "log_name": said.log_name}  # fmt: skip
        if kind != "conflict":
            tasks.add({"t": "round", "M": ms, "T": task, "state": "built", "said": did})
        return did

    did = account()
    fin = tasks.finish(task)
    if fin.kind == "refused" and not fin.spent:  # a fix is never re-dispatched: one more pass
        first = outside_files(fin.text)
        if not fin.dirty:  # kept, as in a session
            record_evidence(tasks, said.output, ms, task, sha, said.log_name)
        again = {**brief, "refused": fin.text}
        said = _builder_visit(call, env, m, wt, "builder-fix/prompt.md", again, said.session)
        said = checked_visit(call, env, m, wt, "builder-fix/prompt.md", again, said)
        if said.unavailable:
            return stopped(said)
        sha = task_head(env, wt)
        did = account()
        fin = tasks.finish(task)
        same = outside_files(fin.text) if fin.kind == "refused" else set()
        if same and same == first:  # the same files refused twice: more retries change nothing
            return scope_stop(env, ms, kind, n, task, same, note) or Result(
                output={"status": "exhausted", "kind": kind, "attempt": n, "task": task},
                log=f"{note}{kind}: refused twice for the same files: {', '.join(sorted(same))}",
            )
    if fin.kind == "unavailable":  # no result: the round stays open for the resumed run
        return stopped(Result(unavailable=fin.text))
    if not fin.ok and ENGINE_ERROR in fin.text:  # no fix pass changes it: park with why
        return Result(
            output={"status": "exhausted", "kind": kind, "attempt": n, "task": task},
            log=f"{note}{fin.text}",
        )
    if fin.kind == "refused" and fin.spent and (outside := outside_files(fin.text)):
        if stop := scope_stop(env, ms, kind, n, task, outside, note):  # the budget went on these
            return stop
    return _round_end(call, env, tasks, task, did, fin)


def _round_end(
    call: StepCall, env: NativeEnv, tasks: TasksPort, task: str, did: dict[str, Any], fin: Out
) -> Result:
    """The result of a round that is over (`fin`), from what it did (`did`)."""
    ms, cwd, todo = call.inputs["milestone"]["id"], cwd_of(call, env), []
    kind, n, note, log, undone = (did[k] for k in ("kind", "n", "note", "log", "undone"))
    what, sha, output, log_name = log[:200], did["sha"], did["output"], did["log_name"]
    if kind == "review":
        todo = _todo(call.inputs)
    round_out = _round_said(did["earlier"], output)  # both visits of the round, for the ledger
    round_out["refuted"] += itemreport.refutations(todo, round_out)  # judged by the next review
    ledger = _ledger(round_out)
    gave_up = itemreport.blocked(todo, round_out)
    unfinished = {
        **({"left": sorted(undone)} if undone else {}), **({"blocked": gave_up} if gave_up else {})
    }  # fmt: skip
    said_left = (
        f"{kind}: {len(undone)} listed item(s) not done after {n} attempt(s): "
        + "; ".join(f"{i} ({why})" for i, why in undone.items())
        + "\n"
        if undone
        else ""
    )
    seen = record_evidence(tasks, output, ms, task, sha, log_name) if fin.ok else ""
    if fin.ok and kind in ("suites", "gap"):
        note_edited_tests(env, tasks, cwd, task)
    if fin.kind == "nochange" and kind != "conflict":
        # a fix that changed nothing cannot fix anything: verifying the same commit again would
        # only burn another round. Stop here with the failure's first line as the reason.
        head = next((ln for ln in log.splitlines() if ln.strip()), what)[:200]
        notes = str((output or {}).get("notes") or "").strip()[:300]
        why = f" The builder said ({(output or {}).get('status')}): {notes}" if notes else ""
        # a hidden-test fix is one round without progress: the stall rule of hidden-tests counts
        # it and parks after two in a row, so the next check runs instead of ending the loop here
        retry = kind == "hidden"
        # the candidate moved since the verdict (the owner or a sibling session fixed it by hand):
        # the failing review has not seen this code, so the suites and reviews run again on it
        last = next((r for r in reversed(tasks.records()) if r.get("t") == "verify"
                     and r.get("codeSha")), None)  # fmt: skip
        now = code_sha(cwd, "HEAD")  # not `wt`: finish removed the task worktree
        moved = kind == "review" and bool(last and now and now != last["codeSha"])
        retry = retry or moved
        if kind == "proof":  # showing proof with no code change is the round's good outcome
            return Result(
                output={"status": "unchanged", "kind": kind, "attempt": n, "task": task, **ledger},
                log=f"{note}proof round: no code changed.{seen}",
            )
        return Result(
            output={"status": "done" if retry else "exhausted", "kind": kind, "attempt": n,
                    "task": task, **ledger, **unfinished,
                    **({"evidence": _commands(round_out)} if retry else {})},
            log=f"{note}{said_left}{kind}: the fix changed nothing; "
            f"{'no progress this round' if retry else 'stopped'}. {head}{why}",
        )  # fmt: skip
    return Result(
        output={
            # a listed item nobody accounted for is never done, whatever the builder called itself
            "status": ("exhausted" if undone else "done") if fin.ok else "failed",
            "kind": kind,
            "attempt": n,
            "task": task,
            # a proof round that landed code: the reviews of the new code run again
            **({"changed": True} if kind == "proof" and fin.ok else {}),
            **ledger,
            **unfinished,
            # a hidden-test round that committed may still refute: the writer judges its evidence
            **({"evidence": _commands(round_out)} if kind == "hidden" else {}),
        },
        log=note + said_left + fin.text[-1500:] + seen,
    )


def scope_stop(
    env: NativeEnv, ms: str, kind: str, n: int, task: str, paths: set[str], note: str
) -> Result | None:
    """A fix stopped because the files it needs are not its milestone's: an owner-approval item
    naming exactly those paths (a path no grant may open is left out). None when none is left."""
    closed = (env.plan.get("protected"), _baselines(env))
    open_ = sorted(p for p in paths if not _is_closed(p, *closed))
    if not open_:
        return None
    reason = f"{ms} fix needs files outside its own: {', '.join(open_)}"
    return Result(
        output={"status": "exhausted", "kind": kind, "attempt": n, "task": task},
        log=f"{reason}. {note}{kind}: refused for these files; the run stops for your approval.",
        items=[{"kind": OWNER_APPROVAL, "milestone": ms, "paths": open_, "scope": True,
                "reason": reason}],
    )  # fmt: skip


def scope_paths(env: NativeEnv, ms: str) -> list[str]:
    """The paths of the milestone's approved out-of-scope items: its fix rounds may touch them."""
    return sorted({p for i in approved_items(env, ms) if i.get("scope") for p in i["paths"]})


def board_paths(env: NativeEnv) -> list[str]:
    """The design boards the change's documents name, as repo paths (`boards.board_files`)."""
    slug = str((env.plan.get("change") or {}).get("slug") or "")
    root = env.ctx.repo.resolve()
    approved = (env.plan.get("change") or {}).get("approved")
    files = boards.board_files(env.ctx.repo, slug, approved) if slug else []
    return [str(f.relative_to(root)) for f in files]


def _todo(ins: dict[str, Any]) -> list[dict[str, Any]]:
    """The items triage listed for this round (each with an id), or none."""
    raw = ins.get("todo")
    return [t for t in raw if isinstance(t, dict) and t.get("id")] if isinstance(raw, list) else []


def cover_items(
    call: StepCall,
    env: NativeEnv,
    m: dict[str, Any],
    wt: Path,
    brief: dict[str, Any],
    parts: list[list[dict[str, Any]]],
    todo: list[dict[str, Any]],
    said: Result,
    tasks: TasksPort,
    attempt: str,
    n: int,
) -> tuple[Result, dict[str, str], int]:
    """Every listed item gets an account before the round counts as done. The groups after the
    first run now, one builder each, in this worktree. Then code compares the report with the
    list: what is missing or not validly accounted for goes back to a fresh builder, only those
    items, each retry charged to the step's attempt budget; once it is spent the items still
    open are returned by id. Returns the merged answer, those items with why, and the attempt."""
    prompt = "builder-fix/prompt.md"

    def landed(sha: str) -> bool:
        return (
            len(sha) >= 7
            and env.shell.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], wt)[0] == 0
        )

    def run(group: list[dict[str, Any]], said: Result, missed: dict[str, str]) -> Result:
        ask = {**brief, "items": group, "log": itemreport.text_of(group)}
        if missed:
            ask["missed"] = {t["id"]: missed[t["id"]] for t in group}
        more = checked_visit(
            call, env, m, wt, prompt, ask, _builder_visit(call, env, m, wt, prompt, ask)
        )
        if more.unavailable or more.output is None:
            return more if more.unavailable else said
        return replace(more, output=itemreport.merge(said.output, more.output))

    for group in parts[1:]:
        said = run(group, said, {})
        if said.unavailable:
            return said, {}, n
    while left := itemreport.unaccounted(todo, said.output, landed):
        charged = tasks.attempt(attempt, f"{len(left)} listed item(s) not accounted for")
        n = charged.n or n
        if charged.spent:
            return said, left, n
        for group in itemreport.groups([t for t in todo if t["id"] in left]):
            said = run(group, said, left)
            if said.unavailable:
                return said, {}, n
    return said, {}, n


def note_edited_tests(env: NativeEnv, tasks: TasksPort, cwd: Path, task: str) -> None:
    """Every deferred test file a repair round changed becomes a `sample` record, which the release
    PR lists as flagged: the file, whose test it was, and why it was left to the suites."""
    recs = tasks.records()
    told = {r.get("why") for r in recs if r.get("t") == "sample"}
    for r in deferred(recs):
        for f in r.get("files") or []:
            code, blob = env.shell.run(["git", "rev-parse", f"HEAD:{f}"], cwd)
            if code or blob.strip() == (r.get("blobs") or {}).get(f, ""):
                continue
            who = (r.get("owners") or {}).get(f) or "another task"
            why = (
                f"old test edited: {f} ({who}'s test) by {task}, because {r.get('T')} could not "
                "pass it: " + str(r.get("why"))
            )
            if why not in told:
                tasks.add({"t": "sample", "why": why})
                told.add(why)


EVIDENCE_RESULTS = ("PASS", "FAIL", "INCONCLUSIVE")
EVIDENCE_MAX = 50


def task_head(env: NativeEnv, wt: Path) -> str:
    """The task worktree's HEAD, read before `finish` (an accepted task's worktree is removed)."""
    code, out = env.shell.run(["git", "rev-parse", "HEAD"], wt)
    return out.strip() if code == 0 else ""


def record_evidence(
    tasks: TasksPort, out: dict[str, Any] | None, ms: str, task: str, sha: str, log: str = ""
) -> str:
    """The builder's live proof, one `evidence` ledger record per valid entry of its answer
    (`req`, `command`, `observed`, `result`), stamped with the commit it was seen on (`_seen_here`),
    else the task head `sha`. A malformed entry
    is dropped and counted in the returned log line; nothing here can fail the step."""
    raw = (out or {}).get("evidence")
    if not isinstance(raw, list) or not raw:
        return "\nevidence: none from the builder"
    kept = dropped = 0
    for e in raw[:EVIDENCE_MAX]:
        result = str(e.get("result", "")).upper() if isinstance(e, dict) else ""
        fields = [str(e.get(k) or "").strip() for k in ("req", "command", "observed")] if (
            isinstance(e, dict)
        ) else []  # fmt: skip
        if result not in EVIDENCE_RESULTS or not all(fields):
            dropped += 1
            continue
        req, command, observed = fields
        extra = {
            k: e[k] for k in ("state", "flag", "capture", "sideEffect", "stateObserved") if e.get(k)
        }
        tasks.add({"t": "evidence", "M": ms, "T": task, "req": req, "command": command[:500],
                   "observed": observed[:500], "result": result, "sha": str(e.get("sha") or sha),
                   "log": str(e.get("log") or log), **extra})  # fmt: skip
        kept += 1
    dropped += max(len(raw) - EVIDENCE_MAX, 0)
    return f"\nevidence: {kept} recorded, {dropped} dropped as malformed"


def session_built(env: NativeEnv, cwd: Path) -> list[str]:
    """The light path's one session owns what it built, not only what change.md lists: the files
    changed since the approved commit (a new file beside a listed one passes `finish`, so a fix
    must be able to edit it too)."""
    approved = str((env.plan.get("change") or {}).get("approved") or "")
    if not approved:
        return []
    code, out = env.shell.run(["git", "diff", "--name-only", approved, "HEAD"], cwd)
    return out.split() if code == 0 else []


def round_files(
    m: dict[str, Any],
    milestones: Any,
    log: Any,
    cwd: Path,
    plan_milestones: Any = None,
    built: list[str] | None = None,
    protected: list[str] | None = None,
    baselines: list[str] | None = None,
) -> tuple[list[str], str]:
    """The files a repair round owns (its `grant` in the ledger, which integrity holds it to):
    its own milestone's; in the release, which passes every milestone because its candidate holds
    them all, every file of any task, of any milestone, that owns a path the triggering findings
    name (a fix to `src/x.ts` may so touch the manifest and lockfile its task owns with it); and,
    from any review, a file the findings name explicitly that no task of the plan owns (a
    `file[:line]` head or a "fix touches" entry, never a word of the message, never a glob, never
    a protected path: a grant that lists one exactly would unlock it); and the files a failing
    gate's INTEGRITY FAIL lines name (outside, existing test, lint suppression), never protected.
    Without a named path the round falls back to its own milestone's files, and the note says so
    (in the release)."""
    own = {f for t in m.get("tasks", []) for f in t.get("files", [])} | set(built or [])
    text = str(log).replace(f"{cwd}/", "")
    named: set[str] = set()
    if milestones:
        seen = {tok.rstrip(".") for tok in PATH_TOKEN.findall(text)}

        def names(f: str) -> bool:
            return f in seen or (f.endswith("/") and any(t.startswith(f) for t in seen))

        owning = [
            t
            for x in milestones
            for t in x.get("tasks", [])
            if any(names(f) for f in t.get("files", []))
        ]
        named = {f for t in owning for f in t.get("files", [])}
        named |= {t for t in seen if any(f.endswith("/") and t.startswith(f) for f in named)}
    held = {
        f
        for x in plan_milestones or milestones or [m]
        for t in x.get("tasks", [])
        for f in t.get("files", [])
    }

    def owned(p: str) -> bool:
        return p in held or any(f.endswith("/") and p.startswith(f) for f in held)

    granted = {
        p
        for p in explicit_files(text)
        if p not in own | named and not owned(p) and not _is_closed(p, protected, baselines or ())
    }
    granted |= {
        p
        for p in (s.strip() for s in INTEGRITY_FILE.findall(text))
        if p not in own | named and not _is_closed(p, protected, baselines or ())
    }
    if named - own or granted:
        return sorted(own | named | granted), ""
    if not milestones:
        return sorted(own), ""
    return (
        sorted(own),
        "no other milestone's file is named in the findings: the round owns its own files only\n",
    )


def free_files(
    env: NativeEnv, output: Any, have: list[str], recs: list[dict[str, Any]], ms: str
) -> list[str]:
    """The files a builder asks for (`needs`, or `path:line` in a blocked one's notes) that nobody
    else is working on, so the pass that found the cause there may fix it: every task that owns it
    is in a merged milestone, or in one that waits for this one (`ms`) and builds on its result; or
    no task owns it and it lies at least two folders deep (a plan's file lists miss some callers).
    Never a file of a milestone that may run beside this one, an unowned test or dot folder, or a
    protected path."""
    said = output if isinstance(output, dict) else {}
    needs = said.get("needs")
    asked = [p for p in needs if isinstance(p, str)] if isinstance(needs, list) else []
    if said.get("status") == "blocked":
        asked += AT_LINE.findall(str(said.get("notes") or ""))
    if not asked:
        return []
    plan = env.plan.get("milestones") or []
    deps, after = deps_of(plan), {ms}  # `after`: the milestones that wait for this one
    while more := {x for x, d in deps.items() if d & after} - after:
        after |= more
    owners = [
        (f, receipts.merged(recs, str(x.get("id"))) or str(x.get("id")) in after - {ms})
        for x in plan
        for t in x.get("tasks") or []
        for f in t.get("files") or []
    ]
    declared = _baselines(env)

    def free(p: str) -> bool:
        done = [ok for f, ok in owners if f == p or (f.endswith("/") and p.startswith(f))]
        if not done:  # nobody's file: never a test, config, rule or script
            deep = p.count("/") >= 2
            if not deep or p.startswith(".") or ".." in p.split("/") or TEST_FILE.search(p):
                return False
        return all(done) and not _is_closed(p, env.plan.get("protected"), declared)

    return [p for p in dict.fromkeys(asked) if not in_files(p, have) and free(p)]


INTEGRITY_FILE = re.compile(
    r"INTEGRITY FAIL (?:outside [^:\n]+: |existing test changed or deleted: "
    r"|added lint suppression [^\n]*? in )(.+)"
)
# `major src/a.ts:3 …`, also behind the review's name (`verify: major …`, a granted item)
FINDING_HEAD = re.compile(r"^(?:[\w-]+: )?(?:blocker|major|minor|nit) (\S+?)(?::\d+)? ", re.M)
AT_LINE = re.compile(rf"(?<![\w@.+/\-)\]])((?:{SEGMENT}/)+{SEGMENT}\.\w+):\d+")  # `src/a.ts:74`


def explicit_files(text: str) -> list[str]:
    """The exact repo paths the finding lines of a review log name: the `file[:line]` head of each,
    the files its fix touches (`findings.format_finding`) and any `dir/file.ext:line` its message
    cites. A bare word names nothing."""
    found = [*FINDING_HEAD.findall(text), *AT_LINE.findall(text)]
    for group in FIX_TOUCHES.findall(text):
        found += [p.strip() for p in group.split(",")]
    return [
        p
        for p in dict.fromkeys(found)
        if p and not p.startswith("/") and ".." not in p.split("/")
        if not re.search(r"[*?\[\]\s]", re.sub(ROUTE, "", p))  # a glob, not an `[id]` route
    ]


def _commands(out: dict[str, Any] | None) -> list[dict[str, str]]:
    """The commands a builder ran and what they printed (its evidence rows), for a hidden-test
    dispute: the writer judges the refutation by them."""
    rows = [e for e in (out or {}).get("evidence") or [] if isinstance(e, dict)]
    return [{"req": str(e.get("req") or ""), "command": str(e["command"]),
             "observed": str(e["observed"])[:300], "result": str(e.get("result") or "")}
            for e in rows if e.get("command") and e.get("observed")][:5]  # fmt: skip


def _ledger(out: dict[str, Any] | None) -> dict[str, Any]:
    """What the builder says it did not do: findings it refutes (`{finding, reason}`) and its
    departures from the spec (`decisions`). The next review judges these, not the diff."""
    out = out or {}
    refuted = [
        {
            "finding": str(r["finding"]),
            "reason": str(r["reason"]),
            **({"req": str(r["req"])} if r.get("req") else {}),
        }
        for r in out.get("refuted") or []
        if isinstance(r, dict) and r.get("finding") and r.get("reason")
    ]
    decisions = [str(d) for d in out.get("decisions") or [] if isinstance(d, str) and d.strip()]
    return {"refuted": refuted, "decisions": decisions}


def still_said(first: dict[str, Any] | None, last: dict[str, Any] | None) -> dict[str, Any] | None:
    """`last` with what the pass's first answer said of tasks not built (`waiting`, `unchanged`):
    a follow-up answers only what it was asked, and its silence takes neither back."""
    kept = {k: first[k] for k in ("waiting", "unchanged") if first and first.get(k)}
    return {**kept, **last} if last is not None and kept else last


def _round_said(first: dict[str, Any] | None, last: dict[str, Any] | None) -> dict[str, Any]:
    """The round's answer when one fix round had two builder visits (a refusal retry, a re-asked
    proof): the last answer, plus the refutations, decisions and evidence rows of the earlier one,
    so a later visit that says nothing never erases a refutation with evidence."""
    last = dict(last or {})
    keys = (("refuted", ("finding",)), ("evidence", ("req", "command")), ("decisions", ()))
    for key, ident in keys:
        by: dict[str, Any] = {}  # the later visit's row replaces an earlier one of the same key
        for r in [*((first or {}).get(key) or []), *(last.get(key) or [])]:
            by[str([r.get(i) for i in ident] if ident and isinstance(r, dict) else r)] = r
        last[key] = list(by.values())
    return last


def resolve_merge(
    call: StepCall, env: NativeEnv, cwd: Path, m: dict[str, Any], log: Any, tasks: TasksPort,
    was: dict[str, Any] | None, open_: bool,
) -> Result:  # fmt: skip
    """sous sync-resolve: a builder concludes the base merge left in progress in this checkout
    (no 1.x task worktree: the merge is here). The flow's maxVisits is the budget; code decides
    whether the resolution holds (`merge_problems`), never the builder's report. `was`: what this
    visit wrote down before the engine was stopped in it; with no merge `open_` any more the
    builder had concluded it, and only the judging is left."""

    def git(*args: str) -> str:
        return env.shell.run(["git", *args], cwd)[1].strip()

    was = was or {}
    conflicted = sorted({*(call.inputs.get("conflicted") or []), *(was.get("conflicted") or [])})
    said = Result()
    if open_:
        head, theirs = git("rev-parse", "HEAD"), git("rev-parse", "MERGE_HEAD")
        open_now = git("diff", "--name-only", "--diff-filter=U").splitlines()
        conflicted = sorted({*conflicted, *open_now})
    else:
        head, theirs = str(was["head"]), str(was["theirs"])
    _begin(call, env, tasks, m["id"], MERGE, head=head, theirs=theirs, conflicted=conflicted)
    brief = {"milestone": m, "task": "base-merge", "kind": "conflict", "log": log,
             "worktree": str(cwd), "conflicted": conflicted, "checks": _checks(env)}  # fmt: skip
    if open_:
        said = _builder_visit(call, env, m, cwd, "builder-fix/prompt.md", brief)
    if said.unavailable:
        return stopped(said)
    owned = [f for x in call.inputs.get("milestones") or [m] for t in x.get("tasks", [])
             for f in t.get("files", [])]  # fmt: skip
    why = merge_problems(env.shell, cwd, head, theirs, conflicted, owned)
    res = Result(
        output={"status": "failed" if why else "done", "kind": "conflict", **_ledger(said.output)},
        log=why or f"resolved the merge of {theirs[:7]} into {head[:7]}",
    )
    _end(call, env, tasks, m["id"], MERGE, res)
    return res


def merge_problems(
    shell: Shell, cwd: Path, head: str, theirs: str, conflicted: list[str], owned: list[str]
) -> str:
    """Empty when the merge is concluded and holds both sides, and every path that now differs from
    both sides is a conflicting path, sits beside one, or is a file a task owns (1.x
    `repair_problems`); otherwise why not."""

    def git(*args: str) -> tuple[int, str]:
        return shell.run(["git", *args], cwd)

    if git("rev-parse", "-q", "--verify", "MERGE_HEAD")[0] == 0:
        return "the merge is still in progress: resolve every conflict and commit the merge"
    if dirty := git("status", "--porcelain", "--untracked-files=no")[1].strip():
        return f"the checkout is not clean: {dirty.splitlines()[0]}"
    for side in (head, theirs):
        if git("merge-base", "--is-ancestor", side, "HEAD")[0] != 0:
            return f"HEAD does not contain {side[:7]}: the merge was not concluded"
    ours = set(git("diff", "--name-only", head, "HEAD")[1].splitlines())
    both = ours & set(git("diff", "--name-only", theirs, "HEAD")[1].splitlines())
    near = {str(Path(x).parent) for x in conflicted}
    bad = sorted(
        f for f in both
        if f not in conflicted and str(Path(f).parent) not in near
        and not any(fnmatch(f, g) for g in owned)
    )  # fmt: skip
    return f"the merge changes {', '.join(bad[:5])}, which no conflict names" if bad else ""


# ---- architecture-fix (D12) ----


ARCHITECTURE_COMMIT = "chore(factory): update ARCHITECTURE.md and ADRs"


def architecture_fix(call: StepCall, env: NativeEnv) -> Result:
    """One builder visit in the release checkout with a profile that edits only the architecture
    files; the engine commits what it changed there. Nothing changed is `exhausted`: the executor
    keeps each finding the check sent here as one open item, so this step adds none. The visit
    count is the check's `maxVisits`, so no task, attempt or gap round is involved. A visit the
    engine was stopped in after its commit has that for its result: no builder again."""
    cwd = cwd_of(call, env)
    ms = dict(call.inputs.get("milestone") or {})
    if not ms.get("id"):
        return _architecture_visit(call, env, cwd)[0]
    mid = str(ms["id"])
    tasks = env.tasks(call, mid, ms)
    was = next((r for r in reversed(tasks.records()) if r.get("t") == "round"
                and r.get("M") == mid and r.get("T") == receipts.ARCHITECTURE), None)  # fmt: skip
    was = was if was and _same_visit(was, call, env) else {}
    if was.get("answer"):
        return Result(**was["answer"])
    mine: list[str] = []
    if was.get("head"):
        since = f"{was['head']}..HEAD"
        code, subjects = env.shell.run(["git", "log", "--format=%s", since], cwd)
        if code == 0 and set(subjects.splitlines()) == {ARCHITECTURE_COMMIT}:  # nobody else's
            mine = env.shell.run(["git", "diff", "--name-only", since], cwd)[1].splitlines()
    _begin(call, env, tasks, mid, receipts.ARCHITECTURE, head=was.get("head") or
           task_head(env, cwd))  # fmt: skip
    if mine:
        res = Result(output={"status": "done", "files": mine, "stray": []}, log=f"updated {mine}")
    else:
        res, mine = _architecture_visit(call, env, cwd)
    if res.unavailable:
        return res
    if not mine:
        _end(call, env, tasks, mid, receipts.ARCHITECTURE, res)
        return res
    # the files integrity lets a later round of this milestone touch
    tasks.grant("arch", mine, "the architecture fix visit")
    _end(call, env, tasks, mid, receipts.ARCHITECTURE, res, landed=task_head(env, cwd))
    return res


def _architecture_visit(call: StepCall, env: NativeEnv, cwd: Path) -> tuple[Result, list[str]]:
    """The visit's result and the files it committed."""
    brief = {
        "milestone": call.inputs.get("milestone"),
        "findings": call.inputs.get("findings"),
        "standards": _architecture_findings(call.inputs.get("reviewed")),
        "editOnly": list(ARCHITECTURE_EDITS),
    }
    role = call.role or "builder"
    said = env.agent.run(_agent_call(call, "architecture-fix/prompt.md", brief, role, cwd))
    if said.unavailable:
        return stopped(said), []
    write_index(cwd)  # code, never the builder: docs/adr/README.md lists the ADR files as they are
    _, status = env.shell.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd)
    dirty = [ln[3:].strip().strip('"') for ln in status.splitlines() if len(ln) > 3]
    mine = [p for p in dirty if is_architecture_path(p)]
    stray = [p for p in dirty if not is_architecture_path(p)]
    if not mine:
        why = "the architecture fix changed no architecture file"
        return Result(output={"status": "exhausted", "stray": stray}, log=why), []
    env.shell.run(["git", "add", "--", *mine], cwd)
    code, out = env.shell.run(
        ["git", "-c", "user.name=factory", "-c", "user.email=factory@localhost",
         "commit", "-q", "-m", ARCHITECTURE_COMMIT],
        cwd,
    )  # fmt: skip
    if code != 0:
        return Result(output={"status": "exhausted", "stray": stray}, log=out[-500:]), []
    return (
        Result(output={"status": "done", "files": mine, "stray": stray}, log=f"updated {mine}"),
        mine,
    )


def _architecture_findings(review: Any) -> list[dict[str, Any]]:
    """The blocking findings of a standards review that sit only in agent or architecture files:
    what the check routed here. Any other review output (a clean one) gives none."""
    return [
        f
        for f in findings_of(review) or []
        if blocks(f) and all(is_architecture_path(p) for p in finding_files(f))
    ]


# ---- security-review (A1-1) ----

REVIEWERS = ("security-claude", "security-codex")


def security_review(call: StepCall, env: NativeEnv) -> Result:
    cwd = cwd_of(call, env)

    def head() -> str:
        return env.shell.run(["git", "rev-parse", "HEAD"], cwd)[1].strip()

    sha = head()
    # every released milestone that names a rule or guards, so the review checks all of them
    ruled = [
        {k: m[k] for k in ("id", "rule", "guards") if k in m}
        for m in call.inputs.get("milestones") or []
        if m.get("rule") or m.get("guards") or m.get("risky")
    ]

    gone: list[str] = []  # an unavailable agent: no fallback reviewer, the run stops

    def one(role: str) -> dict[str, Any]:
        brief = {**call.inputs, "milestones": ruled, "candidate": sha, "reviewer": role}
        res = env.agent.run(_agent_call(call, "security-review/prompt.md", brief, role, cwd))
        if res.unavailable:
            gone.append(res.unavailable)
        elif res.output is None and role != REVIEWERS[0]:  # codex absent or failed: a fresh claude
            res = env.agent.run(
                _agent_call(call, "security-review/prompt.md", brief, REVIEWERS[0], cwd)
            )
            if res.unavailable:
                gone.append(res.unavailable)
        out = res.output or {}
        return {
            "reviewer": role,
            "sha": out.get("sha"),
            "findings": out.get("findings"),  # no array: the eval counts it as not a review
        }

    with ThreadPoolExecutor(2) as ex:
        reviews = list(ex.map(one, REVIEWERS))
    if gone:
        return Result(unavailable=gone[0], log="security review: " + gone[0])
    if head() != sha:  # the tree moved under the reviewers: neither review counts
        reviews = [{**r, "sha": None} for r in reviews]
    merged = [
        f for r in reviews for f in findings_of(r) or []
    ]  # what an exhausted review leaves open
    return Result(
        output={"sha": sha, "reviews": reviews, "findings": merged}, log=f"reviewed {sha}"
    )


# ---- run-flow ----


def owned_files(task: dict[str, Any]) -> list[str]:
    """The files a task owns and the existing tests it may edit: both bring their instructions."""
    return [*(task.get("files") or []), *(task.get("allowTestEdits") or [])]


def light_milestones(
    milestones: list[dict[str, Any]], protected: Any, env: NativeEnv
) -> list[dict[str, Any]]:
    """The light path: a change whose plan is not high tier (no sensitive, migration, manifest, CI
    or protected path, no `risky` or `guards` flag) runs as ONE milestone, built in one session on
    one branch, then the release. A high one keeps its milestones. A plan with an untasked tail
    keeps them too: the run parks on it as before."""
    rules = load_risk(env.ctx.repo)
    work = env.plan.get("workType")
    if not risk.collapses(milestones, protected or [], work, rules, env.ctx.repo):
        return milestones
    return [risk.collapse(milestones)]


def worktree_of(env: NativeEnv, branch: str) -> Path | None:
    """The checkout that has `branch` checked out (1.x named them `milestone-<slug>-<id>`)."""
    code, out = env.shell.run(["git", "worktree", "list", "--porcelain"], env.ctx.repo)
    path: str | None = None
    for line in out.splitlines() if code == 0 else []:
        if line.startswith("worktree "):
            path = line[9:]
        elif line == f"branch refs/heads/{branch}" and path:
            return Path(path)
    return None


def _bring_to(env: NativeEnv, wt: Path, branch: str, start: str) -> None:
    """Move an existing milestone branch to the cut without losing its own work: fast-forward,
    nothing when it already holds the cut, else merge the cut in. Never a reset."""
    run = env.shell.run
    tip = run(["git", "-C", str(wt), "rev-parse", "HEAD"], env.ctx.repo)[1].strip()
    if tip == start or run(["git", "merge-base", "--is-ancestor", start, tip], wt)[0] == 0:
        return
    ff = run(["git", "merge-base", "--is-ancestor", tip, start], wt)[0] == 0
    how = ["--ff-only"] if ff else ["--no-edit", "-m", "chore(factory): bring milestone to the cut"]
    argv = ["git", *IDENT, "merge", *how, start]
    code, out = run(argv, wt)
    if code != 0:
        files = run(["git", "diff", "--name-only", "--diff-filter=U"], wt)[1].split()
        run(["git", "merge", "--abort"], wt)
        raise RuntimeError(
            f"{branch} cannot take the cut {start[:12]}: {', '.join(files) or out.strip()[-300:]}"
        )


def ensure_worktree(env: NativeEnv, slug: str, name: str, cut: str | Callable[[], str]) -> Path:
    """The milestone's checkout, locked for the run until the run is over (`end.free_folders`):
    its PR may merge while the run still needs the folder."""
    path = _checkout(env, slug, name, cut)
    leftovers.lock(path, env.ctx.run_id, env.shell)
    return path


def _checkout(env: NativeEnv, slug: str, name: str, cut: str | Callable[[], str]) -> Path:
    """`cut` may be a callable: it is evaluated only when the cut is
    needed, so a resumed milestone never computes (or conflicts on) a cut it does not use."""
    path = env.ctx.repo / ".worktrees" / f"{slug}-{name}"
    leftovers.refuse_unknown(path)
    if path.exists():
        cleanup.restore_state(env.ctx.repo, path)
        return path
    branch = f"milestone/{slug}-{name}" if name != "release" else f"release/{slug}"
    run = env.shell.run
    # a folder deleted outside git is no checkout: its one record goes, one somebody locked stays
    leftovers.unlock(env.ctx.repo, env.ctx.run_id, path, env.shell)
    leftovers.worktree_git(env.ctx.repo, "remove", "--force", str(path), shell=env.shell)
    missing = run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], env.ctx.repo
    )[0]
    # a branch the engine itself cut (its child run has a record, e.g. parked at `handoff` with its
    # PR open or merged) already holds its cut: merging the cut again would conflict with what it
    # shipped. Only a branch an earlier 1.x run left behind (no record) is brought to the cut.
    own = not missing and GitRefStore(env.ctx.repo, f"{slug}/{name}").load() is not None
    ref = cut if isinstance(cut, str) else "" if own else cut()
    # a commit, never a branch name: for a branch only origin has, git ignores `-b` and checks
    # out a new local copy of that branch, so the milestone would merge into the base itself
    start = ref
    for r in (ref, f"origin/{ref}") if ref else ():
        argv = ["git", "rev-parse", "--verify", "--quiet", f"{r}^{{commit}}"]
        code, sha = env.shell.run(argv, env.ctx.repo)
        if code == 0 and sha.strip():
            start = sha.strip()
            break
    if missing:
        code, out = leftovers.worktree_git(
            env.ctx.repo, "add", "-b", branch, str(path), start, shell=env.shell
        )
        if code != 0:  # a missing ref: say so, never run steps in no checkout
            raise RuntimeError(f"git worktree add {branch} from {ref} failed: {out.strip()[-300:]}")
        return path
    # a branch an earlier run (1.x) left behind: reuse it and its checkout, keep its work
    held = worktree_of(env, branch)
    if held:
        if why := leftovers.why_no_git(held):  # never call that "uncommitted changes"
            raise RuntimeError(f"{branch} is checked out at {held}: {why}")
        if run(["git", "-C", str(held), "status", "--porcelain"], env.ctx.repo)[1].strip():
            raise RuntimeError(f"{branch} is checked out at {held} with uncommitted changes")
        path = held
    else:
        code, out = leftovers.worktree_git(
            env.ctx.repo, "add", str(path), branch, shell=env.shell
        )
        if code != 0:
            raise RuntimeError(f"git worktree add {path} {branch} failed: {out.strip()[-300:]}")
        cleanup.restore_state(env.ctx.repo, path)  # it was removed when the milestone landed
    leftovers.lock(path, env.ctx.run_id, env.shell)  # also when the merge below stops the run
    if not own:
        _bring_to(env, path, branch, start)
    return path


ZERO = "0" * 40
IDENT = ["-c", "user.name=factory", "-c", "user.email=factory@localhost"]


def carry_design(env: NativeEnv, wt: Path, slug: str, approved: str) -> None:
    """The design documents the plan commit added (data-model.md, ux.md, the ADRs and a changed
    ARCHITECTURE.md) must be in every milestone's checkout, whatever it was cut from: a milestone
    cut from the base would otherwise lack them, and so would the release PR. Only those files are
    carried, once, in one commit; the stub plan and the rest of the folder stay behind."""
    git = env.shell.run
    code, parent = git(["git", "rev-parse", f"{approved}^"], wt) if approved else (1, "")
    if code != 0:
        return
    parent = parent.strip()
    code, out = git(["git", "diff", "--name-only", "--diff-filter=AM", parent, approved], wt)
    if code != 0:
        return
    own = {f"changes/{slug}/{n}" for n in design_step.FILES.values()}
    carry = []
    for f in out.splitlines():
        if f in own or design_step.ADR_PATH.fullmatch(f):
            fresh = git(["git", "cat-file", "-e", f"HEAD:{f}"], wt)[0] != 0
        elif f.lower() in ARCHITECTURE_NAMES:  # changed by the plan: carried unless moved since
            fresh = (
                git(["git", "rev-parse", f"HEAD:{f}"], wt)[1]
                == git(["git", "rev-parse", f"{parent}:{f}"], wt)[1]
            )
        else:
            continue
        if fresh:
            carry.append(f)
    if not carry:
        return
    git(["git", "checkout", approved, "--", *carry], wt)
    msg = f"chore(factory): carry design of {slug}"
    git(["git", *IDENT, "commit", "-q", "-m", msg, "--", *carry],
        wt)  # fmt: skip


# a base run that died before any assertion (a build, import or collection error, a missing tool)
_BUILD_ERROR = re.compile(
    r"ModuleNotFoundError|ImportError|SyntaxError|Cannot find module|ERROR collecting"
    r"|errors? during collection|command not found|no tests ran|SetupError|NameError"
    r"|\[build failed\]|\bundefined: |\berror TS\d+|cannot find package|\bcannot use\b",
    re.I,
)
# a test that ran and failed: its own failure lines, in text, TAP, go test -json or junit
_FAIL_LINE = re.compile(
    r"--- FAIL|^\s*FAILED\b|\bnot ok\b|^\s*[\u2715\u2717\u00d7\u25cf] |<failure"
    r"|\"Action\":\s*\"fail\"",
    re.I | re.M,
)
_ASSERTION = re.compile(
    r"AssertionError|Assertion failed|^E\s+assert|\bexpected\b.+\b(?:got|but|to)\b"
    r"|\bgot\b.+\bwant\b",
    re.I | re.M,
)
_TEST_NAME = re.compile(
    r"def (test_\w+)|func (Test\w+)|\b(?:it|test)\(\s*['\"`]([^'\"`]+)|fn (test_?\w+)"
)


def base_failure(out: str, names: set[str]) -> str:
    """How a failing base run failed: `named` (a failure line holds one of the new tests' names, or
    an assertion fired in a run that lists no failures), `wrong` (a build, import or collection
    error and no failing test or assertion), `unknown` (it failed and nothing says which test)."""
    lines = [ln for ln in out.splitlines() if _FAIL_LINE.search(ln)]
    if any(n.lower() in ln.lower() for ln in lines for n in names):
        return "named"
    if _ASSERTION.search(out) and not (lines and names):
        return "named"
    return "wrong" if _BUILD_ERROR.search(out) else "unknown"


def bug_gap(env: NativeEnv, wt: Path, m: dict[str, Any]) -> str:
    return bug_check(env, wt, m)[0]


def bug_check(env: NativeEnv, wt: Path, m: dict[str, Any]) -> tuple[str, str]:
    """(gap, flag) of the bug template's test-first rule, by code: the regression test the fix
    added must FAIL on the base, by its own failure lines. The new test files are copied onto a
    detached checkout of the merge base and the change's check runs there twice; a pass means the
    test reproduces nothing, a build or collection error is the wrong reason. Both "" when it is
    not a bug, the test fails on the base, or the base cannot be run (no setup, no check: nothing
    to prove). The flag is a failure nothing attributes to the new test: it never blocks, the
    owner samples it."""
    if not (env.plan.get("workType") == "bug" or env.plan.get("kind") == "bug"):
        return "", ""
    git = env.shell.run
    base = str((env.plan.get("shipping") or {}).get("base") or "main")
    code, fork = git(["git", "merge-base", "HEAD", base], wt)
    if code != 0:
        return "", ""
    fork = fork.strip()
    code, out = git(["git", "diff", "--name-only", "--diff-filter=AM", fork, "HEAD"], wt)
    tests = [f for f in out.splitlines() if TEST_FILE.search(f)]
    if code == 0 and not tests:
        return (
            "a bug needs a regression test: add one that fails before the fix and passes after",
            "",
        )
    check = change_notes(env.plan, wt).check or next(
        (str(t["check"]) for t in m.get("tasks") or [] if t.get("check")), ""
    )
    if code != 0 or not check or check.startswith("none"):
        return "", ""
    from factory_engine.gate_run import heavy_slot  # lazy: gate_run imports the plan checker

    tmp = Path(tempfile.mkdtemp(prefix="factory-bugbase-"))
    box = tmp / "base"
    try:
        if git(["git", "worktree", "add", "--detach", str(box), fork], wt)[0] != 0:
            return "", ""
        names: set[str] = set()
        for f in tests:
            (box / f).parent.mkdir(parents=True, exist_ok=True)
            (box / f).write_text(text := (wt / f).read_text())
            names |= {n for t in _TEST_NAME.findall(text) for n in t if n}
        setup = str(env.plan.get("setup") or "")
        with heavy_slot(env.ctx.repo, "the new test on the base"):
            if setup and not setup.startswith("none") and git(["bash", "-c", setup], box)[0] != 0:
                return "", ""
            # twice: one flake proves nothing
            runs = [git(["bash", "-c", check], box) for _ in range(2)]
    finally:
        git(["git", "worktree", "remove", "--force", str(box)], wt)
        shutil.rmtree(tmp, ignore_errors=True)
    if any(c == 0 for c, _ in runs):
        return ("the new test passes on the base commit, so it does not reproduce the bug: write "
                f"one that fails there ({', '.join(tests)})"), ""  # fmt: skip
    how = [base_failure(o, names) for _, o in runs]
    if "wrong" in how:
        return (
            "the new test fails on the base for the wrong reason (a build, import or collection "
            f"error, not its assertion): make it reach its assertion ({', '.join(tests)})"
        ), ""
    if "unknown" in how:
        return "", "bug gate: the base failed, but no failure line names the new test: sample it"
    return "", ""


def _approved_shipped(env: NativeEnv, slug: str, base: str, approved: str) -> bool:
    """Has the approved code reached the base through a shipped milestone? A squash merge drops
    the approved commit from the base's ancestry, so a merge cut would conflict with the shipped
    milestone's own later edits. The signal is the ledger's `merged` record of a milestone or
    release PR: its merge commit is in the base and its head contains the approved commit."""
    git, repo = env.shell.run, env.ctx.repo
    for r in ledger.read(repo, slug):
        if r.get("t") != "merged" or r.get("kind") not in ("pr", "release"):
            continue
        merge, head = r.get("mergeSha"), r.get("headSha")
        if (
            merge
            and head
            and all(
                git(["git", "merge-base", "--is-ancestor", a, b], repo)[0] == 0
                for a, b in ((merge, base), (approved, head))
            )
        ):
            return True
    return False


def drop_shipped_cut(env: NativeEnv, slug: str, base: str, approved: str) -> bool:
    """When the base carries the approved code, delete the run's older merge cut so `tip_ref`
    falls back to the base too (a stale cut is no ancestor of a milestone cut from the base, so
    `target_ok` fails). Returns whether the base carries it."""
    git, repo = env.shell.run, env.ctx.repo
    if git(["git", "merge-base", "--is-ancestor", approved, base], repo)[
        0
    ] != 0 and not _approved_shipped(env, slug, base, approved):
        return False
    git(["git", "update-ref", "-d", f"refs/factory/{slug}/cut"], repo)
    return True


def _merged_cut(env: NativeEnv, slug: str, base: str, approved: str) -> str:
    """A run adopted from 1.x: its approved commit carries code the base lacks (plan revisions
    changed scripts), so the cut is a merge of base and approved made without a checkout. A normal
    plan, whose approved commit only adds its change folder and ADRs, cuts from the base."""
    git, repo = env.shell.run, env.ctx.repo
    if drop_shipped_cut(env, slug, base, approved):
        return base
    fork = git(["git", "merge-base", base, approved], repo)
    if fork[0] != 0:
        return base
    names = git(["git", "diff", "--name-only", fork[1].strip(), approved], repo)[1].split()
    if not any(
        not n.startswith((*NOT_CODE, "docs/adr/")) and n != "ARCHITECTURE.md" for n in names
    ):
        return base
    shas = [git(["git", "rev-parse", f"{r}^{{commit}}"], repo)[1].strip() for r in (base, approved)]
    ref = f"refs/factory/{slug}/cut"  # commit-tree embeds the date: reuse while parents hold
    old = git(["git", "rev-list", "--parents", "-n1", ref], repo)
    if old[0] == 0 and old[1].split()[1:] == shas:
        return ref
    code, out = git(["git", "merge-tree", "--write-tree", "--name-only", base, approved], repo)
    if code != 0:
        lines = out.strip().splitlines()
        files = sorted({ln for ln in lines[1:] if ln and "CONFLICT" not in ln and " " not in ln})
        raise RuntimeError(
            f"{base} and the approved {approved[:12]} conflict in: {', '.join(files) or out[-300:]}"
        )
    msg = f"chore(factory): cut {slug} from {base} with the approved plan {approved[:12]}"
    argv = [
        "git",
        *IDENT,
        "commit-tree",
        out.splitlines()[0],
        "-p",
        shas[0],
        "-p",
        shas[1],
        "-m",
        msg,
    ]
    code, sha = git(argv, repo)
    if code != 0:
        raise RuntimeError(f"git commit-tree for the cut failed: {sha.strip()[-300:]}")
    code, msg = git(["git", "update-ref", ref, sha.strip()], repo)
    if code != 0:
        raise RuntimeError(f"could not record the cut in {ref}: {msg.strip()[-300:]}")
    return ref


def fresh_base(env: NativeEnv, base: str) -> str:
    """The base a milestone is cut from: origin's when the local branch is only behind it. Milestone
    PRs merge on origin, and nobody pulls the owner's checkout during a run. A local base with
    commits of its own (a fix not pushed yet) stays the base."""
    git, repo, ref = env.shell.run, env.ctx.repo, f"refs/remotes/origin/{base}"
    git(["git", "fetch", "-q", "origin", f"+refs/heads/{base}:{ref}"], repo)
    shas = [
        git(["git", "rev-parse", "--verify", "--quiet", f"{r}^{{commit}}"], repo)
        for r in (f"refs/heads/{base}", ref)
    ]
    if any(code != 0 for code, _ in shas) or shas[0][1].strip() == shas[1][1].strip():
        return base
    behind = git(["git", "merge-base", "--is-ancestor", f"refs/heads/{base}", ref], repo)[0] == 0
    return ref if behind else base


def cut_ref(env: NativeEnv, slug: str, ship: dict[str, Any], approved: str) -> str:
    """Where the next milestone is cut from. Without `integration`: base (origin's when the local
    one is behind). With it: the local integration ref, seeded (as the 1.x preflight did) at the
    fork point of the approved commit and origin's base when neither the ref nor origin's branch
    exists; nothing is pushed. While the tip is still an ancestor of the approval, the cut is the
    approval itself, so the first milestone carries the plan."""
    base = str(ship.get("base") or "main")
    integ = ship.get("integration")
    repo = env.ctx.repo
    if not integ:
        base = fresh_base(env, base)
        return _merged_cut(env, slug, base, approved) if approved else base
    local = f"refs/factory/{slug}/integration"
    git = env.shell.run
    if git(["git", "rev-parse", "--verify", "--quiet", local], repo)[0] != 0:
        remote = git(["git", "ls-remote", "--exit-code", "--heads", "origin", str(integ)], repo)
        src = str(integ) if remote[0] == 0 else base
        code, out = git(["git", "fetch", "-q", "origin", src], repo)
        if code != 0:
            raise RuntimeError(f"git fetch origin {src} failed: {out.strip()[-300:]}")
        tip = "FETCH_HEAD"
        if src == base:
            code, tip = git(["git", "merge-base", approved or "HEAD", "FETCH_HEAD"], repo)
            tip = tip.strip()
            if code != 0 or not tip:
                raise RuntimeError(f"the approved {approved} shares no history with {base}")
        code, out = git(["git", "update-ref", local, tip, ZERO], repo)
        if code != 0 and git(["git", "rev-parse", "--verify", "--quiet", local], repo)[0] != 0:
            raise RuntimeError(f"could not seed {local}: {out.strip()[-300:]}")
    if approved and git(["git", "merge-base", "--is-ancestor", local, approved], repo)[0] == 0:
        return approved
    return local


def base_moved(env: NativeEnv, ship: dict[str, Any], approved: str) -> bool:
    """True when the base branch has commits the approved plan was not cut from (B5)."""
    base, git, repo = str(ship.get("base") or "main"), env.shell.run, env.ctx.repo
    tip = git(["git", "rev-parse", "--verify", base], repo)
    fork = git(["git", "merge-base", base, approved or "HEAD"], repo)
    if not (tip[0] == 0 and fork[0] == 0 and tip[1].strip() != fork[1].strip()):
        return False
    # the same rule as the release `same-code` sync: a base that moved only this run's own
    # evidence (its change folder, never its delta.md, its plan.md only with the same plan
    # block) gives the premise check nothing to re-read.
    # Specs, code, a delta or a plan change still run it.
    info = dict(env.plan.get("change") or {})
    slug = str(info.get("slug") or "")
    plan = str(info.get("planPath") or f"changes/{slug}/plan.md")
    own = f"changes/{slug}/"
    return not (slug and only_evidence(env.shell, repo, fork[1].strip(), own, plan, tip[1].strip()))


def release_checkout(env: NativeEnv, call: StepCall, slug: str, last: str, ref: str) -> Path:
    """Where the release flow runs: the last milestone's own checkout when it holds the candidate.
    The 1.x gate keeps its state there (the milestone's target and its merged tasks), so a fresh
    checkout would see no task merged. Otherwise a new checkout of the candidate with its target
    recorded and the plan's setup run."""
    own = (
        worktree_of(env, f"milestone/{slug}-{last}")
        or env.ctx.repo / ".worktrees" / f"{slug}-{last}"
    )
    git = env.shell.run
    if last:
        leftovers.refuse_unknown(own)
    if last and own.exists():
        head = git(["git", "-C", str(own), "rev-parse", "HEAD"], env.ctx.repo)
        tip = git(["git", "rev-parse", ref], env.ctx.repo)
        # the release's own fix commits sit on top of the tip: a resume must keep this checkout,
        # or it starts a fresh one without them (and without the milestone's merged tasks)
        if (
            head[0] == 0
            and tip[0] == 0
            and git(
                ["git", "-C", str(own), "merge-base", "--is-ancestor", tip[1].strip(), "HEAD"],
                env.ctx.repo,
            )[0]
            == 0
        ):
            leftovers.lock(own, env.ctx.run_id, env.shell)
            return own
    wt = ensure_worktree(env, slug, "release", ref)
    if last:
        env.tasks(_agent_call(call, "", {}, "", wt), last).target()
    return wt


def planned_tier(
    plan: dict[str, Any], milestones: list[dict[str, Any]], held: Any, env: NativeEnv
) -> str:
    """The tier the release holds the final diff to. A light run keeps the tier intake recorded:
    the files its builder names are not an approval. An approved plan keeps the higher of its
    recorded tier and the one its tasks' files imply."""
    recorded = plan.get("plannedTier")
    if plan.get("light") and recorded in TIERS:
        return str(recorded)
    computed = risk.plan_tier(milestones, held, load_risk(env.ctx.repo), env.ctx.repo)
    return light.higher(recorded, computed)


INTERACTIONS = {  # kind -> the words a sentence stating that guarantee holds (None: any sentence)
    "clear-error": None, "retry": None, "cancel": None, "reload": None,
    "double-submit": re.compile(
        r"\b(twice|double|duplicates?|repeated(ly)?|more than once|once|again|idempoten\w*|"
        r"rapid(ly)?|quick(ly)?)\b", re.I),
}  # fmt: skip

WRITER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["scenarios", "tests"],
    "properties": {
        "scenarios": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["text"],
                "properties": {"text": {"type": "string"}},
            },
        },
        "mainAction": {"type": "string"},  # the action the feature exists for
        "newBehaviour": {"type": "array", "items": {"type": "string"}},  # ac ids the change adds
        "defaultState": {"type": "string"},  # the state the screen starts in (the chart's entry)
        "issueStates": {  # every state the issue names, each with its quote: unioned into `states`
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "from"],
                "properties": {"name": {"type": "string"}, "from": {"type": "string"}},
            },
        },
        "statesNone": {"type": "string"},  # why the issue names no state, quoted from the issue
        "states": {  # a name, or {name, observedOnly | mainActionUnavailable | terminal}
            "type": "array",
            "items": {
                "anyOf": [
                    {"type": "string"},
                    {
                        "type": "object",
                        "required": ["name"],
                        "properties": {
                            "name": {"type": "string"},
                            "observedOnly": {"type": "boolean"},
                            "terminal": {"type": "boolean"},
                            "mainActionUnavailable": {"type": "string"},
                            "from": {"type": "string"},  # a short quote from the issue
                            "covers": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                ]
            },
        },
        "tests": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["requirement", "surface", "code", "covers"],
                "properties": {
                    "requirement": {"type": "string"},
                    "transition": {
                        "type": "object",
                        "required": ["from", "action", "to"],
                        "properties": {k: {"type": "string"} for k in ("from", "action", "to")},
                    },
                    "covers": {"type": "array", "items": {"type": "string"}},
                    "interaction": {  # only where the issue states that guarantee: its sentence
                        "type": "object",
                        "required": ["kind", "quote"],
                        "properties": {
                            "kind": {"enum": list(INTERACTIONS)},
                            "quote": {"type": "string"},
                        },
                    },
                    "surface": {"enum": ["http", "browser", "cli"]},
                    "code": {"type": "string"},
                },
            },
        },
    },
}  # what the writer's `<result>` must hold; the step's own output (step.yaml) is only the count


STATE_NAME = re.compile(
    r"(?=.{1,32}$)[\w-]+(?: [\w-]+)*"
)  # words and hyphens; spaces as in change.md


def issue_quote(issue: str, quote: str) -> str:
    """The text of `issue` that `quote` matches (whitespace and case ignored), else "": what a
    builder is shown is the issue's own words, never the writer's string."""
    flat, q = " ".join(issue.split()), " ".join(quote.strip(" \"'").split())
    at = flat.lower().find(q.lower()) if q else -1
    return flat[at : at + len(q)][:200] if at >= 0 else ""


def _bare(text: str) -> str:
    """A line or sentence for comparing: no list marker, case, spacing or end punctuation."""
    text = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?", "", text)
    return " ".join(text.lower().split()).strip(" \"'`.!?")


def _stated(text: str) -> str:
    """`_bare` without what a delta puts around a requirement: its id and a changed one's old text
    in front, what it cites behind (`- req-2: (was) ... (now) The system shall ... [outcome-1]`)."""
    text = re.sub(rf"^{spec_patch.ID}\s*:\s*", "", _bare(text), flags=re.I)
    text = re.sub(r"^(?:\(was\).*?)?\(now\)\s*", "", text)
    return _bare(spec_patch.TAGS.sub("", text))


def issue_sentence(issue: str, quote: str) -> str:
    """The whole line or sentence of `issue` that `quote` is (marker, case, spacing and what stands
    around a requirement ignored), else "": a fragment of a sentence does not state anything."""
    want = _stated(quote)
    parts = [p for line in issue.splitlines() for p in [line, *re.split(r"(?<=[.!?])\s+", line)]]
    return next((p.strip() for p in parts if want and _stated(p) == want), "")


def without_unstated_interactions(out: dict[str, Any], issue: str) -> dict[str, Any]:
    """`out` without the tests that claim an interaction guarantee (double submit, retry, ...) the
    issue does not state in the sentence they quote; a line per dropped test in
    `droppedInteractions`. A test with no `interaction` is not touched."""
    kept, dropped = [], list(out.get("droppedInteractions") or [])
    for t in out["tests"]:
        got = t.get("interaction")
        if not isinstance(got, dict):
            kept.append(t)
            continue
        sentence = issue_sentence(issue, str(got.get("quote") or ""))
        words = INTERACTIONS.get(str(got.get("kind")))
        if sentence and (words is None or words.search(_stated(sentence))):
            kept.append(t)
        else:
            said = " ".join(str(t["requirement"]).split())[:80]
            dropped.append(
                f'hidden checks: the {got.get("kind")} test "{said}" was dropped: the issue '
                "does not state that guarantee in the sentence it quotes"
            )
    return {**out, "tests": kept, **({"droppedInteractions": dropped} if dropped else {})}


def with_issue_states(output: dict[str, Any], issue: str | None) -> dict[str, Any]:
    """`output` with every `issueStates` entry the writer's own `states` lack added (by name,
    case ignored). An entry whose name is not a short label or whose quote is not in the issue is
    dropped. The writer cannot skip a state it listed there: it needs a main-action test or its
    own `mainActionUnavailable` entry in `states`."""
    states = list(output.get("states") or [])
    have = {str(s if isinstance(s, str) else s.get("name", "")).strip().lower() for s in states}
    for e in output.get("issueStates") or []:
        name = str(e.get("name") or "").strip()
        if (
            name.lower() in have
            or not STATE_NAME.fullmatch(name)
            or (issue is not None and not issue_quote(issue, str(e.get("from") or "")))
        ):
            continue
        have.add(name.lower())
        states.append({"name": name, "from": e["from"]})
    return {**output, "states": states}


def _writer_error(
    output: dict[str, Any] | None, valid: set[str] | None = None, issue: str | None = None
) -> str | None:
    """Why the writer's answer is unusable (schema, no scenario text at all, a `covers` id the
    issue does not have, a test that cannot fail, a state name that is not a short label, a
    quote that is not in the `issue` when it is given), else None."""
    if output is None:
        return "the writer returned no JSON output"
    best = jsonschema.exceptions.best_match(
        jsonschema.Draft202012Validator(WRITER_SCHEMA).iter_errors(output)
    )
    if best is not None:
        return f"output does not match the schema: {best.message}"
    if not any(str(x.get("text") or "").strip() for x in output["scenarios"]):
        return "no scenario has any text"
    if not any(t["code"].strip() and t["requirement"].strip() for t in output["tests"]):
        return "no test has code and a requirement"
    kept = [t for t in output["tests"] if t["code"].strip() and t["requirement"].strip()]
    for n, t in enumerate(kept, 1):  # named as the store names them: test-N
        if valid is not None and (bad := [c for c in t["covers"] if c not in valid]):
            return f"test-{n}: covers {', '.join(bad)}, which the issue's acceptance ids lack"
        if found := light.disabled_checks(t["code"]):
            return f"test-{n}: {found[0][1]} at line {found[0][0]}: write a check that can fail"
    if valid is not None and (
        bad := [c for c in output.get("newBehaviour") or [] if c not in valid]
    ):
        return f"newBehaviour: {', '.join(bad)}, which the issue's acceptance ids lack"
    output = with_issue_states(output, issue)
    main = str(output.get("mainAction") or "").strip().lower()
    taken = {
        t["transition"]["from"]
        for t in kept
        if main and t.get("transition", {}).get("action", "").strip().lower() == main
    }
    none = str(output.get("statesNone") or "").strip()
    if not output.get("states") and not none:
        return (
            'states is empty: add `statesNone: "<why the issue names no state, quoted from the '
            'issue>"`, or list the states the issue names'
        )
    if issue is not None and none:
        quoted = re.findall(r'"([^"]+)"', none)
        if len(none) > 200 or not all(issue_quote(issue, q) for q in quoted):
            return "statesNone is one short reason, and any passage it quotes is in the issue"
    for state in output.get("states", []):  # none listed: nothing is required
        if isinstance(state, str):
            state = {"name": state}
        if not STATE_NAME.fullmatch(str(state["name"]).strip()):
            return f"state {str(state['name'])[:40]!r}: a name is a short label (words, -, spaces)"
        if valid is not None and (bad := [c for c in state.get("covers") or [] if c not in valid]):
            return f"state {state['name']}: covers {', '.join(bad)}, which the issue lacks"
        if issue is not None and "from" in state and not issue_quote(issue, state["from"]):
            return f"state {state['name']}: `from` is not a quote of the issue"
        if (
            state.get("observedOnly") is True
            or state.get("mainActionUnavailable", "").strip()
            or design_step.transient(str(state["name"]))
        ):
            continue  # no action out of it, the issue says why not, or it ends too fast to hold
        if not main:
            return "mainAction: name the action the feature exists for (the issue's main action)"
        if state["name"] not in taken:
            return (
                f"state {state['name']}: no test takes the main action ({main}) from this state; "
                "add one, or mark the state mainActionUnavailable with the issue's reason"
            )
    return None


def base_commit(env: NativeEnv) -> str:
    """The commit the change starts from: the parent of the approved plan commit, so no plan file
    and no builder work. Never a branch lookup and never the caller's HEAD: empty when the
    approved commit is unknown or has no parent (the writer then has no base to read)."""
    approved = str((env.plan.get("change") or {}).get("approved") or "")
    if not approved:
        return ""
    code, out = env.shell.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{approved}^{{commit}}^"], env.ctx.repo
    )
    return out.strip() if code == 0 else ""


def design_states(env: NativeEnv, change: dict[str, Any]) -> list[dict[str, str]]:
    """The testable UX states of the change's `ux.md` at its approved commit, one per screen and
    state (a state the table says is not shown has nothing to test); [] when it has none."""
    slug, sha = str(change.get("slug") or ""), str(change.get("approved") or "")
    if not (slug and sha):
        return []
    done = subprocess.run(
        ["git", "-C", str(env.ctx.repo), "show", f"{sha}:changes/{slug}/ux.md"],
        capture_output=True, text=True,
    )  # fmt: skip
    rows = design_step.ux_states(done.stdout) if done.returncode == 0 else []
    pairs = dict.fromkeys((str(r["screen"]), str(r["state"])) for r in rows if r["testable"])
    return [{"screen": sc, "state": st} for sc, st in pairs]


def _label_words(label: str) -> list[str]:
    """The words of a screen or state label without its path (`/guestbook`) and qualifier
    ("(form)"): the table's cells are labels for people, a test's requirement is a sentence."""
    bare = re.sub(r"\([^)]*\)", " ", re.sub(r"`[^`]*`", " ", label))
    return re.findall(r"[a-z0-9]+", bare.lower())


def design_gaps(out: dict[str, Any] | None, wanted: list[dict[str, str]]) -> list[str]:
    """The design states no executable test names (a scenario is prose and never counts): a
    state is covered when one test's requirement holds every word of the screen's name and of the
    state's name."""
    if not wanted or out is None:
        return []
    said = [
        set(re.findall(r"[a-z0-9]+", str(t.get("requirement") or "").lower()))
        for t in out.get("tests") or []
    ]
    return [
        f"{w['screen']} / {w['state']}" if w["screen"] else w["state"]
        for w in wanted
        if not any({*_label_words(w["screen"]), *_label_words(w["state"])} <= t for t in said)
    ]


def design_state_err(out: dict[str, Any] | None, wanted: list[dict[str, str]]) -> str | None:
    gone = design_gaps(out, wanted)
    return f"no executable test shows the design state(s): {', '.join(gone)}" if gone else None


def missing_only(gaps: list[str]) -> str:
    """The second ask for design states no test names: only those, merged into the first answer."""
    return (
        f"no executable test shows the design state(s): {', '.join(gaps)}\n"
        "Answer with ONLY the tests (and one scenario) for these states; never repeat a test you "
        "already wrote. Code adds them to your first answer."
    )


def merge_answers(first: dict[str, Any], more: dict[str, Any]) -> dict[str, Any] | None:
    """`first` plus the tests, scenarios and states of the top-up `more` that it lacks (by
    requirement text and state name, case ignored); None when `more` is not a writer answer."""
    if not all(isinstance(more.get(k), list) for k in ("scenarios", "tests")):
        return None
    mixed = [*more["scenarios"], *more["tests"], *(more.get("states") or []),
             *(more.get("issueStates") or [])]  # fmt: skip
    if not all(isinstance(x, dict | str) for x in mixed) or any(
        isinstance(x, str) for x in [*more["scenarios"], *more["tests"]]
    ):
        return None  # a null or a bare string where an object belongs: the first answer stands

    def wording(t: dict[str, Any]) -> str:
        return " ".join(str(t.get("requirement") or "").lower().split())

    def named(x: Any) -> str:
        return str(x if isinstance(x, str) else x.get("name", "")).strip().lower()

    have = {wording(t) for t in first["tests"]}
    out = {
        **first,
        "scenarios": [*first["scenarios"], *more["scenarios"]],
        "tests": [*first["tests"], *(t for t in more["tests"] if wording(t) not in have)],
    }
    for key in ("states", "issueStates"):
        got = {named(x) for x in first.get(key) or []}
        out[key] = [
            *(first.get(key) or []),
            *(x for x in more.get(key) or [] if named(x) not in got),
        ]
    return out


def salvage(out: dict[str, Any] | None, valid: set[str], issue: str) -> dict[str, Any] | None:
    """What of a refused writer answer still stands: the tests that are each usable (code, a
    requirement, known `covers`, a check that can fail) with no state claims, so one bad test or
    state does not cost every hidden test. None when no test is left or the rest still fails."""
    if out is None or not isinstance(out.get("tests"), list):
        return None
    kept = [
        t for t in out["tests"]
        if isinstance(t, dict) and str(t.get("code") or "").strip()
        and str(t.get("requirement") or "").strip()
        and all(c in valid for c in t.get("covers") or [])
        and not light.disabled_checks(str(t["code"]))
    ]  # fmt: skip
    if not kept:
        return None
    cut = {**out, "tests": kept, "states": [], "issueStates": [],
           "statesNone": "states dropped: the writer's answer was refused"}  # fmt: skip
    return cut if _writer_error(cut, valid, issue) is None else None


def holdout_write(call: StepCall, env: NativeEnv) -> Result:
    """The light path's hidden-test writer: a fresh read-only session that gets the issue, a
    read-only checkout of the BASE app (never the builder's) and the profile's start command, port
    variable, health URL and browser driver. It returns scenarios as text and runnable
    tests; code writes them to the private store, outside the repo. Its log goes to the private
    logs. An invalid answer is asked
    for once more with the error as feedback; if that fails too the run goes on without hidden
    checks and says so (`failure`): the writer never blocks the run."""
    slug = str((call.inputs.get("change") or {}).get("slug") or "")
    start, health = app.named(
        str(call.inputs.get("start") or ""), str(call.inputs.get("health") or ""), env.ctx.repo
    )
    ac = light.acceptance(str(call.inputs.get("issue") or ""))
    wanted = design_states(env, call.inputs.get("change") or {})  # the design's UX states
    inputs = {"issue": call.inputs.get("issue"), "acceptance": ac, "slug": slug,
              "start": start or "none", "health": health or "none",
              "driver": proof.drivers(env.ctx.repo)[0]}  # fmt: skip
    holdouts.store_dir(env.ctx.repo, slug)  # raises before the answer is paid for, not after
    err: str | None = None
    out: dict[str, Any] | None = None
    flagged: list[str] = []  # what the writer left uncovered or lost: named in the PR, no veto
    # the writer reads the app as it was before any builder work: a detached checkout of the base
    # commit (never the builder's worktree or branch), made here before the build moves on
    with (
        hidden.snapshot(env.ctx.repo, base_commit(env)) as base,
        tempfile.TemporaryDirectory(prefix="factory-holdout-") as empty,
    ):
        bare = base.resolve() if base else Path(empty)
        if base:
            inputs["base"] = str(bare)
        if wanted:
            inputs["designStates"] = [
                {**w, "shot": shots.name(w["screen"], w["state"])} for w in wanted
            ]
        correction: str | None = None
        best: dict[str, Any] | None = None  # the last answer that passed the writer's own check
        gaps: list[str] = []
        valid = {a["id"] for a in ac}
        for _ in range(2):
            ask = _fresh_log(
                env,
                replace(
                    _agent_call(call, "holdout-write/prompt.md", inputs, "holdout-writer", bare),
                    schema=WRITER_SCHEMA,
                    correction=correction,
                ),
            )  # each attempt its own log
            res = env.agent.run(ask)
            if res.unavailable:
                return stopped(res)
            out = res.output
            if best is not None:  # the top-up: only what was missing, merged into the answer
                merged = merge_answers(best, out) if out is not None else None
                if (
                    merged is not None
                    and _writer_error(merged, valid, str(inputs["issue"])) is None
                ):
                    best, gaps = merged, design_gaps(merged, wanted)
                break
            err = (
                _writer_error(out, valid, str(inputs["issue"] or ""))
                if res.output is not None
                else (res.log or "no output")[:200]
            )
            correction = err
            if err is None:
                best, gaps = out, design_gaps(out, wanted)
                if not gaps:
                    break
                correction = missing_only(gaps)  # asked once more, never refused
        if best is not None:  # a later refusal never throws away an answer that passed
            out, err = best, None
        elif (kept := salvage(out, valid, str(inputs["issue"] or ""))) is not None:
            have = len((out or {}).get("tests") or [])
            flagged.append(
                f"hidden checks: the writer's answer was refused ({err}); "
                f"kept {len(kept['tests'])} of {have} tests"
            )
            out, err = kept, None
        flagged += [f"hidden checks: no executable test shows the design state {g}" for g in gaps
                    if best is not None]  # fmt: skip
        if err is None and out is not None:
            out, tests = _write_store(env, slug, str(inputs["issue"] or ""), out)
            crashes, same, past, failed = _base_crashes(env, slug, start, health)
            if crashes or same:
                # a test that crashes on the base commit is broken: one repair turn with the crash
                # output (the writer's own test), then what still crashes is dropped. Tests that
                # all fail with one observation get the turn too, and are never dropped for it
                said = "\n".join(
                    f"- the test for \"{tests[int(k.split('-')[1]) - 1]['requirement']}\" crashed "
                    f"when run on the unchanged app:\n{v}" for k, v in crashes.items()
                )  # fmt: skip
                if same:
                    obs = "\n".join(sorted(set(same.values())))
                    said += (
                        f"\n- {len(same)} tests all fail on the unchanged app with the same "
                        f"observation:\n{obs}\nFix the shared entry point if it is wrong; keep the "
                        "tests as they are if that observation is the feature being absent."
                    )
                fix = env.agent.run(
                    _fresh_log(
                        env,
                        replace(
                            _agent_call(call, "holdout-write/prompt.md", inputs, "holdout-writer",
                                        bare),
                            schema=WRITER_SCHEMA,
                            correction="Repair the tests below (a crash is a broken test, never a "
                            "product failure) and answer again in full:\n" + said,
                        ),
                    )
                )  # fmt: skip
                valid = {a["id"] for a in ac}
                if (
                    not fix.unavailable
                    and fix.output is not None
                    and _writer_error(fix.output, valid, str(inputs["issue"] or "")) is None
                ):
                    out, tests = _write_store(env, slug, str(inputs["issue"] or ""), fix.output)
                    crashes, _, past, failed = _base_crashes(env, slug, start, health)
                if crashes:
                    left = [n for n in range(1, len(tests) + 1) if f"test-{n}" not in crashes]
                    keep = [tests[n - 1] for n in left]
                    out, tests = _write_store(
                        env, slug, str(inputs["issue"] or ""), {**out, "tests": keep}
                    )
                    # the tests are numbered again: measure the base again under the new ids, so
                    # its states are named as the candidate's will be
                    _, _, past, failed = _base_crashes(env, slug, start, health)
            # what the base run says about each requirement: a requirement the writer calls new
            # whose every test passes on the unchanged app proves nothing, so the writer gets just
            # those tests back once (a replacement is taken by id, every other test stays and only
            # the changed ones run on the base again); what is still unproven, uncovered or
            # unchecked is flagged for sampling (never a block). An app that did not start on the
            # base shows no failing and no passing test: skip.
            new = {str(i) for i in (out or {}).get("newBehaviour") or []}
            verdict = hidden.base_gaps(ac, tests, failed, past, new) if failed or past else None
            if verdict and verdict["rewrite"]:
                tests, past, failed = _rewrite_vacuous(
                    call,
                    env,
                    (inputs, bare, valid),
                    verdict["rewrite"],
                    tests,
                    past,
                    failed,
                    (start, health),
                )
                verdict = hidden.base_gaps(ac, tests, failed, past, new)
            if verdict:
                flagged += [
                    f"hidden checks: no test for {a['id']} fails on the unchanged app, so none "
                    "shows the change is what makes it pass"
                    for a in verdict["rewrite"]
                ]
                flagged += [f"hidden checks: {i}: {why}" for i, why in verdict["sample"].items()]
            # the tests that got past their setup on the base: a later SETUP of one is a regression
            holdouts.setup_file(env.ctx.repo, slug).write_text(json.dumps(sorted(past)))
    if err is not None or out is None:
        why = f"hidden checks: writer failed ({(err or 'no output').splitlines()[0][:200]})"
        return Result(output={"written": 0, "failure": why}, outcome="refused",
                      log=f"{why}\nrefusal: {err or 'no output'}")  # fmt: skip
    flagged += out.get("droppedInteractions") or []
    n = sum(1 for x in out["scenarios"] if str(x.get("text") or "").strip())
    note = "".join(f"\n{f}" for f in flagged)
    wrote: dict[str, Any] = {"written": len(tests), **({"flagged": flagged} if flagged else {})}
    if (failed or past) and (got := hidden.base_failing(ac, tests, failed)):  # per requirement
        wrote["baseFailing"] = got
    return Result(output=wrote, outcome="written",
                  log=f"{n} scenario(s), {len(tests)} runnable test(s) written{note}")  # fmt: skip


def _rewrite_vacuous(
    call: StepCall,
    env: NativeEnv,
    said: tuple[dict[str, Any], Path, set[str]],
    vacuous: list[dict[str, str]],
    tests: list[dict[str, Any]],
    past: set[str],
    failed: set[str],
    app_cmd: tuple[str, str],
) -> tuple[list[dict[str, Any]], set[str], set[str]]:
    """One writer turn for the requirements whose every test passes on the unchanged app: it gets
    only those tests (id, requirement, code), answers only replacements carrying `id`, and each
    valid one replaces its test alone (the transition and interaction label stay unless replaced).
    Only the changed tests run on the base again; one that crashes, errors or still reaches no
    failing check is put back as it was. Every other test, and its base result, is untouched."""
    inputs, bare, valid = said
    slug = str(inputs["slug"])
    store = holdouts.store_dir(env.ctx.repo, slug) / "tests"
    ids = sorted(
        {
            f"test-{n}"
            for n, t in enumerate(tests, 1)
            for a in vacuous
            if a["id"] in (t.get("covers") or [])
        },
        key=lambda i: int(i.split("-")[1]),
    )
    before = {i: (store / f"{i}.py").read_text() for i in ids}
    wants = "\n".join(f"- {a['id']}: {a['text']}" for a in vacuous)
    parts = "\n".join(f"- test `{i}`, its code:\n{before[i]}" for i in ids)
    schema = json.loads(json.dumps(WRITER_SCHEMA))
    schema["required"] = ["tests"]
    schema["properties"]["tests"]["items"]["properties"]["id"] = {"type": "string"}
    res = env.agent.run(
        _fresh_log(
            env,
            replace(
                _agent_call(call, "holdout-write/prompt.md", inputs, "holdout-writer", bare),
                schema=schema,
                correction="Every test below passes on the unchanged app, so none of them can "
                "fail until the change exists, and they are the only tests for these "
                f"requirements:\n{wants}\nRewrite them so each one fails on the unchanged app "
                "(it observes the behaviour the issue adds) and passes once the change is built. "
                "Answer with ONLY the replacements, each carrying `id`, the id of the test it "
                f"replaces; no other test and no scenario.\n{parts}",
            ),
        )
    )
    got = {
        str(t["id"]): t
        for t in (res.output or {}).get("tests") or []
        if not res.unavailable and str(t.get("id") or "") in before
        and str(t.get("code") or "").strip() and str(t.get("requirement") or "").strip()
        and all(c in valid for c in t.get("covers") or [])
        and not light.disabled_checks(str(t["code"]))
    }  # fmt: skip
    if not got:
        return tests, past, failed
    old = dict(zip(ids, (tests[int(i.split("-")[1]) - 1] for i in ids), strict=True))
    for i, t in got.items():
        merged = {**old[i], **{k: v for k, v in t.items() if k != "id"}}
        tests[int(i.split("-")[1]) - 1] = merged
        (store / f"{i}.py").write_text(light.render_test(merged))
    start, health = app_cmd
    crashes, _, now_past, now_failed = _base_crashes(env, slug, start, health, set(got))
    back = [i for i in got if i in crashes or i not in now_failed]  # no check that can fail
    for i in back:  # as it was, and its base result as it was
        tests[int(i.split("-")[1]) - 1] = old[i]
        (store / f"{i}.py").write_text(before[i])
    if back:
        _base_crashes(env, slug, start, health, set(back))  # its measurements are the original's
    keep = set(got) - set(back)
    return (
        tests,
        (past - set(got)) | (now_past & keep) | (past & set(back)),
        (failed - set(got)) | (now_failed & keep) | (failed & set(back)),
    )


def holdout_rewrite(call: StepCall, env: NativeEnv) -> Result:
    """A second writer turn in the release flow (`repair` a test that ended in FACTORY-SETUP,
    `dispute` a failure the fix builder refuted). The writer answers in full and tags each test
    with the `id` it was given; a replacement is taken by that id only, so no other test changes
    (its code, requirement and covers stay as they are), whatever the order of the answer. A test
    handed back unchanged is confirmed. An answer code refuses, a missing or repeated id, or an
    unavailable writer, changes nothing."""
    ins = call.inputs
    slug = str((ins.get("change") or {}).get("slug") or "")
    issue = str(ins.get("issue") or "")
    asked = {str(t["id"]): t for t in ins.get("tests") or [] if isinstance(t, dict) and t.get("id")}
    store = holdouts.store_dir(env.ctx.repo, slug)
    files = {f.stem: f for f in holdouts.tests(store)}
    before = {i: f.read_text() for i, f in files.items()}
    private: dict[str, str] = {}
    results = holdouts.results_file(env.ctx.repo, slug)
    for line in results.read_text().splitlines() if results.is_file() else []:
        rec = json.loads(line)
        if rec.get("output"):
            private[str(rec.get("check"))] = str(rec["output"])
    start, health = app.named(
        str(ins.get("start") or ""), str(ins.get("health") or ""), env.ctx.repo
    )
    ac = light.acceptance(issue)
    said = {"issue": issue, "acceptance": ac, "slug": slug, "start": start or "none",
            "health": health or "none", "driver": proof.drivers(env.ctx.repo)[0]}  # fmt: skip
    repair = ins.get("kind") == "repair"
    parts = []
    for i, f in files.items():
        t = asked.get(i)
        if t is None:
            continue
        why = (
            "ended in FACTORY-SETUP: it failed making its data or finding its page, so the test "
            "is broken, not the product"
            if repair
            else f"failed (observed: {t.get('observed')}); the fix builder says that failure is "
            f"wrong and gave this evidence:\n{t.get('refutation')}"
        )
        parts.append(f"- test `{i}` {why}.\nIts code:\n{f.read_text()}\nIts output:\n"
                     f"{private.get(i, '(none)')}")  # fmt: skip
    task = (
        "Repair the tests below and answer again in full, in any order.\n" if repair else
        "Decide each disputed test below from the builder's evidence and answer again in full, "
        "in any order. When the test is wrong, rewrite it; when the builder's evidence does not "
        "show the test is wrong, return it exactly as it is.\n"
    ) + "\n".join(parts)  # fmt: skip
    task += (
        "\nEvery test of your answer carries `id`: the id of the test it replaces, as named above "
        "(for a test you did not get back, the id of the stored test it belongs to, "
        f"one of {', '.join(sorted(files))})."
    )
    schema = json.loads(json.dumps(WRITER_SCHEMA))
    schema["properties"]["tests"]["items"]["properties"]["id"] = {"type": "string"}
    with (
        hidden.snapshot(env.ctx.repo, base_commit(env)) as base,
        tempfile.TemporaryDirectory(prefix="factory-holdout-") as empty,
    ):
        bare = base.resolve() if base else Path(empty)
        if base:
            said["base"] = str(bare)
        res = env.agent.run(
            replace(
                _agent_call(call, "holdout-write/prompt.md", said, "holdout-writer", bare),
                schema=schema,
                correction=task,
            )
        )
    if res.unavailable:
        return stopped(res)
    out = res.output
    got = [t for t in (out or {}).get("tests") or [] if str(t.get("id") or "") in asked]
    ids = [str(t["id"]) for t in got]
    ok = (
        out is not None
        and _writer_error(out, {a["id"] for a in ac}, issue) is None
        and sorted(ids) == sorted(asked)  # every asked id once
        and all(t["code"].strip() and t["requirement"].strip() for t in got)
    )
    if ok:
        for t in got:
            files[str(t["id"])].write_text(light.render_test(t))
    rewritten = [i for i in asked if i in files and files[i].read_text() != before[i]]
    return Result(
        output={"rewritten": rewritten, "confirmed": [i for i in asked if i not in rewritten]},
        outcome="done",
        log=f"{len(rewritten)} test(s) rewritten, {len(asked) - len(rewritten)} confirmed",
    )


def _write_store(
    env: NativeEnv, slug: str, issue: str, out: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The writer's answer into the private store (scenarios and runnable tests)."""
    out = without_unstated_interactions(with_issue_states(out, issue), issue)
    texts = [str(x.get("text") or "").strip() for x in out["scenarios"]]
    tests = [t for t in out["tests"] if t["code"].strip() and t["requirement"].strip()]
    store = light.write_hidden(
        holdouts.store_dir(env.ctx.repo, slug), [t for t in texts if t], tests
    )
    statechart.write_states(store / "tests", out)
    return out, tests


def _base_crashes(
    env: NativeEnv, slug: str, start: str, health: str, only: set[str] | None = None
) -> tuple[dict[str, str], dict[str, str], set[str], set[str]]:
    """Each stored test that crashes against the base commit's app, with its output; the tests
    that fail there with one identical observation; the tests that got past their setup; and the
    tests that really fail there (the feature is absent). The same run measures the base's UI at
    each state the tests photograph (`uicheck.base_dir`, the ratchet of `ui-check`).
    shortcut: the base is the repo checkout the plan runs in; an app that cannot start there
    checks nothing here and the same check runs again at the first hidden-test run."""
    files = holdouts.tests(holdouts.store_dir(env.ctx.repo, slug))
    files = [f for f in files if only is None or f.stem in only]  # a partial run: those tests alone
    ins = {"start": start, "health": health, "change": {"slug": slug}, "milestone": {"id": "base"}}
    same: dict[str, str] = {}
    past: set[str] = set()
    failed: set[str] = set()
    shot_dir: Path | None = None
    if slug:
        try:
            shot_dir = uicheck.base_dir(env.ctx.repo, slug)
            shot_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            shot_dir = None
    more = {} if only is None else {"fresh": False}  # the other tests' measurements stay
    crashes = hidden.broken_at_base(files, ins, env.ctx.repo, same, past, shot_dir, failed, **more)
    return crashes, same, past, failed


def run_flow(call: StepCall, env: NativeEnv) -> Result:
    if env.subflow is None:
        return Result(log="no sub-flow runner")
    flow = str(call.inputs["flow"])
    plan = dict(env.plan)
    held = plan.get("protected") or []
    planned = list(plan.get("milestones") or [])
    plan["milestones"] = light_milestones(planned, held, env)
    plan["off"] = sorted(env.ctx.off)  # the release PR names the stations switched off
    slug = str((plan.get("change") or {}).get("slug", "change"))
    ship = dict(plan.get("shipping") or {})
    approved = str((plan.get("change") or {}).get("approved") or "")
    milestones = list(plan.get("milestones") or [])
    if flow != "milestone":
        owed = receipts.reopened(ledger.read(env.ctx.repo, slug), milestones)
        if owed:  # a recovery reopened them and no merge closed it: reviews would judge old code
            return Result(
                output={"runs": {}, "reopenAt": "milestones"}, outcome="parked",
                log=f"{', '.join(owed)} reopened by a recovery and not merged again: "
                "the release waits for them",
            )  # fmt: skip
        runs = call.inputs.get("runs")
        if isinstance(runs, dict) and runs:  # ship only what finished (f5: M2 parked, M1 done)
            done = [m for m in milestones if runs.get(m.get("id")) == "done"]
            if not done:
                return Result(output={"runs": {}}, outcome="parked",
                              log="no milestone finished: nothing to release")  # fmt: skip
            if len(done) < len(milestones):
                kept = {r for m in done for r in m.get("covers") or []}
                plan["withheldRequirements"] = sorted(
                    {r for m in milestones for r in m.get("covers") or []} - kept
                )  # the delta's entries for them wait for the run that delivers them
                plan["withheldMilestones"] = {  # the release PR names what it leaves out, and why
                    str(m["id"]): str(runs.get(m["id"]) or "skipped")
                    for m in milestones
                    if runs.get(m.get("id")) != "done"
                }
                plan["requirements"] = [r for r in plan.get("requirements") or [] if r in kept]
                plan["milestones"] = milestones = done
        last = milestones[-1] if milestones else {}
        ref = (
            f"refs/factory/{slug}/integration"
            if ship.get("integration")
            else f"milestone/{slug}-{last.get('id')}"
        )
        wt = release_checkout(env, call, slug, str(last.get("id") or ""), ref)
        notes = change_notes(plan, wt)
        if plan.get("light") and not notes.problems():  # what the builder's change.md said
            plan = light.apply(plan, notes)
            milestones = list(plan["milestones"])
            last = milestones[-1] if milestones else {}
        plan["plannedTier"] = planned_tier(plan, planned, held, env)
        carried = dict(call.inputs.get("tiers") or {})
        left = list(call.inputs.get("items") or [])  # the milestones' open items, for the PR body
        note = str(call.inputs.get("holdoutNote") or "")  # the hidden-check writer failed twice
        left += [note] * bool(note)
        risky = any(m.get("risky") or m.get("guards") for m in milestones)  # security: one review
        rec = env.subflow(
            flow,
            {
                **plan,
                "milestone": last,
                "risky": risky,
                "tiers": carried,
                "openItems": left,
                "holdoutNote": note,
                "holdoutFlagged": list(call.inputs.get("holdoutFlagged") or []),
                "closes": closes_of(env.ctx.repo, env.ctx.run_id, milestones),
            },
            "release",
            wt,
        )
        if gone := child_unavailable(rec):
            return Result(unavailable=gone, log=rec.reason)
        status = {"done": "done", "park": "parked", "blocked": "blocked"}.get(rec.status, "blocked")
        out: dict[str, Any] = {"runs": {"release": rec.status}}
        stuck = isinstance(runs, dict) and any(v in ("park", "blocked") for v in runs.values())
        if status != "done" and stuck:  # the owner's retry takes the parked milestones up again
            out["reopenAt"] = "milestones"
        return Result(output=out, outcome=status, log=rec.reason,
                      items=child_items("release", rec))  # fmt: skip
    if approved and not ship.get("integration"):  # a resumed milestone skips cut_ref
        drop_shipped_cut(env, slug, str(ship.get("base") or "main"), approved)
    if ship.get("integration"):  # a resumed milestone skips cut_ref: seed the ref for its refresh
        cut_ref(env, slug, ship, approved)
    deps = deps_of(milestones, ordered=not plan.get("continueOnOpen"))
    finished: dict[str, str] = {}
    why: dict[str, str] = {}  # the stop reason of each milestone that did not finish
    running: dict[Any, str] = {}
    tiers: dict[
        str, Any
    ] = {}  # milestone id -> {tier, why}: the run record and the release read it
    items: list[dict[str, Any]] = []
    gone = ""  # a child stopped for an unavailable agent: start no more, stop the run after
    todo = undetailed_ids(milestones)  # the plan's tail: not run, the run parks on them below
    for mid, owed in receipts.stale_nochange(ledger.read(env.ctx.repo, slug), milestones).items():
        for t in owed:  # an empty pass nothing vouched for (the builder was blocked): build it
            ledger.add(
                env.ctx.repo,
                slug,
                {
                    "t": "reopen",
                    "M": mid,
                    "T": t,
                    "why": "nochange without the builder's done or proof",
                },
            )
    # every reopened milestone goes back to build now, so a dependent the loop below never starts
    # (its prerequisite is blocked) cannot keep a `done` record that owes code
    owed_ms = receipts.reopened(ledger.read(env.ctx.repo, slug), milestones)
    if env.reopen:
        for m in milestones:
            if m["id"] in owed_ms and m["id"] not in todo:
                env.reopen({**plan, "milestone": m}, str(m["id"]))
    # a milestone the ledger holds built and merged (a 1.x run adopted onto the engine) is done
    for s in receipts.milestone_states(milestones, ledger.read(env.ctx.repo, slug)):
        if s["done"]:
            finished[s["id"]] = "done"
    pending = {m["id"]: m for m in milestones if m["id"] not in todo and m["id"] not in finished}
    cap = milestones_max_parallel(env.ctx.repo) or 1  # unset: one milestone at a time (2.22)
    with ThreadPoolExecutor(max(1, cap)) as ex:
        while pending or running:
            for mid in [
                i
                for i in pending
                if not gone and deps[i] <= {k for k, v in finished.items() if v == "done"}
            ]:
                if len(running) >= cap:  # the rest start as these finish
                    break
                m = pending.pop(mid)
                wt = ensure_worktree(env, slug, mid, lambda: cut_ref(env, slug, ship, approved))
                carry_design(env, wt, slug, approved)
                if mid in owed_ms:  # a rebuild starts from what merged since, not its old base
                    try:
                        _bring_to(
                            env, wt, f"milestone/{slug}-{mid}", cut_ref(env, slug, ship, approved)
                        )
                    except RuntimeError as e:
                        finished[mid], why[mid] = "blocked", str(e)
                        continue
                mplan = {**plan, "milestone": m, "baseMoved": base_moved(env, ship, approved)}
                running[ex.submit(env.subflow, "milestone", mplan, mid, wt)] = mid
            blocked = [
                i
                for i in pending
                if any(finished.get(d) in ("park", "blocked", "skipped") for d in deps[i])
            ]
            for i in blocked:
                finished[i] = "skipped"
                pending.pop(i)
            if not running:
                break
            fin, _ = wait(running, return_when=FIRST_COMPLETED)
            for fut in fin:
                child = fut.result()
                mid = running.pop(fut)
                finished[mid] = child.status
                if isinstance(risk_out := (child.data.get("risk") or {}).get("output"), dict):
                    tiers[mid] = {k: risk_out[k] for k in ("tier", "why") if k in risk_out}
                items += child_items(mid, child)
                if child.status != "done" and child.reason:
                    why[mid] = child.reason
                gone = gone or child_unavailable(child)
            cleanup.clear(env.ctx.repo, env.ctx.run_id, idle=False)  # what just landed
    if gone:
        return Result(unavailable=gone, log="\n".join([*(f"{m}: {r}" for m, r in why.items())]),
                      items=items)  # fmt: skip
    done = [k for k, v in finished.items() if v == "done"]
    status = "done" if len(done) == len(milestones) else "partial" if done else "none"
    lines = [f"{m} {finished[m]}: {r}" for m, r in why.items()]
    # the first line is what the owner is asked: a question for them comes before other stops
    lines.sort(key=lambda ln: receipts.WAITS_FOR_PERSON not in ln)
    if (todo or status == "partial") and not (plan.get("shipDone") and done):
        status = "parked"  # the release waits for every milestone unless the owner chose to ship
        # what finished (`ship-done`)
        if todo:
            note = undetailed_reason(todo)
            lines = [note, *lines] if len(done) == len(milestones) - len(todo) else [*lines, note]
    open_items = [f"{i['step']}: {i['reason']}" for i in items if i.get("reason")]
    out = {"runs": finished, "tiers": tiers, "openItems": open_items}
    return Result(output=out, outcome=status,
                  log="\n".join([*lines, str(finished)]),
                  items=items)  # fmt: skip


def child_items(key: str, child: RunRecord) -> list[dict[str, Any]]:
    """A child run's open items, for the parent's record: the run's items are what the owner and
    the final report read, so an item a milestone or the release opened must not stay inside it."""
    return [
        {**{k: v for k, v in i.items() if k != "id"}, "step": f"{key}/{i['step']}"}
        for i in child.items
    ]


def maintain_verify(call: StepCall, env: NativeEnv) -> Result:
    """The sweep's verify-skill upkeep; it lives in verify_skill (which does not import this)."""
    from factory_engine.stepkit.verify_skill import maintain_run

    return maintain_run(call, env)


NATIVE: dict[str, Callable[[StepCall, NativeEnv], Result]] = {
    "maintain_verify": maintain_verify,
    "build_tasks": build_tasks,
    "builder_fix": builder_fix,
    "architecture_fix": architecture_fix,
    "security_review": security_review,
    "run_flow": run_flow,
    "holdout_write": holdout_write,
    "holdout_rewrite": holdout_rewrite,
}
