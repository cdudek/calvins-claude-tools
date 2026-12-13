"""architecture-script: is ARCHITECTURE.md still true, checked by code, never by an agent.

The release candidate may add two things a map of the system must mention: a new runtime
dependency in a common manifest (package.json, pyproject.toml, requirements*.txt, Gemfile, go.mod,
Cargo.toml, composer.json; never one under a fixture, test, example, vendored or generated folder)
and a new top-level source directory (one holding files of a recognised language, or one a
configured check's `when` names). The check fails when
ARCHITECTURE.md does not name one of them, and names each one it misses. It assumes no stack: a
repo with none of those manifests skips that part. The agent read-through of the whole document
runs in the `sweep` flow, off the critical path.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

from factory_engine.profiles import architecture_file
from factory_engine.stepkit import checks
from factory_engine.stepkit.kit import Kit, inputs, result
from factory_engine.stepkit.risk import pr_base
from factory_engine.stepkit.simple import status_eval

SOURCE_SUFFIXES = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte", ".rb", ".go", ".rs",
    ".java", ".kt", ".kts", ".scala", ".swift", ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs",
    ".ex", ".exs", ".dart", ".lua",
}  # fmt: skip
NOT_SOURCE_DIRS = {
    "docs", "doc", "changes", "specs", "spec", "test", "tests", "__tests__", "e2e", "fixtures",
    "__fixtures__", "testdata", "examples", "scripts", "dist", "build", "out", "target", "vendor",
    "third_party", "node_modules", "generated",
}  # fmt: skip
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@/-]*")


def _json_deps(text: str, keys: tuple[str, ...]) -> set[str]:
    data = json.loads(text)
    return {n for k in keys for n in (data.get(k) or {}) if n != "php" and not n.startswith("ext-")}


def _package_json(text: str) -> set[str]:
    return _json_deps(text, ("dependencies",))


def _composer_json(text: str) -> set[str]:
    return _json_deps(text, ("require",))


def _pyproject(text: str) -> set[str]:
    data = tomllib.loads(text)
    deps = {m.group(0) for d in data.get("project", {}).get("dependencies", [])
            if (m := _NAME.match(d.strip()))}  # fmt: skip
    poetry = data.get("tool", {}).get("poetry", {}).get("dependencies", {})
    return deps | {n for n in poetry if n.lower() != "python"}


def _requirements(text: str) -> set[str]:
    rows = (ln.split("#", 1)[0].strip() for ln in text.splitlines())
    return {m.group(0) for ln in rows if ln and not ln.startswith("-") and (m := _NAME.match(ln))}


def _gemfile(text: str) -> set[str]:
    names, skip_block = set(), 0
    for raw in text.splitlines():
        ln = raw.strip()
        if re.match(r"group\b.*\b(development|test)\b", ln) and ln.endswith(" do"):
            skip_block = 1
        elif skip_block and re.match(r"(end)\b", ln):
            skip_block = 0
        elif not skip_block and (m := re.match(r"""gem\s+["']([^"']+)["']""", ln)):
            if not re.search(r"\bgroups?:\s*\[?:(development|test)", ln):
                names.add(m.group(1))
    return names


def _go_mod(text: str) -> set[str]:
    names, block = set(), False
    for raw in text.splitlines():
        ln = raw.strip()
        if ln.startswith("require ("):
            block = True
        elif block and ln == ")":
            block = False
        elif (block or ln.startswith("require ")) and "// indirect" not in ln:
            if parts := ln.removeprefix("require ").split():
                names.add(parts[0])
    return names


def _cargo(text: str) -> set[str]:
    data = tomllib.loads(text)
    return set(data.get("dependencies") or {}) | set(
        data.get("workspace", {}).get("dependencies") or {}
    )


def parser_for(path: str) -> Callable[[str], set[str]] | None:
    name = PurePosixPath(path).name
    if re.fullmatch(r"requirements.*\.txt", name):
        return None if re.search(r"dev|test|lint|doc", name) else _requirements
    return {
        "package.json": _package_json, "pyproject.toml": _pyproject, "Gemfile": _gemfile,
        "go.mod": _go_mod, "Cargo.toml": _cargo, "composer.json": _composer_json,
    }.get(name)  # fmt: skip


def _norm(text: str) -> str:
    return re.sub(r"[_.\s]+", "-", text.lower())


def _show(kit: Kit, rev: str, path: str) -> str:
    code, text = kit.shell.run(["git", "show", f"{rev}:{path}"], kit.cwd)
    return text if code == 0 else ""


def _deps(kit: Kit, rev: str, path: str, parse: Callable[[str], set[str]]) -> set[str]:
    try:
        return parse(_show(kit, rev, path))
    except (ValueError, KeyError, AttributeError):  # an unreadable manifest names nothing
        return set()


def _top_dirs(kit: Kit, rev: str) -> set[str]:
    _, out = kit.shell.run(["git", "ls-tree", "-d", "--name-only", rev], kit.cwd)
    return {d.strip() for d in out.splitlines() if d.strip()}


def _excluded(path: str) -> bool:
    """Under a fixture, test, example, vendored or generated folder."""
    return any(p.lower() in NOT_SOURCE_DIRS for p in PurePosixPath(path).parts[:-1])


def _is_source_dir(kit: Kit, d: str) -> bool:
    if d.startswith(".") or d.lower() in NOT_SOURCE_DIRS:
        return False
    if any(checks._touches([f"{d}/x"], str(c["when"])) for c in checks.configured(kit.cwd)
           if c.get("when")):  # fmt: skip
        return True  # the repo declares it
    _, out = kit.shell.run(["git", "ls-tree", "-r", "--name-only", "HEAD", "--", d], kit.cwd)
    return any(
        PurePosixPath(f).suffix.lower() in SOURCE_SUFFIXES and not _excluded(f)
        for f in out.splitlines() if f
    )  # fmt: skip


def missing(kit: Kit, base: str) -> list[str]:
    """What the candidate adds that ARCHITECTURE.md does not mention; [] when it names it all.
    Without a base or an ARCHITECTURE.md there is nothing to compare (GO refuses that repo)."""
    code, mb = kit.shell.run(["git", "merge-base", base, "HEAD"], kit.cwd)
    start = mb.strip() if code == 0 and mb.strip() else base
    found = architecture_file(lambda *a: kit.shell.run(["git", *a], kit.cwd)[1], "HEAD")
    doc = _show(kit, "HEAD", found) if found else ""
    text = _norm(doc)
    _, changed = kit.shell.run(
        ["git", "diff", "--name-only", "--no-renames", f"{start}...HEAD"], kit.cwd
    )
    out: list[str] = []
    for path in sorted({p.strip() for p in changed.splitlines() if p.strip()}):
        if _excluded(path) or (parse := parser_for(path)) is None:
            continue
        added = _deps(kit, "HEAD", path, parse) - _deps(kit, start, path, parse)
        out += [f"dependency {n} ({path})" for n in sorted(added) if _norm(n) not in text]
    new = sorted(
        d for d in _top_dirs(kit, "HEAD") - _top_dirs(kit, start) if _is_source_dir(kit, d)
    )
    out += [f"top-level directory {d}/" for d in new if _norm(d) not in text]
    return out


def script_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    base = pr_base(kit, inputs(doc))
    if not base:
        return result(output={"status": "current", "missing": []}, log="no base ref to compare")
    lacking = missing(kit, base)
    note = "ARCHITECTURE.md does not mention: " + "; ".join(lacking) if lacking else ""
    return result(
        output={"status": "stale" if lacking else "current", "stale": [], "missing": lacking,
                "report": note or "ARCHITECTURE.md names every new dependency and directory",
                "note": note},
        log=note,
    )  # fmt: skip


def script_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("current", "stale"), "current")
