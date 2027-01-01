"""The executor (D2): a program, not a model, picks the next step.

Per visit: resolve `with` -> prepare (may skip the agent) -> run -> check the output against the
step's JSON Schema (one correction request) -> eval -> outcome -> record -> route.

Rules the plan left open, decided here:

* A visit that ends on a skipUnless step is a skip: no visit is counted, the outcome is
  `skipped`, and the route is `next.skipped`, else the step's proceed outcome (StepDef.proceed,
  default its first declared outcome).
* `open-item` records an item and continues along the step's proceed route; `drop-task` records
  a dropped task and an item and continues the same way. Both work as a `next` target or as
  `onExhausted`. The validator requires the proceed route to exist.
* maxVisits is checked on entry, after skipUnless: a step at its limit is not run; the run goes
  to `onExhausted` instead. With `countVisits: rejected` only the visits whose outcome was not the
  step's proceed outcome count (a review that passed an earlier candidate spent nothing).
  An exhaustion that continues (open-item, drop-task) after a rejection says that the work after
  it was never reviewed; reaching such a step exhausted again is a cycle that blocks, unless it
  counts rejections (another capped station, a base merge, changed the candidate since), the
  candidate moved since, or a retry came between (`gave_up` holds the steps given up on).
* A fix round the owner answered for a step (`rounds`) runs when the run reaches the step: its fix
  step gets the finding, then the step gets one visit more, whatever its maxVisits says. What that
  visit still finds past the cap is an open item, asked again, never a second fix.
* A visit that routes to another step records what its output left open (its blocking findings
  and the fields its schema marks `openItem`) under that step, in the run record, so it survives
  a resume. A visit that ends `exhausted` (a fix step's spent budget) and routes on, not to a
  terminal exit, records exactly those as items, under the review visit that sent it there.
* A visit that ends `pending` with a live detached job is a poll: it is not counted as a visit
  (so a poll never spends a maxVisits budget) nor as a stall repeat, its span carries `poll`, and
  `walk` leaves it out.
* A parked run with no open question of its own reopens on `run(resume=True)`: a child milestone
  cannot ask, so the owner's retry on the parent is its answer. A fix step that parked exhausted
  hands back to the one step that sent the run to it, so the check runs again. A parked step
  whose last output carries `"reopenAt": "<step id>"` (a step of this flow) reopens there
  instead: release-pr sets it to `suites` when the gate receipt for the current code is missing.
* The loop guard blocks when the third visit in a row of the same step with the same input digest
  would start; a visit the engine was stopped in does not count. A pending detached job recorded
  for that step with a future deadline exempts it.
* A step or group the engine was stopped in `MAX_CUTS` times in a row, with the same input, does
  not start again, whatever its maxVisits says: it may be what stops the engine. A resume alone
  does not clear that, the owner's answer does (`cuts`), and so does a new engine.
* A step with no `run` (a stub) is dispatched through the script port, named after its definition.
* Synthetic outcome `invalid`: the output failed its schema again after the correction and the
  iterations ran out. Route it with `next.invalid`, or the run blocks.
* Stall (L5): a run is stalled when `stallVisits` (plan key, default 4) repeat visits (a step
  already visited since the last progress; the first visit of each station is forward movement
  and is not counted) change neither a candidate SHA (commits, or a `candidate`, `sha`, `head` or
  `commit` field of an output)
  nor any step's outcome while items stay open. It parks with the visits and the items as the
  reason, like any park, and is never `done`. A fix that changes nothing exhausts first (native
  fix step), which is a changed outcome; the stall rule catches what that rule cannot see: any
  loop of visits that repeats the same verdicts on the same commit.
* An outcome that is not declared by the step, or not routed, blocks the run.
* A `parallel` group step runs its members at the same time and is one visit of the group. Each
  member goes through the entry rules above and is recorded as a step of its own (outcome, items,
  one span), in listed order. A member's own route counts only when it is a terminal exit (park,
  blocked, the first one listed wins) or a continuing exit (open-item, drop-task); every other
  route is the group's `next.done`. The loop guard and the stall rule see the group, not its
  members. The members begun are the entries of `progress`: a crash resumes only those, with no
  second visit, and the apps the members started are stopped once the whole group has ended.
  A member that had reached its verdict before the crash (`finished`) does not run again while the
  candidate, its input and the engine are the same: the resume records that verdict. Only steps
  `ports.candidate` knows (the paid reviews of a release) take part.
  A run a member stopped there, on an outcome the flow routes on since an upgrade, goes on from
  the stored verdicts (`_judged`).
"""

from __future__ import annotations

import secrets
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import jsonschema

from factory_engine import retro, waits
from factory_engine.events import EventLog
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.ports import PendingJob, Ports, Result, StepCall
from factory_engine.record import RUNNING, RunRecord, engine_revision
from factory_engine.refs import evaluate, is_ref, parse_predicate, resolve
from factory_engine.schema import (
    BLOCKED,
    CONTINUING_EXITS,
    DONE,
    DROP_TASK,
    EXHAUSTED,
    INVALID,
    OPEN_ITEM,
    PARK,
    SKIPPED,
    TERMINAL_EXITS,
    Flow,
    FlowStep,
    StepDef,
    digest,
    flow_digest,
    stepdef_digest,
)
from factory_engine.stepkit.checks import ENVIRONMENT, cause, environment, park_reason
from factory_engine.stepkit.findings import open_items
from factory_engine.store import MemoryStore, Store, StoreError
from factory_engine.trackers import TrackerError

LISTEN_EVERY = 60.0  # seconds between two looks at the tracker for the owner's replies
STALL_VISITS = 4  # plan key `stallVisits` overrides
STALLED = "stalled:"  # a stall park's reason
MAX_CUTS = 3  # visits in a row the engine may be stopped in before the step is not started again
SAME_CAUSE = 3  # plan key `sameCauseStops` overrides
REPEATED = "repeated cause:"  # a same-failure park's reason
# steps whose failing output may say the machine broke (the rest quote code or the agent's words);
# the gate puts the failing suite's tail in its log, a verifier's checks speak in its eval's log
ENV_CHECKED = ("gate-suites", "gate-receipt", "verifier", "final-verify", "maintain-verify")
# the steps that put the owner's retry in the ledger
MARKS_RETRY = ("refresh-from-tip", "build-tasks", "builder-fix", "proof-fix")
LOGIN_CMD = "claude auth login"  # no expiry to read: said once a step failed
_GROUP_DEF = StepDef(name="parallel")  # a group's `done` is routed like a step with no outcomes


@dataclass
class _Close:
    """How a step ends without a visit (skipped, exhausted): what to write and its span."""

    mutate: Callable[[RunRecord], None]
    visit: int
    outcome: str


