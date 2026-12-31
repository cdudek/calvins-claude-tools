"""Step evals and runs over fixtures: no model calls, no network, the 1.x port is a fake."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from factory_engine import gate_run
from factory_engine.agents.scripts import parse_stdout
from factory_engine.loader import SHIPPED, load_flow
from factory_engine.stepkit import (
    delta,
    findings,
    gate,
    publish,
    receipts,
    report,
    review,
    simple,
    verify,
)
from factory_engine.stepkit.fake import FakeChange, FakeShell, FakeTasks
from factory_engine.stepkit.kit import Kit
from tests.conftest import gate_row

SHA = "a" * 40
M1: dict[str, Any] = {
    "id": "M1",
    "covers": ["req-1", "req-2"],
    "tasks": [
        {"id": "T1", "covers": ["req-1"], "files": ["a.py"]},
        {"id": "T2", "covers": ["req-2"], "files": ["b.py"], "needs": ["T1"]},
    ],
}
CHANGE = {"planPath": "changes/x/plan.md", "approved": "b" * 40, "slug": "x"}


REPRO_FAILS = FakeShell(
    {"git rev-parse": (0, SHA), f"{sys.executable} -c": (1, "red")}
)  # every reproCommand fails


def kit(change: FakeChange, shell: FakeShell | None = None, tmp: Path | None = None) -> Kit:
    return Kit(
        change=change,
        cwd=tmp or Path(tempfile.mkdtemp()),
        shell=shell or FakeShell(),
        now=lambda: 1000.0,
    )


def doc(output: dict[str, Any] | None = None, **inputs: Any) -> dict[str, Any]:
    return {"inputs": {"change": CHANGE, "milestone": M1, **inputs}, "output": output}


def accepted(ms: str, t: str) -> dict[str, Any]:
    return {"t": "accepted", "M": ms, "T": t}


# ---- gate-suites and gate-receipt (A1-1, A1-10) ----


def test_suites_pending_records_a_job_with_a_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    pending = gate_run.GateResult(code=3, pending=True)
    fake_gate(monkeypatch)
    monkeypatch.setattr(gate_run, "evaluate", lambda g: pending)
    out = gate.suites_run(doc(), kit(FakeChange()))
    assert out["pending"]["deadline"] == 1000.0 + gate.JOB_WINDOW
    assert out["pending"]["id"].startswith("gate-M1-")
    long = _FakeGate()
    long.plan = {"tests": {"suites": [{"name": "e2e", "cmd": "x", "timeout": 2700}]}}
    fake_gate(monkeypatch, long)
    waits = gate.suites_run(doc(), kit(FakeChange()))["pending"]["deadline"]
    assert waits == 1000.0 + 2760  # the plan's own limit, not the default one
    assert gate.suites_eval(doc(out["output"]), kit(FakeChange())) == {"outcome": "pending"}


def test_a_receipt_is_for_the_code_whose_reviews_were_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    leg, wrote = FakeChange(), []

    def settle(g: Any) -> gate_run.GateResult:
        leg.code = "0ther"  # somebody committed while it waited
        return gate_run.GateResult()

    fake_gate(monkeypatch)
    monkeypatch.setattr(gate_run, "settle", settle)
    monkeypatch.setattr(gate_run, "record_gate", lambda g, *a: wrote.append(1))
    monkeypatch.setattr(gate, "adr_problems", lambda *a: [])
    out = gate.receipt_run(doc(suites={"tree": "c0de", "code": 0}), kit(leg))["output"]
    assert out["code"] is None and out["reopenAt"] == "suites" and not wrote


def test_receipt_pending_is_a_poll_of_a_job_not_a_repeat_visit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "receipt_problems", lambda d, k: [])
    fake_gate(monkeypatch)
    monkeypatch.setattr(gate_run, "evaluate", lambda g: gate_run.GateResult(code=3, pending=True))
    out = gate.receipt_run(doc(), kit(FakeChange()))
    assert out["pending"]["id"].startswith("gate-M1-")
    assert gate.receipt_eval(doc(out["output"]), kit(FakeChange())) == {"outcome": "pending"}


class _FakeGate:
    top = Path(".")
    plan: dict[str, Any] = {}
    live: set[Path] = set()
    mid, scope, approved = "M1", "milestone", "b" * 40
    docs_only = False
    settled: frozenset[str] = frozenset()

    def __init__(self, leg: FakeChange | None = None) -> None:
        self.leg = leg or FakeChange()

    def code(self, wt: Path) -> str:
        return self.leg.code

    tree = code

    def records(self) -> list[dict[str, Any]]:
        return self.leg.records()


def fake_gate(monkeypatch: pytest.MonkeyPatch, g: _FakeGate | None = None) -> None:
    """A gate with no repo below it: its suites are what the test makes `evaluate` say."""
    monkeypatch.setattr(gate_run.Gate, "from_doc", lambda d, k: g or _FakeGate(k.change))
    monkeypatch.setattr(gate_run, "state", lambda g: {})
    monkeypatch.setattr(gate_run, "repin_to_cut", lambda g, st: "")
    monkeypatch.setattr(gate_run, "suites_of", lambda g: [])


def test_suites_eval_routes_every_state_of_the_gate() -> None:
    k = kit(FakeChange())

    def route(**out: Any) -> str:
        return str(gate.suites_eval({"output": {"code": 0, "failed": [], **out}}, k)["outcome"])

    assert route() == "passed"
    assert route(code=1, failed=["tests"]) == "failed"
    assert route(code=1, failed=["integrity", "ruletest"]) == "failed"
    assert route(code=1) == "failed"  # a failure that names no part is still a failure
    assert route(code=3, pending=True) == "pending"
    assert route(code=1, failed=["tests"], pending=True) == "pending"  # the rest still runs
    # no suite result can fix integrity: waiting on the suites would poll for nothing
    assert route(code=1, failed=["integrity"], pending=True) == "failed"
    # an environment that stays broken is not a builder's to fix: it gets its own outcome
    assert route(code=1, failed=["tests"], environment=True) == "environment"


def plan_shell(adrs: list[str] | None = None) -> FakeShell:
    """A shell whose `git show <approved>:<plan>` answers a plan block that lists `adrs`."""
    block = "```json factory\n" + json.dumps({"milestones": [], "adrs": adrs or []}) + "\n```"
    return FakeShell({"git -C": (0, block)})


def test_receipt_needs_suites_and_security_on_the_candidate_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    fake_gate(monkeypatch)
    monkeypatch.setattr(gate_run, "evaluate", lambda g: gate_run.GateResult())
    monkeypatch.setattr(gate_run, "record_gate", lambda g, *a: asked.append("gate") or {})
    risky = {**M1, "risky": True}
    suites = {"tree": "c0de", "code": 0, "pending": False}
    sec = {"t": "verify", "req": "security", "codeSha": "c0de", "result": "PASS"}
    leg = FakeChange(recs=[sec])
    k = kit(leg, plan_shell())
    out = gate.receipt_run(doc(milestone=risky, milestones=[risky], suites=suites), k)["output"]
    assert out["code"] == 0 and asked == ["gate"]  # the receipt is appended once, by the gate
    assert gate.receipt_eval({"output": out}, k) == {"outcome": "passed"}
    stale = FakeChange(recs=[{**sec, "codeSha": "old"}])
    out = gate.receipt_run(
        doc(milestone=risky, milestones=[risky], suites=suites), kit(stale, plan_shell())
    )["output"]
    assert "no security PASS" in out["problems"][0] and asked == ["gate"]  # never asked again
    assert gate.receipt_eval({"output": out}, k)["outcome"] == "failed"
    # a milestone's gate (no `milestones` input) needs no security, risky or not
    own = gate.receipt_run(doc(milestone=risky, suites=suites), kit(FakeChange(), plan_shell()))
    assert own["output"]["code"] == 0 and not own["output"]["problems"]
    other = gate.receipt_run(doc(suites={**suites, "tree": "zzz"}), kit(FakeChange(), plan_shell()))[
        "output"
    ]
    assert "suites evidence" in other["problems"][0]


def test_a_receipt_failure_for_stale_suites_evidence_says_to_reopen_at_the_suites(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_gate(monkeypatch)
    monkeypatch.setattr(gate_run, "evaluate", lambda g: gate_run.GateResult())
    monkeypatch.setattr(gate_run, "record_gate", lambda g, *a: {})
    suites = {"tree": "old", "code": 0, "pending": False}
    out = gate.receipt_run(doc(suites=suites), kit(FakeChange(), plan_shell()))["output"]
    assert out["reopenAt"] == "suites" and "suites evidence" in out["problems"][0]
    fine = gate.receipt_run(doc(suites={**suites, "tree": "c0de"}), kit(FakeChange(), plan_shell()))
    assert "reopenAt" not in fine["output"]


# ---- the typed report (A1-6) ----


def request(reqs: tuple[str, ...] = ("req-1", "req-2")) -> dict[str, Any]:
    leg = FakeChange()
    return {
        "candidate": SHA,
        "holdoutDigest": "d1",
        "requirements": [{"id": r, "inputHash": leg.req_hash(r, ["M1"])} for r in reqs],
    }


def good_report(exp: dict[str, Any], **row: Any) -> dict[str, Any]:
    rows = [
        {"id": r["id"], "result": "PASS", "inputHash": r["inputHash"], "candidate": SHA, **row}
        for r in exp["requirements"]
    ]
    return {"testedRevision": SHA, "holdoutDigest": "d1", "requirements": rows}


def test_a_complete_report_passes() -> None:
    exp = request()
    chk = report.check(good_report(exp), exp)
    assert chk.ok and report.outcome_of(chk.rows) == "passed"


@pytest.mark.parametrize(
    ("mutate", "problem"),
    [
        (lambda r: r.update(testedRevision="f" * 40), "testedRevision"),
        (lambda r: r.update(holdoutDigest="other"), "holdoutDigest"),
        (lambda r: r["requirements"].pop(), "req-2 is missing"),
        (lambda r: r["requirements"][0].update(inputHash="stale"), "input hash"),
        (lambda r: r["requirements"][0].update(candidate="f" * 40), "candidate SHA"),
        (lambda r: r["requirements"][0].update(result="MAYBE"), "result 'MAYBE'"),
    ],
)
def test_report_problems_fail_the_report(mutate: Any, problem: str) -> None:
    exp = request()
    rep = good_report(exp)
    mutate(rep)
    chk = report.check(rep, exp)
    assert not chk.ok and any(problem in p for p in chk.problems), chk.problems


def test_report_outcomes() -> None:
    exp = request()
    rep = good_report(exp)
    rep["requirements"][0].update(result="FAIL", label="gap")
    assert report.outcome_of(report.check(rep, exp).rows) == "gap"
    rep["requirements"][1].update(result="FAIL")  # no label: a bug, and a bug wins
    assert report.outcome_of(report.check(rep, exp).rows) == "bug"
    rep = good_report(exp)
    rep["requirements"][1].update(result="UNVERIFIED")
    assert report.outcome_of(report.check(rep, exp).rows) == "unverified"


def test_a_model_made_verdict_never_decides_the_verifier() -> None:
    exp = request()
    rep = {**good_report(exp), "verdict": "PASS"}
    rep["requirements"][0].update(result="FAIL")
    assert report.verdict_of(rep, exp) == "FAIL"
    rep = {**good_report(exp), "verdict": "PASS", "scenarios": [{"id": "s1", "result": "FAIL"}]}
    chk = report.check(rep, exp)
    assert report.outcome_of(chk.rows, chk.scenarios) == "bug"
    assert report.verdict_of(rep, exp) == "FAIL"
    # an Important finding over rows and scenarios that all pass is a follow-up, not a failure
    blocker = {"severity": "blocker", "file": "a.py", "message": "neighbour broke"}
    rep = {**good_report(exp), "findings": [blocker]}
    assert report.verdict_of(rep, exp) == "PASS"
    rep = {**good_report(exp), "scenarios": [{"id": "s1", "result": "PASS"}], "findings": []}
    assert report.verdict_of(rep, exp) == "PASS"
    assert report.verdict_of({**good_report(exp), "testedRevision": "f" * 40}, exp) == "FAIL"
    rep = {**good_report(exp), "scenarios": [{"id": "s1"}]}  # a scenario without a result
    assert not report.check(rep, exp).ok


def test_findings_are_the_sous_port() -> None:
    f = {"severity": "major", "file": "a.py", "line": 4, "message": "m"}
    assert findings.is_blocking(f) and not findings.is_blocking({**f, "severity": "minor"})
    assert findings.format_finding(f) == "major a.py:4 m"
    assert findings.findings_of({"findings": [f, {"severity": 1}]}) == [f]  # non-findings dropped
    assert findings.findings_of({"verdict": "PASS"}) is None
    assert findings.findings_of(None) is None


def test_verifier_prepare_asks_for_kept_requirements_only(tmp_path: Path) -> None:
    recs = [accepted("M1", "T1"), {"t": "dropped", "M": "M1", "T": "T2"}]
    leg = FakeChange(recs=recs, holdout="d1")
    shell = FakeShell({"git rev-parse": (0, SHA + "\n")})
    ins = verify.prepare(doc(milestones=[M1]), kit(leg, shell, tmp_path))["output"]["inputs"]
    exp = ins["expected"]
    assert exp["candidate"] == SHA and exp["holdoutDigest"] == "d1"
    assert [r["id"] for r in exp["requirements"]] == ["req-1"]  # req-2 had all its work dropped


OLD = "9" * 40


def _previous(**row: Any) -> dict[str, Any]:
    """A final report on an older candidate, both requirements PASS unless `row` says otherwise."""
    rep = good_report(request(), **row)
    rep["testedRevision"] = OLD
    for r in rep["requirements"]:
        r["candidate"] = OLD
    return rep


def _aged(root: Path, prev: dict[str, Any], name: str = "README.md") -> str:
    """`prev` tested the repo's commit; `name` changed since. Returns the new candidate."""
    was = _git(root, "rev-parse", "HEAD")
    prev.update(testedRevision=was, evaluated=True)
    for r in prev["requirements"]:
        r["candidate"] = was
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text("changed\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "next")
    return _git(root, "rev-parse", "HEAD")


def _final(tmp: Path, script: str, **ins: Any) -> tuple[Kit, FakeChange, str, dict[str, Any]]:
    """A real repo whose check is `script`, the final verify's prepare phase over it."""
    from factory_engine.stepkit.kit import RealShell

    root, head = _check_repo(tmp, script, "checks:\n  - command: scripts/ci-local\n")
    if ins.get("previous"):
        head = _aged(root, ins["previous"])
    leg = FakeChange(recs=[accepted("M1", "T1"), accepted("M1", "T2")], holdout="d1")
    k = Kit(change=leg, cwd=root, shell=RealShell())
    return k, leg, head, verify.prepare(doc(milestones=[M1], scope="final", **ins), k)


def test_the_first_final_visit_carries_nothing(tmp_path: Path) -> None:
    _, _, head, out = _final(tmp_path, "#!/usr/bin/env bash\ntrue\n", previous=None)
    exp = out["output"]["inputs"]["expected"]
    assert "skip" not in out and "carried" not in exp and exp["candidate"] == head


def test_a_second_final_visit_after_an_all_pass_report_skips_the_agent(tmp_path: Path) -> None:
    ok = "#!/usr/bin/env bash\ntrue\n"
    prev = {**_previous(), "scenarios": [{"id": "s1", "result": "PASS"}]}
    k, leg, head, out = _final(tmp_path, ok, previous=prev)
    old = prev["testedRevision"]
    assert out["skip"] is True and "carried 2 requirement(s)" in out["log"]
    rep = out["output"]
    assert rep["testedRevision"] == head and rep["holdoutDigest"] == "d1"
    assert [(s["id"], s["passedAt"]) for s in rep["scenarios"]] == [("s1", old)]
    assert all(
        r["label"] == "carried" and f"PASS at {old[:12]}" in r["observed"]
        for r in rep["requirements"]
    )
    res = verify.evaluate(doc(rep, milestones=[M1], scope="final"), k)
    assert res["outcome"] == "passed", res
    rows = [r for r in leg.recs if r.get("t") == "verify" and r["req"] != "*report*"]
    assert [(r["req"], r["result"], r["codeSha"], r["label"]) for r in rows] == [
        ("req-1", "PASS", "c0de", "carried"), ("req-2", "PASS", "c0de", "carried")]  # fmt: skip
    assert [r["kind"] for r in leg.recs if r["t"] == "evidence"] == ["checks"]
    assert [h["check"] for h in leg.hidden] == ["s1"]  # private, never in the ledger


def test_a_failing_check_still_gives_bug_on_a_carried_report(tmp_path: Path) -> None:
    k, _, _, out = _final(tmp_path, "#!/usr/bin/env bash\nexit 1\n", previous=_previous())
    assert out["skip"] is True
    assert (
        verify.evaluate(doc(out["output"], milestones=[M1], scope="final"), k)["outcome"] == "bug"
    )


def test_a_second_final_visit_asks_the_agent_only_for_what_failed(tmp_path: Path) -> None:
    prev = _previous()
    prev["requirements"][1].update(result="FAIL", label="bug")
    prev["scenarios"] = [{"id": "s1", "result": "PASS"}, {"id": "s2", "result": "FAIL"}]
    k, leg, head, out = _final(tmp_path, "#!/usr/bin/env bash\ntrue\n", previous=prev)
    exp = out["output"]["inputs"]["expected"]
    assert "skip" not in out and exp["recheck"] == ["req-2"] and exp["recheckScenarios"] == ["s2"]
    assert [c["id"] for c in exp["carried"]] == ["req-1"] and len(exp["requirements"]) == 2
    # the agent reports only what it re-checked: evaluate fills the carried row
    rep = {"testedRevision": head, "holdoutDigest": "d1", "scenarios": [{"id": "s2", "result": "PASS"}],
           "requirements": [{**good_report(exp)["requirements"][1], "candidate": head}]}  # fmt: skip
    res = verify.evaluate(doc(rep, expected=exp, milestones=[M1], scope="final"), k)
    assert res["outcome"] == "passed", res
    rows = {r["req"]: r for r in leg.recs if r.get("t") == "verify"}
    assert rows["req-1"]["label"] == "carried" and rows["req-2"].get("label") is None
    # a carried requirement the agent now sees FAIL stays FAIL
    rep["requirements"].append({**rep["requirements"][0], "id": "req-1", "result": "FAIL"})
    assert (
        verify.evaluate(doc(rep, expected=exp, milestones=[M1], scope="final"), k)["outcome"]
        == "bug"
    )


def test_a_requirement_a_check_proves_is_carried_even_when_the_agent_left_it_unverified(
    tmp_path: Path,
) -> None:
    # the first report left req-2 UNVERIFIED and the gate's check proved it: a re-check of that
    # requirement would only re-run the check evaluate runs anyway
    from factory_engine.stepkit.kit import RealShell

    prev = _previous()
    prev["requirements"][1].update(result="UNVERIFIED")
    root, _ = _check_repo(
        tmp_path, "#!/usr/bin/env bash\ntrue\n",
        "checks:\n  - command: scripts/ci-local\n    proves: [req-2]\n",
    )  # fmt: skip
    leg = FakeChange(recs=[accepted("M1", "T1"), accepted("M1", "T2")], holdout="d1")
    k = Kit(change=leg, cwd=root, shell=RealShell())
    _aged(root, prev)
    out = verify.prepare(doc(milestones=[M1], scope="final", previous=prev), k)
    assert out["skip"] is True and "carried 2 requirement(s)" in out["log"]


def test_a_changed_holdout_digest_carries_nothing(tmp_path: Path) -> None:
    prev = {**_previous(), "holdoutDigest": "d0"}
    _, _, _, out = _final(tmp_path, "#!/usr/bin/env bash\ntrue\n", previous=prev)
    assert "skip" not in out and "carried" not in out["output"]["inputs"]["expected"]


def test_milestone_scope_never_carries(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    root, _ = _check_repo(tmp_path, "#!/usr/bin/env bash\ntrue\n")
    k = Kit(
        change=FakeChange(recs=[accepted("M1", "T1")], holdout="d1"), cwd=root, shell=RealShell()
    )
    out = verify.prepare(doc(milestones=[M1], previous=_previous()), k)
    assert "skip" not in out and "carried" not in out["output"]["inputs"]["expected"]


def _repo_with_worktrees(tmp: Path, *names: str) -> tuple[Path, dict[str, Path]]:
    import subprocess

    def git(cwd: Path, *a: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=cwd, check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip

    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "AGENTS.md").write_text("original\n")
    (repo / ".gitignore").write_text("cache/\n.worktrees/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "c")
    wts = {}
    for n in names:  # `x-M1` is the engine's, the others a developer's
        wts[n] = repo / ".worktrees" / n
        git(repo, "worktree", "add", "-q", "-b", f"b-{n}", str(wts[n]))
    return repo, wts


def _dirty(wt: Path) -> None:
    (wt / "AGENTS.md").write_text("original\nwritten by next dev\n")  # dirty tracked file
    (wt / "stray.txt").write_text("x")
    (wt / "cache").mkdir()
    (wt / "cache" / "keep").write_text("ignored")
    (wt / "changes" / "x" / "evidence").mkdir(parents=True)
    (wt / "changes/x/evidence/gate.md").write_text("evidence")


def test_the_verifier_starts_in_a_clean_checkout(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    _, wts = _repo_with_worktrees(tmp_path, "x-M1")
    wt = wts["x-M1"]
    _dirty(wt)
    k = Kit(change=FakeChange(recs=[accepted("M1", "T1")]), cwd=wt, shell=RealShell())
    out = verify.prepare(doc(milestones=[M1]), k)
    assert (wt / "AGENTS.md").read_text() == "original\n" and not (wt / "stray.txt").exists()
    assert (wt / "cache/keep").exists() and (wt / "changes/x/evidence/gate.md").exists()
    assert "skipped" not in out["log"]


def test_the_verifier_never_cleans_the_repo_root_or_a_developers_worktree(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    repo, wts = _repo_with_worktrees(tmp_path, "mine", "other-x-M1")
    for where in (repo, wts["mine"], wts["other-x-M1"]):
        _dirty(where)
        k = Kit(change=FakeChange(recs=[accepted("M1", "T1")]), cwd=where, shell=RealShell())
        out = verify.prepare(doc(milestones=[M1]), k)
        assert (where / "stray.txt").exists(), where  # slug is `x`: neither is `x-*`
        assert "clean skipped" in out["log"]


def _check_repo(tmp: Path, script: str, config: str | None = None) -> tuple[Path, str]:
    import subprocess

    def git(*a: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a],
            cwd=tmp, check=True, capture_output=True, text=True,
        ).stdout.strip()  # fmt: skip

    git("init", "-q")
    (tmp / "specs").mkdir()  # a check proves only ids of the repo's own specs
    (tmp / "specs" / "app.md").write_text("req-1 and req-2 of the app\n")
    (tmp / "scripts").mkdir()
    (tmp / "scripts" / "ci-local").write_text(script)
    (tmp / "scripts" / "ci-local").chmod(0o755)
    if config:
        (tmp / ".factory").mkdir()
        (tmp / ".factory" / "factory.yaml").write_text(config)
    git("add", ".")
    git("commit", "-q", "-m", "c")
    return tmp, git("rev-parse", "HEAD")


def test_the_engine_runs_the_projects_check_and_it_proves_a_mechanical_requirement(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit.kit import RealShell

    root, head = _check_repo(
        tmp_path, "#!/usr/bin/env bash\necho CHEAP PASS $(git rev-parse HEAD)\n",
        "checks:\n  - command: scripts/ci-local --cheap\n    proves: [req-2]\n",
    )  # fmt: skip
    exp = {**request(), "candidate": head}
    rep = {**good_report(exp), "testedRevision": head}
    for r in rep["requirements"]:
        r["candidate"] = head
    rep["requirements"][1].update(result="UNVERIFIED")  # the model could not verify req-2
    leg = FakeChange(code="c0de")
    k = Kit(change=leg, cwd=root, shell=RealShell())
    out = verify.evaluate(doc(rep, expected=exp), k)
    assert out["outcome"] == "passed"  # the check's pass satisfies req-2, not the model's row
    checks = next(r for r in leg.recs if r.get("kind") == "checks")
    assert checks["result"] == "PASS" and "ci-local --cheap" in checks["command"]


def test_a_fail_the_verifier_observed_stands_against_a_passing_check(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    root, head = _check_repo(
        tmp_path, "#!/usr/bin/env bash\necho CHEAP PASS\n",
        "checks:\n  - command: scripts/ci-local --cheap\n    proves: [req-2]\n",
    )  # fmt: skip
    exp = {**request(), "candidate": head}
    rep = {**good_report(exp), "testedRevision": head}
    for r in rep["requirements"]:
        r["candidate"] = head
    rep["requirements"][1].update(result="FAIL", observed="the CI runs on push")
    rep["requirements"][1]["instances"] = ["src/app/(app)/x.tsx:3 runs on push"]
    k = Kit(change=FakeChange(code="c0de"), cwd=root, shell=RealShell())
    out = verify.evaluate(doc(rep, expected=exp), k)
    assert out["outcome"] == "bug", out  # never `passed`: the check does not erase the FAIL
    first = out["log"].splitlines()[0]
    assert first.startswith("req-2: the check that proves it passed")
    assert "runs on push" not in out["log"]  # the checker's words: they can quote a hidden check
    # the milestone's fix round reads this log: the failing files, so it is granted them
    assert out["log"].splitlines()[-1] == "(the fix touches src/app/(app)/x.tsx)"


@pytest.mark.parametrize("fail_first", [True, False])
def test_a_duplicate_row_with_a_fail_is_one_fail_row_everywhere(fail_first: bool) -> None:
    exp = request()
    rep = good_report(exp)
    fail = {**rep["requirements"][0], "result": "FAIL", "observed": "no"}
    rep["requirements"].insert(0 if fail_first else 1, fail)
    assert report.check(rep, exp).rows["req-1"]["result"] == "FAIL"
    assert report.verdict_of(rep, exp) == "FAIL"
    assert [r["result"] for r in report.normalized(rep["requirements"])] == ["FAIL", "PASS"]


def _proved_req2(
    tmp: Path, rows: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """evaluate with a passing check that proves req-2 and the model's req-2 rows `rows`:
    (the step's result, the ledger records it appended)."""
    from factory_engine.stepkit.kit import RealShell

    root, head = _check_repo(
        tmp, "#!/usr/bin/env bash\necho CHEAP PASS\n",
        "checks:\n  - command: scripts/ci-local --cheap\n    proves: [req-2]\n",
    )  # fmt: skip
    exp = {**request(), "candidate": head}
    rep = {**good_report(exp), "testedRevision": head}
    rep["requirements"] = [{**rep["requirements"][0], "candidate": head}]
    rep["requirements"] += [{"id": "req-2", "inputHash": exp["requirements"][1]["inputHash"],
                             "candidate": head, **r} for r in rows]  # fmt: skip
    leg = FakeChange(code="c0de")
    out = verify.evaluate(doc(rep, expected=exp), Kit(change=leg, cwd=root, shell=RealShell()))
    return out, leg.recs  # nothing for a refused report


@pytest.mark.parametrize("fail_first", [True, False])
def test_a_check_pass_and_a_duplicate_fail_row_route_and_render_the_same(
    tmp_path: Path, fail_first: bool
) -> None:  # the reviewer's case: FAIL then PASS rendered FAIL but computed PASS
    rows = [{"result": "FAIL", "observed": "the CI runs on push"}, {"result": "PASS"}]
    out, recs = _proved_req2(tmp_path, rows if fail_first else rows[::-1])
    assert out["outcome"] == "bug", out
    assert [r["result"] for r in recs if r.get("req") == "req-2"] == ["FAIL"]
    assert [r["kind"] for r in recs if r["t"] == "attempt"] == ["gap"]  # builder-fix's charge


@pytest.mark.parametrize("fail_first", [True, False])
def test_an_unknown_result_beside_a_fail_never_lets_the_check_pass_it(
    tmp_path: Path, fail_first: bool
) -> None:  # a typo must not outrank the FAIL, then be replaced by the check's PASS
    rows = [{"result": "FAIL", "observed": "the CI runs on push"}, {"result": "TYPO"}]
    out, _ = _proved_req2(tmp_path, rows if fail_first else rows[::-1])
    assert out["outcome"] == "unverified" and out["retry"] is True, out  # a malformed report
    assert "'TYPO'" in out["log"], out
    exp = request()
    rep = good_report(exp)
    rep["requirements"].append({**rep["requirements"][0], "result": "TYPO"})
    assert not report.check(rep, exp).ok and report.verdict_of(rep, exp) == "FAIL"
    assert [r["result"] for r in report.normalized(rep["requirements"])] == ["PASS", "PASS"]


@pytest.mark.parametrize("step", ["verifier", "final-verify"])
def test_the_verifier_schema_refuses_an_unknown_result(step: str) -> None:
    from factory_engine.executor import _schema_error
    from factory_engine.loader import load_stepdefs

    schema = load_stepdefs(Path(verify.__file__).parents[1] / "steps")[step].output
    row = {"id": "req-1", "result": "PASS"}
    out = {"testedRevision": SHA, "holdoutDigest": "none", "requirements": [row]}
    assert _schema_error(schema, out) is None
    out["requirements"] = [{**row, "result": "TYPO"}]
    assert "TYPO" in str(_schema_error(schema, out))


def test_a_fail_a_passing_check_contradicts_is_a_bug_even_labelled_gap(tmp_path: Path) -> None:
    out, recs = _proved_req2(tmp_path, [{"result": "FAIL", "label": "gap", "observed": "x"}])
    assert out["outcome"] == "bug", out
    row = next(r for r in recs if r.get("req") == "req-2")
    assert row["result"] == "FAIL" and row["label"] is None, row  # a bug, not a gap round
    from factory_engine.stepkit import checks

    other = [{"id": "req-1", "result": "FAIL", "label": "gap"}]  # no check proves req-1
    assert (
        verify.proven(other, request(), checks.Outcome(proved=["req-2"]), SHA)[0]["label"] == "gap"
    )


def test_a_check_with_when_runs_only_when_the_diff_touches_that_folder(tmp_path: Path) -> None:
    from factory_engine.stepkit import checks
    from factory_engine.stepkit.kit import RealShell

    cfg = "checks:\n  - command: echo web-ran\n    when: web\n  - command: echo always\n"
    root, head = _check_repo(tmp_path, "#!/usr/bin/env bash\n", cfg)
    k = Kit(change=FakeChange(), cwd=root, shell=RealShell())
    first = checks.run_checks(k, head, head)  # an empty diff: the `web` check is skipped
    assert first.ok and "always" in first.transcript and "web-ran" not in first.transcript
    (root / "web").mkdir()
    (root / "web" / "a.txt").write_text("x")
    import subprocess

    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "w"],
        cwd=root,
        check=True,
    )
    new = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
    ).stdout.strip()
    second = checks.run_checks(k, new, head)
    assert "web-ran" in second.transcript and "always" in second.transcript


def test_no_configured_checks_leaves_a_warning_in_the_evidence(tmp_path: Path) -> None:
    from factory_engine.stepkit import checks

    out = checks.run_checks(kit(FakeChange(), tmp=tmp_path), SHA)
    assert out.ok and out.ran and out.transcript.startswith("WARN: no checks configured")


def test_the_plans_setup_runs_in_the_check_worktree_first(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    # the check needs what setup creates; a fresh worktree has nothing installed
    root, head = _check_repo(
        tmp_path, "#!/usr/bin/env bash\ntest -f .installed && echo CHEAP PASS\n"
    )
    exp = {**request(), "candidate": head}
    rep = {**good_report(exp), "testedRevision": head}
    for r in rep["requirements"]:
        r["candidate"] = head
    k = Kit(change=FakeChange(), cwd=root, shell=RealShell())
    no = verify.evaluate(doc(rep, expected=exp), k)
    assert no["outcome"] == "bug"
    ok = verify.evaluate(doc(rep, expected=exp, setup="touch .installed"), k)
    assert ok["outcome"] == "passed"
    broken = verify.evaluate(doc(rep, expected=exp, setup="false"), k)
    assert broken["outcome"] == "unverified" and broken["retry"] is False
    assert "check environment" in broken["log"]


def test_a_command_not_found_check_is_the_environment_not_a_bug(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    root, head = _check_repo(tmp_path, "#!/usr/bin/env bash\nbiome-not-here check\n")
    exp = {**request(), "candidate": head}
    rep = {**good_report(exp), "testedRevision": head}
    for r in rep["requirements"]:
        r["candidate"] = head
    leg = FakeChange()
    k = Kit(change=leg, cwd=root, shell=RealShell())
    out = verify.evaluate(doc(rep, expected=exp), k)
    assert out["outcome"] == "unverified" and out["retry"] is False  # defect 58: not fix-bug
    assert leg.recs == []  # and no gap round is charged for a failure no builder can fix


def test_a_failing_project_check_fails_the_step_in_code(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    root, head = _check_repo(tmp_path, "#!/usr/bin/env bash\necho CHEAP FAIL; exit 1\n")
    exp = {**request(), "candidate": head}
    rep = {**good_report(exp), "testedRevision": head}  # the model says every row passes
    for r in rep["requirements"]:
        r["candidate"] = head
    out = verify.evaluate(
        doc(rep, expected=exp), Kit(change=FakeChange(), cwd=root, shell=RealShell())
    )
    assert out["outcome"] == "bug" and "CHEAP FAIL" in out["log"]


def test_verifier_eval_records_the_evidence_in_the_ledger(tmp_path: Path) -> None:
    exp = request()
    leg = FakeChange(code="c0de")
    k = kit(leg, tmp=tmp_path)
    ok = verify.evaluate(doc(good_report(exp), expected=exp), k)
    assert ok["outcome"] == "passed"
    rows = {r["req"]: r for r in leg.recs if r["t"] == "verify"}
    assert set(rows) == {"req-1", "req-2", "*report*"}
    assert {"observed", "command"} <= set(rows["req-1"])  # the release PR's proof reads them
    del rows["req-1"]["observed"], rows["req-1"]["command"]
    assert rows["req-1"] | {"n": 0} == {
        "t": "verify", "M": "M1", "req": "req-1", "codeSha": "c0de", "digest": "d1",
        "inputHash": exp["requirements"][0]["inputHash"], "result": "PASS", "label": None,
        "revision": SHA, "n": 0,
    }  # fmt: skip
    assert rows["*report*"]["result"] == "PASS" and not [r for r in leg.recs if r["t"] == "attempt"]
    assert not list(tmp_path.glob("changes/x/evidence/M1/verify-*.md"))  # the ledger is the proof


def test_a_failing_report_charges_one_gap_attempt_and_a_wide_fail_has_its_own_row(
    tmp_path: Path,
) -> None:
    exp = request()
    rep = good_report(exp)
    rep["requirements"][0].update(result="FAIL", label="gap", instances=["a.ts:1 x", "b"])
    leg = FakeChange(code="c0de")
    out = verify.evaluate(doc(rep, expected=exp), kit(leg, tmp=tmp_path))
    assert out["outcome"] == "gap" and "gap round 1" in out["log"]
    first = next(r for r in leg.recs if r.get("req") == "req-1")
    assert (
        first["result"] == "FAIL" and first["label"] == "gap" and first["instances"] == ["a.ts:1"]
    )
    assert [r for r in leg.recs if r["t"] == "attempt"][0]["kind"] == "gap"
    assert next(r for r in leg.recs if r.get("req") == "*report*")["result"] == "PASS"
    wide = {**good_report(exp), "scenarios": [{"id": "s1", "result": "FAIL"}]}
    leg = FakeChange(code="c0de", recs=[{"t": "attempt", "kind": "gap", "M": "M1", "n": 1}])
    verify.evaluate(doc(wide, expected=exp), kit(leg, tmp=tmp_path))
    assert next(r for r in leg.recs if r.get("req") == "*report*")["result"] == "FAIL"
    assert [r["n"] for r in leg.recs if r["t"] == "attempt"] == [1, 2]  # the second round


def test_an_important_finding_over_passing_rows_is_an_open_item_not_a_failure(
    tmp_path: Path,
) -> None:
    exp = request()
    major = {"severity": "major", "file": "a.py", "line": 2, "message": "neighbour is slow"}
    rep = {
        **good_report(exp),
        "findings": [major, {"severity": "nit", "file": "a.py", "message": "x"}],
    }
    leg = FakeChange(code="c0de")
    out = verify.evaluate(doc(rep, expected=exp), kit(leg, tmp=tmp_path))
    assert out["outcome"] == "passed"
    assert out["items"] == [{"reason": "verify: major a.py:2 neighbour is slow", "finding": major}]
    assert next(r for r in leg.recs if r.get("req") == "*report*")["result"] == "PASS"
    assert not [r for r in leg.recs if r["t"] == "attempt"]  # nothing to fix
    rep["requirements"][0].update(result="FAIL")  # a failing row still blocks
    out = verify.evaluate(doc(rep, expected=exp), kit(FakeChange(code="c0de"), tmp=tmp_path))
    assert out["outcome"] == "bug"
    rep = {**good_report(exp), "findings": [major], "scenarios": [{"id": "s", "result": "FAIL"}]}
    out = verify.evaluate(doc(rep, expected=exp), kit(FakeChange(code="c0de"), tmp=tmp_path))
    assert out["outcome"] == "bug"  # a failing scenario blocks too


def test_an_all_unverified_report_records_no_row_and_charges_nothing(tmp_path: Path) -> None:
    exp = request()
    rep = good_report(exp)
    for r in rep["requirements"]:
        r.update(result="UNVERIFIED")
    leg = FakeChange(code="c0de")
    out = verify.evaluate(doc(rep, expected=exp), kit(leg, tmp=tmp_path))
    assert out["outcome"] == "unproven"  # nothing was exercised: no row, and not a gap to fix
    verdicts = [r for r in leg.recs if r["t"] == "verify"]
    assert [r["req"] for r in verdicts] == ["*report*"] and verdicts[0]["result"] == "FAIL"


def test_an_unverified_requirement_is_unproven_and_names_the_row(tmp_path: Path) -> None:
    exp = request()  # defect 71: delta and release-pr refuse a requirement with no PASS
    rep = good_report(exp)
    rep["requirements"][1].update(result="UNVERIFIED", observed="no live run\nsecond line")
    leg = FakeChange(code="c0de")
    out = verify.evaluate(doc(rep, expected=exp, scope="final"), kit(leg, tmp=tmp_path))
    first = out["log"].splitlines()[0]
    assert out["outcome"] == "unproven"
    assert first == f"final verify: req-2 UNVERIFIED at {SHA[:12]}: no live run"
    assert any(r.get("req") == "*report*" for r in leg.recs)  # the ledger still has the report
    rep = good_report(exp)  # every requirement passes, only a holdout scenario is unverified
    rep["scenarios"] = [{"id": "s1", "result": "UNVERIFIED"}]
    out = verify.evaluate(doc(rep, expected=exp), kit(FakeChange(code="c0de"), tmp=tmp_path))
    assert out["outcome"] == "unverified"


def test_verifier_eval_retries_a_bad_report_and_records_nothing(tmp_path: Path) -> None:
    exp = request()
    rep = good_report(exp)
    rep["requirements"].pop()
    leg = FakeChange()
    res = verify.evaluate(doc(rep, expected=exp), kit(leg, tmp=tmp_path))
    assert res["outcome"] == "unverified" and res["retry"] is True


# ---- mandatory receipts (A1-8): integrate and release-pr refuse on their own ----


def full_ledger(code: str = "c0de", digest: str | None = "d1") -> list[dict[str, Any]]:
    rows = [{"t": "verify", "req": r, "codeSha": code, "result": "PASS", "digest": digest, "M": "M1"}
            for r in ("req-1", "req-2")]  # fmt: skip
    return [accepted("M1", "T1"), accepted("M1", "T2"), gate_row(tree=code), *rows]


def test_integrate_refuses_each_missing_receipt() -> None:
    cases = {
        "verify": [r for r in full_ledger() if r.get("req") != "req-2"],
        "integrity": [r for r in full_ledger() if r.get("T") != "T2"],
    }
    for name, recs in cases.items():
        leg = FakeChange(recs=recs, holdout="d1")
        out = publish.integrate_run(doc(milestone=M1), kit(leg))["output"]
        assert out["status"] == "refused", name
        assert any(x.startswith(name) for x in out["missing"]), (name, out)


@pytest.mark.parametrize(("code", "merge", "release"), [(1, "moved", "ci-red"),
                                                        (3, "refused", "refused")])  # fmt: skip
def test_without_the_record_the_checks_run_and_what_is_not_good_goes_nowhere(
    monkeypatch: pytest.MonkeyPatch, code: int, merge: str, release: str
) -> None:
    fake_gate(monkeypatch)
    ran = []
    monkeypatch.setattr(gate_run, "evaluate",
                        lambda g: ran.append(1) or gate_run.GateResult(code=code))  # fmt: skip
    for old in ([], [{"t": "gate", "M": "M1", "codeSha": "c0de"}]):  # none, or of the old form
        recs = [*(r for r in full_release_ledger() if r["t"] != "gate"), *old]
        sh = FakeShell()
        k = kit(FakeChange(recs=recs, holdout="d1"), sh)
        out = publish.integrate_run(doc(milestone=M1, shipping=SHIP), k)["output"]
        assert out["status"] == merge
        out = publish.release_pr_run(release_doc(), k)["output"]
        assert out["status"] == release and out.get("reopenAt") == (code == 3 and "suites" or None)
        assert not [c for c in sh.calls if c[:2] == ["git", "push"] or c[:3] == ["gh", "pr", "create"]]
    assert len(ran) == 4


def test_a_requirement_whose_work_was_dropped_is_excused() -> None:
    recs = [r for r in full_ledger() if r.get("req") != "req-2"]
    recs = [x for x in recs if x.get("T") != "T2"] + [{"t": "dropped", "M": "M1", "T": "T2"}]
    assert receipts.milestone_missing(recs, M1, "c0de", "d1") == []


SHIP = {"integration": "integ", "spend": "release-pr", "base": "main"}


def release_doc(**extra: Any) -> dict[str, Any]:
    ins = {"shipping": SHIP, "milestones": [M1], "requirements": ["req-1", "req-2"], **extra}
    return doc(**ins)


def test_release_pr_checks_hold_and_spend_before_any_push() -> None:
    for ship, why in (
        ({**SHIP, "hold": True}, "holds"),
        ({**SHIP, "spend": "none"}, "paid CI"),
    ):
        leg, sh = FakeChange(recs=full_ledger()), FakeShell()
        out = publish.release_pr_run(release_doc(shipping=ship), kit(leg, sh))["output"]
        assert out["status"] == "held" and why in out["why"]
        assert sh.calls == []  # no push, no gh


def test_release_pr_absent_spend_is_no_limit_like_1x() -> None:
    ship = {k: v for k, v in SHIP.items() if k != "spend"}
    leg, sh = FakeChange(recs=[], holdout="d1"), FakeShell()
    out = publish.release_pr_run(release_doc(shipping=ship), kit(leg, sh))["output"]
    assert out["status"] == "refused"  # it got past the spend check to the receipts


def test_release_pr_refuses_without_receipts_before_pushing() -> None:
    sh = FakeShell()
    leg = FakeChange(recs=[], holdout="d1")
    out = publish.release_pr_run(release_doc(), kit(leg, sh))["output"]
    assert out["status"] == "refused" and out["missing"]
    assert not any(c[:2] == ["git", "push"] for c in sh.calls)  # only the scope check read git


def test_release_pr_refusal_for_a_missing_pass_says_where_to_reopen() -> None:
    unverified = [r for r in full_release_ledger() if r["t"] != "verify"]
    out = publish.release_pr_run(
        release_doc(), kit(FakeChange(recs=unverified, holdout="d1"), FakeShell())
    )
    # no verifier PASS is made only by the reviews: triage sees the failing requirement there
    assert out["output"]["status"] == "refused" and out["output"]["reopenAt"] == "reviews"


def full_release_ledger() -> list[dict[str, Any]]:
    return [*full_ledger(), gate_row(scope="release"), {"t": "merged", "kind": "milestone", "M": "M1"}]


# ---- the small steps ----


@pytest.mark.parametrize(
    ("ship", "ms", "route"),
    [
        ({"hold": True, "integration": "i"}, "M1", "hold"),
        ({"integration": "i"}, "M1", "integrate"),
        ({"spend": "release-pr"}, "M2", "local"),  # the last milestone: the release flow ships it
        ({"spend": "release-pr"}, "M1", "handoff"),
        ({"spend": "none"}, "M1", "local"),
        ({}, "M1", "handoff"),  # absent spend is no limit (1.x); only `hold` or `none` keeps local
    ],
)
def test_ship_policy_routes_before_any_push(ship: dict[str, Any], ms: str, route: str) -> None:
    ins = {"shipping": ship, "milestones": [{"id": "M1"}, {"id": "M2"}]}
    out = simple.ship_policy_run(doc(milestone={"id": ms}, **ins), kit(FakeChange()))
    assert simple.ship_policy_eval(doc(out["output"]), kit(FakeChange()))["outcome"] == route


def test_a_release_without_an_integration_branch_ships_as_a_pr() -> None:
    """f8: a plan made from an issue has no shipping block, and the release ended `local`, with
    no PR. In the release the last milestone is the PR; `hold` and `spend: none` still keep it."""
    for ship, want in (({}, "handoff"), ({"spend": "none"}, "local"), ({"hold": True}, "hold")):
        ins = {"shipping": ship, "milestones": [{"id": "M1"}], "release": True}
        out = simple.ship_policy_run(doc(milestone={"id": "M1"}, **ins), kit(FakeChange()))
        assert out["output"]["status"] == want, ship


def test_refresh_reports_a_merge_left_in_progress_as_a_conflict() -> None:
    leg = FakeChange()
    sh = FakeShell({"git rev-parse": (0, "abc1234\n")})  # MERGE_HEAD resolves
    out = simple.refresh_run(doc(), kit(leg, sh))
    assert out["output"]["status"] == "conflict" and out["output"]["mergeInProgress"] is True


def test_refresh_marks_the_owners_retry_in_the_ledger() -> None:
    sh = FakeShell({"git rev-parse": (0, "abc1234\n")})
    k = kit(FakeChange(), sh)
    k.fake_tasks = tasks = FakeTasks()
    simple.refresh_run(doc(), k)
    assert tasks.recs == []
    simple.refresh_run(doc(retry=True), k)
    assert tasks.recs == [{"t": "retry", "M": "M1"}]


def test_drop_failed_reverts_the_failing_requirements_tasks_and_records_the_item() -> None:
    recs = [accepted("M1", "T1"), accepted("M1", "T2"),
            {"t": "verify", "req": "req-1", "result": "FAIL", "M": "M1"}]  # fmt: skip
    tasks = FakeTasks()
    k = kit(FakeChange(recs=recs))
    k.fake_tasks = tasks
    res = simple.drop_run(doc(), k)
    assert tasks.calls == [("drop", ("T1",))]
    assert res["items"][0]["req"] == "req-1" and "reason" in res["items"][0]
    nothing = simple.drop_run(doc(), kit(FakeChange(recs=[accepted("M1", "T1")])))
    assert nothing["output"]["status"] == "none"


def test_ux_security_hardener_standards_and_scorer_evals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = [("curl --fail '/?q=<script>'", "red"), ("ruff check a.py", "red")]
    monkeypatch.setattr(review, "transcript", lambda d, k: ran)  # what the reviewer ran itself
    k = kit(FakeChange(), tmp=tmp_path)
    ok_check = {"check": "a11y", "verdict": "PASS"}
    assert review.ux_eval(doc({"checks": [ok_check]}), k)["outcome"] == "passed"
    bad = {"checks": [{"check": "a11y", "verdict": "FAIL"}]}
    assert review.ux_eval(doc(bad), k)["outcome"] == "findings"
    # a model-made verdict never decides: PASS over a failing check fails, no checks is no report
    assert review.ux_eval(doc({"verdict": "PASS", **bad}), k)["outcome"] == "findings"
    assert review.ux_eval(doc({"verdict": "PASS", "checks": []}), k)["outcome"] == "findings"
    assert review.ux_eval(doc({"verdict": "PASS"}), k)["outcome"] == "findings"

    # f5: only a defect of this change goes to the fix round, as a finding line with its file;
    # what was already so, or could not be checked, is an item for the owner
    fail = {"check": "a11y", "verdict": "FAIL", "evidence": "no focus ring", "file": "src/b.tsx"}
    old = {"check": "ia", "verdict": "OUT-OF-SCOPE", "evidence": "no title on the base"}
    env = {"check": "fidelity", "verdict": "BLOCKED", "evidence": "listen EPERM 4317"}
    res = review.ux_eval(doc({"checks": [fail, old, env]}), k)
    assert res["outcome"] == "findings" and "ia" not in res["log"] and "EPERM" not in res["log"]
    from factory_engine.stepkit.native import explicit_files

    assert explicit_files(res["log"]) == ["src/b.tsx"]
    assert {i["reason"].split(":")[0] for i in res["items"]} == set(review.UX_ITEM.values())
    res = review.ux_eval(doc({"checks": [old, env]}), k)
    assert res["outcome"] == "environment" and len(res["items"]) == 2
    res = review.ux_eval(doc({"checks": [old, ok_check]}), k)
    assert res["outcome"] == "passed" and len(res["items"]) == 1
    report = (tmp_path / "changes/x/evidence/M1/ux-report.md").read_text()
    assert "ia | OUT-OF-SCOPE | - | no title on the base" in report
    from factory_engine.loader import SHIPPED, load_stepdefs

    schema = load_stepdefs(SHIPPED / "steps")["ux-verifier"].output
    left = findings.open_items({"checks": [fail, old, ok_check]}, schema)
    assert [i["reason"] for i in left] == ["ux: a11y (src/b.tsx): no focus ring"]

    clean = [{"reviewer": r, "sha": SHA, "findings": []} for r in "ab"]
    both = {"sha": SHA, "reviews": clean}
    leg = FakeChange()
    assert review.security_eval(doc(both), kit(leg))["outcome"] == "passed"
    sec = leg.recs[0]
    assert (sec["t"], sec["req"], sec["result"], sec["rule"]) == ("verify", "security", "PASS", "-")
    assert sec["codeSha"] == "c0de" and sec["M"] == "M1" and sec["digest"] is None
    split = {**both, "reviews": [clean[0], {**clean[1], "sha": "other"}]}
    res = review.security_eval(doc(split), kit(FakeChange()))
    assert res["outcome"] == "findings" and res["retry"] is True  # not the same SHA: ask again
    blocker = {
        "severity": "blocker",
        "file": "a.py",
        "line": 3,
        "message": "xss",
        "rule": "xss",
        "repro": {"command": "curl --fail '/?q=<script>'", "observed": "red"},
    }
    fail = {**both, "reviews": [clean[0], {**clean[1], "findings": [blocker]}]}
    leg = FakeChange()
    res = review.security_eval(doc(fail), kit(leg, REPRO_FAILS))
    assert res["outcome"] == "findings" and "blocker a.py:3 xss" in res["log"]
    assert (leg.recs[0]["result"], leg.recs[0]["rule"]) == ("FAIL", "xss")
    assert len(leg.recs) == 1  # no attempt record: the batch fix round is charged as `review`
    minor = {"severity": "minor", "file": "a.py", "message": "hardening"}
    soft = {**both, "reviews": [clean[0], {**clean[1], "findings": [minor]}]}
    assert review.security_eval(doc(soft), kit(FakeChange()))["outcome"] == "passed"
    # a blocker or major without a repro is advice: the review passes and the finding is an item
    advice = {k: v for k, v in blocker.items() if k != "repro"}
    leg = FakeChange()
    res = review.security_eval(
        doc({**both, "reviews": [clean[0], {**clean[1], "findings": [advice]}]}), kit(leg)
    )
    assert res["outcome"] == "passed" and leg.recs[0]["result"] == "PASS"
    assert [i["reason"] for i in res["items"]] == [
        "security: blocker a.py:3 xss (no repro: advice)"
    ]
    blank = {**blocker, "repro": {"command": "  ", "observed": "red"}}  # an empty command is none
    res = review.security_eval(
        doc({**both, "reviews": [clean[0], {**clean[1], "findings": [blank]}]}), kit(FakeChange())
    )
    assert res["outcome"] == "passed" and len(res["items"]) == 1
    both_kinds = {**both, "reviews": [clean[0], {**clean[1], "findings": [advice, blocker]}]}
    res = review.security_eval(doc(both_kinds), kit(FakeChange(), REPRO_FAILS))
    assert res["outcome"] == "findings" and len(res["items"]) == 1
    # a model-made verdict is ignored; no findings array is not a review, never a clean one
    claim = {**both, "reviews": [clean[0], {"reviewer": "b", "sha": SHA, "verdict": "PASS"}]}
    leg = FakeChange()
    assert review.security_eval(doc(claim), kit(leg))["outcome"] == "findings"
    assert leg.recs[0]["rule"] == "review-incomplete"

    leg = FakeChange()
    assert (
        review.hardener_eval(doc({"ran": True, "survivors": 3}), kit(leg))["outcome"] == "survivors"
    )
    assert leg.recs[0] | {"n": 0} == {
        "t": "hardener", "M": "M1", "result": "ran", "round": 1, "survivors": 3, "n": 0,
    }  # fmt: skip
    leg = FakeChange(recs=[{"t": "hardener", "M": "M1", "result": "ran"}])
    assert review.hardener_eval(doc({"ran": True, "survivors": 3}), kit(leg))["outcome"] == "clean"
    assert leg.recs[-1]["round"] == 2  # a later round's survivors are recorded, never blocking
    skipped = review.hardener_eval(doc({"ran": False, "why": "no tool"}), kit(FakeChange()))
    assert skipped["outcome"] == "skipped"

    shell = FakeShell({"git rev-parse": (0, SHA)})
    major = {
        "severity": "major",
        "file": "a.py",
        "message": "breaks a rule",
        "repro": {"command": "ruff check a.py", "observed": "red"},
    }
    std = {"findings": [major], "report": "# r"}
    out = review.standards_eval(doc(std), kit(FakeChange(), REPRO_FAILS, tmp_path))
    assert out["outcome"] == "findings" and "major a.py breaks a rule" in out["log"]
    # no repro: advice, an open item
    plain = {"findings": [{k: v for k, v in major.items() if k != "repro"}], "report": "# r"}
    out = review.standards_eval(doc(plain), kit(FakeChange(), shell, tmp_path))
    assert out["outcome"] == "clean"
    assert [i["reason"] for i in out["items"]] == [
        "standards: major a.py breaks a rule (no repro: advice)"
    ]
    assert not list(tmp_path.glob("changes/x/evidence/M1/standards-*.md"))  # no per-SHA copy
    nit = {"findings": [{"severity": "nit", "file": "a.py", "message": "taste"}], "report": "r"}
    assert review.standards_eval(doc(nit), kit(FakeChange(), shell, tmp_path))["outcome"] == "clean"
    empty = review.standards_eval(
        doc({"findings": [], "report": "r"}), kit(FakeChange(), shell, tmp_path)
    )
    assert empty["outcome"] == "clean"
    for notreview in ({"verdict": "PASS", "report": "r"}, {"report": "r"}):  # no findings array
        res = review.standards_eval(doc(notreview), kit(FakeChange(), shell, tmp_path))
        assert (
            res["outcome"] == "findings" and res["retry"] is True and "not a review" in res["log"]
        )

    leg = FakeChange()
    hit = {"scores": [{"scorer": "scope-creep", "evidence": "e", "where": "w"}]}
    assert review.scorer_eval(doc(hit), kit(leg, tmp=tmp_path))["outcome"] == "scored"
    assert "SCORE scope-creep" in (tmp_path / "changes/x/evidence/M1/scores.md").read_text()
    assert [(r["t"], r["scorer"], r["M"]) for r in leg.recs] == [("score", "scope-creep", "M1")]
    review.scorer_eval(doc(hit), kit(leg, tmp=tmp_path))  # a milestone is scored once
    assert len(leg.recs) == 1
    none = FakeChange()
    review.scorer_eval(doc({"scores": [{"scorer": "invented"}]}), kit(none, tmp=tmp_path))
    assert none.recs == []  # an unknown scorer id is dropped, nothing blocks
    review.scorer_eval(doc({"scores": []}), kit(none, tmp=tmp_path))
    assert none.recs[0]["scorer"] == "none"


# ---- delta-apply (A1-6), on a real throwaway repo and the native spec patch ----


def _git(cwd: Path, *args: str) -> str:
    import subprocess

    p = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


def test_delta_apply_needs_fresh_full_coverage_then_patches_specs(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs/a.md").write_text("- req-9: old `text`\n")  # the delta quotes it bare
    delta_md = (
        "## specs/a.md\n### ADDED Requirements\n- req-1: When a, the system shall b\n"
        "### MODIFIED Requirements\n- req-9: (was) old text (now) new text\n"
    )
    (tmp_path / "changes/x").mkdir(parents=True)
    (tmp_path / "changes/x/delta.md").write_text(delta_md)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "plan")
    approved = _git(tmp_path, "rev-parse", "HEAD")
    change = {**CHANGE, "approved": approved}
    ms = {"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "covers": ["req-1"]}]}
    ins = {"change": change, "milestones": [ms], "requirements": ["req-1"]}
    stale = FakeChange(recs=[accepted("M1", "T1")], code="c0de", holdout="d1")
    k = Kit(change=stale, cwd=tmp_path, shell=RealShell())
    out = delta.run({"inputs": ins}, k)["output"]
    assert out["status"] == "withheld" and out["undelivered"] == ["req-1"]
    assert "req-1" not in (tmp_path / "specs/a.md").read_text()
    fresh = FakeChange(recs=[*full_ledger()[:1], *full_ledger()[2:]], code="c0de", holdout="d1")
    fresh.recs = [accepted("M1", "T1"),
                  {"t": "verify", "req": "req-1", "codeSha": "c0de", "result": "PASS", "digest": "d1"}]  # fmt: skip
    out = delta.run({"inputs": ins}, Kit(change=fresh, cwd=tmp_path, shell=RealShell()))["output"]
    assert out["status"] == "applied", out
    text = (tmp_path / "specs/a.md").read_text()
    assert "- req-1: When a, the system shall b" in text and "- req-9: new text" in text
    assert _git(tmp_path, "log", "-1", "--format=%s").startswith("chore(factory): apply the delta")
    # a base merge sends the candidate round again: the second pass changes nothing (defect 63)
    head = _git(tmp_path, "rev-parse", "HEAD")
    again = delta.run({"inputs": ins}, Kit(change=fresh, cwd=tmp_path, shell=RealShell()))
    assert again["output"] == {"status": "applied", "files": []}
    assert (tmp_path / "specs/a.md").read_text() == text
    assert _git(tmp_path, "rev-parse", "HEAD") == head


def test_delta_apply_writes_only_delivered_entries_and_adds_a_requirement_once(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit.kit import RealShell

    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs/a.md").write_text("- req-1: When a, the system shall b\n")  # an earlier run
    delta_md = (
        "## specs/a.md\n### ADDED Requirements\n- req-1: When a, the system shall b\n"
        "- req-2: When c, the system shall d\n"
    )
    (tmp_path / "changes/x").mkdir(parents=True)
    (tmp_path / "changes/x/delta.md").write_text(delta_md)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "plan")
    change = {**CHANGE, "approved": _git(tmp_path, "rev-parse", "HEAD")}
    ms = {"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "covers": ["req-1"]}]}
    fresh = FakeChange(code="c0de", holdout="d1")
    fresh.recs = [accepted("M1", "T1"),
                  {"t": "verify", "req": "req-1", "codeSha": "c0de", "result": "PASS", "digest": "d1"}]  # fmt: skip
    ins = {"change": change, "milestones": [ms], "requirements": ["req-1"], "withheld": ["req-2"]}
    out = delta.run({"inputs": ins}, Kit(change=fresh, cwd=tmp_path, shell=RealShell()))["output"]
    assert out == {"status": "applied", "files": []}, out  # req-1 is there, req-2 waits
    assert (tmp_path / "specs/a.md").read_text() == "- req-1: When a, the system shall b\n"


def test_delta_apply_ignores_spec_edits_the_base_made_after_the_approval(tmp_path: Path) -> None:
    """r3: a spec edit that landed on main after the plan was approved is not the delta's patch."""
    from factory_engine.stepkit.kit import RealShell

    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs/a.md").write_text("- req-9: old text\n- req-8: gone soon\n")
    (tmp_path / "changes/x").mkdir(parents=True)
    (tmp_path / "changes/x/delta.md").write_text(
        "## specs/a.md\n### ADDED Requirements\n- req-1: When a, the system shall b\n"
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "plan")
    change = {**CHANGE, "approved": _git(tmp_path, "rev-parse", "HEAD")}
    (tmp_path / "specs/a.md").write_text("- req-9: old text\n")  # the base drops req-8 later
    _git(tmp_path, "commit", "-qam", "base edits specs")
    ms = {"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "covers": ["req-1"]}]}
    fresh = FakeChange(code="c0de", holdout="d1")
    fresh.recs = [accepted("M1", "T1"),
                  {"t": "verify", "req": "req-1", "codeSha": "c0de", "result": "PASS", "digest": "d1"}]  # fmt: skip
    ins = {"change": change, "milestones": [ms], "requirements": ["req-1"]}
    out = delta.run({"inputs": ins}, Kit(change=fresh, cwd=tmp_path, shell=RealShell()))["output"]
    assert out["status"] == "applied", out
    assert "- req-1: When a, the system shall b" in (tmp_path / "specs/a.md").read_text()


def test_delta_apply_rebases_onto_a_moved_base(tmp_path: Path) -> None:
    """A base that took the plan's ids, quoted its text differently or already holds the new text
    does not park the release: the id moves on, quotes compare straight, the text lands once."""
    from factory_engine.stepkit.kit import RealShell

    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs/a.md").write_text(
        '- req-1: When a, the system shall do "old" things\n- req-2: other change\n'
        "- req-3: already new\n"
    )
    (tmp_path / "changes/x").mkdir(parents=True)
    (tmp_path / "changes/x/delta.md").write_text(
        "## specs/a.md\n### ADDED Requirements\n- req-2: When a, the system shall add\n"
        "### MODIFIED Requirements\n"
        "- req-1: (was) When a, the system shall do \u201cold\u201d things (now) it shall do new\n"
        "- req-3: (was) older (now) already new\n"
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "plan")
    change = {**CHANGE, "approved": _git(tmp_path, "rev-parse", "HEAD")}
    ms = {"id": "M1", "covers": ["req-2"], "tasks": [{"id": "T1", "covers": ["req-2"]}]}
    fresh = FakeChange(code="c0de", holdout="d1")
    fresh.recs = [accepted("M1", "T1"),
                  {"t": "verify", "req": "req-2", "codeSha": "c0de", "result": "PASS", "digest": "d1"}]  # fmt: skip
    ins = {"change": change, "milestones": [ms], "requirements": ["req-2"]}
    out = delta.run({"inputs": ins}, Kit(change=fresh, cwd=tmp_path, shell=RealShell()))["output"]
    assert out["status"] == "applied", out
    got = (tmp_path / "specs/a.md").read_text()
    assert "- req-4: When a, the system shall add" in got  # req-2 was taken: the next free id
    assert "- req-1: it shall do new" in got and "- req-2: other change" in got
    assert got.count("already new") == 1
    assert "req-2 -> req-4" in _git(tmp_path, "log", "-1", "--format=%B")


@pytest.mark.parametrize(
    ("heading", "specs", "status"),
    [
        ("docs/designs/a.md", False, "applied"),  # the living spec is a design document
        ("docs/designs/gone.md", False, "conflict"),  # it names a file the repo lacks
        ("docs/designs/a.md", True, "conflict"),  # a repo with specs/ keeps the strict rule
    ],
)
def test_delta_apply_writes_no_specs_in_a_repo_whose_living_spec_is_elsewhere(
    tmp_path: Path, heading: str, specs: bool, status: str
) -> None:
    from factory_engine.stepkit.kit import RealShell

    _git(tmp_path, "init", "-q", "-b", "main")
    for name in ["docs/designs/a.md", *(["specs/b.md"] if specs else [])]:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("# A\n")
    (tmp_path / "changes/x").mkdir(parents=True)
    (tmp_path / "changes/x/delta.md").write_text(
        f"## {heading}\n### ADDED Requirements\n- req-1: When a, the system shall b\n"
        "### MODIFIED Requirements\n- req-9: (was) old (now) new\n"
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "plan")
    head = _git(tmp_path, "rev-parse", "HEAD")
    ms = {"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "covers": ["req-1"]}]}
    fresh = FakeChange(code="c0de", holdout="d1")
    fresh.recs = [accepted("M1", "T1"),
                  {"t": "verify", "req": "req-1", "codeSha": "c0de", "result": "PASS", "digest": "d1"}]  # fmt: skip
    ins = {"change": {**CHANGE, "approved": head}, "milestones": [ms], "requirements": ["req-1"]}
    out = delta.run({"inputs": ins}, Kit(change=fresh, cwd=tmp_path, shell=RealShell()))["output"]
    assert out["status"] == status, out
    assert _git(tmp_path, "rev-parse", "HEAD") == head and (tmp_path / "specs").exists() == specs


# ---- sync-base (defect 63), on a real repo with an origin ----

PLAN_MD = "changes/x/plan.md"


def _repos(tmp_path: Path, block: str | None = '{"requirements": ["req-1"]}') -> tuple[Path, Path]:
    """origin (bare) with main holding plan.md (its json block `block`, none for None), and a
    release checkout one commit ahead."""
    origin, seed, work = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(seed))
    (seed / "changes/x").mkdir(parents=True)
    fenced = "" if block is None else f"```json factory\n{block}\n```\n\n"
    (seed / PLAN_MD).write_text(f"# plan\n\n{fenced}## Progress\n- created\n")
    (seed / "app.py").write_text("x = 1\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "plan")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    _git(work, "config", "merge.conflictStyle", "diff3")  # the user's style must not matter
    with (work / PLAN_MD).open("a") as f:
        f.write("GAP-FIX M1 round=1 files=app.py tests=\n")
    (work / "app.py").write_text("x = 2\n")
    _git(work, "commit", "-qam", "candidate")
    return seed, work


class TreeChange(FakeChange):
    """code_sha is the real tree of the code (app.py, lib.py), never changes/."""

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        assert cwd
        return _git(cwd, "rev-parse", f"{rev}:app.py") + _git(cwd, "ls-tree", rev, "lib.py")


def _sync(work: Path) -> dict[str, Any]:
    from factory_engine.stepkit.kit import RealShell

    ins = {"shipping": SHIP, "change": CHANGE}
    k = Kit(change=TreeChange(), cwd=work, shell=RealShell())
    out = simple.sync_run({"inputs": ins}, k)
    assert simple.sync_eval(out, k)["outcome"] == out["output"]["status"]
    return dict(out["output"])


def test_sync_is_a_no_op_when_nothing_came_in(tmp_path: Path) -> None:
    _, work = _repos(tmp_path)
    head = _git(work, "rev-parse", "HEAD")
    assert _sync(work)["status"] == "current"
    assert _git(work, "rev-parse", "HEAD") == head


def test_sync_unions_the_progress_log_and_merges(tmp_path: Path) -> None:  # r6
    seed, work = _repos(tmp_path)
    with (seed / PLAN_MD).open("a") as f:
        f.write("approved: abc1234\n")
    _git(seed, "commit", "-qam", "approved")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    pre = _git(work, "rev-parse", "HEAD")
    assert _sync(work)["status"] == "same-code"  # only plan.md came in: the receipts still hold
    # the verified candidate is the merge's first parent: release-pr advances the integration ref
    assert _git(work, "rev-parse", "HEAD^1") == pre
    text = (work / PLAN_MD).read_text()
    assert text == "# plan\n\n```json factory\n{\"requirements\": [\"req-1\"]}\n```\n\n" \
                   "## Progress\n- created\nGAP-FIX M1 round=1 files=app.py tests=\n" \
                   "approved: abc1234\n"  # fmt: skip
    assert _git(work, "status", "--porcelain") == ""
    assert _git(work, "rev-list", "--parents", "-1", "HEAD").count(" ") == 2  # a merge commit
    assert _sync(work)["status"] == "current"


def test_sync_of_a_base_that_changed_code_is_a_new_candidate(tmp_path: Path) -> None:
    seed, work = _repos(tmp_path)
    (seed / "lib.py").write_text("y = 1\n")
    _git(seed, "add", "lib.py")
    _git(seed, "commit", "-qm", "base code")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    assert _sync(work)["status"] == "merged"


@pytest.mark.parametrize("path", ["specs/api.md", ".factory/factory.yaml", "changes/y/plan.md"])
def test_sync_of_a_spec_the_checks_or_another_change_is_a_new_candidate(
    tmp_path: Path, path: str
) -> None:  # code_sha leaves these out, yet each can change what the candidate must prove
    seed, work = _repos(tmp_path)
    (seed / path).parent.mkdir(parents=True, exist_ok=True)
    (seed / path).write_text("changed\n")
    _git(seed, "add", path)
    _git(seed, "commit", "-qm", "base docs")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    assert _sync(work)["status"] == "merged"


def test_sync_of_only_this_runs_change_folder_keeps_the_receipts(tmp_path: Path) -> None:
    seed, work = _repos(tmp_path)
    (seed / "changes/x/evidence").mkdir(parents=True)
    (seed / "changes/x/evidence/note.md").write_text("n\n")
    _git(seed, "add", "changes")
    _git(seed, "commit", "-qm", "own folder")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    assert _sync(work)["status"] == "same-code"


def _base_commit(seed: Path, files: dict[str, str | None], msg: str = "base") -> None:
    for name, text in files.items():
        if text is None:
            _git(seed, "rm", "-q", name)
            continue
        (seed / name).parent.mkdir(parents=True, exist_ok=True)
        (seed / name).write_text(text)
        _git(seed, "add", name)
    _git(seed, "commit", "-qm", msg)
    _git(seed, "push", "-q", "origin", "HEAD:main")


def test_sync_of_a_rename_out_of_specs_into_the_change_folder_is_a_new_candidate(
    tmp_path: Path,
) -> None:  # git's --name-only names only the rename's destination, inside changes/x/
    seed, work = _repos(tmp_path)
    spec = "the contract\n" * 20
    _base_commit(seed, {"specs/api.md": spec})
    assert _sync(work)["status"] == "merged"
    _base_commit(seed, {"specs/api.md": None, "changes/x/api.md": spec}, "move")
    assert _sync(work)["status"] == "merged"


@pytest.mark.parametrize(
    "files",
    [
        {"changes/x/delta.md": "- req-1: When a, the system shall c\n"},
        {PLAN_MD: '# plan\n\n```json factory\n{"milestones": []}\n```\n\n## Progress\n- created\n'},
    ],
)
def test_sync_of_this_runs_own_requirement_inputs_is_a_new_candidate(
    tmp_path: Path, files: dict[str, str | None]
) -> None:
    seed, work = _repos(tmp_path)
    _base_commit(seed, files)
    assert _sync(work)["status"] == "merged"


@pytest.mark.parametrize("block", [None, "{not json"])
def test_sync_of_a_plan_whose_json_block_cannot_be_read_is_a_new_candidate(
    tmp_path: Path, block: str | None
) -> None:  # an unreadable block on both sides is no proof the requirements stayed the same
    seed, work = _repos(tmp_path, block)
    _base_commit(seed, {PLAN_MD: (seed / PLAN_MD).read_text() + "approved: abc1234\n"})
    assert _sync(work)["status"] == "merged"


def test_sync_leaves_any_other_conflict_in_progress_for_a_builder(tmp_path: Path) -> None:
    seed, work = _repos(tmp_path)
    (seed / "app.py").write_text("x = 3\n")
    _git(seed, "commit", "-qam", "base change")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    out = _sync(work)
    assert out["status"] == "conflict" and out["conflicted"] == ["app.py"]
    assert _git(work, "rev-parse", "-q", "--verify", "MERGE_HEAD")  # still in progress
    again = _sync(work)  # never merges on top of an open merge
    assert again["status"] == "conflict" and again["mergeInProgress"] is True


def test_sync_names_the_pr_in_the_first_log_line_of_a_conflict(tmp_path: Path) -> None:
    from factory_engine.stepkit.kit import RealShell

    seed, work = _repos(tmp_path)
    (seed / "app.py").write_text("x = 3\n")
    _git(seed, "commit", "-qam", "base change")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    ins = {"shipping": SHIP, "change": CHANGE, "pr": "161"}
    out = simple.sync_run({"inputs": ins}, Kit(change=TreeChange(), cwd=work, shell=RealShell()))
    assert out["log"].splitlines()[0].startswith("PR 161: merging main conflicts in app.py")


def test_union_drops_a_diff3_base_section() -> None:
    text = "a\n<<<<<<< ours\nb\nc\n||||||| base\nb\n=======\nb\nd\n>>>>>>> theirs\ne\n"
    assert simple.union_progress(text) == "a\nb\nc\nd\ne\n"


def test_architecture_eval_names_stale_sections_and_missing_decisions(tmp_path: Path) -> None:
    k = kit(FakeChange(), tmp=tmp_path)
    ok = doc({"stale": [], "missing": [], "report": "current"})
    assert review.architecture_eval(ok, k)["outcome"] == "current"
    stale = doc({"stale": ["Modules"], "missing": ["a queue"], "report": "r"})
    out = review.architecture_eval(stale, k)
    assert out["outcome"] == "stale" and "Modules" in out["log"] and "a queue" in out["log"]
    gone = doc({"stale": [], "missing": ["a queue"], "report": "r"})
    assert review.architecture_eval(gone, k)["outcome"] == "adr-missing"
    assert not list(tmp_path.glob("changes/x/evidence/M1/architecture-*.md"))


def test_evidence_is_written_where_1x_reads_it_and_never_dirties_the_tree(tmp_path: Path) -> None:
    import subprocess

    from factory_engine.stepkit.kit import write_evidence

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    write_evidence(tmp_path, "changes/s/evidence/M1/verify-abc.md", "report\n")
    write_evidence(tmp_path, "changes/s/evidence/M1/scores.md", "SCORE none\n")
    assert (tmp_path / "changes/s/evidence/M1/verify-abc.md").read_text() == "report\n"
    status = subprocess.run(
        ["git", "-C", str(tmp_path), "status", "--porcelain"], capture_output=True, text=True
    ).stdout
    assert status == ""
    exclude = (tmp_path / ".git/info/exclude").read_text()
    assert exclude.count("changes/*/evidence/") == 1


def test_a_refused_fix_is_never_done() -> None:
    from factory_engine.stepkit import simple

    k = kit(FakeChange())
    assert simple.fix_eval({"output": {"status": "failed"}}, k)["outcome"] == "exhausted"
    assert simple.fix_eval({"output": {"status": "done"}}, k)["outcome"] == "done"


def test_the_fix_ledger_keeps_only_well_formed_refutations_and_decisions() -> None:
    from factory_engine.stepkit.native import _ledger

    out = {
        "refuted": [
            {"finding": "major a.py x", "reason": "it is covered"},
            {"finding": "no reason"},
            3,
        ],
        "decisions": ["kept the old name", "", 5],
    }
    assert _ledger(out) == {
        "refuted": [{"finding": "major a.py x", "reason": "it is covered"}],
        "decisions": ["kept the old name"],
    }
    assert _ledger(None) == {"refuted": [], "decisions": []}


def test_premise_verdict_is_computed_in_code_and_needs_evidence() -> None:
    from factory_engine.stepkit.premise import premise_eval

    k = kit(FakeChange())
    proof = [{"command": "git grep -n foo", "result": "src/a.py:3: def foo"}]
    assert (
        premise_eval({"output": {"verdict": "false-premise", "evidence": proof}}, k)["outcome"]
        == "blocked"
    )
    no_proof = premise_eval({"output": {"verdict": "false-premise", "evidence": []}}, k)
    assert no_proof["outcome"] == "holds" and "without evidence" in no_proof["log"]
    assert premise_eval({"output": {"verdict": "unclear"}}, k)["outcome"] == "holds"


def test_release_pr_body_names_the_stations_switched_off() -> None:
    sh = FakeShell({"git rev-parse": (0, SHA), "gh pr": (0, "https://example.test/o/r/pull/7")})
    sh.replies["gh pr list"] = (1, "")
    leg = FakeChange(recs=full_release_ledger(), holdout="d1")
    publish.release_pr_run(release_doc(stationsOff=["ux", "security"]), kit(leg, sh))
    create = next(c for c in sh.calls if c[:3] == ["gh", "pr", "create"])
    assert "- **Stations off for this run:** ux, security" in create[create.index("--body") + 1]
    assert "Stations off" not in publish.pr_body("x", [])


def test_release_pr_flags_capture_gaps_for_sampling_and_labels_the_pr() -> None:
    sh = FakeShell({"git rev-parse": (0, SHA), "gh pr": (0, "https://example.test/o/r/pull/7")})
    sh.replies["gh pr list"] = (1, "")
    flag = {"t": "proof", "flags": {"req-1": "no `record stop` after the end-state read"}}
    leg = FakeChange(recs=[*full_release_ledger(), flag], holdout="d1")
    publish.release_pr_run(release_doc(), kit(leg, sh))
    create = next(c for c in sh.calls if c[:3] == ["gh", "pr", "create"])
    body = create[create.index("--body") + 1]
    assert "- **Flagged for sampling:** req-1: no `record stop`" in body
    assert ["gh", "pr", "edit", "7", "--add-label", publish.SAMPLE_LABEL] in sh.calls
    assert "Flagged for sampling" not in publish.pr_body("x", [])


# ---- review-triage: one fix round for every review of the candidate ----


def triage(**ins: Any) -> dict[str, Any]:
    from factory_engine.stepkit import simple

    d = {"inputs": {"milestone": {"id": "M1"}, **ins}}
    k = kit(FakeChange())
    out = simple.triage_run(d, k)["output"]
    return {**simple.triage_eval({"output": out}, k), **out}


def test_triage_is_clean_when_no_review_failed() -> None:
    got = triage(security="passed", verify="passed", standards="clean", architecture="current")
    assert got["outcome"] == "clean" and triage(security="skipped")["outcome"] == "clean"


def test_triage_sends_every_failing_review_into_one_fix_round() -> None:
    got = triage(
        security="findings",
        securityLog="major a.py:1 x",
        standards="architecture",
        standardsLog="minor b.md y",
        architecture="current",
        verify="passed",
        rounds=0,
    )
    assert got["outcome"] == "fix" and got["failing"] == ["security", "standards"]
    assert got["architecture"] is True  # standards found agent/architecture files
    assert got["code"] is True
    assert got["log"] == "## security\nmajor a.py:1 x"  # the architecture files go to their fixer
    arch = triage(architecture="stale", architectureLog="stale: Modules")
    assert arch["outcome"] == "fix" and arch["architecture"] is True
    assert triage(security="findings", rounds=0)["architecture"] is False


def test_triage_code_is_false_for_an_architecture_only_round() -> None:
    arch = triage(architecture="stale", architectureLog="stale: Modules", rounds=0)
    assert arch["code"] is False and arch["log"] == ""
    std = triage(standards="architecture", standardsLog="minor b.md y", rounds=0)
    assert std["code"] is False and std["architecture"] is True and std["log"] == ""
    both = triage(standards="findings", standardsLog="major a.py:1", architecture="stale", rounds=0)
    assert both["code"] is True and both["log"] == "## standards\nmajor a.py:1"
    assert triage(verify="bug", verifyLog="req-1", rounds=0)["code"] is True


def test_triage_parks_when_the_architecture_check_still_fails_after_the_builders_turn() -> None:
    log = "ARCHITECTURE.md does not mention: dependency left-pad (package.json)"
    again = triage(architecture="stale", architectureLog=log, rounds=0, architectureRounds=1)
    assert again["outcome"] == "park" and "left-pad" in again["note"]
    out = simple.triage_run(
        doc(architecture="stale", architectureLog=log, rounds=0, architectureRounds=1),
        kit(FakeChange()),
    )["output"]
    assert out["reopenAt"] == "reviews" and out["recheck"] == {"architecture": True}
    assert triage(architecture="stale", architectureLog=log, rounds=1)["outcome"] == "park"


def test_triage_gives_a_failing_requirement_a_second_round_then_parks() -> None:
    assert triage(verify="bug", verifyLog="req-1 fails", rounds=1)["outcome"] == "fix"
    got = triage(verify="gap", verifyLog="req-1 fails", rounds=2)
    assert got["outcome"] == "park" and "req-1 fails" in got["note"]
    assert triage(verify="bug", rounds=1, fixed="exhausted")["outcome"] == "park"


def test_triage_leaves_what_a_round_did_not_fix_as_open_items() -> None:
    major = {
        "severity": "major",
        "file": "a.ts",
        "line": 3,
        "message": "bad",
        "reproduced": True,
    }
    minor = {"severity": "minor", "file": "a.ts", "message": "nit"}
    got = triage(security="findings", securityOut={"findings": [major, minor]},
                 standards="findings", standardsLog="\n  first line\nsecond", standardsOut={},
                 rounds=1)  # fmt: skip
    assert got["outcome"] == "done"
    assert got["items"] == [
        {"reason": "security: major a.ts:3 bad", "finding": major, "review": "security"},
        {"reason": "standards: first line"},
    ]
    spent = triage(standards="findings", standardsLog="x", rounds=0, fixed="exhausted")
    assert spent["outcome"] == "done" and spent["items"] == [{"reason": "standards: x"}]


def test_triage_names_the_reviews_the_next_pass_runs_again() -> None:
    got = triage(security="findings", standards="architecture", architecture="current",
                 verify="bug", rounds=0)  # fmt: skip
    assert got["recheck"] == {"security": True, "standards": True}  # final-verify always runs
    assert triage(architecture="stale", rounds=0)["recheck"] == {"architecture": True}
    assert triage(security="passed", verify="passed")["recheck"] == {}
    assert triage(security="findings", rounds=1)["recheck"] == {}  # the round is spent: no pass
    assert triage(verify="bug", rounds=2)["recheck"] == {}
    assert triage(security="findings", rounds=0, fixed="exhausted")["recheck"] == {}


def test_triage_never_lists_advice_as_a_failing_finding() -> None:
    advice = {"severity": "major", "file": "a.ts", "message": "maybe"}
    got = triage(security="findings", securityOut={"findings": [advice]}, rounds=1)
    assert got["items"] == [{"reason": "security: findings"}]  # no finding: only the outcome


def test_verifier_prepare_hands_over_the_latest_builder_evidence_per_requirement(
    tmp_path: Path,
) -> None:
    def ev(ms: str, req: str, result: str) -> dict[str, Any]:
        return {"t": "evidence", "M": ms, "T": "T1", "req": req, "command": "c", "observed": "o",
                "result": result, "sha": "s"}  # fmt: skip

    recs = [accepted("M1", "T1"), ev("M1", "req-1", "FAIL"), ev("M1", "req-1", "PASS"),
            ev("M9", "req-9", "PASS")]  # fmt: skip
    shell = FakeShell({"git rev-parse": (0, SHA + "\n")})
    out = verify.prepare(doc(milestones=[M1]), kit(FakeChange(recs=recs), shell, tmp_path))
    got = out["output"]["inputs"]["builderEvidence"]
    assert [(e["req"], e["result"]) for e in got] == [("req-1", "PASS")]


@pytest.mark.parametrize(
    ("flow", "sid", "mod", "fns", "ins"),
    [
        ("milestone", "verify", verify, ("prepare", "evaluate"),
         {"cadence": "lean", "run": {"verify": False}}),
        ("release", "harden", review, ("hardener_prepare", "hardener_eval"), {"commands": []}),
        ("release", "score", review, ("scorer_prepare", "scorer_eval"), {}),
    ],
)  # fmt: skip
def test_every_prepare_skip_routes_through_its_flow(
    tmp_path: Path, flow: str, sid: str, mod: Any, fns: tuple[str, str], ins: dict[str, Any]
) -> None:
    # the skip paths no run took while the script port dropped `skip`: prepare, the port's own
    # parse, then eval on the skipped output must land on a key of the step's `next` map
    k = kit(FakeChange(), tmp=tmp_path)
    prep = parse_stdout(json.dumps(getattr(mod, fns[0])(doc(**ins), k), default=str))
    assert prep and prep.output and prep.output.get("skip") is True
    res = getattr(mod, fns[1])(doc(prep.output.get("output") or {}, **ins), k)
    step = load_flow(SHIPPED / "flows" / f"{flow}.yaml").by_id()[sid]
    assert res.get("outcome") in step.next, f"{sid}: {res}"


def test_ux_second_visit_rechecks_only_failures_and_carries_the_rest(tmp_path: Path) -> None:
    from factory_engine.stepkit import app

    k = kit(FakeChange(), tmp=tmp_path)
    p1 = {"check": "fidelity", "verdict": "PASS", "evidence": "matches"}
    p2 = {"check": "ia", "verdict": "OUT-OF-SCOPE", "evidence": "old"}
    f1 = {"check": "a11y", "verdict": "FAIL", "evidence": "no focus", "file": "a.tsx"}
    prev = {"checks": [p1, p2, f1]}

    # no previous, or a previous with nothing to re-check: exactly as before
    assert "recheck" not in app.prepare(doc(), k)["output"]["inputs"]
    only_pass = {"checks": [p1, p2]}
    assert "recheck" not in app.prepare(doc(previous=only_pass), k)["output"]["inputs"]
    res = review.ux_eval(doc({"checks": [p1]}, previous=only_pass), k)
    assert res["outcome"] == "passed" and len(res["items"]) == 0
    assert "carried" not in (tmp_path / "changes/x/evidence/M1/ux-report.md").read_text()

    # a FAIL row is the whole recheck list; the PASS rows carry with the prefix
    got = app.prepare(doc(previous=prev), k)["output"]["inputs"]
    assert got["recheck"] == [f1]
    fixed = {"check": "a11y", "verdict": "PASS", "evidence": "focus ring", "file": "a.tsx"}
    res = review.ux_eval(doc({"checks": [fixed]}, previous=prev), k)
    assert res["outcome"] == "passed"
    report = (tmp_path / "changes/x/evidence/M1/ux-report.md").read_text()
    assert "fidelity | PASS | - | carried from the previous visit: matches" in report
    assert "ia | OUT-OF-SCOPE | - | carried from the previous visit: old" in report

    # a rechecked row that still fails goes back to the fix round
    still = {**f1, "evidence": "still no focus"}
    res = review.ux_eval(doc({"checks": [still]}, previous=prev), k)
    assert res["outcome"] == "findings" and "a.tsx" in res["log"]


def test_ux_a_row_sent_for_recheck_never_vanishes_and_the_output_keeps_every_row(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit import app

    k = kit(FakeChange(), tmp=tmp_path)
    p1 = {"check": "fidelity", "verdict": "PASS", "evidence": "matches"}
    f1 = {"check": "a11y", "verdict": "FAIL", "evidence": "no focus", "screen": "home"}
    f2 = {"check": "a11y", "verdict": "FAIL", "evidence": "no label", "screen": "cart"}
    prev = {"checks": [p1, f1, f2]}
    assert len(app.prepare(doc(previous=prev), k)["output"]["inputs"]["recheck"]) == 2

    # the agent returns one PASS: the other screen stays failed, it is not a pass
    fixed = {**f1, "verdict": "PASS", "evidence": "ring"}
    res = review.ux_eval(doc({"checks": [fixed]}, previous=prev), k)
    assert res["outcome"] == "findings"
    rows = res["output"]["checks"]
    assert {(c["screen"], c["verdict"]) for c in rows if "screen" in c} == {
        ("home", "PASS"), ("cart", "FAIL")}  # fmt: skip
    cart = next(c for c in rows if c.get("screen") == "cart")
    assert cart["evidence"] == "not re-checked on this visit"
    assert any(c["check"] == "fidelity" and "carried" in c["evidence"] for c in rows)

    # the merged rows are the next visit's `previous`: the carried pass is still there
    third = review.ux_eval(
        doc({"checks": [{**f2, "verdict": "PASS", "evidence": "label"}]}, previous=res["output"]), k
    )
    assert third["outcome"] == "passed"
    assert any(c["check"] == "fidelity" for c in third["output"]["checks"])
    assert not any(
        "carried from the previous visit: carried" in c["evidence"]
        for c in third["output"]["checks"]
    )


def test_real_shell_timeout_allows_a_long_gate() -> None:
    from factory_engine.stepkit import kit

    assert kit.TIMEOUT >= 1800


def _final_without_holdouts(tmp: Path, **ins: Any) -> tuple[Kit, dict[str, Any]]:
    from factory_engine.stepkit.kit import RealShell

    root, _ = _check_repo(
        tmp, "#!/usr/bin/env bash\ntrue\n", "checks:\n  - command: scripts/ci-local\n"
    )
    if ins.get("previous"):
        _aged(root, ins["previous"])
    leg = FakeChange(recs=[accepted("M1", "T1"), accepted("M1", "T2")], holdout=None)
    k = Kit(change=leg, cwd=root, shell=RealShell())
    return k, verify.prepare(doc(milestones=[M1], scope="final", **ins), k)


def test_a_change_with_no_stored_scenarios_tells_the_verifier_not_to_fail_for_them(
    tmp_path: Path,
) -> None:
    """A missing set is one owner item, never the reason every requirement is UNVERIFIED."""
    _, out = _final_without_holdouts(tmp_path, previous=None)
    assert out["output"]["inputs"]["expected"]["holdoutsMissing"] is True
    prompt = (SHIPPED / "steps" / "verifier" / "prompt.md").read_text()
    assert "holdoutsMissing" in prompt


def test_the_final_verify_reports_a_missing_scenario_set_once_as_one_item(tmp_path: Path) -> None:
    prev = {**_previous(), "holdoutDigest": None}
    k, out = _final_without_holdouts(tmp_path, previous=prev)
    res = verify.evaluate(doc(out["output"], milestones=[M1], scope="final"), k)
    assert res["outcome"] == "passed", res
    assert [i["reason"] for i in res["items"]] == ["hidden scenarios missing for this change"]
    # a milestone verify never asks for the whole set: no item there
    m = verify.evaluate(doc(out["output"], milestones=[M1]), k)
    assert not m.get("items")


def test_delta_apply_derives_the_spec_file_of_a_delta_that_names_none(tmp_path: Path) -> None:
    from factory_engine import spec_patch
    from factory_engine.stepkit.kit import RealShell

    slug = "2026-11-24-saved-searches"
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs/a.md").write_text("- req-9: old text\n")
    delta_md = (
        "### ADDED Requirements\n- req-1: When a, the system shall b\n"
        "### MODIFIED Requirements\n- req-9: (was) old text (now) new text\n"
    )
    (tmp_path / "changes" / slug).mkdir(parents=True)
    (tmp_path / "changes" / slug / "delta.md").write_text(delta_md)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "plan")
    base = _git(tmp_path, "rev-parse", "HEAD")
    change = {**CHANGE, "slug": slug, "approved": base}
    ms = {"id": "M1", "covers": ["req-1"], "tasks": [{"id": "T1", "covers": ["req-1"]}]}
    fresh = FakeChange(code="c0de", holdout="d1")
    fresh.recs = [accepted("M1", "T1"),
                  {"t": "verify", "req": "req-1", "codeSha": "c0de", "result": "PASS", "digest": "d1"}]  # fmt: skip
    ins = {"change": change, "milestones": [ms], "requirements": ["req-1"]}
    out = delta.run({"inputs": ins}, Kit(change=fresh, cwd=tmp_path, shell=RealShell()))["output"]
    new = "specs/2026-11/2026-11-24__saved-searches.md"
    assert out["status"] == "applied" and sorted(out["files"]) == [new, "specs/a.md"], out
    assert "- req-1: When a" in (tmp_path / new).read_text()
    for path in (new, "specs/a.md"):  # the integrity check accepts the same commit
        assert spec_patch.check(str(tmp_path), base, f"{base}:changes/{slug}/delta.md", path)


@pytest.mark.parametrize(("head", "stop"), [("aaa", "triage"), ("bbb", "suites")])
def test_a_retry_of_a_requirement_park_verifies_again_only_when_the_candidate_moved(
    head: str, stop: str
) -> None:
    from factory_engine.executor import Executor
    from factory_engine.fakes import ScriptedPorts
    from factory_engine.loader import load_stepdefs
    from factory_engine.ports import Result
    from factory_engine.stepkit import simple
    from factory_engine.store import MemoryStore

    change = FakeChange()
    change.code_sha = lambda ref, *a: head if ref == "HEAD" else ref  # type: ignore[method-assign]

    class Ports_(ScriptedPorts):  # the real triage on the stored verdicts, the rest scripted
        def run(self, call: Any) -> Result:
            if call.step != "triage" or call.phase == "prepare":
                return super().run(call)
            fn = simple.triage_run if call.phase == "run" else simple.triage_eval
            out = fn({"inputs": call.inputs, "output": call.output}, kit(change))
            return Result(outcome=out.get("outcome"), output=out.get("output"))

    root = Path(simple.__file__).parents[1]
    store = MemoryStore()
    ports = Ports_({"suites": ["environment"]})
    ex = Executor(load_flow(root / "flows" / "release.yaml"), load_stepdefs(root / "steps"), store,
                  ports.ports)  # fmt: skip
    ex.start({"milestone": {"id": "M1"}, "milestones": [], "change": {}})

    def parked(r: Any) -> None:
        r.status, r.current, r.reason = "park", "triage", "final-verify still fails"
        r.visits.update({"triage": 1, "final-verify": 1, "fix-all": 2})
        r.outcomes.update({"triage": "park", "final-verify": "gap"})
        r.data["final-verify"] = {"output": {"testedRevision": "aaa"}, "log": "req-1 fails"}
        r.data["triage"] = {"output": {"status": "park"}}  # stored by an engine before this one

    store.update(parked)
    rec = ex.run(resume=True)
    assert (rec.status, rec.current) == ("park", stop), rec.reason
