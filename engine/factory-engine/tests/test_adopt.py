"""`factory adopt`: an in-flight run (plan block and ledger as an earlier run left them) goes onto
the engine. The ledger is written with the engine's own ledger module, which is byte-compatible."""

from __future__ import annotations

import json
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
    assert "M2: open: 0 of 1 tasks settled; unbuilt: T2" in text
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


def _revise_plan(repo: Path, milestones: list[dict]) -> str:  # type: ignore[type-arg]
    block = {**test_go.BLOCK, "milestones": milestones}
    (repo / "changes" / SLUG / "plan.md").write_text(
        f"# Plan\n\n```json factory\n{json.dumps(block)}\n```\n"
    )
    git(repo, "commit", "-qam", "revise the plan")
    return git(repo, "rev-parse", "HEAD")


def test_adopt_parks_at_once_when_the_detailed_milestones_are_done_and_resumes_on_a_revision(
    repo: Path,
    defs,
    capsys,
) -> None:  # type: ignore[no-untyped-def]
    for m, t in (("M1", "T1"), ("M2", "T2")):
        ledger.add(repo, SLUG, {"t": "accepted", "M": m, "T": t})
        ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": m, "sha": "abc"})
    base = test_go.BLOCK["milestones"]
    sha = _revise_plan(repo, [*base, {"id": "M3", "layer": "screens", "covers": []}])  # type: ignore[list-item]
    t = FakeTracker()
    lines: list[str] = []
    assert adopt.adopt(repo, SLUG, sha, tracker=t, defs=defs, out=lines.append, dry_run=True) == 0
    assert any("(parked)" in ln for ln in lines)
    assert adopt.adopt(repo, SLUG, sha, tracker=t, defs=defs, out=lambda _: None) == 0
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.status == "park" and "M3 without tasks" in rec.reason
    (q,) = rec.questions
    assert q["text"] == "Detail M3 before the run goes on?" and q["posted"]
    assert len(q["text"].split()) <= 15 and len(q["options"]) == 2
    assert t.get("1").state == "parked"
    assert "factory adopt" in t.comments("1")[0].body and "--approved" in t.comments("1")[0].body
    # the revision details M3: the same command with the new SHA puts the run back to ready
    task = {"id": "T3", "module": "mod-app", "covers": ["req-1"], "files": ["c.py"],
            "check": "pytest", "needs": []}  # fmt: skip
    sha2 = _revise_plan(
        repo, [*base, {"id": "M3", "layer": "screens", "covers": ["req-1"], "tasks": [task]}]
    )  # type: ignore[list-item]
    assert adopt.adopt(repo, SLUG, sha2, tracker=t, defs=defs, out=lambda _: None) == 0
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.status == "ready" and rec.plan["change"]["approved"] == sha2
    assert t.get("1").state == "ready" and len(t.children("1")) == 3


def _blocked_at_preflight(repo: Path, defs, t: FakeTracker) -> str:  # type: ignore[no-untyped-def]
    """Adopted onto 2.x, then `preflight` refused the approved commit: blocked, nothing built."""
    ledger.add(repo, SLUG, {"t": "open", "id": "security-1", "kind": "security", "what": "csrf"})
    old = git(repo, "rev-parse", "HEAD")
    assert adopt.adopt(repo, SLUG, old, tracker=t, defs=defs, out=lambda _: None) == 0

    def block(r) -> None:  # type: ignore[no-untyped-def]
        r.status, r.current, r.reason = "blocked", "preflight", "readiness failed"
        r.visits, r.outcomes, r.data = {"preflight": 1}, {"preflight": "failed"}, {"preflight": {}}

    GitRefStore(repo, SLUG).update(block)
    return old


def _child_commit(repo: Path) -> str:
    (repo / "fix.txt").write_text("the revision")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "plan revision")
    return git(repo, "rev-parse", "HEAD")


def test_readopt_a_run_blocked_at_preflight_on_a_descendant_reuses_the_issues(
    repo: Path,
    defs,
) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    _blocked_at_preflight(repo, defs, t)
    new = _child_commit(repo)
    assert adopt.adopt(repo, SLUG, new, tracker=t, defs=defs, out=lambda _: None) == 0
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.status == "ready" and rec.current is None
    assert rec.plan["change"]["approved"] == new
    assert rec.visits == {} and rec.outcomes == {} and rec.data == {} and rec.reason == ""
    assert rec.frozen["flows"] and rec.issue == {"id": "1", "children": {"M1": "2", "M2": "3"}}
    assert t.children("1") == ["2", "3"] and t.get("1").state == "ready"  # nothing created twice
    assert len(rec.items) == 1  # the open item is kept, not doubled


def test_readopt_is_refused_once_the_run_got_past_preflight(repo: Path, defs, capsys) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    _blocked_at_preflight(repo, defs, t)

    def moved_on(r) -> None:  # type: ignore[no-untyped-def]
        r.visits, r.outcomes = {"preflight": 1, "build-tasks": 1}, {"preflight": "ok"}

    GitRefStore(repo, SLUG).update(moved_on)
    assert adopt.adopt(repo, SLUG, _child_commit(repo), tracker=t, defs=defs) == 1
    assert "already has a run record" in capsys.readouterr().err


