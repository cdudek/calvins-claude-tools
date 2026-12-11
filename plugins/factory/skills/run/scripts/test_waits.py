"""0.22 batch A: waits never park or open `stuck`; a repeated step is retried once and skipped; every wait, park and fault is surfaced (NOTICE)."""
import json
import os

import test_task_step as T
from test_task_step import PLAN, SLUG, P, git, ok, pw, step, ledger_recs, milestone_repo, report, two_ms_plan

TS = T.TS


def held_repo(tmp_path, plan=None):
    """M1 is built, verified and merged; M2's only task T3 is held by an open wait item on T1 (nothing runnable, nothing for the owner)."""
    repo, sha = milestone_repo(tmp_path, plan or two_ms_plan(continueOnOpen=True))
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": git(repo, "rev-parse", "HEAD")})
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    pw(repo, sha, "open", "--kind", "wait", "--M", "M2", "--T", "T3", "--until", "M2", "--what", "the seed data lands")
    return repo, sha


def test_a_wait_item_ends_done_with_next_wait_not_parked_not_stuck(tmp_path):
    repo, sha = held_repo(tmp_path)
    code, out = pw(repo, sha, "done")
    recs = ledger_recs(repo)
    assert code == 1 and "DONE PARKED" not in out and "NEXT: WAIT" in out and "(re-check in 1 min" in out, out
    assert not [r for r in recs if r["t"] == "open" and r["kind"] == "stuck"] and not [r for r in recs if r["t"] == "fault"], recs
    w = [r for r in recs if r["t"] == "wait"]
    assert len(w) == 1 and "wait-" in w[0]["what"]
    pw(repo, sha, "done")
    assert len([r for r in ledger_recs(repo) if r["t"] == "wait"]) == 1  # the same wait is one record, however often it is re-checked


def test_the_wait_ends_when_the_run_moves_again(tmp_path):
    repo, sha = held_repo(tmp_path)
    pw(repo, sha, "done")
    TS.ledger.add(repo, SLUG, {"t": "resolve", "id": "wait-1", "evidence": "the producer landed"})
    assert "RUNNABLE M2 T3" in pw(repo, sha, "done")[1]
    kinds = [r["t"] for r in ledger_recs(repo) if r["t"] in ("wait", "waitend")]
    assert kinds == ["wait", "waitend"], kinds


def test_a_wait_over_five_minutes_prints_one_notice(tmp_path):
    repo, sha = held_repo(tmp_path)
    env = {**os.environ, "FACTORY_NOTICE_AFTER": "-1"}
    out = step(repo, "done", P, "--approved", sha, env=env)[1]
    assert "NOTICE waiting 0 min for" in out and "NEXT: WAIT" in out, out
    assert "NOTICE waiting" not in step(repo, "done", P, "--approved", sha, env=env)[1]  # once per wait, not on every re-check


def test_a_wait_over_the_cap_with_no_progress_parks_as_before(tmp_path):
    repo, sha = held_repo(tmp_path)
    env = {**os.environ, "FACTORY_WAIT_CAP": "-1"}
    assert "NEXT: WAIT" in step(repo, "done", P, "--approved", sha, env=env)[1]
    code, out = step(repo, "done", P, "--approved", sha, env=env)
    assert code == 0 and "DONE PARKED" in out and "NOTICE parked" in out, out
    assert "NEXT: WAIT" not in step(repo, "done", P, "--approved", sha, env=env)[1]  # nothing moved since: it stays parked


def test_a_producer_the_plan_does_not_have_stays_a_fault_never_a_wait(tmp_path):
    plan = two_ms_plan(continueOnOpen=True)
    plan["milestones"][1]["tasks"][0]["needs"] = ["T99"]
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    TS.ledger.add(repo, SLUG, {"t": "merged", "kind": "milestone", "M": "M1", "sha": git(repo, "rev-parse", "HEAD")})
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    pw(repo, sha, "open", "--kind", "owner-action", "--what", "approve the seed posts")
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DONE PARKED" in out and "NEXT: WAIT" not in out, out
    assert any(r["t"] == "fault" for r in ledger_recs(repo))


