"""P3: the duplicate-work gate. Before an issue is planned or picked up, code asks the tracker and
the git host whether the work already exists. No model.

Outcomes: `proceed`; `stop` (an open PR, a claim, or the issue is already fixed: the reason and
link say which); `verify-only` (a merged PR fixed it: check the behaviour, do not build).
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from factory_engine.trackers import Tracker, TrackerError
from factory_engine.trackers._cli import Runner, SubprocessRunner

FAILED_MARK = "intake: verification failed"  # `factory verify-issue` writes it
Outcome = Literal["proceed", "stop", "verify-only"]


@dataclass(frozen=True)
class PullRequest:
    url: str
    state: Literal["open", "merged"]
    sha: str = ""  # the merge commit of a merged PR


@dataclass(frozen=True)
class Intake:
    outcome: Outcome
    reason: str = ""
    url: str = ""


# issue ref (the number the PRs name) -> the open and merged PRs that reference it
Host = Callable[[str], list[PullRequest]]


def decide(*, prs: Sequence[PullRequest], claimed: bool, closed: bool) -> Intake:
    for pr in prs:
        if pr.state == "open":
            return Intake("stop", f"an open PR already references it: {pr.url}", pr.url)
    for pr in prs:
        return Intake("verify-only", f"a merged PR fixed it: {pr.url}", pr.url)
    if claimed:
        return Intake("stop", "it is claimed (assigned or running)")
    if closed:
        return Intake("stop", "it is already fixed (closed)")
    return Intake("proceed")


def check_intake(tracker: Tracker, issue_id: str, host: Host) -> Intake:
    issue = tracker.get(issue_id)
    try:
        prs = host(issue_id)
    except (TrackerError, ValueError, TypeError, KeyError) as e:
        # the PR lookup is a duplicate guard, not a gate: a host that cannot answer never stops work
        print(
            f"intake: PR lookup for {issue_id} failed, checking the tracker only: {e}",
            file=sys.stderr,
        )
        prs = []
    if any(c.body.startswith(FAILED_MARK) for c in tracker.comments(issue_id)):
        prs = [p for p in prs if p.state == "open"]  # verified once and still failing: build it
    return decide(
        prs=prs,
        claimed=tracker.claimed(issue_id),
        closed=issue.closed or issue.state == "done",
    )


def gh_host(run: Runner | None = None, repo: str | None = None) -> Host:
    """PRs of the repo that name `#N` in title or body, found with `gh pr list --search`."""
    run = run or SubprocessRunner()

    def prs(ref: str) -> list[PullRequest]:
        argv = ["gh", "pr", "list", "--state", "all", "--search", ref, "--limit", "100",
                "--json", "url,state,title,body,mergeCommit"]  # fmt: skip
        if repo:
            argv += ["-R", repo]
        res = run(argv, None)
        if res.code != 0:
            raise TrackerError(f"gh pr list failed: {res.stderr.strip()[:200]}")
        # a bare number only counts as `#N`; a tracker key such as ENG-12 counts as written
        named = re.compile(rf"{'#' if ref.isdigit() else r'(?<![\w-])'}{re.escape(ref)}(?![\w-])")
        return [
            PullRequest(
                d["url"],
                "merged" if d["state"] == "MERGED" else "open",
                (d.get("mergeCommit") or {}).get("oid", ""),
            )
            for d in json.loads(res.stdout or "[]")
            if d["state"] in ("OPEN", "MERGED") and named.search(f"{d['title']}\n{d['body']}")
        ]

    return prs


_URL = re.compile(r"https://[^/\s]+/([^/\s]+/[^/\s]+)/issues/(\d+)")


def check_issue_url(ref: str, run: Runner | None = None) -> Intake:
    """The gate for `factory plan --issue <url>`; a file or any other ref has no host to ask."""
    m = _URL.fullmatch(ref)
    if not m:
        return Intake("proceed")
    run = run or SubprocessRunner()
    repo, num = m.groups()
    res = run(["gh", "issue", "view", ref, "--json", "state,assignees,labels"], None)
    if res.code != 0:
        raise TrackerError(f"gh issue view failed: {res.stderr.strip()[:200]}")
    d = json.loads(res.stdout)
    return decide(
        prs=gh_host(run, repo)(num),
        claimed=bool(d["assignees"]) or any(x["name"] == "factory:running" for x in d["labels"]),
        closed=d["state"].upper() == "CLOSED",
    )
