"""The light path (owner 2026-12-13, concept section 2): no planner session.

* Intake (code, seconds): the tier of an issue from its words. Nothing but an issue is `normal`
  unless it names a high-tier kind (`risk.py`'s categories as words), then `high`.
* A light run commits a stub change folder (the issue as intent, one milestone with one task) so
  every step that reads the approved commit finds one. The builder's own first act is
  `changes/<slug>/change.md`: its requirement ids, the files it will touch and the check command.
  `apply` feeds those into the plan dict the later steps read; the stub is never the truth.
* A fresh hidden-test writer reads the issue alone (`holdout-write` step) and writes scenarios and
  runnable tests; code runs the tests on the release candidate (`hidden-tests` step).
"""

from __future__ import annotations

import ast
import json
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine.config import TIERS
from factory_engine.stepkit import statechart

# Kinds the owner names as high-tier beside the path categories of risk.py's rules.
KIND_WORDS = frozenset({
    "security", "payment", "payments", "billing", "migration", "migrations", "deletion",
    "infrastructure", "deployment", "terraform", "kubernetes",
})  # fmt: skip
MILESTONE, TASK = "M1", "T1"
_REQ = re.compile(r"^\s*[-*]\s*(req-\d+)\b(?:\s*\[([^\]\n]*)\])?:?\s*(.*)$", re.M)
_BOARD = re.compile(r"^\s*[-*]\s*`?([^`:\n]+?)`?\s*:\s*(\S.*)$", re.M)
# What a requirement is proved by (`stepkit/proof.py` judges each kind); `other` is the default.
KINDS = ("ui-flow", "design", "visual", "api", "cli", "bugfix", "data", "perf", "other")
_SECTION = re.compile(r"^##\s+(.+?)\s*$", re.M)
_TICKS = re.compile(r"`([^`\n]+)`")
_ITEM = re.compile(r"^ {0,3}(?:[-*+]|\d+[.)])\s+(\S.*)$")


def high_words(rules: Mapping[str, Any]) -> frozenset[str]:
    """The path categories of the risk rules, and their word globs, as words."""
    words = set(KIND_WORDS)
    for cat, node in rules["paths"].items():
        if node.get("tier") != "high":
            continue
        words.add(cat)
        words |= {g for g in node.get("globs") or [] if g.isalpha() and g.islower()}
    return frozenset(words)


def intake(issue: str, rules: Mapping[str, Any]) -> tuple[str, str]:
    """(tier, why) of an issue: `high` when it names a high-tier kind, else `normal`."""
    hit = sorted(set(re.findall(r"[a-z]+", issue.lower())) & high_words(rules))
    if hit:
        return "high", f"the issue names {', '.join(hit)}"
    return "normal", "nothing but an issue: no high-tier kind named"


def _outside_fences(issue: str) -> list[str]:
    """The issue's lines with every fenced code block replaced by one blank line."""
    out: list[str] = []
    fence = ""
    for line in issue.splitlines():
        mark = re.match(r" {0,3}(`{3,}|~{3,})", line)
        if fence:
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= len(fence):
                fence = ""
        elif mark:
            fence = mark[1]
            out.append("")
        else:
            out.append(line)
    return out


def acceptance(issue: str) -> list[dict[str, str]]:
    """The issue's acceptance ids, by code: `ac-1..n`, one per top-level list item (a bullet or a
    numbered line with up to three leading spaces, more indentation continues it), else one per
    paragraph without its headings. Fenced code is never an item. The writer and the builder are
    handed this same list."""
    lines = _outside_fences(issue)
    items: list[str] = []
    live = False
    for line in lines:
        if m := _ITEM.match(line):
            items.append(m.group(1).strip())
            live = True
        elif live and line[:1] in (" ", "\t") and line.strip():
            items[-1] += " " + line.strip()
        else:
            live = False
    if not items:
        for block in re.split(r"\n\s*\n", "\n".join(lines)):
            body = " ".join(x.strip() for x in block.splitlines() if x.strip() and x[0] != "#")
            items += [body] * bool(body)
    return [{"id": f"ac-{n}", "text": t} for n, t in enumerate(items, 1)]


def title_of(issue: str) -> str:
    for line in issue.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return next((ln.strip() for ln in issue.splitlines() if ln.strip()), "the issue")


