"""integrate and release-pr: the two steps that publish work.

Both check the mandatory receipts themselves, before anything moves, whatever the flow says
(A1-8). integrate is the compare-and-swap on the local integration ref
(`factory_engine.integrate`): a tip that moved is
the outcome `moved` (A1-4), which the flow answers with refresh-from-tip, not a retry.
release-pr checks `hold` and `spend` before the first push (A1-3), then pushes, opens the PR and
follows the PR's checks itself and records the owner handoff (`handoff`) or the merge (`merged`)
in the ledger. Nothing here calls the 1.x scripts.
"""

from __future__ import annotations

import json
import re
from typing import Any

from factory_engine import integrate
from factory_engine.stepkit import receipts
from factory_engine.stepkit.findings import advice, findings_of
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result
from factory_engine.stepkit.risk import scope_problem
from factory_engine.stepkit.simple import status_eval

# ---- integrate ----


def integrate_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    m = milestone_of(doc)
    code = kit.change.code_sha("HEAD", kit.cwd) or ""
    ins = inputs(doc)
    missing = receipts.milestone_missing(
        kit.change.records(), m, code, kit.change.holdout_digest(), receipts.verify_runs(ins)
    )
    if missing:
        return result(output={"status": "refused", "missing": missing}, log="; ".join(missing))
    status, log = integrate.integrate(
        kit, m["id"], dict(ins.get("shipping") or {}), dict(ins["change"])["slug"]
    )
    return result(output={"status": status}, log=log)


def integrate_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("merged", "moved", "refused"), "refused")


# ---- release-pr ----

CI_WAIT = 1800.0  # 1.x waits 30 minutes for a pending check, then opens an item
POLL = 240.0

PR_FIELDS = (
    "number,url,state,headRefOid,headRefName,baseRefName,baseRefOid,mergeStateStatus,"
    "mergeCommit,isDraft,autoMergeRequest"
)
MERGEABLE = ("CLEAN", "HAS_HOOKS", "UNSTABLE")  # GitHub's merge states a PR may be handed off in


def tier_lines(tiers: Any, release: Any) -> list[str]:
    """One line per milestone, then the release candidate: its risk tier and why."""
    rows = {str(k): v for k, v in dict(tiers or {}).items()}
    if isinstance(release, dict) and release.get("tier"):
        rows["release"] = release
    return [
        f"- {k}: {v.get('tier')} ({'; '.join(v.get('why') or [])})"
        for k, v in rows.items()
        if isinstance(v, dict) and v.get("tier")
    ]


NOT_AT_RELEASE = ("security", "verify")  # security: the flow's own predicate; verify: per milestone


def advice_lines(*reviews: Any) -> list[str]:
    """`file:line message (review)` for every blocker or major whose reproduction did not fail."""
    out: list[str] = []
    for review in reviews:
        parts = review.get("reviews") if isinstance(review, dict) else None
        for part in parts if isinstance(parts, list) else [review]:
            for i in advice(findings_of(part) or []):
                f = i["finding"]
                line = f":{f['line']}" if f.get("line") is not None else ""
                out.append(f"- {f['file']}{line} {f['message']}")
    return list(dict.fromkeys(out))


def skipped_line(release: Any) -> str:
    """The stations the release candidate's tier switched off, named once."""
    if not isinstance(release, dict) or not release.get("tier"):
        return ""
    run = release.get("run") or {}
    off = sorted(s for s, on in run.items() if not on and s not in NOT_AT_RELEASE)
    return f"Not run on the {release['tier']} tier: {', '.join(off)}" if off else ""


def pr_body(
    slug: str, off: Any = None, tiers: Any = None, release: Any = None,
    cadence: Any = None, items: Any = None, advised: Any = None,
) -> str:  # fmt: skip
    """The PR body: what the owner should know before merging."""
    lines = [f"Release candidate of {slug}."]
    if cadence:
        lines += ["", f"Test cadence: {cadence}"]
    if off:
        lines += ["", "## Stations off for this run"]
        lines += [f"- {s}" for s in off]
    if items:
        lines += ["", "## Open items for the owner", *[f"- {i}" for i in items]]
    if advised:
        lines += ["", "## Advice (not blocking)", *advised]
    if note := skipped_line(release):
        lines += ["", note]
    if rows := tier_lines(tiers, release):
        lines += ["", "## Risk tiers", *rows]
    return "\n".join(lines)


