"""ui-check: the code decision on the per-state measurements (`uimeasure.py`), after the hidden
tests pass (factory 2.4.0). A ratchet against the base: the base commit's app was measured at the
same states while the hidden tests were checked on it (`uicheck.base_dir`).

- A state the base also has fails only on what the candidate made worse: a width that overflows
  where the base did not, an axe rule the base did not break, an uncaught exception the base did
  not raise. More elements of a rule the base already broke are reported, never blocking.
- A state the base lacks fails only on horizontal overflow or an uncaught exception (its axe
  violations are reported, never blocking), and only when the base run COMPLETED (`base.json`: the
  app started and every test got a verdict): then the base shows the state is absent. When the base
  could not be measured, a state it lacks is flagged for sampling and never blocks.
- A measurement that could not be made (None, or a width not measured on one side) decides nothing
  and is flagged for sampling.
- Only measurements stamped with the commit being checked count: a picture of an older candidate
  is never this candidate's verdict.

A failure is a failed check: the builder gets one fix turn with the public lines below, then the
run goes on and the PR names what is left. Code decides; no agent scores.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_engine import holdouts
from factory_engine.stepkit import proof, shots, uimeasure
from factory_engine.stepkit.kit import Kit, inputs, result
from factory_engine.stepkit.simple import status_eval


def base_dir(cwd: Path, slug: str) -> Path:
    """Where the base commit's measurements live: beside the change's private store, never in the
    repo (the base run happens while the hidden tests are written)."""
    return holdouts.store_dir(cwd, slug).with_name(f"{slug}-ui-base")


MANIFEST = "base.json"


def base_manifest(folder: Path) -> dict[str, Any]:
    """What the base run says about itself: `sha`, `completed`, `tests` (id -> ok | unavailable);
    {} when it left none (the base was not measured)."""
    try:
        doc = json.loads((folder / MANIFEST).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def write_manifest(folder: Path, sha: str, started: bool, tests: dict[str, str]) -> None:
    """`completed` only when the app started and every test of the base run gave a verdict (a
    pass, or a failure with an observation): a test that errored or timed out may have been on its
    way to a state the base has."""
    done = started and all(v == "ok" for v in tests.values())
    (folder / MANIFEST).write_text(json.dumps(
        {"sha": sha, "started": started, "completed": done, "tests": tests}))  # fmt: skip


def _nodes(axe: Any) -> dict[str, int]:
    return {v["id"]: v["nodes"] for v in uimeasure.clean_axe(axe) or []}


def judge(
    candidate: dict[str, dict[str, Any]],
    base: dict[str, dict[str, Any]],
    base_complete: bool = True,
) -> tuple[list[str], list[str]]:
    """(failures, reported): public lines naming the state and what is wrong, and what is only
    for sampling (the axe violations of new states, an uncomparable base)."""
    failures: list[str] = []
    reported: list[str] = []
    for name, now in sorted(candidate.items()):
        old = base.get(name)
        now = uimeasure.sanitize(now)
        over = {w: bad for w, bad in (now.get("overflow") or {}).items() if bad}
        raised = [str(e) for e in now.get("exceptions") or []]
        axe = _nodes(now.get("axe"))
        if old is None and not base_complete:
            found = (
                [f"overflow at {w} px" for w in over]
                + [f"{len(raised)} uncaught exception"] * bool(raised)
                + [f"{sum(axe.values())} accessibility violations"] * bool(axe)
            )
            if found:
                reported.append(
                    f"UI state {name}: the base was not measured, so it is not known whether this "
                    f"state is new; flagged for sampling ({', '.join(found)})"
                )
            continue
        if old is None:
            failures += [f"UI state {name}: horizontal overflow at {w} px" for w in over]
            failures += [f"UI state {name}: uncaught exception: {e}" for e in raised]
            if axe:
                reported.append(
                    f"UI state {name}: {sum(axe.values())} accessibility violations "
                    f"({', '.join(sorted(axe))}); a new state, not blocking"
                )
            continue
        now, old = uimeasure.sanitize(now), uimeasure.sanitize(old)
        before = old.get("overflow") or {}
        failures += [
            f"UI state {name}: new horizontal overflow at {w} px"
            for w in over
            if w in before and not before[w]
        ]
        if old.get("exceptions") is not None:
            seen = {str(e) for e in old["exceptions"]}
            failures += [
                f"UI state {name}: new uncaught exception: {e}" for e in raised if e not in seen
            ]
        if old.get("axe") is not None:
            was = _nodes(old["axe"])
            failures += [
                f"UI state {name}: new accessibility violation {rule} "
                f"({n} elements, the base had 0)"
                for rule, n in sorted(axe.items())
                if rule not in was
            ]
            # more elements of a rule the base already broke: repeated rows or other fixture
            # counts, the same nodes cannot be matched, so it is reported, never blocking
            reported += [
                f"UI state {name}: accessibility rule {rule} on {n} elements, the base had "
                f"{was[rule]}; not blocking"
                for rule, n in sorted(axe.items())
                if rule in was and n > was[rule]
            ]
    return failures, reported


def run_check(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    slug = str((ins.get("change") or {}).get("slug") or "")
    if not slug:
        return result(
            output={"status": "clean", "states": 0, "failures": [], "flagged": []},
            log="no change folder",
        )
    code = kit.change.code_sha("HEAD", kit.cwd)
    root = proof.evidence_dir(kit.cwd, slug) / "shots"
    here = shots.key(code)
    found = uimeasure.load(root / here)
    now = {n: d for n, d in found.items() if str(d.get("sha") or "") == str(code or "")}
    base = uimeasure.load(base_dir(kit.cwd, slug))
    man = base_manifest(base_dir(kit.cwd, slug))
    complete = man.get("completed") is True
    failures, reported = judge(now, base, complete)
    earlier = {
        n for f in root.glob("*") if f.is_dir() and f.name != here for n in uimeasure.load(f)
    }
    reported += [
        f"UI state {n}: measured on an earlier commit, not on this one; flagged for sampling"
        for n in sorted((earlier | set(found)) - set(now))
    ]
    reported += [
        f"UI state {n}: not measured ({d.get('skipped') or 'the driver gave no measurement'}); "
        "flagged for sampling"
        for n, d in sorted(now.items())
        if d["axe"] is None and d["exceptions"] is None and not d["overflow"]
    ]
    out = {
        "status": "failed" if failures else "clean",
        "states": len(now),
        "baseStates": len(base),
        "baseSha": man.get("sha"),
        "baseComplete": complete,
        "failures": failures,
        "flagged": reported,
        "sha": code,
        "feedback": "\n".join(f"- {f}" for f in failures),
        "note": "; ".join(failures),
    }
    return result(output=out, log=out["note"] or f"{len(now)} UI state(s) hold against the base")


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("clean", "failed"), "clean")
