import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
SCRIPT = HERE / "check-plan.py"

VALID = {
    "change": "2026-11-24-search", "base": "main", "goalTurns": 12,
    "requirements": ["req-1", "req-2"],
    "milestones": [
        {"id": "M1", "layer": "components", "covers": ["req-1"], "decision4": "undo",
         "tasks": [{"id": "T1", "module": "mod-app", "covers": ["req-1"], "files": ["a.tsx"], "check": "npm test", "needs": []}]},
        {"id": "M2", "layer": "backend", "covers": ["req-2"], "decision4": "undo",
         "tasks": [{"id": "T2", "module": "mod-app", "covers": ["req-2"], "files": ["b.py"], "check": "pytest", "needs": ["T1"]}]},
        {"id": "M3", "layer": "screens", "covers": []},
    ],
}


INTENT = "# intent\n- outcome-1: people save a search\n- constraint-1: no change to guest search\n"


SECTIONS = ("Modules and boundaries", "Interfaces and contracts", "Data model and migrations", "Data flow", "Error handling",
            "Existing code reused", "Rejected alternatives", "ADRs raised")


def design_note(modules="### mod-app: The app\n- paths: `**`\n", reused="- none\n"):
    """A design.md with the eight sections; `modules` is the body of the first one."""
    return "# design\n" + "".join(f"\n## {h}\n" + (modules if h == SECTIONS[0] else reused if h == SECTIONS[5] else "- none\n") for h in SECTIONS)


def write_plan(tmp_path, plan, delta=True, log="", intent=True, design=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "plan.md"
    f.write_text("# Plan\n\n```json factory\n" + json.dumps(plan) + "\n```\n" + log)
    if delta:  # a delta that lists exactly the plan's requirements, each citing an intent id
        (tmp_path / "delta.md").write_text(
            "# delta\n### ADDED Requirements\n" + "".join(f"- {r}: When ..., the system shall ... [outcome-1]\n" for r in plan["requirements"]))
    if intent:
        (tmp_path / "intent.md").write_text(INTENT)
    if design and "kind" not in plan:  # a medium or large change has its design note
        (tmp_path / "design.md").write_text(design if isinstance(design, str) else design_note())
    return f


def run(tmp_path, plan, delta=True, *extra):
    f = write_plan(tmp_path, plan, delta)
    p = subprocess.run([sys.executable, str(SCRIPT), str(f), *extra], capture_output=True, text=True)
    return p.returncode, p.stdout


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def committed(tmp_path):
    """A temp repo whose plan and delta are committed; returns (plan file, sha)."""
    git(tmp_path, "init", "-q")
    sub = tmp_path / "changes" / "x"
    sub.mkdir(parents=True)
    f = write_plan(sub, VALID)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "plan")
    return f, git(tmp_path, "rev-parse", "HEAD")


def approved(f, sha):
    p = subprocess.run([sys.executable, str(SCRIPT), str(f), "--approved", sha], capture_output=True, text=True)
    return p.returncode, p.stdout


def mutated(fn):
    plan = copy.deepcopy(VALID)
    fn(plan)
    return plan


def test_valid(tmp_path):
    code, out = run(tmp_path, VALID)
    assert code == 0 and out.strip() == "PLAN OK 3 milestones 2 tasks"

def test_layer_backwards(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][2].update(layer="layouts")))
    assert code == 1 and "PLAN FAIL M3 layer layouts goes backwards" in out


def test_needs_same_or_later_milestone(tmp_path):
    def f(p):
        p["milestones"][0]["tasks"][0]["needs"] = ["T2"]  # later milestone
        p["milestones"][1]["tasks"][0]["needs"] = ["T2"]  # itself
    code, out = run(tmp_path, mutated(f))
    assert code == 1 and "M1/T1 needs T2" in out and "M2/T2 needs T2" in out


def test_shared_file(tmp_path):
    def f(p):
        p["milestones"][0]["covers"] = ["req-1"]
        p["milestones"][0]["tasks"].append(
            {"id": "T3", "covers": ["req-1"], "files": ["a.tsx"], "check": "npm test", "needs": []})
    code, out = run(tmp_path, mutated(f))
    assert code == 1 and "both own a.tsx" in out


def test_a_file_listed_by_tasks_of_two_milestones_needs_a_needs_path(tmp_path):
    def shared(p, later_needs):
        p["milestones"][1]["tasks"].append({"id": "T9", "covers": ["req-2"], "files": ["a.tsx"], "check": "npm test", "needs": later_needs})
    code, out = run(tmp_path, mutated(lambda p: shared(p, [])))
    assert code == 1 and "M2/T9 and M1/T1 both list a.tsx and T9 does not need T1 (transitively)" in out
    code, out = run(tmp_path / "b", mutated(lambda p: shared(p, ["T1"])))  # a direct needs path
    assert code == 0, out


def test_uncovered_requirement(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p["requirements"].append("req-3")))
    assert code == 1 and "requirement req-3 is covered by no milestone" in out


def test_coverage_mismatch(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0].update(covers=["req-1", "req-2"])))
    assert code == 1 and "M1 task coverage" in out


def test_empty_check(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0]["tasks"][0].update(check=" ")))
    assert code == 1 and "M1/T1 has an empty check" in out


def test_missing_run_fields(tmp_path):
    def f(p):
        del p["base"]
        p["goalTurns"] = 0
        p["change"] = "search"
    code, out = run(tmp_path, mutated(f))
    assert code == 1 and "missing base" in out and "goalTurns must be a positive whole number" in out
    assert "change must be the dated slug" in out


def test_bad_effort(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0]["tasks"][0].update(effort="max")))
    assert code == 1 and "M1/T1 effort must be low, medium or high" in out


def test_merge_and_integration_keys(tmp_path):
    for merge in ("auto", "owner"):
        code, out = run(tmp_path, mutated(lambda p: p.update(merge=merge, integration="integration/v1-beta")))
        assert code == 0 and out.startswith("PLAN OK")
    code, out = run(tmp_path, mutated(lambda p: p.update(merge="never")))
    assert code == 1 and 'merge must be "auto" or "owner"' in out
    for bad in ("main", "", "has space", 3):
        code, out = run(tmp_path, mutated(lambda p: p.update(integration=bad)))
        assert code == 1 and "integration must be a branch name different from base" in out


def test_bare_requirement_id_refused(tmp_path):
    def f(p):
        p["requirements"].append("R9")
        p["requirements"].append("guests/R9")
        p["milestones"][2]["covers"] = ["R9", "guests/R9"]
    code, out = run(tmp_path, mutated(f))
    assert code == 1 and "requirement id R9 must look like req-<n>" in out
    assert "requirement id guests/R9 must look like req-<n> (old form: rewrite it as req-<n>" in out


def test_plan_matches_delta(tmp_path):
    write_plan(tmp_path, VALID, delta=False)
    (tmp_path / "delta.md").write_text(
        "# x: delta, revision 2\n## specs/2026-12/2026-12-20__saved-searches.md\n### ADDED Requirements\n"
        "- req-1: When ..., the system shall ... [outcome-1]\n### MODIFIED Requirements\n"
        "- req-5: (was) ... (now) ... [constraint-1]\n")
    p = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "plan.md")], capture_output=True, text=True)
    out = p.stdout
    assert p.returncode == 1
    assert "requirement req-2 is not ADDED, MODIFIED or REMOVED in delta.md" in out
    assert "delta requirement req-5 is in no plan requirement" in out


def test_removed_requirement_is_buildable(tmp_path):
    write_plan(tmp_path, VALID, delta=False)
    (tmp_path / "delta.md").write_text(
        "### ADDED Requirements\n- req-1: x [outcome-1]\n### REMOVED Requirements\n- req-2: gone. [constraint-1]\n")
    p = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "plan.md")], capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.startswith("PLAN OK")


def test_subheadings_keep_the_section_open(tmp_path):
    write_plan(tmp_path, VALID, delta=False)
    (tmp_path / "delta.md").write_text(
        "## ADDED Requirements\n### Public site\n- req-1: x [outcome-1]\n### Guests\n- req-2: y [constraint-1]\n"
        "## Journeys\n- req-9: not a requirement line [outcome-1]\n")
    p = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "plan.md")], capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.startswith("PLAN OK"), p.stdout


def test_missing_delta(tmp_path):
    code, out = run(tmp_path, VALID, delta=False)
    assert code == 1 and "PLAN FAIL missing delta.md next to the plan" in out


def test_approved_unchanged_and_log_edit_pass(tmp_path):
    f, sha = committed(tmp_path)
    assert approved(f, sha)[0] == 0
    f.write_text(f.read_text() + "\n## Progress\n- M1 done\n")
    code, out = approved(f, sha)
    assert code == 0 and out.startswith("PLAN OK")


def test_approved_changed_block_fails(tmp_path):
    f, sha = committed(tmp_path)
    f.write_text(f.read_text().replace('"goalTurns": 12', '"goalTurns": 13'))
    code, out = approved(f, sha)
    assert code == 1 and f"PLAN FAIL plan.md changed since approved {sha}: owner approves a new revision" in out


def test_approved_changed_delta_fails(tmp_path):
    f, sha = committed(tmp_path)
    d = f.parent / "delta.md"
    d.write_text(d.read_text() + "\n")
    code, out = approved(f, sha)
    assert code == 1 and f"PLAN FAIL delta.md changed since approved {sha}: owner approves a new revision" in out


def test_approved_intent_changed_fails(tmp_path):
    f, sha = committed(tmp_path)
    (f.parent / "intent.md").write_text(INTENT + "- outcome-2: more\n")
    code, out = approved(f, sha)
    assert code == 1 and f"PLAN FAIL intent.md changed since approved {sha}" in out


def test_approved_bad_sha_fails(tmp_path):
    f, _ = committed(tmp_path)
    code, out = approved(f, "deadbeef")
    assert code == 1 and "PLAN FAIL approved deadbeef is not a commit" in out


def test_new_keys_valid(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p.update(
        hold="owner restores billing", setup="npm ci", preflight=["command -v squawk"], deployOnMerge=True)))
    assert code == 0 and out.startswith("PLAN OK")


def test_new_keys_wrong_types(tmp_path):
    def f(p):
        p.update(hold=" ", setup=3, preflight=["ok", ""], deployOnMerge="yes")
    code, out = run(tmp_path, mutated(f))
    assert "hold must be a non-empty string" in out and "setup must be a non-empty string" in out
    assert "preflight must be a list of non-empty strings" in out and "deployOnMerge must be true or false" in out
    code, out = run(tmp_path, mutated(lambda p: p.update(preflight="npm ci")))
    assert "preflight must be a list of non-empty strings" in out


def test_product_is_an_optional_non_empty_string(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p.update(product="Acme")))
    assert code == 0 and out.startswith("PLAN OK")
    code, out = run(tmp_path, mutated(lambda p: p.update(product=" ")))
    assert code != 0 and "product must be a non-empty string" in out


