"""The other reviewers' evals: ux-verifier, security-review, hardener, standards-review, run-scorer.

Each agent returns one typed JSON result; the eval turns it into an outcome and records the
station in the 1.x ledger (`review`, `hardener`, `score`), once per candidate SHA, so a resumed
eval records nothing twice.
"""

from __future__ import annotations

from typing import Any

from factory_engine.stepkit.kit import Kit, inputs, milestone_of
from factory_engine.stepkit.verify import final_path, head_rev


def _slug(doc: dict[str, Any]) -> str:
    return str((inputs(doc).get("legacy") or {}).get("slug", "change"))


def _write(kit: Kit, path: str, text: str) -> None:
    target = kit.cwd / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


# ---- ux-verifier ----


def ux_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    checks = out.get("checks") or []
    bad = [c.get("check", "?") for c in checks if c.get("verdict") != "PASS"]
    if out.get("verdict") == "PASS" and not bad:
        return {"outcome": "passed"}
    return {"outcome": "findings", "log": f"failed checks: {', '.join(bad) or 'verdict FAIL'}"}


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
    bad = [r for r in reviews if r.get("verdict") != "PASS"]
    rule = next(
        (str(r.get("rule")) for r in bad if r.get("rule") not in (None, "", "-")), "review-failed"
    )
    verdict = "FAIL" if bad else "PASS"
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
        "log": "" if verdict == "PASS" else f"security FAIL, rule {rule}",
    }


# ---- hardener ----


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
    return {"outcome": "clean", "log": f"skipped: {why}"}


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
    important = [f for f in out.get("findings") or [] if f.get("severity") == "important"]
    if important:
        return {"outcome": "findings", "log": f"{len(important)} important finding(s)"}
    return {"outcome": "clean"}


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


def scorer_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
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
