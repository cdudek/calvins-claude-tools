"""The edges of a flow, and its Mermaid rendering."""

from __future__ import annotations

import re
from dataclasses import dataclass

from factory_engine.schema import CONTINUING_EXITS, RESERVED, SKIPPED, Flow, StepDef


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    label: str
    style: str = "route"  # route | exhausted | skip | continue


def edges(flow: Flow, defs: dict[str, StepDef]) -> list[Edge]:
    out: list[Edge] = []
    for s in flow.steps:
        sd = defs.get(s.uses)
        proceed = s.next.get(sd.proceed_outcome or "") if sd else None
        out += [Edge(s.id, target, outcome) for outcome, target in s.next.items()]
        out += [Edge(s.id, m, "parallel") for m in s.parallel or []]
        if s.on_exhausted:
            out.append(Edge(s.id, s.on_exhausted, "exhausted", "exhausted"))
        if s.skip_unless and SKIPPED not in s.next and proceed:
            out.append(Edge(s.id, proceed, SKIPPED, "skip"))
        used = {e.dst for e in out if e.src == s.id}
        if proceed and used & set(CONTINUING_EXITS):
            out.append(Edge(s.id, proceed, "then", "continue"))
    return out


def _node(name: str) -> str:
    return re.sub(r"\W", "_", name) if name not in RESERVED else "x_" + re.sub(r"\W", "_", name)


def mermaid(flow: Flow, defs: dict[str, StepDef]) -> str:
    lines = ["flowchart TD", f"  start((start)) --> {_node(flow.entry)}"]
    for s in flow.steps:
        lines.append(f'  {_node(s.id)}["{s.id}<br/>{s.uses or "parallel"}"]')
    es = edges(flow, defs)
    for name in sorted({e.dst for e in es if e.dst in RESERVED}):
        lines.append(f"  {_node(name)}([{name}])")
    for e in es:
        arrow = "-->" if e.style in ("route", "continue") else "-.->"
        lines.append(f"  {_node(e.src)} {arrow}|{e.label}| {_node(e.dst)}")
    return "\n".join(lines) + "\n"
