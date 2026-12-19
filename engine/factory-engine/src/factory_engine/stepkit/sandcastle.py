"""The sandcastle report of `factory fuzz` (factory 2.5.0): findings of any source (Bombadil's UI
fuzz, the fuzzing agent) become fingerprinted items, a history tells NEW from PRE-EXISTING and
FIXED, and only NEW items file an issue. Code decides everything here; nothing is scored.

    .factory/fuzz/findings.json: {"findings": {"<fingerprint>": {"title", "property", "path",
        "severity", "source", "status": "open" | "fixed", "first_seen": {"sha", "date"},
        "last_seen": {"sha", "date"}, "issue": "<tracker id>" | null}}}

Bounds: a fingerprint drops the stack, digits, hex ids, UUIDs, timestamps, the origin and quoted
values (an echoed input) from the message and keeps the route's literal segments and the HTTP
status class, so one bug seen 40 times, on two ports or with two inputs is one item, and a 404 and
a 503 on one page are two. The issue dedupe reads the issue the history names, else searches the
tracker's open issues for the `fuzz-fingerprint: <id>` line. A finding stays NEW (pending) until
its issue id is confirmed, so a failed filing is retried.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from factory_engine.trackers import Tracker, TrackerError
from factory_engine.trackers.port import IssueNotFound

FILE = "findings.json"
LINE = "fuzz-fingerprint:"
REPO_LINE = "fuzz-repo:"  # which repository an issue is for (a tracker team holds many)
SEVERITIES = ("high", "medium", "low")
_STACK = re.compile(r"(?:\\n|\n)\s*at\s.*$", re.S)  # a stack: file hashes and positions per build
_STATUS = re.compile(r"responseStatus = ([1-5])\d\d")  # kept as its class: 404 is not 503
_ROUTE_ID = re.compile(
    r"\d+|[0-9a-f]{8,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
)
_NOISE = [
    (re.compile(r"https?://[^/\s'\")]+"), ""),  # the run-specific origin
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), ""),
    (re.compile(r"(?<!reading )(?<!setting )([\"'`])[^\"'`\n]{1,80}\1"), ""),  # echoed input
    (re.compile(r"\d{4}-\d\d-\d\d[T ][\d:.]+Z?"), ""),  # timestamps
    (re.compile(r"\b[0-9a-f]{8,}\b", re.I), ""),  # hex ids, hashes
    (re.compile(r"\d+"), ""),
    (re.compile(r"\s+"), " "),
]


def normalise(text: str) -> str:
    text = text.replace('\\"', '"')  # a value shown as JSON has its quotes escaped
    text = _STATUS.sub(
        lambda m: f"responseStatus = class {'abcde'[int(m[1]) - 1]}", _STACK.sub("", text)
    )
    for rx, sub in _NOISE:
        text = rx.sub(sub, text)
    return text.strip().lower()[:300]


def route(path: str) -> str:
    """The page path without query; an id segment (digits, hex, UUID) is `:id`, any other segment
    stays as written (`/v1/help` is not `/v2/help`)."""
    parts = path.split("?")[0].split("/")
    return "/".join(":id" if _ROUTE_ID.fullmatch(p) else p.lower() for p in parts)


def fingerprint(prop: str, path: str, message: str) -> str:
    """12 hex chars of property + route + the normalised message."""
    key = "\0".join([prop, route(path), normalise(message)])
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def severity(prop: str, detail: str) -> str:
    status = re.search(r"responseStatus = (\d+)", detail)
    if prop == "noHttpErrorCodes":
        return "high" if status and int(status.group(1)) >= 500 else "medium"
    return {"noUncaughtExceptions": "high", "noUnhandledPromiseRejections": "medium",
            "noHorizontalOverflow": "low"}.get(prop, "medium")  # fmt: skip


def from_trace(
    rows: list[dict[str, Any]], trace: str = "", width: int | None = None
) -> list[dict[str, Any]]:
    """`bombadil.violations` rows into findings {property, path, condition, first_seen_action_index,
    trace}, plus `detail` and the viewport `width` the run had."""
    return [{"property": r["property"], "path": r["path"], "condition": r["condition"],
             "detail": r["detail"], "first_seen_action_index": r["index"], "trace": trace,
             "source": "ui", **({"width": width} if width else {})} for r in rows]  # fmt: skip


def group(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One item per fingerprint with `count` and the lowest action index; the order is the
    first appearance. A finding may carry its own `title`, `severity` and `fingerprint`."""
    items: dict[str, dict[str, Any]] = {}
    for f in findings:
        prop, path = str(f.get("property") or "?"), str(f.get("path") or "")
        fp = str(f.get("fingerprint") or "") or fingerprint(
            prop, path, f"{f.get('condition', '')} {f.get('detail', '')}"
        )
        if fp in items:
            items[fp]["count"] += 1
            if f.get("width"):
                items[fp]["widths"] = sorted({*items[fp]["widths"], f["width"]})
            idx, had = f.get("first_seen_action_index"), items[fp]["first_seen_action_index"]
            if isinstance(idx, int) and (not isinstance(had, int) or idx < had):
                items[fp]["first_seen_action_index"] = idx
                items[fp]["trace"] = f.get("trace", "")  # the index belongs to this trace
            continue
        wide = [f["width"]] if f.get("width") else []
        items[fp] = {**f, "fingerprint": fp, "count": 1, "widths": wide,
                     "severity": f.get("severity")
                     or severity(prop, str(f.get("detail") or "")),
                     "title": f.get("title") or f"{prop} on {path or '/'}"}  # fmt: skip
    return list(items.values())


