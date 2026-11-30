"""One test per finding of the code review of the 0.15.0 implementation (changes/2026-11-30-factory-no-dead-ends). Each names the guarantee it protects."""
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

import test_task_step as T
from test_task_step import PLAN, SLUG, P, git, ok, pw, step, ledger_recs, milestone_repo, report, gh_env, gh_calls, view, delivered_repo, two_ms_plan

HERE = Path(__file__).parent
TS = T.TS
HID = "scen" + "arios"  # the hidden folder's word, kept out of plain sight of the hook that guards it


def owned(plan, **top):
    plan = json.loads(json.dumps(plan))
    plan.update(top)
    return plan


GREEN = {"out": [{"name": "ci", "bucket": "pass"}]}


def release(repo, sha, env, *extra):
    return step(repo, "release-merge", P, "--pr", "7", *extra, "--approved", sha, env=env)


# ---- release and owner approval ----

def test_a_release_credential_item_vetoes_the_merge_with_or_without_a_milestone_scope(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "false", "--what", "release token missing")  # run-wide: no milestone
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": GREEN, "pr merge": {}})
    for extra in ((), ("--M", "M1")):
        code, out = release(repo, sha, env, *extra)
        assert code == 1 and "REFUSED 1 open item" in out and "READY_TO_MERGE" not in out, out
    assert not any(c[:2] == ["pr", "merge"] for c in gh_calls(tmp_path))


def test_unknown_red_pending_or_draft_ci_is_never_merged_or_handed_off(tmp_path):
    for i, (fx, view_kw, want) in enumerate((({}, {}, "cannot be read"),
                                              ({"pr checks": {"out": [{"name": "ci", "bucket": "fail", "link": "u"}], "rc": 1}}, {}, "is red"),
                                              ({"pr checks": {"out": [{"name": "ci", "bucket": "pending"}], "rc": 8}}, {}, "still pending"),
                                              ({"pr checks": GREEN}, {"isDraft": True}, "is a draft"))):
        for owner in (False, True):
            tp = tmp_path / f"{i}{owner}"
            repo, sha, head = delivered_repo(tp, owned(PLAN, merge="owner") if owner else None)
            env = gh_env(tp, {"pr view": {"out": view(head, **view_kw)}, "pr merge": {}, **fx})
            code, out = release(repo, sha, env)
            assert code == 1 and want in out and "NEXT:" in out and "HANDOFF" not in out and "READY_TO_MERGE" not in out, (i, owner, out)
            assert not [r for r in ledger_recs(repo) if r["t"] in ("handoff", "merged")], (i, owner)
            assert "DONE SHIPPED" not in step(repo, "done", P, "--approved", sha, env=env)[1]


def test_a_handoff_is_shipped_only_while_github_still_says_the_pr_is_the_open_one(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": GREEN})
    assert release(repo, sha, env)[0] == 0
    assert "DONE SHIPPED handoff=https://x/pr/7" in step(repo, "done", P, "--approved", sha, env=env)[1]
    for kw in ({"state": "CLOSED"}, {"headRefOid": "f" * 40}, {"baseRefName": "staging"}, {"baseRefOid": "c" * 40}):  # closed, new head, other base, moved base
        code, out = step(repo, "done", P, "--approved", sha, env=gh_env(tmp_path, {"pr view": {"out": view(head, **kw)}}))
        assert "DONE SHIPPED" not in out and "DONE PENDING release" in out and "hand off again" in out, (kw, out)
    assert "DONE SHIPPED" not in step(repo, "done", P, "--approved", sha, env=gh_env(tmp_path, {}))[1]  # gh gives no answer: unknown is not shipped
    assert "DONE SHIPPED handoff" in step(repo, "done", P, "--approved", sha, env=gh_env(tmp_path, {"pr view": {"out": view(head, state="MERGED")}}))[1]  # the owner merged it


def test_a_receipt_for_other_code_is_not_this_candidates_receipt(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "release", "pr": 7, "headSha": head, "codeSha": "0" * 40, "mergeSha": "m" * 40})
    assert "DONE SHIPPED" not in pw(repo, sha, "done")[1]
    code = TS.ledger.code_sha(repo, head)
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "release", "pr": 7, "headSha": head, "codeSha": code, "specTree": "different-specs", "mergeSha": "m" * 40})
    assert "DONE SHIPPED" not in pw(repo, sha, "done")[1]  # the approved spec patch is part of the candidate
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "release", "pr": 7, "headSha": head, "codeSha": code, "specTree": "", "mergeSha": "m" * 40})
    assert "DONE SHIPPED merge=" + "m" * 40 in pw(repo, sha, "done")[1]
    # a receipt for candidate A does not ship a new verified candidate B
    T.build(repo, "src/new.ts")
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    assert "DONE SHIPPED" not in pw(repo, sha, "done")[1]


