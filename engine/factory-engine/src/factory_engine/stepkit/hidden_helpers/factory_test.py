"""Driver helpers for hidden tests (standard library only). The engine puts this folder on the
tests' import path, so a test writes the action and the expected user-visible result and leaves
the plumbing here: running the driver, decoding its nested JSON, polling with a timeout, taking a
still, and the exit protocol (`FACTORY-OBSERVED` = the product failed, `FACTORY-SETUP` = the test
could not get to its assertion, anything uncaught = a broken test)."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from typing import Any


class Observed(Exception):
    """An assertion about the behaviour under test failed: the product's fault."""


class Setup(Exception):
    """The test could not make its data or find its page: the test's fault."""


def driver(*args: str, timeout: float = 30) -> str:
    """Run the browser driver (`FACTORY_DRIVER`) with `args`; its stdout."""
    cmd = shlex.split(os.environ.get("FACTORY_DRIVER", "")) + list(args)
    if not cmd[: len(cmd) - len(args)]:
        raise Setup("no browser driver is configured")
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL
        ).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Setup(f"the browser driver did not run: {type(e).__name__}") from e


def read(js: str, tries: int = 4, every: float = 0.5) -> Any:
    """`eval js` and decode the answer: the last non-empty stdout line, decoded again while it is
    still JSON text. Retries on a page still loading; fails the test when it never decodes."""
    for n in range(tries):
        lines = [ln for ln in driver("eval", js).splitlines() if ln.strip()]
        try:
            value = json.loads(lines[-1]) if lines else None
            while isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    break  # plain text after the last JSON layer is the answer
            if value is not None:
                return value
        except ValueError:
            pass
        if n + 1 < tries:
            time.sleep(every)
    raise Observed("the page state could not be read")


def wait_for(js: str, ok: Callable[[Any], bool], timeout: float = 10, every: float = 0.25) -> Any:
    """Poll `read(js)` until `ok(state)`; on timeout fail with the last state seen."""
    end, last = time.monotonic() + timeout, None
    while True:
        try:
            last = read(js, tries=1)
            if ok(last):
                return last
        except Observed:
            pass
        if time.monotonic() >= end:
            raise Observed(f"the state did not settle within {timeout:g} s; last seen: {last!r}")
        time.sleep(every)


def still(name: str) -> None:
    """Photograph the page now (`FACTORY_SHOT`); never fails or changes a verdict."""
    with contextlib.suppress(Exception):
        subprocess.run(shlex.split(os.environ["FACTORY_SHOT"]) + [name], timeout=45)


def check(condition: object, message: str) -> None:
    """The assertion: `message` is the one fact the app showed (never the expected value)."""
    if not condition:
        raise Observed(message)


def setup(message: str) -> None:
    raise Setup(message)


@contextlib.contextmanager
def run_test() -> Iterator[None]:
    """Wrap a test body: the exit code and last line follow the protocol."""
    try:
        yield
    except Observed as e:
        print(f"FACTORY-OBSERVED: {e}")
        sys.exit(1)
    except Setup as e:
        print(f"FACTORY-SETUP: {e}")
        sys.exit(1)
