"""Entry point of the shim files in the step folders: `main("gate", "suites_run")`."""

from __future__ import annotations

import importlib
import json
import os
import signal
import sys
import tempfile

from factory_engine.stepkit.kit import Kit


def main(module: str, fn: str) -> int:
    if os.path.isdir(shared := os.environ.get("FACTORY_TEMP", "")):  # `cleanup.own_temp`
        tempfile.tempdir = shared
    # a stop at the deadline ends the suite this step runs before the heavy lock is let go
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    doc = json.load(sys.stdin)
    mod = importlib.import_module(f"factory_engine.stepkit.{module}")
    print(json.dumps(getattr(mod, fn)(doc, Kit.from_doc(doc)), default=str))
    return 0