@dataclass
class _Visit:
    output: dict[str, Any] | None = None
    outcome: str | None = None
    log: str = ""
    why: str = ""  # the eval's log: code's verdict, the stop reason before the model's words
    commits: list[str] | None = None
    session: str | None = None
    pending: PendingJob | None = None
    items: list[dict[str, Any]] = field(default_factory=list)
    model: str | None = None
    tokens: int | None = None
    cost: float | None = None
    turns: int | None = None
    first_turn: int | None = None  # the first iteration's: later ones resume a session
    iterations: int = 0
    unavailable: str = ""
    refused: bool = False  # the eval asked for another try and none was left

    def absorb(self, res: Result) -> None:
        self.log = res.log
        self.unavailable = res.unavailable
        self.commits = res.commits or self.commits
        self.session = res.session or self.session
        self.pending = res.pending
        self.items += res.items
        self.model = res.model or self.model
        if res.tokens is not None:
            self.tokens = (self.tokens or 0) + res.tokens
        if res.cost is not None:
            self.cost = (self.cost or 0.0) + res.cost
        if res.turns is not None:
            self.turns = (self.turns or 0) + res.turns
        self.first_turn = self.first_turn or res.first_turn


class Executor:
    def __init__(
        self,
        flow: Flow,
        defs: dict[str, StepDef],
        store: Store,
        ports: Ports,
        events: EventLog | None = None,
        *,
        run_id: str = "run",
        clock: Callable[[], float] = time.time,
        after_run: Callable[[RunRecord], RunRecord] | None = None,
        listen: Callable[[], bool] | None = None,
    ) -> None:
        self.flow = flow
        self.steps = flow.by_id()
        self.defs = defs
        self.store = store
        self.ports = ports
        self.events = events or EventLog()
        self.run_id = run_id
        self.clock = clock
        self.after_run = after_run  # D9: ask the owner on the issue when the run stops
        self.listen = listen  # hears the owner's replies; True when an answer changed the record
        self._heard = float("-inf")  # when it last listened (the clock above)
        self._saving = threading.Lock()  # a group's members save their progress from threads
        self.free_bytes: Callable[[Path], int] | None = None  # free disk; None: the real one

    # ---- lifecycle ----

    def start(
        self, plan: dict[str, Any] | None = None, issue: dict[str, Any] | None = None
    ) -> RunRecord:
        """Create the run record and freeze the flow and step digests (GO, A1-8)."""
        frozen = {
            "flow": flow_digest(self.flow),
            "steps": {n: stepdef_digest(self.defs[n]) for n in self._used_defs()},
        }
        rec = RunRecord(
            run_id=self.run_id,
            flow=Path(self.flow.source).stem,
            current=self.flow.entry,
            started=self.clock(),
            frozen=frozen,
            plan=plan or {},
            issue=issue or {},
        )
        return self.store.init(rec)

    def run(self, *, resume: bool = False) -> RunRecord:
        """`_run`, and again while `after_run` leaves the run going: a question the engine
        decided by default sent it on (one default per stop, so this ends)."""
        rec = self._run(resume)
        while self.after_run and rec.status == RUNNING:
            rec = self._run(True)
        return rec

    def _run(self, resume: bool) -> RunRecord:
        """Run to a terminal state (done, blocked or park) and return the record.

        With `resume`, a blocked run is reopened and the current step's eval runs first: if it
        yields a routable outcome the run moves on without a new agent call. `after_run` sees the
        record the run ends with (it posts the owner's questions).
        """
        try:
            rec = self._loop(resume)
        except BaseException as exc:  # the run did not reach a state: say how it ended, re-raise
            how = "interrupted" if isinstance(exc, KeyboardInterrupt) else "crashed"
            self.events.mark(
                "run.end", run=self.run_id, at=self.clock(), outcome=how, engine=engine_revision()
            )
            raise
        finally:
            self._withdraw()
        end = {DONE: DONE, BLOCKED: BLOCKED, PARK: BLOCKED}.get(rec.status, rec.status)
        self.events.mark(
            "run.end", run=self.run_id, at=self.clock(), outcome=end, engine=engine_revision()
        )
        rec = self.store.update(lambda r: setattr(r, "retro", retro.build(r, self.clock())))
        return self.after_run(rec) if self.after_run else rec

    def _withdraw(self) -> None:
        if (repo := getattr(self.store, "repo", None)) is not None:
            from factory_engine import end  # late: end imports the steps, which import this

            try:
                end.withdraw(repo, self.run_id)
            except Exception as e:  # how the run ended is still marked, and its questions asked
                print(f"WARNING: {self.run_id}: a request to auto-merge may still be on, look on "
                      f"GitHub: {e}", file=sys.stderr)  # fmt: skip

    def _loop(self, resume: bool) -> RunRecord:
        rec = self.store.load()
        if rec is None:
            raise StoreError("no run record: call start() first")
        if rec.status == DONE or (rec.status in (BLOCKED, PARK) and not resume):
            return rec
        if rec.status == PARK and waits.holds(rec):
            return rec  # it waits on its own question
        was = rec
        if rec.status in (BLOCKED, PARK):
            rec = self.store.update(self._reopen)
        elif rec.reopened:  # the owner's retry already set the run going
            rec = self.store.update(self._retried)
        rec = self._refreeze_shipped(rec)
        if why := self._frozen_changed(rec):
            return self._block(why)
        check_resume = resume
        while rec.status == "running":
            if (rec := self._listen(rec)).status != "running":
                break  # the owner's answer parked or blocked it
            if (rec := self._disk(rec)).status != "running":
                break  # no step starts on a full disk: nothing is charged
            step = self.steps.get(rec.current or "")
            if step is None:
                return self._block(f"current step `{rec.current}` is not in the flow")
            if step.parallel is not None:
                judged, check_resume = check_resume and self._judged(was, rec, step), False
                rec = self._leave_group(step) if judged else self._enter_group(rec, step)
                continue
            sd = self.defs[step.uses]
            # a visit the engine was stopped in has no answer: what is stored is the one before it
            ended = rec.visits.get(step.id, 0) > 0 and rec.inflight != step.id
            if check_resume and ended and sd.eval:
                check_resume = False
                if (routed := self._resume_eval(rec, step, sd)) is not None:
                    rec = routed
                    continue
            check_resume = False
            rec = self._enter(rec, step, sd)
        return rec

    def _listen(self, rec: RunRecord) -> RunRecord:
        """At a step boundary, at most once a minute: read the owner's replies on the tracker.
        A tracker that fails never fails the run."""
        if self.listen is None or (now := self.clock()) - self._heard < LISTEN_EVERY:
            return rec
        self._heard = now
        try:
            return (self.store.load() or rec) if self.listen() else rec
        except TrackerError:
            return rec

    def _disk(self, rec: RunRecord) -> RunRecord:
        """At a step boundary: park once when the repo's volume is below the readiness floor
        (`minFreeGiB`), so a full disk is never read as a failing test. Stores with no repo (the
        in-memory one) have no volume to look at."""
        repo = getattr(self.store, "repo", None)
        if repo is None:
            return rec
        from factory_engine import ready  # late: ready imports the steps, which import this

        free = self.free_bytes or ready._free
        if not ready.disk_problem(repo, free):
            return rec
        why = f"{ENVIRONMENT} low disk ({free(repo) / ready.GIB:.1f} GiB free)"
        return self.store.update(lambda r: self._stop_environment(r, why, rec.current))

    @staticmethod
    def _stop_environment(r: RunRecord, why: str, sid: str | None) -> None:
        r.status, r.reason, r.current = PARK, why, sid

    # ---- one step ----

    def _enter(self, rec: RunRecord, step: FlowStep, sd: StepDef) -> RunRecord:
        sid, now = step.id, self.clock()
        inputs = self._inputs(step, rec)
        # a crash left this visit open after an agent call: continue it (B2)
        resuming = rec.inflight == sid and sid in rec.progress
        # stopped before that: the visit starts again, also when it was the last one allowed
        restarting = not resuming and rec.inflight == sid and rec.visits.get(sid, 0) > 0

        gate = self._gate(rec, step, sd, resuming or restarting)
        if isinstance(gate, str):
            return self._block(gate)
        if gate:
            return self._finish(gate.mutate, step, gate.visit, now, gate.outcome)

        dg = digest([sid, inputs])
        live = bool(rec.pending and rec.pending["step"] == sid and rec.pending["deadline"] > now)
        cut = self._cut(rec, step, inputs)
        if cut["n"] >= MAX_CUTS:
            return self._block_cut(sid, cut)
        # a visit the engine was stopped in never ended: it is no repeat
        again = restarting and rec.recent[-1:] == [[sid, dg]]
        recent = rec.recent[:-1] if again else rec.recent
        if not resuming and not live and recent[-2:] == [[sid, dg]] * 2:
            return self._finish(
                lambda r: self._go(
                    r,
                    step,
                    sd,
                    BLOCKED,
                    f"loop guard: `{sid}` would run a third time in a row with the same input",
                ),
                step,
                rec.visits.get(sid, 0),
                now,
                "loop-guard",
            )

        def begin(r: RunRecord) -> None:
            first = (r.cuts.get(sid) or {}).get("from") if resuming or restarting else None
            r.cuts[sid] = cut | {"from": first or r.visits.get(sid, 0) + (not resuming)}
            if resuming:
                return
            r.visits[sid] = r.visits.get(sid, 0) + 1
            if restarting:
                r.restarts[sid] = r.restarts.get(sid, 0) + 1
            r.inflight = sid
            r.progress.pop(sid, None)
            r.sessions.pop(sid, None)
            r.recent = [] if live else (recent + [[sid, dg]])[-2:]

        rec = self.store.update(begin)
        visit = rec.visits[sid]
        resume_at = (rec.sessions.get(sid), rec.progress.get(sid, 0)) if resuming else (None, 0)
        self.events.mark("span.open", run=self.run_id, step=sid, visit=visit, at=now)
        since = rec.cuts[sid]["from"] if resuming or restarting else 0
        v = self._visit(step, sd, inputs, visit, resume_at, since=since)
        return self._finish_visit(step, sd, v, visit, now)

    def _cut(self, rec: RunRecord, step: FlowStep, inputs: dict[str, Any]) -> dict[str, Any]:
        """How often in a row the engine was stopped inside this step with this input. A step that
        drives child runs starts over when one of them got further since."""
        engine, was = engine_revision(), rec.cuts.get(step.id) or {}
        if was.get("engine") != engine:
            was = {}
        if was.get("n", 0) >= MAX_CUTS:  # blocked: a resume may bring another log, not an answer
            return was
        moved, repo = 0, getattr(self.store, "repo", None)
        if step.uses == "run-flow" and repo is not None and was:
            from factory_engine.runs import list_runs  # late: runs imports the store's users

            moved = sum(sum(r.budgets.values()) for i, r in list_runs(repo)
                        if i.startswith(f"{self.run_id}/"))  # fmt: skip
        said = {k: v for k, v in inputs.items() if k != "retry"}  # a resume's own mark
        key = digest([step.id, said, moved])
        n = int(was["n"]) if was.get("key") == key else 0
        return {"engine": engine, "key": key, "n": n + (rec.inflight == step.id)}

    def _block_cut(self, sid: str, cut: dict[str, Any]) -> RunRecord:
        def m(r: RunRecord) -> None:
            r.cuts[sid], r.inflight = cut, None
            if sid in r.data:  # what is stored is older than the visit that was cut off
                r.data[sid]["unavailable"] = "due"
            r.progress.pop(sid, None)
            r.status, r.current = BLOCKED, sid
            r.reason = (
                f"the engine stopped inside `{sid}` {cut['n']} times in a row with the same "
                "input: it is not started again until you answer"
            )

        return self.store.update(m)

    def _gate(
        self, rec: RunRecord, step: FlowStep, sd: StepDef, resuming: bool, group: str | None = None
    ) -> _Close | str | None:
        """The entry rules of a step: skipUnless, then maxVisits. A `_Close` ends the step
        without a visit; a string is a reason that blocks the run; None lets the step run."""
        sid = step.id
        if step.skip_unless is not None and not evaluate(parse_predicate(step.skip_unless), rec):
            target = step.next.get(SKIPPED) or step.next.get(sd.proceed_outcome or "")

            def skip(r: RunRecord) -> None:
                r.outcomes[sid] = SKIPPED
                # a step that decided which stations run (risk-tier) says why this one did not
                why = next(
                    (o["skips"][sid] for d in r.data.values()
                     if isinstance(o := d.get("output"), dict) and sid in (o.get("skips") or {})),
                    "",
                )  # fmt: skip
                if why and sid not in r.data:
                    r.data[sid] = {"log": why, "output": None, "commits": []}
                msg = f"`{sid}` skipped" + (f": {why}" if why else "")
                self._go(r, step, sd, target, msg, group)

            return _Close(skip, rec.visits.get(sid, 0), SKIPPED)

        rnd = rec.rounds.get(sid) or {}
        fix = next((t for t in step.next.values()
                    if t in self.steps and self.steps[t].uses == "builder-fix"), None)  # fmt: skip
        if rnd.get("log") and fix and not resuming:
            visit = rec.visits.get(sid, 0)
            return _Close(lambda r: self._start_round(r, sid, fix), visit, "fix-round")

        limit = step.max_visits
        if isinstance(limit, str):
            limit = resolve(limit, rec)
            if isinstance(limit, bool) or not isinstance(limit, int):
                return f"`{step.max_visits}` is not set to an integer in the plan"
        used = rec.rejections.get(sid, 0) if step.count_visits else rec.spent(sid)
        if not resuming and limit is not None and used >= limit and not rnd.get("due"):
            # its last log says what it kept running into (a PR and its conflicting files)
            why = f"`{sid}` used its {limit} visit(s)" + headline(
                (rec.data.get(sid) or {}).get("log")
            )
            last = rec.outcomes.get(sid)
            unreviewed = last not in (None, SKIPPED, sd.proceed_outcome)
            if step.on_exhausted in CONTINUING_EXITS and unreviewed:
                why += f"; what changed after its last `{last}` was never reviewed"
            # the run came back round by itself to a step it already gave up on, and nothing
            # changed (an owner's retry starts over, `_reopen`). A rejection-counted review is back
            # because another capped station changed the candidate (a base merge): no cycle.
            if (
                step.on_exhausted in CONTINUING_EXITS
                and not step.count_visits
                and rec.gave_up.get(sid) == digest(_candidates(rec))
            ):
                why, target = (
                    f"`{sid}` is exhausted again after its item: the run is cycling",
                    BLOCKED,
                )
            else:
                target = step.on_exhausted

            def exhaust(r: RunRecord) -> None:
                if target in CONTINUING_EXITS:  # the last review's blocking findings stay visible
                    r.gave_up[sid] = digest(_candidates(r))
                    for it in open_items((r.data.get(sid) or {}).get("output"), sd.output):
                        add_item(r, {"step": sid, **it})
                self._carry(r, sid, sd, EXHAUSTED, target, onward=False)
                self._go(r, step, sd, target, why, group)

            return _Close(exhaust, rec.visits.get(sid, 0), "exhausted")
        return None

    def _start_round(self, r: RunRecord, sid: str, fix: str) -> None:
        """Send the owner's fix round for `sid` to its fix step, with the finding as its log."""
        rnd = r.rounds[sid]
        # the stored verdict is from before the round: a stop inside the check never reuses it
        r.data.setdefault(sid, {}).update(log=rnd["log"], unavailable="reopened")
        rnd.update(log="", due=True)
        why = f"`{sid}`: fix round {len(rnd['asked'])} you asked for landed no fix"
        r.sent[fix] = {"step": sid, "visit": r.visits.get(sid, 0), "items": [{"reason": why}]}
        r.data.setdefault(fix, {})["unavailable"] = "reopened"  # its old verdict is no reuse
        r.current = fix
        r.retrying = secrets.token_hex(4)  # the round gets a fresh attempt budget

    def _finish_visit(
        self,
        step: FlowStep,
        sd: StepDef,
        v: _Visit,
        visit: int,
        now: float,
        group: str | None = None,
        end: float | None = None,
    ) -> RunRecord:
        """Record what a visit returned (outcome, items, data, route) and write its span. In a
        group the route is the group's, and the group closes the visit and checks for a stall."""
        sid, outcome, target, why = step.id, v.outcome, None, ""
        if group is None and (env := self._environment(step, sd, v, outcome)):
            return self._park_environment(step, v, visit, now, env)
        if v.unavailable:
            why = f"`{sid}`: the agent is unavailable ({v.unavailable}); resume the run then"
        elif outcome is None:
            why = f"`{sid}` produced no outcome"
        elif outcome not in step.next:
            why = f"outcome `{outcome}` of `{sid}` has no route"
        elif sd.outcomes and outcome not in sd.outcomes and outcome != INVALID:
            why = f"outcome `{outcome}` is not declared by `{sd.name}`"
        else:
            target = step.next[outcome]

        def record(r: RunRecord) -> None:
            nonlocal target
            said = headline(v.why) or headline(v.log)
            r.cuts.pop(sid, None)
            if step.uses in MARKS_RETRY:  # this visit wrote it down
                r.retrying = ""
            rnd = r.rounds.get(sid) or {}
            cap = step.max_visits
            cap = resolve(cap, r) if isinstance(cap, str) else cap
            going_on = target in CONTINUING_EXITS or (  # under its cap the normal fixes go on
                target in self.steps and cap is not None and visit > cap
            )
            owed = rnd.get("due") and rnd.get("asked")
            if outcome is not None and not v.unavailable:
                rnd.pop("due", None)  # a visit that never completed leaves the check owed
            if owed and outcome != sd.proceed_outcome and going_on:
                target = OPEN_ITEM  # the owner's one round is spent: what is left is asked again
                said = f" after fix round {len(rnd['asked'])} you asked for{said}"
                for it in open_items(v.output, sd.output):
                    add_item(r, {"step": sid, **it})
            if outcome is not None:
                r.outcomes[sid] = outcome
            for it in v.items:  # a resumed sub-flow reports its items again: kept once
                add_item(r, {"step": sid, **{k: x for k, x in it.items() if k != "id"}})
            if step.count_visits and outcome not in (None, SKIPPED, sd.proceed_outcome):
                r.rejections[sid] = r.rejections.get(sid, 0) + 1
            r.data[sid] = {
                "log": v.log,
                "output": v.output,
                "commits": v.commits or [],
                "turns": v.turns,
            }
            if v.unavailable:  # a resume re-runs the agent instead of judging this empty output
                r.data[sid]["unavailable"] = v.unavailable
            self._carry(r, sid, sd, outcome, target, onward=group is None)
            if v.session:
                r.sessions[sid] = v.session
            r.budgets[sid] = r.budgets.get(sid, 0) + v.iterations
            if v.pending:
                until, was = v.pending.deadline, r.pending or {}
                if outcome == "waiting" and (was.get("step"), was.get("job")) == (
                    sid, v.pending.id
                ):  # fmt: skip
                    until = was["deadline"]  # the wait ends when its first look said, not later
                r.pending = {"step": sid, "job": v.pending.id, "deadline": until}
                if outcome in ("pending", "waiting"):  # a poll is no new visit of the step
                    r.visits[sid] = max(0, r.visits.get(sid, 1) - 1)
            elif r.pending and r.pending["step"] == sid:
                r.pending = None
            r.progress.pop(sid, None)
            r.finished.pop(sid, None)
            self._go(r, step, sd, target or BLOCKED, why or f"`{sid}` -> {outcome}{said}", group)
            if group is None:
                r.inflight = None
                # a poll is the same visit; a step that waits for a job (the PR's CI) is not stuck
                if not (outcome in ("pending", "waiting") and v.pending):
                    # a look that found nothing says nothing: it is no repeat either
                    if (step.uses, outcome) != ("project-checks", "clear"):
                        self._stall(r, sid)
                    self._repeat(r, sid, outcome, sd, v.log)

        return self._finish(
            record, step, visit, now, outcome, end=end, model=v.model, tokens=v.tokens,
            cost=v.cost, turns=v.turns, firstTurn=v.first_turn,
            poll=True if outcome == "pending" and v.pending else None,
        )  # fmt: skip

    @staticmethod
    def _environment(step: FlowStep, sd: StepDef, v: _Visit, outcome: str | None) -> str:
        """The park reason when this visit failed because of the machine, else "": the agent's
        login expired, or a gate or verify failure carries an environment signature (the list in
        `checks.ENV_SIGNATURES`). Such a visit dispatches no builder and is charged nothing."""
        if v.unavailable:
            if "not logged in" in v.unavailable.lower():
                return (
                    park_reason("agent login", LOGIN_CMD)
                    + f" (`{step.id}`: the agent is unavailable ({v.unavailable}))"
                )
            return ""
        if step.uses not in ENV_CHECKED or outcome in (None, SKIPPED, sd.proceed_outcome):
            return ""
        if outcome in ("pending", "waiting", "environment"):
            return ""
        hit = environment(v.log if step.uses.startswith("gate-") else v.why)
        return park_reason(*hit) if hit else ""

    def _park_environment(
        self, step: FlowStep, v: _Visit, visit: int, now: float, why: str
    ) -> RunRecord:
        """Park at this step, nothing charged: the visit does not count, no fix step runs, and
        the stored output is marked so a resume runs the step again instead of judging it."""
        sid = step.id

        def record(r: RunRecord) -> None:
            r.data[sid] = {"log": v.log, "output": v.output, "commits": v.commits or [],
                           "turns": v.turns, "unavailable": "environment"}  # fmt: skip
            r.visits[sid] = max(0, r.visits.get(sid, 1) - 1)
            if step.uses in MARKS_RETRY:  # this visit wrote it down
                r.retrying = ""
            r.cuts.pop(sid, None)
            r.progress.pop(sid, None)
            if r.pending and r.pending["step"] == sid:
                r.pending = None
            r.inflight = None
            self._stop_environment(r, why, sid)

        return self._finish(record, step, visit, now, "environment")

    def _enter_group(self, rec: RunRecord, g: FlowStep) -> RunRecord:
        """Run the members of a `parallel` group at the same time, see the module docstring."""
        gid, now = g.id, self.clock()
        members = [self.steps[m] for m in g.parallel or []]
        resuming = rec.inflight == gid  # a crash: only the members begun and not recorded run
        if resuming:
            run = [m for m in members if m.id in rec.progress]
        else:
            run = []
            for m in members:
                gate = self._gate(rec, m, self.defs[m.uses], False, gid)
                if isinstance(gate, str):
                    return self._block(gate)
                if gate:
                    rec = self._finish(gate.mutate, m, gate.visit, now, gate.outcome)
                else:
                    run.append(m)
        if run:
            inputs = {m.id: self._inputs(m, rec) for m in run}
            dg = digest([gid, inputs])
            cut = self._cut(rec, g, inputs)
            if cut["n"] >= MAX_CUTS:
                return self._block_cut(gid, cut)
            if not resuming and rec.recent[-2:] == [[gid, dg]] * 2:
                return self._finish(
                    lambda r: self._go(
                        r, g, _GROUP_DEF, BLOCKED,
                        f"loop guard: `{gid}` would run a third time in a row with the same input",
                    ),
                    g, rec.visits.get(gid, 0), now, "loop-guard",
                )  # fmt: skip

            def begin(r: RunRecord) -> None:
                r.cuts[gid] = cut
                if resuming:
                    return
                r.inflight, r.finished = gid, {}
                r.recent = (r.recent + [[gid, dg]])[-2:]
                for m in run:  # `progress` holds the members begun and not yet recorded
                    r.visits[m.id] = r.visits.get(m.id, 0) + 1
                    r.progress[m.id] = 0
                    r.sessions.pop(m.id, None)

            rec = self.store.update(begin)
            at = {m.id: (rec.visits[m.id], rec.sessions.get(m.id), rec.progress[m.id]) for m in run}
            for m in run:
                self.events.mark("span.open", run=self.run_id, step=m.id, visit=at[m.id][0], at=now)

            sees = self.ports.candidate or (lambda uses: "")
            engine = engine_revision()

            def work(m: FlowStep) -> tuple[_Visit, float]:
                visit, session, done = at[m.id]
                seen = sees(m.uses)
                key = digest([seen, engine, visit, inputs[m.id]])
                had = rec.finished.get(m.id) or {}
                if resuming and seen and had.get("key") == key:
                    return _Visit(**had["visit"]), now
                # a verdict on something else is no try at this: the review starts afresh
                resume_at = (session, done) if resuming and not had else (None, 0)
                sd = self.defs[m.uses]
                since = visit if resuming else 0
                v = self._visit(m, sd, inputs[m.id], visit, resume_at, cleanup=False, since=since)
                if self._verdict(m, sd, v) and seen and sees(m.uses) == seen:
                    kept = {"key": key, "visit": asdict(v)}
                    with self._saving:
                        self.store.update(lambda r: r.finished.update({m.id: kept}))
                return v, self.clock()

            try:
                with ThreadPoolExecutor(len(run)) as pool:
                    results = [f.result() for f in [pool.submit(work, m) for m in run]]
            finally:  # one member's app ends only when the group has: they share its state file
                if self.ports.cleanup:
                    for m in run:
                        self.ports.cleanup(inputs[m.id])
            for m, (v, ended) in zip(run, results, strict=True):
                rec = self._finish_visit(m, self.defs[m.uses], v, at[m.id][0], now, gid, ended)

        def close(r: RunRecord) -> None:
            r.cuts.pop(gid, None)
            r.inflight = None
            r.data.get(gid, {}).pop("unavailable", None)  # a retry's mark: the members ran since
            if r.status == "running":
                self._go(r, g, _GROUP_DEF, g.next["done"], f"`{gid}` -> done")
            self._stall(r, gid)

        return self.store.update(close)

    def _verdict(self, m: FlowStep, sd: StepDef, v: _Visit) -> bool:
        """Member `m` finished with a verdict that goes on: not one an absent agent, a waiting job,
        a broken machine or a report the eval refused left, those run again."""
        going_on = m.next.get(v.outcome or "") in self.steps
        return going_on and not (
            v.unavailable or v.pending or v.refused or self._environment(m, sd, v, v.outcome)
        )

    def _judged(self, was: RunRecord, rec: RunRecord, g: FlowStep) -> bool:
        """A run a member stopped inside group `g`, on an outcome this flow now routes on (an
        engine upgrade): every member's verdict is stored, so the resume goes on with them and
        pays for none again. The stop reason names that member; any other stop at the group (a
        full disk, a block, an interruption on the way back to it) came before its members ran,
        so what is stored is older."""
        ids = g.parallel or []
        named = any(was.reason.startswith(f"`{m}` -> {was.outcomes.get(m)}") for m in ids)
        stopped = was.status in (BLOCKED, PARK) and was.current == g.id
        if not stopped or not named or was.inflight:  # inflight: a member never ended
            return False
        if any((rec.data.get(i) or {}).get("unavailable") for i in (g.id, *ids)):
            return False
        ends = [(self.steps[m].next, rec.outcomes.get(m)) for m in ids]
        return all(o == SKIPPED or nxt.get(o or "") in self.steps for nxt, o in ends)

    def _leave_group(self, g: FlowStep) -> RunRecord:
        why = f"`{g.id}` -> done (resumed)"
        return self.store.update(lambda r: self._go(r, g, _GROUP_DEF, g.next["done"], why))

    def _finish(
        self,
        mutate: Callable[[RunRecord], None],
        step: FlowStep,
        visit: int,
        start: float,
        outcome: str | None,
        end: float | None = None,
        **extra: Any,
    ) -> RunRecord:
        rec = self.store.update(mutate)
        end = self.clock() if end is None else end
        self.events.span(step=step.id, visit=visit, start=start, end=end, outcome=outcome, **extra)
        return rec

    def _visit(
        self,
        step: FlowStep,
        sd: StepDef,
        inputs: dict[str, Any],
        visit: int,
        resume_at: tuple[str | None, int] = (None, 0),
        cleanup: bool = True,
        since: int = 0,
    ) -> _Visit:
        try:
            return self._visit_calls(step, sd, inputs, visit, resume_at, since)
        finally:  # the app a checker was given dies with the visit, whatever the agent did
            if cleanup and self.ports.cleanup:
                self.ports.cleanup(inputs)

    def _visit_calls(
        self,
        step: FlowStep,
        sd: StepDef,
        inputs: dict[str, Any],
        visit: int,
        resume_at: tuple[str | None, int] = (None, 0),
        since: int = 0,
    ) -> _Visit:
        kind, name = (sd.run.kind, sd.run.target) if sd.run else ("script", sd.name)
        port = {
            "prompt": self.ports.agent,
            "script": self.ports.script,
            "shell": self.ports.shell,
            "native": self.ports.native or self.ports.script,
        }[kind]
        max_iterations = step.max_iterations or sd.max_iterations
        v = _Visit()

        def call(phase: str, nm: str, it: int, **kw: Any) -> StepCall:
            kw.setdefault("schema", sd.output if phase == "run" else None)
            return StepCall(
                step.id, phase, nm, visit, it, inputs, role=step.agent, since=since, **kw
            )

        skip_run = False
        if sd.prepare:
            prep = self.ports.script.run(call("prepare", sd.prepare, 0))
            if prep.output and prep.output.get("skip"):
                skip_run, v.output, v.outcome = True, prep.output.get("output") or {}, prep.outcome
                v.log = prep.log
            elif prep.output and isinstance(prep.output.get("inputs"), dict):
                inputs = {
                    **inputs,
                    **prep.output["inputs"],
                }  # what prepare derived, for run and eval

        session, iteration = resume_at
        # stopped between an answer and its judging: the answer is judged, not asked for again
        recall = getattr(port, "recall", None) if iteration and kind == "prompt" else None
        answered = recall(call("run", name, iteration)) if recall else None
        if answered and _schema_error(sd.output, answered.output):
            answered = None
        # a native step does that iteration again, and finds the answers of its agents
        iteration -= bool(answered) or bool(iteration and kind == "native")
        feedback: str | None = None

        def saved(it: int) -> None:  # after every agent call: a crash resumes inside the visit
            def m(r: RunRecord) -> None:
                r.progress[step.id] = it
                if session:
                    r.sessions[step.id] = session

            with self._saving:
                self.store.update(m)

        while True:
            iteration += 1
            if not skip_run:
                ask = call("run", name, iteration, session=session, feedback=feedback)
                res, answered = answered or port.run(ask), None
                v.absorb(res)
                session = res.session or session
                if res.unavailable:  # no correction or retry reaches an agent that cannot run
                    v.outcome = None
                    break
                err = _schema_error(sd.output, res.output)
                if err:  # one correction request, in the same session
                    res = port.run(call("run", name, iteration, session=session, correction=err))
                    v.absorb(res)
                    session = res.session or session
                    err = _schema_error(sd.output, res.output)
                v.output, v.outcome = res.output, res.outcome
                saved(iteration)
                if err:  # still wrong: this iteration failed
                    v.outcome, feedback = INVALID, err
                    if iteration < max_iterations:
                        continue
                    break
            if sd.eval:
                ev = self.ports.script.run(call("eval", sd.eval, iteration, output=v.output))
                v.outcome = ev.outcome
                v.log = "\n".join(x for x in (v.log, ev.log) if x)
                v.why = ev.log
                if ev.output is not None:  # an eval may merge carried rows into the output
                    v.output = ev.output
                if ev.retry and not skip_run and iteration < max_iterations:
                    feedback = ev.log
                    continue
                v.refused = ev.retry
                v.items += ev.items  # a retry that cannot repeat (the last iteration) keeps them
            break
        v.iterations = iteration
        v.session = session
        return v

    def _resume_eval(self, rec: RunRecord, step: FlowStep, sd: StepDef) -> RunRecord | None:
        if step.uses == "refresh-from-tip":  # its stored `clean` is no merge of the tip as it is
            return None
        sid, start = step.id, self.clock()
        out = rec.data.get(sid, {}).get("output")
        visit = rec.visits[sid]
        if rec.data.get(sid, {}).get(
            "unavailable"
        ):  # the visit never completed: run the agent again
            return None
        call = StepCall(sid, "eval", sd.eval or "", visit, 0, self._inputs(step, rec),
                        role=step.agent, output=out)  # fmt: skip
        ev = self.ports.script.run(call)
        o = ev.outcome
        if ev.retry or o is None or o not in step.next or (sd.outcomes and o not in sd.outcomes):
            return None
        if step.next[o] in (BLOCKED, PARK):  # replaying a stop would repeat it: run the step again
            return None

        def route(r: RunRecord) -> None:
            r.outcomes[sid] = o
            if ev.output is not None and sid in r.data:
                r.data[sid]["output"] = ev.output
            r.inflight = None
            self._carry(r, sid, sd, o, step.next[o])
            self._go(r, step, sd, step.next[o], f"`{sid}` -> {o} (resumed){headline(ev.log)}")

        return self._finish(route, step, visit, start, o, note="resumed")

    # ---- routing and state ----

    def _go(
        self,
        r: RunRecord,
        step: FlowStep,
        sd: StepDef,
        target: str | None,
        reason: str,
        group: str | None = None,
    ) -> None:
        """Move the record to `target`. Runs inside a store mutation, so it only touches `r`.
        A member of group `group` moves the run only to stop it (the first stop wins, and the run
        resumes at the group) or to record an item; where it goes next is the group's route."""
        home = group or step.id
        if group and (r.status != "running" or target in self.steps or target == DONE):
            return
        if target is None:
            r.status, r.reason, r.current = BLOCKED, f"{reason}: no route", home
        elif target in self.steps:
            r.current = target
            if target in r.data:  # it is due again: a stop before its next visit ends (a kill, a
                r.data[target]["unavailable"] = "due"  # full disk) never reuses the last answer
        elif target == DONE:
            r.status, r.reason, r.current = DONE, reason, None
        elif target in (BLOCKED, PARK):
            r.status, r.reason, r.current = target, reason, home
        elif target in CONTINUING_EXITS:
            add_item(r, {"step": step.id, "reason": reason})
            if target == DROP_TASK:
                r.dropped.append({"step": step.id, "visit": r.visits.get(step.id, 0),
                                  "reason": reason})  # fmt: skip
            cont = step.next.get(sd.proceed_outcome or "")
            if cont is None or cont in CONTINUING_EXITS:
                r.status, r.reason, r.current = BLOCKED, f"{reason}: no way to continue", home
            else:
                self._go(r, step, sd, cont, reason, group)
        else:
            r.status, r.reason, r.current = BLOCKED, f"unknown target `{target}`", home

    def _carry(
        self,
        r: RunRecord,
        sid: str,
        sd: StepDef,
        outcome: str | None,
        target: str | None,
        onward: bool = True,
    ) -> None:
        """Visit `sid` ended: an exhausted fix that routes on keeps, as items, what the visit
        that sent it here left open, once per finding; then what this visit leaves open goes
        with it to the step it routes to."""
        came = r.sent.pop(sid, None)
        if came and outcome == EXHAUSTED and target not in (None, *TERMINAL_EXITS):
            for it in came["items"]:  # a fix gave up and the run moves on: they stay open
                add_item(r, {"step": came["step"], **it})
        if onward and target in self.steps:
            items = open_items((r.data.get(sid) or {}).get("output"), sd.output)
            if items:
                r.sent[target] = {"step": sid, "visit": r.visits.get(sid, 0), "items": items}
            else:
                r.sent.pop(target, None)

    def _senders(self, r: RunRecord) -> list[str]:
        """The visited steps that route to the current one (a fix step's way back is its sender)."""
        cur = r.current or ""
        return [
            s.id for s in self.steps.values()
            if s.id != cur and cur in (s.next or {}).values() and r.visits.get(s.id, 0)
        ]  # fmt: skip

    def _hint(self, r: RunRecord, senders: list[str]) -> str | None:
        """The `reopenAt` of the current step's output, else of its one sender's: where a retry
        starts. Only a step of this flow counts."""
        for sid in (r.current or "", *(senders if len(senders) == 1 else ())):
            out = (r.data.get(sid) or {}).get("output")  # its own output, else its sender's
            hint = out.get("reopenAt") if isinstance(out, dict) else None
            if hint is None and isinstance(out, dict) and out.get("status") == "refused":
                # a refusal an older engine stored without one: derived from what it lacks
                from factory_engine.stepkit.receipts import reopen_at

                hint = reopen_at([str(m) for m in out.get("missing") or []])
            if hint in self.steps:
                return str(hint)
        return None

    def _reopen(self, r: RunRecord) -> None:
        """The owner's retry: a fix step that spent its budget gives way to the one step that
        sent the run to it, so that check runs again (the owner may have fixed the cause)."""
        self._wait_again(r)
        cur = r.current or ""
        senders = self._senders(r)
        back = r.outcomes.get(cur) == EXHAUSTED and len(senders) == 1
        hint = self._hint(r, senders)
        hint = self._unbuilt(r) or hint  # tasks still open: the retry rebuilds them first
        if hint in self.steps:  # the output names where the retry starts; that step runs again
            _reopen_at(r, hint)
            r.data.setdefault(hint, {})["unavailable"] = "reopened"  # no reuse
        else:
            _reopen_at(r, senders[0] if back else None)
            if back:  # its stored verdict predates the owner's fix: the check runs again
                r.data.setdefault(senders[0], {})["unavailable"] = "reopened"
        r.recent = []  # the owner's retry is a new decision, as in questions.apply_answers
        # so is its stall window: repeats before the retry do not count
        r.stall, r.cause, r.gave_up = {}, {}, {}
        r.retrying = secrets.token_hex(4)  # the next build, refresh or fix step records the retry
        if (target := self._refresh_first(r, None)) is not None:  # a fix on the base reaches it
            r.current = target

    def _refresh_first(self, r: RunRecord, target: str | None) -> str | None:
        """A milestone that was built takes the moved base or integration tip first, so a fix that
        landed there reaches its branch before any check runs again: the step to go to, or None."""
        refresh = next((s.id for s in self.steps.values() if s.uses == "refresh-from-tip"), None)
        if getattr(self.steps.get(target or r.current or ""), "uses", "") == "build-tasks":
            # build runs `target` again itself and marks the retry
            r.retrying = r.retrying or secrets.token_hex(4)
            return None
        built = any(r.visits.get(s.id) for s in self.steps.values() if s.uses == "build-tasks")
        if not (refresh and built) or (target or r.current) == refresh:
            return None
        return refresh

    def _unbuilt(self, r: RunRecord) -> str | None:
        """The build step whose latest stored output still lists a task `open`: a retry from any
        later step (a fix that found nothing to fix) must rebuild it, hint or no hint. Read from
        the stored output, which is the record the run itself keeps of what that visit left."""
        for s in self.steps.values():
            out = (r.data.get(s.id) or {}).get("output")
            tasks = out.get("tasks") if isinstance(out, dict) else None
            if s.uses == "build-tasks" and isinstance(tasks, dict) and "open" in tasks.values():
                return s.id
        return None

    @staticmethod
    def _wait_again(r: RunRecord) -> None:
        """A retry of a step that stopped while it waited for a job starts a new wait: a new
        deadline, and the looks an older engine counted as visits are given back."""
        out = (r.data.get(r.current or "") or {}).get("output")
        if isinstance(out, dict) and out.get("status") == "waiting":
            r.pending = None
            r.visits[str(r.current)] = 0

    def _retried(self, r: RunRecord) -> None:
        """A retry the answer already set going (the owner's, or the engine's by default): tasks
        still open rebuild first, else the step's output may name where a retry starts."""
        self._wait_again(r)
        r.reopened, r.stall, r.cause, r.gave_up = False, {}, {}, {}
        at = self._unbuilt(r) or self._hint(r, self._senders(r))
        if at is not None and r.current != at:
            _reopen_at(r, at)
            r.data.setdefault(at, {})["unavailable"] = "reopened"  # no reuse
            r.recent = []
        if (target := self._refresh_first(r, None)) is not None:
            r.current = target

    def _stall(self, r: RunRecord, sid: str) -> None:
        """After a recorded visit: count it when nothing moved, park the run at the limit."""
        sig = digest([r.outcomes, _candidates(r)])
        st = r.stall if r.stall.get("sig") == sig else {"sig": sig, "steps": [], "visits": []}
        if sid in st["steps"]:  # a step again with nothing moved: a repeat, not forward movement
            st["visits"] = [*st["visits"], f"{sid} -> {r.outcomes.get(sid)}"]
        else:
            st["steps"] = [*st["steps"], sid]
        r.stall, seen = st, st["visits"]
        limit = r.plan.get("stallVisits") or STALL_VISITS
        open_items = bool(r.items) or any(s["items"] for s in r.sent.values())
        if r.status != "running" or len(seen) < limit or not open_items:
            return
        titles = [str(i.get("reason") or i.get("title") or i.get("id")) for i in r.items]
        for s in r.sent.values():
            titles += [str(i.get("title") or i.get("reason") or i) for i in s["items"]]
        r.status, r.current = PARK, sid
        r.reason = (
            f"{STALLED} {len(seen)} repeat visits changed no commit and no outcome ("
            + "; ".join(seen)
            + "). Open items: "
            + "; ".join(titles[:8])
        )
        r.stall = {}

    def _repeat(self, r: RunRecord, sid: str, outcome: str | None, sd: StepDef, log: str) -> None:
        """After a recorded visit: park the run when one failure (`checks.cause`) came
        `sameCauseStops` times in a row, or when `maxDispatches` step visits are spent. The owner
        decides; retrying the same cause until the budget is gone decides nothing."""
        if r.status != "running":
            return
        spent = sum(r.budgets.values())
        if (cap := r.plan.get("maxDispatches")) and spent >= cap:
            r.status, r.current = PARK, sid
            r.reason = f"spend cap: {spent} step visits and retries reached maxDispatches {cap}"
            return
        key = cause(log) if outcome not in (None, SKIPPED, sd.proceed_outcome) else ""
        if not key:
            return
        n = r.cause["n"] + 1 if r.cause.get("key") == key else 1
        r.cause = {"key": key, "n": n}
        if n >= (r.plan.get("sameCauseStops") or SAME_CAUSE):
            r.status, r.current, r.cause = PARK, sid, {}
            r.reason = f"{REPEATED} {n} failures in a row at `{sid}`, always {key}"

    def _block(self, reason: str) -> RunRecord:
        def m(r: RunRecord) -> None:
            r.status, r.reason = BLOCKED, reason

        return self.store.update(m)

    def _inputs(self, step: FlowStep, rec: RunRecord) -> dict[str, Any]:
        ins = {k: resolve(v, rec) if is_ref(v) else v for k, v in step.with_.items()}
        if rec.retrying and step.uses in MARKS_RETRY:
            ins["retry"] = rec.retrying  # the step marks the owner's retry
        return ins

    def _used_defs(self) -> list[str]:
        return sorted({s.uses for s in self.flow.steps if s.uses in self.defs})

    def _refreeze_shipped(self, rec: RunRecord) -> RunRecord:
        """An engine upgrade reaches this run too (milestone records carry their own freeze):
        re-freeze the engine-shipped flow and step digests that moved, with one event. A repo
        or `--steps` override that moved stays frozen and `_frozen_changed` blocks it."""
        frozen, changes = rec.frozen, {}
        flow_now = flow_digest(self.flow)
        if frozen.get("flow") not in (None, flow_now) and _under_shipped(self.flow.source):
            changes["flow"] = [frozen["flow"], flow_now]
        shipped = load_stepdefs(SHIPPED / "steps")
        for name, dg in frozen.get("steps", {}).items():
            now = stepdef_digest(self.defs[name]) if name in self.defs else None
            if now and now != dg and name in shipped and stepdef_digest(shipped[name]) == now:
                changes[f"step:{name}"] = [dg, now]
        if not changes:
            return rec

        def m(r: RunRecord) -> None:
            for key, (_, new) in changes.items():
                if key == "flow":
                    r.frozen["flow"] = new
                else:
                    r.frozen["steps"][key.removeprefix("step:")] = new

        self.events.mark("engine.refreeze", run=self.run_id, changes=changes)
        return self.store.update(m)

    def _frozen_changed(self, rec: RunRecord) -> str:
        frozen = rec.frozen
        if frozen.get("flow") != flow_digest(self.flow):
            return "the flow changed since GO"
        for name, dg in frozen.get("steps", {}).items():
            if name not in self.defs or stepdef_digest(self.defs[name]) != dg:
                return f"step definition `{name}` changed since GO"
        return ""