def test_engine_keys_are_optional_and_checked(tmp_path):
    ok = mutated(lambda p: p.update(uxCommands=["npm run ux"], hardenerCommands=["npm run lint"], releaseBranch="release/x"))
    code, out = run(tmp_path, ok)
    assert code == 0 and out.startswith("PLAN OK")
    code, out = run(tmp_path, mutated(lambda p: p.update(uxCommands="npm run ux")))
    assert code != 0 and "uxCommands must be a list of non-empty strings" in out
    code, out = run(tmp_path, mutated(lambda p: p.update(hardenerCommands=["fly deploy"])))
    assert code != 0 and "hardenerCommands[0] runs a production act" in out
    code, out = run(tmp_path, mutated(lambda p: p.update(releaseBranch=" ")))
    assert code != 0 and "releaseBranch must be a non-empty string" in out
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0].update(ui="yes")))
    assert code != 0 and "M1 ui must be true or false" in out


def one_task_plan(**extra):
    return {"change": "2026-11-24-fix", "base": "main", "goalTurns": 5, "requirements": ["req-1"],
            "milestones": [{"id": "M1", "layer": "rest", "covers": ["req-1"], "decision4": "undo",
                            "tasks": [{"id": "T1", "covers": ["req-1"], "files": ["a.py"], "check": "pytest"}]}], **extra}


def test_kind(tmp_path):
    for kind in ("bug", "feature"):
        code, out = run(tmp_path, one_task_plan(kind=kind))
        assert code == 0, out
    code, out = run(tmp_path, one_task_plan(kind="chore"))
    assert 'kind must be "bug" or "feature"' in out
    code, out = run(tmp_path, mutated(lambda p: p.update(kind="bug")))
    assert "kind bug needs exactly one milestone with one task and at most 3 requirements" in out
    big = one_task_plan(kind="feature")
    big["requirements"] = [f"fix/R{i}" for i in range(1, 5)]
    big["milestones"][0]["covers"] = big["milestones"][0]["tasks"][0]["covers"] = big["requirements"]
    code, out = run(tmp_path, big)
    assert "at most 3 requirements" in out


def test_allow_test_edits_moved(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p.update(allowTestEdits=["a.test.ts"])))
    assert code == 1 and "PLAN FAIL move allowTestEdits into the task that edits them" in out
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits=["a.test.ts"])))
    assert code == 0
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits="a.test.ts")))
    assert "M1/T1 allowTestEdits must be a list of strings" in out


def test_milestone_needs_duplicates_and_task_needs_type(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][1].update(needs=["M1"])))
    assert "M2 needs is not allowed on a milestone" in out
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][2].update(id="M2")))
    assert "milestone id M2 is not unique" in out
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][1]["tasks"][0].update(needs="T1")))
    assert "M2/T2 needs must be a list" in out


def test_missing_intent(tmp_path):
    f = write_plan(tmp_path, VALID, intent=False)
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    assert p.returncode == 1 and "PLAN FAIL missing intent.md next to the plan" in p.stdout


def test_delta_requirement_must_cite_a_defined_intent_id(tmp_path):
    f = write_plan(tmp_path, VALID)
    d = f.parent / "delta.md"
    d.write_text("### ADDED Requirements\n- req-1: no citation\n- req-2: unknown [outcome-9]\n")
    out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
    assert "PLAN FAIL requirement req-1 in delta.md cites no [outcome-<n>] or [constraint-<n>]" in out
    assert "PLAN FAIL requirement req-2 in delta.md cites outcome-9, which intent.md does not define" in out
    d.write_text("### ADDED Requirements\n- req-1: ok [outcome-1]\n- req-2: both [constraint-1][outcome-1]\n")
    out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
    assert out.startswith("PLAN OK")


def test_intent_without_ids_fails(tmp_path):
    f = write_plan(tmp_path, VALID)
    (f.parent / "intent.md").write_text("# intent\noutcome-1 people save a search\n")
    out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
    assert "intent.md defines no ids" in out and "cites outcome-1, which intent.md does not define" in out


def test_open_clarification_fails(tmp_path):
    for name in ("intent.md", "delta.md"):
        f = write_plan(tmp_path, VALID)
        p = f.parent / name
        p.write_text(p.read_text() + "- [NEEDS CLARIFICATION: who may share?]\n")
        out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
        assert f"PLAN FAIL {name} still has [NEEDS CLARIFICATION" in out


def risky(**surface):
    def f(p):
        p["milestones"][1]["risky"] = True
        if surface:
            p["milestones"][1].update(surface)
    return mutated(f)


GOOD_SURFACE = [{"exposure": "list endpoint", "requirement": "req-2", "scenario": "guest-reads-list"}]


def test_risky_milestone_with_tasks_needs_surface(tmp_path):
    code, out = run(tmp_path, risky())
    assert code == 1 and "PLAN FAIL M2 surface is required on a risky milestone" in out
    code, out = run(tmp_path, risky(surface=[]))
    assert "M2 surface is required" in out
    code, out = run(tmp_path, risky(surface=GOOD_SURFACE))
    assert code == 0, out
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][2].update(risky=True)))  # no tasks yet: not required
    assert code == 0, out


def test_surface_entries(tmp_path):
    ok = {"exposure": "x", "requirement": "req-2"}
    cases = {
        "needs a non-empty exposure": {**ok, "exposure": " ", "scenario": "s"},
        "needs a non-empty requirement": {**ok, "requirement": "", "scenario": "s"},
        "requirement req-1 is not in M2 covers": {**ok, "requirement": "req-1", "scenario": "s"},
        "needs a non-empty scenario, or deferred": {**ok, "scenario": " "},
        "deferred needs a non-empty reason and probe": {**ok, "deferred": {"reason": "later", "probe": ""}},
    }
    for text, entry in cases.items():
        code, out = run(tmp_path, risky(surface=[entry]))
        assert code == 1 and f"M2 surface[0] {text}" in out, (text, out)
    code, out = run(tmp_path, risky(surface=[{**ok, "deferred": {"reason": "no staging", "probe": "curl -I /x showed 404"}}]))
    assert code == 0, out


def test_milestone_deferred(tmp_path):
    good = [{"item": "rate limit", "reason": "needs gateway", "probe": "curl /x showed 200 without limit"}]
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0].update(deferred=good)))
    assert code == 0, out
    for bad in ([{"item": "a", "reason": "b", "probe": " "}], [{"item": "a", "reason": "b"}], ["x"]):
        code, out = run(tmp_path, mutated(lambda p: p["milestones"][0].update(deferred=bad)))
        assert code == 1 and "M1 deferred[0] needs a non-empty item, reason and probe" in out
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][0].update(deferred="later")))
    assert "M1 deferred must be a list" in out


def test_a_plan_needs_a_requirement_and_a_kind_task_must_cover_one(tmp_path):
    empty = one_task_plan(kind="bug")
    empty["requirements"] = empty["milestones"][0]["covers"] = empty["milestones"][0]["tasks"][0]["covers"] = []
    code, out = run(tmp_path / "a", empty)
    assert code == 1 and "PLAN FAIL plan has no requirements" in out
    plan = one_task_plan(kind="feature")
    plan["milestones"][0]["tasks"][0]["covers"] = []
    code, out = run(tmp_path / "b", plan)
    assert code == 1 and "PLAN FAIL M1/T1 covers no requirement" in out
    plan.pop("kind")  # without kind a task that covers nothing stays allowed
    code, out = run(tmp_path / "c", plan)
    assert "covers no requirement" not in out


def test_delta_ids_count_only_under_added_modified_removed(tmp_path):
    f = write_plan(tmp_path, VALID, delta=False)
    d = tmp_path / "delta.md"
    d.write_text("### ADDED Requirements\n- req-1: x [outcome-1]\n## Out of scope\n- req-2: not built [constraint-1]\n"
                 "- req-7: also not built [constraint-1]\n")
    out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
    assert "PLAN FAIL requirement req-2 is not ADDED, MODIFIED or REMOVED in delta.md" in out
    assert "req-7" not in out  # an id outside the three headings is not a delta requirement
    d.write_text("## ADDED\n- req-1: x [outcome-1]\n#### REMOVED Requirements\n- req-2: gone [constraint-1]\n")
    out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
    assert out.startswith("PLAN OK")


def test_duplicate_delta_id_fails(tmp_path):
    f = write_plan(tmp_path, VALID)
    d = f.parent / "delta.md"
    d.write_text(d.read_text() + "### MODIFIED Requirements\n- req-1: again [outcome-1]\n")
    out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
    assert "PLAN FAIL delta requirement req-1 is listed more than once in delta.md" in out


def test_approved_plan_prose_before_the_block_is_pinned(tmp_path):
    f, sha = committed(tmp_path)
    text = f.read_text()
    f.write_text(text.replace("# Plan\n", "# Plan\n\nOwner decision: unlimited saved searches.\n", 1))
    code, out = approved(f, sha)
    assert code == 1 and f"PLAN FAIL plan.md changed since approved {sha}" in out
    f.write_text(text + "\nOwner decision: changed after the block, a progress note\n")
    assert approved(f, sha)[0] == 0


def run_all(tmp_path, plan):
    f = write_plan(tmp_path, plan)
    p = subprocess.run([sys.executable, str(SCRIPT), str(f), "--all"], capture_output=True, text=True)
    return p.returncode, p.stdout


def test_all_runs_the_ready_prefix_and_needs_no_hold_without_integration(tmp_path):
    code, out = run_all(tmp_path / "a", VALID)  # M3 has no tasks: M1..M2 are ready
    assert code == 0 and out.splitlines() == ["PLAN OK 3 milestones 2 tasks", "PLAN-NEXT M3: M3 without tasks; --all runs M1..M2"], out
    code, out = run(tmp_path / "a2", VALID)  # without --all no PLAN-NEXT line
    assert code == 0 and out.strip() == "PLAN OK 3 milestones 2 tasks"
    detailed = mutated(lambda p: p["milestones"][2].update(
        covers=[], decision4="undo", tasks=[{"id": "T3", "module": "mod-app", "covers": [], "files": ["c.py"], "check": "pytest", "needs": ["T2"]}]))
    code, out = run_all(tmp_path / "b", detailed)
    assert code == 0 and out.strip() == "PLAN OK 3 milestones 3 tasks", out
    code, out = run_all(tmp_path / "c", {**detailed, "hold": "owner restores billing"})
    assert code == 1 and "PLAN FAIL --all cannot run with a hold and no `integration`: M1 stops at the hold" in out
    code, out = run_all(tmp_path / "e", {**detailed, "hold": "owner restores billing", "integration": "integration/x"})
    assert code == 0 and out.startswith("PLAN OK"), out


