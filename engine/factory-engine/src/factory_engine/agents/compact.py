"""Long plan lists in a prompt. A plan may declare thousands of moved tests: the plan, the run
record and every gate keep the whole list, an agent gets a count, a few examples and a file.

Only the text of a prompt is shortened. The inputs a step, a profile or a gate reads stay whole.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# Characters of inputs one prompt carries in full (about 25,000 tokens). Above it the longest plan
# lists move to files, longest first, until the rest fits.
PROMPT_INPUT_LIMIT = 100_000
FOLDER = "plan-lists"  # in the run's folder: never a walled one, every role may read it
ROOTS = ("milestone", "milestones", "task", "tasks")  # the inputs that hold the approved plan
# The plan's file and test declarations, nothing else: findings, requirements and hidden tests are
# work an agent must see, and a hidden test must never reach a file a builder can read.
LISTS = ("testChanges", "allowTestEdits", "files", "mayTouch")
EXAMPLES = 3
NOTE = (
    "This plan is too long for one prompt. Where a list shows as `count`, `examples` and `file`, "
    "the file holds the whole list, one JSON entry per line, and the gates enforce all of it. "
    "Search it for the paths you touch, or read it in parts. The `json factory` block of plan.md "
    "repeats these lists: read only the text above that block, never print the whole file."
)


def render(v: Any) -> str:
    """A value as every prompt shows it."""
    return json.dumps(v, indent=1, sort_keys=True, default=str)


def compact(inputs: dict[str, Any], folder: Path) -> tuple[dict[str, Any], dict[Path, str]]:
    """The inputs a prompt shows, and the files it points at (the caller writes them). Inputs
    within the limit come back as they are."""
    size = len(render(inputs))
    if size <= PROMPT_INPUT_LIMIT:
        return inputs, {}
    shown = copy.deepcopy(inputs)
    found: dict[tuple[str, str], list[dict[str, Any]]] = {}  # (name, list as text) -> its holders
    for root in ROOTS:
        _collect(shown.get(root), root, found)
    if isinstance(shown.get("owned"), list):  # a fix round's grant: the files of the plan's tasks
        found[("owned", render(shown["owned"]))] = [shown]
    files: dict[Path, str] = {}
    for (name, text), holders in sorted(found.items(), key=lambda x: -len(x[0][1])):
        if size <= PROMPT_INPUT_LIMIT:
            break
        key = name.rsplit("-", 1)[-1]
        entries = holders[0][key]
        digest = hashlib.sha256(text.encode()).hexdigest()[:8]
        path = folder / f"{re.sub(r'[^A-Za-z0-9-]', '_', name)}-{digest}.jsonl"
        short = {
            "count": len(entries),
            # one entry can be as long as the list (a deleted file names every test it held)
            "examples": [e for e in entries if len(render(e)) <= 1000][:EXAMPLES],
            "file": str(path),
        }
        saved = len(text) - len(render(short))
        if saved <= 0:
            continue
        for holder in holders:
            holder[key] = short
        size -= saved * len(holders)
        files[path] = "".join(json.dumps(e, sort_keys=True, default=str) + "\n" for e in entries)
    return ({**shown, "longLists": NOTE} if files else inputs), files


def _collect(
    v: Any, owner: str, found: dict[tuple[str, str], list[dict[str, Any]]]
) -> None:  # the same list twice (a task, and that task in its milestone) is one file
    if isinstance(v, list):
        for x in v:
            _collect(x, owner, found)
    elif isinstance(v, dict):
        owner = str(v.get("id") or owner)
        for key in LISTS:
            if isinstance(v.get(key), list):
                found.setdefault((f"{owner}-{key}", render(v[key])), []).append(v)
        _collect(v.get("tasks"), owner, found)


def write(files: Mapping[Path, str]) -> None:
    for path, text in files.items():  # named by content: a file that exists is the same file
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
