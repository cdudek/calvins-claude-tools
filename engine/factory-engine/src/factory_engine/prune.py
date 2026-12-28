"""`factory prune [--repo] [--apply]` (L6): stored state that should no longer be believed.

It finds three kinds in every change's ledger and lists them: notes past their `expires` date, open
items whose code is gone at HEAD (the file, or the line, they cite no longer exists), and duplicate
open items. With `--apply` it appends one `pruned` record per finding, after printing the list.
History is never deleted: readers (`ledger.unresolved`, `tasks.items`) skip a pruned record, the
ledger still holds it. A human runs this; nothing runs it on its own.
"""

from __future__ import annotations

import calendar
import json
import subprocess
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.config import load_memory

STAMP = "%Y-%m-%dT%H:%M:%SZ"
EXPIRED, GONE, DUPLICATE = "expired", "code-gone", "duplicate"


@dataclass(frozen=True)
class Finding:
    slug: str
    n: int  # the record's number in its ledger
    kind: str  # the record's type
    why: str  # expired | code-gone | duplicate
    detail: str

    def line(self) -> str:
        return f"{self.slug} #{self.n} {self.kind}: {self.why}: {self.detail}"


def epoch(stamp: Any) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(stamp), STAMP)))
    except ValueError:
        return None


def expiry(rec: dict[str, Any], mem: dict[str, Any]) -> float | None:
    """When the record stops being believed: its own `expires`, else its age plus the configured
    days for its kind (notes 30 by default, open items never)."""
    if (own := epoch(rec.get("expires"))) is not None:
        return own
    days = (
        mem["noteDays"] if rec.get("t") in mem["noteTypes"]
        else mem["itemDays"] if rec.get("t") == "open" else None
    )  # fmt: skip
    written = epoch(rec.get("ts"))
    return written + days * 86400 if days and written is not None else None


def cited(rec: dict[str, Any]) -> tuple[str, int | None] | None:
    """The file (and line) an open item points at, from the item or its finding."""
    src = rec if isinstance(rec.get("file"), str) else dict(rec.get("finding") or {})
    file = src.get("file")
    if not isinstance(file, str) or not file or file == "-":
        return None
    line = src.get("line")
    return file, line if isinstance(line, int) else None


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def code_gone(repo: Path, file: str, line: int | None) -> str:
    """Why the cited code is not at HEAD, or '' when it is (or git cannot tell: the item stays)."""
    tree = ("ls-tree", "--full-tree", "--name-only", "HEAD", "--", file)
    listed = _git(repo, "--literal-pathspecs", *tree)
    if listed.returncode == 0 and not listed.stdout.strip():
        return f"{file} is not at HEAD"
    if listed.returncode != 0 or line is None:
        return ""
    shown = _git(repo, "show", f"HEAD:{file}")
    if shown.returncode == 0 and line > len(shown.stdout.splitlines()):
        return f"{file} has no line {line} at HEAD"
    return ""


def _same(rec: dict[str, Any]) -> str | None:
    """The key two open items share when they say the same thing about the same place."""
    at = cited(rec)
    what = rec.get("what") or rec.get("reason") or (rec.get("finding") or {}).get("message")
    if at is None and not what:
        return None
    return json.dumps([rec.get("kind"), rec.get("M"), at, rec.get("rule"), what], sort_keys=True)


def scan(repo: Path, slug: str, records: list[dict[str, Any]], now: float) -> list[Finding]:
    mem = load_memory(repo)
    gone = ledger.pruned(records)
    live_open = {r["n"] for r in ledger.unresolved(records)}
    out: list[Finding] = []
    seen: dict[str, int] = {}
    for r in records:
        n, t = r.get("n"), r.get("t")
        if not isinstance(n, int) or n in gone or t == "pruned":
            continue
        if t == "open" and n not in live_open:
            continue  # resolved already
        due = expiry(r, mem)
        if due is not None and due <= now:
            day = time.strftime("%Y-%m-%d", time.gmtime(due))
            out.append(Finding(slug, n, str(t), EXPIRED, f"expired {day}"))
        elif t == "open":
            if (at := cited(r)) and (why := code_gone(repo, *at)):
                out.append(Finding(slug, n, "open", GONE, f"{r.get('id')}: {why}"))
            elif (key := _same(r)) and key in seen:
                out.append(Finding(slug, n, "open", DUPLICATE,
                                   f"{r.get('id')} repeats #{seen[key]}"))  # fmt: skip
            elif key:
                seen[key] = n
    return out


def slugs(repo: Path) -> list[str]:
    p = _git(repo, "for-each-ref", "--format=%(refname)", "refs/factory/")
    if p.returncode != 0 or "broken ref" in p.stderr:  # git leaves a broken one out and says so
        raise OSError(f"cannot list the ledgers of {repo}: {p.stderr.strip()[-200:]}")
    pre, post = "refs/factory/", "/ledger"
    return sorted(r[len(pre) : -len(post)] for r in p.stdout.split() if r.endswith(post))


def _pruned_records(found: list[Finding], _recs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"t": "pruned", "of": f.n, "was": f.kind, "why": f.why, "detail": f.detail} for f in found
    ]


def prune(repo: Path, apply: bool = False, now: float | None = None, out: Any = print) -> int:
    now = time.time() if now is None else now
    todo: dict[str, list[Finding]] = {}
    for slug in slugs(repo):
        if found := scan(repo, slug, ledger.read(repo, slug), now):
            todo[slug] = found
    total = sum(len(v) for v in todo.values())
    for found in todo.values():
        for f in found:
            out(f.line())
    if not total:
        out("nothing to prune")
        return 0
    if not apply:
        out(f"{total} record(s) would be pruned: run `factory prune --apply` to write them")
        return 0
    out(f"writing {total} `pruned` record(s); the records stay in the ledger")
    for slug, found in todo.items():
        ledger.append(repo, slug, partial(_pruned_records, found))
    return 0
