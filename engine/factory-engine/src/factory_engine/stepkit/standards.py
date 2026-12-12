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

# Three ways a doc points at another: an inline link, a backticked path, an `@path` import. A
# line that is only a path (a bare pointer file) counts too.
REFS = (
    re.compile(r"\]\(([^)\s]+)\)"),
    re.compile(r"`([^`\s]+\.md(?:#[^`\s]*)?)`"),
    re.compile(r"(?<![\w/@])@([\w./-]+\.md)"),
    re.compile(r"^\s*([\w./-]+\.md)\s*$", re.M),
)
MAX_DEPTH = 3
MAX_FILES = 80


def _norm(rel: PurePosixPath) -> str | None:
    parts: list[str] = []
    for p in rel.parts:  # normalise `..` without touching the disk
        if p == "..":
            if not parts:
                return None
            parts.pop()
        elif p != ".":
            parts.append(p)
    return "/".join(parts) or None


def _linked(root: Path, doc: str) -> list[str]:
    """Existing repo `.md` files `doc` points at, resolved from its folder, then the repo root."""
    here = PurePosixPath(doc).parent
    found: dict[str, None] = {}
    text = (root / doc).read_text(errors="replace")
    for rx in REFS:
        for raw in rx.findall(text):
            target = raw.split("#", 1)[0].lstrip("/") if raw.startswith("/") else raw.split("#")[0]
            if not target.lower().endswith(".md") or "://" in target:
                continue
            for base in (here, PurePosixPath(".")):
                hit = _norm(base / target)
                if hit and hit != doc and (root / hit).is_file():
                    found[hit] = None
                    break
    return sorted(found)


def manifest(root: Path, changed: list[str], notes: list[str] | None = None) -> list[str]:
    folders = {""} | {"/".join(PurePosixPath(f).parts[:i]) for f in changed
                      for i in range(1, len(PurePosixPath(f).parts))}  # fmt: skip
    agents = sorted(
        f"{d}/{a}".lstrip("/") for d in folders for a in AGENT_FILES if (root / d / a).is_file()
    )
    seen = dict.fromkeys(agents)
    frontier, dropped = agents, 0
    for _ in range(MAX_DEPTH):  # breadth first: the nearest documents survive a cap
        nxt: list[str] = []
        for doc in frontier:
            for x in _linked(root, doc):
                if x in seen:
                    continue
                if len(seen) >= MAX_FILES:
                    dropped += 1
                    continue
                seen[x] = None
                nxt.append(x)
        frontier = nxt
    if dropped and notes is not None:
        notes.append(f"standards manifest capped at {MAX_FILES} files: {dropped} dropped")
    adrs = [p.relative_to(root).as_posix() for p in (root / "docs/adr").glob("*.md")]
    return sorted({*seen, *adrs})


def for_run(ins: dict[str, Any], kit: Kit, notes: list[str] | None = None) -> list[str]:
    """The manifest of the release candidate: changed folders come from the diff against the
    approved commit (no base known: the root files only)."""
    approved = str((ins.get("legacy") or {}).get("approved") or "")
    changed: list[str] = []
    if approved:
        code, out = kit.shell.run(["git", "diff", "--name-only", f"{approved}...HEAD"], kit.cwd)
        changed = out.split() if code == 0 else []
    return manifest(kit.cwd, changed, notes)


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    notes: list[str] = []
    paths = for_run(inputs(doc), kit, notes)
    log = "\n".join([f"{len(paths)} standards files", *notes])
    return {"output": {"inputs": {"standards": paths}}, "log": log}


def read_line(report: str) -> str:
    """The reviewer's `Standards read:` line, markdown marks removed."""
    for ln in report.splitlines():
        flat = re.sub(r"[*`_]", "", ln).strip()
        if flat.lower().startswith("standards read"):
            return flat
    return ""


def uncovered(report: str, paths: list[str], read: Any = None) -> list[str]:
    """The manifest paths the review did not read. A typed `read` list is compared as a set
    (normalised, case-sensitive, exact); only without one is the report's `Standards read:` line
    searched for each path."""
    if isinstance(read, list):
        got = {str(p).strip().strip("`").removeprefix("./") for p in read}
        return [p for p in paths if p not in got]
    line = read_line(report)
    return [p for p in paths if p not in line]
