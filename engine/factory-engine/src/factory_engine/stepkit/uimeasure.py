"""Per-state robustness measurements (factory 2.4.0): at every `FACTORY_SHOT` the page the driver
has open is measured and `<name>.ui.json` is written beside the screenshot:

    {"name", "width", "height", "axe": [{"id", "impact", "nodes"}] | None,
     "overflow": {"<width>": bool}, "exceptions": [str] | None, "url": "/path?query" | None}

`axe` is the WCAG 2.x A/AA violations of the engine-shipped axe-core (`vendor/axe-core/`, injected
through the driver's `eval`; an app repo gets nothing); `overflow` is `scrollWidth > innerWidth` at
the current width only (the page is never resized); `exceptions` are
the uncaught exceptions and unhandled rejections the page raised since the last capture
(`console.error` and warnings are never counted: hydration noise). A measurement that could not be
made is None / absent, never a failure. `url` is the page's path and query (the run-specific origin
and port are never recorded): `uireplay.py` loads each distinct one fresh at 360 and 768 px.
Nothing here decides; `uicheck.py` does, afterwards.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from factory_engine.stepkit import style

AXE = Path(__file__).parent / "vendor" / "axe-core" / "axe.min.js"
BUDGET = 12  # seconds for all of one state's measurements; a call gets what is left (max 15)
CALL = 15
TOTAL = 120  # seconds of measurement for all captures of one run (a candidate's folder, the base's)
LEDGER = ".ui-budget"  # in the run's folder: seconds spent so far, shared by every capture process
CLOCK = ".shot-state.json"  # in a test's scratch folder: its captures' visits and seconds

_RUN = (
    "(async () => { const r = await axe.run({runOnly: {type: 'tag', values: "
    "['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}}); return JSON.stringify(r.violations.map("
    "v => ({id: v.id, impact: v.impact, nodes: v.nodes.length}))); })()"
)
OVER = "Math.max(d.scrollWidth, b ? b.scrollWidth : 0) > innerWidth + 1"
_SIZE = (
    "(() => { const d = document.documentElement, b = document.body;"
    " return JSON.stringify({width: innerWidth, height: innerHeight,"
    f" path: location.pathname + location.search, over: {OVER}}}); }})()"
)

# the landmarks and named regions a screen is built from, and its sliders: one that is rendered but
# has no width or height while it holds content is a collapsed layout (a flex child with no
# `flex: 1`, a shell that was never mounted), whatever its tests and axe say
COLLAPSED = (
    "(() => { const out = [], q = 'main,[role=main],header,[role=banner],nav,[role=navigation],"
    "[role=region],section[aria-label],section[aria-labelledby],[role=slider],input[type=range]';"
    " for (const e of document.querySelectorAll(q)) {"
    " if (e.closest('[hidden],[aria-hidden=true],[inert]') || !e.getClientRects().length) continue;"
    " const s = getComputedStyle(e); if (s.visibility === 'hidden') continue;"
    " const r = e.getBoundingClientRect();"
    " const held = e.childElementCount > 0 || (e.textContent || '').trim() !== ''"
    " || e.matches('[role=slider],input[type=range]');"
    " if (held && (r.width < 1 || r.height < 1)) out.push(e.tagName.toLowerCase()"
    " + (e.getAttribute('aria-label') ? '[' + e.getAttribute('aria-label') + ']' : '')"
    " + (e.id ? '#' + e.id : '') + ' ' + Math.round(r.width) + 'x' + Math.round(r.height)); }"
    " return JSON.stringify({collapsed: out.slice(0, 10)}); })()"
)

TEXT_CAP = 50_000
_TEXT = (
    "(() => { const t = [document.body ? document.body.innerText : ''];"
    " for (const e of document.querySelectorAll('[aria-label],[alt],[placeholder],[title]'))"
    " for (const a of ['aria-label', 'alt', 'placeholder', 'title'])"
    " { const v = e.getAttribute(a); if (v) t.push(v); }"
    " for (const e of document.querySelectorAll('input,textarea')) if (e.value) t.push(e.value);"
    f" return JSON.stringify({{text: t.join('\\n').slice(0, {TEXT_CAP})}}); }})()"
)


def axe_script() -> str:
    """The script that makes `axe` exist on the page (once); it answers `{"ready": true}`."""
    src = AXE.read_text(errors="ignore")
    return "if (!window.axe) {\n" + src + "\n}\nJSON.stringify({ready: typeof axe === 'object'})"


class Driver:
    """One browser driver, called with a shared time budget. Every method returns None instead of
    raising: a missing driver, a hang or a bad page just leaves that measurement out."""

    def __init__(self, argv: list[str], cwd: Path, budget: float = BUDGET) -> None:
        self.argv, self.cwd, self.end = argv, cwd, time.monotonic() + budget

    def _run(self, *args: str, stdin: str | None = None) -> str | None:
        left = self.end - time.monotonic()
        if left <= 0:
            return None
        try:
            p = subprocess.run([*self.argv, *args], input=stdin, capture_output=True, text=True,
                               timeout=min(CALL, left), cwd=self.cwd)  # fmt: skip
        except (OSError, subprocess.SubprocessError):
            return None
        return p.stdout if p.returncode == 0 else None

    def eval(self, js: str) -> Any:
        out = self._run("eval", "--stdin", stdin=js)
        try:
            return style.decode(out) if out is not None else None
        except ValueError:
            return None

    def errors(self) -> list[str] | None:
        """The page errors since the last call (read, then cleared)."""
        out = self._run("errors", "--json")
        try:
            raw = json.loads(out or "")["data"]["errors"]
        except (ValueError, KeyError, TypeError):
            return None
        self._run("errors", "--clear")
        return exceptions_of(raw)


_ORIGIN = re.compile(r"https?://(?:127\.0\.0\.1|localhost|\[::1\]|0\.0\.0\.0)(?::\d+)?")


def exceptions_of(raw: Any) -> list[str]:
    """The distinct first lines (160 characters at most) of the driver's page-error entries, the
    app's own run-specific origin (its random port) written as `<app>`."""
    seen: dict[str, None] = {}
    for e in raw if isinstance(raw, list) else []:
        text = str(e.get("text") if isinstance(e, dict) else e).strip()
        if text:
            line = _ORIGIN.sub("<app>", " ".join(text.splitlines()[0].split()))
            seen[line[:160]] = None
    return list(seen)


