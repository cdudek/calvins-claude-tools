"""The standards manifest, the coverage the standards review owes it, and the agent-file scope."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest import mock

from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.profiles import ARCHITECTURE_EDITS, build_profile, is_architecture_path
from factory_engine.stepkit import review, standards
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit
from tests.test_stepkit import CHANGE, M1, SHA, doc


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


def test_the_manifest_is_agent_files_linked_files_and_the_adrs(tmp_path: Path) -> None:
    root = repo(tmp_path)
    assert standards.manifest(root, []) == [
        "AGENTS.md", "CLAUDE.md", "docs/adr/0001-x.md", "docs/deep.md", "docs/rules.md",
        "docs/stack.md",
    ]  # fmt: skip
    assert standards.manifest(root, ["pkg/src/a.py"]) == [
        "AGENTS.md", "CLAUDE.md", "docs/adr/0001-x.md", "docs/deep.md", "docs/rules.md",
        "docs/stack.md", "pkg/AGENTS.md", "pkg/local.md",
    ]  # fmt: skip  # a changed folder adds its own agent file and what that links, not `other/`
    assert standards.manifest(tmp_path / "empty", []) == []


def test_the_manifest_is_computed_from_the_diff_against_the_approved_commit(tmp_path: Path) -> None:
    root = repo(tmp_path)
    shell = FakeShell({"git diff": (0, "pkg/src/a.py\n")})
    paths = standards.for_run({"change": CHANGE}, Kit(FakeChange(), root, shell))
    assert "pkg/AGENTS.md" in paths and "other/AGENTS.md" not in paths
    assert shell.calls[0][-1] == f"{CHANGE['approved']}...HEAD"
    prep = standards.prepare(doc(), Kit(FakeChange(), root, shell))
    assert prep["output"]["inputs"]["standards"] == paths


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


def test_the_manifest_follows_backticks_imports_bare_pointers_and_two_hops(tmp_path: Path) -> None:
    files = {
        "AGENTS.md": "Read `docs/blueprint/core/BLUEPRINT.md` first.\n",
        "CLAUDE.md": "AGENTS.md\n",  # a bare pointer file
        "docs/blueprint/core/BLUEPRINT.md": "Rules: see [stack](references/stack.md).\n",
        "docs/blueprint/core/references/stack.md": "# stack\n",
        "pkg/AGENTS.md": "@docs/imported.md\n",
        "docs/imported.md": "# imported\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    got = standards.manifest(tmp_path, ["pkg/x.py"])
    assert "docs/blueprint/core/references/stack.md" in got  # AGENTS -> BLUEPRINT -> stack
    assert {"AGENTS.md", "CLAUDE.md", "pkg/AGENTS.md", "docs/imported.md"} <= set(got)


def test_the_manifest_caps_depth_and_size_and_says_what_it_dropped(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("`d1.md`\n")
    for n in range(1, 6):  # a chain deeper than the cap
        (tmp_path / f"d{n}.md").write_text(f"`d{n + 1}.md`\n")
    assert [p for p in standards.manifest(tmp_path, []) if p.startswith("d")] == [
        "d1.md", "d2.md", "d3.md"
    ]  # fmt: skip
    wide = tmp_path / "wide"
    wide.mkdir()
    (wide / "AGENTS.md").write_text("".join(f"`m{n}.md`\n" for n in range(100)))
    for n in range(100):
        (wide / f"m{n}.md").write_text("x\n")
    notes: list[str] = []
    assert len(standards.manifest(wide, [], notes)) == standards.MAX_FILES
    assert notes == ["standards manifest capped at 80 files: 21 dropped"]


def typed(tmp: Path, out: dict[str, Any]) -> dict[str, Any]:
    shell = FakeShell({"git rev-parse": (0, SHA)})
    ran = [("node check-docs.js", "red"), ("pnpm test", "red")]  # what the reviewer ran itself
    with mock.patch.object(review, "transcript", lambda d, k: ran):
        return review.standards_eval(doc(out), Kit(FakeChange(), tmp, shell))


def test_a_review_without_findings_is_clean_and_one_that_is_no_review_asks_again(
    tmp_path: Path,
) -> None:
    assert typed(tmp_path, {"findings": [], "report": "r"})["outcome"] == "clean"
    res = typed(tmp_path, {"report": "r"})
    assert res["retry"] is True and "not a review" in res["log"]


def test_the_review_is_handed_the_standards_documents_and_no_assigned_rules(
    tmp_path: Path,
) -> None:
    (tmp_path / "AGENTS.md").write_text("# rules\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "CLAUDE.md").write_text("# rules\n")
    shell = FakeShell({"git diff": (0, "src/a.ts\n")})
    d = doc(None, change={"slug": "x", "approved": SHA})
    got = review.standards_prepare(d, Kit(FakeChange(), tmp_path, shell))["output"]["inputs"]
    assert got["standards"] == ["AGENTS.md", "src/CLAUDE.md"] and "rules" not in got


def test_findings_in_agent_or_architecture_files_route_to_the_architecture_fix(
    tmp_path: Path,
) -> None:
    doc_f = {
        "severity": "major",
        "file": "AGENTS.md",
        "message": "names a command that is gone",
        "repro": {"command": "node check-docs.js", "observed": "red"},
    }
    code_f = {
        "severity": "major",
        "file": "src/a.ts",
        "message": "m",
        "repro": {"command": "pnpm test", "observed": "red"},
    }
    both = {"findings": [doc_f], "report": "r"}
    assert typed(tmp_path, both)["outcome"] == "architecture"
    assert typed(tmp_path, {**both, "findings": [doc_f, code_f]})["outcome"] == "findings"
    moved = {**doc_f, "file": "src/a.ts", "files": ["CLAUDE.md"]}  # the fix also touches code
    assert typed(tmp_path, {**both, "findings": [moved]})["outcome"] == "findings"
    minor = {**doc_f, "severity": "minor"}
    assert typed(tmp_path, {**both, "findings": [minor]})["outcome"] == "clean"
    advice = {k: v for k, v in doc_f.items() if k != "repro"}  # no repro: an open item, no fix
    assert typed(tmp_path, {**both, "findings": [advice]})["outcome"] == "clean"


def test_standards_review_asks_twice_and_the_architecture_fix_gets_its_findings() -> None:
    sd = load_stepdefs(SHIPPED / "steps")["standards-review"]
    assert sd.max_iterations == 2 and "architecture" in sd.outcomes
    props = (sd.output or {})["properties"]
    assert "read" not in props and "files" in props["findings"]["items"]["properties"]
    assert (
        "rules" not in props
        and (sd.output or {})["required"] == ["findings", "report"]
        and sd.prepare
    )
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    step = next(s for s in flow.steps if s.id == "standards")
    assert step.next["architecture"] == "gate"  # a member of `reviews`: the group routes
    assert next(s for s in flow.steps if s.id == "fix-architecture").with_["reviewed"]
