"""Native steps: the ones that start agents or whole flows themselves.

They run in the engine's own process through `NativeRouter`, so every agent call goes through the
agent port (profiles, holdout isolation, logs), never around it:

* build-tasks: the fan-out. 2-3 builder visits at a time, each in its own task worktree.
* builder-fix: one fix visit (per-task-and-kind budget from the 1.x `attempt` ledger).
* architecture-fix: one visit of a builder that may edit only ARCHITECTURE.md and docs/adr (D12).
* security-review: two reviewers (claude and codex roles) in parallel on one candidate SHA.
* run-flow: a flow of its own (a milestone per plan milestone, or the release) as a child run.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from factory_engine.context import RunContext
from factory_engine.legacy import Legacy, LegacyPort
from factory_engine.ports import AgentPort, Result, StepCall
from factory_engine.profiles import ARCHITECTURE_EDITS, is_architecture_path
from factory_engine.record import RunRecord
from factory_engine.scrub import scrubbed
from factory_engine.stepkit import rules
from factory_engine.stepkit.findings import finding_files, findings_of, is_blocking
from factory_engine.stepkit.kit import Shell
from factory_engine.stepkit.receipts import KEPT, SETTLED, outcome
from factory_engine.stepkit.simple import only_evidence

PARALLEL = 3  # builder visits at a time
MAX_ROUNDS = 20
TASK_TRIES = 4  # 1.x allows 3 retries of a builder pass
KIND_MAP = {  # flow kind -> 1.x attempt kind (its budgets: builder 3, ux 3, security 3, gap 5)
    "builder": "builder", "suites": "builder", "gate": "builder", "bug": "builder",
    "tests": "builder", "security": "security", "ux": "ux", "gap": "gap",
    "conflict": "conflict", "release_fix": "release_fix", "standards": "builder",
}  # fmt: skip
# 1.x writes an `attempt` record itself when the command that found the failure fails: verify
# (gap), review (security), release-merge (a red check). builder-fix reads those, never adds one.
CHARGED_BY_1X = frozenset({"bug", "gap", "security", "release_fix"})
RETRY_LIMIT = {"builder": 3, "ux": 3, "security": 3, "gap": 5, "conflict": 1, "release_fix": 2}
PATH_TOKEN = re.compile(r"[\w@.+\-]+(?:/[\w@.+\-]+)*")  # a repo path inside a finding's text
Subflow = Callable[[str, dict[str, Any], str, Path | None], RunRecord]


@dataclass
class NativeEnv:
    ctx: RunContext
    agent: AgentPort
    plan: dict[str, Any]
    shell: Shell
    subflow: Subflow | None = None
    make_legacy: Callable[[dict[str, Any], Path], LegacyPort] | None = None

    def legacy(self, call: StepCall) -> LegacyPort:
        cwd = Path(call.cwd) if call.cwd else self.ctx.cwd
        info = dict(call.inputs.get("legacy") or self.plan.get("legacy") or {})
        if self.make_legacy:
            return self.make_legacy(info, cwd)
        with scrubbed(self.ctx.base_env, cwd) as env:
            leg = Legacy.from_inputs(info, self.ctx.repo)
            leg.env = dict(env)  # the scrubbed environment outlives the block as a copy
            return leg


class NativeRouter:
    def __init__(self, env: NativeEnv) -> None:
        self.env = env

    def run(self, call: StepCall) -> Result:
        fn = NATIVE.get(call.name)
        if fn is None:
            return Result(log=f"no native step `{call.name}`")
        return fn(call, self.env)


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
    )


# ---- build-tasks ----


def build_tasks(call: StepCall, env: NativeEnv) -> Result:
    m = dict(call.inputs["milestone"])
    ms, cwd, leg = m["id"], cwd_of(call, env), env.legacy(call)
    plan_tasks = {t["id"]: t for t in m.get("tasks", [])}
    tries: dict[str, int] = {}
    notes: list[str] = []  # what start/finish said per task: the only trace of a refusal
    owner: dict[str, str] = {}  # tasks the gate hands to the owner, with the gate's line
    refused: dict[str, str] = {}  # what finish said about a task's last pass, for its next one
    leg.run("target", milestone=ms, cwd=cwd)
    rounds = 0
    for rounds in range(1, MAX_ROUNDS + 1):  # noqa: B007
        r = leg.run("runnable", "--scope", ms, cwd=cwd)
        go = [t for t in _runnable(r.text, ms) if tries.get(t, 0) < TASK_TRIES]
        if not go:
            break
        batch = go[:PARALLEL]
        for t in batch:
            tries[t] = tries.get(t, 0) + 1
        with ThreadPoolExecutor(len(batch)) as ex:
            said = list(
                ex.map(
                    lambda t: _task_visit(
                        call, env, leg, m, plan_tasks.get(t, {"id": t}), cwd, refused.get(t)
                    ),
                    batch,
                )
            )
        notes += [f"round {rounds} {t}: {n}" for t, n in zip(batch, said, strict=True)]
        for t, n in zip(batch, said, strict=True):
            refused[t] = "" if n.startswith("accepted") else n
            if OWNER_GATE.search(n):  # the owner's call: another builder visit changes nothing
                tries[t] = TASK_TRIES
                fails = [ln for ln in n.splitlines() if " FAIL " in ln]  # the gate's own reason
                owner[t] = fails[-1] if fails else n.splitlines()[0]
    recs = leg.records()
    tasks = {t: outcome(recs, ms, t) or "open" for t in plan_tasks}
    kept = [t for t, o in tasks.items() if o in KEPT]
    done = bool(tasks) and all(o in SETTLED for o in tasks.values()) and bool(kept)
    status = "done" if done else "partial" if kept else "none"
    head = [f"owner decision needed: {t}: {why}" for t, why in owner.items()]
    return Result(
        output={"status": status, "tasks": tasks, "rounds": rounds, "owner": owner},
        log="\n".join([*head, f"{status}: {tasks}", *notes]),
    )


# Only a protected path is the owner's: NEXT: OPEN. Everything else (outside the task, a failing
# test) goes back to the builder with finish's words, which 1.x's coordinator relayed.
OWNER_GATE = re.compile(r"^NEXT: OPEN\b", re.M)


def _runnable(text: str, ms: str) -> list[str]:
    found = (re.match(r"RUNNABLE (\S+) (\S+)$", ln) for ln in text.splitlines())
    return [g.group(2) for g in found if g and g.group(1) == ms]


def _task_visit(
    call: StepCall,
    env: NativeEnv,
    leg: LegacyPort,
    m: dict[str, Any],
    task: dict[str, Any],
    cwd: Path,
    refused: str | None = None,
) -> str:
    started = leg.run("start", task["id"], milestone=m["id"], cwd=cwd)
    line = started.line("START OK")
    if started.code != 0 or not line:
        return f"start-failed: {started.tail(3)}"
    wt = Path(line.split()[3])
    brief: dict[str, Any] = {"milestone": m, "task": task, "worktree": str(wt)}
    if reqs := requirement_marks(started.text):
        brief["requirements"] = reqs
    if call.inputs.get("divergence"):  # what the premise check found false: build to the code
        brief["divergence"] = call.inputs["divergence"]
    if refused:
        brief["refused"] = refused
    brief["rules"] = task.get("rules", [])  # `{source, rule}` entries, or "none: <reason>"
    env.agent.run(_agent_call(call, "build-tasks/prompt.md", brief, "builder", wt))
    fin = leg.run("finish", task["id"], milestone=m["id"], cwd=cwd)
    word = "accepted" if fin.code == 0 else "pending" if fin.code == 3 else "failed"
    return f"{word}: {fin.tail(3)}"


def requirement_marks(start_text: str) -> list[str]:
    """1.x start's `REQ <id> ...` lines: per covered requirement, a test to name after it or the
    factory.yaml check that proves it (no test). The script computes them; the brief carries
    them."""
    return [ln[4:] for ln in start_text.splitlines() if ln.startswith("REQ ")]


def build_eval_outcome(output: dict[str, Any] | None) -> str:
    return str((output or {}).get("status", "none"))


# ---- builder-fix ----


def builder_fix(call: StepCall, env: NativeEnv) -> Result:
    ins = call.inputs
    m = dict(ins["milestone"])
    ms, cwd, leg = m["id"], cwd_of(call, env), env.legacy(call)
    kind = str(ins.get("kind", "builder"))
    log = ins.get("log")
    what = (log if isinstance(log, str) else str(log))[:200]
    if kind == "conflict" and env.shell.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"],
                                            cwd)[0] == 0:  # fmt: skip
        return resolve_merge(call, env, cwd, m, log)
    attempt = KIND_MAP.get(kind, "builder")
    n = 0
    if kind in CHARGED_BY_1X:  # the failing 1.x command (verify, review, release-merge) charged it
        n = sum(
            1 for r in leg.records()
            if r.get("t") == "attempt" and r.get("kind") == attempt and r.get("M") == ms
        )  # fmt: skip
        spent = n > RETRY_LIMIT[attempt]
    if n == 0:  # not charged yet (a 2.0 step found it, e.g. final-verify): charge it here
        charged = leg.run("attempt", attempt, "--what", what, milestone=ms, cwd=cwd)
        n = int((re.search(r"failure (\d+)", charged.text) or [0, 1])[1])
        spent = charged.code != 0
    if spent:
        return Result(
            output={"status": "exhausted", "kind": kind, "attempt": n}, log=f"{kind}: budget spent"
        )
    # gap rounds are numbered 1..n per milestone across every kind (the integrity gate checks it),
    # so the next round follows the highest one the ledger knows, not this kind's attempt count
    k = next_gap_round(env, cwd, leg, ms)
    if kind != "conflict" and k > RETRY_LIMIT["gap"]:  # 1.x rejects `M1-gap6` as not a task id
        return Result(
            output={"status": "exhausted", "kind": kind, "attempt": n},
            log=f"{kind}: the gap rounds are spent ({RETRY_LIMIT['gap']})",
        )
    task = f"{ms}-repair{n}" if kind == "conflict" else f"{ms}-gap{k}"
    files, note = round_files(m, ins.get("milestones"), log, cwd)
    if kind != "conflict":
        _commit_gap_line(env, cwd, leg, ms, k, files)
    started = leg.run("start", task, milestone=ms, cwd=cwd)
    line = started.line("START OK")
    if started.code != 0 or not line:
        return Result(output={"status": "failed", "kind": kind, "attempt": n}, log=started.tail(5))
    wt = Path(line.split()[3])
    brief = {"milestone": m, "task": task, "kind": kind, "log": log, "worktree": str(wt),
             "owned": files}  # fmt: skip
    if reqs := requirement_marks(started.text):
        brief["requirements"] = reqs
    said = env.agent.run(_agent_call(call, "builder-fix/prompt.md", brief, "builder", wt))
    ledger = _ledger(said.output)
    fin = leg.run("finish", task, milestone=ms, cwd=cwd)
    if fin.code == 0 and "no changes" in fin.text and kind != "conflict":
        # a fix that changed nothing cannot fix anything: verifying the same commit again would
        # only burn another round. Stop here with the failure's first line as the reason.
        head = next((ln for ln in str(log).splitlines() if ln.strip()), what)[:200]
        notes = str((said.output or {}).get("notes") or "").strip()[:300]
        why = f" The builder said ({(said.output or {}).get('status')}): {notes}" if notes else ""
        return Result(
            output={"status": "exhausted", "kind": kind, "attempt": n, "task": task, **ledger},
            log=f"{note}{kind}: the fix changed nothing; stopped. {head}{why}",
        )
    return Result(
        output={
            "status": "done" if fin.code == 0 else "failed",
            "kind": kind,
            "attempt": n,
            "task": task,
            **ledger,
        },
        log=note + fin.tail(5),
    )


def round_files(m: dict[str, Any], milestones: Any, log: Any, cwd: Path) -> tuple[list[str], str]:
    """The files a repair round owns (its GAP-FIX line, which test-integrity holds it to): its own
    milestone's, and in the release, which passes every milestone because its candidate holds them
    all, every file of any task, of any milestone, that owns a path the triggering findings name.
    A fix to `src/x.ts` may so touch the manifest and lockfile its task owns with it. Without a
    named path the round falls back to its own milestone's files, and the note says so."""
    own = {f for t in m.get("tasks", []) for f in t.get("files", [])}
    if not milestones:
        return sorted(own), ""
    seen = {tok.rstrip(".") for tok in PATH_TOKEN.findall(str(log).replace(f"{cwd}/", ""))}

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
    if named - own:
        return sorted(own | named), ""
    return (
        sorted(own),
        "no other milestone's file is named in the findings: the round owns its own files only\n",
    )