def load(folder: Path) -> dict[str, dict[str, Any]]:
    try:
        doc = json.loads((folder / FILE).read_text())
    except (OSError, ValueError):
        return {}
    got = doc.get("findings") if isinstance(doc, dict) else None
    return {k: v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}


def covers(seen: set[str], item: dict[str, Any]) -> bool:
    """Did a run that visited `seen` (`<path>@<width>` keys, or an agent's `agent:<feature>`) look
    where `item` was found: its page at every width it was seen at (any width when it has none)."""
    key = item.get("path") or item.get("property")
    widths = item.get("widths") or []
    if not item.get("path"):
        return key in seen
    return all(f"{key}@{w}" in seen for w in widths) if widths else any(
        k.startswith(f"{key}@") for k in seen)  # fmt: skip


def update(
    history: dict[str, dict[str, Any]], items: list[dict[str, Any]], sha: str, date: str,
    sources: set[str], base: set[str] | None = None, covered: dict[str, set[str]] | None = None,
    defer: set[str] = frozenset(),  # type: ignore[assignment]
    base_covered: dict[str, set[str]] | None = None,
) -> dict[str, list[dict[str, Any]]]:  # fmt: skip
    """Fold this run into `history` (in place) and return {"new", "pre-existing", "fixed",
    "deferred"}. NEW: not in the history, fixed before and back, or still `pending` (its issue was
    never confirmed), and, when `base` (the fingerprints of a valid run on the base ref) is given,
    absent there AND on a page the base run looked at (`base_covered`, at every width the item
    was seen at). DEFERRED: a would-be NEW item of a source in `defer` (no valid base run), or one
    the base run did not look at: not recorded, so it is classified once the comparison exists.
    FIXED: open in the history, of a source that ran now, not seen, and (when `covered` says what
    each source exercised) on a page, at every width, or a feature this run exercised. Entries of
    a source that did not run (or was invalid) are never touched."""
    seen = {i["fingerprint"] for i in items}
    out: dict[str, list[dict[str, Any]]] = {"new": [], "pre-existing": [], "fixed": [],
                                            "deferred": []}  # fmt: skip
    here = {"sha": sha, "date": date}
    for i in items:
        old = history.get(i["fingerprint"])
        src = i.get("source", "ui")
        was = bool(old) and old["status"] == "open" and not old.get("pending")
        known = was or (base is not None and i["fingerprint"] in base)
        unseen = base_covered is not None and not covers(base_covered.get(src, set()), i)
        if not known and (src in defer or (base is not None and unseen)):
            out["deferred"].append(i)
            continue
        out["pre-existing" if known else "new"].append(i)
        widths = sorted({*(old or {}).get("widths", []), *i.get("widths", [])})
        history[i["fingerprint"]] = {
            "title": i["title"], "property": i["property"], "path": i["path"],
            "severity": i["severity"], "source": src, "status": "open", "widths": widths,
            "first_seen": old["first_seen"] if old and "first_seen" in old else here,
            "last_seen": here, "issue": (old or {}).get("issue"), "pending": not known,
            **({"ready_pending": True} if (old or {}).get("ready_pending") else {}),
        }  # fmt: skip
    for fp, h in history.items():
        src = h.get("source", "ui")
        if fp in seen or h.get("status") != "open" or src not in sources:
            continue
        if covered is not None and not covers(covered.get(src, set()), h):
            continue  # its page or feature was not exercised: it is neither seen nor gone
        h["status"], h["fixed"] = "fixed", here
        out["fixed"].append({"fingerprint": fp, **h})
    return out


def _rank(i: dict[str, Any]) -> tuple[int, int]:
    return SEVERITIES.index(i["severity"]) if i["severity"] in SEVERITIES else 1, -i.get("count", 0)


