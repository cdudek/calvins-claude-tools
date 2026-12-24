"""D9: `engine:` in .factory/factory.yaml pins the engine's major (`2.x`). A repo run by another
major is refused with one line; a minor or patch difference never blocks, least of all a live run.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from factory_engine.record import engine_revision
from factory_engine.settings import settings_file

# the commands that run or set up a repo's work; `init` writes the pin, so it is not here
PINNED = ("go", "check", "run", "resume", "watch", "verify-setup", "fuzz", "verify-issue", "plan")


def check_pin(repo: Path, running: str | None = None) -> str | None:
    """The refusal line, or None when the repo may run on this engine."""
    file = settings_file(repo)
    if not file.is_file():
        return None
    try:
        doc = yaml.safe_load(file.read_text()) or {}
    except yaml.YAMLError:
        return None  # a broken file is the config loader's error to report
    pin = doc.get("engine") if isinstance(doc, dict) else None
    if pin is None:
        return None
    running = running or engine_revision().split("+")[0]  # also from source, as CI runs it
    m = re.match(r"(\d+)(?:\.|$)", str(pin))
    if not m:
        return f"{file.name} pins engine `{pin}`: write a major such as `{running.split('.')[0]}.x`"
    if m[1] != running.split(".")[0]:
        return (
            f"this repo pins engine {pin} but the running engine is {running}: "
            f"install a {m[1]}.x engine, or change `engine:` in .factory/factory.yaml"
        )
    return None