def _ledger(out: dict[str, Any] | None) -> dict[str, Any]:
    """What the builder says it did not do: findings it refutes (`{finding, reason}`) and its
    departures from the spec (`decisions`). The next review judges these, not the diff."""
    out = out or {}
    refuted = [
        {"finding": str(r["finding"]), "reason": str(r["reason"])}
        for r in out.get("refuted") or []
        if isinstance(r, dict) and r.get("finding") and r.get("reason")
    ]
    decisions = [str(d) for d in out.get("decisions") or [] if isinstance(d, str) and d.strip()]
    return {"refuted": refuted, "decisions": decisions}


def resolve_merge(call: StepCall, env: NativeEnv, cwd: Path, m: dict[str, Any], log: Any) -> Result:
    """sous sync-resolve: a builder concludes the base merge left in progress in this checkout
    (no 1.x task worktree: the merge is here). The flow's maxVisits is the budget; code decides
    whether the resolution holds (`merge_problems`), never the builder's report."""

    def git(*args: str) -> str:
        return env.shell.run(["git", *args], cwd)[1].strip()

    head, theirs = git("rev-parse", "HEAD"), git("rev-parse", "MERGE_HEAD")
    open_now = git("diff", "--name-only", "--diff-filter=U").splitlines()
    conflicted = sorted({*(call.inputs.get("conflicted") or []), *open_now})
    brief = {"milestone": m, "task": "base-merge", "kind": "conflict", "log": log,
             "worktree": str(cwd), "conflicted": conflicted}  # fmt: skip
    said = env.agent.run(_agent_call(call, "builder-fix/prompt.md", brief, "builder", cwd))
    owned = [f for x in call.inputs.get("milestones") or [m] for t in x.get("tasks", [])
             for f in t.get("files", [])]  # fmt: skip
    why = merge_problems(env.shell, cwd, head, theirs, conflicted, owned)
    return Result(
        output={"status": "failed" if why else "done", "kind": "conflict", **_ledger(said.output)},
        log=why or f"resolved the merge of {theirs[:7]} into {head[:7]}",
    )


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


