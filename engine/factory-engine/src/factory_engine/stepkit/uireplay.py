"""The phone and tablet replay (factory 2.4.0, 768 px added in 2.5.0): a live capture never resizes
the page (that changed the page under test), so horizontal overflow at a small width is measured
here instead. Each distinct page path the captures recorded (`url` in `<name>.ui.json`) is loaded
FRESH at each of `WIDTHS`: a new browser session of the repo driver at WIDTHx800, opened on the
path, waited for `load`, measured with the same overflow script as `uimeasure`, then closed. The
exceptions of every session are kept (their union). The live test session is never touched.
States reachable only by interaction (the same path as another state) are measured once per path.

    <folder>/mobile.json: {"sha", "paths": {"/path": {"overflow": {"360": bool | None, "768": ..},
                           "exceptions": [str] | None, "absent": bool, "skipped"?: str}}}

A 2.4.0 file has `"overflow": bool | None` (360 only): `widths` reads it as `{"360": value}`.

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
WIDTHS, HEIGHT = (360, 768), 800
BUDGET = 25  # seconds for one path at one width: browser start, load, reads, close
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


def widths(m: dict[str, Any]) -> dict[str, bool | None]:
    """The overflow of one measured path by width; a 2.4.0 value (one bool or None) is 360 px."""
    over = m.get("overflow")
    return dict(over) if isinstance(over, dict) else {str(WIDTHS[0]): over}


def measured(m: dict[str, Any]) -> bool:
    return any(v is not None for v in widths(m).values())


def complete(m: dict[str, Any]) -> bool:
    """Every width of `WIDTHS` has a measurement; a path with only some is measured again."""
    got = widths(m)
    return all(got.get(str(w)) is not None for w in WIDTHS)


def absent(m: dict[str, Any], width: int | None = None) -> bool:
    """The path did not exist at `width` (any width when None). A 2.5.0 file with only the
    one `absent` flag means every width."""
    per = m.get("absent_at")
    if isinstance(per, dict):
        return any(per.values()) if width is None else bool(per.get(str(width)))
    return bool(m.get("absent"))


def _at(driver: str, cwd: Path, base: str, path: str, width: int, budget: float) -> dict[str, Any]:
    """One fresh session at `width`x800 on `base + path`: {"over", "absent", "errors"}, each None
    when the driver gave nothing. The session is closed whatever happened."""
    session = ["--session", f"factory-replay-{os.getpid()}-{width}"]
    d = Driver([*driver.split(), *session], cwd, budget)
    out: dict[str, Any] = {"over": None, "absent": False, "errors": None}
    try:
        if d._run("set", "viewport", str(width), str(HEIGHT)) is None:
            return out
        if d._run("open", base + path) is None:
            return out
        d._run("wait", "--load", "load")  # a page that never settles is measured as it is
        size = d.eval(_LOAD)
        if isinstance(size, dict):
            out["over"] = bool(size.get("over"))
            out["absent"] = size.get("status") == 404 or size.get("path") != path
        out["errors"] = d.errors()
    except Exception:  # noqa: BLE001 - a replay never fails the step that asked for it
        pass
    finally:
        try:
            Driver([*driver.split(), *session], cwd, 5)._run("close")
        except Exception:  # noqa: BLE001
            pass
    return out


def measure_path(
    driver: str, cwd: Path, base: str, path: str, budget: float = BUDGET
) -> dict[str, Any]:
    """One fresh session per width on `base + path`; a width the driver gave nothing for is None."""
    seen = {w: _at(driver, cwd, base, path, w, budget) for w in WIDTHS}
    errors = [r["errors"] for r in seen.values() if r["errors"] is not None]
    return {
        "overflow": {str(w): r["over"] for w, r in seen.items()},
        # what any width raised (None when no width gave an answer)
        "exceptions": list(dict.fromkeys(e for r in errors for e in r)) if errors else None,
        "absent": any(r["absent"] for r in seen.values()),
        "absent_at": {str(w): r["absent"] for w, r in seen.items()},
    }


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
    return {str(p): {**m, "overflow": widths(m)} for p, m in got.items() if isinstance(m, dict)}


def replay(
    cwd: Path, folder: Path, base: str, driver: str, sha: str = "", extra: Iterable[str] = ()
) -> dict[str, dict[str, Any]]:
    """Measure every path of `folder` (and `extra`) not yet measured at `sha`, write `mobile.json`,
    return all of
    them. The folder's ledger caps the seconds; a path left over is written as skipped."""
    try:
        have = load(folder, sha)
        done = {p: m for p, m in have.items() if complete(m)}
        ledger = folder / uimeasure.LEDGER
        for path in paths_of(folder, extra):
            if path in done:
                continue
            left = uimeasure.TOTAL - uimeasure._spent(ledger)
            part = have.get(path)  # what an earlier replay measured of it: kept, never erased
            if left <= 0:
                blank = {"overflow": {str(w): None for w in WIDTHS}, "exceptions": None,
                         "absent": False}  # fmt: skip
                done[path] = {**(part or blank), "skipped": "measurement budget spent"}
                continue
            start = time.monotonic()
            got = measure_path(driver, cwd, base, path, min(BUDGET, left))
            for w, v in (part or {}).get("overflow", {}).items():
                if got["overflow"].get(w) is None:
                    got["overflow"][w] = v
            if got["exceptions"] is None and part:
                got["exceptions"] = part.get("exceptions")
            done[path] = got
            uimeasure._book(ledger, time.monotonic() - start)
        (folder / MOBILE).write_text(json.dumps({"sha": sha, "paths": done}))
        return done
    except Exception:  # noqa: BLE001
        return {}
