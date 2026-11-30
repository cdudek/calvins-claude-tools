import copy
import importlib.util
import json
import shlex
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
    assert p.returncode == 0 and p.stdout.startswith("PLAN OK")


def test_ui_milestone_brief(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    assert code == 0
    goal = goal_of(out)
    assert goal.startswith("/goal Met when any one of these is true. 1) SHIPPED: milestone M1 of 2026-11-24-saved-searches is merged into main")
    assert "req-1, req-2" in goal and "the UX verdict" in goal
    assert "gallery approval" not in goal and "by the owner" not in goal
    assert len(goal) < 1500
    k = kick.read_text()
    assert "`python3 .factory/task-step.py start plan.md M1 <task id> --approved " in k and "never by the Agent tool's worktree isolation" in k
    assert "git branch" not in k and "wt switch" not in k and "ff-only" not in k
    assert f"~/.factory/scenarios/{tmp_path.name}/2026-11-24-saved-searches/" in k
    assert "Arm auto-merge." in k and "ux-verifier" in k
    assert "never from the log" in k
    assert "after 12 turns" in goal
    assert "Builder effort: high." in k and "gpt-6.2-astra" not in k  # M1 is not risky
    assert "--model sonnet --effort medium" in out
    run_line = out.split("-#-#- RUN -#-#-\n")[1].split("\n")[1]
    assert run_line.startswith("claude --model sonnet --effort medium --advisor opus --permission-mode auto --append-system-prompt-file ")
    assert "claude -p" not in out and "--max-turns" not in out and "--max-budget-usd" not in out
    assert run_line.endswith(shlex.quote(goal)) and shlex.split(run_line)[-1] == goal
    assert "--append-system-prompt-file " + shlex.quote(str(kick)) in run_line


def test_headless_keeps_the_max_turns_command(tmp_path):
    code, out, kick = run(tmp_path, "M1", headless=True)
    run_line = out.split("-#-#- RUN -#-#-\n")[1].split("\n")[1]
    # M1: components layer (UI), not risky, 3 tasks -> 2 x 10 x (3*3 + 3 + 0 + 1) = 260
    assert code == 0 and run_line.startswith("claude -p ") and "--max-turns 260 " in run_line and "--max-budget-usd" not in run_line


def test_gallery_is_evidence_not_a_stop(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "Do not merge yet" not in k and "owner approves the gallery" not in k
    assert "`design/`" in k and "approved at the single approval" in k
    assert "evidence/M1/gallery.md" in k and "evidence, not a stop" in k
    assert "Arm auto-merge." in k  # merges like any other milestone
    assert "BLOCKED: owner approves the gallery" not in out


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


def test_integrity_and_plan_calls_carry_the_approved_sha(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    sha = git(tmp_path, "rev-parse", "HEAD")
    k = kick.read_text()
    assert code == 0
    assert f"`python3 .factory/task-step.py finish plan.md M1 <task id> --approved {sha}`" in k
    assert f"`python3 .factory/task-step.py gate plan.md M1 --approved {sha}`" in k
    assert k.index("task-step.py finish") < k.index("task-step.py gate")  # per task first, then before the PR
    assert "--pin" not in k  # only the bug flow pins


def test_every_task_in_a_builder_and_work_moves_by_worktree(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "Every task runs in a factory:builder subagent" in k and "even a one-line fix" in k
    assert "you only start worktrees, run checks, merge and log" in k
    assert "the next pass gets the same path" in k and "Never patch files" in k and "rtk proxy git diff" in k


def test_owner_merge_ends_shipped_with_the_merge_ready_url(tmp_path):
    code, out, kick = run(tmp_path, "M1", plan_text(merge="owner"))
    k = kick.read_text()
    goal = goal_of(out)
    assert code == 0 and "Never arm auto-merge" in k and "end with SHIPPED, the merge-ready PR URL" in k
    assert "BLOCKED: owner merges" not in k and "BLOCKED: owner merges" not in goal
    assert "is ready for the owner" in goal and "starts with SHIPPED and gives the merge-ready PR URL" in goal and "is merged into" not in goal


def test_integration_branch(tmp_path):
    code, out, kick = run(tmp_path, "M1", plan_text(integration="integration/v1-beta"))
    k = kick.read_text()
    goal = goal_of(out)
    assert code == 0 and "one PR into `integration/v1-beta`" in k and "plan and delta are on `integration/v1-beta`" in k
    assert "batch fixes into one push" in k
    assert "gh pr merge <n> --squash" in k and "release PR from `integration/v1-beta` into `main`" in k and "gh pr checks" not in k
    assert "merged into integration/v1-beta" in goal and "required CI" not in goal
    assert "Release:" not in k  # M1 is not the last milestone


FULL = [M1, M2, M3]


def test_kickoff_carries_or_parks_a_limit_and_never_stops_the_run(tmp_path):
    code, out, kick = run(tmp_path, "M3", plan_text(FULL, integration="integration/v1-beta"))
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0
    for line in ("`DECIDED <M> security-round-<n>: <rule> (<why>)`", "3 FAIL rounds in total", "`DECIDED <M> gap-round-<n>: <why>`", "up to 5 gap rounds in total",
                 "`CARRIED <M> -> <next M>: <rule>: <finding in one line>`", "task-step.py carried plan.md <M>", "`RESOLVED <M> <rule>`", "carried twice",
                 "PARKED <M>: <rule or reason>. Options: 1 <recommended option> 2 ... 3 ...", "`[parked] <title>`", "The last milestone of the run", "merges straight into the base branch",
                 "A parked milestone is never a reason for BLOCKED", "PARKED, INCOMPLETE or BLOCKED", "never queued to merge"):
        assert line in k, line
    assert "Stop only for a decision the plan does not cover" not in k and "ends the run BLOCKED" not in k
    assert "4) PARKED: every milestone is merged or parked" in goal and "only a missing credential or tool, money, an irreversible act or nothing runnable left" in goal
    # the release PR on the last milestone holds back auto-merge while a carried line is open
    assert "Exception: when `task-step.py carried` lists an open `CARRIED` line, arm no auto-merge, list the lines in the PR body" in k


def test_release_pr_auto_merges_on_the_last_milestone(tmp_path):
    code, out, kick = run(tmp_path, "M3", plan_text(FULL, integration="integration/v1-beta"))
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and "Release: once the milestone PR is merged" in k
    assert "gh pr create --base main --head integration/v1-beta" in k and "evidence/<M>/gallery.md" in k
    assert "Arm auto-merge (`gh pr merge <n> --merge --auto`)" in k and "Do not arm auto-merge" not in k
    assert "apply " in k and "delta.md to the spec files" in k  # the last milestone applies the delta, so the release PR carries it
    assert "the release PR from integration/v1-beta into main is merged into main" in goal and "its merge SHA" in goal
    assert "ready for the owner" not in goal


def test_release_pr_waits_for_the_owner_when_risky_or_deploying(tmp_path):
    for top, milestones, why in (({}, [M1, M2_RISKY, M3], "a milestone is risky"), ({"deployOnMerge": True}, FULL, "deployOnMerge is true")):
        code, out, kick = run(tmp_path / why.split()[0], "M3", plan_text(milestones, integration="integration/v1-beta", **top))
        k, goal = kick.read_text(), goal_of(out)
        assert code == 0 and f"Do not arm auto-merge ({why})" in k and "end with SHIPPED, the merge-ready release PR URL and its CI conclusion" in k
        assert "gh pr merge <n> --merge --auto" not in k and "BLOCKED: owner merges" not in k
        assert "the release PR from integration/v1-beta into main is ready for the owner" in goal
        assert "starts with SHIPPED and gives the merge-ready PR URL" in goal and "merge SHA" not in goal


def test_answer_milestone_makes_the_release_pr_wait_for_the_owner(tmp_path):
    m2 = {**M2, "decision4": "answer", "decision": {"facts": [{"fact": "mail goes to customers", "basis": "observed"}], "open": [], "decider": "Dana"}}
    code, out, kick = run(tmp_path, "M3", plan_text([M1, m2, M3], integration="integration/v1-beta"))
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and "Do not arm auto-merge (a milestone is 🔴 Answer (Dana decides))" in k
    assert "gh pr merge <n> --merge --auto" not in k
    assert "the release PR from integration/v1-beta into main is ready for the owner" in goal
    code, out, kick = run(tmp_path / "undo", "M3", plan_text([M1, {**M2, "decision4": "undo"}, M3], integration="integration/v1-beta"))
    assert code == 0 and "Arm auto-merge" in kick.read_text()


def test_risky_milestone_pr_into_integration_still_merges_on_its_own(tmp_path):
    code, out, kick = run(tmp_path, "M2", plan_text([M1, M2_RISKY, M3], integration="integration/v1-beta"))
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and "gh pr merge <n> --squash" in k and "Release:" not in k
    assert "milestone M2 of 2026-11-24-saved-searches is merged into integration/v1-beta" in goal


def test_hold_beats_integration_and_release(tmp_path):
    code, out, kick = run(tmp_path, "M3", plan_text(FULL, integration="integration/v1-beta", hold="owner restores billing"))
    k = kick.read_text()
    assert code == 0 and "gh pr create" not in k and "Release:" not in k and "Open no PR" in k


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


def test_risky_milestone_runs_review_and_verifier_together_before_gate(tmp_path):
    code, out, kick = run(tmp_path, "M2", risky_text())
    s = ship_of(kick.read_text())
    assert code == 0 and "One message, two Agent calls, both on the <final SHA>" in s and "start them together, never one after the other" in s
    two = s.split("2. One message")[1].split("3. Log the review")[0]
    assert "together" in two and "- Run factory:verifier" in two and "- Run a security review" in two  # both calls under the one step
    order = [s.index(x) for x in ("1. Commit on", "factory:verifier", "a security review", "3. Log the review", "task-step.py gate", "4. ")]
    assert order == sorted(order) and "`FINISH` lines (the gate runs after this agent" in s
    assert "`GATE`/`FINISH` lines" not in s  # the verifier cannot cite lines the gate has not printed yet
    assert "Log the review as above (no commit)" in s and "nothing is committed after them" in s and "commit the line" not in s
    assert "security review" not in kick.read_text().split("Ship, in this order")[0]  # not in Verify any more


def test_goal_lists_end_states_in_order(tmp_path):
    code, out, _ = run(tmp_path, "M2", risky_text())
    goal = goal_of(out)
    assert code == 0
    order = [goal.index(s) for s in ("1) SHIPPED:", "2) BLOCKED:", "3) INCOMPLETE: after 12 turns")]
    assert order == sorted(order) and "HOLD" not in goal
    assert "whatever the build state" in goal


def test_setup_and_preflight_only_when_the_plan_has_them(tmp_path):
    code, out, kick = run(tmp_path / "a", "M1")
    k = kick.read_text()
    assert code == 0 and "preflight command" not in k and "tool or credential" not in k
    pf = ["command -v squawk", "gcloud auth print-access-token >/dev/null"]
    code, out, kick = run(tmp_path / "b", "M1", plan_text(setup="npm ci", preflight=pf))
    k = kick.read_text()
    assert code == 0 and "runs the plan's `setup` in it" in k
    assert "`command -v squawk`" in k and "`gcloud auth print-access-token >/dev/null`" in k
    assert "BLOCKED: <tool or credential> missing: <exact fix>" in k
    assert k.index("preflight command") < k.index("One worktree per task")  # first Build step


def test_hold_pushes_and_opens_no_pr(tmp_path):
    hold = "owner restores GitHub billing on the account"
    code, out, kick = run(tmp_path, "M2", plan_text([M1, M2_RISKY, M3_OPEN], hold=hold))
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0
    for word in ("gh pr create", "gh pr merge", "auto-merge", "gh pr checks"):
        assert word not in k
    assert "Open no PR" in k and "push `milestone/2026-11-24-saved-searches-M2` once" in k and f"HOLD: {hold}" in k
    assert "1) HOLD: the last message starts with HOLD: and the transcript shows the pushed SHA" in goal and "verifier PASS for that same SHA" in goal
    assert f"In this run, {hold} is not such an action" in goal and "SHIPPED" not in goal
    assert "task-step.py gate plan.md M2 --approved" in k  # the integrity check still runs before the push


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


def test_all_milestones_one_kickoff_and_one_goal(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(FULL, integration="integration/v1-beta"), headless=True)
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and kick.name == "kickoff-all.md" and not (tmp_path / "kickoff-M1.md").exists()
    order = [k.index(f"## Milestone {m} (") for m in ("M1", "M2", "M3")]
    assert order == sorted(order)
    assert f"git show {git(tmp_path, 'rev-parse', 'HEAD')}:plan.md" in k and "re-read the pinned plan" in k and "progress log" in k
    assert k.count("Release:") == 1 and k.index("Release:") > order[2]  # the release PR once, at the end
    assert k.count("## Stop") == 1 and k.count("apply ") == 1
    assert "all 3 milestones of 2026-11-24-saved-searches are built and the release PR from integration/v1-beta into main is merged into main" in goal
    assert "after 36 turns" in goal  # goalTurns 12 x 3 milestones
    assert "req-1, req-2, req-3" in goal and "the UX verdict" in goal
    # M1 260 + M2 (1 task: 3+3 = 6 dispatches) 120 + M3 (1 task, UI: 3+3+1 = 7) 140
    assert "--max-turns 520 " in out and turns_of(out) == "520"


def test_all_without_integration_ends_on_the_last_milestone_pr(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(FULL))
    goal = goal_of(out)
    assert code == 0 and "all 3 milestones of 2026-11-24-saved-searches are merged into main" in goal and "Release:" not in kick.read_text()


def test_all_needs_the_first_milestone_detailed_and_no_hold_without_integration(tmp_path):
    code, out, kick = run(tmp_path / "a", "--all", plan_text([M2_OPEN, M3_OPEN]))
    assert code == 1 and "BRIEF FAIL M2 has no tasks: nothing is ready" in out and not kick.exists()
    assert out.count("M2 has no tasks") == 1  # one source: check_plan.validate(..., every=True)
    code, out, kick = run(tmp_path / "b", "--all", plan_text(FULL, hold="owner restores billing"))
    assert code == 1 and "BRIEF FAIL --all cannot run with a hold and no `integration`" in out and not kick.exists()
    plan, _ = repo(tmp_path / "c", plan_text(FULL))
    p = brief(plan, "--all")
    assert p.returncode == 1 and "BRIEF FAIL pass --approved" in p.stdout


def test_plan_path_is_the_repo_relative_one(tmp_path):
    sub = "changes/2026-11-24-saved-searches"
    plan, sha = repo(tmp_path, plan_text(FULL), sub=sub)
    p = brief(plan, "--all", "--approved", sha)  # the owner may well pass an absolute path
    k = (plan.parent / "kickoff-all.md").read_text()
    assert p.returncode == 0, p.stdout
    assert f"task-step.py finish {sub}/plan.md M1 <task id> --approved {sha}" in k and f"task-step.py gate {sub}/plan.md M1 --approved {sha}" in k
    assert f"git show {sha}:{sub}/plan.md" in k
    assert f"{sub}/evidence/M1/gallery.md" in k and f"`{sub}/design/`" in k
    assert str(tmp_path) not in k.replace(f"{tmp_path.resolve()}/.worktrees", "")  # no absolute plan path anywhere


def test_target_sha_is_fetched_recorded_and_passed_not_a_branch_name(tmp_path):
    code, out, kick = run(tmp_path / "a", "M1", plan_text(integration="integ"))
    k = kick.read_text()
    assert code == 0 and "`python3 .factory/task-step.py target plan.md M1 --approved " in k and "records the head of `integ` as the <target SHA>" in k
    assert k.index("task-step.py target") < k.index("task-step.py start")  # recorded before the first worktree and integrity call
    assert "<this worktree>" not in k and "--target <target SHA>" not in k
    code, out, kick = run(tmp_path / "b", "--all", plan_text(FULL, integration="integ"))
    k = kick.read_text()
    assert code == 0
    assert "`git fetch origin`, record `git rev-parse origin/integ` as that milestone's <target SHA>" in k
    assert "`git branch milestone/2026-11-24-saved-searches-<M> <target SHA>`" in k and "<M> origin/integ" not in k
    assert "then run `python3 .factory/task-step.py target plan.md <M> --approved " in k and k.count("task-step.py target plan.md M1") == 1


def test_checked_task_commits_are_recorded_and_passed(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "records its HEAD as a <checked SHA> (every INTEGRITY OK commit" in k
    assert "merges exactly that commit" in k
    assert k.index("<checked SHA>") < k.index("task-step.py gate") and "every <checked SHA>" in k


def test_all_with_hold_and_integration_merges_each_milestone_and_ends_hold(tmp_path):
    hold = "owner restores billing"
    code, out, kick = run(tmp_path, "--all", plan_text(FULL, integration="integration/v1-beta", hold=hold))
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and len(goal) < 1500
    assert goal.startswith("/goal Met when any one of these is true. 1) HOLD: the last message starts with HOLD:")
    for m in ("M1", "M2", "M3"):
        assert f"milestone/2026-11-24-saved-searches-{m}" in goal
    assert "the pushed SHA and a verifier PASS for that same SHA" in goal and "SHIPPED" not in goal and "after 36 turns" in goal
    assert f"In this run, {hold} is not such an action" in goal
    assert k.count("git merge --no-ff milestone/") == 3 and k.count("`HOLD-MERGED M") == 3  # one hold-merge step per milestone
    assert "git push origin HEAD:refs/heads/integration/v1-beta" in k and "gh pr create" not in k and "Release:" not in k
    assert "end HOLD" in k and k.count("The next milestone is cut from `integration/v1-beta`") == 2
    assert "skip it" in k and "Open no PR" not in k and "open no PR" in k
    assert k.count("## Stop") == 1 and "each milestone's pushed SHA and verifier PASS" in k


def ship_of(kick_text):
    return kick_text.split("Ship, in this order")[1]


def test_ship_commits_first_then_verifies_that_sha_then_pushes_it(tmp_path):
    hold = "owner restores billing"
    for name, text, mid in (("pr", plan_text(FULL, integration="integ"), "M3"), ("hold", plan_text(FULL, hold=hold), "M3"), ("ui", plan_text(), "M1")):
        code, out, kick = run(tmp_path / name, mid, text)
        k = kick.read_text()
        s = ship_of(k)
        assert code == 0 and "factory:verifier" not in k.split("Ship, in this order")[0].replace("ux-verifier", "")  # not in Verify
        order = [s.index(x) for x in ("1. Commit on", "the progress entry", "2. Run `python3 .factory/task-step.py gate",
                                       "3. factory:verifier on the final commit", "4. ")]
        assert order == sorted(order), (name, order)
        assert "Nothing is committed after the verifier" in s and s.count("<final SHA>") >= 2 and "verifier PASS for that SHA" in s
        after = s.split("3. factory:verifier on the final commit")[1]
        assert "progress entry" not in after and "commit it" not in after and "append" not in after  # nothing is committed after it
        assert "no PR number or merge SHA" in s
        assert "goes through Verify step 2 (per-task integrity, a new <checked SHA>, merge that commit), then repeat Ship from step 1" in s
        assert "task-step.py status" in k and "--approved " in k and "--resume" in k and "<checked SHA>s" in k  # a resumed run re-records both
        if mid == "M3":
            assert s.index("apply ") < s.index("the progress entry")  # the spec commit comes first too
        if mid == "M1":
            assert s.index("the gallery and the progress entry") > s.index("1. Commit on")
    assert "on the pushed SHA of branch milestone/2026-11-24-saved-searches-M1" in goal_of(out)
    code, out, _ = run(tmp_path / "all", "--all", plan_text(FULL, integration="integ"))
    assert code == 0 and "on each milestone branch's pushed SHA" in goal_of(out)  # never the release PR's head


def test_run_command_quotes_goal_and_kickoff_path(tmp_path):
    hold = "owner renews the owner's \"billing\" $HOME"
    code, out, kick = run(tmp_path / "a b", "M2", plan_text([M1, M2_RISKY, M3_OPEN], hold=hold))
    assert code == 0, out
    cmd = out.split("-#-#- RUN -#-#-\n")[1].split("\n")[1]
    script = tmp_path / "cmd.sh"
    script.write_text(cmd + "\n")
    assert subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode == 0
    words = shlex.split(cmd)
    assert words[-1] == goal_of(out) and "owner's \"billing\" $HOME" in words[-1]
    assert words[words.index("--append-system-prompt-file") + 1] == str(kick)
    assert kick.exists() and " " in str(kick)


M2_PART = {**M2, "covers": [R1], "tasks": [{**M2["tasks"][0], "covers": [R1]}]}
M3_LATER = {**M3_OPEN, "covers": [R3]}
PARTIAL = [M1, M2_PART, M3_LATER]  # M1, M2 ready; M3 has no tasks; req-3 is only M3's


def test_all_on_a_partial_plan_runs_only_the_ready_milestones(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(PARTIAL), headless=True)
    goal, k = goal_of(out), kick.read_text()
    assert code == 0 and kick.name == "kickoff-all.md"
    assert "milestones M1 to M2 of 2026-11-24-saved-searches are merged into main" in goal and "all 3 milestones" not in goal
    assert "req-1, req-2 on each milestone" in goal and "req-3" not in goal
    assert "after 24 turns" in goal  # goalTurns x 2 ready milestones
    assert "milestones M1 to M2" in k.splitlines()[0] and "every ready milestone in order (M1, M2)" in k
    assert "## Milestone M1" in k and "## Milestone M2" in k and "## Milestone M3" not in k
    assert "apply changes/" not in k and "plan.md" in k and "the delta, as your own commit" not in k  # M2 is not the plan's last milestone
    assert "-#-#- PLAN-NEXT -#-#-\nPLAN-NEXT M3: M3 without tasks\n" in out
    assert "append `PLAN-NEXT M3: M3 without tasks` to the progress log in plan.md" in k and "Never start a milestone without tasks" in k
    assert "--max-turns 380 " in out and turns_of(out) == "380"  # M1 260 (UI, 3 tasks) + M2 120 (1 task, backend)


def test_partial_plan_with_integration_opens_no_release_pr(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(PARTIAL, integration="integ"))
    goal, k = goal_of(out), kick.read_text()
    assert code == 0 and "milestones M1 to M2 of 2026-11-24-saved-searches are merged into integ" in goal and "release PR" not in goal
    assert "Release:" not in k and "PLAN-NEXT M3: M3 without tasks" in k


def test_partial_plan_with_a_hold_ends_hold_after_the_last_ready_milestone(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(PARTIAL, integration="integ", hold="owner restores billing"))
    k = kick.read_text()
    assert code == 0 and "branches milestone/2026-11-24-saved-searches-M1, milestone/2026-11-24-saved-searches-M2" in goal_of(out)
    assert k.count("This was the last milestone: end HOLD.") == 1 and "which now holds M1" in k


def test_full_plan_has_no_plan_next(tmp_path):
    code, out, kick = run(tmp_path, "--all", plan_text(FULL))
    assert code == 0 and "PLAN-NEXT" not in out and "PLAN-NEXT" not in kick.read_text()
    assert "all 3 milestones of 2026-11-24-saved-searches" in goal_of(out)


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
    assert p.returncode == 0 and f"created integration/v1-beta on origin from {sha}" in p.stdout
    assert git(bare, "rev-parse", "integration/v1-beta") == sha


def test_missing_integration_with_sha_off_base_fails_with_the_command(tmp_path):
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
    assert f"run `git push origin {sha}:refs/heads/integration/v1-beta`" in p.stdout
    assert "integration/v1-beta" not in heads(bare)


def test_plan_without_integration_has_no_preflight_and_the_stance_line(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    assert code == 0 and out.startswith("-#-#- KICKOFF FILE -#-#-") and "PREFLIGHT" not in out
    assert KICKOFF_STANCE in kick.read_text()


def test_kickoff_carries_decide_or_park_with_the_owner_sha(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    text = kick.read_text()
    assert "Decide or park." in text and "DECIDED <qid>: <req id>" in text and "--approved <that SHA> --owner " in text
    assert "Never decide, always park:" in text and "`DECIDED <M> <id>: <option> (<why>)`" in text and "under `Decided:`" in text
    assert "{{" not in text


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
        return subprocess.CompletedProcess(args, 0, "" if args[0] == "ls-remote" else "x", "")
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
    assert p.returncode == 1 and "BRIEF FAIL" in p.stdout
    assert f"run `git push origin {sha}:refs/heads/release/v1` yourself" in p.stdout
    assert heads(bare) == "main"


def test_gap_lane_names_the_may_touch_globs_and_the_log_line(tmp_path):
    ms = [{**M1, "mayTouch": ["src/api/*", "tests/api/"]}, M2_OPEN, M3_OPEN]
    code, out, kick = run(tmp_path, "M1", plan_text(ms))
    k = kick.read_text()
    assert code == 0 and "labels every FAIL `bug` or `gap`" in k
    assert "matches M1's mayTouch (`src/api/*`, `tests/api/`)" in k and "`GAP-FIX M1 round=<n> files=<a,b> tests=<c,d>`" in k
    assert "one fix task `M1-gap<n>`" in k and "`--task M1-gap<n>` integrity" in k and "up to 3 rounds" in k and "A gap after round 3" in k
    assert "a `gap` FAIL to the gap lane" in k


def test_gap_lane_without_may_touch_ends_blocked(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    k = kick.read_text()
    assert code == 0 and "M1 has no `mayTouch`, so every `gap` (but the fix of a carried rule) parks the milestone" in k and "GAP-FIX" not in k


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


def test_a_builder_reported_gap_opens_the_lane_too(tmp_path):
    ms = [{**M1, "mayTouch": ["src/api/*"]}, M2_OPEN, M3_OPEN]
    k = run(tmp_path, "M1", plan_text(ms))[2].read_text()
    assert "A builder that meets the same need while delivering an approved requirement" in k and "without waiting for the verifier" in k
    assert "only reports it" in k and "never writes the log line" in k and "you decide whether it sits inside an approved requirement" in k
    assert "write and commit the line yourself" in k and "`tests=` entry still has to pass the add-only gate" in k and "independent check on test edits" in k
    k = run(tmp_path / "n", "M1")[2].read_text()  # no mayTouch: the same text, the same BLOCKED
    assert "A builder that meets the same need" in k and "parks the milestone: `PARKED M1" in k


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


def test_non_risky_verifier_is_told_to_cite_gate_lines(tmp_path):
    code, out, kick = run(tmp_path, "M1")
    assert code == 0 and "`GATE`/`FINISH` lines verbatim" in ship_of(kick.read_text())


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


def test_all_skips_milestones_the_log_marks_merged(tmp_path):
    code, out, kick = all_run(tmp_path, INTEG + "- 10:42 **HOLD-MERGED M1 abc1234** merged\n")
    k, goal = kick.read_text(), goal_of(out)
    assert code == 0 and "-#-#- SKIPPED -#-#-\nM1 (HOLD-MERGED in the log)" in out
    assert f"on branch `milestone/{CH}-M2`" in k and "## Milestone M1 (" not in k
    assert "milestones M2 to M3" in goal
    assert "after 24 turns" in goal  # goalTurns 12 x 2 milestones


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


def test_all_everything_ready_done_names_the_next_step_or_nothing(tmp_path):
    log = "".join(f"- HOLD-MERGED {m} abc1234\n" for m in ("M1", "M2"))
    plan_open = plan_text([M1, M2, M3_OPEN], integration="integration/v1-beta")
    code, out, kick = all_run(tmp_path / "a", plan_open + log)
    assert code == 1 and "BRIEF FAIL every ready milestone is merged; next: plan M3 (its tasks) and get the revision approved" in out and not kick.exists()
    code, out, kick = all_run(tmp_path / "b", INTEG + log + "- HOLD-MERGED M3 abc1234\n")
    assert code == 1 and "BRIEF FAIL every milestone is merged: nothing to run" in out


def test_all_with_nothing_done_is_unchanged(tmp_path):
    code, out, kick = all_run(tmp_path, INTEG)
    assert code == 0 and "SKIPPED" not in out and f"on branch `milestone/{CH}-M1`" in kick.read_text()
    assert "all 3 milestones" in goal_of(out)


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