def next_gap_round(env: NativeEnv, cwd: Path, leg: LegacyPort, ms: str) -> int:
    """Gap rounds are numbered 1..n per milestone across every kind (the integrity gate checks
    it): one past the highest round the ledger or the plan's GAP-FIX lines know."""
    task = re.compile(rf"{re.escape(ms)}-gap(\d+)$")
    seen = [int(g[1]) for r in leg.records() if (g := task.match(str(r.get("T") or "")))]
    plan = cwd / str(dict(env.plan.get("legacy") or {}).get("planPath", "plan.md"))
    if plan.is_file():
        line = re.compile(rf"^GAP-FIX {re.escape(ms)} round=(\d+)\b", re.M)
        seen += [int(x) for x in line.findall(plan.read_text())]
    return max(seen, default=0) + 1


def _commit_gap_line(
    env: NativeEnv, cwd: Path, leg: LegacyPort, ms: str, n: int, files: list[str]
) -> None:
    """1.x derives a gap task from a `GAP-FIX` line in the plan's progress log; the line is the
    record that this round is inside the approved requirements (`mayTouch`)."""
    info = dict(env.plan.get("legacy") or {})
    plan_path = cwd / str(info.get("planPath", "plan.md"))
    if not plan_path.is_file():
        return
    with plan_path.open("a") as f:
        f.write(f"\nGAP-FIX {ms} round={n} files={','.join(files)} tests=\n")
    env.shell.run(["git", "add", "--", str(plan_path)], cwd)
    env.shell.run(
        [
            "git",
            "-c",
            "user.name=factory",
            "-c",
            "user.email=factory@localhost",
            "commit",
            "-q",
            "-m",
            f"factory: GAP-FIX {ms} round {n}",
        ],
        cwd,
    )


