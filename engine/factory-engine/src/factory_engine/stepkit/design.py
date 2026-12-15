"""The `design` step (2.3.0): the technical design of a change, checked by structure only.

An agent returns the data model, the UX states and screen spec, and the architecture as text;
nobody reviews them (owner decision). Code checks that the parts the issue calls for are there and
shaped so the later steps can read them: the ERD is Mermaid, a migration plan names its
rollback, the UX state table lists states (its rows feed the plan's scenarios and the
builder's proof). The `plan` step writes the files into the change folder, in the one plan commit.
"""

from __future__ import annotations

import re
from typing import Any

from factory_engine.stepkit.kit import Kit, inputs

FILES = {"data": "data-model.md", "ux": "ux.md"}  # architecture is the repo's own ARCHITECTURE.md
_MERMAID = re.compile(r"```mermaid\s*\n\s*erDiagram\b", re.I)
_MIGRATION_WORDS = ("expand", "backfill", "contract", "rollback")


def section(text: str, name: str) -> str:
    """The body of the `## <name>` section ('' when it is missing)."""
    m = re.search(rf"^##\s+{re.escape(name)}\b.*?$(.*?)(?=^##\s|\Z)", text, re.S | re.M | re.I)
    return m.group(1).strip() if m else ""


def ux_states(text: str) -> list[dict[str, Any]]:
    """The rows of the `## States` table: [{screen, state, covers: [ids]}]."""
    rows = [ln for ln in section(text, "States").splitlines() if ln.strip().startswith("|")]
    if len(rows) < 3:
        return []

    def cells(ln: str) -> list[str]:
        return [c.strip() for c in ln.strip().strip("|").split("|")]

    head = [c.lower() for c in cells(rows[0])]
    if "state" not in head:
        return []
    out = []
    for ln in rows[2:]:  # the second row is the `---` rule
        row = dict(zip(head, cells(ln), strict=False))
        if row.get("state"):
            ids = re.findall(r"\b(?:req|ac)-\d+\b", row.get("covers", ""))
            out.append({"screen": row.get("screen", ""), "state": row["state"], "covers": ids})
    return out


def states_by_req(text: str) -> dict[str, list[str]]:
    """requirement id -> the state names whose `Covers` cell names it."""
    out: dict[str, list[str]] = {}
    for s in ux_states(text):
        for r in s["covers"]:
            out.setdefault(r, []).append(s["state"])
    return out


def data_errs(text: str, work_type: str) -> list[str]:
    errs = []
    if not _MERMAID.search(text):
        errs.append("data: write the ERD as a ```mermaid block that starts with `erDiagram`")
    plan = section(text, "Migration plan")
    if not plan:
        errs.append("data: add a `## Migration plan` section (steps in order, with their rollback)")
    elif "rollback" not in plan.lower():
        errs.append("data: the migration plan must say how each step is rolled back")
    if work_type == "migration" and (
        gone := [w for w in _MIGRATION_WORDS if w not in plan.lower()]
    ):
        errs.append(f"data: a migration's plan names {', '.join(gone)}")
    return errs


def ux_errs(text: str) -> list[str]:
    errs = []
    if not ux_states(text):
        errs.append("ux: add a `## States` table with a `State` column and one row per state")
    if not section(text, "Screen spec"):
        errs.append("ux: add a `## Screen spec` section with the layout and the exact copy")
    return errs


def errors(docs: dict[str, Any], parts: list[str], work_type: str) -> list[str]:
    errs = [f"documents.{p} is empty: write the whole file" for p in parts
            if not str(docs.get(p) or "").strip()]  # fmt: skip
    if "data" in parts and docs.get("data"):
        errs += data_errs(str(docs["data"]), work_type)
    if "ux" in parts and docs.get("ux"):
        errs += ux_errs(str(docs["ux"]))
    return errs


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    out = doc.get("output") or {}
    errs = errors(
        dict(out.get("documents") or {}),
        list(ins.get("parts") or []),
        str(ins.get("workType") or ""),
    )
    if errs:
        return {"outcome": "refused", "retry": True, "log": "\n".join(errs)}
    return {
        "outcome": "designed",
        "output": out,
        "log": f"design: {', '.join(ins.get('parts') or [])}",
    }
