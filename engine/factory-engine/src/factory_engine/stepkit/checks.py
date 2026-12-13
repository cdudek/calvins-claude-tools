"""The project's own checks, run by code at a candidate (sous's `verify` step).

A mechanical requirement ("`scripts/ci-local --cheap` ends with CHEAP PASS") is checked by
running the command, not by asking the model verifier. The list is `checks:` in
`.factory/factory.yaml`: `[{command, dir?, when?, proves?: [req-n]}]`; `when` is a folder the
diff must touch for the check to run (sous's `when`); without one, the repo's
`scripts/ci-local --cheap` when the script exists. Each run happens in a fresh detached worktree
of the candidate, so no earlier run's leftovers can matter. A failing check fails the step; a
requirement a check `proves` is satisfied by that check's pass instead of the model's row.

The result says what happened, never more: `ran`, `skipped` (a `when` that did not match) and
`uncovered` (changed code paths no ran check covers) are recorded, and no check for a change that
touches code is `unchecked`, never a pass. `unchecked` blocks the release unless the repo opts
out with `checks: []` and a `checks_reason`.
"""

from __future__ import annotations

import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from factory_engine.stepkit.kit import Kit

DEFAULT = "scripts/ci-local --cheap"
NO_CHECKS_WARNING = "WARN: no checks configured; put the project's checks in .factory/factory.yaml"
# what 1.x ledger.code_sha leaves out of "the code under test": a change inside these is not code
NOT_CODE = ("changes/", "specs/", ".factory/")


@dataclass
class Outcome:
    ok: bool = True
    proved: list[str] = field(default_factory=list)
    transcript: str = ""
    ran: bool = False
    env: bool = False  # the environment failed (setup, command not found), not the code
    commands: list[str] = field(default_factory=list)  # the checks that ran
    skipped: list[str] = field(default_factory=list)  # a `when` that did not match the diff
    uncovered: list[str] = field(default_factory=list)  # changed code no check that ran covers
    unchecked: bool = False  # no check ran for a change that touches code
    opted_out: str = ""  # `checks: []` and a `checks_reason`: unchecked on purpose, with why

    @property
    def blocks(self) -> bool:
        """An unchecked release candidate is refused, unless the repo opted out in writing."""
        return self.unchecked and not self.opted_out

    @property
    def status(self) -> str:
        return "unchecked" if self.unchecked else "pass" if self.ok else "fail"

    def header(self) -> str:
        """The receipt's first lines: what ran, what was skipped, what no check covers."""
        out = [
            f"RESULT: {self.status}" + (f" (opted out: {self.opted_out})" if self.opted_out else "")
        ]
        for name, items in (("ran", self.commands), ("skipped", self.skipped),
                            ("uncovered", self.uncovered)):  # fmt: skip
            out.append(f"{name}: {', '.join(items) if items else '-'}")
        return "\n".join(out)


def configured(root: Path) -> list[dict[str, Any]]:
    file = root / ".factory" / "factory.yaml"
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    listed = raw.get("checks") if isinstance(raw, dict) else None
    if isinstance(listed, list):
        return [c for c in listed if isinstance(c, dict) and isinstance(c.get("command"), str)]
    return [{"command": DEFAULT}] if (root / "scripts" / "ci-local").is_file() else []


def opt_out(root: Path) -> str:
    """The reason in `checks_reason` when the repo wrote `checks: []` on purpose, else "" (an
    absent `checks` key is no opt-out, and neither is an empty list without a reason)."""
    file = root / ".factory" / "factory.yaml"
    raw = yaml.safe_load(file.read_text()) if file.is_file() else None
    if not isinstance(raw, dict) or raw.get("checks") != []:
        return ""
    return str(raw.get("checks_reason") or "").strip()


def is_code(path: str) -> bool:
    return path != "plan.md" and not path.startswith(NOT_CODE)


def _touches(paths: list[str], folder: str) -> bool:
    folder = folder.strip("/")
    return any(p == folder or p.startswith(f"{folder}/") for p in paths)


