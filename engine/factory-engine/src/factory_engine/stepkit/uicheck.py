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
- 360 and 768 px: each distinct page path the captures recorded is loaded fresh at 360x800 and
  768x800 (`uireplay.py`)
  on the candidate and, during the base run, on the base. Same ratchet per path: it fails only on
  overflow or an uncaught exception the base does not have for that path; a path the base lacks (a
  404 or a redirect there, or never opened) fails on overflow or an exception when the base run
  completed, else is flagged. The pages no base test opened are loaded on the base app too, by
  ui-check (`replay_base`). Unmeasurable (no driver, budget spent) decides nothing: sampling.
- A landmark, named region or slider that is rendered with content but has no width or height
  (`uimeasure.COLLAPSED`) fails in any state, base or no base: a screen whose main regions
  collapsed is not shipped because the tests that photographed it still passed.
- A measurement that could not be made (None, or a width not measured on one side) decides nothing
  and is flagged for sampling.
- Only measurements stamped with the commit being checked count: a picture of an older candidate
  is never this candidate's verdict.

- ux.md against the DOM (2.8.0): the quoted strings of a designed state's `Copy` cell must be on
  the captured page (visible text or an accessible name, case and whitespace ignored); a missing
  one fails. No ratchet: the spec, not the base, says what the state shows.
- Token and copy-catalogue findings (`style.py`, 2.8.0): ratcheted like axe. A finding the base
  snapshot of the same state lacks fails; the ones it already had are only counted.

A failure is a failed check: the builder gets one fix turn with the public lines below, then the
run goes on and the PR names what is left. Code decides; no agent scores.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from factory_engine import holdouts
from factory_engine.basetip import change_doc
from factory_engine.stepkit import app, design, proof, shots, uimeasure, uireplay, visualcheck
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
        # no ratchet: a region with no size is a broken layout whatever the base looked like
        failures += [f"UI state {name}: {r} renders with no size" for r in now["collapsed"] or []]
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


def _fold(text: str) -> str:
    return " ".join(text.lower().split())


def judge_spec(
    expected: dict[str, list[str]], now: dict[str, dict[str, Any]]
) -> tuple[list[str], list[str]]:
    """(failures, reported) for ux.md's quoted copy: `expected` by state name, `now` the candidate's
    measurements (a state seen twice keeps `name~2`; any visit may show the copy)."""
    failures: list[str] = []
    reported: list[str] = []
    for name, wanted in sorted(expected.items()):
        visits = [d for n, d in now.items() if n == name or n.startswith(f"{name}~")]
        if not visits:
            continue  # never captured: the PR already flags the missing screenshot
        pages = [d["text"] for d in visits if isinstance(d.get("text"), str)]
        if not pages:
            reported.append(f"UI state {name}: page text not read; ux.md copy not checked, "
                            "flagged for sampling")  # fmt: skip
            continue
        haystack = _fold("\n".join(pages))
        failures += [f"UI state {name}: ux.md expects {w!r}, not on the page"
                     for w in wanted if _fold(w) not in haystack]  # fmt: skip
    return failures, reported


def style_findings(folder: Path) -> dict[str, set[str]]:
    """State name -> the token and catalogue findings of its style snapshot, without the element
    index: the same finding on a moved element stays the same finding."""
    out: dict[str, set[str]] = {}
    for f in sorted(folder.glob("*.style.json")) if folder.is_dir() else []:
        try:
            doc = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and isinstance(doc.get("findings"), list):
            out[str(doc.get("name") or f.name.removesuffix(".style.json"))] = {
                re.sub(r"^\[\d+\] ", "", str(x)) for x in doc["findings"]
            }
    return out


def judge_style(
    candidate: dict[str, set[str]], base: dict[str, set[str]], base_complete: bool = True
) -> tuple[list[str], list[str]]:
    """(failures, reported): a finding the base snapshot of the same state lacks fails; one it had
    is counted. A state the base has no snapshot of (new, or an unmeasured base) only reports."""
    failures: list[str] = []
    reported: list[str] = []
    for name, now in sorted(candidate.items()):
        if not now:
            continue
        old = base.get(name)
        if old is None or not base_complete:
            reported.append(f"UI state {name}: {len(now)} token or copy findings, no base snapshot "
                            "to compare; flagged for sampling")  # fmt: skip
            continue
        failures += [f"UI state {name}: new {f}" for f in sorted(now - old)]
        if kept := len(now & old):
            reported.append(f"UI state {name}: {kept} token or copy findings the base already "
                            "had; not blocking")  # fmt: skip
    return failures, reported


