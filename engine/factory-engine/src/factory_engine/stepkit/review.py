"""The other reviewers' evals: ux-verifier, security-review, hardener, standards-review, run-scorer.

Each agent returns one typed JSON result; the eval turns it into an outcome and records the
station in the 1.x ledger (`review`, `hardener`, `score`), once per candidate SHA, so a resumed
eval records nothing twice.
"""

from __future__ import annotations

import shutil
from typing import Any

from factory_engine.config import score_enabled
from factory_engine.profiles import is_architecture_path
from factory_engine.stepkit import standards
from factory_engine.stepkit.findings import (
    NOT_A_REVIEW,
    finding_files,
    findings_of,
    format_finding,
    is_blocking,
)
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, write_evidence
from factory_engine.stepkit.verify import final_path, head_rev


def _slug(doc: dict[str, Any]) -> str:
    return str((inputs(doc).get("legacy") or {}).get("slug", "change"))


def _write(kit: Kit, path: str, text: str) -> None:
    write_evidence(kit.cwd, path, text)


# ---- ux-verifier ----


def ux_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Computed from checks[]: any check that is not PASS fails; no checks is no verification."""
    checks = (doc.get("output") or {}).get("checks")
    if not isinstance(checks, list) or not checks:
        return {"outcome": "findings", "log": "ux: the output has no checks"}
    bad = [c.get("check", "?") for c in checks if c.get("verdict") != "PASS"]
    if bad:
        return {"outcome": "findings", "log": f"failed checks: {', '.join(bad)}"}
    return {"outcome": "passed"}


# ---- security-review (A1-1): two reviewers, one candidate SHA ----


def security_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    sha, reviews = out.get("sha"), out.get("reviews") or []
    if len(reviews) < 2 or any(r.get("sha") != sha for r in reviews):
        return {
            "outcome": "findings",
            "retry": True,
            "log": "both reviewers must review the same candidate SHA " + str(sha),
        }
    # Code computes the verdict: a review blocks on any blocker or major finding, and an output
    # with no findings array is not a review at all.
    blocking: list[dict[str, Any]] = []
    for r in reviews:
        fs = findings_of(r)
        if fs is None:
            blocking.append({"severity": "blocker", "file": "-", "message": NOT_A_REVIEW})
        blocking += [f for f in fs or [] if is_blocking(f)]
    rule = next(
        (str(f["rule"]) for f in blocking if f.get("rule") not in (None, "", "-")),
        "review-incomplete"
        if any(f["message"] == NOT_A_REVIEW for f in blocking)
        else "review-failed",
    )
    verdict = "FAIL" if blocking else "PASS"
    m = milestone_of(doc)
    code = kit.legacy.code_sha(str(sha), kit.cwd)
    seen = [
        r
        for r in kit.legacy.records()
        if r.get("t") == "verify" and r.get("req") == "security" and r.get("codeSha") == code
    ]
    if not seen or seen[-1].get("result") != verdict:  # a resumed eval records nothing twice
        kit.legacy.run(
            "review", verdict, "-" if verdict == "PASS" else rule, milestone=m["id"], cwd=kit.cwd
        )
    return {
        "outcome": "passed" if verdict == "PASS" else "findings",
        "log": "\n".join(format_finding(f) for f in blocking)
        + (f"\nrule {rule}" if blocking else ""),
    }


# ---- hardener ----


def hardener_prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """No mutation tool configured (`hardenerCommands`) or none of them installed: record the skip
    and its reason here, without an agent visit."""
    cmds = [str(c) for c in inputs(doc).get("commands") or []]
    tools = [c.split()[0] for c in cmds if c.split()]
    if not cmds:
        why = "no mutation tool is configured (hardenerCommands is empty)"
    elif not any(shutil.which(t) or (kit.cwd / t).exists() for t in tools):
        why = f"no mutation tool is available: {', '.join(tools)} not found"
    else:
        return {"output": {"inputs": {}}, "log": "a mutation tool is available"}
    return {"skip": True, "output": {"ran": False, "why": why}, "outcome": "skipped"}


def hardener_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    m = milestone_of(doc)
    rounds = sum(
        1
        for r in kit.legacy.records()
        if r.get("t") == "hardener" and r.get("M") == m["id"] and r.get("result") == "ran"
    )
    if out.get("ran"):
        survivors = int(out.get("survivors", 0))
        kit.legacy.run(
            "hardener", "ran", "--survivors", str(survivors), milestone=m["id"], cwd=kit.cwd
        )
        return {"outcome": "survivors" if survivors and rounds == 0 else "clean"}
    why = str(out.get("why") or "the stack has no mutation tool")
    kit.legacy.run("hardener", "skipped", "--why", why, milestone=m["id"], cwd=kit.cwd)
    return {"outcome": "skipped", "log": f"skipped: {why}"}


# ---- standards-review ----


def standards_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    m = milestone_of(doc)
    code = kit.legacy.code_sha(head_rev(kit), kit.cwd)
    _write(
        kit,
        final_path(_slug(doc), m["id"], str(code), "standards"),
        str(out.get("report") or "(no report text)") + "\n",
    )
    fs = findings_of(out)
    if fs is None:  # a review that did not happen is never a clean one: ask again
        return {"outcome": "findings", "retry": True, "log": f"standards: {NOT_A_REVIEW}"}
    paths = inputs(doc).get("standards")
    unread = standards.uncovered(
        str(out.get("report") or ""),
        paths if isinstance(paths, list) else standards.for_run(inputs(doc), kit),
        out.get("read"),
    )
    blocking = [f for f in fs if is_blocking(f)]
    # every blocking finding sits in an agent or architecture file: the architecture fix may edit
    # those; a mixed or code finding goes to the builder
    where = "architecture" if blocking and all(
        is_architecture_path(p) for f in blocking for p in finding_files(f)
    ) else "findings"  # fmt: skip
    log = "\n".join(format_finding(f) for f in blocking)
    if unread:
        # Sampling the standards is not reviewing against them: ask again. On the last iteration
        # the executor keeps the retry's log and items instead, so the report's blocking findings
        # stay and the unread paths are one open item; the review is never discarded.
        miss = f"standards: `read` omits {', '.join(unread)}"
        item = {"reason": f"the standards review never read {', '.join(unread)}"}
        return {"outcome": where, "retry": True, "log": "\n".join(x for x in (log, miss) if x),
                "items": [item]}  # fmt: skip
    return {"outcome": where, "log": log} if blocking else {"outcome": "clean"}


# ---- architecture-check (D12) ----


def architecture_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    m = milestone_of(doc)
    code = kit.legacy.code_sha(head_rev(kit), kit.cwd)
    _write(
        kit,
        final_path(_slug(doc), m["id"], str(code), "architecture"),
        str(out.get("report") or "(no report text)") + "\n",
    )
    stale = [str(x) for x in out.get("stale") or []]
    missing = [str(x) for x in out.get("missing") or []]
    parts = []
    if stale:
        parts.append(f"stale sections: {', '.join(stale)}")
    if missing:
        parts.append(f"decisions without an ADR: {', '.join(missing)}")
    outcome = "stale" if stale else "adr-missing" if missing else "current"
    return {"outcome": outcome, "log": "; ".join(parts)}


# ---- run-scorer (best effort: never blocks) ----


def scorer_prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    if score_enabled(kit.cwd):
        return {"output": {"inputs": {}}, "log": "scoring is on"}
    why = "the run-scorer is off: set `score: true` in .factory/factory.yaml"
    return {
        "skip": True,
        "output": {"scores": [], "skipped": True},
        "outcome": "skipped",
        "log": why,
    }


def scorer_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    if out.get("skipped"):
        return {"outcome": "skipped", "log": "the run-scorer is off"}
    m = milestone_of(doc)
    lines = [
        f"SCORE {s.get('scorer')} | {s.get('task') or '-'} | "
        f"{s.get('evidence', '')} | {s.get('where', '')}"
        for s in out.get("scores") or []
        if s.get("scorer")
    ] or ["SCORE none"]
    path = f"changes/{_slug(doc)}/evidence/{m['id']}/scores.md"
    _write(kit, path, "\n".join(lines) + "\n")
    kit.legacy.run("score", "--report", path, milestone=m["id"], cwd=kit.cwd)
    return {"outcome": "scored"}
