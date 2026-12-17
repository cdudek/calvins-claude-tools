"""Codex review of the one-test grant (2026-12-17): the five findings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange
from factory_engine.tasks import SESSION
from tests.test_overfit_1214 import ARMED, CI, pos
from tests.test_publish import Gh, full_release_ledger, release_doc
from tests.test_stepkit import kit
from tests.test_tasks import SLUG, World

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


# ---- P1: the light path's one builder session can use the one-test grant ----

ISSUE = "Notes are archived.\n- Deleting a note now archives it instead of removing it.\n"
QUOTE = "Deleting a note now archives it instead of removing it."


def session_edit(tmp_path: Path) -> tuple[Any, Any]:
    from tests.test_light_path import commit

    world = World(tmp_path, issueText=ISSUE)
    assert world.t.target().ok
    started = world.t.start(SESSION)
    assert started.path
    commit(
        started.path, {"src/a.ts": "a2\n", "src/a.test.ts": "it('a', () => {})\n// archived\n"}, "x"
    )
    (started.path / ".factory-test-edit.json").write_text(
        json.dumps({"test": "src/a.test.ts", "quote": QUOTE})
    )
    return world, started


def test_the_session_finish_grants_the_one_test_edit(tmp_path: Path) -> None:
    world, _ = session_edit(tmp_path)
    fin = world.t.finish_session(["T1", "T2"])
    assert fin.ok, fin.text
    grants = [r for r in ledger.read(world.main, SLUG) if r["t"] == "grant"]
    assert [(g["kind"], g["files"]) for g in grants] == [("test", ["src/a.test.ts"])]
