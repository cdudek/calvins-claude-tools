"""Work-type templates (2.3.0): which path an issue takes, and whether it needs a design first.

Four types, all decided by code from the issue's words (the planner skill may override with
`--type`). A template is a row of `TEMPLATES`, nothing more: the light/heavy split, the stub
plan's `kind`, the auto-merge veto and the design step already exist; this only picks among them.

* bug: light path, a repro test first (the stub plan says `kind: bug`).
* feature: light path, the PR with its proof is the approval.
* project: heavy path (grill, design, plan, one approval, goal loop).
* migration: heavy path, expand/contract, backfill, rollback; the PR is never auto-merged.

A change that touches a schema, the architecture or a new screen gets a design step whatever its
type: the factory decides it, records each decision (chose / over / because) in the change folder
and the PR, and the PR with proof stays the approval. It never raises a change to the heavy path.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

TYPES = ("bug", "feature", "project", "migration")
# type -> (path, never auto-merged)
TEMPLATES: dict[str, tuple[str, bool]] = {
    "bug": ("light", False),
    "feature": ("light", False),
    "project": ("heavy", False),
    "migration": ("heavy", True),
}
# changing or moving data that already exists: the verb migrate, a backfill, expand/contract, or a
# rename/drop/move of a column, table or its rows. "A migration file for a new table" is a noun
# and no migration.
_MIGRATION = re.compile(
    r"\b(migrat(?:e|es|ed|ing)|backfill\w*|expand[/ -]+contract|data migration|"
    r"(?:rename|drop|remove|delete|move|convert|split|merge)\w*\b[^.\n]{0,30}?"
    r"\b(?:columns?|tables?|fields?|data|rows|records))\b",
    re.I,
)
_STRONG_PROJECT = re.compile(r"\b(milestones?|epic|roadmap|multi-?phase)\b", re.I)
_PROJECT_TITLE = re.compile(
    r"^\s*project\b", re.I
)  # "Project: x" names a project; "the project name" does not
# the title only: "show an error state" in a feature's body must not make it a bug
_BUG = re.compile(
    r"\b(bugs?|fix\w*|regress\w*|crash\w*|broken|breaks?|wrong|incorrect|not working|"
    r"fails?|failing|sometimes|stuck)\b",
    re.I,
)
# design parts: what an issue's words say it touches
_SCHEMA = re.compile(
    r"\b(schema|database|db|tables?|columns?|foreign keys?|data model|erd|entity|entities)\b|"
    r"\bmigrat\w*",
    re.I,
)
_ARCH = re.compile(
    r"\b(architecture|new service|microservices?|message queue|queue|event bus|"
    r"module boundar\w+|new module|background jobs?)\b",
    re.I,
)
# a NEW surface (a screen, page, dialog ...): edits to an existing page are the builder's own work
_UI = re.compile(
    r"\b(add|adds|new|create|creates|build|builds|introduce|introduces)\b[^.\n]{0,40}?"
    r"\b(screens?|pages?|dashboards?|dialogs?|modals?|sidebar|wizard|views?)\b",
    re.I,
)
# an issue that already carries a design for its screens: a link, an image, a named artefact
_HAS_DESIGN = re.compile(
    r"figma\.com|!\[[^\]]*\]\([^)]+\)|\b(mock-?ups?|wireframes?|storyboards?|design:)", re.I
)
DESIGN_PARTS = ("data", "architecture", "ux")


@dataclass(frozen=True)
class WorkType:
    type: str
    path: str  # light | heavy
    why: str
    design: tuple[str, ...] = field(default_factory=tuple)  # DESIGN_PARTS the change needs
    no_auto_merge: bool = False


def _outside_fences(text: str) -> str:
    return re.sub(r"^(```|~~~).*?^\1", "", text, flags=re.S | re.M)


def title(issue: str) -> str:
    for line in issue.splitlines():
        if line.startswith("# "):
            return line[2:]
    return next((ln for ln in issue.splitlines() if ln.strip()), "")


_NEGATED = re.compile(
    r"\b(?:no|without|lacks?|lacking|missing|not\s+(?:have|got)|(?:does|do|did)n'?t\s+have)\b"
    r"[^.\n]{0,30}?(?:mock-?ups?|wireframes?|storyboards?|designs?)\b",
    re.I,
)


def design_needs(issue: str) -> tuple[str, ...]:
    """The design parts an issue's words call for: data (a schema), architecture, ux (a UI with no
    design of its own). Stack-neutral: words only."""
    text = _outside_fences(issue)
    out = []
    if _SCHEMA.search(text):
        out.append("data")
    if _ARCH.search(text):
        out.append("architecture")
    if _UI.search(text) and not _HAS_DESIGN.search(_NEGATED.sub(" ", text)):
        out.append("ux")
    return tuple(out)


def classify(issue: str, override: str | None = None) -> WorkType:
    text = _outside_fences(issue)
    if override:
        if override not in TYPES:
            raise ValueError(f"--type must be one of {', '.join(TYPES)}, not {override!r}")
        kind, why = override, "chosen by the planner"
    elif _MIGRATION.search(text):
        kind, why = "migration", "the issue names a migration"
    elif _STRONG_PROJECT.search(text):
        kind, why = "project", "the issue names a milestone, epic or roadmap"
    elif _BUG.search(title(issue)):
        kind, why = "bug", "the title reads as a defect"
    elif _PROJECT_TITLE.search(title(issue)):
        kind, why = "project", "the title names a project"
    else:
        kind, why = "feature", "nothing names a defect, a migration or a project"
    path, veto = TEMPLATES[kind]
    parts = design_needs(issue)
    if kind == "migration" and "data" not in parts:  # a migration is data work whatever its words
        parts = ("data", *parts)
    if parts:  # decided and recorded by the factory; the path stays the template's
        why = f"{why}; design needed: {', '.join(parts)}"
    return WorkType(kind, path, why, parts, veto)


# ---- the design tool (`design: {tool: ...}` in .factory/factory.yaml) ----


def impeccable_installed(home: Path, repo: Path) -> bool:
    """A skill folder named impeccable (user or repo), or a plugin the CLI lists as installed."""
    for p in (
        home / ".claude" / "skills" / "impeccable",
        repo / ".claude" / "skills" / "impeccable",
    ):
        if p.is_dir():
            return True
    try:
        done = subprocess.run(
            ["claude", "plugin", "list"], capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and "impeccable" in done.stdout.lower()


def resolve_tool(
    wanted: str,
    heavy: bool,
    interactive: bool,
    impeccable: Callable[[], bool],
) -> tuple[str, str]:
    """(tool, note): the configured tool when it can run here, else builtin and why. Data
    modelling is always builtin, whatever this says. The engine never calls Claude Design: it runs
    headless, so `claude-design` only survives on an interactive heavy plan, where the run skill
    drives it at the design station."""
    if wanted == "impeccable" and not impeccable():
        return "builtin", "design tool impeccable is not installed: using builtin"
    if wanted == "claude-design" and not (heavy and interactive):
        return (
            "builtin",
            "design tool claude-design needs the interactive heavy path: using builtin",
        )
    return wanted, ""


def tool_for(
    wanted: str, wt: WorkType, env: Mapping[str, str], home: Path, repo: Path
) -> tuple[str, str]:
    return resolve_tool(
        wanted,
        wt.path == "heavy",
        env.get("FACTORY_EVAL_AUTO_APPROVE") != "1",
        lambda: impeccable_installed(home, repo),
    )
