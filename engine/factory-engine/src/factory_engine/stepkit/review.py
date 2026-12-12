"""The other reviewers' evals: ux-verifier, security-review, hardener, standards-review, run-scorer.

Each agent returns one typed JSON result; the eval turns it into an outcome and appends the
station's record to the ledger (`verify` for security, `hardener`, `score`), once per candidate
SHA, so a resumed eval records nothing twice.
"""

from __future__ import annotations

import json
import re
import shutil
from typing import Any

from factory_engine import ledger
from factory_engine.config import score_enabled
from factory_engine.profiles import is_architecture_path
from factory_engine.stepkit import rules
from factory_engine.stepkit.findings import (
    NOT_A_REVIEW,
    advice,
    blocks,
    finding_files,
    findings_of,
    format_finding,
)
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, write_evidence
from factory_engine.stepkit.receipts import outcome as task_outcome
from factory_engine.stepkit.verify import final_path, head_rev

# the ids of references/scorers.md
SCORERS = {
    "redundant-test", "test-weakened", "owner-decides-park", "question-not-self-contained",
    "factory-defect-as-owner-ask", "scope-creep", "gate-workaround", "rework-round",
}  # fmt: skip


def _slug(doc: dict[str, Any]) -> str:
    return str((inputs(doc).get("change") or {}).get("slug", "change"))


def _write(kit: Kit, path: str, text: str) -> None:
    write_evidence(kit.cwd, path, text)


# ---- ux-verifier ----


UX_ITEM = {"OUT-OF-SCOPE": "ux, already so before this change", "BLOCKED": "ux, not checked"}


def ux_line(c: dict[str, Any]) -> str:
    """A failing check as a finding line (`findings.format_finding`), so the fix round reads the
    file it must change and may edit it, also when no task owns it."""
    return f"major {c.get('file') or '-'} {c.get('check', '?')}: {c.get('evidence', '')}"


