"""The project's own checks, run by code at a candidate (sous's `verify` step).

A mechanical requirement ("`scripts/ci-local --cheap` ends with CHEAP PASS") is checked by
running the command, not by asking the model verifier. The list is `checks:` in
`.factory/factory.yaml`: `[{command, dir?, when?, proves?: [req-n]}]`; `when` is a folder the
diff must touch for the check to run (sous's `when`); without one, the repo's
`scripts/ci-local --cheap` when the script exists. Each run happens in a fresh detached worktree
of the candidate, so no earlier run's leftovers can matter. A failing check fails the step; a
requirement a check `proves` is satisfied by that check's pass instead of the model's row.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from factory_engine.stepkit.kit import Kit

DEFAULT = "scripts/ci-local --cheap"
NO_CHECKS_WARNING = "WARN: no checks configured; put the project's checks in .factory/factory.yaml"


@dataclass
class Outcome:
    ok: bool = True
    proved: list[str] = field(default_factory=list)
    transcript: str = ""
    ran: bool = False
    env: bool = False  # the environment failed (setup, command not found), not the code


def configured(root: Path) -> list[dict[str, Any]]:
    file = root / ".factory" / "factory.yaml"
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    listed = raw.get("checks") if isinstance(raw, dict) else None
    if isinstance(listed, list):
        return [c for c in listed if isinstance(c, dict) and isinstance(c.get("command"), str)]
    return [{"command": DEFAULT}] if (root / "scripts" / "ci-local").is_file() else []


def _touches(paths: list[str], folder: str) -> bool:
    folder = folder.strip("/")
    return any(p == folder or p.startswith(f"{folder}/") for p in paths)


def run_checks(kit: Kit, candidate: str, base: str = "", setup: str = "") -> Outcome:
    checks = configured(kit.cwd)
    if not checks:  # an empty list passes with a warning in the evidence, as in sous
        return Outcome(transcript=NO_CHECKS_WARNING, ran=True)
    if any(c.get("when") for c in checks) and base:
        rc, names = kit.shell.run(["git", "diff", "--name-only", f"{base}...{candidate}"], kit.cwd)
        if rc != 0:
            return Outcome(
                False, [], f"$ git diff --name-only {base}...{candidate} (exit {rc})\n{names}", True
            )
        changed = [ln.strip() for ln in names.splitlines() if ln.strip()]
        checks = [c for c in checks if not c.get("when") or _touches(changed, str(c["when"]))]
        if not checks:
            return Outcome(transcript="no check applies to the changed paths", ran=True)
    wt = Path(tempfile.mkdtemp(prefix="factory-checks-"))
    code, out = kit.shell.run(["git", "worktree", "add", "--detach", str(wt), candidate], kit.cwd)
    if code != 0:
        return Outcome(
            False, [], f"checks: no fresh worktree of {candidate}: {out.strip()[-300:]}", True
        )
    res = Outcome(ran=True)
    try:
        if setup:  # the plan's own setup, as 1.x runs it: a fresh tree has no deps
            rc, text = kit.shell.run(["bash", "-c", setup], wt)
            if rc != 0:
                res.ok, res.env = False, True
                res.transcript = f"$ {setup} (exit {rc})\n{text}".rstrip()
                return res
        log = []
        for c in checks:
            where = wt / str(c["dir"]) if c.get("dir") else wt
            rc, text = kit.shell.run(["bash", "-c", str(c["command"])], where)
            log.append(f"$ {c['command']} (exit {rc})\n{text}".rstrip())
            if rc != 0:
                res.ok, res.env = False, rc == 127 or "command not found" in text
                break
            res.proved += [str(r) for r in c.get("proves") or []]
        res.transcript = "\n".join(log)
    finally:
        kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
    if not res.ok:
        res.proved = []
    return res
