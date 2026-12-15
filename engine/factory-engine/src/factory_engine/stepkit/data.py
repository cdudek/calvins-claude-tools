"""The data rule pack on a release candidate: `data_rules.check` fed from git.

`checks.run_checks` calls `apply` after the repo's own checks, so a broken data rule fails the
candidate through the same blocking path (`Outcome.ok`). No schema file in the diff: a no-op.
Config is the `data:` map of `.factory/factory.yaml` (`soft_delete`, `has_users`).
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from factory_engine import data_rules as rules
from factory_engine.stepkit.kit import Kit

if TYPE_CHECKING:
    from factory_engine.stepkit.checks import Outcome

READ = {"sql", "sqlschema", "prisma", "drizzle"}
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.M)


def config(root: Path) -> dict[str, Any]:
    file = root / ".factory" / "factory.yaml"
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    data = raw.get("data") if isinstance(raw, dict) else None
    return dict(data) if isinstance(data, dict) else {}


def _show(kit: Kit, rev: str, path: str) -> str:
    code, text = kit.shell.run(["git", "show", f"{rev}:{path}"], kit.cwd)
    return text if code == 0 else ""


def _added(kit: Kit, base: str, candidate: str, paths: list[str]) -> dict[str, set[int] | None]:
    """The added lines of each changed schema file; None (the whole file) for a new file or when
    the diff cannot be read."""
    out: dict[str, set[int] | None] = {p: None for p in paths}
    if not base:
        return out
    code, text = kit.shell.run(
        ["git", "diff", "-U0", "--no-color", "--no-renames", f"{base}...{candidate}", "--", *paths],
        kit.cwd,
    )
    if code != 0:
        return out
    for sect in re.split(r"^diff --git ", text, flags=re.M)[1:]:
        m = re.match(r"a/(.+?) b/(.+)", sect)
        if not m or m.group(2) not in out or "\nnew file mode" in sect:
            continue
        rows: set[int] = set()
        for h in _HUNK.finditer(sect):
            start, n = int(h.group(1)), int(h.group(2) if h.group(2) is not None else 1)
            rows |= set(range(start, start + n))
        out[m.group(2)] = rows
    return out


_GCC = re.compile(r"^(.+?):(\d+):\d+:\s*(\w+):\s*(.*)$", re.M)


def _squawk(
    kit: Kit, texts: dict[str, str], marked: dict[str, set[int] | None]
) -> list[rules.Finding]:
    """Squawk on the changed SQL, only when the repo has a `.squawk.toml`; never installed.
    Only what it reports on an added line blocks: an old diagnostic is not this change's."""
    if not texts:
        return []
    with tempfile.TemporaryDirectory(prefix="factory-squawk-") as tmp:
        files = {}
        for path, text in texts.items():
            f = Path(tmp) / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
            files[str(f)] = path
        code, text = kit.shell.run(["squawk", "--reporter", "gcc", *files], kit.cwd)
    if code == 127:
        return [rules.Finding("DATA-SQUAWK", "", 0, "squawk is configured but not installed",
                              kind=rules.NOT_CHECKED)]  # fmt: skip
    if code == 0:
        return []
    out = []
    for m in _GCC.finditer(text):
        path, line = files.get(m.group(1), ""), int(m.group(2))
        added = marked.get(path)
        if path and (added is None or line in added):
            out.append(rules.Finding("DATA-SQUAWK", path, line, f"squawk: {m.group(4)}",
                                     "fix what squawk reports"))  # fmt: skip
    if not out and not _GCC.search(text):  # unparseable output: say so, never pass silently
        out.append(
            rules.Finding(
                "DATA-SQUAWK",
                "",
                0,
                "squawk failed with output the pack could not read: " + text.strip()[-300:],
                kind=rules.NOT_CHECKED,
            )
        )
    return out


def findings(kit: Kit, candidate: str, base: str, changed: list[str] | None) -> list[rules.Finding]:
    if changed is None:  # the diff is unknown: judge every schema file of the tree
        _, tree_text = kit.shell.run(["git", "ls-tree", "-r", "--name-only", candidate], kit.cwd)
        changed = [p for p in tree_text.splitlines() if rules.kind_of(p)]
    mine = [p for p in changed if rules.kind_of(p)]
    if not mine:
        return []
    _, tree_text = kit.shell.run(["git", "ls-tree", "-r", "--name-only", candidate], kit.cwd)
    tree = {p for p in tree_text.splitlines() if p}
    files = {
        p: _show(kit, candidate, p) for p in sorted(tree | set(mine)) if rules.kind_of(p) in READ
    }
    files = {p: t for p, t in files.items() if t}
    marked = _added(kit, base, candidate, [p for p in mine if p in files])
    # a stack the pack does not read is still listed, as not checked
    marked |= {p: None for p in mine if rules.kind_of(p).startswith("not-checked:")}
    out = rules.check(files, marked, config(kit.cwd), tree)
    if ".squawk.toml" in tree:
        out += _squawk(
            kit, {p: files[p] for p in marked if rules.kind_of(p) == "sql" and p in files}, marked
        )
    gem = _show(kit, candidate, "Gemfile") if "Gemfile" in tree else ""
    if "strong_migrations" in gem and any(rules.kind_of(p).endswith("Rails") for p in mine):
        out.append(rules.Finding("DATA-STACK", "Gemfile", 0,
                                 "Rails migrations: strong_migrations guards them at migrate time",
                                 kind=rules.NOT_CHECKED))  # fmt: skip
    return out


def apply(kit: Kit, candidate: str, base: str, out: Outcome, changed: list[str] | None) -> Outcome:
    """Fold the data findings into the checks outcome: any failing rule fails the candidate."""
    if not out.ok and out.env:  # a broken environment: the code was never judged
        return out
    found = findings(kit, candidate, base, changed)
    if not found:
        return out
    fails = [f for f in found if f.kind == rules.FAIL]
    out.data = [f.text() for f in found]
    text = rules.report(found)
    out.transcript = f"{out.transcript}\n{text}".strip()
    if fails:
        out.ok, out.proved = False, []
    return out
