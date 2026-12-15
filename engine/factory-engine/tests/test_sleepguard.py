"""A run holds a sleep assertion on macOS and does nothing elsewhere."""

from __future__ import annotations

import os
from typing import Any

import pytest

from factory_engine import cli, sleepguard


class Child:
    def __init__(self) -> None:
        self.stopped = False

    def terminate(self) -> None:
        self.stopped = True


def test_caffeinate_holds_this_process_awake_and_ends_with_it() -> None:
    seen: list[Any] = []

    def popen(argv: list[str], **kw: Any) -> Child:
        seen.append(argv)
        return Child()

    child = sleepguard.hold("darwin", lambda name: "/usr/bin/caffeinate", popen)
    assert child is not None
    assert seen == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]]


def test_nothing_starts_off_macos_or_without_caffeinate_or_when_it_cannot_start() -> None:
    boom = lambda *a, **k: (_ for _ in ()).throw(OSError("no"))  # noqa: E731
    assert sleepguard.hold("linux", lambda n: "/x", Child) is None
    assert sleepguard.hold("darwin", lambda n: None, Child) is None
    assert sleepguard.hold("darwin", lambda n: "/x", boom) is None


def test_only_a_run_or_plan_then_go_holds_it() -> None:
    assert sleepguard.wanted("run") and sleepguard.wanted("plan", True)
    assert not sleepguard.wanted("plan") and not sleepguard.wanted("validate")


def test_the_cli_holds_for_run_and_not_for_validate(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(sleepguard, "hold", lambda *a, **k: calls.append("hold"))
    cli.main(["validate", "nope.yaml"])
    assert calls == []
    cli.main(["run", "nope-flow", "--dry-run"])
    assert calls == ["hold"]
