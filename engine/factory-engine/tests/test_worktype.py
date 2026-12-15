# ruff: noqa: F811, F401
"""2.3.0: work-type templates and the technical design step."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_go, cli_plan, light, worktype
from factory_engine.config import load_design
from factory_engine.schema import SchemaError
from factory_engine.stepkit import design, publish
from factory_engine.stepkit import plan as plan_step
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_plan import SLUG, FakeAgent, branches, defs, git, good, home, issue, plan, repo  # noqa: F401

ERD = "## Data model\n```mermaid\nerDiagram\n  USER ||--o{ SEARCH : saves\n```\n"
DEC = "## Decision\nChose a new table over a JSON column because it can be listed.\n\n"
MIG = DEC + "## Migration plan\n1. Expand: add the table. Rollback: drop it.\n"
UX = (
    "## States\n| Screen | State | Shown when | Copy | Covers |\n|---|---|---|---|---|\n"
    "| Search | empty | no saved search | No saved searches yet | req-1 |\n"
    "| Search | loaded | there are some | Your searches | req-1 |\n\n"
    "## Screen spec\nA sidebar list. Button: Save search.\n\n"
    "## Decision\nChose a sidebar over a page because the list stays beside the results.\n"
)


@pytest.fixture(autouse=True)
def no_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Planning here never probes a real `claude` for the impeccable plugin."""
    monkeypatch.setattr(worktype, "impeccable_installed", lambda home, repo: False)


# ---- classification ----


def test_an_edit_to_an_existing_page_is_no_new_ui() -> None:
    assert (
        worktype.design_needs("# Colours\n\nThe guestbook page shows each card in a colour.\n")
        == ()
    )
    assert worktype.design_needs("# Replies\n\nOn an entry's page add a small form.\n") == ()


@pytest.mark.parametrize(
    ("issue", "kind", "path"),
    [
        ("# Fix the order of entries\n\nThe oldest show first.\n", "bug", "light"),
        ("# Short links\n\nShow an error message when the name is empty.\n", "feature", "light"),
        ("# Project: reply support\n\nPhase one.\n", "project", "heavy"),
        ("# Rename the owner field\n\nBackfill old rows, then contract.\n", "migration", "heavy"),
    ],
)
def test_the_type_and_path_come_from_the_issue(issue: str, kind: str, path: str) -> None:
    wt = worktype.classify(issue)
    assert (wt.type, wt.path) == (kind, path)


def test_a_migration_is_never_auto_merged_and_other_types_may_be() -> None:
    assert worktype.classify("# Backfill slugs\n").no_auto_merge
    assert not worktype.classify("# Fix typo\n").no_auto_merge


def test_the_planner_may_override_the_type_and_a_bad_one_is_refused() -> None:
    assert worktype.classify("# Short links\n", "bug").type == "bug"
    with pytest.raises(ValueError):
        worktype.classify("# x\n", "chore")


def test_fenced_code_names_nothing() -> None:
    issue = "# Add a flag\n\n```sql\nALTER TABLE x ADD COLUMN y; -- migration\n```\n"
    assert worktype.classify(issue).type == "feature" and worktype.design_needs(issue) == ()


def test_a_design_need_never_raises_the_path() -> None:
    wt = worktype.classify("# Saved searches\n\nAdd a new table and a new sidebar screen.\n")
    assert wt.path == "light" and wt.design == ("data", "ux")


def test_only_changing_existing_data_is_a_migration() -> None:
    for text in ("Rename the owner column.", "Drop the old table.", "Backfill the slugs.",
                 "Migrate the existing data to UUIDs."):  # fmt: skip
        assert worktype.classify(f"# Cleanup\n\n{text}\n").type == "migration", text
    new = worktype.classify("# Saved searches\n\nAdd a new table for saved searches.\n")
    assert new.type == "feature" and new.design == ("data",)


def test_a_ui_change_that_brings_its_design_needs_no_ux_design() -> None:
    issue = (
        "# New screen\n\nAdd a new page. The page looks like https://www.figma.com/design/abc.\n"
    )
    assert worktype.design_needs(issue) == ()
    assert worktype.classify(issue).path == "light"


# ---- the design tool ----


