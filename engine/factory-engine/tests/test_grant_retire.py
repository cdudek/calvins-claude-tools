"""`"retire": true` on a test grant: the block of removed code may go whole (2.21.3)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger, tasks
from factory_engine.integrity import Scope, check
from factory_engine.tasks import SESSION
from tests.test_grant_review_1217 import ISSUE, QUOTE
from tests.test_integrity import commit, git
from tests.test_tasks import SLUG, World

PATH = "tests/test_cell.py"
GONE = "def test_cell():\n    assert cell() == 1\n    assert drag() == 2\n\n\n"
KEPT = "def test_list():\n    assert items() == [1]\n\n\n"


def judged(tmp_path: Path, new: str | None, retire: set[str] | None = None) -> Any:
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, {PATH: GONE + KEPT})
    git(tmp_path, "checkout", "-qb", "task")
    commit(tmp_path, {PATH: new})
    scope = Scope(
        files=[], allow_test_edits=[PATH], granted={PATH: {"test_cell"}},
        granted_retire={PATH: {"test_cell"} if retire is None else retire},
    )  # fmt: skip
    return check(tmp_path, "main", scope)


def test_a_retired_block_may_go_whole(tmp_path: Path) -> None:
    res = judged(tmp_path, KEPT)
    assert res.ok, res.text


def test_without_retire_the_block_may_not_go(tmp_path: Path) -> None:
    res = judged(tmp_path, KEPT, set())
    assert not res.ok and "test_cell" in res.text


@pytest.mark.parametrize(
    ("new", "word"),
    [
        ("def test_cell():\n    pass\n\n\n" + KEPT, "test_cell: an assertion went"),  # gutted
        (
            KEPT.replace("    assert items() == [1]\n", "    items()\n"),
            "test_list: not the granted",
        ),
        (None, "the file is deleted"),  # retiring blocks never deletes the file
    ],
)
def test_retire_is_no_free_pass(tmp_path: Path, new: str | None, word: str) -> None:
    res = judged(tmp_path, new)
    assert not res.ok and word in res.text, res.text


def test_retire_needs_a_block_that_exists(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, {PATH: KEPT})
    item = {"test": PATH, "quote": QUOTE, "block": "test_cell", "retire": True}
    (tmp_path / ".factory-test-edit.json").write_text(json.dumps({"tests": [item]}))
    got, why = tasks.test_edit_grants(tmp_path, ISSUE, "main", [], "M1")
    assert not got and "no test block named" in why


def test_one_file_mixes_retire_and_edit_and_an_edit_may_become_a_retire(tmp_path: Path) -> None:
    world = World(tmp_path, issueText=ISSUE)
    assert world.t.target().ok
    started = world.t.start(SESSION)
    assert started.path
    old = "it('a', () => {\n  expect(1).toBe(1)\n})\nit('b', () => {\n  expect(2).toBe(2)\n})\n"
    commit(world.ms, {"src/a.test.ts": old})
    git(started.path, "merge", "-q", "--ff-only", git(world.ms, "rev-parse", "HEAD").strip())
    item = {"test": "src/a.test.ts", "quote": QUOTE}
    request = started.path / ".factory-test-edit.json"
    request.write_text(json.dumps({**item, "block": "a"}))  # first asked as a plain edit
    base = git(started.path, "rev-parse", "HEAD").strip()
    assert world.t.grant_test_edit(SESSION, started.path, base) is None
    asks = [{**item, "block": "a", "retire": True}, {**item, "block": "b"}]
    request.write_text(json.dumps({"tests": asks}))
    commit(
        started.path,
        {"src/a.ts": "a2\n", "src/a.test.ts": "it('b', () => {\n  expect(3).toBe(3)\n})\n"},
    )
    fin = world.t.finish_session(["T1", "T2"])
    assert fin.ok, fin.text
    recs = [r for r in ledger.read(world.main, SLUG) if r["t"] == "grant"]
    assert [(r["block"], r.get("retire", False)) for r in recs] == [
        ("a", False), ("a", True), ("b", False),
    ]  # fmt: skip
    assert all(r["why"] for r in recs)


@pytest.mark.parametrize(("retired", "ok"), [({"Cell", "renders"}, True), ({"renders"}, False)])
def test_a_suite_needs_its_describe_retired_too(
    tmp_path: Path, retired: set[str], ok: bool
) -> None:
    path = "src/a.test.ts"
    keep = "it('keeps', () => {\n  expect(1).toBe(1)\n})\n"
    suite = "describe('Cell', () => {\n  it('renders', () => {\n    expect(2).toBe(2)\n  })\n})\n"
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, {path: keep + suite})
    git(tmp_path, "checkout", "-qb", "task")
    commit(tmp_path, {path: keep})
    scope = Scope(
        files=[], allow_test_edits=[path], granted={path: retired}, granted_retire={path: retired}
    )
    assert check(tmp_path, "main", scope).ok is ok