# ---- architecture-fix (D12) ----


def architecture_fix(call: StepCall, env: NativeEnv) -> Result:
    """One builder visit in the release checkout with a profile that edits only the architecture
    files; the engine commits what it changed there. Nothing changed is `exhausted`: the executor
    keeps each finding the check sent here as one open item, so this step adds none. The visit
    count is the check's `maxVisits`, so no 1.x task, attempt or gap round is involved."""
    cwd = cwd_of(call, env)
    brief = {
        "milestone": call.inputs.get("milestone"),
        "findings": call.inputs.get("findings"),
        "standards": _architecture_findings(call.inputs.get("reviewed")),
        "editOnly": list(ARCHITECTURE_EDITS),
    }
    role = call.role or "builder"
    env.agent.run(_agent_call(call, "architecture-fix/prompt.md", brief, role, cwd))
    _, status = env.shell.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd)
    dirty = [ln[3:].strip().strip('"') for ln in status.splitlines() if len(ln) > 3]
    mine = [p for p in dirty if is_architecture_path(p)]
    stray = [p for p in dirty if not is_architecture_path(p)]
    if not mine:
        why = "the architecture fix changed no architecture file"
        return Result(output={"status": "exhausted", "stray": stray}, log=why)
    env.shell.run(["git", "add", "--", *mine, *_arch_fix_line(call, env, cwd, mine)], cwd)
    code, out = env.shell.run(
        ["git", "-c", "user.name=factory", "-c", "user.email=factory@localhost",
         "commit", "-q", "-m", "factory: update ARCHITECTURE.md and ADRs"],
        cwd,
    )  # fmt: skip
    if code != 0:
        return Result(output={"status": "exhausted", "stray": stray}, log=out[-500:])
    return Result(output={"status": "done", "files": mine, "stray": stray}, log=f"updated {mine}")