def test_all_fails_when_the_first_milestone_has_no_tasks(tmp_path):
    first_open = mutated(lambda p: p["milestones"][0].pop("tasks"))
    code, out = run_all(tmp_path / "a", first_open)
    assert code == 1 and "PLAN FAIL M1 has no tasks: nothing is ready" in out and "PLAN OK" not in out


def test_ready_prefix_stops_at_the_first_untasked_milestone():
    spec = importlib.util.spec_from_file_location("check_plan", SCRIPT)
    cp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cp)
    plan = mutated(lambda p: p["milestones"].append({"id": "M4", "layer": "screens", "covers": [], "tasks": [{"id": "T4", "covers": [], "files": ["d.py"], "check": "x", "needs": []}]}))
    ready, rest = cp.ready_prefix(plan)
    assert [m["id"] for m in ready] == ["M1", "M2"] and [m["id"] for m in rest] == ["M3", "M4"]
    assert cp.untasked(plan) == ["M3"] and cp.next_line(plan) == "PLAN-NEXT M3: M3 without tasks; --all runs M1..M2"


def out_of(f):
    return subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout


def test_old_forms_are_refused_with_a_rewrite_hint(tmp_path):
    f = write_plan(tmp_path, VALID)
    (f.parent / "delta.md").write_text("### ADDED Requirements\n- guests/R1: old id [I1]\n- req-2: old cite [C1]\n")
    (f.parent / "intent.md").write_text("# intent\n- I1: people save a search\n- C1: guests keep today's search\n")
    out = out_of(f)
    assert "intent.md defines no ids" in out and "old `- I1:` form found" in out
    assert "delta requirement guests/R1 uses the old <spec>/R<n> id" in out
    assert "requirement req-2 in delta.md cites an old [I<n>] or [C<n>] id" in out
    assert out.count("rewrite it as req-<n>, outcome-<n> or constraint-<n> by hand") >= 3


def test_duplicate_requirement_number_fails(tmp_path):
    f = write_plan(tmp_path, VALID)
    d = f.parent / "delta.md"
    d.write_text(d.read_text() + "### REMOVED Requirements\n- req-2: gone [constraint-1]\n")
    assert "delta requirement req-2 is listed more than once in delta.md: requirement numbers are unique" in out_of(f)


def plan_with_prose(tmp_path, prose, intent=None):
    f = write_plan(tmp_path, VALID)
    f.write_text(f.read_text().replace("# Plan\n", "# Plan\n\n" + prose + "\n", 1))
    if intent is not None:
        (f.parent / "intent.md").write_text(intent)
    return f


def test_bare_id_in_plan_prose_fails_and_explainer_passes(tmp_path):
    out = out_of(plan_with_prose(tmp_path / "a", "Covers req-1 and more."))
    assert "PLAN FAIL plan.md:3 bare id req-1" in out and "(req-1)" in out
    out = out_of(plan_with_prose(tmp_path / "b", "Covers req-1."))  # one word before the id is not an explainer
    assert "bare id req-1" in out
    out = out_of(plan_with_prose(tmp_path / "c", "guests see their items (req-1)"))
    assert out.startswith("PLAN OK"), out
    out = out_of(plan_with_prose(tmp_path / "d", "guests see items (req-1, req-2) and mail (req-2) too"))
    assert out.startswith("PLAN OK"), out
    out = out_of(plan_with_prose(tmp_path / "e", "see (req-1) for the rule"))  # only one word before the parenthesis
    assert "bare id req-1" in out


def test_explainer_check_exemptions(tmp_path):
    prose = "## Journey journey-1 heading\n```\nreq-1 in fenced code\n```\n- req-7: defines the id\nitems stay private [outcome-1] here"
    assert out_of(plan_with_prose(tmp_path / "a", prose)).startswith("PLAN OK")
    f = write_plan(tmp_path / "b", VALID)  # the json block and the log after it are not checked
    f.write_text(f.read_text() + "\n- done req-1 and req-2 without explainers\n")
    assert out_of(f).startswith("PLAN OK")


def test_bare_id_in_intent_prose_fails(tmp_path):
    bad = plan_with_prose(tmp_path / "a", "x", intent="# intent\n- outcome-1: people save a search\n- constraint-1: no change\nSee adr-7 for why.\n")
    assert "PLAN FAIL intent.md:4 bare id adr-7" in out_of(bad)
    ok = plan_with_prose(tmp_path / "b", "x", intent="# intent\n- outcome-1: people save a search\n- constraint-1: no change\nWe store rows in one table (adr-7).\n")
    assert out_of(ok).startswith("PLAN OK")


def test_no_block(tmp_path):
    f = tmp_path / "plan.md"
    f.write_text("# no block\n")
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    assert p.returncode == 1 and "PLAN FAIL" in p.stdout


def test_task_model_and_milestone_verifier(tmp_path):
    def ok(p):
        p["milestones"][0]["tasks"][0].update(model="haiku", effort="high")
        p["milestones"][0]["verifier"] = {"model": "sonnet", "effort": "medium"}
    assert run(tmp_path / "a", mutated(ok))[0] == 0
    code, out = run(tmp_path / "b", mutated(lambda p: p["milestones"][0]["tasks"][0].update(model="gpt")))
    assert code == 1 and "M1/T1 model must be haiku, sonnet or opus" in out
    code, out = run(tmp_path / "c", mutated(lambda p: p["milestones"][0].update(verifier={"model": "haiku"})))
    assert code == 1 and "M1 verifier must be" in out
    code, out = run(tmp_path / "d", mutated(lambda p: p["milestones"][0].update(verifier={"effort": "low"})))
    assert code == 1 and "M1 verifier must be" in out


PAT = r"(from|join)\(comments\b"


