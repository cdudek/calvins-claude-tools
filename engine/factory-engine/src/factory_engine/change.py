"""The facts about the change a run works on, and the evidence reads the steps share.

They arrive in the plan dict under `change`: `{planPath, approved, slug}` (the plan file relative
to the repo, the owner's approved SHA, the change's slug). The ledger, code SHA, holdout digest
and requirement hash reads are native: the `ledger` and `holdouts` modules.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from factory_engine import holdouts, ledger


class ChangePort(Protocol):
    def records(self) -> list[dict[str, Any]]: ...

    def add(self, rec: dict[str, Any]) -> dict[str, Any]: ...

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None: ...

    def holdout_digest(self) -> str | None: ...

    def req_hash(self, req: str, covering: list[str]) -> str: ...


@dataclass
class Change:
    """The real port. `cwd` of a call is the checkout it runs in (default: the repo)."""

    repo: Path
    plan_path: str
    approved: str
    slug: str

    @classmethod
    def from_inputs(cls, change: Mapping[str, Any], repo: Path) -> Change:
        return cls(
            repo=repo,
            plan_path=str(change["planPath"]),
            approved=str(change["approved"]),
            slug=str(change["slug"]),
        )

    def records(self) -> list[dict[str, Any]]:
        return ledger.read(self.repo, self.slug)

    def add(self, rec: dict[str, Any]) -> dict[str, Any]:
        return ledger.add(self.repo, self.slug, rec)

    def code_sha(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return ledger.code_sha(cwd or self.repo, rev)

    def holdout_digest(self) -> str | None:
        mounted = os.environ.get("FACTORY_HOLDOUTS")  # the folder a verifier is given
        return holdouts.digest(
            Path(mounted) if mounted else holdouts.store_dir(self.repo, self.slug)
        )

    def req_hash(self, req: str, covering: list[str]) -> str:
        """What a requirement means: its delta line and the milestones that cover it, so a
        changed criterion needs fresh evidence."""
        spec = f"{self.approved}:changes/{self.slug}/delta.md"
        p = subprocess.run(
            ["git", "-C", str(self.repo), "show", spec], capture_output=True, text=True
        )
        pattern = re.compile(rf"^[-*\s]*{re.escape(req)}\b.*$", re.M)
        line = "\n".join(pattern.findall(p.stdout)) if p.returncode == 0 else ""
        return ledger.digest(line, json.dumps(sorted(covering)))
