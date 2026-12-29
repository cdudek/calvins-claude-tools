"""What a stopped run waits for, as data: `RunRecord.waits`.

`environment` and `merge` end by themselves, so they are no question. When what they wait for has
changed (disk space, a login, a container runtime, a merged pull request, a new engine), the
watcher takes the run up again, once for each change; the same stop after that is a question.
`measurement` (a person has to do or look at something), `permission` and `decision` are the
owner's and are asked once."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory_engine.record import RunRecord, engine_revision
from factory_engine.schema import BLOCKED, PARK
from factory_engine.stepkit.checks import environment_park, noise
from factory_engine.stepkit.receipts import PR_URL, WAITING_FOR_MERGE, WAITS_FOR_PERSON

ENVIRONMENT, MERGE = "environment", "merge"
MEASUREMENT, PERMISSION, DECISION = "measurement", "permission", "decision"
ITSELF = (ENVIRONMENT, MERGE)  # what ends without the owner deciding anything

# what a machine problem says -> the condition that ends it, where a look can tell
CONDITIONS = (
    (re.compile(r"low disk|ENOSPC|no space left", re.I), "disk"),
    (re.compile(r"agent login", re.I), "login"),
    (re.compile(r"docker", re.I), "docker"),
    (re.compile(r"podman", re.I), "podman"),
)
LOOKS = {
    "login": ["claude", "auth", "status"],
    "docker": ["docker", "info"],
    "podman": ["podman", "info"],
}

_WHERE = re.compile(r"\b(M\w+) (?:park|blocked): `?([\w-]+)")


def place(r: RunRecord) -> str:
    """Where the run stopped: its step, and the milestone and its step when that is a child's."""
    inner = _WHERE.search(r.reason)
    return " ".join([r.current or "the run", *(inner.groups() if inner else ())])


def of(r: RunRecord) -> dict[str, Any]:
    """The kind of the stop `r` is in, where it is, and what ends it; {} when it is not stopped."""
    if r.status not in (BLOCKED, PARK):
        return {}
    until: list[str] = []
    if environment_park(r.reason):
        kind = ENVIRONMENT
        until = [c for rx, c in CONDITIONS if rx.search(r.reason)][:1]
    elif r.status == PARK and WAITING_FOR_MERGE in r.reason and PR_URL.search(r.reason):
        kind, until = MERGE, list(PR_URL.findall(r.reason))
    elif WAITS_FOR_PERSON in r.reason:
        kind = MEASUREMENT
    elif any(i.get("kind") in ("owner-approval", "tier-approval", "credential")
             and not i.get("closed") for i in r.items):  # fmt: skip
        kind = PERMISSION
    else:
        kind = DECISION
    return {"kind": kind, "at": place(r), "until": until, "engine": engine_revision(),
            "why": noise(" ".join(r.reason.lower().split()))[:300]}  # fmt: skip


def _ok(argv: list[str]) -> bool:
    try:
        return subprocess.run(argv, capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def met(
    repo: Path, w: dict[str, Any], merged: Callable[[str], bool],
    works: Callable[[list[str]], bool] = _ok, free: Callable[[Path], int] | None = None,
) -> str:  # fmt: skip
    """What has changed so that the stop `w` may be over, "" when nothing has. A new engine counts
    for every stop it may retry; the caller knows which those are."""
    # read from the disk each time: a watcher outlives the installation it started with
    if w.get("engine") and w["engine"] != (now := engine_revision.__wrapped__()):
        return f"engine {now}"
    until = list(w.get("until") or [])
    if w.get("kind") == MERGE:
        return f"merged {' '.join(until)}" if until and all(map(merged, until)) else ""
    if w.get("kind") != ENVIRONMENT or not until:
        return ""
    if until[0] == "disk":
        from factory_engine import ready  # late: ready imports the steps

        return "" if ready.disk_problem(repo, free or ready._free) else "disk"
    return until[0] if works(LOOKS[until[0]]) else ""


def key(w: dict[str, Any], change: str) -> str:
    """One start for each change of a condition: this stop, and what changed."""
    return f"{w.get('at')}|{w.get('why')}|{change}"


def again(r: RunRecord) -> bool:
    """This stop came back after the engine had gone on from it by itself: now it is asked."""
    w = of(r)
    return any(k.startswith(f"{w.get('at')}|{w.get('why')}|") for k in r.went_on)