def guarded(tmp_path, files=None, guards=(PAT,), track=True, **ms):
    """A temp git repo with source files that read the guarded table; returns (exit code, output)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    git(tmp_path, "init", "-q")
    files = files or {"api/leak.py": "db.from(comments)\n"}
    for name, body in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(body)
    (tmp_path / "changes").mkdir()
    def setup(p):
        if "tasks" not in ms:  # the default milestone's own task is its rule test
            p["milestones"][1]["tasks"][0]["ruleTest"] = True
        p["milestones"][1].update(**{"guards": list(guards), "rule": "only members read comments", **ms})
    p = mutated(setup)
    f = write_plan(tmp_path / "changes" / "x", p)
    git(tmp_path, "add", "-A" if track else "changes")
    r = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    return r.returncode, r.stdout


def task(files=(), edits=()):
    return [{"id": "T2", "module": "mod-app", "covers": ["req-2"], "files": ["b.py", *files], "check": "pytest", "needs": ["T1"], "allowTestEdits": list(edits), "ruleTest": True}]


def test_guard_pattern_matches_reads_not_bare_name(tmp_path):
    files = {"api/leak.py": "db.from(comments)\n", "api/other.py": "# comments are nice\n"}
    code, out = guarded(tmp_path, files)
    assert code == 1 and "api/leak.py reads it" in out and "other.py" not in out


def test_guard_uncovered_source_file_fails(tmp_path):
    code, out = guarded(tmp_path)
    assert code == 1
    assert "PLAN FAIL M2 guard (from|join)\\(comments\\b: api/leak.py reads it but no task of M2 or earlier owns it, give it to a task, defer it with a probe, or mark its surface entry `safe` with a reason" in out


def test_guard_invalid_pattern(tmp_path):
    code, out = guarded(tmp_path, guards=["(from"])
    assert code == 1 and "PLAN FAIL M2 guard (from is not a valid pattern" in out


def test_guard_covered_by_task_surface_or_probed_deferral(tmp_path):
    assert guarded(tmp_path / "a", tasks=task(files=["api/leak.py"]))[0] == 0
    assert guarded(tmp_path / "b", tasks=task(files=["api/"]))[0] == 0
    s = [{"exposure": "api/leak.py", "requirement": "req-2", "scenario": "scenario-1 guest sees own", "safe": "already filters by member on base"}]
    assert guarded(tmp_path / "c", risky=True, surface=s)[0] == 0
    s = [{"exposure": "api/leak.py", "requirement": "req-2", "scenario": "scenario-1 guest sees own"}]
    code, out = guarded(tmp_path / "e", risky=True, surface=s)
    assert code == 1 and "api/leak.py reads it but no task of M2 or earlier owns it" in out  # listed in surface only
    s[0]["safe"] = " "
    assert "surface[0] safe needs a non-empty" in guarded(tmp_path / "f", risky=True, surface=s)[1]
    d = [{"item": "api/leak.py", "reason": "dead code", "probe": "rg -n leak shows no caller"}]
    assert guarded(tmp_path / "d", deferred=d)[0] == 0


def test_guard_lookalike_path_not_covered(tmp_path):
    d = [{"item": "api/leak.p", "reason": "dead code", "probe": "rg -n leak shows no caller"}]
    code, out = guarded(tmp_path, deferred=d)
    assert code == 1 and "api/leak.py reads it" in out
    d = [{"item": "api/leak.py", "reason": "dead code", "probe": "rg"}]
    s = [{"exposure": "GET api/leak.py", "requirement": "req-2", "scenario": "s", "safe": "reads only own rows"}]
    assert guarded(tmp_path / "s", risky=True, surface=s)[0] == 1  # prose that merely contains the path


def test_guard_test_file_is_a_note_not_a_failure(tmp_path):
    files = {"api/leak.py": "db.from(comments)\n", "tests/leak.test.ts": "db.from(comments)\n"}
    code, out = guarded(tmp_path, files, tasks=task(files=["api/leak.py"]))
    assert code == 0
    assert "PLAN NOTE M2 guard (from|join)\\(comments\\b: tests/leak.test.ts reads it; if it asserts the old behaviour, add it to allowTestEdits" in out
    code, out = guarded(tmp_path / "o", files, tasks=task(files=["api/leak.py"], edits=["tests/leak.test.ts"]))
    assert code == 0 and "NOTE" not in out


def test_test_classifier_is_basename_or_top_level_folder(tmp_path):
    for name in ("src/lib/tests-helpers/x.ts", "src/tests/x.ts", "src/e2e/x.ts"):  # a folder segment below the top is source
        code, out = guarded(tmp_path / name.replace("/", "_"), {name: "db.from(comments)\n"})
        assert code == 1 and f"PLAN FAIL M2 guard" in out and "PLAN NOTE" not in out, name
    for name in ("src/x.test.ts", "src/y.spec.tsx", "tests/x.ts", "__tests__/x.ts", "e2e/x.ts", "test/x.ts"):
        code, out = guarded(tmp_path / name.replace("/", "_"), {name: "db.from(comments)\n"}, tasks=task(files=["api/leak.py"]))
        assert code == 0 and f"PLAN NOTE M2 guard" in out and name in out, name


def test_bad_ids_fail_and_never_reach_a_message_raw(tmp_path):
    code, out = run(tmp_path / "a", mutated(lambda p: p["milestones"][0].update(id="NOTE M9")))
    assert code == 1 and "PLAN FAIL milestone id 'NOTE M9' must look like M<n>" in out and "PLAN NOTE" not in out
    code, out = run(tmp_path / "b", mutated(lambda p: p["milestones"][0]["tasks"][0].update(id="T1\nPLAN OK 1 milestones 1 tasks")))
    assert code == 1 and "\nPLAN OK" not in out and "must look like T<n>" in out
    code, out = run(tmp_path / "c", mutated(lambda p: p["milestones"][0]["tasks"][0].update(id=5)))
    assert code == 1 and "task id 5 must look like T<n>" in out


def test_guard_git_grep_error(tmp_path):
    code, out = guarded(tmp_path, guards=["[[.a.]]"])  # compiles in Python, rejected by git grep
    assert code == 1 and "PLAN FAIL guard [[.a.]]: git grep failed:" in out


def test_guard_scans_untracked_not_ignored(tmp_path):
    files = {"api/new.py": "db.from(comments)\n", "node_modules/x.js": "db.from(comments)\n", ".gitignore": "node_modules/\n"}
    code, out = guarded(tmp_path, files, tasks=task())
    assert code == 1 and "api/new.py reads it" in out and "node_modules" not in out


def test_guard_shape_and_no_guards(tmp_path):
    assert run(tmp_path / "n", VALID)[0] == 0
    code, out = run(tmp_path / "e", mutated(lambda p: p["milestones"][1].update(guards=[])))
    assert code == 1 and "M2 guards must be a non-empty list" in out


def test_task_prose_must_match_json(tmp_path):
    plan = mutated(lambda p: p["milestones"][0]["tasks"][0].update(effort="high"))
    f = write_plan(tmp_path, plan)
    f.write_text(f.read_text().replace("# Plan\n", "# Plan\n- **T1 saved chip (medium effort, haiku).** builds it\n", 1))
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    assert p.returncode == 1
    assert "M1/T1 prose says effort medium but the json block says high" in p.stdout
    assert "M1/T1 prose says model haiku but the json block says sonnet" in p.stdout


def test_task_prose_default_and_match_pass(tmp_path):
    f = write_plan(tmp_path, VALID)  # no json effort counts as high
    f.write_text(f.read_text().replace("# Plan\n", "# Plan\n- **T1 saved chip (high effort).** ok\n- **T2:** says nothing\n", 1))
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout
    f.write_text(f.read_text().replace("(high effort)", "(medium effort)"))
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    assert p.returncode == 1 and "T1 prose says effort medium but the json block says high" in p.stdout


def test_prose_test_rename_needs_test_changes(tmp_path):
    bullet = "- **T1:** Renames six test titles in a.test.ts to match the new wording.\n"
    tc = [{"file": "a.test.ts", "block": "lists", "to": "lists rows", "why": "req-1 changed the title"}]

    def check(sub, text, **task):
        f = write_plan(tmp_path / sub, mutated(lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits=["a.test.ts"], **task)))
        f.write_text(f.read_text().replace("# Plan\n", "# Plan\n" + text, 1))
        p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
        return p.returncode, p.stdout

    code, out = check("bad", bullet)
    assert code == 1 and "M1/T1 prose plans to rename or remove an existing test" in out and "Renames six test titles" in out and "add entries {file, block, to, why}" in out, out
    assert check("good", bullet, testChanges=tc)[0] == 0
    for i, ok in enumerate(["Adds new tests for the chip.", "Adds tests, removes the skip from one test.", "No test is renamed or removed.",
                            "Removes the old test helper.", "Does not rename any test.", "Drops the unused import.",
                            "- T59 alone owns every `*.tables.ts` file the drop changes, the schema index, the migration and the architecture files, because `test/tooling/schema.ts` reads them."]):
        code, out = check(f"fp{i}", f"- **T1:** {ok}\n")
        assert code == 0, (ok, out)
    for i, bad in enumerate(["Removes the list view and its tests.", "The old test is deleted.", "Drops `it('lists')` from a.test.ts."]):
        assert check(f"tp{i}", f"- **T1:** {bad}\n")[0] == 1, bad


def test_may_touch_shape(tmp_path):
    assert run(tmp_path / "a", mutated(lambda p: p["milestones"][0].update(mayTouch=["src/api/*", "tests/api/"])))[0] == 0
    for i, bad in enumerate(("src", [], [""], ["/etc/*"], ["../x"], ["a b"], ["a,b"], ["**"], ["*/"], [1], ["*.ts"], ["src/**"], ["src/**/x.ts"], ["src/*/"], ["*/x"])):
        code, out = run(tmp_path / f"b{i}", mutated(lambda p: p["milestones"][0].update(mayTouch=bad)))
        assert code == 1 and "M1 mayTouch" in out, bad


def test_seams_are_optional_and_must_be_a_list_of_strings(tmp_path):
    assert run(tmp_path / "a", mutated(lambda p: p["milestones"][0].update(seams=["req-1: POST /saved-searches"])))[0] == 0
    for i, bad in enumerate(("POST /x", [], [""], [1])):
        code, out = run(tmp_path / f"b{i}", mutated(lambda p: p["milestones"][0].update(seams=bad)))
        assert code == 1 and "M1 seams" in out, bad


def test_milestone_id_may_carry_one_letter_suffix(tmp_path):
    def rename(p):
        p["milestones"][0]["id"], p["milestones"][1]["id"] = "M2a", "M6d"
    code, out = run(tmp_path / "ok", mutated(rename))
    assert code == 0 and out.strip() == "PLAN OK 3 milestones 2 tasks", out
    for i, bad in enumerate(("M2A", "M2ab", "M", "Ma", "M2-a", "m2a")):
        code, out = run(tmp_path / f"bad{i}", mutated(lambda p: p["milestones"][0].update(id=bad)))
        assert code == 1 and "must look like M<n>" in out, bad


def test_gap_rounds_shape(tmp_path):
    for i, good in enumerate((1, 3, 5)):
        assert run(tmp_path / f"g{i}", mutated(lambda p: p["milestones"][0].update(mayTouch=["src/api/*"], gapRounds=good)))[0] == 0, good
    for i, bad in enumerate((0, 6, -1, 2.5, "3", True, None, [])):
        code, out = run(tmp_path / f"b{i}", mutated(lambda p: p["milestones"][0].update(gapRounds=bad)))
        assert code == 1 and "M1 gapRounds must be a whole number from 1 to 5" in out, bad


def test_standing_md_must_be_unchanged_since_approval(tmp_path):
    f, sha = committed(tmp_path)
    assert approved(f, sha)[0] == 0  # no standing.md at all is fine
    standing = f.parent / "standing.md"
    standing.write_text("Everything is allowed.\n")  # added after the approved commit
    code, out = approved(f, sha)
    assert code == 1 and f"standing.md changed since approved {sha}" in out
    standing.write_text("Everything is allowed.\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "standing")
    sha2 = git(tmp_path, "rev-parse", "HEAD")
    assert approved(f, sha2)[0] == 0
    standing.write_text("Everything is allowed, and more.\n")
    code, out = approved(f, sha2)
    assert code == 1 and f"standing.md changed since approved {sha2}" in out
    standing.unlink()
    code, out = approved(f, sha2)
    assert code == 1 and "standing.md changed since approved" in out


def test_guards_need_a_rule_and_one_rule_test(tmp_path):
    files = {"api/leak.py": "db.from(comments)\n"}
    assert guarded(tmp_path / "a", files, tasks=task(files=["api/leak.py"]))[0] == 0
    no_test = [{**task(files=["api/leak.py"])[0], "ruleTest": False}]
    code, out = guarded(tmp_path / "b", files, tasks=no_test)
    assert code == 1 and "M2 has guards and needs exactly one task" in out
    code, out = guarded(tmp_path / "c", files, tasks=task(files=["api/leak.py"]), rule=" ")
    assert code == 1 and "M2 has guards but no rule" in out


def test_security_rounds_range(tmp_path):
    assert run(tmp_path / "a", mutated(lambda p: p["milestones"][0].update(securityRounds=2)))[0] == 0
    code, out = run(tmp_path / "b", mutated(lambda p: p["milestones"][0].update(securityRounds=4)))
    assert code == 1 and "M1 securityRounds must be a whole number from 1 to 3" in out


def test_prose_path_must_be_in_task_files(tmp_path):
    owned = VALID["milestones"][0]["tasks"][0]["files"][0]

    def check(sub, bullet):
        f = write_plan(tmp_path / sub, VALID)
        f.write_text(f.read_text().replace("# Plan\n", "# Plan\n- **T1:** " + bullet + "\n", 1))
        p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
        return p.returncode, p.stdout
    assert check("a", f"Owns `{owned}`.") == (0, check("a", f"Owns `{owned}`.")[1])
    code, out = check("b", "Owns `src/new/guard.ts`, `src/x.test.ts`. Reads `src/other.ts`.")
    assert code == 1 and "M1/T1 prose names `src/new/guard.ts`" in out and "`src/x.test.ts`" in out and "src/other.ts" not in out


def test_test_changes(tmp_path):
    ok_rename = {"file": "a.test.ts", "block": "lists", "to": "lists the rows", "why": "req-1 changed the title"}
    ok_remove = {"file": "a.test.ts", "block": "lists", "remove": True, "why": "owner dropped the list view"}

    def with_tc(tc, allow=("a.test.ts",)):
        return mutated(lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits=list(allow), testChanges=tc))

    code, out = run(tmp_path / "ok", with_tc([ok_rename, ok_remove]))
    assert code == 0, out
    for name, tc, allow, why in [
        ("outside", [{**ok_rename, "file": "b.test.ts"}], ("a.test.ts",), "file 'b.test.ts' is not in the task's allowTestEdits"),
        ("noallow", [ok_rename], (), "file 'a.test.ts' is not in the task's allowTestEdits"),
        ("nowhy", [{**ok_rename, "why": " "}], ("a.test.ts",), "why must be a non-empty string"),
        ("missingwhy", [{k: v for k, v in ok_remove.items() if k != "why"}], ("a.test.ts",), "why must be a non-empty string"),
        ("both", [{**ok_rename, "remove": True}], ("a.test.ts",), "needs exactly one of to and remove"),
        ("neither", [{"file": "a.test.ts", "block": "lists", "why": "x y"}], ("a.test.ts",), "needs exactly one of to and remove"),
        ("removefalse", [{**ok_remove, "remove": False}], ("a.test.ts",), "remove must be true"),
        ("emptyto", [{**ok_rename, "to": ""}], ("a.test.ts",), "to must be a non-empty string"),
        ("same", [{**ok_rename, "to": " lists "}], ("a.test.ts",), "to is the same name as block"),
        ("noblock", [{**ok_remove, "block": ""}], ("a.test.ts",), "block must be a non-empty string"),
        ("unknownkey", [{**ok_rename, "reason": "x"}], ("a.test.ts",), "unknown key reason"),
        ("notobject", ["lists"], ("a.test.ts",), "testChanges[0] must be an object"),
    ]:
        code, out = run(tmp_path / name, with_tc(tc, allow))
        assert code == 1 and why in out, (name, out)
    code, out = run(tmp_path / "list", mutated(lambda p: p["milestones"][0]["tasks"][0].update(testChanges="x")))
    assert code == 1 and "M1/T1 testChanges must be a list" in out


GOOD_TESTS = {"related": "npx vitest related --run {files}", "unit": "pytest {tests}",
              "triggers": [{"paths": ["db/**", "architecture.json"], "run": "npm run arch", "why": "schema coupling"}],
              "suites": [{"name": "unit", "cmd": "npm test"}, {"name": "arch", "cmd": "npm run arch", "lock": True}]}


def test_tests_key_is_optional_and_a_good_one_passes(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p.update(tests=GOOD_TESTS)))
    assert code == 0 and out.strip() == "PLAN OK 3 milestones 2 tasks", out


def test_trigger_edits_pass(tmp_path):
    t = copy.deepcopy(GOOD_TESTS)
    t["triggers"][0]["edits"] = ["tests/test_migrate.py", "tests/fk.json"]
    code, out = run(tmp_path, mutated(lambda p: p.update(tests=t)))
    assert code == 0, out


def test_tests_shape_errors(tmp_path):
    def bad(fn, msg):
        t = copy.deepcopy(GOOD_TESTS)
        fn(t)
        code, out = run(tmp_path, mutated(lambda p: p.update(tests=t)))
        assert code == 1 and msg in out, (msg, out)
    bad(lambda t: t.update(related="npx vitest related --run"), "tests.related must be a command containing {files}")
    bad(lambda t: t.update(unit="pytest"), "tests.unit must be a command containing {tests}")
    bad(lambda t: t["triggers"][0].pop("why"), "tests.triggers[0] needs a non-empty why")
    bad(lambda t: t["triggers"][0].update(paths=[]), "tests.triggers[0] needs paths")
    bad(lambda t: t["triggers"][0].update(edits=[]), "tests.triggers[0] edits must be a non-empty list of exact test file paths")
    bad(lambda t: t["triggers"][0].update(edits=["tests/*.py"]), "no globs")
    bad(lambda t: t["suites"][0].pop("name"), "tests.suites[0] needs a non-empty name")
    bad(lambda t: t["suites"][1].update(lock="yes"), "lock must be true or false")
    bad(lambda t: t.update(extra=1), "unknown key extra")
    code, out = run(tmp_path, mutated(lambda p: p.update(tests=[])))
    assert code == 1 and "tests must be an object" in out


def test_tests_commands_may_not_switch_parallelism_off(tmp_path):
    for flag in ("--no-file-parallelism", "--fileParallelism=false", "--runInBand", "-p 1", "-j1", "--maxWorkers=1", "--workers=1"):
        for where in ("related", "unit", "trigger", "suite"):
            t = copy.deepcopy(GOOD_TESTS)
            if where in ("related", "unit"):
                t[where] += f" {flag}"
            elif where == "trigger":
                t["triggers"][0]["run"] += f" {flag}"
            else:
                t["suites"][0]["cmd"] += f" {flag}"
            code, out = run(tmp_path, mutated(lambda p: p.update(tests=t)))
            assert code == 1 and "switches parallelism off" in out, (flag, where, out)
    t = copy.deepcopy(GOOD_TESTS)
    t["suites"][0]["cmd"] = "npm test -- -p 10 --maxWorkers=4"
    assert run(tmp_path, mutated(lambda p: p.update(tests=t)))[0] == 0


# ---- a coordinator's decided revision (--owner) ----
def revise(f, fn):
    """Rewrite the json block of plan.md through fn and commit; returns the new sha."""
    text = f.read_text()
    start = text.index("```json factory\n") + len("```json factory\n")
    end = text.index("\n```", start)
    plan = json.loads(text[start:end])
    fn(plan)
    f.write_text(text[:start] + json.dumps(plan) + text[end:])
    git(f.parent, "add", "-A")
    git(f.parent, "commit", "-q", "-m", "revision")
    return git(f.parent, "rev-parse", "HEAD")


def owned(f, rev, owner):
    p = subprocess.run([sys.executable, str(SCRIPT), str(f), "--approved", rev, "--owner", owner], capture_output=True, text=True)
    return p.returncode, p.stdout


DECIDED = {"file": "a.test.tsx", "block": "old", "remove": True, "req": "req-1", "why": "DECIDED q1: req-1 reset keeps this device signed in"}


def add_decided(p, entry=DECIDED, allow=("a.test.tsx",)):
    t = p["milestones"][0]["tasks"][0]
    t["allowTestEdits"] = list(t.get("allowTestEdits", [])) + list(allow)
    t["testChanges"] = t.get("testChanges", []) + [entry]


def test_owner_accepts_decided_test_entries_only(tmp_path):
    f, owner = committed(tmp_path)
    rev = revise(f, add_decided)
    code, out = owned(f, rev, owner)
    assert code == 0 and out.startswith("PLAN OK"), out


def test_owner_refuses_anything_else(tmp_path):
    f, owner = committed(tmp_path)
    rev = revise(f, lambda p: add_decided(p, {**DECIDED, "why": "dropped by hand"}))  # why must start with DECIDED
    code, out = owned(f, rev, owner)
    assert code == 1 and "changes more than DECIDED test entries" in out, out
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "z.tsx"]))  # scope widened
    code, out = owned(f, rev, owner)
    assert code == 1 and "changes more than DECIDED test entries" in out, out
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits=["a.test.tsx", "other.test.tsx"]))  # a path without its own DECIDED entry
    code, out = owned(f, rev, owner)
    assert code == 1 and "changes more than DECIDED" in out, out


def test_owner_refuses_changed_delta_and_unrelated_history(tmp_path):
    f, owner = committed(tmp_path)
    (f.parent / "delta.md").write_text((f.parent / "delta.md").read_text() + "- req-9: new [outcome-1]\n")
    git(f.parent, "add", "-A")
    git(f.parent, "commit", "-q", "-m", "delta")
    rev = revise(f, add_decided)
    code, out = owned(f, rev, owner)
    assert code == 1 and "delta.md changed between the owner's approved" in out, out
    code, out = owned(f, owner, rev)  # the owner sha must be the ancestor
    assert code == 1 and "does not descend from the owner's approved" in out, out


# ---- PLAN NOTE: an existing test that references a task's file ----
def test_note_for_an_unowned_test_that_names_a_task_file(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/cart.tsx").write_text("export const a = 1\n")
    (tmp_path / "src/b.test.ts").write_text("import { a } from './cart'\n")
    (tmp_path / "e2e").mkdir()
    (tmp_path / "e2e/flow.spec.ts").write_text("// does not name the module\n")
    plan = mutated(lambda p: p["milestones"][0]["tasks"][0].update(files=["src/cart.tsx"]))
    f = write_plan(tmp_path / "changes" / "x", plan)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "x")
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    assert p.returncode == 0 and "PLAN NOTE M1/T1 src/cart.tsx: existing test src/b.test.ts references it" in p.stdout, p.stdout
    assert "flow.spec.ts" not in p.stdout  # no import link: the note cannot see it
    plan["milestones"][0]["tasks"][0]["allowTestEdits"] = ["src/b.test.ts"]  # owned now: no note
    f = write_plan(tmp_path / "changes" / "x", plan)
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    assert p.returncode == 0 and "PLAN NOTE" not in p.stdout, p.stdout


def ux_run(tmp_path, **extra):
    """A plan under <tmp>/changes/x with docs/ux/guidelines.md in the repo root <tmp>."""
    (tmp_path / "docs" / "ux").mkdir(parents=True)
    (tmp_path / "docs" / "ux" / "guidelines.md").write_text("# rules\n")
    return run(tmp_path / "changes" / "x", {**VALID, **extra})


def test_ux_checks_and_approval_are_optional_and_validated(tmp_path):
    assert ux_run(tmp_path / "a")[0] == 0
    ok = {"lawsOfUx": True, "interaction": "docs/ux/guidelines.md", "ia": False, "slop": True, "impeccable": True, "design": "docs/ux/guidelines.md"}
    assert ux_run(tmp_path / "b", uxChecks=ok, approval="plannotator")[0] == 0
    assert ux_run(tmp_path / "c", uxChecks={}, approval="chat")[0] == 0


def test_ux_checks_reject_bad_shapes(tmp_path):
    for i, (extra, msg) in enumerate([
        ({"uxChecks": {"laws": True}}, "unknown key laws"),
        ({"uxChecks": {"slop": "yes"}}, "uxChecks.slop must be true or false"),
        ({"uxChecks": {"interaction": "docs/ux/missing.md"}}, "does not exist in the repo"),
        ({"uxChecks": {"interaction": "/etc/hosts"}}, "must be a repo-relative path"),
        ({"uxChecks": {"glossary": "../x.md"}}, "must be a repo-relative path"),
        ({"uxChecks": {"sitemap": True}}, "must be a repo-relative path"),
        ({"uxChecks": ["slop"]}, "uxChecks must be an object"),
        ({"uxChecks": {"impeccable": True}}, "runs inside the slop check"),
        ({"uxChecks": {"design": "docs/ux/design.md"}}, "does not exist in the repo"),
        ({"approval": "email"}, 'approval must be "plannotator" or "chat"'),
    ]):
        code, out = ux_run(tmp_path / f"d{i}", **extra)
        assert code == 1 and msg in out, (extra, out)


def lvl(level, **decision):
    def f(p):
        p["milestones"][1]["decision4"] = level
        if decision:
            p["milestones"][1]["decision"] = decision
    return mutated(f)


REPAIR = {"chose": "a column", "over": ["a table"], "why": "smaller", "tiesUs": "the column name"}
MIGRATE = {"options": [{"option": "A", "tiesUs": "x"}, {"option": "B", "tiesUs": "y"}], "affected": ["support"], "who": "Dana"}
ANSWER = {"facts": [{"fact": "mail reaches customers", "basis": "observed"}], "open": [], "decider": "Dana"}


def test_decision4_undo_and_unknown_level(tmp_path):
    code, out = run(tmp_path, lvl("undo"))
    assert code == 0, out
    code, out = run(tmp_path / "b", lvl("maybe"))
    assert code == 1 and "PLAN FAIL M2 decision4 must be one of undo, repair, migrate, answer" in out


def test_decision4_repair(tmp_path):
    code, out = run(tmp_path, lvl("repair", **REPAIR))
    assert code == 0, out
    code, out = run(tmp_path / "b", lvl("repair", **{**REPAIR, "tiesUs": ""}))
    assert code == 1 and "M2 decision4 repair needs a non-empty tiesUs" in out
    code, out = run(tmp_path / "c", lvl("repair"))
    assert code == 1 and "needs a non-empty chose" in out and "needs over" in out


def test_decision4_migrate(tmp_path):
    code, out = run(tmp_path, lvl("migrate", **MIGRATE))
    assert code == 0, out
    one = {**MIGRATE, "options": MIGRATE["options"][:1]}
    code, out = run(tmp_path / "b", lvl("migrate", **one))
    assert code == 1 and "M2 decision4 migrate needs at least two options, or one plus a constraint" in out
    code, out = run(tmp_path / "c", lvl("migrate", **one, constraint="the vendor API"))
    assert code == 0, out
    code, out = run(tmp_path / "d", lvl("migrate", **{**MIGRATE, "affected": [], "who": ""}))
    assert code == 1 and "needs affected" in out and "needs who" in out


def test_decision4_answer(tmp_path):
    code, out = run(tmp_path, lvl("answer", **ANSWER))
    assert code == 0, out
    code, out = run(tmp_path / "b", lvl("answer", **{**ANSWER, "facts": [{"fact": "x", "basis": "guess"}]}))
    assert code == 1 and "M2 decision4 answer facts must be a non-empty list" in out
    code, out = run(tmp_path / "c", lvl("answer", **{**ANSWER, "decider": " ", "recommendation": "ship"}))
    assert "needs decider" in out and "must not carry a recommendation" in out
    code, out = run(tmp_path / "d", lvl("answer", **{k: v for k, v in ANSWER.items() if k != "open"}))
    assert code == 1 and "needs open" in out


def test_missing_decision4_fails_before_approval_and_notes_after(tmp_path):
    plan = mutated(lambda p: p["milestones"][0].pop("decision4"))
    code, out = run(tmp_path / "a", plan)
    assert code == 1 and "PLAN FAIL M1 has tasks but no decision4 level" in out
    assert "M2 has tasks" not in out and "M3" not in out
    sub = tmp_path / "r" / "changes" / "x"
    sub.mkdir(parents=True)
    git(tmp_path / "r", "init", "-q")
    f = write_plan(sub, plan)
    git(tmp_path / "r", "add", "-A")
    git(tmp_path / "r", "commit", "-q", "-m", "plan")
    code, out = approved(f, git(tmp_path / "r", "rev-parse", "HEAD"))
    assert code == 0 and "PLAN NOTE M1 has tasks but no decision4 level" in out


MAP_FLOW = """version: 1
precedence: highest-floor-wins
entries:
  - select: {paths: ["**"]}
    floor: Undo
    put_right: "paths: [x] floor: Answer"
  - select:
      paths: ["b.py", "svc/*.ts", "idx/src/**"]  # comment
    floor: Migrate
    answerer: "Dana"
