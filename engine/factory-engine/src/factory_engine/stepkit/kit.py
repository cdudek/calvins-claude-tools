"""What a step module is given: the 1.x port, the checkout, a shell, a clock."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from factory_engine.legacy import Legacy, LegacyPort

if TYPE_CHECKING:
    from factory_engine.tasks import TasksPort


class Shell(Protocol):
    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]: ...


class RealShell:
    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        try:
            p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.SubprocessError) as e:
            return 127, str(e)
        return p.returncode, p.stdout + p.stderr


@dataclass
class Kit:
    legacy: LegacyPort
    cwd: Path
    shell: Shell = field(default_factory=RealShell)
    now: Callable[[], float] = time.time
    fake_tasks: TasksPort | None = None  # the step tests' scripted task commands

    def tasks(self, doc: dict[str, Any]) -> TasksPort:
        """The task commands of the step's milestone, run in this checkout."""
        from factory_engine.tasks import Tasks  # plancheck imports this module

        if self.fake_tasks is not None:
            return self.fake_tasks
        ins = dict(doc.get("inputs") or {})
        m = dict(ins.get("milestone") or {})
        plan = {"legacy": ins.get("legacy") or {}, "milestones": ins.get("milestones") or [m]}
        return Tasks.for_run(self.cwd, plan, str(m.get("id") or ""), m)

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> Kit:
        cwd = Path.cwd()
        top = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True, text=True
        ).stdout.strip()
        legacy = doc.get("inputs", {}).get("legacy")
        port = Legacy.from_inputs(legacy, Path(top or cwd)) if legacy else None
        return cls(legacy=port, cwd=cwd)  # type: ignore[arg-type]


def inputs(doc: dict[str, Any]) -> dict[str, Any]:
    return dict(doc.get("inputs") or {})


def milestone_of(doc: dict[str, Any]) -> dict[str, Any]:
    return dict(inputs(doc).get("milestone") or {})


def result(outcome: str | None = None, **fields: Any) -> dict[str, Any]:
    """A script step's answer: `output` is the step's typed result, the rest is control."""
    out: dict[str, Any] = {k: v for k, v in fields.items() if v is not None}
    if outcome is not None:
        out["outcome"] = outcome
    return out


EVIDENCE = "changes/*/evidence/"


def write_evidence(cwd: Path, path: str, text: str) -> Path:
    """Write a report where 1.x reads it (changes/<slug>/evidence/...) and keep it out of git:
    the repo's shared info/exclude lists the folder once, so a gate that refuses a dirty tree
    (ci-local) never sees the run's own reports in the candidate checkout."""
    common = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip
    if common:
        exclude = Path(common) / "info" / "exclude"
        have = exclude.read_text() if exclude.is_file() else ""
        missing = [x for x in (EVIDENCE, ".factory/__pycache__/") if x not in have.splitlines()]
        if missing:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            sep = "" if not have or have.endswith("\n") else "\n"
            exclude.write_text(have + sep + "".join(f"{x}\n" for x in missing))
    target = cwd / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    return target
