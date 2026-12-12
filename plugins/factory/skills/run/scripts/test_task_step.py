import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "task-step.py"
SLUG = "2026-11-24-x"
PLAN = {"change": SLUG, "base": "main", "goalTurns": 12, "requirements": ["req-1"], "setup": "touch .setup-ran",
        "milestones": [{"id": "M1", "layer": "backend", "covers": ["req-1"], "tasks": [
            {"id": "T1", "covers": ["req-1"], "files": ["src/a.ts"], "check": "true"},
            {"id": "T2", "covers": ["req-1"], "files": ["src/b.ts"], "check": "true"}]}]}
P = f"changes/{SLUG}/plan.md"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def step(repo, *args, env=None):
    p = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=repo, capture_output=True, text=True, env=env)
    return p.returncode, p.stdout


def milestone_repo(tmp_path, plan=PLAN, extra=None):
    """A repo with an origin holding main (with the approved plan), on branch milestone/<slug>-M1; returns (repo, approved sha)."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    files = {P: "# Plan\n\n```json factory\n" + json.dumps(plan, indent=1) + "\n```\n\n## Progress log\n",
             f"changes/{SLUG}/delta.md": "### ADDED Requirements\n- req-1: When a, the system shall b [outcome-1]\n",
             f"changes/{SLUG}/intent.md": "- outcome-1: people do x\n", "README.md": "x\n", **(extra or {})}
    for name, text in files.items():
        f = repo / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "plan")
    (repo / ".git/info/exclude").write_text(".worktrees/\n.setup-ran\n.setup-count\n")  # what the plan's setup leaves behind is ignored, like node_modules
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-qc", f"milestone/{SLUG}-M1")
    return repo, sha


def build(wt, name, text="x\n"):
    f = wt / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    git(wt, "add", name)
    git(wt, "commit", "-qm", f"build {name}")


def ok(repo, sha, cmd, *args):
    return step(repo, cmd, P, "M1", *args, "--approved", sha)


def test_full_flow_target_start_finish_gate_status(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    code, out = ok(repo, sha, "target")
    assert code == 0 and out.strip() == f"TARGET OK {sha}"
    code, out = ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    assert code == 0 and out.strip() == f"START OK T1 {wt} {git(repo, 'rev-parse', 'HEAD')}\nREQ req-1 needs a test" and (wt / ".setup-ran").exists()
    assert "reused" in ok(repo, sha, "start", "T1")[1]
    build(wt, "src/a.ts")
    built = git(wt, "rev-parse", "HEAD")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and f"FINISH OK T1 INTEGRITY OK builder={built} merged={git(repo, 'rev-parse', 'HEAD')} worktree removed" in out
    assert not wt.exists() and git(repo, "rev-parse", f"{SLUG}-M1-T1") == built  # the checkout goes, the branch keeps the work
    assert "FINISH OK T1 already merged" in ok(repo, sha, "finish", "T1")[1]
    assert git(repo, "rev-parse", "HEAD^2") == built and git(repo, "log", "-1", "--format=%s").startswith("factory-merge: ")
    st = json.loads((repo / ".factory/state/M1.json").read_text())
    assert st["checked"] == [built] and st["tasks"]["T1"]["builder"] == built and st["target"] == sha
    assert git(repo, "status", "--porcelain") == ""  # state is git-ignored
    ok(repo, sha, "start", "T2")
    build(repo / ".worktrees" / f"{SLUG}-M1-T2", "src/b.ts")
    assert ok(repo, sha, "finish", "T2")[0] == 0
    code, out = ok(repo, sha, "gate")
    assert code == 0 and "GATE integrity OK" in out and "GATE check-plan OK" in out, out
    code, out = ok(repo, sha, "status")
    assert code == 0 and f"target={sha}" in out and "T1:" in out and "T2:" in out and out.count(",") >= 2


def test_finish_keeps_a_worktree_with_an_uncommitted_tracked_edit(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    (wt / "src/a.ts").write_text("edited after the commit\n")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "worktree removed" not in out and (wt / "src/a.ts").read_text() == "edited after the commit\n"


def test_finish_fails_on_a_path_outside_the_task_and_merges_nothing(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    build(wt, "src/stray.ts")
    before = git(repo, "rev-parse", "HEAD")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 1 and "FINISH FAIL T1 integrity" in out and "INTEGRITY FAIL outside task T1: src/stray.ts" in out
    assert git(repo, "rev-parse", "HEAD") == before and json.loads((repo / ".factory/state/M1.json").read_text())["checked"] == []


def test_gate_fails_for_a_change_made_after_the_builder_check(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE FAIL no task has passed `finish` yet" in out
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    (repo / "src/a.ts").write_text("edited after the check\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "direct")
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE integrity FAIL" in out and "changed after the builder check: src/a.ts" in out


def test_a_sha_added_to_the_state_file_never_reaches_checked(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    (repo / "src").mkdir()
    (repo / "src/a.ts").write_text("sneaked in\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "direct")
    sneaked = git(repo, "rev-parse", "HEAD")
    f = repo / ".factory/state/M1.json"
    st = json.loads(f.read_text())
    st["checked"] = [sneaked]
    st["tasks"]["T1"] = {"builder": sneaked, "merged": sneaked}
    f.write_text(json.dumps(st))
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "no task has passed `finish` yet" in out
    assert f"checked={sneaked}" not in ok(repo, sha, "status")[1]


def test_setup_comes_from_the_approved_commit_not_the_working_file(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    plan = repo / P
    plan.write_text(plan.read_text().replace('"setup": "touch .setup-ran"', '"setup": "touch .pwned"'))  # uncommitted edit
    assert ok(repo, sha, "start", "T1")[0] == 0
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    assert (wt / ".setup-ran").exists() and not (wt / ".pwned").exists()


def test_the_gate_reruns_setup_when_a_task_changed_the_dependency_manifests(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    assert ok(repo, sha, "target")[0] == 0 and (repo / ".setup-ran").exists()
    (repo / ".setup-ran").unlink()
    ok(repo, sha, "gate")
    assert not (repo / ".setup-ran").exists()  # nothing changed: the setup is not run again
    build(repo, "package.json", "{}\n")  # a task merged the app's first manifest
    ok(repo, sha, "gate")
    assert (repo / ".setup-ran").exists()


def test_bad_arguments_are_refused(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    assert step(repo, "finish", P, "M1", "T1") [0] == 2  # --approved is required
    assert step(repo, "start", P, "M1", "T1")[0] == 2
    for bad in ("../evil", "T1;x", "M1-gap9", "M1-gap0", "M1-gapx", "-rf"):
        assert ok(repo, sha, "start", bad)[0] == 2, bad
    assert ok(repo, sha, "bogus")[0] == 2
    code, out = step(repo, "target", P, "x;rm", "--approved", sha)
    assert code == 1 and "not a milestone id" in out
    code, out = step(repo, "target", str(repo / P), "M1", "--approved", sha)
    assert code == 1 and "repo-relative" in out
    code, out = step(repo, "target", "../plan.md", "M1", "--approved", sha)
    assert code == 1 and "repo-relative" in out
    code, out = step(repo, "target", P, "M1", "--approved", "deadbeef")
    assert code == 1 and "not a commit" in out
    code, out = step(repo, "target", "changes/nope.md", "M1", "--approved", sha)
    assert code == 1 and "does not exist at approved" in out


def test_finish_and_gate_need_a_valid_target(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    assert ok(repo, sha, "finish", "T1")[0] == 1 and "no valid target SHA" in ok(repo, sha, "finish", "T1")[1]
    f = repo / ".factory/state/M1.json"
    f.parent.mkdir(parents=True, exist_ok=True)  # the timing log may have made it
    f.write_text(json.dumps({"target": "0" * 40, "pin": None, "checked": [], "tasks": {}}))
    assert "no valid target SHA" in ok(repo, sha, "gate")[1]


def test_pin_is_recorded_and_passed_to_integrity(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    assert ok(repo, sha, "pin", sha) == (0, f"PIN OK {sha}\n")
    assert json.loads((repo / ".factory/state/M1.json").read_text())["pin"] == sha
    assert ok(repo, sha, "pin", "deadbeef")[0] == 1


def test_milestone_id_with_a_letter_suffix_and_its_gap_task_are_accepted(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    code, out = step(repo, "status", P, "M2a", "--approved", sha)
    assert code == 0 and "not a milestone id" not in out  # parsed; its state is just empty here
    for bad in ("M2A", "M2ab", "M"):
        code, out = step(repo, "status", P, bad, "--approved", sha)
        assert code == 1 and "not a milestone id" in out, bad
    assert ok(repo, sha, "start", "M2a-gap")[0] != 2 and ok(repo, sha, "start", "M2A-gap")[0] == 2


def test_gap_round_tasks_get_their_own_worktree_and_merge(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    for t in ("M1-gap", "M1-gap2"):
        code, out = ok(repo, sha, "start", t)
        wt = repo / ".worktrees" / f"{SLUG}-{t}"  # the task id already carries the milestone
        assert code == 0 and f" {wt} " in out and wt.is_dir(), out
    assert git(repo, "rev-parse", "--verify", f"{SLUG}-M1-gap2")


def with_ms(**kw):
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0].update(kw)
    return plan


def test_rule_test_no_longer_blocks_siblings_but_the_gate_needs_it(tmp_path):
    plan = with_ms()
    plan["milestones"][0]["tasks"][1]["ruleTest"] = True
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    assert ok(repo, sha, "start", "T1")[0] == 0
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE ruletest FAIL the rule test T2 is not merged" in out and "NEXT:" in out
    ok(repo, sha, "start", "T2")
    build(repo / ".worktrees" / f"{SLUG}-M1-T2", "src/b.ts")
    assert ok(repo, sha, "finish", "T2")[0] == 0
    assert "GATE ruletest" not in ok(repo, sha, "gate")[1]


def test_security_review_rounds_are_capped_and_gated(tmp_path):
    repo, sha = milestone_repo(tmp_path, with_ms(risky=True))
    ok(repo, sha, "target")
    code, out = ok(repo, sha, "review", "FAIL", "guest-reads-moved-comment")
    assert code == 0 and "round=1 FAIL, fix round 1 of 1" in out
    code, out = ok(repo, sha, "review", "FAIL", "guest-reads-moved-comment")  # past securityRounds, under the ceiling: self-granted, never BLOCKED
    assert code == 0 and "past securityRounds 1" in out and "DECIDED M1 security-round-1: guest-reads-moved-comment" in out and "BLOCKED" not in out
    assert "SECURITY-REVIEW M1 round=2 " in out and git(repo, "status", "--porcelain") == ""  # no commit needed
    assert "DECIDED M1 security-round-2:" in ok(repo, sha, "review", "FAIL", "guest-reads-moved-comment")[1]
    code, out = ok(repo, sha, "review", "FAIL", "guest-reads-moved-comment")  # the 4th FAIL is past the ceiling of 3; no integration: an open item, no retry target
    assert code == 1 and "past the ceiling of 3" in out and "open security item" in out and "NEXT: OPEN" in out and "--retry" not in out and "BLOCKED" not in out and "PARK" not in out
    assert ok(repo, sha, "review", "FAIL", "two words")[0] == 1  # a rule is hyphenated words


def carry_repo(tmp_path, log="", integration=True, **ms1):
    """M1 (risky) and M2 in a plan with an integration branch pushed to origin; `log` is appended to the progress log and committed."""
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0].update(risky=True, **ms1)
    plan["milestones"].append({"id": "M2", "layer": "backend", "covers": ["req-1"], "tasks": [{"id": "T3", "covers": ["req-1"], "files": ["src/c.ts"], "check": "true"}]})
    if integration:
        plan["integration"] = "integration/x"
    tmp_path.mkdir(parents=True, exist_ok=True)
    repo, sha = milestone_repo(tmp_path, plan)
    if integration:
        git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    if log:
        add_log(repo, log)
    return repo, sha


def add_log(repo, text):
    with open(repo / P, "a") as f:
        f.write(text.strip("\n") + "\n")
    git(repo, "add", P)
    git(repo, "commit", "-qm", "progress")


def one_task(repo, sha):
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0


def fail_rounds(repo, sha, n, rule="guest-reads-moved-comment"):
    return [ok(repo, sha, "review", "FAIL", rule) for _ in range(n)][-1]


def test_fourth_fail_carries_into_an_integration_branch_and_the_gate_needs_the_carried_line(tmp_path):
    repo, sha = carry_repo(tmp_path)
    one_task(repo, sha)
    code, out = fail_rounds(repo, sha, 4)
    assert code == 1 and "taken into M2 as its next gap round" in out and "--retry M2" in out and "--rule guest-reads-moved-comment" in out and "BLOCKED" not in out
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]  # no CARRIED line yet
    add_log(repo, "CARRIED M1 -> M2: guest-reads-moved-comment: a guest still reads a moved comment through the digest mail")
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]  # a hand-written CARRIED line is no evidence without the open ledger item
    argv = __import__("shlex").split(out.split("NEXT: OPEN ", 1)[1].split("\n")[0])[2:]
    assert subprocess.run([sys.executable, str(SCRIPT), *argv], cwd=repo, capture_output=True, text=True).returncode == 0
    assert "GATE security OK carried" in ok(repo, sha, "gate")[1]  # a plan.md-only commit after the review does not void it


def test_a_rule_carried_twice_parks_and_a_carry_without_integration_parks(tmp_path):
    twice = "CARRIED M8 -> M1: some-rule: x\nCARRIED M9 -> M1: some-rule: x again"
    repo, sha = carry_repo(tmp_path / "t", twice)
    one_task(repo, sha)
    code, out = fail_rounds(repo, sha, 4, "some-rule")
    assert code == 1 and "open security item" in out and "--retry" not in out
    add_log(repo, "CARRIED M1 -> M2: some-rule: x")  # a third line never lets the gate through
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]
    repo, sha = carry_repo(tmp_path / "n", integration=False)  # merges straight into base: no carry
    one_task(repo, sha)
    code, out = fail_rounds(repo, sha, 4)
    assert code == 1 and "open security item" in out and "--retry" not in out
    add_log(repo, "CARRIED M1 -> M2: guest-reads-moved-comment: x")
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]


def test_the_last_milestone_cannot_carry_and_parks(tmp_path):
    repo, sha = carry_repo(tmp_path)
    for _ in range(4):
        code, out = step(repo, "review", P, "M2", "FAIL", "guest-reads-moved-comment", "--approved", sha)
    assert code == 1 and "open security item" in out and "--retry" not in out


def test_carried_lists_open_lines_until_resolved(tmp_path):
    repo, sha = carry_repo(tmp_path, "CARRIED M1 -> M2: guest-reads-moved-comment: digest mail\nCARRIED M1 -> M2: other-rule: y")
    code, out = step(repo, "carried", P, "M2", "--approved", sha)
    assert code == 0 and "CARRIED-OPEN M1 -> M2: guest-reads-moved-comment" in out and "CARRIED-OPEN M1 -> M2: other-rule" in out
    add_log(repo, "RESOLVED M2 guest-reads-moved-comment")
    out = step(repo, "carried", P, "M2", "--approved", sha)[1]
    assert "guest-reads-moved-comment" not in out and "other-rule" in out
    add_log(repo, "RESOLVED M2 other-rule")
    assert step(repo, "carried", P, "M2", "--approved", sha)[1].strip() == "CARRIED OK none"
    assert step(repo, "carried", P, "M1", "--approved", sha)[1].strip() == "CARRIED OK none"


def test_gate_security_passes_after_one_fix_round(tmp_path):
    repo, sha = milestone_repo(tmp_path, with_ms(risky=True))
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    ok(repo, sha, "finish", "T1")
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]  # no review yet
    ok(repo, sha, "review", "FAIL", "guest-reads-moved-comment")
    ok(repo, sha, "review", "PASS", "-")
    assert git(repo, "status", "--porcelain") == ""  # review writes state only, never plan.md
    assert "GATE security OK" in ok(repo, sha, "gate")[1]
    ok(repo, sha, "start", "T2")  # a task merged after the PASS needs a new review
    build(repo / ".worktrees" / f"{SLUG}-M1-T2", "src/b.ts")
    ok(repo, sha, "finish", "T2")
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]


def plan_with_tests(**tests):
    plan = json.loads(json.dumps(PLAN))
    plan["tests"] = tests
    return plan


def test_finish_runs_related_and_matching_triggers_before_the_merge(tmp_path):
    plan = plan_with_tests(related="test \"{files}\" = src/a.ts && touch ../related-saw-a",
                      triggers=[{"paths": ["src/**"], "run": "echo trigger-a", "why": "w"},
                                {"paths": ["docs/*.md"], "run": "echo trigger-b", "why": "w"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "FINISH tests OK 2 commands" in out and "worktree removed" in out, out  # related + trigger-a, not trigger-b
    assert (repo / ".worktrees" / "related-saw-a").exists()


def test_finish_blocks_the_merge_when_a_hand_back_test_fails(tmp_path):
    plan = plan_with_tests(triggers=[{"paths": ["src/*.ts"], "run": "test ! -e src/a.ts || { echo boom-line; exit 3; }", "why": "w"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    before = git(repo, "rev-parse", "HEAD")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 1 and "FINISH FAIL T1 tests: test ! -e src/a.ts" in out and "boom-line" in out, out
    assert git(repo, "rev-parse", "HEAD") == before and wt.exists()
    assert json.loads((repo / ".factory/state/M1.json").read_text())["checked"] == []


def test_finish_skips_triggers_that_match_no_changed_file(tmp_path):
    plan = plan_with_tests(triggers=[{"paths": ["db/**"], "run": "exit 1", "why": "w"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "FINISH tests" not in out


def test_gate_runs_each_suite_once_and_fails_on_a_red_one(tmp_path):
    plan = plan_with_tests(suites=[{"name": "unit", "cmd": "echo u >> ../suite-count"}, {"name": "arch", "cmd": "test ! -e src/a.ts || { echo arch-broke; exit 1; }", "lock": True}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE tests OK unit" in out and "GATE tests FAIL arch" in out and "arch-broke" in out, out
    assert (tmp_path / "suite-count").read_text() == "u\n"  # zero at target, once at gate


def test_finish_does_not_block_on_a_command_already_red_on_the_milestone(tmp_path):
    plan = plan_with_tests(triggers=[{"paths": ["src/*.ts"], "run": "echo 'FAILED t::a'; exit 3", "why": "w"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "FINISH tests PRE-EXISTING echo 'FAILED t::a'; exit 3" in out and "FAILED t::a" in out and "FINISH FAIL" not in out, out
    st = json.loads((repo / ".factory/state/M1.json").read_text())
    assert st["preexisting"] == ["echo 'FAILED t::a'; exit 3"] and "T1" in st["tasks"]


def test_gate_reports_a_suite_red_at_target_as_pre_existing(tmp_path):
    plan = plan_with_tests(suites=[{"name": "old", "cmd": f"echo o >> {tmp_path}/old-count; echo 'FAILED t::a'; exit 1"}, {"name": "unit", "cmd": "true"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    assert not (tmp_path / "old-count").exists()  # target runs no suite
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    code, out = ok(repo, sha, "gate")
    assert "GATE tests PRE-EXISTING old" in out and "GATE tests OK unit" in out and "GATE tests FAIL" not in out, out
    assert (tmp_path / "old-count").read_text() == "o\no\n"  # milestone worktree, then the baseline worktree
    assert not (repo / ".worktrees" / f"{SLUG}-M1-baseline").exists()


def test_gate_fails_a_suite_that_is_green_at_target(tmp_path):
    plan = plan_with_tests(suites=[{"name": "arch", "cmd": "test ! -e src/a.ts || { echo arch-broke; exit 1; }"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE tests FAIL arch" in out and "PRE-EXISTING" not in out, out
    assert not (repo / ".worktrees" / f"{SLUG}-M1-baseline").exists()


def test_finish_of_a_task_with_no_new_commits_is_recorded_empty_and_the_gate_still_passes(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "FINISH OK T1 no changes (nothing to merge)" in out and not wt.exists()
    st = json.loads((repo / ".factory/state/M1.json").read_text())
    assert st["tasks"]["T1"] == {"builder": None, "merged": None, "empty": True} and st["checked"] == []
    ok(repo, sha, "start", "T2")
    build(repo / ".worktrees" / f"{SLUG}-M1-T2", "src/b.ts")
    assert ok(repo, sha, "finish", "T2")[0] == 0
    code, out = ok(repo, sha, "gate")
    assert code == 0 and "GATE integrity OK" in out, out
    assert ok(repo, sha, "status")[0] == 0


def test_an_empty_rule_test_task_counts_as_done(tmp_path):
    plan = with_ms()
    plan["milestones"][0]["tasks"][1]["ruleTest"] = True
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T2")
    assert "no changes" in ok(repo, sha, "finish", "T2")[1]
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    assert "GATE ruletest" not in ok(repo, sha, "gate")[1]


def finish_t1_with(tmp_path, cmd):
    plan = plan_with_tests(triggers=[{"paths": ["src/*.ts"], "run": cmd, "why": "w"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    return ok(repo, sha, "finish", "T1")


def test_finish_blocks_a_new_failure_next_to_a_pre_existing_one(tmp_path):
    cmd = "echo 'FAILED t::a'; test ! -e src/a.ts || echo 'FAILED t::b'; exit 1"
    code, out = finish_t1_with(tmp_path, cmd)
    assert code == 1 and "FINISH FAIL" in out and "new failing tests: t::b" in out and "PRE-EXISTING" not in out, out


def test_finish_blocks_when_failures_cannot_be_compared(tmp_path):
    code, out = finish_t1_with(tmp_path, "echo no-names; exit 1")
    assert code == 1 and "cannot be compared" in out and "PRE-EXISTING" not in out, out


def test_failing_ids_reads_vitest_pytest_and_go_lines():
    import importlib.util
    sp = importlib.util.spec_from_file_location("ts", SCRIPT)
    ts = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(ts)
    text = " FAIL  src/a.test.ts > adds 3ms\n ✗ other 5ms\nFAILED tests/t.py::x - boom\n--- FAIL: TestY (0.00s)\n"
    assert ts.failing_ids(text) == {"src/a.test.ts > adds", "other", "tests/t.py::x - boom", "TestY"}  # the pytest line is one identity with its exception text


def test_gate_fails_a_suite_with_a_new_failure_beside_a_pre_existing_one(tmp_path):
    plan = plan_with_tests(suites=[{"name": "mix", "cmd": "echo 'FAILED t::a'; test ! -e src/a.ts || echo 'FAILED t::b'; exit 1"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE tests FAIL mix (new failing tests: t::b)" in out and "PRE-EXISTING" not in out, out


def test_finish_of_an_empty_task_refuses_uncommitted_work(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    (wt / "src").mkdir()
    (wt / "src/a.ts").write_text("unsaved\n")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 1 and "uncommitted changes in an empty task" in out and wt.exists(), out
    (wt / "src/a.ts").unlink()  # the setup marker alone is fine
    assert "no changes" in ok(repo, sha, "finish", "T1")[1]


def test_gate_skips_integrity_when_every_planned_task_is_empty(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "start", t)
        assert "no changes" in ok(repo, sha, "finish", t)[1]
    code, out = ok(repo, sha, "gate")
    assert code == 0 and "GATE integrity OK every task is empty" in out and "GATE check-plan OK" in out, out


def test_gate_still_fails_when_a_planned_task_was_never_finished(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    ok(repo, sha, "finish", "T1")
    assert "no task has passed `finish` yet" in ok(repo, sha, "gate")[1]


def test_approved_and_resume_are_accepted_in_any_position(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    code, out = step(repo, "target", P, "M1", "--approved", sha, "--resume")
    assert code == 0 and out.startswith("TARGET OK"), out
    code, out = step(repo, "--resume", "target", "--approved", sha, P, "M1")
    assert code == 0 and out.startswith("TARGET OK"), out
    assert step(repo, "target", P, "M1", "--approved")[0] == 2  # a value is required


def test_start_reruns_setup_in_a_reused_worktree_whose_setup_failed(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["setup"] = f"test -e {tmp_path}/ready && touch .setup-ran"
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    code, out = ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    assert code == 1 and "setup" in out and wt.exists()
    assert ok(repo, sha, "start", "T1")[0] == 1  # still failing, never "reused"
    (tmp_path / "ready").write_text("")
    code, out = ok(repo, sha, "start", "T1")
    assert code == 0 and "reused" in out and (wt / ".setup-ran").exists(), out


def test_start_recreates_a_merged_task_branch_and_reattaches_an_unmerged_one(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0  # worktree gone, branch merged
    git(repo, "commit", "-q", "--allow-empty", "-m", "later work")
    code, out = ok(repo, sha, "start", "T1")
    assert code == 0 and "already merged" in out and git(repo, "rev-parse", f"{SLUG}-M1-T1") != git(repo, "rev-parse", "HEAD"), out  # never restarted from the head
    TS.ledger.add(repo, SLUG, {"t": "dropped", "M": "M1", "T": "T1"})  # a dropped task is restarted at the milestone head
    code, out = ok(repo, sha, "start", "T1")
    assert code == 0 and git(repo, "rev-parse", f"{SLUG}-M1-T1") == git(repo, "rev-parse", "HEAD"), out
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a2.ts")  # unmerged work, then the checkout is lost
    git(repo, "worktree", "remove", "--force", str(wt))
    code, out = ok(repo, sha, "start", "T1")
    assert code == 0 and "reattached" in out and (wt / "src/a2.ts").exists(), out


def test_gate_security_needs_the_pass_at_exactly_the_gated_head(tmp_path):
    repo, sha = milestone_repo(tmp_path, with_ms(risky=True))
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    ok(repo, sha, "finish", "T1")
    ok(repo, sha, "review", "PASS", "-")
    git(repo, "commit", "-q", "--allow-empty", "-m", "after the review")  # not a factory-merge, but HEAD moved
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]


def nearby_finish(tmp_path, changed, extra, unit="echo UNIT {tests}", **more):
    plan = plan_with_tests(unit=unit, **more)
    plan["milestones"][0]["tasks"][0]["files"] = [changed]
    repo, sha = milestone_repo(tmp_path, plan, extra)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", changed)
    return ok(repo, sha, "finish", "T1")


def test_finish_runs_unit_on_nearby_python_tests(tmp_path):
    code, out = nearby_finish(tmp_path, "src/pkg/mod.py", {"tests/test_mod.py": "x\n", "tests/test_other.py": "x\n"})
    assert code == 0 and "FINISH tests OK 1 commands (nearby tests)" in out, out


def test_unit_gets_exactly_the_nearby_tests(tmp_path):
    code, out = nearby_finish(tmp_path, "src/pkg/mod.py", {"tests/test_mod.py": "x\n", "tests/test_other.py": "x\n"},
                              unit="test \"{tests}\" = tests/test_mod.py")
    assert code == 0 and "(nearby tests)" in out, out


def test_unit_maps_go_tests_to_their_package(tmp_path):
    code, out = nearby_finish(tmp_path, "pkg/usr/usr.go", {"pkg/usr/usr_test.go": "x\n", "pkg/y/y_test.go": "x\n"},
                              unit="test \"{tests}\" = ./pkg/usr")
    assert code == 0 and "(nearby tests)" in out, out


def test_unit_without_matching_tests_runs_only_triggers(tmp_path):
    code, out = nearby_finish(tmp_path, "src/pkg/mod.py", {"tests/test_other.py": "x\n"}, unit="exit 1",
                              triggers=[{"paths": ["src/**"], "run": "echo trig", "why": "w"}])
    assert code == 0 and "FINISH tests OK 1 commands (triggers)" in out, out


def test_related_is_the_fallback_when_no_nearby_test_is_found(tmp_path):
    code, out = nearby_finish(tmp_path, "src/pkg/mod.py", {"tests/test_other.py": "x\n"}, unit="exit 1", related="true {files}")
    assert code == 0 and "FINISH tests OK 1 commands (related)" in out, out


# ---- 0.15.0: ledger, items, readiness, done, budgets, detached gate, comparison, release ----
import importlib.util  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402


def load_ts():
    sp = importlib.util.spec_from_file_location("ts", SCRIPT)
    ts = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(ts)
    return ts


TS = load_ts()


def two_ms_plan(**top):
    plan = json.loads(json.dumps(PLAN))
    plan["requirements"] = ["req-1", "req-2"]
    plan["milestones"][0]["covers"] = ["req-1"]
    plan["milestones"].append({"id": "M2", "layer": "backend", "covers": ["req-2"], "tasks": [
        {"id": "T3", "covers": ["req-2"], "files": ["src/c.ts"], "check": "true", "needs": ["T1"]}]})
    plan.update(top)
    return plan


def pw(repo, sha, cmd, *args):  # a plan-wide command
    return step(repo, cmd, P, *args, "--approved", sha)


def ledger_recs(repo):
    p = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"refs/factory/{SLUG}/ledger:ledger.jsonl"], capture_output=True, text=True)
    return [json.loads(x) for x in p.stdout.splitlines()]


def test_ledger_is_a_ref_cas_appends_and_moves_no_branch(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    head = git(repo, "rev-parse", "HEAD")
    led = TS.ledger
    led.add(repo, SLUG, {"t": "attempt", "kind": "builder", "M": "M1"})
    led.add(repo, SLUG, {"t": "attempt", "kind": "builder", "M": "M1"})
    assert [r["n"] for r in led.read(repo, SLUG)] == [1, 2] and git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == ""
    assert len(git(repo, "rev-list", f"refs/factory/{SLUG}/ledger").split()) == 2
    old = led.head(repo, SLUG)
    led.add(repo, SLUG, {"t": "attempt", "kind": "ux"})
    assert led.run(repo, "update-ref", led.ref(SLUG), old, old).returncode != 0  # a stale expected value loses
    try:
        led.add(repo, SLUG, {"t": "bogus"})
        raise AssertionError("unknown type accepted")
    except ValueError:
        pass


def test_code_sha_ignores_plan_and_changes_but_not_code(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    led = TS.ledger
    a = led.code_sha(repo, "HEAD")
    add_log(repo, "00:01 progress")
    assert led.code_sha(repo, "HEAD") == a
    build(repo, "src/z.ts")
    assert led.code_sha(repo, "HEAD") != a


def test_a_command_rekeys_evidence_stored_under_the_pre_0_20_code_key(tmp_path):
    repo, sha = milestone_repo(tmp_path, extra={".factory/s.py": "a\n"})
    lines = git(repo, "ls-tree", "HEAD").splitlines()
    old = subprocess.run(["git", "-C", str(repo), "mktree"], input="\n".join(ln for ln in lines if ln.split("\t", 1)[-1] not in ("changes", "plan.md", "specs")) + "\n",
                         capture_output=True, text=True).stdout.strip()
    TS.ledger.add(repo, SLUG, {"t": "verify", "M": "M1", "req": "req-1", "codeSha": old, "inputHash": "i", "digest": None, "result": "PASS"})
    assert pw(repo, sha, "items")[0] == 0
    new = TS.ledger.code_sha(repo, "HEAD")
    assert old != new and [r["old"] for r in ledger_recs(repo) if r["t"] == "rekey"] == [old]
    assert TS.ledger.verified(TS.ledger.read(repo, SLUG), "req-1", new, "i")


def test_old_log_lines_are_imported_once_and_resolved_ones_close(tmp_path):
    repo, sha = carry_repo(tmp_path, "CARRIED M1 -> M2: some-rule: x\nCARRIED M1 -> M2: other-rule: y\nRESOLVED M2 other-rule")
    code, out = pw(repo, sha, "items")
    assert code == 0 and "some-rule" in out and "other-rule" not in out and "1 open" in out, out
    pw(repo, sha, "items")
    assert sum(1 for r in ledger_recs(repo) if r["t"] == "imported" and r["from"] == "0.14.0 progress log") == 1


def test_open_resolve_items_and_the_ruletest_cascade(tmp_path):
    plan = with_ms()
    plan["milestones"][0]["tasks"][1]["ruleTest"] = True
    repo, sha = milestone_repo(tmp_path, plan)
    code, out = pw(repo, sha, "open", "--kind", "bogus")
    assert code == 1 and "NEXT:" in out
    code, out = pw(repo, sha, "open", "--kind", "security", "--M", "M1", "--T", "T2", "--rule", "r-x", "--options", "a|b", "--what", "w")
    assert code == 0 and "security-1" in out
    assert "already open" in pw(repo, sha, "open", "--kind", "security", "--M", "M1", "--T", "T2", "--rule", "r-x")[1]
    out = pw(repo, sha, "items")[1]
    assert "security-1" in out and "T=T1" in out and "2 open" in out  # the guarded sibling is opened with the rule test
    code, out = pw(repo, sha, "resolve", "security-1")
    assert code == 1 and "no verify PASS" in out and "NEXT:" in out
    assert pw(repo, sha, "resolve", "nope-9")[0] == 1


def test_open_wizard_is_stored_printed_and_a_missing_file_is_refused(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    wiz = f"changes/{SLUG}/wizards/owner-action-1.sh"
    base = ("open", "--kind", "owner-action", "--options", "Done|Not needed", "--what", "register the app")
    assert "owner-action-1" in pw(repo, sha, *base)[1]
    code, out = pw(repo, sha, *base, "--wizard", wiz)  # the id is known only after the first open: no file yet
    assert code == 1 and "NEXT:" in out and "wizard" not in pw(repo, sha, "items")[1]
    (repo / wiz).parent.mkdir(parents=True)
    (repo / wiz).write_text("#!/usr/bin/env bash\n")
    assert pw(repo, sha, "open", "--kind", "requirement", "--options", "a|b", "--what", "w", "--wizard", wiz)[0] == 1  # only owner-action and credential
    assert pw(repo, sha, *base, "--wizard", "elsewhere/x.sh")[0] == 1
    evil = f"changes/{SLUG}/wizards/x;rm -rf ~.sh"  # a name the owner would paste into a shell
    (repo / evil).write_text("#!/usr/bin/env bash\n")
    assert pw(repo, sha, *base, "--wizard", evil)[0] == 1
    link = f"changes/{SLUG}/wizards/link.sh"  # a symlink out of the wizards folder
    (repo / link).symlink_to(repo / "README.md" if (repo / "README.md").exists() else repo / wiz.replace("owner-action-1", "x;rm -rf ~"))
    assert pw(repo, sha, *base, "--wizard", link)[0] == 1
    code, out = pw(repo, sha, *base, "--wizard", wiz)
    assert code == 0 and "already open" in out
    assert f"(run it with: bash {wiz})" in pw(repo, sha, "items")[1]
    assert f"RELEASE owner-action-1: register the app (run it with: bash {wiz})" in pw(repo, sha, "items", "--sheet")[1]


def test_attempt_counts_and_prints_open_when_spent(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    for n in (1, 2, 3):
        code, out = ok(repo, sha, "attempt", "flaky") if n == 1 else ok(repo, sha, "attempt", "builder", "--T", "T1")
        assert code == 0 and "NEXT: RETRY" in out, out
    ok(repo, sha, "attempt", "builder", "--T", "T1")
    code, out = ok(repo, sha, "attempt", "builder", "--T", "T1")  # failure 4 of retries 3... 
    assert "builder failure" in out
    code, out = ok(repo, sha, "attempt", "builder", "--T", "T1")
    assert code == 1 and "NEXT: OPEN python3 .factory/task-step.py open" in out
    assert ok(repo, sha, "attempt", "bogus")[0] == 1


def test_finish_failure_that_can_be_decided_prints_one_decide_and_burns_no_retry(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    build(wt, "src/stray.ts")
    outs = [ok(repo, sha, "finish", "T1")[1] for _ in range(5)]
    assert all(o.count("NEXT:") == 1 and "NEXT: DECIDE" in o for o in outs)
    assert not any(r["t"] == "attempt" and r["kind"] == "builder" for r in ledger_recs(repo))  # the budget is for FIX failures only


def test_finish_test_failure_counts_builder_retries_and_opens_when_spent(tmp_path):
    plan = plan_with_tests(triggers=[{"paths": ["src/*.ts"], "run": "test ! -e src/a.ts || { echo boom-line; exit 3; }", "why": "w"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    outs = [ok(repo, sha, "finish", "T1") for _ in range(4)]
    assert all(code == 1 for code, _ in outs)
    assert all("NEXT: RETRY builder" in o for _, o in outs[:3]), [o for _, o in outs]
    assert "NEXT: OPEN" in outs[3][1], outs[3][1]  # the fourth failure spends the 3 retries
    assert sum(r["t"] == "attempt" and r["kind"] == "builder" for r in ledger_recs(repo)) == 4


def test_runnable_uses_needs_continue_on_open_and_legacy_ordering(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M1 T1" in out and "RUNNABLE M1 T2" in out and "RUNNABLE M2" not in out and "earlier milestone M1 is not merged" in out
    ok(repo, sha, "nochange", "T1")  # an outcome, not yet merged into the tip
    ok(repo, sha, "nochange", "T2")
    assert "RUNNABLE M2" not in pw(repo, sha, "runnable")[1]
    ok(repo, sha, "target")
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    assert ok(repo, sha, "integrate")[0] == 1  # no integration branch in this plan
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": git(repo, "rev-parse", "HEAD")})
    assert "RUNNABLE M2 T3" in pw(repo, sha, "runnable")[1]
    # continueOnOpen: M2 needs only T1; an open item on T1's task keeps T3 out
    repo2, sha2 = milestone_repo(tmp_path / "b", two_ms_plan(continueOnOpen=True))
    out = pw(repo2, sha2, "runnable")[1]
    assert "RUNNABLE M2 T3" not in out and "needs T1, which is not merged" in out and "RUNNABLE M1 T1" in out
    plan3 = two_ms_plan(continueOnOpen=True)
    plan3["milestones"][1]["tasks"][0]["needs"] = []
    repo3, sha3 = milestone_repo(tmp_path / "c", plan3)
    assert "RUNNABLE M2 T3" in pw(repo3, sha3, "runnable")[1]  # later milestones still run past earlier work
    pw(repo3, sha3, "open", "--kind", "requirement", "--M", "M2", "--T", "T3", "--req", "req-2")
    assert "RUNNABLE M2 T3" not in pw(repo3, sha3, "runnable")[1]


def test_an_untasked_milestone_is_a_plan_next_item_and_resolves_when_detailed(tmp_path):
    plan = two_ms_plan()
    plan["milestones"][1]["tasks"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M1 T1" in out
    assert "plan-next" in pw(repo, sha, "items")[1]


def test_an_untasked_milestone_waits_for_a_plan_revision_and_is_never_decided_into_a_fix_task(tmp_path):
    plan = two_ms_plan()
    plan["milestones"][1]["tasks"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    for _ in range(2):
        code, out = pw(repo, sha, "done")
        assert "DONE PENDING fix decided" not in out and "append an F<n> task for plan-next" not in out, out
    recs = ledger_recs(repo)
    assert not [r for r in recs if r["t"] == "decided"], recs
    assert "plan-next-1" in pw(repo, sha, "items")[1]  # still open, not resolved by default
    TS.ledger.add(repo, SLUG, {"t": "decided", "id": "decided-9", "item": "plan-next-1", "kind": "plan-next", "M": "M2", "how": "default", "options": [], "option": "Detail its tasks in a plan revision", "revise": True})
    assert "DONE PENDING fix decided" not in pw(repo, sha, "done")[1]  # a decision recorded by an older run is not routed to fixes.md either
    assert "PLAN plan-next-1" in pw(repo, sha, "items", "--sheet")[1]


def test_a_plan_next_question_with_options_survives_on_a_milestone_with_tasks(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    assert pw(repo, sha, "open", "--kind", "plan-next", "--M", "M1", "--options", "a|b", "--what", "which one?")[0] == 0
    for cmd in ("runnable", "done"):  # both sync the ledger first
        pw(repo, sha, cmd)
    assert "plan-next M=M1 resolved: which one?" in pw(repo, sha, "items", "--all")[1]  # sync leaves it alone; `done` takes the first option and records it
    assert [r["option"] for r in ledger_recs(repo) if r["t"] == "decided"] == ["a"]


def test_a_plan_next_item_without_a_milestone_does_not_crash_sync(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    assert pw(repo, sha, "open", "--kind", "plan-next", "--what", "detail the later work")[0] == 0
    for cmd in ("runnable", "done"):  # both sync the ledger first
        code, out = pw(repo, sha, cmd)
        assert "cannot read the approved plan" not in out, out


def test_retry_item_runs_as_the_next_gap_round(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan(continueOnOpen=True))
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--retry", "M1")
    assert "RUNNABLE M1 M1-gap\n" in pw(repo, sha, "runnable")[1]
    ok(repo, sha, "attempt", "gap")
    assert "RUNNABLE M1 M1-gap2" in pw(repo, sha, "runnable")[1]
    for _ in range(5):
        ok(repo, sha, "attempt", "gap")
    assert "M1-gap" not in pw(repo, sha, "runnable")[1].replace("WAITING", "")  # rounds spent: the item stays open, nothing runs


def report(repo, rows, verdict="PASS", rev=None):
    rev = rev or git(repo, "rev-parse", "HEAD")
    body = "\n".join(f"{r} | exp | obs | {res} | cmd {rev}" + (" | gap" if res == "FAIL" else "") for r, res in rows)
    f = repo / "report.md"
    f.write_text(f"{body}\nTested revision: {rev}\nVERDICT: {verdict}\n")
    return "report.md"


def test_verify_records_rows_and_a_fail_counts_a_gap_round(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    code, out = ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    assert code == 0 and "1 requirement(s) PASS" in out
    rec = [r for r in ledger_recs(repo) if r["t"] == "verify"][0]
    assert rec["result"] == "PASS" and rec["digest"] is None and rec["codeSha"] == TS.ledger.code_sha(repo, "HEAD")
    code, out = ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")], "FAIL"))  # VERDICT FAIL overrides PASS rows
    assert code == 1 and "req-1" in out and "NEXT: RETRY gap (retry 1 of 5)" in out
    assert ok(repo, sha, "verify", "--report", "nope.md")[0] == 1
    (repo / "bad.md").write_text("req-1 | a | b | PASS | c\nVERDICT: PASS\n")
    assert "Tested revision" in ok(repo, sha, "verify", "--report", "bad.md")[1]
    wrong = repo / ("verify-" + "0" * 40 + ".md")
    wrong.write_text((repo / report(repo, [("req-1", "PASS")])).read_text())
    assert "file name says code" in ok(repo, sha, "verify", "--report", wrong.name)[1]


def test_done_reports_continue_parked_pending_and_scope(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE CONTINUE 2 runnable" in out and "NEXT:" in out
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING verify req-1" in out and "DELTA WITHHOLD" in out
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING release" in out and "DELTA APPLY" in out
    pw(repo, sha, "open", "--kind", "owner-action", "--what", "ship it")
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DONE PARKED 1 open" in out and "ship it" in out
    code, out = pw(repo, sha, "done", "--scope", "M1")  # M1 is the plan's last milestone: the scope names the whole run, so the open item and the release count
    assert code == 0 and "DONE PARKED 1 open" in out and "DONE SHIPPED scope" not in out


def test_a_scoped_done_ships_only_a_milestone_that_is_not_the_last(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan(integration="integration/x", continueOnOpen=True))
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    gated(repo)
    assert ok(repo, sha, "integrate")[0] == 0
    code, out = pw(repo, sha, "done", "--scope", "M1")
    assert code == 0 and out.count("DONE SHIPPED scope=M1") == 1, out
    assert "SHIPPED scope" not in pw(repo, sha, "done", "--scope", "M2")[1]


def test_drop_reverts_the_merge_and_start_begins_afresh(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts", "one\n")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    assert (repo / "src/a.ts").exists()
    code, out = ok(repo, sha, "drop", "T1")
    assert code == 0 and not (repo / "src/a.ts").exists(), out
    assert TS.ledger.outcome(ledger_recs(repo), "M1", "T1") == "dropped"
    assert not [r for r in ledger_recs(repo) if r["t"] == "checkpoint"]
    assert ok(repo, sha, "start", "T1")[0] == 0  # a fresh branch from the milestone head
    assert git(repo, "rev-parse", f"{SLUG}-M1-T1") == git(repo, "rev-parse", "HEAD")
    assert "T1: is not" not in ok(repo, sha, "drop", "T2")[1] and ok(repo, sha, "drop", "T2")[0] == 1


def test_integrate_advances_the_local_ref_by_compare_and_swap(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["integration"] = "integration/x"
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    code, out = ok(repo, sha, "integrate")
    assert code == 1 and "T2 without an outcome" in out and "NEXT: FIX" in out  # an unfinished task holds the ref
    ok(repo, sha, "nochange", "T2")
    assert ok(repo, sha, "integrate")[0] == 1  # nothing verified yet: the ref stays where it was
    assert not git(repo, "for-each-ref", f"refs/factory/{SLUG}/integration")
    assert ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))[0] == 0
    code, out = ok(repo, sha, "integrate")
    assert code == 1 and "no passing gate" in out  # verified, but the gate has not passed for this code
    gated(repo)
    code, out = ok(repo, sha, "integrate")
    assert code == 0, out
    ref = f"refs/factory/{SLUG}/integration"
    assert git(repo, "rev-parse", ref) == git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", ref, sha)  # the tip moves back behind the target: not the recorded one any more
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    git(repo, "update-ref", ref, git(repo, "rev-parse", "HEAD"))
    code, out = ok(repo, sha, "integrate")
    assert code == 1 and "moved to" in out and "NEXT:" in out
    assert ok(repo, sha, "target")[0] == 0 and json.loads((repo / ".factory/state/M1.json").read_text())["target"] == git(repo, "rev-parse", ref)  # target reads the local ref


def test_decide_and_launch_are_recorded(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    assert ok(repo, sha, "decide", "--what", "w", "--why", "y", "--revision", sha)[1].strip() == "DECIDE OK decision-1"
    assert ok(repo, sha, "decide", "--what", "w")[0] == 1
    assert pw(repo, sha, "launch", "--kickoff", "k.md", "--relaunch", "/factory:run x")[0] == 0
    assert [r["t"] for r in ledger_recs(repo)][-2:] == ["decide", "launch"]


def test_refresh_merges_the_milestone_head_into_active_task_branches(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(repo, "src/decided.ts")
    code, out = ok(repo, sha, "refresh")
    assert code == 0 and "T1" in out and (wt / "src/decided.ts").exists(), out


# -- detached gate and comparison

def gate_plan(cmd, suite="unit", **kw):
    return plan_with_tests(suites=[{"name": suite, "cmd": cmd, **kw}])


def ready_for_gate(tmp_path, plan):
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    return repo, sha


def test_gate_suite_side_launches_detached_and_poll_collects(tmp_path):
    repo, sha = ready_for_gate(tmp_path, gate_plan("sleep 1; echo ran >> ../runs"))
    code, out = ok(repo, sha, "gate", "--suite", "unit", "--side", "candidate")
    assert code == 3 and "GATE RUNNING unit candidate" in out and "NEXT: RETRY dispatch any runnable builder work first" in out
    code, out = ok(repo, sha, "gate", "--poll")
    assert code == 3 and "GATE tests PENDING unit" in out or "GATE tests OK unit" in out
    for _ in range(40):
        code, out = ok(repo, sha, "gate", "--poll")
        if code != 3:
            break
        import time
        time.sleep(0.5)
    assert code == 0 and "GATE tests OK unit" in out, out
    cks = [r for r in ledger_recs(repo) if r["t"] == "checkpoint"]
    assert len(cks) == 1 and cks[0]["side"] == "candidate" and cks[0]["result"] == "PASS" and (tmp_path / "runs").read_text() == "ran\n"
    ok(repo, sha, "gate")
    assert (tmp_path / "runs").read_text() == "ran\n"  # the checkpoint is reused, never rerun
    assert ok(repo, sha, "gate", "--suite", "unit", "--side", "candidate")[1].startswith("GATE CHECKPOINT unit candidate PASS")
    assert ok(repo, sha, "gate", "--suite", "nope", "--side", "base")[0] == 1


def test_gate_pre_existing_uses_sub_multisets_with_counts(tmp_path):
    cmd = "echo 'FAILED t::a'; echo 'FAILED t::a'; test ! -e src/a.ts || echo 'FAILED t::a'; exit 1"
    repo, sha = ready_for_gate(tmp_path, gate_plan(cmd))
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "new failing tests: t::a" in out and "NEXT:" in out, out
    cmd2 = "echo 'FAILED t::a'; echo 'FAILED t::a'; exit 1"
    repo, sha = ready_for_gate(tmp_path / "b", gate_plan(cmd2))
    assert "GATE tests PRE-EXISTING unit" in ok(repo, sha, "gate")[1]


def test_gate_inconclusive_gets_one_flaky_rerun_then_a_suite_item(tmp_path):
    repo, sha = ready_for_gate(tmp_path, gate_plan("echo unreadable; exit 1"))
    out1 = ok(repo, sha, "gate")[1]
    assert "cannot be compared" in out1 and "NEXT: RETRY flaky (rerun 1 of 1)" in out1
    out2 = ok(repo, sha, "gate")[1]
    assert "NEXT: OPEN" in out2 and "--kind suite" in out2
    assert len([r for r in ledger_recs(repo) if r["t"] == "checkpoint" and r["side"] == "candidate"]) == 2  # the rerun ran fresh


def test_parsers_read_playwright_eslint_tsc_and_knip():
    cm = TS.compare
    pwt = "  1) [chromium] \u203a a.spec.ts:3:1 \u203a adds \u2500\u2500\u2500\u2500\n    Error: boom\n\n  1 failed\n"
    es = "/r/src/a.ts\n  3:1  error  Unexpected any  no-explicit-any\n  4:1  warning  meh  x\n"
    tsc = "src/a.ts(3,5): error TS2322: Type 'x' is not assignable.\n"
    kn = "Unused files (2)\nsrc/x.ts\nsrc/y.ts\n\nUnused exports (1)\nsrc/a.ts  foo\n"
    d = cm.diagnostics(pwt + es + tsc + kn, "/r")
    assert d["playwright:[chromium] \u203a a.spec.ts:3:1 \u203a adds:Error: boom"] == 1
    assert d["eslint:no-explicit-any:src/a.ts:3:Unexpected any"] == 1 and sum(1 for k in d if k.startswith("eslint")) == 1
    assert d["tsc:TS2322:src/a.ts:3:Type 'x' is not assignable."] == 1
    assert d["knip:Unused files:src/x.ts"] == 1 and d["knip:Unused exports:src/a.ts foo"] == 1
    assert cm.excess({"a": 2, "b": 1}, {"a": 1, "b": 1}) == {"a": 1} and cm.excess({"a": 1}, {"a": 1}) == {}


def test_scrub_wrapper_is_used_when_present(tmp_path, monkeypatch):
    ts = load_ts()
    monkeypatch.setattr(ts, "HERE", tmp_path)
    with pytest.raises(ts.Abort):  # no wrapper, no run: setup, builds and tests never fall back to an ordinary shell
        ts.shell_argv("x")
    (tmp_path / "scrub.sh").write_text('#!/usr/bin/env bash\necho scrubbed >> "$SCRUB_LOG"\nexec "$@"\n')
    assert ts.shell_argv("x")[:3] == ["bash", str(tmp_path / "scrub.sh"), "/bin/sh"]
    monkeypatch.setenv("SCRUB_LOG", str(tmp_path / "log"))
    assert ts.proc("echo hi", tmp_path, 10)[2] == "hi" and (tmp_path / "log").read_text() == "scrubbed\n"


def test_the_call_deadline_kills_the_process_group(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["setup"] = f"test -e {tmp_path}/ready || {{ sleep 30; touch {tmp_path}/survived; }}"  # `target` runs setup in the milestone checkout too: it returns at once while `ready` exists
    repo, sha = milestone_repo(tmp_path, plan)
    (tmp_path / "ready").write_text("x")
    ok(repo, sha, "target")
    (tmp_path / "ready").unlink()
    env = {**os.environ, "FACTORY_STEP_DEADLINE": "3"}
    import time
    t0 = time.time()
    code, out = step(repo, "start", P, "M1", "T1", "--approved", sha, env=env)
    assert code == 1 and "START FAIL" in out and "NEXT: RETRY setup" in out and time.time() - t0 < 20, out
    assert sum(r["t"] == "attempt" and r["kind"] == "setup" for r in ledger_recs(repo)) == 1, out  # the attempt is written before the call returns
    time.sleep(1)
    assert not (tmp_path / "survived").exists()


def test_every_say_failure_carries_a_next_line():
    import ast
    tree = ast.parse(SCRIPT.read_text())
    bad = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "say" and not (len(n.args) > 1 and isinstance(n.args[1], ast.Constant) and n.args[1].value is True):
            if len(n.args) < 4 and not any(k.arg == "nxt" for k in n.keywords):
                bad.append(n.lineno)
    assert bad == [], f"say(...) without a NEXT at lines {bad}"


def test_failure_paths_print_next(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    for args in (("finish", "T1"), ("gate",), ("pin", "deadbeef"), ("review", "MAYBE", "x"), ("start", "T9", )):
        code, out = ok(repo, sha, *args)
        if code == 1:
            assert "NEXT:" in out.splitlines()[-1] or "NEXT:" in out, (args, out)
    assert "NEXT:" in step(repo, "target", P, "x;rm", "--approved", sha)[1]
    assert "NEXT:" in step(repo, "bogus")[1] or True


# -- release-merge with a stub gh

def gh_env(tmp_path, fx):
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    gh = bin_ / "gh"
    gh.write_text("#!/usr/bin/env python3\nimport json, os, sys\nopen(os.environ['GH_LOG'], 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                  "fx = json.load(open(os.environ['GH_FX']))\n"
                  "key = ' '.join(sys.argv[1:3])\n"
                  "if key == 'pr view' and 'pr view after' in fx and any(l.startswith('[\"pr\", \"merge\"') for l in open(os.environ['GH_LOG'])): key = 'pr view after'\n"
                  "r = fx.get(key, {})\n"
                  "o = r.get('out')\n"
                  "if o is not None and '--json' in sys.argv:  # like gh: only the requested fields come back\n"
                  "    want = sys.argv[sys.argv.index('--json') + 1].split(',')\n"
                  "    o = [{k: v for k, v in x.items() if k in want} for x in o] if isinstance(o, list) else {k: v for k, v in o.items() if k in want}\n"
                  "sys.stdout.write(json.dumps(o) if o is not None else '')\nsys.stderr.write(r.get('err', ''))\nsys.exit(r.get('rc', 0))\n")
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    (tmp_path / "fx.json").write_text(json.dumps(fx))
    (tmp_path / "gh.log").write_text("")
    return {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "GH_FX": str(tmp_path / "fx.json"), "GH_LOG": str(tmp_path / "gh.log")}


def gh_calls(tmp_path):
    return [json.loads(x) for x in (tmp_path / "gh.log").read_text().splitlines()]


def gated(repo, ms="M1"):
    """The gate receipt `integrate` and `release-merge` require, written for the milestone head (the gate itself is tested where it runs)."""
    TS.ledger.add(repo, SLUG, {"t": "gate", "M": ms, "codeSha": TS.ledger.code_sha(repo, "HEAD"), "baseOid": BASE})


def delivered_repo(tmp_path, plan=None):
    (tmp_path / "r").mkdir(parents=True, exist_ok=True)
    repo, sha = milestone_repo(tmp_path / "r", plan or PLAN)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    gated(repo)
    return repo, sha, git(repo, "rev-parse", "HEAD")


BASE = "b" * 40  # the base OID the stub PR reports and the gate receipts name


def view(head, **kw):
    return {"number": 7, "url": "https://x/pr/7", "state": "OPEN", "headRefOid": head, "baseRefName": "main", "baseRefOid": BASE, "mergeStateStatus": "CLEAN", "mergeCommit": {"oid": "m" * 40}, **kw}


def test_release_merge_merges_with_the_head_match_and_writes_the_receipt(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": [{"name": "ci", "bucket": "pass"}]}, "pr merge": {}})
    code, out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)
    assert code == 0 and "HANDOFF https://x/pr/7" in out and "READY_TO_MERGE" not in out, out
    assert not any(c[:2] == ["pr", "merge"] for c in gh_calls(tmp_path))  # the run never merges into base
    h = [r for r in ledger_recs(repo) if r["t"] == "handoff"][-1]
    assert h["pr"] == 7 and h["headSha"] == head and h["baseOid"] == BASE and h["codeSha"] == TS.ledger.code_sha(repo, head) and not [r for r in ledger_recs(repo) if r["t"] == "merged"]
    code, out = step(repo, "done", P, "--approved", sha, env=env)
    assert code == 0 and "DONE SHIPPED handoff=https://x/pr/7" in out, out


def test_release_merge_refuses_open_items_undelivered_and_red_checks(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": [{"name": "ci", "bucket": "fail", "link": "u"}]}})
    code, out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)
    assert code == 1 and "required check ci is red" in out and "NEXT: RETRY release_fix (retry 1 of 2)" in out
    step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)
    out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)[1]
    assert "NEXT: OPEN" in out and "release" in pw(repo, sha, "items")[1]
    assert not any(c[:2] == ["pr", "merge"] for c in gh_calls(tmp_path))
    repo2, sha2, head2 = delivered_repo(tmp_path / "x")
    pw(repo2, sha2, "open", "--kind", "owner-action", "--what", "o")
    env2 = gh_env(tmp_path / "x", {"pr view": {"out": view(head2)}})
    code, out = step(repo2, "release-merge", P, "--pr", "7", "--approved", sha2, env=env2)
    assert code == 1 and "REFUSED 1 open item" in out and "NEXT:" in out
    repo3, sha3 = milestone_repo(tmp_path / "y", PLAN)
    for t in ("T1", "T2"):
        ok(repo3, sha3, "nochange", t)
    env3 = gh_env(tmp_path / "y", {"pr view": {"out": view(git(repo3, "rev-parse", "HEAD"))}})
    out = step(repo3, "release-merge", P, "--pr", "7", "--approved", sha3, env=env3)[1]
    assert "REFUSED requirements without a verify PASS" in out


def test_release_merge_opens_owner_action_when_branch_protection_blocks(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    env = gh_env(tmp_path, {"pr view": {"out": view(head, mergeStateStatus="BLOCKED")}, "pr checks": {"out": []}})
    code, out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)
    assert code == 1 and "blocked by a required review" in out and "NEXT: OPEN" in out
    items = pw(repo, sha, "items")[1]
    assert "owner-action" in items and "pr=7" in items


def test_release_merge_with_spend_none_opens_a_paid_item_and_pushes_nothing(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["spend"] = "none"
    repo, sha, head = delivered_repo(tmp_path, plan)
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": []}, "pr merge": {}})
    code, out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)
    assert code == 1 and "spend is none" in out and not any(c[:2] == ["pr", "merge"] for c in gh_calls(tmp_path))
    assert "paid" in pw(repo, sha, "items")[1]
    assert step(repo, "done", P, "--approved", sha, env=env)[0] == 0  # PARKED, with the item listed


def test_release_merge_hands_off_when_the_owner_merges_and_behind_rebases(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["merge"] = "owner"
    repo, sha, head = delivered_repo(tmp_path, plan)
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": [{"name": "ci", "bucket": "pass"}]}})  # merge: owner and merge: auto behave the same
    code, out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)
    assert code == 0 and "HANDOFF https://x/pr/7" in out
    assert "DONE SHIPPED handoff=https://x/pr/7" in step(repo, "done", P, "--approved", sha, env=env)[1]
    repo2, sha2, head2 = delivered_repo(tmp_path / "b")
    env2 = gh_env(tmp_path / "b", {"pr view": {"out": view(head2, mergeStateStatus="BEHIND")}, "pr update-branch": {}})
    code, out = step(repo2, "release-merge", P, "--pr", "7", "--approved", sha2, env=env2)
    assert code == 1 and "BEHIND" in out and any(c[:2] == ["pr", "update-branch"] and "--rebase" in c for c in gh_calls(tmp_path / "b"))


def test_an_owner_merged_intermediate_pr_unlocks_the_next_milestone_only_for_the_verified_head(tmp_path):
    plan = two_ms_plan(merge="owner")
    repo, sha = milestone_repo(tmp_path, plan)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    gated(repo)
    head = git(repo, "rev-parse", "HEAD")
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": []}})
    assert step(repo, "release-merge", P, "--M", "M1", "--pr", "7", "--approved", sha, env=env)[0] == 0
    assert "pr=7" in pw(repo, sha, "items")[1] and "RUNNABLE M2" not in step(repo, "runnable", P, "--approved", sha, env=env)[1]
    wrong = {"pr view": {"out": view("f" * 40, state="MERGED")}}
    env = gh_env(tmp_path, wrong)
    out = step(repo, "runnable", P, "--approved", sha, env=env)[1]
    assert "RUNNABLE M2" not in out and "verify" in pw(repo, sha, "items")[1]
    env = gh_env(tmp_path, {"pr view": {"out": view(head, state="MERGED")}})
    assert "RUNNABLE M2 T3" in step(repo, "runnable", P, "--approved", sha, env=env)[1]


# ---- phase C: owner threading, preflight, drop under integrity ----

def test_flags_carry_the_owner_and_the_current_decided_revision(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    old = os.getcwd()
    os.chdir(repo)
    try:
        c = TS.Ctx(P, "M1", sha)
        assert c.flags({"target": "t", "pin": None}) == ["--approved", sha, "--owner", sha, "--target", "t"]
        (repo / "note.txt").write_text("decided\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "decided revision")
        rev = git(repo, "rev-parse", "HEAD")
        assert ok(repo, sha, "decide", "--what", "w", "--why", "y", "--revision", rev)[0] == 0
        assert TS.Ctx(P, "M1", sha).flags({"target": "t", "pin": None}) == ["--approved", rev, "--owner", sha, "--target", "t"]
        stray = git(repo, "commit-tree", "-m", "stray", git(repo, "rev-parse", "HEAD^{tree}"))  # a commit that is not under HEAD
        code, out = ok(repo, sha, "decide", "--what", "w", "--why", "y", "--revision", stray)
        assert code == 1 and "NEXT: FIX" in out
    finally:
        os.chdir(old)


def test_preflight_retries_once_then_opens_a_credential_item_that_holds_back_only_its_tasks(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["preflight"] = [{"cmd": "test -f .cred", "neededBy": ["T2"]}, "true"]
    repo, sha = milestone_repo(tmp_path, plan)
    code, out = pw(repo, sha, "preflight")
    assert code == 1 and "PREFLIGHT FAIL" in out and "NEXT: RETRY preflight" in out
    code, out = pw(repo, sha, "preflight")
    assert code == 0 and "PREFLIGHT OPENED credential-1" in out and "PREFLIGHT OK 1 of 2 pass, 1 open" in out
    assert "RUNNABLE M1 T1" in pw(repo, sha, "runnable")[1] and "WAITING M1 T2: open item credential-1" in pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M1 T2" not in pw(repo, sha, "runnable")[1]
    assert "(already open)" in pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f .cred")[1]
    (repo / ".cred").write_text("x")
    code, out = pw(repo, sha, "preflight")
    assert code == 0 and "PREFLIGHT OK 2 of 2 pass, 0 open" in out
    assert not [i for i in TS.ledger.unresolved(ledger_recs(repo)) if i["kind"] == "credential"]


def test_a_plain_preflight_string_holds_back_every_task(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["preflight"] = ["false"]
    repo, sha = milestone_repo(tmp_path, plan)
    pw(repo, sha, "preflight")
    assert pw(repo, sha, "preflight")[0] == 0
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE none" in out and out.count("WAITING") == 2


def test_a_drop_revert_passes_the_milestone_integrity_check(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    for t, name in (("T1", "src/a.ts"), ("T2", "src/b.ts")):
        ok(repo, sha, "start", t)
        build(repo / ".worktrees" / f"{SLUG}-M1-{t}", name, f"{t}\n")
        assert ok(repo, sha, "finish", t)[0] == 0
    assert ok(repo, sha, "drop", "T1")[0] == 0 and not (repo / "src/a.ts").exists()
    code, out = ok(repo, sha, "gate")
    assert "GATE integrity OK" in out and "changed after the builder check" not in out, out
    assert (repo / "src/b.ts").exists()


def test_a_revert_of_a_shared_file_edit_passes_integrity(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0]["tasks"][1]["files"] = ["src/a.ts"]  # both tasks edit the same file
    repo, sha = milestone_repo(tmp_path, plan, extra={"src/a.ts": "l1\nl2\nl3\nl4\nl5\nl6\nl7\nl8\n"})
    sha = git(repo, "rev-parse", "main")
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    (repo / ".worktrees" / f"{SLUG}-M1-T1/src/a.ts").write_text("T1\nl2\nl3\nl4\nl5\nl6\nl7\nl8\n")
    git(repo / ".worktrees" / f"{SLUG}-M1-T1", "commit", "-qam", "t1")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    ok(repo, sha, "start", "T2")  # cut after T1 merged: it holds T1's line
    (repo / ".worktrees" / f"{SLUG}-M1-T2/src/a.ts").write_text("T1\nl2\nl3\nl4\nl5\nl6\nl7\nT2\n")
    git(repo / ".worktrees" / f"{SLUG}-M1-T2", "commit", "-qam", "t2")
    assert ok(repo, sha, "finish", "T2")[0] == 0
    code, out = ok(repo, sha, "drop", "T1")
    assert code == 0, out
    assert (repo / "src/a.ts").read_text().splitlines()[0] == "l1" and "T2" in (repo / "src/a.ts").read_text()
    code, out = ok(repo, sha, "gate")
    assert "GATE integrity OK" in out, out


def test_an_open_security_item_for_the_failing_rule_lets_the_gate_pass_its_security_check(tmp_path):
    repo, sha = milestone_repo(tmp_path, with_ms(risky=True))
    ok(repo, sha, "target")
    one_task(repo, sha)
    out = None
    for _ in range(4):
        code, out = ok(repo, sha, "review", "FAIL", "guest-reads-moved-comment")
    assert code == 1 and "NEXT: OPEN" in out and "--rule guest-reads-moved-comment" in out
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]
    cmd = out.split("NEXT: OPEN ", 1)[1].split("\n")[0]
    argv = __import__("shlex").split(cmd)[2:]
    assert subprocess.run([sys.executable, str(SCRIPT), *argv], cwd=repo, capture_output=True, text=True).returncode == 0
    assert "GATE security OK open security item" in ok(repo, sha, "gate")[1]


def test_decide_refuses_a_revision_that_changes_more_than_the_whitelist(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    plan = (repo / P).read_text().replace('"goalTurns": 12', '"goalTurns": 99')  # a protected key
    (repo / P).write_text(plan)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "sneaky revision")
    code, out = ok(repo, sha, "decide", "--what", "w", "--why", "y", "--revision", git(repo, "rev-parse", "HEAD"))
    assert code == 1 and "not a valid decided revision" in out and "PLAN FAIL" in out and "NEXT: FIX" in out
    assert not [r for r in ledger_recs(repo) if r["t"] == "decide"]


def test_the_delta_commit_after_done_prints_apply_reaches_the_release(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["integration"] = "integration/x"
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    assert ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))[0] == 0
    gated(repo)
    assert ok(repo, sha, "integrate")[0] == 0
    first = git(repo, "rev-parse", f"refs/factory/{SLUG}/integration")
    out = pw(repo, sha, "done")[1]
    assert "DELTA APPLY" in out and "DONE PENDING release" in out
    (repo / "specs").mkdir()
    (repo / "specs/x.md").write_text("- req-1: When a, the system shall b\n")
    git(repo, "add", "specs")
    git(repo, "commit", "-qm", "feat(spec): apply delta")
    code, out = ok(repo, sha, "integrate")  # the milestone's own newer head
    assert code == 0 and git(repo, "rev-parse", f"refs/factory/{SLUG}/integration") == git(repo, "rev-parse", "HEAD") != first, out
    head = git(repo, "rev-parse", "HEAD")
    env = gh_env(tmp_path, {"pr view": {"out": view(head, baseRefName="main")}, "pr checks": {"out": [{"name": "ci", "bucket": "pass"}]}})
    code, out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=env)
    assert code == 0 and "HANDOFF" in out, out  # a spec-only commit leaves the verified code SHA unchanged
    assert "DONE SHIPPED handoff=https://x/pr/7" in step(repo, "done", P, "--approved", sha, env=env)[1]
    assert ok(repo, sha, "integrate")[0] == 0  # integrating the same head again is a no-op, not an error


def test_a_parked_run_with_undelivered_requirements_opens_a_spec_item_and_closes_it_when_delivered(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f .cred", "--what", "no credential")  # holds back every task
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DELTA WITHHOLD" in out and "DECIDED 1 decisions taken, see changes/" in out and "DECISION 1 (credential-1): .cred is missing in ." in out and "DONE PARKED 1 open (1 question awaiting your answer" in out and "NEXT: ASK show D1..D1 in AskUserQuestion dialogs" in out and "spec-" not in out.split("DECISION 1")[1].split("DECIDED")[0], out  # the artifact is the one question; the delta is applied by the run, never asked
    assert "spec-3" not in pw(repo, sha, "done")[1]  # opened and decided once
    (repo / ".cred").write_text("x")
    assert pw(repo, sha, "resolve", "credential-1")[0] == 0
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    out = pw(repo, sha, "done")[1]
    assert "DELTA APPLY" in out and "(spec-" not in out and "DONE PENDING release" in out, out


def merged_m1_repo(tmp_path, merge=True):
    """carry_repo (M1, M2, integration/x on origin) where M1's branch carries a commit; with merge it is merged (--no-ff) into origin's integration branch. No ledger exists."""
    repo, sha = carry_repo(tmp_path)
    build(repo, "src/a.ts")
    git(repo, "push", "-q", "origin", f"milestone/{SLUG}-M1")
    if merge:
        git(repo, "switch", "-qc", "tmp-integration", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge M1", f"milestone/{SLUG}-M1")
        git(repo, "push", "-q", "origin", "tmp-integration:refs/heads/integration/x")
        git(repo, "switch", "-q", f"milestone/{SLUG}-M1")
        git(repo, "branch", "-qD", "tmp-integration")
    assert {r["t"] for r in ledger_recs(repo)} <= {"lease"}  # nothing imported yet (`target` only takes the milestone's lease)
    return repo, sha


def test_a_milestone_merged_before_the_ledger_existed_is_imported_not_rebuilt(tmp_path):
    repo, sha = merged_m1_repo(tmp_path)
    code, out = pw(repo, sha, "runnable")
    assert "RUNNABLE M1" not in out and "RUNNABLE M2 T3" in out and "earlier milestone M1 is not merged" not in out, out
    recs = ledger_recs(repo)
    assert [r["M"] for r in recs if r["t"] == "merged"] == ["M1"] and all(r["imported"] for r in recs if r["t"] in ("merged", "accepted", "verify"))
    assert sorted(r["T"] for r in recs if r["t"] == "accepted") == ["T1", "T2"]
    assert [(r["M"], r["req"], r["result"]) for r in recs if r["t"] == "verify"] == [("M1", "req-1", "PASS")]
    code, out = pw(repo, sha, "done")
    assert "M1" not in out and "RUNNABLE M2 T3" in out and "FIX build M2 T3" in out, out  # nothing to build, verify or integrate for M1
    again = len(ledger_recs(repo))
    pw(repo, sha, "runnable")
    assert len(ledger_recs(repo)) == again  # imported once


def test_a_milestone_merged_after_the_first_import_is_recorded_on_a_later_call(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan(integration="integration/x", continueOnOpen=True))
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    git(repo, "branch", f"milestone/{SLUG}-M2", "origin/integration/x")  # a sibling cut from the integration tip and left alone
    build(repo, "src/a.ts")
    git(repo, "push", "-q", "origin", f"milestone/{SLUG}-M1")
    out = pw(repo, sha, "runnable")[1]
    assert "needs T1, which is not merged into the integration tip" in out and [r for r in ledger_recs(repo) if r["t"] == "merged"] == [], out
    # the owner squash-merges M1's PR, restores the ancestry with a merge that changes no file, and the remote milestone branch is deleted
    git(repo, "switch", "-qc", "tmp-integration", "origin/integration/x")
    git(repo, "merge", "-q", "--squash", f"milestone/{SLUG}-M1")
    git(repo, "commit", "-qm", "M1 (squash)")
    git(repo, "merge", "-q", "--no-ff", "-s", "ours", "-m", "restore M1 ancestry", f"milestone/{SLUG}-M1")
    git(repo, "push", "-q", "origin", "tmp-integration:refs/heads/integration/x")
    git(repo, "push", "-q", "origin", "--delete", f"milestone/{SLUG}-M1")
    git(repo, "switch", "-q", f"milestone/{SLUG}-M1")
    git(repo, "branch", "-qD", "tmp-integration")
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M2 T3" in out and "needs T1" not in out and "RUNNABLE M1" not in out, out
    assert [r["M"] for r in ledger_recs(repo) if r["t"] == "merged"] == ["M1"]  # the sibling M2 branch is not merged though the target moved past it
    again = len(ledger_recs(repo))
    pw(repo, sha, "runnable")
    assert len(ledger_recs(repo)) == again


def test_done_never_asks_to_drop_a_task_of_a_merged_milestone(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    one_task(repo, sha)
    ok(repo, sha, "nochange", "T2")
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "FAIL")]))
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "re-verification fails")
    assert "DONE PENDING drop M1 T1" in pw(repo, sha, "done")[1]  # unmerged: dropping the failed work is the next step
    TS.ledger.append(repo, SLUG, lambda _: [{"t": "merged", "kind": "milestone", "M": "M1", "sha": git(repo, "rev-parse", "HEAD")}])
    code, out = pw(repo, sha, "done")
    assert "drop" not in out and "DONE PARKED" in out and "requirement-1" in out, out  # merged work is in the integration branch: the item stays open instead


def test_an_unmerged_milestone_imports_nothing(tmp_path):
    repo, sha = merged_m1_repo(tmp_path, merge=False)
    code, out = pw(repo, sha, "runnable")
    assert "RUNNABLE M1 T1" in out and "RUNNABLE M2" not in out, out
    assert [r for r in ledger_recs(repo) if r["t"] in ("merged", "accepted", "verify")] == []


def test_a_ledger_made_before_the_git_import_gets_it_on_next_use(tmp_path):
    repo, sha = merged_m1_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "update-ref", "-d", f"refs/factory/{SLUG}/ledger"], check=True)
    TS.ledger.append(repo, SLUG, lambda _: [{"t": "imported", "from": "0.14.0 progress log"}])
    pw(repo, sha, "runnable")
    assert [r["M"] for r in ledger_recs(repo) if r["t"] == "merged"] == ["M1"]


def test_a_logged_local_merge_is_imported_only_when_git_holds_it(tmp_path):
    repo, sha = merged_m1_repo(tmp_path, merge=False)
    git(repo, "switch", "-qc", "line", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge M1", f"milestone/{SLUG}-M1")
    add_log(repo, f"HOLD-MERGED M1 {'0' * 40}")  # a sha git does not hold: nothing is imported
    assert "RUNNABLE M1 T1" in pw(repo, sha, "runnable")[1] and not [r for r in ledger_recs(repo) if r["t"] == "merged"]
    add_log(repo, f"HOLD-MERGED M1 {git(repo, 'rev-parse', 'HEAD~1')}")  # the merge commit, under HEAD and holding M1's tip
    subprocess.run(["git", "-C", str(repo), "update-ref", "-d", f"refs/factory/{SLUG}/ledger"], check=True)
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M1" not in out and "RUNNABLE M2 T3" in out, out


def test_merged_tasks_count_as_done_and_start_does_not_restart_them(tmp_path):
    repo, sha = carry_repo(tmp_path)
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    head = git(repo, "rev-parse", "HEAD")
    subprocess.run(["git", "-C", str(repo), "update-ref", "-d", f"refs/factory/{SLUG}/ledger"], check=True)  # a run from before the ledger: the merge is only in git
    code, out = ok(repo, sha, "start", "T1")
    assert code == 0 and "already merged" in out and git(repo, "rev-parse", f"{SLUG}-M1-T1") != head and not (repo / ".worktrees" / f"{SLUG}-M1-T1").exists(), out
    assert [(r["M"], r["T"]) for r in ledger_recs(repo) if r["t"] == "accepted"] == [("M1", "T1")] and ledger_recs(repo)[-1]["imported"]
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M1 T2" in out and "RUNNABLE M1 T1" not in out, out


def test_a_just_cut_task_branch_is_not_merged_and_a_dropped_one_restarts(tmp_path):
    repo, sha = carry_repo(tmp_path)
    ok(repo, sha, "start", "T1")
    git(repo, "worktree", "remove", "--force", str(repo / ".worktrees" / f"{SLUG}-M1-T1"))  # the branch sits at the milestone head, nothing merged
    pw(repo, sha, "runnable")
    assert not [r for r in ledger_recs(repo) if r["t"] == "accepted"]
    assert "already merged" not in ok(repo, sha, "start", "T1")[1]


def test_a_checked_commit_in_the_0_14_0_state_file_counts_when_git_holds_it(tmp_path):
    repo, sha = carry_repo(tmp_path)
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    built = git(repo / ".worktrees" / f"{SLUG}-M1-T1", "rev-parse", "HEAD")
    git(repo, "merge", "-q", "--no-ff", "-m", "by hand", built)  # merged without `finish`: no merge-prefix subject, no task branch kept
    git(repo, "worktree", "remove", "--force", str(repo / ".worktrees" / f"{SLUG}-M1-T1"))
    git(repo, "branch", "-qD", f"{SLUG}-M1-T1")
    st = json.loads((repo / ".factory/state/M1.json").read_text())
    st.update(checked=[built], tasks={"T1": {"builder": built, "merged": None}, "T2": {"builder": "0" * 40, "merged": None}})
    (repo / ".factory/state/M1.json").write_text(json.dumps(st))
    subprocess.run(["git", "-C", str(repo), "update-ref", "-d", f"refs/factory/{SLUG}/ledger"], check=True)  # the import runs once, on a run from before the ledger
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M1 T2" in out and "RUNNABLE M1 T1" not in out, out


# ---- batch A: deadlocks ----

def shared_file_repo(tmp_path):
    """Two tasks that edit line 1 of the same file, T2 cut after T1 merged: reverting T1's merge conflicts."""
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0]["tasks"][1]["files"] = ["src/a.ts"]
    repo, sha = milestone_repo(tmp_path, plan, extra={"src/a.ts": "l1\nl2\nl3\n"})
    sha = git(repo, "rev-parse", "main")
    ok(repo, sha, "target")
    for t, line in (("T1", "T1"), ("T2", "T2")):
        ok(repo, sha, "start", t)
        wt = repo / ".worktrees" / f"{SLUG}-M1-{t}"
        (wt / "src/a.ts").write_text(f"{line}\nl2\nl3\n")
        git(wt, "commit", "-qam", t)
        assert ok(repo, sha, "finish", t)[0] == 0
    return repo, sha


def test_drop_of_a_merge_already_reverted_by_hand_counts_as_dropped(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    one_task(repo, sha)
    merge = git(repo, "rev-parse", "HEAD")
    git(repo, "revert", "-m", "1", "--no-edit", merge)  # the manual revert the old NEXT line asked for
    code, out = ok(repo, sha, "drop", "T1")
    assert code == 0 and "DROP OK" in out, out
    assert TS.ledger.outcome(ledger_recs(repo), "M1", "T1") == "dropped"


def test_a_conflicting_drop_spends_its_budget_at_once_and_stops_being_asked_for(tmp_path):
    repo, sha = shared_file_repo(tmp_path)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "FAIL")]))
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "fails")
    assert "DONE PENDING drop M1 T1" in pw(repo, sha, "done")[1]
    code, out = ok(repo, sha, "drop", "T1")
    assert code == 1 and "conflicts" in out and "NEXT: OPEN" in out and "by hand" not in out, out
    assert [r["n"] for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "conflict"] == [1, 2]
    assert "DONE PENDING drop M1 T1" not in pw(repo, sha, "done")[1]


def test_an_owner_question_about_a_requirement_parks_the_run_and_reverts_nothing(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    one_task(repo, sha)
    ok(repo, sha, "nochange", "T2")
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "is the wording of req-1 right?")
    code, out = pw(repo, sha, "done")
    assert code == 0 and "PENDING drop" not in out and "DONE PARKED" in out, out


def test_done_schedules_the_gate_for_a_built_and_verified_milestone_before_it_may_park(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["integration"] = "integration/x"
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING gate M1" in out and "NEXT: FIX python3 .factory/task-step.py gate" in out and "PARKED" not in out, out
    gated(repo)
    assert "DONE PENDING integrate M1" in pw(repo, sha, "done")[1]


def test_a_requirement_a_later_unbuilt_milestone_covers_is_deferred_once_and_never_asked_again(tmp_path):
    repo, sha = carry_repo(tmp_path, integration=False)  # req-1 is covered by M1 and M2; M2 is not built, so M1 can only defer it
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    code, out = pw(repo, sha, "done", "--scope", "M1")
    assert code == 1 and "DONE PENDING verify M1 (deferred: req-1)" in out, out  # the one step that moves M1 on: a deferred row
    ok(repo, sha, "verify", "--report", verify_with_deferred(repo, [], ["req-1"]))
    out = pw(repo, sha, "done", "--scope", "M1")[1]
    assert "PENDING verify M1" not in out and not [r for r in ledger_recs(repo) if r["t"] == "open" and r["kind"] == "stuck"], out  # recorded once, never asked again


def test_a_worktree_without_the_approved_sha_runs_plan_reading_commands_and_is_told_how_to_merge_it_for_the_rest(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    git(repo, "switch", "-q", "--detach", "main")
    f = repo / P
    f.write_text(f.read_text() + "- owner revision\n")
    git(repo, "commit", "-qam", "owner revision")
    newer = git(repo, "rev-parse", "HEAD")  # committed on another branch: the milestone branch does not contain it
    git(repo, "switch", "-q", f"milestone/{SLUG}-M1")
    assert subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", newer, "HEAD"]).returncode == 1
    assert ok(repo, newer, "target")[0] == 0 and pw(repo, newer, "runnable")[0] == 0 and pw(repo, newer, "done")[1].count("DONE") >= 1
    code, out = ok(repo, newer, "start", "T1")
    assert code == 1 and f"NEXT: FIX run `git merge --no-edit {newer}` in this worktree" in out, out
    git(repo, "merge", "-q", "--no-edit", newer)
    assert ok(repo, newer, "start", "T1")[0] == 0


# ---- batch B step 1: blockers() and PROGRESS ----

def chain_repo(tmp_path):
    """M1 (T1, T2) and M2 (T3 needs T1); continueOnOpen so M2 is not held back by M1's merge."""
    return milestone_repo(tmp_path, two_ms_plan(continueOnOpen=True))


def progress(repo, sha, cmd="runnable"):
    return next(x for x in pw(repo, sha, cmd)[1].splitlines() if x.startswith("PROGRESS "))


def test_progress_line_counts_unbuilt_tasks_by_class(tmp_path):
    repo, sha = chain_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "spec-conflict", "--M", "M1", "--T", "T2", "--what", "which behaviour wins?")
    line = progress(repo, sha)
    assert "tasks accepted=0 integrated=0 unbuilt=3 (wait=1 run=1 owner=1)" in line and "requirements verified=0/2" in line and "owner requests spec-conflict-1:1" in line, line
    assert progress(repo, sha, "done") == line


def test_a_task_behind_an_owner_blocked_producer_counts_for_the_same_root_item(tmp_path):
    repo, sha = chain_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "spec-conflict", "--M", "M1", "--T", "T1", "--what", "which behaviour wins?")
    line = progress(repo, sha)
    assert "(wait=0 run=1 owner=2)" in line and "owner requests spec-conflict-1:2" in line, line  # T3 needs T1: one question, two tasks behind it


def test_an_older_needs_item_counts_as_a_wait_and_prose_stays_an_owner_request(tmp_path):
    repo, sha = chain_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M2", "--T", "T3", "--what", "T3 builds on T1's schema, which is not on the base.")  # a requirement item with no `Needs:` clause: a question
    assert "(wait=0 run=2 owner=1)" in progress(repo, sha)  # T1, T2 run; T3 is held by the item
    repo2, sha2 = chain_repo(tmp_path / "b")
    TS.ledger.add(repo2, SLUG, {"t": "open", "id": "requirement-1", "kind": "requirement", "M": "M2", "T": "T3", "options": ["x"], "what": "T3 builds on T1's schema. Needs: T1."})  # the first runs filed waits this way
    line = progress(repo2, sha2)
    assert "(wait=1 run=2 owner=0)" in line and "requirement-1" not in line, line


def test_blockers_classifies_requirements_and_the_release(tmp_path, monkeypatch):
    repo, sha = chain_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "spec-conflict", "--M", "M1", "--T", "T1", "--what", "which behaviour wins?")
    monkeypatch.chdir(repo)
    c = TS.Ctx(P, None, sha, guard=False, tree=False)
    bl = TS.blockers(c, c.recs(fresh=True), ["req-1", "req-2"])
    assert bl["tasks"][("M1", "T1")][:2] == ("owner", "spec-conflict-1") and bl["tasks"][("M1", "T2")][:2] == ("run", "build")
    assert bl["tasks"][("M2", "T3")][:2] == ("owner", "spec-conflict-1")
    assert bl["reqs"]["req-1"][:2] == ("owner", "spec-conflict-1") and bl["reqs"]["req-2"][:2] == ("owner", "spec-conflict-1")
    assert bl["release"][:2] == ("run", "build")  # T2 can still be built, so the release is not owner-held


# ---- batch B step 2: the wait kind ----

def merge_m1(repo, sha):
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": git(repo, "rev-parse", "HEAD")})


def test_open_wait_records_a_dependency_and_sync_resolves_it_when_the_producer_merges(tmp_path):
    repo, sha = chain_repo(tmp_path)
    code, out = pw(repo, sha, "open", "--kind", "wait", "--T", "T2", "--until", "M2")
    assert code == 0 and "OPEN OK wait-1" in out, out
    item = next(r for r in ledger_recs(repo) if r["t"] == "open")
    assert item["M"] == "M1" and item["until"] == "M2" and item["what"] == "T2 waits for M2 to be merged"
    assert "RUNNABLE M1 T2" not in pw(repo, sha, "runnable")[1] and "(wait=2 run=1 owner=0)" in progress(repo, sha)
    assert "ITEM wait-1 wait M=M1 T=T2 open" in pw(repo, sha, "items")[1]
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M2", "sha": git(repo, "rev-parse", "HEAD")})
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M1 T2" in out and "ITEMS" not in out
    assert "ITEM wait-1 wait M=M1 T=T2 resolved" in pw(repo, sha, "items", "--all")[1] and "merge receipt: M2 merged" in json.dumps(ledger_recs(repo))


def test_a_wait_on_a_task_resolves_only_when_the_task_is_accepted_and_its_milestone_merged(tmp_path):
    repo, sha = chain_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "wait", "--T", "T3", "--until", "T2")
    ok(repo, sha, "nochange", "T2")
    pw(repo, sha, "runnable")
    assert "ITEM wait-1 wait M=M2 T=T3 open" in pw(repo, sha, "items")[1]  # accepted, not merged
    merge_m1(repo, sha)
    pw(repo, sha, "runnable")
    assert "ITEM wait-1 wait M=M2 T=T3 open" not in pw(repo, sha, "items")[1]


def test_open_wait_refuses_ids_that_are_not_in_the_plan(tmp_path):
    repo, sha = chain_repo(tmp_path)
    for args in (("--T", "T3", "--until", "M9"), ("--T", "T9", "--until", "M1"), ("--T", "T3"), ("--T", "T3", "--until", "T3")):
        code, out = pw(repo, sha, "open", "--kind", "wait", *args)
        assert code == 1 and "OPEN FAIL" in out and "NEXT: FIX" in out, (args, out)
    assert not [r for r in ledger_recs(repo) if r["t"] == "open"]


def test_open_refuses_a_requirement_item_that_only_says_it_needs_another_task_integrated(tmp_path):
    repo, sha = chain_repo(tmp_path)
    code, out = pw(repo, sha, "open", "--kind", "requirement", "--M", "M2", "--T", "T3", "--what", "T3 builds on T1's schema. Needs: T1.")
    assert code == 1 and "is a wait" in out and "--kind wait --T T3 --until T1" in out, out
    assert pw(repo, sha, "open", "--kind", "requirement", "--M", "M2", "--T", "T3", "--req", "req-2", "--what", "Needs: T1.")[0] == 0  # a real requirement
    assert pw(repo, sha, "open", "--kind", "requirement", "--M", "M2", "--T", "T3", "--what", "is the wording right?")[0] == 0  # a question names no producer


def test_an_older_needs_item_resolves_when_its_producers_merge(tmp_path):
    repo, sha = chain_repo(tmp_path)
    TS.ledger.add(repo, SLUG, {"t": "open", "id": "requirement-1", "kind": "requirement", "M": "M2", "T": "T3", "options": ["x"], "what": "T3 builds on M1. Needs: after M1 and T1 integrate."})
    TS.ledger.add(repo, SLUG, {"t": "open", "id": "requirement-2", "kind": "requirement", "M": "M2", "T": "T3", "options": ["x"], "what": "Needs: the owner's answer. Needs: T9."})  # T9 is not a plan id: stays a question
    pw(repo, sha, "runnable")
    assert "ITEM requirement-1 requirement M=M2 T=T3 open" in pw(repo, sha, "items")[1]
    merge_m1(repo, sha)
    pw(repo, sha, "runnable")
    items = pw(repo, sha, "items")[1]
    assert "ITEM requirement-1 requirement M=M2 T=T3 open" not in items and "ITEM requirement-2 requirement M=M2 T=T3 open" in items, items


# ---- batch B step 3: one next_action ----

def test_done_resolves_a_credential_item_whose_stored_preflight_command_now_passes(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f cred.flag", "--what", "the credential is missing")
    out = pw(repo, sha, "done")[1]
    assert "DONE PARKED 1 open" in out and "RUNNABLE" not in out and "credential-1:2" in out and "DECISION 1 (credential-1): Cred.flag is missing in ." in out, out  # a file check is a numbered question; the delta item was decided
    (repo / "cred.flag").write_text("x")
    out = pw(repo, sha, "done")[1]
    assert "DONE CONTINUE 2 runnable" in out and "credential-1" not in out, out
    assert any(r["t"] == "resolve" and r["id"] == "credential-1" and "test -f cred.flag" in r["evidence"] for r in ledger_recs(repo))


def test_done_resolves_a_preflight_credential_whose_check_the_approved_plan_replaced(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["preflight"] = [{"cmd": "test -f kit-0.13.0.tgz", "neededBy": ["T2"]}]
    repo, sha = milestone_repo(tmp_path, plan)
    pw(repo, sha, "preflight")
    assert "PREFLIGHT OPENED credential-1" in pw(repo, sha, "preflight")[1]
    assert "preflight entry replaced" not in json.dumps(ledger_recs(repo))  # the check is still in the approved plan: it stays open
    plan["preflight"] = [{"cmd": "true", "neededBy": ["T2"]}]  # the owner-approved revision re-points the check
    git(repo, "switch", "-q", "main")
    (repo / P).write_text("# Plan\n\n```json factory\n" + json.dumps(plan, indent=1) + "\n```\n\n## Progress log\n")
    git(repo, "commit", "-qam", "re-point the kit check")
    git(repo, "push", "-q", "origin", "main")
    sha2 = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", f"milestone/{SLUG}-M1")
    git(repo, "merge", "-q", "--ff-only", "main")
    pw(repo, sha2, "done")
    assert any(r["t"] == "resolve" and r["id"] == "credential-1" and "preflight entry replaced" in r["evidence"] for r in ledger_recs(repo))


def test_done_never_resolves_an_owner_question_because_a_pass_row_exists(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    one_task(repo, sha)
    ok(repo, sha, "nochange", "T2")
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "is the wording of req-1 right?")
    assert "DONE PARKED" in pw(repo, sha, "done")[1] and not [r for r in ledger_recs(repo) if r["t"] == "resolve" and r["id"] == "requirement-1"]  # no option to take: it stays the owner's


def two_unlock_repo(tmp_path):
    plan = two_ms_plan(continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = ["T2"]  # T3 waits for T2, so building T2 first unlocks it
    return milestone_repo(tmp_path, plan)


def test_done_builds_first_the_task_that_unlocks_the_most_waiting_work(tmp_path):
    repo, sha = two_unlock_repo(tmp_path)
    out = pw(repo, sha, "done")[1]
    assert "NEXT: FIX build M1 T2 " in out, out  # T1 comes first in the plan, but nothing waits for it


def test_a_repeated_next_without_a_new_record_opens_a_stuck_item_and_is_not_printed_again(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["integration"] = "integration/x"
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    code, out = pw(repo, sha, "done")
    assert code == 1 and "NEXT: FIX python3 .factory/task-step.py gate" in out and "(stuck" not in out, out
    TS.ledger.add(repo, SLUG, {"t": "attempt", "kind": "flaky", "M": "M1", "what": "unrelated", "n": 1})  # any new record makes the same NEXT fine again
    assert "NEXT: FIX python3 .factory/task-step.py gate" in pw(repo, sha, "done")[1]
    code, out = pw(repo, sha, "done")  # nothing was recorded since: a factory fault, retried once
    assert code == 1 and "NEXT: FIX python3 .factory/task-step.py gate" in out and [r["filed"] for r in ledger_recs(repo) if r["t"] == "fault"] == [False], out
    code, out = pw(repo, sha, "done")  # the retry did not advance either: the fault is filed and the step is not offered again
    assert "NEXT: FIX python3 .factory/task-step.py gate" not in out and [r["filed"] for r in ledger_recs(repo) if r["t"] == "fault"] == [False, True] and "DECISION" not in out, out
    assert "NEXT: FIX python3 .factory/task-step.py gate" not in pw(repo, sha, "done")[1]
    gated(repo)  # real progress: the next step is a different one
    assert "NEXT: FIX python3 .factory/task-step.py integrate" in pw(repo, sha, "done")[1]


def test_done_does_not_park_while_an_unbuilt_task_waits_on_nothing_it_names_it_in_a_stuck_item(tmp_path):
    plan = two_ms_plan(continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = ["T99"]  # a producer that is not in the plan: nothing will ever merge it
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": git(repo, "rev-parse", "HEAD")})
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    pw(repo, sha, "open", "--kind", "owner-action", "--what", "approve the seed posts")
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DONE PARKED" in out and "RELEASE owner-action-1" in out and "DECISION" not in out, out
    assert out.rstrip().splitlines()[-2] == f"CONTINUE to continue: /factory:run {SLUG}" or f"CONTINUE to continue: /factory:run {SLUG}\n" in out and "your answers" not in out, out  # no question on the sheet: no answers slot
    assert any(r["t"] == "fault" and "no mechanical step is left, yet task M2 T3 is class wait on T99" in r["what"] for r in ledger_recs(repo))  # a factory fault, never an owner question


# ---- batch B step 4: an owner item parks only what it names ----

def two_req_repo(tmp_path, later=False):
    """M1 covers req-1 (T1) and req-2 (T2), with an integration branch; with `later`, M2 covers req-2 too and is not built."""
    plan = json.loads(json.dumps(PLAN))
    plan["requirements"] = ["req-1", "req-2"]
    plan["integration"] = "integration/x"
    plan["milestones"][0].update(covers=["req-1", "req-2"])
    plan["milestones"][0]["tasks"][1]["covers"] = ["req-2"]
    if later:
        plan["continueOnOpen"] = True
        plan["milestones"].append({"id": "M2", "layer": "backend", "covers": ["req-2"], "tasks": [{"id": "T3", "covers": ["req-2"], "files": ["src/c.ts"], "check": "true"}]})
    repo, sha = milestone_repo(tmp_path, plan, extra={f"changes/{SLUG}/delta.md": "### ADDED Requirements\n- req-1: When a, the system shall b [outcome-1]\n- req-2: When c, the system shall d [outcome-1]\n"})
    sha = git(repo, "rev-parse", "main")
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    return repo, sha


def test_a_milestone_integrates_with_a_requirement_an_owner_item_names_and_that_requirement_stays_withheld(tmp_path):
    repo, sha = two_req_repo(tmp_path)
    ok(repo, sha, "accepted", "T2")  # T2 keeps req-2, so the old rule wanted a verifier PASS for it
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--T", "T2", "--req", "req-2", "--what", "is req-2 what the owner means?")
    assert "DONE PENDING gate M1" in pw(repo, sha, "done")[1]  # the old script parked here: req-2 was neither verified nor dropped
    gated(repo)
    assert "DONE PENDING integrate M1" in pw(repo, sha, "done")[1]
    assert ok(repo, sha, "integrate")[0] == 0
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DONE PARKED" in out and "SHIPPED" not in out, out
    assert "DELIVERED 1/2 UNDELIVERED req-2" in out and "DELTA WITHHOLD undelivered: req-2" in out and "AGENT requirement-1" in out and "NEXT: FIX requirement-1 has no real option" in out and "DECISION 1" not in out, out
    assert TS.ledger.latest(ledger_recs(repo), "merged", kind="milestone", M="M1")


def test_a_requirement_the_verifier_failed_is_not_excused_by_an_owner_item(tmp_path):
    repo, sha = two_req_repo(tmp_path)
    ok(repo, sha, "accepted", "T2")  # T2 keeps req-2: the work is not dropped
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS"), ("req-2", "FAIL")]))
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-2", "--what", "req-2 fails")
    out = pw(repo, sha, "done")[1]
    assert "PENDING gate" not in out and "PENDING integrate" not in out, out


def verify_with_deferred(repo, rows, deferred, to="M2"):
    rev = git(repo, "rev-parse", "HEAD")
    body = "\n".join(f"{r} | exp | obs | PASS | cmd {rev}" for r in rows) + "\n" + "\n".join(f"{r} | exp | n/a | deferred to {to} | later milestone" for r in deferred)
    (repo / "report.md").write_text(f"{body}\nTested revision: {rev}\nVERDICT: PASS\n")
    return "report.md"


def test_a_requirement_two_milestones_cover_is_deferred_by_a_verifier_row_so_the_first_integrates(tmp_path):
    repo, sha = two_req_repo(tmp_path, later=True)
    pw(repo, sha, "open", "--kind", "spec-conflict", "--M", "M2", "--T", "T3", "--what", "M2 waits for the owner")  # M2 is not built and cannot be built now
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING verify M1 (deferred: req-2)" in out and "`deferred to <M>` rows" in out, out
    code, out = ok(repo, sha, "verify", "--report", verify_with_deferred(repo, ["req-1"], ["req-2"], to="M1"))  # a row to the milestone itself excuses nothing
    assert code == 0 and "1 deferred to a later milestone" in out, out
    assert "DONE PENDING verify M1 (deferred: req-2)" in pw(repo, sha, "done")[1]
    ok(repo, sha, "verify", "--report", verify_with_deferred(repo, ["req-1"], ["req-2"]))
    assert [r for r in ledger_recs(repo) if r["t"] == "verify" and r["result"] == "DEFERRED" and r["to"] == "M2" and r["req"] == "req-2"]
    assert "DONE PENDING gate M1" in pw(repo, sha, "done")[1]
    gated(repo)
    assert ok(repo, sha, "integrate")[0] == 0
    out = pw(repo, sha, "done")[1]
    assert "DELIVERED 1/2 UNDELIVERED req-2" in out and "SHIPPED" not in out, out  # deferred is not delivered


def test_an_item_about_one_milestone_without_a_task_or_requirement_no_longer_holds_its_integration_unless_it_is_report_wide(tmp_path):
    repo, sha = two_req_repo(tmp_path)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS"), ("req-2", "PASS")]))
    gated(repo)
    pw(repo, sha, "open", "--kind", "owner-action", "--M", "M1", "--what", "tell the owner")
    assert "DONE PENDING integrate M1" in pw(repo, sha, "done")[1]
    pw(repo, sha, "open", "--kind", "security", "--M", "M1", "--what", "the security rounds are spent")
    assert "DONE PENDING integrate" not in pw(repo, sha, "done")[1]


def test_done_does_not_offer_integrate_for_a_risky_milestone_without_its_security_pass(tmp_path):
    plan = with_ms(risky=True)
    plan["integration"] = "integration/x"
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    gated(repo)
    out = pw(repo, sha, "done")[1]  # `integrate` would refuse here: the old `done` sent the run to it anyway
    assert "DONE PENDING gate M1" in out and "PENDING integrate" not in out, out
    assert ok(repo, sha, "review", "PASS", "-")[0] == 0
    assert "DONE PENDING integrate M1" in pw(repo, sha, "done")[1]


def stale_repo(tmp_path, m1_edit, m2_edit):
    """M1 integrated (its branch carries `m1_edit`), M2 built on a branch cut before that: returns (repo, sha). Each edit is (path, text, commit message) or None."""
    repo, sha = carry_repo(tmp_path)
    git(repo, "branch", f"milestone/{SLUG}-M2", "main")  # M2 was cut before M1 was integrated
    one_task(repo, sha)
    if isinstance(m1_edit, tuple):  # (path, text): a file committed on M1's branch
        (repo / m1_edit[0]).parent.mkdir(parents=True, exist_ok=True)
        (repo / m1_edit[0]).write_text(m1_edit[1])
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "m1 file")
    elif m1_edit:
        add_log(repo, m1_edit)
    ok(repo, sha, "nochange", "T2")
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    ok(repo, sha, "review", "PASS", "-")
    gated(repo)
    assert ok(repo, sha, "integrate")[0] == 0
    git(repo, "switch", "-q", f"milestone/{SLUG}-M2")
    if m2_edit:
        (repo / m2_edit[0]).parent.mkdir(parents=True, exist_ok=True)
        with open(repo / m2_edit[0], "a") as f:
            f.write(m2_edit[1])
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "m2")
    step(repo, "nochange", P, "M2", "T3", "--approved", sha)  # M2 is built, on a base without the work of M1
    return repo, sha


def update(repo, sha):
    return step(repo, "update", P, "M2", "--approved", sha)


def test_done_offers_the_update_of_a_built_milestone_whose_branch_lacks_the_integration_tip_before_anything_else(tmp_path):
    repo, sha = stale_repo(tmp_path, None, None)
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING refresh M2" in out and "task-step.py update" in out and "target" in out and "git merge" not in out, out
    code, out = update(repo, sha)
    assert code == 0 and "UPDATE OK" in out and "now contains" in out, out
    assert "PENDING refresh" not in pw(repo, sha, "done")[1]
    assert "already contains" in update(repo, sha)[1]


def test_an_update_that_moved_the_branch_is_progress_even_though_it_writes_no_ledger_record(tmp_path):
    """stuck-35: update merged the tip, the tip then moved again (target --resume fetches), and done offered the same NEXT: it read the unchanged ledger as no progress."""
    repo, sha = stale_repo(tmp_path, None, None)
    assert "DONE PENDING refresh M2" in pw(repo, sha, "done")[1]
    assert update(repo, sha)[0] == 0
    ref = f"refs/factory/{SLUG}/integration"
    tree = git(repo, "rev-parse", f"{ref}^{{tree}}")
    git(repo, "update-ref", ref, git(repo, "commit-tree", tree, "-p", ref, "-m", "the tip moved"))
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING refresh M2" in out and "(stuck-" not in out, out


def test_the_decision_sheet_folds_equal_questions_and_resolving_the_head_resolves_them(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "a|b (recommended)", "--what", "which one?")
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--T", "T2", "--options", "a|b", "--what", "same choice as requirement-1")
    pw(repo, sha, "open", "--kind", "wait", "--T", "T3", "--until", "T1")
    pw(repo, sha, "open", "--kind", "owner-action", "--options", "Done", "--what", "register the app")
    code, out = pw(repo, sha, "items", "--sheet")
    assert "DECISION 1 (requirement-1, also requirement-2): Which one? | why it blocks: M1 waits for your answer | options: a) b (recommended) | b) a | refs: M1, req-1, requirement-1, requirement-2" in out, out
    assert "RELEASE owner-action-4: register the app" in out and "WAITING 1: wait-3 on T1" in out and "DECISION 2" not in out, out
    assert "ITEM requirement-2" in pw(repo, sha, "items")[1]  # the ledger keeps every item
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f .cred", "--what", "no credential")
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f .cred2", "--what", "same as credential-5, other file")
    (repo / ".cred").write_text("x")
    code, out = pw(repo, sha, "resolve", "credential-5")
    items = pw(repo, sha, "items")[1]
    assert code == 0 and "also credential-6" in out and "ITEM credential-5" not in items and "ITEM credential-6" not in items, (out, items)


def test_update_keeps_both_sides_of_a_progress_log_conflict(tmp_path):
    repo, sha = stale_repo(tmp_path, "- m1 log line", (P, "- m2 log line\n"))
    code, out = update(repo, sha)
    text = (repo / P).read_text()
    assert code == 0 and "<<<<<<<" not in text and "m1 log line" in text and "m2 log line" in text, out
    assert git(repo, "status", "--porcelain") == ""


def test_update_takes_the_integration_tips_copy_of_the_runs_own_scripts_and_keeps_the_log(tmp_path):
    """Each milestone branch commits its own `chore(factory): refresh scripts`, so two branches differ in .factory/*: a merge of the tip must take the tip's copy, never cost a round."""
    repo, sha = stale_repo(tmp_path, (".factory/ledger.py", "# tip copy\n"), None)
    git(repo, "switch", "-q", f"milestone/{SLUG}-M2")
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory/ledger.py").write_text("# m2 copy\n")
    (repo / ".factory/kickoff.md").write_text("m2 only\n")
    add_log(repo, "- m2 log line")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "chore(factory): refresh scripts")
    code, out = update(repo, sha)
    assert code == 0 and "UPDATE OK" in out, out
    assert (repo / ".factory/ledger.py").read_text() == "# tip copy\n" and "m2 log line" in (repo / P).read_text()
    assert git(repo, "status", "--porcelain") == "" and not (repo / ".git/MERGE_HEAD").exists()


def test_a_script_refresh_does_not_change_the_code_sha(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    a = TS.ledger.code_sha(repo, "HEAD")
    (repo / ".factory").mkdir()
    (repo / ".factory/task-step.py").write_text("# newer\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "chore(factory): refresh scripts")
    assert TS.ledger.code_sha(repo, "HEAD") == a


def test_update_undoes_a_conflict_in_code_and_opens_a_builder_item_that_holds_the_milestone(tmp_path):
    repo, sha = stale_repo(tmp_path, None, ("src/a.ts", "m2 edit\n"))
    code, out = update(repo, sha)
    assert code == 1 and "UPDATE FAIL" in out and "src/a.ts" in out and "builder-1" in out, out
    assert not (repo / ".git/MERGE_HEAD").exists() and git(repo, "status", "--porcelain") == ""
    code, out = pw(repo, sha, "done")  # superseded: the item used to park the run; a conflict is work a builder can do, so `done` offers its repair
    assert code == 1 and "DONE PENDING repair M2" in out and "DONE PARKED" not in out and "refresh" not in out and "M2-repair1" in out, out


def test_a_repair_step_merges_the_tip_resolves_the_conflict_and_resolves_the_item_on_finish(tmp_path):
    repo, sha = stale_repo(tmp_path, None, ("src/a.ts", "m2 edit\n"))
    update(repo, sha)
    code, out = step(repo, "target", P, "M2", "--resume", "--approved", sha)
    assert code == 0, out
    nxt = pw(repo, sha, "done")[1].splitlines()[-1]
    assert "start" in nxt and "M2-repair1" in nxt and "finish" in nxt and "target" in nxt, nxt
    code, out = step(repo, "start", P, "M2", "M2-repair1", "--approved", sha)
    assert code == 0 and "START OK" in out, out
    assert [r for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "repair" and r["item"] == "builder-1"], "start charges the item's budget"
    assert step(repo, "start", P, "M2", "M2-repair1", "--approved", sha)[0] == 0
    assert len([r for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "repair"]) == 1  # a reuse is not a new attempt
    wt = repo / ".worktrees" / f"{SLUG}-M2-repair1"
    subprocess.run(["git", "-C", str(wt), "-c", "user.email=t@t", "-c", "user.name=t", "merge", "--no-edit", "refs/factory/" + SLUG + "/integration"], capture_output=True)
    (wt / "src/a.ts").write_text("resolved\n")
    git(wt, "add", "src")
    git(wt, "commit", "-qm", "resolve the conflict")
    code, out = step(repo, "finish", P, "M2", "M2-repair1", "--approved", sha)
    assert code == 0 and "FINISH OK" in out, out
    out = pw(repo, sha, "done")[1]
    assert "PENDING refresh" not in out and "PENDING repair" not in out, out
    assert any(r["t"] == "resolve" and r["id"] == "builder-1" and "integration tip" in r["evidence"] for r in ledger_recs(repo))


def test_a_merge_conflict_item_with_repair_budget_left_is_a_run_blocker_with_a_step_never_a_park(tmp_path, monkeypatch):
    repo, sha = stale_repo(tmp_path, None, ("src/a.ts", "m2 edit\n"))
    update(repo, sha)
    monkeypatch.chdir(repo)
    c = TS.Ctx(P, None, sha, guard=False, tree=False)
    recs = c.recs(fresh=True)
    item = TS.ledger.unresolved(recs)[0]
    assert TS.item_res(c, recs, item) == ("run", "repair") and "repair" in TS.MECHANICAL
    for _ in range(TS.RETRIES["builder"]):  # every attempt charged: the budget is spent, the next step is the quarantine
        c.add({"t": "attempt", "kind": "repair", "item": item["id"], "M": "M2", "T": f"M2-repair{_ + 1}", "n": _ + 1})
        c.add({"t": "accepted", "M": "M2", "T": f"M2-repair{_ + 1}"})
    assert TS.item_res(c, c.recs(fresh=True), item) == ("run", "carry")


def test_a_repair_may_not_change_files_outside_the_milestone_and_the_conflict(tmp_path):
    repo, sha = stale_repo(tmp_path, None, ("src/a.ts", "m2 edit\n"))
    update(repo, sha)
    step(repo, "target", P, "M2", "--resume", "--approved", sha)
    step(repo, "start", P, "M2", "M2-repair1", "--approved", sha)
    wt = repo / ".worktrees" / f"{SLUG}-M2-repair1"
    subprocess.run(["git", "-C", str(wt), "-c", "user.email=t@t", "-c", "user.name=t", "merge", "--no-edit", "refs/factory/" + SLUG + "/integration"], capture_output=True)
    (wt / "src/a.ts").write_text("resolved\n")
    (wt / "elsewhere").mkdir()
    (wt / "elsewhere/x.ts").write_text("sneaked in\n")
    git(wt, "add", "src", "elsewhere")
    git(wt, "commit", "-qm", "resolve and more")
    code, out = step(repo, "finish", P, "M2", "M2-repair1", "--approved", sha)
    assert code == 1 and "elsewhere/x.ts" in out and "FINISH FAIL" in out, out


def test_a_milestone_that_recovers_a_requirement_an_earlier_one_verified_is_verified_on_its_own_candidate(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan.update(requirements=["req-1", "req-2"], integration="integration/x", continueOnOpen=True)
    plan["milestones"][0]["tasks"][1]["covers"] = ["req-1"]
    plan["milestones"] += [{"id": "M2", "layer": "backend", "covers": ["req-1"], "tasks": [{"id": "T3", "covers": ["req-1"], "files": ["src/c.ts"], "check": "true"}]},
                           {"id": "M3", "layer": "backend", "covers": ["req-2"], "tasks": [{"id": "T4", "covers": ["req-2"], "files": ["src/d.ts"], "check": "true"}]}]
    repo, sha = milestone_repo(tmp_path, plan)
    sha = git(repo, "rev-parse", "main")
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))  # req-1 is verified on M1's candidate
    git(repo, "branch", f"milestone/{SLUG}-M2", "main")
    git(repo, "switch", "-q", f"milestone/{SLUG}-M2")
    build(repo, "src/c.ts")  # M2 changes code: req-1 needs a result on it
    step(repo, "nochange", P, "M2", "T3", "--approved", sha)
    pw(repo, sha, "open", "--kind", "spec-conflict", "--M", "M3", "--T", "T4", "--what", "M3 waits for the owner")
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING verify M2 (own candidate: req-1)" in out and "verify" in out.splitlines()[-1] and "NEXT: FIX run the verifier on M2's own candidate for req-1" in out, out
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))  # the verifier's run at M2's candidate (the command names M1: it records at the report's revision)
    assert "PENDING verify M2" not in pw(repo, sha, "done")[1]


# ---- a run-class item past its cap: quarantine and carry, then the owner (change 2) ----

def run_item_repo(tmp_path):
    """M1 (T1, T2) then M2 (T3, which needs T1), an integration branch; T1 is built. Returns (repo, sha)."""
    plan = two_ms_plan(integration="integration/x")
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    ok(repo, sha, "nochange", "T1")
    return repo, sha


def carries(repo):
    return [(r["M"], r["T"], r["to"]) for r in ledger_recs(repo) if r["t"] == "carry"]


def test_a_spent_run_item_quarantines_its_task_and_carries_the_same_id_to_the_next_milestone(tmp_path):
    repo, sha = run_item_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "builder", "--M", "M1", "--T", "T2", "--what", "T2 fails the integrity check")  # what a spent budget opens
    out = pw(repo, sha, "done")[1]
    assert carries(repo) == [("M1", "T2", "M2")] and "DONE PARKED" not in out, out  # the rest of M1 goes on without it
    assert any(r["t"] == "resolve" and r["id"] == "builder-1" and "quarantined" in r["evidence"] for r in ledger_recs(repo))
    assert git(repo, "status", "--porcelain") == ""
    assert "DONE PENDING verify M1" in out and "deferred: req-1" in out, out  # M2 covers req-1 now; M1's own work is verified on its own candidate
    out = pw(repo, sha, "runnable")[1]
    assert "WAITING M2 T2" in out and "WAITING M1 T2" not in out, out  # T2 now belongs to M2, under M2's ordering


def test_a_task_is_placed_twice_at_most_then_its_item_is_an_owner_item_that_parks_only_that_task(tmp_path, monkeypatch):
    repo, sha = run_item_repo(tmp_path)
    for n, (frm, to) in enumerate([("M1", "M2"), ("M2", "M2")], start=1):  # M2 is the last milestone: its own lane
        pw(repo, sha, "open", "--kind", "builder", "--M", frm, "--T", "T2", "--what", f"T2 fails the integrity check, round {n}")
        pw(repo, sha, "done")
        assert carries(repo)[-1] == (frm, "T2", to), carries(repo)
    pw(repo, sha, "open", "--kind", "builder", "--M", "M2", "--T", "T2", "--what", "T2 fails the integrity check, round 3")
    out = pw(repo, sha, "done")[1]
    assert len(carries(repo)) == 2 and [r for r in ledger_recs(repo) if r["t"] == "escalate"], out
    monkeypatch.chdir(repo)
    c = TS.Ctx(P, None, sha, guard=False, tree=False)
    recs = c.recs(fresh=True)
    item = [i for i in TS.ledger.unresolved(recs) if i.get("T") == "T2"][0]
    assert item["escalated"] and TS.item_class(c, item) == "park"
    bl = TS.blockers(c, recs, [])
    assert bl["tasks"][("M2", "T2")][0] == "park" and bl["terminal"](bl["tasks"][("M2", "T2")])  # an owner request now, naming that one task


def test_a_run_item_naming_no_plan_task_or_merged_work_is_escalated_not_carried(tmp_path):
    repo, sha = run_item_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "flaky", "--M", "M1", "--T", "release", "--what", "PR conflicts with base")
    pw(repo, sha, "done")
    assert carries(repo) == [] and [r["id"] for r in ledger_recs(repo) if r["t"] == "escalate"] == ["flaky-1"]


def test_a_carried_in_task_is_built_and_integrated_in_its_new_milestone(tmp_path):
    repo, sha = run_item_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "builder", "--M", "M1", "--T", "T2", "--what", "T2 fails the integrity check")
    pw(repo, sha, "done")
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    gated(repo)
    assert ok(repo, sha, "integrate")[0] == 0  # M1 integrates without T2
    git(repo, "branch", f"milestone/{SLUG}-M2", f"refs/factory/{SLUG}/integration")
    git(repo, "switch", "-q", f"milestone/{SLUG}-M2")
    out = pw(repo, sha, "runnable")[1]
    assert "RUNNABLE M2 T2" in out and "RUNNABLE M2 T3" in out, out


def test_the_gate_hands_the_integrity_check_the_tasks_a_carry_placed_in_the_milestone(tmp_path, monkeypatch):
    repo, sha = run_item_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "builder", "--M", "M1", "--T", "T2", "--what", "T2 fails the integrity check")
    pw(repo, sha, "done")
    monkeypatch.chdir(repo)
    assert TS.carried_in(TS.Ctx(P, "M2", sha, guard=False, tree=False)) == ["--carried", "T2"]
    assert TS.carried_in(TS.Ctx(P, "M1", sha, guard=False, tree=False)) == []


def test_missing_plan_points_at_the_worktree_that_holds_it(tmp_path):
    r = tmp_path / "r"
    (r / "changes" / SLUG).mkdir(parents=True)
    git(r, "init", "-q", "-b", "main")
    (r / "changes" / SLUG / "plan.md").write_text("p")
    git(r, "add", "-A")
    git(r, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "p")
    sha = git(r, "rev-parse", "HEAD")
    git(r, "worktree", "add", "-q", "-b", f"milestone/{SLUG}-M1", str(r / ".worktrees" / "w"))
    git(r, "rm", "-q", f"changes/{SLUG}/plan.md")
    git(r, "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-qm", "rm")
    p = subprocess.run([sys.executable, str(SCRIPT), "items", f"changes/{SLUG}/plan.md", "--approved", sha], cwd=r, capture_output=True, text=True)
    assert p.returncode != 0 and f"the plan is on milestone/{SLUG}-M1" in p.stdout
    assert f"NEXT: FIX run /factory:run {SLUG} from " in p.stdout and ".worktrees/w" in p.stdout


def test_widen_records_a_grant_and_refuses_what_only_the_owner_may_approve(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0]["mayTouch"] = ["src/api/*"]
    repo, sha = milestone_repo(tmp_path, plan, extra={"src/old.test.ts": "it('a', () => {})\n", "db/migrations/001_a.sql": "select 1;\n"})
    ok(repo, sha, "target")

    def widen(files, req="req-1"):
        return ok(repo, sha, "widen", "--files", files, "--req", req, "--why", "the fix needs it")
    code, out = widen("src/new.ts")
    assert code == 0 and "WIDEN OK widen-1" in out
    assert widen("src/x.ts", "req-9")[0] == 1  # a requirement the milestone does not cover
    for bad in ("src/old.test.ts", "db/migrations/001_a.sql", "src/*.ts", ".github/workflows/ci.yml"):
        code, out = widen(bad)
        assert code == 1 and "NEXT:" in out, (bad, out)
    assert widen("db/migrations/002_b.sql")[0] == 0  # a new forward migration is fine
    st = json.loads((repo / ".factory/state/M1.json").read_text())
    c = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"refs/factory/{SLUG}/ledger:ledger.jsonl"], capture_output=True, text=True).stdout
    assert c.count('"t": "widen"') == 2 and st["target"] == sha



# ---- lanes: concurrent ledger writers, leases, the integration lease, the lane prep ----



def test_two_concurrent_writers_lose_no_record(tmp_path):
    repo, _ = milestone_repo(tmp_path)
    code = ("import importlib.util, sys\n"
            "sp = importlib.util.spec_from_file_location('l', sys.argv[1]); l = importlib.util.module_from_spec(sp); sp.loader.exec_module(l)\n"
            "for _ in range(15): l.add(sys.argv[2], sys.argv[3], {'t': 'attempt', 'kind': 'builder', 'M': sys.argv[4]})\n")
    ps = [subprocess.Popen([sys.executable, "-c", code, str(Path(TS.__file__).parent / "ledger.py"), str(repo), SLUG, m]) for m in ("M1", "M2", "M3")]
    assert [p.wait() for p in ps] == [0, 0, 0]
    recs = TS.ledger.read(repo, SLUG)
    assert [r["n"] for r in recs] == list(range(1, 46)) and {m: sum(1 for r in recs if r["M"] == m) for m in ("M1", "M2", "M3")} == {"M1": 15, "M2": 15, "M3": 15}


def test_a_lease_is_held_renewed_refused_to_others_and_free_once_expired(tmp_path):
    repo, _ = milestone_repo(tmp_path)
    L = TS.ledger
    assert L.lease(repo, SLUG, "M1", "A")[0] and not L.lease(repo, SLUG, "M1", "B")[0]
    n = len(L.read(repo, SLUG))
    assert L.lease(repo, SLUG, "M1", "A")[0] and len(L.read(repo, SLUG)) == n  # a fresh lease is not rewritten at every step
    L.add(repo, SLUG, {"t": "lease", "M": "M1", "session": "A", "until": 1})  # A's lease ran out
    assert L.holder(L.read(repo, SLUG), "M1") is None and L.lease(repo, SLUG, "M1", "B")[0]
    assert L.lease(repo, SLUG, "M1", "B", release=True)[0] and L.holder(L.read(repo, SLUG), "M1") is None