def _under_shipped(source: str) -> bool:
    """The flow file is the engine's own (no repo override supplied it)."""
    try:
        return Path(source).resolve().is_relative_to(SHIPPED.resolve())
    except (OSError, ValueError):
        return False


def add_item(r: RunRecord, item: dict[str, Any]) -> None:
    """Record an open item once: the same step and reason again (a review exhausted a second
    time on the same findings, a resumed sub-flow) is the item already there."""
    if not any(i["step"] == item["step"] and i.get("reason") == item.get("reason")
               for i in r.items):  # fmt: skip
        from factory_engine.stepkit.receipts import owner_refs

        owners = {i["id"] for i in r.items if i["step"].endswith("/owner")}
        of = owner_refs(str(item.get("reason") or ""), owners) if item["step"].endswith(
            "final-verify") else []  # fmt: skip
        r.items.append({"id": f"item-{len(r.items) + 1}", **item, **({"of": of} if of else {})})


def _candidates(r: RunRecord) -> dict[str, Any]:
    """The commits the run holds: each step's last commits and any candidate-SHA field."""
    out: dict[str, Any] = {}
    for sid, d in r.data.items():
        o = d.get("output")
        o = o if isinstance(o, dict) else {}
        fields = {k: o[k] for k in ("candidate", "sha", "head", "commit", "commits") if k in o}
        out[sid] = [d.get("commits"), fields]
    return {sid: c for sid, c in out.items() if c[0] or c[1]}


