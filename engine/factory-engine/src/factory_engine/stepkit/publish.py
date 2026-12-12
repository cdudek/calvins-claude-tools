"""integrate and release-pr: the two steps that publish work.

Both check the mandatory receipts themselves, before anything moves, whatever the flow says
(A1-8). integrate is the 1.x compare-and-swap on the local integration ref: a tip that moved is
the outcome `moved` (A1-4), which the flow answers with refresh-from-tip, not a retry.
release-pr checks `hold` and `spend` before the first push (A1-3), then pushes, opens the PR and
hands it to the 1.x `release-merge`, which follows the checks and records the owner handoff.
"""

from __future__ import annotations

import re
from typing import Any

from factory_engine.stepkit import receipts, rules
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result
from factory_engine.stepkit.simple import status_eval

# ---- integrate ----


def integrate_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    m = milestone_of(doc)
    code = kit.legacy.code_sha("HEAD", kit.cwd) or ""
    missing = receipts.milestone_missing(kit.legacy.records(), m, code, kit.legacy.holdout_digest())
    if missing:
        return result(output={"status": "refused", "missing": missing}, log="; ".join(missing))
    r = kit.legacy.run("integrate", milestone=m["id"], cwd=kit.cwd)
    if r.code == 0:
        return result(output={"status": "merged"}, log=r.tail(3))
    moved = "integration tip moved" in r.text
    return result(output={"status": "moved" if moved else "refused", "code": r.code}, log=r.tail(8))


def integrate_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("merged", "moved", "refused"), "refused")


# ---- release-pr ----

CI_WAIT = 1800.0  # 1.x waits 30 minutes for a pending check, then opens an item
POLL = 240.0


HANDOFF = re.compile(
    r"^(?:RELEASE OK )?HANDOFF (?P<url>\S+)(?:.*verified head (?P<head>[0-9a-f]{7,40}))?"
)


def pr_body(slug: str, conflicts: Any, off: Any = None) -> str:
    """The PR body. The owner approved a plan that contradicts a repo rule: the PR says so."""
    lines = [f"Release candidate of {slug}."]
    if conflicts:
        lines += ["", "## Plan contradicts repo rules"]
        lines += [f"- {rules.conflict_line(c)}" for c in conflicts]
    if off:
        lines += ["", "## Stations off for this run"]
        lines += [f"- {s}" for s in off]
    return "\n".join(lines)