def judge_mobile(
    candidate: dict[str, dict[str, Any]],
    base: dict[str, dict[str, Any]],
    states: dict[str, list[str]],
    base_complete: bool = True,
) -> tuple[list[str], list[str]]:
    """(failures, reported) for the 360 and 768 px fresh loads: `candidate` and `base` by page path,
    `states` the state names behind each path (it is every path that should have been measured)."""
    failures: list[str] = []
    reported: list[str] = []
    both = "/".join(map(str, uireplay.WIDTHS)) + " px"
    for path, names in sorted(states.items()):
        now = candidate.get(path) or {}
        over, raised = uireplay.widths(now), now.get("exceptions")
        label = f"UI page {path} (states {', '.join(sorted(names))})"
        if not uireplay.measured(now) and raised is None:
            why = now.get("skipped") or "the driver gave no measurement"
            reported.append(f"{label}: not measured at {both} ({why}); flagged for sampling")
            continue
        old = base.get(path)
        news = [str(e) for e in raised or []]
        bad = [w for w, v in over.items() if v]
        for w in (str(w) for w in uireplay.WIDTHS if over.get(str(w)) is None):
            reported.append(f"{label}: not measured at {w} px; flagged for sampling")
        # a width where the base had no such page (a 404, a redirect) is a new page there
        gone = {w: old is None or uireplay.absent(old, int(w)) for w in over}
        found = [f"horizontal overflow at {w} px on a fresh load" for w in bad if gone[w]]
        if old is None or all(uireplay.absent(old, w) for w in uireplay.WIDTHS):
            found += [f"uncaught exception on load: {e}" for e in news]
        if not base_complete:
            reported += [
                f"{label}: the base was not measured, so it is not known whether this page "
                f"is new; flagged for sampling ({f})"
                for f in found
            ]
        else:
            failures += [f"{label}: {f}" for f in found]
        if old is None:
            continue
        was = uireplay.widths(old)
        for w in (w for w in bad if not gone[w]):
            if was.get(w) is False:
                failures.append(f"{label}: new horizontal overflow at {w} px on a fresh load")
            elif was.get(w) is None:
                reported.append(f"{label}: overflows at {w} px, the base was not measured there; "
                                "flagged for sampling")  # fmt: skip
        if old.get("exceptions") is not None and not all(
            uireplay.absent(old, w) for w in uireplay.WIDTHS
        ):
            seen = {str(e) for e in old["exceptions"]}
            fresh = [e for e in news if e not in seen]
            if uireplay.complete(old):
                failures += [f"{label}: new uncaught exception on load: {e}" for e in fresh]
            else:  # the base list may come from one width only: not known to be new
                reported += [f"{label}: uncaught exception on load, the base was not measured at "
                             f"every width; flagged for sampling: {e}" for e in fresh]  # fmt: skip
    return failures, reported


def mobile_states(now: dict[str, dict[str, Any]]) -> dict[str, list[str]]:
    """Page path -> the state names captured on it."""
    out: dict[str, list[str]] = {}
    for name, d in now.items():
        if isinstance(d.get("url"), str) and d["url"].startswith("/"):
            out.setdefault(d["url"], []).append(name)
    return out


def owned(ins: dict[str, Any]) -> dict[str, Any]:
    """`ins` with a milestone dict: `app.end` stops only the app of a visit that has one, and the
    release's checks carry none, so their app (and the Vite lock it holds) outlived them."""
    return ins if isinstance(ins.get("milestone"), dict) else {**ins, "milestone": {"id": "M"}}


def replay_candidate(
    ins: dict[str, Any], kit: Kit, folder: Path, sha: str
) -> dict[str, dict[str, Any]]:
    """The 360 and 768 px fresh loads of this candidate: its app is started (as the hidden tests
    do), every path is loaded in a session of its own, the app is stopped. {} when the repo has no
    app or it does not start (the paths are then flagged, never blocking)."""
    ins = owned(ins)
    running = app.begin(ins, kit.cwd)
    try:
        if "app" not in running:
            return {}
        return uireplay.replay(
            kit.cwd, folder, uireplay.origin(running["app"]["url"]), proof.drivers(kit.cwd)[0], sha
        )
    finally:
        app.end(ins, kit.cwd)