def test_a_filed_fault_expires_so_its_step_is_offered_again(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["integration"] = "integration/x"
    repo, sha = milestone_repo(tmp_path, plan)
    git(repo, "push", "-q", "origin", "main:refs/heads/integration/x")
    ok(repo, sha, "target")
    for t in ("T1", "T2"):
        ok(repo, sha, "nochange", t)
    ok(repo, sha, "verify", "--report", report(repo, [("req-1", "PASS")]))
    gate = "NEXT: FIX python3 .factory/task-step.py gate"
    outs = [pw(repo, sha, "done")[1] for _ in range(4)]
    assert gate in outs[0] and gate in outs[1] and gate not in outs[3], outs  # offered, retried once, filed
    assert "NOTICE factory fault filed" in outs[2] or "NOTICE factory fault filed" in outs[3], outs
    env = {**os.environ, "FACTORY_FAULT_TTL": "-1"}
    again = step(repo, "done", P, "--approved", sha, env=env)[1]
    assert gate in again, again  # a filed fault never removes the step for good


def test_the_faulted_last_step_waits_instead_of_parking(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    for n in (1, 2):
        pw(repo, sha, "open", "--kind", "stuck", "--cmd", "NEXT: FIX integrate M1", "--options", "Fix what stops the step|Drop the work", "--what", f"round {n}")
        pw(repo, sha, "done")
    assert [r["filed"] for r in ledger_recs(repo) if r["t"] == "fault"] == [False, True]


def test_a_wait_behind_a_producer_held_only_by_an_owner_item_parks_instead_of_waiting(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan(continueOnOpen=True))
    ok(repo, sha, "target")
    ok(repo, sha, "nochange", "T2")
    pw(repo, sha, "open", "--kind", "owner-action", "--M", "M1", "--T", "T1", "--what", "approve the seed posts")
    pw(repo, sha, "open", "--kind", "wait", "--M", "M2", "--T", "T3", "--until", "M1", "--what", "M1 lands")
    code, out = pw(repo, sha, "done")
    assert code == 0 and "DONE PARKED" in out and "NEXT: WAIT" not in out, out
    assert "approve the seed posts" in out and "WAITING 1: wait-" in out, out


def needs_ctx(tmp_path, monkeypatch, plan, recs):
    """A Ctx over a repo whose ledger holds `recs`; returns (ctx, ledger records)."""
    repo, sha = milestone_repo(tmp_path, plan)
    for r in recs:
        TS.ledger.add(repo, SLUG, r)
    monkeypatch.chdir(repo)
    c = TS.Ctx(P, None, sha, guard=False, tree=False)
    return c, c.recs(fresh=True)


def test_a_need_carried_out_of_a_merged_milestone_is_met_where_it_was_done(tmp_path, monkeypatch):
    c, recs = needs_ctx(tmp_path, monkeypatch, two_ms_plan(), [
        {"t": "nochange", "M": "M1", "T": "T1"}, {"t": "carry", "M": "M1", "T": "T1", "to": "M2"},
        {"t": "nochange", "M": "M2", "T": "T1"}, {"t": "merged", "kind": "milestone", "M": "M1", "sha": "x"}])
    assert TS.task_ms(c, "T1") == "M2"  # the overlay reports the carried task under its new, unmerged milestone
    go, wait = TS.runnable(c, recs, "M2")
    assert ("M2", "T3") in go and not [w for w in wait if w[1] == "T3"], (go, wait)


def test_a_need_done_but_unmerged_in_the_same_milestone_is_met(tmp_path, monkeypatch):
    plan = two_ms_plan()
    plan["milestones"][1]["tasks"].append({"id": "T4", "covers": ["req-2"], "files": ["src/d.ts"], "check": "true", "needs": ["T3"]})
    c, recs = needs_ctx(tmp_path, monkeypatch, plan, [
        {"t": "nochange", "M": "M1", "T": "T1"}, {"t": "merged", "kind": "milestone", "M": "M1", "sha": "x"},
        {"t": "nochange", "M": "M2", "T": "T3"}])
    go, wait = TS.runnable(c, recs, "M2")
    assert ("M2", "T4") in go, (go, wait)


def test_a_need_done_in_another_unmerged_milestone_still_waits(tmp_path, monkeypatch):
    c, recs = needs_ctx(tmp_path, monkeypatch, two_ms_plan(continueOnOpen=True), [{"t": "nochange", "M": "M1", "T": "T1"}])
    go, wait = TS.runnable(c, recs)
    assert ("M2", "T3") not in go and any(w[:2] == ("M2", "T3") and "needs T1" in w[2] for w in wait), (go, wait)
