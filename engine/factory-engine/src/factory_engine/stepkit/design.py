"""The `design` step (2.3.0): the technical design of a change, checked by structure only.

An agent returns the data model, the UX states and screen spec, and the architecture as text;
nobody reviews them (owner decision). Code checks that the parts the issue calls for are there and
shaped so the later steps can read them: the ERD is Mermaid, a migration plan names its
rollback, the UX state table lists states (its rows feed the plan's scenarios and the
builder's proof). The `plan` step writes the files into the change folder, in the one plan commit.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from factory_engine.profiles import architecture_file
from factory_engine.stepkit.adr import write_index
from factory_engine.stepkit.kit import Kit, inputs

FILES = {"data": "data-model.md", "ux": "ux.md"}  # architecture is the repo's own ARCHITECTURE.md
ADR_PATH = re.compile(r"docs/adr/\d{4}-[a-z0-9-]+\.md")  # the only place a design may add an ADR
_MERMAID = re.compile(r"```mermaid\s*\n\s*erDiagram\b", re.I)
_MIGRATION_WORDS = ("expand", "backfill", "contract", "rollback")
TRANSIENT = re.compile(
    r"(?:loading|submitting|saving|sending|busy|spinner)(?: (?:state|indicator|spinner))?"
)  # the whole label, nothing else: "load error" is an error state, "pending" a business one
_PATH = re.compile(r"`[^`]*`")
_QUOTED = re.compile(r'"([^"]+)"|\u201c([^\u201d]+)\u201d|`([^`]+)`')


def quoted(cell: str) -> list[str]:
    """The strings a `Copy` cell puts in quotes ("..." or backticks): the exact copy the state
    shows. Prose with no quotes names nothing a check could look for."""
    return [" ".join((a or b or c).split()) for a, b, c in _QUOTED.findall(cell)]


def transient(name: str) -> bool:
    """A state that is over before a test can hold it (loading, submitting): never testable. Only
    a label that is nothing but such a word counts (a qualifier such as "(failed)" makes it
    another state); an error, empty or business state never."""
    label = " ".join(re.findall(r"[a-z()]+", _PATH.sub(" ", name).lower()))
    return bool(TRANSIENT.fullmatch(label))


def section(text: str, name: str) -> str:
    """The body of the `## <name>` section ('' when it is missing)."""
    m = re.search(rf"^##\s+{re.escape(name)}\b.*?$(.*?)(?=^##\s|\Z)", text, re.S | re.M | re.I)
    return m.group(1).strip() if m else ""


def ux_states(text: str) -> list[dict[str, Any]]:
    """The rows of the `## States` table: [{screen, state, covers, testable, copy}]."""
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
            shown = row.get("shown when", "").lower()
            none = (row.get("copy", "").lower().startswith("none") or shown.startswith("not shown")
                    or transient(row["state"]))  # fmt: skip
            out.append({"screen": row.get("screen", ""), "state": row["state"], "covers": ids,
                        "testable": not none,
                        "copy": [] if none else quoted(row.get("copy", ""))})  # fmt: skip
    return out


def states_by_req(text: str) -> dict[str, list[str]]:
    """requirement id -> the state names whose `Covers` cell names it."""
    out: dict[str, list[str]] = {}
    for s in ux_states(text):
        for r in s["covers"]:
            out.setdefault(r, []).append(s["state"])
    return out


def add_states(notes: Any, text: str) -> None:
    """Join the design's UX states to each `ui-flow` requirement's proof states: the table's
    `Covers` cell names a requirement id, or an acceptance id the requirement's `ac:` lists."""
    named: dict[str, list[str]] = {}
    for s in ux_states(text):
        for i in s["covers"] if s["testable"] else []:  # a state with nothing to show has no proof
            named.setdefault(i, []).append(str(s["state"]))
    for req in notes.requirements:
        if notes.kind(req) != "ui-flow":
            continue
        have = notes.states.setdefault(req, [])
        for i in (req, *notes.acs.get(req, [])):
            have += [n for n in named.get(i, []) if n not in have]
    notes.states = {r: v for r, v in notes.states.items() if v}


