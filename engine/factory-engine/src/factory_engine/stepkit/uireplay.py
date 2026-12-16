"""The 360 px replay (factory 2.4.0): a live capture never resizes the page (that changed the page
under test), so horizontal overflow at a phone width is measured here instead. Each distinct page
path the captures recorded (`url` in `<name>.ui.json`) is loaded FRESH: a new browser session of
the repo driver at 360x800, opened on the path, waited for `load`, measured with the same overflow
script as `uimeasure` plus the uncaught exceptions, then closed. The live test session is never
touched. States reachable only by interaction (the same path as another state) are measured once
per path: the PR column says "360 px (fresh load)".

    <folder>/mobile.json: {"sha", "paths": {"/path": {"overflow": bool | None,
                           "exceptions": [str] | None, "absent": bool, "skipped"?: str}}}

`absent` (the response was a 404, or the page ended on another path: a redirect) is how the base
run says a path does not exist there. Seconds are booked in the folder's measurement ledger
(`uimeasure.TOTAL`); once it is spent a path is written unmeasured and flagged for sampling.
The base run replays the paths its own tests reached; `ui-check` then replays the candidate's
other paths on the base app (`extra`), so a page the base has but no base test opened is not new.
Nothing here decides; `uicheck.judge_mobile` does. Nothing here raises.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from factory_engine.stepkit import uimeasure
from factory_engine.stepkit.uimeasure import Driver

MOBILE = "mobile.json"
WIDTH, HEIGHT = 360, 800
BUDGET = 25  # seconds for one path: a cold browser start, the load, the reads and the close
_LOAD = (
    "(() => { const d = document.documentElement, b = document.body,"
    " n = performance.getEntriesByType('navigation')[0];"
    " return JSON.stringify({path: location.pathname + location.search,"
    f" status: n ? n.responseStatus : 0, over: {uimeasure.OVER}}}); }})()"
)


def origin(url: str) -> str:
    """`http://127.0.0.1:4321` of a health URL: the app's run-specific origin."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def paths_of(folder: Path, extra: Iterable[str] = ()) -> list[str]:
    """The distinct page paths the folder's captures recorded, and `extra`."""
    return sorted({str(d["url"]) for d in uimeasure.load(folder).values()
                   if isinstance(d.get("url"), str) and str(d["url"]).startswith("/")}
                  | set(extra))  # fmt: skip


def measure_path(
    driver: str, cwd: Path, base: str, path: str, budget: float = BUDGET
) -> dict[str, Any]:
    """One fresh session at 360x800 on `base + path`; unmeasured (None) when the driver gave
    nothing. The session is closed whatever happened."""
    session = ["--session", f"factory-replay-{os.getpid()}"]
    d = Driver([*driver.split(), *session], cwd, budget)
    out: dict[str, Any] = {"overflow": None, "exceptions": None, "absent": False}
    try:
        if d._run("set", "viewport", str(WIDTH), str(HEIGHT)) is None:
            return out
        if d._run("open", base + path) is None:
            return out
        d._run("wait", "--load", "load")  # a page that never settles is measured as it is
        size = d.eval(_LOAD)
        if isinstance(size, dict):
            out["overflow"] = bool(size.get("over"))
            out["absent"] = size.get("status") == 404 or size.get("path") != path
        out["exceptions"] = d.errors()
    except Exception:  # noqa: BLE001 - a replay never fails the step that asked for it
        pass
    finally:
        try:
            Driver([*driver.split(), *session], cwd, 5)._run("close")
        except Exception:  # noqa: BLE001
            pass
    return out


def load(folder: Path, sha: str = "") -> dict[str, dict[str, Any]]:
    """The measured paths of a folder; {} when there is none or it is stamped with another commit
    (a replay of an older candidate is never this candidate's)."""
    try:
        doc = json.loads((folder / MOBILE).read_text())
    except (OSError, ValueError):
        return {}
    got = doc.get("paths") if isinstance(doc, dict) else None
    if not isinstance(got, dict) or (sha and str(doc.get("sha") or "") != sha):
        return {}
    return {str(p): m for p, m in got.items() if isinstance(m, dict)}


def replay(
    cwd: Path, folder: Path, base: str, driver: str, sha: str = "", extra: Iterable[str] = ()
) -> dict[str, dict[str, Any]]:
    """Measure every path of `folder` (and `extra`) not yet measured at `sha`, write `mobile.json`,
    return all of
    them. The folder's ledger caps the seconds; a path left over is written as skipped."""
    try:
        done = {p: m for p, m in load(folder, sha).items() if m.get("overflow") is not None}
        ledger = folder / uimeasure.LEDGER
        for path in paths_of(folder, extra):
            if path in done:
                continue
            left = uimeasure.TOTAL - uimeasure._spent(ledger)
            if left <= 0:
                done[path] = {"overflow": None, "exceptions": None, "absent": False,
                              "skipped": "measurement budget spent"}  # fmt: skip
                continue
            start = time.monotonic()
            done[path] = measure_path(driver, cwd, base, path, min(BUDGET, left))
            uimeasure._book(ledger, time.monotonic() - start)
        (folder / MOBILE).write_text(json.dumps({"sha": sha, "paths": done}))
        return done
    except Exception:  # noqa: BLE001
        return {}
