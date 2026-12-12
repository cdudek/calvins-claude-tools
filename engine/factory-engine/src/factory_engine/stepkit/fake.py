"""Fakes for the step unit tests: a scripted 1.x port and a scripted shell."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from factory_engine.legacy import LegacyResult


class FakeLegacy:
    """`replies` maps a command to one result, or a list consumed in order (the last one repeats).
    A command with no reply answers `<CMD> OK`. `calls` records (cmd, args, milestone, cwd)."""

    def __init__(
        self,
        replies: dict[str, Any] | None = None,
        recs: list[dict[str, Any]] | None = None,
        code: str = "c0de",
        holdout: str | None = None,
    ) -> None:
        self.replies = replies or {}
        self.recs = recs if recs is not None else []
        self.code = code
        self.holdout = holdout
        self.calls: list[tuple[str, tuple[str, ...], str | None, Path | None]] = []

    def run(
        self, cmd: str, *args: str, milestone: str | None = None, cwd: Path | None = None
    ) -> LegacyResult:
        self.calls.append((cmd, args, milestone, cwd))
        reply = self.replies.get(cmd)
        if callable(reply):
            return reply(*args)  # type: ignore[no-any-return]
        if isinstance(reply, list):
            reply = reply.pop(0) if len(reply) > 1 else reply[0]
        return reply or LegacyResult(0, f"{cmd.upper()} OK")

    def records(self) -> list[dict[str, Any]]:
        return self.recs

    def add(self, rec: dict[str, Any]) -> dict[str, Any]:
        self.recs.append(rec)
        return rec

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return self.code

    def holdout_digest(self) -> str | None:
        return self.holdout

    def req_hash(self, req: str, covering: list[str]) -> str:
        return hashlib.sha1(f"{req}:{sorted(covering)}".encode()).hexdigest()

    def append(self, rec: dict[str, Any]) -> dict[str, Any]:
        stamped = {"n": len(self.recs) + 1, **rec}
        self.recs.append(stamped)
        return stamped

    def integrity(
        self, ms: str, target: str, checked: list[str], revision: str, grants: list[str],
        plan_path: str, repo: Path,
    ) -> LegacyResult:  # fmt: skip
        self.calls.append(("integrity", (target, *checked), ms, repo))
        return self.replies.get("integrity") or LegacyResult(0, "INTEGRITY OK")

    def cmds(self) -> list[str]:
        return [c[0] for c in self.calls]


class FakeShell:
    """`replies` maps the first two argv words (`git rev-parse`) to (code, output)."""

    def __init__(self, replies: dict[str, tuple[int, str]] | None = None) -> None:
        self.replies = replies or {}
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append(argv)
        key = " ".join(argv[:2])
        r = self.replies.get(key, (0, ""))
        return r
