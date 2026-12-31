"""The ledger: an append-only JSON-lines file in a git ref, written with git plumbing only.

Ref `refs/factory/<slug>/ledger`, a commit whose tree holds one blob, `ledger.jsonl`. No branch and
no worktree HEAD moves when it is written. Every write is a compare-and-swap
(`update-ref <ref> <new> <old>`), retried on a lost race. Byte-compatible with the 1.x
ledger: the same ref, the same JSON lines, the same `code_sha` and `digest`, so evidence a 1.x
run stored stays valid here (the ledger tests pin the values).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory_engine.config import DEFAULT_MEMORY, load_memory
from factory_engine.schema import SchemaError
from factory_engine.store import commit_of

Record = dict[str, Any]

ZERO = "0" * 40


class Superseded(RuntimeError):
    """Another process took this work up again since: only that one may write its result."""


FILE = "ledger.jsonl"
ENV = {
    "GIT_AUTHOR_NAME": "factory",
    "GIT_AUTHOR_EMAIL": "factory@localhost",
    "GIT_COMMITTER_NAME": "factory",
    "GIT_COMMITTER_EMAIL": "factory@localhost",
}
TYPES = {
    "verify", "checkpoint", "attempt", "open", "resolve", "decide", "widen", "accepted",
    "dropped", "nochange", "merged", "handoff", "gate", "decided", "rekey", "hardener", "score",
    "grant", "pruned", "evidence", "proof", "resume", "sample", "retry", "deferred", "answer",
    "reopen", "followup", "owner-finding", "owner-check", "local-ci", "round",
    "deviations", "recheck", "visit", "out",
}  # fmt: skip


def ref(slug: str) -> str:
    return f"refs/factory/{slug}/ledger"


def _git(repo: Path, *args: str, input: str | None = None) -> subprocess.CompletedProcess[str]:
    # a blank environment still gets an identity
    env = {**os.environ, **{k: v for k, v in ENV.items() if not os.environ.get(k)}}
    return subprocess.run(
        ["git", "-C", str(repo), *args], input=input, capture_output=True, text=True, env=env
    )


def head(repo: Path, slug: str) -> str | None:
    """The ledger's commit, None when it does not exist (git knows no such ref, or there is no
    repository). OSError when git failed otherwise: that says nothing about the ledger."""
    return commit_of(lambda *args: _git(repo, *args), repo, ref(slug))


def _text(repo: Path, slug: str, at: str | None) -> str:
    """The ledger's lines at commit `at`, "" when there is no ledger yet. OSError when there is one
    and it cannot be read: an empty answer would say that nothing was ever recorded."""
    if at is None:
        return ""
    for _ in range(3):
        p = _git(repo, "cat-file", "blob", f"{at}:{FILE}")
        if p.returncode == 0:
            return p.stdout
    raise OSError(f"cannot read the ledger {ref(slug)} at {at[:12]}: {p.stderr.strip()[-200:]}")


def read(repo: Path, slug: str) -> list[Record]:
    """Every record of the ledger, oldest first; [] when it does not exist yet."""
    return _parsed(_text(repo, slug, head(repo, slug)))


def _parsed(text: str) -> list[Record]:
    out: list[Record] = []
    for line in text.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass  # a torn line can never have been written by the CAS: this skips foreign text
    for k in [r for r in out if r.get("t") == "rekey"]:  # one after the other: A to B, B to C
        for r in out:  # evidence stored under an old key counts under the new one
            if r.get("codeSha") == k["old"]:
                r["codeSha"] = k["new"]
    return out


def _write(repo: Path, slug: str, old: str | None, text: str) -> bool:
    blob = _git(repo, "hash-object", "-w", "--stdin", input=text).stdout.strip()
    tree = _git(repo, "mktree", input=f"100644 blob {blob}\t{FILE}\n").stdout.strip()
    args = ["commit-tree", tree, "-m", "ledger"] + (["-p", old] if old else [])
    new = _git(repo, *args).stdout.strip()
    if not blob or not tree or not new:
        raise OSError("cannot write the ledger objects")
    return _git(repo, "update-ref", ref(slug), new, old or ZERO).returncode == 0


def _stamp(t: str, mem: dict[str, Any], now: float) -> str | None:
    """The `expires` date of a record written now: notes after `noteDays`, open items after
    `itemDays` (never, by default). L6: `factory prune` reads it."""
    days = mem["noteDays"] if t in mem["noteTypes"] else mem["itemDays"] if t == "open" else None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + days * 86400)) if days else None


def pruned(records: list[Record]) -> set[int]:
    """Numbers of the records `factory prune --apply` retired. History stays; readers skip them."""
    return {r["of"] for r in records if r.get("t") == "pruned" and isinstance(r.get("of"), int)}


def still_mine(records: list[Record], new: Record) -> None:
    """A piece of work ends by the process that began it last. One that slept while another took
    the run over holds an answer to work that is no longer its own."""
    first = {"ended": "begun", "answered": "asked"}.get(str(new.get("state")))
    if not first or not new.get("driver"):
        return
    same = {k: new.get(k) for k in ("M", "T", "op")}
    begun = latest(records, new["t"], state=first, **same)
    if begun and begun.get("driver") not in (None, new["driver"]):
        raise Superseded(
            f"another process drives {new.get('T') or new.get('step')} of this run now: "
            "this one ends without a result"
        )


def append(
    repo: Path,
    slug: str,
    build: Callable[[list[Record]], list[Record] | None],
    tries: int = 30,
) -> list[Record]:
    """Append what `build(records)` returns (None or [] for nothing) as one atomic step. `build`
    runs again on a lost race, so it may decide from the records it is given. Returns the
    appended records, stamped with `n` and `ts`."""
    try:
        mem = load_memory(repo)
    except SchemaError:  # a typo in factory.yaml never stops a ledger write; prune says so
        mem = dict(DEFAULT_MEMORY)
    for attempt in range(tries):
        old = head(repo, slug)
        before = _text(repo, slug, old)
        records = _parsed(before)
        new = build(records)
        if not new:
            return []
        stamped: list[Record] = []
        for i, r in enumerate(new):
            if r.get("t") not in TYPES:
                raise ValueError(f"unknown ledger record type {r.get('t')!r}")
            still_mine(records, r)
            now = time.time()
            ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
            exp = _stamp(r["t"], mem, now)
            stamped.append(
                {"n": len(records) + i + 1, **r, "ts": ts, **({"expires": exp} if exp else {})}
            )
        # what is there stays as it is: an append never rewrites a record
        text = before + ("\n" if before and not before.endswith("\n") else "")
        text += "".join(json.dumps(r, sort_keys=True) + "\n" for r in stamped)
        if _write(repo, slug, old, text):
            return stamped
        time.sleep(random.uniform(0, 0.02 * (attempt + 1)))  # a lost race: re-read, retry
    raise OSError("the ledger is being written too fast: could not win the compare-and-swap")


def add(repo: Path, slug: str, rec: Record) -> Record:
    return append(repo, slug, lambda _: [rec])[0]


def code_sha(repo: Path, rev: str) -> str | None:
    """The tree of `rev` without plan.md, changes/, specs/ and .factory/: the key evidence is
    stored under, so log-only and script-refresh commits keep it valid. None if rev is unknown."""
    p = _git(repo, "ls-tree", rev)
    if p.returncode:
        return None
    drop = ("changes", "plan.md", "specs", ".factory")
    keep = [ln for ln in p.stdout.splitlines() if ln.split("\t", 1)[-1] not in drop]
    # an empty tree (a greenfield base) is a tree too: mktree rejects a lone blank line
    return _git(repo, "mktree", input="".join(f"{ln}\n" for ln in keep)).stdout.strip() or None


def beside_code(repo: Path, rev: str, own: str = "") -> str:
    """What `code_sha` leaves out, as one value: specs/, .factory/, plan.md and the change folders
    but the run's `own` (its log and evidence). A check can read these, so its result is used again
    only while they are the same too."""
    top = _git(repo, "ls-tree", rev, "--", "specs", ".factory", "plan.md").stdout
    changes = _git(repo, "ls-tree", rev, "--", "changes/").stdout
    own = own.strip("/")
    return digest(*(ln for ln in (top + changes).splitlines() if ln.split("\t", 1)[-1] != own))


def digest(*parts: object) -> str:
    return hashlib.sha1("\x00".join(str(p) for p in parts).encode()).hexdigest()


def latest(records: list[Record], t: str, **match: Any) -> Record | None:
    """The newest record of type t whose fields equal match."""
    for r in reversed(records):
        if r["t"] == t and all(r.get(k) == v for k, v in match.items()):
            return r
    return None


def unresolved(records: list[Record]) -> list[Record]:
    """The `open` records no `resolve` names, by id or by its `<M>:<rule>` key."""
    resolved = [r for r in records if r.get("t") == "resolve"]
    gone = pruned(records)
    return [
        r for r in records
        if r.get("t") == "open" and r.get("n") not in gone
        and not any(
            x.get("id") == r["id"] or (x.get("key") and x["key"] == f"{r.get('M')}:{r.get('rule')}")
            for x in resolved
        )
    ]  # fmt: skip