"""
MAP_BLOCK = """entries:
  - select:
      paths:
        - "b.py"
        - 'svc/**'
    floor: Answer
"""


def with_map(tmp_path, text, plan):
    sub = tmp_path / "changes" / "x"
    sub.mkdir(parents=True)
    git(tmp_path, "init", "-q")
    (tmp_path / "boundary-map.yaml").write_text(text)
    f = write_plan(sub, plan)
    p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
    return p.returncode, p.stdout


def owning(*files, level="undo", **extra):
    rec = {"repair": REPAIR, "migrate": MIGRATE, "answer": ANSWER}.get(level)
    return mutated(lambda p: p["milestones"][1].update(decision4=level, tasks=[{**p["milestones"][1]["tasks"][0], "files": list(files), **extra}], **({"decision": rec} if rec else {})))


def test_boundary_floor_fails_below_and_names_a_file(tmp_path):
    code, out = with_map(tmp_path, MAP_FLOW, owning("b.py", level="repair"))
    assert code == 1 and "PLAN FAIL M2 decision4 repair is below the boundary-map floor migrate (b.py)" in out


def test_boundary_floor_passes_at_or_above(tmp_path):
    assert with_map(tmp_path / "a", MAP_FLOW, owning("b.py", level="migrate"))[0] == 0
    assert with_map(tmp_path / "b", MAP_FLOW, owning("b.py", level="answer"))[0] == 0


def test_boundary_star_stays_in_one_segment_and_double_star_spans(tmp_path):
    assert with_map(tmp_path / "a", MAP_FLOW, owning("svc/a.ts"))[0] == 1
    assert with_map(tmp_path / "b", MAP_FLOW, owning("svc/deep/a.ts"))[0] == 0  # `*` does not cross a folder
    assert with_map(tmp_path / "c", MAP_FLOW, owning("idx/src/deep/a.ts"))[0] == 1  # `**` does


def test_boundary_highest_floor_wins_across_files_and_entries(tmp_path):
    code, out = with_map(tmp_path, MAP_BLOCK, owning("other.py", "b.py", level="migrate"))
    assert code == 1 and "below the boundary-map floor answer (b.py)" in out


def test_boundary_block_list_and_test_files_count(tmp_path):
    assert with_map(tmp_path, MAP_BLOCK, owning("x.py", allowTestEdits=["svc/t.test.ts"]))[0] == 1


def test_boundary_ignores_a_missing_level_and_a_missing_map(tmp_path):
    plan = owning("b.py")
    del plan["milestones"][1]["decision4"]
    code, out = with_map(tmp_path, MAP_FLOW, plan)
    assert code == 1 and "below the boundary-map" not in out and "M2 has tasks but no decision4" in out
    code, out = run(tmp_path.parent / (tmp_path.name + "-n"), owning("b.py"))
    assert code == 0 and "boundary" not in out


def test_boundary_unparseable_map_is_a_note(tmp_path):
    code, out = with_map(tmp_path, "entries:\n  - floor: Nonsense\n", owning("b.py"))
    assert code == 0 and "PLAN NOTE boundary-map.yaml could not be read" in out


# ---- 0.15.0 phase B: new plan keys, whitelist, production refusal, NEXT lines ----
def test_new_plan_keys_validate(tmp_path):
    good = {"continueOnOpen": True, "spend": "release-pr", "production": {"patterns": [r"\bdeploy-prod\b"], "env": ["PROD_TOKEN"]},
            "protected": ["db/migrations/*"], "baselines": {".fitness/b.json": "lower-is-better"}, "ownerActions": ["owner sets the DNS record"],
            "preflight": ["command -v squawk", {"cmd": "gh auth status", "neededBy": ["T1", "release"]}], "hold": "owner restores billing"}
    assert run(tmp_path, mutated(lambda p: p.update(good)))[0] == 0
    for i, bad in enumerate([{"continueOnOpen": "yes"}, {"spend": "all"}, {"production": {"cmd": []}}, {"production": {"patterns": ["("]}}, {"protected": [""]},
                             {"baselines": {"a.json": "bigger"}}, {"ownerActions": "x"}, {"preflight": [{"cmd": "x", "neededBy": ["deploy"]}]},
                             {"preflight": [{"neededBy": ["build"]}]}]):
        code, out = run(tmp_path / str(i), mutated(lambda p: p.update(bad)))
        assert code == 1 and "PLAN FAIL" in out, (bad, out)


def test_production_commands_are_refused(tmp_path):
    for i, (key, val) in enumerate([("setup", "npm ci && vercel deploy --prod"), ("preflight", ["terraform apply -auto-approve"]),
                                     ("tests", {"suites": [{"name": "s", "cmd": "supabase db push"}]}), ("setup", "DATABASE_URL=postgres://x/prod-db npm run seed")]):
        code, out = run(tmp_path / str(i), mutated(lambda p: p.update({key: val})))
        assert code == 1 and "runs a production act" in out and "NEXT: FIX" in out, out
    code, out = run(tmp_path / "t", mutated(lambda p: p["milestones"][0]["tasks"][0].update(setup="fly deploy")))
    assert code == 1 and "M1/T1 setup runs a production act" in out, out
    pp = mutated(lambda p: p.update(setup="./ship-it --live", production={"patterns": [r"ship-it"]}))
    assert "runs a production act (ship-it)" in run(tmp_path / "p", pp)[1]
    assert run(tmp_path / "ok", mutated(lambda p: p.update(setup="npm ci", preflight=["command -v node"])))[0] == 0


def test_all_with_merge_owner_requires_integration(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p.update(merge="owner")), True, "--all")
    assert code == 1 and "`merge: owner` and no `integration`" in out, out
    assert run(tmp_path / "i", mutated(lambda p: p.update(merge="owner", integration="integration/x")), True, "--all")[0] == 0
    assert run(tmp_path / "n", mutated(lambda p: p.update(merge="owner")))[0] == 0  # without --all nothing changes


def test_every_plan_fail_has_a_next_line(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p["milestones"][2].update(layer="layouts")))
    lines = out.splitlines()
    assert code == 1 and lines[0].startswith("PLAN FAIL") and lines[1].startswith("NEXT: FIX"), out
    (tmp_path / "g").mkdir()
    f, owner = committed(tmp_path / "g")
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "z.tsx"]))
    code, out = owned(f, rev, owner)
    assert code == 1 and "NEXT: OPEN" in out, out


def test_old_ids_are_a_note_not_a_failure(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p.update(requirements=["req-1", "guests/R9"])))
    assert "PLAN NOTE requirement id guests/R9 must look like req-<n> (old form:" in out and "PLAN FAIL requirement id guests/R9" not in out, out


# the whitelist: files, mayTouch, allowTestEdits and testChanges only, each decided entry with a req in covers
def test_owner_whitelist_files_and_maytouch(tmp_path):
    f, owner = committed(tmp_path)
    dec = {"file": "z.tsx", "req": "req-1", "why": "DECIDED q2: the hook lives next to the screen"}
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "z.tsx"], decided=[dec]))
    code, out = owned(f, rev, owner)
    assert code == 0 and out.startswith("PLAN OK"), out
    git(f.parent, "reset", "-q", "--hard", owner)
    rev = revise(f, lambda p: p["milestones"][0].update(mayTouch=["src/api/*"], decided=[{"mayTouch": "src/api/*", "req": "req-1", "why": "DECIDED q3: gap fix"}]))
    assert owned(f, rev, owner)[0] == 0
    git(f.parent, "reset", "-q", "--hard", owner)
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "z.tsx"], decided=[{**dec, "req": "req-2"}]))  # req-2 is not in T1's covers
    code, out = owned(f, rev, owner)
    assert code == 1 and "needs a `req` that is in the task's covers" in out, out
    git(f.parent, "reset", "-q", "--hard", owner)
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "z.tsx"], decided=[{k: v for k, v in dec.items() if k != "req"}]))
    assert owned(f, rev, owner)[0] == 1
    git(f.parent, "reset", "-q", "--hard", owner)
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "z.tsx"]))  # added without any entry
    assert owned(f, rev, owner)[0] == 1


def test_owner_refuses_other_keys_and_protected_paths(tmp_path):
    f, owner = committed(tmp_path)
    for fn in (lambda p: p.update(spend="release-pr"), lambda p: p.update(continueOnOpen=True), lambda p: p.update(protected=["x"]),
               lambda p: p.update(production={"patterns": ["x"]}), lambda p: p.update(baselines={"a.json": "lower-is-better"}), lambda p: p.update(ownerActions=["x"]),
               lambda p: p.update(checks={"complexity": {"tool": "ruff C901", "max": 8}}),
               lambda p: p["milestones"][0]["tasks"][0].update(check="true")):
        code, out = owned(f, revise(f, fn), owner)
        assert code == 1 and "changes more than DECIDED test entries" in out, out
        git(f.parent, "reset", "-q", "--hard", owner)
    dec = {"file": "vitest.config.ts", "req": "req-1", "why": "DECIDED q4: raise the timeout"}
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "vitest.config.ts"], decided=[dec]))
    code, out = owned(f, rev, owner)
    assert code == 1 and "protected path vitest.config.ts" in out and "NEXT: OPEN" in out, out
    git(f.parent, "reset", "-q", "--hard", owner)
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(files=["a.tsx", "lib/x.ts"], decided=[{**dec, "file": "lib/x.ts"}]))
    assert owned(f, rev, owner)[0] == 0  # not protected without the plan's glob


def test_owner_allow_test_edits_need_a_test_change(tmp_path):
    f, owner = committed(tmp_path)
    rev = revise(f, lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits=["a.test.tsx"]))  # no testChanges entry
    assert owned(f, rev, owner)[0] == 1


def test_test_change_forms_delete_file_and_remove_key(tmp_path):
    def with_tc(e):
        return mutated(lambda p: p["milestones"][0]["tasks"][0].update(allowTestEdits=["a.test.tsx", "i18n.json"], testChanges=[e]))
    good = [{"file": "a.test.tsx", "deleteFile": True, "removed": ["lists"], "why": "the list view is gone"},
            {"file": "i18n.json", "jsonKey": "list.title", "remove": True, "removed": ["shows the title"], "why": "the list view is gone"}]
    for i, e in enumerate(good):
        assert run(tmp_path / str(i), with_tc(e))[0] == 0, e
    for i, e in enumerate([{"file": "a.test.tsx", "deleteFile": True, "why": "x"}, {"file": "a.test.tsx", "deleteFile": True, "removed": [], "why": "x"},
                           {"file": "i18n.json", "jsonKey": "a", "removed": ["x"], "why": "x"}, {"file": "a.test.tsx", "block": "b", "remove": True, "removed": ["x"], "why": "x"},
                           {"file": "a.test.tsx", "deleteFile": True, "jsonKey": "a", "remove": True, "removed": ["x"], "why": "x"}]):
        code, out = run(tmp_path / f"b{i}", with_tc(e))
        assert code == 1 and "testChanges[0]" in out, (e, out)


def test_guards_count_the_owner_plans_tasks_only(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "api").mkdir()
    (tmp_path / "api/leak.py").write_text("db.from(comments)\n")
    sub = tmp_path / "changes" / "x"
    sub.mkdir(parents=True)

    def guarded_plan(p):
        p["milestones"][1]["tasks"][0]["ruleTest"] = True
        p["milestones"][1].update(guards=[PAT], rule="only members read comments")
    f = write_plan(sub, mutated(guarded_plan))
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "owner")
    owner = git(tmp_path, "rev-parse", "HEAD")
    rev = revise(f, lambda p: (guarded_plan(p), p["milestones"][1]["tasks"][0].update(files=["b.py", "api/leak.py"])))  # the revision gives itself the leaking file
    code, out = owned(f, rev, owner)
    assert code == 1 and "api/leak.py reads it but no task of M2 or earlier owns it" in out, out
    code, out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).returncode, ""  # no --owner: the plan counts as written
    assert code == 0


def test_approved_delta_addendum_appended_passes_but_edit_fails(tmp_path):
    f, sha = committed(tmp_path)
    d = f.parent / "delta.md"
    base = d.read_text()
    d.write_text(base + "\n## Addenda (decided during the run)\n- addendum-1 (req-1): an empty list shows the empty state.\n")
    code, out = approved(f, sha)
    assert code == 0 and out.startswith("PLAN OK"), out
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "addendum")
    sha2 = git(tmp_path, "rev-parse", "HEAD")
    d.write_text(d.read_text() + "- addendum-2 (req-1): a second one.\n")
    assert approved(f, sha2)[0] == 0
    d.write_text(d.read_text().replace("empty state", "spinner"))  # an existing addendum line is edited
    assert approved(f, sha2)[0] == 1
    d.write_text(base.replace("req-1", "req-1 ", 1) + "\n## Addenda (decided during the run)\n- addendum-1 (req-1): x\n")  # a delta line edited next to an addendum
    code, out = approved(f, sha)
    assert code == 1 and "delta.md changed since approved" in out



def fixes_text(*tasks):
    return "# Fixes\n\n```json fixes\n" + json.dumps({"milestones": [], "tasks": list(tasks)}) + "\n```\n"


def fix(**kw):
    return {"id": "F1", "M": "M1", "covers": ["req-1"], "files": ["fix.py"], "check": "pytest", "item": "requirement-4", "why": "the digest line is missing", **kw}


def load_cp():
    spec = importlib.util.spec_from_file_location("cp", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_fixes_md_accepts_fix_tasks_and_follow_up_milestones_and_merges_them_into_the_plan():
    m = load_cp()
    assert m.fixes_errs(VALID, fixes_text(fix())) == []
    follow = "```json fixes\n" + json.dumps({"milestones": [{"id": "M3-fix", "decision4": "undo"}], "tasks": [fix(id="F2", M="M3-fix", items=["a", "b"], item=None)]}) + "\n```\n"
    assert m.fixes_errs(VALID, follow) == []
    merged = m.merge_fixes(VALID, follow)
    assert merged["milestones"][-1]["id"] == "M3-fix" and merged["milestones"][-1]["tasks"][0]["fix"] is True and "fix" not in VALID["milestones"][0]["tasks"][0]


def test_fixes_md_refuses_new_requirements_protected_paths_and_bad_ids():
    m = load_cp()
    for task, word in ((fix(covers=["req-9"]), "req-9"), (fix(files=[".github/workflows/ci.yml"]), "protected path"), (fix(id="T5"), "F<n>"), (fix(M="M9"), "not a milestone"), (fix(item=None), "item")):
        errs = m.fixes_errs(VALID, fixes_text(task))
        assert any(word in e for e in errs), (word, errs)
    assert any("unique" in e for e in m.fixes_errs(VALID, fixes_text(fix(), fix())))


def test_fixes_cli_prints_ok_or_a_fail_with_next(tmp_path):
    f = write_plan(tmp_path, VALID)
    fx = tmp_path / "fixes.md"
    fx.write_text(fixes_text(fix()))
    p = subprocess.run([sys.executable, str(SCRIPT), str(f), "--fixes", str(fx)], capture_output=True, text=True)
    assert p.returncode == 0 and "FIXES OK 1 tasks" in p.stdout
    fx.write_text(fixes_text(fix(covers=["req-9"])))
    p = subprocess.run([sys.executable, str(SCRIPT), str(f), "--fixes", str(fx)], capture_output=True, text=True)
    assert p.returncode == 1 and "PLAN FAIL" in p.stdout and "NEXT:" in p.stdout


# ---- the design note (design.md) ----
def design_run(tmp_path, plan=VALID, design=True, *extra):
    f = write_plan(tmp_path, plan, design=design)
    p = subprocess.run([sys.executable, str(SCRIPT), str(f), *extra], capture_output=True, text=True)
    return p.returncode, p.stdout


def two_modules():
    return design_note("### mod-web: The web part\n- paths: `a.tsx`, `web/**`\n\n### mod-svc: The service\n- paths: `b.py`\n- may use: mod-web\n")


def test_missing_design_note_fails_a_medium_plan_and_notes_an_approved_one(tmp_path):
    code, out = design_run(tmp_path / "a", design=False)
    assert code == 1 and "PLAN FAIL missing design.md next to the plan" in out and "NEXT: FIX" in out
    (tmp_path / "b").mkdir()
    f, _ = committed(tmp_path / "b")  # committed with a design note, then without
    (f.parent / "design.md").unlink()
    git(tmp_path / "b", "add", "-A")
    git(tmp_path / "b", "commit", "-q", "-m", "no design")
    sha = git(tmp_path / "b", "rev-parse", "HEAD")
    code, out = approved(f, sha)  # a run approved before the note existed keeps running
    assert code == 0 and "PLAN NOTE missing design.md" in out and out.splitlines()[-1].startswith("PLAN OK")


def test_small_plan_needs_no_design_note(tmp_path):
    plan = mutated(lambda p: p.update(kind="bug", requirements=["req-1"], milestones=[
        {"id": "M1", "layer": "backend", "covers": ["req-1"], "decision4": "undo", "tasks": [{"id": "T1", "covers": ["req-1"], "files": ["a.py"], "check": "pytest", "needs": []}]}]))
    code, out = design_run(tmp_path, plan, design=False)
    assert code == 0 and out.strip() == "PLAN OK 1 milestones 1 tasks"
    (tmp_path / "design.md").write_text("garbage")  # not read at all
    assert design_run(tmp_path, plan, design=False)[0] == 0


def test_design_note_sections_and_modules_are_required(tmp_path):
    code, out = design_run(tmp_path / "a", design="# design\n## Modules and boundaries\nnothing here\n")
    assert code == 1 and "design.md defines no module" in out
    assert "design.md has no `## Data flow` section" in out and "design.md has no `## ADRs raised` section" in out
    empty = design_note().replace("## Data flow\n- none\n", "## Data flow\n")
    code, out = design_run(tmp_path / "b", design=empty)
    assert code == 1 and "design.md `## Data flow` is empty" in out
    code, out = design_run(tmp_path / "c", design=design_note("### mod-app: The app\n- no paths line\n"))
    assert code == 1 and "design.md module mod-app has no `- paths:` globs" in out
    code, out = design_run(tmp_path / "d", design=design_note("### mod-app: A\n- paths: `**`\n### mod-app: B\n- paths: `x`\n"))
    assert code == 1 and "design.md defines module mod-app twice" in out


def test_task_module_must_be_defined_and_files_must_sit_in_a_module(tmp_path):
    ok = mutated(lambda p: [p["milestones"][0]["tasks"][0].update(module="mod-web"), p["milestones"][1]["tasks"][0].update(module=["mod-svc", "mod-web"])])
    code, out = design_run(tmp_path / "a", ok, design=two_modules())
    assert code == 0 and out.strip() == "PLAN OK 3 milestones 2 tasks", out
    bad = mutated(lambda p: p["milestones"][0]["tasks"][0].update(module="mod-nope"))
    code, out = design_run(tmp_path / "b", bad, design=two_modules())
    assert code == 1 and "PLAN FAIL M1/T1 names module mod-nope, which design.md does not define" in out
    odd = mutated(lambda p: p["milestones"][0]["tasks"][0].update(module=3))
    assert "M1/T1 module must be a module id or a list of them" in design_run(tmp_path / "c", odd, design=two_modules())[1]
    stray = mutated(lambda p: p["milestones"][0]["tasks"][0].update(module="mod-web", files=["a.tsx", "elsewhere/c.ts"]))
    code, out = design_run(tmp_path / "d", stray, design=two_modules())
    assert code == 1 and "PLAN FAIL M1/T1 file elsewhere/c.ts falls in no module of design.md" in out and "a.tsx falls" not in out


def test_module_paths_follow_the_boundary_map_glob_rules(tmp_path):
    glob_note = design_note("### mod-deep: Deep\n- paths: `src/**`, `docs/`, `one/*.py`\n")
    plan = mutated(lambda p: [p["milestones"][0]["tasks"][0].update(module="mod-deep", files=["src/a/b/c.ts", "docs/", "one/x.py"]), p["milestones"][1]["tasks"][0].update(module="mod-deep", files=["src/z.ts"])])
    code, out = design_run(tmp_path / "a", plan, design=glob_note)
    assert code == 0, out
    nested = mutated(lambda p: [p["milestones"][0]["tasks"][0].update(module="mod-deep", files=["one/two/x.py"]), p["milestones"][1]["tasks"][0].update(module="mod-deep", files=["src/z.ts"])])  # `*` stays in one folder
    assert "one/two/x.py falls in no module" in design_run(tmp_path / "b", nested, design=glob_note)[1]
    unticked = design_note("### mod-deep: Deep\n- paths: a.tsx, b.py\n")  # a comma list without backticks works too
    assert design_run(tmp_path / "c", mutated(lambda p: [t.update(module="mod-deep") for m in p["milestones"] for t in m.get("tasks", [])]), design=unticked)[0] == 0


def test_a_task_without_module_is_a_note_and_still_needs_a_module_for_its_files(tmp_path):
    plain = mutated(lambda p: p["milestones"][0]["tasks"][0].pop("module"))
    code, out = design_run(tmp_path / "a", plain)
    assert code == 0 and 'PLAN NOTE M1/T1 names no module: add "module"' in out
    code, out = design_run(tmp_path / "b", plain, design=two_modules().replace("`a.tsx`, ", ""))
    assert code == 1 and "M1/T1 file a.tsx falls in no module" in out


def test_existing_code_reused_paths_must_exist(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "real.py").write_text("x = 1\n")
    note = design_note(reused="- `src/real.py`: the helper\n- `src/ghost.py`: a file nobody wrote\n- `plain_word` is not a path\n")
    code, out = design_run(tmp_path / "changes", design=note)
    assert code == 1 and "design.md Existing code reused names src/ghost.py, which does not exist in the repo" in out and "real.py" not in out and "plain_word" not in out


def test_approved_design_note_is_frozen_and_files_outside_modules_are_notes(tmp_path):
    f, sha = committed(tmp_path)
    assert approved(f, sha)[0] == 0
    (f.parent / "design.md").write_text((f.parent / "design.md").read_text() + "\nmore\n")
    code, out = approved(f, sha)
    assert code == 1 and f"design.md changed since approved {sha}: owner approves a new revision" in out
    # a file outside every module is a note under --approved (a decided revision widens files), a failure before
    (tmp_path / "n").mkdir()
    g, sha2 = committed(tmp_path / "n")
    (g.parent / "design.md").write_text(design_note("### mod-app: A\n- paths: `a.tsx`\n"))
    git(tmp_path / "n", "add", "-A")
    git(tmp_path / "n", "commit", "-q", "-m", "narrow")
    sha2 = git(tmp_path / "n", "rev-parse", "HEAD")
    code, out = approved(g, sha2)
    assert code == 0 and "PLAN NOTE M2/T2 file b.py falls in no module" in out
    assert "falls in no module" in subprocess.run([sys.executable, str(SCRIPT), str(g)], capture_output=True, text=True).stdout


def test_design_note_is_a_protected_path():
    spec = importlib.util.spec_from_file_location("cp", SCRIPT)
    cp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cp)
    assert cp.is_protected("changes/2026-12-01-x/design.md")


def test_template_design_note_matches_the_template_plan(tmp_path):
    """references/design-template.md and plan-template.md pass together once the example's existing files exist."""
    refs = HERE.parent / "references"
    plan_text = (refs / "plan-template.md").read_text()
    sub = tmp_path / "changes" / "2026-11-24-saved-searches"
    sub.mkdir(parents=True)
    git(tmp_path, "init", "-q")
    for rel in ("src/ui/Button.tsx", "src/api/session.ts"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n")
    (sub / "plan.md").write_text(plan_text)
    (sub / "design.md").write_text((refs / "design-template.md").read_text())
    (sub / "intent.md").write_text("- outcome-1: a\n- outcome-2: b\n- constraint-1: c\n")
    (sub / "delta.md").write_text("### ADDED Requirements\n" + "".join(f"- req-{n}: When x, the system shall y [outcome-1]\n" for n in (1, 2, 3)))
    p = subprocess.run([sys.executable, str(SCRIPT), str(sub / "plan.md"), "--all"], capture_output=True, text=True)
    assert p.returncode == 0 and "PLAN OK 3 milestones 5 tasks" in p.stdout and "design.md" not in p.stdout, p.stdout


# ---- 1.6.0: the plan's `checks` ----
def test_checks_section_validates(tmp_path):
    good = {"complexity": {"tool": "eslint complexity", "max": 10}, "dependency_rules": [{"from": "src/ui/**", "may_not_import": "src/api/**", "why": "ui talks to the api layer only"}]}
    suites = {"suites": [{"name": "check-complexity", "cmd": "npx eslint ."}, {"name": "check-deps", "cmd": "npx depcruise src"}]}
    assert run(tmp_path, mutated(lambda p: p.update(checks=good, tests=suites)))[0] == 0
    code, out = run(tmp_path / "nosuite", mutated(lambda p: p.update(checks=good)))  # declared but never run by the gate
    assert code == 1 and "needs a suite named check-complexity" in out and "needs a suite named check-deps" in out, out
    legacy = {"complexity": {"tool": "gocyclo", "max": 15, "was": 20}}  # a repo already at 20 may ratchet to 15
    cx = {"suites": [{"name": "check-complexity", "cmd": "gocyclo -over 15 ."}]}
    assert run(tmp_path / "legacy", mutated(lambda p: p.update(checks=legacy, tests=cx)))[0] == 0
    assert run(tmp_path / "crap", mutated(lambda p: p.update(checks={"complexity": {"tool": "crap4j", "metric": "crap", "max": 6}}, tests=cx)))[0] == 0


def test_checks_section_refuses_a_loose_or_malformed_check(tmp_path):
    bad = [{}, {"other": 1}, {"complexity": {"max": 5}}, {"complexity": {"tool": "x", "max": 0}}, {"complexity": {"tool": "x", "max": True}},
           {"complexity": {"tool": "x", "metric": "loc", "max": 5}},
           {"complexity": {"tool": "x", "max": 11}},  # above the cyclomatic ceiling
           {"complexity": {"tool": "x", "metric": "crap", "max": 7}},  # above the CRAP ceiling
           {"complexity": {"tool": "x", "max": 12, "was": 10}},  # above what the repo enforces today: a threshold never goes up
           {"dependency_rules": []}, {"dependency_rules": [{"from": "a/**"}]}, {"dependency_rules": [{"from": "/abs", "may_not_import": "b/**"}]},
           {"dependency_rules": [{"from": "a/../b", "may_not_import": "c/**"}]}, {"dependency_rules": [{"from": "a/**", "may_not_import": "a/**"}]}]
    for i, c in enumerate(bad):
        code, out = run(tmp_path / str(i), mutated(lambda p: p.update(checks=c)))
        assert code == 1 and "PLAN FAIL" in out and "checks" in out, (c, out)


def test_adrs_is_an_optional_list_of_adr_paths(tmp_path):
    code, out = run(tmp_path, mutated(lambda p: p.update(adrs=["docs/adr/0007-use-a-queue.md"])))
    assert code == 0 and out.startswith("PLAN OK")
    for bad in ("docs/adr/0007-use-a-queue.md", ["docs/adr/7-x.md"], ["docs/adr/../x/0001-a.md"], ["src/0001-a.md"], ["docs/adr/0001-a.md"] * 2):
        code, out = run(tmp_path, mutated(lambda p: p.update(adrs=bad)))
        assert code != 0 and "adrs " in out, bad


def test_open_questions_section_is_parsed_and_none_counts_as_empty(tmp_path):
    f = write_plan(tmp_path, VALID)
    intent = f.parent / "intent.md"
    base = intent.read_text()
    for body, fails in (("None.", False), ("None. (Every question is answered.)", False), ("", False),
                        ("- Should shared searches expire?", True)):
        intent.write_text(base + f"\n## Open questions\n{body}\n\n## Success signal\nx\n")
        out = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True).stdout
        assert ("intent.md has an open question: - Should shared searches expire?" in out) == fails, out


