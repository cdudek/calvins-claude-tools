"""What a builder may be told about a failed verify: the requirement, and in the checker's own words
what was done in the app, what happened and what the requirement expects.

The checker reads the hidden scenarios, so its words pass only when they show nothing of them: no
quote, number, file, name or step list that the approved requirements do not say too. Words that
cannot be told apart safely are left out whole, and the builder gets the requirement alone."""

from __future__ import annotations

import re
from collections.abc import Collection
from functools import lru_cache
from typing import Any

PARTS = (("did", "Done in the app"), ("saw", "What happened"), ("expected", "What it expects"))
LONGEST = 400  # characters of one part
RUN = 5  # this many words in the same order as in a hidden file are a quote
_NAMED = re.compile(r"scenario|holdout|hidden|acceptance (?:test|check)|\bgiven\b.+\bwhen\b", re.I)
_LISTED = re.compile(
    r"\n|^(?:\d+[.)]|[-*])\s|\s\d+[.)]\s.*\s\d+[.)]\s|\bstep \d|(?:->|→).*(?:->|→)", re.I
)
_WORD = re.compile(r"\w+")
_QUOTED = re.compile(r"[\"“”„«»`]([^\"“”„«»`]+)[\"“”„«»`]|(?<!\w)'([^']+)'(?!\w)")
_LITERAL = re.compile(r"[\"“„«`]([^\"“”„«»`\n]+)[\"”“»`]|(?<!\w)'([^'\n]+)'(?!\w)")
_FILE = re.compile(r"/|\w\.[a-z]{1,5}\b|\breq-\d", re.I)  # would widen what the repair may edit
CHECKS_FAILED = "the project's checks failed:"  # what follows is their output, nobody's words
_VERDICT = re.compile(r"^(\S+) fails verification: .* at code \S+ \(gap round \d+\)", re.M)
_TOUCHES = re.compile(r"^\(the fix touches .*\)$", re.M)
_EXACT = re.compile(r"[\w./:#@-]*[\d/._@#][\w./:#@-]*")  # a number, a path, a file, an identifier


@lru_cache(maxsize=512)  # the hidden files are asked about for every row
def _flat(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


@lru_cache(maxsize=512)
def _runs(text: str) -> set[str]:
    words = _WORD.findall(text.lower())
    return {" ".join(words[i : i + RUN]) for i in range(len(words) - RUN + 1)}


@lru_cache(maxsize=512)
def _exact(text: str) -> set[str]:
    return {t.strip(".:-/") for t in _EXACT.findall(text.lower())} - {""}


@lru_cache(maxsize=512)
def _literals(hidden: str) -> set[str]:
    """The sample values of the hidden files: what stands in quotes there, but for a plain word."""
    found = {a or b for a, b in _LITERAL.findall(hidden)}
    return {_flat(x) for x in found if re.search(r"[A-Z\W\d_]", x)} - {""}


def public(text: Any, hidden: list[str], spec: str, ids: Collection[str] = ()) -> str:
    """`text` on one line, or "" when it shows something of the `hidden` files that `spec` (what
    the builder has) does not say."""
    text = str(text or "").strip()
    if not text or len(text) > LONGEST or _NAMED.search(text) or _LISTED.search(text):
        return ""
    if any(re.search(rf"(?<!\w){re.escape(i)}(?!\w)", text, re.I) for i in ids if i):
        return ""
    secret, known = f" {_flat(' '.join(hidden))} ", f" {_flat(spec)} "
    said = f" {_flat(text)} "
    if any(f" {x} " in said and f" {x} " not in known for h in hidden for x in _literals(h)):
        return ""
    for quote in (_flat(a or b) for a, b in _QUOTED.findall(text)):
        if quote and f" {quote} " in secret and f" {quote} " not in known:
            return ""
    if (_exact(text) & _exact(" ".join(hidden))) - _exact(spec):
        return ""
    if any(_runs(text) & _runs(h) - _runs(spec) for h in hidden):
        return ""
    return " ".join(text.split())


def plain(text: Any, hidden: list[str], spec: str, ids: Collection[str] = ()) -> str:
    """`public`, for the words of a repair order: they name no file and no other requirement."""
    return "" if _FILE.search(str(text or "")) else public(text, hidden, spec, ids)


def order(log: str, records: list[dict[str, Any]], ms: Any) -> str:
    """What the fix step of a failed verify reads: made here from the engine's own rows, because
    `log` begins with the checker's whole answer. After the checks' mark stands only their output.
    A log of an engine before 2.25.51 has no mark; its verdict line says a requirement failed."""
    verdict = [m for m in _VERDICT.finditer(log) if m[1] == str(ms)]
    # the engine writes last: a mark before its verdict line is the checker's own text
    if log.rfind(CHECKS_FAILED) > (verdict[-1].start() if verdict else -1):
        return CHECKS_FAILED + log.rpartition(CHECKS_FAILED)[2]
    if not verdict:
        return feedback([], ms, "-", "verify")
    touched = _TOUCHES.findall(log[verdict[-1].end():])
    return "\n".join([feedback(records, ms, None, "verify"), *touched[-1:]])


def feedback(records: list[dict[str, Any]], ms: Any, code: str | None, who: str) -> str:
    """The last verify report of `ms`, as a builder may read it, when it is about `code` (None:
    any). Never the checker's log."""
    last: dict[str, dict[str, Any]] = {}
    for r in records:
        if r.get("t") == "verify" and r.get("M") == ms and r.get("req"):
            if "*report*" in last:  # it ends a report: this row begins the next
                last = {}
            last[r["req"]] = r
    if code and any(r.get("codeSha") != code for r in last.values()):
        last = {}
    failed = {q: r for q, r in sorted(last.items()) if r.get("result") == "FAIL"}
    if ids := [q for q in failed if q != "*report*"]:
        lines = [f"{who}: requirement(s) {', '.join(ids)} fail. Fix the behaviour they describe."]
        for q in ids:
            if told := failed[q].get("told"):
                lines.append(f"- {q}: " + " ".join(f"{name}: {told[key]}" for key, name in PARTS))
        return "\n".join(lines)
    if failed:
        return f"{who}: a hidden acceptance check failed. Re-check each requirement end to end."
    return f"{who}: the project's checks failed on this candidate. Run them and fix what fails."
