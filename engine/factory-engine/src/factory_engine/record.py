"""The run record: the control state of one run (D5). Nothing here is a log; see events.py."""

from __future__ import annotations

import json
import subprocess
import tomllib
from dataclasses import asdict, dataclass, field, fields
from functools import cache
from importlib import metadata
from pathlib import Path
from typing import Any

RUNNING = "running"
READY = "ready"  # set up by GO, not started: `factory run <issue>` starts it


UNDETAILED = (
    "without tasks"  # in the reason of a run parked on milestones the plan has not detailed
)


def undetailed_ids(milestones: list[dict[str, Any]]) -> list[str]:
    """The milestones with no tasks yet. The plan check allows them only as the plan's tail."""
    return [str(m["id"]) for m in milestones if not m.get("tasks")]


def undetailed_reason(ids: list[str]) -> str:
    return (
        f"{', '.join(ids)} {UNDETAILED}: the detailed milestones are done, "
        "so the rest needs a plan revision"
    )


def _installed_commit() -> str:
    """The commit a git install recorded (PEP 610 `direct_url.json`), for an engine that runs from
    an installed copy with no checkout above it; empty when the install says nothing."""
    try:
        text = metadata.distribution("factory-engine").read_text("direct_url.json") or ""
        return str(json.loads(text)["vcs_info"]["commit_id"])[:12]
    except (metadata.PackageNotFoundError, KeyError, TypeError, ValueError):
        return ""


@cache
def engine_revision() -> str:
    """The engine that wrote a record: its package version, plus the git SHA of the engine source
    when it runs from a checkout (`2.0.0+1a2b3c4d5e6f`), so a run's result is traceable to code."""
    try:
        version = metadata.version("factory-engine")
    except metadata.PackageNotFoundError:
        # run from source (PYTHONPATH=src, as CI does): the version is in the checkout's pyproject
        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        try:
            version = str(tomllib.loads(pyproject.read_text())["project"]["version"])
        except (OSError, KeyError, tomllib.TOMLDecodeError):
            version = "unknown"
    git = subprocess.run(
        ["git", "-C", str(Path(__file__).parent), "rev-parse", "--short=12", "HEAD"],
        capture_output=True, text=True,
    )  # fmt: skip
    sha = git.stdout.strip() if git.returncode == 0 else _installed_commit()
    return f"{version}+{sha}" if sha else version


def now_utc() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


@dataclass
class RunRecord:
    run_id: str
    flow: str
    status: str = RUNNING  # ready | running | done | blocked | park
    reason: str = ""  # why it is blocked or parked
    current: str | None = None  # the step to run next, or the one that stopped the run
    visits: dict[str, int] = field(default_factory=dict)
    rejections: dict[str, int] = field(default_factory=dict)  # countVisits: rejected steps
    outcomes: dict[str, str] = field(default_factory=dict)  # last outcome per step
    data: dict[str, dict[str, Any]] = field(default_factory=dict)  # step -> log, output, commits
    sessions: dict[str, str] = field(default_factory=dict)  # last agent session per step
    budgets: dict[str, int] = field(default_factory=dict)  # agent iterations spent per step
    recent: list[list[str]] = field(default_factory=list)  # last [step, input digest] visits
    pending: dict[str, Any] | None = None  # {step, job, deadline} of a live detached job
    progress: dict[str, int] = field(default_factory=dict)  # agent iteration reached, in flight
    inflight: str | None = None  # the step whose visit started and has not been recorded
    # group member -> {key, visit}: a verdict it reached while the group was still running, used
    # by a resume when the key (candidate, input, engine) is the same; gone once it is recorded
    finished: dict[str, dict[str, Any]] = field(default_factory=dict)
    frozen: dict[str, Any] = field(default_factory=dict)  # flow and step digests, set at GO
    items: list[dict[str, Any]] = field(default_factory=list)  # open items recorded on the way
    # step -> {step, visit, items}: what the visit that routed to it left open (a review sending
    # a fix); an exhausted fix keeps exactly these
    sent: dict[str, dict[str, Any]] = field(default_factory=dict)
    # step -> digest of the candidate it was given up on (onExhausted), since the last retry
    gave_up: dict[str, str] = field(default_factory=dict)
    # step -> {asked, log, due}: the fix rounds the owner answered for it (their question ids), what
    # the builder is told (empty once it was sent), and the check it is owed whatever maxVisits says
    rounds: dict[str, dict[str, Any]] = field(default_factory=dict)
    # step -> {engine, key, n}: visits in a row the engine was stopped in, with the same input. Only
    # a visit that ends, the owner's answer or a new engine clears it; `answers`: how many it saw
    cuts: dict[str, dict[str, Any]] = field(default_factory=dict)
    answers: int = 0
    dropped: list[dict[str, Any]] = field(default_factory=list)  # tasks dropped (A1-5)
    stall: dict[str, Any] = field(default_factory=dict)  # {sig, visits}: visits since progress
    cause: dict[str, Any] = field(default_factory=dict)  # {key, n}: one failure repeated in a row
    token_hash: str = ""  # sha256 of this process's verifier token (never the token itself)
    plan: dict[str, Any] = field(default_factory=dict)
    issue: dict[str, Any] = field(default_factory=dict)  # the tracker issue: {"id": ...}
    questions: list[dict[str, Any]] = field(default_factory=list)  # asked of the owner (D9)
    defaulted: list[str] = field(default_factory=list)  # stops the engine already took a default on
    waits: dict[str, Any] = field(default_factory=dict)  # what its stop waits for (waits.py)
    went_on: list[str] = field(default_factory=list)  # changes it was taken up again for by itself
    lease: dict[str, Any] = field(default_factory=dict)  # repos.lease() of the process running it
    started: float = 0.0  # epoch seconds at GO
    intake: float = 0.0  # epoch seconds when the owner's request was first taken (0: not known)
    off: list[str] = field(default_factory=list)  # stations switched off for this run (L2)
    retro: dict[str, Any] = field(default_factory=dict)  # written by code when the run ends
    # the id of an owner's retry that no build, refresh or fix step has put in the ledger yet
    retrying: str = ""
    # step -> how many of its `visits` only took up one the engine was stopped in
    restarts: dict[str, int] = field(default_factory=dict)
    reopened: bool = False  # the owner answered a stop with a retry; the next resume consumes it
    engine: str = field(default_factory=engine_revision)  # package version + engine source SHA

    def spent(self, step: str) -> int:
        """The visits of a step that count: one started over after a stop is still the same."""
        return max(0, self.visits.get(step, 0) - self.restarts.get(step, 0))

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, indent=1) + "\n"

    @classmethod
    def from_json(cls, text: str) -> RunRecord:
        known = {f.name for f in fields(cls)}  # a newer engine's extra keys are ignored
        data = {"engine": "", **{k: v for k, v in json.loads(text).items() if k in known}}
        return cls(**data)  # a record from before the pin has no engine