def visual_failures(ins: dict[str, Any], kit: Kit, slug: str) -> list[str]:
    """The failure lines of the repo's declared `visual:` screens, measured on this candidate's
    app (see `visualcheck`). [] without a declaration; a declared repo whose app does not start
    fails, since nothing can be shown to hold."""
    from factory_engine import config as cfg_mod
    from factory_engine.config import SchemaError

    try:
        cfg = cfg_mod.load_visual(kit.cwd)
    except SchemaError as e:
        return [f"Visual: factory.yaml {e}"]
    if cfg is None:
        return []
    ins = owned(ins)
    running = app.begin(ins, kit.cwd)
    try:
        if "app" not in running:
            why = running.get("appError") or "the repo has no start command"
            return [f"Visual: the app did not start, so no screen could be measured ({why})"]
        folder = proof.evidence_dir(kit.cwd, slug) / "visual"
        return visualcheck.run(
            kit.cwd, folder, uireplay.origin(running["app"]["url"]), proof.drivers(kit.cwd)[0], cfg
        )
    finally:
        app.end(ins, kit.cwd)


def base_root(cwd: Path, sha: str) -> Path | None:
    """The main checkout of the repo `cwd` belongs to, when it is still at the base commit `sha`
    (the one the base run started the app in); None otherwise."""

    def git(*args: str) -> str:
        done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else ""

    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    root = Path(common).parent if common else None
    if root is None or not sha:
        return None
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True,
                          text=True)  # fmt: skip
    return root if head.stdout.strip() == sha else None


def replay_base(
    ins: dict[str, Any], kit: Kit, folder: Path, man: dict[str, Any], missing: list[str]
) -> None:
    """Load the candidate's pages the base run never opened on the BASE app too (started as the
    base run starts it, in the main checkout): a page the base has, overflow included, is then not
    new. Only when the base run started its app and the checkout is still at that commit."""
    root = base_root(kit.cwd, str(man.get("sha") or ""))
    if not (missing and man.get("started") and root):
        return
    base_ins = {**ins, "milestone": {"id": "base"}}
    running = app.begin(base_ins, root)
    try:
        if "app" in running:
            uireplay.replay(root, folder, uireplay.origin(running["app"]["url"]),
                            proof.drivers(root)[0], str(man["sha"]), missing)  # fmt: skip
    finally:
        app.end(base_ins, root)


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
    approved = (ins.get("change") or {}).get("approved")
    rows = design.ux_states(change_doc(kit.cwd, slug, approved, "ux.md"))
    expected = {shots.name(str(r["screen"]), str(r["state"])): list(r["copy"])
                for r in rows if r["testable"] and r["copy"]}  # fmt: skip
    for more in (
        judge_spec(expected, now),
        judge_style(style_findings(root / here), style_findings(base_dir(kit.cwd, slug)), complete),
    ):
        failures, reported = failures + more[0], reported + more[1]
    pages = mobile_states(now)
    if pages:
        seen = replay_candidate(ins, kit, root / here, str(code or ""))
        left = [p for p in pages if p not in uireplay.load(base_dir(kit.cwd, slug))]
        replay_base(ins, kit, base_dir(kit.cwd, slug), man, left)
        more = judge_mobile(seen, uireplay.load(base_dir(kit.cwd, slug)), pages, complete)
        failures, reported = failures + more[0], reported + more[1]
    visual = visual_failures(ins, kit, slug)
    failures += visual
    earlier = sorted(uimeasure.carried(root, here, now))
    if earlier:  # one line: a partial rerun leaves many states on the earlier commit
        many = len(earlier) != 1
        reported.append(
            f"{len(earlier)} UI state{'s were' if many else ' was'} measured on an earlier commit "
            f"(partial rerun): {', '.join(earlier)}"
        )
    reported += [
        f"UI state {n}: not measured ({d.get('skipped') or 'the driver gave no measurement'}); "
        "flagged for sampling"
        for n, d in sorted(now.items())
        if d["axe"] is None and d["exceptions"] is None and not d["overflow"]
    ]
    out = {
        "status": "visual" if visual else "failed" if failures else "clean",
        "states": len(now),
        "baseStates": len(base),
        "pages": len(pages),
        "baseSha": man.get("sha"),
        "baseComplete": complete,
        "failures": failures,
        "flagged": reported,
        "sha": code,
        "feedback": "\n".join(f"- {f}" for f in failures),
        "note": "; ".join(failures),
    }
    return result(output=out, log=out["note"] or f"{len(now)} UI state(s) hold against the base")


def run_visual(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """The step `visual-check`: only the repo's declared `visual:` screens, measured on this
    candidate's app. `clean` without a declaration."""
    ins = inputs(doc)
    slug = str((ins.get("change") or {}).get("slug") or "")
    failures = visual_failures(ins, kit, slug) if slug else []
    out = {"status": "visual" if failures else "clean", "failures": failures,
           "feedback": "\n".join(f"- {f}" for f in failures)}  # fmt: skip
    return result(output=out, log="; ".join(failures) or "every declared screen holds")


def evaluate_visual(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("clean", "visual"), "clean")


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    return status_eval(doc, ("clean", "failed", "visual"), "clean")
