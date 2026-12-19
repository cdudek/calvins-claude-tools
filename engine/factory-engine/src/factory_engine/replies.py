"""Plain-word replies to a question: `a`, `2`, `option B`, or words of one option's label.

Nothing is guessed: a reply that matches no option, or more than one, is ambiguous and the engine
answers it with the list of options instead of picking.
"""

from __future__ import annotations

import re
from typing import Any

REPLY_MARK = "<!-- factory:reply -->"  # on every comment the engine writes as a reply
_FILLER = {"it", "the", "a", "an", "to", "of", "and", "up", "on", "in", "is", "as", "this",
           "that", "please", "i", "go", "with", "for", "option", "take", "do"}  # fmt: skip


def _stem(word: str) -> str:
    return re.sub(r"(ing|ed|es|s)$", "", word) if len(word) > 4 else word


def _words(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"[a-z0-9]+", text.lower())} - _FILLER


def parse_reply(body: str, options: list[dict[str, Any]]) -> str | None:
    """The key of the one option the reply names, else None (ambiguous or unmatched). Numbers
    follow the order the options are shown in."""
    text = re.sub(r"[^\w\s]", "", body.strip().lower()).strip()
    keys = [str(o["key"]) for o in options]
    if (m := re.fullmatch(r"(?:option\s+)?([a-z])", text)) and m[1] in keys:
        return m[1]
    if m := re.fullmatch(r"(?:option\s+)?(\d)", text):
        return keys[int(m[1]) - 1] if 1 <= int(m[1]) <= len(keys) else None
    said = _words(text)
    hits = [str(o["key"]) for o in options if said & _words(str(o["label"]))]
    return hits[0] if len(hits) == 1 else None


def ambiguity_reply(options: list[dict[str, Any]]) -> str:
    lines = [REPLY_MARK, "I could not tell which option you mean, so I did nothing. Options:"]
    lines += [f"- **{o['key']}** (or `{i}`): {o['label']}" for i, o in enumerate(options, 1)]
    return "\n".join([*lines, "", "Reply with the letter or the number, for example `a`."])
