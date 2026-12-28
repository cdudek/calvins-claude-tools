"""UI style snapshots (`factory style`): the board comparison's inputs and answer (req-13) and the
approved baseline in `.factory/ui-baseline/` (req-14b). A snapshot is `<screen>-<state>.style.json`:
`{name, sha, elements: [{index, role, testid, name, text, style: {property: value},
tokens: {property: token}}]}`, as `style.py` collects it (the stored baseline reads `order` and
`styles`, one value per property: its token, else the raw value). Every reader tolerates
missing keys."""

import json
from pathlib import Path
from typing import Any

BASELINE = Path(".factory") / "ui-baseline"
PROPERTIES = ("element", "text", "order", "color", "background", "font", "spacing", "radius")
_FIELDS = ("board", "element", "property", "expected", "actual")


def snapshots(evidence_dir: Path) -> dict[str, dict[str, Any]]:
    """Every `*.style.json` of the evidence folder by name; an unreadable file is skipped."""
    out: dict[str, dict[str, Any]] = {}
    for f in sorted(Path(evidence_dir).glob("*.style.json")):
        try:
            doc = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            out[str(doc.get("name") or f.name.removesuffix(".style.json"))] = doc
    return out


def _elements(snap: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in snap.get("elements") or [] if isinstance(e, dict)]


def _styles(e: dict[str, Any]) -> dict[str, Any]:
    """The element's properties, each as its token when it maps to one, else the raw value."""
    tokens = e.get("tokens") or {}
    return {p: tokens.get(p) or v for p, v in sorted((e.get("style") or {}).items())}


def _view(e: dict[str, Any]) -> dict[str, Any]:
    return {"role": e.get("role"), "name": e.get("name"), "text": e.get("text"),
            "order": e.get("index"), "styles": _styles(e)}  # fmt: skip


def normalized(snap: dict[str, Any]) -> dict[str, Any]:
    """The stable form of a snapshot: no sha, no findings, only what a person approves."""
    return {"name": snap.get("name"), "elements": [_view(e) for e in _elements(snap)]}


def trimmed(snap: dict[str, Any]) -> dict[str, Any]:
    """The snapshot as the board comparison reads it: elements only, tokens beside values."""
    return normalized(snap)


def style_for(evidence_dir: Path, screen: str, state: str) -> dict[str, Any] | None:
    """The trimmed snapshot of one screen and state, or None when `factory style` made none."""
    snap = snapshots(evidence_dir).get(f"{screen}-{state}")
    return trimmed(snap) if snap else None


def with_styles(boards: list[dict[str, Any]], evidence_dir: Path) -> list[dict[str, Any]]:
    """Each board gains `style`, the snapshot of its screen and state (or None)."""
    return [{**b, "style": style_for(evidence_dir, str(b.get("screen")), str(b.get("state")))}
            for b in boards]  # fmt: skip


def write_baseline(checkout: Path, snaps: dict[str, dict[str, Any]]) -> list[str]:
    """Write `.factory/ui-baseline/<name>.style.json` for every snapshot; byte-stable, so an
    unchanged UI rewrites identical files. Returns the paths written, relative to the checkout."""
    out = []
    for name, snap in sorted(snaps.items()):
        rel = BASELINE / f"{name}.style.json"
        (checkout / rel).parent.mkdir(parents=True, exist_ok=True)
        (checkout / rel).write_text(json.dumps(normalized(snap), indent=2, sort_keys=True) + "\n")
        out.append(str(rel))
    return out


def _keyed(snap: dict[str, Any]) -> dict[str, dict[str, Any]]:
    seen: dict[str, int] = {}
    out = {}
    for e in snap.get("elements") or []:
        base = f"{e.get('role')} {e.get('name')!r}"
        seen[base] = seen.get(base, 0) + 1
        out[base if seen[base] == 1 else f"{base} #{seen[base]}"] = e
    return out


def diff(checkout: Path, snaps: dict[str, dict[str, Any]], named_screens: set[str]) -> list[str]:
    """Findings for every snapshot that differs from its approved baseline, except for screens the
    change's requirements name: `<name>: <element> <property> <old> -> <new>`."""
    out = []
    for name, snap in sorted(snaps.items()):
        file = checkout / BASELINE / f"{name}.style.json"
        if name.rsplit("-", 1)[0] in named_screens or not file.is_file():
            continue
        try:
            old, new = _keyed(json.loads(file.read_text())), _keyed(normalized(snap))
        except (OSError, ValueError):
            continue
        for el in old.keys() - new.keys():
            out.append(f"{name}: {el} element present -> removed")
        for el in new.keys() - old.keys():
            out.append(f"{name}: {el} element absent -> added")
        for el in (k for k in new if k in old):
            a, b = old[el], new[el]
            for p in ("text", "order"):
                if a.get(p) != b.get(p):
                    out.append(f"{name}: {el} {p} {a.get(p)!r} -> {b.get(p)!r}")
            sa, sb = a.get("styles") or {}, b.get("styles") or {}
            out += [f"{name}: {el} {p} {sa.get(p)} -> {sb.get(p)}"
                    for p in sorted(sa.keys() | sb.keys()) if sa.get(p) != sb.get(p)]  # fmt: skip
    return out


def deviation_problems(report: dict[str, Any]) -> list[str]:
    """Problems in the verifier's typed `deviations` (absent is fine): refuse the report once."""
    devs = report.get("deviations")
    if devs is None:
        return []
    if not isinstance(devs, list):
        return ["deviations is not a list"]
    out = []
    for i, d in enumerate(devs):
        if not isinstance(d, dict) or any(
            not isinstance(d.get(k), str) or not d[k] for k in _FIELDS
        ):
            out.append(f"deviation {i} needs non-empty strings for {', '.join(_FIELDS)}")
        elif d["property"] not in PROPERTIES:
            out.append(
                f"deviation {i} property {d['property']!r} is not one of {', '.join(PROPERTIES)}"
            )
    return out


def deviations_record(report: dict[str, Any]) -> dict[str, Any] | None:
    """The ledger record (`kit.change.add`) of a validated report's deviations; None when it
    compared no board. A later record, also an empty one, replaces an earlier one in the gallery."""
    devs = report.get("deviations")
    return None if devs is None else {"t": "deviations", "items": devs}


def gallery_deviations(recs: list[dict[str, Any]]) -> dict[tuple[str, str], list[str]]:
    """From the ledger: the latest `deviations` record as lines per (screen, state), the screen and
    state read from the latest `proof` record's board of the same image path."""

    def last(t: str) -> dict[str, Any]:
        return next((r for r in reversed(recs) if r.get("t") == t), {})

    where = {}
    for b in last("proof").get("boards") or []:
        for key in (b.get("board"), b.get("boardImage")):
            where[str(key)] = (str(b.get("screen")), str(b.get("state")))
    out: dict[tuple[str, str], list[str]] = {}
    for d in last("deviations").get("items") or []:
        key = where.get(str(d.get("board")), ("", ""))
        said = (
            f"{d.get('element')} {d.get('property')}: expected {d.get('expected')}, "
            f"actual {d.get('actual')}"
        )  # the verifier's words, in one cell of a table
        out.setdefault(key, []).append(" ".join(said.split()).replace("|", "\\|"))
    return out
