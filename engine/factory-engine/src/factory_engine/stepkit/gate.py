"""gate-suites and gate-receipt (A1-1), over `gate_run`.

gate-suites first runs the project's own checks (format, types, structure: `checks:`), so what a
merge of the base or a repair broke is said in minutes, not after hours of suites. Then it runs
integrity, the rule test and the plan's suites on the candidate and the base (detached jobs,
checkpointed by input) and waits for them inside the step: a resume finds a job by its input and
goes on waiting. It returns `pending` with a job id and a deadline only when nothing is left to
wait for and still no verdict (A1-10), and `environment` when a suite failed for the environment
twice (a missing tool is not a builder's to fix, 23/31).
The security review is not part of the suites: at the release, gate-receipt needs its PASS on the
same SHA (a milestone's gate does not: security runs once, on the release candidate).

gate-receipt checks that the suites result in the run record and (at the release) the security PASS
are for the current candidate, and that every ADR the approved plan lists exists with its sections
filled in (D12), then runs the gate once more over the cached checkpoints and appends the `gate`
record.
"""

from __future__ import annotations

from typing import Any

from factory_engine import gate_run
from factory_engine.plancheck import setup_command
from factory_engine.stepkit import receipts, told, verify
from factory_engine.stepkit.adr import adr_problems
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result

JOB_WINDOW = 960.0  # one detached suite has a 900 s limit, or the plan's own
CHECKS = "the project's checks"
PENDING = 3  # the gate's code while a detached run is live


def window(g: gate_run.Gate) -> float:
    """How long a look at the detached job counts as a live wait."""
    limits = [gate_run.suite_timeout(s) for s in gate_run.suites_in(g.plan)]
    return max([JOB_WINDOW, *(t + 60.0 for t in limits)])


def cheap_first(doc: dict[str, Any], kit: Kit, g: gate_run.Gate) -> dict[str, Any] | None:
    """The step's answer when the project's own checks fail on this candidate: no suite starts.
    None when they pass, or when the repo names none (the verifier's step judges that)."""
    ins = inputs(doc)
    if ins.get("release"):
        ins["scope"] = "final"  # there a change of documentation alone skips them
    rc, head = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)
    # a flow frozen by an older engine does not hand it over: the approved plan has it
    setup = str(ins["setup"] or "") if "setup" in ins else setup_command(g.plan)
    head = head.strip() if rc == 0 else "HEAD"
    out = verify.repo_checks(ins, kit, head, setup)
    if out.ok:
        if out.ran and out.status == "pass":
            kit.change.add(verify.checks_record(out, kit, milestone_of(doc)["id"], head, setup))
        return None
    states = {CHECKS: "failed", **{str(s["name"]): "not run" for s in gate_run.suites_of(g)}}
    said = {"code": 1, "failed": ["checks"], "pending": False, "environment": out.env,
            "sha": g.code(g.top), "checks": states}  # fmt: skip
    return result(output=said, log=f"{told.CHECKS_FAILED} {out.tails()}")


def suites_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    m = milestone_of(doc)
    g = gate_run.Gate.from_doc(doc, kit)
    if stopped := cheap_first(doc, kit, g):
        return stopped
    r = gate_run.settle(g)
    sha = g.code(g.top)
    out = {
        "code": r.code,
        "failed": r.failed,
        "pending": r.pending,
        "environment": r.environment,
        "sha": sha,
        "checks": r.checks,
    }
    job = {"id": f"gate-{m['id']}-{(sha or 'head')[:12]}", "deadline": kit.now() + window(g)}
    log = "\n".join(r.lines[-40:])
    live = r.pending and not set(r.failed) - {"tests"}  # no job outlives a non-suite failure
    return result(output=out, log=log, pending=job if live else None, items=r.items or None)


def suites_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    if out.get("pending") and not set(out.get("failed") or []) - {"tests"}:
        return {"outcome": "pending"}  # integrity, rule test or target failed: no suite fixes that
    if out.get("environment"):  # a second environment failure: no builder can fix it, park
        return {
            "outcome": "environment",
            "log": "the environment lacks what the plan's setup installs",
        }
    if out.get("failed") or out.get("code") not in (0, 1):
        failed = ", ".join(out.get("failed") or []) or f"gate exit {out.get('code')}"
        return {"outcome": "failed", "log": f"failed: {failed}"}
    if out.get("code") == 1:
        return {"outcome": "failed", "log": "the gate failed with no part named"}
    return {"outcome": "passed"}


def receipt_problems(doc: dict[str, Any], kit: Kit) -> list[str]:
    ins, m = inputs(doc), milestone_of(doc)
    sha = kit.change.code_sha("HEAD", kit.cwd)
    suites = ins.get("suites") or {}
    problems = []
    if suites.get("sha") != sha or suites.get("pending") or suites.get("code") not in (0, 1):
        problems.append(f"{receipts.STALE_SUITES} {sha}")
    if receipts.needs_security(list(ins.get("milestones") or [])):  # the release only
        rows = [
            r
            for r in kit.change.records()
            if r.get("t") == "verify" and r.get("req") == "security" and r.get("codeSha") == sha
        ]
        passed = bool(rows) and rows[-1].get("result") == "PASS"
        # the batch rule skipped the re-review after a fix round: the milestone's last verdict
        # stands, a review that never ran does not
        recs, ms = kit.change.records(), str(m.get("id"))
        stands = (
            ins.get("securityOutcome") == "skipped"
            and receipts.security_verdict(recs, ms) == "PASS"
        )
        if not (passed or stands or receipts.security_open(recs, ms)):
            problems.append(f"no security PASS for the candidate code {sha}")
    problems += adr_problems(dict(ins.get("change") or {}), kit.cwd, kit.shell)  # D12, mandatory
    return problems


def receipt_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    problems = receipt_problems(doc, kit)
    if problems:
        out: dict[str, Any] = {"code": None, "problems": problems}
        if any(p.startswith(receipts.STALE_SUITES) for p in problems):
            out["reopenAt"] = "suites"  # only a fresh suites run on this code can answer it
        return result(output=out, log="; ".join(problems))
    g = gate_run.Gate.from_doc(doc, kit)
    r = gate_run.settle(g)  # the suites are checkpointed: this reads, it does not run
    if r.code == 0 and (moved := receipt_problems(doc, kit)):  # the checkout moved meanwhile
        return result(
            output={"code": None, "problems": moved, "reopenAt": "suites"}, log="; ".join(moved)
        )
    if r.code == 0:
        gate_run.record_gate(g, r.checks)
    # a suite still running is a poll of its job, not a repeat visit the loop guard counts
    m, sha = milestone_of(doc), g.code(g.top)
    job = {"id": f"gate-{m['id']}-{(sha or 'head')[:12]}", "deadline": kit.now() + window(g)}
    return result(
        output={"code": r.code, "problems": []}, log="\n".join(r.lines[-30:]),
        pending=job if r.code == PENDING else None,
    )  # fmt: skip


def receipt_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    if out.get("problems") or out.get("code") is None:
        return {"outcome": "failed", "log": "; ".join(out.get("problems", []))}
    if out.get("code") == PENDING:
        return {"outcome": "pending"}
    return {"outcome": "passed" if out.get("code") == 0 else "failed"}
