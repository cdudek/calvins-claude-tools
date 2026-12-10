"""`factory validate | graph | walk`. Exit code 2 means the flow is invalid."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from factory_engine.executor import walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.graph import mermaid
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs, resolve_flow_path
from factory_engine.schema import SchemaError, StepDef
from factory_engine.validator import validate_file


def _defs(extra: list[str]) -> dict[str, StepDef]:
    return load_stepdefs(SHIPPED / "steps", *(Path(d) for d in extra))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="factory")
    ap.add_argument("--steps", action="append", default=[], metavar="DIR",
                    help="extra step definition directory (repeatable)")  # fmt: skip
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="check flows").add_argument("flows", nargs="+")
    sub.add_parser("graph", help="print a Mermaid flowchart").add_argument("flow")
    w = sub.add_parser("walk", help="run a flow against scripted outcomes")
    w.add_argument("flow")
    w.add_argument("--script", required=True, help="YAML with `outcomes` per step and a `plan`")
    args = ap.parse_args(argv)

    try:
        defs = _defs(args.steps)
        if args.cmd == "validate":
            bad = False
            for ref in args.flows:
                path = resolve_flow_path(ref)
                problems = validate_file(path, defs)
                bad |= bool(problems)
                print(*problems, sep="\n") if problems else print(f"{path}: ok")
            return 2 if bad else 0

        path = resolve_flow_path(args.flow)
        if args.cmd == "graph":
            print(mermaid(load_merged(path)[0], defs), end="")
            return 0

        problems = validate_file(path, defs)
        if problems:
            print(*problems, sep="\n", file=sys.stderr)
            return 2
        ports, plan = ScriptedPorts.from_file(Path(args.script))
        rec, trail = walk(load_merged(path)[0], defs, ports.ports, plan)
        print(" > ".join(trail), "->", rec.status)
        if rec.reason and rec.status != "done":
            print(f"{rec.status}: {rec.reason}")
        for item in rec.items:
            print(f"item: {item['step']}: {item['reason']}")
        return 0 if rec.status == "done" else 1
    except (SchemaError, LookupError) as e:
        print(f"{e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
