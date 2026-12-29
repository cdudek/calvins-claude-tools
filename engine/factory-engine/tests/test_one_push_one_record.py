"""A push, a pull request and its merge are each one operation in the ledger (`Kit.outward`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory_engine import ledger
from factory_engine.change import Change
from factory_engine.stepkit.kit import Kit
from tests.test_one_visit_one_bill import git

SLUG = "chg"


def kit(repo: Path, driver: str) -> Kit:
    return Kit(change=Change(repo, "p", "a", SLUG), cwd=repo, driver=driver)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    return tmp_path


def test_a_stopped_push_has_a_start_and_the_same_id_when_it_is_made_again(repo: Path) -> None:
    def stop() -> tuple[int, str]:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        kit(repo, "one").outward("push", "release/x", "abc", do=stop)
    assert kit(repo, "two").outward("push", "release/x", "abc", do=lambda: (0, "ok")) == (0, "ok")
    kit(repo, "two").outward("push", "release/x", "def", do=lambda: (1, "refused"))
    rows = ledger.read(repo, SLUG)
    assert [(r["state"], r.get("rc")) for r in rows] == [
        ("begun", None), ("begun", None), ("ended", 0), ("begun", None), ("ended", 1)]  # fmt: skip
    assert len({r["op"] for r in rows[:3]}) == 1 and rows[3]["op"] != rows[0]["op"]


def test_a_process_that_lost_the_run_writes_no_end(repo: Path) -> None:
    def slept() -> tuple[int, str]:
        kit(repo, "two").outward("push", "release/x", "abc", do=lambda: (0, ""))
        return 0, ""

    with pytest.raises(ledger.Superseded):
        kit(repo, "one").outward("push", "release/x", "abc", do=slept)


def test_what_a_command_printed_never_reaches_the_ledger(repo: Path) -> None:
    said = "remote: hook used key sk-private\nhttps://github.test/o/r/pull/12"
    assert kit(repo, "one").outward("open PR", "b", do=lambda: (0, said)) == (0, said)
    rows = ledger.read(repo, SLUG)
    assert "sk-private" not in str(rows) and rows[-1]["pr"] == "12"
