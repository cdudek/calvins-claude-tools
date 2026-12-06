import copy
import importlib.util
import re
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
SCRIPT = HERE / "goal-brief.py"
TEMPLATE = HERE.parent / "references" / "plan-template.md"
INTENT = "# intent\n- outcome-1: people save a search\n- constraint-1: guests keep today's search\n"
R1, R2, R3 = ("req-1", "req-2", "req-3")

# The tests own their plan fixture, so the reference template can change without breaking them.
M1 = {"id": "M1", "layer": "components", "covers": [R1, R2], "tasks": [
    {"id": "T1", "covers": [R2], "files": ["src/ui/SavedSearchChip.tsx", "src/ui/SavedSearchChip.test.tsx"], "check": "npm test -- SavedSearchChip", "needs": []},
    {"id": "T2", "covers": [R1], "files": ["src/ui/SaveButton.tsx", "src/ui/SaveButton.test.tsx"], "check": "npm test -- SaveButton", "needs": []},
    {"id": "T3", "covers": [R1, R2], "files": ["src/app/preview/saved-search/page.tsx"], "check": "npm run typecheck", "needs": []}]}
M2_OPEN = {"id": "M2", "layer": "backend", "covers": [R1, R3], "risky": True}  # not detailed yet
M3_OPEN = {"id": "M3", "layer": "screens", "covers": [R2, R3]}
M2 = {"id": "M2", "layer": "backend", "covers": [R1, R3], "tasks": [
    {"id": "T4", "covers": [R1, R3], "files": ["src/api/s.ts"], "check": "npm test -- api", "needs": ["T1"]}]}
M2_RISKY = {**M2, "risky": True, "surface": [{"exposure": "list endpoint", "requirement": R1, "scenario": "guest-reads-list"}]}
M3 = {**M3_OPEN, "tasks": [{"id": "T5", "covers": [R2, R3], "files": ["src/app/search/page.tsx"], "check": "npm run typecheck", "needs": ["T4"]}]}
BASE = {"change": "2026-11-24-saved-searches", "base": "main", "goalTurns": 12, "requirements": [R1, R2, R3]}


def plan_text(milestones=None, **top):
    plan = {**copy.deepcopy(BASE), "milestones": copy.deepcopy(milestones or [M1, M2_OPEN, M3_OPEN]), **top}
    return "# Plan\n\n```json factory\n" + json.dumps(plan, indent=1) + "\n```\n\n## Progress log\n"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def repo(tmp_path, text=None, reqs=(R1, R2, R3), intent=True, sub=""):
    """A git repo with plan.md, delta.md and intent.md (in the folder sub) committed; returns (plan file, approved sha)."""
    tmp_path.mkdir(exist_ok=True)
    git(tmp_path, "init", "-q")
    d = tmp_path / sub
    d.mkdir(parents=True, exist_ok=True)
    plan = d / "plan.md"
    plan.write_text(text or plan_text())
    (d / "delta.md").write_text("# delta\n### ADDED Requirements\n" + "".join(f"- {r}: When ..., the system shall ... [outcome-1]\n" for r in reqs))
    if intent:
        (d / "intent.md").write_text(INTENT)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "plan")
    return plan, git(tmp_path, "rev-parse", "HEAD")


def brief(plan, mid, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), str(plan), mid, *extra], capture_output=True, text=True)


def run(tmp_path, mid, text=None, headless=False, **kw):
    plan, sha = repo(tmp_path, text, **kw)
    p = brief(plan, mid, "--approved", sha, *(["--headless"] if headless else []))
    return p.returncode, p.stdout, tmp_path / f"kickoff-{mid.lstrip('-')}.md"


def goal_of(out):
    g = out.split("-#-#- GOAL -#-#-\n")[1].split("\n")[0]
    assert len(g) < 4000 and g.startswith("/goal Met when any one of these is true. 1) ")
    return g


def turns_of(out):
    return out.split("--max-turns ")[2].split(" ")[0]  # needs --headless: the comment line is the first match


def test_template_passes_check_plan(tmp_path):
    plan, sha = repo(tmp_path, TEMPLATE.read_text())
    p = subprocess.run([sys.executable, str(HERE / "check-plan.py"), str(plan), "--approved", sha], capture_output=True, text=True)
    assert p.returncode == 0 and "PLAN OK" in p.stdout and "PLAN FAIL" not in p.stdout  # a missing design.md is only a note under --approved


def test_headless_keeps_the_max_turns_command(tmp_path):
    code, out, kick = run(tmp_path, "M1", headless=True)
    run_line = out.split("-#-#- RUN -#-#-\n")[1].split("\n")[1]
    # M1: components layer (UI), not risky, 3 tasks -> 2 x 10 x (3*3 + 3 + 0 + 1) = 260
    assert code == 0 and run_line.startswith("claude -p ") and "--max-turns 260 " in run_line and "--max-budget-usd" not in run_line


def test_missing_approved_refused(tmp_path):
    plan, _ = repo(tmp_path)
    p = brief(plan, "M1")
    assert p.returncode == 1 and "BRIEF FAIL pass --approved <sha>, the commit the owner approved" in p.stdout
    assert not (tmp_path / "kickoff-M1.md").exists()


def test_plan_changed_after_approval_refused(tmp_path):
    plan, sha = repo(tmp_path)
    plan.write_text(plan.read_text().replace('"goalTurns": 12', '"goalTurns": 99'))
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 1 and f"BRIEF FAIL plan.md changed since approved {sha}" in p.stdout
    assert not (tmp_path / "kickoff-M1.md").exists()


def test_missing_intent_refused(tmp_path):
    code, out, kick = run(tmp_path, "M1", intent=False)
    assert code == 1 and "BRIEF FAIL missing intent.md next to the plan" in out and not kick.exists()


