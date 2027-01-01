"""What a step module is given: the change port, the checkout, a shell, a clock."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from factory_engine.change import Change, ChangePort
from factory_engine.ledger import digest
from factory_engine.node_pin import missing, node_env

if TYPE_CHECKING:
    from factory_engine.tasks import TasksPort


# Setup and the project's checks run through here; a cheap gate can take many minutes.
TIMEOUT = 3600


class Shell(Protocol):
    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]: ...


class RealShell:
    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        """Runs `argv` in a session of its own and kills the whole group when it ends (or times
        out), so the browsers and servers a check left behind do not pile up. Output goes to
        files, not pipes: a leftover that holds a pipe open cannot keep this call waiting."""
        env = node_env(os.environ, cwd) if cwd else None
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            try:
                p = subprocess.Popen(
                    argv, cwd=cwd, env=env, stdout=out, stderr=err, start_new_session=True
                )
            except OSError as e:
                return 127, str(e)
            try:
                code = p.wait(timeout=TIMEOUT)
            except subprocess.TimeoutExpired as e:
                return 127, str(e)
            finally:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:  # the group is already gone
                    pass
                p.wait()
            out.seek(0), err.seek(0)
            text = out.read().decode(errors="replace") + err.read().decode(errors="replace")
        # only a failed shell command gets the note: callers parse git and gh output
        if code and env and argv[0] in ("bash", "sh") and (note := missing(env, cwd)):
            text = f"{text.rstrip()}\n{note}"
        return code, text


def cut_off(argv: list[str], code: int, text: str) -> bool:
    """`RealShell` ended the command at its limit: no result of what it checks."""
    return code == 127 and text == str(subprocess.TimeoutExpired(argv, TIMEOUT))


def json_head(text: str) -> Any:
    """The JSON value at the start of a command's output. The shell appends stderr after stdout
    and `gh pr view` adds a hint there, so `json.loads(out)` fails on a good answer."""
    return json.JSONDecoder().raw_decode(text.lstrip())[0]


@dataclass
class Kit:
    change: ChangePort
    cwd: Path
    shell: Shell = field(default_factory=RealShell)
    now: Callable[[], float] = time.time
    fake_tasks: TasksPort | None = None  # the step tests' scripted task commands
    driver: str = ""  # the process that drives the run (a digest, never its token)

    def tasks(self, doc: dict[str, Any]) -> TasksPort:
        """The task commands of the step's milestone, run in this checkout."""
        from factory_engine.tasks import Tasks  # plancheck imports this module

        if self.fake_tasks is not None:
            return self.fake_tasks
        ins = dict(doc.get("inputs") or {})
        m = dict(ins.get("milestone") or {})
        plan = {"change": ins.get("change") or {}, "milestones": ins.get("milestones") or [m]}
        return Tasks.for_run(self.cwd, plan, str(m.get("id") or ""), m)

    def outward(self, what: str, *of: str, do: Callable[[], tuple[int, str]]) -> tuple[int, str]:
        """One change outside this machine (a push, a pull request) as one operation: its start is
        in the ledger before it, its end with the result after it. The id is the same after a
        stop. `do` must be safe to repeat, or its caller looks on GitHub first: a start without an
        end says only that it may be there. Only the process that drives the run writes the end.
        A kit without a change (`factory end`) has no ledger: the command just runs."""
        if self.change is None:
            return do()
        row = {"t": "out", "op": digest(what, *of), "what": what, "of": list(of),
               "driver": self.driver}  # fmt: skip
        self.change.add({**row, "state": "begun"})
        rc, said = do()
        # never the output itself: a hook may print a credential, and every builder reads this
        made = re.search(r"/pull/(\d+)", said)
        pr = {"pr": made.group(1)} if made else {}
        self.change.add({**row, "state": "ended", "rc": rc, **pr})
        return rc, said

    @classmethod
    def from_doc(cls, doc: dict[str, Any]) -> Kit:
        cwd = Path.cwd()
        top = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True, text=True
        ).stdout.strip()
        change = doc.get("inputs", {}).get("change")
        port = Change.from_inputs(change, Path(top or cwd)) if change else None
        return cls(change=port, cwd=cwd, driver=str(doc.get("driver") or ""))  # type: ignore[arg-type]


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
