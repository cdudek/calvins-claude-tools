"""The ADR gate check (D12): every ADR the approved plan lists under `adrs` must exist in the
candidate with its five sections filled in.

It runs inside `gate-receipt`, which is mandatory and frozen at GO (A1-8), so no flow override
can drop it. The list is read from the approved plan commit, never from a flow input, so an
override cannot pass an empty one. The section names are the ones `skills/plan/references/
architecture.md` gives the planner; keep the two in step.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from factory_engine.stepkit.kit import Shell

SECTIONS = ("Context", "Decision", "Alternatives", "Consequences", "Status")
STATUSES = ("proposed", "accepted", "superseded")
_BLOCK = re.compile(r"^```json factory\s*\n(.*?)\n```", re.S | re.M)
_HEADING = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.M)
_SUCCESSOR = re.compile(r"\b\d{4}\b")


def _show(shell: Shell, cwd: Path, approved: object, path: str) -> tuple[int, str]:
    return shell.run(["git", "-C", str(cwd), "show", f"{approved}:{path}"])


def listed_adrs(legacy: dict[str, Any], cwd: Path, shell: Shell) -> tuple[list[str], str | None]:
    """(the plan's `adrs`, why they could not be read). A run record with no plan path (a unit
    test of another step) lists none."""
    plan_path, approved = legacy.get("planPath"), legacy.get("approved")
    if not plan_path or not approved:
        return [], None
    code, text = _show(shell, cwd, approved, str(plan_path))
    m = _BLOCK.search(text) if code == 0 else None
    if m is None:
        return [], f"cannot read the approved plan {plan_path} at {str(approved)[:12]}"
    try:
        block = json.loads(m.group(1))
    except json.JSONDecodeError:
        return [], f"the approved plan {plan_path} has no valid json factory block"
    adrs = block.get("adrs", []) if isinstance(block, dict) else []
    return [a for a in adrs if isinstance(a, str)], None


def sections_of(text: str) -> dict[str, str]:
    """Heading to body, for the `##` headings of an ADR."""
    marks = list(_HEADING.finditer(text))
    return {
        m.group(1).strip(): text[m.end() : marks[i + 1].start() if i + 1 < len(marks) else None]
        for i, m in enumerate(marks)
    }


def adr_file_problems(path: str, text: str) -> list[str]:
    found = sections_of(text)
    empty = [s for s in SECTIONS if not found.get(s, "").strip()]
    if empty:
        return [f"{path}: missing or empty section(s) {', '.join(empty)}"]
    words = found["Status"].strip().split()
    status = words[0].strip("*_`.:,").lower()
    if status not in STATUSES:
        return [f"{path}: Status must start with proposed, accepted or superseded, not `{status}`"]
    if status == "superseded" and not _SUCCESSOR.search(found["Status"]):
        return [f"{path}: a superseded ADR names its successor (its 4-digit number)"]
    return []


def adr_problems(legacy: dict[str, Any], cwd: Path, shell: Shell) -> list[str]:
    paths, why = listed_adrs(legacy, cwd, shell)
    if why:
        return [why]
    approved = legacy.get("approved")
    problems: list[str] = []
    for rel in paths:
        file = cwd / rel
        if file.is_file():
            text: str | None = file.read_text()
        else:  # a worktree branched before the plan commit: the approved commit holds the ADR
            code, shown = _show(shell, cwd, approved, rel)
            text = shown if code == 0 else None
        if text is None:
            problems.append(f"{rel}: the plan lists this ADR but the file does not exist")
        else:
            problems += adr_file_problems(rel, text)
    return problems
