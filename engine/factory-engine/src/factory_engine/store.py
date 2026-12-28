"""Where the run record lives. `update` is a compare-and-swap read-modify-write."""

from __future__ import annotations

import copy
import os
import random
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from factory_engine.record import RunRecord

ZERO = "0" * 40
FILE = "run.json"
_IDENTITY = {
    "GIT_AUTHOR_NAME": "factory",
    "GIT_AUTHOR_EMAIL": "factory@localhost",
    "GIT_COMMITTER_NAME": "factory",
    "GIT_COMMITTER_EMAIL": "factory@localhost",
}


class StoreError(RuntimeError):
    pass


class Store(Protocol):
    def load(self) -> RunRecord | None: ...

    def init(self, record: RunRecord) -> RunRecord:
        """Create the record, or return the existing one: a started run is never overwritten."""
        ...

    def update(self, mutate: Callable[[RunRecord], None]) -> RunRecord:
        """Apply `mutate` to the latest record and store it. On a lost race `mutate` runs again
        on the newer record, so it must decide from what it is given."""
        ...


class MemoryStore:
    def __init__(self) -> None:
        self._rec: RunRecord | None = None

    def load(self) -> RunRecord | None:
        return copy.deepcopy(self._rec)

    def init(self, record: RunRecord) -> RunRecord:
        if self._rec is None:
            self._rec = copy.deepcopy(record)
        return copy.deepcopy(self._rec)

    def update(self, mutate: Callable[[RunRecord], None]) -> RunRecord:
        if self._rec is None:
            raise StoreError("no run record")
        new = copy.deepcopy(self._rec)
        mutate(new)
        self._rec = new
        return copy.deepcopy(new)


def commit_of(
    git: Callable[..., subprocess.CompletedProcess[str]], repo: Path, ref: str
) -> str | None:
    """The commit `ref` names, None when git says there is no such ref (or no repository). OSError
    when git could not tell, after three tries: that is no answer to "does it exist"."""
    for _ in range(3):
        p = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if p.returncode == 0:
            return p.stdout.strip()
        if "not a git repository" in p.stderr and not (repo / ".git").exists():
            return None
        # 1 is also a ref whose commit cannot be read: ask for the ref itself
        if p.returncode == 1 and git("show-ref", "--verify", "--quiet", ref).returncode == 1:
            return None
    raise OSError(f"cannot look up {ref}: {p.stderr.strip()[-200:]}")


class GitRefStore:
    """One JSON document in the tree of a commit at refs/factory/<slug>/run.

    No branch and no HEAD moves. Every write is `git update-ref <ref> <new> <old>`, which only
    succeeds if the ref still holds <old>; a lost race re-reads and retries.
    """

    def __init__(self, repo: Path, slug: str, tries: int = 30) -> None:
        self.repo = repo
        self.ref = f"refs/factory/{slug}/run"
        self.tries = tries

    def _git(self, *args: str, input: str | None = None) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, **{k: v for k, v in _IDENTITY.items() if not os.environ.get(k)}}
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            input=input,
            capture_output=True,
            text=True,
            env=env,
        )

    def _head(self) -> str | None:
        try:
            return commit_of(self._git, self.repo, self.ref)
        except OSError as e:
            raise StoreError(str(e)) from e

    def _read(self, at: str | None) -> RunRecord | None:
        """The record at commit `at`, None when there is none. StoreError when it cannot be read:
        "no record" would say the run was never started, or never ended."""
        if at is None:
            return None
        for _ in range(3):
            p = self._git("cat-file", "blob", f"{at}:{FILE}")
            if p.returncode == 0:
                return RunRecord.from_json(p.stdout)
        raise StoreError(f"cannot read the run record {self.ref}: {p.stderr.strip()[-200:]}")

    def _cas(self, old: str | None, record: RunRecord) -> bool:
        blob = self._git("hash-object", "-w", "--stdin", input=record.to_json()).stdout.strip()
        tree = self._git("mktree", input=f"100644 blob {blob}\t{FILE}\n").stdout.strip()
        parent = ["-p", old] if old else []
        new = self._git("commit-tree", tree, "-m", "run", *parent).stdout.strip()
        if not (blob and tree and new):
            raise StoreError("cannot write the run record objects")
        return self._git("update-ref", self.ref, new, old or ZERO).returncode == 0

    def load(self) -> RunRecord | None:
        return self._read(self._head())

    def init(self, record: RunRecord) -> RunRecord:
        if self._cas(None, record):
            return record
        existing = self.load()
        if existing is None:
            raise StoreError("could not create the run record")
        return existing

    def update(self, mutate: Callable[[RunRecord], None]) -> RunRecord:
        for attempt in range(self.tries):
            old = self._head()
            rec = self._read(old)
            if old is None or rec is None:
                raise StoreError("no run record")
            mutate(rec)
            if self._cas(old, rec):
                return rec
            time.sleep(random.uniform(0, 0.02 * (attempt + 1)))
        raise StoreError("could not win the compare-and-swap on the run record")


def _ref_git(repo: Path, *args: str, input: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args], input=input, capture_output=True, text=True
    )


def read_intake(repo: Path, slug: str) -> float | None:
    """When the owner's request was first taken (epoch seconds), or None if it never was."""
    p = _ref_git(repo, "cat-file", "blob", f"refs/factory/{slug}/intake")
    try:
        return float(p.stdout) if p.returncode == 0 else None
    except ValueError:
        return None


def stamp_intake(repo: Path, slug: str, at: float) -> float:
    """Record the intake time once: a ref that only ever moves from nothing, so a re-plan, a
    retry or a resume reads the first stamp. Returns the stamp that stands."""
    ref = f"refs/factory/{slug}/intake"
    blob = _ref_git(repo, "hash-object", "-w", "--stdin", input=repr(at)).stdout.strip()
    if blob:
        _ref_git(repo, "update-ref", ref, blob, ZERO)  # fails when the ref exists: kept
    return read_intake(repo, slug) or at