def _architecture_findings(review: Any) -> list[dict[str, Any]]:
    """The blocking findings of a standards review that sit only in agent or architecture files:
    what the check routed here. Any other review output (a clean one) gives none."""
    return [
        f
        for f in findings_of(review) or []
        if is_blocking(f) and all(is_architecture_path(p) for p in finding_files(f))
    ]


def _arch_fix_line(call: StepCall, env: NativeEnv, cwd: Path, files: list[str]) -> list[str]:
    """The signal test-integrity reads: `ARCH-FIX <M> files=<a,b>` in the plan's progress log. Only
    the paths it names are exempt as docs, so a gap round editing a doc is not."""
    info = dict(env.plan.get("legacy") or {})
    plan_path = cwd / str(info.get("planPath", "plan.md"))
    ms = str(dict(call.inputs.get("milestone") or {}).get("id") or "")
    if not (plan_path.is_file() and ms):
        return []
    with plan_path.open("a") as f:
        f.write(f"\nARCH-FIX {ms} files={','.join(files)}\n")
    return [str(plan_path)]


# ---- security-review (A1-1) ----

REVIEWERS = ("security-claude", "security-codex")


def security_review(call: StepCall, env: NativeEnv) -> Result:
    cwd = cwd_of(call, env)

    def head() -> str:
        return env.shell.run(["git", "rev-parse", "HEAD"], cwd)[1].strip()

    sha = head()

    def one(role: str) -> dict[str, Any]:
        brief = {**call.inputs, "candidate": sha, "reviewer": role}
        res = env.agent.run(_agent_call(call, "security-review/prompt.md", brief, role, cwd))
        if res.output is None and role != REVIEWERS[0]:  # codex absent or failed: a fresh claude
            res = env.agent.run(
                _agent_call(call, "security-review/prompt.md", brief, REVIEWERS[0], cwd)
            )
        out = res.output or {}
        return {
            "reviewer": role,
            "sha": out.get("sha"),
            "findings": out.get("findings"),  # no array: the eval counts it as not a review
        }

    with ThreadPoolExecutor(2) as ex:
        reviews = list(ex.map(one, REVIEWERS))
    if head() != sha:  # the tree moved under the reviewers: neither review counts
        reviews = [{**r, "sha": None} for r in reviews]
    return Result(output={"sha": sha, "reviews": reviews}, log=f"reviewed {sha}")