def test_every_task_in_a_builder_and_work_moves_by_worktree(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "Every task runs in a factory:builder subagent" in k and "even a one-line fix" in k
    assert "you only start worktrees, run checks, merge and log" in k
    assert "the next pass gets the same path" in k and "Never patch files" in k and "rtk proxy git diff" in k


FULL = [M1, M2, M3]


def risky_text():
    return plan_text([M1, M2_RISKY, M3_OPEN])


def test_risky_milestone_gets_security_review(tmp_path):
    code, out, kick = run(tmp_path, "M2", risky_text())
    k = kick.read_text()
    assert code == 0 and "security review" in k and "auth, money, consent or data exposure" in k
    assert "Opus 5.5 high" in k and "gpt-6.2-astra" in k and "ux-verifier" not in k  # backend: no gallery
    assert "fix every High" not in k
    assert "only inside the task's own files and its allowTestEdits" in k
    assert "is a `gap`: see the gap lane under Verify" in k


def test_bug_is_a_plan_with_a_pinned_failing_test(tmp_path):
    task = {"id": "T1", "covers": [R1], "files": ["src/login.ts"], "check": "npm test -- login", "needs": []}
    ms = [{"id": "M1", "layer": "rest", "covers": [R1], "tasks": [task]}]
    code, out, kick = run(tmp_path, "M1", plan_text(ms, kind="bug", requirements=[R1]), reqs=(R1,))
    k = kick.read_text()
    assert code == 0, out
    assert "first commit holds only the failing regression test" in k and "run the task's check with the worktree at that commit" in k
    assert "`python3 .factory/task-step.py pin plan.md M1 <failing-test SHA> --approved " in k and "later `finish` passes `--pin`" in k
    code, out, kick = run(tmp_path / "f", "M1", plan_text(ms, kind="feature", requirements=[R1]), reqs=(R1,))
    assert code == 0 and "task-step.py pin" not in kick.read_text() and "failing regression test" not in kick.read_text()


def test_small_flag_is_gone(tmp_path):
    p = subprocess.run([sys.executable, str(SCRIPT), "--small", "2026-11-24-fix-login", "Fix it.", "--check", "npm test"],
                       capture_output=True, text=True, cwd=tmp_path)
    assert p.returncode != 0 and not (tmp_path / "changes").exists() and "--small" not in SCRIPT.read_text()


def test_all_needs_the_first_milestone_detailed_and_no_hold_without_integration(tmp_path):
    code, out, kick = run(tmp_path / "a", "--all", plan_text([M2_OPEN, M3_OPEN]))
    assert code == 1 and "BRIEF FAIL M2 has no tasks: nothing is ready" in out and not kick.exists()
    assert out.count("M2 has no tasks") == 1  # one source: check_plan.validate(..., every=True)
    code, out, kick = run(tmp_path / "b", "--all", plan_text(FULL, hold="owner restores billing"))
    assert code == 1 and "BRIEF FAIL --all cannot run with a hold and no `integration`" in out and not kick.exists()
    plan, _ = repo(tmp_path / "c", plan_text(FULL))
    p = brief(plan, "--all")
    assert p.returncode == 1 and "BRIEF FAIL pass --approved" in p.stdout


def ship_of(kick_text):
    return kick_text.split("Ship, in this order")[1]


M2_PART = {**M2, "covers": [R1], "tasks": [{**M2["tasks"][0], "covers": [R1]}]}
M3_LATER = {**M3_OPEN, "covers": [R3]}
PARTIAL = [M1, M2_PART, M3_LATER]  # M1, M2 ready; M3 has no tasks; req-3 is only M3's


def test_undetailed_milestone_refused(tmp_path):
    code, out, kick = run(tmp_path, "M2")
    assert code == 1 and "BRIEF FAIL M2 has no tasks" in out and not kick.exists()


def test_bad_plan_refused(tmp_path):
    text = plan_text().replace('"change": "2026-11-24-saved-searches"', '"change": "saved-searches"')
    code, out, kick = run(tmp_path, "M1", text)
    assert code == 1 and "BRIEF FAIL change must be the dated slug" in out and not kick.exists()


def test_every_agent_runs_in_the_foreground(tmp_path):
    # an unattended run exits under a background agent (a beta milestone, 2026-11-25)
    code, out, kick = run(tmp_path, "M1")
    assert code == 0 and "`run_in_background: false` on every Agent call" in kick.read_text()


def test_sized_plan_names_model_effort_and_verifier(tmp_path):
    m = copy.deepcopy(M1)
    m["tasks"][0].update(model="haiku", effort="low")
    m["verifier"] = {"model": "sonnet", "effort": "high"}
    _, out, kick = run(tmp_path, "M1", plan_text([m, M2_OPEN, M3_OPEN]))
    k = kick.read_text()
    assert "Builder effort: low. Builder model: haiku." in k and "Builder effort: high." in k
    assert "Pass each task's builder model and effort to its Agent call" in k
    assert "factory:verifier (pass model sonnet and effort high to the Agent call) on the final commit" in k


KICKOFF_STANCE = "Do reversible steps yourself and keep going: create a missing branch, rerun a check, recreate a worktree. One milestone never stops the run: a limit hit in a milestone parks that milestone (see Decide or park) and the run goes on. Stop everything only for a missing credential or tool, money, or an irreversible or destructive act."


def with_origin(tmp_path, integ="integration/v1-beta", push_base=True, **top):
    """A repo whose origin is a local bare repo holding main; returns (plan, approved sha, bare path)."""
    work = tmp_path / "work"
    plan, sha = repo(work, plan_text(integration=integ, **top))
    git(work, "branch", "-M", "main")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(work, "remote", "add", "origin", str(bare))
    if push_base:
        git(work, "push", "-q", "origin", "main")
    return plan, sha, bare


def heads(bare):
    return git(bare, "for-each-ref", "--format=%(refname:short)", "refs/heads")


def test_integration_exists_on_origin_nothing_changes(tmp_path):
    plan, sha, bare = with_origin(tmp_path)
    git(bare, "branch", "integration/v1-beta", "main")
    before = heads(bare)
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 0 and "-#-#- PREFLIGHT -#-#-\nintegration/v1-beta exists on origin" in p.stdout
    assert heads(bare) == before


def test_missing_integration_is_created_from_the_approved_sha(tmp_path):
    plan, sha, bare = with_origin(tmp_path)
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 0 and f"integration/v1-beta is the local integration ref at {sha}" in p.stdout
    assert heads(bare) == "main"  # the briefing never pushes: a push can start paid CI before spend, hold and owner actions are checked
    assert git(plan.parent, "rev-parse", "refs/factory/2026-11-24-saved-searches/integration") == sha


def test_missing_integration_with_unrelated_history_fails_with_the_command(tmp_path):
    plan, sha, bare = with_origin(tmp_path, push_base=False)
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    (other / "f.txt").write_text("x")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "unrelated base")
    git(other, "push", "-q", str(bare), "HEAD:refs/heads/main")
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 1 and "BRIEF FAIL" in p.stdout
    assert "shares no history with main" in p.stdout and "NEXT: FIX" in p.stdout
    assert "integration/v1-beta" not in heads(bare)


