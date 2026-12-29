"""The native plan checks (port-1x section 3b and 4), ported from the kept cases of 1.x
`test_check_plan.py`: each case commits a change folder to a temp repo and checks that commit."""

from __future__ import annotations

import copy
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factory_engine.plancheck import PlanResult, check_plan

REL = "changes/x/plan.md"
VALID: dict[str, Any] = {
    "base": "main",
    "requirements": ["req-1", "req-2"],
    "milestones": [
        {"id": "M1", "layer": "components", "covers": ["req-1"],
         "tasks": [{"id": "T1", "module": "mod-app", "covers": ["req-1"], "files": ["a.tsx"],
                    "check": "npm test", "needs": []}]},
        {"id": "M2", "layer": "backend", "covers": ["req-2"],
         "tasks": [{"id": "T2", "module": "mod-app", "covers": ["req-2"], "files": ["b.py"],
                    "check": "pytest", "needs": ["T1"]}]},
        {"id": "M3", "layer": "screens", "covers": []},
    ],
}  # fmt: skip
INTENT = "# intent\n- outcome-1: people save a search\n- constraint-1: no change to guests\n"
SECTIONS = (
    "Modules and boundaries", "Interfaces and contracts", "Data model and migrations",
    "Data flow", "Error handling", "Existing code reused", "Rejected alternatives", "ADRs raised",
)  # fmt: skip


def design_note(
    modules: str = "### mod-app: The app\n- paths: `**`\n", reused: str = "- none\n"
) -> str:
    body = "".join(
        f"\n## {h}\n" + (modules if i == 0 else reused if i == 5 else "- none\n")
        for i, h in enumerate(SECTIONS)
    )
    return "# design\n" + body


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


def mutated(fn: Callable[[dict[str, Any]], object]) -> dict[str, Any]:
    plan = copy.deepcopy(VALID)
    fn(plan)
    return plan


def run(
    tmp_path: Path,
    plan: dict[str, Any],
    *,
    delta: str | None = "",
    intent: str | None = INTENT,
    design: str | None = "",
    extra: dict[str, str] | None = None,
) -> PlanResult:
    """Commit `plan` with a delta that lists its requirements (default), intent and design."""
    if not (tmp_path / ".git").exists():
        git(tmp_path, "init", "-q")
    files: dict[str, str | None] = {
        "plan.md": "# Plan\n\n```json factory\n" + json.dumps(plan) + "\n```\n",
        "delta.md": "# delta\n### ADDED Requirements\n"
        + "".join(f"- {r}: When ..., it shall ... [outcome-1]\n" for r in plan["requirements"])
        if delta == ""
        else delta,
        "intent.md": intent,
        "design.md": design_note() if design == "" else design,
    }
    folder = tmp_path / "changes" / "x"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).unlink(missing_ok=True)
        if text is not None:
            (folder / name).write_text(text)
    for rel, text in (extra or {}).items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "plan", "--allow-empty")
    return check_plan(tmp_path, REL, git(tmp_path, "rev-parse", "HEAD"))


def says(res: PlanResult, text: str) -> bool:
    return any(text in e for e in res.errors)


def test_a_valid_plan_passes_and_reports_the_untasked_tail(tmp_path: Path) -> None:
    res = run(tmp_path, VALID)
    assert res.errors == [] and (res.milestones, res.tasks) == (3, 2)
    assert res.next_line.startswith("PLAN-NEXT M3: M3 without tasks")


def test_an_untasked_milestone_in_the_middle_is_refused(tmp_path: Path) -> None:
    def gap(p: dict[str, Any]) -> None:
        p["milestones"][1], p["milestones"][2] = p["milestones"][2], p["milestones"][1]

    res = run(tmp_path, mutated(gap))
    assert says(res, "M3 has no tasks but M2 after it has")


def test_the_plan_is_read_from_the_commit_not_the_working_tree(tmp_path: Path) -> None:
    res = run(tmp_path, VALID)
    (tmp_path / REL).write_text("edited, uncommitted")
    sha = git(tmp_path, "rev-parse", "HEAD")
    assert res.errors == [] and check_plan(tmp_path, REL, sha).errors == []