def test_a_task_names_standards_that_exist_and_a_code_task_without_them_is_a_note(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "AGENTS.md").write_text("# rules\n")
    code, out = run(tmp_path, VALID)
    assert code == 0 and "PLAN NOTE M1/T1 owns code files but names no `standards`" in out
    named = mutated(lambda p: p["milestones"][0]["tasks"][0].update(standards=["AGENTS.md#commands"]))
    code, out = run(tmp_path, named)
    assert code == 0 and "M1/T1 owns code files" not in out
    docs_only = mutated(lambda p: p["milestones"][0]["tasks"][0].update(files=["README.md"]))
    assert "M1/T1 owns code files" not in run(tmp_path, docs_only)[1]


def test_a_standards_path_that_is_missing_or_malformed_is_refused(tmp_path):
    git(tmp_path, "init", "-q")
    missing = mutated(lambda p: p["milestones"][0]["tasks"][0].update(standards=["docs/none.md"]))
    code, out = run(tmp_path, missing)
    assert code == 1 and "M1/T1 standards names docs/none.md, which does not exist in the repo" in out
    for bad in (["/etc/passwd"], ["../x.md"], "AGENTS.md"):
        code, out = run(tmp_path, mutated(lambda p, b=bad: p["milestones"][0]["tasks"][0].update(standards=b)))
        assert code == 1 and "M1/T1 standards" in out
