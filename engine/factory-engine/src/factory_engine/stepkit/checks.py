"""The project's own checks, run by code at a candidate (sous's `verify` step).

A mechanical requirement ("`scripts/ci-local --cheap` ends with CHEAP PASS") is checked by
running the command, not by asking the model verifier. The list is `checks:` in
`.factory/factory.yaml`: `[{command, dir?, proves?: [req-n]}]`; without one, the repo's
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


@dataclass
class Outcome:
    ok: bool = True
    proved: list[str] = field(default_factory=list)
    transcript: str = ""
    ran: bool = False


def configured(root: Path) -> list[dict[str, Any]]:
    file = root / ".factory" / "factory.yaml"
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    listed = raw.get("checks") if isinstance(raw, dict) else None
    if isinstance(listed, list):
        return [c for c in listed if isinstance(c, dict) and isinstance(c.get("command"), str)]
    return [{"command": DEFAULT}] if (root / "scripts" / "ci-local").is_file() else []


def run_checks(kit: Kit, candidate: str) -> Outcome:
    checks = configured(kit.cwd)
    if not checks:
        return Outcome()
    wt = Path(tempfile.mkdtemp(prefix="factory-checks-"))
    code, out = kit.shell.run(["git", "worktree", "add", "--detach", str(wt), candidate], kit.cwd)
    if code != 0:
        return Outcome(
            False, [], f"checks: no fresh worktree of {candidate}: {out.strip()[-300:]}", True
        )
    res = Outcome(ran=True)
    try:
        log = []
        for c in checks:
            where = wt / str(c["dir"]) if c.get("dir") else wt
            rc, text = kit.shell.run(["bash", "-c", str(c["command"])], where)
            log.append(f"$ {c['command']} (exit {rc})\n{text}".rstrip())
            if rc != 0:
                res.ok = False
                break
            res.proved += [str(r) for r in c.get("proves") or []]
        res.transcript = "\n".join(log)
    finally:
        kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
    if not res.ok:
        res.proved = []
    return res
