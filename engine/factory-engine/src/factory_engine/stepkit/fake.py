"""Fakes for the step unit tests: a scripted change port, a shell and task commands."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from factory_engine import integrity, ledger
from factory_engine.tasks import Out


def known(rec: dict[str, Any]) -> dict[str, Any]:
    """The real ledger refuses a record type it does not know; so does a fake one."""
    if rec.get("t") not in ledger.TYPES:
        raise ValueError(f"unknown ledger record type {rec.get('t')!r}")
    return rec


class FakeChange:
    """A scripted `ChangePort`: the ledger records, the code SHA and the holdout digest."""

    def __init__(
        self,
        recs: list[dict[str, Any]] | None = None,
        code: str = "c0de",
        holdout: str | None = None,
        scenarios: list[str] | None = None,
        tests: list[Path] | None = None,
    ) -> None:
        self.recs = recs if recs is not None else []
        self.code = code
        self.holdout = holdout
        self.scenarios = scenarios or []
        self.hidden: list[dict[str, Any]] = []
        self.tests = tests or []
        self.past: set[str] = set()  # tests that got past their setup on the base commit
        self.withheld: set[str] = set()  # hidden checks the owner shipped without
        self.secret: list[str] = []  # what the hidden files say
        self.spec = ""

    def hidden_tests(self) -> list[Path]:
        return self.tests

    def holdout_ids(self) -> list[str]:
        return self.scenarios

    def add_hidden(self, rec: dict[str, Any]) -> None:
        self.hidden.append(rec)

    def hidden_results(self) -> list[dict[str, Any]]:
        return self.hidden

    def setup_passed(self) -> set[str]:
        return self.past

    def withheld_checks(self) -> set[str]:
        return self.withheld

    def hidden_text(self) -> list[str]:
        return self.secret

    def spec_text(self) -> str:
        return self.spec

    def records(self) -> list[dict[str, Any]]:
        return self.recs

    def add(self, rec: dict[str, Any]) -> dict[str, Any]:
        self.recs.append(known(rec))
        return rec

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return self.code

    def tree(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return self.code_sha(rev, cwd)

    def holdout_digest(self) -> str | None:
        return self.holdout

    def req_hash(self, req: str, covering: list[str]) -> str:
        return hashlib.sha1(f"{req}:{sorted(covering)}".encode()).hexdigest()


class FakeShell:
    """`replies` maps the first two argv words (`git rev-parse`) to (code, output)."""

    def __init__(self, replies: dict[str, tuple[int, str]] | None = None) -> None:
        self.replies = replies or {}
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append(argv)
        key = " ".join(argv[:2])
        if key not in self.replies and (len(argv) == 5 and argv[:3] == ["git", "diff", "--quiet"]):
            return 1, ""  # a candidate differs from its base unless a test says otherwise
        return self.replies.get(key, (0, ""))


class FakeTasks:
    """A scripted `TasksPort`: `replies` maps a command to one `Out`, a list consumed in order
    (the last repeats) or a function of the call's arguments. A command with no reply succeeds
    (`start` answers a worktree under `root`). `calls` records (command, args)."""

    def __init__(
        self,
        replies: dict[str, Any] | None = None,
        recs: list[dict[str, Any]] | None = None,
        root: Path | None = None,
    ) -> None:
        self.replies = replies or {}
        self.recs = recs if recs is not None else []
        self.root = root or Path("/wt")
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.grants: list[tuple[str, list[str], str, str | None]] = []
        self.round = 1
        self.said: list[Any] = []  # the builder result each finish was given
        self.moved = False  # the recorded target is stale
        self.integrity = integrity.Result()  # what the gate's integrity says now
        self.asked: list[tuple[str, str]] = []  # (checkout, milestone) each time one was made

    def _reply(self, cmd: str, *args: Any) -> Out:
        self.calls.append((cmd, args))
        reply = self.replies.get(cmd)
        if callable(reply):
            return reply(*args)  # type: ignore[no-any-return]
        if isinstance(reply, list):
            reply = reply.pop(0) if len(reply) > 1 else reply[0]
        if reply is not None:
            return reply  # type: ignore[no-any-return]
        if cmd == "start":
            return Out(True, f"{args[0]}", "started", self.root / f"wt-{args[0]}")
        if cmd == "finish":
            return Out(True, f"{args[0]} INTEGRITY OK", "accepted")
        if cmd == "finish_session":
            return Out(True, "session INTEGRITY OK", "accepted")
        if cmd == "attempt":
            return Out(True, f"{args[0]} failure 1", n=1)
        return Out(True, cmd)

    def records(self) -> list[dict[str, Any]]:
        return self.recs

    def add(self, rec: dict[str, Any]) -> dict[str, Any]:
        self.recs.append(known(rec))
        return rec

    def target(self, resume: bool = False) -> Out:
        return self._reply("target", resume)

    def runnable(self) -> list[str]:
        out = self._reply("runnable")
        return [t for t in out.text.split() if t]

    def start(self, task: str) -> Out:
        return self._reply("start", task)

    def finish(self, task: str, said: Any = None) -> Out:
        self.said.append(said)
        return self._reply("finish", task)

    def settle_merged(self) -> None:
        pass

    def session_tasks(self) -> list[str]:
        return [t for t in self._reply("session_tasks").text.split() if t]

    def finish_session(self, order: list[str], said: Any = None) -> Out:
        self.said.append(said)
        return self._reply("finish_session", order)

    def attempt(
        self, kind: str, what: str = "", task: str | None = None, by: list[Any] | None = None,
        since: int = 0,
    ) -> Out:  # fmt: skip
        return self._reply("attempt", kind, what, task)

    def set_milestone(self, milestone: dict[str, Any]) -> None:
        self.calls.append(("set_milestone", (milestone,)))

    def drop(self, task: str) -> Out:
        return self._reply("drop", task)

    def grant(
        self, kind: str, files: list[str], why: str, task: str | None = None, block: str = ""
    ) -> None:
        self.grants.append((kind, files, why, task))

    def target_moved(self) -> bool:
        return self.moved

    def integrity_now(self) -> integrity.Result:
        return self.integrity

    def next_round(self) -> int:
        return self.round

    def cmds(self) -> list[str]:
        return [c[0] for c in self.calls]