def load_brief():
    spec = importlib.util.spec_from_file_location("goal_brief", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_bad_integration_or_base_names_are_rejected_before_any_git_call(tmp_path):
    for i, (integ, top) in enumerate((("-evil", {}), ("a..b", {}), ("x.lock", {}), ("integration/ok", {"base": "-b"}))):
        (tmp_path / str(i)).mkdir()
        plan, sha, bare = with_origin(tmp_path / str(i), integ=integ, **top)
        p = brief(plan, "M1", "--approved", sha)
        assert p.returncode == 1 and "BRIEF FAIL plan" in p.stdout and "not a valid branch name" in p.stdout, (integ, p.stdout)
        assert heads(bare) == "main"


def test_refs_come_after_a_double_dash(tmp_path):
    gb, calls = load_brief(), []

    def fake(cwd, *args):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "" if args[0] == "ls-remote" else "a" * 40 if args[0] == "merge-base" else "x", "")
    gb.git_out = fake
    ok, _ = gb.preflight_integration(tmp_path / "plan.md", {"integration": "integration/v1", "base": "main"}, "abc1234")
    assert ok
    by = {c[0]: c for c in calls}
    assert by["ls-remote"][by["ls-remote"].index("--") + 1:] == ("origin", "integration/v1")
    assert by["fetch"][by["fetch"].index("--") + 1:] == ("origin", "main")
    assert by["merge-base"][by["merge-base"].index("--") + 1:] == ("abc1234", "FETCH_HEAD")


def test_credentials_are_stripped_from_git_errors(tmp_path):
    scrub = load_brief().scrub
    assert scrub("fatal: unable to access 'https://user:s3cret@host.example/x.git/': nope") == "fatal: unable to access 'https://host.example/x.git/': nope"
    assert "s3cret" not in scrub("ssh://deploy:s3cret@host/x and https://tok@h/y")
    plan, sha, bare = with_origin(tmp_path)
    git(tmp_path / "work", "remote", "set-url", "origin", "https://user:s3cret@127.0.0.1:1/x.git")
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 1 and "could not read origin" in p.stdout and "s3cret" not in p.stdout + p.stderr


def test_only_integration_branches_are_pushed(tmp_path):
    plan, sha, bare = with_origin(tmp_path, integ="release/v1")
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 0 and "local integration ref" in p.stdout  # any integration name is seeded locally; nothing is pushed
    assert heads(bare) == "main"


def test_gap_lane_names_the_may_touch_globs_and_the_log_line(tmp_path):
    ms = [{**M1, "mayTouch": ["src/api/*", "tests/api/"]}, M2_OPEN, M3_OPEN]
    code, out, kick = run(tmp_path, "M1", plan_text(ms))
    k = kick.read_text()
    assert code == 0 and "labels every FAIL `bug` or `gap`" in k
    assert "matches M1's mayTouch (`src/api/*`, `tests/api/`)" in k and "`GAP-FIX M1 round=<n> files=<a,b> tests=<c,d>`" in k
    assert "one fix task `M1-gap<n>`" in k and "`--task M1-gap<n>` integrity" in k and "up to 3 rounds" in k and "A gap after round 3" in k
    assert "a `gap` FAIL to the gap lane" in k


def test_kickoff_comes_from_the_template_with_no_placeholder_left(tmp_path):
    for name, mid, text in (("one", "M1", plan_text()), ("all", "--all", plan_text(FULL, integration="integ")), ("hold", "M2", plan_text([M1, M2_RISKY, M3_OPEN], hold="x y"))):
        code, out, kick = run(tmp_path / name, mid, text)
        assert code == 0 and "{{" not in kick.read_text() and "}}" not in kick.read_text() and "@@" not in kick.read_text(), name
    assert (HERE.parent / "templates" / "kickoff.md").read_text().startswith("@@ top")


def test_milestone_id_with_a_letter_suffix_gets_a_brief(tmp_path):
    ms = [{**M1, "id": "M2a", "mayTouch": ["src/api/*"]}, M2_OPEN, M3_OPEN]
    code, out, kick = run(tmp_path, "M2a", plan_text(ms))
    k = kick.read_text()
    assert code == 0 and "milestone/2026-11-24-saved-searches-M2a" in k and "`M2a-gap<n>`" in k


def test_gap_rounds_key_sets_the_cap_in_the_kickoff(tmp_path):
    ms = [{**M1, "mayTouch": ["src/api/*"], "gapRounds": 5}, M2_OPEN, M3_OPEN]
    code, out, kick = run(tmp_path, "M1", plan_text(ms))
    k = kick.read_text()
    assert code == 0 and "up to 5 rounds per milestone" in k and "A gap after round 5" in k and "worktree `2026-11-24-saved-searches-M1-gap<n>`" in k
    code, out, kick = run(tmp_path / "bad", "M1", plan_text([{**ms[0], "gapRounds": 6}, M2_OPEN, M3_OPEN]))
    assert code == 1 and "BRIEF FAIL M1 gapRounds must be a whole number from 1 to 5" in out


STANDING = "Owner standing approval (2026-11-26):\n- Test edits that only add cases are fine.\n- Handover files in the change folder are fine.\n"


def with_standing(tmp_path, text=STANDING, **kw):
    """plan.md, delta.md, intent.md and standing.md committed together; returns (plan file, approved sha)."""
    plan, _ = repo(tmp_path, **kw)
    (plan.parent / "standing.md").write_text(text)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "standing")
    return plan, git(tmp_path, "rev-parse", "HEAD")


def test_standing_approval_is_included_verbatim_from_the_approved_commit(tmp_path):
    plan, sha = with_standing(tmp_path)
    p = brief(plan, "M1", "--approved", sha)
    k = (tmp_path / "kickoff-M1.md").read_text()
    assert p.returncode == 0 and "\n## Standing approval (owner)\n\n" + STANDING.strip() + "\n" in k and "{{" not in k
    assert k.index("## Standing approval (owner)") < k.index("## Build")


