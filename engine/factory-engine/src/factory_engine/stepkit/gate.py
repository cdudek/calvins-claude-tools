"""gate-suites and gate-receipt (A1-1), over `gate_run`.

gate-suites first runs the project's own checks (format, types, structure) on a milestone, so what
a merge or a repair broke is said in minutes; they still run where they always did, in `verify`, and
only a failure counts here. The repair is the one `verify` asks for (`native._fix_round`). Then it
runs integrity, the rule test and the plan's suites on the candidate and the base
(detached jobs, checkpointed by input) and waits for them inside the step: a resume finds a job by
its input and goes on waiting. It returns `pending` with a job id and a deadline only when nothing
is left to wait for and still no verdict (A1-10), and `environment` when a suite failed for the
environment twice (a missing tool is not a builder's to fix, 23/31).
The security review is not part of the suites: at the release, gate-receipt needs its PASS on the
same SHA (a milestone's gate does not: security runs once, on the release candidate).

gate-receipt checks that the suites result in the run record and (at the release) the security PASS
are for the current candidate, and that every ADR the approved plan lists exists with its sections
filled in (D12), then runs the gate once more over the cached checkpoints and appends the `gate`
record.
"""

from __future__ import annotations

import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from factory_engine import gate_run
from factory_engine.plancheck import setup_command
from factory_engine.stepkit import checks, receipts, told, verify
from factory_engine.stepkit.adr import adr_problems
from factory_engine.stepkit.kit import (
    TIMEOUT,
    Kit,
    RealShell,
    inputs,
    milestone_of,
    result,
    write_evidence,
)  # fmt: skip

JOB_WINDOW = 960.0  # one detached suite has a 900 s limit, or the plan's own
CHEAP_RED = 2  # a code of its own: gate-receipt takes a suites result only when it is 0 or 1
LOOK = 1200.0  # seconds for all commands of the early look; the step itself has 3600
EARLY = "early look; the review checks again"
FULL = 30_000  # characters of the checks' whole output a repair gets to read
PENDING = 3  # the gate's code while a detached run is live


def window(g: gate_run.Gate) -> float:
    """How long a look at the detached job counts as a live wait."""
    limits = [gate_run.suite_timeout(s) for s in gate_run.suites_in(g.plan)]
    return max([JOB_WINDOW, *(t + 60.0 for t in limits)])


class LookShell(RealShell):
    """The commands of the early look share `LOOK` seconds, so it never costs the step its own."""

    def __init__(self) -> None:
        self.until = time.monotonic() + LOOK

    def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
        left = max(0.1, self.until - time.monotonic())
        self.limit = left if argv[0] == "bash" else TIMEOUT  # git still has to tidy up
        return super().run(argv, cwd)


def early_look(doc: dict[str, Any], kit: Kit, g: gate_run.Gate) -> tuple[bool, str]:
    """The project's checks before any suite: (they are red, the words for the log). It only ends
    the step sooner and proves nothing: `verify` runs them again on the exact commit. A look that
    could not run stops nothing. The whole output of red checks goes into a file."""
    leg = dict(inputs(doc).get("change") or {})
    head = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)[1].strip()
    shell = LookShell()
    try:
        out = checks.run_checks(
            replace(kit, shell=shell), head, str(leg.get("approved") or ""),
            setup_command(g.plan) or "", verify.known_red_of(kit, leg), early=True,
        )  # fmt: skip
        # what the time cut off is no failure of a check, and on both sides no known one either
        late = time.monotonic() > shell.until
        if not (out.ok or out.env or late):
            file = checks.output_file(g.slug, g.mid)
            write_evidence(kit.cwd, file, f"{head}\n{out.tails(FULL)}\n")
            return True, f"{told.CHECKS_FAILED} {out.tails()}\n({EARLY})"
        why = "no time left" if late else "" if out.ok else out.tails()
    except Exception as e:  # whatever it is, today's step would have gone on
        out, why = None, f"{type(e).__name__}: {e}"
    if why:  # its words stay out of the result: they would be read as the suites' own failure
        print(f"early look: {why}", file=sys.stderr)
        return False, f"GATE checks NOT RUN: the setup, a tool or the time was missing; {EARLY}"
    return False, f"GATE checks OK: {EARLY}" if out and out.commands else ""


def suites_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    m = milestone_of(doc)
    g = gate_run.Gate.from_doc(doc, kit)
    sha = g.code(g.top)
    red, look = (False, "") if g.release else early_look(doc, kit, g)
    if red:
        out = {"code": CHEAP_RED, "failed": ["checks"], "pending": False, "environment": False}
        return result(output={**out, "sha": sha}, log=look)
    r = gate_run.settle(g)
    sha = g.code(g.top)
    out = {
        "code": r.code,
        "failed": r.failed,
        "pending": r.pending,
        "environment": r.environment,
        "sha": sha,
    }
    job = {"id": f"gate-{m['id']}-{(sha or 'head')[:12]}", "deadline": kit.now() + window(g)}
    log = "\n".join([*([look] if look else []), *r.lines[-40:]])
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
        gate_run.record_gate(g)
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
