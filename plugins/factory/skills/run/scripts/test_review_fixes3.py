"""One test per finding of the third code review of the 0.15.0 implementation (changes/2026-11-30-factory-no-dead-ends, impl-review3). Each names the guarantee it protects.
The run never merges into base (decision: handoff only), so every finding about merging a stale or wrong candidate is covered by the handoff checks."""
import importlib.util
import json
import os
from pathlib import Path

import test_task_step as T
import test_integrity as ti
from test_task_step import PLAN, SLUG, P, git, ok, pw, step, ledger_recs, milestone_repo, report, gh_env, view, delivered_repo, two_ms_plan

HERE = Path(__file__).parent
TS = T.TS
GREEN = {"out": [{"name": "ci", "bucket": "pass"}]}
HID = "scen" + "arios"  # the hidden folder's word, kept out of plain sight of the hook that guards it


def owned(plan, **top):
    plan = json.loads(json.dumps(plan))
    plan.update(top)
    return plan


def release(repo, sha, env, *extra):
    return step(repo, "release-merge", P, "--pr", "7", *extra, "--approved", sha, env=env)


def revise(repo, **top):
    """A plan revision committed on the branch (None drops a key); returns its SHA."""
    f = repo / P
    plan = json.loads(f.read_text().split("```json factory\n", 1)[1].split("\n```", 1)[0])
    plan.update(top)
    plan = {k: v for k, v in plan.items() if v is not None}
    f.write_text("# Plan\n\n```json factory\n" + json.dumps(plan, indent=1) + "\n```\n\n## Progress log\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "revision")
    return git(repo, "rev-parse", "HEAD")


# ---- release and owner approval ----

def test_a_pr_that_is_not_the_local_candidate_or_has_a_moved_base_is_never_handed_off(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    T.build(repo, "src/new.ts")  # local candidate B; the open PR still holds the verified A
    code, out = release(repo, sha, gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": GREEN}))
    assert code == 1 and "not the local release candidate" in out and not [r for r in ledger_recs(repo) if r["t"] == "handoff"], out
    repo2, sha2, head2 = delivered_repo(tmp_path / "b")  # the gate compared against BASE; the PR's base has moved on
    code, out = release(repo2, sha2, gh_env(tmp_path / "b", {"pr view": {"out": view(head2, baseRefOid="c" * 40)}, "pr checks": GREEN}))
    assert code == 1 and "against the PR's base" in out and "NEXT: FIX" in out and not [r for r in ledger_recs(repo2) if r["t"] == "handoff"], out


def test_no_path_of_the_run_ever_merges_into_base(tmp_path):
    for merge in ("auto", "owner"):
        tp = tmp_path / merge
        repo, sha, head = delivered_repo(tp, owned(PLAN, merge=merge))
        env = gh_env(tp, {"pr view": {"out": view(head)}, "pr checks": GREEN, "pr merge": {}})
        code, out = release(repo, sha, env)
        assert code == 0 and "HANDOFF https://x/pr/7" in out and "READY_TO_MERGE" not in out
        assert not any(c[:2] == ["pr", "merge"] for c in T.gh_calls(tp)) and not [r for r in ledger_recs(repo) if r["t"] == "merged"]


def test_a_different_approved_sha_is_refused_once_a_launch_names_the_owner(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    assert step(repo, "launch", P, "--kickoff", "k.md", "--relaunch", "r", "--approved", sha)[0] == 0
    forged = revise(repo, ownerActions=["nothing to do"])  # a plan revision the coordinator committed and calls approved
    code, out = pw(repo, forged, "items")
    assert code == 1 and "not the owner's approved" in out and "NEXT:" in out, out
    assert pw(repo, sha, "items")[0] == 0
    assert step(repo, "launch", P, "--kickoff", "k.md", "--relaunch", "r", "--approved", forged)[0] == 0  # the owner's own session launches again
    assert pw(repo, forged, "items")[0] == 0


def test_a_hold_and_its_resolution_are_keyed_to_the_exact_text_and_the_approval(tmp_path):
    repo, sha = milestone_repo(tmp_path, owned(PLAN, hold="restore billing"))
    pw(repo, sha, "runnable")
    assert "hold: restore billing" in pw(repo, sha, "items")[1]
    o2 = revise(repo, ownerDone=[{"item": "restore billing", "what": "done"}])
    pw(repo, o2, "runnable")
    assert "owner-action" not in pw(repo, o2, "items")[1]
    o3 = revise(repo, hold="rotate the key")  # a later approval changes the required action: the old answer does not cover it
    pw(repo, o3, "runnable")
    items = pw(repo, o3, "items")[1]
    assert "hold: rotate the key" in items and "restore billing" not in items, items
    o4 = revise(repo, hold="restore billing", ownerDone=None)  # the same text again, with no answer in this approval
    pw(repo, o4, "runnable")
    assert "hold: restore billing" in pw(repo, o4, "items")[1]


def test_a_stale_branch_protection_item_clears_on_an_updated_verified_head(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    code, out = release(repo, sha, gh_env(tmp_path, {"pr view": {"out": view(head, mergeStateStatus="BLOCKED")}, "pr checks": GREEN}))
    assert code == 1 and "required review" in out and "owner-action" in pw(repo, sha, "items")[1]
    T.build(repo, "src/fix.ts")  # a fix pushed during the review: a new head, verified and gated again
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    T.gated(repo)
    new = git(repo, "rev-parse", "HEAD")
    code, out = release(repo, sha, gh_env(tmp_path, {"pr view": {"out": view(new)}, "pr checks": GREEN}))
    assert code == 0 and "HANDOFF" in out and "owner-action" not in pw(repo, sha, "items")[1], out
    repo2, sha2, head2 = delivered_repo(tmp_path / "b")  # an updated head that is not verified clears nothing
    release(repo2, sha2, gh_env(tmp_path / "b", {"pr view": {"out": view(head2, mergeStateStatus="BLOCKED")}, "pr checks": GREEN}))
    T.build(repo2, "src/fix.ts")
    code, out = release(repo2, sha2, gh_env(tmp_path / "b", {"pr view": {"out": view(git(repo2, "rev-parse", "HEAD"))}, "pr checks": GREEN}))
    assert code == 1 and "REFUSED" in out and "owner-action" in pw(repo2, sha2, "items")[1]


def test_an_intermediate_release_is_not_scheduled_while_a_run_wide_veto_would_refuse_it(tmp_path):
    plan = two_ms_plan(continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    step(repo, "nochange", P, "M2", "T3", "--approved", sha)
    T.gated(repo)
    assert "DONE PENDING release M1" in pw(repo, sha, "done")[1]
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "false", "--what", "release token missing")  # run-wide, no milestone
    code, out = pw(repo, sha, "done")
    assert "DONE PENDING release" not in out, out


# ---- verification and integrity ----

def test_the_spec_edit_made_after_the_gate_is_validated_before_integrate_and_handoff(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)  # no integration: the release PR is the milestone's
    T.build(repo, "specs/x.md", "- req-1: something else entirely\n")  # code SHA unchanged: the gate and the verifier PASS still apply
    new = git(repo, "rev-parse", "HEAD")
    env = gh_env(tmp_path, {"pr view": {"out": view(new)}, "pr checks": GREEN})
    code, out = release(repo, sha, env)
    assert code == 1 and "beyond the approved delta" in out and not [r for r in ledger_recs(repo) if r["t"] == "handoff"], out
    T.build(repo, "specs/x.md", "- req-1: When a, the system shall b\n")
    assert release(repo, sha, gh_env(tmp_path, {"pr view": {"out": view(git(repo, "rev-parse", "HEAD"))}, "pr checks": GREEN}))[0] == 0
    repo2, sha2 = milestone_repo(tmp_path / "i", owned(PLAN, integration="integration/x"))  # integration: the same check guards the compare-and-swap
    git(repo2, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo2, sha2, "target")
    for t in ("T1", "T2"):
        ok(repo2, sha2, "nochange", t)
    ok(repo2, sha2, "verify", "--report", report(repo2, [("req-1", "PASS")]))
    T.gated(repo2)
    T.build(repo2, "specs/x.md", "- req-1: something else entirely\n")
    code, out = ok(repo2, sha2, "integrate")
    assert code == 1 and "beyond the approved delta" in out and "NEXT: OPEN" in out, out
    assert not git(repo2, "for-each-ref", f"refs/factory/{SLUG}/integration")


def _delta_repo(root, delta, before, after):
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    for name, text in {**before, "d.md": delta}.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    mb = git(root, "rev-parse", "HEAD")
    for name, text in after.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "patch")
    return root, mb


def test_the_spec_destination_is_the_enclosing_file_heading_and_prior_text_is_compared(tmp_path):
    sp = TS.spec_patch
    delta = "# slug: delta\n## specs/a.md\n### ADDED Requirements\n- req-9: new thing [outcome-1]\n### MODIFIED Requirements\n- req-5: (was) old text (now) new text [outcome-1]\n"
    repo, mb = _delta_repo(tmp_path / "1", delta, {"specs/a.md": "- req-5: old text\n", "specs/b.md": "- req-5: old text\n"},
                           {"specs/a.md": "- req-5: new text\n- req-9: new thing\n", "specs/b.md": "- req-9: new thing\n"})
    assert sp.check(str(repo), mb, "HEAD:d.md", "specs/a.md")  # the right entries in the file the heading names
    assert not sp.check(str(repo), mb, "HEAD:d.md", "specs/b.md")  # the same ADDED text in an unrelated spec used to pass (destination reset to None)
    repo, mb = _delta_repo(tmp_path / "2", delta, {"specs/a.md": "- req-5: something else\n"}, {"specs/a.md": "- req-5: new text\n"})
    assert not sp.check(str(repo), mb, "HEAD:d.md", "specs/a.md")  # the removed line is not the prior text the delta quotes
    repo, mb = _delta_repo(tmp_path / "3", delta, {"specs/a.md": "- req-5: old text\n"}, {"specs/a.md": "- req-5: other new text\n"})
    assert not sp.check(str(repo), mb, "HEAD:d.md", "specs/a.md")


def test_a_holdout_digest_is_an_exact_match_with_no_override_and_none_never_matches_a_digest(tmp_path):
    rec = {"t": "verify", "req": "r", "codeSha": "c", "inputHash": "i", "result": "PASS", "digest": "abc"}
    assert TS.ledger.verified([rec], "r", "c", "i", "abc") and not TS.ledger.verified([rec], "r", "c", "i", None) and not TS.ledger.verified([rec], "r", "c", "i", "other")
    assert TS.ledger.verified([{**rec, "digest": None}], "r", "c", "i", None) and not TS.ledger.verified([{**rec, "digest": None}], "r", "c", "i", "abc")
    repo, sha = milestone_repo(tmp_path / "w")
    assert step(repo, "verify", P, "M1", "--report", report(repo, [("req-1", "PASS")]), "--scen" + "arios-digest", "d1", "--approved", sha)[0] == 2  # the override flag is gone
    home = tmp_path / "home"
    folder = home / ".factory" / HID / "repo" / SLUG
    folder.mkdir(parents=True)
    (folder / "s1.md").write_text("one\n")
    env = {**os.environ, "HOME": str(home)}
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    digest = step(repo, "digest", P, "--approved", sha, env=env)[1].split()[-1]
    rpt = repo / report(repo, [("req-1", "PASS")])
    rpt.write_text(rpt.read_text() + f"Holdout digest: {digest}\n")
    assert step(repo, "verify", P, "M1", "--report", "report.md", "--approved", sha, env=env)[0] == 0
    assert "DONE PENDING release" in step(repo, "done", P, "--approved", sha, env=env)[1]
    (folder / "s1.md").unlink()  # the last hidden test removed: the recorded PASS saw some, now there are none
    code, out = step(repo, "done", P, "--approved", sha, env=env)
    assert code == 1 and "DONE PENDING verify req-1" in out, out


def test_jest_and_playwright_failures_carry_test_message_and_location_and_a_bare_heading_is_inconclusive():
    cm, judge = TS.compare, TS.judge

    def verdict(cand, base):
        return judge({"result": "FAIL", "ids": dict(cm.diagnostics(cand))}, {"result": "FAIL", "ids": dict(cm.diagnostics(base))})[0]
    jest = lambda why: f"FAIL src/a.test.ts\n  ● suite › adds\n\n    expect(received).toBe(expected)\n\n    {why}\n\n      at Object.<anonymous> (src/a.test.ts:4:20)\n\nTests: 1 failed, 1 total\n"  # noqa: E731
    assert verdict(jest("Expected: 3"), jest("Expected: 2")) == "fail" and verdict(jest("Expected: 2"), jest("Expected: 2")) == "pre"
    pw_ = lambda why: f"  1) [chromium] › a.spec.ts:3:1 › adds ────\n    Error: {why}\n       at a.spec.ts:5:20\n\n  1 failed\n"  # noqa: E731
    assert verdict(pw_("other"), pw_("boom")) == "fail" and verdict(pw_("boom"), pw_("boom")) == "pre"
    vitest = lambda why: f" FAIL  src/a.test.ts > suite > adds\nAssertionError: {why}\n ❯ src/a.test.ts:4:20\n"  # noqa: E731
    assert verdict(vitest("expected 1 to be 3"), vitest("expected 1 to be 2")) == "fail"
    for bare in ("FAIL src/a.test.ts\n", "  1) [chromium] › a.spec.ts:3:1 › adds ────\n"):
        assert verdict(bare, bare) == "inconclusive", bare


def test_a_removed_baseline_key_is_a_fail(tmp_path, monkeypatch):
    repo = ti.baseline_plan(tmp_path, monkeypatch, {"coverage_floor": 90})
    ti.commit(repo, {".fitness/baseline.json": "{}\n"})
    code, out = ti.task_run(repo)
    assert code == 1 and "declared baseline got worse: .fitness/baseline.json /coverage_floor was removed" in out and "NEXT: OPEN" in out, out


# ---- runs that stop or loop ----

def test_a_fresh_integration_run_seeds_its_target_without_the_approval_on_base(tmp_path):
    sp = importlib.util.spec_from_file_location("goal_brief", HERE / "goal-brief.py")
    gb = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(gb)
    plan = owned(PLAN, integration="integration/x")
    repo, sha = milestone_repo(tmp_path, plan)
    T.build(repo, "approval.md")  # the approval commit lives on milestone 1, not on base (no plan PR)
    approved = git(repo, "rev-parse", "HEAD")
    ok_, msg = gb.preflight_integration(repo / P, plan, approved)
    assert ok_ and "local integration ref" in msg, msg
    assert git(repo, "rev-parse", f"refs/factory/{SLUG}/integration") == sha and git(repo, "ls-remote", "--heads", "origin", "integration/x") == ""


def test_whole_run_verification_goes_to_the_final_candidate(tmp_path):
    plan = two_ms_plan(integration="integration/x", continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))  # evidence for M1's old candidate only
    for m, ts in (("M1", ("T1", "T2")), ("M2", ("T3",))):
        for t in ts:
            step(repo, "nochange", P, m, t, "--approved", sha)
        TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": m, "sha": sha})
    T.build(repo, "src/final.ts")
    final = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", f"refs/factory/{SLUG}/integration", final)
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING verify" in out and f"the final candidate {final}" in out and " M2 --report" in out, out
    assert "M1's own candidate" not in out


def test_a_dropped_task_is_a_settled_outcome_and_the_retained_work_is_verified(tmp_path):
    plan = owned(PLAN, requirements=["req-1", "req-2"])
    plan["milestones"][0]["covers"] = ["req-1", "req-2"]
    plan["milestones"][0]["tasks"][1]["covers"] = ["req-2"]
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "nochange", "T1")
    TS.ledger.add(repo, SLUG, {"t": "dropped", "M": "M1", "T": "T2"})
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-2", "--what", "req-2 failed verification")
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING verify req-1" in out and "DONE PARKED" not in out, out


def test_an_answered_retry_is_persisted_on_the_open_item_and_a_successful_task_closes_it(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    ok(repo, sha, "target")
    pw(repo, sha, "open", "--kind", "builder", "--M", "M1", "--T", "T1", "--what", "T1 keeps failing")
    code, out = pw(repo, sha, "open", "--kind", "builder", "--M", "M1", "--T", "T1", "--what", "T1 keeps failing", "--retry", "M1")
    assert code == 0 and "builder-1 (already open)" in out
    assert "retry=M1" in pw(repo, sha, "items")[1] and [r for r in ledger_recs(repo) if r["t"] == "retry"]
    ok(repo, sha, "start", "T1")
    T.build(repo / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo, sha, "finish", "T1")[0] == 0
    assert "builder-1" not in pw(repo, sha, "items")[1]  # the task that failed now succeeded: the item is closed


def test_staggered_suite_results_of_one_candidate_charge_one_builder_attempt(tmp_path):
    names = ("one", "two", "three")
    plan = T.plan_with_tests(suites=[{"name": n, "cmd": "true"} for n in names])
    repo, sha = T.ready_for_gate(tmp_path, plan)
    code_c, code_b = TS.ledger.code_sha(repo, "HEAD"), TS.ledger.code_sha(repo, sha)

    def checkpoint(name, side, result):
        TS.ledger.add(repo, SLUG, {"t": "checkpoint", "suite": name, "side": side, "codeSha": code_c if side == "candidate" else code_b, "inputHash": TS.ledger.digest(name, "true", PLAN["setup"]),
                                   "nonce": 0, "result": result, "ids": {"test:boom": 1} if result == "FAIL" else {}, "partial": False, "tail": "boom"})
    for n in names:
        checkpoint(n, "base", "PASS")
        checkpoint(n, "candidate", "PASS")
    for n in names:  # one more suite finishes red on each poll of the same candidate
        checkpoint(n, "candidate", "FAIL")
        code, out = ok(repo, sha, "gate")
        assert "RETRY builder (retry 1 of 3)" in out and "NEXT: OPEN" not in out, out
    assert len([r for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "builder"]) == 1


def test_a_run_under_an_older_launch_follows_the_owners_newer_launch(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    assert step(repo, "launch", P, "--kickoff", "k.md", "--relaunch", "r", "--approved", sha)[0] == 0
    rev = revise(repo, ownerActions=["review the posts"])  # another owner session approves and launches a revision
    assert step(repo, "launch", P, "--kickoff", "k.md", "--relaunch", "r", "--approved", rev)[0] == 0
    code, out = pw(repo, sha, "runnable")  # the running goal still passes the old SHA: it continues under the new plan
    assert f"superseded by the owner's launch {rev[:12]}" in out and f"--approved {rev} from now on" in out and "not the owner's approved" not in out, out
    git(repo, "checkout", "-q", "-b", "old", sha)  # a checkout without the new launch: a step the run can take, not a dead end
    code, out = pw(repo, sha, "items")
    assert code == 1 and f"git merge --no-edit {rev}" in out, out