def test_a_plan_missing_from_the_commit_or_without_a_block_fails(tmp_path: Path) -> None:
    run(tmp_path, VALID)
    assert check_plan(tmp_path, "changes/y/plan.md", "HEAD").errors
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "x")
    (tmp_path / REL).write_text("# no block\n")
    git(tmp_path, "commit", "-qam", "break")
    res = check_plan(tmp_path, REL, "HEAD")
    assert res.errors == ["no json factory block"]


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p["milestones"][2].update(layer="layouts"), "M3 layer layouts goes backwards"),
        (lambda p: p["milestones"][0].update(layer="nope"), "M1 unknown layer 'nope'"),
        (lambda p: p["milestones"][0]["tasks"][0].update(check=" "), "M1/T1 has an empty check"),
        (lambda p: p["milestones"][0]["tasks"][0].update(files=[]), "M1/T1 files must list"),
        (lambda p: p["milestones"][0]["tasks"][0].update(effort="max"), "effort must be low"),
        (lambda p: p["milestones"][0]["tasks"][0].update(model="gpt"), "model must be haiku"),
        (lambda p: p["milestones"][1]["tasks"][0].update(needs="T1"), "M2/T2 needs must be a list"),
        (lambda p: p["milestones"][1].update(needs=["M1"]), "M2 needs is not allowed on a milestone"),
        (lambda p: p["milestones"][2].update(id="M2"), "milestone id M2 is not unique"),
        (lambda p: p["milestones"][0].update(id="X1"), "milestone id 'X1' must look like M<n>"),
        (lambda p: p["milestones"][0].update(ui="yes"), "M1 ui must be true or false"),
        (lambda p: p["requirements"].append("req-3"), "requirement req-3 is covered by no milestone"),
        (lambda p: p["milestones"][0].update(covers=["req-1", "req-2"]), "M1 task coverage"),
        (lambda p: p["milestones"][2].update(covers=["req-9"]), "M3 covers unknown requirement req-9"),
        (lambda p: p.update(requirements=[]), "plan has no requirements"),
        (lambda p: p.update(allowTestEdits=["a.test.ts"]), "move allowTestEdits into the task"),
        (lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits="a"), "allowTestEdits must be a list"),
    ],
)  # fmt: skip
def test_structure_refusals(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], object], message: str
) -> None:
    assert says(run(tmp_path, mutated(mutate)), message)


def test_needs_must_name_a_task_of_an_earlier_milestone(tmp_path: Path) -> None:
    def f(p: dict[str, Any]) -> None:
        p["milestones"][0]["tasks"][0]["needs"] = ["T2"]  # a later milestone
        p["milestones"][1]["tasks"][0]["needs"] = ["T2"]  # itself

    res = run(tmp_path, mutated(f))
    assert says(res, "M1/T1 needs T2") and says(res, "M2/T2 needs T2")


def test_a_file_owned_by_two_tasks_of_one_milestone_is_refused(tmp_path: Path) -> None:
    def f(p: dict[str, Any]) -> None:
        p["milestones"][0]["tasks"].append(
            {"id": "T3", "covers": ["req-1"], "files": ["a.tsx"], "check": "npm test"}
        )

    assert says(run(tmp_path, mutated(f)), "tasks T1 and T3 both own a.tsx")


def test_a_requirement_id_must_look_like_req_n(tmp_path: Path) -> None:
    def f(p: dict[str, Any]) -> None:
        p["requirements"] += ["R9", "guests/R9"]
        p["milestones"][2]["covers"] = ["R9", "guests/R9"]

    res = run(tmp_path, mutated(f))
    assert says(res, "requirement id R9 must look like req-<n>")
    assert says(res, "requirement id guests/R9 must look like req-<n>")


def test_merge_integration_and_hold(tmp_path: Path) -> None:
    for merge in ("auto", "owner"):
        ok = mutated(lambda p, m=merge: p.update(merge=m, integration="integration/v1"))  # type: ignore[misc]
        assert run(tmp_path, ok).errors == []
    assert says(run(tmp_path, mutated(lambda p: p.update(merge="never"))), 'merge must be "auto"')
    for bad in ("main", "", "has space", 3):
        res = run(tmp_path, mutated(lambda p, b=bad: p.update(integration=b)))  # type: ignore[misc]
        assert says(res, "integration must be a branch name different from base")
    assert says(run(tmp_path, mutated(lambda p: p.update(merge="owner"))), "no `integration`")
    assert says(run(tmp_path, mutated(lambda p: p.update(hold="owner restores billing"))), "hold")


def test_the_first_milestone_needs_tasks_unless_continue_on_open(tmp_path: Path) -> None:
    def untasked(p: dict[str, Any]) -> None:
        del p["milestones"][0]["tasks"]
        p["milestones"][0]["covers"] = []
        p["milestones"][1]["tasks"][0]["needs"] = []

    assert says(run(tmp_path, mutated(untasked)), "M1 has no tasks")
    res = run(tmp_path, mutated(lambda p: (untasked(p), p.update(continueOnOpen=True))))
    assert not says(res, "nothing is ready")


# ---- traceability ----


