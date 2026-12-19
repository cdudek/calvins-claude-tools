"""The repositories the factory has worked in, one absolute path per line in
`~/.cache/factory/repos.txt` (`FACTORY_REPOS` moves it, for tests), so a command that looks across
repositories (`factory questions --all`) knows where to look."""

from __future__ import annotations

import os
from pathlib import Path


def registry() -> Path:
    return Path(os.environ.get("FACTORY_REPOS") or Path.home() / ".cache" / "factory" / "repos.txt")


def read() -> list[Path]:
    try:
        lines = registry().read_text().splitlines()
    except OSError:
        return []
    return [Path(ln.strip()) for ln in lines if ln.strip()]


def add(repo: Path) -> None:
    """Append `repo` once. A registry that cannot be written never stops a run."""
    path, line = registry(), str(repo.resolve())
    try:
        if line in {str(p) for p in read()}:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass
