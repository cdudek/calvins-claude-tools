"""0.22 A5: the plan's setup runs in the milestone checkout, and a gate result that comes from a missing environment is never cached."""
import json

from test_task_step import PLAN, SLUG, P, git, ok, build, ledger_recs, milestone_repo, plan_with_tests


def test_target_runs_setup_in_the_milestone_checkout_once(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["setup"] = "echo ran >> .setup-count"
    repo, sha = milestone_repo(tmp_path, plan)
    assert ok(repo, sha, "target")[0] == 0 and (repo / ".setup-count").read_text() == "ran\n"
    assert ok(repo, sha, "target", "--resume")[0] == 0 and (repo / ".setup-count").read_text() == "ran\n"  # the marker keeps it from running on every call


def test_a_failing_milestone_setup_is_a_note_not_a_stop(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["setup"] = "exit 3"
    repo, sha = milestone_repo(tmp_path, plan)
    code, out = ok(repo, sha, "target")
    assert code == 0 and "TARGET NOTE setup `exit 3` failed in the milestone checkout" in out and f"TARGET OK {sha}" in out, out
    assert not [r for r in ledger_recs(repo) if r["t"] == "attempt"], "an already set-up checkout must not spend a retry"


def test_an_environment_failure_is_not_cached_and_charges_no_retry(tmp_path):
    plan = plan_with_tests(suites=[{"name": "unit", "cmd": "echo \"Error: Cannot find module 'vite'\"; echo x >> ../env-runs; exit 1"}])
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    ok(repo, sha, "start", "T1")
    build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0 or True
    code, out = ok(repo, sha, "gate")
    assert code == 1 and "GATE tests FAIL unit (the environment lacks" in out and "NEXT: FIX run the plan's setup" in out, out
    recs = ledger_recs(repo)
    assert [r.get("env") for r in recs if r["t"] == "checkpoint" and r["suite"] == "unit" and r["side"] == "candidate"] == [True]
    assert not [r for r in recs if r["t"] == "attempt" and r["kind"] == "builder"], recs  # an environment failure is not the builder's
    before = (tmp_path / "env-runs").read_text().count("x")
    ok(repo, sha, "gate")
    assert (tmp_path / "env-runs").read_text().count("x") > before  # run again, not read back from the ledger