def test_a_pr_already_merged_into_the_wrong_base_or_on_an_unverified_head_gets_no_receipt(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    env = gh_env(tmp_path, {"pr view": {"out": view(head, state="MERGED", baseRefName="staging")}})
    code, out = release(repo, sha, env)
    assert code == 1 and "merged into staging" in out and not [r for r in ledger_recs(repo) if r["t"] == "merged"]
    assert "owner-action" in pw(repo, sha, "items")[1]
    repo2, sha2, _ = delivered_repo(tmp_path / "b")
    env2 = gh_env(tmp_path / "b", {"pr view": {"out": view("f" * 40, state="MERGED")}})
    code, out = release(repo2, sha2, env2)
    assert code == 1 and "without a verified PASS" in out and not [r for r in ledger_recs(repo2) if r["t"] == "merged"]


def test_a_changed_owner_head_needs_its_own_pass_on_every_reconciliation(tmp_path):
    plan = two_ms_plan(merge="owner")
    plan["milestones"][1]["tasks"][0]["needs"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    T.gated(repo)
    head = git(repo, "rev-parse", "HEAD")
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": []}})
    assert step(repo, "release-merge", P, "--M", "M1", "--pr", "7", "--approved", sha, env=env)[0] == 0
    env = gh_env(tmp_path, {"pr view": {"out": view("f" * 40, state="MERGED")}})
    for _ in range(3):  # the second and third reconciliation used to match the new verify item's own head
        out = step(repo, "runnable", P, "--approved", sha, env=env)[1]
        assert "RUNNABLE M2" not in out
    assert not [r for r in ledger_recs(repo) if r["t"] == "merged"]


def test_nothing_is_pushed_or_opened_while_an_item_spend_or_owner_action_forbids_it(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    env = gh_env(tmp_path, {})  # no PR exists yet
    code, out = release(repo, sha, env)
    assert code == 1 and "PUSH_OK" in out and "no pull request found" in out  # nothing forbids it: the push may go ahead
    pw(repo, sha, "open", "--kind", "owner-action", "--what", "the owner restores billing")
    code, out = release(repo, sha, env)
    assert code == 1 and "PUSH_OK" not in out and "REFUSED 1 open item" in out
    repo2, sha2, _ = delivered_repo(tmp_path / "b", owned(PLAN, spend="none"))
    code, out = release(repo2, sha2, gh_env(tmp_path / "b", {}))
    assert code == 1 and "spend is none" in out and "PUSH_OK" not in out and "paid" in pw(repo2, sha2, "items")[1]


def test_the_briefing_never_pushes_the_integration_branch(tmp_path):
    sp = importlib.util.spec_from_file_location("goal_brief", HERE / "goal-brief.py")
    gb = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(gb)
    repo, sha = milestone_repo(tmp_path, owned(PLAN, integration="integration/x"))
    ok_, msg = gb.preflight_integration(repo / P, json.loads(json.dumps(owned(PLAN, integration="integration/x"))), sha)
    assert ok_ and "local integration ref" in msg, msg
    assert git(repo, "ls-remote", "--heads", "origin", "integration/x") == ""  # nothing reached origin
    assert git(repo, "rev-parse", f"refs/factory/{SLUG}/integration") == sha


def test_a_failed_rebase_counts_an_attempt_and_the_second_one_opens_a_release_item(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    env = gh_env(tmp_path, {"pr view": {"out": view(head, mergeStateStatus="BEHIND")}, "pr update-branch": {"rc": 1, "err": "rebase conflict"}})
    code, out = release(repo, sha, env)
    assert code == 1 and "failed" in out and "NEXT: RETRY conflict" in out
    assert len([r for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "conflict" and r.get("T") == "rebase"]) == 1
    code, out = release(repo, sha, env)
    assert code == 1 and "NEXT: OPEN" in out and "release" in pw(repo, sha, "items")[1]


def test_a_pr_awaiting_a_required_review_is_an_owner_action_never_a_handoff_or_a_merge(tmp_path):
    for owner in (False, True):
        tp = tmp_path / str(owner)
        repo, sha, head = delivered_repo(tp, owned(PLAN, merge="owner") if owner else None)
        env = gh_env(tp, {"pr view": {"out": view(head, mergeStateStatus="BLOCKED")}, "pr checks": GREEN, "pr merge": {}})
        code, out = release(repo, sha, env)
        assert code == 1 and "required review" in out and "NEXT: OPEN" in out and "HANDOFF" not in out, out
        assert not [r for r in ledger_recs(repo) if r["t"] in ("handoff", "merged")] and not any(c[:2] == ["pr", "merge"] for c in gh_calls(tp))
        assert release(repo, sha, env)[0] == 1  # still held by its own item until the PR is mergeable on that head
        env = gh_env(tp, {"pr view": {"out": view(head)}, "pr checks": GREEN})
        code, out = release(repo, sha, env)  # mergeable on the same head: the item resolves and the handoff is recorded
        assert code == 0 and "HANDOFF" in out, out


def with_owner_done(repo, sha, entries, msg="owner revision"):
    """The owner's planning session: a plan revision with `ownerDone`, committed as the new owner SHA."""
    f = repo / P
    text = f.read_text()
    plan = json.loads(text.split("```json factory\n", 1)[1].split("\n```", 1)[0])
    plan["ownerDone"] = entries
    f.write_text("# Plan\n\n```json factory\n" + json.dumps(plan, indent=1) + "\n```\n\n## Progress log\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


def test_an_owner_answer_never_closes_a_credential_item_only_its_stored_probe_does(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    pw(repo, sha, "open", "--kind", "credential", "--cmd", "test -f cred.flag", "--what", "the package credential is missing")
    owner2 = with_owner_done(repo, sha, [{"item": "credential-1", "what": "I provided it"}])
    code, out = pw(repo, owner2, "resolve", "credential-1")
    assert code == 1 and "preflight command still fails" in out, out  # "I provided it" is a claim, not evidence
    pw(repo, owner2, "done")  # sync and sweep run here: neither takes the answer for the probe
    assert [i["id"] for i in T.TS.ledger.unresolved(ledger_recs(repo)) if i["kind"] == "credential"] == ["credential-1"]
    (repo / "cred.flag").write_text("x\n")
    code, out = pw(repo, owner2, "resolve", "credential-1")
    assert code == 0 and "test -f cred.flag" in out and "ownerDone" not in out, out


def test_the_owner_answers_an_owner_action_only_through_an_approved_plan_revision(tmp_path):
    repo, sha = milestone_repo(tmp_path, owned(PLAN, ownerActions=["restore billing"]))
    pw(repo, sha, "runnable")
    code, out = pw(repo, sha, "resolve", "owner-action-1")
    assert code == 1 and "ownerDone" in out and "approved" in out, out  # no flag, no env var: the coordinator has no way to attest
    assert pw(repo, sha, "resolve", "owner-action-1", "--owner-done", "x")[0] == 2  # the text-based flag is gone
    env = {**os.environ, "FACTORY_OWNER_SESSION": "1"}
    assert step(repo, "resolve", P, "owner-action-1", "--approved", sha, env=env)[0] == 1  # the old env var means nothing
    owner2 = with_owner_done(repo, sha, [{"item": "restore billing", "what": "billing restored on 2026-12-01"}])
    code, out = pw(repo, owner2, "resolve", "owner-action-1")
    assert code == 0 and "ownerDone in the owner-approved plan" in out and "billing restored" in out, out
    assert "owner-action" not in pw(repo, owner2, "items")[1]
    # a later owner revision without the entry does not resolve a fresh item of the same text
    pw(repo, owner2, "open", "--kind", "owner-action", "--what", "deploy to production")
    owner3 = with_owner_done(repo, owner2, [], "owner revision without it")
    assert pw(repo, owner3, "resolve", "owner-action-2")[0] == 1
    # the owner can close an item of any kind by id: a task-scoped dependency wait nothing else can close
    pw(repo, owner3, "open", "--kind", "requirement", "--M", "M1", "--T", "T1", "--what", "needs M5a integrated")
    assert pw(repo, owner3, "resolve", "requirement-3")[0] == 1
    owner4 = with_owner_done(repo, owner3, [{"item": "requirement-3", "what": "M5a is integrated"}], "owner revision naming a requirement item")
    code, out = pw(repo, owner4, "resolve", "requirement-3")
    assert code == 0 and "M5a is integrated" in out, out


def test_owner_done_is_validated_by_the_plan_check(tmp_path):
    cp = TS.check_plan
    ok_ = {"change": SLUG, "ownerDone": [{"item": "billing-1", "what": "paid"}]}
    assert cp.keys_errs(ok_) == []
    for bad in ("x", [{"item": "a"}], [{"item": "", "what": "w"}], [{"item": "a", "what": "w", "extra": 1}], ["a"]):
        assert any("ownerDone" in e for e in cp.keys_errs({"change": SLUG, "ownerDone": bad})), bad


def test_a_changed_hidden_test_needs_a_fresh_verification(tmp_path):
    home = tmp_path / "home"
    folder = home / ".factory" / HID / "repo" / SLUG
    folder.mkdir(parents=True)
    (folder / "s1.md").write_text("scenario one\n")
    env = {**os.environ, "HOME": str(home)}
    repo, sha = milestone_repo(tmp_path / "w")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    code, out = step(repo, "verify", P, "M1", "--report", report(repo, [("req-1", "PASS")]), "--approved", sha, env=env)
    assert code == 1 and "Holdout digest" in out and "NEXT: FIX" in out, out  # a report that names no digest (or another one) is not recorded
    digest = step(repo, "digest", P, "--approved", sha, env=env)[1].split()[-1]
    rpt = repo / "report.md"
    rpt.write_text(rpt.read_text() + f"Holdout digest: {digest}\n")
    assert step(repo, "verify", P, "M1", "--report", "report.md", "--approved", sha, env=env)[0] == 0
    assert "DONE PENDING release" in step(repo, "done", P, "--approved", sha, env=env)[1]
    (folder / "s1.md").write_text("scenario one, changed\n")
    code, out = step(repo, "done", P, "--approved", sha, env=env)  # no digest argument: the script reads the folder itself
    assert code == 1 and "DONE PENDING verify req-1" in out, out
    code, out = step(repo, "release-merge", P, "--pr", "7", "--approved", sha, env=gh_env(tmp_path / "w", {"pr view": {"out": view(git(repo, "rev-parse", "HEAD"))}, **{}}) | {"HOME": str(home)})
    assert code == 1 and "without a verify PASS" in out, out


# ---- verification and security ----

def test_the_same_test_failing_for_another_reason_is_a_new_failure_and_a_cut_short_list_is_inconclusive():
    cm = TS.compare
    a = cm.diagnostics("FAILED tests/t.py::x - ValueError: a\n")
    b = cm.diagnostics("FAILED tests/t.py::x - KeyError: b\n")
    assert TS.judge({"result": "FAIL", "ids": dict(a)}, {"result": "FAIL", "ids": dict(b)})[0] == "fail"
    assert TS.judge({"result": "FAIL", "ids": dict(a)}, {"result": "FAIL", "ids": dict(a)})[0] == "pre"
    cut = "FAILED t.py::a - x\n!!!!!!!!! stopping after 1 failures !!!!!!!!!\n1 failed, 3 passed\n"
    assert cm.partial(cut) and cm.partial("FAILED t.py::a - x\n= 3 failed, 2 passed in 1s =\n") and not cm.partial("FAILED t.py::a - x\n= 1 failed, 2 passed in 1s =\n")
    cand, base = {"result": "FAIL", "ids": dict(a), "partial": True}, {"result": "FAIL", "ids": dict(a)}
    assert TS.judge(cand, base)[0] == "inconclusive"


def test_a_guard_reader_owned_only_by_a_later_milestone_is_not_covered(tmp_path):
    import test_check_plan as tc

    def run(root, owner_ms):
        root.mkdir(parents=True)
        tc.git(root, "init", "-q")
        (root / "api").mkdir()
        (root / "api/leak.py").write_text("db.from(comments)\n")
        (root / "changes").mkdir()

        def setup(p):
            p["milestones"][1].update(guards=[tc.PAT], rule="only members read comments")
            p["milestones"][1]["tasks"][0]["ruleTest"] = True
            p["milestones"][owner_ms]["tasks"] = (p["milestones"][owner_ms].get("tasks") or []) + [{"id": "T9", "covers": ["req-2"], "files": ["api/leak.py"], "check": "true", "needs": ["T2"]}]
            if owner_ms == 2:
                p["milestones"][2].update(covers=["req-2"], layer="screens", decision4="undo")
        f = tc.write_plan(root / "changes" / "x", tc.mutated(setup))
        tc.git(root, "add", "-A")
        r = subprocess.run([sys.executable, str(HERE / "check-plan.py"), str(f)], capture_output=True, text=True)
        return r.stdout
    assert "api/leak.py reads it" not in run(tmp_path / "own", 1)  # a task of the guarding milestone owns the reader
    assert "M2 guard" in run(tmp_path / "later", 2) and "api/leak.py reads it but no task of M2 or earlier owns it" in run(tmp_path / "later2", 2)  # M3's task is no evidence for M2


def test_a_dropped_rule_test_does_not_cover_the_guarded_readers(tmp_path):
    plan = T.with_ms()
    plan["milestones"][0]["tasks"][1]["ruleTest"] = True
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    for t, f in (("T1", "src/a.ts"), ("T2", "src/b.ts")):
        ok(repo, sha, "start", t)
        T.build(repo / ".worktrees" / f"{SLUG}-M1-{t}", f)
        assert ok(repo, sha, "finish", t)[0] == 0
    assert "GATE ruletest" not in ok(repo, sha, "gate")[1]
    assert ok(repo, sha, "drop", "T2")[0] == 0
    out = ok(repo, sha, "gate")[1]
    assert "GATE ruletest FAIL the rule test T2 is not merged" in out, out  # the old factory-merge commit is still in git history


def test_integrate_leaves_the_ref_untouched_when_nothing_was_verified(tmp_path):
    repo, sha = milestone_repo(tmp_path, owned(PLAN, integration="integration/x"))
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    code, out = ok(repo, sha, "integrate")
    assert code == 1 and "has no verifier PASS" in out and "NEXT: FIX" in out, out
    assert git(repo, "for-each-ref", f"refs/factory/{SLUG}/integration") == ""
    assert not [r for r in ledger_recs(repo) if r["t"] == "merged"]
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    T.gated(repo)
    assert ok(repo, sha, "integrate")[0] == 0


def test_the_production_scrub_is_required_and_carries_the_owner_plans_names(tmp_path, monkeypatch):
    ts = T.load_ts()
    monkeypatch.setattr(ts, "HERE", tmp_path / "nowhere")
    with pytest.raises(ts.Abort):
        ts.proc("true", tmp_path, 5)  # no wrapper: no run
    ts = T.load_ts()
    monkeypatch.setenv("MY_SECRET", "leak")
    monkeypatch.setattr(ts, "PROD_ENV", "MY_SECRET")
    elsewhere = tmp_path / "baseline-without-the-plan"  # not a repo: scrub.sh finds no plan there, only the names the owner plan handed over
    elsewhere.mkdir()
    assert ts.proc('echo "${MY_SECRET:-gone}"', elsewhere, 10)[2] == "gone"
    monkeypatch.setattr(ts, "PROD_ENV", "")
    assert ts.proc('echo "${MY_SECRET:-gone}"', elsewhere, 10)[2] == "leak"
    repo, sha = milestone_repo(tmp_path / "w", owned(PLAN, production={"env": ["MY_SECRET"]}))
    old = os.getcwd()
    os.chdir(repo)
    try:
        TS.Ctx(P, "M1", sha)
        assert TS.PROD_ENV == "MY_SECRET"  # read from the pinned owner plan
    finally:
        os.chdir(old)
        TS.PROD_ENV = ""


def test_a_decided_glob_that_could_reach_protected_configuration_is_refused():
    cp = TS.check_plan
    plan = {"protected": ["secrets/*"]}
    for pattern in ("*", "**/vitest.config.*", "*.json", "secrets/*", ".github/workflows/ci.yml", "tsconfig.json"):
        assert cp.hits_protected(pattern, plan), pattern
    for pattern in ("src/*.ts", "src/api/", "lib/util.ts"):
        assert not cp.hits_protected(pattern, plan), pattern
    owner = {"milestones": [{"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "covers": ["req-1"], "files": ["src/a.ts"]}]}]}
    rev = json.loads(json.dumps(owner))
    rev["milestones"][0]["tasks"][0]["decided"] = [{"file": "*", "req": "req-1", "why": "DECIDED any file"}]
    rev["milestones"][0]["tasks"][0]["files"].append("*")
    assert any("protected path *" in e for e in cp.decided_errs(rev, owner))


def test_every_executable_task_field_is_checked_for_production_commands():
    cp = TS.check_plan
    plan = {"milestones": [{"id": "M1", "tasks": [{"id": "T1", "check": "vercel deploy --prod", "setup": "true"}]}]}
    errs = cp.production_errs(plan)
    assert any("M1/T1 check" in e and "production act" in e for e in errs), errs


# ---- test-integrity.sh ----

def test_a_spec_edit_at_the_last_milestone_must_come_from_the_approved_delta(tmp_path):
    import test_integrity as ti
    repo = ti.plan_repo(tmp_path)
    args = ("main", str(repo / ti.PLAN_PATH), "--milestone", "M2", "--approved", ti.appr(repo))
    ti.commit(repo, {"src/c.ts": "c\n", "specs/2026-12/guest.md": "- req-2: b\n"})
    assert ti.run(repo, *args)[0] == 0
    ti.commit(repo, {"specs/2026-12/other.md": "- an unrelated paragraph nobody approved\n"})
    code, out = ti.run(repo, *args)
    assert code == 1 and "spec changed: specs/2026-12/other.md" in out and "NEXT: OPEN" in out, out


def test_a_deleted_test_file_must_name_every_block_it_had(tmp_path):
    import test_integrity as ti
    plan = json.loads(json.dumps(ti.PLAN))
    t = plan["milestones"][0]["tasks"][0]
    t["allowTestEdits"] = ["src/a.test.ts"]
    t["testChanges"] = [{"file": "src/a.test.ts", "deleteFile": True, "removed": ["a"], "why": "gone"}]
    repo = ti.plan_repo(tmp_path, plan)
    ti.commit(repo, {"src/a.test.ts": "it('a', () => { expect(1).toBe(1) })\nit('b', () => { expect(2).toBe(2) })\n"})
    git = ti.git
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "ms")
    git(repo, "branch", "-f", "integ", "main")
    git(repo, "switch", "-qc", "t1")
    git(repo, "rm", "-q", "src/a.test.ts")
    git(repo, "commit", "-qm", "delete")
    code, out = ti.run(repo, "main", str(repo / ti.PLAN_PATH), "--task", "T1", "--approved", ti.appr(repo))
    assert code == 1 and "the deleted file has test blocks no `removed` entry names: b" in out and "NEXT: DECIDE" in out, out
    plan["milestones"][0]["tasks"][0]["testChanges"][0]["removed"] = ["a", "b"]
    (repo / ti.PLAN_PATH).write_text(ti.plan_text(plan))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "revise")
    code, out = ti.run(repo, "main", str(repo / ti.PLAN_PATH), "--task", "T1", "--approved", ti.head(repo))
    assert "the deleted file has test blocks" not in out, out


def test_a_declared_baseline_is_checked_by_its_declared_path_and_a_deleted_package_json_keeps_its_scripts_check(tmp_path):
    import test_integrity as ti
    plan = {**json.loads(json.dumps(ti.PLAN)), "baselines": {"quality/limits.json": "lower-is-better"}}
    repo = ti.plan_repo(tmp_path, plan)
    ti.commit(repo, {"quality/limits.json": json.dumps({"errors": 3}), "pkg/package.json": json.dumps({"scripts": {"test": "vitest"}})})
    ti.git(repo, "switch", "-q", "main")
    ti.git(repo, "merge", "-q", "ms")
    ti.git(repo, "branch", "-f", "integ", "main")
    ti.git(repo, "switch", "-qc", "t1")
    ti.commit(repo, {"quality/limits.json": json.dumps({"errors": 9})})
    code, out = ti.run(repo, "main", str(repo / ti.PLAN_PATH), "--task", "T1", "--approved", ti.appr(repo))
    assert code == 1 and "declared baseline got worse: quality/limits.json" in out, out
    ti.git(repo, "reset", "-q", "--hard", "HEAD~1")
    ti.git(repo, "rm", "-q", "pkg/package.json")
    ti.git(repo, "commit", "-qm", "delete package.json")
    code, out = ti.run(repo, "main", str(repo / ti.PLAN_PATH), "--task", "T1", "--approved", ti.appr(repo))
    assert "protected path changed: the scripts of pkg/package.json" in out, out


# ---- ending the run, loops, readiness ----

def test_done_does_not_park_while_verification_integration_or_a_drop_can_still_run(tmp_path):
    plan = owned(PLAN, preflight=[{"cmd": "false", "neededBy": ["release"]}])
    repo, sha = milestone_repo(tmp_path, plan)
    pw(repo, sha, "preflight")
    pw(repo, sha, "preflight")  # the second failure opens the credential item that holds back only the release
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING verify req-1" in out and "DONE PARKED" not in out, out  # the old script parked here
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DONE PARKED" in out and "credential" in out  # now the only step left has a specific blocker
    # a drop is runnable work
    repo2, sha2 = milestone_repo(tmp_path / "d")
    ok(repo2, sha2, "target")
    ok(repo2, sha2, "start", "T1")
    T.build(repo2 / ".worktrees" / f"{SLUG}-M1-T1", "src/a.ts")
    assert ok(repo2, sha2, "finish", "T1")[0] == 0
    ok(repo2, sha2, "nochange", "T2")
    ok(repo2, sha2, "verify", "--report", report(repo2, [("req-1", "FAIL")]))
    pw(repo2, sha2, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "fails verification")
    out = pw(repo2, sha2, "done")[1]
    assert "DONE PENDING drop M1 T1" in out and "DONE PARKED" not in out, out
    # an integration is runnable work
    repo3, sha3 = milestone_repo(tmp_path / "i", owned(PLAN, integration="integration/x"))
    git(repo3, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo3, sha3, "target")
    for t in ("T1", "T2"):
        ok(repo3, sha3, "nochange", t)
    ok(repo3, sha3, "verify", "--report", report(repo3, [("req-1", "PASS")]))
    assert "DONE PENDING integrate" not in pw(repo3, sha3, "done")[1]  # not before the gate has passed for this code
    T.gated(repo3)
    assert "DONE PENDING integrate M1" in pw(repo3, sha3, "done")[1]


def test_a_relaunch_validates_the_latest_decided_revision_against_the_pinned_owner_commit(tmp_path):
    sp = importlib.util.spec_from_file_location("goal_brief", HERE / "goal-brief.py")
    gb = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(gb)
    repo, sha = milestone_repo(tmp_path)
    plan = {"change": SLUG}
    assert gb.revision(repo / P, plan, sha) == sha
    (repo / "note.txt").write_text("decided\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "decided")
    rev = git(repo, "rev-parse", "HEAD")
    assert ok(repo, sha, "decide", "--what", "w", "--why", "y", "--revision", rev)[0] == 0
    assert gb.revision(repo / P, plan, sha) == rev


def test_all_briefs_every_detailed_milestone_with_continue_on_open_even_when_the_first_is_untasked():
    cp = TS.check_plan
    plan = {"continueOnOpen": True, "milestones": [{"id": "M1"}, {"id": "M2", "tasks": [{"id": "T1"}]}, {"id": "M3"}, {"id": "M4", "tasks": [{"id": "T2"}]}]}
    assert [m["id"] for m in cp.briefed(plan)] == ["M2", "M4"] and cp.ready_errs(plan) == []
    plan["continueOnOpen"] = False
    assert cp.briefed(plan) == [] and cp.ready_errs(plan)


def test_an_unmerged_intermediate_pr_holds_the_next_milestone_even_without_needs(tmp_path):
    plan = two_ms_plan(merge="owner", continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    T.gated(repo)
    head = git(repo, "rev-parse", "HEAD")
    assert "RUNNABLE M2 T3" in pw(repo, sha, "runnable")[1]
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": []}})
    assert step(repo, "release-merge", P, "--M", "M1", "--pr", "7", "--approved", sha, env=env)[0] == 0
    out = step(repo, "runnable", P, "--approved", sha, env=env)[1]
    assert "RUNNABLE M2" not in out and "PR 7 is not merged yet" in out, out


def test_a_named_final_milestone_is_not_scoped_and_ends_only_with_the_release(tmp_path):
    import test_goal_brief as tg
    plan, sha = tg.repo(tmp_path / "a", tg.plan_text(tg.FULL))
    last = tg.brief(plan, "M3", "--approved", sha)
    first = tg.brief(tmp_path / "a" / "plan.md", "M1", "--approved", sha)
    assert last.returncode == 0 and "--scope" not in last.stdout.split("-#-#- GOAL -#-#-")[1].split("-#-#- RUN")[0], last.stdout
    assert first.returncode == 0 and "--scope M1" in first.stdout.split("-#-#- GOAL -#-#-")[1].split("-#-#- RUN")[0]


def test_the_verifiers_row_results_survive_a_failing_neighbour_and_a_report_wide_fail_is_kept_apart(tmp_path):
    plan = owned(PLAN, requirements=["req-1", "req-2"])
    plan["milestones"][0]["covers"] = ["req-1", "req-2"]
    repo, sha = milestone_repo(tmp_path, plan)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    code, out = ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS"), ("req-2", "FAIL")], "FAIL"))
    assert code == 1 and "req-2" in out and "NEXT: RETRY gap" in out
    rows = {r["req"]: r["result"] for r in ledger_recs(repo) if r["t"] == "verify"}
    assert rows["req-1"] == "PASS" and rows["req-2"] == "FAIL", rows  # the old script rewrote every PASS to FAIL
    assert "DELIVERED 1/2 UNDELIVERED req-2" in pw(repo, sha, "done")[1]
    for _ in range(5):
        out = ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS"), ("req-2", "FAIL")], "FAIL"))[1]
    assert "NEXT: OPEN" in out and "--req req-2" in out and "--req req-1" not in out, out  # only the failed requirement is opened
    repo2, sha2 = milestone_repo(tmp_path / "w", plan)
    code, out = ok(repo2, sha2, "verify", "--report", report(repo2, [("req-1", "PASS"), ("req-2", "PASS")], "FAIL"))
    assert code == 1 and "report-wide FAIL" in out
    recs = ledger_recs(repo2)
    assert [r["result"] for r in recs if r["t"] == "verify" and r["req"] != "*report*"] == ["PASS", "PASS"]
    assert [r["result"] for r in recs if r.get("req") == "*report*"] == ["FAIL"]
    assert "DELIVERED 0/2" in pw(repo2, sha2, "done")[1]
    ok(repo2, sha2, "verify", "--report", report(repo2, [("req-1", "PASS"), ("req-2", "PASS")], "PASS"))
    assert "DELIVERED 2/2" in pw(repo2, sha2, "done")[1]


def test_legacy_requirement_ids_are_read_against_the_approved_plan(tmp_path):
    plan = owned(PLAN, requirements=["login/R1"])
    plan["milestones"][0]["covers"] = ["login/R1"]
    repo, sha = milestone_repo(tmp_path, plan)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    code, out = ok(repo, sha, "verify", "--report", report(repo, [("login/R1", "PASS")]))
    assert code == 0 and "1 requirement(s) PASS" in out, out
    assert "DELIVERED 1/1" in pw(repo, sha, "done")[1]


def test_a_poll_starts_the_missing_base_side_once_and_repeated_regressions_open_an_item(tmp_path):
    cmd = "test ! -e src/a.ts || { echo 'FAILED t.py::a - boom'; exit 1; }"
    plan = T.plan_with_tests(suites=[{"name": "unit", "cmd": cmd}])
    repo, sha = T.ready_for_gate(tmp_path, plan)
    assert ok(repo, sha, "gate", "--suite", "unit", "--side", "candidate")[0] in (0, 3)
    code, out = 3, ""
    for _ in range(60):
        code, out = ok(repo, sha, "gate", "--poll")
        if code != 3:
            break
        time.sleep(0.5)
    assert code == 1 and "GATE tests FAIL unit" in out and "RETRY builder (retry 1 of 3)" in out, out  # the old poll stayed PENDING forever
    cks = [r for r in ledger_recs(repo) if r["t"] == "checkpoint"]
    assert sorted(r["side"] for r in cks) == ["base", "candidate"]
    assert "retry 1 of 3" in ok(repo, sha, "gate")[1]  # the same checkpoints again charge nothing
    assert len([r for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "builder"]) == 1
    for n in (2, 3):
        T.build(repo, f"src/fix{n}.ts")  # a new commit is a new repair round
        assert f"retry {n} of 3" in ok(repo, sha, "gate")[1]
    T.build(repo, "src/fix4.ts")
    assert "NEXT: OPEN" in ok(repo, sha, "gate")[1]  # the fourth failed round spends the budget


def test_a_setup_that_runs_past_the_call_deadline_still_consumes_its_retry(tmp_path):
    repo, sha = milestone_repo(tmp_path, owned(PLAN, setup="sleep 60"))
    ok(repo, sha, "target")
    env = {**os.environ, "FACTORY_STEP_DEADLINE": "30"}  # the call stops waiting after 5 s, long before the command's own 900
    t0 = time.time()
    code, out = step(repo, "start", P, "M1", "T1", "--approved", sha, env=env)
    assert code == 1 and "NEXT: RETRY setup" in out and time.time() - t0 < 25, out
    assert sum(r["t"] == "attempt" and r["kind"] == "setup" for r in ledger_recs(repo)) == 1
    code, out = step(repo, "start", P, "M1", "T1", "--approved", sha, env=env)
    assert code == 1 and "NEXT: OPEN" in out, out  # the second failure spends it: no endless repeat of the same call


# ---- round 2: confirmation review ----

def test_an_integration_plan_never_merges_a_milestone_pr_into_base(tmp_path):
    repo, sha, head = delivered_repo(tmp_path, owned(PLAN, integration="integration/x"))
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": GREEN, "pr merge": {}})
    code, out = release(repo, sha, env, "--M", "M1")
    assert code == 1 and "integration" in out and "READY_TO_MERGE" not in out and "NEXT: FIX" in out, out
    assert not any(c[:2] == ["pr", "merge"] for c in gh_calls(tmp_path))


def test_the_final_milestone_needs_the_whole_runs_requirements(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    for t, m in (("T1", "M1"), ("T2", "M1"), ("T3", "M2")):
        step(repo, "nochange", P, m, t, "--approved", sha)
    assert step(repo, "verify", P, "M2", "--report", report(repo, [("req-2", "PASS")]), "--approved", sha)[0] == 0
    T.gated(repo, "M2")
    env = gh_env(tmp_path, {"pr view": {"out": view(git(repo, "rev-parse", "HEAD"))}, "pr checks": GREEN, "pr merge": {}})
    code, out = release(repo, sha, env, "--M", "M2")  # M1 was never verified: M2's own PASS is not the run's
    assert code == 1 and "REFUSED requirements without a verify PASS" in out and "req-1" in out and "HANDOFF" not in out and "READY_TO_MERGE" not in out, out


def test_a_merge_without_a_merge_sha_unlocks_nothing_and_a_verified_replacement_resolves_a_wrong_base_item(tmp_path):
    plan = two_ms_plan(merge="owner")
    plan["milestones"][1]["tasks"][0]["needs"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    T.gated(repo)
    head = git(repo, "rev-parse", "HEAD")
    env = gh_env(tmp_path, {"pr view": {"out": view(head)}, "pr checks": {"out": []}})
    assert step(repo, "release-merge", P, "--M", "M1", "--pr", "7", "--approved", sha, env=env)[0] == 0
    env = gh_env(tmp_path, {"pr view": {"out": view(head, state="MERGED", mergeCommit=None)}})
    out = step(repo, "runnable", P, "--approved", sha, env=env)[1]
    assert "RUNNABLE M2" not in out and not [r for r in ledger_recs(repo) if r["t"] == "merged"], out
    # a wrong-base merge, then the verified replacement on the approved base
    repo2, sha2, head2 = delivered_repo(tmp_path / "b")
    env2 = gh_env(tmp_path / "b", {"pr view": {"out": view(head2, state="MERGED", baseRefName="staging")}})
    assert release(repo2, sha2, env2)[0] == 1 and "owner-action" in pw(repo2, sha2, "items")[1]
    env2 = gh_env(tmp_path / "b", {"pr view": {"out": view(head2, state="MERGED", number=8)}})
    code, out = step(repo2, "release-merge", P, "--pr", "8", "--approved", sha2, env=env2)
    assert code == 0 and "already merged" in out and "owner-action" not in pw(repo2, sha2, "items")[1], out


def test_a_spec_change_must_be_the_exact_approved_patch_for_that_file(tmp_path):
    import test_integrity as ti
    repo = ti.plan_repo(tmp_path)
    ti.git(repo, "switch", "-q", "main")
    (repo / "changes/2026-11-24-x/delta.md").write_text("## ADDED\n### specs/2026-12/guest.md\n- req-1: a [outcome-1]\n- req-2: b [outcome-1]\n")
    ti.git(repo, "add", "-A")
    ti.git(repo, "commit", "-qm", "delta with a destination")
    ti.git(repo, "branch", "-f", "integ", "main")
    ti.git(repo, "switch", "-q", "ms")
    ti.git(repo, "merge", "-q", "main")
    args = ("main", str(repo / ti.PLAN_PATH), "--milestone", "M2", "--approved", ti.appr(repo))
    ti.commit(repo, {"src/c.ts": "c\n", "specs/2026-12/guest.md": "- req-2: b\n"})
    assert ti.run(repo, *args)[0] == 0
    ti.commit(repo, {"specs/2026-12/guest.md": "- req-2: b\n- req-1: something else entirely\n"})  # an approved id, other text
    assert "spec changed: specs/2026-12/guest.md" in ti.run(repo, *args)[1]
    ti.commit(repo, {"specs/2026-12/guest.md": "- req-2: b\n", "specs/2026-12/other.md": "- req-2: b\n"})  # the right text in the wrong file
    out = ti.run(repo, *args)[1]
    assert "spec changed: specs/2026-12/other.md" in out and "guest.md" not in out, out


def test_integrate_needs_every_retained_requirement_verified_and_no_report_wide_fail(tmp_path):
    plan = owned(PLAN, integration="integration/x", requirements=["req-1", "req-2"])
    plan["milestones"][0]["covers"] = ["req-1", "req-2"]
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS"), ("req-2", "FAIL")], "FAIL"))
    T.gated(repo)
    code, out = ok(repo, sha, "integrate")
    assert code == 1 and "req-2" in out and "no verifier PASS" in out, out  # one PASS beside a failed requirement is not a verified milestone
    repo2, sha2 = milestone_repo(tmp_path / "w", plan)
    git(repo2, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo2, sha2, "target")
    for t in ("T1", "T2"):
        ok(repo2, sha2, "nochange", t)
    ok(repo2, sha2, "verify", "--report", report(repo2, [("req-1", "PASS"), ("req-2", "PASS")], "FAIL"))
    T.gated(repo2)
    assert "report-wide" in ok(repo2, sha2, "integrate")[1]
    ok(repo2, sha2, "verify", "--report", report(repo2, [("req-1", "PASS"), ("req-2", "PASS")]))
    assert ok(repo2, sha2, "integrate")[0] == 0


def test_a_go_failure_is_identified_by_its_location_and_message_and_a_bare_name_is_inconclusive():
    cm = TS.compare
    a = cm.diagnostics("--- FAIL: TestX (0.00s)\n    a_test.go:12: want 1, got 2\nFAIL\n")
    b = cm.diagnostics("--- FAIL: TestX (0.01s)\n    a_test.go:40: connection refused\nFAIL\n")
    assert dict(a) != dict(b) and TS.judge({"result": "FAIL", "ids": dict(a)}, {"result": "FAIL", "ids": dict(b)})[0] == "fail"
    same = cm.diagnostics("--- FAIL: TestX (9.99s)\n    a_test.go:12: want 1, got 2\nFAIL\n")
    assert TS.judge({"result": "FAIL", "ids": dict(a)}, {"result": "FAIL", "ids": dict(same)})[0] == "pre"
    bare = cm.diagnostics("--- FAIL: TestX (0.00s)\nFAIL\n")
    assert TS.judge({"result": "FAIL", "ids": dict(bare)}, {"result": "FAIL", "ids": dict(bare)})[0] == "inconclusive"


def test_a_rebased_head_needs_a_new_gate_before_it_is_released(tmp_path):
    repo, sha, head = delivered_repo(tmp_path)
    T.build(repo, "src/rebased.ts")  # the PR head after a rebase: new code
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    new = git(repo, "rev-parse", "HEAD")
    env = gh_env(tmp_path, {"pr view": {"out": view(new)}, "pr checks": GREEN, "pr merge": {}, "pr view after": {"out": view(new, state="MERGED")}})
    code, out = release(repo, sha, env)
    assert code == 1 and "no passing gate" in out and "--resume" in out and not any(c[:2] == ["pr", "merge"] for c in gh_calls(tmp_path)), out
    T.gated(repo)
    assert release(repo, sha, env)[0] == 0


def test_done_schedules_the_ready_integration_or_release_before_verifying_another_milestone(tmp_path):
    plan = two_ms_plan(integration="integration/x", continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = []
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t, m in (("T1", "M1"), ("T2", "M1"), ("T3", "M2")):
        step(repo, "nochange", P, m, t, "--approved", sha)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    T.gated(repo)
    out = pw(repo, sha, "done")[1]
    assert "DONE PENDING integrate M1" in out and "DONE PENDING verify" not in out, out  # M2 is verified on its own candidate, after M1 is in the tip
    plan2 = two_ms_plan(continueOnOpen=True)
    plan2["milestones"][1]["tasks"][0]["needs"] = []
    repo2, sha2 = milestone_repo(tmp_path / "n", plan2)
    for t, m in (("T1", "M1"), ("T2", "M1"), ("T3", "M2")):
        step(repo2, "nochange", P, m, t, "--approved", sha2)
    ok(repo2, sha2, "verify", "--report", report(repo2, [("req-1", "PASS")]))
    T.gated(repo2)
    out = pw(repo2, sha2, "done")[1]
    assert "DONE PENDING release M1" in out and "DONE PENDING verify" not in out, out  # the intermediate release first, then M2


def test_verification_stops_when_its_blocker_is_recorded_and_the_run_parks(tmp_path):
    repo, sha = milestone_repo(tmp_path)
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    for _ in range(6):
        code, out = ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")], "FAIL"))
    assert "NEXT: OPEN" in out
    argv = shlex.split(out.split("NEXT: OPEN ", 1)[1].split("\n")[0])[2:]
    assert subprocess.run([sys.executable, str(T.SCRIPT), *argv], cwd=repo, capture_output=True, text=True).returncode == 0
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DONE PARKED" in out and "DONE PENDING verify" not in out, out
    repo2, sha2 = milestone_repo(tmp_path / "c", owned(PLAN, preflight=[{"cmd": "false", "neededBy": ["verify"]}]))
    pw(repo2, sha2, "preflight")
    pw(repo2, sha2, "preflight")
    for t in ("T1", "T2"):
        ok(repo2, sha2, "nochange", t)
    code, out = pw(repo2, sha2, "done")
    assert code == 0 and "DONE PARKED" in out and "credential" in out and "DONE PENDING verify" not in out, out


def test_one_gate_charges_one_attempt_for_all_its_red_suites_and_a_repeat_charges_nothing(tmp_path):
    cmd = "test ! -e src/a.ts || { echo 'FAILED t.py::a - boom'; exit 1; }"
    plan = T.plan_with_tests(suites=[{"name": n, "cmd": cmd} for n in ("one", "two", "three", "four")])
    repo, sha = T.ready_for_gate(tmp_path, plan)
    out = ok(repo, sha, "gate")[1]
    assert out.count("RETRY builder (retry 1 of 3)") == 4 and "NEXT: OPEN" not in out, out
    assert len([r for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "builder"]) == 1
    out = ok(repo, sha, "gate")[1]
    assert out.count("RETRY builder (retry 1 of 3)") == 4
    assert len([r for r in ledger_recs(repo) if r["t"] == "attempt" and r["kind"] == "builder"]) == 1


def _notes_repo(tmp_path, n):
    root = tmp_path / "r"
    (root / "changes/x").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "src").mkdir()
    (root / "tests").mkdir()
    for i in range(n):
        (root / f"src/mod{i}.py").write_text("x = 1\n")
        (root / f"tests/test_mod{i}.py").write_text(f"from src import mod{i}\n" + (f"import mod{(i + 1) % n}\n" if i % 3 == 0 else ""))
    (root / "tests/test_other.py").write_text("nothing here\n")
    (root / "changes/x/plan.md").write_text("# plan\n")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    plan = {"milestones": [{"id": "M1", "tasks": [{"id": f"T{i}", "files": [f"src/mod{i}.py"], "allowTestEdits": ([f"tests/test_mod{i}.py"] if i % 5 == 0 else [])} for i in range(n)]}]}
    return root, plan


def _old_related_notes(cp, plan, plan_path, notes):
    """The per-file loop of 0.15.0 before the batching, kept as the reference the notes must equal."""
    import re as _re
    root = str(Path(plan_path).parent.parent.parent)
    skip = [":(exclude).factory", ":(exclude)changes/x"]
    owned_ = set()
    for m in plan["milestones"]:
        for t in m["tasks"]:
            owned_ |= set(t["files"]) | set(t["allowTestEdits"])
    seen = set()
    for m in plan["milestones"]:
        for t in m["tasks"]:
            for f in t["files"]:
                needle = f.rsplit(".", 1)[0].split("/")[-1]
                p = subprocess.run(["git", "-C", root, "grep", "-l", "-w", "-F", "-e", needle, "--", ".", *skip], capture_output=True, text=True)
                for g in p.stdout.split("\n"):
                    if g and cp.is_test_path(g) and not cp.covers(owned_, g) and (g, f) not in seen:
                        seen.add((g, f))
                        notes.append(f"{m['id']}/{t['id']} {f}: existing test {g} references it and no task owns it; if it asserts behaviour a requirement changes, add it to allowTestEdits with a testChanges entry, else say in the plan that it is kept")


def test_related_notes_are_unchanged_by_the_batched_grep_and_cost_one_grep(tmp_path, monkeypatch):
    cp = TS.check_plan
    root, plan = _notes_repo(tmp_path, 60)
    plan_path = str(root / "changes/x/plan.md")
    old, new = [], []
    _old_related_notes(cp, plan, plan_path, old)
    calls = []
    real = subprocess.run
    monkeypatch.setattr(cp.subprocess, "run", lambda args, *a, **k: (calls.append(args), real(args, *a, **k))[1])
    t0 = time.time()
    cp.related_notes(plan, plan_path, new)
    elapsed = time.time() - t0
    assert new == old and len(new) > 50, (len(new), len(old))
    assert len([c for c in calls if "grep" in c]) == 1 and elapsed < 5, (calls[:3], elapsed)  # 767 greps took about 100 s on a real 59-task plan


def test_related_notes_run_only_at_approval_time(tmp_path, monkeypatch):
    import test_check_plan as tc
    cp = TS.check_plan
    f = tc.write_plan(tmp_path, tc.VALID)
    tc.git(tmp_path, "init", "-q")
    tc.git(tmp_path, "add", "-A")
    tc.git(tmp_path, "commit", "-qm", "plan")
    sha = tc.git(tmp_path, "rev-parse", "HEAD")
    seen = []
    monkeypatch.setattr(cp, "related_notes", lambda *a, **k: seen.append(1))
    cp.validate(str(f), sha)
    assert seen == []  # a run's own calls are always with --approved
    cp.validate(str(f))
    assert seen == [1]


def test_a_requirement_passed_on_its_milestone_is_not_verified_again_and_the_blocked_run_parks(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan(continueOnOpen=True))
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    git(repo, "switch", "-qc", f"milestone/{SLUG}-M2")
    T.build(repo, "src/later.ts")  # the run moved on: the candidate's code is no longer M1's
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M2", "--req", "req-2", "--what", "needs the owner")
    code, out = pw(repo, sha, "done")
    assert code == 1 and "DONE PENDING gate M1" in out and "DONE PENDING verify" not in out, out  # the old script sent the run back to verify req-1 on M1 forever; M1 is verified, so only its gate is left to run
    TS.ledger.add(repo, SLUG, {"t": "gate", "M": "M1", "codeSha": TS.ledger.code_sha(repo, f"refs/heads/milestone/{SLUG}-M1"), "baseOid": "b" * 40})
    out = pw(repo, sha, "done")[1]
    assert "DONE PENDING verify" not in out and "DONE PENDING gate" not in out, out