def test_no_standing_file_leaves_no_standing_section(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    assert code == 0 and "Standing approval" not in kick.read_text() and "{{standing}}" not in kick.read_text()


def test_standing_changed_or_added_after_approval_fails_the_brief(tmp_path):
    plan, sha = with_standing(tmp_path)
    (plan.parent / "standing.md").write_text(STANDING + "- Anything goes.\n")  # the working file is not what the owner approved
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 1 and f"BRIEF FAIL standing.md changed since approved {sha}" in p.stdout
    (plan.parent / "standing.md").write_text(STANDING)
    assert brief(plan, "M1", "--approved", sha).returncode == 0
    plan2, sha2 = repo(tmp_path / "late")  # no standing.md at the approved commit
    (plan2.parent / "standing.md").write_text("Everything is allowed.\n")
    p = brief(plan2, "M1", "--approved", sha2)
    assert p.returncode == 1 and "standing.md changed since approved" in p.stdout
    assert not (tmp_path / "late" / "kickoff-M1.md").exists()


def load_goal_brief():
    sp = importlib.util.spec_from_file_location("gb", SCRIPT)
    gb = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(gb)
    return gb


def test_trigger_edits_hint_matches_directories_and_globs_like_integrity():
    gb = load_goal_brief()
    plan = {"tests": {"triggers": [{"paths": ["db/**/*.sql"], "run": "x", "why": "w", "edits": ["db/schema.test.ts"]},
                                   {"paths": ["web/**"], "run": "y", "why": "w", "edits": ["web/a.test.ts"]}]}}
    assert gb.trigger_edits(plan, {"files": ["db/migrations/"]}) == ["db/schema.test.ts"]  # task directory under the glob's prefix
    assert gb.trigger_edits(plan, {"files": ["db/migrations/*.sql"]}) == ["db/schema.test.ts"]
    assert gb.trigger_edits(plan, {"files": ["db/migrations/001.sql"]}) == ["db/schema.test.ts"]
    assert gb.trigger_edits(plan, {"files": ["db/"]}) == ["db/schema.test.ts"]  # directory above the prefix
    assert gb.trigger_edits(plan, {"files": ["db/readme.md"]}) == []  # a plain file must match the glob
    assert gb.trigger_edits(plan, {"files": ["docs/"]}) == []
    assert gb.trigger_edits(plan, {"files": ["web/x/y.ts", "db/readme.md"]}) == ["web/a.test.ts"]


def test_an_uncommitted_factory_refresh_fails_the_brief_until_it_is_committed(tmp_path):
    plan, sha = repo(tmp_path)
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "check-plan.py").write_text("# refreshed by the hook\n")
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 1 and "BRIEF FAIL .factory/ has uncommitted script changes (.factory/check-plan.py)" in p.stdout, p.stdout
    git(tmp_path, "add", ".factory")
    git(tmp_path, "commit", "-q", "-m", "chore(factory): refresh scripts")
    assert brief(plan, "M1", "--approved", sha).returncode == 0


def test_the_import_cache_in_factory_is_not_an_uncommitted_refresh(tmp_path):
    plan, sha = repo(tmp_path)
    (tmp_path / ".factory" / "__pycache__").mkdir(parents=True)
    (tmp_path / ".factory" / "__pycache__" / "check-plan.cpython-311.pyc").write_bytes(b"\0")
    assert brief(plan, "M1", "--approved", sha).returncode == 0


CH = "2026-11-24-saved-searches"
INTEG = plan_text(FULL, integration="integration/v1-beta")


def all_run(tmp_path, text, sha_plan=None):
    plan, sha = repo(tmp_path, text)
    p = brief(plan, "--all", "--approved", sha)
    return p.returncode, p.stdout, tmp_path / "kickoff-all.md"


