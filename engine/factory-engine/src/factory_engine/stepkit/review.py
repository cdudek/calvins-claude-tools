"""The other reviewers' evals: ux-verifier, security-review, hardener, standards-review, run-scorer.

Each agent returns one typed JSON result; the eval turns it into an outcome and appends the
station's record to the ledger (`verify` for security, `hardener`, `score`), once per candidate
SHA, so a resumed eval records nothing twice.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.agents.parse import tool_runs
from factory_engine.config import score_enabled
from factory_engine.profiles import is_architecture_path
from factory_engine.stepkit import rules
from factory_engine.stepkit.app import ux_key, ux_split
from factory_engine.stepkit.findings import (
    NOT_A_REVIEW,
    advice,
    blocks,
    finding_files,
    findings_of,
    format_finding,
    prove,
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


CARRIED = "carried from the previous visit: "


def ux_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Computed from checks[]. FAIL (or an unknown verdict) goes to the fix round with its file;
    OUT-OF-SCOPE (already so on the base, not asked by the plan) and BLOCKED (the check could not
    run) are open items for the owner, never fixes. No checks is no verification. The checks are
    filed as the milestone's UX report in the evidence folder."""
    checks = (doc.get("output") or {}).get("checks")
    if not isinstance(checks, list) or not checks:
        return {"outcome": "findings", "log": "ux: the output has no checks"}
    again, carried = ux_split(inputs(doc).get("previous"))
    merged = bool(again)
    if merged:  # a later visit: every row sent for re-check comes back, the passes carry
        seen = {ux_key(c) for c in checks if isinstance(c, dict)}
        checks = [
            *checks,
            *(
                {**c, "evidence": "not re-checked on this visit"}
                for c in again
                if ux_key(c) not in seen
            ),
            *(
                {**c, "evidence": CARRIED + str(c.get("evidence", "")).removeprefix(CARRIED)}
                for c in carried
                if ux_key(c) not in seen
            ),
        ]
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
    res: dict[str, Any]
    if bad:
        log = "fix only these; the other checks passed or are items for the owner:\n"
        res = {"outcome": "findings", "log": log + "\n".join(map(ux_line, bad)), "items": items}
    elif any(c.get("verdict") == "BLOCKED" for c in checks):
        res = {"outcome": "environment", "log": "ux: a check could not run", "items": items}
    else:
        res = {"outcome": "passed", "items": items}
    if merged:  # the step output holds re-checked and carried rows, so the next visit sees all
        res["output"] = {**doc["output"], "checks": checks}
    return res


def transcript(doc: dict[str, Any], kit: Kit) -> list[tuple[str, str]] | None:
    """The shell commands the reviewer ran in this visit, with their results, read from the
    visit's run log(s) in `.factory/runs/<run>/logs/<step>-v<visit>-i*-run.log` (the newest run
    that has one). None when there is no log. The two security reviewers write one log each (their
    reviewer name is in the file name, `context.call_name`); both are read, and their commands
    are pooled."""
    step, visit = doc.get("step"), doc.get("visit")
    if not step or visit is None:
        return None
    for root in [kit.cwd.resolve(), *kit.cwd.resolve().parents]:
        logs = sorted(Path(root / ".factory" / "runs").glob(f"*/logs/{step}-v{visit}-i*-run.log"),
                      key=lambda p: p.stat().st_mtime)  # fmt: skip
        if logs:
            return [r for p in logs if p.parent == logs[-1].parent
                    for r in tool_runs(p.read_text(errors="replace"))]  # fmt: skip
    return None


def mark(doc: dict[str, Any], kit: Kit, findings: list[dict[str, Any]]) -> None:
    """Code's verdict on each finding's `repro`, recorded on it as `reproduced` and `why`."""
    runs = transcript(doc, kit)
    for f in findings:
        f["reproduced"], f["why"] = prove(f, runs)


# ---- security-review (A1-1): two reviewers, one candidate SHA ----

REVIEWED = re.compile(r"Reviewed revision:\s*`?([0-9a-f]{7,40})", re.I)


def fix_range(reviewed: Any, kit: Kit) -> dict[str, Any] | None:
    """The commits since the candidate a previous report reviewed: `{range, changed}`, or None
    (no sha, nothing changed, git failed) so the later visit reviews everything as the first."""
    head = head_rev(kit)
    if not isinstance(reviewed, str) or not reviewed or not head or reviewed == head:
        return None
    cmd = [
        "git",
        "diff",
        "--name-only",
        "--no-renames",
        f"{reviewed}..{head}",
    ]  # both sides of a rename
    code, out = kit.shell.run(cmd, kit.cwd)
    return {"range": f"{reviewed}..{head}", "changed": out.split()} if code == 0 else None


def security_prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """A later visit re-checks the last visit's blocking findings and reviews only the commits
    since the candidate it reviewed. `previous` itself never reaches the reviewers."""
    prev = inputs(doc).get("previous")
    earlier = [f for f in findings_of(prev) or [] if blocks(f)]
    span = fix_range(prev.get("sha"), kit) if isinstance(prev, dict) and earlier else None
    if not span:
        return {"output": {"inputs": {"previous": None}}, "log": ""}
    got = {"findings": earlier, "range": span["range"]}
    return {"output": {"inputs": {"previous": None, "recheck": got}}, "log": span["range"]}


