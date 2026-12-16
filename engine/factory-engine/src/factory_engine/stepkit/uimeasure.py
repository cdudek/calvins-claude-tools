"""Per-state robustness measurements (factory 2.4.0): at every `FACTORY_SHOT` the page the driver
has open is measured and `<name>.ui.json` is written beside the screenshot:

    {"name", "width", "height", "axe": [{"id", "impact", "nodes"}] | None,
     "overflow": {"<width>": bool}, "exceptions": [str] | None, "restored": bool}

`axe` is the WCAG 2.x A/AA violations of the engine-shipped axe-core (`vendor/axe-core/`, injected
through the driver's `eval`; an app repo gets nothing); `overflow` is `scrollWidth > innerWidth` at
the current width and, when the driver can resize and restore, at 360 and 768 px; `exceptions` are
the uncaught exceptions and unhandled rejections the page raised since the last capture
(`console.error` and warnings are never counted: hydration noise). A measurement that could not be
made is None / absent, never a failure. Nothing here decides; `uicheck.py` does, afterwards.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from factory_engine.stepkit import style

AXE = Path(__file__).parent / "vendor" / "axe-core" / "axe.min.js"
WIDTHS = (360, 768)  # measured besides the page's own width
BUDGET = 12  # seconds for all of one state's measurements; a call gets what is left (max 15)
CALL = 15

_RUN = (
    "(async () => { const r = await axe.run({runOnly: {type: 'tag', values: "
    "['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}}); return JSON.stringify(r.violations.map("
    "v => ({id: v.id, impact: v.impact, nodes: v.nodes.length}))); })()"
)
_SIZE = (
    "(() => { const d = document.documentElement, b = document.body;"
    " return JSON.stringify({width: innerWidth, height: innerHeight,"
    " over: Math.max(d.scrollWidth, b ? b.scrollWidth : 0) > innerWidth + 1}); })()"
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

    def ok(self, *args: str) -> bool:
        return self._run(*args) is not None

    def errors(self) -> list[str] | None:
        """The page errors since the last call (read, then cleared)."""
        out = self._run("errors", "--json")
        try:
            raw = json.loads(out or "")["data"]["errors"]
        except (ValueError, KeyError, TypeError):
            return None
        self._run("errors", "--clear")
        return exceptions_of(raw)


def exceptions_of(raw: Any) -> list[str]:
    """The distinct first lines (160 characters at most) of the driver's page-error entries."""
    seen: dict[str, None] = {}
    for e in raw if isinstance(raw, list) else []:
        text = str(e.get("text") if isinstance(e, dict) else e).strip()
        if text:
            seen[" ".join(text.splitlines()[0].split())[:160]] = None
    return list(seen)


def measure(d: Driver) -> dict[str, Any]:
    """Measure the open page: axe, overflow at the current width (and at WIDTHS when the viewport
    can be resized and put back), and the page's uncaught exceptions."""
    out: dict[str, Any] = {"width": None, "height": None, "axe": None, "overflow": {},
                           "exceptions": None, "restored": True}  # fmt: skip
    size = d.eval(_SIZE)
    if isinstance(size, dict):
        out |= {"width": size.get("width"), "height": size.get("height")}
        out["overflow"][str(size.get("width"))] = bool(size.get("over"))
    if d.eval(axe_script()) == {"ready": True}:
        found = d.eval(_RUN)
        out["axe"] = found if isinstance(found, list) else None
    out["exceptions"] = d.errors()
    w0, h0 = out["width"], out["height"]
    if isinstance(w0, int) and isinstance(h0, int):
        # the resize is the last thing done, and always put back (a test goes on in this page)
        resized = False
        for w in (w for w in WIDTHS if w != w0):
            if not d.ok("set", "viewport", str(w), str(h0)):
                break
            resized = True
            at = d.eval(_SIZE)
            if isinstance(at, dict) and at.get("width") == w:
                out["overflow"][str(w)] = bool(at.get("over"))
        if resized:
            d.end = max(d.end, time.monotonic() + CALL)  # the restore gets a fresh call's time
            at = d.eval(_SIZE) if d.ok("set", "viewport", str(w0), str(h0)) else None
            out["restored"] = isinstance(at, dict) and at.get("width") == w0
    return out


def write(folder: Path, name: str, data: dict[str, Any]) -> None:
    (folder / f"{name}.ui.json").write_text(json.dumps({"name": name, **data}, indent=1))


def snapshot(cwd: Path, name: str, folder: Path, driver: str) -> str:
    """Write `<folder>/<name>.ui.json`; returns the one summary line. Never raises."""
    try:
        data = measure(Driver(driver.split(), cwd))
        write(folder, name, data)
    except Exception as e:  # noqa: BLE001 - a capture never fails the test that asked for it
        return f"ui failed: {e}"
    axe = "?" if data["axe"] is None else sum(v["nodes"] for v in data["axe"])
    over = [w for w, bad in data["overflow"].items() if bad]
    raised = "?" if data["exceptions"] is None else len(data["exceptions"])
    return f"ui: axe {axe}, overflow {','.join(over) or 'none'}, exceptions {raised}"


def load(folder: Path) -> dict[str, dict[str, Any]]:
    """Every readable `<name>.ui.json` of a folder by state name."""
    out: dict[str, dict[str, Any]] = {}
    for f in sorted(folder.glob("*.ui.json")) if folder.is_dir() else []:
        try:
            doc = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            out[str(doc.get("name") or f.name.removesuffix(".ui.json"))] = doc
    return out
