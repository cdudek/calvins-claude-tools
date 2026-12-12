#!/usr/bin/env python3
"""Usage: task-step.py <command> <plan.md> [<M> [<T>]] [flags] --approved <sha>
The coordinator's mechanics, run from the milestone worktree (branch milestone/<slug>-<M>); <plan.md> is repo-relative
(changes/<slug>/plan.md), never absolute and never outside the repo. <T> is a plan task (T3) or the milestone's gap fix task of round n
(M2-gap<n>; M2-gap is round 1). The plan is read from the approved commit, never from the working file.
Exit codes: 0 ok, 1 a FAIL, 2 usage, 3 PENDING (a detached run has not finished: call again). Every FAIL ends with a `NEXT:` line:
`NEXT: DECIDE ...`, `NEXT: OPEN <command>`, `NEXT: RETRY <counter> ...` or `NEXT: FIX <command>`.

Per-task steps (as before; --resume on target)
  target <plan> <M> [--resume]          record the head of the integration tip (the LOCAL integration ref when it exists, else origin's) as the target SHA
  start  <plan> <M> <T>                 task branch + worktree at the milestone head, then `setup`; a surviving task branch with its own commits is reattached
  pin    <plan> <M> <sha>               record the bug flow's failing-test SHA
  finish <plan> <M> <T>                 integrity, then the hand-back tests (detached, waited for within the call), merge, ledger `accepted`/`nochange`
  gate   <plan> <M> [--suite S --side candidate|base | --poll]
                                        no flag: integrity, every suite (run or read from checkpoints), security, rule test, check-plan.
                                        --suite/--side: launch ONE suite on ONE side detached and return (exit 3); --poll: collect and judge
                                        --round (a gap round only): integrity and the tests the round's changed files affect; no gate receipt, the full `gate` runs once before the merge
  status <plan> <M>                     print the recorded state
  review <plan> <M> PASS|FAIL <rule>    one security review round (state file + ledger)
  carried <plan> <M>                    the open 0.14.0 CARRIED lines
  clean <slug> [--end]                  remove the change's worktrees whose work a kept branch holds (no --approved needed); runs at `target` and at the end of `done` too. Branches stay
  hardener <plan> <M> ran|skipped [--survivors N] [--why text]   record the mutation-testing result of the release candidate (ledger); round 1 survivors go back to the builder once, later rounds are recorded only
  score   <plan> <M> --report <file>    record the run-scorer's SCORE lines (ledger `score`: one per hit, `none` for a clean milestone); best effort, always exit 0

Ledger commands (the ledger is the git ref refs/factory/<slug>/ledger; only these commands write it)
  open    <plan> --kind K [--M M] [--T T] [--req R] [--rule R] [--options "a|b"] [--question "<=15 words, no ids"] [--norec "why no recommendation"] [--retry M2] [--what text] [--why text] [--cmd C] [--pr N] [--check NAME] [--wizard changes/<slug>/wizards/<id>.sh]
  resolve <plan> <id> [--ref REF]       close an item; the evidence depends on its kind (an owner-action or billing item: `ownerDone` in the owner-approved plan)
  digest  <plan>                        print HOLDOUT-DIGEST <d>: the one digest of the hidden tests the verifier puts in its report
  items   <plan> [--M M] [--all] [--sheet]   list open items (all: resolved ones too); --sheet prints the decision sheet `done` prints when parked (DECISION 1.. with lettered options); --md [--out F] writes it as markdown (D1-a option lines, K1-keep/K1-change lines) for Plannotator
  answers <plan> (--answers-json FILE | --choose "D1=b,D2=a" [--rev <sheet digest>] | --change "K1=text")   record the owner's answers to the end-of-goal sheet (Plannotator's JSON, or the dialog's answers)
  runnable <plan> [--scope M]           the tasks that can start now: `RUNNABLE <M> <T>` lines, else `RUNNABLE none`; a milestone another live session holds is WAITING
  lane    <plan>                        `LANE free` (no other session holds work), `LANE <M> ...` (the next milestone that needs nothing a live lane holds or an unmerged one) or `LANE none: <why>`
  done    <plan> [--scope M] [--ref REF]    SHIPPED | PARKED | CONTINUE | PENDING
  verify  <plan> <M> --report <file> [--ref REF]   parse the verifier's saved report into verify records
  decide  <plan> <M> --what W --why Y --revision <sha> [--standing]   (--standing: a rule that holds for the whole change, listed under "Previous decisions and standing rules")
  widen   <plan> <M> --files a,b --req R --why W   grant milestone M extra paths for a fix (a technical call recorded in the ledger, no plan edit): R must be a requirement M covers; new files and
                                        non-test source only (an existing test file or an integrated migration is the owner's); the gap-round cap and the 3 security rounds stay as they are
  drop    <plan> <M> <T>                revert a task's merge from the milestone branch (and the tasks that need it)
  accepted|nochange <plan> <M> <T>      record a task outcome
  attempt <plan> <M> <kind> [--T T]     count one failed pass of a budgeted kind; prints the NEXT step
  refresh <plan> <M>                    merge the milestone head into every active task branch
  update  <plan> <M>                    merge the integration tip into the milestone branch (from its checkout); a conflict in plan.md alone keeps both sides, any other conflict opens a builder item
  integrate <plan> <M>                  advance the local integration ref from the target SHA to the milestone head (compare-and-swap)
  launch  <plan> --kickoff P --relaunch CMD   record the launch context before the first dispatch
  preflight <plan>                      run the plan's preflight entries; a second failure opens a `credential` item that holds back only its `neededBy`
  release-merge <plan> [--M M] [--pr N] [--ref REF]    the run never merges into base: when everything is ready it records a handoff and prints `HANDOFF <url>`; the owner merges
Every call has a 500 s wall clock (process-group kill, FACTORY_STEP_DEADLINE overrides it for tests); detached suites outlive it.
"""
import calendar
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


check_plan = load("check_plan", "check-plan.py")
ledger = load("ledger", "ledger.py")
compare = load("compare", "compare.py")
spec_patch = load("spec_patch", "spec-patch.py")

MERGE_PREFIX = "factory-merge: "
REVERT_PREFIX = "factory-revert: "
SECURITY_CEILING = 3  # total FAIL rounds a milestone may fix, whatever the plan's securityRounds says
TASK_ID = r"T\d+|F\d+|M\d+[a-z]?-gap[1-5]?|M\d+[a-z]?-repair[1-9]\d*"
TEST_TIMEOUT = 900  # one suite or hand-back command, whatever the call deadline is
DEADLINE = int(os.environ.get("FACTORY_STEP_DEADLINE", "500"))  # shortcut: one wall clock for every command; upgrade when a command needs its own
SOFT = max(DEADLINE - 25, 1)  # a call stops waiting for detached runs this long after it started
START = time.time()
# Retries allowed after a failed pass, per kind; the first failure past the number is spent and prints NEXT: OPEN.
RETRIES = {"builder": 3, "ux": 3, "security": 3, "gap": 5, "flaky": 1, "preflight": 1, "setup": 1, "conflict": 1, "release_fix": 2}
CI_WAIT_SECONDS = 30 * 60
FAULT_TTL = int(os.environ.get("FACTORY_FAULT_TTL", "1800"))  # seconds a filed fault keeps its step out of `done`; then the step is offered again (retried once, filed once more if it still does not advance)
WAIT_POLL = int(os.environ.get("FACTORY_WAIT_POLL", "240"))  # seconds one `done` re-checks for a producer's merge itself before it prints WAIT (a bounded in-call wait: no foreground sleep is needed)
WAIT_CAP = int(os.environ.get("FACTORY_WAIT_CAP", str(12 * 3600)))  # a wait with no progress for this long stops being a wait: the run parks as before
NOTICE_AFTER = int(os.environ.get("FACTORY_NOTICE_AFTER", "300"))  # a wait older than this prints a NOTICE the coordinator shows and pushes
KINDS = {"requirement", "security", "suite", "credential", "paid", "billing", "owner-action", "plan-next", "spec", "spec-conflict", "release",
         "verify", "ci", "builder", "setup", "ux", "conflict", "flaky", "other", "wait", "stuck"}
NO_TASKS = "no-tasks"  # rule marker of the plan-next item sync opens itself
SCRIPT = ".factory/task-step.py"
GIT_IMPORT = "git history"  # marker of the one-time import of milestones git already shows as merged
HIDDEN = "scen" "arios"  # the hidden test folder's word, kept out of plain sight of the hook that guards that folder
PROD_ENV = ""  # the owner plan's production.env names, handed to scrub.sh for every command on both sides of a comparison
OWNER_KINDS = ("owner-action", "billing")  # closed only by `ownerDone` in the owner-approved plan
BASE_STATES = ("CLEAN", "HAS_HOOKS", "UNSTABLE")  # a PR in any other merge state (behind, dirty, unknown, or awaiting a required review) is not ready


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def out(cwd, *args):
    p = git(cwd, *args)
    return p.stdout.strip() if p.returncode == 0 else None


def say(step, ok, detail="", nxt=None, tail=()):
    """One `<STEP> OK|FAIL <detail>` line, the failing check's own lines, then the `NEXT:` line a FAIL must carry."""
    print(f"{step} {'OK' if ok else 'FAIL'}" + (f" {detail}" if detail else ""))
    for line in tail:
        print(line)
    if not ok:
        print(f"NEXT: {nxt or 'FIX read the lines above and run the same command again'}")
    return 0 if ok else 1


class Abort(Exception):
    def __init__(self, msg, nxt=None):
        super().__init__(msg)
        self.nxt = nxt


def valid_ref(repo, name):
    return isinstance(name, str) and name != "" and not name.startswith("-") and git(repo, "check-ref-format", "--branch", name).returncode == 0


# ---- processes: one wall clock, detached runs, the production scrub ----

LIVE = set()  # process groups of the commands this call is waiting for


def shell_argv(cmd):
    """The argv that runs a plan command: through .factory/scrub.sh (production credentials removed) when that file exists. Interface: `bash scrub.sh <command...>`."""
    scrub = HERE / "scrub.sh"
    if not scrub.exists():
        raise Abort(f"{scrub} is missing: setup, builds and tests run only under the production scrub (run the SessionStart hook or copy the plugin's scripts to .factory/)")
    return ["bash", str(scrub), "/bin/sh", "-c", str(cmd)]


