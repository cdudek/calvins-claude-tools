"""A second standards or security pass that checks only
the earlier findings and the fix range (F)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine.stepkit import review
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit
from tests.test_flows import MAJOR_STD

# ---- F: a later visit re-checks the earlier findings and the fix range only ----

NEW = "b" * 40
OLD = "a" * 40
SEC = {
    "severity": "major",
    "file": "api.py",
    "message": "idor",
    "rule": "authz",
    "reproCommand": "curl",
    "reproduced": True,
}


def _kit(diff: str = "api.py\n") -> Kit:
    shell = FakeShell({"git rev-parse": (0, NEW + "\n"), "git diff": (0, diff)})
    return Kit(change=FakeChange(), cwd=Path("."), shell=shell, now=lambda: 1.0)


def _doc(**ins: Any) -> dict[str, Any]:
    return {"inputs": {"change": {"slug": "x"}, "milestone": {"id": "M1"}, **ins}, "output": None}


def test_security_first_visit_is_unchanged_and_a_later_one_gets_findings_and_range() -> None:
    first = review.security_prepare(_doc(previous=None), _kit())
    assert first["output"]["inputs"] == {"previous": None}
    prev = {"sha": OLD, "reviews": [], "findings": [SEC, {**SEC, "severity": "nit"}]}
    got = review.security_prepare(_doc(previous=prev), _kit())["output"]["inputs"]
    assert got["previous"] is None
    assert got["recheck"] == {"findings": [SEC], "range": f"{OLD}..{NEW}"}
    clean = {"sha": OLD, "reviews": [], "findings": []}  # nothing to re-check: a full review
    assert review.security_prepare(_doc(previous=clean), _kit())["output"]["inputs"] == {
        "previous": None
    }


PREV_STD = {"findings": [MAJOR_STD], "report": f"Reviewed revision: {OLD}\n"}


def test_standards_first_visit_is_a_full_review_and_a_later_one_gets_findings_and_range() -> None:
    first = review.standards_prepare(_doc(), _kit())["output"]["inputs"]
    assert first["previous"] is None and "recheck" not in first
    kit = _kit("src/b.py\n")
    got = review.standards_prepare(_doc(previous=PREV_STD), kit)["output"]["inputs"]
    assert got["recheck"] == {"findings": [MAJOR_STD], "range": f"{OLD}..{NEW}"}
    assert "--no-renames" in kit.shell.calls[-1]  # both sides of a rename are listed
    clean = {"findings": [], "report": f"Reviewed revision: {OLD}\n"}  # nothing to re-check
    assert (
        "recheck" not in review.standards_prepare(_doc(previous=clean), _kit())["output"]["inputs"]
    )
