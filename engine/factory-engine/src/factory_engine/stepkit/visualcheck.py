"""The visual check (factory 2.15.0): every screen the repo declares is loaded in the running app
at each declared viewport and measured: the declared fonts are loaded (`document.fonts`), no two
text boxes overlap, no text is clipped by an ancestor or an ellipsis, none sits outside the
viewport and the page does not scroll. "The screen mounts" is not a pass. Each screen is also
captured next to its design board (when it declares one) and the pair is saved as evidence.

The repo declares it in `.factory/factory.yaml`; nothing here is specific to one repo:

    visual:
      fonts: [Barlow Condensed, Inter, JetBrains Mono]     # families that must be loaded
      viewports: [[1280, 800], [1440, 900], [1600, 1000]]  # width x height
      screens:
        - name: panel
          go: "document.querySelector('[role=tab]').click()"  # JS run once the page loaded
          ready: "main[aria-label=Panel]"   # selector that must match, else the screen is not there
          board: docs/design/Main.dc.html                        # optional, served over http

`ui-check` runs it (a repo without `visual:` is not measured). A failure goes to the builder as
`Visual <screen> @<w>x<h>: <what>`. Nothing here raises: a driver that gives nothing leaves the
screen "not measured", which is a failure line, never a pass.
"""

from __future__ import annotations

import html
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from factory_engine.stepkit.uimeasure import Driver

WAIT = 0.6  # seconds after `go`, for the screen to settle
BUDGET = 40  # seconds for one screen at one viewport
MAX_LINES = 6  # findings named per kind, screen and viewport

MEASURE = """(async () => {
  const want = %FONTS%, ready = %READY%;
  const there = !ready || !!document.querySelector(ready);
  await Promise.all(want.map(f => document.fonts.load('16px "' + f + '"').catch(() => [])));
  const loaded = [...document.fonts].filter(f => f.status === 'loaded')
    .map(f => f.family.replace(/["']/g, ''));
  const missing = want.length ? want.filter(f => !loaded.includes(f))
    : (document.fonts.size ? [] : ['any']);
  const label = e => e.tagName.toLowerCase()
    + (e.getAttribute('aria-label') ? '[' + e.getAttribute('aria-label') + ']' : '')
    + (e.id ? '#' + e.id : '');
  const shown = e => { const s = getComputedStyle(e);
    return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  const items = [];
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (w.nextNode()) {
    const n = w.currentNode, e = n.parentElement, t = n.nodeValue.trim();
    if (!t || !e || e.closest('script,style,svg,[hidden]') || !shown(e)) continue;
    const g = document.createRange(); g.selectNodeContents(n);
    const r = g.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    let vr = {left: r.left, top: r.top, right: r.right, bottom: r.bottom};
    for (let p = e; p && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (s.overflowX === 'visible' && s.overflowY === 'visible') continue;
      const pr = p.getBoundingClientRect();  // what an ancestor hides is not on screen
      vr = {left: Math.max(vr.left, pr.left), top: Math.max(vr.top, pr.top),
            right: Math.min(vr.right, pr.right), bottom: Math.min(vr.bottom, pr.bottom)};
    }
    items.push({e, r, vr, t: t.slice(0, 24)});
  }
  const overlaps = [], clipped = [], outside = [];
  for (let i = 0; i < items.length; i++) {
    const a = items[i];
    for (let j = i + 1; j < items.length && overlaps.length < 20; j++) {
      const b = items[j];
      if (a.e === b.e) continue;
      const x = Math.min(a.vr.right, b.vr.right) - Math.max(a.vr.left, b.vr.left);
      const y = Math.min(a.vr.bottom, b.vr.bottom) - Math.max(a.vr.top, b.vr.top);
      if (x > 1.5 && y > 0.3 * Math.min(a.r.height, b.r.height))
        overlaps.push(label(a.e) + ' "' + a.t + '" x ' + label(b.e) + ' "' + b.t + '"');
    }
    let scroll = false;  // past a scroller, content scrolls by design
    for (let p = a.e; p && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p), pr = p.getBoundingClientRect();
      if (/auto|scroll/.test(s.overflowX + s.overflowY)) { scroll = true; break; }
      const hides = s.overflowX !== 'visible' || s.overflowY !== 'visible';
      if (hides && (a.r.right > pr.right + 1 || a.r.left < pr.left - 1
          || a.r.bottom > pr.bottom + 1 || a.r.top < pr.top - 1)) {
        clipped.push(label(a.e) + ' "' + a.t + '" cut off by ' + label(p)); break;
      }
      if (s.textOverflow === 'ellipsis' && p.scrollWidth > p.clientWidth + 1) {
        clipped.push(label(a.e) + ' "' + a.t + '" truncated with an ellipsis in ' + label(p));
        break;
      }
    }
    if (!scroll && (a.r.right > innerWidth + 1 || a.r.bottom > innerHeight + 1
        || a.r.left < -1 || a.r.top < -1)) outside.push(label(a.e) + ' "' + a.t + '"');
  }
  const d = document.documentElement;
  return JSON.stringify({there, missing, faces: loaded.length, texts: items.length, overlaps,
    clipped, outside, scrolls: d.scrollHeight > innerHeight + 1 || d.scrollWidth > innerWidth + 1});
})()"""


def measure_script(fonts: list[str], ready: str = "") -> str:
    return MEASURE.replace("%FONTS%", json.dumps(fonts)).replace("%READY%", json.dumps(ready))


