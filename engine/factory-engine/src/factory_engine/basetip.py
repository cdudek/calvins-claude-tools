"""A plan's `base` is a branch name, or (`factory plan --base <sha>`) a commit: a run planned on a
release candidate that is not merged yet. A commit is what milestones are cut from; what a PR
targets and what sync-base merges is then the repo's default branch."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

# shortcut: a branch named like 7-40 hex digits reads as a commit; give it a longer name
_SHA = re.compile(r"[0-9a-f]{7,40}")


def is_sha(base: str) -> bool:
    return bool(_SHA.fullmatch(base))


def change_doc(root: Path, slug: str, approved: Any, name: str) -> str:
    """`changes/<slug>/<name>`: the checkout's file, else the approved commit's (a plan approved
    on a branch whose documents the base does not have yet), else ""."""
    file = root / "changes" / slug / name
    if file.is_file():
        return file.read_text(errors="replace")
    if not approved:
        return ""
    p = subprocess.run(
        ["git", "-C", str(root), "show", f"{approved}:changes/{slug}/{name}"],
        capture_output=True, text=True, errors="replace",
    )  # fmt: skip
    return p.stdout if p.returncode == 0 else ""


def cut_ref(base: str) -> str:
    """The ref a run is cut from: the commit itself, else origin's branch."""
    return base if is_sha(base) else f"refs/remotes/origin/{base}"


def ship_branch(shell: Any, cwd: Any, base: str) -> str:
    """The branch a release PR targets and sync-base merges: the base, or origin's default
    branch when the base is a commit (a candidate that merges to main keeps working)."""
    if not is_sha(base):
        return base
    rc, out = shell.run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd)
    name = out.strip().removeprefix("origin/") if rc == 0 else ""
    return name if name and "\n" not in name else "main"
