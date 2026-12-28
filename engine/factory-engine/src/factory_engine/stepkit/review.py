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
import sys
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.agents.parse import tool_runs
from factory_engine.config import score_enabled
from factory_engine.profiles import is_architecture_path
from factory_engine.stepkit import boards, report, standards, uimeasure
from factory_engine.stepkit import findings as findings_mod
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
from factory_engine.stepkit.risk import in_round, pr_base
from factory_engine.stepkit.verify import head_rev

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
CODE_CHECKS = ("design-boards", "layout")  # rows code writes itself, fresh on every visit


def base_lacks(kit: Kit, ins: dict[str, Any], path: str) -> bool:
    """True when `path` is not on the plan's base: this change (an earlier milestone of it too)
    made the file, so a defect in it was never "already so before this change"."""
    ref = pr_base(kit, ins)
    if not ref or path in ("", "-") or path.startswith("/") or ".." in path.split("/"):
        return False
    return kit.shell.run(["git", "cat-file", "-e", f"{ref}:{path}"], kit.cwd)[0] != 0


def guard_scope(
    checks: list[dict[str, Any]], kit: Kit, ins: dict[str, Any]
) -> list[dict[str, Any]]:
    """An OUT-OF-SCOPE row that names a file the plan's base does not have is a FAIL: the verifier
    judged it against the milestone's own base, which holds every earlier milestone of the run (r3:
    a Panel with no height and no app shell, in a file the run itself had added, went to the
    owner as "already so before this change" instead of back to a builder)."""
    out = []
    for c in checks:
        file = str(c.get("file") or "")
        if c.get("verdict") == "OUT-OF-SCOPE" and base_lacks(kit, ins, file):
            c = {**c, "verdict": "FAIL",
                 "evidence": f"this run added {file}, so it is not on the base: "
                             f"{c.get('evidence', '')}"}  # fmt: skip
        out.append(c)
    return out