def run_checks(kit: Kit, candidate: str, base: str = "", setup: str = "") -> Outcome:
    checks = configured(kit.cwd)
    changed: list[str] | None = None  # None: the diff is unknown, which counts as touching code
    if base:
        rc, names = kit.shell.run(["git", "diff", "--name-only", f"{base}...{candidate}"], kit.cwd)
        if rc == 0:
            changed = [ln.strip() for ln in names.splitlines() if ln.strip()]
        elif any(c.get("when") for c in checks):
            return Outcome(
                False, [], f"$ git diff --name-only {base}...{candidate} (exit {rc})\n{names}", True
            )
    code = [p for p in changed if is_code(p)] if changed is not None else []
    touches_code = changed is None or bool(code)
    out = Outcome(ran=True, opted_out=opt_out(kit.cwd))
    if not checks:  # no check ran: a change that touches code is unchecked, never a pass
        out.transcript, out.unchecked = NO_CHECKS_WARNING, touches_code
        return out
    if changed is not None:
        out.skipped = [
            f"{c['command']} (when {c['when']})"
            for c in checks
            if c.get("when") and not _touches(changed, str(c["when"]))
        ]
        checks = [c for c in checks if not c.get("when") or _touches(changed, str(c["when"]))]
        if not checks:
            out.transcript = "no check applies to the changed paths"
            out.unchecked, out.uncovered = touches_code, code
            return out
    out.commands = [str(c["command"]) for c in checks]
    if changed is not None and all(c.get("when") for c in checks):  # nothing covers the rest
        out.uncovered = [p for p in code if not any(_touches([p], str(c["when"])) for c in checks)]
    wt = Path(tempfile.mkdtemp(prefix="factory-checks-"))
    added, why = kit.shell.run(["git", "worktree", "add", "--detach", str(wt), candidate], kit.cwd)
    if added != 0:
        return Outcome(
            False, [], f"checks: no fresh worktree of {candidate}: {why.strip()[-300:]}", True
        )
    try:
        if setup:  # the plan's own setup, as 1.x runs it: a fresh tree has no deps
            rc, text = kit.shell.run(["bash", "-c", setup], wt)
            if rc != 0:
                out.ok, out.env = False, True
                out.transcript = f"$ {setup} (exit {rc})\n{text}".rstrip()
                return out
        log = []
        for c in checks:
            where = wt / str(c["dir"]) if c.get("dir") else wt
            rc, text = kit.shell.run(["bash", "-c", str(c["command"])], where)
            log.append(f"$ {c['command']} (exit {rc})\n{text}".rstrip())
            if rc != 0:
                out.ok, out.env = False, rc == 127 or "command not found" in text
                break
            out.proved += [str(r) for r in c.get("proves") or []]
        out.transcript = "\n".join(log)
    finally:
        kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
    if not out.ok:
        out.proved = []
    return out


REPRO_TIMEOUT = 60  # seconds per reproCommand
REPRO_MAX = 5  # commands run per review; the rest stay advice
# bash -c with a hard timeout that also kills the command's children; exit 124 is a timeout
_TIMED = (
    "import os,signal,subprocess,sys\n"
    "p=subprocess.Popen(['bash','-c',sys.argv[2]],stdout=subprocess.PIPE,"
    "stderr=subprocess.STDOUT,text=True,start_new_session=True)\n"
    "try: out,_=p.communicate(timeout=float(sys.argv[1]))\n"
    "except subprocess.TimeoutExpired:\n"
    " os.killpg(p.pid,signal.SIGKILL); p.communicate(); print('timed out'); sys.exit(124)\n"
    "sys.stdout.write(out); sys.exit(p.returncode)\n"
)


def reproduce(kit: Kit, candidate: str, findings: list[dict[str, Any]]) -> None:
    """Run each finding's `reproCommand` once, in one clean detached worktree of the candidate
    (at most REPRO_MAX commands, REPRO_TIMEOUT seconds each), and record on the finding
    `reproduction: {exit, tail}` (or `{timeout: true}`, or `{skipped: why}`). A reproduction is
    a command that exits non-zero while the defect exists; `findings.blocks` reads the result."""
    todo = [f for f in findings if str(f.get("reproCommand") or "").strip()]
    if not todo:
        return
    wt = Path(tempfile.mkdtemp(prefix="factory-repro-"))
    added, why = kit.shell.run(["git", "worktree", "add", "--detach", str(wt), candidate], kit.cwd)
    try:
        for i, f in enumerate(todo):
            if added != 0:
                f["reproduction"] = {
                    "skipped": f"no fresh worktree of {candidate}: {why.strip()[-200:]}"
                }
            elif i >= REPRO_MAX:
                f["reproduction"] = {
                    "skipped": f"more than {REPRO_MAX} reproCommands in one review"
                }
            else:
                rc, text = kit.shell.run(
                    [sys.executable, "-c", _TIMED, str(REPRO_TIMEOUT), str(f["reproCommand"])], wt
                )
                f["reproduction"] = (
                    {"timeout": True, "tail": text[-300:]} if rc == 124
                    else {"exit": rc, "tail": text[-300:]}
                )  # fmt: skip
    finally:
        if added == 0:
            kit.shell.run(["git", "worktree", "remove", "--force", str(wt)], kit.cwd)