def ux_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Computed from checks[]. FAIL (or an unknown verdict) goes to the fix round with its file;
    OUT-OF-SCOPE (already so on the base, not asked by the plan) and BLOCKED (the check could not
    run) are open items for the owner, never fixes. No checks is no verification. The checks are
    filed as the milestone's UX report in the evidence folder."""
    checks = (doc.get("output") or {}).get("checks")
    if not isinstance(checks, list) or not checks:
        return {"outcome": "findings", "log": "ux: the output has no checks"}
    m = milestone_of(doc)
    report = [f"{c.get('check', '?')} | {c.get('verdict', '?')} | {c.get('file') or '-'} | "
              f"{c.get('evidence', '')}" for c in checks]  # fmt: skip
    _write(kit, f"changes/{_slug(doc)}/evidence/{m['id']}/ux-report.md", "\n".join(report) + "\n")
    items = [
        {"reason": f"{UX_ITEM[v]}: {c.get('check', '?')}: {c.get('evidence', '')}"}
        for c in checks
        if (v := c.get("verdict")) in UX_ITEM
    ]
    bad = [c for c in checks if c.get("verdict") not in ("PASS", *UX_ITEM)]
    if bad:
        log = "fix only these; the other checks passed or are items for the owner:\n"
        return {"outcome": "findings", "log": log + "\n".join(map(ux_line, bad)), "items": items}
    if any(c.get("verdict") == "BLOCKED" for c in checks):
        return {"outcome": "environment", "log": "ux: a check could not run", "items": items}
    return {"outcome": "passed", "items": items}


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
    # Code computes the verdict: a review blocks on a blocker or major finding that carries a
    # repro (the rest is advice, an open item), and an output with no findings array is not a
    # review at all.
    blocking: list[dict[str, Any]] = []
    advisory: list[dict[str, Any]] = []
    for r in reviews:
        fs = findings_of(r)
        if fs is None:
            blocking.append({"severity": "blocker", "file": "-", "message": NOT_A_REVIEW})
        blocking += [f for f in fs or [] if blocks(f)]
        advisory += advice(fs or [])
    rule = next(
        (str(f["rule"]) for f in blocking if f.get("rule") not in (None, "", "-")),
        "review-incomplete"
        if any(f["message"] == NOT_A_REVIEW for f in blocking)
        else "review-failed",
    )
    verdict = "FAIL" if blocking else "PASS"
    m = milestone_of(doc)
    code = kit.change.code_sha(str(sha), kit.cwd)
    seen = [
        r
        for r in kit.change.records()
        if r.get("t") == "verify" and r.get("req") == "security" and r.get("codeSha") == code
    ]
    if not seen or seen[-1].get("result") != verdict:  # a resumed eval records nothing twice
        fails = 1 + sum(
            1 for r in kit.change.records()
            if r.get("t") == "verify" and r.get("req") == "security" and r.get("M") == m["id"]
            and r.get("result") == "FAIL"
        )  # fmt: skip
        guards = json.dumps(m.get("guards", []), sort_keys=True)
        kit.change.add(
            {"t": "verify", "M": m["id"], "req": "security", "codeSha": code,
             "inputHash": ledger.digest("security", m.get("rule", ""), guards), "digest": None,
             "result": verdict, "rule": "-" if verdict == "PASS" else rule}
        )  # fmt: skip
        if verdict == "FAIL":  # builder-fix reads this as the security round's charge
            kit.change.add({"t": "attempt", "kind": "security", "M": m["id"], "n": fails})
    return {
        "outcome": "passed" if verdict == "PASS" else "findings",
        "log": "\n".join(format_finding(f) for f in blocking)
        + (f"\nrule {rule}" if blocking else ""),
        "items": [{**i, "reason": f"security: {i['reason']}"} for i in advisory],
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
        for r in kit.change.records()
        if r.get("t") == "hardener" and r.get("M") == m["id"] and r.get("result") == "ran"
    )
    if out.get("ran"):
        survivors = int(out.get("survivors", 0))
        why = str(out.get("why") or "").strip()[:300]
        kit.change.add(
            {"t": "hardener", "M": m["id"], "result": "ran", "round": rounds + 1,
             "survivors": survivors, **({"why": why} if why else {})}
        )  # fmt: skip
        return {"outcome": "survivors" if survivors and rounds == 0 else "clean"}
    why = str(out.get("why") or "the stack has no mutation tool")
    kit.change.add({"t": "hardener", "M": m["id"], "result": "skipped", "why": why[:300]})
    return {"outcome": "skipped", "log": f"skipped: {why}"}


# ---- standards-review ----

PATH_AT = re.compile(r"^([^\s:]+)(?::(\d+))?")


