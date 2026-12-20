"""`factory evidence-prune [--repo .] [--days 14] [--dry-run]` (req-11): evidence after review.

Every remote branch `factory/evidence/<slug>` belongs to the PR it was published for (the number
in `changes/<slug>/evidence/pr.json`, else the PR from `release/<slug>`). An open PR
keeps its evidence. A merged or closed PR loses it once the owner's sample is recorded (the PR
carries the `factory:sampled` label, set by `factory sample --done`) or `--days` after it merged or
closed, whichever comes first; the local `changes/<slug>/evidence` folder goes with it.
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory_engine.sample import SAMPLED_LABEL
from factory_engine.stepkit.kit import Kit, RealShell, Shell, json_head
from factory_engine.stepkit.publish import PR_FILE, gh_run

PREFIX = "factory/evidence/"


def add_parsers(sub: Any) -> None:
    p = sub.add_parser("evidence-prune", help="delete the evidence branches of reviewed PRs")
    p.add_argument("--repo", default=".")
    p.add_argument("--days", type=int, default=14, help="days after merge or close")
    p.add_argument("--dry-run", action="store_true")


def prune(
    repo: Path, days: int = 14, dry_run: bool = False, shell: Shell | None = None,
    now: datetime | None = None,
) -> list[str]:  # fmt: skip
    """One line per evidence branch: kept or deleted, and why. [] without a remote or branches."""
    sh = shell or RealShell()
    kit = Kit(change=None, cwd=repo, shell=sh)  # type: ignore[arg-type]  # gh_run needs the shell
    rc, out = sh.run(["git", "ls-remote", "--heads", "origin", f"refs/heads/{PREFIX}*"], repo)
    slugs = [ln.split("refs/heads/" + PREFIX, 1)[1] for ln in out.splitlines() if PREFIX in ln]
    if rc != 0:
        return []
    now = now or datetime.now(UTC)
    lines = []
    for slug in sorted(slugs):
        fields = "state,closedAt,mergedAt,labels"
        try:
            number = int(
                json.loads((repo / "changes" / slug / "evidence" / PR_FILE).read_text())["number"]
            )
        except (OSError, ValueError, KeyError, TypeError):
            number = 0
        if number:
            rc, out = gh_run(kit, ["gh", "pr", "view", str(number), "--json", fields], repo)
        else:
            argv = ["gh", "pr", "list", "--state", "all", "--head", f"release/{slug}",
                    "--limit", "1"]  # fmt: skip
            rc, out = gh_run(kit, [*argv, "--json", fields], repo)
        try:
            pr: dict[str, Any] = json_head(out) if number else json_head(out)[0]
            if not isinstance(pr, dict):
                raise ValueError
        except (ValueError, IndexError):
            lines.append(
                f"{slug}: kept, no pull request found"
                if rc == 0
                else f"{slug}: kept, gh failed: {out.strip()[-120:]}"
            )
            continue
        if pr.get("state") == "OPEN":
            lines.append(f"{slug}: kept, the PR is open")
            continue
        ended = pr.get("mergedAt") or pr.get("closedAt")
        age = (now - datetime.fromisoformat(ended.replace("Z", "+00:00"))).days if ended else 0
        if any(x.get("name") == SAMPLED_LABEL for x in pr.get("labels") or []):
            why = f"the owner's sample is recorded ({SAMPLED_LABEL})"
        elif age >= days:
            why = f"{age} days since the PR {pr.get('state', '').lower()}"
        else:
            lines.append(f"{slug}: kept, not sampled yet and {age} of {days} days")
            continue
        if not dry_run:
            rc, out = sh.run(["git", "push", "origin", "--delete", PREFIX + slug], repo)
            if rc != 0:
                lines.append(f"{slug}: kept, delete failed: {out.strip()[-120:]}")
                continue
            shutil.rmtree(repo / "changes" / slug / "evidence", ignore_errors=True)
        lines.append(f"{slug}: {'would delete' if dry_run else 'deleted'}, {why}")
    return lines


def run(args: argparse.Namespace) -> int:
    print(*prune(Path(args.repo).resolve(), args.days, args.dry_run), sep="\n")
    return 0
