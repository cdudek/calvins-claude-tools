"""risk-tier (L3): measure the diff against the milestone's base, then let `factory_engine.risk`
decide. The measuring is the only part that touches git; a diff that cannot be read is tier high."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_engine import risk
from factory_engine.config import load_risk
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result
from factory_engine.stepkit.simple import status_eval


def base_ref(kit: Kit, ins: dict[str, Any]) -> str | None:
    """The first ref of: the change's integration ref, the base branch, origin's base."""
    ship = dict(ins.get("shipping") or {})
    slug = str((ins.get("change") or {}).get("slug", ""))
    base = str(ship.get("base") or "main")
    refs = ([f"refs/factory/{slug}/integration"] if ship.get("integration") else []) + [
        base, f"origin/{base}",
    ]  # fmt: skip
    for ref in refs:
        if kit.shell.run(["git", "rev-parse", "--verify", "--quiet", ref], kit.cwd)[0] == 0:
            return ref
    return None


def measure(kit: Kit, ins: dict[str, Any]) -> tuple[int, int, list[str], str]:
    """(lines, files, paths, why-unmeasured) of base...HEAD, without the paths a run writes."""
    ref = base_ref(kit, ins)
    if ref is None:
        return 0, 0, [], "no base ref found"
    code, out = kit.shell.run(["git", "diff", "--numstat", f"{ref}...HEAD"], kit.cwd)
    if code != 0:
        return 0, 0, [], f"git diff against {ref} failed"
    lines, paths = 0, []
    for row in out.splitlines():
        parts = row.split("\t")
        if len(parts) != 3 or risk.is_run_path(parts[2]):
            continue
        # a binary file counts as one line, so it is never size zero
        lines += sum(int(p) if p.isdigit() else 0 for p in parts[:2]) or 1
        paths.append(parts[2])
    return lines, len(paths), paths, ""


def risk_run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins, m = inputs(doc), milestone_of(doc)
    repo = Path(getattr(kit.change, "repo", kit.cwd))
    lines, files, paths, unmeasured = measure(kit, ins)
    protected = tuple(g for g in ins.get("protected") or [] if isinstance(g, str))
    tiers = {k: str((v or {}).get("tier")) for k, v in dict(ins.get("tiers") or {}).items()}
    sig = risk.Signals(
        risky=bool(m.get("risky")), guards=bool(m.get("guards")), lines=lines, files=files,
        paths=tuple(paths), protected=protected,
        history=risk.history_count(kit.change.records(), paths), unmeasured=unmeasured,
        others={k: t for k, t in tiers.items() if t in ("normal", "high")},
    )  # fmt: skip
    out = risk.decide(sig, load_risk(repo))
    return result(output=out, log=f"tier {out['tier']}: " + "; ".join(out["why"]))


def risk_eval(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("tiered",), "tiered")
