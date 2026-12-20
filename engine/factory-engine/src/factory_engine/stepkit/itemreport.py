"""A fix round's items, and code's check that the builder accounted for every one of them.

triage lists each finding the round must reach as an item (`id`, `text`, `file`). The builder
answers with a `report` row per id: `fixed` (with the commit), `refuted` (with reason and
evidence) or `blocked` (with the exact reason). Code compares the ids; a missing item, or a row
that is not done and has no valid reason, is never `done` (a model's "built" proves nothing).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

# One builder reaches at most this many items per pass. A builder given a long list does the easy
# ones and reports the rest as "not done" (run r3: 1 of 10 items in 67 s); three keeps each pass
# small enough to finish every item it is handed.
GROUP_MAX = 3
STATUSES = ("fixed", "refuted", "blocked")
_HEAD = re.compile(r"^(?:\w+: )?(?:blocker|major|minor|nit) (\S+?)(?::\d+)? ")


def item(item_id: str, text: str) -> dict[str, str]:
    """One item of a round; `file` is the path its finding line names, when it names one."""
    m = _HEAD.match(text)
    return {"id": item_id, "text": text, "file": m.group(1) if m else ""}


def groups(todo: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """One group per file (items that name no file share one), a group over `GROUP_MAX` split in
    chunks: one builder per group, in order, on the same branch. Any stack: only the finding's
    own `file:line` head is read."""
    by_file: dict[str, list[dict[str, Any]]] = {}
    for t in todo:
        by_file.setdefault(str(t.get("file") or ""), []).append(t)
    return [g[i : i + GROUP_MAX] for g in by_file.values() for i in range(0, len(g), GROUP_MAX)]


def text_of(group: list[dict[str, Any]]) -> str:
    return "\n".join(f"- {t['id']}: {t['text']}" for t in group)


def _rows(out: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    raw = (out or {}).get("report")
    return {str(r["id"]): r for r in raw if isinstance(r, dict) and r.get("id")} if raw else {}


def _said(r: dict[str, Any], key: str) -> bool:
    return bool(str(r.get(key) or "").strip())


def unaccounted(
    todo: list[dict[str, Any]], out: dict[str, Any] | None, landed: Callable[[str], bool]
) -> dict[str, str]:
    """id -> why, for each item the report does not account for: missing, a status that is not
    fixed/refuted/blocked, `fixed` without a commit that exists, `refuted` without a reason and
    evidence, `blocked` without a reason. `landed(sha)` asks the repository."""
    rows, left = _rows(out), {}
    for t in todo:
        r, i = rows.get(str(t["id"])), str(t["id"])
        status = str((r or {}).get("status") or "")
        if r is None:
            left[i] = "not reported"
        elif status not in STATUSES:
            left[i] = f"status `{status}`: use fixed, refuted or blocked"
        elif status == "fixed" and not landed(str(r.get("commit") or "").strip()):
            left[i] = "reported fixed without a commit"
        elif status == "refuted" and not (_said(r, "reason") and _said(r, "evidence")):
            left[i] = "refuted without a reason and evidence"
        elif status == "blocked" and not _said(r, "reason"):
            left[i] = "blocked without a reason"
    return left


def refutations(todo: list[dict[str, Any]], out: dict[str, Any] | None) -> list[dict[str, str]]:
    """The refuted items as the ledger's `refuted` entries: the next review judges the reason."""
    rows = _rows(out)
    return [
        {"finding": str(t["text"]), "reason": f"{r['reason']} (evidence: {r['evidence']})"}
        for t in todo
        if (r := rows.get(str(t["id"]))) and r.get("status") == "refuted"
        and _said(r, "reason") and _said(r, "evidence")
    ]  # fmt: skip


def blocked(todo: list[dict[str, Any]], out: dict[str, Any] | None) -> dict[str, str]:
    rows = _rows(out)
    return {
        str(t["id"]): str(r["reason"]).strip()
        for t in todo
        if (r := rows.get(str(t["id"]))) and r.get("status") == "blocked" and _said(r, "reason")
    }


def merge(first: dict[str, Any] | None, last: dict[str, Any] | None) -> dict[str, Any]:
    """Two passes of one round as one answer: the later row of an id wins, commits add up."""
    last = dict(last or {})
    rows = {**_rows(first), **_rows(last)}
    commits = [*((first or {}).get("commits") or []), *(last.get("commits") or [])]
    return {**last, "report": list(rows.values()), "commits": list(dict.fromkeys(commits))}


def claims_blocked(out: dict[str, Any] | None) -> bool:
    """The builder's answer says it is blocked: its status, or a report row of any item."""
    return (out or {}).get("status") == "blocked" or any(
        r.get("status") == "blocked" for r in _rows(out).values()
    )
