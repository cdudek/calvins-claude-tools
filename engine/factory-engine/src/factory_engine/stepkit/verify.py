"""verifier and final-verify (A1-6), plus the other typed-report reviewers.

`prepare` builds the request from the repo: the candidate SHA, the holdout digest and every
expected requirement id with its input hash. The agent never sees a way to change it. `evaluate`
checks the typed report against the request (`report.check`), keeps the report as evidence and
appends the `verify` records itself, so `integrate` and the receipts read the same ledger.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from functools import cache
from pathlib import Path
from typing import Any

from factory_engine import ci_paths
from factory_engine import light as light_path
from factory_engine.basetip import change_doc
from factory_engine.stepkit import app, baseline, checks, proof, readiness, receipts, report, told
from factory_engine.stepkit import design as design_step
from factory_engine.stepkit.checks import UNCHECKED as UNCHECKED
from factory_engine.stepkit.findings import format_finding, is_blocking, touched_line
from factory_engine.stepkit.kit import Kit, inputs, milestone_of

PREFIX = "verifier"

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$"
)


def is_doc(path: str) -> bool:
    """Documentation: `docs/**`, and markdown at the root. Elsewhere it can be a part of the product
    (a prompt, a page's copy)."""
    page = path.lower().endswith((".md", ".mdx")) and "/" not in path
    return page or path.startswith("docs/")


def _diff(kit: Kit, *args: str) -> list[str] | None:
    code, out = kit.shell.run(["git", "diff", "--no-renames", *args], kit.cwd)
    return out.splitlines() if code == 0 else None


def docs_only_between(kit: Kit, old: str, new: str) -> bool:
    """Every code path that differs between two commits or trees is documentation. An unreadable
    diff is not docs-only."""
    names = _diff(kit, "--name-only", old, new)
    return names is not None and all(is_doc(p) or not checks.is_code(p) for p in names)


CHECK_RUN = "the engine's own check run"  # the `command` of a row only a configured check proves
MISSING_SCENARIOS = "hidden scenarios missing for this change"


def head_rev(kit: Kit) -> str:
    code, out = kit.shell.run(["git", "rev-parse", "HEAD"], kit.cwd)
    return (
        out.strip() if code == 0 and out.strip() else (kit.change.code_sha("HEAD", kit.cwd) or "")
    )


def covering(milestones: list[dict[str, Any]], req: str) -> list[str]:
    return [m["id"] for m in milestones if req in m.get("covers", [])]


def expected_for(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """Milestone scope by default; `scope: final` asks for every requirement of the plan (the
    release candidate, all holdouts). Requirements whose work was all dropped are not asked."""
    ins, m = inputs(doc), milestone_of(doc)
    milestones = list(ins.get("milestones") or [m])
    recs = kit.change.records()
    if ins.get("scope") == "final":
        wanted = [r for ms in milestones for r in receipts.kept_requirements(recs, ms)]
    else:
        wanted = receipts.kept_requirements(recs, m)
    wanted = list(dict.fromkeys(wanted))
    digest = kit.change.holdout_digest()
    return {
        "candidate": head_rev(kit),
        "holdoutDigest": digest,
        "requirements": [
            {"id": r, "inputHash": kit.change.req_hash(r, covering(milestones, r))} for r in wanted
        ],
        # no stored scenarios: the verifier does not fail for them, `evaluate` raises one item
        **({"holdoutsMissing": True} if digest is None and ins.get("scope") == "final" else {}),
    }


def uncovered_paths(kit: Kit, base: str, candidate: str) -> list[str]:
    """The changed code paths no configured check covers (`checks.run_checks`' rule, without
    running anything): a check with no `when` covers every path, one with a `when` its folder."""
    code, names = kit.shell.run(["git", "diff", "--name-only", f"{base}...{candidate}"], kit.cwd)
    if not base or code != 0:
        return []
    changed = [p for p in (ln.strip() for ln in names.splitlines()) if p and checks.is_code(p)]
    listed = checks.configured(kit.cwd)
    if any(not c.get("when") for c in listed):
        return []
    return [p for p in changed if not any(checks._touches([p], str(c["when"])) for c in listed)]


def checks_prove(
    kit: Kit, base: str, candidate: str, known: list[dict[str, str]] | None = None
) -> frozenset[str]:
    """The requirements the configured checks that run for this diff `prove` (`run_checks`' rule:
    one with a `when` runs only when the diff touches its folder). A check that is skipped, or one
    listed as `known` red, proves nothing."""
    red = {e["command"] for e in known or []}
    code, names = kit.shell.run(["git", "diff", "--name-only", f"{base}...{candidate}"], kit.cwd)
    changed = (
        [ln.strip() for ln in names.splitlines() if ln.strip()] if base and code == 0 else None
    )
    own = checks.spec_ids(kit.cwd)  # the repo's spec ids, or this change's `<slug>:req-n`
    slug = str(getattr(kit.change, "slug", "") or "")
    return frozenset(
        r
        for c in checks.configured(kit.cwd)
        if c["command"] not in red
        and (not c.get("when") or changed is None or checks._touches(changed, str(c["when"])))
        for r in checks.credited(c, own, slug)
    )


def said_in(row: dict[str, Any]) -> str:
    """What a row says it rests on. A carried row keeps the words of the look it came from."""
    if "saw" in row:
        return str(row["saw"])
    return " ".join(str(row.get(k) or "") for k in ("expected", "observed", "command"))


def unreached(changed: list[str] | None, row: dict[str, Any]) -> bool:
    """Shown in code: the paths that `changed` since `row` was seen cannot change what it saw. Only
    test files, documentation (`is_doc`) and what is no code (changes/, specs/, .factory/) did, and
    the row names none of them. An import graph, a file list or a small diff does not show it, and
    an unreadable diff (None) shows nothing."""
    said = said_in(row)
    return changed is not None and all(
        (is_doc(p) or TEST_PATH.search(p)) and Path(p).name not in said
        for p in changed
        if checks.is_code(p)
    )


def seen_at(row: dict[str, Any], was: str, evaluated: bool) -> str:
    """The revision somebody saw this row pass at, "" when nobody did. Only a report `evaluate` went
    through says it (`passedAt`, else the revision it tested): in any other one, also of an engine
    before 2.25.25, a PASS may have been carried itself, so it is "unknown" and looked at."""
    if row.get("result") == "FAIL" or row.get("command") == CHECK_RUN:
        return ""
    if evaluated and row.get("passedAt"):
        return str(row["passedAt"])
    return "" if row.get("result") != "PASS" else was if evaluated else "unknown"


def unshown(
    kit: Kit, rep: Any, cand: str, waived: Collection[str] = (), withheld: Collection[str] = ()
) -> tuple[list[str], list[str]]:
    """(requirements, hidden checks) the last final report `rep` calls PASS and nobody saw pass on
    `cand`: a report no `evaluate` of this rule went through (an older engine's), or a pass from
    code that `cand` has changed in a way that can reach it. Without the ones the owner ships
    without. Nothing for a report this engine refused: that check ran and stayed unverified, and
    the release says so."""
    if not isinstance(rep, dict) or rep.get("evaluated") is False:
        return [], []
    was, evaluated = str(rep.get("testedRevision") or ""), rep.get("evaluated") is True
    code = kit.change.code_sha(cand, kit.cwd)
    since = cache(lambda at: _diff(kit, "--name-only", at, cand))

    def shown(row: dict[str, Any]) -> bool:
        if row.get("result") != "PASS" or (evaluated and row.get("command") == CHECK_RUN):
            return True
        at = seen_at(row, was, evaluated)
        if at in ("", "unknown"):
            return False
        same = code is not None and kit.change.code_sha(at, kit.cwd) == code
        return same or unreached(since(at), row)

    def left(rows: Any) -> list[str]:
        return [str(r.get("id")) for r in rows if isinstance(r, dict) and not shown(r)]

    rows = report.normalized(rep.get("requirements"))
    if was and not evaluated and not rows:  # an older engine took the passes to the ledger only
        return ["any requirement"], []
    hidden = [i for i in left(worst(rep.get("scenarios") or [])) if report._sid(i) not in withheld]
    return [i for i in left(rows) if i not in waived], hidden


def looks(kit: Kit, code: str) -> dict[str, Any]:
    """Requirement -> what the newest look at this very code said."""
    return {str(r["req"]): r.get("result") for r in kit.change.records()
            if r.get("t") == "verify" and r.get("codeSha") == code and r.get("req")
            and r["req"] not in ("*report*", "security")}  # fmt: skip


def unrefuted(kit: Kit, previous: Any, cand: str) -> Any:
    """`previous` with what the ledger refutes for this very code as FAIL: a check that was stopped
    after its rows and before its report left a FAIL that no older pass may replace. When it was the
    first check there is no `previous`: then the FAILs are all there is."""
    code = kit.change.code_sha(cand, kit.cwd)
    if not code:
        return previous
    previous = previous if isinstance(previous, dict) else {}

    def with_fails(rows: list[Any], last: dict[str, Any], name: Callable[[Any], str]) -> list[Any]:
        bad = {i for i, r in last.items() if r == "FAIL"}
        had = {name(r.get("id")) for r in rows if isinstance(r, dict)}
        return [
            *({**r, "result": "FAIL"} if isinstance(r, dict) and name(r.get("id")) in bad else r
              for r in rows),
            *({"id": i, "result": "FAIL"} for i in sorted(bad - had)),
        ]  # fmt: skip

    withheld = kit.change.withheld_checks()
    hidden = {str(r.get("check")): r.get("result") for r in kit.change.hidden_results()
              if r.get("codeSha") == code and str(r.get("check")) not in withheld}  # fmt: skip
    return {
        **previous,
        "requirements": with_fails(
            report.normalized(previous.get("requirements")), looks(kit, code), str
        ),
        "scenarios": with_fails(previous.get("scenarios") or [], hidden, report._sid),
    }


def carry_over(
    previous: Any,
    exp: dict[str, Any],
    proved: frozenset[str] = frozenset(),
    unreached: Callable[[str, dict[str, Any]], bool] = lambda at, row: False,
) -> dict[str, Any]:
    """What the last final report (`previous`, same holdout digest) still says about this candidate,
    per requirement and scenario:
    - `carried`: it passed, and `unreached` shows that nothing since can have changed that. So is a
      requirement a configured check `proves`: evaluate proves it again in code. A PASS that came
      from such a check alone is carried only while a check still proves it.
    - `again`: it passed on other code. It is looked at on this candidate before it counts, after
      the rechecks and only when they pass (`unlooked`).
    - `recheck`: it did not pass, or is asked differently now.
    A second visit to the same revision asks everything again, unless the first one stopped at a
    failure: then what it saw stands. Empty when there is nothing to build on."""
    if not isinstance(previous, dict):
        return {}
    cand, was = str(exp["candidate"]), str(previous.get("testedRevision") or "")
    same_digest = str(previous.get("holdoutDigest") or report.NO_DIGEST) == (
        exp.get("holdoutDigest") or report.NO_DIGEST
    )
    rows = {r.get("id"): r for r in report.normalized(previous.get("requirements"))}
    scenarios = [s for s in worst(previous.get("scenarios") or []) if isinstance(s, dict)]
    evaluated = previous.get("evaluated") is True
    stopped = evaluated and any(
        r.get("result") == "UNVERIFIED" and r.get("passedAt") for r in [*rows.values(), *scenarios]
    )
    if not was or not same_digest or (report._same_rev(was, cand) and not stopped):
        return {}
    carried: list[dict[str, Any]] = []
    again: list[dict[str, Any]] = []
    recheck: list[str] = []
    for r in exp["requirements"]:
        row = rows.get(r["id"], {})
        at = seen_at(row, was, evaluated) if row.get("inputHash") == r["inputHash"] else ""
        if r["id"] in proved and row.get("result") != "FAIL":
            note = f"carried: PASS at {was[:12]}, re-checked by the project's checks at {cand[:12]}"
            carried.append({"id": r["id"], "revision": was, "observed": note, "command": CHECK_RUN})
        elif not at:
            recheck.append(r["id"])
        elif unreached(at, row):
            note = f"carried: PASS at {at[:12]}, no product code changed up to {cand[:12]}"
            carried.append(
                {"id": r["id"], "revision": at, "observed": note, "saw": said_in(row)}
            )
        else:
            again.append({"id": r["id"], "revision": at, "saw": said_in(row)})
    seen = [(s, at, bool(at) and unreached(at, s))
            for s in scenarios for at in [seen_at(s, was, evaluated)]]  # fmt: skip
    return {
        "carried": carried,
        "recheck": recheck,
        "again": again,
        "carriedScenarios": [
            {**s, "result": "PASS", "passedAt": at, "saw": said_in(s)}
            for s, at, same in seen if same
        ],
        "recheckScenarios": [s.get("id") for s, at, _ in seen if not at],
        "againScenarios": [
            {"id": s.get("id"), "revision": at, "saw": said_in(s)}
            for s, at, same in seen if at and not same
        ],
    }  # fmt: skip


def seen_there(c: dict[str, Any]) -> dict[str, Any]:
    """Where a row that is not looked at here was seen, and what that look rested on."""
    return {"passedAt": c["revision"], "saw": said_in(c)}


def unlooked(rep: dict[str, Any], exp: dict[str, Any]) -> dict[str, Any]:
    """A report with a failure sends the candidate to a builder, so what passed on an earlier one is
    not looked at first: each such row the agent left out is UNVERIFIED and keeps where it passed.
    Without a failure nothing is filled in, and `report.check` refuses the report that lacks one."""
    rows, scenarios = rep.get("requirements") or [], rep.get("scenarios") or []
    every = [r for r in [*rows, *scenarios] if isinstance(r, dict)]
    if not any(r.get("result") == "FAIL" for r in every):
        return rep
    have = {r.get("id") for r in rows}
    told = {report._sid(s.get("id")) for s in scenarios if isinstance(s, dict)}
    reqs = {r["id"]: r for r in exp["requirements"]}
    why = "passed on earlier code, not looked at here: something else fails"
    return {
        **rep,
        "requirements": [*rows, *(
            {**open_row(reqs[a["id"]], exp["candidate"], why), **seen_there(a)}
            for a in exp.get("again") or [] if a["id"] in reqs and a["id"] not in have)],
        "scenarios": [*scenarios, *(
            {"id": a["id"], "result": "UNVERIFIED", "observed": why, **seen_there(a)}
            for a in exp.get("againScenarios") or [] if report._sid(a["id"]) not in told)],
    }  # fmt: skip


def carried_report(exp: dict[str, Any]) -> dict[str, Any]:
    """The complete report for a candidate that no agent checks: every carried requirement is a
    PASS row, one nobody could carry an UNVERIFIED row (the receipts refuse it and the run parks).
    An agent report in all but its author, so `evaluate` treats it like one."""
    rows = {c["id"]: c for c in exp["carried"]}
    return {
        "testedRevision": exp["candidate"], "holdoutDigest": exp.get("holdoutDigest"),
        "requirements": [carried_row(rows[r["id"]], r, exp["candidate"]) if r["id"] in rows
                         else open_row(r, exp["candidate"], (exp.get("why") or {}).get(r["id"], ""))
                         for r in exp["requirements"]],
        "scenarios": exp["carriedScenarios"], "findings": [],
    }  # fmt: skip


def open_row(req: dict[str, Any], cand: str, why: str = "") -> dict[str, Any]:
    return {
        "id": req["id"], "result": "UNVERIFIED", "inputHash": req["inputHash"], "candidate": cand,
        "expected": "proof on the candidate",
        "observed": why
        or "no builder PASS that fits its kind, and no hidden test passed to carry it",
        "command": "-",
    }  # fmt: skip


def carried_row(c: dict[str, Any], req: dict[str, Any], cand: str) -> dict[str, Any]:
    return {
        "id": req["id"], "result": "PASS", "inputHash": req["inputHash"], "candidate": cand,
        "expected": "passed on the previous candidate", "observed": c["observed"],
        "command": c.get("command", "carried from the previous final verify"),
        "label": c.get("label", "carried"),
        **({} if c.get("command") == CHECK_RUN else seen_there(c)),
    }  # fmt: skip


def with_carried(rows: list[dict[str, Any]], exp: dict[str, Any]) -> list[dict[str, Any]]:
    """The report's rows, with the engine's own carried PASS for a requirement the agent left out or
    called PASS: it was not asked to look, and the row must say where it was seen. A FAIL or an
    UNVERIFIED the agent reported stands."""
    reqs = {r["id"]: r for r in exp["requirements"]}
    stands = {r.get("id") for r in rows if r.get("result") != "PASS"}
    mine = [c for c in exp.get("carried") or [] if c["id"] in reqs and c["id"] not in stands]
    ids = {c["id"] for c in mine}
    return [
        *(r for r in rows if r.get("id") not in ids),
        *(carried_row(c, reqs[c["id"]], exp["candidate"]) for c in mine),
    ]


def worst(rows: list[Any]) -> list[Any]:
    """One row per hidden check, the worst result of all its rows (`report.normalized`), however its
    id is written. A malformed row stays for `report.check` to refuse."""
    good = [s for s in rows if isinstance(s, dict) and s.get("result") in report.RESULTS]
    one = report.normalized([{**s, "id": report._sid(s.get("id"))} for s in good])
    names = {report._sid(s.get("id")): s.get("id") for s in reversed(good)}
    odd = [s for s in rows if not isinstance(s, dict) or s.get("result") not in report.RESULTS]
    return [*({**s, "id": names[s["id"]]} for s in one), *odd]


def with_scenarios(rows: list[Any], exp: dict[str, Any]) -> list[Any]:
    """The report's scenarios and the carried ones; the engine's own row wins a tie, because it says
    where the check was seen."""
    return worst([*(exp.get("carriedScenarios") or []), *rows])


def builder_evidence(doc: dict[str, Any], kit: Kit) -> list[dict[str, Any]]:
    """The latest `evidence` record per requirement, state and flag variant for the milestones
    this verify covers: what the builders showed live, for the verifier to re-run instead of
    rediscovering. An earlier PASS
    stays over a later INCONCLUSIVE (the proof check and `fresh` still judge it against its own
    visit and the candidate's code); a later FAIL or PASS replaces it."""
    ins, m = inputs(doc), milestone_of(doc)
    scope = {x["id"] for x in ins.get("milestones") or [m]} if ins.get("scope") == "final" else {
        m.get("id")
    }  # fmt: skip
    latest: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for r in kit.change.records():
        if r.get("t") == "evidence" and r.get("M") in scope and r.get("req"):
            old = latest.get(proof.row_key(r))
            if old and old.get("result") == "PASS" and r.get("result") == "INCONCLUSIVE":
                continue  # a later visit that could not drive it does not erase an earlier PASS
            latest[proof.row_key(r)] = r
    keys = ("req", "command", "observed", "result", "sha", "M", "T", "log", "state", "flag",
            "capture", "sideEffect", "stateObserved")  # fmt: skip
    return [{k: r.get(k) for k in keys} for r in latest.values()]


def proof_check(
    ins: dict[str, Any], evidence: list[dict[str, Any]], kit: Kit
) -> proof.Check | None:
    """The code proof check of the light path: change.md's kinds against the builder's transcript.
    None when the change has no change.md (an old plan): every requirement is `other`. A verdict
    is filed in the ledger as a `proof` record, for the PR gallery."""
    slug = str((ins.get("change") or {}).get("slug") or "")
    file = kit.cwd / "changes" / slug / "change.md"
    if not slug or not file.is_file():
        return None
    notes = light_path.parse(file.read_text())
    approved = (ins.get("change") or {}).get("approved")
    if ux := change_doc(kit.cwd, slug, approved, "ux.md"):  # the design's states are owed too
        design_step.add_states(notes, ux)
    visits = proof.builder_visits(kit.cwd, slug)
    runs = None if visits is None else [r for v in visits.values() for r in v]
    seen = proof.check(notes, evidence, runs, kit.cwd, proof.drivers(kit.cwd), visits)
    if seen.boards or seen.shots or any(k != "other" for k in notes.kinds.values()):
        kit.change.add({"t": "proof", "kinds": notes.kinds, "boards": seen.boards,
                        "shots": seen.shots, "gaps": seen.gaps(),
                        "flags": seen.flagged()})  # fmt: skip
    return seen


def proof_why(seen: proof.Check | None, ids: list[str]) -> dict[str, str]:
    """For each requirement nobody could carry: `req-n (kind): why its proof did not fit`, the proof
    check's own reason, or that no proof stands on the candidate's code. A builder reads it."""
    gaps = seen.gaps() if seen else {}
    return {
        r: f"{r} ({seen.kinds.get(r, 'other') if seen else 'other'}): "
        + (gaps.get(r) or "no builder proof of the candidate's code, and no hidden test covers it")
        for r in ids
    }


def proof_inputs(seen: proof.Check, evidence_dir: Path | None = None) -> dict[str, Any]:
    """What the final check is told: the requirements whose proof did not fit, and each board
    with the app screenshot of its state, to compare by vision, and (with the evidence folder)
    the style snapshot of the same screen and state."""
    boards = baseline.with_styles(seen.boards, evidence_dir) if evidence_dir else seen.boards
    return {"gaps": seen.gaps(), "boards": boards}


def light(ins: dict[str, Any]) -> bool:
    """The final verify of a change that is not high tier: the one final check of the light path."""
    return ins.get("scope") == "final" and ins.get("tier") not in (None, "high")


def docs_only(ins: dict[str, Any], kit: Kit) -> bool:
    """The release candidate's changed paths select no CI job and are all documentation
    (`.github/ci-paths.json` at the base): the repo's suites are skipped, never the verifier. The
    selection is the one for this base and this candidate: a stale one is recomputed."""
    if ins.get("scope") != "final":
        return False
    return bool((ci_paths.current(kit.shell, kit.cwd, ins.get("ci")) or {}).get("docsOnly"))


def light_carry(
    carry: dict[str, Any],
    exp: dict[str, Any],
    evidence: list[dict[str, Any]],
    previous: Any = None,
    fresh: Callable[[dict[str, Any]], bool] = lambda row: True,
    fit: Callable[[str], bool] = lambda req: True,
    hidden: Any = None,
    boards: frozenset[str] = frozenset(),
    acs: Mapping[str, list[str]] | None = None,
    gaps: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The light path's scope. The hidden tests' rows (code ran them, `hidden`) are the scenarios.
    A requirement the builder proved live (latest evidence PASS) is carried into the report as PASS
    with the builder's command and observed output, label `builder`, unless the last final report
    had it FAIL (a fix round's builder does not clear a verifier's FAIL; fresh proof does clear an
    UNVERIFIED, which is what asked for it) and evidence only counts when its `sha` holds the same
    code as the candidate, or nothing that changed since can reach it (`fresh`): a fix or a base
    merge that can makes it a recheck. It must also fit the requirement's kind (`fit`,
    `proof.check`). When every hidden test passed, a requirement the builder did not prove is
    carried by them (label `hidden-tests`) only when every acceptance id it names (`acs`, from its
    `ac` tag in change.md) is covered by a hidden test that passed (`covers`), never one that names
    none, and never one whose builder evidence is FAIL or one a design board is compared for
    (`boards`, the agent's) or a ui-flow one with a proof gap (`gaps`: a missing capture is for the
    builder to supply, a hidden test does not stand in). Requirements that share an acceptance id
    need their own builder evidence: hidden tests credit none of them. `carry` is what `carry_over`
    found (a previous final report). What stays in `recheck` is the agent's when boards are
    compared, and an UNVERIFIED row otherwise."""
    before = report.normalized((previous or {}).get("requirements"))
    failed = {r.get("id") for r in before if r.get("result") == "FAIL"}
    stale = {e["req"] for e in evidence if e.get("result") == "PASS" and not fresh(e)}
    # that report kept one of a requirement's builder rows: it falls with any of them
    fell = {r.get("id") for r in before if r.get("label") == "builder"} & stale
    kept = [
        c for c in carry.get("carried", [])
        if c["id"] not in fell or c.get("command") == CHECK_RUN
    ]  # fmt: skip
    have = {c["id"] for c in kept}
    live = {  # every state and flag row of a requirement must be fresh, not just one
        e["req"]: e
        for e in evidence
        if e.get("result") == "PASS" and e["req"] not in failed | stale and fit(e["req"])
    }
    # a hidden pass counts only at the sha it ran on (a row with no sha predates the field)
    tests = [t for t in (hidden or {}).get("tests") or [] if isinstance(t, dict)
             and t.get("sha", (hidden or {}).get("sha")) == (hidden or {}).get("sha")]  # fmt: skip
    passed = {a for t in tests if t.get("result") == "PASS" for a in t.get("covers") or []}
    refuted = {e["req"] for e in evidence if e.get("result") == "FAIL"}
    carried = [
        *kept,
        *(
            {"id": r["id"], "revision": e.get("sha"), "observed": e["observed"],
             "command": e["command"], "label": "builder"}
            for r in exp["requirements"]
            if r["id"] not in have and (e := live.get(r["id"]))
        ),
    ]  # fmt: skip
    have |= {c["id"] for c in carried}
    asked = [a for r in exp["requirements"] for a in (acs or {}).get(r["id"]) or []]
    shared = {
        a for a in asked if asked.count(a) > 1
    }  # one test cannot stand for several behaviours
    carried += [
        {"id": r["id"], "revision": exp["candidate"], "label": "hidden-tests",
         "observed": f"hidden test(s) PASS, covering {', '.join(want)}",
         "command": "hidden tests, run by code"}
        for r in exp["requirements"]
        if (want := (acs or {}).get(r["id"]))
        and set(want) <= passed
        and not set(want) & shared
        and r["id"] not in have | failed | refuted | boards | gaps
    ]  # fmt: skip
    done = {c["id"] for c in carried}
    return {
        **carry, "carried": carried,
        "carriedScenarios": [
            {"id": t["id"], "result": t["result"]} for t in tests if t["result"] != "ERROR"
        ],
        "recheckScenarios": [], "again": [], "againScenarios": [],
        "recheck": [r["id"] for r in exp["requirements"] if r["id"] not in done],
        "light": True,
    }  # fmt: skip


def change_acs(root: Path, change: Any) -> dict[str, list[str]]:
    """The acceptance ids each requirement names (`ac:` in the builder's change.md at `root`)."""
    file = root / "changes" / str((change or {}).get("slug") or "-") / "change.md"
    return light_path.parse(file.read_text()).acs if file.is_file() else {}


def docs_since_proven(
    kit: Kit, candidate: str, setup: str, known: list[dict[str, str]] | None = None
) -> checks.Outcome | None:
    """The previous PASS of the repo's checks (the newest `kind: checks` record) stands when only
    docs and copy changed since the code it passed on: no rerun, the same result at the new head.
    Any other diff, another command list or setup, or a code tree already cached (checks.py's
    own key) returns None and the checks run as before."""
    configured = checks.configured(kit.cwd)
    code = kit.change.code_sha(candidate, kit.cwd)
    want = "; ".join(str(c["command"]) for c in configured)
    last = next(
        (r for r in reversed(kit.change.records())
         if r.get("t") == "evidence" and r.get("kind") == "checks"),
        None,
    )  # fmt: skip
    if not (configured and code and last and last.get("result") == "PASS"):
        return None
    old = str(last.get("codeSha") or "")
    if not old or old == code or last.get("command") != want or last.get("setup", "") != setup:
        return None
    if not docs_only_between(kit, old, code):
        return None
    red = checks.red_then(last, configured, known or [])
    if red is None:
        return None
    own = checks.spec_ids(kit.cwd)
    return checks.Outcome(
        ran=True, commands=[str(c["command"]) for c in configured], known_red=red,
        proved=[
            r for c in configured if checks.named(c) not in red
            for r in checks.credited(c, own, str(getattr(kit.change, "slug", "") or ""))
        ],  # fmt: skip
        transcript=f"docs only since the checks passed on {old[:12]}: not run again",
    )  # fmt: skip


def foreign_checkout(kit: Kit, slug: str) -> str:
    """Why `kit.cwd` is not a checkout the engine made for this run (`<repo>/.worktrees/<slug>-*`,
    see native.ensure_worktree); empty when it is. The repo root and a developer's own worktree,
    inside `.worktrees/` or not, are never ours to clean."""
    code, out = kit.shell.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], kit.cwd
    )
    cwd = kit.cwd.resolve()
    if code != 0 or not out.strip():
        return f"{cwd} has no git repository"
    mine = Path(out.strip()).resolve().parent / ".worktrees"
    if slug and cwd.parent == mine and cwd.name.startswith(f"{slug}-"):
        return ""
    return f"{cwd} is not a `{slug}-*` checkout under {mine}"


def clean_checkout(kit: Kit, slug: str) -> str:
    """A verifier gets a clean checkout: whatever an earlier run (a dev server, a generator)
    left uncommitted is gone, so the read-only verifier and the local gate see the candidate
    alone. Only a worktree the engine created for this run is touched, never the repo root or a
    developer's own worktree, and `changes/` (the evidence earlier steps wrote) is kept. Returns
    why the clean was skipped, or an empty string."""
    if why := foreign_checkout(kit, slug):
        return why
    keep = ":(exclude)changes"
    kit.shell.run(
        ["git", "restore", "--staged", "--worktree", "--source=HEAD", "--", ".", keep], kit.cwd
    )
    kit.shell.run(["git", "clean", "-fdq", "-e", "changes", "-e", ".factory"], kit.cwd)
    return ""


SCENARIOS = ("carriedScenarios", "recheckScenarios", "againScenarios")


def withhold(exp: dict[str, Any], rep: Any, gone: set[str]) -> tuple[dict[str, Any], Any]:
    """Leave the hidden checks the owner shipped without out of the request and the report: none
    is owed, none is carried, none can fail the verdict. The report keeps its other rows."""
    if not gone:
        return exp, rep

    def keep(rows: Any) -> list[Any]:
        return [s for s in rows or [] if report._sid(s.get("id") if isinstance(s, dict) else s)
                not in gone]  # fmt: skip

    exp = {**exp, **{k: keep(exp[k]) for k in SCENARIOS if k in exp}}
    return exp, ({**rep, "scenarios": keep(rep.get("scenarios"))} if isinstance(rep, dict) else rep)


def owner_findings(doc: dict[str, Any], kit: Kit) -> list[dict[str, str]]:
    """The findings the owner filed (`factory finding`) that nothing has settled: each is
    re-checked by the agent, by its item id, until a verify passes it or the owner accepts,
    waives or ships it. The ledger holds the passes, so a later grant never drops one. A final
    check's own finding the owner had a builder fix is asked about the same way."""
    from factory_engine.stepkit.risk import in_round, owner_state, parent_record

    recs, run = kit.change.records(), str(doc.get("run") or "")
    held, done = owner_state(parent_record(kit, run))
    rows = {str(r.get("id")) for r in recs if r.get("t") == "owner-check"}
    done |= {
        str(x.get("id"))
        for x in (inputs(doc).get("previous") or {}).get("owner") or []
        if isinstance(x, dict) and x.get("result") == "PASS" and str(x.get("id")) not in rows
    }  # passed before the ledger rows
    said = {str(i["id"]): str(i.get("reason") or "").removeprefix("owner: ")
            for r in recs if r.get("t") == "grant" and r.get("kind") == "fix-round"
            for i in r.get("items") or [] if i.get("review") == "owner"}  # fmt: skip
    said |= {str(r["id"]): str(r.get("finding") or "")
             for r in recs if r.get("t") == "owner-finding" and r.get("id")}  # fmt: skip
    said |= held
    closed = receipts.owner_settled(recs)
    return [
        *({"id": i, "finding": said[i]}
          for i in receipts.owner_open(recs, held, done) if said.get(i)),
        *(x for x in in_round(kit, run, "final-verify") if x["id"] not in closed),
    ]  # fmt: skip


def approved_removals(doc: dict[str, Any], kit: Kit) -> list[dict[str, str]]:
    """The removals `test` grants approve: a whole file (`delete`, empty block) or one block
    (`retire`). The final verify sees every milestone's grants, a milestone's verify its own."""
    final = inputs(doc).get("scope") == "final"
    ms = str(milestone_of(doc).get("id") or "")
    return [
        {"file": str(f), "block": "" if r.get("delete") else str(r.get("block")),
         "why": str(r.get("why") or "")}
        for r in kit.change.records()
        if r.get("t") == "grant" and r.get("kind") == "test"
        and (r.get("delete") or r.get("retire")) and (final or r.get("M") == ms)
        for f in r.get("files") or []
    ]  # fmt: skip


def prepare(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    if not receipts.verify_runs(inputs(doc)):  # lean, a low or normal tier: no agent visit
        return {"skip": True, "output": {}, "log": "lean cadence: no agent verify at this tier"}
    slug = str((inputs(doc).get("change") or {}).get("slug") or "")
    why = clean_checkout(kit, slug)
    log = f"request built; clean skipped: {why}" if why else "request built"
    exp = expected_for(doc, kit)
    seen = None
    if inputs(doc).get("scope") == "final":
        change = inputs(doc).get("change") or {}
        proves = checks_prove(
            kit, str(change.get("approved") or ""), exp["candidate"], known_red_of(kit, change)
        )
        if docs_only(inputs(doc), kit):  # the checks do not run for it: they prove nothing here
            proves = frozenset()
        cand = exp["candidate"]
        since = cache(  # one diff per revision something was seen at
            lambda at: [] if report._same_rev(at, cand) else _diff(kit, "--name-only", at, cand)
        )
        before = unrefuted(kit, inputs(doc).get("previous"), cand)
        carry = carry_over(before, exp, proves, lambda at, row: unreached(since(at), row))
        if light(inputs(doc)):
            code = kit.change.code_sha(exp["candidate"], kit.cwd)
            evidence = builder_evidence(doc, kit)
            seen = proof_check(inputs(doc), evidence, kit)
            hidden = inputs(doc).get("hidden") or {}
            # a retry can come here past `hidden-tests`, on another candidate than theirs
            stale = bool(hidden.get("sha")) and hidden["sha"] != code
            carry = light_carry(
                carry,
                exp,
                evidence,
                before,
                lambda row: (
                    code is not None
                    and (
                        kit.change.code_sha(str(row.get("sha")), kit.cwd) == code
                        or unreached(since(str(row.get("sha"))), row)
                    )
                ),
                lambda req: seen is None or seen.fits.get(req, proof.Fit(True)).ok,
                None if stale else hidden,
                frozenset(str(b.get("req")) for b in (seen.boards if seen else [])),
                change_acs(kit.cwd, inputs(doc).get("change")),
                frozenset(
                    r
                    for r, f in (seen.fits if seen else {}).items()
                    if not f.ok and seen and seen.kinds.get(r) == "ui-flow"
                ),
            )
            if stale:
                why_not = "the hidden tests ran on another candidate, not on this one"
                carry["carriedScenarios"] = [
                    {"id": t["id"], "result": "UNVERIFIED", "observed": why_not}
                    for t in hidden.get("tests") or []
                ]
            carry["why"] = proof_why(seen, carry["recheck"])
        exp.update(carry)
        exp, _ = withhold(exp, None, kit.change.withheld_checks())
    owner = owner_findings(doc, kit) if inputs(doc).get("scope") == "final" else []
    # a plan that was not light has no proof round for a requirement the builders' evidence no
    # longer covers (the candidate's code moved on: a base merge, a parallel milestone): the agent
    # verifies those on the candidate instead of the release parking on `unproven`
    owed_agent = not inputs(doc).get("lightPlan") and bool(exp.get("recheck"))
    if not owner and light(inputs(doc)) and not (seen and seen.boards) and not owed_agent:
        n = len(exp["carried"])  # the light path: code ran the hidden tests, no agent final check
        why = f"final check by code: {n} requirement(s) carried from the builders and hidden tests"
        return {"skip": True, "output": carried_report(exp), "log": f"{log}; {why}"}
    asked = ("recheck", "again", "recheckScenarios", "againScenarios")
    if not owner and exp.get("carried") and not any(exp[k] for k in asked):
        n = len(exp["carried"])  # all of it seen on this very product code
        why = f"carried {n} requirement(s) from the builders or the last final verify, no agent"
        return {"skip": True, "output": carried_report(exp), "log": f"{log}; {why}"}
    removals = approved_removals(doc, kit)
    running = app.begin(inputs(doc), kit.cwd)  # started and doctor-checked in the candidate
    base = str((inputs(doc).get("change") or {}).get("approved") or "")
    log += f"; app: {running['appError']}" if "appError" in running else ""
    return {
        "output": {
            "inputs": {
                "expected": exp,
                "builderEvidence": builder_evidence(doc, kit),
                # what code runs after the visit, and the changed code it does not reach
                "checks": [str(c["command"]) for c in checks.configured(kit.cwd)],
                "uncovered": uncovered_paths(kit, base, exp["candidate"]),
                **({"ownerFindings": owner} if owner else {}),
                **({"testRemovals": removals} if removals else {}),
                **(
                    {"proof": proof_inputs(seen, proof.evidence_dir(kit.cwd, slug))}
                    if seen and (seen.gaps() or seen.boards)
                    else {}
                ),
                **running,
            }
        },
        "log": log,
    }


def known_red_of(kit: Kit, change: dict[str, Any]) -> list[dict[str, str]]:
    """The checks that are red on the base on purpose: the repo's list and the plan's own."""
    return checks.known_red(kit.cwd, readiness.plan_block(kit, change))


def own_words(row: Any, ins: dict[str, Any]) -> Any:
    """A row of the agent's report without what is the engine's to say: where it was seen. A report
    the engine wrote itself (no agent, so no request: `carried_report`) keeps it."""
    if not isinstance(row, dict) or not ins.get("expected"):
        return row
    return {k: x for k, x in row.items() if k not in ("passedAt", "saw")}


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    """`_evaluate`. A report it did not get to judge is kept with `evaluated: False`: the mark is
    the engine's to give, whatever the agent wrote, and a report without it is an older engine's."""
    res, rep = _evaluate(doc, kit), doc.get("output")
    if "output" not in res and isinstance(rep, dict):
        res["output"] = {**rep, "evaluated": False}
    return res


def _evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins, m = inputs(doc), milestone_of(doc)
    exp = ins.get("expected") or expected_for(doc, kit)
    rep = doc.get("output")
    gone = kit.change.withheld_checks()  # the owner shipped without these hidden checks
    exp, rep = withhold(exp, rep, gone)
    change_info = ins.get("change") or {}
    skipped = docs_only(ins, kit)
    known = known_red_of(kit, change_info)
    gate = (
        checks.Outcome(transcript="docs only: ci-paths.json selects no job")
        if skipped
        else docs_since_proven(kit, exp["candidate"], str(ins.get("setup") or ""), known)
        or checks.run_checks(  # code, not the model, runs the project's checks
            kit,
            exp["candidate"],
            str(change_info.get("approved") or ""),
            str(ins.get("setup") or ""),
            known,
        )
    )
    if not gate.ok and gate.env:  # a broken environment is not a code bug: no builder can fix it
        return {
            "outcome": "unverified",
            "retry": False,
            "log": "check environment: " + gate.tails(),
        }
    if not gate.ok:
        return {"outcome": "bug", "log": f"{told.CHECKS_FAILED} {gate.tails()}"}
    seen = gate.header().splitlines()[0] if gate.unchecked else ""  # said in every verdict's log
    if gate.ran:  # the repo's own checks, for the release PR's proof
        kit.change.add(
            {"t": "evidence", "kind": "checks", "M": m["id"], "result": gate.status.upper(),
             "codeSha": kit.change.code_sha(exp["candidate"], kit.cwd),
             "command": "; ".join(gate.commands) or "-", "setup": str(ins.get("setup") or ""),
             "knownRed": gate.known_red}
        )  # fmt: skip
    if gate.blocks and ins.get("scope") == "final":  # the release is never built on no checks
        return {"outcome": "unproven", "log": UNCHECKED + "\n" + seen}
    if not receipts.verify_runs(ins):  # the checks above are this milestone's verification
        return {
            "outcome": "passed",
            "log": "\n".join(
                x for x in ("lean cadence: checks in code, no agent verify", seen) if x
            ),
        }
    clash = ""
    if isinstance(rep, dict) and (bad := report.invalid(rep.get("requirements"))):
        return {"outcome": "unverified", "retry": True, "log": "; ".join(bad)}  # before any proof
    if isinstance(rep, dict) and (bad := baseline.deviation_problems(rep)):
        return {"outcome": "unverified", "retry": True, "log": "; ".join(bad)}
    if isinstance(rep, dict):  # once: routing and the evidence file read the same rows
        rows = [own_words(r, ins) for r in report.normalized(rep.get("requirements"))]
        rep = {**rep, "requirements": with_carried(rows, exp)}
    if isinstance(rep, dict) and gate.proved:  # a requirement the gate proves needs no model row
        last = looks(kit, str(kit.change.code_sha(exp["candidate"], kit.cwd)))
        bad = [r for r, said in last.items() if said == "FAIL"]
        rows = proven(rep.get("requirements"), exp, gate, exp["candidate"], bad)
        rep = {**rep, "requirements": rows}
        clash = contradictions(rows, gate, exp["candidate"])
    if isinstance(rep, dict):  # the light path's code-run tests, or what an earlier visit saw
        looked = [own_words(s, ins) for s in rep.get("scenarios") or []]
        rep = unlooked({**rep, "scenarios": with_scenarios(looked, exp), "evaluated": True}, exp)
    # the light path's hidden tests ran in code (`hidden-tests`): no agent owes a scenario
    owed = kit.change.holdout_ids() if ins.get("scope") == "final" and not light(ins) else []
    owed = [i for i in owed if report._sid(i) not in gone]
    chk = report.check(rep, exp, owed)
    if not chk.ok or rep is None:
        return {"outcome": "unverified", "retry": True, "log": "; ".join(chk.problems)}
    if rec := baseline.deviations_record(rep):
        kit.change.add(rec)
    code = kit.change.code_sha(exp["candidate"], kit.cwd)
    record_owner_checks(kit, m["id"], ins, rep, str(code))
    outcome = report.outcome_of(chk.rows, chk.scenarios)
    # an Important finding is a follow-up, never a failure: only a failing run blocks
    items = [{"reason": f"verify: {format_finding(f)}", "finding": f}
             for f in chk.findings if is_blocking(f)]  # fmt: skip
    if exp.get("holdoutsMissing"):
        items.append({"reason": MISSING_SCENARIOS})
    log = record_verify(kit, m["id"], exp, chk, str(code), report.verdict_of(rep, exp, owed))
    if outcome == "unverified" and (why := unproven(chk.rows, exp, ins.get("scope"))):
        if light(ins) and ins.get("lightPlan"):  # a light plan's builder never supplied proof here
            reasons = proof_reasons(kit, chk.rows, exp)  # the engine's, never the verifier's text
            # nothing a capture or a command could show (kind `other`): named once, no round
            rerun = {
                r.get("req")
                for r in kit.change.records()
                if r.get("t") == "evidence" and r.get("command")
            }  # a command can prove it
            nocap = {i: v for i, v in reasons.items()
                     if v.startswith(f"{i} (other): ") and i not in rerun}  # fmt: skip
            reasons = {i: v for i, v in reasons.items() if i not in nocap}
            nocap = {i: f"{i} (other): not provable by capture" for i in nocap}
            return {"outcome": "proof", "log": "\n".join([*reasons.values(), *nocap.values()]),
                    "items": items,
                    "output": {**rep, "proofReasons": reasons, "notCapturable": nocap}}  # fmt: skip
        return {"outcome": "unproven", "log": why + "\n" + log, "items": items, "output": rep}
    # the fix round's grant
    touched = touched_line(rep, may_name(kit)) if outcome in ("bug", "gap") else ""
    return {"outcome": outcome, "log": "\n".join(x for x in (seen, clash, log, touched) if x),
            "items": items, "output": rep}  # fmt: skip


def record_owner_checks(kit: Kit, ms: str, ins: dict[str, Any], rep: Any, code: str) -> None:
    """The verifier's `owner` rows, one ledger row per finding it was asked about (by id): the
    only thing that closes an owner finding, and what the release PR's receipts read."""
    asked = {str(x.get("id")) for x in ins.get("ownerFindings") or [] if isinstance(x, dict)}
    for row in (rep.get("owner") or []) if isinstance(rep, dict) else []:
        if isinstance(row, dict) and str(row.get("id")) in asked and row.get("result") in (
            "PASS", "FAIL"):  # fmt: skip
            kit.change.add({"t": "owner-check", "M": ms, "id": str(row["id"]),
                            "result": row["result"], "codeSha": code})  # fmt: skip


LABELS = ("bug", "gap", "builder", "carried", "hidden-tests")  # anything else is free text


def may_name(kit: Kit) -> Callable[[str], bool]:
    """Whether a path the checker names may be told: one of the repo's, else no hidden file's."""
    try:
        hidden, spec = kit.change.hidden_text(), kit.change.spec_text()
    except OSError:
        return lambda p: (kit.cwd / p).exists()
    return lambda p: (kit.cwd / p).exists() or bool(told.public(p, hidden, spec))


def record_verify(
    kit: Kit, ms: str, exp: dict[str, Any], chk: report.Checked, code: str, verdict: str
) -> str:
    """The checked report as ledger records: one `verify` row per PASS or FAIL requirement (an
    UNVERIFIED one is not delivered and has no row), then the report-wide row, which is FAIL only
    for a failure no row names (a holdout or a neighbouring flow). A failing report charges one
    `gap` attempt, which builder-fix reads as the round's cost."""
    cand, digest = str(exp["candidate"]), exp.get("holdoutDigest")
    rows = [(r, chk.rows[r["id"]]) for r in exp["requirements"] if r["id"] in chk.rows]
    rows = [(r, row) for r, row in rows if row["result"] in ("PASS", "FAIL")]
    named = may_name(kit)
    hidden, spec, ids, same = [], "", [], False
    try:  # compared with the very files the checker was given, else none of its words is kept
        hidden, spec = kit.change.hidden_text(), kit.change.spec_text()
        ids, same = kit.change.holdout_ids(), kit.change.holdout_digest() == digest
    except OSError:
        pass

    def said(row: dict[str, Any]) -> dict[str, Any]:
        """The checker's words that hold nothing of a hidden scenario (`told`), for its repair."""
        parts = row.get("forBuilder") if row["result"] == "FAIL" else None
        words = {k: told.plain(parts.get(k), hidden, spec, ids) for k, _ in told.PARTS} if (
            same and isinstance(parts, dict)) else {}  # fmt: skip
        return {"told": words} if words and all(words.values()) else {}

    def line(text: Any, n: int) -> str:
        text = " ".join(str(text or "").split())
        return text[:n] if same and told.public(text[: told.LONGEST], hidden, spec, ids) else ""

    def places(row: dict[str, Any]) -> dict[str, Any]:
        found = [touched_line({"requirements": [{"result": "FAIL", "instances": [i]}]}, named)
                 and str(i).split()[0] for i in row.get("instances") or []]  # fmt: skip
        return {"instances": [x for x in found if x]} if any(found) else {}


    recs: list[dict[str, Any]] = [
        {"t": "verify", "M": ms, "req": r["id"], "codeSha": code, "inputHash": r["inputHash"],
         "digest": digest, "result": row["result"], "revision": cand,
         "label": row.get("label") if row.get("label") in LABELS else None,
         "command": line(row.get("command"), 200),
         "observed": line(row.get("observed"), 300), **said(row), **places(row)}
        for r, row in rows
    ]  # fmt: skip
    # the hidden checks' results, by id only (never their contents): the release PR's proof. Not a
    # `verify` row with a `req`: a builder is told which requirement rows fail, never a scenario id
    for s in chk.scenarios:  # private: the ledger is the builder's to read
        kit.change.add_hidden(
            {"M": ms, "check": report._sid(s.get("id")), "codeSha": code, "result": s.get("result")}
        )
    failed = [r["id"] for r, row in rows if row["result"] == "FAIL"]
    wide = verdict == "FAIL" and not failed
    recs.append(
        {"t": "verify", "M": ms, "req": "*report*", "codeSha": code, "inputHash": "",
         "digest": digest, "result": "FAIL" if wide else "PASS", "revision": cand}
    )  # fmt: skip
    for rec in recs:
        kit.change.add(rec)
    if not rows:  # nothing exercised: unverified, never a failure to fix
        return f"{ms}: every requirement is UNVERIFIED at code {code}"
    if not failed and not wide:
        return f"{ms} {len(rows)} requirement(s) PASS at code {code}"
    n = 1 + sum(
        1 for r in kit.change.records()
        if r.get("t") == "attempt" and r.get("kind") == "gap" and r.get("M") == ms
    )  # fmt: skip
    names = ", ".join(failed) or "report-wide FAIL"
    what = f"{ms} fails verification: {names}"
    kit.change.add({"t": "attempt", "kind": "gap", "M": ms, "what": what, "n": n})
    return f"{what} at code {code} (gap round {n})"


def unproven(rows: dict[str, dict[str, Any]], exp: dict[str, Any], scope: Any) -> str:
    """The reason a requirement has no PASS at the candidate, or "". integrate, delta and
    release-pr refuse on exactly that, so the flow parks here instead of running the stations
    after it for a candidate the gate will refuse (defect 71). A scenario alone stays an item."""
    ids = [r["id"] for r in exp["requirements"] if rows[r["id"]].get("result") != "PASS"]
    if not ids:
        return ""
    seen = str(rows[ids[0]].get("observed") or "").strip().splitlines() or ["-"]
    label = "final verify" if scope == "final" else "verify"
    return f"{label}: {', '.join(ids)} UNVERIFIED at {exp['candidate'][:12]}: {seen[0][:160]}"


def proof_reasons(kit: Kit, rows: dict[str, dict[str, Any]], exp: dict[str, Any]) -> dict[str, str]:
    """For each requirement with no PASS: `req-n (kind): why`, from the proof check's own verdict
    (the `proof` ledger record `prepare` filed, see `proof_why`). The verifier's free text can
    quote a hidden scenario, so it is never part of it; a builder reads these."""
    rec: dict[str, Any] = next(
        (r for r in reversed(kit.change.records()) if r.get("t") == "proof"), {}
    )
    kinds, gaps = rec.get("kinds") or {}, rec.get("gaps") or {}
    none = "no builder proof of the candidate's code, and no hidden test covers it"
    return {
        r["id"]: f"{r['id']} ({kinds.get(r['id'], 'other')}): {gaps.get(r['id']) or none}"
        for r in exp["requirements"]
        if rows[r["id"]].get("result") != "PASS"
    }


def proven(
    rows: Any, exp: dict[str, Any], gate: checks.Outcome, cand: str,
    refuted: Collection[str] = (),
) -> list[dict[str, Any]]:  # fmt: skip
    """The report's rows with the gate-proved requirements the model could not verify (UNVERIFIED
    or no row) replaced by the check's own PASS. A FAIL the model observed stays: the check
    passing does not erase it, the contradiction goes to a builder as a bug, so its `gap` label
    is dropped (a FAIL without a label is a bug, in the outcome and in the 1.x evidence file). So
    does one an earlier look at this code saw (`refuted`) and nobody looked at since."""
    rows = [r for r in rows or [] if isinstance(r, dict)]
    failed = {r.get("id") for r in rows if r.get("result") == "FAIL"} | set(refuted)
    keep = [
        {k: x for k, x in r.items() if k != "label"} if r.get("id") in gate.proved else r
        for r in rows
        if r.get("id") not in gate.proved or r.get("id") in failed
    ]
    mine = [
        {
            "id": r["id"], "result": "PASS", "inputHash": r["inputHash"], "candidate": cand,
            "expected": "the project's check passes", "observed": f"check PASS at {cand[:12]}",
            "command": CHECK_RUN,
        }
        for r in exp["requirements"] if r["id"] in gate.proved and r["id"] not in failed
    ]  # fmt: skip
    return [*keep, *mine]


def contradictions(rows: list[dict[str, Any]], gate: checks.Outcome, cand: str) -> str:
    """One line per gate-proved requirement the model saw FAIL, for the log."""
    return "\n".join(
        f"{r['id']}: the check that proves it passed at {cand[:12]}, the verifier observed FAIL"
        for r in rows if r.get("id") in gate.proved and r.get("result") == "FAIL"
    )  # fmt: skip
