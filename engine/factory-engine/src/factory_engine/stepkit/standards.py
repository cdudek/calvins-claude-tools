"""The standards manifest: the repo's own documented rules, found by code, never by a prompt.

It is a sorted list of repo-relative paths: the agent files (AGENTS.md, CLAUDE.md) at the root and
in every changed folder, the `.md` files they link (one hop, existing files only), and the ADRs.
It is the standards reviewer's and the planner's input. `agent_files` is the per-task view: the
builder brief lists, for each file a task owns, the agent files from its folder up to the root.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any

from factory_engine.profiles import AGENT_FILES
from factory_engine.risk import tracked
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


def agent_files(root: Path, files: list[str]) -> list[str]:
    """For the files (paths, folders or globs) a task owns: every AGENTS.md / CLAUDE.md from the
    file's folder up to the repo root, nearest first, each once. A glob stands for the files it
    matches, so `packages/**` finds `packages/api/AGENTS.md`; one that matches nothing yet stands
    for the folder before it. Code finds them, never a prompt."""
    found: dict[str, None] = {}
    tree: list[str] | None = None
    folders: list[list[str]] = []
    for f in files:
        parts = [p for p in PurePosixPath(f).parts if p != "."]
        if any(c in f for c in "*?["):
            tree = tracked(root) if tree is None else tree
            hits = [PurePosixPath(p).parts[:-1] for p in tree if fnmatchcase(p, f)]
            if hits:
                folders += [list(h) for h in dict.fromkeys(hits)]
                continue
            i = next(i for i, p in enumerate(parts) if any(c in p for c in "*?["))
            parts = parts[:i]  # no match yet: the folder before the glob
        elif not f.endswith("/") and not (root / f).is_dir():
            parts = parts[:-1]  # a file: its folder
        folders.append(parts)
    for parts in folders:
        for n in range(len(parts), -1, -1):
            d = "/".join(parts[:n])
            for a in AGENT_FILES:
                rel = f"{d}/{a}".lstrip("/")
                if (root / rel).is_file():
                    found.setdefault(rel)
    return list(found)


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
    approved = str((ins.get("change") or {}).get("approved") or "")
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


def added_lines(kit: Kit, approved: str) -> dict[str, set[int]]:
    """The lines the change adds, by path: `git diff -U0` from the approved commit to HEAD."""
    code, out = kit.shell.run(["git", "diff", "-U0", "--no-renames", f"{approved}...HEAD"], kit.cwd)
    added: dict[str, set[int]] = {}
    path = ""
    for ln in out.splitlines() if code == 0 else []:
        if ln.startswith("+++ "):
            path = ln[6:] if ln.startswith("+++ b/") else ""
        elif path and (m := re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", ln)):
            start, n = int(m[1]), int(m[2] if m[2] is not None else 1)
            added.setdefault(path, set()).update(range(start, start + n))
    return added


def cites_rule(f: dict[str, Any], root: Path, added: dict[str, set[int]]) -> bool:
    """Does the finding's `rule` ({id, file, line}) name an id that stands in a rule document of
    the finding's own file (the agent files up to the root, the docs they link, the ADRs), and
    does its `file:line` sit among the change's added lines? Code decides, never the reviewer."""
    rule = f.get("rule")
    if not isinstance(rule, dict) or f.get("line") not in added.get(str(f.get("file")), ()):
        return False
    rid, rfile, rline = (
        str(rule.get("id") or "").strip(),
        str(rule.get("file") or ""),
        rule.get("line"),
    )
    if not rid or rfile not in manifest(root, [str(f["file"])]):
        return False
    lines = (root / rfile).read_text(errors="replace").splitlines()
    if not isinstance(rline, int) or not 0 < rline <= len(lines):
        return False  # a line that does not exist cites nothing
    # the whole id or wording on the cited line, never the start of a longer id (RULE-1, RULE-10)
    stated = r"(?<![\w-])" + r"\s+".join(map(re.escape, rid.split())) + r"(?![\w-])"
    return re.search(stated, lines[rline - 1], re.I) is not None