# ---- run-flow ----


def deps_of(milestones: list[dict[str, Any]], ordered: bool = False) -> dict[str, set[str]]:
    """Milestone dependencies: explicit `needs`, plus the milestones that own a task another
    milestone's task needs. `ordered` is the 1.x rule without `continueOnOpen`: every earlier
    milestone must be done first."""
    owner = {t["id"]: m["id"] for m in milestones for t in m.get("tasks", [])}
    deps: dict[str, set[str]] = {}
    for i, m in enumerate(milestones):
        d = {x for x in m.get("needs", [])}
        if ordered:
            d |= {str(e["id"]) for e in milestones[:i]}
        d |= {owner[n] for t in m.get("tasks", []) for n in t.get("needs", []) if n in owner}
        deps[m["id"]] = d - {m["id"]}
    return deps


def ensure_worktree(env: NativeEnv, slug: str, name: str, ref: str) -> Path:
    path = env.ctx.repo / ".worktrees" / f"{slug}-{name}"
    if not path.exists():
        branch = f"milestone/{slug}-{name}" if name != "release" else f"release/{slug}"
        code, out = env.shell.run(
            ["git", "worktree", "add", "-b", branch, str(path), ref], env.ctx.repo
        )
        if code != 0:  # a missing ref or a taken branch: say so, never run steps in no checkout
            raise RuntimeError(f"git worktree add {branch} from {ref} failed: {out.strip()[-300:]}")
    return path


ZERO = "0" * 40


def cut_ref(env: NativeEnv, slug: str, ship: dict[str, Any], approved: str) -> str:
    """Where the next milestone is cut from. Without `integration`: base. With it: the local
    integration ref, seeded (as 1.x goal-brief's preflight did) at the fork point of the
    approved commit and origin's base when neither the ref nor origin's branch exists; nothing
    is pushed. While the tip is still an ancestor of the approval, the cut is the approval
    itself, so the first milestone carries the plan."""
    base = str(ship.get("base") or "main")
    integ = ship.get("integration")
    if not integ:
        return base
    repo, local = env.ctx.repo, f"refs/factory/{slug}/integration"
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
    info = dict(env.plan.get("legacy") or {})
    slug = str(info.get("slug") or "")
    plan = str(info.get("planPath") or f"changes/{slug}/plan.md")
    own = f"changes/{slug}/"
    return not (slug and only_evidence(env.shell, repo, fork[1].strip(), own, plan, tip[1].strip()))


