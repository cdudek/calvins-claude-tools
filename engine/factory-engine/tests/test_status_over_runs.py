"""A run whose issue was closed, or whose release merged, leaves `status` and `questions`."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory_engine import close, repos
from factory_engine.cli_owner import _question_rows, cmd_status
from factory_engine.store import GitRefStore

from .test_close import SLUG, Gh, World

OPEN_PR = {"state": "OPEN", "merged": False}


def stuck(tmp_path: Path, status: str = "blocked") -> World:
    """A stopped run with a parked milestone and an open question."""
    w = World(tmp_path, child_status="park")

    def stop(r):  # type: ignore[no-untyped-def]
        r.status, r.current = status, "preflight"
        r.questions.append({"id": "item-1", "status": "open", "text": "Accept?", "reason": "",
                            "digest": "d", "step": "preflight", "options": [], "at": 1.0})  # fmt: skip

    GitRefStore(tmp_path, SLUG).update(stop)
    return w


def shown(w: World, capsys: pytest.CaptureFixture[str], ident: str | None = None) -> str:
    capsys.readouterr()
    cmd_status(w.repo, ident, False)
    return capsys.readouterr().out


def test_closed_run_issue_hides_the_run_until_it_is_reopened(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = stuck(tmp_path)
    w.t.close(w.run, "Replaced before the start by change x")
    assert close.sweep(tmp_path, w.t, Gh(**OPEN_PR), dry_run=True)[0].endswith("no longer shown")
    assert shown(w, capsys) and _question_rows(tmp_path)  # a dry run writes nothing
    close.sweep(tmp_path, w.t, Gh(**OPEN_PR))
    assert shown(w, capsys) == "" and _question_rows(tmp_path) == []
    assert "park" in shown(w, capsys, SLUG)  # asked for by name, it is still there
    w.t.reopen(w.run)
    close.sweep(tmp_path, w.t, Gh(**OPEN_PR))
    assert "preflight" in shown(w, capsys)


def test_merged_release_hides_the_run_and_its_leftover_questions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = stuck(tmp_path, status="done")
    close.sweep(tmp_path, w.t, Gh())
    assert shown(w, capsys) == "" and _question_rows(tmp_path) == []


@pytest.mark.parametrize("status", ["blocked", "done"])
def test_open_run_and_unmerged_release_stay_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], status: str
) -> None:
    w = stuck(tmp_path, status)
    close.sweep(tmp_path, w.t, Gh(**OPEN_PR))
    assert shown(w, capsys) and [q["id"] for q in _question_rows(tmp_path)] == ["item-1"]


def test_a_run_a_live_process_drives_stays_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    w = stuck(tmp_path, status="running")
    GitRefStore(tmp_path, SLUG).update(lambda r: r.lease.update(repos.lease()))
    w.t.close(w.run)  # beads closes an epic by itself when its last child closes
    close.sweep(tmp_path, w.t, Gh(**OPEN_PR))
    assert shown(w, capsys)