def test_the_design_tool_defaults_to_builtin_and_rejects_unknown_values(tmp_path: Path) -> None:
    assert load_design(tmp_path) == "builtin"
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("design: {tool: impeccable}\n")
    assert load_design(tmp_path) == "impeccable"
    (tmp_path / ".factory" / "factory.yaml").write_text("design: {tool: figma}\n")
    with pytest.raises(SchemaError):
        load_design(tmp_path)


def test_a_missing_or_headless_tool_falls_back_to_builtin_and_says_so() -> None:
    no, yes = (lambda: False), (lambda: True)
    assert worktype.resolve_tool("builtin", True, True, no) == ("builtin", "")
    tool, note = worktype.resolve_tool("impeccable", True, True, no)
    assert tool == "builtin" and "not installed" in note
    assert worktype.resolve_tool("impeccable", True, True, yes) == ("impeccable", "")
    assert worktype.resolve_tool("claude-design", True, True, no) == ("claude-design", "")
    assert worktype.resolve_tool("claude-design", True, False, no)[0] == "builtin"
    assert worktype.resolve_tool("claude-design", False, True, no)[0] == "builtin"


def test_impeccable_is_found_as_a_skill_folder_and_a_failing_cli_means_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()  # the autouse stub off: the real function, with the CLI call failing

    def gone(*a: Any, **k: Any) -> Any:
        raise OSError("no claude in the test")

    monkeypatch.setattr(worktype.subprocess, "run", gone)
    home_dir, app = tmp_path / "h", tmp_path / "r"
    assert not worktype.impeccable_installed(home_dir, app)
    (app / ".claude" / "skills" / "impeccable").mkdir(parents=True)
    assert worktype.impeccable_installed(home_dir, app)


# ---- the design documents ----


def test_the_ux_table_gives_states_by_requirement() -> None:
    assert [s["state"] for s in design.ux_states(UX)] == ["empty", "loaded"]
    assert design.states_by_req(UX) == {"req-1": ["empty", "loaded"]}


def test_a_design_missing_its_erd_rollback_or_states_is_refused() -> None:
    assert design.errors({"data": ERD + MIG, "ux": UX}, ["data", "ux"], "feature") == []
    errs = design.errors({"data": "## Migration plan\nadd it\n", "ux": "text"}, ["data", "ux"], "")
    assert any("erDiagram" in e for e in errs) and any("rolled back" in e for e in errs)
    assert any("`## States`" in e for e in errs) and any("Screen spec" in e for e in errs)
    assert design.errors({}, ["ux"], "") == ["documents.ux is empty: write the whole file"]


def test_a_migration_design_names_expand_backfill_contract_and_rollback() -> None:
    errs = design.errors({"data": ERD + MIG}, ["data"], "migration")
    assert errs == ["data: a migration's plan names backfill, contract"]


def test_every_ux_state_needs_a_scenario_that_names_it() -> None:
    sc = [{"text": "With no saved search the page is empty"}]
    assert plan_step.state_errs(UX, sc) == [
        "no scenario shows the design state `loaded`: write one that does"
    ]
    assert plan_step.state_errs(None, sc) == []


# ---- planning end to end ----

DESIGN_ISSUE = (
    "# Saved searches\n\nStore searches in a new table. Add a sidebar screen that lists them.\n"
)


HEAVY_DESIGN_ISSUE = (
    "# Saved searches\n\nStore searches in a new table, per auth user. "
    "Add a sidebar screen that lists them.\n"
)


def designed_plan() -> dict[str, Any]:
    out = good()
    out["scenarios"] = [{
        "milestone": "M1", "covers": ["req-1"],
        "text": "With no saved search the page is empty; after saving it is loaded.",
    }]  # fmt: skip
    return out


def issue_file(tmp_path: Path, text: str) -> str:
    f = tmp_path / "i.md"
    f.write_text(text)
    return str(f)


