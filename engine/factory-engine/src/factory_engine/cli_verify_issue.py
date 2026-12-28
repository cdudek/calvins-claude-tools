"""`factory verify-issue <issue>`: a merged PR fixed the issue, so check it instead of rebuilding.

The `verify-only` flow runs the hidden-test writer on the issue text alone and the existing
hidden-test runner on the fixed commit, in a throwaway worktree. Code decides:
all pass -> comment and close; a failure -> comment the failing requirements (never the test) and
set the issue ready, so a normal run picks it up; anything else -> comment and touch nothing.
"""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

from factory_engine import holdouts, light
from factory_engine.cli_verify import run_flow
from factory_engine.intake import FAILED_MARK, Host, PullRequest
from factory_engine.ports import AgentPort
from factory_engine.stepkit import verify_skill as vs
from factory_engine.stepkit.kit import RealShell, Shell
from factory_engine.trackers import Tracker, TrackerError


def _ref(shell: Shell, repo: Path, pr: PullRequest) -> str:
    if pr.sha:
        return pr.sha
    code, _ = shell.run(["git", "rev-parse", "--verify", "--quiet", "origin/HEAD"], repo)
    return "origin/HEAD" if code == 0 else "HEAD"


def verify_issue(
    repo: Path,
    issue_id: str,
    tracker: Tracker,
    host: Host,
    agent: AgentPort | None = None,
    shell: Shell | None = None,
) -> int:
    shell = shell or RealShell()
    merged = [p for p in host(issue_id) if p.state == "merged"]
    if not merged:
        print(f"verify-issue: no merged PR references {issue_id}")
        return 1
    pr = merged[0]
    issue = tracker.get(issue_id)
    slug = f"verify-{re.sub(r'[^a-z0-9]+', '-', issue_id.lower()).strip('-')}-{int(time.time())}"
    store = holdouts.store_dir(repo, slug)
    runs = repo / ".factory" / "runs" / slug
    wt = runs / "wt"
    ref = _ref(shell, repo, pr)
    if why := vs.add_worktree(shell, repo, wt, None, ref):
        tracker.comment(issue_id, f"intake: could not check out {ref} to verify: {why}")
        return 2
    plan = {
        "issueText": f"# {issue.title}\n\n{issue.body}\n",
        "change": {"planPath": "", "approved": "", "slug": slug},
        "milestone": {"id": "verify-only"},
    }
    try:
        sha = shell.run(["git", "rev-parse", "HEAD"], wt)[1].strip()
        try:
            rec = run_flow(repo, "verify-only", plan, slug, wt, agent)
        except Exception as e:  # noqa: BLE001 - any failure is "error": comment, touch nothing
            return _note(tracker, issue_id, f"verification could not run: {e}")
        out = dict((rec.data.get("run") or {}).get("output") or {})
        status = out.get("status")
        if rec.status != "done" or status not in ("passed", "failed", "unfixed"):
            return _note(tracker, issue_id, f"verification could not run ({status or rec.reason})")
        if status == "passed":
            seen = {c for t in out.get("tests") or [] if t.get("result") == "PASS"
                    for c in t.get("covers") or []}  # fmt: skip
            if untested := [
                a["id"] for a in light.acceptance(str(plan["issueText"])) if a["id"] not in seen
            ]:
                return _note(tracker, issue_id, f"no passing test covers {', '.join(untested)}")
            tracker.close(issue_id, f"verified fixed by {pr.url} at {sha[:12]}")
            print(f"verify-issue: {issue_id} verified fixed by {pr.url}")
            return 0
        lines = "\n".join(f"- {f['requirement']}" for f in out.get("failed") or [])
        tracker.comment(
            issue_id, f"{FAILED_MARK} at {sha[:12]} ({pr.url}); still failing:\n{lines}"
        )
        if issue.closed:  # a merged fix closed it; a failed check must put it back in play
            tracker.reopen(issue_id)
        tracker.set_state(issue_id, "ready")
        print(f"verify-issue: {issue_id} still fails; set ready")
        return 1
    except TrackerError as e:
        print(f"verify-issue: {e}")
        return 2
    finally:
        vs.drop_worktree(shell, repo, wt)
        shutil.rmtree(runs, ignore_errors=True)
        shutil.rmtree(store, ignore_errors=True)


def _note(tracker: Tracker, issue_id: str, text: str) -> int:
    tracker.comment(issue_id, f"intake: {text}; left as it was")
    print(f"verify-issue: {issue_id}: {text}")
    return 2
