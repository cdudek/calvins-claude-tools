"""The Conventional Commit type of a release PR, worked out in code from the change.

semantic-release reads the squash commit, which is the PR title, so the title must say patch,
minor or major. The delta decides (its entries are the `spec_patch` ones); the plan can override:

* `releaseType:` in the plan's json block names the type outright.
* `breaking: true` in the plan, or a MODIFIED or REMOVED entry the owner marked `[breaking]`,
  makes the release major: `feat!` and a `BREAKING CHANGE:` footer in the PR body.
* a diff of documentation only ships no behaviour: `docs`.
* a bug (work type) or a delta that only MODIFIES is `fix`; one that ADDs a requirement is `feat`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

from factory_engine import naming, spec_patch

TYPES: Final = ("feat", "fix", "perf", "refactor", "docs", "chore", "test", "build", "ci", "style")
_BREAKING = re.compile(r"\[breaking\]", re.I)


def breaking_entries(delta: str) -> list[str]:
    """The ids of the entries that MODIFY or REMOVE a requirement the owner marked `[breaking]`
    (in the delta line, or the line it replaces)."""
    return [
        e[1]
        for e in spec_patch.entries(delta)
        if e[0] in ("MODIFIED", "REMOVED") and _BREAKING.search(f"{e[2] or ''} {e[3]}")
    ]


def release_type(
    delta: str,
    work_type: str = "",
    docs_only: bool = False,
    given: str = "",
    breaking: bool = False,
) -> tuple[str, bool]:
    """(type, breaking). `given` is the plan's `releaseType`, which wins the type."""
    major = breaking or bool(breaking_entries(delta))
    if given:
        return given, major
    if docs_only:
        return "docs", False
    if major:
        return "feat", True
    if work_type == "bug":
        return "fix", False
    entries = spec_patch.entries(delta)
    if entries and not any(e[0] == "ADDED" for e in entries):
        return "fix", False
    return "feat", False


def footer(delta: str, slug: str) -> str:
    """The PR body's last paragraph for a breaking release: semantic-release reads it."""
    ids = breaking_entries(delta)
    what = f"changes {', '.join(ids)}" if ids else "changes behaviour its users rely on"
    return f"\n\nBREAKING CHANGE: {naming.change_name(slug)} {what}.\n"


def errors(plan: Mapping[str, Any]) -> list[str]:
    errs = []
    if "releaseType" in plan and plan["releaseType"] not in TYPES:
        errs.append(f"releaseType must be one of {', '.join(TYPES)}")
    if "breaking" in plan and not isinstance(plan["breaking"], bool):
        errs.append("breaking must be true or false")
    return errs