def proc(cmd, cwd, timeout=None, pgfile=None):
    """(returncode, timed out, output) of one shell command, in its own session so a timeout or the deadline kills its whole group."""
    env = {**os.environ, "FACTORY_PRODUCTION_ENV": ",".join(x for x in (os.environ.get("FACTORY_PRODUCTION_ENV", ""), PROD_ENV) if x)}  # the pinned owner plan's names, whatever checkout the command runs in
    p = subprocess.Popen(shell_argv(cmd), cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    LIVE.add(p.pid)
    if pgfile:
        Path(pgfile).write_text(str(p.pid))  # its process group: a crashed worker's suite is killed before a relaunch
    try:
        text, _ = p.communicate(timeout=timeout)
        return p.returncode, False, text.strip()
    except subprocess.TimeoutExpired:
        killpg(p.pid)
        text, _ = p.communicate()
        return p.returncode, True, text.strip() + f"\ntimed out after {timeout} s"
    finally:
        LIVE.discard(p.pid)


def killpg(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def on_deadline(*_):
    for pg in list(LIVE):
        killpg(pg)
    os._exit(1)


def time_left():
    return SOFT - (time.time() - START)


def sync_timeout():
    """The limit of a synchronous command: its own 900 s, but never past what is left of the call, so the failure reaches the budget writer before the call's deadline kills it."""
    return max(1, min(TEST_TIMEOUT, int(time_left())))


def run_full(cmd, cwd):
    """(ok, timed out, full output) of one plan command run to the end (setup and similar short steps)."""
    rc, to, text = proc(cmd, cwd, sync_timeout())
    return rc == 0 and not to, to, text


HEAVY_LOCK = Path(os.environ.get("FACTORY_HEAVY_LOCK") or Path.home() / ".cache" / "factory" / "heavy.lock")  # one fixed machine-wide path: $TMPDIR differs per session


def heavy_holders_dir():
    return HEAVY_LOCK.with_name(HEAVY_LOCK.name + ".holders")


def heavy_holder(default="another run"):
    """'<suite> in <repo> (pid N)' of a live run holding a heavy slot, else `default`; a holder file of a dead pid is removed."""
    d = heavy_holders_dir()
    for f in sorted(d.glob("*.json")) if d.is_dir() else ():
        try:
            h = json.loads(f.read_text())
            if alive(h["pid"]):
                return f"{h['suite']} in {h['repo']} (pid {h['pid']})"
        except (OSError, ValueError, KeyError):
            pass
        f.unlink(missing_ok=True)
    return default


def pressure_critical():
    """True while the machine's memory pressure is critical (macOS: kern.memorystatus_vm_pressure_level 4). FACTORY_PRESSURE_FILE holds a level for tests. shortcut: no Linux PSI, calibrate its thresholds first."""
    try:
        if os.environ.get("FACTORY_PRESSURE_FILE"):
            return Path(os.environ["FACTORY_PRESSURE_FILE"]).read_text().strip() == "critical"
        if sys.platform == "darwin":
            return subprocess.run(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], capture_output=True, text=True, timeout=5).stdout.strip() == "4"
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def take_heavy(jobdir, heavy):
    """Block until this run holds the one machine-wide heavy lock (a flock on one file; it goes with the process); the 900 s limit starts after.
    Admission pauses while memory pressure is critical and resumes after three calm reads. Returns (open lock file, holder file)."""
    HEAVY_LOCK.parent.mkdir(parents=True, exist_ok=True)
    f = open(HEAVY_LOCK, "a+")
    marker, poll = Path(jobdir) / "queued", float(os.environ.get("FACTORY_PRESSURE_POLL", "1"))
    mark = lambda **kw: marker.write_text(json.dumps({"suite": heavy.get("suite", ""), **kw}))  # noqa: E731 - the marker `queue_note` reads
    paused, calm = False, 0
    while True:
        if pressure_critical():
            paused, calm = True, 0
            mark(reason="memory pressure is critical")
            time.sleep(poll)
            continue
        if paused:
            calm += 1
            if calm < 3:
                time.sleep(poll)
                continue
            paused = False
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            mark(behind=heavy_holder())
            time.sleep(0.2)
    marker.unlink(missing_ok=True)
    holders = heavy_holders_dir()
    holders.mkdir(parents=True, exist_ok=True)
    mine = holders / f"{os.getpid()}.json"
    mine.write_text(json.dumps({"pid": os.getpid(), "repo": heavy.get("repo", ""), "suite": heavy.get("suite", ""), "since": int(time.time())}))
    return f, mine


def log_timing(state_dir, rec):
    """One line of `<main checkout>/.factory/state/timings.jsonl` (outside the ledger): job enqueue/start/end and each step's start/end, so a milestone's critical path can be rebuilt. Never fails a run."""
    try:
        state_dir = Path(state_dir)
        state_dir.mkdir(parents=True, exist_ok=True)
        if not (state_dir / ".gitignore").exists():
            (state_dir / ".gitignore").write_text("*\n")
        with open(state_dir / "timings.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def main_state_dir(cwd):
    """`.factory/state` of the main checkout (the repo root that holds the ledger), never a disposable worktree; None outside a repo."""
    common = out(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(common).parent / ".factory" / "state" if common else None


def job_main(jobdir, live_fd=None):
    """The detached runner (`task-step.py __job <dir> <fd>`): holds the exclusive `live` lock it inherited for its whole life, takes the heavy lock when the job is heavy, checks the checkout is still at the
    code the job was started for (else the result is `stale` and never certifies anything), runs the command with its own 900 s limit (counted from when the heavy lock is taken) and leaves result.json (published by rename)."""
    global PROD_ENV
    jobdir = Path(jobdir)
    spec = json.loads((jobdir / "job.json").read_text())
    PROD_ENV = spec.get("prodEnv", "")
    lock = take_heavy(jobdir, spec["heavy"]) if spec.get("heavy") else None
    start = time.time()
    head = lambda: (out(spec["cwd"], "rev-parse", "HEAD") or "")  # noqa: E731
    stale = bool(spec.get("sha")) and head() != spec["sha"]
    rc, to, text = (None, False, "") if stale else proc(spec["cmd"], spec["cwd"], spec.get("timeout", TEST_TIMEOUT), pgfile=jobdir / "pgid")
    stale = stale or (bool(spec.get("sha")) and head() != spec["sha"])  # the checkout moved while the suite ran: its result is for other code
    (jobdir / "out.txt").write_text(text)
    (jobdir / "result.json.tmp").write_text(json.dumps({"rc": rc, "timedOut": to, **({"stale": True} if stale else {})}))
    os.replace(jobdir / "result.json.tmp", jobdir / "result.json")
    if lock:
        lock[1].unlink(missing_ok=True)
        lock[0].close()
    t = spec.get("timing") or {}
    if t.get("dir"):
        log_timing(t["dir"], {"kind": "job", "change": t.get("change"), "M": t.get("M"), "task": t.get("task"), "digest": t.get("digest"), "suite": (spec.get("heavy") or {}).get("suite") or t.get("name"),
                              "heavy": bool(spec.get("heavy")), "enqueue": spec.get("t0"), "start": start, "end": time.time(), "rc": rc, "timedOut": to, "stale": stale})
    return 0


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ---- context ----

class Ctx:
    def __init__(self, plan_arg, ms, approved, guard=True, tree=True):
        top = out(".", "rev-parse", "--show-toplevel")
        if not top:
            raise Abort("not inside a git repo")
        self.repo = Path(top)
        if ms is not None and not re.fullmatch(check_plan.FIX_MS_ID, ms):
            raise Abort(f"{ms!r} is not a milestone id")
        real = os.path.realpath(self.repo)
        if os.path.isabs(plan_arg) or ".." in Path(plan_arg).parts or not os.path.realpath(self.repo / plan_arg).startswith(real + os.sep):
            raise Abort("the plan path must be repo-relative and inside the repo")
        if not (self.repo / plan_arg).exists() and (there := check_plan.plan_elsewhere(self.repo / plan_arg)):
            raise Abort(f"the plan is on {there[0]}", f"FIX run /factory:run {Path(plan_arg).parent.name} from {there[1] or 'a worktree of ' + there[0]}")
        if not out(self.repo, "rev-parse", "--verify", "--quiet", f"{approved}^{{commit}}"):
            raise Abort(f"approved {approved} is not a commit in this repo")
        if tree and git(self.repo, "merge-base", "--is-ancestor", approved, "HEAD").returncode:  # only a command that works on this checkout's files needs the approval in its history; the rest read the plan with `git show`
            raise Abort(f"approved {approved} is not an ancestor of HEAD", f"FIX run `git merge --no-edit {approved}` in this worktree, then run the same command again")
        text = git(self.repo, "show", f"{approved}:{plan_arg}")
        if text.returncode:
            raise Abort(f"{plan_arg} does not exist at approved {approved}")
        if guard:
            newer = self.superseding_launch(plan_arg, approved, text.stdout)
            if newer:
                print(f"APPROVAL {approved[:12]} superseded by the owner's launch {newer[:12]}: this call runs under it. Re-read the plan at {newer[:12]}, pass --approved {newer} from now on, and keep going")
                approved, text = newer, git(self.repo, "show", f"{newer}:{plan_arg}")
        self.plan_arg, self.ms, self.approved = plan_arg, ms, approved  # `approved` is the owner's approved commit, the one the kickoff bakes in
        self.plan_file = self.repo / plan_arg
        self.plan = json.loads(check_plan.block_text(text.stdout))  # the owner-approved plan, not the working file
        fx = self.repo / Path(plan_arg).parent / "fixes.md"  # the fix tasks the run added itself: appended to the plan's tasks here, so every step sees them; plan.md is never edited
        if fx.is_file():
            try:
                self.plan = check_plan.merge_fixes(self.plan, fx.read_text(encoding="utf-8"))
            except ValueError as e:
                raise Abort(f"fixes.md is not valid: {e}", f"FIX correct changes/{self.plan.get('change', '<slug>')}/fixes.md (`python3 .factory/check-plan.py <plan> --fixes <fixes.md>`), commit it, then run the same command again")
        global PROD_ENV
        pr = self.plan.get("production")
        PROD_ENV = ",".join(n for n in (pr.get("env") or []) if isinstance(n, str)) if isinstance(pr, dict) else ""
        self.change = self.plan.get("change", "")
        if not re.fullmatch(check_plan.SLUG, str(self.change)):
            raise Abort("the approved plan's change is not a dated slug")
        if guard:
            self.owner_guard()
        self.branch = f"milestone/{self.change}-{ms}" if ms else None
        self.tgt = self.plan.get("integration") or self.plan.get("base")
        if not valid_ref(self.repo, self.tgt) or (self.branch and not valid_ref(self.repo, self.branch)):
            raise Abort("the approved plan's base or integration is not a valid branch name")
        common = out(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.root = Path(common).parent  # the main checkout, which holds .worktrees/
        self.state_file = self.repo / ".factory" / "state" / f"{ms}.json" if ms else None
        self._recs = None
        self._ms = None

    def superseding_launch(self, plan_arg, approved, text):
        """The latest `launch` owner SHA when it supersedes `approved` (an earlier launch's owner SHA, or an ancestor of the new one), else None.
        A launch is the owner's approval, so a run started under an older one follows it instead of ending on a refusal no step can clear."""
        try:
            slug = str(json.loads(check_plan.block_text(text)).get("change", ""))
        except (ValueError, AttributeError):
            return None
        if not re.fullmatch(check_plan.SLUG, slug):
            return None
        launches = [out(self.repo, "rev-parse", "--verify", "--quiet", f"{r['owner']}^{{commit}}") for r in ledger.read(self.repo, slug) if r.get("t") == "launch" and r.get("owner")]
        mine = out(self.repo, "rev-parse", "--verify", "--quiet", f"{approved}^{{commit}}")
        new = launches[-1] if launches else None
        if not new or new == mine or not (mine in launches[:-1] or git(self.repo, "merge-base", "--is-ancestor", mine, new).returncode == 0):
            return None
        if git(self.repo, "merge-base", "--is-ancestor", new, "HEAD").returncode or git(self.repo, "show", f"{new}:{plan_arg}").returncode:
            raise Abort(f"the owner launched {new[:12]} over --approved {approved[:12]}, and this checkout does not contain it yet "
                        f"(NEXT: FIX `git merge --no-edit {new}` into this branch, then call again with --approved {new})")
        return new

    def owner_guard(self):
        """One cheap guard, not a defence: once a `launch` record names the owner's approved SHA, a different `--approved` is accepted only when that plan validates against the launch owner SHA
        (check-plan --owner: only DECIDED test entries differ). The coordinator runs with the owner's own git access, so a coordinator that forges a commit cannot be stopped here (plan-standard.md, `ownerDone`)."""
        launch = ledger.latest(ledger.read(self.repo, self.plan.get("change", "")), "launch")
        owner = out(self.repo, "rev-parse", "--verify", "--quiet", f"{launch['owner']}^{{commit}}") if launch and launch.get("owner") else None
        mine = out(self.repo, "rev-parse", "--verify", "--quiet", f"{self.approved}^{{commit}}")
        if owner and owner != mine:
            q = subprocess.run([sys.executable, str(HERE / "check-plan.py"), str(self.repo / self.plan_arg), "--approved", mine, "--owner", owner], capture_output=True, text=True)
            if q.returncode:
                raise Abort(f"--approved {self.approved} is not the owner's approved {owner[:12]} from the launch record, and its plan does not validate against it as a revision: "
                            f"{(q.stdout.strip().splitlines() or ['check-plan failed'])[0][:160]} (a new owner approval needs a new `launch` from the owner's session)")

    def state(self):
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, ValueError, AttributeError):
            return {"target": None, "pin": None, "checked": [], "tasks": {}}

    def save(self, st):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        (self.state_file.parent / ".gitignore").write_text("*\n")  # ignores itself and every state file
        self.state_file.write_text(json.dumps(st, indent=1) + "\n")

    def name(self, task):
        return self.name_of(self.ms, task)

    def name_of(self, ms, task):
        return f"{self.change}-{task}" if re.search(r"-(?:gap|repair)\d*$", task) else f"{self.change}-{ms}-{task}"

    def worktree(self, task):
        path = self.root / ".worktrees" / self.name(task)
        base = os.path.realpath(self.root / ".worktrees")
        if not os.path.realpath(path).startswith(base + os.sep):
            raise Abort(f"{path} is not under {base}")
        return path

    # -- the local integration ref: refs/factory/<slug>/integration, advanced only by compare-and-swap (`integrate`)
    @property
    def local_ref(self):
        return f"refs/factory/{self.change}/integration"

    def tip_ref(self):
        """What milestones are cut from and merged into: the local integration ref when there is an integration branch and the ref exists, else origin's target."""
        if self.plan.get("integration") and out(self.repo, "rev-parse", "--verify", "--quiet", self.local_ref):
            return self.local_ref
        return f"refs/remotes/origin/{self.tgt}"

    def target_ok(self, sha):
        """The recorded target must be a commit of the integration tip (the local ref, else origin's target branch) that the milestone branch descends from."""
        if not sha or not re.fullmatch(r"[0-9a-f]{40}", sha):
            return False
        if self.tip_ref().startswith("refs/remotes/"):
            git(self.repo, "fetch", "-q", "--", "origin")
        return (git(self.repo, "merge-base", "--is-ancestor", sha, self.tip_ref()).returncode == 0
                and git(self.repo, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0)

    def checked(self, target):
        """The commits `finish` merged: second parents of `factory-merge:` merges on the first-parent chain from HEAD down to the target; a dropped task is left out."""
        log = out(self.repo, "rev-list", "--first-parent", "--parents", "--format=%s", "HEAD", f"^{target}")
        found, lines = [], (log or "").split("\n")
        dropped = {r["T"] for r in ledger.read(self.repo, self.change) if r["t"] == "dropped" and r.get("M") == self.ms} if self.ms else set()
        for i in range(0, len(lines) - 1, 2):
            shas, subject = lines[i].replace("commit ", "").split(), lines[i + 1]
            if len(shas) == 3 and subject.startswith(MERGE_PREFIX) and subject[len(MERGE_PREFIX):] not in {self.name(t) for t in dropped}:
                found.append(shas[2])
        # a `drop` revert is the script's own undo of checked work: its tree is a checked state too
        reverts = [r["revert"] for r in ledger.read(self.repo, self.change) if r["t"] == "dropped" and r.get("M") == self.ms and r.get("revert")]
        return list(reversed(found)) + [x for x in reverts if git(self.repo, "merge-base", "--is-ancestor", x, "HEAD").returncode == 0]

    def revision(self):
        """The newest decided revision (a `decide` record) that descends from the owner's commit and is under HEAD; else the owner's commit itself."""
        for r in reversed(ledger.read(self.repo, self.change)):
            sha = r.get("revisionSha") if r["t"] == "decide" else None
            if (sha and git(self.repo, "merge-base", "--is-ancestor", self.approved, sha).returncode == 0
                    and git(self.repo, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0):
                return sha
        return self.approved

    def flags(self, st):
        f = ["--approved", self.revision(), "--owner", self.approved, "--target", st["target"]]
        return (["--pin", st["pin"]] if st.get("pin") else []) + (["--grants", ",".join(self.grants())] if self.grants() else []) + f

    def grants(self):
        """Paths the run granted this milestone with `widen` (ledger records, never the plan): the gap lane honours them next to the plan's mayTouch."""
        return sorted({f for r in ledger.read(self.repo, self.change) if r["t"] == "widen" and r.get("M") == self.ms for f in r.get("files", [])})

    # -- the ledger
    def recs(self, fresh=False):
        if self._recs is None or fresh:
            self.ensure_import()
            self._recs, self._ms = ledger.read(self.repo, self.change), None
        return self._recs

    def append(self, build):
        self.ensure_import()
        done = ledger.append(self.repo, self.change, build)
        self._recs = self._ms = None
        return done

    def add(self, rec):
        return self.append(lambda _: [rec])[0]

    def ensure_import(self):
        """First use: the 0.14.0 CARRIED, PARKED and RESOLVED log lines, and what git already says is merged, become ledger records, once each
        (each `imported` marker is part of the same atomic append, so a ledger made before the git import existed gets it on its next use). Later uses import only
        a milestone git now shows merged that has no merged record, once per process, and do nothing once every milestone has one."""
        if getattr(self, "_importing", False):
            return
        self._importing = True
        try:
            def build(recs):
                out_ = []
                if not any(r["t"] == "imported" and r.get("from") == "0.14.0 progress log" for r in recs):
                    n = sum(1 for r in recs if r["t"] == "open")
                    out_.append({"t": "imported", "from": "0.14.0 progress log"})
                    for r in ledger.import_lines(progress_log(self)):
                        if r["t"] == "open":
                            n += 1
                            r = {**r, "id": f"security-{n}"}
                        out_.append(r)
                if not any(r["t"] == "imported" and r.get("from") == GIT_IMPORT for r in recs):
                    out_.append({"t": "imported", "from": GIT_IMPORT})
                    out_ += git_import(self, recs)
                elif not getattr(self, "_rescanned", False) and not all(ms_merged(recs, m["id"]) for m in self.plan_ms()):
                    out_ += git_import(self, recs, first=False)  # a milestone merged outside the ledger since (a squash-merged PR whose ancestry was restored)
                return out_ or None
            ledger.append(self.repo, self.change, build)
            if not getattr(self, "_rescanned", False):
                ledger.rekey(self.repo, self.change)  # evidence stored under the pre-0.20.0 code key counts again
            self._rescanned = True  # once per process: every load runs this
        finally:
            self._importing = False

    def plan_ms(self):
        """The plan's milestones with every task a `carry` record placed elsewhere moved to its new milestone (same task id, same plan entry): the one place the carry is read."""
        if self._ms is None:
            self._ms = overlay(self.plan.get("milestones", []), [r for r in ledger.read(self.repo, self.change) if r["t"] == "carry"])
        return self._ms

    def cand_ref(self, o):
        return o.get("ref") or (self.local_ref if self.plan.get("integration") and out(self.repo, "rev-parse", "--verify", "--quiet", self.local_ref) else "HEAD")


def overlay(mss, carries):
    """`mss` with each carried task moved to the milestone its newest carry record names; a requirement the task covers moves with it (the source keeps the ones another of its tasks covers)."""
    mss = [{**m, "tasks": list(m.get("tasks", [])), "covers": list(m.get("covers", []))} for m in mss]
    for r in carries:
        task = next((t for m in mss for t in m["tasks"] if t["id"] == r.get("T")), None)
        dst = next((m for m in mss if m["id"] == r.get("to")), None)
        src = next((m for m in mss if task in m["tasks"]), None)
        if not task or not dst or src is dst:
            continue
        src["tasks"].remove(task)
        dst["tasks"].append(task)
        for q in task.get("covers", []):
            dst["covers"] += [q] if q not in dst["covers"] else []
            if not any(q in t.get("covers", []) for t in src["tasks"]):
                src["covers"] = [x for x in src["covers"] if x != q]
    return mss


def milestone(c, ms=None):
    ms = ms or c.ms
    return next((m for m in c.plan_ms() if m.get("id") == ms), {})


def task_ms(c, task):
    """The id of the milestone whose plan lists the task (plan task ids are unique), else None."""
    return next((m["id"] for m in c.plan_ms() for t in m.get("tasks", []) if t.get("id") == task), None)


def cmdline(c, sub, *extra):
    return " ".join(["python3", SCRIPT, sub, shlex.quote(c.plan_arg), *[shlex.quote(str(x)) for x in extra], "--approved", c.approved])


def past_ceiling_options(c, ms, what):
    """The real options of an item a run cannot settle by itself (a security review or gap rounds spent): each with its consequence, the recommended one first, never a bare "Owner decides"."""
    return (f"fix round {ms}-F: fix the High and Medium findings, then {ms} is reviewed again (recommended)|"
            f"accept the High and Medium findings for this release: record them as known issues and go on|"
            f"drop {what} from this release: {ms} ships without it")


def open_cmd(c, kind, ms=None, task=None, req=None, what="OWNER-TEXT", rule=None, retry=None, options="Owner decides", why=None):
    flags = ["--kind", kind] + (["--M", ms] if ms else []) + (["--T", task] if task else []) + (["--req", req] if req else []) + (["--rule", rule] if rule else []) + (["--retry", retry] if retry else [])
    return cmdline(c, "open", *flags, "--options", options, "--what", what, *(["--why", why] if why else []))


def budget(c, kind, ms, task=None, what="", **extra):
    """Write one failed-pass `attempt` and return (n, spent, nxt): n is this failure's number, `nxt` the NEXT: text, OPEN once the retries are used up."""
    fields = {k: v for k, v in {"M": ms, "T": task, **extra}.items() if v}

    def build(recs):
        return [{"t": "attempt", "kind": kind, **fields, "what": what, "n": ledger.count(recs, kind, **fields) + 1}]
    n = c.append(build)[0]["n"]
    lim = RETRIES[kind]
    if n > lim:
        okind = kind if kind in KINDS else "release" if kind == "release_fix" else "other"
        return n, True, f"OPEN {open_cmd(c, okind, ms, task, what=what or kind + ' budget spent')}"
    return n, False, f"RETRY {kind} (retry {n} of {lim}) then run the failing step again"


# ---- items, readiness, delivery (all derived from the ledger) ----

def new_id(recs, kind):
    return f"{kind}-{sum(1 for r in recs if r['t'] == 'open') + 1}"


def open_item(c, kind, ms=None, task=None, req=None, rule=None, options=None, retry=None, what="", **extra):
    """Open an item unless the same (kind, M, T, req, rule) is already open; returns (id, created). An open ruleTest opens every other task of its milestone."""
    key = {"kind": kind, "M": ms, "T": task, "req": req, "rule": rule, "cmd": extra.get("cmd"), "until": extra.get("until")}
    made = []

    def build(recs):
        made.clear()
        for i in ledger.unresolved(recs):
            if all(i.get(k) == v for k, v in key.items()):
                made.append((i["id"], False))
                upd = ([{"t": "reoption", "id": i["id"], "options": options}] if options and not real_opts(i) and any(str(x).strip().lower() != "owner decides" for x in options) else []) + ([{"t": "retry", "id": i["id"], "retry": retry}] if retry and i.get("retry") != retry else []) + ([{"t": "wizard", "id": i["id"], "wizard": extra["wizard"]}] if extra.get("wizard") and i.get("wizard") != extra["wizard"] else [])
                return upd or None  # the owner's answer, or the wizard written once the id was known, is recorded on the item that is already open
        rec = {"t": "open", "id": new_id(recs, kind), **{k: v for k, v in key.items() if v}, "options": options or ["Owner decides"], "what": what, **{k: v for k, v in extra.items() if k not in ("cmd", "until")}}
        if retry:
            rec["retry"] = retry
        out_ = [rec]
        m = milestone(c, ms) if ms else {}
        if kind == "security" and task and any(t.get("id") == task and t.get("ruleTest") is True for t in m.get("tasks", [])):
            have = {(i.get("T")) for i in ledger.unresolved(recs) if i.get("M") == ms and i["kind"] == "security"}
            for t in m["tasks"]:
                if t["id"] != task and t["id"] not in have:
                    out_.append({"t": "open", "id": f"security-{sum(1 for r in recs if r['t'] == 'open') + len(out_) + 1}", "kind": "security", "M": ms, "T": t["id"],
                                 "options": ["fix the rule test first, then build this task again (recommended)", f"drop {t['id']} from this release"], "what": f"the rule test {task} is open: {t['id']} guards the same rule"})
        made.append((rec["id"], True))
        return out_
    c.append(build)
    return made[0]


def task_done(c, recs, ms, t):
    """True when the task's current outcome is accepted or nochange: the ledger decides, git history only for tasks with no outcome record (0.14.0 runs)."""
    o = ledger.outcome(recs, ms, t)
    if o:
        return o in ("accepted", "nochange")
    return False


def ms_merged(recs, ms):
    """Milestone ms is merged into the integration tip or its own PR into base, or the release is."""
    return any(r["t"] == "merged" and (r.get("M") == ms or r.get("kind") == "release") for r in recs)


def session_of(repo):
    return os.environ.get("FACTORY_SESSION") or os.environ.get("CLAUDE_CODE_SESSION_ID") or f"{socket.gethostname()}:{repo}"


def session_id(c):
    """Who holds a lease: FACTORY_SESSION, else the Claude Code session id, else this machine and checkout (a lane works from its own milestone worktree)."""
    return session_of(c.repo)


def claim(c, key, minutes=30):
    """Hold or renew the lease on key (a milestone id, or "integration"). None when it is mine, else the other live session's lease record."""
    mine, rec = ledger.lease(c.repo, c.change, key, session_id(c), minutes)
    return None if mine else rec


def others(c, recs):
    """{milestone: lease record} of unmerged milestones another live session holds."""
    me, found = session_id(c), {}
    for m in c.plan_ms():
        h = ledger.holder(recs, m["id"])
        if h and h["session"] != me and not ms_merged(recs, m["id"]):
            found[m["id"]] = h
    return found


def held_text(h):
    return f"held by session {h['session']} until {time.strftime('%H:%M:%SZ', time.gmtime(h['until']))}"


def task_met(c, recs, t, own=None):
    """The task is done in some plan milestone that is merged (or is `own`, the waiting task's milestone, built from its branch): the ledger keeps one outcome per (M, T), so a carried task still counts where it was done."""
    return any(task_done(c, recs, m["id"], t) and (m["id"] == own or ms_merged(recs, m["id"])) for m in c.plan_ms())


def unit_merged(c, recs, p):
    """The producer's merge receipt exists: a milestone id is merged, or a task id is accepted in a merged milestone."""
    return task_met(c, recs, p) if task_ms(c, p) else ms_merged(recs, p)


def req_inputs(c, req):
    """Hash of what a requirement means: its delta line plus the milestones that cover it. A changed criterion needs fresh evidence."""
    delta = out(c.repo, "show", f"{c.approved}:changes/{c.change}/delta.md") or ""
    line = "\n".join(re.findall(rf"^[-*\s]*{re.escape(req)}\b.*$", delta, re.M))
    return ledger.digest(line, json.dumps(sorted(m["id"] for m in c.plan_ms() if req in m.get("covers", []))))


def sec_inputs(c, ms):
    m = milestone(c, ms)
    return ledger.digest("security", m.get("rule", ""), json.dumps(m.get("guards", []), sort_keys=True))


def holdout_digest(c):
    """Digest of the hidden tests of this change (names and contents), read by the scripts and never shown to builders; None when there are none.
    shortcut: the whole folder, not only the files the verifier selected by `covers`: a change to any hidden test asks for a fresh verification, which is the safe side."""
    d = Path.home() / ".factory" / HIDDEN / c.root.name / c.change
    files = sorted(p for p in d.rglob("*") if p.is_file()) if d.is_dir() else []
    return ledger.digest(*[f"{p.relative_to(d)}:{hashlib.sha1(p.read_bytes()).hexdigest()}" for p in files]) if files else None


def undelivered(c, recs, reqs, code, holdout):
    """Requirements with no verify PASS on this code SHA, inputs and holdout digest, or named by an open item. A report-wide FAIL at this code (a holdout or neighbouring-flow failure no row names) holds them all."""
    ups = {i.get("req") for i in ledger.unresolved(recs) if i.get("req")}
    rw = ledger.latest(recs, "verify", req="*report*", codeSha=code)
    if rw and rw["result"] == "FAIL":
        return list(reqs)
    return [r for r in reqs if r in ups or not ledger.verified(recs, r, code, req_inputs(c, r), holdout)]


def owner_done_entry(c, item):
    """The `ownerDone` entry of the pinned owner plan that names this item (by id, by its text or by its action text), else None: the owner's answer is bound to the approval revision it was approved in."""
    return next((e for e in (c.plan.get("ownerDone") or []) if isinstance(e, dict) and e.get("item") in (item["id"], item.get("what"), item.get("action"))), None)


def sync(c):
    """Items the plan itself implies: an untasked, unmerged milestone is `plan-next`; `hold` and `ownerActions` are `owner-action`. Idempotent."""
    def build(recs):
        out_, open_, n = [], ledger.unresolved(recs), sum(1 for r in recs if r["t"] == "open")
        all_ = list(ledger.items(recs).values())

        def add(kind, ms, what, options, action, rule=None):
            nonlocal n
            # an item is keyed to its exact text and the owner SHA that introduced it (`since`); a resolved one stays closed only while the pinned plan still carries the answer that closed it
            same = [i for i in all_ if i["kind"] == kind and i.get("M") == ms and i.get("what") == what]
            if not any(not i["resolved"] or not str(i["resolved"].get("evidence", "")).startswith("ownerDone") or owner_done_entry(c, i) for i in same):
                n += 1
                out_.append({"t": "open", "id": f"{kind}-{n}", "kind": kind, **({"M": ms} if ms else {}), "options": options, "what": what, "action": action, "since": c.approved, **({"rule": rule} if rule else {})})
        for m in c.plan_ms():
            if not m.get("tasks") and not ms_merged(recs, m["id"]):
                add("plan-next", m["id"], f"{m['id']} has no tasks yet", ["Detail its tasks in a plan revision", "Drop it from the plan"], None, rule=NO_TASKS)
        if c.plan.get("hold"):
            add("owner-action", None, f"hold: {c.plan['hold']}", ["Release it", "Keep it held"], str(c.plan["hold"]))
        for a in c.plan.get("ownerActions") or []:
            add("owner-action", None, str(a), ["Done", "Not needed"], str(a))
        for i in open_:  # the owner's answer in this approved plan closes the item it names, whatever its kind but a credential: that one needs its probe (`sweep`)
            if i["kind"] != "credential" and (e := owner_done_entry(c, i)):
                out_.append({"t": "resolve", "id": i["id"], "owner": c.approved, "evidence": f"ownerDone in the owner-approved plan {c.approved}: {e['what']}"})
                out_ += [{"t": "resolve", "id": x["id"], "evidence": f"folded under {i['id']}"} for x in folded_under(c, open_, i["id"])]
        for i in open_:  # a wait (the explicit kind or an older "Needs:" item) resolves when every producer it names has its merge receipt
            ps = wait_of(c, i)
            if ps and all(unit_merged(c, recs, p) for p in ps):
                out_.append({"t": "resolve", "id": i["id"], "evidence": f"merge receipt: {', '.join(ps)} merged"})
        for i in open_:  # the script's own "has no tasks yet" item resolves once its milestone has tasks; a plan-next question the run opened with options stays the owner's
            if no_tasks(i) and milestone(c, i["M"]).get("tasks"):
                out_.append({"t": "resolve", "id": i["id"], "evidence": "the milestone has tasks in the approved plan"})
        return out_
    c.append(build)


def prereq_block(c, recs, ms):
    """None when the milestone's ordering allows it to start: without continueOnOpen every earlier milestone is merged; else (the milestone it waits for, why not)."""
    ids = [m["id"] for m in c.plan_ms()]
    if not c.plan.get("continueOnOpen"):
        for e in ids[:ids.index(ms)]:
            if not ms_merged(recs, e):
                return e, f"earlier milestone {e} is not merged (the plan has no continueOnOpen)"
    elif not c.plan.get("integration"):  # no integration branch: an earlier milestone's PR into base waits for its reconciled receipt, `needs` or not
        for i in ledger.unresolved(recs):
            if i.get("pr") and i.get("M") in ids[:ids.index(ms)] and not ms_merged(recs, i["M"]):
                return i["M"], f"earlier milestone {i['M']}'s PR {i['pr']} is not merged yet (item {i['id']})"
    return None


def prereq(c, recs, ms):
    b = prereq_block(c, recs, ms)
    return b[1] if b else None


def ready(c, recs, ms):
    """None when milestone ms may start tasks, else why not: it needs tasks, and the ordering rule."""
    if not milestone(c, ms).get("tasks"):
        return f"{ms} has no tasks yet (plan-next)"
    return prereq(c, recs, ms)


def holding(c, recs, ms, t):
    """Every open item that stops the task."""
    task = next((x for x in milestone(c, ms).get("tasks", []) if x["id"] == t), {})
    dropped = ledger.outcome(recs, ms, t) == "dropped"
    return [i for i in ledger.unresolved(recs)
            if (i["kind"] == "credential" and ("build" in i.get("neededBy", ["build"]) or t in i.get("neededBy", [])))  # a missing credential holds back only the steps that need it
            or (i.get("M") == ms and (i.get("T") == t or (dropped and i.get("req") in task.get("covers", []))))]


def task_blocked(c, recs, ms, t):
    """None when no open item stops the task, else the item."""
    return next(iter(holding(c, recs, ms, t)), None)


def runnable(c, recs, scope=None):
    """([(M, T)] that can start now, [(M, T, why)] that cannot). A retry item runs as its target milestone's next gap round."""
    go, wait = [], []
    away = others(c, recs)
    for m in c.plan_ms():
        if scope and m["id"] != scope:
            continue
        why_ms = (f"{m['id']} is {held_text(away[m['id']])}" if m["id"] in away else None) or ready(c, recs, m["id"])
        for t in m.get("tasks", []):
            if task_done(c, recs, m["id"], t["id"]) or ledger.outcome(recs, m["id"], t["id"]) == "dropped":  # a dropped task is left out of the release, never rebuilt
                continue
            why = why_ms
            if not why:
                for need in t.get("needs", []):
                    if not task_met(c, recs, need, m["id"]):
                        why = f"needs {need}, which is not merged into the integration tip"
                        break
            if not why and (i := task_blocked(c, recs, m["id"], t["id"])):
                why = f"open item {i['id']} ({i['kind']})"
            (wait if why else go).append((m["id"], t["id"]) if not why else (m["id"], t["id"], why))
    for i in ledger.unresolved(recs):
        tgt = i.get("retry")
        if not tgt or (scope and tgt != scope) or not milestone(c, tgt):
            continue
        used = ledger.count(recs, "gap", M=tgt)
        gap = f"{tgt}-gap" if used == 0 else f"{tgt}-gap{used + 1}"
        if used >= RETRIES["gap"] or task_done(c, recs, tgt, gap):
            continue  # the rounds are spent (the item stays open), or the round is built and waits for its verification
        why = (f"{tgt} is {held_text(away[tgt])}" if tgt in away else None) or prereq(c, recs, tgt) or next((f"retry {i['id']} waits for {tgt}'s own task {t['id']}" for t in milestone(c, tgt).get("tasks", [])
                                              if not task_done(c, recs, tgt, t["id"]) and not task_blocked(c, recs, tgt, t["id"])), None)
        (wait.append((tgt, gap, why)) if why else go.append((tgt, gap)))
    return go, wait


NEEDS = re.compile(r"\bNeeds?:\s*([^\n]*)", re.I)
RUN_KINDS = ("builder", "setup", "ux", "suite", "conflict", "flaky")  # a failure of the work itself: the run repairs it while its budget lasts, then quarantines and carries it; never an owner question
MS_WIDE = ("verify", "security", "builder")  # an open item of one of these kinds on a milestone, naming no task or requirement, holds the whole milestone (a report-wide failure, spent security rounds, a merge a builder must resolve)
MECHANICAL = ("build", "verify", "drop", "release", "repair", "carry")  # the `ref` of a `run` blocker the script can still act on


def plan_ids(c):
    return {t["id"] for m in c.plan_ms() for t in m.get("tasks", [])} | {m["id"] for m in c.plan_ms()}


def needs_ids(c, text, own=()):
    """The plan task and milestone ids the `Needs:` clause of a text names, own ids left out. [] when there is no clause or any id in it is not the plan's."""
    clause = NEEDS.search(text or "")
    ids = list(dict.fromkeys(re.findall(r"\b(?:T\d+|M\d+[a-z]?)\b", clause.group(1)))) if clause else []
    return [x for x in ids if x not in own] if all(x in plan_ids(c) for x in ids) else []


def wait_of(c, i):
    """The producers (task or milestone ids) an item waits for, else None. A `wait` item names them in `until`. An older `requirement` or `other` item of one task with no `req` and no `retry`
    counts as a wait when its text has a `Needs:` clause that names only plan task or milestone ids (the way the first runs filed "needs X integrated"); prose without that clause stays what it was."""
    if i["kind"] == "wait":
        return [i["until"]] if i.get("until") else []
    if i["kind"] in ("requirement", "other") and i.get("T") and not i.get("req") and not i.get("retry"):
        return needs_ids(c, i.get("what"), own={i["T"], i.get("M")}) or None
    return None


CLOSED = re.compile(r"\b(production release|release to production|delete (?:the )?(?:production )?data|drop (?:the )?(?:table|database)|real secret|accept(?:ing)?\b[^|]{0,80}\b(?:High|Critical)\b)", re.I)
WIDER = re.compile(r"approve (?:the |these )?files in a plan revision|protected path", re.I)  # scope beyond what `widen` allows
BUDGET = re.compile(r"fix rounds? (?:are |is )?spent|rounds? (?:are |is )?spent|budget (?:is )?spent|\bgap round|finish refuses|security round", re.I)  # a spent fix budget: the unfinished fix moves on
FILE_CHECK = re.compile(r"\btest -[fde]\b|\[ -[fde] |\bgit -C \S+ (?:fetch|show|cat-file|ls-tree|rev-parse)\b")  # a credential check that only tests for a file, or reads git state, another repo produces is an artifact check, not a secret


def no_tasks(i):
    """The script's own plan-next item: a milestone without tasks. It waits for an owner-approved plan revision; it is no question, no work and no fix task."""
    return i["kind"] == "plan-next" and bool(i.get("M")) and (i.get("rule") == NO_TASKS or i.get("what") == f"{i['M']} has no tasks yet")


def item_class(c, i):
    """`wait` (a producer's merge clears it), `run` (the retry budget of the work itself is spent), `park` (the run gave up on one task: only the capped milestone waits, a follow-up is recorded),
    `artifact` (a file another repo produces is missing), `owner` (the closed list only: money, a production release, a real secret, accepting a known High or Critical security risk, deleting data, scope beyond `widen`)
    `plan` (a milestone without tasks: it waits for a plan revision, nothing to decide) or `decide` (anything else with options: the run takes the recommended one and records it, see settle_decisions)."""
    if no_tasks(i):
        return "plan"
    if wait_of(c, i) is not None:
        return "wait"
    if i["kind"] in RUN_KINDS:
        return "park" if i.get("escalated") else "run"
    if i["kind"] in OWNER_KINDS or i["kind"] == "paid":
        return "owner"
    if i["kind"] == "credential":
        return "artifact" if FILE_CHECK.search(str(i.get("cmd") or "")) else "owner"
    text = " ".join([str(i.get("what") or ""), *map(str, i.get("options") or [])])
    if CLOSED.search(text) or (WIDER.search(text) and not BUDGET.search(str(i.get("what") or ""))):
        return "owner"
    if any(str(o).strip().lower() != "owner decides" for o in i.get("options") or []):
        return "decide"
    # no real option: a spent fix budget is a follow-up (park), never an owner question; anything else has nothing to take by default
    return "park" if i["kind"] in ("requirement", "verify", "security", "builder", "other") and BUDGET.search(str(i.get("what") or "")) else "owner"


STOPS = ("owner", "decide", "park", "artifact")  # classes only a person (or, for the last three, a later step of the run) clears: the task behind one is blocked
ASKS = ("owner", "decide")  # what still needs an answer: `decide` until `done` settles it, then only `owner`


def repair_task(c, recs, i):
    """The repair task id to run for an open merge-conflict item (a run-class item carrying the conflicting `conflict` paths), else None once its budget is spent: the attempt in flight
    (its task is not accepted yet) is offered again; a new one is numbered per milestone and charged when `start` creates its worktree."""
    tried = [r for r in recs if r["t"] == "attempt" and r.get("kind") == "repair" and r.get("item") == i["id"]]
    if tried and not task_done(c, recs, i["M"], tried[-1]["T"]):
        return tried[-1]["T"]
    if len(tried) >= RETRIES.get(i["kind"], 1):
        return None
    return f"{i['M']}-repair{ledger.count(recs, 'repair', M=i['M']) + 1}"


def item_res(c, recs, i):
    """(class, ref) of an open item as a blocker. A run-class item is never terminal: `repair` while its merge-conflict budget lasts, else `carry` (the step that quarantines it, places it later or escalates it)."""
    cls = item_class(c, i)
    if cls != "run":
        return cls, i["id"]
    return cls, "repair" if i.get("conflict") and i.get("M") and repair_task(c, recs, i) else "carry"


def producers_of(c, recs, m, t):
    """The producers (task and milestone ids) task t of milestone m still waits for: a wait item's `until`, a `needs` task that is not merged into the integration tip, the milestone its ordering waits for."""
    task = next(x for x in milestone(c, m)["tasks"] if x["id"] == t)
    prods = [p for i in holding(c, recs, m, t) for p in wait_of(c, i) or []]
    prods += [n for n in task.get("needs", []) if not task_met(c, recs, n, m)]
    prods += [b[0]] if (b := prereq_block(c, recs, m)) else []
    return list(dict.fromkeys(prods))


def blockers(c, recs, miss):
    """Read-only: what stands between the run and done. {"tasks": {(M, T): (class, ref, why)}, "reqs": {req: (class, ref, why)}, "release": (class, ref, why)}.
    `wait`: a producer's merge clears it (ref = that task or milestone). `run`: the run can do it now (ref `build`, `verify`, `drop`, `release`) or its retries are spent (ref = the item).
    `owner`: only the owner can (ref = the root item, found through `needs`, wait items and milestone order, so one credential counts every task behind it). `miss` is the undelivered requirements."""
    ms_of = {t["id"]: m["id"] for m in c.plan_ms() for t in m.get("tasks", [])}
    open_, memo = ledger.unresolved(recs), {}

    def terminal(res):
        return res[0] in STOPS or (res[0] == "run" and res[1] not in MECHANICAL)

    def ms_root(e):
        if ms_merged(recs, e):
            return None
        for t in milestone(c, e).get("tasks", []):
            if not task_done(c, recs, e, t["id"]) and ledger.outcome(recs, e, t["id"]) != "dropped" and terminal(r := tcls(e, t["id"])):
                return r
        return next(((*item_res(c, recs, i), f"open item {i['id']} ({i['kind']}) on {e}") for i in open_
                     if i.get("M") == e and not i.get("T") and not i.get("req") and i["kind"] in MS_WIDE and item_class(c, i) != "wait"), None)

    def unit_root(p):
        if p not in ms_of:
            return ms_root(p)
        m = ms_of[p]
        if task_done(c, recs, m, p):
            return ms_root(m)
        return r if terminal(r := tcls(m, p)) else None

    def tcls(m, t):
        if (m, t) in memo:
            return memo[(m, t)]
        memo[(m, t)] = ("wait", t, f"{t} waits on itself")  # a cycle in `needs` stops here
        direct = [i for i in holding(c, recs, m, t) if wait_of(c, i) is None]
        prods = producers_of(c, recs, m, t)
        if direct:
            i = min(direct, key=lambda x: item_class(c, x) not in ASKS)
            res = (*item_res(c, recs, i), f"open item {i['id']} ({i['kind']})")
        elif roots := [(p, r) for p in prods if (r := unit_root(p))]:
            root = next((x for x in roots if x[1][0] in STOPS), roots[0])  # the owner's request is the one worth ranking when a builder item is behind the same task
            res = (root[1][0], root[1][1], f"waits for {root[0]}, held by {root[1][2]}")
        elif prods:
            res = ("wait", prods[0], f"waits for {prods[0]} to be merged")
        else:
            res = ("run", "build", "runnable now")
        memo[(m, t)] = res
        return res
    tasks = {(m["id"], t["id"]): tcls(m["id"], t["id"]) for m in c.plan_ms() for t in m.get("tasks", [])
             if not task_done(c, recs, m["id"], t["id"]) and ledger.outcome(recs, m["id"], t["id"]) != "dropped"}
    dropset = set(droppable(c, recs))
    reqs = {}
    for r in miss:
        named = [i for i in open_ if i.get("req") == r]
        covering = [tasks[(m["id"], t["id"])] for m in c.plan_ms() if r in m.get("covers", []) for t in m.get("tasks", []) if (m["id"], t["id"]) in tasks]
        if named:
            i = min(named, key=lambda x: item_class(c, x) not in ASKS)
            mech = i.get("M") and any((i["M"], t["id"]) in dropset and r in t.get("covers", []) for t in milestone(c, i["M"]).get("tasks", []))
            reqs[r] = ("run", "drop", f"{i['id']}: the failing work is dropped") if mech else (*item_res(c, recs, i), f"open item {i['id']} ({i['kind']})")
        elif root := next((x for x in covering if terminal(x)), None):
            reqs[r] = root
        elif covering:
            reqs[r] = next((x for x in covering if x[0] == "wait"), covering[0])
        elif not tasks:
            reqs[r] = ("run", "verify", "built, not verified on the candidate")
        else:  # every task that covers it is built; it waits for the final candidate, which waits for what is still unbuilt
            rest = list(tasks.values())
            reqs[r] = next((x for x in rest if not terminal(x)), rest[0])
    every = list(tasks.values()) + list(reqs.values())
    held = [x for x in every if terminal(x)]
    if not every:
        release = ("run", "release", "every task and requirement is settled")
    elif held and len(held) == len(every):
        release = ("owner", held[0][1], held[0][2])
    else:
        other = next(x for x in every if not terminal(x))
        release = (other[0], other[1], other[2])
    return {"tasks": tasks, "reqs": reqs, "release": release, "terminal": terminal}


def progress_line(c, recs, bl, nreqs, nmiss):
    """One line: tasks accepted, integrated and unbuilt (by class), requirements verified on the candidate, and the owner requests ranked by the tasks behind each."""
    done_ = [(m["id"], t["id"]) for m in c.plan_ms() for t in m.get("tasks", []) if task_done(c, recs, m["id"], t["id"])]
    cls = Counter(x[0] for x in bl["tasks"].values())
    behind = Counter(x[1] for x in bl["tasks"].values() if bl["terminal"](x))
    for i in ledger.unresolved(recs):
        if item_class(c, i) in ASKS:
            behind.setdefault(i["id"], 0)
    ranked = " ".join(f"{k}:{v}" for k, v in sorted(behind.items(), key=lambda kv: (-kv[1], kv[0])))
    return (f"PROGRESS tasks accepted={len(done_)} integrated={sum(1 for m, _ in done_ if ms_merged(recs, m))} unbuilt={len(bl['tasks'])} "
            f"(wait={cls['wait']} run={cls['run']} owner={sum(cls[k] for k in STOPS)}) | requirements verified={nreqs - nmiss}/{nreqs} | owner requests {ranked or 'none'}")


def dependents(c, recs):
    """{producer id: how many unbuilt tasks wait directly for it}."""
    n = Counter()
    for m in c.plan_ms():
        for t in m.get("tasks", []):
            if not task_done(c, recs, m["id"], t["id"]) and ledger.outcome(recs, m["id"], t["id"]) != "dropped":
                n.update(producers_of(c, recs, m["id"], t["id"]))
    return n


def weight_ms(c, dep, mid):
    """Tasks waiting for the milestone or for one of its tasks: what merging it unlocks."""
    return dep[mid] + sum(dep[t["id"]] for t in milestone(c, mid).get("tasks", []))


def gh_json(c, *args):
    """The parsed JSON of a `gh` call, or None when gh is missing or the call fails."""
    try:
        p = subprocess.run(["gh", *args], cwd=c.repo, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        return json.loads(p.stdout) if p.returncode == 0 else None
    except ValueError:
        return None


def reconcile(c):
    """An owner-merged intermediate PR (an open owner-action or verify item that names a PR) is settled by what GitHub says merged: the exact head into the planned base
    resolves it; a verified different head supersedes it; an unverified one opens a verify item; a different base opens an owner-action item for the planned base."""
    for i in [i for i in ledger.unresolved(c.recs(fresh=True)) if i.get("pr") and i["kind"] in ("owner-action", "verify")]:
        v = gh_json(c, "pr", "view", str(i["pr"]), "--json", "state,mergeCommit,headRefOid,baseRefName")
        if not v or v.get("state") != "MERGED":
            continue
        head, base, msha = v.get("headRefOid"), v.get("baseRefName"), (v.get("mergeCommit") or {}).get("oid")
        if not msha:
            continue  # no receipt, no resolve and no unlock without GitHub's merge commit
        planned = i.get("planBase") or i.get("base")
        if base != planned:
            open_item(c, "owner-action", i.get("M"), what=f"PR {i['pr']} merged into {base}, not {planned}: the change still needs {planned}", planBase=planned, options=["Open a replacement PR into " + str(planned), "Accept " + str(base)])
            continue
        reqs = milestone(c, i["M"]).get("covers", []) if i.get("M") else c.plan.get("requirements", [])
        if head == i.get("headSha") or not undelivered(c, c.recs(), reqs, ledger.code_sha(c.repo, head) or "", holdout_digest(c)):
            c.add({"t": "merged", "kind": "pr", "M": i.get("M"), "pr": i["pr"], "headSha": head, "mergeSha": msha})
            c.add({"t": "resolve", "id": i["id"], "evidence": f"PR {i['pr']} merged {head} into {base} as {msha}"})
        else:
            open_item(c, "verify", i.get("M"), what=f"PR {i['pr']} merged head {head}, not the verified {i.get('headSha')}: verify it", pr=i["pr"], headSha=i.get("headSha"), mergedHead=head, base=base, planBase=planned,
                      options=["Run the verifier on the merged head"])  # headSha stays the head that was verified: the merged head needs its own PASS, never its own receipt


SAME = re.compile(r"\bsame (?:choice |decision |question )?as ((?:[a-z]+-)+\d+)", re.I)


def fold(its):
    """Display only: [(head, [folded...])] over the open items, in order. An item folds under an earlier one that names the same (kind, M, req) (a security item never folds under a requirement: answering one must not close the other) or that its text names (`same as <id>`, `same choice as <id>`).
    The ledger keeps every item; `resolve` of a head resolves the ones folded under it."""
    heads, home, key = [], {}, {}
    for i in its:
        ref = SAME.search(i.get("what") or "")
        tgt = home.get(ref.group(1)) if ref else None
        if tgt is None and i.get("M") and i.get("req"):
            tgt = key.get((i["kind"], i["M"], i["req"]))
        if tgt is None:
            heads.append((i, []))
            tgt = i["id"]
            if i.get("M") and i.get("req"):
                key[(i["kind"], i["M"], i["req"])] = tgt
        else:
            next(h for h in heads if h[0]["id"] == tgt)[1].append(i)
        home[i["id"]] = tgt
    return heads


def question_head(h):
    """What is decided, in plain words, naming where it belongs: `M5a (req-5): <what>`. The id (D1, security-80) is only the handle for answering, never the question."""
    scope = " ".join(x for x in (h.get("M"), h.get("T") and f"task {h['T']}", h.get("req") and f"({h['req']})") if x)
    what = h.get("what") or h["id"]
    return (f"{scope}: {what}" if scope and not what.startswith(scope) else what) + wizard_note(h)


WIZARD_RE = re.compile(r"^changes/[A-Za-z0-9._-]+/wizards/[A-Za-z0-9._-]+\.sh$")  # the owner pastes `bash <path>`: no shell metacharacters reach that line


def wizard_note(i):
    """The one command that runs an item's wizard script, appended wherever the item is printed."""
    return f" (run it with: bash {i['wizard']})" if isinstance(i.get("wizard"), str) and WIZARD_RE.match(i["wizard"]) else ""


def question_why(h):
    """Why it blocks, or what waits on it: the item's own `why` (open --why), else what the item names as held."""
    if h.get("why"):
        return h["why"]
    if h.get("T"):
        return f"task {h['T']}{' of ' + h['M'] if h.get('M') else ''} waits for your answer"
    return f"{h['M']} waits for your answer" if h.get("M") else "the run cannot settle this part on its own"


def decisions(c, its):
    """The open questions for the owner: the closed-list and `decide` items as they are, a missing artifact as a self-contained question (`artifact_view`)."""
    recs = c.recs(fresh=True)
    return [artifact_view(c, recs, i) if item_class(c, i) == "artifact" else i for i in its if i["kind"] != "owner-action" and item_class(c, i) in ASKS + ("artifact",)]


def folded_under(c, its, iid):
    return next((f for h, f in fold([i for i in its if i["kind"] != "owner-action" and item_class(c, i) in STOPS]) if h["id"] == iid), [])


RECOMMENDED = re.compile(r"\(recommended\)|^recommended:", re.I)


def rec_first(options):
    """Options with the one the text marks as recommended moved to the front."""
    pick = next((o for o in options if re.search(r"\(recommended\)|^recommended:", o, re.I)), None)
    return ([pick] if pick else []) + [o for o in options if o is not pick]


def holder_of(c, its, p):
    """The open (non-stuck, non-wait) item that holds producer p (a task or milestone id): one naming the task, or its milestone without a task. None when nothing holds it."""
    mid = task_ms(c, p) or p
    return next((i for i in its if i["kind"] != "stuck" and item_class(c, i) != "wait" and (i.get("T") == p or (i.get("M") == mid and not i.get("T")))), None)


def span(ids, order):
    """Milestone ids as ranges of the plan's order: M1-M4b, M6."""
    idx = sorted(order.index(x) for x in ids if x in order)
    out_, k = [], 0
    while k < len(idx):
        j = k
        while j + 1 < len(idx) and idx[j + 1] == idx[j] + 1:
            j += 1
        out_.append(order[idx[k]] if j == k else f"{order[idx[k]]}-{order[idx[j]]}")
        k = j + 1
    return ", ".join(out_)


def sheet(c, o, its, recs=None, miss=None):
    """The decision sheet: (counts, lines). DELIVERED, then one DECISION per folded owner question (numbered, options lettered), RELEASE (owner-action checklist), WAITING, RUN."""
    recs = recs or c.recs(fresh=True)
    reqs = c.plan.get("requirements", [])
    if miss is None:
        miss = undelivered(c, recs, reqs, current_code(c, o), holdout_digest(c))
    order = [m["id"] for m in c.plan_ms()]
    merged = [m for m in order if ms_merged(recs, m)]
    cls = {i["id"]: item_class(c, i) for i in its}
    decide = decisions(c, its)
    ux = unasked(c, its)  # no real option: an owner-only kind is the owner's action, anything else is the run's work (never "Owner decides")
    release = [i for i in its if cls[i["id"]] == "owner" and i["kind"] == "owner-action"] + [i for i in ux if i["kind"] in OWN_WORDS]
    run = [i for i in its if cls[i["id"]] == "run"]
    waits = [f"{i['id']} on {', '.join(wait_of(c, i))}" for i in its if cls[i["id"]] == "wait"]
    bl = blockers(c, recs, miss)
    by_holder = {}
    for (m, t), res in bl["tasks"].items():
        if res[0] == "wait" and (h := holder_of(c, its, res[1])):
            by_holder.setdefault(h["id"], []).append(t)
    waits += [f"{' '.join(ts)} on {h}" for h, ts in by_holder.items()]
    for i in list(decide):  # an old stuck item that only says a task waits on a producer an open item holds is a wait on that item
        w = re.search(r"class wait on ((?:T\d+|M\d+[a-z]?))\b", i.get("what", "")) if i["kind"] == "stuck" and str(i.get("cmd", "")).startswith("blocker:") else None
        if w and (h := holder_of(c, its, w.group(1))):
            decide.remove(i)
            waits.append(f"{i['id']} on {h['id']}")
    lines = [f"DELIVERED: {span(merged, order) + ' integrated, ' if merged else ''}{len(reqs) - len(miss)} of {len(reqs)} requirements verified"]
    groups = [(h, more) for h, more in fold(decide) if real_opts(h)]
    agent = [i for i in ux if i["kind"] not in OWN_WORDS]
    for k, (h, more) in enumerate(groups, 1):
        opts = " | ".join(f"{chr(97 + n)}) {t}" for n, t in enumerate(rec_first(real_opts(h))))
        lines.append(f"DECISION {k} ({h['id']}{', also ' + ', '.join(x['id'] for x in more) if more else ''}): {question_text(h)}{wizard_note(h)} | why it blocks: {question_why(h)} | options: {opts} | refs: {refs_of(h, more)}")
    lines += [f"RELEASE {i['id']}: {i.get('what', '')}{wizard_note(i)}" for i in release]
    lines += [f"AGENT {i['id']}: {i.get('what', '')} | no options were recorded: the run adds them or settles it, nothing for you to choose" for i in agent]
    plans = [i for i in its if cls[i["id"]] == "plan"]
    lines += [f"PLAN {i['id']}: {i.get('what', '')} | waits for an owner-approved plan revision after the ready milestones ship, nothing for you to choose now" for i in plans]
    parks = [i for i in its if cls[i["id"]] == "park"]
    lines += [f"PARKED {i['id']}: {i.get('what', '')} | {i.get('M')} waits, the fix is a follow-up" for i in parks]
    taken = decided_open(recs or c.recs(fresh=True))
    if taken:  # decisions the run took are information, never a question: one summary line, the detail is in decisions.md
        lines.append(decided_summary(c, taken))
    if waits:
        lines.append(f"WAITING {len(waits)}: " + ", ".join(waits))
    if run:
        lines.append(f"RUN {len(run)}: " + ", ".join(i["id"] for i in run))
    plural = lambda n, one, many: f"{n} {one if n == 1 else many}"  # noqa: E731
    named = [plural(len(groups), "question awaiting your answer", "questions awaiting your answer"), plural(len(release), "action only you can take", "actions only you can take"),
             plural(len(agent) + len(run), "item the run still owes", "items the run still owes"), plural(len(waits), "wait on other work", "waits on other work"),
             plural(len(parks), "deferred to a follow-up", "deferred to a follow-up"), plural(len(taken), "decision the run took for you", "decisions the run took for you"), plural(len(plans), "milestone waiting for a plan revision", "milestones waiting for a plan revision")]
    ns = (len(groups), len(release), len(agent) + len(run), len(waits), len(parks), len(taken), len(plans))
    yours, others = [x for x, n in zip(named[:2], ns[:2]) if n], [x for x, n in zip(named[2:], ns[2:]) if n]  # what you must do, then what is not yours
    return (f"({', '.join(yours) or 'nothing needs you'}" + (f"; not yours: {', '.join(others)}" if others else "") + ")", lines)


def decided_summary(c, taken):
    return f"DECIDED {len(taken)} decisions taken, see changes/{c.change}/decisions.md; change one with `answers --change K<n>=<text>` (the n-th decision in that file)"


def decided_open(recs):
    """The `decided` records the owner has not changed yet, in order (the K numbers of the sheet)."""
    changed = {r.get("decided") for r in recs if r["t"] == "answer" and r.get("change")}
    return [r for r in recs if r["t"] == "decided" and r["id"] not in changed]


FOR_LOOP = re.compile(r"\bfor (\w+) in ([^;]+?);\s*do\b")
TEST_PATH = re.compile(r"\btest -[fde] (\S+)")
VERSIONED = re.compile(r"^(.*?)(\d+(?:\.\d+)+)(.*)$")


def art_paths(cmd):
    """The paths a file-existence check tests, `for v in a b; do test -f x-$v.tgz` expanded, `~` as written."""
    cmd = str(cmd or "")
    loop = FOR_LOOP.search(cmd)
    found = []
    for p in (x.strip("\"';") for x in TEST_PATH.findall(cmd)):
        ref = re.compile(r"\$(?:\{%s\}|%s(?!\w))" % ((re.escape(loop.group(1)),) * 2)) if loop else None
        found += [ref.sub(v, p) for v in loop.group(2).split()] if ref and ref.search(p) else [p]
    return found


def near_matches(path):
    """Files in the missing file's folder that share the name before its version (`acme-ui-` for `acme-ui-0.13.0.tgz`), newest version first, a final release before its pre-release builds."""
    d, name = os.path.split(os.path.expanduser(path))
    m = VERSIONED.match(name)
    if not m or not os.path.isdir(d):
        return []
    rows = []
    for f in os.listdir(d):
        fm = VERSIONED.match(f)
        if f != name and fm and fm.group(1) == m.group(1):
            rows.append(((tuple(int(x) for x in fm.group(2).split(".")), not fm.group(3).startswith("-")), f))
    return [f for _, f in sorted(rows, reverse=True)]


def needed_tasks(c, recs, needed):
    """The unbuilt (M, T) a check held back for `needed` (`build` is every task) stops."""
    return [(m["id"], t["id"]) for m in c.plan_ms() for t in m.get("tasks", []) if ("build" in needed or t["id"] in needed)
            and not task_done(c, recs, m["id"], t["id"]) and ledger.outcome(recs, m["id"], t["id"]) != "dropped"]


def artifact_view(c, recs, i):
    """A missing artifact as a question of its own, computed from the check each time the sheet is built (so a file that appeared since is seen): what is missing in plain words (never the shell command),
    which tasks it holds back and why, and lettered options with their consequence, re-pointing to a near match first when one exists."""
    paths = [p for p in art_paths(i.get("cmd")) if not os.path.exists(os.path.expanduser(p))]
    near = {os.path.basename(p): n[:4] for p in paths if (n := near_matches(p))}
    needed = i.get("neededBy") or ["build"]
    held = needed_tasks(c, recs, needed)
    names, where = ", ".join(os.path.basename(p) for p in paths), ((os.path.dirname(paths[0]) or ".") if paths else producer_of(i))
    ids = [t for _, t in held]
    tasks = (f"{len(ids)} task{'s' * (len(ids) != 1)} ({', '.join(ids[:8])}{f' and {len(ids) - 8} more' if len(ids) > 8 else ''})" if ids else f"the {' and '.join(needed)} step")
    what = f"{names} {'are' if len(paths) > 1 else 'is'} missing in {where}" if paths else f"a file another repo produces is not there yet (producer: {where})"
    pairs = "; ".join(f"{next((f for f in fs if VERSIONED.match(f) and not VERSIONED.match(f).group(3).startswith('-')), fs[0])} for {m}" for m, fs in near.items())
    options = ([f"Re-point to what exists: use {pairs}; the run updates the check and the pinned version and builds {tasks} against that version, not the planned one"] if near else []) + [
        f"Provide it: release the producer and put {names or 'the file'} in {where}; then answer this and the run re-checks and builds {tasks}",
        f"Drop {tasks if ids else 'what needs it'} from this release: it ships without {names or 'it'}"]
    options[0] += " (recommended)"
    return {**i, "what": what, "why": f"it holds back {tasks}: {'they' if len(ids) != 1 else 'it'} cannot be built without {names or 'it'}", "options": options, "near": near, "held": held}


def producer_of(i):
    """Who makes the missing file, read from the check's path: the repo folder it names, else unknown."""
    m = re.search(r"(~/[\w./-]+|/[\w./-]+)", str(i.get("cmd") or ""))
    return (os.path.dirname(m.group(1)) or m.group(1)) if m else "unknown (name it in the end message)"


# ---- the decision sheet: who it is for, what it asks, how to answer (references/decision-sheet.md) ----

BERLIN = ZoneInfo("Europe/Berlin")
CODES = re.compile(r"\b(?:requirement|security|credential|stuck|other|verify|suite|builder|release|spec|billing|paid)-\d+\b|\b(?:req|decided|decision|outcome|scenario)-\d+\b|\b[MTFDK]\d+[a-z]?\b|\([^)]*\)")  # diagnostic codes and the parentheses that hold them
OWN_WORDS = ("credential", "billing", "paid", "owner-action")  # kinds that are an action only the owner can take, with or without options


def berlin(ts=None):
    """`Friday 5 December 2026, 2:30 PM CET`: weekday, date and 12-hour time in Europe/Berlin with the CET or CEST label."""
    d = (datetime.fromtimestamp(ts, timezone.utc) if ts else datetime.now(timezone.utc)).astimezone(BERLIN)
    return f"{d:%A} {d.day} {d:%B %Y}, {d.hour % 12 or 12}:{d:%M} {'AM' if d.hour < 12 else 'PM'} {d.tzname()}"


def real_opts(h):
    """The options that are a choice: `Owner decides` is the absence of one."""
    return [str(o) for o in h.get("options") or [] if str(o).strip().lower() != "owner decides"]


def asks(c, its):
    """The questions the owner can answer: folded heads with at least one real option, numbered D1.. everywhere (sheet, chat, answers). The rest is `unasked`."""
    return [(h, more) for h, more in fold(decisions(c, its)) if real_opts(h)]


def unasked(c, its):
    """Heads with no real option: no question can be asked. (owner-only kinds are the owner's action, anything else is work the run owes.)"""
    return [h for h, _ in fold(decisions(c, its)) if not real_opts(h)]


def plan_titles(c):
    """(change title, {milestone id: title}, first outcome) from the approved plan's prose and the intent: the words people wrote, else None. Never invented."""
    text = out(c.repo, "show", f"{c.approved}:{c.plan_arg}") or ""
    h = re.search(r"^#\s+(?:Plan:\s*)?(?!Plan\s*$)(.+)$", text, re.M)
    ms = {m.group(1): m.group(2).strip("*_` ") for m in re.finditer(r"^#{2,5}\s+(?:Milestone\s+)?(M\d+[a-z]?)\b(?:\s+[a-z]+)?\s*[:—–-]\s*(.+)$", text, re.M)}
    intent = out(c.repo, "show", f"{c.approved}:{Path(c.plan_arg).parent / 'intent.md'}") or ""
    o = re.search(r"^\s*-\s*outcome-\d+\s*:\s*(.+)$", intent, re.M)
    return (h.group(1).strip() if h else None), ms, (o.group(1).strip() if o else None)


def project_name(c):
    """The product's name as the plan records it (`product`), else `unknown`; the repository is the folder (`c.root.name`)."""
    return str(c.plan.get("product") or "unknown")


def ms_name(mst, m):
    return f"{m}: {mst.get(m, 'name unknown')}"


def identity_line(c, its=None):
    """`Acme · 2026-11-24-v1-beta · M13: final release check · Friday 5 December 2026, 2:30 PM CET`: the one line that says what a message is about."""
    _, mst, _ = plan_titles(c)
    ms = sorted({i["M"] for i in (its or []) if i.get("M")})
    return " · ".join([project_name(c), c.change, *([", ".join(ms_name(mst, m) for m in ms[:3])] if ms else []), berlin()])


def question_text(h):
    """The question in at most 15 words with no diagnostic code: the item's own `question`, else its `what` without ids and parentheses, cut to 15 words. The full `what` stays visible under it."""
    q = str(h.get("question") or "").strip()
    if not q:
        q = re.sub(r"\s+", " ", CODES.sub("", str(h.get("what") or h["id"]))).strip(" :;,-")
        q = re.split(r"(?<=[.?!])\s", q)[0]
    words = q.split()
    q = " ".join(words[:15]) + ("…" if len(words) > 15 else "")
    return q[:1].upper() + q[1:] if words else "What should the run do next?"


def refs_of(h, more):
    ids = [*(x for x in (h.get("M"), h.get("T"), h.get("req")) if x), *[x["id"] for x in [h, *more]]]
    return ", ".join(dict.fromkeys(ids))


def action_when(i):
    """When an owner action must be done: `Blocked now` (it holds back tasks), before the release PR, before merge or before deploy."""
    need = i.get("neededBy") or []
    if i["kind"] == "credential" and not (need and set(need) <= {"release"}):
        return 0, "Blocked now"
    if need and set(need) <= {"release"}:
        return 1, "Before the release PR"
    if re.search(r"\b(deploy|production|go live|scheduler|cron)\b", str(i.get("what") or ""), re.I):
        return 3, "Before deploy"
    return 2, "Before merge"


def sheet_digest(groups):
    return hashlib.sha1(json.dumps([[h["id"], h.get("options"), h.get("what")] for h, _ in groups], sort_keys=True).encode()).hexdigest()[:8]


def sheet_state(c):
    path = c.root / ".factory" / "state" / f"sheet-revision-{c.change}.json"
    try:
        return path, json.loads(path.read_text())
    except (OSError, ValueError):
        return path, {}


def changed_since(prev, groups):
    """The decisions whose options or text changed, or that are new, since the sheet the owner last saw (empty on a first sheet)."""
    old = prev.get("items") or {}
    now = {h["id"] for h, _ in groups}
    return [h["id"] for h, _ in groups if old and old.get(h["id"]) != sheet_digest([(h, [])])] + [i for i in old if i not in now]


def sheet_md(c, o, its, recs, path=None):
    """The decision sheet as markdown for the owner's review surface (Plannotator): who and what it is for first, then how to answer, the questions (D1.. with lettered options, one recommended when the record has one),
    the owner's actions by urgency, the agent's own work, waits, deferred work and the standing rules. Every answerable line carries its token (`D1-a`) so an annotation on that line maps back to an item (see `parse_annotations`).
    Empty sections are left out; counts name what they count."""
    counts, lines = sheet(c, o, its, recs)
    cls = {i["id"]: item_class(c, i) for i in its}
    groups = asks(c, its)
    title, mst, outcome = plan_titles(c)
    spath, prev = sheet_state(c)
    digest = sheet_digest(groups)
    n = (prev.get("n") or 0) + (0 if prev.get("digest") == digest else 1) if prev else 1
    moved = changed_since(prev, groups)
    dest = Path(path) if path else c.repo / "changes" / c.change / "decision-sheet.md"
    blocked = sorted({i["M"] for h, more in groups for i in [h, *more] if i.get("M")})
    sid = os.environ.get("FACTORY_SESSION") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "unknown"
    last = recs[-1] if recs else {}
    out_ = [f"# {project_name(c)} — {title or c.change} — Decisions needed", ""]
    out_ += ["## Context and status", "",
             f"- **Project:** {project_name(c)}; repository `{c.root.name}`",
                     f"- **Change:** `{c.change}`" + (f" · {', '.join(ms_name(mst, m) for m in blocked[:3])}" if blocked else ""),
             f"- **Sheet:** [{dest}](file://{quote(str(dest))}), revision {n} (`{digest}`)",
             f"- **Origin:** session {sid}; worktree `{c.repo}`",
             f"- **Generated:** {berlin()}",
             f"- **Source:** plan at `{c.approved[:8]}`, ledger up to record {last.get('n', 'unknown')}" + (f" ({berlin(calendar.timegm(time.strptime(last['ts'], '%Y-%m-%dT%H:%M:%SZ')))})" if last.get("ts") else "") + "; status as of generation, not rechecked per item",
             f"- **Delivers:** {outcome or 'unknown (no outcome recorded in intent.md)'}",
             f"- **Needs you:** {counts.strip('()').split('; not yours: ')[0]}"] + ([f"- **Not yours:** {counts.strip('()').split('; not yours: ')[1]}"] if "; not yours: " in counts else [])
    if groups:
        out_ += [f"- **Blocked:** {', '.join(blocked) or 'the release'} wait{'s' * (len(blocked) == 1)} for your answers; the run keeps working on everything else that can move",
                 "- **After your answer:** the run records it and continues; an answer authorizes the described step, it does not prove the step succeeded"]
    if moved:
        out_ += [f"- **Changed since last review:** new or changed: {', '.join(moved)}"]
    out_ += [""]
    approvable = [(k, h) for k, (h, _) in enumerate(groups, 1) if any(RECOMMENDED.search(x) for x in h.get("options", []))]
    if groups:
        first = rec_first(real_opts(groups[0][0]))
        cmd = cmdline(c, "answers", "--choose", "D1=a", "--rev", digest)
        out_ += ["## How to answer", "",
                 "- **Where:** in this session's dialog, by selecting an option line here in Plannotator and commenting, or with the command below",
                 f"- **Command (run in `{c.repo}`):** `{cmd}`",
                 f"- **Example:** `D1=a` picks option a of D1: {first[0].split(' (recommended)')[0][:80]}",
                 f"- **Your own answer:** comment on the question heading (`D1:`) in Plannotator; a letter cannot carry words. The question stays open until it is answered",
                 "- **Revision:** the command refuses an answer made against an older sheet (`--rev`), and names the decision that changed"]
        out_ += ["- **Approving the sheet accepts exactly:** " + (", ".join(f"D{k} option a (recommended)" for k, _ in approvable) if approvable else "nothing: no question carries a recommendation"),
                 "- **Approving does not:** answer a question without a recommendation" + (f" ({', '.join(f'D{k}' for k in range(1, len(groups) + 1) if k not in {a for a, _ in approvable})})" if len(approvable) != len(groups) else "")
                 + ", complete a checklist item, re-approve an earlier decision, merge or deploy", ""]
        out_ += ["## Decisions needed", ""]
        for k, (h, more) in enumerate(groups, 1):
            ro = rec_first(real_opts(h))
            what = str(h.get("what") or "")
            out_ += [f"### D{k}: {question_text(h)}", "", f"- **Why you:** {question_why(h)}"]
            if what and what.lower() != question_text(h).lower():
                out_ += [f"- **Detail:** {question_head(h)}"]
            if h.get("held") is not None:  # a missing artifact: the check stays out of the question and is only here
                out_ += [f"- **Check:** `{h.get('cmd')}`"]
            star = any(RECOMMENDED.search(x) for x in ro)
            if len(ro) == 1:
                out_ += [f"- **D{k}-a** Authorize: {ro[0]}"]
            else:
                out_ += [f"- **D{k}-{chr(97 + j)}**{' (recommended)' if star and j == 0 and not RECOMMENDED.search(t) else ''} {t}" for j, t in enumerate(ro)]
            if not star:
                out_ += [f"- **Recommendation:** none. {h.get('norec') or 'the record names no recommended option, so this needs your explicit answer'}"]
            out_ += [f"- **Next:** you answer; the run applies the chosen option and goes on", f"- **Refs:** {refs_of(h, more)}", ""]
    ux = unasked(c, its)
    mine = [i for i in its if cls[i["id"]] == "owner" and i["kind"] == "owner-action"] + [i for i in ux if i["kind"] in OWN_WORDS]
    theirs = [i for i in its if cls[i["id"]] == "run"] + [i for i in ux if i["kind"] not in OWN_WORDS]
    if mine:
        out_ += ["## Your actions", ""]
        grouped = {}
        for i in sorted(mine, key=lambda i: action_when(i)[0]):
            grouped.setdefault((action_when(i), re.sub(r"\W+", " ", str(i.get("what") or "")).strip().lower()), []).append(i)
        for k, ((when, _), items) in enumerate(grouped.items(), 1):
            i = items[0]
            done_when = "an approved plan revision lists it in ownerDone" if i["kind"] in ("owner-action", "billing") else "the preflight check that failed passes" if i["kind"] == "credential" else "you say it is done"
            out_ += [f"### A{k}: {question_text(i)}", "", "- **Who:** you", f"- **Next:** {i.get('what', '')}{wizard_note(i)}", f"- **When:** {when[1]}", f"- **Done when:** {done_when}", f"- **Refs:** {', '.join(x['id'] for x in items)}", ""]
    if theirs:
        out_ += ["## Agent work remaining", "", "These need no judgment from you. The run does them within its authority.", ""]
        out_ += [f"- **{i['id']}:** {i.get('what', '')}" + (" (no options were recorded, so it cannot be asked: the run adds them or settles it)" if not real_opts(i) and i in ux else "") for i in theirs]
        out_ += [""]
    waits = [ln for ln in lines if ln.startswith("WAITING")]
    if waits:
        out_ += ["## External dependencies", "", f"- **Waiting:** {waits[0].split(': ', 1)[1]}", "- **Unblocks when:** the work it waits on is merged or resolved; nothing for you to choose", ""]
    parks = [i for i in its if cls[i["id"]] == "park"]
    deferred = [(m["id"], d) for m in c.plan_ms() for d in m.get("deferred") or [] if isinstance(d, dict)]
    if parks or deferred:
        out_ += ["## Deferred work", ""]
        out_ += [f"- **{i['id']}:** {i.get('what', '')} (not done: {i.get('M')} waits, the fix is a follow-up)" for i in parks]
        out_ += [f"- **{m}:** {d.get('item')}: {d.get('reason')}" for m, d in deferred]
        out_ += ["- **Deferral is not completion:** each item above is unfinished until its own record says delivered", ""]
    taken = decided_open(recs)
    standing = [r for r in recs if r["t"] in ("decide", "decided") and r.get("standing")]
    prior = [r for r in recs if r["t"] in ("decided", "decide", "answer") and not r.get("standing")]
    if taken or standing or prior:
        out_ += ["## Previous decisions and standing rules", ""]
        out_ += [f"- **Standing rule:** {r.get('what', '')} (recorded {str(r.get('ts', 'date unknown'))[:10]}, {r['id']})" for r in standing]
        if prior:
            link = c.repo / "changes" / c.change / "decisions.md"
            out_ += [f"- **History:** {len(prior)} previous decision{'s' * (len(prior) != 1)} recorded" + (f", see [decisions.md](file://{quote(str(link))})" if link.exists() else "")]
        if taken:
            out_ += [f"- **Taken by the run, change one if you disagree:** {len(taken)} (`answers --change K<n>=<text>`, the n-th decision in decisions.md)"]
        out_ += [""]
    try:
        spath.parent.mkdir(parents=True, exist_ok=True)
        per = {h["id"]: sheet_digest([(h, [])]) for h, _ in groups}
        spath.write_text(json.dumps({"digest": digest, "n": n, "items": per, "shown": digest, "shownItems": per, "order": [h["id"] for h, _ in groups]}))
    except OSError:
        pass
    return "\n".join(out_)


ANNOT = re.compile(r'^## \d+\. (?:\(line \d+\) )?Feedback on: "(.*?)"\n> (.*?)(?=\n\n## |\n\n---|\Z)', re.S | re.M)


def parse_annotations(doc):
    """The owner's answers from `plannotator annotate <file> --json` output: [("D", k, letter, note) | ("K", k, None, text)]. {"decision": "approved"} is [] (the recommended options and every decision stand);
    {"decision": "annotated", "feedback": "# File Feedback ... ## 1. Feedback on: \"<selected text>\"\n> <comment>"} gives one answer per annotation whose selected text carries a token (`D1-b`, `K2-change`);
    an annotation on a question's heading (`D1:`) with a comment is that question's free-text answer."""
    data = doc if isinstance(doc, dict) else json.loads(doc)
    found = []
    for quote, comment in ANNOT.findall(str(data.get("feedback") or "")):
        comment = comment.strip()
        if m := re.search(r"\bD(\d+)-([a-z])\b", quote):
            found.append(("D", int(m.group(1)), m.group(2), comment))
        elif m := re.search(r"\bK(\d+)-change\b", quote):
            found.append(("K", int(m.group(1)), None, comment))
        elif m := re.search(r"\bD(\d+):", quote):
            found.append(("D", int(m.group(1)), None, comment))
        elif m := re.search(r"\bK(\d+):", quote):
            found.append(("K", int(m.group(1)), None, comment))
    return found


def record_answers(groups, taken, answers):
    """(records, changed decisions, answered questions, error). answers: (kind, k, letter, note, surface). The first answer to a question wins: a later one is dropped with a one-line note."""
    add, changed, closed, won = [], [], [], {}
    for kind, k, letter, note, surface in answers:
        if kind == "D" and 1 <= k <= len(groups):
            h, more = groups[k - 1]
            if h["id"] in won:
                print(f"NOTE D{k} ({h['id']}) was answered first from {won[h['id']]}; the {surface} answer is ignored")
                continue
            opts = rec_first(real_opts(h))
            idx = ord(letter) - 97 if letter else None
            if idx is not None and not 0 <= idx < len(opts):
                return add, changed, closed, (f"D{k} has no option {letter}", f"FIX choose one of {', '.join(chr(97 + n) for n in range(len(opts)))}")
            text = opts[idx] if idx is not None else note
            if text.strip().lower() == "owner decides":  # that is the absence of an answer: the item stays open
                return add, changed, closed, (f"D{k} has no real option to choose, so it stays open", f"FIX open it again with real options, or answer in your own words: {{'D{k}': 'text'}}")
            add += [{"t": "answer", "item": h["id"], "option": text, "note": note, "letter": letter, "source": "end-of-goal sheet"}]
            add += [{"t": "resolve", "id": x["id"], "evidence": f"answered by the owner in the end-of-goal sheet: {text}" if x is h else f"folded under {h['id']}"} for x in [h, *more]]
            if text.startswith("Drop "):  # a missing artifact's drop: the tasks it held back are dropped like any other, the release ships without them
                add += [{"t": "dropped", "M": m, "T": t} for m, t in h.get("held", [])]
            won[h["id"]] = surface
            closed.append((h["id"], k, letter, text, surface))
        elif kind == "K" and 1 <= k <= len(taken):
            add.append({"t": "answer", "decided": taken[k - 1]["id"], "change": note, "item": taken[k - 1].get("item"), "source": "end-of-goal sheet"})
            changed.append(f"{taken[k - 1]['id']} -> {note}")
        else:
            return add, changed, closed, (f"{kind}{k} is not on the sheet", "FIX see the current sheet with <sheet>")
    return add, changed, closed, None


def owner_questions(c):
    """Every closed-list owner question is printed once in the chat (the run keeps working). Called by `done` and `items --md`. The Plannotator sheet is a background surface, never waited on.
    What was shown is kept in .factory/state/questions-posted.json."""
    groups = asks(c, [i for i in ledger.unresolved(c.recs(fresh=True)) if not i.get("resolved")])
    if not groups:
        return
    digest = sheet_digest(groups)
    remember_sheet(c, groups)
    path = c.root / ".factory" / "state" / "questions-posted.json"
    try:
        shown = json.loads(path.read_text())
    except (OSError, ValueError):
        shown = {}
    for k, (h, _) in enumerate(groups, 1):
        opts, mark = rec_first(real_opts(h)), any(RECOMMENDED.search(x) for x in h.get("options", []))
        rec = shown.setdefault(h["id"], {})
        if rec.get("chat"):
            continue
        rec["chat"] = True
        if len(opts) < 2:  # one option is an authorization request: a plain line, one letter
            print(f"NOTICE D{k} ({h['id']}): {question_text(h)}{wizard_note(h)} (needs your authorization: {opts[0]}; {question_why(h)})")
            continue
        print(f"QUESTION D{k} ({h['id']}): {question_text(h)}{wizard_note(h)}")
        print(f"  Refs: {refs_of(h, [])}")
        print(f"  Why it blocks: {question_why(h)}")
        print(*[f"  {chr(97 + n)}) {t}" + (" (recommended)" if n == 0 and mark and not RECOMMENDED.search(t) else "") for n, t in enumerate(opts)], sep="\n")
        print(f"  Answer with D{k}=b (your letter). The run keeps working. Record it: {cmdline(c, 'answers', '--choose', f'D{k}=<letter>', '--rev', digest)}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(shown))
    except OSError:
        pass


def stale_answers(c, groups, answers, rev, from_sheet):
    """A one-line reason when an answer addresses a question whose options or text changed since the sheet it was made against (`--rev <digest>`, or for Plannotator's answers the sheet last written), else None.
    The digest of the whole sheet moves after each answer, so the check is per question: the sheet's own digest must be the one last written and every answered question must be unchanged since."""
    _, prev = sheet_state(c)
    rev = rev or (prev.get("shown") if from_sheet else None)
    if not rev or rev == sheet_digest(groups):
        return None
    old = prev.get("shownItems") or {}
    asked = [groups[k - 1][0]["id"] for kind, k, *_ in answers if kind == "D" and 1 <= k <= len(groups)]
    gone = [i for i in old if i not in {h["id"] for h, _ in groups}]
    hit = [i for i in asked if old.get(i) != sheet_digest([(h, []) for h, _ in groups if h["id"] == i])]
    if rev == prev.get("shown") and not hit:
        return None
    return f"the sheet changed since revision {rev} (now {sheet_digest(groups)}): {', '.join(hit or asked or gone) or 'no question is open any more'}"


def remember_sheet(c, groups):
    """Keep the digest and per-question digests of the sheet the owner is shown (chat or file), so a later answer can be checked against it; the revision number only moves when the sheet file is written."""
    path, prev = sheet_state(c)
    digest = sheet_digest(groups)
    if prev.get("shown") != digest:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({**prev, "shown": digest, "order": [h["id"] for h, _ in groups], "shownItems": {h["id"]: sheet_digest([(h, [])]) for h, _ in groups}}))
        except OSError:
            pass


def plural_q(n):
    return f"{n} question{'s' * (n != 1)}"


def cmd_answers(c, o):
    """Record the owner's answers to the end-of-goal sheet, from Plannotator's JSON (`--answers-json FILE`) or the dialog (`--choose "D1=b,D2=a"`, `--change "K1=text"`). An answered question resolves its item (and the ones folded
    under it); a changed decision is recorded and named in the NEXT line for a plan revision. No answers and an approved sheet accept the recommended options."""
    recs = c.recs(fresh=True)
    its = [i for i in ledger.unresolved(recs) if not i.get("resolved")]
    groups, taken = asks(c, its), decided_open(recs)
    digest, answers = sheet_digest(groups), []
    _, prev = sheet_state(c)

    def renumber(k, by_rev):
        """A D number means the question at that place on the sheet the owner saw (stored order), not on today's shorter list: 0 when that question is no longer open."""
        order = prev.get("order") if by_rev and prev.get("shown") == (o.get("rev") or prev.get("shown")) else None
        if not order or k > len(order):
            return k
        return next((n for n, (h, more) in enumerate(groups, 1) if order[k - 1] in [h["id"], *[x["id"] for x in more]]), 0)
    if o.get("answers_json"):
        try:
            doc = json.loads(Path(o["answers_json"]).read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("not an object")
        except (OSError, ValueError) as e:
            return say("ANSWERS", False, f"cannot read {o['answers_json']}: {e}", "FIX pass the file `plannotator annotate <sheet> --json` printed")
        if doc.get("decision") == "approved":
            answers += [("D", k, "a", "approved the sheet: the recommended option", "plannotator") for k, (h, _) in enumerate(groups, 1) if any(RECOMMENDED.search(x) for x in h.get("options", []))]  # only a marked recommendation is accepted
        else:
            answers += [(a[0], renumber(a[1], True) if a[0] == "D" else a[1], *a[2:], "plannotator") for a in parse_annotations(doc)]
    for part in filter(None, re.split(r"[,\s]+", o.get("choose") or "")):
        m = re.fullmatch(r"D?(\d+)=?([a-z])", part) or re.fullmatch(r"([a-z]+(?:-[a-z]+)*-\d+)=([a-z])", part)  # D1=b, or the stable item id: requirement-1=b
        if not m:
            return say("ANSWERS", False, f"{part!r} is not an answer like D1=b", "FIX name the decision number (or its item id) and the option letter, for example --choose D1=b,D2=a")
        k = renumber(int(m.group(1)), bool(o.get("rev"))) if m.group(1).isdigit() else next((n for n, (h, more) in enumerate(groups, 1) if m.group(1) in [h["id"], *[x["id"] for x in more]]), 0)
        if not k:
            return say("ANSWERS", False, (f"question D{m.group(1)} of the sheet you answered is not open any more" if m.group(1).isdigit() else f"item {m.group(1)} is not an open question") + " (answered already, or changed)", f"FIX read the current sheet with {cmdline(c, 'items', '--md')}; nothing was recorded")
        answers.append(("D", k, m.group(2), "", "chat"))
    if o.get("change"):
        m = re.fullmatch(r"K?(\d+)=(.+)", o["change"], re.S)
        if not m:
            return say("ANSWERS", False, f"{o['change']!r} is not K<n>=<text>", "FIX pass --change K1='what you want instead'")
        answers.append(("K", int(m.group(1)), None, m.group(2), "chat"))
    if any(a[0] == "D" and a[1] == 0 for a in answers):
        return say("ANSWERS", False, "a question of the sheet you answered is not open any more (answered already, or changed)", f"FIX read the current sheet with {cmdline(c, 'items', '--md')}; nothing was recorded")
    if bad := stale_answers(c, groups, answers, o.get("rev"), bool(o.get("answers_json"))):  # the sheet the owner answered is not the question that is open now: apply nothing, name what changed
        return say("ANSWERS", False, bad, f"FIX read the current sheet with {cmdline(c, 'items', '--md')} and answer the changed question(s) again; nothing was recorded")
    add, changed, closed, err = record_answers(groups, taken, answers)
    if err:
        return say("ANSWERS", False, err[0], err[1].replace("<sheet>", cmdline(c, "items", "--sheet")))
    if add:
        c.append(lambda _: add)
    nxt = f"NEXT: FIX revise the plan for {len(changed)} changed decision(s): {'; '.join(changed)} (a DECIDED revision, then continue)" if changed else "NEXT: RETRY run `done` again: the answers are in the ledger and the run goes on"
    say("ANSWERS", True, f"{len([a for a in add if a['t'] == 'answer'])} recorded")
    for iid, k, _, text, _ in closed:
        print(f"ACCEPTED D{k} ({iid}): {text}")
    print(f"REMAINING {plural_q(len(groups) - len(closed))} still open" + (": answering does not complete checklist items, re-approve earlier decisions, merge or deploy" if closed else ""))
    print(nxt)
    return 0


def parked(c, o, its, recs=None, miss=None):
    """The PARKED ending: the headline with counts first, then the sheet."""
    counts, lines = sheet(c, o, its, recs, miss)
    print(f"DONE PARKED {len(its)} open {counts}")
    print(f"FOR {identity_line(c, its)}")
    print(*lines, sep="\n")
    ag = asks(c, its)
    n = len(ag)
    remember_sheet(c, ag)
    rev = sheet_digest(ag)
    for h in (x for x in unasked(c, its) if x["kind"] not in OWN_WORDS):  # an item opened with no real option cannot be asked and nobody else owns it: give it options (same flags) so the next `done` can ask
        print(f"NEXT: FIX {h['id']} has no real option: run {open_cmd(c, h['kind'], h.get('M'), h.get('T'), h.get('req'), what=h.get('what') or h['id'], rule=h.get('rule'), options='<the outcome you recommend> (recommended)|<the other real outcome>')} with the real outcomes (it adds them to the open item), then `done` again")
    lead = host("lead") if n else ""
    if n and lead.startswith("LEAD ") and lead != "LEAD none":
        print(f"NEXT: LEAD send D1..D{n} to the lead session {lead[5:]} with SendMessage (each decision self-contained: what, why, options with consequences, recommendation), end the turn, and when its reply arrives run task-step.py answers --choose \"D1=b,...\" --rev {rev} then run `done` again in this session")
    elif n:
        print(f"NEXT: ASK show D1..D{n} in AskUserQuestion dialogs now (one option per letter, recommended first, at most 4 questions per call), then `task-step.py answers --choose \"D1=b,...\" --rev {rev}`, then run `done` again in this session")
    print(f"CONTINUE to continue: /factory:run {c.change}" + (" <your answers, e.g. 1a 3b>" if n else ""))  # answers are asked for only when the sheet has questions
    notice(f"parked with {len(its)} open {counts}", c)
    card("parked", c, f"parked, {len(its)} open")


def items_lines(its):
    for i in its:
        yield (f"ITEM {i['id']} {i['kind']}" + "".join(f" {k}={i[k]}" for k in ("M", "T", "req", "rule", "retry", "pr") if i.get(k))
               + f" {'resolved' if i.get('resolved') else 'open'}: {i.get('what', '')}{wizard_note(i)} | options: " + " | ".join(i.get("options", [])))


def spec_problems(c, base_ref, head, last):
    """The specs/ paths whose change between base_ref and head is not exactly what the owner approved: [] when it is. Only the last milestone may carry the delta's patch (checked line by line);
    a path equal to the owner's approved content passes. ADRs are the integrity check's business."""
    mb = out(c.repo, "merge-base", base_ref, head)
    if not mb:
        return ["no merge base with " + str(base_ref)]
    names = [n for n in (out(c.repo, "diff", "--name-only", "--no-renames", f"{mb}...{head}", "--", "specs") or "").splitlines() if n and not n.startswith("specs/adr/")]
    delta = f"{c.approved}:changes/{c.change}/delta.md"
    return [n for n in names if out(c.repo, "rev-parse", f"{head}:{n}") != out(c.repo, "rev-parse", f"{c.approved}:{n}") and not (last and spec_patch.check(str(c.repo), mb, delta, n, head))]


def release_sha(c, o, ms, final):
    """The local release candidate: --ref, else the integration ref for the release PR, else the milestone's own branch, else HEAD."""
    ref = o.get("ref") or (c.local_ref if final and c.plan.get("integration") and out(c.repo, "rev-parse", "--verify", "--quiet", c.local_ref) else
                           f"refs/heads/milestone/{c.change}-{ms}" if ms and out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{ms}") else "HEAD")
    return out(c.repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


# ---- target, start, pin ----

def cmd_target(c, resume):
    if not resume:
        sweep_say(c, False)  # a new milestone starts: the finished ones leave the disk
    if c.tip_ref().startswith("refs/remotes/"):
        git(c.repo, "fetch", "-q", "--", "origin")
    ref = c.tip_ref()
    sha = out(c.repo, "merge-base", "HEAD", ref) if resume else out(c.repo, "rev-parse", "--verify", ref)
    if not sha:
        return say("TARGET", False, f"cannot resolve {ref}", f"FIX create the integration branch on origin ({c.tgt}) or run `integrate` first, then run target again")
    st = c.state()
    st["target"] = sha
    setup_current(c, st, "TARGET")
    c.save(st)
    return say("TARGET", True, sha)


MANIFESTS = {"package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "uv.lock", "poetry.lock", "pyproject.toml",
             "requirements.txt", "Gemfile.lock", "go.sum", "Cargo.lock", "composer.lock"}


def manifest_fp(repo):
    """The blob ids of the dependency manifests at HEAD: what the plan's setup installs from."""
    tree = out(repo, "ls-tree", "-r", "HEAD") or ""
    return ",".join(sorted(f"{ln.split()[3]}={ln.split()[2]}" for ln in tree.splitlines() if len(ln.split()) >= 4 and Path(ln.split("\t")[-1]).name in MANIFESTS))


def setup_current(c, st, step):
    """Run the plan's setup in the milestone checkout once, and again whenever its dependency manifests changed since (a task added package.json
    after `target` ran): otherwise the gate runs against a missing environment. Caller saves st."""
    if not c.plan.get("setup"):
        return
    fp, have = manifest_fp(c.repo), st.get("setup", {})
    if "milestone" in have and have.get("milestone_fp", fp) == fp:
        return
    if run_setup(c, c.repo, clone_deps(c, c.repo)):
        st.setdefault("setup", {}).update(milestone=untracked_and_tracked(c.repo), milestone_fp=fp)
    else:  # a setup that is not repeatable (a link that exists) or a checkout that is already set up must not halt the run: say so, try again next time; the gate stops on a missing environment
        print(f"{step} NOTE setup `{c.plan['setup']}` failed in the milestone checkout {c.repo}; the gate reports a missing environment and caches nothing")


def cmd_integrate(c):
    """Advance the local integration ref from the recorded target to the milestone head: only if the ref still holds the target (compare-and-swap)."""
    st = c.state()
    old, new = st.get("target"), out(c.repo, "rev-parse", "--verify", f"refs/heads/{c.branch}")
    if not c.plan.get("integration"):
        return say("INTEGRATE", False, "the plan has no integration branch: a milestone's PR goes into base", f"FIX use release-merge --M {c.ms}")
    if not old or not new or git(c.repo, "merge-base", "--is-ancestor", old, new).returncode:
        return say("INTEGRATE", False, f"{c.branch} does not descend from the recorded target {old}", f"FIX run `target` from the milestone worktree, then integrate again")
    recs, tasks, code = c.recs(), milestone(c).get("tasks", []), ledger.code_sha(c.repo, new)
    waiting = [t["id"] for t in tasks if ledger.outcome(recs, c.ms, t["id"]) not in ("accepted", "nochange", "dropped")]
    if waiting or not any(ledger.outcome(recs, c.ms, t["id"]) in ("accepted", "nochange") for t in tasks):  # nothing advances for work that was never accepted
        return say("INTEGRATE", False, f"{c.ms} has no accepted work" + (f" ({', '.join(waiting)} without an outcome)" if waiting else ""), f"FIX finish every task of {c.ms} (or record its outcome), then integrate again")
    holdout = holdout_digest(c)
    why = retained_ok(c, recs, milestone(c), code, holdout)  # every requirement the milestone keeps has its PASS at this code; failed work was dropped and the resulting tree verified
    if why:
        return say("INTEGRATE", False, f"{c.ms}: {why}", f"FIX drop what failed, run the verifier on {c.branch}, save its report, then {cmdline(c, 'verify', c.ms, '--report', '<file>')}")
    if not ledger.latest(recs, "gate", M=c.ms, codeSha=code):
        return say("INTEGRATE", False, f"no passing gate is recorded for {c.ms} at the milestone head's code {code}", f"FIX run {cmdline(c, 'gate', c.ms)} until it prints no FAIL, then integrate again")
    if (milestone(c).get("risky") or milestone(c).get("guards")) and not ledger.verified(recs, "security", code, sec_inputs(c, c.ms)):
        return say("INTEGRATE", False, f"{c.ms} has no security PASS at the milestone head's code {code}", f"FIX run the security review, then {cmdline(c, 'review', c.ms, 'PASS|FAIL', '<rule>')}")
    last = c.plan_ms()[-1]["id"] if c.plan_ms() else None
    if bad := spec_problems(c, old, new, c.ms == last):  # the delta is applied after verification: the exact tree that advances the integration ref is checked here
        return say("INTEGRATE", False, f"{c.ms} changes specs/ beyond the approved delta: {', '.join(bad[:5])}", "OPEN record an open item for the owner (task-step.py open): a spec edit outside the approved delta is never self-approved")
    cur = out(c.repo, "rev-parse", "--verify", "--quiet", c.local_ref)
    if cur is None:  # first milestone: seed the local ref from origin's integration branch at the target
        seed = git(c.repo, "update-ref", c.local_ref, old, "0" * 40)
        cur = old if seed.returncode == 0 else out(c.repo, "rev-parse", "--verify", c.local_ref)
    prev = ledger.latest(c.recs(), "merged", kind="milestone", M=c.ms)
    if prev and prev.get("sha") == cur and cur != old and git(c.repo, "merge-base", "--is-ancestor", cur, new).returncode == 0:
        old = cur  # this milestone's own earlier head: advance it (a spec-only commit after `done` printed DELTA APPLY)
    if cur != old:
        return say("INTEGRATE", False, f"the local integration tip moved to {cur} since {c.ms} was cut from {old}", f"FIX merge the tip into {c.branch}, `target --resume`, run the verifier again and integrate again")
    if git(c.repo, "update-ref", c.local_ref, new, old).returncode:
        return say("INTEGRATE", False, "the compare-and-swap lost a race", f"RETRY integrate: run the same command again")
    c.add({"t": "merged", "kind": "milestone", "M": c.ms, "sha": new})
    rc = say("INTEGRATE", True, f"{c.ms} {old} -> {new}")
    sweep_say(c, False, quiet=True)
    return rc


def run_setup(c, path, cloned=()):
    """True when the plan has no `setup` or it succeeds in `path`. `setup` comes from the owner-approved plan commit (read in Ctx), so running it through the shell adds no new trust.
    cloned: the dependency dirs `clone_deps` placed, handed to the setup as FACTORY_DEPS_CLONED."""
    if not c.plan.get("setup"):
        return True
    if cloned:
        os.environ["FACTORY_DEPS_CLONED"] = ",".join(cloned)
    try:
        return proc(c.plan["setup"], path, sync_timeout())[0] == 0
    finally:
        os.environ.pop("FACTORY_DEPS_CLONED", None)


def ensure_baseline(c, target):
    """(path, None) of the detached baseline worktree at the target with `setup` run (kept when it exists: a detached run may still be using it), else (path, why it failed)."""
    path = c.worktree("baseline")
    if path.exists():
        return path, None
    made = git(c.repo, "worktree", "add", "--detach", "--", str(path), target)
    if made.returncode:
        return path, f"could not create the baseline worktree {path}: {(made.stderr or made.stdout).strip()[:200]}"
    return path, None if run_setup(c, path, clone_deps(c, path)) else f"setup `{c.plan['setup']}` failed in the baseline worktree {path}"


def drop_baseline(c):
    path = c.worktree("baseline")
    if path.exists():
        git(c.repo, "worktree", "remove", "--force", "--", str(path))


def untracked_and_tracked(wt):
    """The `git status --porcelain` lines of a worktree, untracked files included."""
    return [x for x in (out(wt, "status", "--porcelain", "--untracked-files=all") or "").splitlines() if x]


def close_items(c, kinds, task):
    """Resolve the open items of these kinds for this milestone (and task) once the work they name succeeded: the answered retry's end."""
    for i in ledger.unresolved(c.recs(fresh=True)):
        if i["kind"] in kinds and i.get("M") == c.ms and i.get("T") == task:
            c.add({"t": "resolve", "id": i["id"], "evidence": f"{task or c.ms}: the step that failed now succeeds"})


def setup_in(c, st, task, path, cloned=()):
    """Run `setup` in path (cloned: the dependency dirs already placed) and record in the state what it left, so a reuse knows setup finished; False when it fails."""
    if not run_setup(c, path, cloned):
        return False
    st.setdefault("setup", {})[task] = untracked_and_tracked(path)
    c.save(st)
    close_items(c, ("setup",), task)
    return True


def setup_failed(c, task, path):
    n, spent, nxt = budget(c, "setup", c.ms, task, what=f"setup fails for {task}: {c.plan.get('setup')}")
    return say("START", False, f"setup `{c.plan['setup']}` failed in {path}", nxt)


REPAIR_ID = re.compile(r"M\d+[a-z]?-repair\d+")


def open_conflict(c, recs):
    """The open merge-conflict item of this milestone, else None."""
    return next((i for i in ledger.unresolved(recs) if i.get("conflict") and i.get("M") == c.ms and item_class(c, i) == "run"), None)


# ---- worktree lifecycle: nothing a run creates stays on disk once its work is kept in a branch ----

def wt_entries(root):
    """[(path, branch or "", head)] of `git worktree list`, the main checkout first."""
    res = []
    for block in (out(root, "worktree", "list", "--porcelain") or "").split("\n\n"):
        path = branch = head = ""
        for ln in block.splitlines():
            if ln.startswith("worktree "):
                path = ln[9:]
            elif ln.startswith("HEAD "):
                head = ln[5:]
            elif ln.startswith("branch refs/heads/"):
                branch = ln[18:]
        if path:
            res.append((Path(path), branch, head))
    return res


def tracked_dirty(wt, ignore=()):
    """The tracked-file changes of a worktree (untracked files do not count), minus the lines `setup` left; None when status fails."""
    p = git(wt, "status", "--porcelain", "--untracked-files=no")
    if p.returncode:
        return None
    return sorted(set(x for x in p.stdout.splitlines() if x) - set(ignore))


def live_cwds(root):
    """Real working dirs of the detached runs still alive (running or queued) in any checkout's jobs dir: a worktree one of them runs in is in use."""
    live = set()
    for path, _, _ in wt_entries(root):
        jobs = Path(path) / ".factory" / "state" / "jobs"
        for d in jobs.iterdir() if jobs.is_dir() else ():
            try:
                if d.is_dir() and job_state(d)[0] in ("running", "queued"):
                    live.add(os.path.realpath(json.loads((d / "job.json").read_text())["cwd"]))
            except (OSError, ValueError, KeyError):
                pass
    return live


def sweep_worktrees(root, change, current=None, end=False, tasks=True):
    """Remove every worktree of the change whose work a kept branch holds: its HEAD is contained in a milestone branch of the change, the local integration ref or an origin branch
    (its own local branch does not count), and it has no uncommitted tracked changes. A milestone worktree also needs a later milestone to be cut (or `end`), unless its head is in the local
    integration ref and a `merged` record says `integrate` put it there. A plan-revision worktree also goes once a newer decided revision contains it.
    Branch names match the factory's exact shapes (`plan/<slug>`, `plan/<slug>-rev<n>`, `<slug>-M<n>-T<n>`...), never a prefix: another change `<slug>-more` is untouched. A worktree a live lease of another
    session (its milestone), a live detached run (its cwd) or the current checkout uses is kept. `tasks=False` leaves task worktrees alone (a builder may be working in one).
    A milestone or plan worktree is removed without --force (git refuses one with untracked or modified files: it is kept and listed) and only when it sits directly under `<repo>/.worktrees`. The branches are never touched.
    Returns (removed names, [(name, reason)] kept)."""
    base = os.path.realpath(Path(root) / ".worktrees")
    cur = os.path.realpath(current) if current else None
    slug = re.escape(change)
    ms_re, plan_re, task_re = rf"milestone/{slug}-(M\d+[a-z]?(?:-fix)?)", rf"plan/{slug}(?:-rev\d+)?", rf"{slug}-(?:M\d+[a-z]?-)?(?:{TASK_ID}|baseline)"
    mids = sorted({m.group(1) for r in (out(root, "for-each-ref", "--format=%(refname:short)", f"refs/heads/milestone/{change}-*") or "").splitlines()
                   if (m := re.fullmatch(ms_re, r))}, key=lambda x: (int(re.match(r"M(\d+)", x).group(1)), x))
    removed, kept = [], []
    recs = ledger.read(root, change)
    revs = [r["revisionSha"] for r in recs if r.get("t") == "decide" and r.get("revisionSha")]
    live = live_cwds(root)
    me = session_of(current or root)
    for path, br, head in wt_entries(root)[1:]:
        real = os.path.realpath(path)
        if not real.startswith(base + os.sep):
            continue
        mm = re.fullmatch(ms_re, br)
        kind = "milestone" if mm else "plan" if re.fullmatch(plan_re, br) else "task" if re.fullmatch(task_re, br or path.name) else None
        if kind is None or (kind == "task" and not tasks):
            continue
        name = br or path.name
        if real == cur:
            kept.append((name, "it is the current worktree"))
            continue
        if os.path.dirname(real) != base:
            kept.append((name, "it is not directly under .worktrees"))
            continue
        if any(w == real or w.startswith(real + os.sep) for w in live):
            kept.append((name, "a running job uses it"))
            continue
        owner = mm.group(1) if mm else (re.search(r"-(M\d+[a-z]?)-", name) or [None, None])[1]
        lease = ledger.holder(recs, owner) if owner else None
        if lease and lease.get("session") != me:
            kept.append((name, f"{owner} is leased by another live session"))
            continue
        if (dirty := tracked_dirty(path)) is None or dirty:
            kept.append((name, "uncommitted tracked changes" if dirty else "its status cannot be read"))
            continue
        refs = (out(root, "for-each-ref", "--contains", head, "--format=%(refname)", f"refs/heads/milestone/{change}-*", f"refs/factory/{change}/integration", "refs/remotes/origin") or "").split()
        holders = [r for r in refs if r != f"refs/heads/{br}"]
        if kind == "plan" and not holders and any(r != head and git(root, "merge-base", "--is-ancestor", head, r).returncode == 0 for r in revs):
            holders = revs  # a newer decided revision holds this one's work
        if not holders:
            kept.append((name, "its commits are in no milestone, integration or origin branch"))
            continue
        integrated = kind == "milestone" and any(r.get("t") == "merged" and r.get("kind") == "milestone" and r.get("M") == mm.group(1) for r in recs) \
            and git(root, "merge-base", "--is-ancestor", head, f"refs/factory/{change}/integration").returncode == 0
        if kind == "milestone" and not end and not integrated and not any(m != mm.group(1) and (int(re.match(r"M(\d+)", m).group(1)), m) > (int(re.match(r"M(\d+)", mm.group(1)).group(1)), mm.group(1)) for m in mids):
            kept.append((name, "the next milestone is not cut yet"))
            continue
        gone = git(root, "worktree", "remove", *(["--force"] if kind == "task" else []), "--", str(path))
        if gone.returncode:
            kept.append((name, (gone.stderr.strip().splitlines() or ["git refused"])[0][:100]))
        else:
            removed.append(name)
    return removed, kept


def cmd_clean(change, end):
    """`clean <slug> [--end]`: the sweep above, from any worktree of the repo. One line says what went and what stayed, and why."""
    top = out(Path.cwd(), "rev-parse", "--show-toplevel")
    common = out(Path.cwd(), "rev-parse", "--path-format=absolute", "--git-common-dir")
    if not top or not common or not re.fullmatch(r"[A-Za-z0-9._-]+", change):
        return say("CLEAN", False, "run it inside the repo with the change slug", "FIX run `python3 .factory/task-step.py clean <slug>` from a worktree of the repo")
    removed, kept = sweep_worktrees(Path(common).parent, change, top, end)
    return say("CLEAN", True, f"removed {len(removed)}" + (f" ({', '.join(removed)})" if removed else "") + "; kept " + (", ".join(f"{n}: {w}" for n, w in kept) if kept else "none"))


def release_worktree(c, task):
    """An abandoned, superseded or already merged task: drop its checkout, keep its branch. Not when a tracked file is uncommitted. True when it went."""
    wt = c.worktree(task)
    if not wt.exists() or tracked_dirty(wt, c.state().get("setup", {}).get(task, [])):
        return False
    return git(c.repo, "worktree", "remove", "--force", "--", str(wt)).returncode == 0


def sweep_say(c, end, quiet=False):
    """The one CLEAN line; quiet (after `finish` and `integrate`, which run it every time) prints only when something went. Quiet leaves task worktrees alone: a builder may be in one."""
    removed, kept = sweep_worktrees(c.root, c.change, c.repo, end, tasks=not quiet)
    if removed or (kept and not quiet):
        print(f"CLEAN removed {len(removed)}" + (f" ({', '.join(removed)})" if removed else "") + "; kept " + (", ".join(f"{n}: {w}" for n, w in kept) if kept else "none"))


class Tee:
    """Stdout that also remembers what was printed."""
    def __init__(self, real):
        self.real, self.buf = real, []

    def write(self, x):
        self.buf.append(x)
        return self.real.write(x)

    def flush(self):
        self.real.flush()

    def text(self):
        return "".join(self.buf)


def cow_ignored(path):
    """A new worktree of a plan without `setup` copies the ignored build output (node_modules and the like) copy-on-write when worktrunk is installed, so it costs almost nothing on disk. Best effort, never a failure."""
    if shutil.which("wt"):
        try:
            subprocess.run(["wt", "step", "copy-ignored"], cwd=path, capture_output=True, timeout=300)
        except (OSError, subprocess.SubprocessError):
            pass


def install_matches(root, path):
    """True when the main checkout's node_modules is a real install of the lockfile the worktree also has (byte-identical): npm's hidden lockfile (node_modules/.package-lock.json)
    lists the same version for every package the lockfile pins (an optional package may be absent), or pnpm's current lockfile (node_modules/.pnpm/lock.yaml) equals pnpm-lock.yaml.
    A lockfile alone proves nothing: it can name versions the installed tree does not hold. Yarn and bun are not verifiable here, so they never clone."""
    nm = root / "node_modules"
    try:
        lock = root / "package-lock.json"
        if lock.is_file() and (path / "package-lock.json").is_file() and lock.read_bytes() == (path / "package-lock.json").read_bytes():
            data = json.loads(lock.read_text())
            pins, held = data.get("packages"), json.loads((nm / ".package-lock.json").read_text()).get("packages")
            if data.get("lockfileVersion") not in (2, 3) or not isinstance(pins, dict) or not pins or not isinstance(held, dict) or not held:
                return False  # a v1 lockfile has no `packages` map: nothing to compare, never a vacuous match
            return all(held.get(k, {}).get("version") == v.get("version") or (v.get("optional") and k not in held)
                       for k, v in pins.items() if k.startswith("node_modules/") and not v.get("link"))
        lock = root / "pnpm-lock.yaml"
        return lock.is_file() and (path / "pnpm-lock.yaml").is_file() and lock.read_bytes() == (path / "pnpm-lock.yaml").read_bytes() == (nm / ".pnpm" / "lock.yaml").read_bytes()
    except (OSError, ValueError, AttributeError):
        return False


def clone_deps(c, path):
    """Only with `"cloneDeps": true` in the plan. ['node_modules'] when the main checkout's installed, lockfile-verified node_modules was cloned copy-on-write into the new worktree, else []. The clone is staged under a temp name and renamed into place,
    so no partial copy is ever left; a symlinked source, a lockfile that differs, an install that does not match its lockfile, or a failed clone all fall back to the plan's `setup` alone.
    The plan's `setup` still runs afterwards (it may provision more than packages) with FACTORY_DEPS_CLONED=node_modules set, so a setup can skip its install step: `[ -n "$FACTORY_DEPS_CLONED" ] || npm ci`."""
    if c.plan.get("cloneDeps") is not True:  # opt-in: `"cloneDeps": true` in the plan's json block; otherwise today's behaviour exactly
        return []
    root, path = Path(c.root), Path(path)
    src, dst = root / "node_modules", path / "node_modules"
    if os.path.realpath(root) == os.path.realpath(path) or not src.is_dir() or src.is_symlink() or dst.exists() or not install_matches(root, path):
        return []
    tmp = path / f".node_modules.cloning-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    cp = ["cp", "-c", "-R"] if sys.platform == "darwin" else ["cp", "--reflink=always", "-R"]  # =always: where the filesystem cannot clone, fall back instead of silently copying gigabytes
    try:
        if subprocess.run([*cp, str(src), str(tmp)], capture_output=True, timeout=300).returncode == 0:
            os.rename(tmp, dst)
            return ["node_modules"]
    except (OSError, subprocess.SubprocessError):
        pass
    shutil.rmtree(tmp, ignore_errors=True)
    return []


def cmd_start(c, task):
    path, name = c.worktree(task), c.name(task)
    if REPAIR_ID.fullmatch(task) and not (item := open_conflict(c, c.recs())):
        return say("START", False, f"{c.ms} has no open merge-conflict item to repair", "FIX run done again")
    head = out(c.repo, "rev-parse", "--verify", f"refs/heads/{c.branch}")
    if not head:
        return say("START", False, f"cannot resolve {c.branch}", f"FIX create the milestone branch {c.branch} from the target, then run start again")
    if ledger.outcome(c.recs(), c.ms, task) != "dropped" and task_merged(c, c.ms, task, into=c.branch):  # never restart merged work from the milestone head
        return say("START", True, f"{task} already merged into {c.branch}")
    st = c.state()
    if not path.exists():
        reattach = False
        if out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}") is None:
            if git(c.repo, "branch", "--", name, head).returncode:
                return say("START", False, f"git branch {name} failed", f"FIX check `git branch {name}` by hand")
        elif git(c.repo, "merge-base", "--is-ancestor", name, head).returncode:
            reattach = True  # a surviving task branch with its own commits: keep them
        elif git(c.repo, "branch", "-f", "--", name, head).returncode:  # an earlier round's merged (or dropped) branch: restart at the milestone head
            return say("START", False, f"git branch -f {name} failed", f"FIX check `git branch -f {name} {head}` by hand")
        made = git(c.repo, "worktree", "add", "--", str(path), name)
        if made.returncode:
            return say("START", False, f"could not create the worktree {path}: {(made.stderr or made.stdout).strip()[:200]}", "FIX `git worktree prune`, then run start again")
        if not reattach and out(path, "rev-parse", "HEAD") != head:
            return say("START", False, f"{path} HEAD is not the milestone head {head}", f"FIX remove {path} with `git worktree remove` and run start again")
        cloned = clone_deps(c, path)
        if not cloned and not c.plan.get("setup"):  # a plan with its own `setup` decides how dependencies get there (an `ln -s` or `npm ci` must not meet a copy)
            cow_ignored(path)
        if re.search(r"-(?:gap|repair)\d*$", task):  # a later round supersedes the earlier ones: their checkouts go, their branches stay
            for t in [x for x in (c.state().get("tasks") or {}) if x != task and re.search(r"-(?:gap|repair)\d*$", x) and task_done(c, c.recs(), c.ms, x)]:
                release_worktree(c, t)
        if not setup_in(c, st, task, path, cloned):
            return setup_failed(c, task, path)
        if REPAIR_ID.fullmatch(task):  # a new repair attempt: it charges the item's budget
            c.add({"t": "attempt", "kind": "repair", "item": item["id"], "M": c.ms, "T": task, "what": item.get("what", ""), "n": ledger.count(c.recs(), "repair", item=item["id"]) + 1})
        if reattach:
            return say("START", True, f"{task} {path} reattached, its HEAD is {out(path, 'rev-parse', 'HEAD')}, the milestone head is {head}", tail=req_marks(c, task, path))
        card("building", c, f"{c.ms} {task}")
        return say("START", True, f"{task} {path} {head}", tail=req_marks(c, task, path))
    if task not in st.get("setup", {}) and not setup_in(c, st, task, path):  # an earlier start left the worktree behind with a failed setup
        return setup_failed(c, task, path)
    return say("START", True, f"{task} {path} reused, its HEAD is {out(path, 'rev-parse', 'HEAD')}, the milestone head is {head}", tail=req_marks(c, task, path))


def cmd_pin(c, sha):
    if not re.fullmatch(r"[0-9a-f]{7,40}", sha) or not out(c.repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"):
        return say("PIN", False, f"cannot resolve {sha}", "FIX pass the failing test's commit SHA that exists in this repo")
    st = c.state()
    st["pin"] = sha
    c.save(st)
    return say("PIN", True, sha)


def carried_in(c):
    """[`--carried`, ids] when a carry placed tasks of other milestones here: their files belong to this milestone's integrity scope. The plan the script reads still lists them under their own milestone."""
    own = {t["id"] for m in c.plan.get("milestones", []) if m.get("id") == c.ms for t in m.get("tasks", [])}
    moved = [t["id"] for t in milestone(c).get("tasks", []) if t["id"] not in own]
    return ["--carried", ",".join(moved)] if moved else []


def integrity(*args):
    return subprocess.run(["bash", str(HERE / "test-integrity.sh"), *args], capture_output=True, text=True)


def integrity_next(p):
    """(lines to show, the DECIDE or OPEN text test-integrity chose or None): a violation the coordinator can decide, or only the owner can, is not the builder's to retry,
    so it ends the step as the one NEXT: line, and the integrity script's own NEXT: lines are not printed twice."""
    lines = p.stdout.strip().splitlines()
    pick = next((ln[len("NEXT: "):] for ln in lines if re.match(r"NEXT: (?:DECIDE|OPEN)\b", ln)), None)
    return [ln for ln in lines if not ln.startswith("NEXT:")], pick


def merged_names(c):
    return set((out(c.repo, "log", "--first-parent", "--format=%s", "HEAD") or "").splitlines())


# shortcut: a short regex list for vitest/jest, pytest and go; a runner it does not know parses to nothing and the comparison is inconclusive
FAIL_RES = compare.FAIL_RES
failing_ids = compare.failing_ids


def suite_cmd(suite):
    return suite["cmd"]


def glob_re(g):
    """A path glob as a regex: `*` and `?` stay inside one segment, `**/` is any number of directories, a trailing `**` is anything."""
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif g.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            out += "[^/]*" if g[i] == "*" else "[^/]" if g[i] == "?" else re.escape(g[i])
            i += 1
    return re.compile(out)


TEST_FILE = re.compile(r"(?:\.(?:test|spec)\.[^/]+|(?:^|/)test_[^/]+\.py|_test\.(?:py|go)|(?:^|/)(?:tests?|__tests__)/[^/]+)$")


def nearby_tests(wt, changed):
    """Test files for the changed files, for stacks with no related-tests tool: changed tests themselves, plus every tracked test whose
    basename contains a changed source file's stem. Go tests become their package dir. shortcut: stems under 3 chars are skipped, a long
    shared stem over-selects, never under-selects."""
    tracked = [f for f in (out(wt, "ls-files") or "").splitlines() if TEST_FILE.search(f)]
    picked = {f for f in changed if TEST_FILE.search(f) and (wt / f).exists()}
    for f in changed:
        stem = Path(f).stem.split(".")[0]
        if not TEST_FILE.search(f) and len(stem) >= 3 and (wt / f).exists():
            picked |= {t for t in tracked if stem in Path(t).name}
    return sorted({"./" + (str(Path(t).parent) if str(Path(t).parent) != "." else "") if t.endswith("_test.go") else t for t in picked})


# A test title: it/test/describe(<string>) as test-integrity reads it, or a pytest `def test_*` name (its `_` read as `-`, so `test_req_5_x` names req-5).
TITLE = re.compile(r"""^\s*x?(?:it|test|describe)(?:\.\w+)*\s*\(\s*(["'`])((?:\\.|(?!\1).)*)\1|^\s*(?:async\s+)?def (test_\w*)""", re.M)
# An added file a test runner collects (not a conftest, a fixture or a helper under tests/): with the title rule on, one with no title TITLE reads is refused.
RUNNER_FILE = re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$|(?:^|/)test_[^/]*\.py$|_test\.(?:py|go)$")
RUNNERS = "Jest, Vitest and Mocha `it`/`test`/`describe` titles and pytest `def test_` names"


# ---- `.factory/factory.yaml`, read as YAML the way the engine's PyYAML reads it. A parser of the subset config files use, not PyYAML: these scripts are stdlib only ----

YAML_BOOL = {**dict.fromkeys(("true", "True", "TRUE", "yes", "Yes", "YES", "on", "On", "ON"), True),
             **dict.fromkeys(("false", "False", "FALSE", "no", "No", "NO", "off", "Off", "OFF"), False)}  # YAML 1.1, as PyYAML resolves them
YAML_ESC = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "/": "/", " ": " "}


def yaml_scalar(s):
    """A plain scalar as PyYAML resolves it: null, a bool, an int, a float, else the string. Anchors, aliases, tags and other indicators are refused."""
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in YAML_BOOL:
        return YAML_BOOL[s]
    if re.fullmatch(r"[-+]?(?:0|[1-9][0-9_]*)", s):
        return int(s.replace("_", ""))
    if re.fullmatch(r"[-+]?(?:[0-9][0-9_]*)?\.[0-9_]*(?:[eE][-+][0-9]+)?", s) and s.strip("+-") != ".":
        return float(s.replace("_", ""))
    if s[0] in "&*!%@`|>?" or re.search(r":(?:\s|$)", s):
        raise ValueError(f"{s!r} is YAML this script does not read")
    return s


def yaml_quoted(s, i):
    """(the string, the index after it) of the quoted scalar at s[i]."""
    q, j, buf = s[i], i + 1, []
    while j < len(s):
        ch = s[j]
        if ch == q and q == "'" and s[j + 1:j + 2] == "'":
            buf.append("'")
            j += 2
            continue
        if ch == q:
            return "".join(buf), j + 1
        if ch == "\\" and q == '"':
            if s[j + 1:j + 2] not in YAML_ESC:
                raise ValueError(f"the escape {s[j:j + 2]!r} is not read")
            buf.append(YAML_ESC[s[j + 1]])
            j += 2
            continue
        buf.append(ch)
        j += 1
    raise ValueError(f"{s!r} has an unclosed quote (a quoted value over several lines is not read)")


def yaml_flow(s, i):
    """(the list or mapping, the index after it) of the flow collection at s[i], on one line."""
    close = "]" if s[i] == "[" else "}"
    found = [] if close == "]" else {}

    def item(i):
        while i < len(s) and s[i] == " ":
            i += 1
        if i >= len(s):
            raise ValueError(f"{s!r}: a flow collection over several lines is not read")
        if s[i] in "[{":
            return yaml_flow(s, i)
        if s[i] in "'\"":
            return yaml_quoted(s, i)
        j = i
        while j < len(s) and s[j] not in ",]}" and not (s[j] == ":" and s[j + 1:j + 2] in ("", " ", ",", "]", "}")):
            j += 1
        return yaml_scalar(s[i:j].strip()), j

    i += 1
    while True:
        while i < len(s) and s[i] == " ":
            i += 1
        if s[i:i + 1] == close:
            return found, i + 1
        k, i = item(i)
        if close == "}":
            if s[i:i + 1] != ":":
                raise ValueError(f"{s!r}: a flow mapping entry needs `key: value`")
            found[k], i = item(i + 1)
        elif s[i:i + 1] == ":":
            raise ValueError(f"{s!r}: a mapping inside a flow list is not read")
        else:
            found.append(k)
        while i < len(s) and s[i] == " ":
            i += 1
        if s[i:i + 1] == ",":
            i += 1
        elif s[i:i + 1] != close:
            raise ValueError(f"{s!r}: a flow collection over several lines is not read")


def yaml_key(t):
    """(key, the rest of the line) of a `key: value` line, else None."""
    if t[:1] in "'\"":
        k, j = yaml_quoted(t, 0)
        m = re.match(r"\s*:(?:\s+|$)", t[j:])
        return (k, t[j + m.end():].strip()) if m else None
    m = re.match(r"([^\s#'\"\[\]{},:-][^:]*?|-[^\s:][^:]*?)\s*:(?:\s+|$)", t)
    return (yaml_scalar(m[1]), t[m.end():].strip()) if m else None


def yaml_item(t):
    return t == "-" or t.startswith("- ")


class YamlSubset:
    """Block mappings and sequences, one-line flow collections, quoted and plain scalars, `|` and `>` blocks, comments. Anything else raises ValueError, never a guess."""

    def __init__(self, text):
        self.lines, self.i = text.splitlines(), 0

    def peek(self):
        """(indent, content) of the next line with content, else None."""
        while self.i < len(self.lines):
            ln = self.lines[self.i]
            if ln.strip() and not ln.strip().startswith("#"):
                ind = len(ln) - len(ln.lstrip(" "))
                if ln[ind] == "\t":
                    raise ValueError(f"line {self.i + 1}: a tab indents it")
                if ln.rstrip() in ("---", "..."):
                    raise ValueError(f"line {self.i + 1}: several YAML documents are not read")
                return ind, ln[ind:].rstrip()
            self.i += 1
        return None

    def node(self, ind):
        return self.seq(ind) if yaml_item(self.peek()[1]) else self.map(ind)

    def child(self, ind, seq_ok):
        """The block under a `key:` or `-` with nothing after it, else None."""
        p = self.peek()
        return self.node(p[0]) if p and (p[0] > ind or (seq_ok and p[0] == ind and yaml_item(p[1]))) else None

    def seq(self, ind):
        found = []
        while (p := self.peek()) and p[0] == ind and yaml_item(p[1]):
            rest = p[1][1:].lstrip(" ")
            if not rest or rest.startswith("#"):
                self.i += 1
                found.append(self.child(ind, False))
            elif yaml_item(rest) or yaml_key(rest):
                col = ind + len(p[1]) - len(rest)
                self.lines[self.i] = " " * col + rest  # the item's own block starts at its column
                found.append(self.node(col))
            else:
                found.append(self.value(rest, ind))
        return found

    def map(self, ind):
        found = {}
        while (p := self.peek()) and p[0] == ind and not yaml_item(p[1]):
            kv = yaml_key(p[1])
            if not kv:
                raise ValueError(f"line {self.i + 1}: {p[1]!r} is not `key: value`")
            if kv[1] and not kv[1].startswith("#"):
                found[kv[0]] = self.value(kv[1], ind)
            else:
                self.i += 1
                found[kv[0]] = self.child(ind, True)
        return found

    def value(self, rest, ind):
        self.i += 1
        if rest[0] in "|>":
            return self.block(rest, ind)
        if rest[0] in "[{'\"":
            v, j = (yaml_flow if rest[0] in "[{" else yaml_quoted)(rest, 0)
            if rest[j:].strip() and not re.match(r"\s+#", rest[j:]):
                raise ValueError(f"line {self.i}: {rest[j:].strip()!r} after a value")
        else:
            v = yaml_scalar(re.split(r"\s+#", rest, maxsplit=1)[0].strip())
        if (p := self.peek()) and p[0] > ind:
            raise ValueError(f"line {self.i + 1}: unexpected indentation (a plain value over several lines is not read)")
        return v

    def block(self, header, ind):
        m = re.fullmatch(r"([|>])([-+]?)\s*(?:#.*)?", header)
        if not m:
            raise ValueError(f"line {self.i}: the block header {header!r} is not read")
        lines = []
        while self.i < len(self.lines) and (not self.lines[self.i].strip() or len(self.lines[self.i]) - len(self.lines[self.i].lstrip(" ")) > ind):
            lines.append(self.lines[self.i])
            self.i += 1
        body = [ln for ln in lines if ln.strip()]
        if not body:
            return ""
        n = len(body[0]) - len(body[0].lstrip(" "))
        lines = [ln[n:] if ln.strip() else "" for ln in lines]
        trailing = 0
        while lines and not lines[-1]:
            lines.pop()
            trailing += 1
        if m[1] == "|":
            text = "\n".join(lines)
        else:
            text = ""
            for ln in lines:
                text += "\n" if not ln else (" " if text and not text.endswith("\n") else "") + ln
        return text if m[2] == "-" else text + "\n" * (1 + (trailing if m[2] == "+" else 0))


def yaml_subset(text):
    """The document `text` holds, as PyYAML's safe_load returns it (None when empty). ValueError on YAML outside the subset."""
    y = YamlSubset(text)
    content = [i for i, ln in enumerate(y.lines) if ln.strip() and not ln.strip().startswith("#")]
    # one document may open with `---` and close with `...`, as PyYAML reads it; any other marker is a second document
    for i, mark in ((content[:1], "---"), (content[-1:], "...")):
        if i and y.lines[i[0]].rstrip() == mark:
            y.lines[i[0]] = ""
    if (p := y.peek()) is None:
        return None
    doc = y.node(p[0])
    if y.peek() is not None:
        raise ValueError(f"line {y.i + 1}: unexpected indentation")
    return doc


def factory_yaml(c):
    """`.factory/factory.yaml` as a mapping ({} without one): the one reader `start` and `finish` share. A protected path: the builder cannot add a `proves`."""
    if getattr(c, "_factory_yaml", None) is None:
        y = c.repo / ".factory" / "factory.yaml"
        try:
            doc = yaml_subset(y.read_text()) if y.is_file() else {}
        except ValueError as e:
            raise Abort(f"cannot read .factory/factory.yaml: {e}",
                        "FIX write .factory/factory.yaml as plain YAML (mappings, lists, quoted or plain values, | and > blocks; no anchors or tags), commit it, then run the same command again") from e
        c._factory_yaml = doc if isinstance(doc, dict) else {}
    return c._factory_yaml


def task_covers(c, task):
    return next((t.get("covers", []) for m in c.plan_ms() for t in m.get("tasks", []) if t.get("id") == task), [])


def proved_by(c, cwd, head):
    """{requirement id: command} of each `checks:` entry that `proves` it and applies to this change: one with `when:` only when the diff from the approved plan to `head`
    touches that folder (the engine's rule, stepkit/checks.py). One reader, so `start` promises no exemption `finish` would refuse: the change only grows between them."""
    checks = factory_yaml(c).get("checks")
    checks = [x for x in checks if isinstance(x, dict) and isinstance(x.get("command"), str)] if isinstance(checks, list) else []
    changed = (out(cwd, "diff", "--name-only", f"{c.approved}...{head}") or "").splitlines() if any(x.get("when") for x in checks) else []
    found = {}
    for x in checks:
        folder = str(x.get("when") or "").strip("/")
        if not folder or any(p == folder or p.startswith(f"{folder}/") for p in changed):
            for r in x["proves"] if isinstance(x.get("proves"), list) else []:
                found.setdefault(str(r), x["command"])
    return found


def names_requirement(c):
    """The repo opted in to test titles naming their requirement id (`tests: {namesRequirement: true}` in `.factory/factory.yaml`). Off by default: a blueprint rule, not every repo's."""
    tests = factory_yaml(c).get("tests")
    return isinstance(tests, dict) and tests.get("namesRequirement") is True


def under_repair(c, task):
    """The requirements a gap round repairs: each one the milestone covers whose latest verify row FAILed, or an open item of this milestone names. A repair round (a merge conflict) repairs none."""
    if not re.search(r"-gap\d*$", task):
        return []
    m, recs = milestone(c), c.recs()
    last = {r["req"]: r["result"] for r in recs if r["t"] == "verify" and r.get("M") == m.get("id")}
    named = {i["req"] for i in ledger.unresolved(recs) if i.get("req") and c.ms in (i.get("M"), i.get("retry"))}
    return [r for r in m.get("covers", []) if last.get(r) == "FAIL" or r in named]


def req_marks(c, task, wt):
    """START's line per requirement the task covers, or a gap round repairs: proved by a check (no test: a test reading the config as text proves nothing, TEST-2) or a test to name after it."""
    covers = task_covers(c, task) or under_repair(c, task)
    if not covers:
        return []
    proved, named = proved_by(c, wt, "HEAD"), names_requirement(c)
    return [f"REQ {r} proved by the check `{proved[r]}`: write no test for it" if r in proved else f"REQ {r} needs a test" + (f" named {r}" if named else "") for r in covers]


def unnamed_reqs(c, wt, task):
    """(the requirement ids the plan task covers that no title in its added test files names, the added runner files with no title this parser reads), in a repo that opted in
    (names_requirement). Not judged: an id a check that applies to this change `proves`, and a task that added no test file. An added file a runner collects with no title read
    here (another runner, e.g. Go) cannot be checked, so it is refused. An existing test file the task may grow keeps its old titles, so only added files count."""
    covers = task_covers(c, task) if names_requirement(c) else []
    covers = [r for r in covers if r not in proved_by(c, wt, "HEAD")] if covers else []
    base = out(wt, "merge-base", "HEAD", f"refs/heads/{c.branch}") if covers else None
    tests = [f for f in (out(wt, "diff", "--name-only", "--diff-filter=A", f"{base}...HEAD") or "").splitlines() if TEST_FILE.search(f) and (wt / f).is_file()] if base else []
    titles = {f: [m[2] if m[3] is None else m[3].replace("_", "-") for m in TITLE.finditer((wt / f).read_text(errors="replace"))] for f in tests}
    blind = [f for f, ts in titles.items() if not ts and RUNNER_FILE.search(f)]
    seen = [t for ts in titles.values() for t in ts]
    return [r for r in covers if seen and not any(re.search(rf"(?<![A-Za-z0-9]){re.escape(r)}(?!\d)", t) for t in seen)], blind


def hand_back_cmds(c, wt):
    """What `finish` runs: with a `tests.unit` file runner, the task's own changed tests and the nearby tests of each changed source, and `tests.related` only on the sources
    that have none; else as before. Plus every trigger whose glob matches. Each command once. Returns (commands, mode)."""
    base = out(wt, "merge-base", "HEAD", f"refs/heads/{c.branch}")
    changed = [f for f in (out(wt, "diff", "--name-only", f"{base}...HEAD") or "").splitlines() if f] if base else []
    return affected_cmds(c, wt, changed, narrow=True)


def derive_unit(related):
    """The file runner a plan with only `tests.related` implies, so live plans narrow without a revision: `... vitest related <flags> {files}` -> `... vitest run <flags> {tests}`,
    `... jest <flags> --findRelatedTests {files}` -> `... jest <flags> {tests}`. Any other command, or one with anything after {files}, derives nothing. Computed on the fly, never written to the plan."""
    if not isinstance(related, str):
        return None
    if m := re.fullmatch(r"(.*\bvitest) related (.*) \{files\}", related):
        return re.sub(r" --run(?= )", "", f"{m[1]} run {m[2]} {{tests}}")
    if m := re.fullmatch(r"(.*\bjest\b.*?) --findRelatedTests \{files\}", related):
        return f"{m[1]} {{tests}}"
    return None


def affected_cmds(c, wt, changed, narrow=False):
    """(commands, mode) for these changed files: the plan's `tests.related`, else `tests.unit` on the nearby tests, plus every matching trigger; each command once.
    narrow (`finish` only) and a plan with a file runner (`tests.unit`): the task's own changed tests and each changed source's nearby tests go to `unit`, and only the sources
    with no test of their own go to `related` (a repo-wide `related` ran ~40% of the suite per task). Without `tests.unit` nothing narrows: test paths are never fed to `related`."""
    tests = c.plan.get("tests") or {}
    cmds, mode = [], "triggers"
    q = lambda fs: " ".join(shlex.quote(f) for f in fs)  # noqa: E731
    unit = tests.get("unit") or derive_unit(tests.get("related"))
    if narrow and changed and unit:
        own = [f for f in changed if TEST_FILE.search(f)]
        found, bare = set(nearby_tests(wt, own)), []
        for f in changed:
            if TEST_FILE.search(f):
                continue
            hit = nearby_tests(wt, [f])
            found |= set(hit)
            if not hit and (wt / f).exists():
                bare.append(f)
        if found:
            cmds.append(unit.replace("{tests}", q(sorted(found))))
            mode = "nearby tests"
        if bare and tests.get("related"):
            cmds.append(tests["related"].replace("{files}", q(bare)))
            mode = "nearby tests + related" if found else "related"
    elif changed and tests.get("related"):
        cmds.append(tests["related"].replace("{files}", q(changed)))
        mode = "related"
    elif changed and tests.get("unit") and (found := nearby_tests(wt, changed)):
        cmds.append(tests["unit"].replace("{tests}", q(found)))
        mode = "nearby tests"
    for t in tests.get("triggers", []):
        res = [glob_re(g) for g in t["paths"]]
        if any(r.fullmatch(f) for r in res for f in changed) and t["run"] not in cmds:
            cmds.append(t["run"])
    return cmds, mode


# ---- detached runs and checkpoints ----

def jobs_dir(c):
    return c.repo / ".factory" / "state" / "jobs"


def nonce_of(c, name):
    return ledger.count(c.recs(), "flaky", M=c.ms, name=name)


def ck_key(c, name, cmd, side, wt):
    code = ledger.code_sha(c.repo, f"{out(wt, 'rev-parse', 'HEAD')}") if out(wt, "rev-parse", "HEAD") else None
    inputs = ledger.digest(name, cmd, c.plan.get("setup", ""))
    return code, inputs, nonce_of(c, name)


ENV_FAIL = re.compile(r"MODULE_NOT_FOUND|Cannot find module|ModuleNotFoundError|command not found|(?:ENOENT|No such file or directory)[^\n]*node_modules|error while loading shared libraries", re.I)  # the checkout lacks what the plan's setup installs: not a result of the code


def find_checkpoint(c, name, side, code, inputs, nonce):
    """The recorded result of this command at this code, never one that failed for the environment: that is not a result of the code and runs again."""
    return next((r for r in reversed(c.recs()) if r["t"] == "checkpoint" and not r.get("env") and (r.get("suite"), r.get("side"), r.get("codeSha"), r.get("inputHash"), r.get("nonce")) == (name, side, code, inputs, nonce)), None)


def lock_held(path):
    """True while some process holds the flock on `path` (tested by a non-blocking try; a dead holder's lock is gone with it)."""
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def job_state(jobdir):
    """('none'|'queued'|'running'|'done'|'lost', result dict, output). A run is alive exactly while its worker holds the exclusive flock on <jobdir>/live (taken by the launcher before the worker exists and
    inherited by it), so a dead launcher or a reused pid never reads as alive; queued is a live run waiting for the heavy lock and counts as running everywhere."""
    jobdir = Path(jobdir)
    if (jobdir / "result.json").exists():
        return "done", json.loads((jobdir / "result.json").read_text()), (jobdir / "out.txt").read_text() if (jobdir / "out.txt").exists() else ""
    if not (jobdir / "job.json").exists():
        return "none", {}, ""
    if not lock_held(jobdir / "live"):
        return "lost", {}, ""
    return ("queued" if (jobdir / "queued").exists() else "running"), {}, ""


def reap(jobdir):
    """Kill the process group a crashed worker left behind (its suite), before the run starts again."""
    try:
        os.killpg(int((Path(jobdir) / "pgid").read_text()), signal.SIGKILL)
    except (OSError, ValueError):
        pass


def launch_job(jobdir, cmd, cwd, heavy=None, sha=None, timing=None):
    """Start the detached run unless another caller is launching it or it is live. True when this call started it. The launcher takes the `live` lock first and hands the open descriptor to the worker."""
    jobdir = Path(jobdir)
    jobdir.parent.mkdir(parents=True, exist_ok=True)
    claim = open(jobdir.with_name(jobdir.name + ".claim"), "a+")
    try:
        fcntl.flock(claim, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one launcher at a time; a dead one's claim is gone with it
    except BlockingIOError:
        claim.close()
        return False
    try:
        if job_state(jobdir)[0] not in ("none", "lost"):
            return False
        reap(jobdir)
        shutil.rmtree(jobdir, ignore_errors=True)
        jobdir.mkdir(parents=True)
        (jobdir.parent / ".gitignore").write_text("*\n")
        live = os.open(jobdir / "live", os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(live, fcntl.LOCK_EX)
            (jobdir / "job.json").write_text(json.dumps({"cmd": cmd, "cwd": str(cwd), "timeout": TEST_TIMEOUT, "prodEnv": PROD_ENV, "t0": time.time(),
                                                         **({"heavy": heavy} if heavy else {}), **({"sha": sha} if sha else {}), **({"timing": timing} if timing else {})}))
            p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "__job", str(jobdir), str(live)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=(live,))  # its own session: the call's deadline never kills it
        finally:
            os.close(live)  # the worker's copy keeps the lock
        (jobdir / "pid").write_text(str(p.pid))
        return True
    finally:
        claim.close()


def queue_note(c, name=None):
    """' (queued behind <holder>)' or ' (paused: <reason>)' for this repo's waiting heavy runs (of suite `name` when given), else ''."""
    d, notes = jobs_dir(c), []
    for j in sorted(d.iterdir()) if d.is_dir() else ():
        if not j.is_dir() or job_state(j)[0] != "queued":
            continue
        try:
            suite = (json.loads((j / "job.json").read_text()).get("heavy") or {}).get("suite", "")
            mark = json.loads((j / "queued").read_text())
        except (OSError, ValueError):
            continue
        if name is None or suite.startswith(f"{name} "):
            note = f"paused: {mark['reason']}" if mark.get("reason") else f"queued behind {mark.get('behind') or heavy_holder()}"
            if note not in notes:
                notes.append(note)
    return f" ({'; '.join(notes)})" if notes else ""


def checkpoint(c, name, cmd, side, wt, wait=True, launch=True, heavy=False):
    """The ledger checkpoint of `cmd` on this side at this code SHA: read it, else (re)launch the detached run, wait for what is left of the call, and record it. None while it runs.
    launch True starts a run that never started or was lost; "once" (a poll) starts only one that never started, so a poll discovers the missing side and starts it exactly once."""
    code, inputs, nonce = ck_key(c, name, cmd, side, wt)
    if code is None:
        return None
    if (rec := find_checkpoint(c, name, side, code, inputs, nonce)):
        return rec
    jobdir = jobs_dir(c) / ledger.digest(name, side, code, inputs, nonce)[:16]
    state = job_state(jobdir)[0]
    if launch and (state == "none" or (state == "lost" and launch is True)):
        launch_job(jobdir, cmd, wt, {"repo": str(c.repo), "suite": f"{name} {side}"} if heavy else None, sha=out(wt, "rev-parse", "HEAD"),
                   timing={"dir": str(c.root / ".factory" / "state"), "change": c.change, "M": c.ms, "task": getattr(c, "cur_task", None), "digest": jobdir.name, "name": name})
        state = "running"
    while state == "running" and wait and time_left() > 0:  # a queued run returns PENDING at once: waiting out the call for a slot would burn its 475 s
        time.sleep(0.15)
        state = job_state(jobdir)[0]
    state, res, text = job_state(jobdir)
    if state not in ("done", "lost"):
        return None
    if state == "done" and res.get("stale"):  # the checkout moved under the run: no certification, no checkpoint; the next call starts it again
        shutil.rmtree(jobdir, ignore_errors=True)
        return None
    result = "LOST" if state == "lost" else "TIMEOUT" if res["timedOut"] else "PASS" if res["rc"] == 0 else "FAIL"
    ids = dict(compare.diagnostics(text, wt)) if result == "FAIL" else {}
    env = result == "FAIL" and bool(ENV_FAIL.search(text))
    if env:
        shutil.rmtree(jobdir, ignore_errors=True)  # the finished run is not kept either, or the next call would read the same environment failure back
    return c.add({"t": "checkpoint", "suite": name, "side": side, "codeSha": code, "inputHash": inputs, "nonce": nonce, "result": result, "ids": ids, "partial": result == "FAIL" and compare.partial(text),
                  "tail": "\n".join(text.splitlines()[-40:])[-6000:], **({"env": True} if env else {})})


def judge(cand, base):
    """('ok'|'pre'|'fail'|'inconclusive', note): the candidate's failures against the base's, as sub-multisets of full diagnostic identities."""
    if cand["result"] == "PASS":
        return "ok", ""
    if "TIMEOUT" in (cand["result"], base["result"]) or "LOST" in (cand["result"], base["result"]):
        return "inconclusive", "a run timed out, so the failures cannot be compared"
    if base["result"] == "PASS":
        return "fail", ""
    if cand.get("partial") or base.get("partial"):
        return "inconclusive", "the output is a partial failure list (a fail-fast run), so the failures cannot be compared"
    if any(k.startswith(("goname:", "heading:")) for k in cand["ids"]):  # a failure whose output gives only its name (go, jest, playwright) cannot be told from another failure of the same test
        return "inconclusive", "a test failure came with no location or message, so the failures cannot be compared"
    if not cand["ids"] or not base["ids"]:
        return "inconclusive", "no failing test names could be read from the output, so the failures cannot be compared"
    ex = compare.excess(cand["ids"], base["ids"])
    if ex:
        names = [(k.split(":", 1)[1] if k.startswith("test:") else k) + (f" x{n}" if n > 1 else "") for k, n in sorted(ex.items())[:5]]
        return "fail", "new failing tests: " + ", ".join(names)
    return "pre", ""


def check_one(c, name, cmd, cand_wt, base_wt_fn, step, wait=True, launch=True, heavy=False):
    """Run (or read) one command on both sides as needed. Returns (verdict, note, tail) where verdict is ok|pre|fail|pending|inconclusive."""
    cand = checkpoint(c, name, cmd, "candidate", cand_wt, wait, launch, heavy)
    if cand is None:
        return "pending", "", []
    if cand.get("env"):
        return "env", "", cand["tail"].splitlines()
    if cand["result"] == "PASS":
        return "ok", "", []
    bw, why = base_wt_fn()
    if why:
        return "fail", why, cand["tail"].splitlines()
    base = checkpoint(c, name, cmd, "base", bw, wait, launch, heavy)
    if base is None:
        return "pending", "", []
    if base.get("env"):
        return "env", "", base["tail"].splitlines()
    verdict, note = judge(cand, base)
    return verdict, note, cand["tail"].splitlines()


def inconclusive(c, step, name, note, task=None):
    """The one flaky rerun, then an open item of kind `suite`: returns the NEXT: text."""
    n, spent, _ = budget(c, "flaky", c.ms, task, what=note, name=name)
    if spent:
        return f"OPEN {open_cmd(c, 'suite', c.ms, task, what=name + ': ' + note)}"
    return f"RETRY flaky (rerun {n} of {RETRIES['flaky']}): run `{step.lower()}` again, both sides run fresh"


# ---- finish ----

def repair_problems(c, wt):
    """None when the repair worktree holds the integration tip and changed nothing beyond the conflict: a path whose content equals neither the milestone head nor the tip (a resolution, a renumbered file)
    must be one the milestone's tasks own, a conflicting path of the item, or sit beside one. shortcut: the same-folder rule lets a renumbered migration through; tighten it when a family needs more."""
    tip = c.tip_ref()
    if git(wt, "merge-base", "--is-ancestor", tip, "HEAD").returncode:
        return f"does not contain {tip}"
    head = out(c.repo, "rev-parse", f"refs/heads/{c.branch}")
    both = set((out(wt, "diff", "--name-only", head, "HEAD") or "").splitlines()) & set((out(wt, "diff", "--name-only", tip, "HEAD") or "").splitlines())
    owned = [glob_re(g) for t in milestone(c).get("tasks", []) for g in t.get("files", [])]
    paths = (open_conflict(c, c.recs()) or {}).get("conflict", [])
    near = {os.path.dirname(x) for x in paths}
    bad = sorted(f for f in both if f not in paths and os.path.dirname(f) not in near and not any(r.fullmatch(f) for r in owned))
    return f"changes {', '.join(bad[:5])}, which no task of {c.ms} owns and no conflict names" if bad else None


def cmd_finish(c, task):
    c.cur_task = task  # for the timing lines of the runs it starts
    st = c.state()
    if not c.target_ok(st.get("target")):
        return say("FINISH", False, "no valid target SHA recorded (it must be on the integration tip and under HEAD): run `target` first", f"FIX {cmdline(c, 'target', c.ms)}")
    if out(c.repo, "branch", "--show-current") != c.branch:
        return say("FINISH", False, f"run it from the milestone worktree on {c.branch}", f"FIX cd to the milestone worktree on {c.branch} and run finish there")
    wt = c.worktree(task)
    recs = c.recs()
    if not wt.exists() and (task_done(c, recs, c.ms, task) or (ledger.outcome(recs, c.ms, task) is None and f"{MERGE_PREFIX}{c.name(task)}" in merged_names(c))):
        return say("FINISH", True, f"{task} already merged")
    if not wt.exists():
        return say("FINISH", False, f"no worktree {wt}", f"FIX {cmdline(c, 'start', c.ms, task)}")
    if out(wt, "rev-parse", "HEAD") == out(wt, "merge-base", "HEAD", c.branch):  # no commit past the milestone head: the work is already on base
        if dirty := set(untracked_and_tracked(wt)) - set(st.get("setup", {}).get(task, [])):  # only what `setup` left may remain
            return say("FINISH", False, f"{task} uncommitted changes in an empty task: {', '.join(sorted(dirty)[:5])}", f"FIX commit the work in {wt} or remove the files, then run finish again")
        st["tasks"][task] = {"builder": None, "merged": None, "empty": True}
        c.save(st)
        c.add({"t": "nochange", "M": c.ms, "T": task})
        git(c.repo, "worktree", "remove", "--force", "--", str(wt))
        return say("FINISH", True, f"{task} no changes (nothing to merge)")
    if c.revision() != c.approved and git(wt, "merge-base", "--is-ancestor", c.revision(), "HEAD").returncode and cmd_refresh(c):  # a decided revision must reach the task branch first
        return 1
    if REPAIR_ID.fullmatch(task):  # a repair holds the integration tip and a resolved conflict, not one task's files: its own scope check, and the gate runs the suites
        if why := repair_problems(c, wt):
            return say("FINISH", False, f"{task} {why}", f"FIX in {wt}: merge {c.tip_ref()}, resolve the conflicts inside the milestone's files and the conflicting paths, commit, then run finish again")
    elif (p := integrity(str(wt), c.branch, c.plan_arg, "--task", task, *c.flags(st))).returncode:
        shown, pick = integrity_next(p)
        if pick:
            return say("FINISH", False, f"{task} integrity", pick, shown)
        n, spent, nxt = budget(c, "builder", c.ms, task, what=f"{task} fails the integrity check")
        return say("FINISH", False, f"{task} integrity", nxt, shown)
    miss, blind = ([], []) if REPAIR_ID.fullmatch(task) else unnamed_reqs(c, wt, task)
    if blind:
        what = f"{blind[0]} has no test title this script reads (it reads {RUNNERS})"
        n, spent, nxt = budget(c, "builder", c.ms, task, what=f"{task} {what}")
        return say("FINISH", False, f"{task} test names: {what}",
                   nxt if spent else f"RETRY builder (retry {n} of {RETRIES['builder']}): write the tests of {', '.join(blind)} with titles it reads, each naming its requirement id, commit, then run finish again")
    if miss:
        ids = ", ".join(miss)
        n, spent, nxt = budget(c, "builder", c.ms, task, what=f"{task} no test title names {ids}")
        return say("FINISH", False, f"{task} test names: no test title names {ids}",
                   nxt if spent else f"RETRY builder (retry {n} of {RETRIES['builder']}): name a test after each of {ids} in its title, e.g. it(\"{miss[0]}: ...\") or def test_{miss[0].replace('-', '_')}_..., commit, then run finish again")
    cmds, mode = ([], "repair") if REPAIR_ID.fullmatch(task) else hand_back_cmds(c, wt)  # before the merge: the worktree goes after it
    base_fn = lambda: (c.repo, None)  # noqa: E731 - the milestone worktree before the task is the base
    pending = 0
    for cmd in cmds:
        verdict, note, tail = check_one(c, cmd, cmd, wt, base_fn, "FINISH")
        if verdict == "pending":
            pending += 1
        elif verdict == "pre":
            print(f"FINISH tests PRE-EXISTING {cmd}")
            print("\n".join(tail[-10:]))
            st.setdefault("preexisting", []).append(cmd)
        elif verdict == "env":
            return say("FINISH", False, f"{task} tests: {cmd} (the environment lacks something the plan's setup installs; nothing is cached, no retry is spent)", f"FIX run the plan's setup `{c.plan.get('setup')}` in {wt}, then run finish again", tail)
        elif verdict == "inconclusive":
            return say("FINISH", False, f"{task} tests: {cmd} ({note})", inconclusive(c, "FINISH", cmd, note, task), tail)
        elif verdict == "fail":
            n, spent, nxt = budget(c, "builder", c.ms, task, what=f"{task} tests fail: {cmd}")
            return say("FINISH", False, f"{task} tests: {cmd}" + (f" ({note})" if note else ""), nxt, tail)
    if pending:
        print(f"FINISH PENDING {task} {pending} check(s) still running (each has its own 900 s limit)")
        print(f"NEXT: RETRY poll {cmdline(c, 'finish', c.ms, task)}")
        return 3
    if cmds:
        print(f"FINISH tests OK {len(cmds)} commands ({mode})")
    built = out(wt, "rev-parse", "HEAD")
    m = git(c.repo, "merge", "--no-ff", "-q", "-m", f"{MERGE_PREFIX}{c.name(task)}", built)
    if m.returncode:
        git(c.repo, "merge", "--abort")
        n, spent, nxt = budget(c, "conflict", c.ms, task, what=f"{task} does not merge into the milestone")
        return say("FINISH", False, f"{task} merge of {built} failed: {(m.stdout + m.stderr).strip()[:200]}", spent and nxt or f"RETRY conflict (retry {n} of {RETRIES['conflict']}): in {wt} run `git merge {c.branch}` (plan.md conflicts keep both entries), commit, then finish again")
    merged = out(c.repo, "rev-parse", "HEAD")
    st["checked"] = st["checked"] + [built] if built not in st["checked"] else st["checked"]
    st["tasks"][task] = {"builder": built, "merged": merged}
    c.save(st)
    c.add({"t": "accepted", "M": c.ms, "T": task, "codeSha": ledger.code_sha(c.repo, "HEAD"), "builder": built, "merged": merged})
    close_items(c, ("builder", "setup"), task)
    # The work is merged and the branch keeps it: drop the checkout (a full copy of the repo) unless a tracked file is still uncommitted.
    # Untracked files are setup output (node_modules link, markers), never reviewed work, so --force may drop them;
    # an uncommitted tracked edit, or a status that fails, keeps the worktree.
    dirty = tracked_dirty(wt, st.get("setup", {}).get(task, []))  # what `setup` left (a rewritten lockfile) is not reviewed work
    gone = dirty == [] and git(c.repo, "worktree", "remove", "--force", "--", str(wt)).returncode == 0
    rc = say("FINISH", True, f"{task} INTEGRITY OK builder={built} merged={merged}" + (" worktree removed" if gone else ""))
    sweep_say(c, False, quiet=True)
    return rc


# ---- gate ----

def rule_test_id(c):
    return next((t["id"] for t in milestone(c).get("tasks", []) if t.get("ruleTest") is True), None)


def gate_suites(c, st, wait, launch, suites=None):
    """Judge every suite of the plan: returns (bad, pending). Prints one line per suite. Every suite that regresses against the base shares one builder attempt for the round
    (a repair round is one gate on one set of checkpoints), and a poll of the same checkpoints never charges again."""
    bad = pending = 0
    base_fn = lambda: ensure_baseline(c, st["target"])  # noqa: E731
    results = []
    for suite in suites if suites is not None else (c.plan.get("tests") or {}).get("suites", []):
        heavy = suites is None or suite.get("lock") is True  # a full suite or a `lock: true` one takes the heavy lock; a gap round's affected commands do not
        results.append((suite, *check_one(c, suite["name"], suite_cmd(suite), c.repo, base_fn, "GATE", wait, launch, heavy)))
    red = [r[0]["name"] for r in results if r[1] == "fail"]
    charge = None
    if red:
        code = ledger.code_sha(c.repo, "HEAD")
        key = ledger.digest(code, "builder")  # one repair round per candidate, however the suites finish
        recs = c.recs(fresh=True)
        prior = next((r for r in recs if r["t"] == "attempt" and r.get("kind") == "builder" and r.get("round") == key), None)
        if prior:
            n = prior["n"]
        else:
            n = c.append(lambda rs: [{"t": "attempt", "kind": "builder", "M": c.ms, "what": f"gate suites {', '.join(red)} regress against the base", "round": key, "n": ledger.count(rs, "builder", M=c.ms) + 1}])[0]["n"]
        charge = (n, n > RETRIES["builder"])
    for suite, verdict, note, tail in results:
        if verdict == "pending":
            pending += 1
            print(f"GATE tests PENDING {suite['name']}{queue_note(c, suite['name'])}" + ("" if launch is True else f" (not finished or not started: {cmdline(c, 'gate', c.ms, '--suite', suite['name'], '--side', 'candidate')}, base the same way)"))
        elif verdict == "pre":
            print(f"GATE tests PRE-EXISTING {suite['name']}")
        elif verdict == "ok":
            say("GATE tests", True, suite["name"])
        elif verdict == "env":
            bad += say("GATE tests", False, suite["name"] + " (the environment lacks something the plan's setup installs; nothing is cached, no retry is spent)", f"FIX run the plan's setup `{c.plan.get('setup')}` in {c.repo} (`target` does it once), then run gate again", tail)
        elif verdict == "inconclusive":
            bad += say("GATE tests", False, suite["name"] + f" ({note})", inconclusive(c, "GATE", suite["name"], note), tail)
        else:
            n, spent = charge
            nxt = (f"OPEN {open_cmd(c, 'builder', c.ms, what='gate suites ' + ', '.join(red) + ' keep regressing against the base')}" if spent
                   else f"RETRY builder (retry {n} of {RETRIES['builder']}): fix the failing tests in the lines above, commit, then run gate again")
            bad += say("GATE tests", False, suite["name"] + (f" ({note})" if note else ""), nxt, tail)
    return bad, pending


def round_suites(c):
    """([{name, cmd}], why): the tests a gap round's changed files affect (`tests.related`, `tests.unit` on nearby tests, matching triggers), from the revision the verifier last saw to HEAD.
    No commands and a reason when they cannot be known (no round, no verified revision, nothing but run files changed, no test command matches): the caller then runs the full suites."""
    if not ledger.count(c.recs(), "gap", M=c.ms):
        return [], f"{c.ms} has no gap round: `--round` is for the round that follows a verifier FAIL"
    rev = next((r["revision"] for r in reversed(c.recs()) if r["t"] == "verify" and r.get("M") == c.ms and r.get("revision")), None)
    if not rev or git(c.repo, "merge-base", "--is-ancestor", rev, "HEAD").returncode:
        return [], "the revision the verifier saw is not under HEAD"
    changed = [f for f in (out(c.repo, "diff", "--name-only", rev, "HEAD") or "").splitlines() if f and not f.startswith((".factory/", "changes/"))]
    cmds, _ = affected_cmds(c, c.repo, changed) if changed else ([], "")
    return ([{"name": x, "cmd": x} for x in cmds], "") if cmds else ([], "no test command of the plan matches the files the round changed")


def cmd_gate(c, poll=False, rnd=False):
    st = c.state()
    if not c.target_ok(st.get("target")):
        return say("GATE", False, "no valid target SHA recorded (it must be on the integration tip and under HEAD): run `target` first", f"FIX {cmdline(c, 'target', c.ms)}")
    setup_current(c, st, "GATE")
    c.save(st)
    checked = c.checked(st["target"])
    planned = [t["id"] for t in milestone(c).get("tasks", [])]
    if not checked and not (planned and all(st["tasks"].get(t, {}).get("empty") or ledger.outcome(c.recs(), c.ms, t) == "nochange" for t in planned)):
        return say("GATE", False, "no task has passed `finish` yet: git shows no factory-merge commit on the milestone branch", f"FIX {cmdline(c, 'finish', c.ms, 'T<n>')} for a planned task")
    bad = 0
    if checked:  # every planned task empty: nothing was built, so there is nothing to check
        p = integrity(str(c.repo), st["target"], c.plan_arg, "--milestone", c.ms, *c.flags(st), "--checked", ",".join(checked), *carried_in(c))
        shown, pick = integrity_next(p) if p.returncode else ((), None)
        bad = say("GATE integrity", p.returncode == 0, "see the lines below" if p.returncode else "", pick or "FIX the paths the lines below name, then run gate again", shown)
    else:
        say("GATE integrity", True, "every task is empty, nothing to check")
    rt_out = ledger.outcome(c.recs(), c.ms, rule_test_id(c)) if rule_test_id(c) else None
    if (rt := rule_test_id(c)) and not (rt_out in ("accepted", "nochange") or (rt_out is None and (st["tasks"].get(rt, {}).get("empty") or f"{MERGE_PREFIX}{c.name(rt)}" in merged_names(c)))):  # a dropped rule test does not count, whatever git history says
        bad += say("GATE ruletest", False, f"the rule test {rt} is not merged: the guarded readers are not covered without it", f"FIX {cmdline(c, 'start', c.ms, rt)} and finish it")
    narrow, why = round_suites(c) if rnd else (None, "")
    if rnd and not narrow:
        print(f"GATE round: {why}; the full suites run")
    sb, pending = gate_suites(c, st, wait=not poll, launch="once" if poll else True, suites=narrow or None)
    bad += sb
    if not pending and not poll or (poll and not any(job_state(d)[0] in ("running", "queued") for d in (jobs_dir(c).iterdir() if jobs_dir(c).exists() else []))):
        drop_baseline(c)
    if rnd and narrow:  # a gap round gate: integrity and the affected tests only. The receipt, the security rounds and the plan check belong to the final gate
        if not bad and not pending:
            print(f"GATE round OK {len(narrow)} affected command(s); the full suites run once at the final `gate`")
        return 1 if bad else 3 if pending else 0
    if milestone(c).get("risky") or milestone(c).get("guards"):  # guarded data always gets the security review
        rs, cap = reviews(c), SECURITY_CEILING
        fails = sum(1 for *_, res, _ in rs if res == "FAIL")
        numbered = [r[0] for r in rs] == list(range(1, len(rs) + 1))
        at_head = bool(rs) and numbered and rs[-1][1] == out(c.repo, "rev-parse", "HEAD")
        recs_now = c.recs(fresh=True)
        # past the ceiling, the owner's answer "fix round <M>-F" on a security item buys more rounds: a last PASS at HEAD then counts once no security item of this milestone is open
        owner_fix = fails > cap and any(r["t"] == "answer" and str(r.get("option", "")).startswith(f"fix round {c.ms}-F") for r in recs_now) \
            and not any(i["kind"] == "security" and i.get("M") == c.ms for i in ledger.unresolved(recs_now))
        ok = at_head and rs[-1][2] == "PASS" and (fails <= cap or owner_fix)
        # the CARRIED line is a plan.md-only commit after the failing review: the code the review saw is unchanged
        code_same = bool(rs) and out(c.repo, "diff", "--name-only", rs[-1][1], "HEAD") in ("", c.plan_arg)
        held = bool(rs) and any(i["kind"] == "security" and i.get("rule") == rs[-1][3] and not i.get("imported") for i in ledger.unresolved(c.recs(fresh=True)))  # an open security item for the failing rule holds the finding
        carry = bool(rs) and numbered and code_same and rs[-1][2] == "FAIL" and fails == cap + 1 and may_carry(c) and carry_logged(c, rs[-1][3]) and held  # a hand-written CARRIED line is not evidence without the open ledger item
        bad += say("GATE security", ok or carry or held, "carried" if carry else "open security item" if held and not ok else "owner fix round past the ceiling" if ok and fails > cap else "" if ok else f"needs rounds 1..n, at most {cap} FAIL rounds (the ceiling) and a last PASS reviewed at exactly this HEAD, "
                   f"or past the ceiling a last FAIL (code unchanged since, only plan.md differs) whose rule has a CARRIED line (log has {len(rs)} rounds, {fails} FAIL)",
                   f"FIX {cmdline(c, 'review', c.ms, 'PASS|FAIL', '<rule>')} after the security review at HEAD")
    q = subprocess.run([sys.executable, str(HERE / "check-plan.py"), str(c.plan_file), "--approved", c.revision(), "--owner", c.approved], capture_output=True, text=True)
    bad += say("GATE check-plan", q.returncode == 0, "see the lines below" if q.returncode else "", "FIX the plan lines below and run gate again", q.stdout.strip().splitlines() if q.returncode else ())
    if bad:
        return 1
    if pending:
        print(f"GATE PENDING {pending} suite run(s) still going{queue_note(c)}")
        print(gate_wait_next(c))
        return 3
    close_items(c, ("builder",), None)  # a clean gate answers the open builder item of the gate
    c.add({"t": "gate", "M": c.ms, "codeSha": ledger.code_sha(c.repo, "HEAD"), "target": st["target"],
           "baseOid": out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{c.plan['base']}")})  # the receipt `integrate` and `release-merge` require, for the base it compared against
    return 0


def gate_wait_next(c):
    return f"NEXT: RETRY dispatch any runnable builder work first; if nothing is runnable, run {cmdline(c, 'gate', c.ms)} once more (it waits up to ~8 min itself)"


def cmd_gate_launch(c, name, side):
    """gate --suite S --side X: start that one run detached and return (or report the checkpoint it already has)."""
    st = c.state()
    suite = next((s for s in (c.plan.get("tests") or {}).get("suites", []) if s["name"] == name), None)
    if not suite or side not in ("candidate", "base"):
        return say("GATE", False, f"no suite {name!r} in the plan, or the side is not candidate|base", "FIX use a `name` from the plan's tests.suites and --side candidate|base")
    if not c.target_ok(st.get("target")):
        return say("GATE", False, "no valid target SHA recorded: run `target` first", f"FIX {cmdline(c, 'target', c.ms)}")
    wt, why = (c.repo, None) if side == "candidate" else ensure_baseline(c, st["target"])
    if why:
        return say("GATE", False, why, "FIX repair the baseline worktree problem above, then run this command again")
    cmd = suite_cmd(suite)
    ck = checkpoint(c, name, cmd, side, wt, wait=False, launch=True, heavy=True)
    if ck:
        print(f"GATE CHECKPOINT {name} {side} {ck['result']}")
        return 0
    print(f"GATE RUNNING {name} {side} (detached, 900 s limit){queue_note(c, name)}")
    print(gate_wait_next(c))
    return 3


def reviews(c):
    """The milestone's review rounds from the state file, in order: [(round, sha, result, rule)]."""
    return [(r["round"], r["sha"], r["result"], r["rule"]) for r in c.state().get("reviews", [])]


def cmd_review(c, result, rule):
    if result not in ("PASS", "FAIL") or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*|-", rule):
        return say("REVIEW", False, "usage: review ... PASS|FAIL <rule-in-a-few-hyphenated-words>", "FIX run it again with PASS or FAIL and a rule of hyphenated words (`-` on a PASS)")
    cap = milestone(c).get("securityRounds", 1)
    st = c.state()
    done = reviews(c)
    n = len(done) + 1
    fails = sum(1 for *_, res, _ in done if res == "FAIL") + (result == "FAIL")
    sha = out(c.repo, "rev-parse", "HEAD")
    st.setdefault("reviews", []).append({"round": n, "sha": sha, "result": result, "rule": rule})
    c.save(st)  # git-ignored: no commit, so the pushed SHA stays the verified SHA
    code = ledger.code_sha(c.repo, "HEAD")
    c.add({"t": "verify", "M": c.ms, "req": "security", "codeSha": code, "inputHash": sec_inputs(c, c.ms), "digest": None, "result": result, "rule": rule})
    if result == "FAIL":
        c.add({"t": "attempt", "kind": "security", "M": c.ms, "n": fails})
    print(f"SECURITY-REVIEW {c.ms} round={n} sha={sha} result={result} rule={rule}")
    if result == "PASS":
        return say("REVIEW", True, f"round={n} PASS, recorded in the ledger")
    if fails > SECURITY_CEILING:
        nxt = next_milestone(c)
        take = may_carry(c) and carried_once(c, rule)  # a later milestone with tasks can take the rest in as its gap round
        return say("REVIEW", False, f"round={n} FAIL past the ceiling of {SECURITY_CEILING}: the finding becomes an open security item for the rule {rule}; {c.ms}'s other work goes on"
                   + (f" and the rest of the rule is taken into {nxt} as its next gap round" if take else ""),
                   f"OPEN {open_cmd(c, 'security', c.ms, what=rule + ': security review failed past the ceiling' + (f'; the rest goes on in {nxt}' if take else ''), rule=rule, retry=nxt if take else None, options=past_ceiling_options(c, c.ms, rule), why=f'{c.ms} cannot be integrated until the {rule} review passes or you decide')}")
    if fails > cap:
        k = fails - cap
        return say("REVIEW", True, f"round={n} FAIL past securityRounds {cap}: self-grant extra round {k} (ceiling {SECURITY_CEILING}) when the fix stays in the task's own files or "
                   f"{c.ms}'s mayTouch and inside an approved requirement: log `DECIDED {c.ms} security-round-{k}: {rule} (<why>)`, fix at the rule {rule}, review again; otherwise run the OPEN command "
                   f"the next past-the-ceiling FAIL prints, and carry on with `runnable`")
    return say("REVIEW", True, f"round={n} FAIL, fix round {fails} of {cap}: fix at the rule {rule} starting from the rule test, then review again")


# the ids of references/scorers.md (a test keeps the two equal)
SCORERS = {"redundant-test", "test-weakened", "owner-decides-park", "question-not-self-contained", "factory-defect-as-owner-ask", "scope-creep", "gate-workaround", "rework-round"}


def cmd_score(c, o):
    """Best effort (references/scorers.md): a missing or unreadable report, an unknown scorer id or a milestone already scored is logged on the SCORE line and never blocks, parks or fails."""
    p = (c.repo / o["report"]) if o.get("report") and not os.path.isabs(o["report"]) else Path(o.get("report") or "/nonexistent")
    try:
        text = p.read_text()
    except OSError:
        return say("SCORE", True, f"skipped, no report file {o.get('report')}")
    hits = []
    for ln in text.splitlines():
        m = re.match(r"\s*SCORE\s+([a-z][a-z-]*)\s*(?:\|(.*))?$", ln)
        if m and m.group(1) in SCORERS | {"none"}:
            f = [x.strip() for x in (m.group(2) or "").split("|")] + ["", "", ""]
            hits.append({"t": "score", "M": c.ms, "scorer": m.group(1), "task": f[0] if f[0] not in ("", "-") else None, "evidence": f[1][:300], "where": f[2][:200]})
    if not hits:
        return say("SCORE", True, "skipped, the report has no SCORE line")
    hits = [h for h in hits if h["scorer"] != "none"] or hits[:1]
    try:
        new = ledger.append(c.repo, c.change, lambda recs: None if any(r["t"] == "score" and r.get("M") == c.ms for r in recs) else hits)
    except (OSError, ValueError) as e:
        return say("SCORE", True, f"skipped, cannot write the ledger: {e}")
    return say("SCORE", True, f"{c.ms}: " + (", ".join(h["scorer"] for h in new) if new else "already scored"))


def cmd_hardener(c, result, o):
    """The hardener (references/hardener.md): mutation testing on the release candidate's changed files, once, before the PR. `ran --survivors N` records a round: round 1 with survivors
    sends the test-gap list back to the builder once; a later round's survivors are recorded and never block. `skipped --why <reason>` records why it did not run."""
    if result not in ("ran", "skipped"):
        return say("HARDENER", False, "usage: hardener <plan> <M> ran|skipped [--survivors N] [--why text]", "FIX run it again with ran (and --survivors N) or skipped (and --why <reason>)")
    why = (o.get("why") or "").strip()
    if result == "skipped":
        if not why:
            return say("HARDENER", False, "skipped needs --why: the stack has no mutation tool, or the run would take more than about 15 minutes", "FIX run it again with --why <reason>")
        c.add({"t": "hardener", "M": c.ms, "result": "skipped", "why": why[:300]})
        return say("HARDENER", True, f"{c.ms} skipped, recorded in the ledger: {why[:120]}")
    if not re.fullmatch(r"\d+", str(o.get("survivors", ""))):
        return say("HARDENER", False, "ran needs --survivors <n>, the number of mutants that survived in changed code", "FIX run it again with --survivors 0 when none survived")
    survivors = int(o["survivors"])
    rounds = 1 + sum(1 for r in ledger.read(c.repo, c.change) if r["t"] == "hardener" and r.get("M") == c.ms and r.get("result") == "ran")
    c.add({"t": "hardener", "M": c.ms, "result": "ran", "round": rounds, "survivors": survivors, **({"why": why[:300]} if why else {})})
    print(f"HARDENER {c.ms} round={rounds} survivors={survivors}")
    if survivors and rounds == 1:
        return say("HARDENER", True, f"round=1 {survivors} surviving mutants in changed code: send the builder the test-gap list once (new tests only), then run the hardener again on the changed files")
    return say("HARDENER", True, f"round={rounds} {survivors} surviving mutants recorded, not blocking: list them in the final report" if survivors else f"round={rounds} no survivors")


def next_milestone(c):
    """The id of the plan milestone after this one that has tasks, else None."""
    ms = c.plan_ms()
    ids = [m.get("id") for m in ms]
    after = ms[ids.index(c.ms) + 1] if c.ms in ids and ids.index(c.ms) + 1 < len(ms) else None
    return after["id"] if after and after.get("tasks") else None


def may_carry(c):
    """A milestone may carry a finding forward only into an integration branch and only when a later milestone has tasks."""
    return bool(c.plan.get("integration")) and next_milestone(c) is not None


def progress_log(c):
    return out(c.repo, "show", f"HEAD:{c.plan_arg}") or ""


def task_merged(c, ms, t, into=None):
    """True when task t of milestone ms is already merged into the milestone's branch (`into`, else its local or origin branch): the task branch `<slug>-<M>-<T>`
    (local or origin) is the second parent of a merge on that branch's first-parent chain, so a branch just cut from the head does not count; or the 0.14.0 state file
    `.factory/state/<M>.json` lists the task's builder commit as `checked` and that commit is in the branch."""
    into = into or next((r for r in (f"refs/heads/milestone/{c.change}-{ms}", f"refs/remotes/origin/milestone/{c.change}-{ms}") if out(c.repo, "rev-parse", "--verify", "--quiet", r)), None)
    if not into:
        return False
    name = c.name_of(ms, t)
    tip = next((x for x in (out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"), out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}")) if x), None)
    if tip and git(c.repo, "merge-base", "--is-ancestor", tip, into).returncode == 0:
        for ln in (out(c.repo, "rev-list", "--first-parent", "--parents", into) or "").splitlines():
            if tip in ln.split()[2:]:
                return True
    try:
        st = json.loads((c.repo / ".factory" / "state" / f"{ms}.json").read_text())
    except (OSError, ValueError):
        return False
    b = (st.get("tasks", {}).get(t) or {}).get("builder")
    return bool(b) and b in st.get("checked", []) and git(c.repo, "merge-base", "--is-ancestor", b, into).returncode == 0


def git_import(c, recs, first=True):
    """Records for the milestones merged outside the ledger (a plan already in flight under 0.14.0, or a PR merged by its owner): the merged record, an accepted record per task and
    a verify PASS per covered requirement at the merged code, all marked `imported`. The test is the one goal-brief's done_why uses (ledger.git_merged); the first import
    also takes the progress log's merge line or last SHIPPED entry and the tasks merged into their milestone branch. A milestone whose branch is not merged is never imported."""
    log, found, holdout = progress_log(c) if first else "", [], None
    for m in c.plan_ms():
        mid = m["id"]
        for t in m.get("tasks", []) if first else []:  # a task merged into its milestone branch is done, whether or not the milestone is
            if not ledger.outcome(recs, mid, t["id"]) and task_merged(c, mid, t["id"]):
                tip_ = out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{c.name_of(mid, t['id'])}") or out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{c.name_of(mid, t['id'])}")
                found.append({"t": "accepted", "M": mid, "T": t["id"], "codeSha": ledger.code_sha(c.repo, tip_) if tip_ else None, "imported": True})
        if ms_merged(recs, mid):
            continue
        branch = f"milestone/{c.change}-{mid}"
        why, tip = ledger.git_merged(c.repo, c.change, branch, c.plan.get("integration"), c.plan["base"])
        if not why and first and ledger.logged_merge(c.repo, log, mid, tip, ["HEAD", c.tip_ref()]):
            tip = tip or out(c.repo, "rev-parse", "--verify", "--quiet", c.tip_ref())
        elif not why:
            continue
        code = ledger.code_sha(c.repo, tip) if tip else None
        holdout = holdout_digest(c) if holdout is None else holdout
        found.append({"t": "merged", "kind": "milestone", "M": mid, "sha": tip, "imported": True})
        found += [{"t": "accepted", "M": mid, "T": t["id"], "codeSha": code, "imported": True} for t in m.get("tasks", []) if not ledger.outcome(recs, mid, t["id"]) and not any(f["t"] == "accepted" and f["M"] == mid and f["T"] == t["id"] for f in found)]
        found += [{"t": "verify", "M": mid, "req": r, "codeSha": code, "inputHash": req_inputs(c, r), "digest": holdout, "result": "PASS", "imported": True} for r in m.get("covers", [])]
    return found


def carried_lines(c):
    """[(from, to, rule)] of every CARRIED line in the committed progress log."""
    return re.findall(r"^(?:\d\d:\d\d )?CARRIED (M\d+[a-z]?) -> (M\d+[a-z]?): ([a-z0-9]+(?:-[a-z0-9]+)*):", progress_log(c), re.M)


def times_carried(c, rule):
    return sum(1 for *_, r in carried_lines(c) if r == rule)


def carried_once(c, rule):
    """True when the rule may still be carried: it has been carried fewer than twice, else its next ceiling parks."""
    return times_carried(c, rule) < 2


def carry_logged(c, rule):
    """The gate's check: this milestone has its CARRIED line for the rule, and the rule has been carried at most twice."""
    return any(f == c.ms and r == rule for f, _, r in carried_lines(c)) and times_carried(c, rule) <= 2


def cmd_carried(c):
    log = progress_log(c)
    open_ = [(f, t, r) for f, t, r in carried_lines(c) if t == c.ms and not re.search(rf"^(?:\d\d:\d\d )?RESOLVED {c.ms} {re.escape(r)}\b", log, re.M)]
    for f, t, r in open_:
        print(f"CARRIED-OPEN {f} -> {t}: {r}")
    return say("CARRIED", True, f"{len(open_)} open for {c.ms}" if open_ else "none")


def cmd_status(c):
    st = c.state()
    merged = ",".join(f"{t}:{v['merged'] or 'empty'}" for t, v in st["tasks"].items())
    derived = ",".join(c.checked(st["target"])) if c.target_ok(st.get("target")) else ""
    holder = heavy_holder(None)
    return say("STATE", True, f"{c.ms} target={st['target']} pin={st.get('pin')} checked={derived} merged={merged}" + (f" heavy={holder}" if holder else "") + queue_note(c))


# ---- ledger commands ----

def split_opts(text):
    return [x.strip() for x in str(text or "").split("|") if x.strip()]


def cmd_open(c, o):
    kind = o.get("kind")
    if kind not in KINDS:
        return say("OPEN", False, f"--kind must be one of {', '.join(sorted(KINDS))}", f"FIX run open again with a kind from the list")
    if o.get("M") and not milestone(c, o["M"]):
        return say("OPEN", False, f"{o['M']} is not a milestone of the plan", "FIX name a milestone of the approved plan, or leave --M out")
    if o.get("retry") and not milestone(c, o["retry"]):
        return say("OPEN", False, f"--retry {o['retry']} is not a milestone of the plan", "FIX name a milestone of the approved plan")
    w = o.get("wizard")
    wdir = (c.repo / f"changes/{c.change}/wizards").resolve()
    if w and not (WIZARD_RE.match(w) and Path(w).parent == Path(f"changes/{c.change}/wizards") and (c.repo / w).is_file()
                  and not (c.repo / w).is_symlink() and (c.repo / w).resolve().parent == wdir and kind in ("owner-action", "credential")):
        return say("OPEN", False, f"--wizard {o['wizard']} must be an existing changes/{c.change}/wizards/<item-id>.sh on an owner-action or credential item", f"FIX open the item, write the wizard from .factory/wizard.sh as <item-id>.sh, then run the same open again with --wizard")
    opts_ = split_opts(o.get("options"))
    real = [x for x in opts_ if x.lower() != "owner decides"]
    q = str(o.get("question") or "").strip()
    if len(real) > 3:
        return say("OPEN", False, f"{len(real)} options: a question has two or three real options", "FIX cut it to the two or three outcomes that are really available, the recommended one first, or split it into separate questions")
    if q and (len(q.split()) > 15 or CODES.search(q) or len(real) < 2):
        return say("OPEN", False, "--question must be at most 15 words, with no ids or codes in it, and needs two or three real options", "FIX put ids in --what, keep the question plain, or leave --question out and give a single path as an owner-action")
    if o.get("norec") and any(RECOMMENDED.search(x) for x in real):
        return say("OPEN", False, "--norec says why there is no recommendation, but an option is marked (recommended)", "FIX drop --norec or the (recommended) mark")
    extra = {k: o[k] for k in ("cmd", "pr", "check", "until", "why", "wizard", "question", "norec") if o.get(k)}
    if kind == "wait":
        if not (task_ms(c, o.get("T")) and o.get("until") in plan_ids(c) and o["until"] != o["T"]):
            return say("OPEN", False, "--kind wait needs --T <a task of the plan> and --until <another task or a milestone of the plan>", "FIX name the waiting task and the producer whose merge it waits for")
        o["M"] = o.get("M") or task_ms(c, o["T"])
        o.setdefault("what", f"{o['T']} waits for {o['until']} to be merged")
    elif o.get("until"):
        return say("OPEN", False, "--until belongs to --kind wait", f"FIX use --kind wait --T <task> --until {o['until']}")
    elif kind == "requirement" and not o.get("req") and needs_ids(c, o.get("what")):
        return say("OPEN", False, f"a requirement item with no --req that only says it needs {', '.join(needs_ids(c, o.get('what')))} is a wait, not a question for the owner",
                   f"FIX {cmdline(c, 'open', '--kind', 'wait', '--T', o.get('T') or '<task>', '--until', needs_ids(c, o.get('what'))[0])}")
    iid, created = open_item(c, kind, o.get("M"), o.get("T"), o.get("req"), o.get("rule"), split_opts(o.get("options")) or None, o.get("retry"), o.get("what", ""), **extra)
    return say("OPEN", True, f"{iid}" + ("" if created else " (already open)"))


def current_code(c, o):
    return ledger.code_sha(c.repo, c.cand_ref(o))


def evidence_for(c, recs, item, o):
    """(evidence text, None) when the item's kind has its evidence now, else (None, why not). An owner-action or billing item has one evidence: its `ownerDone` entry in the owner-approved plan Every other kind needs its own evidence."""
    kind, code, holdout = item["kind"], current_code(c, o), holdout_digest(c)
    e = owner_done_entry(c, item)
    if e and kind != "credential":  # the owner can close an item of any other kind by naming it in an approved plan revision; a credential closes only when its stored probe passes
        return f"ownerDone in the owner-approved plan {c.approved}: {e['what']}", None
    if kind in OWNER_KINDS:
        return None, f"a {kind} item is closed only by the owner: add ownerDone: [{{\"item\": \"{item['id']}\", \"what\": \"...\"}}] to the plan in the owner's planning session and get that revision approved (/factory:run <slug>)"
    if kind == "credential":
        cmd = item.get("cmd")
        if cmd and run_full(cmd, c.repo)[0]:
            return f"`{cmd}` passes now", None
        current = {e if isinstance(e, str) else e.get("cmd") for e in c.plan.get("preflight", [])}
        if cmd and item.get("neededBy") and cmd not in current:  # a preflight item whose check the approved plan replaced (e.g. re-pointed to the version that exists) can never pass: the new entry is checked instead
            return f"preflight entry replaced in the owner-approved plan {c.approved}", None
        return None, "the neededBy preflight command still fails (or the item names none)"
    if kind == "paid":
        return ("the approved plan's spend is release-pr", None) if c.plan.get("spend") == "release-pr" else (None, "spend is still not raised in the approved plan")
    if kind in ("ci", "release") and item.get("pr"):
        v = gh_json(c, "pr", "checks", str(item.get("pr")), "--required", "--json", "name,bucket")
        if v is not None and all(x.get("bucket") == "pass" for x in v if not item.get("check") or x.get("name") == item["check"]):
            return f"required check {item.get('check') or 'all'} is green on the current head", None
        return None, "the required check is not green on the current PR head"
    if kind == "suite":
        r = ledger.latest(recs, "checkpoint", suite=item.get("what", "").split(":")[0], side="candidate", codeSha=code)
        if r and r["result"] == "PASS":
            return f"suite checkpoint PASS at code {code}", None
        return None, "no passing candidate checkpoint of that suite at the current code SHA; fix it and run the gate again"
    if kind == "plan-next":
        return None, "it resolves by itself once the approved plan gives the milestone tasks"
    if item.get("conflict") and item.get("M"):  # a merge-conflict item: the repair is done when the milestone branch holds the integration tip
        return (f"{item['M']} now contains the integration tip", None) if not stale(c, item["M"]) else (None, f"{item['M']} still lacks the integration tip: run the repair task")
    if kind in ("setup", "builder", "conflict", "flaky") and item.get("T"):
        if ledger.outcome(recs, item.get("M"), item["T"]) in ("accepted", "nochange"):
            return f"{item['T']} is accepted", None
        return None, f"{item['T']} is not accepted yet: run the retry, finish it, and it closes"
    if item.get("pr"):
        return None, "an item that names a PR resolves when the PR's merge is reconciled (runnable, done or release-merge)"
    if kind == "security" or item.get("req"):
        req = "security" if kind == "security" else item.get("req")
        inputs = sec_inputs(c, item.get("M")) if kind == "security" else req_inputs(c, req or "")
        if ledger.verified(recs, req, code, inputs, None if kind == "security" else holdout):
            return f"verify PASS for {req} at code {code}", None
        return None, f"no verify PASS for {req} at the current code SHA {code}"
    if kind == "verify":
        rw = ledger.latest(recs, "verify", req="*report*", codeSha=code)
        if rw and rw["result"] == "PASS":
            return f"the verifier's report PASSes at code {code}", None
        return None, f"no passing verifier report at the current code SHA {code}"
    return None, f"a {kind} item resolves when the work it names is verified or the owner approves a plan revision that answers it; it stays listed until then"


def cmd_resolve(c, iid, o):
    recs = c.recs()
    item = ledger.items(recs).get(iid)
    if not item:
        return say("RESOLVE", False, f"no item {iid}", f"FIX list the ids with {cmdline(c, 'items')}")
    if item["resolved"]:
        return say("RESOLVE", True, f"{iid} was already resolved")
    ev, why = evidence_for(c, recs, item, o)
    if not ev:
        return say("RESOLVE", False, f"{iid} ({item['kind']}): {why}", f"OPEN keep it open: it stays listed; or FIX gather the evidence above and run resolve again")
    under = folded_under(c, ledger.unresolved(recs), iid)  # the ones the sheet folded under it
    c.append(lambda _: [{"t": "resolve", "id": iid, "evidence": ev}] + [{"t": "resolve", "id": x["id"], "evidence": f"folded under {iid}"} for x in under])
    go, _ = runnable(c, c.recs(), None)
    return say("RESOLVE", True, f"{iid} {ev}{'; also ' + ', '.join(x['id'] for x in under) if under else ''}; {len(go)} task(s) runnable now")


def cmd_items(c, o):
    its = list(ledger.items(c.recs()).values())
    its = [i for i in its if (o.get("all") or not i["resolved"]) and (not o.get("M") or i.get("M") == o["M"])]
    open_ = [i for i in its if not i["resolved"]]
    if o.get("md") and not asks(c, open_):  # no owner question: no sheet file, no review session, the run does not wait
        print(f"SHEET none: no owner question, open no dialog and no Plannotator session; {len(decided_open(c.recs(fresh=True)))} decisions taken are in changes/{c.change}/decisions.md")
    elif o.get("md"):  # the same sheet as markdown for the owner's review surface, in the change folder (or --out)
        owner_questions(c)
        path = Path(o.get("out") or c.repo / "changes" / c.change / "decision-sheet.md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(sheet_md(c, o, [i for i in its if not i["resolved"]], c.recs(fresh=True), path), encoding="utf-8")
        print(f"SHEET {path}")
    elif o.get("sheet"):  # the decision sheet `done` prints when parked, so a later session can map `1a` to an item id
        print(f"FOR {identity_line(c, [i for i in its if not i['resolved']])}")
        print(*sheet(c, o, [i for i in its if not i["resolved"]])[1], sep="\n")
    else:
        for line in items_lines(its):
            print(line)
    return say("ITEMS", True, f"{sum(1 for i in its if not i['resolved'])} open")


def near_lines(cmd):
    """One NEAR line per missing file of a file-existence check that has look-alikes in its folder, newest version first."""
    return [f"NEAR {os.path.basename(p)} is missing; the folder has {', '.join(n[:4])}" for p in art_paths(cmd) if not os.path.exists(os.path.expanduser(p)) and (n := near_matches(p))]


def cmd_preflight(c, o):
    """Run the plan's `preflight` entries from the repo root (scrubbed). A failure gets one fix attempt (`attempt preflight`); the next failure opens a `credential`
    item that holds back only what the entry's `neededBy` names (`build`, the default, holds back every task). A pass resolves the entry's open item."""
    entries = [(e, ["build"]) if isinstance(e, str) else (e["cmd"], e.get("neededBy") or ["build"]) for e in c.plan.get("preflight", [])]
    retry, opened, passed = 0, 0, 0
    for cmd, needed in entries:
        ok_, _, text = run_full(cmd, c.repo)
        held = next((i for i in ledger.unresolved(c.recs(fresh=True)) if i["kind"] == "credential" and i.get("cmd") == cmd), None)
        if ok_:
            passed += 1
            if held:
                c.add({"t": "resolve", "id": held["id"], "evidence": f"`{cmd}` passes now"})
            continue
        if held:
            opened += 1
            continue
        n, spent, _ = budget(c, "preflight", None, None, what=f"`{cmd}` fails", cmd=cmd)
        if not spent:
            retry += say("PREFLIGHT", False, f"`{cmd}` fails (attempt {n} of {RETRIES['preflight'] + 1})",
                         f"RETRY preflight make one reversible fix (install the tool, load the credential from the environment), then run {cmdline(c, 'preflight')} again. A missing release artifact: look at the producer's real tags and releases and at the NEAR files first",
                         text.splitlines()[-5:] + near_lines(cmd))
            continue
        item = {"cmd": cmd, "neededBy": needed}
        view = artifact_view(c, c.recs(fresh=True), item)
        iid, _ = open_item(c, "credential", None, what=f"`{cmd}` still fails after one fix attempt; it holds back {', '.join(needed)}", cmd=cmd, neededBy=needed, near=view["near"],
                           options=view["options"] if FILE_CHECK.search(cmd) else ["Provide the credential or tool, then resolve this item", "Drop the steps that need it"])
        opened += 1
        print(f"PREFLIGHT OPENED {iid} `{cmd}` holds back {', '.join(needed)}; the rest of the run goes on")
        print(*near_lines(cmd), sep="\n")
    if retry:
        return 1
    return say("PREFLIGHT", True, f"{passed} of {len(entries)} pass, {opened} open credential item(s)")


def cmd_digest(c):
    """The one digest of the hidden tests of this change: the verifier copies it into its report, `verify` and `done` compare against it."""
    d = holdout_digest(c)
    print(f"HOLDOUT-DIGEST {d or 'none'}")
    return 0


def cmd_runnable(c, o):
    sync(c)
    reconcile(c)
    recs = c.recs(fresh=True)
    go, wait = runnable(c, recs, o.get("scope"))
    for m, t in go:
        print(f"RUNNABLE {m} {t}")
    if not go:
        print("RUNNABLE none")
    for w in wait[:20]:
        print(f"WAITING {w[0]} {w[1]}: {w[2]}")
    reqs = c.plan.get("requirements", [])
    miss = undelivered(c, recs, reqs, current_code(c, o), holdout_digest(c))
    print(progress_line(c, recs, blockers(c, recs, miss), len(reqs), len(miss)))
    return 0


def cmd_lane(c):
    """The prep of `/factory:run` when a second session joins: the first milestone that can start now (no unmerged or held earlier milestone it needs, per `needs` and the plan's order) and that nobody holds."""
    sync(c)
    reconcile(c)
    recs = c.recs(fresh=True)
    away = others(c, recs)
    if not away:
        print("LANE free")
        return 0
    go, _ = runnable(c, recs)
    pick = next((m for m, _t in go if m not in away), None)
    if pick:
        print(f"LANE {pick} independent of {', '.join(f'{m} ({held_text(h)})' for m, h in away.items())}")
    else:
        print(f"LANE none: {', '.join(f'{m} {held_text(h)}' for m, h in away.items())}; every other milestone needs it or an unmerged one")
    return 0


def spec_tree(c, rev):
    """The tree id of specs/ at rev (what the delta's applied patch leaves there), "" when there is none."""
    return out(c.repo, "rev-parse", "--verify", "--quiet", f"{rev}:specs") or ""


def handoff_valid(c, h, cand):
    """The recorded handoff is the owner's merge-ready PR only while GitHub still says so, asked every time: the PR is open (or already merged by the owner), its head is the handoff's head and the local
    release candidate, it targets the approved base, and an open PR's base is still the one the gate compared against. Unknown (no gh, no answer) is not valid."""
    v = gh_json(c, "pr", "view", str(h.get("pr")), "--json", "state,headRefOid,baseRefName,baseRefOid")
    return bool(v) and bool(cand) and v.get("headRefOid") == h.get("headSha") == cand and v.get("baseRefName") == c.plan["base"] and (
        v.get("state") == "MERGED" or (v.get("state") == "OPEN" and v.get("baseRefOid") == h.get("baseOid")))


def release_state(c, recs, holdout=None, code=None, specs=None, cand=None):
    """('merge', sha) | ('handoff', url) | None: the whole run's release receipt. A merge receipt counts only with GitHub's merge SHA (the owner merged it), a handoff only while its PR is still the open,
    merge-ready one (`handoff_valid`); both only for the current candidate (its code SHA and the specs/ tree its approved patch leaves) and only when every requirement is verified for that code."""
    last = c.plan_ms()[-1]["id"] if c.plan_ms() else None
    reqs = c.plan.get("requirements", [])

    def bound(r):
        return bool(r) and bool(r.get("codeSha")) and (code is None or r["codeSha"] == code) and (specs is None or r.get("specTree", "") == specs) and not undelivered(c, recs, reqs, r["codeSha"], holdout)
    m = ledger.latest(recs, "merged", kind="release") or (ledger.latest(recs, "merged", kind="pr", M=last) if last else None)
    if m and m.get("mergeSha") and bound(m):
        return "merge", m["mergeSha"]
    h = ledger.latest(recs, "handoff", final=True)
    return ("handoff", h["url"]) if h and h.get("url") and bound(h) and handoff_valid(c, h, cand) else None


def blocked_by(c, recs, m, ms):
    """The reason verification of milestone m cannot run now, else None: an open verify item without a requirement (a spent report-wide failure), a credential held back for `verify`,
    or earlier milestones not merged yet."""
    for i in ledger.unresolved(recs):
        if i["kind"] == "verify" and not i.get("req") and not i.get("pr") and i.get("M") == m["id"]:
            return i
        if i["kind"] == "credential" and "verify" in (i.get("neededBy") or []):
            return i
    return None


def built(recs, m):
    """Every task of the milestone has a settled outcome (a dropped one counts: the retained work is what gets verified) and something was kept."""
    outs = [ledger.outcome(recs, m["id"], t["id"]) for t in m.get("tasks", [])]
    return bool(outs) and all(x in ("accepted", "nochange", "dropped") for x in outs) and any(x in ("accepted", "nochange") for x in outs)


def verifiable(c, recs, miss, o, holdout):
    """The undelivered requirements a verifier can run on now: no open item names them, nothing recorded blocks verification, every milestone covering them is fully built
    (each task has an outcome) and may start (its earlier-milestone rule holds). Mid-run the verifier checks the first covering milestone's own candidate, so a requirement
    that already has a PASS there is not verifiable again: it waits for the final candidate, and the run parks instead of looping on the same verification."""
    named = {i.get("req") for i in ledger.unresolved(recs) if i.get("req")}
    ok_ = lambda m: built(recs, m) and prereq(c, recs, m["id"]) is None and not blocked_by(c, recs, m, m["id"])  # noqa: E731
    final = bool(c.plan_ms()) and all(built(recs, m) for m in c.plan_ms())

    def news(r):
        if final:
            return True
        sha = release_sha(c, o, first_ms(c, r), False)
        return not (sha and ledger.verified(recs, r, ledger.code_sha(c.repo, sha), req_inputs(c, r), holdout))
    return [r for r in miss if r not in named and [m for m in c.plan_ms() if r in m.get("covers", [])] and all(ok_(m) for m in c.plan_ms() if r in m.get("covers", [])) and news(r)]


def first_ms(c, req):
    return next((m["id"] for m in c.plan_ms() if req in m.get("covers", [])), (c.plan_ms() or [{"id": "M1"}])[-1]["id"])


def verify_hint(c, recs, o, scope, req):
    """(milestone to name in `verify`, where the verifier checks out): once every milestone is built and the call is about the whole run, the exact final candidate; else the first covering milestone's own."""
    if not scope and c.plan_ms() and all(built(recs, m) for m in c.plan_ms()):
        return c.plan_ms()[-1]["id"], f"the final candidate {release_sha(c, o, c.plan_ms()[-1]['id'], True) or 'HEAD'}"
    return first_ms(c, req), f"{first_ms(c, req)}'s own candidate"


def droppable(c, recs):
    """[(M, T)] of accepted tasks that cover a requirement an open item names AND whose newest verifier row at the milestone head is a FAIL: `drop` reverts them so the candidate holds only accepted work.
    An item with no FAIL behind it (an owner question about the requirement) parks the run; it never reverts verified work.
    Never a task of a merged milestone: that work is already in the integration branch or base, so its item stays open instead."""
    found = []
    for i in ledger.unresolved(recs):
        head = out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{i['M']}") if i.get("M") else None
        if i.get("req") and head and i["kind"] in ("requirement", "verify") and not ms_merged(recs, i["M"]) and (ledger.latest(recs, "verify", req=i["req"], codeSha=ledger.code_sha(c.repo, head)) or {}).get("result") == "FAIL":
            found += [(i["M"], t["id"]) for t in milestone(c, i["M"]).get("tasks", []) if i["req"] in t.get("covers", []) and ledger.outcome(recs, i["M"], t["id"]) == "accepted" and (i["M"], t["id"]) not in found
                      and ledger.count(recs, "conflict", M=i["M"], T=t["id"]) <= RETRIES["conflict"]]
    return found


def req_gaps(c, recs, m, code, holdout):
    """(hard, soft): the requirements milestone m covers that have no verifier PASS at this code and nothing excusing them. Excused: dropped work an item names (no accepted task keeps it); a requirement an open
    owner-class item names (a question, a credential, a spec conflict: it is withheld from delivery and the item stays open) unless the verifier FAILed it at this code; a `deferred to <M>` row at this code
    for a later milestone that covers it too. `soft` is a hard one that only lacks that row: a later milestone that is not merged covers it too, so the verifier can defer it."""
    named = {i.get("req") for i in ledger.unresolved(recs) if i.get("req") and i.get("M") == m["id"]}
    owned = {i.get("req") for i in ledger.unresolved(recs) if i.get("req") and item_class(c, i) in ASKS}
    ids = [x["id"] for x in c.plan_ms()]
    later = c.plan_ms()[ids.index(m["id"]) + 1:]
    hard, soft = [], []
    for r in m.get("covers", []):
        kept = [t for t in m.get("tasks", []) if r in t.get("covers", []) and ledger.outcome(recs, m["id"], t["id"]) == "accepted"]
        if r in named and not kept:
            continue
        inputs = req_inputs(c, r)
        if ledger.verified(recs, r, code, inputs, holdout):
            continue
        row = ledger.latest(recs, "verify", req=r, codeSha=code, inputHash=inputs)
        failed = bool(row) and row["result"] == "FAIL"
        also = [x["id"] for x in later if r in x.get("covers", [])]
        if (r in owned and not failed) or (row and row["result"] == "DEFERRED" and row.get("to") in also):
            continue
        (soft if not failed and any(not ms_merged(recs, x) for x in also) else hard).append(r)
    return hard, soft


def retained_ok(c, recs, m, code, holdout):
    """None when every requirement the milestone keeps is verified at this code (or excused, see `req_gaps`), else why not. A report-wide FAIL at this code excuses nothing."""
    rw = ledger.latest(recs, "verify", req="*report*", codeSha=code)
    if rw and rw["result"] == "FAIL":
        return "a report-wide verifier FAIL is recorded for this code"
    bad = sum(req_gaps(c, recs, m, code, holdout), [])
    if bad:
        return f"{', '.join(bad)} has no verifier PASS at this code (drop failed work, then verify the resulting tree)"
    if not any(ledger.verified(recs, r, code, req_inputs(c, r), holdout) for r in m.get("covers", [])):
        return "nothing is verified"
    return None


def reverifiable(c, recs, holdout):
    """[(M, hard, soft)] of built, unmerged milestones whose branch is current and whose only gap is requirements nobody has recorded a result for at its code: `hard` ones a verifier run on its own candidate
    checks (a requirement an earlier milestone delivered is re-checked on this milestone's code), `soft` ones a later milestone covers too, which that run may list as `deferred to <M>`. Never a requirement the
    verifier already FAILed at this code: the gap and drop lanes own it."""
    found = []
    for m in c.plan_ms():
        head = out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{m['id']}")
        if not head or ms_merged(recs, m["id"]) or not built(recs, m) or stale(c, m["id"]):
            continue
        if blocked_by(c, recs, m, None) or any(i.get("M") == m["id"] and not i.get("req") and not i.get("T") and i["kind"] in MS_WIDE for i in ledger.unresolved(recs)):
            continue  # a verify blocker or a milestone-wide item already holds it
        code = ledger.code_sha(c.repo, head)
        rw = ledger.latest(recs, "verify", req="*report*", codeSha=code)
        hard, soft = req_gaps(c, recs, m, code, holdout)
        failed = [r for r in hard if (ledger.latest(recs, "verify", req=r, codeSha=code, inputHash=req_inputs(c, r)) or {}).get("result") == "FAIL"]
        if (hard or soft) and not failed and not (rw and rw["result"] == "FAIL"):
            found.append((m["id"], hard, soft))
    return found


def narrow_rows(c, recs, m, code, rev):
    """A gap round's verify, narrowed: ({failed, touched, near}, why) or None when the whole milestone is verified. It applies only while a gap round is open (some row FAILed at an earlier code of this milestone)
    and no row carries over at this code yet (a narrowed round that passed leaves the full verify for milestone close). `failed`: the rows that FAILed at the earlier code; `touched`: rows whose covering tasks
    own a file the round changed (from the earlier tested revision to `rev`); `near`: at most two rows next to the failed ones in the milestone's order. Rows not in the set keep their earlier PASS, see `cmd_verify`."""
    mine = [r for r in recs if r["t"] == "verify" and r.get("M") == m["id"] and r.get("req") != "*report*" and r.get("revision")]
    prev = next((r for r in reversed(mine) if r["codeSha"] != code), None)
    if not prev or any(r["codeSha"] == code and r["result"] == "CARRIED" for r in mine):
        return None
    last = {}
    for r in mine:
        if r["codeSha"] == prev["codeSha"]:
            last[r["req"]] = r["result"]
    failed = [x for x in m.get("covers", []) if last.get(x) == "FAIL"]
    if not failed or git(c.repo, "merge-base", "--is-ancestor", prev["revision"], rev).returncode:
        return None
    changed = [f for f in (out(c.repo, "diff", "--name-only", prev["revision"], rev) or "").splitlines() if f and not f.startswith((".factory/", "changes/"))]
    owns = lambda t, f: any(f == g or fnmatch.fnmatch(f, g) or (g.endswith("/") and f.startswith(g)) for g in t.get("files", []))  # noqa: E731
    touched = [x for x in m.get("covers", []) if x not in failed and any(x in t.get("covers", []) and owns(t, f) for t in m.get("tasks", []) for f in changed)]
    order = m.get("covers", [])
    idx = [order.index(x) for x in failed]
    near = [order[k] for k in (min(idx) - 1, max(idx) + 1) if 0 <= k < len(order) and order[k] not in failed + touched]
    rows = failed + touched + near
    return None if len(rows) >= len(order) else {"failed": failed, "touched": touched, "near": near, "from": prev["codeSha"]}


def narrowed(c, recs, mid):
    """narrow_rows for milestone `mid` at its branch head, else None."""
    head = out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{mid}")
    return narrow_rows(c, recs, milestone(c, mid), ledger.code_sha(c.repo, head), head) if head else None


def narrow_step(c, mid, nar):
    """(lines, NEXT) of a gap round's narrowed verify: the failed rows, the rows the round's files touch and two neighbours."""
    rows = nar["failed"] + nar["touched"] + nar["near"]
    return ([f"DONE PENDING verify {mid} (narrowed to {','.join(rows)}: the gap round's rows)"],
            f"NEXT: FIX run the verifier on {mid}'s own candidate, narrowed to {', '.join(rows)} (the failed rows {', '.join(nar['failed'])}"
            + (f", the rows the round's files touch {', '.join(nar['touched'])}" if nar["touched"] else "") + (f", neighbours {', '.join(nar['near'])}" if nar["near"] else "")
            + "): its report states `Scope: narrowed` and lists only those rows; `verify` carries the others over from their earlier PASS and the next verify covers them at this code, "
            f"so every row still has a PASS at the final code; save its report, then {cmdline(c, 'verify', mid, '--report', '<file>')}")


def stale(c, mid):
    """True when milestone mid's branch does not contain the integration tip: another milestone was integrated since it was cut, so `integrate` would refuse it."""
    head = out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{mid}")
    tip = out(c.repo, "rev-parse", "--verify", "--quiet", c.tip_ref())
    return bool(head and tip) and git(c.repo, "merge-base", "--is-ancestor", tip, head).returncode != 0


def refreshable(c, recs):
    """Built, unmerged milestones of an integration plan whose branch lacks the integration tip: the tip is merged into them before anything is verified, gated or integrated."""
    if not c.plan.get("integration"):
        return []
    held = {i.get("M") for i in ledger.unresolved(recs) if i["kind"] == "builder" and not i.get("T") and not i.get("req")}  # a conflict a builder has to resolve is an item; the merge is not offered again
    return [m["id"] for m in c.plan_ms() if m["id"] not in held and not ms_merged(recs, m["id"]) and built(recs, m) and out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{m['id']}") and stale(c, m["id"])]


def integratable(c, recs, holdout, ungated=False):
    """Milestones of an integration plan that are built, verified, gated on their own branch head but not yet merged into the local integration ref. With `ungated`: the ones that pass every check but lack the gate receipt."""
    if not c.plan.get("integration"):
        return []
    found = []
    for m in c.plan_ms():
        head = out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{m['id']}")
        tasks = m.get("tasks", [])
        if not head or ms_merged(recs, m["id"]) or not tasks or any(ledger.outcome(recs, m["id"], t["id"]) not in ("accepted", "nochange", "dropped") for t in tasks):
            continue
        if stale(c, m["id"]):
            continue
        code = ledger.code_sha(c.repo, head)
        if not any(ledger.outcome(recs, m["id"], t["id"]) in ("accepted", "nochange") for t in tasks) or any(i.get("M") == m["id"] and not i.get("req") and not i.get("T") and i["kind"] in MS_WIDE for i in ledger.unresolved(recs)):  # a report-wide item holds its milestone; an item about one task or one requirement holds only that
            continue
        secure = not (m.get("risky") or m.get("guards")) or ledger.verified(recs, "security", code, sec_inputs(c, m["id"]))  # `integrate` refuses a risky milestone without it, so it counts as part of the gate
        if retained_ok(c, recs, m, code, holdout) is None and (bool(ledger.latest(recs, "gate", M=m["id"], codeSha=code)) and secure) != ungated:
            found.append(m["id"])
    return found


def releasable(c, recs, holdout, ungated=False):
    """Milestones of a plan without integration (not the last) whose own PR into base can be released now: built, verified at their branch head, gated, no PR waiting, not merged."""
    if c.plan.get("integration"):
        return []
    found = []
    for m in c.plan_ms()[:-1]:
        head = out(c.repo, "rev-parse", "--verify", "--quiet", f"refs/heads/milestone/{c.change}-{m['id']}")
        tasks = m.get("tasks", [])
        if not head or ms_merged(recs, m["id"]) or not built(recs, m):
            continue
        if vetoes(c, recs, m["id"]) or ledger.latest(recs, "handoff", M=m["id"]):  # the same veto release-merge applies: never direct a step it will refuse
            continue
        code = ledger.code_sha(c.repo, head)
        if retained_ok(c, recs, m, code, holdout) is None and bool(ledger.latest(recs, "gate", M=m["id"], codeSha=code)) != ungated:
            found.append(m["id"])
    return found


def settle_run_items(c):
    """Every open run-class item with no repair left: quarantine and carry it, else hand it to the owner. The task id stays (no new plan task): its branch is kept and a ledger `carry` record places it, with the
    unbuilt tasks of its milestone that need it, in the earliest later milestone (the last milestone is its own lane), at most twice per task; the item resolves. An item that names no plan task of an unmerged
    milestone, a task already built, or a task already placed twice is escalated: the item turns owner-class and parks only what it names. Writes records only, so it needs no NEXT."""
    recs = c.recs(fresh=True)
    for i in ledger.unresolved(recs):
        if item_class(c, i) != "run" or item_res(c, recs, i)[1] != "carry":
            continue
        m, t = i.get("M"), i.get("T")
        ids = [x["id"] for x in c.plan_ms()]
        mine = milestone(c, m).get("tasks", []) if m else []
        placed = sum(1 for r in recs if r["t"] == "carry" and r.get("root") == t)
        if not (m and t and any(x["id"] == t for x in mine)) or ms_merged(recs, m) or task_done(c, recs, m, t) or placed >= 2:
            c.add({"t": "escalate", "id": i["id"], "why": "no placement left" if placed >= 2 else "nothing to place"})
        else:
            dst = ids[min(ids.index(m) + 1, len(ids) - 1)]  # shortcut: the next milestone in plan order; one that has its own `needs` ordering conflict is not checked beyond that
            need, moving = {t}, [t]
            for x in mine:  # a task of the milestone that needs a moved one moves too, or the milestone could never be integrated
                if set(x.get("needs", [])) & need and not task_done(c, recs, m, x["id"]):
                    need.add(x["id"])
                    moving.append(x["id"])
            c.append(lambda _: [{"t": "carry", "M": m, "T": x, "to": dst, "root": t, "item": i["id"]} for x in moving]
                     + [{"t": "resolve", "id": i["id"], "evidence": f"{', '.join(moving)} quarantined (branch kept) and placed in {dst} (placement {placed + 1} of 2)"}])
        recs = c.recs(fresh=True)


def followup_to(c, recs, i):
    """(milestone id or None, why): where an unfinished fix goes. A later unmerged milestone the item's text names (a latent point becomes live there), else the first later one whose `mayTouch` or task files
    cover a path the text names, else the next one in order; None means a new follow-up milestone."""
    ids = [m["id"] for m in c.plan_ms()]
    later = [m for m in c.plan_ms()[(ids.index(i["M"]) + 1 if i.get("M") in ids else 0):] if not ms_merged(recs, m["id"])]
    text = " ".join([str(i.get("what") or ""), *map(str, i.get("options") or [])])
    named = [x for x in re.findall(r"\bM\d+[a-z]?\b", text) if x in [m["id"] for m in later]]
    if named:
        return named[0], f"the text names {named[0]}, where it becomes live"
    paths = re.findall(r"[\w@.\[\]()/-]+\.[A-Za-z]{1,5}\b", text)

    def touches(m):
        pats = [*(m.get("mayTouch") or []), *[f for t in m.get("tasks", []) for f in t.get("files", [])]]
        return any(fnmatch.fnmatch(p, g) or (g.rstrip("*/") and p.startswith(g.rstrip("*/"))) for p in paths for g in pats if g)
    hit = next((m for m in later if touches(m)), None)
    if hit:
        return hit["id"], f"{hit['id']} touches the same files"
    return (later[0]["id"], f"{later[0]['id']} is the next milestone in order") if later else (None, "no later milestone is left")


REVISE = re.compile(r"\badd(?:ing)? (?:a |one |the )?(?:fix )?tasks?\b|plan revision|\bfix it\b", re.I)  # a taken option that adds work: the run appends the fix task to fixes.md itself


def pending_revisions(c, recs):
    """The `decided` records whose taken option adds a fix task and that no F task of fixes.md names yet (`item` or `items`)."""
    named = {x for m in c.plan_ms() for t in m.get("tasks", []) if t.get("fix") for x in (t.get("items") or [t.get("item")])}
    return [r for r in recs if r["t"] == "decided" and r.get("revise") and r.get("kind") != "plan-next" and r.get("item") not in named]  # a milestone without tasks needs a plan revision, never a fix task


def settle_decisions(c):
    """Every open `decide`-class question gets its answer from the run, recorded as a `decided` record (what, options, the one taken and why, how to reverse) and the item resolves; `park` items get their follow-up recorded
    and stay open (only the capped milestone waits). A spent fix budget or a latent security point does not ask: the unfinished fix is a follow-up in the next milestone that touches those files. A `stuck` item is a factory
    fault: the step is retried once after a fresh fetch, then filed as a `fault` and left out. The closed owner list (item_class `owner`) is never touched."""
    recs = c.recs(fresh=True)
    open_ = ledger.unresolved(recs)
    have = {r.get("item") for r in recs if r["t"] in ("decided", "fault")}
    n = sum(1 for r in recs if r["t"] == "decided")
    add = []
    for i in open_:
        cls = item_class(c, i)
        if cls == "park" and i["id"] not in have:
            n += 1
            to, why = followup_to(c, recs, i)
            add.append({"t": "decided", "id": f"decided-{n}", "item": i["id"], "kind": i["kind"], "M": i.get("M"), "T": i.get("T"), "how": "followup", "what": i.get("what", ""), "options": [],
                        "option": f"the fix of {i.get('T') or i['id']} moves to {to or 'a new follow-up milestone'}; {i.get('M')} waits", "to": to, "why": f"its fix budget is spent: {why}",
                        "reverse": f"give {i.get('T') or i['id']} budget again with `open` (a plan revision), or build it in {i.get('M')}"})
    for h, more in fold([i for i in open_ if item_class(c, i) == "decide"]):
        txt = str(h.get("what") or "")
        res = {"t": "resolve", "id": h["id"]}
        if h["kind"] == "stuck":
            cmd = str(h.get("cmd") or "")
            prior = sum(1 for r in recs if r["t"] == "fault" and r.get("cmd") == cmd and age_of(r) < FAULT_TTL)
            add.append({"t": "fault", "id": f"fault-{sum(1 for r in recs if r['t'] == 'fault') + sum(1 for r in add if r['t'] == 'fault') + 1}", "item": h["id"], "cmd": cmd, "what": txt, "filed": prior >= 1,
                        "why": "the same step twice with nothing recorded in between: a factory fault, never an owner question",
                        "option": "filed as a factory fault, the run goes on with every other runnable task" if prior >= 1 else "retried once after a fresh fetch"})
            add.append({**res, "evidence": "factory fault " + ("filed" if prior >= 1 else "retried once after a fresh fetch")})
            if prior < 1:
                git(c.repo, "fetch", "-q", "--", "origin")
                remember(c, None)
            else:
                notice(f"factory fault filed, the run goes on without it for {FAULT_TTL // 60} min: {cmd.removeprefix('NEXT: ')[:120]}", c)
        else:
            followup = h["kind"] in ("security", "requirement", "verify", "builder", "other") and (BUDGET.search(txt) or (h["kind"] == "security" and re.search(r"\blatent\b", txt, re.I)))
            n += 1
            if followup:
                to, why = followup_to(c, recs, h)
                option, how = f"follow-up in {to or 'a new follow-up milestone'}", "followup"
                why = f"{'a spent fix budget' if BUDGET.search(txt) else 'a latent point'} does not ask: {why}"
                rev = f"build it in {h.get('M') or 'its milestone'} instead (a plan revision), or drop the follow-up"
            else:
                opts = rec_first([str(o) for o in h.get("options") or []]) or ["Owner decides"]
                option, how, to = opts[0], "default", None
                why = "the option the item marks as recommended" if opts[0] != (h.get("options") or [None])[0] or re.search(r"\(recommended\)|^recommended:", opts[0], re.I) else "the first option: no recommendation was marked"
                rev = f"answer it with `answers --change decided-{n}=<text>` (the run reopens it as a plan revision) or pick another option: {' | '.join(opts[1:]) or 'none left'}"
            add.append({"t": "decided", "id": f"decided-{n}", "item": h["id"], "kind": h["kind"], "M": h.get("M"), "T": h.get("T"), "how": how, "what": txt, "options": h.get("options") or [],
                        "option": option, "to": to, "why": why, "reverse": rev, **({"revise": True} if how == "default" and REVISE.search(option) else {})})
            add.append({**res, "evidence": f"decided by default ({how}): {option}"})
        add += [{"t": "resolve", "id": x["id"], "evidence": f"folded under {h['id']}"} for x in more]
    if add:
        c.append(lambda _: add)
    write_decision_log(c)


def write_decision_log(c):
    """changes/<change>/decisions.md, rebuilt from the ledger: every decision the run took (what, why, the options, how to reverse) and every fault it filed."""
    recs = c.recs(fresh=True)
    rows = [r for r in recs if r["t"] in ("decided", "fault")]
    if not rows:
        return None
    lines = [f"# Decisions the run took ({c.change})", "", "The run took each of these itself and went on; none is a question. Change one with `answers --change K<n>=<text>` (the K number in its heading).", ""]
    kn = {r["id"]: k for k, r in enumerate(decided_open(recs), 1)}
    for r in rows:
        lines += [f"## {r['id']}{' (K' + str(kn[r['id']]) + ')' if r['id'] in kn else ''}: {r.get('item', '')}{' (' + r['M'] + ')' if r.get('M') else ''}", f"- **What:** {r.get('what', '')}",
                  f"- **Taken:** {r.get('option', '')}", f"- **Why:** {r.get('why', '')}"]
        if r.get("options"):
            lines.append("- **Options:** " + " | ".join(f"{chr(97 + k)}) {o}" for k, o in enumerate(r["options"])))
        for m_ in c.plan_ms():  # the F tasks of fixes.md that fix this item
            for t in m_.get("tasks", []):
                if t.get("fix") and r.get("item") in (t.get("items") or [t.get("item")]):
                    lines.append(f"- **Fix task:** {t['id']} in {m_['id']} (changes/{c.change}/fixes.md)")
        if r.get("reverse"):
            lines.append(f"- **Reverse:** {r['reverse']}")
        lines.append("")
    path = c.repo / "changes" / c.change / "decisions.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


SWEPT = ("credential", "suite", "builder", "setup", "verify")  # kinds whose evidence is a recorded fact; an owner's question, action, billing or spec answer is never closed by a PASS row


def sweep(c, o):
    """Resolve every open item whose evidence now exists: a credential item re-runs the preflight command it stored (the preflight recheck), a suite or builder item closes on its passing work,
    a report-wide verify item on a passing report. Never an item that names a PR (`reconcile`) or a requirement (a verifier PASS row is not the owner's answer)."""
    for i in ledger.unresolved(c.recs(fresh=True)):
        if i["kind"] in SWEPT and not i.get("pr") and not i.get("req"):
            ev, _ = evidence_for(c, c.recs(), i, o)
            if ev:
                c.add({"t": "resolve", "id": i["id"], "evidence": ev})


def memo_path(c):
    return c.root / ".factory" / "state" / "done-next.json"


def jobs_running(c):
    d = jobs_dir(c)
    return d.is_dir() and any(job_state(j)[0] in ("running", "queued") for j in d.iterdir() if j.is_dir())


def progress_key(c):
    """What a step can change: the ledger head, the integration tip and every milestone branch of the change. `update` moves a branch and writes no ledger record, so the ledger head alone read it as no progress."""
    refs = out(c.repo, "for-each-ref", "--format=%(refname) %(objectname)", f"refs/heads/milestone/{c.change}-*") or ""
    return f"{ledger.head(c.repo, c.change)}|{out(c.repo, 'rev-parse', '--verify', '--quiet', c.tip_ref())}|{hashlib.sha1(refs.encode()).hexdigest()}"


def repeated(c, nxt):
    """True when the previous `done` printed this same NEXT, nothing has been written to the ledger since and no detached run is live: the step it asked for cannot have advanced anything."""
    try:
        prev = json.loads(memo_path(c).read_text())
    except (OSError, ValueError):
        return False
    return prev.get("next") == nxt and prev.get("head") == progress_key(c) and not jobs_running(c)


def remember(c, nxt):
    try:
        memo_path(c).parent.mkdir(parents=True, exist_ok=True)
        (memo_path(c).parent / ".gitignore").write_text("*\n")
        memo_path(c).write_text(json.dumps({"next": nxt, "head": progress_key(c)}))
    except OSError:
        pass  # the memo only guards a loop; without it the guard is off


def age_of(rec):
    """Seconds since a ledger record was written; a record with no usable stamp is infinitely old."""
    try:
        return time.time() - calendar.timegm(time.strptime(rec["ts"], "%Y-%m-%dT%H:%M:%SZ"))
    except (KeyError, ValueError, TypeError):
        return float("inf")


def faulted(c):
    """The `cmd` of every step filed as a factory fault in the last FAULT_TTL seconds: it is not offered again until then. A filed fault never removes a step for good: its dependants would wait for it forever."""
    return {r.get("cmd") for r in c.recs(fresh=True) if r["t"] == "fault" and r.get("filed") and age_of(r) < FAULT_TTL}


def host(*args):
    """factory-host.py <args> (the lead check and the host card), its stdout or ''. Best effort: a missing script, a timeout or any error is silence, never a failure of the step."""
    try:
        return subprocess.run([sys.executable, str(HERE / "factory-host.py"), *args], capture_output=True, text=True, timeout=12).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def card(state, c, what=""):
    host("card", state, "--text", f"{c.change} {what}".strip()[:120])


def notice(line, c=None):
    """One NOTICE line the coordinator shows in the chat (and pushes with the PushNotification tool when it has one): a wait over 5 minutes, a park, a filed fault."""
    print(f"NOTICE {line}")


def open_stuck(c, nxt):
    open_item(c, "stuck", None, what=f"`done` offered the same step twice and nothing was recorded in between, so it does not advance: {nxt[len('NEXT: '):][:300]}", cmd=nxt,
              options=["Fix what stops the step, then resolve this item", "Drop the work that needs it"])
    settle_decisions(c)  # a repeated step is a factory fault, never an owner question: retried once, then filed


MOVED = ("accepted", "nochange", "merged", "verify", "gate", "dropped", "handoff", "carry", "checkpoint")  # the records that mean work happened, as opposed to bookkeeping


def moved_key(c):
    """Like progress_key, but the ledger part counts only work records: a wait, a decision or a fault the call itself writes is not progress."""
    n = sum(1 for r in c.recs(fresh=True) if r["t"] in MOVED)
    return f"{n}|" + progress_key(c).split("|", 1)[1]


def wait_record(recs):
    """The open wait: the newest `wait` record when no `waitend` follows it, else None."""
    last = next((r for r in reversed(recs) if r["t"] in ("wait", "waitend")), None)
    return last if last and last["t"] == "wait" else None


def can_clear(c, recs, ref):
    """True when what a task or requirement waits for can still happen: a plan task that is not dropped, a plan milestone, an open item. A producer the plan does not have, or a dropped one, never merges."""
    ids = {t["id"]: m["id"] for m in c.plan_ms() for t in m.get("tasks", [])}
    if ref in ids:
        return ledger.outcome(recs, ids[ref], ref) != "dropped"
    return ref in {m["id"] for m in c.plan_ms()} or any(i["id"] == ref for i in ledger.unresolved(recs))


def waits_of(c, recs, its, bl, scope):
    """What the run is waiting for, one line each: an open `wait` item, a task or requirement whose blocker is a producer that can still merge. Empty when nothing is a wait."""
    found = [f"{i['id']} (until {', '.join(map(str, wait_of(c, i))) or 'its producer'})" for i in its if item_class(c, i) == "wait"]
    found += [f"task {m} {t} waits for {v[1]}" for (m, t), v in bl["tasks"].items() if v[0] == "wait" and (not scope or m == scope) and can_clear(c, recs, v[1])]
    if not scope:
        found += [f"requirement {r} waits for {v[1]}" for r, v in bl["reqs"].items() if v[0] == "wait" and can_clear(c, recs, v[1])]
    return list(dict.fromkeys(found))


def owner_held(c, recs, its, bl, scope):
    """True when every producer a wait names is held by an open owner-class item (nothing but the owner can move it), so waiting only restarts a clock that every ledger write resets."""
    prods = [p for i in its if item_class(c, i) == "wait" for p in wait_of(c, i) or [None]]
    prods += [v[1] for (m, t), v in bl["tasks"].items() if v[0] == "wait" and (not scope or m == scope) and can_clear(c, recs, v[1])]
    prods += [] if scope else [v[1] for v in bl["reqs"].values() if v[0] == "wait" and can_clear(c, recs, v[1])]
    return bool(prods) and all(p and any(item_class(c, i) in STOPS and i["kind"] != "stuck" and (i.get("T") == p or i.get("M") == (task_ms(c, p) or p)) for i in its) for p in prods)


def wait_out(c, o, what):
    """The end of a `done` that has nothing to run but something to wait for: NEXT: WAIT, exit 1, never a stuck item, never PARKED. The wait is one ledger record (what and since), written when it starts or its
    reason changes, closed by `waitend` when the run moves again. This call itself re-checks for up to WAIT_POLL seconds (the ledger head, the integration tip, the milestone branches) and carries on when
    something moved; the coordinator only runs `done` again. After WAIT_CAP seconds without progress it returns None and the caller parks as before."""
    recs = c.recs(fresh=True)
    key = ledger.digest(what)
    cur = wait_record(recs)
    if cur and cur.get("key") != key:
        c.add({"t": "waitend", "why": "its reason changed"})
        cur = None
    if not cur:
        if (cap := ledger.latest(recs, "waitend", capped=True)) and cap.get("head") == moved_key(c):
            return None  # it hit the cap and nothing moved since: parked, not waited on again
        cur = c.add({"t": "wait", "key": key, "what": what[:300], "head": moved_key(c)})
    elif age_of(cur) > WAIT_CAP:
        if cur.get("head") == moved_key(c):
            c.add({"t": "waitend", "capped": True, "head": moved_key(c), "why": f"no progress for {WAIT_CAP // 3600} h"})
            return None
        c.add({"t": "waitend", "why": "something moved"})
        cur = c.add({"t": "wait", "key": key, "what": what[:300], "head": moved_key(c)})
    start, before = time.time(), progress_key(c)
    while not o.get("polled") and WAIT_POLL > 0 and time.time() - start < min(WAIT_POLL, time_left() - 20):
        time.sleep(min(15, max(0.2, WAIT_POLL / 20)))
        if c.tip_ref().startswith("refs/remotes/"):
            git(c.repo, "fetch", "-q", "--", "origin")
        if progress_key(c) != before:
            return cmd_done(c, {**o, "polled": True})
    waited = age_of(cur)
    if NOTICE_AFTER <= waited < float("inf"):
        mark, stamp = c.root / ".factory" / "state" / "wait-noticed", f"{key}:{1 + int(waited) // 3600}"  # once when it crosses the limit, then once an hour
        try:
            seen = mark.read_text()
        except OSError:
            seen = ""
        if seen != stamp:
            asks = sum(1 for i in ledger.unresolved(recs) if item_class(c, i) in ASKS)
            notice(f"waiting {int(waited) // 60} min for {what[:160]}" + (f"; {asks} owner question(s) open" if asks else ""), c)
            try:
                mark.parent.mkdir(parents=True, exist_ok=True)
                mark.write_text(stamp)
            except OSError:
                pass
    print(f"DONE PENDING wait {what}")
    print(f"NEXT: WAIT {what[:200]} (re-check in {max(1, WAIT_POLL // 60)} min: nothing else can run; run {cmdline(c, 'done')} again, it re-checks for that long itself)")
    return 1


def wait_over(c):
    """The run moves again: close an open wait record."""
    if wait_record(c.recs()):
        c.add({"t": "waitend", "why": "the run moves again"})


def emit(c, lines, nxt, scope, o=None):
    """The last two NEXT lines of `done` (a scoped integrate, the release), with the same loop guard: a repeated one is retried once after a fresh fetch, then filed as a factory fault and left out for
    FAULT_TTL; with nothing else to run the call waits for that, it never parks the run."""
    if nxt in faulted(c) or repeated(c, nxt) or any(i["kind"] == "stuck" and i.get("cmd") == nxt for i in ledger.unresolved(c.recs(fresh=True))):
        if nxt not in faulted(c):
            open_stuck(c, nxt)
        if nxt not in faulted(c):  # the first repeat: retried once, after the fresh fetch settle_decisions made
            print(*lines, sep="\n")
            print(nxt)
            remember(c, nxt)
            return 1
        remember(c, None)
        if wait_out(c, o or {}, f"the step is filed as a factory fault ({nxt[len('NEXT: '):][:120]})"):
            return 1
        parked(c, {}, [i for i in ledger.unresolved(c.recs(fresh=True)) if not scope or i.get("M") == scope])
        return 0
    print(*lines, sep="\n")
    print(nxt)
    remember(c, nxt)
    return 1


def cmd_done(c, o):
    sync(c)
    reconcile(c)
    sweep(c, o)
    settle_run_items(c)
    settle_decisions(c)
    owner_questions(c)
    recs = c.recs(fresh=True)
    holdout = holdout_digest(c)
    scope = o.get("scope")
    last = c.plan_ms()[-1]["id"] if c.plan_ms() else None
    if scope and scope == last:
        scope = None  # the final milestone ends the run: the release and every run-wide condition count, a scoped SHIPPED is only for a milestone that is not the last
    away = others(c, recs)
    if scope and scope in away:
        return say("DONE", False, f"{scope} is {held_text(away[scope])}", f"FIX another lane owns {scope}: run {cmdline(c, 'lane')} for a milestone that is free")
    if scope:
        claim(c, scope)  # a lane's own `done` renews its lease
    go, _ = runnable(c, recs, scope)
    its = [i for i in ledger.unresolved(recs) if not scope or i.get("M") == scope]
    if scope:
        reqs = milestone(c, scope).get("covers", [])
        m = ledger.latest(recs, "merged", M=scope)
        code = ledger.code_sha(c.repo, m["sha"]) if m and m.get("sha") else current_code(c, o)
    else:
        reqs, code = c.plan.get("requirements", []), current_code(c, o)
    miss = undelivered(c, recs, reqs, code, holdout)
    # the delta reaches specs/ only when the whole plan is delivered on the candidate, whatever scope this call names
    allmiss = miss if not scope else undelivered(c, recs, c.plan.get("requirements", []), current_code(c, o), holdout)
    print(f"DELIVERED {len(reqs) - len(miss)}/{len(reqs)}" + (f" UNDELIVERED {','.join(miss)}" if miss else ""))
    print("DELTA " + ("APPLY" if not allmiss else f"WITHHOLD undelivered: {','.join(allmiss)}"))
    bl0 = blockers(c, recs, allmiss)
    print(progress_line(c, recs, bl0, len(c.plan.get("requirements", [])), len(allmiss)))
    spec = [i for i in its if i["kind"] == "spec"]
    if spec and not allmiss:
        for i in spec:
            c.add({"t": "resolve", "id": i["id"], "evidence": "every requirement of the plan is delivered"})
        its = [i for i in its if i["kind"] != "spec"]
    # every step that can still run, computed before the run may park: builds, integration or an intermediate release of a milestone that is ready, verification, drops
    integ = [m_ for m_ in integratable(c, recs, holdout) if (not scope or m_ == scope) and m_ not in away]
    rels = [m_ for m_ in releasable(c, recs, holdout) if (not scope or m_ == scope) and m_ not in away]
    ver, drops = verifiable(c, recs, miss, o, holdout), [d for d in droppable(c, recs) if d[0] not in away]
    gates = [m_ for m_ in integratable(c, recs, holdout, True) + releasable(c, recs, holdout, True) if (not scope or m_ == scope) and m_ not in away]  # built and verified, only the gate receipt is missing
    if its and allmiss and not scope and not go and not spec and not ledger.latest(recs, "decided", kind="spec") and not ver and not drops and not integ and not rels:  # parked with requirements undelivered: the delta waits, and an item says so
        open_item(c, "spec", None, what=f"the delta is not applied to specs/: undelivered {', '.join(allmiss)}", options=["Answer the open items; the next run delivers them and applies the delta", "Accept the change without them"])
        settle_decisions(c)  # the item it just opened is a `decide` item too
        its = [i for i in ledger.unresolved(c.recs(fresh=True)) if not scope or i.get("M") == scope]
    dep = dependents(c, recs)  # the step that unlocks the most waiting tasks goes first; the category order below is the tie-break
    go.sort(key=lambda x: -dep[x[1]])
    integ.sort(key=lambda m_: -weight_ms(c, dep, m_))
    gates.sort(key=lambda m_: -weight_ms(c, dep, m_))
    steps = []  # (lines to print, the NEXT line) in the order they are offered
    for d in pending_revisions(c, recs):  # a decision whose option adds work: the run appends the F task to fixes.md itself, no plan revision, no owner
        steps.append(([f"DONE PENDING fix {d['id']}"], f"NEXT: FIX append an F<n> task for {d.get('item')} (item: {d.get('item')}, covers a requirement the plan already covers, M: {d.get('M') or 'a follow-up milestone M<x>-fix'}) "
                       f"to changes/{c.change}/fixes.md, check it with `python3 .factory/check-plan.py {c.plan_arg} --fixes changes/{c.change}/fixes.md`, commit it on the milestone branch (never edit plan.md), then {cmdline(c, 'done')}"))
    if go:
        steps.append(([f"RUNNABLE {m_} {t}" for m_, t in go] + [f"DONE CONTINUE {len(go)} runnable"], f"NEXT: FIX build {go[0][0]} {go[0][1]} ({cmdline(c, 'start', go[0][0], go[0][1])})"))
    for i in ledger.unresolved(recs):  # a run-class merge conflict is work: a builder repairs it in a task worktree while its budget lasts
        if i.get("conflict") and i.get("M") and (not scope or i["M"] == scope) and item_class(c, i) == "run" and (rid := repair_task(c, recs, i)):
            steps.append(([f"DONE PENDING repair {i['M']}"], f"NEXT: FIX repair {i['M']} ({i['id']}): {cmdline(c, 'start', i['M'], rid)}, dispatch a builder in that worktree to merge {c.tip_ref()} and resolve the conflict in "
                           f"{', '.join(i['conflict'])}, commit, then from the milestone checkout {cmdline(c, 'finish', i['M'], rid)} and {cmdline(c, 'target', i['M'], '--resume')}, then done again"))
            break
    fresh = sorted((m_ for m_ in refreshable(c, recs) if (not scope or m_ == scope) and m_ not in away), key=lambda m_: -weight_ms(c, dep, m_))
    if fresh:
        steps.append(([f"DONE PENDING refresh {fresh[0]}"], f"NEXT: FIX in the checkout on milestone/{c.change}-{fresh[0]}: {cmdline(c, 'update', fresh[0])}, then {cmdline(c, 'target', fresh[0], '--resume')}, then done again"))
    if integ:
        steps.append(([f"DONE PENDING integrate {integ[0]}"], f"NEXT: FIX {cmdline(c, 'integrate', integ[0])}"))
    if rels:
        steps.append(([f"DONE PENDING release {rels[0]}"], f"NEXT: FIX open the milestone's PR into base, then {cmdline(c, 'release-merge', '--M', rels[0], '--pr', '<n>')} (it hands the PR to the owner, who merges it)"))
    if ver:
        vm, where = verify_hint(c, recs, o, scope, ver[0])
        if (len(c.plan_ms()) == 1 or "final candidate" not in where) and (nar := narrowed(c, recs, vm)):
            steps.append(narrow_step(c, vm, nar))  # a gap round's verify is narrowed; the final candidate of a plan of several milestones is verified whole
        else:
            steps.append(([f"DONE PENDING verify {','.join(ver)}"], f"NEXT: FIX run the verifier on {where}, save its report, then {cmdline(c, 'verify', vm, '--report', '<file>')}"))
    again = [x for x in reverifiable(c, recs, holdout) if not scope or x[0] == scope]
    if again:
        m_, hard, soft = again[0]
        what = (f"own candidate: {','.join(hard)}" + (f"; deferred: {','.join(soft)}" if soft else "")) if hard else f"deferred: {','.join(soft)}"
        nar = narrowed(c, recs, m_) if hard else None
        if nar:
            steps.append(narrow_step(c, m_, nar))
        else:
            steps.append(([f"DONE PENDING verify {m_} ({what})"], f"NEXT: FIX run the verifier on {m_}'s own candidate" + (f" for {', '.join(hard)}" if hard else "")
                          + (f"; list {', '.join(soft)} as `deferred to <M>` rows (a later milestone covers them too) or verify them" if soft else "") + f", save its report, then {cmdline(c, 'verify', m_, '--report', '<file>')}"))
    if gates:
        steps.append(([f"DONE PENDING gate {gates[0]}"], f"NEXT: FIX {cmdline(c, 'gate', gates[0])} until it prints no FAIL, then done again"))
    if drops:
        steps.append(([f"DONE PENDING drop {drops[0][0]} {drops[0][1]}"], f"NEXT: FIX {cmdline(c, 'drop', drops[0][0], drops[0][1])}"))
    skipped = {i.get("cmd") for i in its if i["kind"] == "stuck"} | faulted(c)  # a NEXT that looped once is not offered again
    for lines, nxt in steps:
        if nxt in skipped:
            continue
        if repeated(c, nxt):
            open_stuck(c, nxt)
            if nxt not in faulted(c):  # the first repeat is retried once, after the fresh fetch settle_decisions made
                wait_over(c)
                print(*lines, sep="\n")
                print(nxt)
                remember(c, nxt)
                return 1
            its = [i for i in ledger.unresolved(c.recs(fresh=True)) if not scope or i.get("M") == scope]
            skipped.add(nxt)
            continue
        wait_over(c)
        print(*lines, sep="\n")
        print(nxt)
        remember(c, nxt)
        return 1
    remember(c, None)
    if away and not scope:  # another lane still holds work: this lane has nothing left, but the change is neither parked nor shipped
        print(f"DONE PENDING lanes: {', '.join(f'{m_} {held_text(h)}' for m_, h in away.items())}")
        print(f"NEXT: RETRY {cmdline(c, 'done')} once that lane has integrated its milestone (or its lease ran out); this lane's own scope is `done --scope <M>`")
        return 1
    if (waits := waits_of(c, recs, its, bl0, scope)) and owner_held(c, recs, its, bl0, scope):  # every producer waits for the owner: park with those items on the sheet, the waits listed behind them
        wait_over(c)
    elif waits:  # nothing can run, something is awaited: the run waits in-session, it never parks on that
        if wait_out(c, o, "; ".join(waits[:3]) + (f" (+{len(waits) - 3} more)" if len(waits) > 3 else "")):
            return 1
    else:
        wait_over(c)
    if its:
        if not scope:  # the invariant: PARKED only when every unbuilt task and undelivered requirement traces to an owner-class item
            bl = blockers(c, recs, allmiss)
            bad = next(((f"task {k[0]} {k[1]}", v) for k, v in bl["tasks"].items() if not bl["terminal"](v)), None) or next(((f"requirement {k}", v) for k, v in bl["reqs"].items() if not bl["terminal"](v)), None)
            if bad and bad[1][0] == "run" and bad[1][1] in ("build", "repair") and steps:  # a run blocker with an available step is never parked behind: print the step
                wait_over(c)
                print(*steps[0][0], sep="\n")
                print(steps[0][1])
                return 1
            if bad and bad[1][0] == "wait" and holder_of(c, its, bad[1][1]):  # waiting on a producer an open item holds: that is a wait on the item (the sheet lists it), not a stuck run
                bad = None
            if bad and f"blocker: {bad[0]}" not in faulted(c) and not any(i["kind"] == "stuck" and i.get("cmd") == f"blocker: {bad[0]}" for i in its):
                open_item(c, "stuck", None, what=f"no mechanical step is left, yet {bad[0]} is class {bad[1][0]} on {bad[1][1]}: {bad[1][2]}", cmd=f"blocker: {bad[0]}",
                          options=["Name what it waits for with `open --kind wait`, or decide it", "Drop it"])
                settle_decisions(c)  # that stuck item is a factory fault: retried once, then filed
                its = [i for i in ledger.unresolved(c.recs(fresh=True))]
        parked(c, o, its, miss=miss if not scope else None)
        return 0
    if miss:  # `ver` is empty here: nothing is verifiable now, so another `PENDING verify` would loop; an item names what is undelivered and the run parks
        open_item(c, "verify", scope, what=f"nothing can be verified yet and {', '.join(miss)} is undelivered: finish what the milestones that cover it still wait for", options=["Answer what blocks it", "Accept the change without it"])
        its = [i for i in ledger.unresolved(c.recs(fresh=True)) if not scope or i.get("M") == scope]
        parked(c, o, its, miss=None)
        return 0
    if scope:
        if ms_merged(recs, scope) and all(task_done(c, recs, scope, t["id"]) for t in milestone(c, scope).get("tasks", [])):
            print(f"DONE SHIPPED scope={scope}")
            print(f"FOR {identity_line(c)}")
            return 0
        return emit(c, [f"DONE PENDING {scope} is not merged into the integration tip"], f"NEXT: FIX {cmdline(c, 'integrate', scope)}", scope, o)
    cand = out(c.repo, "rev-parse", "--verify", "--quiet", f"{c.cand_ref(o)}^{{commit}}")
    rel = release_state(c, recs, holdout, current_code(c, o), spec_tree(c, c.cand_ref(o)), cand)
    if rel:
        print(f"DONE SHIPPED {'merge' if rel[0] == 'merge' else 'handoff'}={rel[1]}")
        print(f"FOR {identity_line(c)}")
        card("shipped", c, "shipped")
        return 0
    return emit(c, ["DONE PENDING release" + (" (the recorded handoff no longer matches its PR or the candidate: hand off again)" if ledger.latest(recs, "handoff", final=True) else "")],
                f"NEXT: FIX {cmdline(c, 'release-merge', *(['--M', last] if last and not c.plan.get('integration') else []))}", scope, o)


REQ_ROW = re.compile(r"^\s*\|?\s*[*`]*([^|\s*`]+)[*`]*\s*\|(.*)$")
INSTANCE = re.compile(r"^\s*[-*]\s*instances?\b[^:]*:\s*(.+)$", re.I)


def cmd_verify(c, o):
    rpt = o.get("report")
    p = (c.repo / rpt) if rpt and not os.path.isabs(rpt) else Path(rpt or "/nonexistent")
    if not p.is_file():
        return say("VERIFY", False, f"no report file {rpt}", "FIX save the verifier's report verbatim to changes/<slug>/evidence/<M>/verify-<codeSha>.md and pass it with --report")
    text = p.read_text()
    rev = (re.findall(r"Tested revision:?\**\s*`?([0-9a-f]{7,40})", text) or [None])[-1]
    full = out(c.repo, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}") if rev else None
    code = ledger.code_sha(c.repo, full) if full else None
    if not code:
        return say("VERIFY", False, "the report names no `Tested revision:` that exists in this repo", "FIX ask the verifier for its report again; it must name the full SHA it checked out")
    named = re.search(r"verify-([0-9a-f]{40})\.md$", p.name)
    if named and named.group(1) != code:
        return say("VERIFY", False, f"the file name says code {named.group(1)} but the report's revision has code {code}", f"FIX rename the file to verify-{code}.md or save the right report")
    verdict = (re.findall(r"VERDICT:\**\s*(PASS|FAIL)", text) or [None])[-1]
    if not verdict:
        return say("VERIFY", False, "the report has no `VERDICT: PASS|FAIL` final line", "FIX ask the verifier for the complete report")
    rows, unverified, deferred = [], [], []
    declared = set(c.plan.get("requirements", []))  # rows are read against the approved plan's own ids, legacy `<spec>/R<n>` ones included
    reported = (re.findall(r"Holdout digest:\**\s*`?([0-9a-f]{8,40})", text) or [None])[-1]
    current = holdout_digest(c)
    if reported != current:  # one digest, computed by `digest`, no override: a report that saw other hidden tests than the current ones (or none where there are some, or some where there are none) certifies nothing
        return say("VERIFY", False, f"the report's Holdout digest ({reported}) is not the current hidden tests' digest ({current or 'none'})", f"FIX run `{cmdline(c, 'digest')}`, have the verifier run its hidden checks again and put that value in its `Holdout digest:` line")
    digest = current
    cur, instances = None, {}  # a sweep requirement (contrast, focus, targets, revocation paths): every failing instance is a `- instance: ...` line under its row
    for line in text.splitlines():
        m = REQ_ROW.match(line)
        if cur and (inst := INSTANCE.match(line)):
            instances.setdefault(cur, []).append(inst.group(1).strip()[:300])
        if m and m.group(1) in declared:
            cur = m.group(1)
            cols = [x.strip(" *`") for x in m.group(2).split("|")]
            res = next((x for x in cols[1:] if x in ("PASS", "FAIL")), None)
            if res:
                rows.append((m.group(1), res, (re.search(r"\b(bug|gap)\b", m.group(2)) or [None, None])[1]))
            elif "UNVERIFIED" in cols[1:]:
                unverified.append(m.group(1))
            elif d := re.search(r"\bdeferred to (M\d+[a-z]?)\b", m.group(2), re.I):
                deferred.append((m.group(1), d.group(1)))
    if not rows and not unverified and not deferred:
        return say("VERIFY", False, "no `req-<n> | expected | observed | PASS or FAIL | ...` rows in the report", "FIX ask the verifier for the per-requirement lines")
    failed = [r for r in rows if r[1] == "FAIL"]
    wide = verdict == "FAIL" and not failed  # a FAIL no row names (a holdout or a neighbouring flow): kept apart, every row keeps its own result
    nar = narrow_rows(c, c.recs(fresh=True), milestone(c), code, full) if re.search(r"Scope:\**\s*narrowed", text, re.I) else None
    if nar:
        listed = {r[0] for r in rows} | set(unverified) | {d[0] for d in deferred}
        miss = [x for x in nar["failed"] + nar["touched"] if x not in listed]
        if miss:
            return say("VERIFY", False, f"the narrowed report leaves out {', '.join(miss)}: the rows that failed or that the round's files touch are always re-checked", "FIX ask the verifier to run those rows too and save its report again")
    recs = [{"t": "verify", "M": c.ms, "req": r, "codeSha": code, "inputHash": req_inputs(c, r), "digest": digest, "result": res,
             "label": label, "revision": full, **({"instances": instances[r]} if instances.get(r) else {})} for r, res, label in rows]
    if nar:  # the rows the round did not touch keep their earlier PASS here, marked CARRIED: not a verdict at this code, so the full verify at milestone close still has to pass every row
        kept = {r["req"]: r["result"] for r in c.recs() if r["t"] == "verify" and r.get("M") == c.ms and r["codeSha"] == nar["from"]}
        recs += [{"t": "verify", "M": c.ms, "req": x, "codeSha": code, "inputHash": req_inputs(c, x), "digest": digest, "result": "CARRIED", "from": nar["from"], "revision": full}
                 for x in milestone(c).get("covers", []) if x not in {r[0] for r in rows} | set(unverified) | {d[0] for d in deferred} and kept.get(x) in ("PASS", "CARRIED")]
    recs += [{"t": "verify", "M": c.ms, "req": r, "codeSha": code, "inputHash": req_inputs(c, r), "digest": digest, "result": "DEFERRED", "to": to, "revision": full} for r, to in dict(deferred).items()]
    recs.append({"t": "verify", "M": c.ms, "req": "*report*", "codeSha": code, "inputHash": "", "digest": digest, "result": "FAIL" if wide else "PASS", "revision": full})  # FAIL only for a failure no row names
    c.append(lambda _: recs)
    for r in dict.fromkeys(unverified):  # a requirement the verifier could not exercise is not delivered: it is an open item
        open_item(c, "requirement", c.ms, req=r, what=f"{r} is UNVERIFIED in the verifier's report for {c.ms}: it could not be exercised", options=["Add a way to exercise it and verify again", "Accept it as untested"])
    if not rows and unverified:
        return say("VERIFY", True, f"{c.ms} {len(unverified)} requirement(s) UNVERIFIED, opened as requirement items")
    if not failed and not wide:
        return say("VERIFY", True, f"{c.ms} {len(rows)} requirement(s) PASS at code {code}" + (f"; {len(set(unverified))} UNVERIFIED opened as requirement items" if unverified else "")
                   + (f"; {len(dict(deferred))} deferred to a later milestone" if deferred else "")
                   + (f"; {sum(1 for r in recs if r['result'] == 'CARRIED')} row(s) CARRIED from the earlier PASS (narrowed round): the next verify covers them at this code" if nar else ""))
    names = ", ".join(r[0] for r in failed) or f"report-wide FAIL ({', '.join(r[0] + ' PASS' for r in rows)} keep their results)"
    n, spent, nxt = budget(c, "gap", c.ms, what=f"{c.ms} fails verification: {names}")
    swept = [f"INSTANCES {r[0]} ({len(instances[r[0]])} failing): " + " | ".join(instances[r[0]][:20]) for r in failed if instances.get(r[0])]
    if swept and not spent:  # a sweep requirement: the first gap round gets every instance the verifier listed, not one per round
        nxt += f"; hand the builder every failing instance of {', '.join(x.split()[1] for x in swept)} listed above in this one round"
    if spent:  # only the requirements the verifier failed are opened; a report-wide FAIL opens one verify item of its own
        rounds = RETRIES["gap"]
        nxt = ("OPEN " + "; then ".join(open_cmd(c, "requirement", c.ms, req=r[0], what=f"{r[0]} fails verification after {rounds} gap rounds", options=past_ceiling_options(c, c.ms, r[0]), why=f"{c.ms} cannot ship while {r[0]} fails verification") for r in failed) if failed
               else "OPEN " + open_cmd(c, "verify", c.ms, what=f"{c.ms} fails verification report-wide after {rounds} gap rounds: a holdout or neighbouring-flow failure no requirement row names",
                                options=past_ceiling_options(c, c.ms, "the failing flow"), why=f"{c.ms} cannot ship while a holdout or neighbouring flow fails"))
    return say("VERIFY", False, f"{c.ms} {names} FAIL at code {code} (gap round {n})", nxt, swept)


def cmd_decide(c, o):
    rev = out(c.repo, "rev-parse", "--verify", "--quiet", f"{o.get('revision')}^{{commit}}") if o.get("revision") else None
    if not (o.get("what") and o.get("why") and rev):
        return say("DECIDE", False, "needs --what, --why and --revision <sha of the revision commit>", "FIX pass all three flags; the revision must be a commit in this repo")
    if git(c.repo, "merge-base", "--is-ancestor", c.approved, rev).returncode or git(c.repo, "merge-base", "--is-ancestor", rev, "HEAD").returncode:
        return say("DECIDE", False, f"revision {rev} must descend from the owner's approved {c.approved} and be under HEAD", "FIX commit the DECIDED plan change on the milestone branch first, then pass that commit")
    q = subprocess.run([sys.executable, str(HERE / "check-plan.py"), str(c.plan_file), "--approved", rev, "--owner", c.approved], capture_output=True, text=True)
    if q.returncode:  # the revision may differ from the owner's plan only in the whitelist keys, each DECIDED entry citing a covered requirement
        return say("DECIDE", False, f"revision {rev} is not a valid decided revision of the owner's plan", "FIX change only files, mayTouch, allowTestEdits and testChanges with `decided` entries (req, why), commit it, then run decide again; a NEW fix task is never a plan revision: append it to changes/<slug>/fixes.md (an F<n> task, see plan-standard.md), commit that, and continue",
                   [ln for ln in q.stdout.strip().splitlines() if not ln.startswith("NEXT:")])
    recs = c.recs()
    did = f"decision-{sum(1 for r in recs if r['t'] == 'decide') + 1}"
    c.add({"t": "decide", "id": did, "M": c.ms, "what": o["what"], "why": o["why"], "revisionSha": rev, **({"standing": True} if o.get("standing") else {})})  # a standing rule is listed under "Previous decisions and standing rules", never asked again
    return say("DECIDE", True, did)


def cmd_widen(c, o):
    """Grant milestone M paths outside its mayTouch for a requirement it covers. Refused: globs, protected paths, an existing test file, an already integrated migration."""
    files = [f for f in (o.get("files") or "").split(",") if f]
    if not (files and o.get("req") and o.get("why")):
        return say("WIDEN", False, "needs --files a,b --req <requirement> --why <reason>", "FIX pass all three flags")
    req = o["req"]

    def ask(what):
        return "OPEN " + open_cmd(c, "requirement", c.ms, req=req, what=what, options="approve the files in a plan revision (recommended)|drop the clause that needs them")
    if req not in (milestone(c).get("covers") or []):
        return say("WIDEN", False, f"{req} is not a requirement {c.ms} covers", ask(f"{c.ms} needs files for {req}, which it does not cover"))
    tip = c.tip_ref()
    for f in files:
        if f.startswith("/") or ".." in f.split("/") or re.search(r"[*?\[]", f) or f.endswith("/"):
            return say("WIDEN", False, f"{f} is not one exact repo-relative file", "FIX name each file, no globs or directories")
        if check_plan.hits_protected(f, c.plan):
            return say("WIDEN", False, f"{f} is a protected path", ask(f"{c.ms} needs the protected path {f}: approve the files in a plan revision"))
        exists = git(c.repo, "cat-file", "-e", f"{tip}:{f}").returncode == 0
        if exists and re.search(r"(^|/)(tests?|__tests__|e2e)/|\.(test|spec)\.|_test\.|(^|/)test_[^/]*\.py$", f):
            return say("WIDEN", False, f"{f} is an existing test file", ask(f"{c.ms} needs to edit the existing test {f}: approve the files in a plan revision"))
        if exists and re.search(r"migrat", f):
            return say("WIDEN", False, f"{f} is a migration already integrated", f"FIX add a new forward migration file instead, or {ask(f'{c.ms} needs to change the integrated migration {f}: approve the files in a plan revision')}")
    wid = f"widen-{sum(1 for r in c.recs() if r['t'] == 'widen') + 1}"
    c.add({"t": "widen", "id": wid, "M": c.ms, "req": req, "files": files, "why": o["why"]})
    return say("WIDEN", True, f"{wid} {c.ms} may also change {', '.join(files)} for {req}")


def task_branch_ok(c, task):
    return out(c.repo, "branch", "--show-current") == c.branch


def merge_commit_of(c, task):
    """The sha of the first-parent `factory-merge:` commit of the task on HEAD, or None."""
    log = out(c.repo, "log", "--first-parent", "--format=%H %s", "HEAD") or ""
    return next((ln.split()[0] for ln in log.splitlines() if ln.split(" ", 1)[1:] == [f"{MERGE_PREFIX}{c.name(task)}"]), None)


def cmd_drop(c, task):
    if not task_branch_ok(c, task):
        return say("DROP", False, f"run it from the milestone worktree on {c.branch}", f"FIX cd to the milestone worktree on {c.branch}")
    if out(c.repo, "status", "--porcelain", "--untracked-files=no"):
        return say("DROP", False, "the milestone worktree has uncommitted tracked changes", "FIX commit or discard them, then run drop again")
    recs = c.recs()
    if not task_done(c, recs, c.ms, task):
        return say("DROP", False, f"{task} is not an accepted task of {c.ms}", "FIX name a task that finish accepted")
    victims, grow = [task], True
    while grow:
        grow = False
        for t in milestone(c).get("tasks", []):
            if t["id"] not in victims and any(n in victims for n in t.get("needs", [])) and task_done(c, recs, c.ms, t["id"]):
                victims.append(t["id"])
                grow = True
    log = (out(c.repo, "log", "--first-parent", "--format=%H %s", "HEAD") or "").splitlines()
    order = [(ln.split()[0], v) for ln in log for v in victims if ln.split(" ", 1)[1:] == [f"{MERGE_PREFIX}{c.name(v)}"]]
    if len(order) != len(victims):
        return say("DROP", False, "a task to drop has no factory-merge commit on the milestone branch", "FIX check `git log --first-parent` on the milestone branch")
    for sha, v in order:  # newest first
        r = git(c.repo, "-c", "user.name=factory", "-c", "user.email=factory@localhost", "revert", "-m", "1", "--no-edit", sha)
        if r.returncode:
            git(c.repo, "revert", "--abort")
            files = (out(c.repo, "diff", "--name-only", f"{sha}^1", sha) or "").splitlines()
            if "nothing to commit" in r.stdout + r.stderr or (files and not git(c.repo, "diff", "--quiet", f"{sha}^1", "HEAD", "--", *files).returncode):  # reverted by hand already: that is the drop
                c.add({"t": "dropped", "M": c.ms, "T": v, "revert": out(c.repo, "rev-parse", "HEAD")})
                continue
            spent = False
            while not spent:  # a revert that conflicts conflicts again: the whole budget is spent at once, `done` stops asking for the drop and the item parks the milestone
                _, spent, nxt = budget(c, "conflict", c.ms, v, what=f"reverting {v}'s merge {sha} conflicts")
            return say("DROP", False, f"reverting {v}'s merge {sha} conflicts: {(r.stdout + r.stderr).strip()[:200]}", nxt)
        c.add({"t": "dropped", "M": c.ms, "T": v, "revert": out(c.repo, "rev-parse", "HEAD")})
    st = c.state()
    for v in victims:
        release_worktree(c, v)
        st["tasks"].pop(v, None)
    c.save(st)
    return say("DROP", True, f"{', '.join(victims)} reverted on {c.branch}; run the verifier on the new candidate")


def cmd_outcome(c, kind, task):
    if kind == "accepted" and not task_branch_ok(c, task):
        return say(kind.upper(), False, f"run it from the milestone worktree on {c.branch}", f"FIX cd to the milestone worktree on {c.branch}")
    rec = {"t": kind, "M": c.ms, "T": task}
    if kind == "accepted":
        rec["codeSha"] = ledger.code_sha(c.repo, "HEAD")
    c.add(rec)
    release_worktree(c, task)  # recorded by hand (a merge done elsewhere): the checkout is done with
    return say(kind.upper(), True, f"{c.ms} {task}")


def cmd_attempt(c, kind, o):
    kind = kind.replace("-", "_")
    if kind not in RETRIES:
        return say("ATTEMPT", False, f"kind must be one of {', '.join(sorted(RETRIES))}", "FIX use one of the budgeted kinds")
    n, spent, nxt = budget(c, kind, c.ms, o.get("T"), what=o.get("what", ""))
    if not spent:
        say("ATTEMPT", True, f"{kind} failure {n} (retries allowed: {RETRIES[kind]})")
        print(f"NEXT: {nxt}")
        return 0
    return say("ATTEMPT", False, f"{kind} failure {n}: the {RETRIES[kind]} retries are used up", nxt)


def conflict_union(path):
    """Resolve a text file's conflict markers by keeping both sides (the progress log of plan.md)."""
    text = Path(path).read_text()
    Path(path).write_text("".join(ln for ln in text.splitlines(True) if not re.match(r"^(<{7}|={7}|>{7})", ln)))


def take_run_files(path, conflicted, plan_arg):
    """Settle a merge conflict that is only the run's own files: `.factory/*` takes the incoming copy (the integration tip's or the milestone head's; the guard hook re-syncs the shipped bytes before the next script command, so old bytes in a merge never run)
    and plan.md keeps both sides of its progress log. True when nothing else conflicted and the merge can be committed."""
    if not conflicted or not all(f == plan_arg or f.startswith(".factory/") for f in conflicted):
        return False
    for f in conflicted:
        if f == plan_arg:
            conflict_union(Path(path) / f)
        elif git(path, "checkout", "--theirs", "--", f).returncode:  # deleted on their side: it is gone
            git(path, "rm", "-q", "--", f)
        git(path, "add", "--", f)
    return True


def cmd_refresh(c):
    """Merge the milestone head into every active task branch, so a DECIDED revision reaches them before their next check."""
    gaps = [p.name[len(c.change) + 1:] for p in (c.root / ".worktrees").glob(f"{c.change}-{c.ms}-gap*")]
    ids = [t["id"] for t in milestone(c).get("tasks", [])] + sorted(gaps)
    names, bad = [], 0
    for t in ids:
        wt = c.worktree(t)
        if not wt.exists():
            continue
        r = git(wt, "merge", "--no-edit", c.branch)
        if r.returncode:
            conflicted = (out(wt, "diff", "--name-only", "--diff-filter=U") or "").splitlines()
            if take_run_files(wt, conflicted, c.plan_arg):
                if git(wt, "-c", "user.name=factory", "-c", "user.email=factory@localhost", "commit", "--no-edit").returncode == 0:
                    names.append(t)
                    continue
            git(wt, "merge", "--abort")
            n, spent, nxt = budget(c, "conflict", c.ms, t, what=f"{t} does not merge the milestone head")
            bad += say("REFRESH", False, f"{t} conflicts with {c.branch} in {', '.join(conflicted) or 'the merge'}", nxt)
        else:
            names.append(t)
    return 1 if bad else say("REFRESH", True, f"{len(names)} task branch(es) now contain {c.branch}: {', '.join(names) or 'none active'}")


def cmd_update(c):
    """Merge the integration tip into the milestone branch, from its checkout: a built milestone whose base moved needs it before it can be verified, gated or integrated. A conflict in the plan's progress log alone
    keeps both sides; any other conflict is undone and becomes a `builder` item on the milestone (a builder resolves it; a clean gate closes it)."""
    if out(c.repo, "branch", "--show-current") != c.branch:
        return say("UPDATE", False, f"run it from the milestone checkout on {c.branch}", f"FIX cd to the milestone checkout on {c.branch}")
    if c.tip_ref().startswith("refs/remotes/"):
        git(c.repo, "fetch", "-q", "--", "origin")  # `target --resume` fetches too: merge the tip it will record, or `done` finds the branch stale again
    tip = c.tip_ref()
    if git(c.repo, "merge-base", "--is-ancestor", tip, "HEAD").returncode == 0:
        return say("UPDATE", True, f"{c.branch} already contains {tip}")
    ident = ["-c", "user.name=factory", "-c", "user.email=factory@localhost"]
    r = git(c.repo, *ident, "merge", "--no-edit", tip)
    if r.returncode:
        conflicted = (out(c.repo, "diff", "--name-only", "--diff-filter=U") or "").splitlines()
        if take_run_files(c.repo, conflicted, c.plan_arg):
            r = git(c.repo, *ident, "commit", "--no-edit")
        if r.returncode:
            git(c.repo, "merge", "--abort")
            iid, _ = open_item(c, "builder", c.ms, what=f"merging {tip} into {c.branch} conflicts in {', '.join(conflicted) or 'the merge'}: resolve it on the milestone branch (migration numbers, generated files), then run the gate",
                               options=["Resolve the merge on the milestone branch"], conflict=conflicted or ["the merge"])
            return say("UPDATE", False, f"{tip} conflicts with {c.branch} in {', '.join(conflicted) or 'the merge'}; the merge is undone and {iid} holds the milestone", f"FIX run done: it offers the repair of {iid} (a builder merges the tip and resolves the conflict)")
    return say("UPDATE", True, f"{c.branch} now contains {tip}", f"FIX {cmdline(c, 'target', c.ms, '--resume')}")


def cmd_launch(c, o):
    if not (o.get("kickoff") and o.get("relaunch")):
        return say("LAUNCH", False, "needs --kickoff <path> and --relaunch <command>", "FIX pass both flags")
    c.add({"t": "launch", "kickoff": o["kickoff"], "relaunch": o["relaunch"], "owner": out(c.repo, "rev-parse", "--verify", f"{c.approved}^{{commit}}") or c.approved})
    card("started", c, "started")
    return say("LAUNCH", True, "recorded")


# ---- release merge ----

def pr_info(c, o, ms):
    if o.get("pr"):
        target = str(o["pr"])
    else:
        target = c.plan.get("integration") or (f"milestone/{c.change}-{ms}" if ms else None)
    if not target:
        return None
    return gh_json(c, "pr", "view", target, "--json", "number,url,state,headRefOid,headRefName,baseRefName,baseRefOid,mergeStateStatus,mergeCommit,isDraft")


def pr_checks(c, num):
    """(the PR's required checks, None) or (None, why): an unreadable answer is never an empty one. `gh pr checks` exits non-zero for red or pending checks but still prints the rows."""
    try:
        p = subprocess.run(["gh", "pr", "checks", str(num), "--required", "--json", "name,bucket,link"], cwd=c.repo, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)[:120]
    try:
        rows = json.loads(p.stdout)
        if isinstance(rows, list):
            return rows, None
    except ValueError:
        pass
    if re.search(r"no (?:required )?checks reported", p.stderr + p.stdout, re.I):
        return [], None
    return None, (p.stderr or p.stdout).strip()[:120] or "no answer"


def vetoes(c, recs, ms):
    """Open items that keep a PR into base from being handed off or merged: the milestone's own, every run-wide one (no milestone: credential, paid, billing, owner-action, ...) and every security item."""
    return [i for i in ledger.unresolved(recs) if not ms or i.get("M") in (None, ms) or i["kind"] in ("owner-action", "security")]


def ci_clock(c, ms, num):
    """Seconds the run has waited on this PR (the first `ci` attempt is written on the first wait, so the 30 minutes survive every call)."""
    first = ledger.latest(c.recs(fresh=True), "attempt", kind="ci", pr=num)
    first = first or c.add({"t": "attempt", "kind": "ci", "pr": num, "M": ms})
    return time.time() - calendar.timegm(time.strptime(first["ts"], "%Y-%m-%dT%H:%M:%SZ")), first


def wait_or_open(c, ms, info, what):
    """One wait step of the PR (pending or unreadable checks, a merge GitHub has queued): RETRY with the clock written, or a `ci` item after 30 minutes."""
    num = info["number"]
    age, _ = ci_clock(c, ms, num)
    if age >= CI_WAIT_SECONDS:
        open_item(c, "ci", ms, what=f"{what} for 30 minutes on {info['url']}", pr=num, check=what[:60], options=["Wait longer", "Merge by hand"])
        return say("RELEASE", False, f"{what}: still waiting after {int(age // 60)} min", "OPEN recorded as a ci item")
    return say("RELEASE", False, f"{what} ({int(age // 60)} of 30 min)", f"RETRY ci-wait wait a minute, then {cmdline(c, 'release-merge', *(['--M', ms] if ms else []), *(['--pr', num]))} again")


def recheck_protection(c, info):
    """An owner-action item that came from branch protection resolves once the PR is mergeable again on its current head (the caller has checked verification, gate and checks on that head)."""
    for i in ledger.unresolved(c.recs(fresh=True)):
        if i["kind"] == "owner-action" and i.get("protection") and i.get("pr") == info["number"] and info.get("mergeStateStatus") in ("CLEAN", "HAS_HOOKS"):
            c.add({"t": "resolve", "id": i["id"], "evidence": f"PR {info['number']} is mergeable on {info['headRefOid']} (the item was raised for {i.get('headSha')}): the branch protection rule is met"})


def cmd_release_merge(c, o):
    sync(c)
    reconcile(c)
    ms = o.get("M")
    if ms and not milestone(c, ms):
        return say("RELEASE", False, f"{ms} is not a milestone of the plan", "FIX name a milestone of the approved plan, or leave --M out for the whole run")
    if ms and c.plan.get("integration"):
        return say("RELEASE", False, f"the plan has an integration branch: {ms} merges into the local integration ref, and only the one release PR goes into base", f"FIX run {cmdline(c, 'integrate', ms)} for the milestone and release-merge without --M for the release PR")
    last = c.plan_ms()[-1]["id"] if c.plan_ms() else None
    final = not ms or ms == last
    scope = None if final else ms  # the final milestone ends the run: whole-plan requirements, outcomes and vetoes count
    reqs = c.plan.get("requirements", []) if final else milestone(c, ms).get("covers", [])
    tasks = [(m["id"], t["id"]) for m in c.plan_ms() if final or m["id"] == ms for t in m.get("tasks", [])]
    holdout = holdout_digest(c)
    local = out(c.repo, "rev-parse", "--verify", "--quiet", c.cand_ref(o)) or "HEAD"
    info = pr_info(c, o, ms)
    recs = c.recs(fresh=True)
    if info and info.get("state") == "MERGED":  # an already-merged PR is reconciled first: it may be the replacement that resolves a wrong-base item
        return merged_pr(c, o, info, ms, final, reqs, recs, holdout)
    vs = [i for i in vetoes(c, recs, scope) if not (info and i.get("protection") and i.get("pr") == info["number"])]  # before any push or PR; a protection item of this PR is re-judged on the head below
    if vs:
        for line in items_lines(vs):
            print(line)
        return say("RELEASE", False, f"REFUSED {len(vs)} open item(s)", f"FIX {cmdline(c, 'items')} and resolve or answer them")
    if c.plan.get("spend") == "none":
        open_item(c, "paid", scope, what=f"pushing would start paid CI; verified locally at {local}", options=["Raise `spend` to release-pr in a plan revision", "Keep it local"])
        return say("RELEASE", False, "REFUSED the plan's spend is none: a push would start paid CI", "OPEN recorded as a paid item; resolve it after the owner raises spend")
    if not info:
        print(f"PUSH_OK {local} (no open item, hold, owner action or spend limit forbids the push)")
        return say("RELEASE", False, "no pull request found (gh missing, not logged in, or no PR for the head branch)", "FIX push the branch, open the PR into base, then pass it with --pr <number>")
    num, head, base = info["number"], info["headRefOid"], info["baseRefName"]
    expect_head = c.plan.get("integration") if final and c.plan.get("integration") else f"milestone/{c.change}-{ms}" if ms else None
    if info.get("headRefName") not in (None, expect_head) and expect_head:
        return say("RELEASE", False, f"PR {num} is from {info['headRefName']}, not {expect_head}", "FIX pass the PR of this milestone's (or the release's) branch with --pr")
    if git(c.repo, "rev-parse", "--verify", "--quiet", f"{head}^{{commit}}").returncode:
        git(c.repo, "fetch", "-q", "origin")
    code = ledger.code_sha(c.repo, head)
    if info.get("state") != "OPEN":
        return say("RELEASE", False, f"PR {num} is {info.get('state')}, not open", "FIX reopen it or open a new PR, then pass it with --pr")
    if base != c.plan["base"]:
        return say("RELEASE", False, f"PR {num} targets {base}, not the approved {c.plan['base']}", f"FIX change its base to {c.plan['base']} (`gh pr edit {num} --base {c.plan['base']}`), then run release-merge again")
    if code is None:
        return say("RELEASE", False, f"the PR head {head} is not in this repo", "FIX run `git fetch origin`, then run release-merge again")
    waiting = [f"{m_}/{t_}" for m_, t_ in tasks if ledger.outcome(recs, m_, t_) not in ("accepted", "nochange", "dropped")]
    if waiting:
        return say("RELEASE", False, f"REFUSED tasks without an outcome: {', '.join(waiting[:6])}", f"FIX {cmdline(c, 'runnable')} and finish what it lists")
    miss = undelivered(c, recs, reqs, code, holdout)
    if miss:
        return say("RELEASE", False, f"REFUSED requirements without a verify PASS at the PR head's code {code}: {','.join(miss)}",
                   f"FIX run the verifier on {head}, save its report, then {cmdline(c, 'verify', ms or last, '--report', '<file>')}")
    cand = release_sha(c, o, ms, final)
    if head != cand:  # the handoff is for the candidate this run built and verified, never for whatever the PR happens to hold
        return say("RELEASE", False, f"REFUSED PR {num}'s head {head} is not the local release candidate {cand}", f"FIX push the candidate ({cand}) to the PR's branch, or pass the PR of this candidate with --pr")
    gate = ledger.latest(recs, "gate", M=ms or last, codeSha=code)
    if not gate or gate.get("baseOid") != info.get("baseRefOid"):  # after a rebase or a base that moved the comparison runs again, against the base the PR now has
        return say("RELEASE", False, f"REFUSED no passing gate for the PR head's code {code} against the PR's base {info.get('baseRefOid')}" + (f" (the gate compared against {gate.get('baseOid')})" if gate else ""),
                   f"FIX `git fetch origin`, run `{cmdline(c, 'target', ms or last, '--resume')}` in the milestone worktree at the PR head, then {cmdline(c, 'gate', ms or last)} until it passes")
    bref = info["baseRefOid"] if info.get("baseRefOid") and out(c.repo, "rev-parse", "--verify", "--quiet", f"{info['baseRefOid']}^{{commit}}") else f"refs/remotes/origin/{base}"
    if bad := spec_problems(c, bref, head, final):  # the delta is applied after verification: the exact tree that is handed off is checked
        return say("RELEASE", False, f"REFUSED {head} changes specs/ beyond the approved delta: {', '.join(bad[:5])}", "OPEN record an open item for the owner (task-step.py open): a spec edit outside the approved delta is never self-approved")
    # the PR must be merge-ready before it is handed off or merged: not a draft, not behind, no conflict, every required check read and green, no required review outstanding
    if info.get("isDraft"):
        return say("RELEASE", False, f"PR {num} is a draft", f"FIX `gh pr ready {num}`, then run release-merge again")
    if info.get("mergeStateStatus") == "BEHIND":
        n, spent, nxt = budget(c, "conflict", ms, "rebase", what=f"PR {num} is behind {base}")  # the attempt is written before the rebase runs, so a failed rebase counts too
        if spent:
            open_item(c, "release", scope, what=f"PR {num} is behind {base} again after a rebase: {info['url']}", pr=num, options=["Rebase it by hand", "Merge it by hand"])
            return say("RELEASE", False, f"PR {num} is BEHIND {base} after the one rebase", "OPEN recorded as a release item")
        r = subprocess.run(["gh", "pr", "update-branch", str(num), "--rebase"], cwd=c.repo, capture_output=True, text=True)
        return say("RELEASE", False, f"the PR was BEHIND base: rebase {'ok' if r.returncode == 0 else 'failed: ' + r.stderr.strip()[:120]}",
                   (f"FIX fetch the rebased head, then {cmdline(c, 'target', ms or last, '--resume')}, {cmdline(c, 'gate', ms or last)} against the new base, the verifier on the new head with {cmdline(c, 'verify', ms or last, '--report', '<file>')}, then release-merge again" if r.returncode == 0
                    else f"RETRY conflict (attempt {n} is written): rebase {head} onto {base} by hand, push it, then release-merge again"))
    if info.get("mergeStateStatus") == "DIRTY":
        n, spent, nxt = budget(c, "conflict", ms, "release", what=f"PR {num} conflicts with {base}")
        return say("RELEASE", False, f"PR {num} conflicts with {base}", nxt)
    checks, why = pr_checks(c, num)
    if checks is None:  # unknown is never green
        return wait_or_open(c, ms, info, f"the required checks of PR {num} cannot be read ({why})")
    red = [x for x in checks if x.get("bucket") in ("fail", "cancel")]
    wait = [x for x in checks if x.get("bucket") != "pass" and x not in red and x.get("bucket") != "skipping"]
    if red:
        n, spent, nxt = budget(c, "release_fix", ms, what=f"required check {red[0]['name']} is red on PR {num}")
        if spent:
            open_item(c, "release", scope, what=f"required check {red[0]['name']} stays red on {info['url']} after {RETRIES['release_fix']} fix rounds", pr=num, options=["Fix it by hand", "Waive the check"])
            nxt = f"OPEN recorded as a release item for {red[0]['name']}"
        return say("RELEASE", False, f"required check {red[0]['name']} is red on PR {num} ({red[0].get('link', '')})", nxt)
    if wait:
        return wait_or_open(c, ms, info, f"required check {wait[0]['name']} is still pending on PR {num}")
    if info.get("mergeStateStatus") == "BLOCK" "ED":  # green checks, but a required review or another rule is outstanding: that is the owner's action, on this head
        open_item(c, "owner-action", scope, what=f"PR {info['url']} needs a required review or rule before it can merge (head {head})", pr=num, headSha=head, base=base, planBase=base, protection=True, options=["Meet the rule and merge", "Change the rule"])
        return say("RELEASE", False, f"PR {num} is blocked by a required review or rule", "OPEN recorded as an owner-action item; release-merge again once the PR is mergeable on this head")
    if info.get("mergeStateStatus") not in BASE_STATES:
        return wait_or_open(c, ms, info, f"GitHub reports PR {num} as {info.get('mergeStateStatus')}")
    recheck_protection(c, info)  # mergeable now, on this head, verified and gated above
    if vetoes(c, c.recs(fresh=True), scope):  # re-read immediately before acting: an item opened meanwhile holds the PR
        return say("RELEASE", False, "REFUSED an item was opened while the PR was checked", f"FIX {cmdline(c, 'items')} and resolve or answer it")
    # The run never merges into base: it records the handoff (PR, head, base OID, code) and the owner merges. `done` re-reads the PR every time before it accepts the handoff.
    if not ledger.latest(recs, "handoff", pr=num, headSha=head, baseOid=info.get("baseRefOid")):
        c.add({"t": "handoff", "pr": num, "url": info["url"], "headSha": head, "codeSha": code, "specTree": spec_tree(c, head), "base": base, "baseOid": info.get("baseRefOid"), "M": ms, "final": final})
    if not final:
        open_item(c, "owner-action", ms, what=f"merge PR {info['url']} (verified head {head})", pr=num, headSha=head, base=base, planBase=base, options=["Merge it", "Hold it"])
    return say("RELEASE", True, f"HANDOFF {info['url']} (the owner merges it; verified head {head})")


def merged_pr(c, o, info, ms, final, reqs, recs, holdout):
    """release-merge on a PR that is already merged: a receipt only for GitHub's merge commit on the approved base and a head the verifier covered; a replacement on the approved base resolves a wrong-base item."""
    num, head, base = info["number"], info["headRefOid"], info["baseRefName"]
    msha = (info.get("mergeCommit") or {}).get("oid")
    if git(c.repo, "rev-parse", "--verify", "--quiet", f"{head}^{{commit}}").returncode:
        git(c.repo, "fetch", "-q", "origin")
    code = ledger.code_sha(c.repo, head)
    handoff = ledger.latest(recs, "handoff", pr=num)
    if base != c.plan["base"]:
        open_item(c, "owner-action", None if final else ms, what=f"PR {num} merged into {base}, not {c.plan['base']}: the change still needs {c.plan['base']}", pr=num, planBase=c.plan["base"], options=["Open a replacement PR into " + c.plan["base"], "Accept " + str(base)])
        return say("RELEASE", False, f"PR {num} merged into {base}, not the approved {c.plan['base']}", "OPEN recorded as an owner-action item")
    if not msha:
        return say("RELEASE", False, f"PR {num} is merged but GitHub names no merge commit", f"FIX {cmdline(c, 'release-merge', *(['--pr', num]))} again in a minute")
    if not ((handoff and handoff.get("headSha") == head) or (code and not undelivered(c, recs, reqs, code, holdout))):
        open_item(c, "verify", None if final else ms, what=f"PR {num} merged head {head}, which no verifier PASS covers: verify it", pr=num, headSha=(handoff or {}).get("headSha"), mergedHead=head, options=["Run the verifier on the merged head"])
        return say("RELEASE", False, f"PR {num} merged head {head} without a verified PASS for it", "OPEN recorded as a verify item; run the verifier on that head")
    c.add({"t": "merged", "kind": "release" if final else "pr", "M": ms, "pr": num, "headSha": head, "codeSha": code, "specTree": spec_tree(c, head), "mergeSha": msha, "base": base})
    for i in [i for i in ledger.unresolved(c.recs(fresh=True)) if i["kind"] in ("owner-action", "verify") and i.get("planBase") == base and (final or i.get("M") == ms)]:
        c.add({"t": "resolve", "id": i["id"], "evidence": f"a verified replacement PR {num} merged on {base} as {msha}"})
    return say("RELEASE", True, f"PR {num} is already merged as {msha}")


# ---- main ----

FLAGS = {"--approved": "approved", "--suite": "suite", "--side": "side", "--scope": "scope", "--kind": "kind", "--M": "M", "--T": "T", "--req": "req",
         "--rule": "rule", "--options": "options", "--retry": "retry", "--what": "what", "--why": "why", "--revision": "revision", "--files": "files", 
         "--report": "report", "--ref": "ref", "--pr": "pr", "--cmd": "cmd", "--check": "check", "--wizard": "wizard", "--until": "until", "--kickoff": "kickoff", "--relaunch": "relaunch", "--answers-json": "answers_json", "--choose": "choose", "--change": "change", "--out": "out", "--rev": "rev", "--question": "question", "--norec": "norec", "--survivors": "survivors"}
BOOL = {"--standing": "standing", "--resume": "resume", "--poll": "poll", "--all": "all", "--sheet": "sheet", "--md": "md", "--round": "round", "--end": "end"}
NARGS = {"target": 3, "start": 4, "pin": 4, "finish": 4, "gate": 3, "status": 3, "review": 5, "hardener": 4, "score": 3, "carried": 3, "open": 2, "resolve": 3, "items": 2, "runnable": 2, "done": 2,
         "release-merge": 2, "decide": 3, "widen": 3, "verify": 3, "drop": 4, "accepted": 4, "nochange": 4, "refresh": 3, "update": 3, "integrate": 3, "attempt": 4, "launch": 2, "preflight": 2, "digest": 2, "lane": 2, "answers": 2}
TREE_CMDS = {"start", "finish", "gate", "drop", "accepted", "nochange", "decide", "widen", "review", "pin", "refresh"}  # commands that read or write this checkout's files under the plan
LEASED = {"target", "start", "pin", "finish", "gate", "drop", "accepted", "nochange", "review", "hardener", "refresh", "update", "integrate", "verify", "attempt"}  # steps of one milestone: they take or renew its lease
PLAN_WIDE = {"answers", "lane", "open", "resolve", "items", "runnable", "done", "release-merge", "launch", "preflight", "digest"}


def parse(argv):
    o, rest, i = {}, [], 0
    while i < len(argv):
        if argv[i] in FLAGS and i + 1 < len(argv):
            o[FLAGS[argv[i]]], i = argv[i + 1], i + 2
        elif argv[i] in BOOL:
            o[BOOL[argv[i]]], i = True, i + 1
        else:
            rest, i = rest + [argv[i]], i + 1
    return rest, o


def usage(msg):
    print(msg, file=sys.stderr)
    print("NEXT: FIX run `python3 .factory/task-step.py` with the arguments in its header (see the first lines of the script)", file=sys.stderr)
    return 2


def dispatch(a, o):
    ms = None if a[0] in PLAN_WIDE else a[2]
    c = Ctx(a[1], ms, o["approved"], guard=a[0] != "launch", tree=a[0] in TREE_CMDS)
    cmd = a[0]
    if cmd in LEASED and (h := claim(c, c.ms)):
        return say(cmd.upper(), False, f"{c.ms} is {held_text(h)}", f"FIX another lane owns {c.ms}: run {cmdline(c, 'lane')} for a milestone that is free")
    if cmd in ("integrate", "release-merge"):  # one lane integrates at a time
        if h := claim(c, "integration", 10):
            return say(cmd.upper(), False, f"another lane is integrating ({held_text(h)})", f"RETRY {cmd}: run the same command again in a minute")
        try:
            return run_cmd(c, a, o)
        finally:
            ledger.lease(c.repo, c.change, "integration", session_id(c), release=True)
    return run_cmd(c, a, o)


def run_cmd(c, a, o):
    cmd = a[0]
    if cmd in ("start", "finish", "drop", "accepted", "nochange"):
        return {"start": lambda: cmd_start(c, a[3]), "finish": lambda: cmd_finish(c, a[3]), "drop": lambda: cmd_drop(c, a[3]),
                "accepted": lambda: cmd_outcome(c, "accepted", a[3]), "nochange": lambda: cmd_outcome(c, "nochange", a[3])}[cmd]()
    return {"target": lambda: cmd_target(c, o.get("resume")), "pin": lambda: cmd_pin(c, a[3]), "status": lambda: cmd_status(c),
            "gate": lambda: cmd_gate_launch(c, o["suite"], o.get("side", "")) if o.get("suite") else cmd_gate(c, bool(o.get("poll")), bool(o.get("round"))),
            "review": lambda: cmd_review(c, a[3], a[4]), "hardener": lambda: cmd_hardener(c, a[3], o), "score": lambda: cmd_score(c, o), "carried": lambda: cmd_carried(c), "open": lambda: cmd_open(c, o), "resolve": lambda: cmd_resolve(c, a[2], o),
            "items": lambda: cmd_items(c, o), "runnable": lambda: cmd_runnable(c, o), "done": lambda: done_and_clean(c, o), "release-merge": lambda: cmd_release_merge(c, o), "preflight": lambda: cmd_preflight(c, o), "digest": lambda: cmd_digest(c),
            "decide": lambda: cmd_decide(c, o), "widen": lambda: cmd_widen(c, o), "verify": lambda: cmd_verify(c, o), "refresh": lambda: cmd_refresh(c), "update": lambda: cmd_update(c), "integrate": lambda: cmd_integrate(c),
            "attempt": lambda: cmd_attempt(c, a[3], o), "launch": lambda: cmd_launch(c, o), "lane": lambda: cmd_lane(c), "answers": lambda: cmd_answers(c, o)}[cmd]()


def improve_say(c):
    """The top improvement candidates for the end message (`IMPROVE <scorer> seen <n> times in <r> runs`), from the repos beside this one. Best effort: any failure prints nothing."""
    try:
        p = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "factory-patterns.py"), "--roots", str(c.root.parent), "--repo", str(c.root), "--lines", "--top", "3"],
                           capture_output=True, text=True, timeout=30)
        print(*[ln for ln in p.stdout.splitlines() if ln.startswith("IMPROVE ")], sep="\n", end="\n" if p.stdout.strip() else "")
    except (OSError, subprocess.SubprocessError):
        pass


def done_and_clean(c, o):
    tee, real = Tee(sys.stdout), sys.stdout
    sys.stdout = tee
    try:
        rc = cmd_done(c, o)
    finally:
        sys.stdout = real
    if re.search(r"^DONE (?:SHIPPED|PARKED)", tee.text(), re.M):
        sweep_say(c, True)
        improve_say(c)
    return rc


def timed_dispatch(a, o):
    """dispatch, with its start and end appended to the main checkout's .factory/state/timings.jsonl (outside the ledger)."""
    t0, rc = time.time(), None
    try:
        rc = dispatch(a, o)
        return rc
    finally:
        d = main_state_dir(".")
        if d:
            log_timing(d, {"kind": "step", "cmd": a[0], "change": Path(a[1]).parent.name if len(a) > 1 else None, "M": a[2] if len(a) > 2 else None, "task": a[3] if len(a) > 3 else None,
                           "start": t0, "end": time.time(), "rc": rc})


def work(argv):
    a, o = parse(argv)
    if a[:1] == ["clean"] and len(a) == 2:
        return cmd_clean(a[1], bool(o.get("end")))
    approved = o.get("approved")
    if not a or a[0] not in NARGS or len(a) != NARGS[a[0]] or not approved or not re.fullmatch(r"[0-9a-f]{7,40}", approved):
        return usage("usage: task-step.py <command> <plan.md> [<M> [<T>]] [flags] --approved <sha> (see the header)")
    if a[0] in ("start", "finish", "drop", "accepted", "nochange") and not re.fullmatch(TASK_ID, a[3]):
        return usage(f"{a[3]!r} is not a task id (T<n> or M<n>-gap<n>)")
    signal.signal(signal.SIGTERM, on_deadline)
    try:
        return timed_dispatch(a, o)
    except Abort as e:
        return say(a[0].upper(), False, str(e), e.nxt or "FIX correct the argument named above and run the same command again")
    except (OSError, ValueError, KeyError) as e:
        return say(a[0].upper(), False, f"cannot read the approved plan: {e}", "FIX check the plan path, the approved SHA and that the plan's json block is valid")


def main():
    argv = sys.argv[1:]
    if argv[:1] == ["__job"]:
        return job_main(argv[1], int(argv[2]) if len(argv) > 2 else None)
    if os.environ.get("FACTORY_STEP_CHILD") == "1":
        return work(argv)
    # The deadline: run the work in a child in its own session; at the deadline the child gets SIGTERM (it kills the commands it started),
    # then the whole group gets SIGKILL. Detached suite runs are in sessions of their own and keep going.
    p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *argv], env={**os.environ, "FACTORY_STEP_CHILD": "1", "FACTORY_STEP_DEADLINE": str(DEADLINE)}, start_new_session=True)
    try:
        return p.wait(timeout=DEADLINE)
    except subprocess.TimeoutExpired:
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        killpg(p.pid)
        print(f"{(argv[0] if argv else 'TASK-STEP').upper()} FAIL deadline: the call ran past {DEADLINE} s and was killed")
        print("NEXT: FIX run the same command again; finished checks are in the ledger and are not repeated, detached runs keep going")
        return 1
    except KeyboardInterrupt:
        killpg(p.pid)
        return 130


if __name__ == "__main__":
    sys.exit(main())
