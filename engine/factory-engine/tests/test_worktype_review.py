"""Codex review of 2.3.0 (work types, design, proof): one test per finding, written first."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_plan, light, worktype
from factory_engine.context import RunContext
from factory_engine.stepkit import design, native, verify
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit, RealShell
from factory_engine.stepkit.native import NativeEnv
from tests.test_native import FakeAgent
from tests.test_worktype import UX


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return done.stdout.strip()


def make_repo(tmp_path: Path) -> Path:
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "app.py").write_text("def f():\n    return 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r


def native_env(repo: Path, plan: dict[str, Any]) -> NativeEnv:
    return NativeEnv(
        ctx=RunContext(repo=repo, run_id="r", worktree=repo),
        agent=FakeAgent(), plan=plan, shell=RealShell(),
    )  # fmt: skip


# 1. the light path's design documents must reach the milestone branch


def test_the_milestone_branch_carries_the_design_the_plan_commit_added(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    git(repo, "checkout", "-q", "-b", "plan/s")
    (repo / "changes" / "s").mkdir(parents=True)
    (repo / "changes" / "s" / "ux.md").write_text(UX)
    (repo / "changes" / "s" / "plan.md").write_text("stub\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "plan")
    approved = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    env = native_env(repo, {"change": {"slug": "s", "approved": approved}})
    wt = native.ensure_worktree(env, "s", "M1", "main")  # the default cut: the base branch
    assert not (wt / "changes" / "s" / "ux.md").exists()
    native.carry_design(env, wt, "s", approved)
    assert (wt / "changes" / "s" / "ux.md").read_text() == UX
    assert not (wt / "changes" / "s" / "plan.md").exists()  # only the design, not the stub plan
    assert "changes/s/ux.md" in git(wt, "show", "--name-only", "--format=", "HEAD")
    native.carry_design(env, wt, "s", approved)  # a second call changes nothing
    assert git(wt, "rev-list", "--count", "main..HEAD") == "1"


# 2. a designer's ADR path stays inside docs/adr


def test_a_design_adr_path_outside_docs_adr_is_refused_and_never_written(tmp_path: Path) -> None:
    arch = {"architecture": "# A"}
    for bad in ("/etc/passwd", "../outside.md", "docs/adr/../../x.md", "src/x.md"):
        errs = design.errors(arch, ["architecture"], "", [{"path": bad, "text": "x"}])
        assert any("docs/adr/NNNN" in e for e in errs), bad
        with pytest.raises(ValueError):
            design.write_design(tmp_path, "s", {"adrs": [{"path": bad, "text": "x"}]})
    assert not (tmp_path.parent / "outside.md").exists()


# 3. plainly worded migrations


@pytest.mark.parametrize(
    "text",
    ["Migrate orders from SQLite to PostgreSQL.", "We are migrating the billing store.",
     "Backfill missing slugs on existing entries."],
)  # fmt: skip
def test_plain_wording_is_still_a_migration(text: str) -> None:
    wt = worktype.classify(f"# Change\n\n{text}\n")
    assert wt.type == "migration" and wt.no_auto_merge and wt.path == "heavy"


def test_a_new_migration_file_for_a_new_table_is_not_a_migration() -> None:
    assert worktype.classify("# Notes\n\nAdd a notes table with a migration file.\n").type != (
        "migration"
    )


# 7. a backfill gets the data design


def test_a_migration_always_gets_the_data_design() -> None:
    wt = worktype.classify("# Slugs\n\nBackfill missing slugs on existing entries.\n")
    assert "data" in wt.design


# 4. approved migration milestones never collapse


def test_a_migration_keeps_its_milestones_in_ordinary_files(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    ms = [
        {"id": f"M{n}", "layer": "backend", "covers": [f"req-{n}"],
         "tasks": [{"id": f"T{n}", "covers": [f"req-{n}"], "files": [f"src/step{n}.py"],
                    "check": "true", "needs": []}]}
        for n in (1, 2, 3)
    ]  # fmt: skip
    plain = native_env(repo, {})
    assert len(native.light_milestones(ms, [], plain)) == 1  # today's collapse of a normal plan
    mig = native_env(repo, {"workType": "migration"})
    assert [m["id"] for m in native.light_milestones(ms, [], mig)] == ["M1", "M2", "M3"]


# 5. designed states reach final proof, by acceptance id too


def test_design_states_map_through_the_acceptance_ids_a_requirement_names() -> None:
    ux = UX.replace("req-1", "ac-1")
    notes = light.parse("## Requirements\n- req-4 [ui-flow; ac: ac-1]: x\n- req-5 [api]: y\n")
    design.add_states(notes, ux)
    assert notes.states == {"req-4": ["empty", "loaded"]}


def test_final_verify_reads_the_design_states_a_builder_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "changes" / "x"
    folder.mkdir(parents=True)
    (folder / "ux.md").write_text(UX.replace("req-1", "ac-1"))
    (folder / "change.md").write_text("## Requirements\n- req-1 [ui-flow; ac: ac-1]: x\n")
    kit = Kit(change=FakeChange(), cwd=tmp_path, shell=RealShell())
    seen: dict[str, Any] = {}
    real = verify.proof.check

    def spy(notes: Any, *a: Any, **k: Any) -> Any:
        seen["states"] = dict(notes.states)
        return real(notes, *a, **k)

    monkeypatch.setattr(verify.proof, "check", spy)
    verify.proof_check({"change": {"slug": "x"}}, [], kit)
    assert seen["states"] == {"req-1": ["empty", "loaded"]}


# 6. hidden-test coverage: an executable test, per screen and state


def test_a_scenario_never_satisfies_a_design_state_and_each_screen_is_separate() -> None:
    wanted = [{"screen": "Inbox", "state": "empty"}, {"screen": "Sent", "state": "empty"}]
    out = {
        "tests": [{"requirement": "the inbox shows the empty state"}],
        "scenarios": [{"text": "the sent list is empty"}],
    }
    assert native.design_gaps(out, wanted) == ["Sent / empty"]
    out["tests"].append({"requirement": "Sent: when nothing was sent it is empty"})
    assert native.design_gaps(out, wanted) == []


# 8. a bug's regression test must fail on the base


def bug_repo(tmp_path: Path, expect: int) -> tuple[Path, NativeEnv]:
    repo = make_repo(tmp_path)
    git(repo, "checkout", "-q", "-b", "fix")
    (repo / "app.py").write_text("def f():\n    return 2\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_bug.py").write_text(
        f"import sys\nsys.path.insert(0, '.')\nimport app\nassert app.f() == {expect}\n"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fix and test")
    env = native_env(repo, {"workType": "bug", "shipping": {"base": "main"}, "setup": "none: x"})
    return repo, env


def test_a_bug_test_that_passes_on_the_base_is_a_gap(tmp_path: Path) -> None:
    repo, env = bug_repo(tmp_path, expect=1)  # green before the fix: it reproduces nothing
    m = {"tasks": [{"id": "T1", "check": "python3 tests/test_bug.py"}]}
    gap = native.bug_gap(env, repo, m)
    assert "passes on the base" in gap


def test_a_bug_test_that_fails_on_the_base_passes_the_gate(tmp_path: Path) -> None:
    repo, env = bug_repo(tmp_path, expect=2)
    m = {"tasks": [{"id": "T1", "check": "python3 tests/test_bug.py"}]}
    assert native.bug_gap(env, repo, m) == ""


def test_a_bug_with_no_new_test_is_a_gap_and_other_types_have_none(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    git(repo, "checkout", "-q", "-b", "fix")
    (repo / "app.py").write_text("def f():\n    return 2\n")
    git(repo, "commit", "-qam", "fix")
    m = {"tasks": [{"id": "T1", "check": "true"}]}
    bug = native_env(repo, {"workType": "bug", "shipping": {"base": "main"}})
    assert "regression test" in native.bug_gap(bug, repo, m)
    assert native.bug_gap(native_env(repo, {"workType": "feature"}), repo, m) == ""


# 9. "project" as an ordinary noun


def test_project_forces_heavy_only_when_it_is_the_subject() -> None:
    assert worktype.classify("# Fix the project name typo\n\nIt says Projct.\n").type == "bug"
    assert worktype.classify("# Show the project name\n\nIn the header.\n").type == "feature"
    assert worktype.classify("# Project: guest accounts\n\nPhase one.\n").type == "project"
    assert worktype.classify("# Roadmap for exports\n\nThree milestones.\n").type == "project"


# 10. negated designs


def test_saying_no_mockup_exists_still_needs_a_ux_design() -> None:
    assert "ux" in worktype.design_needs("# Inbox\n\nAdd a new screen; no mockups exist.\n")
    assert "ux" in worktype.design_needs("# Inbox\n\nAdd a new page without a wireframe.\n")
    assert worktype.design_needs("# Inbox\n\nAdd a new page, see the wireframe link.\n") == ()


# 11. the preview applies the same intake as the plan


def test_the_preview_applies_the_risk_rules_like_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    issue = tmp_path / "i.md"
    issue.write_text("# Fix billing rounding\n\nInvoices round wrongly.\n")
    assert cli_plan.show_worktype(tmp_path, str(issue), None) == 0
    assert "path: heavy" in capsys.readouterr().out


# E3: the writer's design-state check refused real output and left the release with no tests

REAL_UX = """## States