def standards_prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The rules the plan assigned to every task in the diff (a dropped task is not in it)."""
    ins = inputs(doc)
    recs = kit.change.records()
    dropped = {
        f"{m['id']}/{t['id']}"
        for m in ins.get("milestones") or []
        for t in m.get("tasks") or []
        if task_outcome(recs, m["id"], t["id"]) == "dropped"
    }
    assigned = rules.flat_rules(ins.get("milestones"), dropped)
    return {"output": {"inputs": {"rules": assigned}}, "log": f"{len(assigned)} assigned rules"}


def _broken(v: dict[str, Any]) -> dict[str, Any]:
    """A `broken` verdict as a blocking finding, on the file its evidence names (else the rule's
    own document)."""
    ev = str(v.get("evidence") or "")
    hit = PATH_AT.match(ev)
    path = hit.group(1) if hit and ("/" in hit.group(1) or "." in hit.group(1)) else ""
    source = str(v.get("source", ""))
    file = path or source.split("#", 1)[0]
    f: dict[str, Any] = {"severity": "blocker", "file": file, "rule": source,
                         "message": f"broken rule: {v.get('rule')} ({ev})"}  # fmt: skip
    if path and hit and hit.group(2):
        f["line"] = int(hit.group(2))
    if more := [p for p in v.get("files") or [] if isinstance(p, str) and p]:
        f["files"] = more
    return f


def standards_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    m = milestone_of(doc)
    code = kit.change.code_sha(head_rev(kit), kit.cwd)
    _write(
        kit,
        final_path(_slug(doc), m["id"], str(code), "standards"),
        str(out.get("report") or "(no report text)") + "\n",
    )
    fs = findings_of(out)
    if fs is None:  # a review that did not happen is never a clean one: ask again
        return {"outcome": "findings", "retry": True, "log": f"standards: {NOT_A_REVIEW}"}
    verdicts = [v for v in out.get("rules") or [] if isinstance(v, dict)]
    said = {rules.key(v) for v in verdicts}
    absent = [r for r in inputs(doc).get("rules") or [] if rules.key(r) not in said]
    # code turns a `broken` verdict into a blocking finding; the model's own say-so is not read
    # a finding blocks only with a repro; the rest of the blockers and majors is advice
    blocking = [f for f in fs if blocks(f)] + [
        _broken(v) for v in verdicts if v.get("verdict") == "broken"
    ]
    advisory = [{**i, "reason": f"standards: {i['reason']}"} for i in advice(fs)]
    # every blocking finding sits in an agent or architecture file: the architecture fix may edit
    # those; a mixed or code finding goes to the builder
    where = "architecture" if blocking and all(
        is_architecture_path(p) for f in blocking for p in finding_files(f)
    ) else "findings"  # fmt: skip
    log = "\n".join(format_finding(f) for f in blocking)
    if absent:
        # A rule without a verdict was not checked: ask again. On the last iteration the executor
        # keeps the retry's log and items instead, so the blocking findings stay and the rules
        # nobody judged are one open item; the review is never discarded.
        names = "; ".join(f"{r['source']}: {r['rule'][:60]}" for r in absent)
        miss = f"standards: no verdict for {len(absent)} assigned rules: {names}"
        item = {"reason": f"the standards review gave no verdict for {names}"}
        return {"outcome": where, "retry": True, "log": "\n".join(x for x in (log, miss) if x),
                "items": [item, *advisory]}  # fmt: skip
    reply: dict[str, Any] = {"outcome": where, "log": log} if blocking else {"outcome": "clean"}
    return {**reply, "items": advisory} if advisory else reply


# ---- architecture-check (D12) ----


def architecture_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    m = milestone_of(doc)
    code = kit.change.code_sha(head_rev(kit), kit.cwd)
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
    scores = [s for s in out.get("scores") or [] if s.get("scorer")]
    lines = [
        f"SCORE {s['scorer']} | {s.get('task') or '-'} | "
        f"{s.get('evidence', '')} | {s.get('where', '')}"
        for s in scores
    ] or ["SCORE none"]
    path = f"changes/{_slug(doc)}/evidence/{m['id']}/scores.md"
    _write(kit, path, "\n".join(lines) + "\n")
    # best effort (references/scorers.md): an unknown scorer id is dropped, a milestone already
    # scored is left alone, nothing here blocks or fails
    hits = [
        {"t": "score", "M": m["id"], "scorer": s["scorer"], "task": s.get("task") or None,
         "evidence": str(s.get("evidence", ""))[:300], "where": str(s.get("where", ""))[:200]}
        for s in scores if s["scorer"] in SCORERS
    ]  # fmt: skip
    if not scores:  # "scored, nothing to report" is itself a result
        hits = [{"t": "score", "M": m["id"], "scorer": "none", "task": None, "evidence": "",
                 "where": ""}]  # fmt: skip
    if not any(r.get("t") == "score" and r.get("M") == m["id"] for r in kit.change.records()):
        for h in hits:
            kit.change.add(h)
    return {"outcome": "scored"}