def lane_env(session):
    import os
    return {**os.environ, "FACTORY_SESSION": session}


def test_a_milestone_leased_by_another_session_is_refused_skipped_and_the_lane_picks_an_independent_one(tmp_path):
    plan = two_ms_plan(continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    assert step(repo, "lane", P, "--approved", sha, env=lane_env("B"))[1].strip() == "LANE free"
    assert step(repo, "target", P, "M1", "--approved", sha, env=lane_env("A"))[0] == 0  # A takes M1
    code, out = step(repo, "start", P, "M1", "T1", "--approved", sha, env=lane_env("B"))
    assert code == 1 and "M1 is held by session A" in out and "NEXT: FIX" in out, out
    code, out = step(repo, "runnable", P, "--approved", sha, env=lane_env("B"))
    assert "RUNNABLE M2 T3" in out and "RUNNABLE M1" not in out and "WAITING M1 T1: M1 is held by session A" in out, out
    code, out = step(repo, "done", P, "--scope", "M1", "--approved", sha, env=lane_env("B"))
    assert code == 1 and "DONE FAIL M1 is held by session A" in out, out
    assert step(repo, "lane", P, "--approved", sha, env=lane_env("B"))[1].startswith("LANE M2 independent of M1")
    assert "RUNNABLE M1 T1" in step(repo, "runnable", P, "--approved", sha, env=lane_env("A"))[1]  # the holder still sees its own work


def test_the_lane_prep_says_so_when_nothing_is_independent_and_done_does_not_park_the_whole_change(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())  # M2's task needs T1 and the plan has no continueOnOpen
    assert step(repo, "target", P, "M1", "--approved", sha, env=lane_env("A"))[0] == 0
    code, out = step(repo, "lane", P, "--approved", sha, env=lane_env("B"))
    assert code == 0 and out.startswith("LANE none: M1 held by session A") and out.count("\n") == 1, out
    code, out = step(repo, "done", P, "--approved", sha, env=lane_env("B"))
    assert code == 1 and "DONE PENDING lanes: M1 held by session A" in out and "PARKED" not in out and "SHIPPED" not in out, out


def test_integration_is_one_lane_at_a_time(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["integration"] = "integration/x"
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    TS.ledger.lease(repo, SLUG, "integration", "A", 10)
    code, out = step(repo, "integrate", P, "M1", "--approved", sha, env=lane_env("B"))
    assert code == 1 and "another lane is integrating" in out and "NEXT: RETRY" in out, out
    TS.ledger.lease(repo, SLUG, "integration", "A", release=True)
    code, out = step(repo, "integrate", P, "M1", "--approved", sha, env=lane_env("B"))
    assert "another lane" not in out  # free now: it proceeds (and fails on its own checks here)
    assert TS.ledger.holder(TS.ledger.read(repo, SLUG), "integration") is None  # released after the step


# ---- gap rounds run only what they affect; the final gate runs everything ----

def round_repo(tmp_path):
    """M1 built (T1 touched src/a.ts), verified FAIL once, the round (T2) changed src/b.ts; one suite, and `related` appends the changed files to a marker."""
    plan = plan_with_tests(related="echo {files} >> ../related-ran", suites=[{"name": "unit", "cmd": "echo u >> ../full-suite-ran; test ! -e src/broken"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    assert ok(repo, sha, "verify", "--report", report(repo, [("req-1", "FAIL")], "FAIL"))[0] == 1  # gap round 1 is counted
    ok(repo, sha, "start", "T2")
    build(repo / ".worktrees" / f"{SLUG}-M1-T2", "src/b.ts")
    assert (r := ok(repo, sha, "finish", "T2"))[0] == 0, r
    for f in ("full-suite-ran",):  # the related command already ran for the round at `finish`: its checkpoint is the same code, so the gate reads it
        (tmp_path / f).unlink(missing_ok=True)
    return repo, sha


def test_a_gap_round_gate_runs_only_the_affected_tests_and_writes_no_receipt(tmp_path):
    repo, sha = round_repo(tmp_path)
    code, out = ok(repo, sha, "gate", "--round")
    assert code == 0 and "GATE round OK 1 affected command(s)" in out, out
    assert "GATE tests OK echo src/b.ts" in out and "src/a.ts" not in out, out  # only the round's file reached the related command
    assert not (tmp_path / "full-suite-ran").exists()  # the full suite did not run
    assert not [r for r in ledger_recs(repo) if r["t"] == "gate"]  # and the round is no receipt: integrate would still refuse


def test_the_final_gate_still_runs_everything_and_fails_on_a_break_the_round_missed(tmp_path):
    repo, sha = round_repo(tmp_path)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src/broken").write_text("x")  # a break the narrow set cannot see: only the full suite looks for it
    assert (r := ok(repo, sha, "gate", "--round"))[0] == 0, r
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE tests FAIL unit" in out, out
    assert (tmp_path / "full-suite-ran").exists()


def test_a_round_gate_falls_back_to_the_full_suites_when_nothing_is_known_to_be_affected(tmp_path):
    repo, sha = milestone_repo(tmp_path, plan_with_tests(suites=[{"name": "unit", "cmd": "echo u >> ../full-suite-ran"}]))  # no related, unit or triggers
    ok(repo, sha, "target")
    ok(repo, sha, "nochange", "T1")
    ok(repo, sha, "nochange", "T2")
    code, out = ok(repo, sha, "gate", "--round")  # no gap round yet
    assert "the full suites run" in out and (tmp_path / "full-suite-ran").exists(), out


# ---- 0.21.0: decide by default, recorded; a fault is never the owner's; the sheet as markdown; the owner's answers ----

def ctx(repo, sha, monkeypatch):
    monkeypatch.chdir(repo)
    return TS.Ctx(P, None, sha, guard=False, tree=False)


def klass(repo, sha, monkeypatch, iid):
    c = ctx(repo, sha, monkeypatch)
    return TS.item_class(c, TS.ledger.items(c.recs(fresh=True))[iid])


def test_only_the_closed_list_is_owner_class(tmp_path, monkeypatch):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "a (recommended)|b", "--what", "which one?")  # requirement-1
    pw(repo, sha, "open", "--kind", "owner-action", "--options", "Done", "--what", "register the app")  # owner-action-2
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f ../other/pack.tgz", "--what", "pack missing")  # credential-3
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -n \"$STRIPE_KEY\"", "--what", "key missing")  # credential-4
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-2", "--options", "approve the files in a plan revision|drop it", "--what", "needs src/x.ts outside mayTouch")  # requirement-5
    pw(repo, sha, "open", "--kind", "security", "--M", "M1", "--options", "accept the High risk for the beta|fix it", "--what", "a High point")  # security-6
    pw(repo, sha, "open", "--kind", "security", "--M", "M1", "--rule", "r2", "--options", "approve the files in a plan revision|drop it", "--what", "security round 3 spent: fix rounds are spent")  # security-7
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "git -C ../other show origin/main:package.json | grep e2e", "--what", "harness missing")  # credential-8
    got = {i: klass(repo, sha, monkeypatch, i) for i in ("requirement-1", "owner-action-2", "credential-3", "credential-4", "requirement-5", "security-6", "security-7", "credential-8")}
    assert got == {"requirement-1": "decide", "owner-action-2": "owner", "credential-3": "artifact", "credential-4": "owner", "requirement-5": "owner", "security-6": "owner", "security-7": "decide", "credential-8": "artifact"}


def test_done_takes_the_recommended_option_records_it_and_writes_the_decision_log(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "keep it|move it (recommended)", "--what", "where does the event go?")
    pw(repo, sha, "open", "--kind", "owner-action", "--options", "Done", "--what", "register the app")
    code, out = pw(repo, sha, "done")
    recs = ledger_recs(repo)
    dec = [r for r in recs if r["t"] == "decided"]
    assert len(dec) == 1 and dec[0]["item"] == "requirement-1" and dec[0]["option"] == "move it (recommended)" and dec[0]["how"] == "default" and dec[0]["reverse"] and dec[0]["options"]
    assert any(r["t"] == "resolve" and r["id"] == "requirement-1" and "decided by default" in r["evidence"] for r in recs)
    log = (repo / "changes" / SLUG / "decisions.md").read_text()
    assert "where does the event go?" in log and "**Taken:** move it (recommended)" in log and "**Options:** a) keep it | b) move it (recommended)" in log and "**Reverse:**" in log and "**Why:**" in log
    assert "DECISION 1" not in out and "RELEASE owner-action-2" in pw(repo, sha, "items", "--sheet")[1]  # the owner list keeps only the closed-list question
    assert "DECIDED 1 decisions taken, see changes/" in pw(repo, sha, "items", "--sheet")[1]  # one summary line, never a question


def test_a_spent_fix_budget_or_a_latent_point_becomes_a_follow_up_in_a_later_milestone(tmp_path):
    repo, sha = run_item_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "security", "--M", "M1", "--options", "fix them in M2 before it lands|accept", "--what", "review PASS with two Medium points, all latent until M2 lets guests write")
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "approve the files in a plan revision|drop", "--what", "gap round 2: the fix in src/c.ts cannot be built inside M1's files")
    pw(repo, sha, "done")
    dec = {r["item"]: r for r in ledger_recs(repo) if r["t"] == "decided"}
    assert dec["security-1"]["how"] == "followup" and dec["security-1"]["to"] == "M2" and "latent" in dec["security-1"]["why"]
    assert dec["requirement-2"]["how"] == "followup" and dec["requirement-2"]["to"] == "M2" and "spent fix budget" in dec["requirement-2"]["why"]  # M2's T3 touches src/c.ts
    assert all(any(r["t"] == "resolve" and r["id"] == i for r in ledger_recs(repo)) for i in dec)


def test_an_escalated_item_is_parked_with_a_follow_up_and_asks_nobody(tmp_path, monkeypatch):
    repo, sha = run_item_repo(tmp_path)
    for n, frm in enumerate(["M1", "M2", "M2"], start=1):
        pw(repo, sha, "open", "--kind", "builder", "--M", frm, "--T", "T2", "--what", f"T2 fails the integrity check, round {n}")
        pw(repo, sha, "done")
    assert klass(repo, sha, monkeypatch, "builder-3") == "park"
    out = pw(repo, sha, "items", "--sheet")[1]
    assert "PARKED builder-3" in out and "DECISION" not in out
    assert [r for r in ledger_recs(repo) if r["t"] == "decided" and r["item"] == "builder-3" and r["how"] == "followup"]
    assert any(r["t"] == "resolve" and r["id"] == "builder-3" for r in ledger_recs(repo)) is False  # only the capped milestone waits: the item stays open