def test_the_delta_must_exist_and_match_the_plan(tmp_path: Path) -> None:
    assert says(run(tmp_path, VALID, delta=None), "missing delta.md")
    delta = (
        "### ADDED Requirements\n- req-1: x [outcome-1]\n"
        "### MODIFIED Requirements\n- req-5: y [constraint-1]\n"
    )
    res = run(tmp_path, VALID, delta=delta)
    assert says(res, "requirement req-2 is not ADDED, MODIFIED or REMOVED in delta.md")
    assert says(res, "delta requirement req-5 is in no plan requirement")


def test_a_removed_requirement_is_buildable_and_subheadings_keep_a_section_open(
    tmp_path: Path,
) -> None:
    removed = "### ADDED Requirements\n- req-1: x [outcome-1]\n### REMOVED Requirements\n- req-2: g [constraint-1]\n"
    assert run(tmp_path, VALID, delta=removed).errors == []
    nested = (
        "## ADDED Requirements\n### Public\n- req-1: x [outcome-1]\n### Guests\n- req-2: y [constraint-1]\n"
        "## Journeys\n- req-9: not a requirement line [outcome-1]\n"
    )
    assert run(tmp_path, VALID, delta=nested).errors == []


def test_intent_must_exist_define_ids_and_be_cited(tmp_path: Path) -> None:
    assert says(run(tmp_path, VALID, intent=None), "missing intent.md")
    assert says(run(tmp_path, VALID, intent="# intent\nnothing\n"), "intent.md defines no ids")
    delta = "### ADDED Requirements\n- req-1: no cite\n- req-2: unknown [outcome-9]\n"
    res = run(tmp_path, VALID, delta=delta)
    assert says(res, "requirement req-1 in delta.md cites no [outcome-<n>]")
    assert says(
        res, "requirement req-2 in delta.md cites outcome-9, which intent.md does not define"
    )
    both = (
        "### ADDED Requirements\n- req-1: ok [outcome-1]\n- req-2: two [constraint-1][outcome-1]\n"
    )
    assert run(tmp_path, VALID, delta=both).errors == []


def test_open_questions_and_needs_clarification_block(tmp_path: Path) -> None:
    open_q = INTENT + "\n## Open questions\n- should guests see it?\n"
    assert says(run(tmp_path, VALID, intent=open_q), "intent.md has an open question")
    none = INTENT + "\n## Open questions\nNone.\n"
    assert run(tmp_path, VALID, intent=none).errors == []
    for empty in (
        "None. Every question was answered in the grill.",
        "None (grilled 9 Dec)",
        "none",
    ):
        text = INTENT + f"\n## Open questions\n{empty}\n"
        assert run(tmp_path, VALID, intent=text).errors == [], empty
    nonempty = INTENT + "\n## Open questions\nNone of the locales are decided.\n"
    assert says(run(tmp_path, VALID, intent=nonempty), "intent.md has an open question")
    unclear = INTENT + "\n- assumed [NEEDS CLARIFICATION: which locale?]\n"
    assert says(run(tmp_path, VALID, intent=unclear), "[NEEDS CLARIFICATION")


def test_a_requirement_naming_an_unowned_file_is_refused(tmp_path: Path) -> None:
    delta = (
        "### ADDED Requirements\n- req-1: shows `src/lib/x.ts` [outcome-1]\n"
        "- req-2: y [outcome-1]\n"
    )
    res = run(tmp_path, VALID, delta=delta)
    assert says(res, "requirement req-1 names src/lib/x.ts, which no task owns")
    owned = mutated(lambda p: p["milestones"][0].update(mayTouch=["src/lib/"]))
    assert run(tmp_path, owned, delta=delta).errors == []
    protected = delta.replace("src/lib/x.ts", "specs/a/b.md")
    assert run(tmp_path, VALID, delta=protected).errors == []


# ---- keys the engine reads ----


def test_may_touch_gap_rounds_and_security_rounds(tmp_path: Path) -> None:
    ok = mutated(
        lambda p: p["milestones"][0].update(
            mayTouch=["src/api/*", "tests/api/"], gapRounds=5, securityRounds=3
        )
    )
    assert run(tmp_path, ok).errors == []
    for bad in (["**/x"], ["*/x"], ["/abs"], ["a/../b"], ["a b"], ["a,b"], [], "src"):
        res = run(tmp_path, mutated(lambda p, b=bad: p["milestones"][0].update(mayTouch=b)))  # type: ignore[misc]
        assert says(res, "M1 mayTouch"), bad
    assert says(
        run(tmp_path, mutated(lambda p: p["milestones"][0].update(gapRounds=6))), "gapRounds"
    )
    assert says(
        run(tmp_path, mutated(lambda p: p["milestones"][0].update(securityRounds=0))),
        "securityRounds",
    )
    assert says(
        run(tmp_path, mutated(lambda p: p["milestones"][0].update(gapRounds=True))), "gapRounds"
    )