def clean_axe(found: Any) -> list[dict[str, Any]] | None:
    """The axe violations when every entry has a rule id and a whole node count, else None."""
    if not isinstance(found, list):
        return None
    out = []
    for v in found:
        n = v.get("nodes") if isinstance(v, dict) else None
        if not (isinstance(v, dict) and isinstance(v.get("id"), str) and v["id"]
                and isinstance(n, int) and not isinstance(n, bool) and n >= 0):  # fmt: skip
            return None
        out.append({"id": v["id"], "impact": v.get("impact"), "nodes": n})
    return out


def sanitize(doc: dict[str, Any]) -> dict[str, Any]:
    """A measurement with every field of a usable shape: what is not (a wrong type, a bad axe
    entry) becomes unmeasured (None, or no overflow), never an error for whoever reads it."""
    over, raised = doc.get("overflow"), doc.get("exceptions")
    return {
        **doc,
        "axe": clean_axe(doc.get("axe")),
        "overflow": over if isinstance(over, dict) and all(
            isinstance(b, bool) for b in over.values()) else {},
        "exceptions": [str(e) for e in raised] if isinstance(raised, list) else None,
        "text": doc["text"] if isinstance(doc.get("text"), str) else None,
        "collapsed": [str(x) for x in doc["collapsed"]]
        if isinstance(doc.get("collapsed"), list) else None,
    }  # fmt: skip


def collapsed(d: Driver) -> list[str] | None:
    """The rendered regions of the open page that have no size (None: not measured)."""
    got = d.eval(COLLAPSED)
    found = got.get("collapsed") if isinstance(got, dict) else None
    return [str(x) for x in found] if isinstance(found, list) else None


def collapsed_at(driver: str, cwd: Path, url: str, budget: float = 40) -> list[str] | None:
    """The regions with no size on the page `url` serves, loaded fresh in a session of its own;
    None when the driver gave nothing (a stopped app, no driver): that decides nothing."""
    argv = [*driver.split(), "--session", f"factory-ux-{os.getpid()}"]
    d = Driver(argv, cwd, budget)
    try:
        if d._run("set", "viewport", "1280", "800") is None or d._run("open", url) is None:
            return None
        d._run("wait", "--load", "load")
        d._run("wait", "500")  # a single-page app mounts after the load event
        return collapsed(d)
    finally:
        Driver(argv, cwd, 5)._run("close")


def measure(d: Driver) -> dict[str, Any]:
    """Measure the open page at its current width: axe, overflow and the page's uncaught
    exceptions. The page is only read, never resized: a capture inside a hidden test must not
    change the state the test goes on in."""
    out: dict[str, Any] = {"width": None, "height": None, "axe": None, "overflow": {},
                           "exceptions": None, "url": None, "text": None,
                           "collapsed": None}  # fmt: skip
    size = d.eval(_SIZE)
    if isinstance(size, dict):
        path = size.get("path")
        out |= {"width": size.get("width"), "height": size.get("height")}
        out["url"] = path if isinstance(path, str) and path.startswith("/") else None
        out["overflow"][str(size.get("width"))] = bool(size.get("over"))
    seen = d.eval(_TEXT)  # what a person can read and what a screen reader announces
    if isinstance(seen, dict) and isinstance(seen.get("text"), str):
        out["text"] = seen["text"]
    out["collapsed"] = collapsed(d)
    if d.eval(axe_script()) == {"ready": True}:
        found = d.eval(_RUN)
        out["axe"] = clean_axe(found)
    out["exceptions"] = d.errors()
    return out