def _item(i: dict[str, Any]) -> list[str]:
    seen = f"{i['count']}x" if i.get("count") else "earlier"
    at = i.get("first_seen_action_index")
    return [
        f"### [{i['severity']}] {i['title']} ({seen})", "",
        f"- **Fingerprint:** `{i['fingerprint']}`",
        *([f"- **Condition:** `{' '.join(str(i['condition']).split())}`"]
          if i.get("condition") else []),
        *([f"- **Detail:** {i['detail']}"] if i.get("detail") else []),
        *([f"- **First seen:** action {at}" + (f", trace `{i['trace']}`" if i.get("trace") else "")]
          if at is not None else []),
        "",
    ]  # fmt: skip


def report(
    head: dict[str, Any], buckets: dict[str, list[dict[str, Any]]], notes: list[str],
    extra: str = "",
) -> str:  # fmt: skip
    """The markdown report: header, counts per bucket and severity, then one item per bug (NEW
    first, each bucket worst first)."""
    lines = [
        f"# Fuzz {head['ref']} ({head['sha'][:12]})", "",
        f"- **Ref:** {head['ref']} ({head['sha'][:12]})", f"- **Minutes:** {head['minutes']}",
        f"- **URLs:** {', '.join(head.get('urls') or []) or '-'}",
        *([f"- **Base:** {head['base']}"] if head.get("base") else []), "",
        "## Summary", "", "| Bucket | High | Medium | Low | Total |", "|---|---|---|---|---|",
    ]  # fmt: skip
    names = ("new", "pre-existing", "fixed", *(["deferred"] if buckets.get("deferred") else []))
    for name in names:
        n = Counter(i.get("severity") for i in buckets[name])
        row = [str(n[s]) for s in SEVERITIES]
        lines.append(f"| {name.upper()} | {' | '.join(row)} | {len(buckets[name])} |")
    lines.append("")
    for name in names:
        lines += [f"## {name.upper()} ({len(buckets[name])})", ""]
        for i in sorted(buckets[name], key=_rank):
            lines += _item(i)
    if notes:
        lines += ["## Invalid", "", *[f"- {n}" for n in notes], ""]
    return "\n".join(lines) + (f"\n{extra}" if extra else "")


def file_issues(
    tracker: Tracker, history: dict[str, dict[str, Any]], new: list[dict[str, Any]],
    body: Any, title: Any, scope: str = "",
) -> tuple[list[str], list[str]]:  # fmt: skip
    """(filed lines, problems): one issue per NEW item, unless an open issue of this repository
    (`scope`) already carries its `fuzz-fingerprint:` line (the one the history names, else one the
    tracker's search finds). The id is kept in the history and the item stops being pending. A
    lookup that fails files nothing and the item stays pending for the next run; an issue made but
    not set `ready` is kept with `ready_pending`, and the next run sets it."""
    filed, problems = [], []
    for i in new:
        fp = i["fingerprint"]
        h = history[fp]
        try:
            have = _existing(tracker, h.get("issue"), fp, scope)
            made = have or tracker.create(title(i), body(i))
            h["issue"] = made
            if not have or h.get("ready_pending"):
                h["ready_pending"] = True
                tracker.set_state(made, "ready")  # the build path (`factory watch`) picks it up
                h.pop("ready_pending")
        except TrackerError as e:
            problems.append(f"could not file `{i['title']}`: {e}")
            continue
        h["pending"] = False
        if not have:
            filed.append(f"filed {made}: {i['title']}")
    return filed, problems


def _existing(tracker: Tracker, issue: Any, fp: str, scope: str = "") -> str | None:
    """The id of an open issue of this repository that carries the fingerprint line; None when
    there is none. A failed lookup raises TrackerError (never read as "none")."""
    line, mine = f"{LINE} {fp}", f"{REPO_LINE} {scope}"
    if issue:
        try:
            got = tracker.get(str(issue))
        except IssueNotFound:
            pass
        else:
            if not got.closed and line in got.body:
                return str(issue)
    found = (g for g in tracker.find_open(line) if line in g.body and not g.closed)
    return next((g.id for g in found if not scope or mine in g.body), None)


class FuzzBusy(Exception):
    """Another `factory fuzz` of this repository is running."""


@contextmanager
def locked(folder: Path) -> Iterator[None]:
    """One fuzz per repository at a time (an advisory lock the OS drops when the process ends)."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise FuzzBusy(f"another fuzz is running in {folder}; wait for it to finish") from None
        yield


def save(folder: Path, history: dict[str, dict[str, Any]]) -> None:
    """Write the history merged with what is on disk (an entry this run never touched is kept),
    through a temporary file so a reader never sees half of it."""
    folder.mkdir(parents=True, exist_ok=True)
    history.update({fp: h for fp, h in load(folder).items() if fp not in history})
    tmp = folder / f"{FILE}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps({"findings": history}, indent=1))
    tmp.replace(folder / FILE)
