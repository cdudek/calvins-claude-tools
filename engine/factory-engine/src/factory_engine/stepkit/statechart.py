"""The state chart of a change (factory 2.4.0): the hidden tests' `transition {from, action, to}`
as a Mermaid `stateDiagram-v2` for the PR, and two sampling hints: states with no tested way out
and states unreachable from the default state. Hints only: they never block.

Each stored test carries `# transition: <from> | <action> | <to>` (`light.render_test`); the
writer's non-default and terminal states sit in `tests/states.json` beside them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

TRANSITION = re.compile(
    r"^# transition:[ \t]*(.+?)[ \t]*\|[ \t]*(.+?)[ \t]*\|[ \t]*(.+?)[ \t]*$", re.M
)
STATES_FILE = "states.json"


def header(t: dict[str, Any]) -> str:
    """The header line a test file carries for its transition ("" without one)."""
    tr = t.get("transition")
    if not isinstance(tr, dict) or not all(tr.get(k) for k in ("from", "action", "to")):
        return ""
    clean = [" ".join(str(tr[k]).replace("|", "/").split()) for k in ("from", "action", "to")]
    return "# transition: " + " | ".join(clean) + "\n"


def states_doc(out: dict[str, Any]) -> dict[str, list[str]]:
    """From the writer's answer: the non-default states and the ones nothing leaves (observed
    only, or the issue says the main action cannot be taken)."""
    nondefault: list[str] = []
    terminal: list[str] = []
    for s in out.get("states") or []:
        name = str(s if isinstance(s, str) else s.get("name") or "").strip()
        if not name:
            continue
        nondefault.append(name)
        if isinstance(s, dict) and (
            s.get("observedOnly") or s.get("terminal") or s.get("mainActionUnavailable")
        ):
            terminal.append(name)
    return {"nonDefault": nondefault, "terminal": terminal}


def write_states(tests_dir: Path, out: dict[str, Any]) -> None:
    (tests_dir / STATES_FILE).write_text(json.dumps(states_doc(out)))


def read(files: list[Path]) -> tuple[list[tuple[str, str, str]], dict[str, list[str]]]:
    """The transitions of the stored tests, in order, and the states document beside them."""
    found: list[tuple[str, str, str]] = []
    for f in files:
        try:
            m = TRANSITION.search(f.read_text())
        except OSError:
            continue
        if m:
            found.append((m[1], m[2], m[3]))
    doc: dict[str, list[str]] = {"nonDefault": [], "terminal": []}
    if files:
        try:
            raw = json.loads((files[0].parent / STATES_FILE).read_text())
            doc = {k: [str(x) for x in raw.get(k) or []] for k in doc}
        except (OSError, ValueError, AttributeError):
            pass
    return found, doc


def _key(name: str) -> str:
    return " ".join(name.lower().split())


def default_of(edges: list[tuple[str, str, str]], nondefault: list[str]) -> str | None:
    """The default state: the first `from` the writer did not list as non-default."""
    skip = {_key(n) for n in nondefault}
    return next((a for a, _, _ in edges if _key(a) not in skip), None)


def analyze(
    edges: list[tuple[str, str, str]], nondefault: list[str], terminal: list[str]
) -> dict[str, Any]:
    """`default`, the states with `noExit` (no tested transition leaves them, a terminal state
    excepted) and the `unreachable` ones (no path of tested transitions from the default)."""
    names: dict[str, str] = {}
    for a, _, b in edges:
        names.setdefault(_key(a), a)
        names.setdefault(_key(b), b)
    default = default_of(edges, nondefault)
    out_of = {_key(a) for a, _, _ in edges}
    seen = {_key(default)} if default else set()
    todo = list(seen)
    while todo:
        here = todo.pop()
        for a, _, b in edges:
            if _key(a) == here and _key(b) not in seen:
                seen.add(_key(b))
                todo.append(_key(b))
    gone = {_key(t) for t in terminal}
    return {
        "default": default,
        "noExit": [
            n
            for k, n in names.items()
            if k not in out_of and k not in gone and k != _key(default or "")
        ],  # fmt: skip
        "unreachable": [n for k, n in names.items() if default and k not in seen],
    }


def mermaid(edges: list[tuple[str, str, str]], default: str | None) -> list[str]:
    """A `stateDiagram-v2` block (fenced), one arrow per tested transition."""
    ids: dict[str, str] = {}

    def node(name: str) -> str:
        return ids.setdefault(_key(name), f"s{len(ids) + 1}")

    body = [
        f'    state "{n}" as {node(n)}'
        for n in dict.fromkeys(x for a, _, b in edges for x in (a, b))
    ]
    if default:
        body.append(f"    [*] --> {node(default)}")
    for a, act, b in edges:
        body.append(f"    {node(a)} --> {node(b)}: {re.sub(r'[:\"]', ' ', act)}")
    return ["```mermaid", "stateDiagram-v2", *body, "```"]


def section(files: list[Path]) -> tuple[list[str], list[str]]:
    """(the PR's chart lines, the "Flagged for sampling" lines); both empty without a transition."""
    edges, doc = read(files)
    if not edges:
        return [], []
    got = analyze(edges, doc["nonDefault"], doc["terminal"])
    flags = [f"state chart: {n} has no tested way out" for n in got["noExit"]]
    flags += [f"state chart: {n} is unreachable from the default state" for n in got["unreachable"]]
    return mermaid(edges, got["default"]), flags
