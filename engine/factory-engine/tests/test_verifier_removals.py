"""The verifier is told which test removals a grant already approved."""

from __future__ import annotations

from pathlib import Path

from factory_engine.stepkit import verify

from .test_app import M1, doc, kit_in

GRANTS = [
    {"t": "grant", "kind": "test", "M": M1["id"], "files": ["a.test.ts"], "why": "q1",
     "block": "old menu", "retire": True},
    {"t": "grant", "kind": "test", "M": "M9", "files": ["b.test.ts"], "why": "q2",
     "block": "", "delete": True},
    {"t": "grant", "kind": "test", "M": M1["id"], "files": ["c.test.ts"], "why": "edit only",
     "block": "kept"},
]  # fmt: skip


def test_the_verifier_gets_retired_blocks_and_deleted_files(tmp_path: Path) -> None:
    kit = kit_in(tmp_path)
    kit.change.records = lambda: GRANTS  # type: ignore[method-assign]
    given = verify.prepare(doc(milestones=[M1]), kit)["output"]["inputs"]["testRemovals"]
    assert given == [{"file": "a.test.ts", "block": "old menu", "why": "q1"}]
    final = verify.approved_removals({"inputs": {"scope": "final"}}, kit)
    assert [(r["file"], r["block"]) for r in final] == [
        ("a.test.ts", "old menu"),
        ("b.test.ts", ""),
    ]
    prompt = Path(verify.__file__).parents[1] / "steps" / "verifier" / "prompt.md"
    assert "inputs.testRemovals" in prompt.read_text()