def test_guards_need_a_rule_and_exactly_one_rule_test(tmp_path: Path) -> None:
    def guarded(p: dict[str, Any]) -> None:
        p["milestones"][0]["guards"] = ["(from|join)\\(comments\\b"]

    res = run(tmp_path, mutated(guarded))
    assert says(res, "M1 has guards but no rule") and says(res, "exactly one task with")

    def good(p: dict[str, Any]) -> None:
        guarded(p)
        p["milestones"][0]["rule"] = "only the owner reads comments"
        p["milestones"][0]["tasks"][0]["ruleTest"] = True

    assert run(tmp_path, mutated(good)).errors == []
    assert says(
        run(tmp_path, mutated(lambda p: p["milestones"][0].update(guards=["("]))),
        "not a valid pattern",
    )
    assert says(
        run(tmp_path, mutated(lambda p: p["milestones"][0].update(guards=[]))), "non-empty list"
    )


def test_test_changes_are_range_checked(tmp_path: Path) -> None:
    def task(**kw: Any) -> dict[str, Any]:
        return mutated(lambda p: p["milestones"][0]["tasks"][0].update(**kw))

    rename = {
        "file": "a.test.ts",
        "block": "old name",
        "to": "new name",
        "why": "behaviour changed",
    }
    ok = task(allowTestEdits=["a.test.ts"], testChanges=[rename])
    assert run(tmp_path, ok).errors == []
    removal = {"file": "a.test.ts", "block": "old", "remove": True, "why": "gone"}
    assert run(tmp_path, task(allowTestEdits=["a.test.ts"], testChanges=[removal])).errors == []
    for bad, message in (
        ({**rename, "file": "z.test.ts"}, "is not in the task's allowTestEdits"),
        ({**rename, "why": " "}, "why must be a non-empty string"),
        ({**rename, "remove": True}, "exactly one of to and remove"),
        ({**rename, "to": "old  name"}, "same name as block"),
        ({**removal, "remove": False}, "remove must be true"),
        ({**rename, "extra": 1}, "unknown key extra"),
    ):
        res = run(tmp_path, task(allowTestEdits=["a.test.ts"], testChanges=[bad]))
        assert says(res, message), message
    assert says(run(tmp_path, task(testChanges="x")), "testChanges must be a list")


def test_a_test_file_deletion_is_declared_with_deletefile(tmp_path: Path) -> None:
    def task(**kw: Any) -> dict[str, Any]:
        return mutated(lambda p: p["milestones"][0]["tasks"][0].update(**kw))

    gone = {"file": "a.test.ts", "deleteFile": True, "removed": ["lists"], "why": "view is gone"}
    allow = ["a.test.ts"]
    assert run(tmp_path, task(allowTestEdits=allow, testChanges=[gone])).errors == []
    for bad, message in (
        ({**gone, "removed": []}, "removed must list the test cases"),
        ({**gone, "deleteFile": False}, "deleteFile must be true"),
        ({**gone, "block": "x"}, "deleteFile must be true"),
        ({**gone, "why": ""}, "why must be a non-empty string"),
        ({"file": "a.test.ts", "block": "x", "remove": True, "why": "w", "removed": ["x"]},
         "removed belongs to a deleteFile entry"),
    ):  # fmt: skip
        res = run(tmp_path, task(allowTestEdits=allow, testChanges=[bad]))
        assert says(res, message), message
    assert says(run(tmp_path, task(testChanges=[gone])), "is not in the task's allowTestEdits")


def test_a_test_edit_only_task_may_own_no_file(tmp_path: Path) -> None:
    def task(**kw: Any) -> dict[str, Any]:
        return mutated(lambda p: p["milestones"][0]["tasks"][0].update(**kw))

    assert run(tmp_path, task(files=[], allowTestEdits=["a.test.ts"])).errors == []
    assert says(run(tmp_path, task(files=[])), "files must list the paths it owns")


