"""The standards manifest, the coverage the standards review owes it, and the agent-file scope."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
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
    assert "docs/stack.md" in res["log"] and "omits" in res["log"]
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


def typed(tmp: Path, out: dict[str, Any], manifest: list[str]) -> dict[str, Any]:
    shell = FakeShell({"git rev-parse": (0, SHA)})
    return review.standards_eval(doc(out, standards=manifest), Kit(FakeLegacy(), tmp, shell))


def test_a_typed_read_list_is_compared_as_a_set_and_beats_the_report_line(tmp_path: Path) -> None:
    paths = ["AGENTS.md", "docs/stack.md"]
    line = "Standards read: AGENTS.md docs/stack.md"  # the old line claims both
    out = {"findings": [], "report": line, "read": ["./AGENTS.md", " docs/stack.md "]}
    assert typed(tmp_path, out, paths)["outcome"] == "clean"  # normalised
    assert typed(tmp_path, {**out, "read": ["AGENTS.md"]}, paths)["retry"] is True
    assert typed(tmp_path, {**out, "read": ["agents.md", "docs/stack.md"]}, paths)["retry"] is True
    assert typed(tmp_path, {**out, "read": []}, paths)["retry"] is True  # empty is a typed answer
    no_read = {"findings": [], "report": line}
    assert typed(tmp_path, no_read, paths)["outcome"] == "clean"  # absent: the old line decides


def test_an_unread_manifest_keeps_the_blocking_findings_and_adds_an_open_item(
    tmp_path: Path,
) -> None:
    major = {
        "severity": "major",
        "file": "src/x.ts",
        "message": "needs zod",
        "files": ["package.json"],
    }
    out = {"findings": [major], "report": "r", "read": ["AGENTS.md"]}
    res = typed(tmp_path, out, ["AGENTS.md", "docs/stack.md"])
    assert res["retry"] is True and res["outcome"] == "findings"
    assert "major src/x.ts needs zod (the fix touches package.json)" in res["log"]
    assert res["items"] == [{"reason": "the standards review never read docs/stack.md"}]


def test_findings_in_agent_or_architecture_files_route_to_the_architecture_fix(
    tmp_path: Path,
) -> None:
    doc_f = {"severity": "major", "file": "AGENTS.md", "message": "names a command that is gone"}
    code_f = {"severity": "major", "file": "src/a.ts", "message": "m"}
    both = {"findings": [doc_f], "report": "r", "read": []}
    assert typed(tmp_path, both, [])["outcome"] == "architecture"
    assert typed(tmp_path, {**both, "findings": [doc_f, code_f]}, [])["outcome"] == "findings"
    moved = {**doc_f, "file": "src/a.ts", "files": ["CLAUDE.md"]}  # the fix also touches code
    assert typed(tmp_path, {**both, "findings": [moved]}, [])["outcome"] == "findings"
    minor = {**doc_f, "severity": "minor"}
    assert typed(tmp_path, {**both, "findings": [minor]}, [])["outcome"] == "clean"


def test_standards_review_asks_twice_and_the_architecture_fix_gets_its_findings() -> None:
    sd = load_stepdefs(SHIPPED / "steps")["standards-review"]
    assert sd.max_iterations == 2 and "architecture" in sd.outcomes
    props = (sd.output or {})["properties"]
    assert "read" in props and "files" in props["findings"]["items"]["properties"]
    flow = load_merged(SHIPPED / "flows" / "release.yaml")[0]
    step = next(s for s in flow.steps if s.id == "standards")
    assert step.next["architecture"] == "fix-architecture"
    assert next(s for s in flow.steps if s.id == "fix-architecture").with_["reviewed"]
