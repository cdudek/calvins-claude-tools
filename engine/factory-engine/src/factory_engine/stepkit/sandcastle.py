"""The sandcastle report of `factory fuzz` (factory 2.5.0): findings of any source (Bombadil's UI
fuzz, the fuzzing agent) become fingerprinted items, a history tells NEW from PRE-EXISTING and
FIXED, and only NEW items file an issue. Code decides everything here; nothing is scored.

    .factory/fuzz/findings.json: {"findings": {"<fingerprint>": {"title", "property", "path",
        "severity", "source", "status": "open" | "fixed", "first_seen": {"sha", "date"},
        "last_seen": {"sha", "date"}, "issue": "<tracker id>" | null}}}

Bounds: a fingerprint drops digits, hex ids, timestamps and the origin from the message, so one
bug seen 40 times or on two ports is one item. The issue dedupe reads the body of the issue the
history names (`fuzz-fingerprint: <id>` line, still open): without that history a bug is filed
again, the one case this cannot see.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from factory_engine.trackers import Tracker, TrackerError

FILE = "findings.json"
LINE = "fuzz-fingerprint:"
SEVERITIES = ("high", "medium", "low")
_NOISE = [
    (re.compile(r"https?://[^/\s'\")]+"), ""),  # the run-specific origin
    (re.compile(r"\d{4}-\d\d-\d\d[T ][\d:.]+Z?"), ""),  # timestamps
    (re.compile(r"\b[0-9a-f]{8,}\b", re.I), ""),  # hex ids, hashes
    (re.compile(r"\d+"), ""),
    (re.compile(r"\s+"), " "),
]


def normalise(text: str) -> str:
    for rx, sub in _NOISE:
        text = rx.sub(sub, text)
    return text.strip().lower()[:300]


def fingerprint(prop: str, path: str, message: str) -> str:
    """12 hex chars of property + page path (no query) + the normalised message."""
    key = "\0".join([prop, normalise(path.split("?")[0]), normalise(message)])
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def severity(prop: str, detail: str) -> str:
    status = re.search(r"responseStatus = (\d+)", detail)
    if prop == "noHttpErrorCodes":
        return "high" if status and int(status.group(1)) >= 500 else "medium"
    return {"noUncaughtExceptions": "high", "noUnhandledPromiseRejections": "medium",
            "noHorizontalOverflow": "low"}.get(prop, "medium")  # fmt: skip


def from_trace(rows: list[dict[str, Any]], trace: str = "") -> list[dict[str, Any]]:
    """`bombadil.violations` rows into findings {property, path, condition, first_seen_action_index,
    trace}, plus `detail`."""
    return [{"property": r["property"], "path": r["path"], "condition": r["condition"],
             "detail": r["detail"], "first_seen_action_index": r["index"], "trace": trace,
             "source": "ui"} for r in rows]  # fmt: skip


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
            idx, had = f.get("first_seen_action_index"), items[fp]["first_seen_action_index"]
            if isinstance(idx, int) and (not isinstance(had, int) or idx < had):
                items[fp]["first_seen_action_index"] = idx
            continue
        items[fp] = {**f, "fingerprint": fp, "count": 1, "severity": f.get("severity")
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


def update(
    history: dict[str, dict[str, Any]], items: list[dict[str, Any]], sha: str, date: str,
    sources: set[str], base: set[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:  # fmt: skip
    """Fold this run into `history` (in place) and return {"new", "pre-existing", "fixed"}.
    NEW: not in the history (or fixed before and back), and, when `base` (the fingerprints of a run
    on the base ref) is given, absent there. FIXED: open in the history, of a source that ran now,
    and not seen. Entries of a source that did not run (or was invalid) are never touched."""
    seen = {i["fingerprint"] for i in items}
    out: dict[str, list[dict[str, Any]]] = {"new": [], "pre-existing": [], "fixed": []}
    here = {"sha": sha, "date": date}
    for i in items:
        old = history.get(i["fingerprint"])
        was = bool(old) and old["status"] == "open"
        bucket = "pre-existing" if was or (base is not None and i["fingerprint"] in base) else "new"
        out[bucket].append(i)
        history[i["fingerprint"]] = {
            "title": i["title"], "property": i["property"], "path": i["path"],
            "severity": i["severity"], "source": i.get("source", "ui"), "status": "open",
            "first_seen": old["first_seen"] if was and "first_seen" in old else here,
            "last_seen": here, "issue": (old or {}).get("issue"),
        }  # fmt: skip
    for fp, h in history.items():
        if fp not in seen and h.get("status") == "open" and h.get("source", "ui") in sources:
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
    for name in ("new", "pre-existing", "fixed"):
        n = Counter(i.get("severity") for i in buckets[name])
        row = [str(n[s]) for s in SEVERITIES]
        lines.append(f"| {name.upper()} | {' | '.join(row)} | {len(buckets[name])} |")
    lines.append("")
    for name in ("new", "pre-existing", "fixed"):
        lines += [f"## {name.upper()} ({len(buckets[name])})", ""]
        for i in sorted(buckets[name], key=_rank):
            lines += _item(i)
    if notes:
        lines += ["## Invalid", "", *[f"- {n}" for n in notes], ""]
    return "\n".join(lines) + (f"\n{extra}" if extra else "")


def file_issues(
    tracker: Tracker, history: dict[str, dict[str, Any]], new: list[dict[str, Any]],
    body: Any, title: Any,
) -> tuple[list[str], list[str]]:  # fmt: skip
    """(filed lines, problems): one issue per NEW item, unless the issue the history names for its
    fingerprint is still open and carries the `fuzz-fingerprint:` line. The id is kept in the
    history."""
    filed, problems = [], []
    for i in new:
        fp = i["fingerprint"]
        if _open_issue(tracker, history.get(fp, {}).get("issue"), fp):
            continue
        try:
            made = tracker.create(title(i), body(i))
            tracker.set_state(made, "ready")  # the build path (`factory watch`) picks up ready
        except TrackerError as e:
            problems.append(f"could not file `{i['title']}`: {e}")
            continue
        history[fp]["issue"] = made
        filed.append(f"filed {made}: {i['title']}")
    return filed, problems


def _open_issue(tracker: Tracker, issue: Any, fp: str) -> bool:
    if not issue:
        return False
    try:
        got = tracker.get(str(issue))
    except TrackerError:
        return False
    return not got.closed and f"{LINE} {fp}" in got.body
