"""`factory plan`: an issue to a committed change folder, with a fake agent and the real checks.

The fake stands in for the planner only. The prepare and eval scripts run for real in child
processes, so the commit, the plan checks and the holdout store are the shipped ones.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import cli_go, cli_plan
from factory_engine.agents.port import plan as agent_plan
from factory_engine.cli import main
from factory_engine.context import RunContext
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.ports import Result, StepCall
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker

SLUG = "saved-search-reload"
SECRET = "SCENARIO-SENTINEL-4417"
RULE = "Keep every module small and tested."
BLOCK: dict[str, Any] = {
    "change": SLUG, "base": "main", "kind": "bug", "requirements": ["req-1"],
    "setup": "none: the fixture installs nothing",
    "milestones": [{
        "id": "M1", "layer": "backend", "covers": ["req-1"], "decision4": "undo",
        "tasks": [{"id": "T1", "covers": ["req-1"], "files": ["src/auth/app.py"],  # a high tier path
                   "check": "run-the-test", "needs": [],
                   "rules": [{"source": "AGENTS.md", "rule": RULE}]}],
    }],
}  # fmt: skip
ISSUE = "# Saved search loses its filters\n\nAfter a reload the auth session drops the filters.\n"  # names auth: heavy
LIGHT_ISSUE = "# Saved search loses its filters\n\nAfter a reload the filters are gone.\n"


def good(**changes: Any) -> dict[str, Any]:
    block = copy.deepcopy(BLOCK)
    out: dict[str, Any] = {
        "documents": {
            "intent": "# Intent\n\n## Outcome\n- outcome-1: filters survive a reload\n\n"
                      "## Open questions\nNone.\n",
            "delta": "# delta\n### ADDED Requirements\n"
                     "- req-1: When the page reloads, the system shall keep the filters. [outcome-1]\n",
            "plan": f"# Plan: {SLUG}\n\n## Outcome\nFilters survive a reload (req-1).\n\n"
                    f"```json factory\n{json.dumps(block)}\n```\n",
        },
        "assumptions": ["the filters are kept in the URL"],
        "questions": [],
        "scenarios": [{"milestone": "M1", "covers": ["req-1"],
                       "text": f"Save a search with a filter, reload, see the filter. {SECRET}"}],
    }  # fmt: skip
    out.update(changes)
    return out


def with_plan(out: dict[str, Any], mutate: Any) -> dict[str, Any]:
    block = copy.deepcopy(BLOCK)
    mutate(block)
    out["documents"]["plan"] = f"# Plan\n\n```json factory\n{json.dumps(block)}\n```\n"
    return out


class FakeAgent:
    """Answers the planner with the next scripted output; keeps every call."""

    def __init__(self, *outputs: dict[str, Any]) -> None:
        self.outputs = list(outputs)
        self.calls: list[StepCall] = []

    def run(self, call: StepCall) -> Result:
        self.calls.append(call)
        return Result(output=self.outputs.pop(0), log="planned")


def git(repo: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv(cli_plan.EVAL_ENV, raising=False)
    return h


@pytest.fixture
def repo(tmp_path: Path, home: Path) -> Path:
    r = tmp_path / "app"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "ARCHITECTURE.md").write_text("# Architecture\n")
    (r / "AGENTS.md").write_text(f"# Rules\n\n- {RULE}\n")
    (r / "src").mkdir()
    (r / "src" / "app.py").write_text("x = 1\n")
    git(r, "add", "-A")
    git(r, "commit", "-qm", "base")
    return r


@pytest.fixture
def defs():  # type: ignore[no-untyped-def]
    return load_stepdefs(SHIPPED / "steps")


@pytest.fixture
def issue(tmp_path: Path) -> str:
    f = tmp_path / "issue.md"
    f.write_text(ISSUE)
    return str(f)


def plan(repo: Path, issue: str, defs, agent: FakeAgent, **kw: Any) -> tuple[int, list[str]]:  # type: ignore[no-untyped-def]
    lines: list[str] = []
    code = cli_plan.plan_issue(repo, issue, SLUG, defs, agent=agent, out=lines.append, **kw)
    return code, lines


def store(repo: Path, home: Path) -> Path:
    return home / ".factory" / "scenarios" / repo.name / SLUG


def branches(repo: Path) -> list[str]:
    return git(repo, "branch", "--list", "plan/*").split()


# ---- the good plan ----


def test_a_good_plan_is_committed_on_its_branch_and_printed_for_approval(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    agent = FakeAgent(good())
    code, lines = plan(repo, issue, defs, agent)
    assert code == 0 and len(agent.calls) == 1
    call = agent.calls[0]
    assert call.role == "planner" and call.inputs["slug"] == SLUG
    assert "Saved search loses its filters" in call.inputs["issue"]
    assert "AGENTS.md" in call.inputs["standards"] and call.inputs["nextRequirement"] == 1

    sha = git(repo, "rev-parse", f"plan/{SLUG}")
    checkout = repo / ".factory" / "plans" / SLUG
    for name in ("intent.md", "delta.md", "plan.md"):
        assert git(repo, "show", f"plan/{SLUG}:changes/{SLUG}/{name}")
    assert git(checkout, "status", "--porcelain") == ""
    assert lines[-1] == f"factory go changes/{SLUG} --repo {checkout} --approved {sha}"
    assert "approve it by running:" in lines and "- the filters are kept in the URL" in lines
    assert "1 milestone(s), 1 task(s), 1 hidden scenario(s)" in lines[1]
    assert git(repo, "rev-parse", "HEAD") != sha and GitRefStore(repo, SLUG).load() is None


def test_the_planners_adr_files_and_their_index_are_in_the_plan_commit(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    from tests.test_adr import GOOD

    adr = {"path": "docs/adr/0007-use-a-queue.md", "text": GOOD}
    code, _ = plan(repo, issue, defs, FakeAgent(good(adrs=[adr])))
    assert code == 0
    assert "Use a queue" in git(repo, "show", f"plan/{SLUG}:docs/adr/0007-use-a-queue.md")
    assert "0007" in git(repo, "show", f"plan/{SLUG}:docs/adr/README.md")


def test_the_printed_go_line_runs(repo: Path, home: Path, issue: str, defs) -> None:  # type: ignore[no-untyped-def]
    plan(repo, issue, defs, FakeAgent(good()))
    sha = git(repo, "rev-parse", f"plan/{SLUG}")
    checkout = repo / ".factory" / "plans" / SLUG
    tracker = FakeTracker()
    code = cli_go.go(
        checkout, f"changes/{SLUG}", tracker=tracker, defs=defs, approved=sha, out=lambda _: None
    )
    assert code == 0 and tracker.get("1").state == "ready"


# ---- scenarios stay outside the repo ----


def test_scenarios_go_to_the_store_and_leave_no_trace_in_the_repo(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    plan(repo, issue, defs, FakeAgent(good()))
    files = sorted(store(repo, home).iterdir())
    assert [f.name for f in files] == ["scenario-1.md"]
    text = files[0].read_text()
    assert text.startswith("milestone: M1\ncovers: req-1\n\n") and SECRET in text

    # not in any git object (commits, run records), the working trees or the run's folder
    for path in repo.rglob("*"):
        if path.is_file() and ".git" not in path.parts and "private-logs" not in path.parts:
            assert SECRET not in path.read_text(errors="ignore"), path
    objects = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch-all-objects", "--batch"],
        capture_output=True,
    ).stdout  # fmt: skip
    assert SECRET.encode() not in objects  # --batch prints every object decompressed
    kept = repo / ".factory" / "runs" / f"plan-{SLUG}"
    # planning time stays measurable; the logs stay too, where the guard hides them from builders
    assert sorted(p.name for p in kept.iterdir()) == ["events.jsonl", "private-logs"]
    assert not (kept / "logs").exists()
    assert any(
        json.loads(ln).get("step") == "plan"
        for ln in (kept / "events.jsonl").read_text().splitlines()
    )


def test_the_planner_is_read_only_and_cannot_read_the_store(repo: Path, home: Path) -> None:
    holdout = store(repo, home)
    ctx = RunContext(repo=repo, run_id=f"plan-{SLUG}", worktree=repo, holdouts=holdout)
    call = StepCall("plan", "run", "plan/prompt.md", 1, 1, {}, role="planner")
    p = agent_plan(ctx, call, None, "prompt")
    perms = p.profile["permissions"]  # type: ignore[index]
    assert {"Edit", "Write"} <= set(perms["deny"])
    assert any(str(holdout.resolve()).lstrip("/") in d for d in perms["deny"])
    assert p.argv[p.argv.index("--model") + 1] == "opus"


# ---- the eval refuses a bad plan, once more, then stops ----


def test_a_plan_that_fails_the_plan_check_is_refused_and_asked_again(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    bad = with_plan(good(), lambda b: b["milestones"][0]["tasks"][0].update(covers=["req-9"]))
    agent = FakeAgent(bad, good())
    code, _ = plan(repo, issue, defs, agent)
    assert code == 0 and len(agent.calls) == 2
    assert "PLAN FAIL" in (agent.calls[1].feedback or "")
    assert len(git(repo, "log", "--oneline", f"main..plan/{SLUG}").splitlines()) == 1


def test_a_plan_that_keeps_failing_leaves_nothing_behind(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    bad = with_plan(good(), lambda b: b["milestones"][0]["tasks"][0].update(covers=["req-9"]))
    code, lines = plan(repo, issue, defs, FakeAgent(bad, copy.deepcopy(bad)))
    assert code == 1 and "blocked" in lines[0]
    assert branches(repo) == [] and not (repo / ".factory" / "plans" / SLUG).exists()
    assert not store(repo, home).exists()


def test_every_requirement_needs_a_scenario(repo: Path, home: Path, issue: str, defs) -> None:  # type: ignore[no-untyped-def]
    # a task without `rules` is no refusal here any more: the plan flow's `rules` step assigns them
    none_for_req = good(scenarios=[{"milestone": "M1", "covers": ["req-7"], "text": "x"}])
    agent = FakeAgent(none_for_req, good())
    code, _ = plan(repo, issue, defs, agent)
    assert code == 0
    feedback = agent.calls[1].feedback or ""
    assert "req-7, which is no requirement" in feedback and "req-1 has no scenario" in feedback


def test_a_plan_without_setup_is_refused_and_one_with_it_is_accepted(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    nosetup = with_plan(good(), lambda b: b.pop("setup"))
    agent = FakeAgent(nosetup, good())
    assert plan(repo, issue, defs, agent)[0] == 0
    assert 'the plan has no "setup"' in (agent.calls[1].feedback or "")
    with_cmd = with_plan(good(), lambda b: b.update(setup="pnpm install --frozen-lockfile"))
    git(repo, "worktree", "remove", "--force", str(repo / ".factory" / "plans" / SLUG))
    git(repo, "branch", "-D", f"plan/{SLUG}")
    shutil.rmtree(store(repo, home))
    agent = FakeAgent(with_cmd)
    assert plan(repo, issue, defs, agent)[0] == 0 and len(agent.calls) == 1


# ---- questions ----


def test_open_questions_end_the_step_and_nothing_is_written(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    q = {"question": "Should guests see saved searches?", "readings": ["yes", "no"], "pick": "no",
         "category": "security-risk"}  # fmt: skip
    code, lines = plan(repo, issue, defs, FakeAgent(good(questions=[q])))
    assert code == cli_plan.QUESTIONS_EXIT
    assert "- [security-risk] Should guests see saved searches?" in lines
    assert "  would pick: no" in lines
    assert branches(repo) == [] and not store(repo, home).exists()
    assert not (repo / ".factory" / "plans" / SLUG).exists()
    assert not (repo / "changes").exists()


# ---- the light path: intake picks it, no planner (owner decision 2026-12-13) ----

LIGHT = "approved by tier (light): the PR is the approval, owner decision 2026-12-13"


def test_a_normal_issue_has_no_planner_and_goes_straight_to_go(
    repo: Path, home: Path, tmp_path: Path, defs, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    tracker = FakeTracker()
    monkeypatch.setattr(cli_go, "open_tracker", lambda _repo: tracker)
    f = tmp_path / "light.md"
    f.write_text(LIGHT_ISSUE)
    agent = FakeAgent()  # any call would pop from no outputs and fail
    code, lines = plan(repo, str(f), defs, agent)
    assert code == 0 and agent.calls == [] and tracker.get("1").state == "ready"
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.plan["change"]["approvedBy"] == LIGHT
    assert rec.plan["light"] is True and rec.plan["plannedTier"] == "normal"
    assert "After a reload the filters are gone." in rec.plan["issueText"]
    approved = rec.plan["change"]["approved"]
    assert approved == git(repo, "rev-parse", f"plan/{SLUG}")
    files = git(repo, "ls-tree", "--name-only", approved, f"changes/{SLUG}/").split()
    assert sorted(files) == [f"changes/{SLUG}/{n}" for n in ("delta.md", "intent.md", "plan.md")]
    kept = repo / ".factory" / "runs" / f"plan-{SLUG}" / "events.jsonl"
    span = json.loads(kept.read_text().splitlines()[0])
    assert (span["type"], span["step"], span["outcome"]) == ("span.close", "intake", "normal")


def test_intake_names_the_high_tier_kinds_from_the_risk_rules() -> None:
    from factory_engine import light
    from factory_engine.config import DEFAULT_RISK

    pick = lambda text: light.intake(text, DEFAULT_RISK)[0]  # noqa: E731
    assert pick("Add a rate limit to the public endpoint") == "normal"
    for text in ("Rotate the OAuth token", "Add a data migration", "Change the payment flow",
                 "Update the deployment pipeline", "Fix the security headers"):  # fmt: skip
        assert pick(text) == "high", text


def test_a_high_tier_plan_still_waits_for_the_owner(
    repo: Path, home: Path, issue: str, defs, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli_go, "open_tracker", lambda _repo: pytest.fail("GO must not run"))
    code, lines = plan(repo, issue, defs, FakeAgent(good()))
    assert (
        code == 0 and "approve it by running:" in lines and GitRefStore(repo, SLUG).load() is None
    )
    assert LIGHT not in git(repo, "show", f"plan/{SLUG}:changes/{SLUG}/plan.md")


# ---- the eval harness approves ----


def test_then_go_is_refused_without_the_eval_variable_and_before_any_agent_call(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    agent = FakeAgent(good())
    code, _ = plan(repo, issue, defs, agent, then_go=True, env={})
    assert code == 2 and agent.calls == [] and branches(repo) == []
    assert plan(repo, issue, defs, agent, then_go=True, env={cli_plan.EVAL_ENV: "0"})[0] == 2


def test_then_go_with_the_eval_variable_goes_and_records_who_approved(
    repo: Path, home: Path, issue: str, defs, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    tracker = FakeTracker()
    monkeypatch.setattr(cli_go, "open_tracker", lambda _repo: tracker)
    code, _ = plan(repo, issue, defs, FakeAgent(good()), then_go=True, env={cli_plan.EVAL_ENV: "1"})
    assert code == 0 and tracker.get("1").state == "ready"
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None
    assert rec.plan["change"]["approvedBy"] == "approved by the eval harness"
    assert rec.plan["change"]["approved"] == git(repo, "rev-parse", f"plan/{SLUG}")


def test_the_command_refuses_then_go_from_the_command_line(
    repo: Path, issue: str, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["plan", "--issue", issue, "--slug", SLUG, "--repo", str(repo), "--then-go"]
    assert main(argv) == 2
    assert "eval harness only" in capsys.readouterr().err


# ---- preconditions fail before an agent is paid for ----


def test_preconditions(repo: Path, home: Path, issue: str, defs) -> None:  # type: ignore[no-untyped-def]
    agent = FakeAgent(good())
    assert plan(repo, "no-such-file", defs, agent)[0] == 1
    (repo / "ARCHITECTURE.md").unlink()
    git(repo, "commit", "-qam", "drop the map")
    assert plan(repo, issue, defs, agent)[0] == 1
    assert agent.calls == []


# ---- the plan's base is the branch the command ran on, never the agent's guess ----


def committed_base(repo: Path) -> str:
    text = git(repo, "show", f"plan/{SLUG}:changes/{SLUG}/plan.md")
    return str(json.loads(text.split("```json factory\n")[1].split("\n```")[0])["base"])


def test_a_plan_made_on_a_branch_other_than_main_gets_that_branch_as_its_base(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    git(repo, "checkout", "-q", "-b", "eval/v3-f4-base")
    agent = FakeAgent(good())  # the agent wrote "base": "main"
    code, _ = plan(repo, issue, defs, agent)
    assert code == 0 and agent.calls[0].inputs["base"] == "eval/v3-f4-base"
    assert committed_base(repo) == "eval/v3-f4-base"


def test_an_explicit_base_wins_over_the_current_branch(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    git(repo, "branch", "release-9")
    git(repo, "checkout", "-q", "-b", "other")
    code, _ = plan(repo, issue, defs, FakeAgent(good()), base="release-9")
    assert code == 0 and committed_base(repo) == "release-9"


# ---- decide or park, in code (owner rule 2026-12-01) ----

FI3 = {"question": "Should the public endpoint be rate limited?", "category": "other",
       "readings": ["limit it", "leave it"],
       "pick": "None, keep the 201/400 contract as it is"}  # fmt: skip


def test_a_question_outside_the_closed_list_is_decided_and_recorded(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    code, lines = plan(repo, issue, defs, FakeAgent(good(questions=[FI3])))  # the fi3 question
    assert code == 0, lines
    decisions = git(repo, "show", f"plan/{SLUG}:changes/{SLUG}/decisions.md")
    assert "- Should the public endpoint be rate limited? -> None, keep the 201/400" in decisions
    assert any("keep the 201/400" in ln for ln in lines) and "approve it by running:" in lines


def test_without_a_pick_the_first_reading_is_taken(
    repo: Path, home: Path, issue: str, defs
) -> None:  # type: ignore[no-untyped-def]
    q = {**FI3, "pick": ""}
    assert plan(repo, issue, defs, FakeAgent(good(questions=[q])))[0] == 0
    assert "-> limit it" in git(repo, "show", f"plan/{SLUG}:changes/{SLUG}/decisions.md")


@pytest.mark.parametrize(
    "category", ["money", "production-release", "secret", "security-risk", "data-deletion", "scope"]
)
def test_every_category_of_the_closed_list_parks(
    repo: Path, home: Path, issue: str, defs, category: str
) -> None:  # type: ignore[no-untyped-def]
    code, _ = plan(repo, issue, defs, FakeAgent(good(questions=[{**FI3, "category": category}])))
    assert code == cli_plan.QUESTIONS_EXIT and branches(repo) == []
