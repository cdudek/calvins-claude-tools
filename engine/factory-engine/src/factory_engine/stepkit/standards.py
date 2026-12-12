"""The standards manifest: the repo's own documented rules, found by code, never by a prompt.

It is a sorted list of repo-relative paths: the agent files (AGENTS.md, CLAUDE.md) at the root and
in every changed folder, the `.md` files they link (one hop, existing files only), and the ADRs.
A builder is handed it, and the standards review must have read every path of it.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

from factory_engine.profiles import AGENT_FILES
from factory_engine.stepkit.kit import Kit, inputs

LINK = re.compile(r"\]\(([^)\s]+)\)")  # shortcut: inline links only, no `[x]: path` references


def _linked(root: Path, doc: str) -> list[str]:
    here = PurePosixPath(doc).parent
    found = []
    for raw in LINK.findall((root / doc).read_text(errors="replace")):
        target = raw.split("#", 1)[0]
        if not target.lower().endswith(".md") or "://" in target:
            continue
        rel = PurePosixPath(target[1:] if target.startswith("/") else str(here / target))
        parts: list[str] = []
        for p in rel.parts:  # normalise `..` without touching the disk
            if p == "..":
                if not parts:
                    break
                parts.pop()
            elif p != ".":
                parts.append(p)
        else:
            if parts and (root / "/".join(parts)).is_file():
                found.append("/".join(parts))
    return found


def manifest(root: Path, changed: list[str]) -> list[str]:
    folders = {""} | {"/".join(PurePosixPath(f).parts[:i]) for f in changed
                      for i in range(1, len(PurePosixPath(f).parts))}  # fmt: skip
    agents = [
        f"{d}/{a}".lstrip("/") for d in folders for a in AGENT_FILES if (root / d / a).is_file()
    ]
    adrs = [p.relative_to(root).as_posix() for p in (root / "docs/adr").glob("*.md")]
    linked = [x for a in agents for x in _linked(root, a)]
    return sorted({*agents, *linked, *adrs})


def for_run(ins: dict[str, Any], kit: Kit) -> list[str]:
    """The manifest of the release candidate: changed folders come from the diff against the
    approved commit (no base known: the root files only)."""
    approved = str((ins.get("legacy") or {}).get("approved") or "")
    changed: list[str] = []
    if approved:
        code, out = kit.shell.run(["git", "diff", "--name-only", f"{approved}...HEAD"], kit.cwd)
        changed = out.split() if code == 0 else []
    return manifest(kit.cwd, changed)


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    paths = for_run(inputs(doc), kit)
    return {"output": {"inputs": {"standards": paths}}, "log": f"{len(paths)} standards files"}


def read_line(report: str) -> str:
    """The reviewer's `Standards read:` line, markdown marks removed."""
    for ln in report.splitlines():
        flat = re.sub(r"[*`_]", "", ln).strip()
        if flat.lower().startswith("standards read"):
            return flat
    return ""


def uncovered(report: str, paths: list[str]) -> list[str]:
    line = read_line(report)
    return [p for p in paths if p not in line]