def test_tests_key_refuses_serial_runs(tmp_path: Path) -> None:
    ok = mutated(
        lambda p: p.update(
            tests={
                "related": "vitest related {files}",
                "suites": [{"name": "unit", "cmd": "pnpm test"}],
            }
        )
    )
    assert run(tmp_path, ok).errors == []
    for flag in ("--runInBand", "-j1", "--maxWorkers=1", "--fileParallelism=false"):
        bad = mutated(
            lambda p, f=flag: p.update(tests={"suites": [{"name": "u", "cmd": f"jest {f}"}]})
        )  # type: ignore[misc]
        assert says(run(tmp_path, bad), "switches parallelism off"), flag
    assert says(run(tmp_path, mutated(lambda p: p.update(tests={"related": "vitest"}))), "{files}")
    assert says(run(tmp_path, mutated(lambda p: p.update(tests={"x": 1}))), "unknown key x")


def test_a_suite_names_its_time_and_the_milestones_it_runs_at(tmp_path: Path) -> None:
    def errors(**more: Any) -> list[str]:
        one = {"name": "unit", "cmd": "pnpm test", **more}
        return run(tmp_path, mutated(lambda p: p.update(tests={"suites": [one]}))).errors

    assert errors(timeout=60) == errors(timeout=3600) == errors(milestones=["M1"]) == []
    assert errors(milestones=[]) == []  # at the release only
    for bad in (59, 3601, 0, -1, 900.0, "900", True, None):
        assert any("timeout must be whole seconds" in e for e in errors(timeout=bad)), bad
    for bad in ("M1", [1], None):
        assert any("milestones must be a list" in e for e in errors(milestones=bad)), bad
    assert any("not in this plan: M99" in e for e in errors(milestones=["M1", "M99"]))


def test_checks_ratchet_and_their_suites(tmp_path: Path) -> None:
    suites = [{"name": "check-complexity", "cmd": "c"}, {"name": "check-deps", "cmd": "d"}]
    base = {"tests": {"suites": suites}}
    ok = mutated(
        lambda p: p.update(
            **base,
            checks={
                "complexity": {"tool": "eslint", "max": 8, "was": 9},
                "dependency_rules": [{"from": "ui/*", "may_not_import": "db/*"}],
            },
        )
    )
    assert run(tmp_path, ok).errors == []
    up = mutated(lambda p: p.update(**base, checks={"complexity": {"tool": "t", "max": 11}}))
    assert says(run(tmp_path, up), "only goes down")
    nosuite = mutated(lambda p: p.update(checks={"complexity": {"tool": "t", "max": 5}}))
    assert says(run(tmp_path, nosuite), "needs a suite named check-complexity")
    selfdep = mutated(
        lambda p: p.update(
            **base, checks={"dependency_rules": [{"from": "a", "may_not_import": "a"}]}
        )
    )
    assert says(run(tmp_path, selfdep), "importing itself")
    assert says(run(tmp_path, mutated(lambda p: p.update(checks={}))), "checks must be")


def test_preflight_forms(tmp_path: Path) -> None:
    ok = mutated(
        lambda p: p.update(
            preflight=["command -v node", {"cmd": "gh auth status", "neededBy": ["T1", "release"]}]
        )
    )
    assert run(tmp_path, ok).errors == []
    assert says(
        run(tmp_path, mutated(lambda p: p.update(preflight="npm ci"))), "preflight must be a list"
    )
    assert says(
        run(tmp_path, mutated(lambda p: p.update(preflight=["ok", ""]))), "entry 1 is empty"
    )
    bad = mutated(lambda p: p.update(preflight=[{"cmd": "x", "neededBy": ["soon"]}]))
    assert says(run(tmp_path, bad), "neededBy")


def test_plan_keys_the_engine_reads(tmp_path: Path) -> None:
    ok = mutated(
        lambda p: p.update(
            uxCommands=["npm run ux"],
            hardenerCommands=["npm run lint"],
            releaseBranch="release/x",
            setup="npm ci",
            spend="release-pr",
            continueOnOpen=False,
            protected=["x/*"],
            baselines={"size.txt": "lower-is-better"},
            adrs=["docs/adr/0001-use-a-queue.md"],
        )
    )
    assert run(tmp_path, ok).errors == []
    for key, value, message in (
        ("uxCommands", "npm run ux", "uxCommands must be a list"),
        ("releaseBranch", " ", "releaseBranch must be a non-empty string"),
        ("setup", 3, "setup must be a non-empty string"),
        ("spend", "yes", 'spend must be "none"'),
        ("continueOnOpen", "yes", "continueOnOpen must be true or false"),
        ("protected", [""], "protected must be a list"),
        ("baselines", {"a": "bigger"}, "baselines must map"),
        ("adrs", ["docs/adr/7-x.md"], "adrs must be a list of paths"),
        ("adrs", ["docs/adr/0001-a.md", "docs/adr/0001-a.md"], "lists a path twice"),
    ):
        assert says(run(tmp_path, mutated(lambda p, k=key, v=value: p.update({k: v}))), message), (
            key
        )  # type: ignore[misc]


