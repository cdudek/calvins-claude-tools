"""`factory adopt`: an in-flight run (plan block and ledger as an earlier run left them) goes onto
the engine. The ledger is written with the engine's own ledger module, which is byte-compatible."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory_engine import adopt, ledger
from factory_engine.cli import main
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests import test_go
from tests.test_go import SLUG, git

repo = test_go.repo  # the fixtures of the GO tests: a repo with an approved plan
defs = test_go.defs


@pytest.fixture
def inflight(repo: Path) -> tuple[Path, str]:
    """M1 built and merged, M2 untouched, one security item still open."""
    for rec in (
        {"t": "accepted", "M": "M1", "T": "T1"},
        {"t": "merged", "kind": "milestone", "M": "M1", "sha": "abc"},
        {"t": "open", "id": "security-1", "kind": "security", "M": "M2", "what": "no csrf token"},
        {"t": "open", "id": "stop-1", "kind": "stop", "what": "old"},
        {"t": "resolve", "id": "stop-1", "evidence": "answered"},
    ):
        ledger.add(repo, SLUG, rec)
    return repo, git(repo, "rev-parse", "HEAD")


def test_adopt_keeps_the_ledger_closes_done_milestones_and_records_open_items(
    inflight: tuple[Path, str],
    defs,
) -> None:  # type: ignore[no-untyped-def]
    repo, sha = inflight
    before = ledger.read(repo, SLUG)
    t = FakeTracker()
    lines: list[str] = []
    assert adopt.adopt(repo, SLUG, sha, tracker=t, defs=defs, out=lines.append) == 0
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.status == "ready"
    assert rec.plan["change"] == {
        "planPath": f"changes/{SLUG}/plan.md",
        "approved": sha,
        "slug": SLUG,
    }
    assert ledger.read(repo, SLUG) == before  # the ledger is untouched
    assert t.children("1") == ["2", "3"]
    assert t.get("2").closed and not t.get("3").closed  # M1 merged, M2 not
    assert t.get("1").state == "ready"
    assert [i["reason"] for i in rec.items] == [
        "open item security-1 of the 1.x run (M2): no csrf token"
    ]
    assert lines[-1] == "factory run 1"


def test_adopt_dry_run_writes_nothing_and_says_what_it_would_do(
    inflight: tuple[Path, str],
    defs,
    capsys,
) -> None:  # type: ignore[no-untyped-def]
    repo, sha = inflight
    lines: list[str] = []
    refs = git(repo, "for-each-ref", "refs/factory")
    assert (
        adopt.adopt(repo, SLUG, sha, tracker=None, defs=defs, dry_run=True, out=lines.append) == 0
    )
    assert git(repo, "for-each-ref", "refs/factory") == refs
    assert GitRefStore(repo, SLUG).load() is None
    text = "\n".join(lines)
    assert "M1: done: 1 of 1 tasks settled; merged" in text
    assert "M2: open: 0 of 1 tasks settled; unbuilt: T2 (the rules step covers them)" in text
    assert "close 1 done milestone issue(s) (M1) and record 1 open item(s)" in text


def test_adopt_refuses_a_run_without_a_ledger_or_already_adopted(
    repo: Path,
    defs,
    capsys,
) -> None:  # type: ignore[no-untyped-def]
    sha = git(repo, "rev-parse", "HEAD")
    assert adopt.adopt(repo, SLUG, sha, tracker=FakeTracker(), defs=defs) == 1
    assert "no ledger" in capsys.readouterr().err
    ledger.add(repo, SLUG, {"t": "accepted", "M": "M1", "T": "T1"})
    assert adopt.adopt(repo, SLUG, sha, tracker=FakeTracker(), defs=defs, out=lambda _: None) == 0
    assert adopt.adopt(repo, SLUG, sha, tracker=FakeTracker(), defs=defs) == 1
    assert "already has a run record" in capsys.readouterr().err


def test_the_adopt_command_is_wired(inflight: tuple[Path, str], capsys) -> None:  # type: ignore[no-untyped-def]
    repo, sha = inflight
    assert main(["adopt", SLUG, "--approved", sha, "--repo", str(repo), "--dry-run"]) == 0
    assert f"ADOPT {SLUG} (dry run)" in capsys.readouterr().out
