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
    def tree(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None: ...

    def holdout_digest(self) -> str | None: ...

    def req_hash(self, req: str, covering: list[str]) -> str: ...

    def holdout_ids(self) -> list[str]: ...

    def hidden_tests(self) -> list[Path]: ...

    def add_hidden(self, rec: dict[str, Any]) -> None: ...

    def hidden_results(self) -> list[dict[str, Any]]: ...

    def setup_passed(self) -> set[str]: ...

    def withheld_checks(self) -> set[str]: ...

    def hidden_text(self) -> list[str]: ...

    def spec_text(self) -> str: ...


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

    def tree(self, rev: str = "HEAD", cwd: Path | None = None) -> str | None:
        return ledger.tree(cwd or self.repo, rev)

    def holdout_digest(self) -> str | None:
        mounted = os.environ.get("FACTORY_HOLDOUTS")  # the folder a verifier is given
        return holdouts.digest(
            Path(mounted) if mounted else holdouts.store_dir(self.repo, self.slug)
        )

    def _store(self) -> Path:
        mounted = os.environ.get("FACTORY_HOLDOUTS")
        return Path(mounted) if mounted else holdouts.store_dir(self.repo, self.slug)

    def holdout_ids(self) -> list[str]:
        """The hidden checks the private store holds, derived from it and never from a report."""
        return holdouts.ids(self._store())

    def hidden_tests(self) -> list[Path]:
        """The runnable hidden tests in the private store (code runs them, never an agent)."""
        return holdouts.tests(self._store())

    def add_hidden(self, rec: dict[str, Any]) -> None:
        """A hidden check's result goes to verifier-private storage: the shared ledger is readable
        by a builder, and an id and a verdict are enough to learn which check fails."""
        file = holdouts.results_file(self.repo, self.slug)
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("a") as out:
            out.write(json.dumps(rec) + "\n")

    def setup_passed(self) -> set[str]:
        """Ids of the hidden tests that got past their setup on the base commit."""
        file = holdouts.setup_file(self.repo, self.slug)
        return {str(i) for i in json.loads(file.read_text())} if file.is_file() else set()

    def withheld_checks(self) -> set[str]:
        """The hidden checks the owner shipped without; none is asked of a verifier again."""
        file = holdouts.withheld_file(self.repo, self.slug)
        return {str(i) for i in json.loads(file.read_text())} if file.is_file() else set()

    def hidden_results(self) -> list[dict[str, Any]]:
        file = holdouts.results_file(self.repo, self.slug)
        return (
            [json.loads(ln) for ln in file.read_text().splitlines() if ln] if file.is_file() else []
        )

    def hidden_text(self) -> list[str]:
        """Every hidden file with its name, to keep its words from a builder."""
        store = self._store()
        files = sorted(p for p in store.rglob("*") if p.is_file()) if store.is_dir() else []
        return [f"`{p.relative_to(store)}` `{p.name}` `{p.stem}`\n{p.read_text(errors='replace')}"
                for p in files]  # fmt: skip

    def spec_text(self) -> str:
        """The approved requirements, which a builder has too."""
        spec = f"{self.approved}:changes/{self.slug}/delta.md"
        p = subprocess.run(
            ["git", "-C", str(self.repo), "show", spec], capture_output=True, text=True
        )
        return p.stdout if p.returncode == 0 else ""

    def req_hash(self, req: str, covering: list[str]) -> str:
        """What a requirement means: its delta line and the milestones that cover it, so a
        changed criterion needs fresh evidence."""
        pattern = re.compile(rf"^[-*\s]*{re.escape(req)}\b.*$", re.M)
        line = "\n".join(pattern.findall(self.spec_text()))
        return ledger.digest(line, json.dumps(sorted(covering)))