def test_production_acts_are_refused_wherever_a_command_runs(tmp_path: Path) -> None:
    for where, mutate in {
        "hardenerCommands[0]": lambda p: p.update(hardenerCommands=["fly deploy"]),
        "setup": lambda p: p.update(setup="terraform apply"),
        "M1/T1 check": lambda p: p["milestones"][0]["tasks"][0].update(check="vercel --prod"),
        "preflight[0]": lambda p: p.update(preflight=["gcloud run deploy x"]),
        "tests.suites[0]": lambda p: p.update(
            tests={"suites": [{"name": "s", "cmd": "kubectl apply -f x"}]}
        ),
    }.items():
        assert says(run(tmp_path, mutated(mutate)), f"{where} runs a production act"), where
    custom = mutated(
        lambda p: p.update(production={"patterns": ["ship-it"], "env": []}, setup="ship-it now")
    )
    assert says(run(tmp_path, custom), "setup runs a production act (ship-it)")
    assert says(
        run(tmp_path, mutated(lambda p: p.update(production={"patterns": ["("]}))),
        "not a valid regex",
    )
    assert says(run(tmp_path, mutated(lambda p: p.update(production="x"))), "production must be")


# ---- design.md ----


def test_design_note_sections_modules_and_task_modules(tmp_path: Path) -> None:
    assert run(tmp_path, VALID).errors == []
    assert says(
        run(tmp_path, VALID, design=design_note().replace("## Data flow", "## Flow")),
        "no `## Data flow` section",
    )
    empty = design_note().replace("## Error handling\n- none\n", "## Error handling\n")
    assert says(run(tmp_path, VALID, design=empty), "`## Error handling` is empty")
    assert says(
        run(tmp_path, VALID, design=design_note(modules="no modules\n")), "defines no module"
    )
    assert says(
        run(tmp_path, VALID, design=design_note(modules="### mod-app: A\n")),
        "mod-app has no `- paths:`",
    )
    twice = design_note(
        modules="### mod-app: A\n- paths: `a/**`\n### mod-app: B\n- paths: `b/**`\n"
    )
    assert says(run(tmp_path, VALID, design=twice), "defines module mod-app twice")
    other = mutated(lambda p: p["milestones"][0]["tasks"][0].update(module="mod-zzz"))
    assert says(run(tmp_path, other), "names module mod-zzz, which design.md does not define")
    assert says(
        run(tmp_path, mutated(lambda p: p["milestones"][0]["tasks"][0].update(module=3))),
        "module must be a module id",
    )


def test_a_missing_design_note_and_stray_files_are_notes_only(tmp_path: Path) -> None:
    res = run(tmp_path, VALID, design=None)
    assert res.errors == [] and any("missing design.md" in n for n in res.notes)
    narrow = design_note(modules="### mod-app: A\n- paths: `src/**`\n")
    res = run(tmp_path, VALID, design=narrow)
    assert res.errors == [] and any("a.tsx falls in no module" in n for n in res.notes)
    nomodule = mutated(lambda p: p["milestones"][0]["tasks"][0].pop("module"))
    assert any("names no module" in n for n in run(tmp_path, nomodule).notes)


def test_existing_code_reused_must_exist_at_the_commit(tmp_path: Path) -> None:
    note = design_note(reused="- `src/lib/save.ts` and `scripts/`\n")
    assert says(run(tmp_path, VALID, design=note), "src/lib/save.ts, which does not exist")
    extra = {"src/lib/save.ts": "x", "scripts/ci": "x"}
    assert run(tmp_path, VALID, design=note, extra=extra).errors == []


# ---- rules: no rules step, so a plan's `rules` fields are ignored ----

STYLE = "# style\n\n## naming\n\nUse   the one\nword for a thing. Never abbreviate.\n"
RULE_FILES = {"AGENTS.md": "# rules\n", "docs/style.md": STYLE}


def test_a_plan_that_still_carries_rule_fields_loads_whatever_they_say(tmp_path: Path) -> None:
    assert run(tmp_path, VALID, extra=RULE_FILES).errors == []  # code tasks, no `rules`
    for rules in (
        [{"source": "docs/style.md#naming", "rule": "Use the one word for a thing."}],
        [{"source": "docs/missing.md#x", "rule": "never written"}, {"source": "/etc/passwd"}],
        "none:", "skip", "", [], ["AGENTS.md"],
    ):  # fmt: skip
        old = mutated(lambda p, r=rules: p["milestones"][0]["tasks"][0].update(rules=r))  # type: ignore[misc]
        assert run(tmp_path, old, extra=RULE_FILES).errors == [], rules


