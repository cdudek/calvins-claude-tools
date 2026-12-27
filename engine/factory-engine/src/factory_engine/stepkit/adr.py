"""The ADR gate check (D12): every ADR the approved plan lists under `adrs` must exist in the
candidate as a decision record: YAML frontmatter (`status`, `date`, `deciders`) and the headings of
the blueprint's DEC-18 record, each with content.

One policy: ADRs live in `docs/adr/NNNN-<slug>.md` only. The planner writes them at planning; a
release-time draft is `proposed`, never `accepted`. `write_index` regenerates `docs/adr/README.md`
from the files. The check runs inside `gate-receipt`, which is mandatory and frozen at GO (A1-8),
so no flow override can drop it. The list is read from the approved plan commit, never from a flow
input, so an override cannot pass an empty one. The headings are the ones `skills/run/references/
architecture.md` gives the planner; keep the two in step.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from factory_engine.stepkit.kit import Shell

SECTIONS = (
    "Context", "Decision", "Class", "Who answers", "Rejected alternative", "Provenance",
    "Class history", "Commits us to", "Last validated", "Revisit when",
)  # fmt: skip
STATUSES = ("proposed", "accepted", "superseded", "retired", "rejected")
INDEX = "docs/adr/README.md"
_BLOCK = re.compile(r"^```json factory\s*\n(.*?)\n```", re.S | re.M)
_FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_HEADING = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.M)
_SUCCESSOR = re.compile(r"\d{4}")


def _show(shell: Shell, cwd: Path, approved: object, path: str) -> tuple[int, str]:
    return shell.run(["git", "-C", str(cwd), "show", f"{approved}:{path}"])


def listed_adrs(change: dict[str, Any], cwd: Path, shell: Shell) -> tuple[list[str], str | None]:
    """(the plan's `adrs`, why they could not be read). A run record with no plan path (a unit
    test of another step) lists none."""
    plan_path, approved = change.get("planPath"), change.get("approved")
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


def frontmatter_of(text: str) -> dict[str, Any]:
    m = _FRONT.match(text)
    try:
        data = yaml.safe_load(m.group(1)) if m else None
    except yaml.YAMLError:
        return {}
    if not isinstance(data, dict):
        return {}
    if "superseded_by" in data:  # an id as written: YAML 1.1 reads 0031 as octal 25
        data["superseded_by"] = yaml.load(m.group(1), Loader=yaml.BaseLoader)["superseded_by"]
    return data


def adr_file_problems(path: str, text: str) -> list[str]:
    front = frontmatter_of(text)
    if not front:
        return [f"{path}: frontmatter with status, date and deciders is missing or not YAML"]
    if str(front.get("status")) not in STATUSES:
        return [f"{path}: status must be one of {', '.join(STATUSES)}, not `{front.get('status')}`"]
    if not isinstance(front.get("date"), date):
        return [f"{path}: date must be a YYYY-MM-DD date"]
    if not front.get("deciders"):
        return [f"{path}: deciders is empty: name who answers for the decision"]
    if front["status"] == "superseded" and not _SUCCESSOR.fullmatch(
        str(front.get("superseded_by"))
    ):
        return [f"{path}: a superseded ADR names its successor (`superseded_by: NNNN`)"]
    found = sections_of(_FRONT.sub("", text, count=1))
    empty = [s for s in SECTIONS if not found.get(s, "").strip()]
    return [f"{path}: missing or empty section(s) {', '.join(empty)}"] if empty else []


def write_index(cwd: Path) -> bool:
    """Regenerate `docs/adr/README.md`; True when it changed (no ADRs: no index)."""
    files = sorted((cwd / "docs" / "adr").glob("[0-9][0-9][0-9][0-9]-*.md"))
    if not files:
        return False
    rows = ["| ADR | Title | Status | Date |", "|---|---|---|---|"]
    for f in files:
        text = f.read_text()
        front = frontmatter_of(text)
        title = next((ln[2:].strip() for ln in text.splitlines() if ln.startswith("# ")), f.stem)
        rows.append(f"| [{f.name[:4]}]({f.name}) | {title} | {front.get('status', '?')} "
                    f"| {front.get('date', '?')} |")  # fmt: skip
    body = "# Architecture decisions\n\nGenerated from the files in this folder; do not edit.\n\n"
    out = cwd / INDEX
    new = body + "\n".join(rows) + "\n"
    if out.is_file() and out.read_text() == new:
        return False
    out.write_text(new)
    return True


def adr_problems(change: dict[str, Any], cwd: Path, shell: Shell) -> list[str]:
    """Every listed ADR must exist; one the change adds or edits must also be a valid record. An
    older record the change does not touch is grandfathered: it was written before this policy."""
    paths, why = listed_adrs(change, cwd, shell)
    if why:
        return [why]
    approved = change.get("approved")
    code, seen = shell.run(["git", "-C", str(cwd), "diff", "--name-only", "--no-renames",
                            f"{approved}...HEAD"])  # fmt: skip
    touched = set(seen.split()) if code == 0 else None  # no diff: every listed ADR is checked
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
        elif touched is None or rel in touched:
            problems += adr_file_problems(rel, text)
    return problems
