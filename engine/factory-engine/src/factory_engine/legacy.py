"""The 1.x factory scripts, called as they are (D10).

`task-step.py` is a 4,000-line command line program with module state (a deadline timer, a
signal handler, `sys.exit`) and a stable contract: one `<STEP> OK|FAIL <detail>` line per call and
an exit code the 1.x prompts and tests already pin. Wrapping it as a subprocess keeps that
contract, its own deadline and process-group kill, and its git working directory semantics, and
needs no import of anything that is not a plain function. The evidence reads (ledger, code SHA,
holdout digest, requirement hash) are native: `ledger.py`, `holdouts.py`.

Facts about a run the steps need arrive in the plan dict under `legacy`:
`{planPath, approved, scripts, slug}` (the plan file relative to the repo, the owner's approved
SHA, the folder that holds `task-step.py`, the change's slug).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from factory_engine import holdouts, ledger

PLAN_WIDE = {"done", "preflight", "release-merge", "runnable", "items", "open", "lane"}


@dataclass
class LegacyResult:
    code: int
    text: str = ""

    @property
    def lines(self) -> list[str]:
        return self.text.splitlines()

    def line(self, prefix: str) -> str | None:
        return next((ln for ln in self.lines if ln.startswith(prefix)), None)

    def tail(self, n: int = 12) -> str:
        return "\n".join(self.lines[-n:])


class LegacyPort(Protocol):
    def run(
        self, cmd: str, *args: str, milestone: str | None = None, cwd: Path | None = None
    ) -> LegacyResult: ...

    def records(self) -> list[dict[str, Any]]: ...

    def add(self, rec: dict[str, Any]) -> dict[str, Any]: ...

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None: ...

    def holdout_digest(self) -> str | None: ...

    def req_hash(self, req: str, covering: list[str]) -> str: ...

    def append(self, rec: dict[str, Any]) -> dict[str, Any]: ...

    def integrity(
        self, ms: str, target: str, checked: list[str], revision: str, grants: list[str],
        plan_path: str, repo: Path,
    ) -> LegacyResult: ...  # fmt: skip


@dataclass
class Legacy:
    """The real port. `cwd` of a call is the checkout it runs in (default: the repo)."""

    repo: Path
    plan_path: str
    approved: str
    scripts: Path
    slug: str
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ), repr=False)
    timeout: float = 900.0

    @classmethod
    def from_inputs(cls, legacy: Mapping[str, Any], repo: Path) -> Legacy:
        return cls(
            repo=repo,
            plan_path=str(legacy["planPath"]),
            approved=str(legacy["approved"]),
            scripts=Path(str(legacy["scripts"])),
            slug=str(legacy["slug"]),
        )

    def run(
        self, cmd: str, *args: str, milestone: str | None = None, cwd: Path | None = None
    ) -> LegacyResult:
        argv = [sys.executable, str(self.scripts / "task-step.py"), cmd, self.plan_path]
        if milestone and cmd not in PLAN_WIDE:
            argv.append(milestone)
        argv += [*args, "--approved", self.approved]
        try:
            p = subprocess.run(
                argv,
                cwd=cwd or self.repo,
                capture_output=True,
                text=True,
                # headless: package managers must never wait for a terminal (pnpm aborts a
                # modules purge without one unless CI is set)
                env={**self.env, "CI": self.env.get("CI", "true"), "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            return LegacyResult(1, f"{cmd.upper()} FAIL timeout after {self.timeout:.0f} s")
        return LegacyResult(p.returncode, p.stdout + (p.stderr if p.returncode == 2 else ""))

    def records(self) -> list[dict[str, Any]]:
        return ledger.read(self.repo, self.slug)

    def add(self, rec: dict[str, Any]) -> dict[str, Any]:
        return ledger.add(self.repo, self.slug, rec)

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return ledger.code_sha(cwd or self.repo, rev)

    def holdout_digest(self) -> str | None:
        return holdouts.digest(holdouts.store_dir(self.repo, self.slug))

    def req_hash(self, req: str, covering: list[str]) -> str:
        """What a requirement means: its delta line and the milestones that cover it (the same
        formula as 1.x `req_inputs`, so a changed criterion needs fresh evidence)."""
        spec = f"{self.approved}:changes/{self.slug}/delta.md"
        p = subprocess.run(
            ["git", "-C", str(self.repo), "show", spec], capture_output=True, text=True
        )
        pattern = re.compile(rf"^[-*\s]*{re.escape(req)}\b.*$", re.M)
        line = "\n".join(pattern.findall(p.stdout)) if p.returncode == 0 else ""
        return ledger.digest(line, json.dumps(sorted(covering)))

    def append(self, rec: dict[str, Any]) -> dict[str, Any]:
        """One record into this run's ledger (the engine's own writes: gate, hardener, score)."""
        return ledger.add(self.repo, self.slug, rec)

    def integrity(
        self, ms: str, target: str, checked: list[str], revision: str, grants: list[str],
        plan_path: str, repo: Path,
    ) -> LegacyResult:  # fmt: skip
        """1.x test-integrity of a milestone's merged tasks (the gate's one remaining 1.x call;
        P3 replaces it)."""
        argv = [
            "bash", str(self.scripts / "test-integrity.sh"), str(repo), target, plan_path,
            "--milestone", ms, "--approved", revision, "--owner", self.approved,
            "--target", target, *(["--grants", ",".join(grants)] if grants else []),
            "--checked", ",".join(checked),
        ]  # fmt: skip
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return LegacyResult(1, "INTEGRITY FAIL timeout")
        return LegacyResult(p.returncode, p.stdout)