def judge(screen: str, width: int, height: int, m: Any) -> list[str]:
    """The failure lines of one measured screen at one viewport; [] when it holds."""
    at = f"Visual {screen} @{width}x{height}"
    if not isinstance(m, dict):
        return [f"{at}: not measured (the driver gave nothing)"]
    out: list[str] = []
    if m.get("there") is False:  # the measurement of the wrong page (a splash) proves nothing
        return [f"{at}: the screen did not appear: its `ready` selector matched nothing"]
    if m.get("missing"):
        out.append(f"{at}: fonts not loaded: {', '.join(map(str, m['missing']))}")
    for key, what in (
        ("overlaps", "text overlaps"),
        ("clipped", "text clipped"),
        ("outside", "outside the window"),
    ):
        found = [str(x) for x in m.get(key) or []]
        out += [f"{at}: {what}: {x}" for x in found[:MAX_LINES]]
        if len(found) > MAX_LINES:
            out.append(f"{at}: {what}: {len(found) - MAX_LINES} more")
    if m.get("scrolls"):
        out.append(f"{at}: the page scrolls, the whole screen must fit the window")
    return out


def config(raw: Any) -> dict[str, Any] | None:
    """The `visual:` block checked: {fonts, viewports, screens}, None when absent. A malformed
    block raises ValueError naming the one thing to fix."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("`visual` must be a mapping")
    fonts = raw.get("fonts") or []
    views = raw.get("viewports") or [[1280, 800], [1440, 900], [1600, 1000]]
    screens = raw.get("screens")
    if not (isinstance(fonts, list) and all(isinstance(f, str) for f in fonts)):
        raise ValueError("`visual.fonts` must be a list of family names")
    ok_view = isinstance(views, list) and views
    ok_view = ok_view and all(
        isinstance(v, list) and len(v) == 2 and all(isinstance(n, int) and n > 0 for n in v)
        for v in views
    )
    if not ok_view:
        raise ValueError("`visual.viewports` must be a list of [width, height]")
    ok_screens = isinstance(screens, list) and screens
    ok_screens = ok_screens and all(
        isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"] for s in screens
    )
    if not ok_screens:
        raise ValueError("`visual.screens` must list screens, each with a `name`")
    return {"fonts": fonts, "viewports": [tuple(v) for v in views], "screens": screens}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def serve(root: Path) -> tuple[subprocess.Popen[bytes], str]:
    """A static server on the repo, so a board is opened over http (never a file: URL)."""
    port = _free_port()
    p = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
         "--directory", str(root)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    time.sleep(0.5)
    return p, f"http://127.0.0.1:{port}"


def _session(driver: str, cwd: Path, tag: str) -> Driver:
    return Driver(
        [*driver.split(), "--session", f"factory-visual-{os.getpid()}-{tag}"], cwd, BUDGET
    )


def capture(
    driver: str,
    cwd: Path,
    url: str,
    width: int,
    height: int,
    shot: Path,
    go: str,
    fonts: list[str],
    ready: str = "",
) -> Any:
    """One fresh session at the viewport: open `url`, run `go`, measure, photograph, close. The
    measurement, or None when the driver gave nothing."""
    tag = f"{width}x{height}"
    d = _session(driver, cwd, tag)
    got: Any = None
    try:
        if d._run("set", "viewport", str(width), str(height)) is None:
            return None
        if d._run("open", url) is None:
            return None
        d._run("wait", "--load", "load")
        if go:
            d.eval(go)
        time.sleep(WAIT)
        got = d.eval(measure_script(fonts, ready))
        shot.parent.mkdir(parents=True, exist_ok=True)
        d._run("screenshot", str(shot))
    except Exception:  # noqa: BLE001 - a capture never fails the step that asked for it
        pass
    finally:
        try:
            _session(driver, cwd, tag)._run("close")
        except Exception:  # noqa: BLE001
            pass
    return got


def pair_page(folder: Path, screen: str, width: int, height: int, board: bool) -> str:
    """The side-by-side page of one screen: the board left (when there is one), the app right."""
    stem = f"{screen}-{width}x{height}"
    e = html.escape(stem)
    left = (
        f'<figure><figcaption>board</figcaption><img src="{e}-board.png"></figure>' if board else ""
    )
    page = (
        f"<!doctype html><meta charset=utf-8><title>{e}</title>"
        "<body style='margin:0;background:#111;color:#ccc;font:13px system-ui'>"
        f"<div style='display:flex;gap:8px'>{left}<figure><figcaption>app</figcaption>"
        f'<img src="{e}-app.png"></figure></div></body>'
    )
    (folder / f"{stem}.html").write_text(page)
    return f"{stem}.html"


def run(cwd: Path, folder: Path, origin: str, driver: str, cfg: dict[str, Any]) -> list[str]:
    """Measure every declared screen at every viewport and return the failure lines. Evidence
    (both captures and the side-by-side page) is written under `folder`."""
    failures: list[str] = []
    folder.mkdir(parents=True, exist_ok=True)
    boards = any(s.get("board") for s in cfg["screens"])
    server, base = serve(cwd) if boards else (None, "")
    try:
        for s in cfg["screens"]:
            name, go = str(s["name"]), str(s.get("go") or "")
            for width, height in cfg["viewports"]:
                stem = f"{name}-{width}x{height}"
                url = origin + str(s.get("path") or "/")
                shot = folder / f"{stem}-app.png"
                got = capture(driver, cwd, url, width, height, shot, go, cfg["fonts"],
                              str(s.get("ready") or ""))  # fmt: skip
                failures += judge(name, width, height, got)
                if s.get("board"):
                    board = folder / f"{stem}-board.png"
                    capture(driver, cwd, f"{base}/{s['board']}", width, height, board, "", [])
                pair_page(folder, name, width, height, bool(s.get("board")))
    finally:
        if server is not None:
            server.terminate()
    return failures