def write(folder: Path, name: str, data: dict[str, Any]) -> None:
    (folder / f"{name}.ui.json").write_text(json.dumps({"name": name, **data}, indent=1))


def _spent(ledger: Path) -> float:
    try:
        return float(ledger.read_text())
    except (OSError, ValueError):
        return 0.0


def _book(ledger: Path, seconds: float) -> None:
    try:
        ledger.write_text(str(round(_spent(ledger) + seconds, 2)))
    except OSError:
        pass


def _clock() -> Path | None:
    scratch = os.environ.get("FACTORY_SCRATCH")
    return Path(scratch) / CLOCK if scratch else None


def _doc(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _save(path: Path, doc: dict[str, Any]) -> None:
    try:
        path.write_text(json.dumps(doc))
    except OSError:
        pass


def captured_seconds(scratch: Path) -> float:
    """The seconds a test's captures took (its scratch folder's clock); 0 when there is none."""
    try:
        return float(_doc(scratch / CLOCK).get("seconds") or 0)
    except (TypeError, ValueError):
        return 0.0


def visit(name: str) -> str:
    """The key of this capture: `name` for the first one of a test, `name~2` for the next (a state
    seen twice in one test keeps both); counted in the test's scratch folder."""
    if (path := _clock()) is None:
        return name
    doc = _doc(path)
    n = int(doc.setdefault("visits", {}).get(name, 0)) + 1
    doc["visits"][name] = n
    _save(path, doc)
    return name if n == 1 else f"{name}~{n}"


def book_time(seconds: float) -> None:
    """Add a capture's seconds to the clock of the test that asked for it (see `hidden.run_one`)."""
    if (path := _clock()) is not None:
        doc = _doc(path)
        doc["seconds"] = round(float(doc.get("seconds") or 0) + seconds, 2)
        _save(path, doc)


def snapshot(cwd: Path, name: str, folder: Path, driver: str, sha: str = "") -> str:
    """Write `<folder>/<name>.ui.json` (stamped with the commit `sha`); returns the one summary
    line. The folder's ledger holds the seconds this run has spent measuring: once `TOTAL` is
    used the state is written as not measured. Never raises."""
    try:
        start = time.monotonic()
        ledger = folder / LEDGER
        left = TOTAL - _spent(ledger)
        if left > 0:
            data = measure(Driver(driver.split(), cwd, min(BUDGET, left)))
        else:
            data = {"width": None, "height": None, "axe": None, "overflow": {},
                    "exceptions": None, "skipped": "measurement budget spent"}  # fmt: skip
        write(folder, visit(name), {**data, "sha": sha})
        _book(ledger, time.monotonic() - start)
        if left <= 0:
            return "ui: skipped, measurement budget spent"
        axe = "?" if data["axe"] is None else sum(v["nodes"] for v in data["axe"])
        over = [w for w, bad in data["overflow"].items() if bad]
        raised = "?" if data["exceptions"] is None else len(data["exceptions"])
        return f"ui: axe {axe}, overflow {','.join(over) or 'none'}, exceptions {raised}"
    except Exception as e:  # noqa: BLE001 - a capture never fails the test that asked for it
        return f"ui failed: {e}"


def load(folder: Path) -> dict[str, dict[str, Any]]:
    """Every readable `<name>.ui.json` of a folder by state name."""
    out: dict[str, dict[str, Any]] = {}
    for f in sorted(folder.glob("*.ui.json")) if folder.is_dir() else []:
        try:
            doc = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            out[str(doc.get("name") or f.name.removesuffix(".ui.json"))] = sanitize(doc)
    return out


def carried(root: Path, here: str, now: Any) -> dict[str, dict[str, Any]]:
    """The measurements of states `now` (this candidate's names) does not have: kept from an
    earlier candidate (another folder of `root`, or an older stamp in `here`'s own), the latest
    folder winning. Each carries `carried`, the short commit it was measured on. They are shown,
    never judged: a carried measurement never blocks."""
    out: dict[str, dict[str, Any]] = {}
    dirs = [d for d in root.glob("*") if d.is_dir()] if root.is_dir() else []
    for folder in sorted(dirs, key=lambda d: d.stat().st_mtime):
        for name, doc in load(folder).items():
            if name not in now:
                out[name] = {**doc, "carried": str(doc.get("sha") or folder.name)[:7]}
    return out