# Lockfile -> install command, first match wins.
_LOCKFILES = (
    ("pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
    ("package-lock.json", "npm ci"),
    ("yarn.lock", "yarn install --frozen-lockfile"),
    ("bun.lockb", "bun install --frozen-lockfile"),
    ("bun.lock", "bun install --frozen-lockfile"),
    ("uv.lock", "uv sync"),
    ("poetry.lock", "poetry install"),
    ("Gemfile.lock", "bundle install"),
    ("go.sum", "go mod download"),
    ("Cargo.lock", "cargo fetch"),
)


def detect_setup(repo: Path) -> str | None:
    """The install command for the repo's lockfile, None when it has none."""
    return next((cmd for name, cmd in _LOCKFILES if (repo / name).is_file()), None)


def clarify(issue: str, work_type: str) -> str | None:
    """The seam for a future "clarify" check (owner has not decided it): it runs on the light path
    before the build and may return ONE question, which parks the plan. It asks nothing today."""
    return None


def stub_plan(
    slug: str, base: str, tier: str, issue: str, profile: Mapping[str, Any],
    kind: str = "feature",
) -> dict[str, Any]:  # fmt: skip
    """The block the stub plan.md carries: the tier intake recorded, the issue as filed, one
    milestone with one task; the builder's change.md replaces its requirement ids, files and
    check."""
    block: dict[str, Any] = {
        "change": slug, "base": base, "kind": kind, "workType": kind, "requirements": ["req-1"],
        "light": True, "tier": tier, "issue": issue,
        "milestones": [{
            "id": MILESTONE, "layer": "rest", "covers": ["req-1"],
            "tasks": [{"id": TASK, "covers": ["req-1"], "files": [], "needs": [],
                       "check": "none: the builder names it in change.md"}],
        }],
    }  # fmt: skip
    # the repo profile's setup/start/health; `checks:` stays in factory.yaml, read where used
    block.update({k: profile[k] for k in ("setup", "start", "health") if profile.get(k)})
    return block


def stub_documents(
    slug: str, issue: str, base: str, tier: str, profile: Mapping[str, Any], kind: str = "feature"
) -> dict[str, str]:
    """The files of the stub change folder, by name. Written by code from the issue alone."""
    title = title_of(issue)
    block = json.dumps(stub_plan(slug, base, tier, issue, profile, kind), indent=2)
    return {
        "intent.md": f"---\nstatus: draft\nauthor: factory\n---\n\n# Intent: {slug}\n\n"
        f"## Problem\n{title}\n\n## Outcome\n- outcome-1: {title}\n\n"
        "## Constraints\n- constraint-1: None.\n\n## Appetite\nLight path.\n\n"
        "## Out of scope\nWhat the issue does not ask for.\n\n"
        f"## Affected\nSee changes/{slug}/change.md.\n\n"
        "## Assumptions\n- None.\n\n## Open questions\nNone.\n\n"
        "## Success signal\nThe builder's check exits 0.\n",
        "delta.md": f"# {slug}: delta, revision 1\n",
        "plan.md": f"# Plan: {slug}\n\n## Outcome\n{title}\n\n```json factory\n{block}\n```\n",
    }


@dataclass
class ChangeNotes:
    """What the builder's change.md says: requirement ids with their text, the files it will
    touch, the check command."""

    requirements: dict[str, str] = field(default_factory=dict)
    files: list[str] = field(default_factory=list)
    check: str = ""
    kinds: dict[str, str] = field(default_factory=dict)  # req id -> kind; missing: `other`
    acs: dict[str, list[str]] = field(default_factory=dict)  # req id -> acceptance ids it names
    states: dict[str, list[str]] = field(default_factory=dict)  # req id -> UI states to show
    flags: dict[str, list[str]] = field(default_factory=dict)  # req id -> feature flags to flip
    flag_cmd: str | None = None  # the repo's flag command; None: not looked up, "": not set
    boards: dict[str, str] = field(
        default_factory=dict
    )  # board -> "screen, state" | "dropped: why"
    bad: list[str] = field(default_factory=list)  # kinds and board lines that do not parse

    def kind(self, req: str) -> str:
        return self.kinds.get(req, "other")

    def unknown(self, valid: set[str]) -> list[str]:
        """The `ac` tags that name no acceptance id of the issue."""
        return [
            f"{req}: `{ac}` is not an acceptance id of the issue ({', '.join(sorted(valid))})"
            for req, acs in self.acs.items()
            for ac in acs
            if ac not in valid
        ]

    def problems(self) -> list[str]:
        out = list(self.bad)
        if self.flags and self.flag_cmd == "":
            out.append(
                f"{', '.join(self.flags)} list flags but the repo names no flag command: set "
                '`proof: {flag: "<command with {name} and {value}>"}` in .factory/factory.yaml'
            )
        if not self.requirements:
            out.append("list the requirements as `- req-1: <text>` lines")
        if not self.files:
            out.append("list the files you will touch, one `path` in backticks per line")
        if not self.check:
            out.append("give the check command in backticks")
        return out


def sections(text: str) -> dict[str, str]:
    marks = list(_SECTION.finditer(text))
    return {
        m.group(1).strip().lower(): text[
            m.end() : marks[i + 1].start() if i + 1 < len(marks) else None
        ]
        for i, m in enumerate(marks)
    }


def parse(text: str) -> ChangeNotes:
    """Read change.md: `## Requirements`, `## Files` and `## Check`, by their headings."""
    found = sections(text)
    notes = ChangeNotes()
    for m in _REQ.finditer(found.get("requirements", "")):
        notes.requirements[m.group(1)] = m.group(3).strip()
        for part in (p.strip() for p in (m.group(2) or "").split(";") if p.strip()):
            if part.lower().startswith("ac:"):
                notes.acs[m.group(1)] = [x.strip() for x in part[3:].split(",") if x.strip()]
            elif part.lower().startswith("states:"):
                notes.states[m.group(1)] = [x.strip() for x in part[7:].split(",") if x.strip()]
            elif part.lower().startswith("flags:"):
                notes.flags[m.group(1)] = [x.strip() for x in part[6:].split(",") if x.strip()]
            elif part in KINDS:
                notes.kinds[m.group(1)] = part
            else:
                notes.bad.append(f"{m.group(1)}: `{part}` is not a kind ({', '.join(KINDS)})")
    notes.files = list(dict.fromkeys(_TICKS.findall(found.get("files", ""))))
    notes.check = next(iter(_TICKS.findall(found.get("check", ""))), "")
    for m in _BOARD.finditer(found.get("boards", "")):
        board, what = m.group(1).strip(), m.group(2).strip()
        screen, _, state = what.rpartition(",")
        if what.lower().startswith("dropped:") and what[8:].strip():
            notes.boards[board] = "dropped: " + what[8:].strip()
        elif screen.strip() and state.strip() and not what.lower().startswith("dropped"):
            notes.boards[board] = f"{screen.strip()}, {state.strip()}"
        else:
            notes.bad.append(f"board `{board}`: write `<screen>, <state>` or `dropped: <reason>`")
    return notes


def apply(plan: Mapping[str, Any], notes: ChangeNotes) -> dict[str, Any]:
    """The plan dict with the builder's requirement ids, owned files and check in the one
    milestone and task: what every later step reads."""
    ids = list(notes.requirements)
    ms = [
        {
            **m,
            "covers": ids,
            "tasks": [
                {**t, "covers": ids, "files": notes.files, "check": notes.check}
                for t in m.get("tasks") or []
            ],
        }
        for m in plan.get("milestones") or []
    ]
    return {**plan, "milestones": ms, "requirements": ids}


def higher(a: str | None, b: str | None) -> str:
    """The higher of two tiers; a missing or unknown one counts as the other."""
    known = [t for t in (a, b) if t in TIERS]
    return max(known, key=TIERS.index) if known else ""


def _truth(e: ast.expr) -> bool | None:
    """The truth value of a condition that is constant, else None (`X and False` is False)."""
    if isinstance(e, ast.Constant):
        return bool(e.value)
    if isinstance(e, ast.Tuple):  # `(*rows,)` is as long as rows: unknown unless one is plain
        return (
            True
            if any(not isinstance(x, ast.Starred) for x in e.elts)
            else (False if not e.elts else None)
        )
    if isinstance(e, ast.Compare) and all(
        isinstance(x, ast.Constant) for x in (e.left, *e.comparators)
    ):
        try:  # only literals and comparison operators: nothing to run
            return bool(eval(compile(ast.Expression(e), "<check>", "eval"), {"__builtins__": {}}))
        except Exception:
            return None
    if isinstance(e, ast.UnaryOp) and isinstance(e.op, ast.Not):
        return None if (v := _truth(e.operand)) is None else not v
    if isinstance(e, ast.BoolOp):
        vals = [_truth(x) for x in e.values]
        stop = isinstance(e.op, ast.Or)  # the value that decides: True for or, False for and
        if stop in vals:
            return stop
        return (not stop) if all(v is not None for v in vals) else None
    return None


def disabled_checks(code: str) -> list[tuple[int, str]]:
    """(line, what) of each condition that is constant false (`if`, `while`, a conditional
    expression) and each assertion that is constant true: a check that cannot fail, written by a
    model, is a disabled check. Code that does not parse has none here: running it reports it."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.If | ast.While | ast.IfExp) and _truth(n.test) is False:
            found.append((n.lineno, "constant-false condition"))
        elif isinstance(n, ast.Assert) and _truth(n.test) is True:
            found.append((n.lineno, "constant-true assertion"))
    return sorted(found)


def write_hidden(dest: Path, texts: list[str], tests: list[dict[str, Any]]) -> Path:
    """The hidden checks the writer returned, into the private store `dest` (never the repo): the
    scenario text, one file each, and the runnable tests in `dest/tests/test-N.py`, each opening
    with the requirement it checks in the writer's own words. The folder is replaced whole: its
    digest covers every file in it. The builder's requirement ids do not exist yet, so a check
    names none."""
    shutil.rmtree(dest, ignore_errors=True)
    (dest / "tests").mkdir(parents=True)
    for n, text in enumerate(texts, 1):
        (dest / f"scenario-{n}.md").write_text(f"milestone: {MILESTONE}\ncovers: \n\n{text}\n")
    for n, t in enumerate(tests, 1):
        (dest / "tests" / f"test-{n}.py").write_text(render_test(t))
    return dest


def render_test(t: dict[str, Any]) -> str:
    """One runnable test's file: its header lines, then the code."""
    said = " ".join(t["requirement"].split())
    covers = ", ".join(t.get("covers") or [])
    return (
        f"# requirement: {said}\n# surface: {t['surface']}\n# covers: {covers}\n"
        f"{statechart.header(t)}{t['code'].rstrip()}\n"
    )