| Screen | State | Shown when | Copy | Covers |
|---|---|---|---|---|
| Guestbook `/guestbook` | default | at least one entry exists | Form with a "Topic" group. | ac-1 |
| Guestbook `/guestbook` | empty | no entries at all | "No entries yet." | ac-5 |
| Guestbook `/guestbook` | loading | not shown: rendered on the server | none | ac-1 |
| Guestbook `/guestbook` | error (form) | the API answers `topic_invalid` | "Choose one of the topics." | ac-4 |
| Topic page `/guestbook/topics/<topic>` | unknown topic | not one of the four | "No such topic". | ac-7 |
"""
REAL_REQS = [  # the requirements of the writer's real answer (E3 run w167), unchanged
    "The API accepts an optional topic, defaults to general, refuses anything else with 400 "
    "topic_invalid, and entries show their topic in the list, on the entry page, under Your "
    "entries and on the guestbook.",
    "A topic page lists only that topic's entries newest first, the guestbook links to each "
    "topic, and an unknown topic page says there is no such topic and links back to the guestbook.",
    "An empty topic page (thanks) shows no entry cards but says something; after an entry is "
    "submitted with that topic the page lists it.",
    "The guestbook form has a Topic choice with General, Question, Thanks and Idea, General "
    "selected by default, and the chosen topic is stored for the new entry.",
]
ISSUE = (
    "# Topics\n\n- A topic choice on the form\n- Topic pages\n- An empty topic page\n- Unknown\n"
)


def writer_answer(reqs: list[str], covers: list[str] | None = None) -> dict[str, Any]:
    return {
        "scenarios": [{"text": "A topic story."}],
        "statesNone": "the issue names no state",
        "tests": [
            {"requirement": r, "surface": "http", "covers": covers or ["ac-1"],
             "code": "raise SystemExit(0)"}
            for r in reqs
        ],
    }  # fmt: skip


class Scripted:
    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers, self.calls = list(answers), []

    def run(self, call: Any) -> Any:
        from factory_engine.ports import Result

        self.calls.append(call)
        return Result(output=self.answers.pop(0) if len(self.answers) > 1 else self.answers[0])


def writer_env(tmp_path: Path, agent: Scripted, monkeypatch: pytest.MonkeyPatch) -> Any:
    from factory_engine.stepkit.fake import FakeTasks
    from tests.test_native import call, env

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = make_repo(tmp_path)
    (repo / "changes" / "x").mkdir(parents=True)
    (repo / "changes" / "x" / "ux.md").write_text(REAL_UX)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "plan")
    sha = git(repo, "rev-parse", "HEAD")
    e = env(agent, FakeTasks(), repo, shell=RealShell())
    return e, call("holdout_write", issue=ISSUE, change={"slug": "x", "approved": sha})


def test_real_writer_output_is_not_refused_for_design_states_it_does_not_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Scripted(writer_answer(REAL_REQS))
    e, c = writer_env(tmp_path, agent, monkeypatch)
    res = native.holdout_write(c, e)
    assert res.outcome == "written" and res.output["written"] == 4  # tests kept, never zero
    assert len(agent.calls) == 2  # asked once more with the exact gap
    assert "no executable test shows the design state(s)" in agent.calls[1].correction
    flagged = res.output["flagged"]
    assert (
        "hidden checks: no executable test shows the design state Guestbook `/guestbook` / empty"
        in flagged
    )
    # a state the table says is not shown has nothing to test; a qualifier is no part of the name
    assert not any("loading" in f for f in flagged)
    assert not any("unknown topic" in f for f in flagged)  # a test names it: covered


def test_a_writer_that_names_the_states_has_nothing_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reqs = [
        *REAL_REQS,
        "On the guestbook page the default state shows the Topic form.",
        "On the guestbook page the empty state says there are no entries.",
        "On the guestbook page the form error shows the topic message.",
        "On the topic page the unknown topic state says there is no such topic.",
    ]
    agent = Scripted(writer_answer(reqs))
    e, c = writer_env(tmp_path, agent, monkeypatch)
    res = native.holdout_write(c, e)
    assert (
        res.outcome == "written" and res.output.get("flagged", []) == [] and len(agent.calls) == 1
    )


def test_a_refused_answer_keeps_the_tests_that_pass_and_flags_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = writer_answer(REAL_REQS)
    bad["tests"][0]["covers"] = ["ac-99"]  # one test names an id the issue lacks
    agent = Scripted(bad)
    e, c = writer_env(tmp_path, agent, monkeypatch)
    res = native.holdout_write(c, e)
    assert res.outcome == "written" and res.output["written"] == 3
    assert any("refused" in f and "kept 3 of 4" in f for f in res.output["flagged"])
    assert "ac-99" in agent.calls[1].correction  # the retry got the exact reason


def test_a_writer_with_nothing_usable_is_refused_with_its_full_reason_in_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = Scripted(writer_answer(REAL_REQS, covers=["ac-99"]))
    e, c = writer_env(tmp_path, agent, monkeypatch)
    res = native.holdout_write(c, e)
    assert res.outcome == "refused" and "ac-99" in res.log and "refusal:" in res.log


def test_the_flagged_gaps_reach_the_pr_without_a_veto() -> None:
    from factory_engine.stepkit import publish

    ins = {"holdoutFlagged": ["hidden checks: no executable test shows the design state X"]}
    assert not publish.vetoed(ins)


def test_a_bug_test_that_errors_on_the_base_for_a_setup_reason_is_a_gap(tmp_path: Path) -> None:
    repo, env = bug_repo(tmp_path, expect=2)
    (repo / "tests" / "test_bug.py").write_text("import not_a_real_module\n")
    git(repo, "commit", "-qam", "import error")
    m = {"tasks": [{"id": "T1", "check": "python3 tests/test_bug.py"}]}
    assert "wrong reason" in native.bug_gap(env, repo, m)
