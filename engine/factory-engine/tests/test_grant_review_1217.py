"""Codex review of the one-test grant (2026-12-17): the five findings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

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
        json.dumps({"test": "src/a.test.ts", "quote": QUOTE, "block": "a"})
    )
    return world, started


def test_the_session_finish_grants_the_one_test_edit(tmp_path: Path) -> None:
    world, _ = session_edit(tmp_path)
    fin = world.t.finish_session(["T1", "T2"])
    assert fin.ok, fin.text
    grants = [r for r in ledger.read(world.main, SLUG) if r["t"] == "grant"]
    assert [(g["kind"], g["files"]) for g in grants] == [("test", ["src/a.test.ts"])]


# ---- P1: the grant is bound to the one test block that conflicts ----

OLD = (
    "def test_delete():\n    assert delete(1) == 'removed'\n\n"
    "def test_list():\n    assert items() == [1]\n    assert count() == 1\n"
)


def edited(tmp_path: Path, new: str, block: str | None = "test_delete") -> Any:
    from factory_engine.integrity import Scope, check
    from tests.test_integrity import git as g
    from tests.test_integrity import write

    g(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {"tests/test_notes.py": OLD, "src/n.py": "x\n"})
    g(tmp_path, "add", ".")
    g(tmp_path, "commit", "-qm", "base")
    g(tmp_path, "checkout", "-qb", "task")
    write(tmp_path, {"tests/test_notes.py": new})
    g(tmp_path, "add", ".")
    g(tmp_path, "commit", "-qm", "edit")
    scope = Scope(
        files=[], allow_test_edits=["tests/test_notes.py"],
        granted={"tests/test_notes.py": {block}} if block else {},
    )  # fmt: skip
    return check(tmp_path, "main", scope)


def test_the_named_block_may_swap_its_assertion_for_the_new_behaviour(tmp_path: Path) -> None:
    res = edited(tmp_path, OLD.replace("== 'removed'", "== 'archived'"))
    assert res.ok, res.text


def test_an_assertion_in_an_unrelated_block_may_not_go(tmp_path: Path) -> None:
    res = edited(tmp_path, OLD.replace("    assert count() == 1\n", ""))
    assert not res.ok and "test_list" in res.text


def test_the_named_block_may_not_just_drop_its_assertion(tmp_path: Path) -> None:
    res = edited(tmp_path, OLD.replace("    assert delete(1) == 'removed'\n", "    delete(1)\n"))
    assert not res.ok and "test_delete" in res.text


def test_a_request_must_name_one_block_of_the_test(tmp_path: Path) -> None:
    from factory_engine import tasks
    from tests.test_ownership_grants import ask

    two = "def test_a():\n    pass\n\ndef test_a():\n    pass\n"
    from tests.test_integrity import git as g
    from tests.test_integrity import write

    g(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {"tests/test_notes.py": two})
    g(tmp_path, "add", ".")
    g(tmp_path, "commit", "-qm", "base")
    for block, word in ((None, "`block`"), ("test_a", "ambiguous"), ("test_zzz", "ambiguous")):
        ask(tmp_path, "tests/test_notes.py", "Notes are archived.", block)
        path, why, _ = tasks.test_edit_grant(tmp_path, "Notes are archived.", "main", [], "M1")
        assert path is None and word in why


# ---- P2: one grant per milestone, and each task's scope holds only its own ----


def test_a_task_scope_accepts_only_its_own_test_grant(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.t.grant("test", ["src/a.test.ts"], "q", "T1", "a")
    st = world.t.state()
    assert world.t.scope("T1", st, []).allow_test_edits == ["src/a.test.ts"]
    assert world.t.scope("T2", st, []).allow_test_edits == []


def test_two_parallel_tasks_cannot_both_be_granted_a_test(tmp_path: Path, monkeypatch: Any) -> None:
    from factory_engine import tasks
    from tests.test_light_path import commit

    world = World(tmp_path, issueText=ISSUE)
    assert world.t.target().ok
    real = tasks.test_edit_grants

    def racing(*args: Any) -> Any:  # the other task's grant lands after this one was checked
        got = real(*args)
        world.t.grant("test", ["src/alpha.test.ts"], "q", "T2", "alpha")
        return got

    monkeypatch.setattr(tasks, "test_edit_grants", racing)
    path = world.t.start("T1").path
    assert path
    commit(path, {"src/a.ts": "a2\n", "src/a.test.ts": "it('a', () => {})\n// archived\n"}, "x")
    (path / ".factory-test-edit.json").write_text(
        json.dumps({"test": "src/a.test.ts", "quote": QUOTE, "block": "a"})
    )
    fin = world.t.finish("T1")
    assert not fin.ok and "another test" in fin.text
    files = [r["files"] for r in ledger.read(world.main, SLUG) if r.get("kind") == "test"]
    assert files == [["src/alpha.test.ts"]]


# ---- P2: a granted test of a stack the add-only check cannot parse is flagged, not refused ----


def test_a_granted_test_the_check_cannot_parse_passes_integrity_only_through_the_grant(
    tmp_path: Path,
) -> None:
    from factory_engine.integrity import Scope, check
    from tests.test_integrity import git as g
    from tests.test_integrity import write

    g(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {"test/note_test.rb": "it 'a' do\n  expect(1).to eq(1)\nend\n"})
    g(tmp_path, "add", ".")
    g(tmp_path, "commit", "-qm", "base")
    g(tmp_path, "checkout", "-qb", "task")
    write(tmp_path, {"test/note_test.rb": "it 'a' do\n  expect(2).to eq(2)\nend\n"})
    g(tmp_path, "add", ".")
    g(tmp_path, "commit", "-qm", "edit")
    allow = ["test/note_test.rb"]
    assert not check(tmp_path, "main", Scope(files=[], allow_test_edits=allow)).ok
    res = check(tmp_path, "main", Scope(files=[], allow_test_edits=allow, granted={allow[0]: set()}))
    assert res.ok, res.text


def test_a_grant_for_an_unparseable_test_needs_no_block_and_blocks_auto_merge(
    tmp_path: Path,
) -> None:
    from factory_engine import tasks
    from tests.test_integrity import git as g
    from tests.test_integrity import write
    from tests.test_ownership_grants import ask

    g(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {"test/note_test.rb": "it 'a' do\nend\n"})
    g(tmp_path, "add", ".")
    g(tmp_path, "commit", "-qm", "base")
    ask(tmp_path, "test/note_test.rb", "Notes are archived.", None)
    got = tasks.test_edit_grant(tmp_path, "Notes are archived.", "main", [], "M1")
    assert got[0] == "test/note_test.rb" and got[2] == ""
    unchecked = {**GRANT, "files": ["test/note_test.rb"], "block": "", "unchecked": True}
    leg = FakeChange(recs=[*full_release_ledger(), unchecked], holdout="d1")
    leg.hidden = [row("PASS")]  # green hidden tests do not lift this veto
    sh = Gh(view=ARMED, checks=[])
    publish.release_pr_run(release_doc(ci=CI), kit(leg, sh))
    assert pos(sh, "gh", "pr", "merge", "7", "--disable-auto") < pos(sh, "git", "push")


# ---- a test the milestone removed may be restored from its target and edited ----


def test_the_session_finish_grants_a_block_the_milestone_removed(tmp_path: Path) -> None:
    from tests.test_light_path import commit

    world = World(tmp_path, issueText=ISSUE)
    assert world.t.target().ok
    commit(world.ms, {"src/a.test.ts": "it('other', () => {})\n"}, "drop the block")
    started = world.t.start(SESSION)
    assert started.path
    restored = "it('other', () => {})\nit('a', () => {}) // archived\n"
    commit(started.path, {"src/a.ts": "a2\n", "src/a.test.ts": restored}, "x")
    (started.path / ".factory-test-edit.json").write_text(
        json.dumps({"test": "src/a.test.ts", "quote": QUOTE, "block": "a"})
    )
    fin = world.t.finish_session(["T1", "T2"])
    assert fin.ok, fin.text


@pytest.mark.parametrize(
    ("at_target", "at_head", "word"),
    [
        (1, 0, ""),
        (1, None, ""),  # the milestone deleted the whole file
        (2, 0, "2 test blocks"),
        (1, 2, "2 test blocks"),  # the milestone's head decides when it holds the block
        (0, 0, "neither"),
    ],
)
def test_the_block_count_falls_back_to_the_target(
    tmp_path: Path, at_target: int, at_head: int | None, word: str
) -> None:
    from factory_engine import tasks
    from tests.test_integrity import commit, git

    def body(n: int) -> str:
        return "def test_keep():\n    pass\n" + "\ndef test_a():\n    pass\n" * n

    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, {"tests/test_x.py": body(at_target)})
    git(tmp_path, "checkout", "-qb", "ms")
    commit(tmp_path, {"tests/test_x.py": None if at_head is None else body(at_head)})
    item = {"test": "tests/test_x.py", "quote": QUOTE, "block": "test_a"}
    for ask in (item, {"tests": [item]}):
        (tmp_path / ".factory-test-edit.json").write_text(json.dumps(ask))
        got, why = tasks.test_edit_grants(tmp_path, ISSUE, "ms", [], "M1", "main")
        assert bool(got) is not bool(word) and word in why, why


def test_every_grant_on_one_file_counts(tmp_path: Path) -> None:
    from factory_engine import tasks
    from factory_engine.integrity import Scope, check
    from tests.test_integrity import git as g
    from tests.test_integrity import write

    path = "tests/test_c.py"
    old = "".join(f"def test_{n}():\n    assert {n}() == 1\n\n\n" for n in "abcd")
    g(tmp_path, "init", "-q", "-b", "main")
    write(tmp_path, {path: old})
    g(tmp_path, "add", ".")
    g(tmp_path, "commit", "-qm", "base")
    g(tmp_path, "checkout", "-qb", "task")

    def rec(block: str) -> dict[str, Any]:
        return {"t": "grant", "kind": "test", "M": "M1", "files": [path], "block": block}

    recs = [rec("test_a"), rec("test_b"), rec("test_c"), rec("")]
    granted = tasks.granted_blocks(recs, "M1")
    assert granted == {path: {"test_a", "test_b", "test_c"}}
    assert tasks.granted_blocks([rec("")], "M1") == {path: set()}  # unchecked: no block to hold to
    scope = Scope(files=[], allow_test_edits=[path], granted=granted)

    def after(new: str) -> Any:
        write(tmp_path, {path: new})
        g(tmp_path, "commit", "-qam", "edit")
        return check(tmp_path, "main", scope)

    res = after(old.replace("a() == 1", "a() == 2").replace("b() == 1", "b() == 2"))
    assert res.ok, res.text
    res = after(old.replace("    assert d() == 1\n", "    d()\n"))
    assert not res.ok and "test_d: not the granted block" in res.text
    res = after(old.replace("    assert a() == 1\n", "    a()\n"))
    assert not res.ok and "test_a: an assertion went" in res.text


def test_a_later_request_for_a_second_block_of_the_file_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine import tasks

    world = World(tmp_path, issueText=ISSUE)
    for block in ("a", "b", "b"):  # the exact retry is not written twice
        grants = [("src/a.test.ts", QUOTE, block, False, False)]
        monkeypatch.setattr(tasks, "test_edit_grants", lambda *a, got=grants: (got, ""))
        assert world.t.grant_test_edit("T1", tmp_path, "main") is None
    recs = ledger.read(world.main, SLUG)
    assert [r["block"] for r in recs if r["t"] == "grant"] == ["a", "b"]
