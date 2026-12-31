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
SAID = {"PASS": "passed", "FAIL": "failed", "UNCHECKED": "not run", "SKIPPED": "not run"}
PENDING = 3  # the gate's code while a detached run is live


def window(g: gate_run.Gate) -> float:
    """How long a look at the detached job counts as a live wait."""
    limits = [gate_run.suite_timeout(s) for s in gate_run.suites_in(g.plan)]
    return max([JOB_WINDOW, *(t + 60.0 for t in limits)])


def look(doc: dict[str, Any], kit: Kit, g: gate_run.Gate) -> dict[str, Any]:
    """Every required check on the commit that is checked out, the project's own before any suite:
    when those fail, no suite starts. `log` says why it is red."""
    ins, rc_head = inputs(doc), kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)
    head = rc_head[1].strip() if rc_head[0] == 0 else "HEAD"
    if g.scope == "release":
        ins["scope"] = "final"  # there a change of documentation alone skips them
    # before any check: a repair that finds the target moved asks for a new look and builds nothing
    gate_run.repin_to_cut(g, gate_run.state(g))
    setup, base = setup_command(g.plan), str((ins.get("change") or {}).get("approved") or "")
    own = verify.repo_checks(ins, kit, head, setup)
    result_ = own.status.upper() if own.ran else "SKIPPED"
    out = {"code": 1, "failed": ["checks"], "pending": False, "environment": own.env,
           "sha": g.code(g.top), "tree": g.tree(g.top), "commit": head,
           "repo": {"commands": own.selected, "result": result_, "knownRed": own.known_red},
           "checks": {str(s["name"]): "not run" for s in gate_run.suites_of(g)},
           "log": f"{told.CHECKS_FAILED} {own.said()}", "items": []}  # fmt: skip
    if not own.ok:
        return out
    if result_ == "PASS":
        kit.change.add(verify.checks_record(own, kit, g.mid, head, setup, base))
    r = gate_run.settle(g)
    return {**out, "code": r.code, "failed": r.failed, "pending": r.pending,
            "environment": r.environment, "checks": r.checks, "items": r.items,
            "log": "\n".join(r.lines[-40:])}  # fmt: skip


def certify(doc: dict[str, Any], kit: Kit, again: bool = False) -> dict[str, Any]:
    """What `look` found, with the record of it under `gate` when all is good and the checkout is
    still where it was. A record of this very tree is read, not made again (`again`: it is): so
    whoever merges or publishes can ask, and a tree nobody checked, or a record of an older form,
    means that the checks run."""
    g = gate_run.Gate.from_doc(doc, kit)
    tree = g.tree(g.top)
    if not again:
        base = gate_run.repin_to_cut(g, gate_run.state(g))
        row = receipts.gate(kit.change.records(), g.mid, g.scope, g.approved, tree, base)
        # suites that did not run are good only while the change is documentation alone
        if row and (g.docs_only or all(s["result"] != "not run" for s in row["suites"].values())):
            return {"code": 0, "gate": row}
        g.settled = gate_run.written_since(g)
    out = look(doc, kit, g)
    if out["code"] == 0 and not out["failed"] and tree and out["tree"] == tree == g.tree(g.top):
        out["gate"] = gate_run.record_gate(g, out["commit"], out)
    return out


def _pending(g: gate_run.Gate, kit: Kit, ms: Any) -> dict[str, Any]:
    sha = g.code(g.top)
    return {"id": f"gate-{ms}-{(sha or 'head')[:12]}", "deadline": kit.now() + window(g)}


def suites_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    g = gate_run.Gate.from_doc(doc, kit)
    out = look(doc, kit, g)
    log, items = out.pop("log"), out.pop("items")
    out["checks"] = {CHECKS: SAID[out["repo"]["result"]], **out["checks"]}
    live = out["pending"] and not set(out["failed"]) - {"tests"}  # else no job is worth a wait
    job = _pending(g, kit, milestone_of(doc)["id"]) if live else None
    return result(output=out, log=log, pending=job, items=items or None)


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
    good = suites.get("code") == 0 and not suites.get("failed") and not suites.get("pending")
    if not good or suites.get("tree") != kit.change.tree("HEAD", kit.cwd):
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
    got = certify(doc, kit, again=True)  # every result is on record: this reads, it does not run
    if got["code"] == 0 and "gate" not in got:  # the checkout moved meanwhile
        moved = [f"{receipts.STALE_SUITES} {kit.change.code_sha('HEAD', kit.cwd)}"]
        return result(
            output={"code": None, "problems": moved, "reopenAt": "suites"}, log="; ".join(moved)
        )
    # a suite still running is a poll of its job, not a repeat visit the loop guard counts
    g = gate_run.Gate.from_doc(doc, kit)
    job = _pending(g, kit, milestone_of(doc)["id"]) if got["code"] == PENDING else None
    return result(output={"code": got["code"], "problems": []}, log=got.get("log"), pending=job)


def receipt_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    if out.get("problems") or out.get("code") is None:
        return {"outcome": "failed", "log": "; ".join(out.get("problems", []))}
    if out.get("code") == PENDING:
        return {"outcome": "pending"}
    return {"outcome": "passed" if out.get("code") == 0 else "failed"}
