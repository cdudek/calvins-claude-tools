"""Entry point of the shim files in the step folders: `main("gate", "suites_run")`."""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile

from factory_engine.stepkit.kit import Kit


def main(module: str, fn: str) -> int:
    if os.path.isdir(shared := os.environ.get("FACTORY_TEMP", "")):  # `cleanup.own_temp`
        tempfile.tempdir = shared
    doc = json.load(sys.stdin)
    mod = importlib.import_module(f"factory_engine.stepkit.{module}")
    print(json.dumps(getattr(mod, fn)(doc, Kit.from_doc(doc)), default=str))
    return 0