def test_all_skips_a_milestone_branch_merged_into_origin_target(tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    work = tmp_path / "w"
    plan, sha = repo(work, INTEG)
    git(work, "remote", "add", "origin", str(bare))
    git(work, "push", "-q", "origin", "HEAD:refs/heads/main", "HEAD:refs/heads/integration/v1-beta")
    git(work, "checkout", "-q", "-b", f"milestone/{CH}-M1")
    (work / "m1.txt").write_text("m1")
    git(work, "add", "m1.txt")
    git(work, "commit", "-q", "-m", "m1")
    git(work, "push", "-q", "origin", f"HEAD:refs/heads/milestone/{CH}-M1")
    git(work, "checkout", "-q", "-")
    git(work, "merge", "-q", "--no-ff", "-m", "hold merge M1", f"milestone/{CH}-M1")  # the hold flow's --no-ff merge
    git(work, "push", "-q", "origin", "HEAD:refs/heads/integration/v1-beta")
    git(work, "reset", "-q", "--hard", sha)
    p = brief(plan, "--all", "--approved", sha)
    assert p.returncode == 0, p.stdout
    assert f"M1 (milestone/{CH}-M1 is merged into integration/v1-beta)" in p.stdout
    assert f"on branch `milestone/{CH}-M2`" in (work / "kickoff-all.md").read_text()


def test_all_keeps_a_milestone_branch_just_cut_at_the_target_tip(tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    work = tmp_path / "w"
    plan, sha = repo(work, INTEG)
    git(work, "remote", "add", "origin", str(bare))
    git(work, "push", "-q", "origin", "HEAD:refs/heads/main", "HEAD:refs/heads/integration/v1-beta", f"HEAD:refs/heads/milestone/{CH}-M1")
    p = brief(plan, "--all", "--approved", sha)
    assert p.returncode == 0 and "SKIPPED" not in p.stdout, p.stdout


def ux_kickoff(tmp_path, **top):
    (tmp_path / "docs" / "ux").mkdir(parents=True)
    (tmp_path / "docs" / "ux" / "guidelines.md").write_text("# rules\n")
    (tmp_path / "docs" / "ux" / "sitemap.md").write_text("# sitemap\n")
    code, out, kick = run(tmp_path, "M1", plan_text(**top))
    assert code == 0, out
    return kick.read_text()


def test_ux_checks_absent_keeps_todays_brief(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "ux-verifier" in k and "Checks brief" not in k and "AI slop" not in k


def test_ux_checks_brief_lists_exactly_the_enabled_checks(tmp_path):
    k = ux_kickoff(tmp_path, uxChecks={"lawsOfUx": True, "interaction": "docs/ux/guidelines.md", "ia": True, "sitemap": "docs/ux/sitemap.md", "slop": True, "impeccable": True, "product": "docs/ux/sitemap.md"})
    brief_text = k.split("Checks brief")[1].split("\n")[0]
    assert "Laws of UX (all 30)" in brief_text and "interaction `docs/ux/guidelines.md`" in brief_text
    assert "information architecture (sitemap `docs/ux/sitemap.md`)" in brief_text and "AI slop" in brief_text
    assert "npx -y impeccable@4.9.1 detect --json" in brief_text and "product `docs/ux/sitemap.md`" in brief_text
    assert "`check | verdict | evidence` block per optional check" in brief_text and "`gap`" in brief_text


def test_ux_checks_all_off_and_backend_milestone(tmp_path):
    k = ux_kickoff(tmp_path, uxChecks={})
    assert "No optional check is on." in k
    code, out, kick = run(tmp_path / "b", "M2", plan_text([M1, M2_RISKY, M3_OPEN], uxChecks={"slop": True}))  # backend milestone: no ux step at all
    assert code == 0 and "Checks brief" not in kick.read_text()


D4 = {
    "undo": ({}, "🟢 Undo: A revert fixes it."),
    "repair": ({"chose": "a column", "over": ["a table", "a view"], "why": "smaller", "tiesUs": "the name"}, "🟡 Repair: Chose a column over a table, a view: smaller."),
    "migrate": ({"options": [{"option": "A", "tiesUs": "x"}, {"option": "B", "tiesUs": "y"}], "affected": ["support", "ops"], "who": "Dana"},
                "🟠 Migrate: support, ops must change. Dana chose A."),
    "answer": ({"facts": [{"fact": "f", "basis": "observed"}], "open": ["q1", "q2"], "decider": "Dana"}, "🔴 Answer: Dana decides. Open: 2 questions."),
}


def d4_out(tmp_path, level, template=None):
    decision, _ = D4[level]
    m = {**M1, "decision4": level, **({"decision": decision} if decision else {})}
    plan, sha = repo(tmp_path, plan_text([m, M2_OPEN, M3_OPEN]))
    if template is not None:
        (tmp_path / ".github").mkdir()
        (tmp_path / ".github" / "PULL_REQUEST_TEMPLATE.md").write_text(template)
    brief(plan, "M1", "--approved", sha)
    return (tmp_path / "kickoff-M1.md").read_text()


def test_pr_gets_a_decision4_section_for_each_level(tmp_path):
    for level, (_, line) in D4.items():
        out = d4_out(tmp_path / level, level)
        assert f"## Decision4\n     {line}" in out, level


def test_pr_template_with_a_decision4_heading_is_filled_not_duplicated(tmp_path):
    out = d4_out(tmp_path, "undo", "## Summary\n\n## Decision4\n")
    assert "fill that section with `🟢 Undo: A revert fixes it.`" in out and "## Decision4\n     " not in out


def test_milestone_without_decision4_gets_no_section(tmp_path):
    assert "## Decision4" not in run(tmp_path, "M1")[2].read_text()


# ---- 0.15.0: the kickoff and goal run on the ledger commands, and nothing in them stops the run ----

def done_cmd(sha, scope=""):
    return f"python3 .factory/task-step.py done plan.md{scope} --approved {sha}"


def digest_flag():
    return "--scen" + "arios-digest"


def test_ui_milestone_brief(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    assert code == 0
    goal, k = goal_of(out), kick.read_text()
    assert "1) SHIPPED: `task-step.py done --scope M1` printed DONE SHIPPED" in goal
    assert "2) PARKED:" in goal and "DONE PARKED" in goal and "3) INCOMPLETE: after 12 turns" in goal and "the UX verdict" in goal
    assert len(goal) < 700 and not re.search(r"\b(BLOCKED|HOLD)\b", goal)
    assert "created by `start plan.md M1 <task id> --approved " in k and "never by the Agent tool's worktree isolation" in k
    assert "~/.factory/" + "scen" + "arios" + f"/{tmp_path.name}/2026-11-24-saved-searches/" in k and "ux-verifier" in k
    assert "Builder effort: high." in k and "gpt-6.2-astra" not in k  # M1 is not risky
    assert "-#-#- RUN -#-#-" not in out and "claude" not in out.replace("claude.ai", "") and "append-system-prompt" not in out and "--max-turns" not in out


def test_kickoff_names_the_commands_in_order_and_the_relaunch_command(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "{{" not in k
    relaunch = "/factory:run 2026-11-24-saved-searches"
    assert f'`launch --kickoff kickoff-M1.md --relaunch "{relaunch}"` first, before any dispatch' in k
    assert f"end every entry with `to continue: {relaunch}`" in k
    assert "goal-brief.py" not in k and "claude " not in k.replace("claude.ai", "")  # no relaunch command with a SHA, no launch line
    order = [k.index(x) for x in ("1. `launch", "2. `preflight`", "3. `runnable`", "4. Per milestone", "5. `open", "6. `done`")]
    assert order == sorted(order)
    for needle in ("Every FAIL ends with one `NEXT:` line", "`DECIDE` (record it with `decide`", "`OPEN <command>`", "`RETRY <counter>`", "`FIX <command>`",
                   "You never write or edit ledger state by hand", "`release-merge` never merges into the base branch",
                   "`gate <M>` (exit 3 `GATE PENDING`: call it again", "`finish <M> <T>` (exit 3: call it again)", "Migration rules are for information",
                   "`drop <M> <T>` reverts a task that verification opened", "Production acts are never part of a run", "An UNVERIFIED row is not a pass"):
        assert needle in k, needle
    assert k.index("## Verify") < k.index("`gate plan.md M1") < k.index("verify plan.md M1 --report") < k.index("## Ship") < k.index("## End")


def test_the_end_block_uses_the_done_output_and_applies_the_delta_only_on_apply(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(FULL, integration="integration/v1-beta"))
    sha = git(tmp_path, "rev-parse", "HEAD")
    k = kick.read_text()
    assert code == 0 and f"Run `{done_cmd(sha)}` when `runnable` prints `RUNNABLE none`" in k
    for needle in ("`DONE SHIPPED ...`: end with a last message that starts with `SHIPPED`", "`DONE PARKED <n> open`: end with a last message that starts with `PARKED`",
                   "`DONE CONTINUE <n> runnable`", "only on `DELTA APPLY`", "On `DELTA WITHHOLD` leave `specs/` alone", "run `integrate <M>` for that milestone again", "`feat(spec): apply delta <slug>`", "never pass it by hand", "task-step.py digest"):
        assert needle in k, needle
    assert "apply changes/" not in k and "the delta, as your own commit: apply" not in k  # never applied unconditionally in the last milestone


def test_a_single_milestone_run_ends_on_its_own_scope_and_all_ends_on_the_plan(tmp_path):
    code, out, _ = run(tmp_path / "one", "M1")
    assert code == 0 and "`task-step.py done --scope M1`" in goal_of(out)
    code, out, kick = run(tmp_path / "all", "--all", plan_text(FULL))
    goal = goal_of(out)
    assert code == 0 and "`task-step.py done`" in goal and "--scope" not in goal and "after 36 turns" in goal
    assert "every milestone in order (M1, M2, M3)" in kick.read_text()


def test_integration_plan_integrates_locally_and_releases_once(tmp_path):
    code, out, kick = run(tmp_path, "M1", plan_text([M1, M2, M3], integration="integration/v1-beta"))
    k = kick.read_text()
    assert code == 0 and "`python3 .factory/task-step.py integrate plan.md M1 --approved " in k and "Nothing is pushed until the release step" in k
    assert "one PR into" not in k
    assert "refs/factory/2026-11-24-saved-searches/integration:refs/heads/integration/v1-beta" in k
    assert "gh pr create --base main --head integration/v1-beta" in k and "listing the migration rules and every open item" in k
    assert "It never merges" in k and "never merge or arm auto-merge yourself" in k.lower()


def test_a_plan_without_integration_hands_each_milestone_pr_to_the_owner_through_release_merge(tmp_path):
    code, out, kick = run(tmp_path, "M1", plan_text(FULL))
    k = kick.read_text()
    assert code == 0 and "`release-merge plan.md --M M1 --pr <n> --approved " in k and "the owner merges, and the next milestone waits" in k
    assert "gh pr merge" not in k


def test_an_owner_merge_or_a_risky_milestone_hands_the_pr_to_the_owner(tmp_path):
    for i, (top, ms) in enumerate((({"merge": "owner"}, FULL), ({"deployOnMerge": True}, FULL), ({"integration": "integration/v1-beta"}, [M1, M2_RISKY, M3]))):
        code, out, kick = run(tmp_path / str(i), "M3", plan_text(ms, **top))
        k = kick.read_text()
        assert code == 0 and "prints `HANDOFF <url>`" in k and "gh pr merge" not in k, top
        assert "BLOCKED" not in k and "BLOCKED" not in goal_of(out)


def test_a_hold_pushes_and_merges_nothing_into_base(tmp_path):
    hold = "owner restores GitHub billing on the account"
    code, out, kick = run(tmp_path, "M2", plan_text([M1, M2_RISKY, M3_OPEN], hold=hold))
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and "gh pr create" not in k and "gh pr merge" not in k
    assert f"the owner action `{hold}` comes first" in k and "`done` lists the owner action as an open item" in k
    assert f"The plan has a `hold`: the owner action `{hold}` comes after the run" in k and not re.search(r"\bHOLD\b", k + goal)
    code, out, kick = run(tmp_path / "all", "--all", plan_text(FULL, integration="integration/v1-beta", hold=hold))
    k = kick.read_text()
    assert code == 0 and k.count("run `integrate plan.md M") == 3 and "git merge --no-ff" not in k and "HOLD-MERGED" not in k
    assert "The next milestone is cut from the integration tip, which now holds M" in k


def test_a_risky_milestone_runs_review_and_verifier_together_then_gates(tmp_path):
    code, out, kick = run(tmp_path, "M2", risky_text())
    k = kick.read_text()
    assert code == 0 and "security review" in k and "auth, money, consent or data exposure" in k and "Opus 5.5 high" in k and "gpt-6.2-astra" in k
    assert "One message, two Agent calls, both on the <final SHA>" in k and "start them together, never one after the other" in k
    assert "`FINISH` lines (the gate runs after this agent" in k and "it records the round in the ledger" in k
    assert "run the `OPEN` command it names and go on with what is still runnable" in k
    order = [k.index(x) for x in ("- Run factory:verifier", "- Run a security review", "3. Then `gate plan.md M2")]
    assert order == sorted(order) and "ux-verifier" not in k


def test_the_verifier_selects_its_hidden_tests_by_covers_and_reports_the_rows_verify_parses(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "those whose `covers` name req-1, req-2" in k and "this is the plan's last milestone" not in k
    assert "`Tested revision: <full sha>`" in k and "`req-<n> | expected | observed | PASS|FAIL|UNVERIFIED | bug|gap`" in k and "`Holdout digest: <value>`" in k and "task-step.py digest" in k
    assert "`VERDICT: PASS|FAIL`" in k and "never `PASS`" in k and "`GATE`/`FINISH` lines verbatim" in k
    code, out, kick = run(tmp_path / "all", "--all", plan_text(FULL))
    assert kick.read_text().count("this is the plan's last milestone, so it runs every one of them") == 1


def test_release_candidate_pass_is_in_the_release_step_not_in_a_milestone_close(tmp_path):
    code, out, kick = run(tmp_path / "all", "--all", plan_text(FULL))
    k = kick.read_text()
    assert code == 0 and k.count("release-candidate pass") == 1 and "run the hardener" not in k
    assert "factory:standards-reviewer" in k and "factory:run-scorer" in k and "never from a partial run's last milestone" in k
    code, out, kick = run(tmp_path / "one", "M1")  # a single-milestone run gets the same rule, never a pass at its own close
    assert code == 0 and "never from a partial run's last milestone" in kick.read_text() and "run the hardener" not in kick.read_text()


def test_a_failing_preflight_becomes_a_credential_item_not_a_stop(tmp_path):
    code, out, kick = run(tmp_path / "a", "M1")
    assert code == 0 and "BLOCKED" not in kick.read_text()
    pf = ["command -v squawk", {"cmd": "gcloud auth print-access-token >/dev/null", "neededBy": ["T2"]}]
    code, out, kick = run(tmp_path / "b", "M1", plan_text(setup="npm ci", preflight=pf))
    k = kick.read_text()
    assert code == 0 and "runs the plan's `setup`" in k and "opens a `credential` item that holds back only the tasks it names" in k
    assert "BLOCKED" not in k and "tool or credential missing" not in k


def test_goal_has_three_end_states_and_no_stop_words(tmp_path):
    code, out, _ = run(tmp_path, "M2", risky_text())
    goal = goal_of(out)
    order = [goal.index(s) for s in ("1) SHIPPED:", "2) PARKED:", "3) INCOMPLETE: after 12 turns")]
    assert code == 0 and order == sorted(order) and not re.search(r"\b(BLOCKED|HOLD)\b", goal) and "4)" not in goal
    assert "the last message starts with INCOMPLETE and ends with `to continue: /factory:run 2026-11-24-saved-searches`" in goal


def test_every_brief_fail_ends_with_a_next_line(tmp_path):
    plan, sha = repo(tmp_path / "a")
    for args in (("M1",), ("M2", "--approved", sha)):
        p = brief(plan, *args)
        assert p.returncode == 1 and "BRIEF FAIL" in p.stdout and "\nNEXT: " in p.stdout, (args, p.stdout)
    plan.write_text(plan.read_text().replace('"goalTurns": 12', '"goalTurns": 99'))
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 1 and "NEXT: OPEN the owner approves a new revision" in p.stdout
    p = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
    assert p.returncode == 2 and "NEXT: FIX" in p.stderr
    code, out, _ = run(tmp_path / "b", "M1", intent=False)
    assert code == 1 and "NEXT: " in out


def test_the_ledger_marks_a_milestone_merged_for_an_all_run(tmp_path):
    work = tmp_path / "w"
    plan, sha = repo(work, INTEG)
    ledger = load_brief().ledger
    ledger.add(work, CH, {"t": "merged", "kind": "milestone", "M": "M1", "sha": sha})
    p = brief(plan, "--all", "--approved", sha)
    k = (work / "kickoff-all.md").read_text()
    assert p.returncode == 0 and "M1 (merged, per the ledger)" in p.stdout and f"on branch `milestone/{CH}-M2`" in k and "## Milestone M1 (" not in k


def test_the_local_integration_ref_counts_as_existing_and_as_the_merge_target(tmp_path):
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    work = tmp_path / "w"
    plan, sha = repo(work, INTEG)
    git(work, "remote", "add", "origin", str(bare))
    git(work, "push", "-q", "origin", "HEAD:refs/heads/main")  # no integration branch on origin
    git(work, "checkout", "-q", "-b", f"milestone/{CH}-M1")
    (work / "m1.txt").write_text("m1")
    git(work, "add", "m1.txt")
    git(work, "commit", "-q", "-m", "m1")
    git(work, "checkout", "-q", "-")
    git(work, "merge", "-q", "--no-ff", "-m", "merge M1", f"milestone/{CH}-M1")
    git(work, "update-ref", f"refs/factory/{CH}/integration", "HEAD")  # milestones merge into this local ref
    git(work, "reset", "-q", "--hard", sha)
    p = brief(plan, "--all", "--approved", sha)
    assert p.returncode == 0, p.stdout
    assert "local integration ref (nothing is pushed until the release step)" in p.stdout and "integration/v1-beta" not in heads(bare)
    assert f"M1 (milestone/{CH}-M1 is merged into the local integration ref)" in p.stdout


def test_when_every_ready_milestone_is_merged_the_brief_is_an_items_only_run(tmp_path):
    work = tmp_path / "w"
    plan, sha = repo(work, INTEG)
    ledger = load_brief().ledger
    for m in ("M1", "M2", "M3"):
        ledger.add(work, CH, {"t": "merged", "kind": "milestone", "M": m, "sha": sha})
    p = brief(plan, "--all", "--approved", sha)
    k = (work / "kickoff-all.md").read_text()
    assert p.returncode == 0 and "BRIEF FAIL" not in p.stdout and "-#-#- SKIPPED -#-#-" in p.stdout
    assert "the open items and the release of the milestones already merged" in k and "## Milestone M" not in k and "{{" not in k
    assert "`DONE PENDING release`" in k and "1) SHIPPED:" in goal_of(p.stdout)
    plan2, sha2 = repo(tmp_path / "w2", plan_text([M1, M2, M3_OPEN], integration="integration/v1-beta"))
    for m in ("M1", "M2"):
        ledger.add(tmp_path / "w2", CH, {"t": "merged", "kind": "milestone", "M": m, "sha": sha2})
    p = brief(plan2, "--all", "--approved", sha2)
    assert p.returncode == 0 and "BRIEF FAIL" not in p.stdout


M2_PART = {**M2, "covers": [R1], "tasks": [{**M2["tasks"][0], "covers": [R1]}]}
PARTIAL_PLAN = [M1, M2_PART, {**M3_OPEN, "covers": [R3]}]


def test_a_partial_plan_runs_only_the_ready_milestones_and_opens_plan_next_items(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(PARTIAL_PLAN), headless=True)
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and "milestones M1 to M2" in k.splitlines()[0] and "every ready milestone in order (M1, M2)" in k
    assert "## Milestone M1" in k and "## Milestone M2" in k and "## Milestone M3" not in k
    assert "after 24 turns" in goal and "-#-#- PLAN-NEXT -#-#-\nPLAN-NEXT M3: M3 without tasks\n" in out
    assert "`runnable` opens a `plan-next` item for each milestone without tasks" in k and "Never start a milestone without tasks" in k
    assert "--max-turns 380 " in out
    code, out, kick = run(tmp_path / "full", "--all", plan_text(FULL))
    assert code == 0 and "PLAN-NEXT" not in out and "Never start a milestone without tasks" not in kick.read_text()


def test_the_plan_path_is_the_repo_relative_one(tmp_path):
    sub = "changes/2026-11-24-saved-searches"
    plan, sha = repo(tmp_path, plan_text(FULL), sub=sub)
    p = brief(plan, "--all", "--approved", sha)
    k = (plan.parent / "kickoff-all.md").read_text()
    assert p.returncode == 0, p.stdout
    assert f"`finish {sub}/plan.md M1 <task id> --approved {sha}`" in k and f"`gate {sub}/plan.md M1 --approved {sha}`" in k
    assert f"git show {sha}:{sub}/plan.md" in k and f"{sub}/evidence/M1/gallery.md" in k and f"`{sub}/design/`" in k
    assert '--relaunch "/factory:run 2026-11-24-saved-searches"' in k
    assert str(tmp_path) not in k.replace(f"{tmp_path.resolve()}/.worktrees", "")


def test_the_owner_gets_a_one_line_goal_and_no_launch_command_or_sha(tmp_path):
    code, out, kick = run(tmp_path / "a b", "M2", plan_text([M1, M2_RISKY, M3_OPEN], hold="owner renews the owner's \"billing\" $HOME"))
    assert code == 0, out
    sha = git(tmp_path / "a b", "rev-parse", "HEAD")
    goal = goal_of(out)
    assert "\n" not in goal and len(goal) < 700  # a longer paste becomes a paste block in Claude Code, which never runs as /goal
    shown = out.replace(str(kick), "")  # the kickoff path is for the skill to read, not for the owner
    assert "-#-#- RUN -#-#-" not in out and "claude " not in shown and "--append-system-prompt" not in out
    assert "goal-brief.py" not in shown and sha not in goal and sha[:7] not in goal
    assert goal.count("to continue: /factory:run 2026-11-24-saved-searches") == 2  # PARKED and INCOMPLETE
    assert "ends with the CONTINUE line `done` printed (`to continue: /factory:run 2026-11-24-saved-searches`, plus the answers slot only when the sheet has decisions)" in goal  # PARKED copies done's own resume line


def test_gap_lane_without_may_touch_opens_an_item_instead_of_parking(tmp_path):
    k = run(tmp_path, "M1")[2].read_text()
    assert "M1 has no `mayTouch`, so a `gap` that needs other files is a fix task, in the round that finds it (round 1)" in k and "fixes.md" in k and "GAP-FIX" not in k and "parks the milestone" not in k


def test_a_builder_reported_gap_opens_the_lane_too(tmp_path):
    ms = [{**M1, "mayTouch": ["src/api/*"]}, M2_OPEN, M3_OPEN]
    k = run(tmp_path, "M1", plan_text(ms))[2].read_text()
    assert "A builder that meets the same need while delivering an approved requirement" in k and "without waiting for the verifier" in k
    assert "only reports it" in k and "never writes the log line" in k and "you decide whether it sits inside an approved requirement" in k
    assert "write and commit the line yourself" in k and "`tests=` entry still has to pass the add-only gate" in k
    assert "is an open item (`open --kind requirement --M M1" in k and "PARKED M1" not in k


def test_the_foreground_rule_and_the_builder_rule_stay(tmp_path):
    k = run(tmp_path, "M1")[2].read_text()
    assert "`run_in_background: false` on every Agent call" in k and "Every task runs in a factory:builder subagent" in k and "even a one-line fix" in k
    assert "the next pass gets the same path" in k and "Never patch files" in k and "rtk proxy git diff" in k
    assert "Never give a builder the hidden tests' path" in k


def test_a_decided_revision_is_recorded_and_the_scripts_pick_it_up(tmp_path):
    k = run(tmp_path, "M1")[2].read_text()
    sha = git(tmp_path, "rev-parse", "HEAD")
    assert "`decide <M> --what <text> --why <text> --revision <that SHA>`" in k and f"you keep passing `--approved {sha}`" in k
    assert f"--approved <that SHA> --owner {sha}`" in k and "`refresh <M>`" in k
    assert "Anything else you OPEN: an irreversible or destructive step" in k


def test_an_approval_from_another_checkout_is_a_merge_not_a_new_owner_approval(tmp_path):
    plan, sha = repo(tmp_path)
    git(tmp_path, "checkout", "-q", "-b", "run", f"{sha}")
    git(tmp_path, "checkout", "-q", "-b", "other")
    plan.write_text(plan_text(goalTurns=7))
    git(tmp_path, "commit", "-qam", "revision launched in another session")
    new = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-q", "run")
    p = brief(plan, "--all", "--approved", new)
    assert p.returncode == 1 and f"git merge --no-edit {new}" in p.stdout and "owner approves" not in p.stdout, p.stdout
    git(tmp_path, "merge", "-q", "--no-edit", new)
    assert "is not in this checkout" not in brief(plan, "--all", "--approved", new).stdout


def test_missing_plan_names_the_branch_and_worktree_that_hold_it(tmp_path):
    plan, sha = repo(tmp_path / "r", sub="changes/2026-12-01-x")
    git(tmp_path / "r", "branch", "-M", "main")
    wt = tmp_path / "r" / ".worktrees" / "milestone-2026-12-01-x-M1"
    git(tmp_path / "r", "worktree", "add", "-q", "-b", "milestone/2026-12-01-x-M1", str(wt))
    git(tmp_path / "r", "checkout", "-q", "--orphan", "bare")
    git(tmp_path / "r", "rm", "-rq", "--cached", ".")
    git(tmp_path / "r", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "empty")
    plan.unlink()
    p = brief(plan, "M1", "--approved", sha)
    assert p.returncode == 1
    assert "BRIEF FAIL the plan is on milestone/2026-12-01-x-M1" in p.stdout
    assert "NEXT: FIX run /factory:run 2026-12-01-x from " in p.stdout and "milestone-2026-12-01-x-M1" in p.stdout


def test_the_parked_clause_names_the_end_of_goal_review_and_its_recorded_answers(tmp_path):
    code, out, _ = run(tmp_path / "a b", "M2", plan_text([M1, M2_RISKY, M3_OPEN]))
    goal = goal_of(out)
    assert code == 0 and "every DECISION was shown in AskUserQuestion dialogs and answered" in goal
    k = run(tmp_path / "k", "M2", risky_text())[2].read_text()  # the detail lives in the kickoff
    assert "shown in AskUserQuestion dialogs in this session and the answers recorded with `task-step.py answers --choose`" in k and "Plannotator" not in k.split("The end of the goal")[1].split("\n")[0] and "DECIDED" in k and "<your answers, e.g. 1a 3b>" in k


def test_kickoff_names_each_tasks_module_and_points_the_verifier_at_the_design_note(tmp_path):
    code, out, kick = run(tmp_path, "M1", TEMPLATE.read_text())
    text = kick.read_text()
    assert code == 0 and "Module: mod-ui: give the builder that `### mod-` section of `design.md`" in text
    assert "The plan has a design note: give it `" in text and "design.md` too" in text


def test_the_kickoff_says_context_size_is_never_a_reason_to_stop_and_the_goal_stays_one_short_line(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "Context size is never a reason to pause, hand over or ask the owner for /clear" in k and "Keep running `done`" in k and "never a stop" in k
    assert "\n" not in goal_of(out) and len(goal_of(out)) < 700
    sk = (HERE.parent / "SKILL.md").read_text()
    assert "Context size is never a reason to pause" in sk and 'never write a bare "reply D1=1"' in sk
    assert "An open question is never a bare id" in k and 'never write a bare "reply D1=1"' in k and "each option as one line with its consequence" in k
