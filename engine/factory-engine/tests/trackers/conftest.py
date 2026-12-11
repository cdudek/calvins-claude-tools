"""Puts ../../src on sys.path so these tests run with plain `python3 -m pytest`."""

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def pytest_configure(config):  # type: ignore[no-untyped-def]
    config.addinivalue_line("markers", "live: needs a real tracker, opt in through FACTORY_LIVE_*")
