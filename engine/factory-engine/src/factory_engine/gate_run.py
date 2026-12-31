"""The gate (A1-1), native: the plan's suites on the candidate and on the base, integrity, the
rule test and the gate receipt. Ported from the 1.x gate command.

* A suite runs as a detached job (its own session, a flock the worker holds for its whole life, an
  optional machine-wide heavy lock, its own 900 s limit counted after the slot is taken). A job's
  result becomes a `checkpoint` ledger record keyed by (suite, side, code SHA, inputs, nonce), so
  a poll costs nothing and a result is never computed twice.
* The candidate's failures are compared with the base's (`compare`): only failures the base does
  not have fail the gate. A run that failed for the environment (a missing module, no
  node_modules) is no result of the code: it is never checkpointed, the plan's setup is retried
  once, and a second environment failure is `environment`, which the flows park (defects 23, 31).
* Integrity is the native `integrity.check` over the milestone's scope (`tasks.milestone_scope`);
  the milestone's target SHA is the state file `tasks.target` writes.

`python -m factory_engine.gate_run __job <dir> <fd>` is the detached worker.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine import ci_paths, compare, ledger, leftovers, new_check, repo_commands, turn
from factory_engine.basetip import cut_ref
from factory_engine.integrity import check, merge_subjects, merged_task
from factory_engine.node_pin import missing
from factory_engine.plancheck import setup_command
from factory_engine.scrub import scrub_env
from factory_engine.stepkit.adr import _BLOCK
from factory_engine.stepkit.kit import Kit, milestone_of
from factory_engine.stepkit.receipts import merged
from factory_engine.stepkit.receipts import outcome as task_outcome
from factory_engine.tasks import NO_PROJECT, env_failure, milestone_scope, repin
from factory_engine.tasks import revision as task_revision

TEST_TIMEOUT = 900  # one suite, whatever the call's own deadline; `suites[].timeout` names another
FLAKY_RERUNS = 1  # an inconclusive comparison gets one fresh run of both sides, then an item
WAIT_LIMIT = 6 * 3600.0  # so long a suite's clock may stand still in all; then it runs again
# the checkout lacks what the plan's setup installs: not a result of the code
ENV_FAIL = re.compile(
    r"MODULE_NOT_FOUND|Cannot find module|ModuleNotFoundError|command not found"
    r"|Command \"[^\"\n]+\" not found"  # pnpm's word for a missing node_modules/.bin
    r"|(?:ENOENT|No such file or directory)[^\n]*node_modules"
    r"|error while loading shared libraries",
    re.I,
)


def suite_timeout(suite: Any) -> int:
    v = suite.get("timeout") if isinstance(suite, dict) else None
    return v if type(v) is int and v > 0 else TEST_TIMEOUT


def suites_in(plan: dict[str, Any]) -> list[dict[str, Any]]:
    tests = plan.get("tests")
    found = tests.get("suites") if isinstance(tests, dict) else None
    return [s for s in found if isinstance(s, dict)] if isinstance(found, list) else []


def longer(plan: dict[str, Any]) -> tuple[int, int]:
    """The seconds a step that runs or waits for the plan's suites needs on top of its own limits:
    (in total: what they may take beyond the default, on the candidate and on the base; without a
    line of output: what the longest one may)."""
    more = [max(0, suite_timeout(s) - TEST_TIMEOUT) for s in suites_in(plan)]
    return 2 * sum(more), max(more, default=0)


def approved_plan(cwd: Path, change: dict[str, Any]) -> dict[str, Any]:
    """The json block of the plan the owner approved. A run's own record holds only a part of it
    (`engine_plan`), without the suites."""
    if not (change.get("approved") and change.get("planPath")):
        return {}
    m = _BLOCK.search(_out(cwd, "show", f"{change['approved']}:{change['planPath']}"))
    try:
        plan = json.loads(m.group(1)) if m else {}
    except ValueError:
        return {}
    return plan if isinstance(plan, dict) else {}


# ---- processes ----


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def _out(cwd: Path, *args: str) -> str:
    p = _git(cwd, *args)
    return p.stdout.strip() if p.returncode == 0 else ""


def job_env(cwd: Path, jobdir: Path | None = None) -> dict[str, str]:
    """The suite's environment: production credentials scrubbed, headless, and no bytecode (a
    `__pycache__` in the checkout is a dirty tree for the next check, defect 49)."""
    env = scrub_env(os.environ, cwd)
    env.update({"CI": env.get("CI", "true"), "PYTHONDONTWRITEBYTECODE": "1"})
    if jobdir:
        env["DOCKER_CONFIG"] = str(jobdir / "docker")
        env[WAITS] = str(jobdir / "waits")  # its own: the step's clock is not the suite's to touch
    return env


def waiting(file: Path) -> bool:
    """`file` (`WAITS`) names a live process: it waits for the machine."""
    try:
        return alive(int(file.read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return False


def waits_for_another(file: Path, group: int) -> bool:
    """A command inside a suite waits, and somebody outside the suite has the turn it waits for:
    the second number in the file (a repo's own lock), else the holder of the heavy line. A suite
    that says it waits while nobody, or only itself, has the turn counts as running."""
    if not waiting(file):
        return False
    try:
        said = file.read_text().split()
        holder = int(said[1]) if len(said) > 1 else int((_holding() or {}).get("pid", 0))
        return holder not in (0, os.getpid()) and alive(holder) and os.getpgid(holder) != group
    except (OSError, ValueError, IndexError):
        return False


class Clock:
    """A suite's time limit. It stands still while a command of the suite waits for a turn that
    somebody else has, for `WAIT_LIMIT` in all."""

    def __init__(self, limit: float, waits: Path | None = None) -> None:
        self.left, self.waited, self.waits, self.last = limit, 0.0, waits, time.monotonic()

    def tick(self, group: int) -> bool:
        """False when the time is over."""
        now = time.monotonic()
        spent, self.last = now - self.last, now
        still = self.waits and self.waited < WAIT_LIMIT and waits_for_another(self.waits, group)
        if still:
            self.waited += spent
        else:
            self.left -= spent
        return self.left > 0


class Load:
    """How loaded the Mac was during a suite. Critical memory pressure earns a failure its repeat;
    a high load is only noted: this Mac has one for hours, and it excuses nothing."""

    def __init__(self) -> None:
        self.critical, self.most, self.next = False, 0.0, 0.0

    def look(self) -> None:
        if time.monotonic() < self.next:
            return
        self.next = time.monotonic() + float(os.environ.get("FACTORY_LOAD_POLL", "5"))
        self.critical = self.critical or pressure_critical()
        with contextlib.suppress(OSError):
            self.most = max(self.most, os.getloadavg()[0])

    def said(self) -> dict[str, Any]:
        cores = os.cpu_count() or 1
        high = {"load": f"load {self.most:.0f} on {cores} cores"} if self.most > 2 * cores else {}
        return {**high, **({"pressure": True} if self.critical else {})}


def run_shell(
    cmd: str, cwd: Path, timeout: float, env: dict[str, str], pgfile: Path | None = None,
    waits: Path | None = None, load: Load | None = None,
) -> tuple[int, bool, str]:  # fmt: skip
    """(returncode, timed out, output) of one shell command in its own session, so a timeout kills
    its whole group. `pgfile` gets the group id, so a crashed worker's suite can be killed.
    `waits`: the file a command in it writes while it waits for a turn (`Clock`)."""
    p = subprocess.Popen(
        ["/bin/sh", "-c", cmd], cwd=cwd, env=env, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, start_new_session=True,
    )  # fmt: skip
    if pgfile:
        pgfile.write_text(str(p.pid))
    clock = Clock(timeout, waits)
    while True:
        if load:
            load.look()
        try:
            text, _ = p.communicate(timeout=max(0.01, min(1.0, clock.left)))
        except subprocess.TimeoutExpired:
            if clock.tick(p.pid):
                continue
            _killpg(p.pid)
            text, _ = p.communicate()
            return p.returncode, True, text.strip() + f"\ntimed out after {timeout} s"
        if p.returncode and (note := missing(env, cwd)):
            text = f"{text.rstrip()}\n{note}"
        return p.returncode, False, text.strip()


def _killpg(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


# ---- the machine-wide heavy lock ----


def heavy_lock() -> Path:
    # one fixed machine-wide path: $TMPDIR differs per session
    return Path(os.environ.get("FACTORY_HEAVY_LOCK") or Path.home() / ".cache/factory/heavy.lock")


def _holding() -> dict[str, Any] | None:
    """What the live run holding the heavy slot wrote; a dead holder's file goes."""
    lock = heavy_lock()
    d = lock.with_name(lock.name + ".holders")
    for f in sorted(d.glob("*.json")) if d.is_dir() else ():
        try:
            h = json.loads(f.read_text())
            if alive(h["pid"]):
                return dict(h)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        f.unlink(missing_ok=True)
    return None


def heavy_holder(default: str = "another run") -> str:
    """'<suite> in <repo> (pid N)' of a live run holding a heavy slot."""
    h = _holding()
    return f"{h.get('suite')} in {h.get('repo')} (pid {h['pid']})" if h else default


def inherited() -> bool:
    """This process was started by a command that has the turn now (`turn.env`). The mark of a turn
    that is over is worth nothing."""
    mark = os.environ.get(turn.TURN)
    return bool(mark and (_holding() or {}).get("turn") == mark and lock_held(heavy_lock()))


class Place:
    """One place in the heavy line: first come, first served, across every project of this machine.
    The place is a file whose name begins with the time of asking and which the waiting process
    keeps locked, so a dead one loses its place at once.
    shortcut: an older engine, and a repo's lock of its own, take the lock without a place, so the
    order does not hold against them until they are changed."""

    def __init__(self, lock: Path, asked: float) -> None:
        self.line = lock.with_name(lock.name + ".line")
        self.line.mkdir(parents=True, exist_ok=True)
        self.path = self.line / f"{asked:020.6f}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        with self._door():
            self.file = open(self.path, "a+")  # noqa: SIM115 - held for as long as it waits
            fcntl.flock(self.file, fcntl.LOCK_EX)

    @contextlib.contextmanager
    def _door(self) -> Iterator[None]:
        """Nobody looks at the line while a place is made: it would read as a dead one's."""
        with open(self.line / ".door", "a+") as door:
            fcntl.flock(door, fcntl.LOCK_EX)
            yield

    def first(self) -> bool:
        with self._door():
            for f in sorted(p for p in self.line.iterdir() if p.name != ".door"):
                if f == self.path:
                    return True
                if lock_held(f):
                    return False
                f.unlink(missing_ok=True)
        return True

    def leave(self) -> None:
        self.path.unlink(missing_ok=True)
        self.file.close()


def pressure_critical() -> bool:
    """macOS memory pressure level 4. FACTORY_PRESSURE_FILE holds a level for tests.
    shortcut: no Linux PSI, calibrate its thresholds before adding it."""
    try:
        if os.environ.get("FACTORY_PRESSURE_FILE"):
            return Path(os.environ["FACTORY_PRESSURE_FILE"]).read_text().strip() == "critical"
        if sys.platform == "darwin":
            level = subprocess.run(
                ["sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
                capture_output=True, text=True, timeout=5,
            ).stdout.strip()  # fmt: skip
            return level == "4"
    except (OSError, subprocess.SubprocessError):
        pass
    return False


class Busy(Exception):
    """The heavy lock did not come free in the time the caller had; the text says who holds it."""


def take_heavy(
    jobdir: Path, heavy: dict[str, str], within: float | None = None, asked: float | None = None
) -> tuple[Any, Path]:
    """Block until this run holds the one heavy lock; the 900 s limit starts after. Admission
    pauses while memory pressure is critical and resumes after three calm reads. Returns the open
    lock file and the holder file. `Busy` when `within` seconds were not enough. The line is fair
    (`Place`); `asked` is when the run was asked for, if that was before this call."""
    until = None if within is None else time.monotonic() + within
    lock = heavy_lock()
    lock.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock, "a+")  # noqa: SIM115 - held for the run's life, closed by the caller
    marker, poll = jobdir / "queued", float(os.environ.get("FACTORY_PRESSURE_POLL", "1"))

    def mark(**kw: str) -> None:  # the marker `queue_note` reads
        marker.write_text(json.dumps({"suite": heavy.get("suite", ""), **kw}))

    paused, calm, tried = False, 0, False
    place = Place(lock, time.time() if asked is None else asked)
    try:
        while True:
            if tried and until is not None and time.monotonic() > until:
                f.close()
                raise Busy("memory pressure" if paused else heavy_holder())
            tried = True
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
                if place.first():
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
            except BlockingIOError:
                pass
            mark(behind=heavy_holder("an earlier one in the line"))
            time.sleep(0.2)
    finally:
        place.leave()
    marker.unlink(missing_ok=True)
    holders = lock.with_name(lock.name + ".holders")
    holders.mkdir(parents=True, exist_ok=True)
    for left in holders.glob("*.json"):  # the lock is ours, so every other note is a dead one's
        left.unlink(missing_ok=True)
    mine = holders / f"{os.getpid()}.json"
    whole = mine.with_suffix(".tmp")  # in one move: a half-written note reads as a dead one's
    whole.write_text(
        json.dumps({"pid": os.getpid(), "repo": heavy.get("repo", ""), "turn": uuid.uuid4().hex,
                    "suite": heavy.get("suite", ""), "since": int(time.time())})
    )  # fmt: skip
    os.replace(whole, mine)
    return f, mine


def have_turn(mine: Path) -> None:
    """The commands this thread starts from here on have the turn too."""
    turn.held.mark = json.loads(mine.read_text())["turn"]


def drop_heavy(lock: Any, mine: Path) -> None:
    turn.held.mark = ""
    mine.unlink(missing_ok=True)
    lock.close()


# the file a process that waits for its turn writes: its pid, and for a lock other than the heavy
# line the pid of who has that one. It removes the file when the wait is over
WAITS = "FACTORY_WAITS"


@contextlib.contextmanager
def heavy_slot(repo: Path, suite: str, within: float | None = None) -> Iterator[None]:
    """Hold the machine-wide heavy lock for the block, waiting for it first; a block inside
    another of the same thread has it already, and so has a command that such a block started.
    Never start a detached job in one and wait for it: the job takes the lock itself. The step's
    deadline does not run while it waits."""
    if turn.env() or inherited():
        yield
        return
    waits = Path(os.environ[WAITS]) if os.environ.get(WAITS) else None
    with tempfile.TemporaryDirectory(prefix="factory-heavy-") as tmp:
        try:
            if waits:
                with contextlib.suppress(OSError):
                    waits.write_text(str(os.getpid()))
            lock, mine = take_heavy(Path(tmp), {"repo": str(repo), "suite": suite}, within)
        finally:
            if waits:
                with contextlib.suppress(OSError):
                    waits.unlink(missing_ok=True)
        try:
            have_turn(mine)
            yield
        finally:
            drop_heavy(lock, mine)


def log_timing(state_dir: str, rec: dict[str, Any]) -> None:
    """One line of `<main checkout>/.factory/state/timings.jsonl`, outside the ledger. Never fails
    a run."""
    try:
        d = Path(state_dir)
        d.mkdir(parents=True, exist_ok=True)
        if not (d / ".gitignore").exists():
            (d / ".gitignore").write_text("*\n")
        with open(d / "timings.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


# ---- detached jobs ----


def lock_held(path: Path) -> bool:
    """True while some process holds the flock on `path` (a dead holder's lock is gone with it)."""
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


def job_state(jobdir: Path) -> tuple[str, dict[str, Any], str]:
    """('none'|'queued'|'running'|'done'|'lost', result, output). A run is alive exactly while its
    worker holds the flock on <jobdir>/live (taken by the launcher before the worker exists and
    inherited by it), so a dead launcher or a reused pid never reads as alive."""
    if (jobdir / "result.json").exists():
        out = (jobdir / "out.txt").read_text() if (jobdir / "out.txt").exists() else ""
        return "done", json.loads((jobdir / "result.json").read_text()), out
    if not (jobdir / "job.json").exists():
        return "none", {}, ""
    if not lock_held(jobdir / "live"):
        return "lost", {}, ""
    return ("queued" if (jobdir / "queued").exists() else "running"), {}, ""


def reap(jobdir: Path) -> None:
    """Kill the process group a crashed worker left behind, before the run starts again."""
    try:
        os.killpg(int((jobdir / "pgid").read_text()), signal.SIGKILL)
    except (OSError, ValueError):
        pass


def launch_job(
    jobdir: Path,
    cmd: str,
    cwd: Path,
    heavy: dict[str, str] | None = None,
    sha: str | None = None,
    timing: dict[str, Any] | None = None,
    timeout: float = TEST_TIMEOUT,
) -> bool:
    """Start the detached run unless another caller is launching it or it is live. True when this
    call started it. The launcher takes the `live` lock and hands the descriptor to the worker."""
    jobdir.parent.mkdir(parents=True, exist_ok=True)
    claim = open(jobdir.with_name(jobdir.name + ".claim"), "a+")  # noqa: SIM115
    try:
        fcntl.flock(claim, fcntl.LOCK_EX | fcntl.LOCK_NB)  # one launcher at a time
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
            spec = {"cmd": cmd, "cwd": str(cwd), "timeout": timeout, "t0": time.time()}
            spec |= {k: v for k, v in (("heavy", heavy), ("sha", sha), ("timing", timing)) if v}
            (jobdir / "job.json").write_text(json.dumps(spec))
            p = subprocess.Popen(
                [sys.executable, "-m", "factory_engine.gate_run", "__job", str(jobdir), str(live)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, pass_fds=(live,),
            )  # fmt: skip  # its own session: the call's deadline never kills it
        finally:
            os.close(live)  # the worker's copy keeps the lock
        (jobdir / "pid").write_text(str(p.pid))
        return True
    finally:
        claim.close()


def job_main(jobdir: Path) -> int:
    """The detached worker: holds the `live` lock it inherited, takes the heavy lock when the job
    is heavy, checks the checkout is still at the code the job was started for (else the result is
    `stale` and certifies nothing), runs the command and publishes result.json by rename."""
    spec = json.loads((jobdir / "job.json").read_text())
    heavy = spec.get("heavy") if not inherited() else None
    lock = take_heavy(jobdir, heavy, asked=spec.get("t0")) if heavy else None
    if lock:
        have_turn(lock[1])
    start = time.time()
    cwd = Path(spec["cwd"])

    def at_sha() -> bool:
        return not spec.get("sha") or _out(cwd, "rev-parse", "HEAD") == spec["sha"]

    stale, before, load = not at_sha(), leftovers.untracked(cwd), Load()
    rc, timed_out, text = (
        (None, False, "")
        if stale
        else run_shell(spec["cmd"], cwd, spec["timeout"], job_env(cwd, jobdir), jobdir / "pgid",
                       jobdir / "waits", load)
    )  # fmt: skip
    stale = stale or not at_sha()  # the checkout moved while the suite ran
    if not stale:
        leftovers.note_generated(cwd, before)
    (jobdir / "out.txt").write_text(text)
    res = {"rc": rc, "timedOut": timed_out, **({"stale": True} if stale else {}), **load.said()}
    (jobdir / "result.json.tmp").write_text(json.dumps(res))
    os.replace(jobdir / "result.json.tmp", jobdir / "result.json")
    if lock:
        drop_heavy(*lock)
    if t := spec.get("timing"):
        log_timing(
            t["dir"],
            {"kind": "job", "change": t.get("change"), "M": t.get("M"), "digest": t.get("digest"),
             "suite": (spec.get("heavy") or {}).get("suite") or t.get("name"),
             "step": t.get("step"),
             "heavy": bool(spec.get("heavy")), "enqueue": spec.get("t0"), "start": start,
             "end": time.time(), "rc": rc, "timedOut": timed_out, "stale": stale, **load.said()},
        )  # fmt: skip
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "__job":
        return job_main(Path(argv[1]))  # argv[2] is the inherited lock descriptor, held open
    print("usage: python -m factory_engine.gate_run __job <dir> <fd>", file=sys.stderr)
    return 2


# ---- the gate's own context ----


@dataclass
class Gate:
    kit: Kit
    slug: str
    plan_path: str
    approved: str
    plan: dict[str, Any]  # the approved plan's json block
    ms: dict[str, Any]  # this milestone
    cwd: Path  # the candidate checkout
    top: Path  # its toplevel
    root: Path  # the main checkout (holds .worktrees/ and .factory/state/)
    docs_only: bool = False  # ci-paths.json selects no job for the candidate: the suites do not run
    step: str = ""  # the flow step that runs this gate (the stdin document's `step`): metrics
    release: bool = False  # the release candidate: the repo's whole e2e suite is one more suite
    ships: bool = False  # the release's receipt (only it names the milestones): every suite counts
    live: set[Path] = field(default_factory=set)  # the jobs the last `evaluate` left running

    @classmethod
    def from_doc(cls, doc: dict[str, Any], kit: Kit) -> Gate:
        change = dict((doc.get("inputs") or {}).get("change") or {})
        approved, plan_path = str(change.get("approved") or ""), str(change.get("planPath") or "")
        plan = approved_plan(kit.cwd, change)
        top = Path(_out(kit.cwd, "rev-parse", "--show-toplevel") or kit.cwd)
        common = _out(kit.cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        return cls(
            kit, str(change.get("slug") or ""), plan_path, approved, plan, milestone_of(doc),
            kit.cwd, top, Path(common).parent if common else top,
            bool((ci_paths.current(kit.shell, kit.cwd, (doc.get("inputs") or {}).get("ci")) or {})
                 .get("docsOnly")),
            str(doc.get("step") or ""),
            (doc.get("inputs") or {}).get("release") is True,
            bool((doc.get("inputs") or {}).get("milestones")),
        )  # fmt: skip

    @property
    def mid(self) -> str:
        return str(self.ms.get("id", ""))

    @property
    def state_dir(self) -> Path:
        return self.root / ".factory" / "state"

    @property
    def jobs_dir(self) -> Path:
        return self.state_dir / "jobs"

    def records(self) -> list[dict[str, Any]]:
        return self.kit.change.records()

    def code(self, wt: Path) -> str | None:
        head = _out(wt, "rev-parse", "HEAD")
        return self.kit.change.code_sha(head, wt) if head else None


# ---- the milestone's state: the file `tasks.target` writes ----


def state(g: Gate) -> dict[str, Any]:
    """`<checkout>/.factory/state/<M>.json` as 1.x `target` wrote it: {target, tasks: {T: {empty}}}.
    `tasks.target` owns it; this is the only read of it in the gate."""
    try:
        return dict(json.loads((g.top / ".factory" / "state" / f"{g.mid}.json").read_text()))
    except (OSError, ValueError):
        return {"target": None, "tasks": {}}


def tip_ref(g: Gate) -> str:
    """What milestones are cut from: the local integration ref when there is an integration branch
    and the ref exists, else origin's base."""
    local = f"refs/factory/{g.slug}/integration"
    if g.plan.get("integration") and _out(g.top, "rev-parse", "--verify", "--quiet", local):
        return local
    cut = f"refs/factory/{g.slug}/cut"  # a run without integration: native.cut_ref
    if not g.plan.get("integration") and _out(g.top, "rev-parse", "--verify", "--quiet", cut):
        return cut
    if g.plan.get("integration"):
        return f"refs/remotes/origin/{g.plan['integration']}"
    return cut_ref(str(g.plan.get("base") or "main"))


def target_ok(g: Gate, sha: str | None) -> bool:
    """The recorded target must be a commit of the integration tip that HEAD descends from."""
    if not sha or not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False
    tip = tip_ref(g)
    if tip.startswith("refs/remotes/"):
        _git(g.top, "fetch", "-q", "--", "origin")
    return all(
        _git(g.top, "merge-base", "--is-ancestor", sha, ref).returncode == 0
        for ref in (tip, "HEAD")
    )


def repin_to_cut(g: Gate, st: dict[str, Any]) -> str:
    """Measure against the cut when the recorded target is a stale base, and record it."""
    target = str(st.get("target") or "")
    base = str(g.plan.get("base") or "main")
    new = repin(g.top, g.slug, g.plan.get("integration"), base, target)
    if new != target:
        st["target"] = new
        path = g.top / ".factory" / "state" / f"{g.mid}.json"
        path.write_text(json.dumps(st, indent=1) + "\n")
    return new


def task_name(g: Gate, task: str) -> str:
    gap = re.search(r"-(?:gap|repair)\d*$", task)
    return f"{g.slug}-{task}" if gap else f"{g.slug}-{g.mid}-{task}"


def merged_names(g: Gate) -> set[str]:
    return set(_out(g.top, "log", "--first-parent", "--format=%s", "HEAD").splitlines())


def checked_commits(g: Gate, target: str) -> list[str]:
    """The commits `finish` merged: second parents of task merges (`chore(factory): merge <name>`)
    on the first-parent chain from HEAD down to the target; a dropped task is left out."""
    log = _out(
        g.top, "rev-list", "--first-parent", "--parents", "--format=%s", "HEAD", f"^{target}"
    )
    recs = g.records()
    dropped = {r["T"] for r in recs if r.get("t") == "dropped" and r.get("M") == g.mid}
    gone = {task_name(g, t) for t in dropped}
    found: list[str] = []
    lines = log.split("\n")
    for i in range(0, len(lines) - 1, 2):
        shas, subject = lines[i].replace("commit ", "").split(), lines[i + 1]
        if len(shas) == 3 and (name := merged_task(subject)) is not None:
            if name not in gone:
                found.append(shas[2])
    reverts = [r["revert"] for r in recs if r.get("t") == "dropped" and r.get("revert")]
    under = [
        x for x in reverts if _git(g.top, "merge-base", "--is-ancestor", x, "HEAD").returncode == 0
    ]
    return list(reversed(found)) + under


def revision(g: Gate) -> str:
    return task_revision(g.top, g.records(), g.approved)


# ---- baseline worktree ----


def baseline_path(g: Gate) -> Path:
    return g.root / ".worktrees" / task_name(g, "baseline")


def run_setup(g: Gate, wt: Path) -> bool:
    """True when the plan has no `setup` or it succeeds in `wt` (the owner-approved plan's own
    command, so running it adds no trust)."""
    setup = setup_command(g.plan)
    if not setup:
        return True
    with heavy_slot(g.top, "setup"):
        return run_shell(setup, wt, TEST_TIMEOUT, job_env(wt))[0] == 0


def ensure_baseline(g: Gate, target: str) -> tuple[Path, str | None]:
    """(path, None) of the detached baseline worktree at the target with `setup` run (kept when it
    exists: a detached run may still be using it), else (path, why it failed)."""
    path = baseline_path(g)
    if path.exists():
        if why := leftovers.why_no_git(path):
            return path, why
        if _out(path, "rev-parse", "HEAD") == _out(g.top, "rev-parse", f"{target}^{{commit}}"):
            return path, None
        # an interrupted run left it at an older target; a job in there ends as `stale`
        if not leftovers.drop(g.top, path):
            return path, f"the baseline worktree {path} is at another base and cannot be removed"
    # the turn first: a stop in the wait must not leave a baseline without its setup
    with heavy_slot(g.top, "setup") if setup_command(g.plan) else contextlib.nullcontext():
        code, said = leftovers.worktree_git(g.top, "add", "--detach", "--", str(path), target)
        if code:
            return path, f"could not create the baseline worktree {path}: {said.strip()[:200]}"
        ready = run_setup(g, path)
    if not ready:
        return path, f"setup `{g.plan.get('setup')}` failed in the baseline worktree {path}"
    return path, None


def drop_baseline(g: Gate) -> None:
    if baseline_path(g).exists() and not leftovers.why_no_git(baseline_path(g)):
        leftovers.drop(g.top, baseline_path(g))


# ---- checkpoints ----


def resumed(recs: list[dict[str, Any]]) -> int:
    """The ledger number of the owner's latest resume of this run (0: none)."""
    return max((int(r.get("n", 0)) for r in recs if r.get("t") == "resume"), default=0)


def flaky_count(
    recs: list[dict[str, Any]], ms: str, name: str, since: int = 0, side: str = ""
) -> int:
    """The flaky reruns of a suite; with `since`, only those after that ledger number. The
    position counts, not the record's `n`: an attempt keeps its own rerun count in `n`. With
    `side`, without the repeats of another side (`repeats`); "both" leaves the reruns of both."""
    return sum(
        1 for i, r in enumerate(recs, 1)
        if r.get("t") == "attempt" and r.get("kind") == "flaky" and r.get("M") == ms
        and r.get("name") == name and i > since
        and not (side and r.get("repeat") and r.get("side") != side)
    )  # fmt: skip


def repeats(
    recs: list[dict[str, Any]], ms: str, key: tuple[Any, ...], since: int = 0
) -> list[dict[str, Any]]:
    """The repeats of one side alone, after its own time limit or critical memory pressure. `key`:
    suite, side, code and inputs. One for each and resume (`since`): the second failure counts. A
    resume gives a new repeat, it never makes the old one unseen."""
    return [
        r for i, r in enumerate(recs, 1)
        if r.get("t") == "attempt" and r.get("repeat") and r.get("M") == ms and i > since
        and (r.get("name"), r.get("side"), r.get("codeSha"), r.get("inputHash")) == key[:4]
    ]  # fmt: skip


def failed_before(recs: list[dict[str, Any]], ms: str, name: str) -> bool:
    """The newest result of this suite on this milestone's candidate is no pass: it runs first."""
    last = next(
        (r for r in reversed(recs) if r.get("t") == "checkpoint" and r.get("suite") == name
         and r.get("side") == "candidate" and r.get("M", ms) == ms),
        None,
    )  # fmt: skip
    return last is not None and last.get("result") != "PASS"


def find_checkpoint(
    recs: list[dict[str, Any]], key: tuple[str, str, str | None, str, int]
) -> dict[str, Any] | None:
    """The recorded result of this command at this code, never one that failed for the
    environment: that is not a result of the code and runs again. A FAIL or TIMEOUT recorded
    before the owner's latest resume is not kept either: the owner may have fixed the
    environment, so it runs again. A PASS stays."""
    since = resumed(recs)
    return next(
        (
            r for r in reversed(recs)
            if r.get("t") == "checkpoint" and not r.get("env")
            and (r.get("result") == "PASS" or int(r.get("n", 0)) > since)
            and (r.get("suite"), r.get("side"), r.get("codeSha"), r.get("inputHash"),
                 r.get("nonce")) == key
        ),
        None,
    )  # fmt: skip


DIED_TWICE = "the process of this suite ended twice without a result (killed, or the Mac restarted)"


def died_twice(jobdir: Path) -> bool:
    """For a job whose process is gone: False when it may start again, once. After the second death
    the run stops for its environment and nothing is kept, so the next visit starts afresh. Judged
    under the launch claim and per dead process: two callers never count one death twice."""
    with open(jobdir.with_name(jobdir.name + ".claim"), "a+") as claim:
        fcntl.flock(claim, fcntl.LOCK_EX)
        if job_state(jobdir)[0] != "lost":
            return False  # another caller has started it again
        reap(jobdir)  # the suite itself can outlive its worker
        pid = jobdir / "pid"
        dead = pid.read_text() if pid.exists() else "?"
        mark = jobdir.with_name(jobdir.name + ".lost")
        if not mark.exists():
            mark.write_text(dead)
        elif mark.read_text() != dead:
            mark.unlink()
            shutil.rmtree(jobdir, ignore_errors=True)
            return True
        return False


def job_of(g: Gate, key: tuple[Any, ...], since: list[int]) -> Path:
    """The folder of the job for `key`. A run after a resume gets its own, so a failure from before
    it is not read again; but one that still runs, or passed, is waited for and not started anew."""

    def at(n: int) -> Path:
        return g.jobs_dir / ledger.digest(*key, *([n] if n else []))[:16]

    for n in [0, *since[:-1]] if since else []:
        state_, res, _ = job_state(at(n))
        passed = state_ == "done" and res.get("rc") == 0 and not res.get("stale")
        if state_ in ("queued", "running") or passed:
            return at(n)
    return at(since[-1] if since else 0)


LOOKS = (0.1, 30.0)  # seconds between two looks at a job: the first ones, and the longest


def wait_jobs(jobs: Iterable[Path], engine: int) -> None:
    """Returns when none of `jobs` runs or queues any more, looking less often the longer it takes.
    The time of the step around it does not run meanwhile (`WAITS`): each job has its own limit.
    A step whose `engine` (its parent process) is gone ends here and writes nothing more: the job
    goes on, and a resume finds it."""
    waits = Path(os.environ[WAITS]) if os.environ.get(WAITS) else None
    pause, left = LOOKS[0], list(jobs)
    try:
        if waits:
            with contextlib.suppress(OSError):
                waits.write_text(str(os.getpid()))
        while True:
            left = [j for j in left if job_state(j)[0] in ("queued", "running")]
            if os.getppid() != engine:
                raise SystemExit("the engine that waited for this suite is gone")
            if not left:
                return
            time.sleep(pause)
            pause = min(pause * 1.3, LOOKS[1])
    finally:
        if waits:
            with contextlib.suppress(OSError):
                waits.unlink(missing_ok=True)


def settle(g: Gate) -> GateResult:
    """`evaluate`, waited out: once when the jobs start and once each time all of them ended (the
    base's run follows a failure), so the checks around the suites do not run on every look. Still
    `pending` only when nothing runs and three looks in a row change nothing."""
    idle, engine = 0, os.getppid()
    while True:
        g.live.clear()
        res = evaluate(g)
        if not res.pending or set(res.failed) - {"tests"}:
            return res
        idle = 0 if g.live else idle + 1
        if idle == 3:
            return res
        wait_jobs(g.live, engine)


def place_of(
    g: Gate, name: str, cmd: str, side: str, wt: Path, timeout: int, recs: list[dict[str, Any]]
) -> tuple[tuple[str, str, str | None, str, int], Path]:
    """The key of this run (what it is judged by) and the folder of its job."""
    # another limit is another run: a TIMEOUT under the old one says nothing under the new one
    limit = [timeout] if timeout != TEST_TIMEOUT else []
    beside = ledger.beside_code(wt, "HEAD", str(Path(g.plan_path).parent))
    inputs = ledger.digest(name, cmd, g.plan.get("setup", ""), *limit, beside)
    key = (name, side, g.code(wt), inputs, flaky_count(recs, g.mid, name, side=side))
    since = [int(r.get("n", 0)) for r in recs if r.get("t") == "resume"]
    return key, job_of(g, key, sorted(since))


def under_way(g: Gate, name: str, cmd: str, timeout: int) -> bool:
    """The candidate's run of this suite at this code has a result, or a job that will give one."""
    recs = g.records()
    key, jobdir = place_of(g, name, cmd, "candidate", g.top, timeout, recs)
    return bool(find_checkpoint(recs, key)) or job_state(jobdir)[0] in ("queued", "running", "done")


GREEN_ON_REPEAT = "green only when repeated, for the second time in this run: the check or what it "
GREEN_ON_REPEAT += "tests needs a repair"


def checkpoint(
    g: Gate, name: str, cmd: str, side: str, wt: Path, heavy: bool = True,
    timeout: int = TEST_TIMEOUT,
) -> dict[str, Any] | None:  # fmt: skip
    """The ledger checkpoint of `cmd` on this side at this code SHA: read it, else start the
    detached run (once; a lost one again) and return None while it runs."""
    code = g.code(wt)
    if code is None:
        return None
    recs = g.records()
    key, jobdir = place_of(g, name, cmd, side, wt, timeout, recs)
    if rec := find_checkpoint(recs, key):
        return rec
    inputs, nonce = key[3], key[4]
    state_, res, text = job_state(jobdir)
    if state_ == "lost" and died_twice(jobdir):
        return {"env": True, "died": True, "result": "FAIL", "tail": DIED_TWICE}
    if state_ in ("none", "lost"):
        g.live.add(jobdir)
        launch_job(
            jobdir, cmd, wt,
            {"repo": str(g.top), "suite": f"{name} {side}"} if heavy else None,
            sha=_out(wt, "rev-parse", "HEAD"),
            timing={"dir": str(g.state_dir), "change": g.slug, "M": g.mid,
                    "digest": jobdir.name, "name": name, "step": g.step},
            timeout=timeout,
        )  # fmt: skip
        return None
    if state_ != "done":
        g.live.add(jobdir)
        return None
    if res.get("stale"):  # the checkout moved under the run: nothing certified, run again
        shutil.rmtree(jobdir, ignore_errors=True)
        return None
    result = "TIMEOUT" if res["timedOut"] else "PASS" if res["rc"] == 0 else "FAIL"
    ids = dict(compare.diagnostics(text, wt)) if result == "FAIL" else {}
    env = result == "FAIL" and env_failure(ENV_FAIL, text, wt)
    if env:  # the finished run is not kept either, or the next call would read the same failure
        shutil.rmtree(jobdir, ignore_errors=True)
    tail = "\n".join(text.splitlines()[-40:])[-6000:]
    said = {k: res[k] for k in ("load", "pressure") if res.get(k)}
    if again := repeats(recs, g.mid, key):
        said["repeated"] = again[-1]["what"]
        green = [
            r for r in recs
            if r.get("t") == "checkpoint" and r.get("repeated") and r.get("result") == "PASS"
            and (r.get("M"), r.get("suite"), r.get("side")) == (g.mid, name, side)
        ]  # fmt: skip
        if result == "PASS" and side == "candidate" and green:  # no third one: it is a finding
            result, said["unsteady"] = "FAIL", True
            tail = f"{GREEN_ON_REPEAT} ({again[-1]['what']})\n{again[-1].get('tail', '')}"
    rec = {
        "t": "checkpoint", "suite": name, "side": side, "codeSha": code, "inputHash": inputs,
        "nonce": nonce, "result": result, "ids": ids, "M": g.mid, **said,
        "partial": result == "FAIL" and compare.partial(text),
        "errs": compare.error_lines(text, wt) if result == "FAIL" else [],
        "tail": tail, **({"env": True} if env else {}),
    }  # fmt: skip
    return g.kit.change.add(rec)


def judge(cand: dict[str, Any], base: dict[str, Any]) -> tuple[str, str]:
    """('ok'|'pre'|'fail'|'inconclusive', note): the candidate's failures against the base's, as
    sub-multisets of full diagnostic identities."""
    if cand["result"] == "PASS":
        return "ok", ""
    if "TIMEOUT" in (cand["result"], base["result"]):
        return "inconclusive", "a run timed out, so the failures cannot be compared"
    if base["result"] == "PASS":
        return "fail", ""
    if cand.get("partial") or base.get("partial"):
        return "inconclusive", "the output is a partial failure list (a fail-fast run)"
    if any(k.startswith(("goname:", "heading:")) for k in cand["ids"]):
        return "inconclusive", "a test failure came with no location or message"
    if NO_PROJECT.search(cand.get("tail", "")) and NO_PROJECT.search(base.get("tail", "")):
        return "pre", "the tool found no project on either side: nothing to test yet"
    if not cand["ids"] and not base["ids"]:
        errs = set(cand.get("errs") or [])
        if errs and errs <= set(base.get("errs") or []):
            return "pre", "no test names could be read; the base fails with the same errors"
    if not cand["ids"] or not base["ids"]:
        return "inconclusive", "no failing test names could be read from the output"
    ex = compare.excess(Counter(cand["ids"]), Counter(base["ids"]))
    if ex:
        names = [
            (k.split(":", 1)[1] if k.startswith("test:") else k) + (f" x{n}" if n > 1 else "")
            for k, n in sorted(ex.items())[:5]
        ]
        return "fail", "new failing tests: " + ", ".join(names)
    return "pre", ""


def repeat_once(g: Gate, row: dict[str, Any], timeout: int) -> bool:
    """True when this failure came with the suite's own time limit or with critical memory pressure
    and gets its one repeat, alone, at the end of the line. A high load alone is no reason."""
    limit = f"its limit of {timeout} s ran out"
    what = limit if row["result"] == "TIMEOUT" else "memory pressure was critical while it ran"
    recs = g.records()
    if row["result"] == "PASS" or not (row["result"] == "TIMEOUT" or row.get("pressure")):
        return False
    key = {k: row.get(k) for k in ("side", "codeSha", "inputHash")}
    name = row["suite"]
    if row.get("unsteady") or repeats(
        recs, g.mid, (name, *key.values()), resumed(recs)
    ):
        return False
    g.kit.change.add(
        {"t": "attempt", "kind": "flaky", "repeat": True, "M": g.mid, "name": name, **key,
         "what": what, "tail": str(row.get("tail", ""))[-2000:],
         "n": flaky_count(recs, g.mid, name, resumed(recs)) + 1}
    )  # fmt: skip
    return True


def check_one(
    g: Gate, name: str, cmd: str, target: str, timeout: int = TEST_TIMEOUT
) -> tuple[str, str, list[str]]:
    """Run (or read) one command on both sides as needed: (verdict, note, tail lines), the verdict
    one of ok|pre|fail|pending|inconclusive|env|died. For env the note names the side. A failure
    the machine may have caused is repeated once before anything is compared (`repeat_once`)."""
    if g.code(g.top) is None:  # no job could ever start: polling it would never end
        return "fail", f"the candidate checkout {g.top} has no readable HEAD", []
    cand = checkpoint(g, name, cmd, "candidate", g.top, timeout=timeout)
    if cand is None:
        return "pending", "", []
    if cand.get("env"):
        return "died" if cand.get("died") else "env", "candidate", cand["tail"].splitlines()
    again = f"repeated: {cand['repeated']}" if cand.get("repeated") else ""
    if cand["result"] == "PASS":
        return "ok", again, []
    if repeat_once(g, cand, timeout):
        return "pending", "repeated", []
    # beside the result, never in the reason: it differs each time and excuses nothing
    noted = [f"(the Mac had {cand['load']} while this ran)"] if cand.get("load") else []
    tail = [*noted, *cand["tail"].splitlines()]

    def said(note: str) -> str:
        return "; ".join(x for x in (note, again) if x)

    if cand.get("unsteady"):
        return "fail", "green only when repeated, twice in this run", tail
    if cand["result"] == "TIMEOUT":
        return "fail", said(f"its limit of {timeout} s ran out twice"), tail
    if new := new_check.why(g.top, cmd, target):
        return "fail", said(f"new, no comparison: the base lacks {new}"), tail
    bw, why = ensure_baseline(g, target)
    if why:
        return "fail", why, tail
    if g.code(bw) is None:
        return "fail", f"the baseline worktree {bw} has no readable HEAD", tail
    base = checkpoint(g, name, cmd, "base", bw, timeout=timeout)
    if base is None:
        return "pending", "", []
    if base.get("env"):
        return "died" if base.get("died") else "env", "base", base["tail"].splitlines()
    if repeat_once(g, base, timeout):
        return "pending", "repeated", []
    if base["result"] == "TIMEOUT":
        return "fail", said("no comparison: the base ran out of its limit twice"), tail
    # also when the candidate says the same: a check neither side knows has passed nowhere
    if base["result"] == "FAIL" and not base["ids"] and new_check.UNKNOWN.search(base["tail"]):
        return "fail", said("new, no comparison: the base does not know this check"), tail
    verdict, note = judge(cand, base)
    if verdict == "inconclusive" and cand.get("repeated"):
        verdict = "fail"  # it had its second run
    return verdict, said(note), tail


# ---- the gate ----

STATES = {"ok": "passed", "pre": "fails as on the base", "pending": "not finished"}


@dataclass
class GateResult:
    code: int = 0  # 0 passed, 1 failed, 3 pending (the 1.x exit codes)
    failed: list[str] = field(default_factory=list)  # integrity | ruletest | tests | target
    pending: bool = False
    environment: bool = False  # a suite failed for the environment twice: not a builder's to fix
    lines: list[str] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    # what each suite came to, in words: passed | repeated | as on the base | failed | not run ...
    checks: dict[str, str] = field(default_factory=dict)

    def fail(self, part: str, text: str) -> None:
        if part not in self.failed:
            self.failed.append(part)
        self.lines.append(f"GATE {part} FAIL {text}")


def integrity(g: Gate, st: dict[str, Any], checked: list[str]) -> tuple[bool, list[str]]:
    """Test integrity of the milestone's merged tasks (the native `integrity.check` over the
    milestone's scope: its tasks' files and the ledger's grants)."""
    scope = milestone_scope(g.plan, g.ms, g.records(), str(st["target"]), revision(g), g.slug)
    # the same checkout tree against the same target and scope gives the same answer: a pass is
    # kept (a visit after a fix that changed nothing, and the receipt's own pass, cost nothing)
    key = ledger.digest(_out(g.top, "rev-parse", "HEAD^{tree}"), st["target"], repr(scope))
    mark = g.state_dir / "integrity-ok" / key[:20]
    if mark.exists():
        return True, []
    res = check(g.top, str(st["target"]), scope)
    if res.ok:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text("1")
    return res.ok, [ln for v in res.violations for ln in f"INTEGRITY FAIL {v.why}".splitlines()]


def rule_test_ok(g: Gate, st: dict[str, Any]) -> tuple[bool, str]:
    rt = next((t["id"] for t in g.ms.get("tasks", []) if t.get("ruleTest") is True), None)
    if rt is None:
        return True, ""
    out = task_outcome(g.records(), g.mid, rt)
    merged = any(s in merged_names(g) for s in merge_subjects(task_name(g, rt)))
    if out in ("accepted", "nochange") or (
        out is None and (st["tasks"].get(rt, {}).get("empty") or merged)
    ):
        return True, ""
    return (
        False,
        f"the rule test {rt} is not merged: the guarded readers are not covered without it",
    )


def retry_setup(g: Gate, name: str, side: str, code: str | None, target: str) -> bool:
    """One setup retry per suite and candidate: True when it was spent just now."""
    mark = g.jobs_dir / f"{name}.setup-{(code or 'head')[:12]}-{side}"
    if mark.exists():
        return False
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text("1")
    wt = g.top if side == "candidate" else ensure_baseline(g, target)[0]
    run_setup(g, wt)
    return True


def suites_of(g: Gate) -> list[dict[str, Any]]:
    """The plan's suites that run here: one with `milestones` at the end of those only, every one
    at the release. There the repo's whole e2e suite runs too, unless a suite already runs it; a
    failure there is a failing suite like any other (a fix round, not a note)."""
    suites = [
        s for s in suites_in(g.plan)
        if g.release or g.ships or "milestones" not in s or g.mid in s["milestones"]
    ]  # fmt: skip
    cmd = repo_commands.e2e_command(g.top) if g.release else None
    if cmd and not any(repo_commands.runs_e2e(f"{s['name']} {s['cmd']}") for s in suites):
        suites.append({"name": "e2e", "cmd": cmd})
    return suites


def evaluate(g: Gate) -> GateResult:
    """Integrity, the rule test and every suite of the plan, candidate against base. Never waits:
    a suite still running is `pending`, and a poll costs nothing (checkpoints)."""
    res = GateResult()
    st = state(g)
    target = repin_to_cut(g, st)
    if not target_ok(g, target):
        res.fail(
            "target",
            "no valid target SHA recorded (it must be on the integration tip and under HEAD)",
        )
        res.code = 1
        return res
    checked = checked_commits(g, target)
    planned = [t["id"] for t in g.ms.get("tasks", [])]
    recs = g.records()
    nothing = bool(planned) and all(
        st["tasks"].get(t, {}).get("empty") or task_outcome(recs, g.mid, t) == "nochange"
        for t in planned
    )  # fmt: skip
    # a release candidate on the integration tip has no merge above the target: its milestones
    # were each checked when they merged there. Its receipt step names no `release`: the ledger's
    # merge says the same
    if not checked and not nothing and not (g.release or merged(recs, g.mid)):
        res.fail("integrity", "no task has passed `finish` yet: git shows no factory-merge commit")
    elif checked:
        ok, shown = integrity(g, st, checked)
        if not ok:
            res.fail("integrity", "see the lines below")
            res.lines += shown
    ok, why = rule_test_ok(g, st)
    if not ok:
        res.fail("ruletest", why)
    code, died = g.code(g.top), False
    suites = suites_of(g)
    res.checks = {str(s["name"]): "not run" for s in suites}
    # what failed last runs first, and the others start only when it is good on this very code
    first = [s for s in suites if failed_before(recs, g.mid, str(s["name"]))]
    # a suite that starts now would still run while a builder repairs what already failed
    for suite in (
        [] if g.docs_only or res.failed else [*first, *(s for s in suites if s not in first)]
    ):
        name, cmd = str(suite["name"]), str(suite["cmd"])
        held = first and suite not in first and (res.pending or res.failed)
        if held and not under_way(g, name, cmd, suite_timeout(suite)):
            res.lines.append(f"GATE tests NOT RUN {name}: what failed before comes first")
            continue
        verdict, note, tail = check_one(g, name, cmd, target, suite_timeout(suite))
        noted = f" ({note})" if note else ""
        res.checks[name] = STATES.get(verdict, "failed") + (noted if verdict == "ok" else "")
        if verdict == "env" and retry_setup(g, name, note, code, target):
            verdict = "pending"  # the plan's setup ran again: both sides run fresh
        if verdict == "pending":
            res.pending = True
            res.lines.append(f"GATE tests PENDING {name}")
        elif verdict == "pre":
            res.lines.append(f"GATE tests PRE-EXISTING {name}")
        elif verdict == "ok":
            res.lines.append(f"GATE tests OK {name}{noted}")
        elif verdict == "env":
            res.environment = True
            res.fail("tests", f"{name}: the {note} checkout lacks what the plan's setup installs")
            res.lines += tail
        elif verdict == "died":  # `checks.ENV_SIGNATURES` parks on these words
            died = True
            res.fail("tests", f"{name}: {tail[0]}")
        elif verdict == "inconclusive":
            now = g.records()
            n = flaky_count(now, g.mid, name, resumed(now), side="both") + 1
            if n > FLAKY_RERUNS:
                res.fail("tests", f"{name}: {note}")
                res.items.append({"kind": "suite", "reason": f"{name}: {note}"})
            else:  # one fresh run of both sides: the new nonce makes every checkpoint miss
                g.kit.change.add(
                    {
                        "t": "attempt",
                        "kind": "flaky",
                        "M": g.mid,
                        "name": name,
                        "what": note,
                        "n": n,
                    }
                )
                res.pending, res.checks[name] = True, STATES["pending"]
                res.lines.append(f"GATE tests PENDING {name} (rerun: {note})")
        else:
            res.fail("tests", f"{name}" + (f" ({note})" if note else ""))
            res.lines += tail
    if died:  # nothing another suite still shows changes that
        res.pending = False
    if res.failed:
        res.code = 1
    elif res.pending:
        res.code = 3
    if not res.pending and not g.live:
        drop_baseline(g)
    return res


def record_gate(g: Gate, checks: dict[str, str] | None = None) -> dict[str, Any]:
    """The receipt `integrate` and `release-merge` require, for the base the candidate was
    compared against. `checks`: what each suite came to, for the pull request."""
    st = state(g)
    base = cut_ref(str(g.plan.get("base") or "main"))
    return g.kit.change.add(
        {"t": "gate", "M": g.mid, "codeSha": g.code(g.top), "target": st.get("target"),
         "baseOid": _out(g.top, "rev-parse", "--verify", "--quiet", base) or None,
         **({"checks": checks} if checks else {})}
    )  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
