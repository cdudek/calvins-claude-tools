"""A transient gh error is retried twice (2 s, 5 s); any other error refuses at once."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit

GRAPHQL = "GraphQL: Something went wrong while executing your query on 2026-12-14T05:12:03Z.\n"


class Scripted:
    def __init__(self, *replies: tuple[int, str]) -> None:
        self.replies = list(replies)
        self.calls: list[list[str]] = []

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        self.calls.append(argv)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


def run(shell: Scripted, monkeypatch: pytest.MonkeyPatch) -> tuple[tuple[int, str], list[float]]:
    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    kit = Kit(change=FakeChange(), cwd=Path("."), shell=shell)
    return publish.gh_run(kit, ["gh", "pr", "edit", "1"]), waits


def test_a_transient_error_is_retried_with_backoff_until_it_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Scripted((1, GRAPHQL), (1, "HTTP 502: Bad Gateway"), (0, "ok"))
    assert run(shell, monkeypatch) == ((0, "ok"), [2, 5])
    assert len(shell.calls) == 3


def test_a_transient_error_that_lasts_is_returned_after_two_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = Scripted((1, GRAPHQL))
    (rc, out), waits = run(shell, monkeypatch)
    assert rc == 1 and out == GRAPHQL and waits == [2, 5] and len(shell.calls) == 3


@pytest.mark.parametrize("said", ["HTTP 404: Not Found", "a pull request already exists"])
def test_any_other_error_refuses_at_once(monkeypatch: pytest.MonkeyPatch, said: str) -> None:
    shell = Scripted((1, said))
    assert run(shell, monkeypatch) == ((1, said), [])
    assert len(shell.calls) == 1


def test_a_timeout_and_a_reset_are_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    for said in ("timed out after 300 seconds", "read: connection reset by peer"):
        shell = Scripted((127, said), (0, "ok"))
        assert run(shell, monkeypatch) == ((0, "ok"), [2])
