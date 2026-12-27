"""An open owner finding (`factory finding`) naming a test grants the edit it asks for (2.25.1)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from factory_engine import ledger, tasks
from factory_engine.integrity import check
from factory_engine.tasks import SESSION, milestone_scope
from tests.test_integrity import commit, git
from tests.test_tasks import SLUG, World

PATH = "tests/test_cell.py"
ASK = {"test": PATH, "quote": "not a sentence of anything", "block": "test_cell"}
ROW = {"t": "owner-finding", "id": "item-1",
       "finding": f"blocker {PATH}:3 seed its own library. Setup only."}  # fmt: skip


def checked(tmp_path: Path, recs: list[dict[str, Any]], **more: Any) -> tuple[Any, str]:
    if not (tmp_path / ".git").exists():
        git(tmp_path, "init", "-q", "-b", "main")
        commit(tmp_path, {PATH: "def test_cell():\n    assert 1\n"})
    (tmp_path / ".factory-test-edit.json").write_text(json.dumps({**ASK, **more}))
    path, why, _ = tasks.test_edit_grant(tmp_path, "The issue.", "main", recs, "M1")
    return path, why


def test_an_owner_finding_grants_the_test_it_names(tmp_path: Path) -> None:
    path, why = checked(tmp_path, [ROW])
    assert path == PATH and why == ROW["finding"]
    other = {"t": "grant", "kind": "test", "M": "M1", "files": ["tests/test_other.py"]}
    assert checked(tmp_path, [ROW, other])[0] == PATH  # past the one-test limit


def test_without_an_open_finding_the_old_refusal_stands(tmp_path: Path) -> None:
    passed = {"t": "owner-check", "id": "item-1", "result": "PASS"}
    for recs in ([], [ROW, passed]):
        path, why = checked(tmp_path, recs)
        assert path is None and "not a sentence of the issue or delta" in why


def test_a_finding_grants_no_removal(tmp_path: Path) -> None:
    for more in ({"delete": True}, {"retire": True}):
        assert checked(tmp_path, [ROW], **more)[0] is None


def test_the_fix_touches_files_are_named_too() -> None:
    row = {**ROW, "finding": "major src/a.py:1 x (the fix touches tests/test_b.py, src/c.py)"}
    assert set(tasks.owner_named([row])) == {"src/a.py", "tests/test_b.py", "src/c.py"}


def test_the_fix_round_edits_a_named_test_past_another_grant(tmp_path: Path) -> None:
    world = World(tmp_path)
    assert world.t.target().ok
    started = world.t.start(SESSION)
    assert started.path
    old = "import os\nit('a', () => {\n  expect(1).toBe(1)\n})\n"
    commit(world.ms, {"src/a.test.ts": old})
    git(started.path, "merge", "-q", "--ff-only", git(world.ms, "rev-parse", "HEAD").strip())
    base = git(started.path, "rev-parse", "HEAD").strip()
    commit(started.path, {"src/a.test.ts": "import { seed } from './seed'\n" + old})
    other = {"t": "grant", "kind": "test", "M": world.t.ms, "files": ["src/b.test.ts"]}
    row = {"t": "owner-finding", "id": "item-1", "finding": "blocker src/a.test.ts:1 seed it"}
    ledger.append(world.t.repo, SLUG, lambda recs: [other, row])
    ask = {"test": "src/a.test.ts", "quote": "seed it", "block": "a"}
    (started.path / ".factory-test-edit.json").write_text(json.dumps(ask))
    assert world.t.grant_test_edit(SESSION, started.path, base) is None
    granted = ledger.read(world.t.repo, SLUG)[-1]
    assert granted["files"] == ["src/a.test.ts"] and granted["why"] == row["finding"]
    scope = milestone_scope({}, {"id": world.t.ms}, ledger.read(world.t.repo, SLUG), None)
    res = check(started.path, base, replace(scope, files=[]))
    assert res.ok, res.text