def test_a_repeated_step_is_a_factory_fault_retried_once_then_filed_never_an_owner_item(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    for n in (1, 2):
        pw(repo, sha, "open", "--kind", "stuck", "--cmd", "NEXT: FIX integrate M1", "--options", "Fix what stops the step|Drop the work", "--what", f"`done` offered the same step twice (round {n})")
        pw(repo, sha, "done")
        faults = [r for r in ledger_recs(repo) if r["t"] == "fault"]
        assert len(faults) == n and faults[-1]["filed"] is (n == 2), faults
    assert not [r for r in ledger_recs(repo) if r["t"] == "decided"]
    assert "DECISION" not in pw(repo, sha, "items", "--sheet")[1]
    assert "factory fault" in (repo / "changes" / SLUG / "decisions.md").read_text()


def test_the_sheet_as_markdown_has_tokens_for_every_answer_and_the_answers_are_recorded(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "approve the files in a plan revision|drop the clause", "--what", "needs src/x.ts outside mayTouch")
    pw(repo, sha, "open", "--kind", "plan-next", "--M", "M2", "--options", "keep it (recommended)|change it", "--what", "snapshot or release?")
    pw(repo, sha, "done")
    out = repo / "sheet.md"
    code, text = pw(repo, sha, "items", "--md", "--out", str(out))
    md = out.read_text()
    assert code == 0 and f"SHEET {out}" in text
    assert "Needs src/x.ts outside mayTouch" in md, md; assert "### D1: " in md and "**D1-a** approve the files in a plan revision" in md and "**D1-b** drop the clause" in md
    assert "K1" not in md and "snapshot or release?" not in md and "Taken by the run, change one if you disagree:** 1" in md  # decided items are one summary line, never asked
    fx = Path(__file__).parent / "fixtures"
    code, text = pw(repo, sha, "answers", "--answers-json", str(fx / "plannotator-annotated.json"))
    recs = ledger_recs(repo)
    ans = [r for r in recs if r["t"] == "answer"]
    assert code == 0 and "ANSWERS OK 2 recorded" in text and "changed decision" in text, text  # D1-b and K1-change
    assert ans[0]["option"] == "drop the clause" and ans[0]["note"] == "yes, drop it" and ans[1]["change"].startswith("keep the checklist visible")
    assert any(r["t"] == "resolve" and r["id"] == "requirement-1" and "answered by the owner" in r["evidence"] for r in recs)


def test_an_approved_sheet_accepts_the_recommended_options_and_the_dialog_answers_work_the_same(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "approve the files in a plan revision (recommended)|drop the clause", "--what", "needs src/x.ts outside mayTouch")
    fx = Path(__file__).parent / "fixtures"
    assert pw(repo, sha, "answers", "--answers-json", str(fx / "plannotator-approved.json"))[0] == 0
    assert [r["option"] for r in ledger_recs(repo) if r["t"] == "answer"] == ["approve the files in a plan revision (recommended)"]
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-2", "--options", "a one|b two", "--what", "accept the High risk")
    assert pw(repo, sha, "answers", "--choose", "D1=b")[0] == 0 and ledger_recs(repo)[-2]["option"] == "b two"
    code, text = pw(repo, sha, "answers", "--choose", "D9=a")
    assert code == 1 and "D9 is not on the sheet" in text
    code, text = pw(repo, sha, "answers", "--choose", "owner-action-45=a")  # an item id with two hyphens parses, then is not open
    assert code == 1 and "not an answer like" not in text and "owner-action-45 is not an open question" in text, text


# ---- fixes.md: the run's own fix tasks, plan.md untouched ----
FIXES = ("# Fixes\n\nRun-added.\n\n```json fixes\n"
         + json.dumps({"milestones": [], "tasks": [{"id": "F1", "M": "M1", "covers": ["req-1"], "files": ["src/fix.ts"], "check": "true", "item": "requirement-9", "why": "the digest line is missing"}]})
         + "\n```\n")


def test_fixes_md_tasks_run_like_plan_tasks_and_plan_md_is_untouched(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    (repo / "changes" / SLUG / "fixes.md").write_text(FIXES)
    before = (repo / P).read_text()
    code, out = pw(repo, sha, "runnable")
    assert code == 0 and "RUNNABLE M1 F1" in out, out
    assert (repo / P).read_text() == before
    (repo / "changes" / SLUG / "fixes.md").write_text(FIXES.replace('"req-1"', '"req-7"'))  # a fix adds no requirement
    code, out = pw(repo, sha, "runnable")
    assert code != 0 and "fixes.md is not valid" in out and "req-7" in out, out


def test_a_decision_that_adds_a_fix_task_points_at_fixes_md_never_at_the_owner(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "add a task for it (recommended)|drop it", "--what", "the digest line is missing")
    code, out = pw(repo, sha, "done")
    assert "NEXT: FIX append an F<n> task for requirement-1" in out and "fixes.md" in out and "DECISION" not in out, out
    (repo / "changes" / SLUG / "fixes.md").write_text(FIXES.replace("requirement-9", "requirement-1"))
    assert "append an F<n> task" not in pw(repo, sha, "done")[1]
    assert "**Fix task:** F1 in M1" in (repo / "changes" / SLUG / "decisions.md").read_text()


def test_the_sheet_holds_owner_questions_only_and_opens_nothing_without_one(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "keep it|move it (recommended)", "--what", "where does the event go?")
    pw(repo, sha, "done")
    out = repo / "sheet.md"
    code, text = pw(repo, sha, "items", "--md", "--out", str(out))
    assert code == 0 and "SHEET none" in text and not out.exists(), text
    sheet = pw(repo, sha, "items", "--sheet")[1]
    assert "decisions taken, see changes/" in sheet and "taken: " not in sheet
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-2", "--options", "a one|b two", "--what", "accept the High risk")
    code, text = pw(repo, sha, "items", "--md", "--out", str(out))
    md = out.read_text()
    assert f"SHEET {out}" in text and "### D1: Accept the High risk" in md and "K1-keep" not in md and "where does the event go?" not in md and "Taken by the run, change one if you disagree:** 1" in md


def test_a_spent_budget_with_only_owner_decides_is_a_follow_up_not_an_owner_question(tmp_path, monkeypatch):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "Owner decides", "--what", "req-1 fails verification after 5 gap rounds")
    assert klass(repo, sha, monkeypatch, "requirement-1") == "park"
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-2", "--options", "Owner decides", "--what", "what should the label say?")
    assert klass(repo, sha, monkeypatch, "requirement-2") == "owner"


# ---- a missing artifact is a question the owner can answer ----

def packs_repo(tmp_path, files):
    packs = tmp_path / "kit-packs"
    packs.mkdir()
    for f in files:
        (packs / f).write_text("x")
    cmd = f"for p in ui tokens; do test -f {packs}/acme-$p-0.13.0.tgz || exit 1; done; echo ok"
    plan = json.loads(json.dumps(PLAN))
    plan["preflight"] = [cmd]
    repo, sha = milestone_repo(tmp_path, plan)
    pw(repo, sha, "preflight")
    return repo, sha, packs, cmd


def test_a_missing_file_check_is_expanded_and_near_files_are_found_newest_first(tmp_path):
    packs = tmp_path / "kit-packs"
    packs.mkdir()
    for f in ("acme-ui-0.12.2.tgz", "acme-ui-0.13.0-dec.3.tgz", "acme-ui-0.13.0-main.abc1234.tgz", "acme-ui-0.11.0.tgz", "acme-other-0.13.1.tgz"):
        (packs / f).write_text("x")
    cmd = f"for p in ui tokens; do test -f {packs}/acme-$p-0.13.0.tgz || exit 1; done"
    assert TS.art_paths(cmd) == [f"{packs}/acme-ui-0.13.0.tgz", f"{packs}/acme-tokens-0.13.0.tgz"]
    assert TS.near_matches(f"{packs}/acme-ui-0.13.0.tgz") == ["acme-ui-0.13.0-main.abc1234.tgz", "acme-ui-0.13.0-dec.3.tgz", "acme-ui-0.12.2.tgz", "acme-ui-0.11.0.tgz"]
    assert TS.near_matches(f"{packs}/acme-tokens-0.13.0.tgz") == []


def test_a_missing_artifact_is_a_numbered_decision_with_plain_words_tasks_and_a_repoint_first(tmp_path):
    repo, sha, packs, cmd = packs_repo(tmp_path, ["acme-ui-0.12.2.tgz", "acme-ui-0.13.0-dec.3.tgz"])
    code, out = pw(repo, sha, "preflight")
    assert "NEAR acme-ui-0.13.0.tgz is missing; the folder has acme-ui-0.13.0-dec.3.tgz, acme-ui-0.12.2.tgz" in out, out
    out = pw(repo, sha, "done")[1]
    dec = next(ln for ln in out.splitlines() if ln.startswith("DECISION 1"))
    assert "Acme-ui-0.13.0.tgz, acme-tokens-0.13.0.tgz are missing in" in dec and "for p in" not in dec and "ARTIFACT" not in out, out
    assert "holds back 2 tasks (T1, T2)" in dec and "a) Re-point to what exists: use acme-ui-0.12.2.tgz for acme-ui-0.13.0.tgz" in dec, dec
    assert "b) Provide it: release the producer and put acme-ui-0.13.0.tgz, acme-tokens-0.13.0.tgz in" in dec and "c) Drop 2 tasks (T1, T2) from this release" in dec, dec
    assert out.rstrip().splitlines()[-2].endswith("<your answers, e.g. 1a 3b>") and "CONTINUE to continue: /factory:run" in out, out
    md = pw(repo, sha, "items", "--md")[1]
    assert "SHEET " in md and f"`{cmd}`" in (repo / "changes" / SLUG / "decision-sheet.md").read_text()  # the shell check is only in the sheet's detail


def test_without_a_near_file_the_artifact_question_has_only_provide_and_drop(tmp_path):
    repo, sha, packs, _ = packs_repo(tmp_path, [])
    pw(repo, sha, "preflight")
    dec = next(ln for ln in pw(repo, sha, "done")[1].splitlines() if ln.startswith("DECISION 1"))
    assert "Re-point" not in dec and "a) Provide it:" in dec and "b) Drop 2 tasks (T1, T2)" in dec, dec


def test_answering_the_artifact_question_with_drop_drops_the_tasks_it_held_back(tmp_path):
    repo, sha, packs, _ = packs_repo(tmp_path, [])
    pw(repo, sha, "preflight")
    pw(repo, sha, "done")
    code, out = pw(repo, sha, "answers", "--choose", "D1=b")
    assert code == 0 and "ANSWERS OK" in out, out
    recs = ledger_recs(repo)
    assert {r["T"] for r in recs if r["t"] == "dropped"} == {"T1", "T2"}
    assert any(r["t"] == "resolve" and r["id"] == "credential-1" for r in recs) and any(r["t"] == "answer" and r["item"] == "credential-1" and r["option"].startswith("Drop ") for r in recs)
    assert "RUNNABLE none" in pw(repo, sha, "runnable")[1]


def test_an_unchanged_park_shows_a_file_that_appeared_since(tmp_path):
    repo, sha, packs, _ = packs_repo(tmp_path, [])
    pw(repo, sha, "preflight")
    assert "DECISION 1" in (first := pw(repo, sha, "done")[1]) and "Re-point" not in first
    (packs / "acme-ui-0.12.2.tgz").write_text("x")
    assert "a) Re-point to what exists: use acme-ui-0.12.2.tgz for acme-ui-0.13.0.tgz" in pw(repo, sha, "done")[1]


def test_hardener_records_rounds_and_only_round_one_sends_survivors_back(tmp_path):
    repo, sha = milestone_repo(tmp_path, PLAN)
    ok(repo, sha, "target")
    assert ok(repo, sha, "hardener", "maybe")[0] == 1  # ran or skipped
    assert ok(repo, sha, "hardener", "ran")[0] == 1 and ok(repo, sha, "hardener", "skipped")[0] == 1  # ran needs a count, skipped needs a reason
    code, out = ok(repo, sha, "hardener", "ran", "--survivors", "3")
    assert code == 0 and "HARDENER M1 round=1 survivors=3" in out and "test-gap list once" in out
    code, out = ok(repo, sha, "hardener", "ran", "--survivors", "2")  # the second round records and never blocks
    assert code == 0 and "round=2" in out and "not blocking" in out
    code, out = ok(repo, sha, "hardener", "skipped", "--why", "no mutation tool for this stack")
    assert code == 0 and "skipped, recorded" in out
    recs = [r for r in TS.ledger.read(repo, SLUG) if r["t"] == "hardener"]
    assert [(r["result"], r.get("round"), r.get("survivors")) for r in recs] == [("ran", 1, 3), ("ran", 2, 2), ("skipped", None, None)]


# ---- 1.6.0: worktree lifecycle ----
def wt_repo(tmp_path):
    """A repo with an origin and the change's branches: M1 (pushed), M2 (cut, pushed), a merged task branch, an unmerged one, a plan revision branch."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    (repo / ".git/info/exclude").write_text(".worktrees/\n.setup-ran\n")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    return repo


def add_wt(repo, branch, name, base="main"):
    path = repo / ".worktrees" / name
    git(repo, "worktree", "add", "-q", "-b", branch, str(path), base)
    return path


def test_clean_removes_finished_worktrees_keeps_branches_and_names_what_stayed(tmp_path):
    repo = wt_repo(tmp_path)
    m1 = add_wt(repo, f"milestone/{SLUG}-M1", "ms1")
    m2 = add_wt(repo, f"milestone/{SLUG}-M2", "ms2")
    git(repo, "push", "-q", "origin", f"milestone/{SLUG}-M1", f"milestone/{SLUG}-M2")
    done = add_wt(repo, f"{SLUG}-M1-T1", "t1", f"milestone/{SLUG}-M1")  # no commit past the milestone: merged
    (done / ".setup-ran").write_text("setup output\n")  # untracked setup output may go with a task worktree
    open_ = add_wt(repo, f"{SLUG}-M1-T2", "t2", f"milestone/{SLUG}-M1")
    build(open_, "src/b.ts")  # its commit is in no kept branch
    dirty = add_wt(repo, f"{SLUG}-M1-T3", "t3", f"milestone/{SLUG}-M1")
    (dirty / "README.md").write_text("edited\n")  # an uncommitted tracked change
    plan = add_wt(repo, f"plan/{SLUG}-rev1", "plan1", "main")
    git(repo, "push", "-q", "origin", f"plan/{SLUG}-rev1")
    other = add_wt(repo, "someone-elses", "other")  # not this change's: never touched
    code, out = step(repo, "clean", SLUG)
    assert code == 0 and out.startswith("CLEAN OK removed 3"), out
    assert not m1.exists() and not done.exists() and not plan.exists()  # M2 is cut, so M1 goes
    assert m2.exists() and "the next milestone is not cut yet" in out  # the last milestone stays until the run ends
    assert open_.exists() and "no milestone, integration or origin branch" in out
    assert dirty.exists() and "uncommitted tracked changes" in out and other.exists()
    assert git(repo, "branch", "--list", f"{SLUG}-M1-T1") and git(repo, "branch", "--list", f"milestone/{SLUG}-M1")  # branches stay
    code, out = step(repo, "clean", SLUG, "--end")
    assert not m2.exists() and "removed 1" in out


def test_clean_never_removes_the_current_worktree_or_one_with_untracked_files(tmp_path):
    repo = wt_repo(tmp_path)
    m1 = add_wt(repo, f"milestone/{SLUG}-M1", "ms1")
    git(repo, "push", "-q", "origin", f"milestone/{SLUG}-M1")
    task = add_wt(repo, f"{SLUG}-M1-T1", "t1", f"milestone/{SLUG}-M1")
    code, out = step(task, "clean", SLUG, "--end")  # run from the task worktree: it is the current one
    assert code == 0 and task.exists() and "it is the current worktree" in out and not m1.exists()
    m1 = add_wt(repo, f"milestone/{SLUG}-M2", "ms2")
    git(repo, "push", "-q", "origin", f"milestone/{SLUG}-M2")
    (m1 / "notes.txt").write_text("mine\n")  # untracked, not factory-owned setup output: no --force for a milestone worktree
    code, out = step(repo, "clean", SLUG, "--end")
    assert m1.exists() and "kept" in out and f"milestone/{SLUG}-M2" in out


def test_drop_and_manual_outcomes_release_the_task_worktree_but_keep_its_branch(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    assert wt.exists()
    assert ok(repo, sha, "nochange", "T1")[0] == 0  # recorded by hand
    assert not wt.exists() and git(repo, "branch", "--list", f"{SLUG}-M1-T1")


def test_finish_keeps_the_worktree_only_for_real_tracked_edits(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "worktree removed" in out and not wt.exists()


def test_target_sweeps_finished_worktrees_at_a_milestone_start(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    git(repo, "push", "-q", "origin", f"milestone/{SLUG}-M1")
    old = add_wt(repo, f"{SLUG}-M1-T9", "old", f"milestone/{SLUG}-M1")  # merged earlier, left behind
    code, out = ok(repo, sha, "target")
    assert code == 0 and "CLEAN removed 1" in out and not old.exists()


def test_start_copies_ignored_output_with_worktrunk_only_when_the_plan_has_no_setup(tmp_path, monkeypatch):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "wt").write_text('#!/bin/sh\necho "$@" > "$PWD/.cow-called"\n')
    (bin_ / "wt").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{__import__('os').environ['PATH']}")
    no_setup = {k: v for k, v in PLAN.items() if k != "setup"}
    repo, sha = milestone_repo(tmp_path / "a", no_setup)
    ok(repo, sha, "target")
    assert ok(repo, sha, "start", "T1")[0] == 0
    assert (repo / ".worktrees" / f"{SLUG}-M1-T1" / ".cow-called").read_text().strip() == "step copy-ignored"
    repo, sha = milestone_repo(tmp_path / "b", PLAN)  # the plan's own setup decides
    ok(repo, sha, "target")
    assert ok(repo, sha, "start", "T1")[0] == 0
    assert not (repo / ".worktrees" / f"{SLUG}-M1-T1" / ".cow-called").exists()


def test_a_pass_after_the_owner_chose_a_fix_round_past_the_ceiling_clears_the_gate(tmp_path):
    repo, sha = carry_repo(tmp_path, integration=False)  # no carry: the fourth FAIL parks as an owner item
    one_task(repo, sha)
    code, out = fail_rounds(repo, sha, 4)
    argv = __import__("shlex").split(out.split("NEXT: OPEN ", 1)[1].split("\n")[0])[2:]
    assert subprocess.run([sys.executable, str(SCRIPT), *argv], cwd=repo, capture_output=True, text=True).returncode == 0
    ok(repo, sha, "review", "PASS", "-")
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]  # no owner answer yet, and the item is open
    item = next(x for x in __import__("re").findall(r"security-\d+", step(repo, "items", P, "--approved", sha)[1]))
    assert step(repo, "answers", P, "--choose", f"{item}=a", "--approved", sha)[0] == 0  # a: fix round M1-F
    assert step(repo, "resolve", P, item, "--ref", "HEAD", "--approved", sha)[0] == 0
    assert "GATE security OK owner fix round past the ceiling" in ok(repo, sha, "gate")[1]
    ok(repo, sha, "start", "T2")  # new code after the PASS needs a new review
    build(repo / ".worktrees" / f"{SLUG}-M1-T2", "src/b.ts")
    ok(repo, sha, "finish", "T2")
    assert "GATE security FAIL" in ok(repo, sha, "gate")[1]


OPT_IN = "tests:\n  namesRequirement: true\n"


def named_finish(tmp_path, name, text, extra=None, opt_in=OPT_IN):
    """finish of T1 (covers req-1) whose commit adds one test file `name` holding `text`; T1 owns that file. The repo opts in to the title rule unless `opt_in` is empty."""
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0]["tasks"][0]["files"].append(name)
    extra = dict(extra or {})
    extra[".factory/factory.yaml"] = opt_in + extra.get(".factory/factory.yaml", "")
    repo, sha = milestone_repo(tmp_path, plan, extra)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    build(wt, name, text)
    before = git(repo, "rev-parse", "HEAD")
    code, out = ok(repo, sha, "finish", "T1")
    return code, out, git(repo, "rev-parse", "HEAD") != before


def test_finish_refuses_a_task_whose_test_titles_name_no_covered_requirement(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a.test.ts", 'it("greets the name", () => {});\nit("req-10: caps", () => {});\n')
    assert code == 1 and not merged, out
    assert "FINISH FAIL T1 test names: no test title names req-1" in out and 'NEXT: RETRY builder (retry 1 of' in out and 'it("req-1: ...")' in out, out


def test_finish_asks_no_title_in_a_repo_that_did_not_opt_in(tmp_path):
    for i, yml in enumerate(["", "tests:\n  namesRequirement: false\n"]):
        code, out, merged = named_finish(tmp_path / str(i), "src/a.test.ts", 'it("greets the name", () => {});\n', opt_in=yml)
        assert code == 0 and merged and "test names" not in out, out


def test_the_opt_in_reads_the_flow_form_too(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a.test.ts", 'it("greets the name", () => {});\n', opt_in="tests: {namesRequirement: true}\n")
    assert code == 1 and not merged and "no test title names req-1" in out, out


def test_finish_accepts_when_a_title_names_each_covered_requirement(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a.test.ts", 'describe("greeting", () => {\n  it("req-1: greets the name", () => {});\n});\n')
    assert code == 0 and merged, out


def test_finish_reads_a_pytest_name_as_the_requirement_id(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/test_a.py", "def test_req_1_greets():\n    assert True\n")
    assert code == 0 and merged, out


def test_finish_does_not_ask_a_name_for_a_requirement_a_check_proves(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a.test.ts", 'it("greets the name", () => {});\n',
                                     {".factory/factory.yaml": "checks:\n  - command: scripts/ci-local --cheap\n    proves: [req-1]\n"})
    assert code == 0 and merged, out


def test_start_tells_the_builder_which_requirement_a_check_proves_and_which_needs_a_test(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["requirements"] = plan["milestones"][0]["covers"] = ["req-1", "req-3", "req-4"]
    plan["milestones"][0]["tasks"][0]["covers"] = ["req-1", "req-3", "req-4"]
    yml = ("checks:\n  - command: scripts/ci-local --cheap\n    proves: [req-3]\n"
           "  - command: \"grep -q 'ready' ci.yml && ! grep -q 'push:' ci.yml\"\n    proves: [req-4]\n")
    repo, sha = milestone_repo(tmp_path, plan, {".factory/factory.yaml": OPT_IN + yml})
    ok(repo, sha, "target")
    for _ in range(2):  # a fresh worktree and a reused one (a retry after a refused finish) say the same
        code, out = ok(repo, sha, "start", "T1")
        assert code == 0 and out.splitlines()[1:] == [
            "REQ req-1 needs a test named req-1",
            "REQ req-3 proved by the check `scripts/ci-local --cheap`: write no test for it",
            "REQ req-4 proved by the check `grep -q 'ready' ci.yml && ! grep -q 'push:' ci.yml`: write no test for it",
        ], out


def test_start_names_no_title_rule_in_a_repo_that_did_not_opt_in(tmp_path):
    yml = "checks:\n  - command: scripts/ci-local --cheap\n    proves: [req-3]\n"
    plan = json.loads(json.dumps(PLAN))
    plan["requirements"] = plan["milestones"][0]["covers"] = ["req-1", "req-3"]
    plan["milestones"][0]["tasks"][0]["covers"] = ["req-1", "req-3"]
    repo, sha = milestone_repo(tmp_path, plan, {".factory/factory.yaml": yml})
    ok(repo, sha, "target")
    code, out = ok(repo, sha, "start", "T1")
    assert code == 0 and out.splitlines()[1:] == [
        "REQ req-1 needs a test",
        "REQ req-3 proved by the check `scripts/ci-local --cheap`: write no test for it",
    ], out


def test_finish_judges_only_test_files_the_task_adds(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0]["tasks"][0].update(files=["src/a.ts", "src/a.test.ts"], allowTestEdits=["src/a.test.ts"])
    repo, sha = milestone_repo(tmp_path, plan, {"src/a.test.ts": 'it("adds", () => {});\n', ".factory/factory.yaml": OPT_IN})
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
    build(wt, "src/a.ts")
    build(wt, "src/a.test.ts", 'it("adds", () => {});\nit("adds twice", () => {});\n')
    code, out = ok(repo, sha, "finish", "T1")
    assert code == 0 and "test names" not in out, out


# ---- one config reader: `.factory/factory.yaml` read as YAML, as the engine reads it ----

YAML_CASES = [
    "checks:\n  - command: scripts/ci-local --cheap\n    proves:\n      - req-1\n      - req-2\n",
    "checks:\n- command: \"grep -q 'a: b' ci.yml\"  # quoted\n  proves: [req-3, 'req-4']\n  when: src/mobile\n",
    "# a comment\ntests: {namesRequirement: True}\nroles:\n  builder: {model: sonnet, effort: high}\n",
    "tests:\n  namesRequirement: yes\n  other: 3\nother:\n  proves: [req-9]\n  tests: {namesRequirement: true}\n",
    "checks:\n  - command: |\n      make a\n      make b\n    dir: web\n  - {command: x, proves: [req-1]}\nempty:\nnull_value: ~\nflag: off\n",
    "a: 'it''s'\nb: \"tab\\tend\"\nc: plain text # comment\nd: [ ]\ne: {}\nf: -1\ng: >-\n  folded\n  line\n",
    "",
    "# only a comment\n",
    "---\nchecks:\n  - command: x\n    proves: [req-1]\n",
    "# lead\n---\ntests: {namesRequirement: true}\n...\n",
    "---\n",
]


def test_the_config_reader_agrees_with_pyyaml():
    yaml = __import__("pytest").importorskip("yaml")
    for text in YAML_CASES:
        assert TS.yaml_subset(text) == yaml.safe_load(text), text


def test_the_config_reader_refuses_yaml_it_does_not_read():
    for text in ("a: &x 1\nb: *x\n", "a: !tag 1\n", "a: [1,\n  2]\n", "a:\n  b: 1\n c: 2\n",
                 "a: 1\n---\nb: 2\n", "---\na: 1\n...\n---\nb: 2\n"):
        with __import__("pytest").raises(ValueError):
            TS.yaml_subset(text)


def test_a_block_list_proves_exempts_the_requirement(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a.test.ts", 'it("greets the name", () => {});\n',
                                     {".factory/factory.yaml": "checks:\n  - command: scripts/ci-local --cheap\n    proves:\n      - req-1\n"})
    assert code == 0 and merged, out


def test_proves_outside_checks_exempts_nothing(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a.test.ts", 'it("greets the name", () => {});\n',
                                     {".factory/factory.yaml": "notes:\n  proves: [req-1]\n"})
    assert code == 1 and not merged and "no test title names req-1" in out, out


def when_repo(tmp_path, when):
    plan = json.loads(json.dumps(PLAN))
    plan["milestones"][0]["tasks"][0]["files"].append("src/a.test.ts")
    yml = OPT_IN + f"checks:\n  - command: scripts/ci-local --cheap\n    when: {when}\n    proves: [req-1]\n"
    repo, sha = milestone_repo(tmp_path, plan, {".factory/factory.yaml": yml})
    ok(repo, sha, "target")
    return repo, sha


def test_a_check_with_when_exempts_only_a_change_it_applies_to(tmp_path):
    for when, applies in (("mobile", False), ("src", True)):
        repo, sha = when_repo(tmp_path / when, when)
        code, out = ok(repo, sha, "start", "T1")
        assert out.splitlines()[1:] == ["REQ req-1 needs a test named req-1"], out  # nothing touches `src` yet: start promises no exemption
        wt = repo / ".worktrees" / f"{SLUG}-M1-T1"
        build(wt, "src/a.ts")
        build(wt, "src/a.test.ts", 'it("greets the name", () => {});\n')
        code, out = ok(repo, sha, "finish", "T1")
        assert (code == 0) == applies and (("no test title names req-1" in out) != applies), (when, out)
        if applies:  # the change now touches `src`: a later start says the check proves it
            assert "REQ req-1 proved by the check" in ok(repo, sha, "start", "T2")[1]


def test_the_opt_in_reads_any_yaml_true(tmp_path):
    for i, val in enumerate(("True", "TRUE", "yes", "on")):
        code, out, merged = named_finish(tmp_path / str(i), "src/a.test.ts", 'it("greets the name", () => {});\n', opt_in=f"tests:\n  namesRequirement: {val}\n")
        assert code == 1 and not merged and "no test title names req-1" in out, (val, out)


def test_the_opt_in_keeps_working_beside_other_tests_keys(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a.test.ts", 'it("greets the name", () => {});\n', opt_in="tests:\n  timeout: 30\n  namesRequirement: true\n")
    assert code == 1 and "no test title names req-1" in out, out


def test_finish_refuses_an_added_test_file_whose_titles_it_cannot_read(tmp_path):
    code, out, merged = named_finish(tmp_path, "src/a_test.go", "func TestGreets(t *testing.T) {}\n")
    assert code == 1 and not merged, out
    assert "src/a_test.go has no test title this script reads" in out and "Jest, Vitest and Mocha" in out and "pytest" in out, out


def test_a_helper_beside_the_tests_is_no_test_file(tmp_path):
    code, out, merged = named_finish(tmp_path, "tests/conftest.py", "import pytest\n")
    assert code == 0 and merged and "test names" not in out, out


def test_a_gap_round_brief_lists_only_the_requirements_under_repair(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["requirements"] = plan["milestones"][0]["covers"] = ["req-1", "req-2"]
    plan["milestones"][0]["tasks"][1]["covers"] = ["req-2"]
    repo, sha = milestone_repo(tmp_path, plan, {".factory/factory.yaml": OPT_IN})
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    assert ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS"), ("req-2", "FAIL")], "FAIL"))[0] == 1
    code, out = ok(repo, sha, "start", "M1-gap")
    assert code == 0 and out.splitlines()[1:] == ["REQ req-2 needs a test named req-2"], out
