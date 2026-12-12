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

from factory_engine.stepkit import checks, receipts, report
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, write_evidence

PREFIX = "verifier"
UNCHECKED = (
    "final verify: unchecked: no check ran for a change that touches code. Put the project's "
    "checks in .factory/factory.yaml, or write `checks: []` and a `checks_reason` to opt out."
)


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


def foreign_checkout(kit: Kit, slug: str) -> str:
    """Why `kit.cwd` is not a checkout the engine made for this run (`<repo>/.worktrees/<slug>-*`,
    see native.ensure_worktree); empty when it is. The repo root and a developer's own worktree,
    inside `.worktrees/` or not, are never ours to clean."""
    code, out = kit.shell.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], kit.cwd
    )
    cwd = kit.cwd.resolve()
    if code != 0 or not out.strip():
        return f"{cwd} has no git repository"
    mine = Path(out.strip()).resolve().parent / ".worktrees"
    if slug and cwd.parent == mine and cwd.name.startswith(f"{slug}-"):
        return ""
    return f"{cwd} is not a `{slug}-*` checkout under {mine}"


def clean_checkout(kit: Kit, slug: str) -> str:
    """A verifier gets a clean checkout: whatever an earlier run (a dev server, a generator)
    left uncommitted is gone, so the read-only verifier and the local gate see the candidate
    alone. Only a worktree the engine created for this run is touched, never the repo root or a
    developer's own worktree, and `changes/` (the evidence earlier steps wrote) is kept. Returns
    why the clean was skipped, or an empty string."""
    if why := foreign_checkout(kit, slug):
        return why
    keep = ":(exclude)changes"
    kit.shell.run(
        ["git", "restore", "--staged", "--worktree", "--source=HEAD", "--", ".", keep], kit.cwd
    )
    kit.shell.run(["git", "clean", "-fdq", "-e", "changes", "-e", ".factory"], kit.cwd)
    return ""


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    slug = str((inputs(doc).get("legacy") or {}).get("slug") or "")
    why = clean_checkout(kit, slug)
    log = f"request built; clean skipped: {why}" if why else "request built"
    return {"output": {"inputs": {"expected": expected_for(doc, kit)}}, "log": log}


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins, m = inputs(doc), milestone_of(doc)
    exp = ins.get("expected") or expected_for(doc, kit)
    rep = doc.get("output")
    legacy_info = ins.get("legacy") or {}
    gate = checks.run_checks(  # code, not the model, runs the project's checks
        kit,
        exp["candidate"],
        str(legacy_info.get("approved") or ""),
        str(ins.get("setup") or ""),
    )
    slug = (ins.get("legacy") or {}).get("slug", "change")
    if gate.ran:
        write_evidence(
            kit.cwd,
            final_path(slug, m["id"], exp["candidate"][:12], "checks"),
            gate.header() + "\n\n" + gate.transcript + "\n",
        )
    if not gate.ok and gate.env:  # a broken environment is not a code bug: no builder can fix it
        return {
            "outcome": "unverified",
            "retry": False,
            "log": "check environment: " + gate.transcript[-1500:],
        }
    if not gate.ok:
        return {"outcome": "bug", "log": gate.transcript[-1500:]}
    seen = gate.header().splitlines()[0] if gate.unchecked else ""  # said in every verdict's log
    if gate.blocks and ins.get("scope") == "final":  # the release is never built on no checks
        return {"outcome": "unproven", "log": UNCHECKED + "\n" + seen}
    clash = ""
    if isinstance(rep, dict) and (bad := report.invalid(rep.get("requirements"))):
        return {"outcome": "unverified", "retry": True, "log": "; ".join(bad)}  # before any proof
    if isinstance(rep, dict):  # once: routing and the evidence file read the same rows
        rep = {**rep, "requirements": report.normalized(rep.get("requirements"))}
    if isinstance(rep, dict) and gate.proved:  # a requirement the gate proves needs no model row
        rows = proven(rep.get("requirements"), exp, gate, exp["candidate"])
        rep = {**rep, "requirements": rows}
        clash = contradictions(rows, gate, exp["candidate"])
    chk = report.check(rep, exp)
    if not chk.ok or rep is None:
        return {"outcome": "unverified", "retry": True, "log": "; ".join(chk.problems)}
    code = kit.legacy.code_sha(exp["candidate"], kit.cwd)
    path = final_path(slug, m["id"], str(code), "verify")
    write_evidence(kit.cwd, path, report.to_legacy_markdown(rep, exp))
    r = kit.legacy.run("verify", "--report", path, milestone=m["id"], cwd=kit.cwd)
    outcome = report.outcome_of(chk.rows, chk.scenarios, chk.findings)
    log = r.tail(8)
    if outcome == "passed" and r.code != 0:  # 1.x refuses it (a digest it computes itself)
        return {"outcome": "unverified", "retry": False, "log": log}
    if outcome == "unverified" and (why := unproven(chk.rows, exp, ins.get("scope"))):
        return {"outcome": "unproven", "log": why + "\n" + log}
    return {"outcome": outcome, "log": "\n".join(x for x in (seen, clash, log) if x)}