def security_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    sha, reviews = out.get("sha"), out.get("reviews") or []
    if len(reviews) < 2 or any(r.get("sha") != sha for r in reviews):
        return {
            "outcome": "findings",
            "retry": True,
            "log": "both reviewers must review the same candidate SHA " + str(sha),
        }
    # Code computes the verdict: a review blocks on a blocker or major finding whose `repro` the
    # reviewer itself ran (found in its transcript), the rest is advice, an open item, and an
    # output with no findings array is not a review at all.
    out = copy.deepcopy(out)
    reviews = out["reviews"]
    mark(doc, kit, [f for r in reviews for f in findings_of(r) or []])
    out["findings"] = [f for r in reviews for f in findings_of(r) or []]  # flattened, marked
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
        guards = json.dumps(m.get("guards", []), sort_keys=True)
        kit.change.add(
            {"t": "verify", "M": m["id"], "req": "security", "codeSha": code,
             "inputHash": ledger.digest("security", m.get("rule", ""), guards), "digest": None,
             "result": verdict, "rule": "-" if verdict == "PASS" else rule}
        )  # fmt: skip
    return {
        "outcome": "passed" if verdict == "PASS" else "findings",
        "log": "\n".join(format_finding(f) for f in blocking)
        + (f"\nrule {rule}" if blocking else ""),
        "items": [{**i, "reason": f"security: {i['reason']}"} for i in advisory],
        "output": out,  # the findings now carry `reproduced` and `why`, for the next visit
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


def _under(path: str, owned: str) -> bool:
    """`path` is the owned file, lies under the owned folder, or matches the owned glob."""
    return path == owned or path.startswith(owned.rstrip("/") + "/") or fnmatchcase(path, owned)


def standards_prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The rules the plan assigned to every task in the diff (a dropped task is not in it). A
    later visit re-checks the last report's blocking findings and the rules the fix range may
    have touched, and reviews only that range; the verdicts on the other rules carry."""
    ins = inputs(doc)
    recs = kit.change.records()
    dropped = {
        f"{m['id']}/{t['id']}"
        for m in ins.get("milestones") or []
        for t in m.get("tasks") or []
        if task_outcome(recs, m["id"], t["id"]) == "dropped"
    }
    assigned = rules.flat_rules(ins.get("milestones"), dropped)
    prev = ins.get("previous")
    out = prev if isinstance(prev, dict) else {}
    verdicts = [v for v in out.get("rules") or [] if isinstance(v, dict)]
    earlier = [f for f in findings_of(out) or [] if blocks(f)]
    earlier += [_broken(v) for v in verdicts if v.get("verdict") == "broken"]
    hit = REVIEWED.search(str(out.get("report") or ""))
    span = fix_range(hit.group(1), kit) if hit and earlier else None
    if not span:
        return {"output": {"inputs": {"rules": assigned, "previous": None}},
                "log": f"{len(assigned)} assigned rules"}  # fmt: skip
    # a verdict carries only when the fix touched no file of any task assigned that rule; a rule
    # no task owns is judged again
    owned: dict[tuple[str, str], list[str]] = {}
    for at, t in rules.tasks_of(ins.get("milestones")):
        if at in dropped:
            continue
        for r in t.get("rules") or []:
            if isinstance(r, dict):
                owned.setdefault(rules.key(r), []).extend(t.get("files") or [])
    carried = [
        {**v, "evidence": f"carried from the previous review: {v.get('evidence', '')}"}
        for v in verdicts
        if v.get("verdict") in ("met", "not-applicable")
        and rules.key(v) in owned
        and not any(_under(p, g) for p in span["changed"] for g in owned[rules.key(v)])
    ]
    kept = {rules.key(v) for v in carried}
    todo = [r for r in assigned if rules.key(r) not in kept]
    got = {"rules": todo, "previous": None, "carried": carried,
           "recheck": {"findings": earlier, "range": span["range"]}}  # fmt: skip
    why = f"{len(todo)} assigned rules, {len(carried)} carried, {span['range']}"
    return {"output": {"inputs": got}, "log": why}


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
        str(out.get("report") or "(no report text)")
        + "\n"
        + "".join(
            f"carried | {v['source']} | {v['rule']} | {v['evidence']}\n"
            for v in inputs(doc).get("carried") or []
        ),
    )
    fs = findings_of(out)
    if fs is None:  # a review that did not happen is never a clean one: ask again
        return {"outcome": "findings", "retry": True, "log": f"standards: {NOT_A_REVIEW}"}
    verdicts = [v for v in out.get("rules") or [] if isinstance(v, dict)]
    carried = inputs(doc).get("carried") or []  # the verdicts a later visit did not redo
    said = {rules.key(v) for v in [*verdicts, *carried]}
    absent = [r for r in inputs(doc).get("rules") or [] if rules.key(r) not in said]
    # code turns a `broken` verdict into a blocking finding (a documented repo rule); a finding
    # blocks only when the reviewer ran its `repro` itself, the rest is advice
    out = copy.deepcopy(out)
    fs = findings_of(out) or []
    mark(doc, kit, fs)
    blocking = [f for f in fs if blocks(f)] + [
        _broken(v)
        for v in out.get("rules") or []
        if isinstance(v, dict) and v.get("verdict") == "broken"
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
                "items": [item, *advisory], "output": out}  # fmt: skip
    reply: dict[str, Any] = {"outcome": where, "log": log} if blocking else {"outcome": "clean"}
    return {**reply, "items": advisory, "output": out} if advisory else {**reply, "output": out}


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
