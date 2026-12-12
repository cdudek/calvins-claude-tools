"""The standards manifest, the coverage the standards review owes it, and the agent-file scope."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.profiles import ARCHITECTURE_EDITS, build_profile, is_architecture_path
from factory_engine.stepkit import review, standards
from factory_engine.stepkit.fake import FakeLegacy, FakeShell
from factory_engine.stepkit.kit import Kit
from tests.test_stepkit import LEGACY, M1, SHA, doc


def repo(tmp: Path) -> Path:
    files = {
        "AGENTS.md": "# a\nSee [stack](docs/stack.md#x), [web](https://x.io/a.md), "
        "[gone](docs/none.md), [up](../out.md), [abs](/docs/rules.md), [code](src/a.py).\n",
        "CLAUDE.md": "# c\n",
        "docs/stack.md": "# stack [deeper](docs/deep.md)\n",
        "docs/rules.md": "# rules\n",
        "docs/deep.md": "# two hops away\n",
        "docs/adr/0001-x.md": "# adr\n",
        "docs/adr/notes.txt": "not markdown\n",
        "pkg/AGENTS.md": "# pkg\nSee [local](local.md).\n",
        "pkg/local.md": "# local\n",
        "other/AGENTS.md": "# other\n",
    }
    for name, text in files.items():
        (tmp / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp / name).write_text(text)
    return tmp


def test_the_manifest_is_agent_files_one_hop_of_links_and_the_adrs(tmp_path: Path) -> None:
    root = repo(tmp_path)
    assert standards.manifest(root, []) == [
        "AGENTS.md", "CLAUDE.md", "docs/adr/0001-x.md", "docs/rules.md", "docs/stack.md",
    ]  # fmt: skip
    assert standards.manifest(root, ["pkg/src/a.py"]) == [
        "AGENTS.md", "CLAUDE.md", "docs/adr/0001-x.md", "docs/rules.md", "docs/stack.md",
        "pkg/AGENTS.md", "pkg/local.md",
    ]  # fmt: skip  # a changed folder adds its own agent file and what that links, not `other/`
    assert standards.manifest(tmp_path / "empty", []) == []


def test_the_manifest_is_computed_from_the_diff_against_the_approved_commit(tmp_path: Path) -> None:
    root = repo(tmp_path)
    shell = FakeShell({"git diff": (0, "pkg/src/a.py\n")})
    paths = standards.for_run({"legacy": LEGACY}, Kit(FakeLegacy(), root, shell))
    assert "pkg/AGENTS.md" in paths and "other/AGENTS.md" not in paths
    assert shell.calls[0][-1] == f"{LEGACY['approved']}...HEAD"
    prep = standards.prepare(doc(), Kit(FakeLegacy(), root, shell))
    assert prep["output"]["inputs"]["standards"] == paths


def review_of(tmp: Path, report: str, manifest: list[str] | None) -> dict[str, Any]:
    out = {"findings": [], "report": report}
    extra = {} if manifest is None else {"standards": manifest}
    shell = FakeShell({"git rev-parse": (0, SHA)})
    return review.standards_eval(doc(out, **extra), Kit(FakeLegacy(), tmp, shell))


def test_a_standards_review_must_have_read_every_manifest_path(tmp_path: Path) -> None:
    paths = ["AGENTS.md", "docs/stack.md"]
    full = "Reviewed revision: x\n**Standards read:** `AGENTS.md`, `docs/stack.md`\n"
    assert review_of(tmp_path, full, paths)["outcome"] == "clean"
    sampled = "Standards read: AGENTS.md\nthe other file, docs/stack.md, is only mentioned later\n"
    res = review_of(tmp_path, sampled, paths)
    assert res["outcome"] == "findings" and res["retry"] is True
    assert "docs/stack.md" in res["log"] and "not a review" in res["log"]
    assert review_of(tmp_path, "no such line", paths)["retry"] is True
    assert review_of(tmp_path, "no such line", [])["outcome"] == "clean"  # nothing documented


def test_the_agent_files_join_the_architecture_scope() -> None:
    for path in ("AGENTS.md", "CLAUDE.md", "pkg/AGENTS.md", "a/b/CLAUDE.md", "docs/adr/1.md"):
        assert is_architecture_path(path)
    assert not is_architecture_path("src/main.py") and not is_architecture_path("AGENTS.md.bak")
    p = build_profile(
        "builder",
        worktree=Path("/r/.worktrees/t1"),
        repo=Path("/r"),
        runs=Path("/r/.factory/runs/r1"),
        record_ref=None,
        edit_only=list(ARCHITECTURE_EDITS),
    )
    allow = p["permissions"]["allow"]
    assert "Edit(//r/.worktrees/t1/AGENTS.md)" in allow
    assert "Write(//r/.worktrees/t1/**/CLAUDE.md)" in allow
    assert M1  # the shared milestone fixture stays importable