def test_readopt_is_refused_for_a_sha_that_does_not_build_on_the_approval(
    repo: Path,
    defs,
    capsys,
) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    _blocked_at_preflight(repo, defs, t)
    git(
        repo, "checkout", "-q", "--orphan", "unrelated"
    )  # same plan, but not a child of the approval
    git(repo, "commit", "-qm", "unrelated history")
    other = git(repo, "rev-parse", "HEAD")
    assert adopt.adopt(repo, SLUG, other, tracker=t, defs=defs) == 1
    assert "does not build on the approved" in capsys.readouterr().err
    assert GitRefStore(repo, SLUG).load().status == "blocked"  # type: ignore[union-attr]


def test_readopt_dry_run_writes_nothing(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    _blocked_at_preflight(repo, defs, t)
    new = _child_commit(repo)
    before = GitRefStore(repo, SLUG).load()
    refs = git(repo, "for-each-ref", "refs/factory")
    lines: list[str] = []
    assert (
        adopt.adopt(repo, SLUG, new, tracker=None, defs=defs, dry_run=True, out=lines.append) == 0
    )
    assert git(repo, "for-each-ref", "refs/factory") == refs
    assert GitRefStore(repo, SLUG).load() == before
    assert any("would replace the run record" in ln and "reuse issue 1" in ln for ln in lines)


def test_a_shipping_only_revision_reaches_a_run_that_is_past_preflight(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    _blocked_at_preflight(repo, defs, t)

    def moved_on(r) -> None:  # type: ignore[no-untyped-def]
        r.status, r.visits, r.data = "park", {"build-tasks": 2}, {"build-tasks": {"x": 1}}

    GitRefStore(repo, SLUG).update(moved_on)
    plan = repo / "changes" / SLUG / "plan.md"
    text = plan.read_text()
    assert '"change": "' in text
    plan.write_text(text.replace('"change": "', '"integration": "integration/x", "change": "', 1))
    git(repo, "commit", "-qam", "ship through an integration branch")
    new = git(repo, "rev-parse", "HEAD")
    assert adopt.adopt(repo, SLUG, new, tracker=t, defs=defs, out=lambda _: None) == 0
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.status == "ready"
    assert rec.plan["shipping"]["integration"] == "integration/x"
    assert rec.visits == {"build-tasks": 2} and rec.data == {
        "build-tasks": {"x": 1}
    }  # history kept


def test_a_shipping_only_revision_reaches_a_queued_run_with_no_ledger(repo: Path, defs) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    from tests.test_go import run_go

    run_go(repo, t, defs)
    assert ledger.read(repo, SLUG) == []
    plan = repo / "changes" / SLUG / "plan.md"
    text = plan.read_text()
    plan.write_text(text.replace('"change": "', '"integration": "integration/x", "change": "', 1))
    git(repo, "commit", "-qam", "ship through an integration branch")
    new = git(repo, "rev-parse", "HEAD")
    assert adopt.adopt(repo, SLUG, new, tracker=t, defs=defs, out=lambda _: None) == 0
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.plan["shipping"]["integration"] == "integration/x"


def _revise_block(repo: Path, **changes) -> str:  # type: ignore[no-untyped-def]
    plan = repo / "changes" / SLUG / "plan.md"
    head, rest = plan.read_text().split("```json factory\n", 1)
    block = json.loads(rest.split("\n```", 1)[0])
    block.update(changes)
    plan.write_text(f"{head}```json factory\n{json.dumps(block)}\n```\n")
    git(repo, "commit", "-qam", "revise")
    return git(repo, "rev-parse", "HEAD")


def _past_preflight(repo: Path, defs, t) -> None:  # type: ignore[no-untyped-def]
    _blocked_at_preflight(repo, defs, t)
    GitRefStore(repo, SLUG).update(
        lambda r: setattr(r, "status", "park") or setattr(r, "visits", {"build-tasks": 2})
    )


def test_a_gate_only_revision_needs_the_flag_and_changes_nothing_else(
    repo: Path, defs, capsys
) -> None:  # type: ignore[no-untyped-def]
    t = FakeTracker()
    _past_preflight(repo, defs, t)
    tests = {"suites": [{"name": "unit", "cmd": "pnpm test"}]}
    new = _revise_block(repo, tests=tests)
    assert adopt.adopt(repo, SLUG, new, tracker=t, defs=defs, out=lambda _: None) == 1  # no flag
    assert "nothing to adopt" in capsys.readouterr().err
    both = _revise_block(repo, tests=tests, setup="make deps")  # more than the gate changed
    assert adopt.adopt(repo, SLUG, both, tracker=t, defs=defs, gate_only=True) == 1
    base = git(repo, "rev-parse", "HEAD~2")
    assert base  # the approval the revisions descend from
    git(repo, "reset", "-q", "--hard", "HEAD~2")
    only = _revise_block(repo, tests=tests)
    assert (
        adopt.adopt(repo, SLUG, only, tracker=t, defs=defs, gate_only=True, out=lambda _: None) == 0
    )
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.status == "ready" and rec.visits == {"build-tasks": 2}