def release_pr_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    ship = dict(ins.get("shipping") or {})
    leg = dict(ins["legacy"])
    milestones = list(ins.get("milestones") or [])
    if ship.get("hold"):  # nothing is pushed: the owner restores the hold
        return result(output={"status": "held", "why": "the plan holds the release"}, log="hold")
    if ship.get("spend") == "none":  # absent: no limit, as in 1.x
        return result(
            output={"status": "held", "why": "spend is none: a push would start paid CI"},
            log="spend none",
        )
    code = kit.legacy.code_sha("HEAD", kit.cwd) or ""
    only = milestone_of(doc) if ins.get("scope") == "milestone" else None
    holdout = kit.legacy.holdout_digest()
    if only:  # a milestone PR into base: that milestone's receipts
        missing = receipts.milestone_missing(kit.legacy.records(), only, code, holdout)
    else:
        missing = receipts.release_missing(
            kit.legacy.records(),
            milestones,
            list(ins.get("requirements") or []),
            code,
            holdout,
            bool(ship.get("integration")),
        )
    if missing:
        return result(output={"status": "refused", "missing": missing}, log="; ".join(missing))
    # 1.x release-merge accepts only the integration branch's PR when the plan has one
    branch = ship.get("integration") or ship.get("releaseBranch") or f"release/{leg['slug']}"
    base = ship.get("base") or "main"
    rc, sha = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)
    src_head = sha.strip()
    src = sha.strip()
    if ship.get("integration"):
        # the receipts bind to HEAD, so HEAD is the candidate: a fix after the last milestone
        # (fix-architecture, a gap round) lives only there. Publish the ref only when it is
        # that candidate, or an ancestor of it that we advance; never a stale or diverged tip.
        src = f"refs/factory/{leg['slug']}/integration"
        _, tip = kit.shell.run(["git", "rev-parse", src], kit.cwd)
        if tip.strip() != src_head and tip.strip():
            up, _ = kit.shell.run(
                ["git", "merge-base", "--is-ancestor", tip.strip(), src_head], kit.cwd
            )
            moved, _ = (
                kit.shell.run(["git", "update-ref", src, src_head, tip.strip()], kit.cwd)
                if up == 0
                else (1, "")
            )
            if up != 0 or moved != 0:
                return result(
                    output={
                        "status": "refused",
                        "why": f"the integration ref {tip.strip()[:7]} is not the verified "
                        f"candidate {src_head[:7]}",
                    },
                    log="integration ref differs from the verified candidate",
                )
    rc, out = kit.shell.run(["git", "push", "origin", f"{src}:refs/heads/{branch}"], kit.cwd)
    if rc != 0:
        return result(output={"status": "refused", "why": "push failed"}, log=out[-600:])
    number = open_pr(kit, branch, base)
    if not number:
        rc, made = kit.shell.run(
            [
                "gh",
                "pr",
                "create",
                "--base",
                base,
                "--head",
                branch,
                "--title",
                f"{leg['slug']}: release",
                "--body",
                pr_body(leg["slug"], ins.get("conflicts"), ins.get("stationsOff")),
            ],
            kit.cwd,
        )
        found = re.search(r"/pull/(\d+)", made)
        if not found or (rc != 0 and "already exists" not in made):  # a race: reuse that PR
            return result(
                output={"status": "refused", "why": "gh pr create failed"}, log=made[-600:]
            )
        number = found.group(1)
    r = kit.legacy.run(
        "release-merge", "--pr", number, *(["--M", only["id"]] if only else []), cwd=kit.cwd
    )
    low = r.text.lower()
    # `RELEASE OK HANDOFF <pr url> (the owner merges it; verified head <sha>)`: with merge: owner
    # that is the intended end state, so the step reports it as one and the flow ends `done`.
    hand = next((m for ln in r.lines if (m := HANDOFF.search(ln))), None)
    if hand:
        return result(
            output={
                "status": "handoff",
                "pr": number,
                "url": hand["url"],
                "verifiedHead": hand["head"] or "",
            },
            log=r.tail(3),
        )
    # base moved after the sync (1.x says `RETRY conflict`, which is no CI wait): sync again
    if "conflicts with" in low:
        return result(output={"status": "stale", "pr": number}, log=r.tail(5))
    # pending checks, or GitHub still computing mergeability right after the PR opened
    if "pending" in low or "next: retry" in low or " unknown " in f" {low} ":
        job = {"id": f"ci-{number}", "deadline": kit.now() + CI_WAIT}
        return result(output={"status": "waiting", "pr": number}, log=r.tail(5), pending=job)
    if "failing" in low or "failed" in low or "red" in low.split():
        return result(output={"status": "ci-red", "pr": number}, log=r.tail(8))
    return result(output={"status": "refused", "pr": number, "code": r.code}, log=r.tail(8))


def open_pr(kit: Kit, branch: str, base: str) -> str:
    """The number of the open PR from `branch` into `base`, or "" (sous merge: reuse, never a
    second create). The shell joins stderr after stdout, so gh's hints follow the number."""
    rc, out = kit.shell.run(
        ["gh", "pr", "list", "--head", branch, "--base", base, "--state", "open",
         "--json", "number", "-q", ".[0].number"],
        kit.cwd,
    )  # fmt: skip
    found = re.match(r"\s*(\d+)\s", out + "\n")
    return found.group(1) if rc == 0 and found else ""


def release_pr_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("handoff", "held", "waiting", "ci-red", "stale", "refused"), "refused")
