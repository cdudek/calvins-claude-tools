"""gate-suites and gate-receipt (A1-1).

gate-suites is the 1.x `gate --poll`: integrity, the plan's suites on the candidate and the base
(detached jobs, checkpointed by input, so a poll costs nothing), and the plan check. It returns
`pending` with a job id and a deadline while a detached run is live (A1-10). On a risky or
guarded milestone it also prints `GATE security FAIL` until the reviews are recorded; that line is
not a suite failure, the security step comes next and gate-receipt needs both on the same SHA.

gate-receipt re-runs the full 1.x gate, which writes the receipt, but only after it has checked
that the suites result in the run record and the security PASS are for the current candidate,
and that every ADR the approved plan lists exists with its sections filled in (D12).
"""

from __future__ import annotations

from typing import Any

from factory_engine.stepkit.adr import adr_problems
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result

JOB_WINDOW = 960.0  # one detached suite has a 900 s limit
PENDING = 3  # the exit code of `gate` while a detached run is live


def failed_parts(text: str) -> list[str]:
    parts = []
    for ln in text.splitlines():
        words = ln.split()
        if ln.startswith("GATE") and "FAIL" in words:
            parts.append(words[1] if words[1] != "FAIL" else "gate")
    return parts


def suites_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    m = milestone_of(doc)
    r = kit.legacy.run("gate", "--poll", milestone=m["id"], cwd=kit.cwd)
    sha = kit.legacy.code_sha("HEAD", kit.cwd)
    out = {
        "code": r.code,
        "failed": failed_parts(r.text),
        "pending": r.code == PENDING,
        "sha": sha,
        "securityPending": bool(m.get("risky") or m.get("guards")),
    }
    job = {"id": f"gate-{m['id']}-{(sha or 'head')[:12]}", "deadline": kit.now() + JOB_WINDOW}
    return result(output=out, log=r.tail(40), pending=job if out["pending"] else None)


def suites_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    if out.get("pending"):
        return {"outcome": "pending"}
    failed = [
        p for p in out.get("failed", []) if not (p == "security" and out.get("securityPending"))
    ]
    if failed or out.get("code") not in (0, 1):
        return {
            "outcome": "failed",
            "log": f"failed: {', '.join(failed) or 'gate exit ' + str(out.get('code'))}",
        }
    if out.get("code") == 1 and not out.get("failed"):
        return {"outcome": "failed", "log": "the gate failed with no line naming a part"}
    return {"outcome": "passed"}


def receipt_problems(doc: dict[str, Any], kit: Kit) -> list[str]:
    ins, m = inputs(doc), milestone_of(doc)
    sha = kit.legacy.code_sha("HEAD", kit.cwd)
    suites = ins.get("suites") or {}
    problems = []
    if suites.get("sha") != sha or suites.get("pending") or suites.get("code") not in (0, 1):
        problems.append(f"the suites evidence is not for the candidate code {sha}")
    if m.get("risky") or m.get("guards"):
        rows = [
            r
            for r in kit.legacy.records()
            if r.get("t") == "verify" and r.get("req") == "security" and r.get("codeSha") == sha
        ]
        if not rows or rows[-1].get("result") != "PASS":
            problems.append(f"no security PASS for the candidate code {sha}")
    problems += adr_problems(dict(ins.get("legacy") or {}), kit.cwd, kit.shell)  # D12, mandatory
    return problems


def receipt_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    problems = receipt_problems(doc, kit)
    if problems:
        return result(output={"code": None, "problems": problems}, log="; ".join(problems))
    r = kit.legacy.run("gate", milestone=milestone_of(doc)["id"], cwd=kit.cwd)
    return result(output={"code": r.code, "problems": []}, log=r.tail(30))


def receipt_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    if out.get("problems") or out.get("code") is None:
        return {"outcome": "failed", "log": "; ".join(out.get("problems", []))}
    if out.get("code") == PENDING:
        return {"outcome": "pending"}
    return {"outcome": "passed" if out.get("code") == 0 else "failed"}
