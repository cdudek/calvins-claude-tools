"""`factory calibrate <slug> --reference PATCH --bad PATCH...`: are a change's hidden tests any
good? Each stored test runs on the base with a reference patch (it must pass) and with each seeded
bad patch (it must fail). Code counts; no model judges. A test that fails the reference is too
strict, one that no bad patch fails shows nothing.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from factory_engine import holdouts
from factory_engine.stepkit import app, hidden


def score(
    ref: dict[str, str], bads: list[dict[str, str]], surface: dict[str, str]
) -> dict[str, Any]:
    """TPR (passes the reference) and TNR (share of bad patches it fails; an ERROR catches
    nothing) per test, their means per surface, and the tests no bad patch fails."""
    tests: dict[str, dict[str, Any]] = {}
    for t, s in surface.items():
        caught = sum(1 for b in bads if b.get(t) == "FAIL")
        tests[t] = {"surface": s, "tpr": 1.0 if ref.get(t) == "PASS" else 0.0,
                    "tnr": caught / len(bads) if bads else 0.0}  # fmt: skip
    surfaces = {
        s: {k: sum(v[k] for v in rows) / len(rows) for k in ("tpr", "tnr")}
        for s in sorted(set(surface.values()))
        for rows in [[v for v in tests.values() if v["surface"] == s]]
    }
    never = [t for t, v in tests.items() if bads and v["tnr"] == 0.0]
    return {"tests": tests, "surfaces": surfaces, "never_fail": never}


def _results(
    repo: Path, base: str, patch: Path, files: list[Path], ins: dict[str, Any]
) -> dict[str, str]:
    """Each test's result on `base` with `patch` applied, in a throwaway checkout."""
    with hidden.checkout(repo, base) as wt:
        if wt is None:
            raise RuntimeError(f"could not check out {base}")
        done = subprocess.run(["git", "-C", str(wt), "apply", str(patch.resolve())],
                              capture_output=True, text=True)  # fmt: skip
        if done.returncode:
            raise RuntimeError(f"{patch} does not apply to {base}: {done.stderr.strip()[:200]}")
        # the hidden-test runner's lifecycle: `end` only acts on an input that names a milestone
        life = {**ins, "milestone": {"id": "calibrate"}}
        running = app.begin(life, wt)
        try:
            if "appError" in running:  # not a test result: the patch's checkout never ran
                raise RuntimeError(f"app did not start on {patch.name}: {running['appError']}")
            env = hidden.environment(running, ins, wt)
            return {f.stem: hidden.run_one(f, env, wt)["result"] for f in files}
        finally:
            app.end(life, wt)


def run(
    repo: Path, tests_dir: Path, reference: Path, bad: list[Path], base: str = "HEAD",
    ins: dict[str, Any] | None = None,
) -> dict[str, Any]:  # fmt: skip
    files = holdouts.tests(tests_dir)
    if not files:
        raise RuntimeError(f"no runnable hidden test in {tests_dir}")
    ins = ins or {}
    surface = {
        f.stem: (m.group(1) if (m := hidden.SURFACE.search(f.read_text())) else "?") for f in files
    }
    ref = _results(repo, base, reference, files, ins)
    return score(ref, [_results(repo, base, b, files, ins) for b in bad], surface)


def add_parsers(sub: Any) -> None:
    c = sub.add_parser("calibrate", help="run a change's hidden tests on a good and bad patches")
    c.add_argument("slug")
    c.add_argument("--repo", default=".")
    c.add_argument("--holdouts", help="the hidden tests' folder (default: the change's store)")
    c.add_argument("--reference", required=True, help="a patch every test must pass on")
    c.add_argument("--bad", action="append", default=[], required=True, metavar="PATCH",
                   help="a seeded bad patch every test should fail on (repeatable)")  # fmt: skip
    c.add_argument("--base", default="HEAD", help="the commit the patches apply to")
    c.add_argument("--start", default="", help="the app's start command (http tests)")
    c.add_argument("--health", default="", help="the app's health URL")
    c.add_argument("--json", action="store_true")


def cmd(args: Any) -> int:
    repo = Path(args.repo).resolve()
    folder = Path(args.holdouts) if args.holdouts else holdouts.store_dir(repo, args.slug)
    ins = {"start": args.start, "health": args.health}
    try:
        got = run(repo, folder, Path(args.reference), [Path(p) for p in args.bad], args.base, ins)
    except RuntimeError as e:
        print(f"calibrate: {e}")
        return 2
    weak = [t for t, v in got["tests"].items() if v["tpr"] == 0.0]
    if args.json:
        print(json.dumps(got, indent=2))
    else:
        for t, v in got["tests"].items():
            print(f"{t} ({v['surface']}): TPR {v['tpr']:.2f} TNR {v['tnr']:.2f}")
        for s, v in got["surfaces"].items():
            print(f"surface {s}: TPR {v['tpr']:.2f} TNR {v['tnr']:.2f}")
        print(f"never fail on a bad patch: {', '.join(got['never_fail']) or 'none'}")
        print(f"fail the reference: {', '.join(weak) or 'none'}")
    return 1 if weak or got["never_fail"] else 0
