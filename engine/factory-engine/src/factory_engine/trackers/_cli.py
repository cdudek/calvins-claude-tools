"""Shared subprocess plumbing for the CLI adapters (gh, bd, beans)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .port import TrackerError


@dataclass(frozen=True)
class RunResult:
    code: int
    stdout: str
    stderr: str


# (argv, stdin text or None) -> result. Tests pass a fake; production uses SubprocessRunner.
Runner = Callable[[Sequence[str], str | None], RunResult]


class SubprocessRunner:
    def __init__(self, cwd: str | None = None, timeout: float = 120.0) -> None:
        self._cwd = cwd
        self._timeout = timeout

    def __call__(self, argv: Sequence[str], stdin: str | None = None) -> RunResult:
        try:
            done = subprocess.run(
                list(argv),
                input=stdin,
                capture_output=True,
                text=True,
                cwd=self._cwd,
                timeout=self._timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise TrackerError(f"{argv[0]} is not installed or not on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise TrackerError(f"{argv[0]} timed out after {self._timeout:.0f}s") from exc
        return RunResult(done.returncode, done.stdout, done.stderr)


def fail(tool: str, argv: Sequence[str], result: RunResult) -> TrackerError:
    """An error naming the command (no stdin, so no bodies) and the CLI's own message."""
    said = (result.stderr.strip() or result.stdout.strip()).split("\nUsage:")[0][:400]
    return TrackerError(f"{tool} {' '.join(argv[:2])} failed (exit {result.code}): {said}")