def board_rows(kit: Kit, doc: dict[str, Any], checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The boards that cannot render, as one BLOCKED row each; a design-fidelity PASS stands on
    nothing then and is BLOCKED too. Loud: the run lists it, never a quiet pass."""
    change = inputs(doc).get("change") or {}
    slug = str(change.get("slug") or "change")
    bad = boards.problems(kit.cwd, boards.board_files(kit.cwd, slug, change.get("approved")))
    if not bad:
        return checks
    note = "the design boards cannot render: " + "; ".join(bad)
    return [
        *(
            {**c, "verdict": "BLOCKED", "evidence": f"{note} (was PASS: {c.get('evidence', '')})"}
            if str(c.get("check", "")).startswith("design-fidelity") and c.get("verdict") == "PASS"
            else c
            for c in checks
        ),
        {"check": "design-boards", "verdict": "BLOCKED", "evidence": note},
    ]


def layout_rows(
    kit: Kit, ins: dict[str, Any], checks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The mounted app at the route a person opens, measured in code: a landmark, named region or
    slider with no size is a FAIL whatever the verifier's rows say. The app is stopped after."""
    from factory_engine.stepkit import app, proof

    try:
        file = app._state(ins, kit.cwd)[1]
        url = str(json.loads(file.read_text()).get("url") or "")
    except (OSError, ValueError, AttributeError):
        return checks
    try:
        bad = uimeasure.collapsed_at(proof.drivers(kit.cwd)[0], kit.cwd, url) if url else None
    finally:
        app.end(ins, kit.cwd)
    if not bad:
        return checks
    why = f"at {url}, rendered with no size: {'; '.join(bad)}"
    return [*checks, {"check": "layout", "screen": url, "verdict": "FAIL", "evidence": why}]


def ux_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Computed from checks[]. FAIL (or an unknown verdict) goes to the fix round with its file;
    OUT-OF-SCOPE (already so on the base, not asked by the plan) and BLOCKED (the check could not
    run) are open items for the owner, never fixes. No checks is no verification. The checks are
    filed as the milestone's UX report in the evidence folder."""
    checks = (doc.get("output") or {}).get("checks")
    if not isinstance(checks, list) or not checks:
        return {"outcome": "findings", "log": "ux: the output has no checks"}
    ins = inputs(doc)
    checks = guard_scope([c for c in checks if isinstance(c, dict)], kit, ins)
    checks = layout_rows(kit, ins, board_rows(kit, doc, checks))
    again, carried = ux_split(ins.get("previous"))
    again = [c for c in again if c.get("check") not in CODE_CHECKS]  # code wrote them afresh above
    carried = [c for c in carried if c.get("check") not in CODE_CHECKS]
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
    visit's run log(s) in the current run's own `.factory/runs/<run>/logs/` or a child run's, one
    level deeper: `<step>-v<visit>-i*-run.log` (the newest folder that has one), never another
    run's. None when there is no log or the document names no run. The two security reviewers
    write one log each (their reviewer name is in the file name, `context.call_name`); both are
    read, and their commands
    are pooled."""
    step, visit = doc.get("step"), doc.get("visit")
    run = doc.get("run")
    if not step or visit is None or not run:
        return None
    name = f"{step}-v{visit}-i*-run.log"
    for root in [kit.cwd.resolve(), *kit.cwd.resolve().parents]:
        own = Path(root / ".factory" / "runs" / str(run))
        logs = sorted([*own.glob(f"logs/{name}"), *own.glob(f"*/logs/{name}")],
                      key=lambda p: p.stat().st_mtime)  # fmt: skip
        if logs:
            return [r for p in logs if p.parent == logs[-1].parent
                    for r in tool_runs(p.read_text(errors="replace"))]  # fmt: skip
    return None


def rule_id(f: dict[str, Any]) -> str:
    r = f.get("rule")
    return str(r.get("id") or "") if isinstance(r, dict) else str(r or "")


def mark(doc: dict[str, Any], kit: Kit, findings: list[dict[str, Any]]) -> None:
    """Code's verdict on each finding's `repro`, recorded on it as `reproduced` and `why`."""
    runs = transcript(doc, kit)
    approved = str((inputs(doc).get("change") or {}).get("approved") or "")
    added = standards.added_lines(kit, approved) if approved and findings else {}
    changed: set[str] | None = None  # the paths the diff touches; None: not known, so no veto
    if approved and findings:
        rc, names = kit.shell.run(["git", "diff", "--name-only", f"{approved}...HEAD"], kit.cwd)
        changed = set(names.split()) if rc == 0 and names.strip() else None
    for f in findings:
        f["reproduced"], f["why"] = prove(f, runs)
        f["ruled"] = standards.cites_rule(f, kit.cwd, added)  # a broken repo rule blocks too
        findings_mod.judge(f, kit.cwd, added, changed)  # a doc contradiction, a base reproduction


# ---- security-review (A1-1): two reviewers, one candidate SHA ----

REVIEWED = re.compile(r"Reviewed revision:[\s*_`]*([0-9a-f]{7,40})", re.I)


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


def granted(doc: dict[str, Any], kit: Kit, review: str) -> dict[str, Any]:
    """The input that asks a review about each finding the owner had a builder fix."""
    found = in_round(kit, str(doc.get("run") or ""), review)
    return {"granted": found} if found else {}


def security_prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """A later visit re-checks the last visit's blocking findings and reviews only the commits
    since the candidate it reviewed. `previous` itself never reaches the reviewers."""
    prev = inputs(doc).get("previous")
    earlier = [f for f in findings_of(prev) or [] if blocks(f)]
    asked = granted(doc, kit, "security")
    span = fix_range(prev.get("sha"), kit) if isinstance(prev, dict) and earlier else None
    if not span:
        return {"output": {"inputs": {"previous": None, **asked}}, "log": ""}
    got = {"findings": earlier, "range": span["range"]}
    return {"output": {"inputs": {"previous": None, "recheck": got, **asked}},
            "log": span["range"]}  # fmt: skip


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
        (rule_id(f) for f in blocking if rule_id(f) not in ("", "-")),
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


def standards_prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The repo's own standards documents, found by code (the agent files of the changed folders
    and what they link). A later visit re-checks the last report's blocking findings and reviews
    only the fix range."""
    ins = inputs(doc)
    got: dict[str, Any] = {"standards": standards.for_run(ins, kit), "previous": None}
    got |= {"candidate": head_rev(kit), **granted(doc, kit, "standards")}
    prev = ins.get("previous")
    out = prev if isinstance(prev, dict) else {}
    earlier = [f for f in findings_of(out) or [] if blocks(f)]
    hit = REVIEWED.search(str(out.get("report") or ""))
    span = fix_range(hit.group(1), kit) if hit and earlier else None
    if span:
        got["recheck"] = {"findings": earlier, "range": span["range"]}
    return {"output": {"inputs": got}, "log": f"{len(got['standards'])} standards files"}


def file_checks(report: str, cwd: Path) -> None:
    """The reviewer's `could-be-a-check` lines become `Add a check:` issues. Best effort: a repo
    with no tracker, or a tracker that fails, loses nothing but the filing."""
    if "could-be-a-check" not in report.lower():
        return
    from factory_engine import sample
    from factory_engine.cli_go import open_tracker

    try:
        if tracker := open_tracker(cwd):
            sample.file_could_be_checks(cwd, report, tracker)
    except Exception as e:  # noqa: BLE001
        print(f"standards: could not file could-be-a-check lines: {e}", file=sys.stderr)


def standards_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
    fs = findings_of(out)
    if fs is None:  # a review that did not happen is never a clean one: ask again
        return {"outcome": "findings", "retry": True, "log": f"standards: {NOT_A_REVIEW}"}
    # a finding blocks only when the reviewer ran its `repro` itself, the rest is advice
    out = {k: v for k, v in copy.deepcopy(out).items() if k != "reviewedAt"}
    cand, said = str(inputs(doc).get("candidate") or ""), REVIEWED.search(str(out.get("report")))
    if cand and cand == head_rev(kit) and (said is None or report._same_rev(said.group(1), cand)):
        out["reviewedAt"] = cand  # code's word for the commit it looked at, never the report's
    fs = findings_of(out) or []
    mark(doc, kit, fs)
    file_checks(str(out.get("report") or ""), kit.cwd)
    blocking = [f for f in fs if blocks(f)]
    advisory = [{**i, "reason": f"standards: {i['reason']}"} for i in advice(fs)]
    # every blocking finding sits in an agent or architecture file: the architecture fix may edit
    # those; a mixed or code finding goes to the builder
    where = "architecture" if blocking and all(
        is_architecture_path(p) for f in blocking for p in finding_files(f)
    ) else "findings"  # fmt: skip
    log = "\n".join(format_finding(f) for f in blocking)
    reply: dict[str, Any] = {"outcome": where, "log": log} if blocking else {"outcome": "clean"}
    return {**reply, "items": advisory, "output": out} if advisory else {**reply, "output": out}


# ---- architecture-check (D12) ----


def architecture_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    out = doc.get("output") or {}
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