def unproven(rows: dict[str, dict[str, Any]], exp: dict[str, Any], scope: Any) -> str:
    """The reason a requirement has no PASS at the candidate, or "". integrate, delta and
    release-pr refuse on exactly that, so the flow parks here instead of running the stations
    after it for a candidate the gate will refuse (defect 71). A scenario alone stays an item."""
    ids = [r["id"] for r in exp["requirements"] if rows[r["id"]].get("result") != "PASS"]
    if not ids:
        return ""
    seen = str(rows[ids[0]].get("observed") or "").strip().splitlines() or ["-"]
    label = "final verify" if scope == "final" else "verify"
    return f"{label}: {', '.join(ids)} UNVERIFIED at {exp['candidate'][:12]}: {seen[0][:160]}"


def proven(rows: Any, exp: dict[str, Any], gate: checks.Outcome, cand: str) -> list[dict[str, Any]]:
    """The report's rows with the gate-proved requirements the model could not verify (UNVERIFIED
    or no row) replaced by the check's own PASS. A FAIL the model observed stays: the check
    passing does not erase it, the contradiction goes to a builder as a bug, so its `gap` label
    is dropped (a FAIL without a label is a bug, in the outcome and in the 1.x evidence file)."""
    rows = [r for r in rows or [] if isinstance(r, dict)]
    failed = {r.get("id") for r in rows if r.get("result") == "FAIL"}
    keep = [
        {k: x for k, x in r.items() if k != "label"} if r.get("id") in gate.proved else r
        for r in rows
        if r.get("id") not in gate.proved or r.get("id") in failed
    ]
    mine = [
        {
            "id": r["id"], "result": "PASS", "inputHash": r["inputHash"], "candidate": cand,
            "expected": "the project's check passes", "observed": f"check PASS at {cand[:12]}",
            "command": "the engine's own check run (changes/.../checks-*.md)",
        }
        for r in exp["requirements"] if r["id"] in gate.proved and r["id"] not in failed
    ]  # fmt: skip
    return [*keep, *mine]


def contradictions(rows: list[dict[str, Any]], gate: checks.Outcome, cand: str) -> str:
    """One line per gate-proved requirement the model saw FAIL: both observations, for the log."""
    return "\n".join(
        f"{r['id']}: the check that proves it passed at {cand[:12]}, the verifier observed FAIL: "
        + (str(r.get("observed") or "").strip().splitlines() or ["-"])[0][:200]
        for r in rows if r.get("id") in gate.proved and r.get("result") == "FAIL"
    )  # fmt: skip


def final_path(slug: str, ms: str, code: str, name: str) -> str:
    return str(Path("changes") / slug / "evidence" / ms / f"{name}-{code}.md")