def test_a_plan_without_setup_only_warns_and_none_with_a_reason_is_a_setup(tmp_path: Path) -> None:
    from factory_engine.plancheck import NO_SETUP, setup_command

    res = run(tmp_path, VALID)
    assert res.errors == [] and NO_SETUP in res.notes
    kept = run(tmp_path, {**VALID, "setup": "pnpm install"})
    assert kept.errors == [] and NO_SETUP not in kept.notes
    assert setup_command({"setup": "None: deploys nothing"}) == ""
    assert setup_command({"setup": "pnpm install"}) == "pnpm install" and setup_command({}) == ""


def test_milestones_that_start_together_are_named_only_with_continue_on_open(
    tmp_path: Path,
) -> None:
    def unordered(p: dict[str, Any]) -> None:
        p["milestones"][1]["tasks"][0]["needs"] = []

    def together(res: PlanResult) -> list[str]:
        return [n for n in res.notes if "start at the same time" in n]

    assert together(run(tmp_path, mutated(unordered))) == []  # array order holds
    parallel = mutated(unordered) | {"continueOnOpen": True}
    parallel["milestones"] = parallel["milestones"][:2]
    assert together(run(tmp_path, parallel)) == []  # not high tier: one session
    parallel["protected"] = ["a.tsx"]
    [note] = together(run(tmp_path, parallel))
    assert note.startswith("milestones M1, M2 start") and "continueOnOpen" in note
    assert together(run(tmp_path, VALID | {"continueOnOpen": True})) == []  # T2 needs T1


def test_a_task_model_that_factory_yaml_overrides_is_noted(tmp_path: Path) -> None:
    def models(p: dict[str, Any]) -> None:
        p["milestones"][0]["tasks"][0]["model"] = "opus"
        p["milestones"][1]["tasks"][0]["model"] = "haiku"

    cfg = {".factory/factory.yaml": "roles:\n  builder: {model: claude-opus-5-6}\n"}
    res = run(tmp_path, mutated(models), extra=cfg)
    [note] = [n for n in res.notes if "roles.builder.model" in n]
    assert "T2 (haiku)" in note and "T1" not in note
    cfg = {".factory/factory.yaml": "roles:\n  builder: {kind: claude}\n"}
    assert not [n for n in run(tmp_path, mutated(models), extra=cfg).notes if "roles." in n]


def test_a_delta_with_no_spec_file_is_noted_with_the_file_it_gets(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    plan = "changes/2026-11-24-saved-searches/plan.md"
    folder = tmp_path / "changes" / "2026-11-24-saved-searches"
    folder.mkdir(parents=True)
    (folder / "plan.md").write_text("# Plan\n\n```json factory\n" + json.dumps(VALID) + "\n```\n")
    (folder / "delta.md").write_text(
        "### ADDED Requirements\n- req-1: a. [outcome-1]\n- req-2: b. [outcome-1]\n"
    )
    (folder / "intent.md").write_text(INTENT)
    (folder / "design.md").write_text(design_note())
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "plan")
    res = check_plan(tmp_path, plan, "HEAD")
    assert res.errors == []
    want = "req-1, req-2: the release writes specs/2026-11/2026-11-24__saved-searches.md"
    assert any(want in n for n in res.notes)


def screens_before_parts() -> dict[str, Any]:
    """The real failure, neutral names: every layer in order, `continueOnOpen`, no `needs`."""

    def milestone(n: int, layer: str, path: str) -> dict[str, Any]:
        task = {"id": f"T{n}", "module": "mod-app", "covers": [f"req-{n}"], "files": [path],
                "check": "npm test", "needs": []}  # fmt: skip
        return {"id": f"M{n}", "layer": layer, "covers": [f"req-{n}"], "risky": False,
                "tasks": [task]}  # fmt: skip

    return {
        "base": "main",
        "continueOnOpen": True,
        "protected": ["src/*"],  # high tier: the milestones are not collapsed into one session
        "requirements": ["req-1", "req-2", "req-3"],
        "milestones": [
            milestone(1, "components", "src/chip.tsx"),
            milestone(2, "backend", "src/api.ts"),
            milestone(3, "screens", "src/screen.tsx"),
        ],
    }


def order_errs(res: PlanResult) -> list[str]:
    return [e for e in res.errors if "can start before" in e or "makes it wait" in e]


