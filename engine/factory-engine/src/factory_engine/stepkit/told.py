"""What a builder may be told about a failed verify: the requirement, and in the checker's own words
what was done in the app, what happened and what the requirement expects.

The checker reads the hidden scenarios, so its words pass only when they show nothing of them: no
quote, number, file, name or step list that the approved requirements do not say too. Words that
cannot be told apart safely are left out whole, and the builder gets the requirement alone."""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any

PARTS = (("did", "Done in the app"), ("saw", "What happened"), ("expected", "What it expects"))
LONGEST = 400  # characters of one part
RUN = 5  # this many words in the same order as in a hidden file are a quote
_NAMED = re.compile(r"scenario|holdout|hidden|acceptance (?:test|check)|\bgiven\b.+\bwhen\b", re.I)
_LISTED = re.compile(r"\n|(?:^|\s)(?:\d+[.)]|[-*])\s|\bstep \d|->|→", re.I)
_WORD = re.compile(r"\w+")
_QUOTED = re.compile(r"[\"“”„«»`]([^\"“”„«»`]+)[\"“”„«»`]|(?<!\w)'([^']+)'(?!\w)")
_EXACT = re.compile(r"[\w./:#@-]*[\d/._@#][\w./:#@-]*")  # a number, a path, a file, an identifier


def _flat(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


def _runs(text: str) -> set[str]:
    words = _WORD.findall(text.lower())
    return {" ".join(words[i : i + RUN]) for i in range(len(words) - RUN + 1)}


def _exact(text: str) -> set[str]:
    return {t.strip(".:-/") for t in _EXACT.findall(text.lower())} - {""}


def public(text: Any, hidden: list[str], spec: str, ids: Collection[str] = ()) -> str:
    """`text` on one line, or "" when it shows something of the `hidden` files that `spec` (what
    the builder has) does not say."""
    text = str(text or "").strip()
    if not text or len(text) > LONGEST or _NAMED.search(text) or _LISTED.search(text):
        return ""
    if any(re.search(rf"(?<!\w){re.escape(i)}(?!\w)", text, re.I) for i in ids if i):
        return ""
    secret, known = f" {_flat(' '.join(hidden))} ", f" {_flat(spec)} "
    for quote in (_flat(a or b) for a, b in _QUOTED.findall(text)):
        if quote and f" {quote} " in secret and f" {quote} " not in known:
            return ""
    if (_exact(text) & _exact(" ".join(hidden))) - _exact(spec):
        return ""
    if any(_runs(text) & _runs(h) - _runs(spec) for h in hidden):
        return ""
    return " ".join(text.split())


def feedback(records: list[dict[str, Any]], ms: Any, code: str | None, who: str) -> str:
    """The verify rows of `ms` on this candidate, as a builder may read them. Never the checker's
    log. No `code`: the candidate the last row is about."""
    mine = [r for r in records if r.get("t") == "verify" and r.get("M") == ms and r.get("req")]
    code = code or (mine[-1].get("codeSha") if mine else None)
    last = {r["req"]: r for r in mine if r.get("codeSha") == code}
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