def _reopen_at(r: RunRecord, sid: str | None) -> None:
    r.status, r.reason = "running", ""
    if sid:
        r.current = sid


def _schema_error(schema: dict[str, Any] | None, output: dict[str, Any] | None) -> str | None:
    if schema is None:
        return None
    if output is None:
        return "the step returned no JSON output"
    best = jsonschema.exceptions.best_match(
        jsonschema.Draft202012Validator(schema).iter_errors(output)
    )
    return None if best is None else f"output does not match the schema: {best.message}"


def walk(
    flow: Flow,
    defs: dict[str, StepDef],
    ports: Ports,
    plan: dict[str, Any] | None = None,
) -> tuple[RunRecord, list[str]]:
    """Run a flow against fake ports in memory; return the record and the visited path."""
    events = EventLog()
    ex = Executor(flow, defs, MemoryStore(), ports, events)
    ex.start(plan)
    rec = ex.run()
    path = [
        e["step"] if e["outcome"] not in (SKIPPED, "exhausted", "loop-guard")
        else f"{e['step']}({e['outcome']})"
        for e in events.events
        if not e.get("poll")  # a poll of a running job is the same visit, not a new one
    ]  # fmt: skip
    return rec, path


def headline(log: str | None) -> str:
    """`: <first line of the step's log>`, so a stop says why and not only which outcome."""
    first = next((ln.strip() for ln in (log or "").splitlines() if ln.strip()), "")
    if not first or first.startswith("{"):
        return ""
    return ": " + (first if len(first) <= 300 else first[:299] + "…")
