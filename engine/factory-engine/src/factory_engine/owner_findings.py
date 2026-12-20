"""`factory finding`: the findings the owner raises themselves, read from flags or a markdown file.

    ## blocker src/app/App.tsx:20 The app never mounts the shell
    The body: what the owner saw and what it should be. Any number of lines.

One `##` heading per finding: severity (`blocker` or `major`), `file[:line]`, the title; the lines
under it are the body. Each becomes a finding dict (`severity`, `file`, `line`, `message`) the way
a review reports one, so the fix round reads it like any other.
"""

from __future__ import annotations

import re
from typing import Any

SEVERITIES = ("blocker", "major")
_HEAD = re.compile(r"^##\s+(\w+)\s+(\S+)\s+(.+?)\s*$")


class FindingError(ValueError):
    pass


def finding(
    severity: str, where: str, title: str, body: str = "", extra: tuple[str, ...] = ()
) -> dict[str, Any]:
    """One finding; `where` is `file` or `file:line`, `extra` the other files its fix touches."""
    if severity not in SEVERITIES:
        raise FindingError(f"severity `{severity}`: use one of {', '.join(SEVERITIES)}")
    path, _, line = where.partition(":")
    for p in (path, *extra):
        if not p or p.startswith("/") or ".." in p.split("/") or re.search(r"[\s*?\[\]]", p):
            raise FindingError(f"file `{p}`: a path inside the repository, no spaces or globs")
    if line and not line.isdigit():
        raise FindingError(f"`{where}`: the line after the colon must be a number")
    text = " ".join(f"{title.strip()}. {body}".split()) if body.strip() else " ".join(title.split())
    if not title.strip():
        raise FindingError("a finding needs a title")
    out: dict[str, Any] = {"severity": severity, "file": path, "line": int(line) if line else None,
                           "message": text}  # fmt: skip
    if extra:
        out["files"] = [path, *extra]
    return out


def parse(text: str) -> list[dict[str, Any]]:
    """The findings of a markdown file; anything before the first heading is ignored."""
    found: list[dict[str, Any]] = []
    head: re.Match[str] | None = None
    body: list[str] = []

    def close() -> None:
        if head:
            found.append(finding(head[1].lower(), head[2], head[3], " ".join(body)))

    for ln in text.splitlines():
        if m := _HEAD.match(ln):
            close()
            head, body = m, []
        elif ln.startswith("## "):
            raise FindingError(f"`{ln}`: write `## <blocker|major> <file[:line]> <title>`")
        elif head:
            body.append(ln.strip())
    close()
    if not found:
        raise FindingError(
            "no finding in the file: write `## <blocker|major> <file[:line]> <title>`"
        )
    return found