def release_checkout(env: NativeEnv, call: StepCall, slug: str, last: str, ref: str) -> Path:
    """Where the release flow runs: the last milestone's own checkout when it holds the candidate.
    The 1.x gate keeps its state there (the milestone's target and its merged tasks), so a fresh
    checkout would see no task merged. Otherwise a new checkout of the candidate with its target
    recorded and the plan's setup run."""
    own = env.ctx.repo / ".worktrees" / f"{slug}-{last}"
    git = env.shell.run
    if last and own.exists():
        head = git(["git", "-C", str(own), "rev-parse", "HEAD"], env.ctx.repo)
        tip = git(["git", "rev-parse", ref], env.ctx.repo)
        if head[0] == 0 and tip[0] == 0 and head[1].strip() == tip[1].strip():
            return own
    wt = ensure_worktree(env, slug, "release", ref)
    if last:
        env.legacy(_agent_call(call, "", {}, "", wt)).run("target", milestone=last, cwd=wt)
    return wt


def run_flow(call: StepCall, env: NativeEnv) -> Result:
    if env.subflow is None:
        return Result(log="no sub-flow runner")
    flow = str(call.inputs["flow"])
    plan = dict(env.plan)
    # the rules the `rules` step assigned reach the tasks every child run and review is handed
    plan["milestones"] = rules.merge(list(plan.get("milestones") or []), call.inputs.get("rules"))
    plan["off"] = sorted(env.ctx.off)  # the release PR names the stations switched off
    plan["ruleConflicts"] = list((call.inputs.get("rules") or {}).get("conflicts") or [])
    slug = str((plan.get("legacy") or {}).get("slug", "change"))
    ship = dict(plan.get("shipping") or {})
    approved = str((plan.get("legacy") or {}).get("approved") or "")
    milestones = list(plan.get("milestones") or [])
    if flow != "milestone":
        last = milestones[-1] if milestones else {}
        ref = (
            f"refs/factory/{slug}/integration"
            if ship.get("integration")
            else f"milestone/{slug}-{last.get('id')}"
        )
        wt = release_checkout(env, call, slug, str(last.get("id") or ""), ref)
        rec = env.subflow(flow, {**plan, "milestone": last}, "release", wt)
        status = {"done": "done", "park": "parked", "blocked": "blocked"}.get(rec.status, "blocked")
        return Result(output={"runs": {"release": rec.status}}, outcome=status, log=rec.reason,
                      items=child_items("release", rec))  # fmt: skip
    deps = deps_of(milestones, ordered=not plan.get("continueOnOpen"))
    finished: dict[str, str] = {}
    why: dict[str, str] = {}  # the stop reason of each milestone that did not finish
    running: dict[Any, str] = {}
    items: list[dict[str, Any]] = []
    pending = {m["id"]: m for m in milestones}
    with ThreadPoolExecutor(max(1, len(milestones))) as ex:
        while pending or running:
            for mid in [
                i for i in pending if deps[i] <= {k for k, v in finished.items() if v == "done"}
            ]:
                m = pending.pop(mid)
                wt = ensure_worktree(env, slug, mid, cut_ref(env, slug, ship, approved))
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
                items += child_items(mid, child)
                if child.status != "done" and child.reason:
                    why[mid] = child.reason
    done = [k for k, v in finished.items() if v == "done"]
    status = "done" if len(done) == len(milestones) else "partial" if done else "none"
    lines = [f"{m} {finished[m]}: {r}" for m, r in why.items()]
    return Result(output={"runs": finished}, outcome=status, log="\n".join([*lines, str(finished)]),
                  items=items)  # fmt: skip


def child_items(key: str, child: RunRecord) -> list[dict[str, Any]]:
    """A child run's open items, for the parent's record: the run's items are what the owner and
    the final report read, so an item a milestone or the release opened must not stay inside it."""
    return [
        {**{k: v for k, v in i.items() if k != "id"}, "step": f"{key}/{i['step']}"}
        for i in child.items
    ]


NATIVE: dict[str, Callable[[StepCall, NativeEnv], Result]] = {
    "build_tasks": build_tasks,
    "builder_fix": builder_fix,
    "architecture_fix": architecture_fix,
    "security_review": security_review,
    "run_flow": run_flow,
}
