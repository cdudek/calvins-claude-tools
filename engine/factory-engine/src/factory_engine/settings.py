"""Where `.factory/factory.yaml` is read from during a run.

The repo's settings (start, health, checks, tracker, ...) are the owner's to change at any time; the
approved *plan* stays bound to its commit, the settings file does not. The CLI sets FACTORY_SETTINGS
to the file in the checkout the owner launched `run | resume | go` from; every reader asks
`settings_file`, so a run checkout at the approved commit never hides a later settings commit.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

ENV = "FACTORY_SETTINGS"


def settings_file(root: Path) -> Path:
    """The launch checkout's factory.yaml when the CLI named one, else `root`'s own."""
    named = os.environ.get(ENV)
    if named and Path(named).is_file():
        return Path(named)
    return root / ".factory" / "factory.yaml"


@contextmanager
def launched_from(repo: Path) -> Iterator[None]:
    """Name `repo`'s factory.yaml (when it has one) as the settings file for this process."""
    prev = os.environ.get(ENV)
    file = repo / ".factory" / "factory.yaml"
    if file.is_file():
        os.environ[ENV] = str(file)
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop(ENV, None)
        else:
            os.environ[ENV] = prev