def release_pr_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    ship = dict(ins.get("shipping") or {})
    leg = dict(ins["change"])
    milestones = list(ins.get("milestones") or [])
    if ship.get("hold"):  # nothing is pushed: the owner restores the hold
        return result(output={"status": "held", "why": "the plan holds the release"}, log="hold")
    if ship.get("spend") == "none":  # absent: no limit, as in 1.x
        return result(
            output={"status": "held", "why": "spend is none: a push would start paid CI"},
            log="spend none",
        )
    if why := scope_problem(kit, ins):  # the final candidate left the approved scope: ask the owner
        return result(output={"status": "refused", "why": why}, log=why)
    code = kit.change.code_sha("HEAD", kit.cwd) or ""
    only = milestone_of(doc) if ins.get("scope") == "milestone" else None
    holdout = kit.change.holdout_digest()
    if only:  # a milestone PR into base: that milestone's receipts
        missing = receipts.milestone_missing(
            kit.change.records(), only, code, holdout, receipts.verify_runs(ins)
        )
    else:
        missing = receipts.release_missing(
            kit.change.records(),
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
                pr_body(
                    leg["slug"],
                    ins.get("stationsOff"),
                    ins.get("tiers"),
                    ins.get("release"),
                    ins.get("cadence"),
                    ins.get("openItems"),
                    advice_lines(ins.get("securityOut"), ins.get("standardsOut")),
                ),
            ],
            kit.cwd,
        )
        found = re.search(r"/pull/(\d+)", made)
        if not found or (rc != 0 and "already exists" not in made):  # a race: reuse that PR
            return result(
                output={"status": "refused", "why": "gh pr create failed"}, log=made[-600:]
            )
        number = found.group(1)
    return release_merge(kit, number, branch, base, src_head, leg["slug"], only, ins)


def _json(text: str) -> Any:
    """The JSON value at the start of gh's output (the shell appends stderr after stdout)."""
    try:
        return json.JSONDecoder().raw_decode(text.lstrip())[0]
    except ValueError:
        return None


def release_merge(
    kit: Kit,
    number: str,
    branch: str,
    base: str,
    candidate: str,
    slug: str,
    only: dict[str, Any] | None,
    ins: dict[str, Any],
) -> dict[str, Any]:
    """Follow the PR to its end state and record it; never merge it. The PR must be the open one
    from `branch` into `base` at exactly the local candidate (the head the receipts bind to):
    mergeable, not a draft, every required check green. Then the owner hands off (`handoff`
    record); a PR the owner already merged is a `merged` record. Both end the run as `handoff`."""
    rc, out = kit.shell.run(["gh", "pr", "view", number, "--json", PR_FIELDS], kit.cwd)
    info = _json(out) if rc == 0 else None
    if not isinstance(info, dict):
        return result(
            output={"status": "refused", "pr": number, "why": "gh pr view failed"}, log=out[-600:]
        )

    def refused(why: str) -> dict[str, Any]:
        return result(output={"status": "refused", "pr": number, "why": why}, log=why)

    head, url = str(info.get("headRefOid", "")), str(info.get("url", ""))
    final = only is None
    code = kit.change.code_sha(head, kit.cwd) or ""
    if info.get("state") == "MERGED":  # the owner was faster: record the merge, that is the end
        sha = (info.get("mergeCommit") or {}).get("oid")
        if info.get("baseRefName") != base or not sha:
            return refused(f"PR {number} merged into {info.get('baseRefName')}, not {base}")
        if head != candidate:
            return refused(f"PR {number} merged head {head[:7]}, not the candidate {candidate[:7]}")
        kit.change.add(
            {
                "t": "merged",
                "kind": "release" if final else "pr",
                "M": (only or {}).get("id"),
                "pr": number,
                "headSha": head,
                "codeSha": code,
                "mergeSha": sha,
                "base": base,
            }
        )
        return result(
            output={
                "status": "handoff",
                "pr": number,
                "url": url,
                "verifiedHead": head,
                "merged": True,
            },
            log=f"PR {number} is already merged as {sha}",
        )
    if info.get("state") != "OPEN":
        return refused(f"PR {number} is {info.get('state')}, not open")
    if info.get("baseRefName") != base or info.get("headRefName") != branch:
        return refused(
            f"PR {number} is {info.get('headRefName')} -> {info.get('baseRefName')}, "
            f"not {branch} -> {base}"
        )
    if head != candidate:  # the handoff is for the candidate this run built and verified
        return refused(f"PR {number}'s head {head[:7]} is not the local candidate {candidate[:7]}")
    if info.get("isDraft"):
        return refused(f"PR {number} is a draft")
    if (ins.get("ci") or {}).get("tier") in ("ship", "show") and not info.get("autoMergeRequest"):
        # the base's ci-paths.json says CI needs no human for this diff: GitHub merges it when the
        # required checks are green. An `ask` tier, or no rules file, is never armed.
        kit.shell.run(["gh", "pr", "merge", number, "--squash", "--auto"], kit.cwd)
    state = info.get("mergeStateStatus")
    if state in ("BEHIND", "DIRTY"):  # base moved after the sync: the flow syncs and verifies again
        if state == "BEHIND":
            kit.shell.run(["gh", "pr", "update-branch", number, "--rebase"], kit.cwd)
        return result(
            output={"status": "stale", "pr": number}, log=f"PR {number} is {state} against {base}"
        )
    waiting = {"id": f"ci-{number}", "deadline": kit.now() + CI_WAIT}
    rc, text = kit.shell.run(
        ["gh", "pr", "checks", number, "--required", "--json", "name,bucket,link"], kit.cwd
    )
    rows = _json(text)
    if not isinstance(rows, list):
        if not re.search(r"no (?:required )?checks reported", text, re.I):  # unknown is never green
            return result(
                output={"status": "waiting", "pr": number},
                pending=waiting,
                log=f"the required checks of PR {number} cannot be read: {text[-300:]}",
            )
        rows = []
    red = [x for x in rows if x.get("bucket") in ("fail", "cancel")]
    wait = [x for x in rows if x.get("bucket") not in ("pass", "skipping", "fail", "cancel")]
    if red:
        return result(
            output={"status": "ci-red", "pr": number},
            log=f"required check {red[0].get('name')} is red on PR {number}",
        )
    if wait:
        return result(
            output={"status": "waiting", "pr": number},
            pending=waiting,
            log=f"required check {wait[0].get('name')} is pending on PR {number}",
        )
    if state == "BLOCKED":  # green checks but a required review or rule is outstanding: the owner's
        return refused(f"PR {number} is blocked by a required review or rule")
    if state not in MERGEABLE:  # UNKNOWN right after the PR opened: GitHub is still computing
        return result(
            output={"status": "waiting", "pr": number},
            pending=waiting,
            log=f"GitHub reports PR {number} as {state}",
        )
    base_oid = info.get("baseRefOid")
    if not any(
        r.get("t") == "handoff"
        and r.get("pr") == number
        and r.get("headSha") == head
        and r.get("baseOid") == base_oid
        for r in kit.change.records()
    ):
        kit.change.add(
            {
                "t": "handoff",
                "pr": number,
                "url": url,
                "headSha": head,
                "codeSha": code,
                "base": base,
                "baseOid": base_oid,
                "M": (only or {}).get("id"),
                "final": final,
            }
        )
    return result(
        output={"status": "handoff", "pr": number, "url": url, "verifiedHead": head},
        log=f"HANDOFF {url} (the owner merges it; verified head {head})",
    )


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