def test_a_heavy_plan_writes_the_design_into_the_change_folder(
    repo: Path, home: Path, tmp_path: Path, defs: Any
) -> None:
    arch = "# Architecture\n\nSaved searches live in their own table.\n"
    agent = FakeAgent(
        {"documents": {"data": ERD + MIG, "ux": UX, "architecture": arch}, "adrs": []},
        designed_plan(),
    )
    code, lines = plan(repo, issue_file(tmp_path, HEAVY_DESIGN_ISSUE), defs, agent)
    assert code == 0, lines
    assert [c.inputs.get("parts") for c in agent.calls] == [["data", "ux"], None]
    assert agent.calls[1].inputs["design"]["documents"]["ux"] == UX
    assert agent.calls[1].inputs["workType"] == "feature"

    def show(p: str) -> str:
        return git(repo, "show", f"plan/{SLUG}:{p}")

    assert "erDiagram" in show(f"changes/{SLUG}/data-model.md")
    assert "| Search | empty" in show(f"changes/{SLUG}/ux.md")
    assert "own table" in show("ARCHITECTURE.md")
    text = show(f"changes/{SLUG}/plan.md")
    block = json.loads(text.split("```json factory\n")[1].split("\n```")[0])
    assert block["workType"] == "feature" and block["tier"] == "high"
    assert any(ln.startswith("design: data, ux (builtin)") for ln in lines)


def test_a_plan_whose_scenarios_skip_a_design_state_is_refused(
    repo: Path, home: Path, tmp_path: Path, defs: Any
) -> None:
    thin = good()  # its scenario never names a state
    agent = FakeAgent({"documents": {"data": ERD + MIG, "ux": UX}}, thin, thin)
    code, _ = plan(repo, issue_file(tmp_path, HEAVY_DESIGN_ISSUE), defs, agent)
    assert code == 1 and branches(repo) == []


def test_a_design_that_fails_its_structure_check_is_asked_once_more(
    repo: Path, home: Path, tmp_path: Path, defs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_go, "open_tracker", lambda _r: FakeTracker())
    agent = FakeAgent(
        {"documents": {"data": "no erd", "ux": UX}},
        {"documents": {"data": ERD + MIG, "ux": UX}},
    )
    code, _ = plan(repo, issue_file(tmp_path, DESIGN_ISSUE), defs, agent)
    assert code == 0 and len(agent.calls) == 2


