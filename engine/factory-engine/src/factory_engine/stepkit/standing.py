"""Where a requirement and a milestone stand, decided in one place from the ledger, the last final
report and what Git says changed. Nothing here reads or writes anything: the callers hand it in.

A requirement is `seen` (somebody or a configured check saw it pass on this very code), `holds` (it
passed on earlier code and nothing since can reach it), `red on base` (its check fails without the
change too), `waived` by the owner, or `not verified`. Only the first two are proven. For one that
is not verified, `recorded` tells a pass the ledger holds for this code but nobody saw here (the
final check looks once more) from no pass at all (the receipts refuse).

A milestone is `open`, `handed over` (its pull request waits), `merged`, `reopened` after a merge,
or `held` for a person."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_engine.stepkit import checks, report

Records = list[dict[str, Any]]
SEEN, HOLDS, RED, WAIVED, NOT_VERIFIED = "seen", "holds", "red on base", "waived", "not verified"
OPEN, HANDED, MERGED, REOPENED, HELD = "open", "handed over", "merged", "reopened", "held"
CHECK_RUN = "the engine's own check run"  # the `command` of a row only a configured check proves


@dataclass(frozen=True)
class Standing:
    state: str
    why: str
    at: str = ""  # the commit or code sha the answer rests on
    recorded: bool = False  # the ledger holds a verifier's pass for this code

    @property
    def proven(self) -> bool:
        return self.state in (SEEN, HOLDS)


# ---- what a pass on earlier code is still worth ----

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$"
)


def is_doc(path: str) -> bool:
    """Documentation: `docs/**`, and markdown at the root. Elsewhere it can be a part of the product
    (a prompt, a page's copy)."""
    page = path.lower().endswith((".md", ".mdx")) and "/" not in path
    return page or path.startswith("docs/")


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


# ---- a requirement ----


@dataclass(frozen=True)
class Candidate:
    """What is known about the code that is to ship."""

    recs: Records
    code: str
    holdout: str | None
    last: Any = None  # the last final report; one this engine refused is none
    code_of: Callable[[str], str | None] = lambda rev: None
    changed_since: Callable[[str], list[str] | None] = lambda rev: None
    waived: Collection[str] = ()
    red_on_base: Collection[str] = ()  # requirements whose check is listed as red on the base

    def report(self) -> dict[str, Any] | None:
        ok = isinstance(self.last, dict) and self.last.get("evaluated") is not False
        return self.last if ok else None


def shown(c: Candidate, row: dict[str, Any], recorded: bool = False) -> Standing:
    """What a row of the last final report is worth on the candidate's code."""
    rep = c.report() or {}
    evaluated, was = rep.get("evaluated") is True, str(rep.get("testedRevision") or "")
    if evaluated and row.get("result") == "PASS" and row.get("command") == CHECK_RUN:
        return Standing(SEEN, "a configured check of the project proves it", was, recorded)
    at = seen_at(row, was, evaluated)
    if at == "":
        said = str(row.get("result") or "nothing")
        return Standing(NOT_VERIFIED, f"the last final check says {said}", was, recorded)
    if at == "unknown":
        why = "an older engine's report does not say where it was seen"
        return Standing(NOT_VERIFIED, why, was, recorded)
    if c.code and c.code_of(at) == c.code:
        return Standing(SEEN, "seen on this code", at, recorded)
    if unreached(c.changed_since(at), row):
        return Standing(HOLDS, "nothing changed since can reach it", at, recorded)
    return Standing(NOT_VERIFIED, "code that can reach it changed since", at, recorded)


def requirement(c: Candidate, req: str) -> Standing:
    if req in c.waived:
        return Standing(WAIVED, "the owner ships without it")
    row = next((r for r in reversed(c.recs) if r.get("t") == "verify" and r.get("req") == req
                and r.get("codeSha") == c.code), None)  # fmt: skip
    if row is None or row.get("result") != "PASS" or row.get("digest") != c.holdout:
        if req in c.red_on_base:
            return Standing(RED, "its check fails on the base too", c.code)
        why = ("no verifier looked at this code" if row is None
               else "the hidden checks changed since" if row.get("result") == "PASS"
               else f"the verifier says {row.get('result')}")  # fmt: skip
        return Standing(NOT_VERIFIED, why, c.code)
    rep = c.report()
    rows = {r.get("id"): r for r in report.normalized(rep.get("requirements"))} if rep else {}
    if req in rows:
        return shown(c, rows[req], recorded=True)
    if rep and rep.get("testedRevision") and rep.get("evaluated") is not True:
        why = "an older engine took the pass to the ledger only"
        return Standing(NOT_VERIFIED, why, c.code, recorded=True)
    return Standing(SEEN, "the verifier's pass for this code", c.code, recorded=True)


def already_holds(recs: Records, ms: str, req: str) -> Standing:
    """Of a requirement nothing was built for: does the newest word on it, a verifier's or this
    milestone's builder's live proof, say that it passes? A later FAIL takes a pass back, and a
    later pass clears that again, also the release's, which is filed under its last milestone. But
    another milestone's look counts only once this one saw it pass: that one has other code."""
    last: dict[str, Any] | None = None
    own = False
    for r in recs:
        mine = r.get("M") == ms and r.get("t") in ("verify", "evidence")
        if not (mine or (own and r.get("t") == "verify")) or r.get("req") != req:
            continue
        own = own or (mine and r.get("result") == "PASS")
        # a builder's visit that could not drive it says nothing against a verifier's pass
        weak = r["t"] == "evidence" and r.get("result") not in ("PASS", "FAIL")
        if not (weak and last and last["t"] == "verify"):
            last = r
    if last is None:
        return Standing(NOT_VERIFIED, "nobody looked at it")
    at, said = str(last.get("codeSha") or last.get("sha") or ""), str(last.get("result"))
    if said == "PASS":
        return Standing(SEEN, "it passes without a change", at, recorded=True)
    return Standing(NOT_VERIFIED, f"the last look says {said}", at)


# ---- a milestone ----


def release(recs: Records, held: str = "") -> Standing:
    """Where the whole run's release stands: its pull request, then its merge."""
    now = Standing(OPEN, "it has no pull request yet")
    for r in recs:
        if r.get("t") == "handoff" and r.get("final"):
            now = Standing(HANDED, str(r.get("url") or r.get("pr") or "its pull request"))
        elif r.get("t") == "merged" and r.get("kind") == "release":
            at = str(r.get("sha") or r.get("codeSha") or "")
            now = Standing(MERGED, "its pull request is merged", at)
    return Standing(HELD, held) if held and now.state == OPEN else now


def milestone(recs: Records, ms: str, held: str = "") -> Standing:
    """`held`: what a person must do before it can go on. The rows are read in order: a reopening
    takes a merge back until it merges again. The release's own merge row names no milestone, and
    a partial release leaves some out, so it says nothing about one."""
    now = Standing(OPEN, "it is not merged")
    for r in recs:
        kind = r.get("t")
        if r.get("M") != ms:
            continue
        if kind == "merged":
            at = str(r.get("headSha") or r.get("sha") or r.get("codeSha") or "")
            now = Standing(MERGED, "it is merged", at)
        elif kind == "handoff" and not r.get("final") and now.state != MERGED:
            pr = str(r.get("url") or r.get("pr") or "its pull request")
            now = Standing(HANDED, f"{pr} waits for its merge", str(r.get("headSha") or ""))
        elif kind == "reopen":  # one row per task
            why = str(r.get("why") or "a recovery owes it work again")
            now = Standing(REOPENED if now.state in (MERGED, REOPENED) else OPEN, why, now.at)
    return Standing(HELD, held, now.at) if held and now.state != MERGED else now
