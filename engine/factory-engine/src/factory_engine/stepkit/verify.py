"""verifier and final-verify (A1-6), plus the other typed-report reviewers.

`prepare` builds the request from the repo: the candidate SHA, the holdout digest and every
expected requirement id with its input hash. The agent never sees a way to change it. `evaluate`
checks the typed report against the request (`report.check`), writes it as the file the 1.x
`verify` command reads and records the evidence there, so `integrate` and the receipts keep
working on the same ledger.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.stepkit import receipts, report
from factory_engine.stepkit.kit import Kit, inputs, milestone_of

PREFIX = "verifier"


def head_rev(kit: Kit) -> str:
    code, out = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)
    return (
        out.strip() if code == 0 and out.strip() else (kit.legacy.code_sha("HEAD", kit.cwd) or "")
    )


def covering(milestones: list[dict[str, Any]], req: str) -> list[str]:
    return [m["id"] for m in milestones if req in m.get("covers", [])]


def expected_for(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Milestone scope by default; `scope: final` asks for every requirement of the plan (the
    release candidate, all holdouts). Requirements whose work was all dropped are not asked."""
    ins, m = inputs(doc), milestone_of(doc)
    milestones = list(ins.get("milestones") or [m])
    recs = kit.legacy.records()
    if ins.get("scope") == "final":
        wanted = [r for ms in milestones for r in receipts.kept_requirements(recs, ms)]
    else:
        wanted = receipts.kept_requirements(recs, m)
    wanted = list(dict.fromkeys(wanted))
    return {
        "candidate": head_rev(kit),
        "holdoutDigest": kit.legacy.holdout_digest(),
        "requirements": [
            {"id": r, "inputHash": kit.legacy.req_hash(r, covering(milestones, r))} for r in wanted
        ],
    }


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return {"output": {"inputs": {"expected": expected_for(doc, kit)}}, "log": "request built"}


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins, m = inputs(doc), milestone_of(doc)
    exp = ins.get("expected") or expected_for(doc, kit)
    rep = doc.get("output")
    chk = report.check(rep, exp)
    if not chk.ok or rep is None:
        return {"outcome": "unverified", "retry": True, "log": "; ".join(chk.problems)}
    code = kit.legacy.code_sha(exp["candidate"], kit.cwd)
    slug = (ins.get("legacy") or {}).get("slug", "change")
    path = final_path(slug, m["id"], str(code), "verify")
    target = kit.cwd / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(report.to_legacy_markdown(rep, exp))
    r = kit.legacy.run("verify", "--report", path, milestone=m["id"], cwd=kit.cwd)
    outcome = report.outcome_of(chk.rows)
    log = r.tail(8)
    if outcome == "passed" and r.code != 0:  # 1.x refuses it (a digest it computes itself)
        return {"outcome": "unverified", "retry": False, "log": log}
    return {"outcome": outcome, "log": log}


def final_path(slug: str, ms: str, code: str, name: str) -> str:
    return str(Path("changes") / slug / "evidence" / ms / f"{name}-{code}.md")
