"""The design boards a change is compared with: can they be rendered at all?

A board is an HTML file (`docs/design/Main.dc.html`). One that loads a script or stylesheet the
repository does not hold (`./support.js`) shows its `{{placeholders}}` as text and every state
stacked, so a screen "compared with it by vision" was compared with nothing. Code reads the boards
the change names and says so, instead of leaving the verifier to compare against a broken picture.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from factory_engine.basetip import change_doc

NAMES = ("change.md", "delta.md", "ux.md", "plan.md")
_PATH = re.compile(r"[\w@%+./-]+\.html?\b")
_REF = re.compile(
    r"""<(?:script\b[^>]*?\bsrc|link\b[^>]*?\bhref)\s*=\s*["']([^"']+)["']""", re.I | re.S
)
_PLACEHOLDER = re.compile(r"\{\{[^{}]*\}\}")
_CODE = re.compile(r"<(script|style)\b.*?</\1\s*>", re.I | re.S)
_REMOTE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.I)


def _bare(ref: str) -> str:
    return ref.split("?")[0].split("#")[0]


def board_files(root: Path, slug: str, approved: Any = "") -> list[Path]:
    """The HTML files the change's own documents name that exist in the repository."""
    found: dict[Path, None] = {}
    for name in NAMES:
        for m in _PATH.finditer(change_doc(root, slug, approved, name)):
            path = (root / m[0]).resolve()
            if path.is_file() and root.resolve() in path.parents:
                found[path] = None
    return list(found)


def problems(root: Path, files: list[Path]) -> list[str]:
    """One line per board that cannot render: a local script or stylesheet it loads is missing, or
    its `{{...}}` placeholders have no script at all to fill them."""
    out: list[str] = []
    for f in files:
        text = f.read_text(errors="ignore")
        rel = f.resolve().relative_to(root.resolve())
        refs = dict.fromkeys(_REF.findall(text))
        missing = [r for r in refs if not _REMOTE.match(r) and not (f.parent / _bare(r)).exists()]
        holes = len(_PLACEHOLDER.findall(_CODE.sub("", text)))
        scripted = bool(re.search(r"<script\b", text, re.I))
        if missing and holes:
            out.append(
                f"{rel}: loads {', '.join(missing)}, which the repository does not hold: "
                f"its {holes} `{{{{...}}}}` placeholders and every state show as raw text"
            )
        elif missing:
            out.append(f"{rel}: loads {', '.join(missing)}, which the repository does not hold")
        elif holes and not scripted:
            out.append(f"{rel}: {holes} `{{{{...}}}}` placeholders and no script to fill them")
    return out