def test_screens_that_can_start_before_the_parts_fail_with_no_way_out(tmp_path: Path) -> None:
    plan = screens_before_parts()
    plan["milestones"][2]["startsEarly"] = "we are in a hurry"
    res = run(tmp_path, plan)
    assert "M3 (screens) can start before M1 (components)" in "\n".join(order_errs(res))
    assert "M2 (backend) can start before M1" in "\n".join(order_errs(res))
    assert res.order.startswith("1: M1 (components), M2 (backend), M3 (screens, starts early")


def test_an_ordered_plan_passes_and_a_reason_lets_a_backend_start_early(tmp_path: Path) -> None:
    plan = screens_before_parts()
    plan["milestones"][1]["startsEarly"] = "the api uses no new part"
    plan["milestones"][2]["tasks"][0]["needs"] = ["T1", "T2"]
    res = run(tmp_path, plan)
    assert order_errs(res) == []
    assert res.order.endswith("2: M3 (screens), 1 builder") and ", 2 builders" in res.order


def test_a_run_that_exists_and_a_light_plan_are_not_judged(tmp_path: Path) -> None:
    plan = screens_before_parts()
    run(tmp_path, plan)
    assert order_errs(check_plan(tmp_path, REL, "HEAD", order=False)) == []
    del plan["protected"]
    res = run(tmp_path, plan)
    assert order_errs(res) == [] and "one builder, all tasks in plan order" in res.order
    assert not [n for n in res.notes if "start at the same time" in n]


def test_naming_a_file_another_task_creates_needs_an_order(tmp_path: Path) -> None:
    plan = screens_before_parts()
    plan["milestones"][1]["startsEarly"] = "the api uses no new part"
    screen = plan["milestones"][2]["tasks"][0]
    plan["milestones"][2]["startsEarly"] = "only the parts must come first"
    screen["needs"], screen["check"] = ["T1"], "npm test -- src/api.ts"
    [err] = order_errs(run(tmp_path, plan))
    assert err.startswith("M3/T3 names src/api.ts, which M2/T2 creates") and "needs" in err
    screen["needs"] = ["T1", "T2"]
    assert order_errs(run(tmp_path, plan)) == []
    screen["check"] = "npm test -- src/api.tsx"  # another file: exact paths only
    screen["needs"] = ["T1"]
    assert order_errs(run(tmp_path, plan)) == []
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "api.ts").write_text("x\n")  # it exists at the approved commit
    screen["check"] = "npm test -- src/api.ts"
    assert order_errs(run(tmp_path, plan)) == []


def test_tasks_of_one_milestone_are_not_ordered(tmp_path: Path) -> None:
    plan = screens_before_parts()
    plan["milestones"][1]["startsEarly"] = "the api uses no new part"
    plan["milestones"][2]["tasks"][0]["needs"] = ["T1", "T2"]
    other = {"id": "T4", "module": "mod-app", "covers": ["req-3"], "files": ["src/page.tsx"],
             "check": "npm test -- src/screen.tsx", "needs": ["T1", "T2"]}  # fmt: skip
    plan["milestones"][2]["tasks"].append(other)
    [err] = order_errs(run(tmp_path, plan))
    assert "M3/T4 names src/screen.tsx" in err and "side by side" in err


def test_test_grants_are_read_against_the_file_at_the_approved_commit(tmp_path: Path) -> None:
    def task(**kw: Any) -> dict[str, Any]:
        return mutated(lambda p: p["milestones"][0]["tasks"][0].update(**kw))

    suite = {"a.test.ts": "it('lists', () => {})\nit('sorts', () => {})\n"}
    allow = ["a.test.ts"]
    gone = {"file": "a.test.ts", "deleteFile": True, "removed": ["lists", "sorts"], "why": "gone"}
    plan = task(allowTestEdits=allow, testChanges=[gone])
    assert run(tmp_path, plan, extra=suite).errors == []
    short = {**gone, "removed": ["lists", "nope"]}
    res = run(tmp_path, task(allowTestEdits=allow, testChanges=[short]), extra=suite)
    assert says(res, "removed names blocks a.test.ts does not have: nope")
    assert says(res, "removed leaves out blocks a.test.ts has: sorts")
    assert says(res, "the blocks it has: lists, sorts")
    rename = {"file": "a.test.ts", "block": "lists", "to": "shows", "why": "w"}
    assert run(tmp_path, task(allowTestEdits=allow, testChanges=[rename]), extra=suite).errors == []
    for bad in ({**rename, "block": "missing"}, {**rename, "to": None, "remove": True}):
        bad = {k: v for k, v in {**bad, "block": "missing"}.items() if v is not None}
        res = run(tmp_path, task(allowTestEdits=allow, testChanges=[bad]), extra=suite)
        assert says(res, "'missing' is not a test block the checker can see in a.test.ts")
        assert says(res, "the blocks it sees: lists, sorts")