def test_a_missing_impeccable_is_said_in_the_log_and_builtin_runs(
    repo: Path, home: Path, tmp_path: Path, defs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_go, "open_tracker", lambda _r: FakeTracker())
    (repo / ".factory").mkdir()
    (repo / ".factory" / "factory.yaml").write_text("design: {tool: impeccable}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "cfg")
    agent = FakeAgent({"documents": {"data": ERD + MIG, "ux": UX}})
    _, lines = plan(repo, issue_file(tmp_path, DESIGN_ISSUE), defs, agent, home=tmp_path / "x")
    assert "design: design tool impeccable is not installed: using builtin" in lines
    assert agent.calls[0].inputs["tool"] == "builtin"


def test_a_heavy_issue_with_no_design_need_skips_the_design_step(
    repo: Path, home: Path, issue: str, defs: Any
) -> None:
    agent = FakeAgent(good())  # heavy through a high-tier word, no schema or UI
    code, _ = plan(repo, issue, defs, agent)
    assert code == 0 and len(agent.calls) == 1 and "parts" not in agent.calls[0].inputs


# ---- the light path decides its design and records it ----


def test_a_light_change_decides_its_design_before_the_build_and_needs_no_approval(
    repo: Path, home: Path, tmp_path: Path, defs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = FakeTracker()
    monkeypatch.setattr(cli_go, "open_tracker", lambda _r: tracker)
    agent = FakeAgent({"documents": {"data": ERD + MIG, "ux": UX}, "adrs": []})
    code, lines = plan(repo, issue_file(tmp_path, DESIGN_ISSUE), defs, agent)
    assert code == 0, lines
    assert len(agent.calls) == 1 and agent.calls[0].inputs["parts"] == ["data", "ux"]
    assert tracker.get("1").state == "ready"  # straight to GO: the PR is the approval
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.plan["light"] is True and rec.plan["plannedTier"] == "normal"
    files = git(repo, "ls-tree", "--name-only", f"plan/{SLUG}", f"changes/{SLUG}/").split()
    assert f"changes/{SLUG}/data-model.md" in files and f"changes/{SLUG}/ux.md" in files
    assert design.decisions(repo / ".factory" / "plans" / SLUG, SLUG) == [
        "- **Design decision (data model):** Chose a new table over a JSON column because it can "
        "be listed.",
        "- **Design decision (screens):** Chose a sidebar over a page because the list stays "
        "beside the results.",
    ]


def test_a_design_that_never_passes_its_check_stops_the_plan_and_leaves_nothing(
    repo: Path, home: Path, tmp_path: Path, defs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_go, "open_tracker", lambda _r: FakeTracker())
    bad = {"documents": {"data": "no erd", "ux": UX}}
    code, _ = plan(repo, issue_file(tmp_path, DESIGN_ISSUE), defs, FakeAgent(bad, bad))
    assert code == 1 and branches(repo) == []


def test_every_design_names_its_decision_and_an_architecture_change_needs_an_adr() -> None:
    no_dec = design.errors({"ux": UX.split("## Decision")[0]}, ["ux"], "")
    assert no_dec == ["ux: add a `## Decision` section: chose X over Y because Z"]
    assert design.decision_errs("## Decision\nChose a over b.\n", "ux") == [
        "ux: the Decision must say because"
    ]
    assert design.errors({"architecture": "# A"}, ["architecture"], "") == [
        "architecture: write the decision as an ADR (chose X over Y because Z)"
    ]


def test_the_hidden_test_writer_must_cover_every_design_state() -> None:
    from factory_engine.stepkit import native

    out = {"tests": [{"requirement": "the page is empty"}], "scenarios": [{"text": "x"}]}
    both = [{"screen": "", "state": "empty"}, {"screen": "", "state": "loaded"}]
    assert native.design_state_err(out, both) == (
        "no executable test shows the design state(s): loaded"
    )
    assert native.design_state_err(out, both[:1]) is None
    assert native.design_state_err(out, []) is None


# ---- light templates ----


def test_a_bug_gets_a_bug_stub(
    repo: Path, home: Path, tmp_path: Path, defs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_go, "open_tracker", lambda _r: FakeTracker())
    body = "# Fix the wrong order\n\nOldest entries show first.\n"
    code, lines = plan(repo, issue_file(tmp_path, body), defs, FakeAgent())
    assert code == 0 and any("bug, light path" in ln for ln in lines)
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.plan["workType"] == "bug" and rec.plan["light"] is True
    assert '"kind": "bug"' in git(repo, "show", f"plan/{SLUG}:changes/{SLUG}/plan.md")


def test_the_clarify_seam_asks_nothing_today_and_a_question_parks_without_a_branch(
    repo: Path, home: Path, tmp_path: Path, defs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert light.clarify("# anything\n", "feature") is None
    monkeypatch.setattr(light, "clarify", lambda issue, kind: "Which links?")
    agent = FakeAgent()
    body = "# Short links\n\nShorter links please.\n"
    code, lines = plan(repo, issue_file(tmp_path, body), defs, agent)
    assert code == cli_plan.QUESTIONS_EXIT and "- Which links?" in "\n".join(lines)
    assert branches(repo) == [] and agent.calls == []


# ---- migration ----


def test_a_migration_plan_is_marked_and_never_armed_for_auto_merge() -> None:
    assert publish.vetoed({"noAutoMerge": True}) and not publish.vetoed({"noAutoMerge": False})
    block: dict[str, Any] = {"milestones": [{"id": "M1", "layer": "backend"}]}
    change = {"planPath": "p", "approved": "a", "slug": "s"}
    made = cli_go.engine_plan({**block, "workType": "migration"}, change)
    assert made["noAutoMerge"] is True and made["workType"] == "migration"
    assert cli_go.engine_plan({**block, "workType": "feature"}, change)["noAutoMerge"] is False


def test_the_plan_block_records_the_work_type_set_by_code() -> None:
    text = '# P\n\n```json factory\n{"change": "x"}\n```\n'
    assert '"workType": "migration"' in plan_step.with_base(text, "", "", "migration")


# ---- the builder's proof ----


def test_the_approved_design_states_join_a_ui_requirements_proof_states(tmp_path: Path) -> None:
    from factory_engine.stepkit import native

    folder = tmp_path / "changes" / "x"
    folder.mkdir(parents=True)
    (folder / "ux.md").write_text(UX)
    (folder / "change.md").write_text(
        "## Requirements\n- req-1 [ui-flow; states: empty]: the page lists searches.\n"
        "- req-2 [api]: the API lists them.\n## Files\n- `a.py`\n## Check\n`true`\n"
    )
    notes = native.change_notes({"change": {"slug": "x"}}, tmp_path)
    assert notes.states == {"req-1": ["empty", "loaded"]}