def decision_errs(text: str, name: str) -> list[str]:
    """The design records its own decision: a `## Decision` that says what it chose, over what and
    because of what (the PR shows it)."""
    body = section(text, "Decision").lower()
    gone = [w for w in ("chose", "over", "because") if w not in body]
    if not body:
        return [f"{name}: add a `## Decision` section: chose X over Y because Z"]
    return [f"{name}: the Decision must say {', '.join(gone)}"] * bool(gone)


def decisions(cwd: Path, slug: str) -> list[str]:
    """The Decision sections of the change folder's design documents, one line each, for the PR."""
    out = []
    for key, label in (("data", "data model"), ("ux", "screens")):
        f = cwd / "changes" / slug / FILES[key]
        if f.is_file() and (text := " ".join(section(f.read_text(), "Decision").split())):
            out.append(f"- **Design decision ({label}):** {text}")
    return out


def write_design(cwd: Path, slug: str, out: dict[str, Any]) -> list[str]:
    """Write the design's documents: the change folder's data-model.md and ux.md, the whole
    ARCHITECTURE.md where the repo keeps it, the ADRs and their index. Returns the paths outside
    the change folder to `git add` (nothing else in the repo is touched)."""
    docs = dict(out.get("documents") or {})
    folder = cwd / "changes" / slug
    folder.mkdir(parents=True, exist_ok=True)
    for key, name in FILES.items():
        if text := str(docs.get(key) or "").strip():
            (folder / name).write_text(text + "\n")
    touched: list[str] = []
    if arch := str(docs.get("architecture") or "").strip():
        where = architecture_file(
            lambda *a: (
                subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True).stdout
            ),
            "HEAD",
        )
        (cwd / (where or "ARCHITECTURE.md")).write_text(arch + "\n")
        touched.append(where or "ARCHITECTURE.md")
    adrs = [a for a in out.get("adrs") or [] if isinstance(a, dict)]
    for a in adrs:
        if not ADR_PATH.fullmatch(str(a.get("path"))):
            raise ValueError(f"adrs: {a.get('path')!r} is not docs/adr/NNNN-<slug>.md")
    for a in adrs:
        (cwd / str(a["path"])).parent.mkdir(parents=True, exist_ok=True)
        (cwd / str(a["path"])).write_text(str(a["text"]).rstrip() + "\n")
    if adrs:
        write_index(cwd)
        touched.append("docs/adr")
    return touched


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


def errors(
    docs: dict[str, Any], parts: list[str], work_type: str, adrs: list[Any] | None = None
) -> list[str]:
    errs = [f"documents.{p} is empty: write the whole file" for p in parts
            if not str(docs.get(p) or "").strip()]  # fmt: skip
    errs += [
        f"adrs: {a.get('path')!r} is not docs/adr/NNNN-<slug>.md"
        for a in adrs or []
        if not (isinstance(a, dict) and ADR_PATH.fullmatch(str(a.get("path"))))
    ]
    if "architecture" in parts and not adrs:  # the ADR is where the decision is recorded
        errs.append("architecture: write the decision as an ADR (chose X over Y because Z)")
    if "data" in parts and docs.get("data"):
        errs += data_errs(str(docs["data"]), work_type)
        errs += decision_errs(str(docs["data"]), "data")
    if "ux" in parts and docs.get("ux"):
        errs += ux_errs(str(docs["ux"]))
        errs += decision_errs(str(docs["ux"]), "ux")
    return errs


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    out = doc.get("output") or {}
    errs = errors(
        dict(out.get("documents") or {}),
        list(ins.get("parts") or []),
        str(ins.get("workType") or ""),
        list(out.get("adrs") or []),
    )
    if errs:
        return {"outcome": "refused", "retry": True, "log": "\n".join(errs)}
    return {
        "outcome": "designed",
        "output": out,
        "log": f"design: {', '.join(ins.get('parts') or [])}",
    }
