"""Codex review of the one-test grant (2026-12-17): the five findings."""

from __future__ import annotations

from typing import Any

from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange
from tests.test_overfit_1214 import ARMED, CI, pos
from tests.test_publish import Gh, full_release_ledger, release_doc
from tests.test_stepkit import kit

GRANT = {"t": "grant", "kind": "test", "M": "M1", "files": ["tests/test_notes.py"], "why": "q"}


def ship(sh: Gh, hidden: list[dict[str, Any]]) -> Any:
    leg = FakeChange(recs=[*full_release_ledger(), GRANT], holdout="d1")
    leg.hidden = hidden
    return publish.release_pr_run(release_doc(ci=CI), kit(leg, sh))


def row(result: str, check: str = "h1") -> dict[str, Any]:
    return {"check": check, "codeSha": "c0de", "result": result}


# ---- P1: a granted test edit auto-merges only on green hidden tests ----


def test_a_test_grant_without_green_hidden_tests_vetoes_auto_merge() -> None:
    for hidden in ([], [row("PASS"), row("FAIL", "h2")], [row("PASS", "h1") | {"codeSha": "old"}]):
        sh = Gh(view=ARMED, checks=[])
        out = ship(sh, hidden)
        assert out["output"]["status"] == "handoff"
        assert pos(sh, "gh", "pr", "merge", "7", "--disable-auto") < pos(sh, "git", "push")


def test_a_test_grant_with_all_hidden_tests_green_is_not_vetoed() -> None:
    sh = Gh(view=ARMED, checks=[])
    ship(sh, [row("PASS"), row("PASS", "h2")])
    assert not any("--disable-auto" in c for c in sh.calls)
