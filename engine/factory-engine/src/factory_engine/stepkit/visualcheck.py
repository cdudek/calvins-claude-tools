"""The visual check (factory 2.15.0): every screen the repo declares is loaded in the running app
at each declared viewport and measured: the declared fonts are loaded (`document.fonts`), no two
text boxes overlap, no text is clipped by an ancestor or an ellipsis, none sits outside the
viewport, the page does not scroll, no element other than the document scrolls inside itself
(hidden content; opt out with a `data-scroll-ok` attribute or a `scroll_ok` selector) and no text
is painted over by an opaque element. "The screen mounts" is not a pass. A screen is measured in its
default state and in each of its `states` (a name, a `go` snippet and a `ready` that proves the
state was reached, 2.16.1). Each screen is also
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
          states:                          # optional: the same screen in more states
            - name: disconnected
              go: "window.__setConn('off')"   # JS run after the screen's own `go`
              ready: "[data-banner=offline]"  # selector that must match (and/or `ready_text`: text
                                              # the page must contain), else the state was never
                                              # reached and the screen fails; polled for a few s
          scroll_ok: ["[data-grid]"]       # optional selectors allowed to scroll inside
      states: []                           # optional, top level: states of every screen
      scroll_ok: []                        # optional, top level: selectors allowed to scroll

`ui-check` runs it (a repo without `visual:` is not measured). A failure goes to the builder as
`Visual <screen> @<w>x<h>: <what>`. Nothing here raises: a driver that gives nothing leaves the
screen "not measured", which is a failure line, never a pass.
"""

from __future__ import annotations

import html
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from factory_engine.stepkit.uimeasure import Driver

WAIT = 0.6  # seconds after `go`, for the screen to settle
STATE_POLLS = 8  # looks at a state's `ready`, WAIT apart, before it counts as never reached
BUDGET = 40  # seconds for one screen at one viewport
MAX_LINES = 6  # findings named per kind, screen and viewport

MEASURE = """(async () => {
  const want = %FONTS%, ready = %READY%, scrollOk = %SCROLLOK%;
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
  const ok = e => !!e.closest('[data-scroll-ok]')
    || scrollOk.some(q => { try { return !!e.closest(q); } catch (_) { return false; } });
  const scrollers = [];  // an inner scroll container hides content the page measure never sees
  for (const e of document.body.querySelectorAll('*')) {
    if (e.closest('script,style,[hidden]') || /^(TEXTAREA|INPUT|SELECT)$/.test(e.tagName)) continue;
    const s = getComputedStyle(e);
    if (!shown(e) || !e.clientHeight || !e.clientWidth) continue;
    const y = /auto|scroll/.test(s.overflowY) && e.scrollHeight > e.clientHeight + 1;
    const x = /auto|scroll/.test(s.overflowX) && e.scrollWidth > e.clientWidth + 1;
    if ((y || x) && !ok(e)) scrollers.push(label(e) + ' (' + (y ? 'content ' + e.scrollHeight
      + 'px in ' + e.clientHeight + 'px' : 'content ' + e.scrollWidth + 'px wide in '
      + e.clientWidth + 'px') + ')');
  }
  const covered = [], seen = new Set(items.map(i => i.e));
  for (const a of items) {  // the element painted at the text's centre is not the text's own
    const cx = (a.vr.left + a.vr.right) / 2, cy = (a.vr.top + a.vr.bottom) / 2;
    if (a.vr.right - a.vr.left < 1 || a.vr.bottom - a.vr.top < 1) continue;
    if (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight) continue;
    const top = document.elementFromPoint(cx, cy);
    if (!top || top === a.e || top.contains(a.e) || a.e.contains(top) || seen.has(top)) continue;
    // a modal covers by design
    if (top.closest('dialog,[role=dialog],[aria-modal=true]')) continue;
    const s = getComputedStyle(top);
    const bg = (s.backgroundColor.match(/[0-9.]+/g) || []).map(Number);
    const solid = /^(IMG|VIDEO|CANVAS|PICTURE)$/.test(top.tagName)
      || (bg.length < 4 ? bg.length === 3 : bg[3] >= 0.95);
    if (solid && parseFloat(s.opacity) >= 0.95)
      covered.push(label(a.e) + ' "' + a.t + '" covered by ' + label(top));
  }
  const d = document.documentElement;
  return JSON.stringify({there, missing, faces: loaded.length, texts: items.length, overlaps,
    clipped, outside, scrollers, covered, scrolls: d.scrollHeight > innerHeight + 1
      || d.scrollWidth > innerWidth + 1});
})()"""


def measure_script(fonts: list[str], ready: str = "", scroll_ok: list[str] | None = None) -> str:
    return (MEASURE.replace("%FONTS%", json.dumps(fonts)).replace("%READY%", json.dumps(ready))
            .replace("%SCROLLOK%", json.dumps(scroll_ok or [])))  # fmt: skip


def state_script(selector: str, text: str) -> str:
    """true once the page matches the state's `ready` selector and contains its `ready_text`."""
    return (f"(!{json.dumps(selector)} || !!document.querySelector({json.dumps(selector)}))"
            f" && (document.body.innerText || '').includes({json.dumps(text)})")  # fmt: skip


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
        ("covered", "text covered"),
        ("scrollers", "scrolls inside its container, content hidden"),
    ):
        found = [str(x) for x in m.get(key) or []]
        out += [f"{at}: {what}: {x}" for x in found[:MAX_LINES]]
        if len(found) > MAX_LINES:
            out.append(f"{at}: {what}: {len(found) - MAX_LINES} more")
    if m.get("state_there") is False:  # a state that never applied is the default screen again
        out.append(f"{at}: the state was never reached: its `ready` matched nothing")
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
    top_states, top_ok = _states(raw.get("states"), "visual"), _scroll_ok(raw, "visual")
    for sc in screens:
        where = f"visual.screens[{sc['name']}]"
        sc["states"] = _states(sc["states"], where) if "states" in sc else top_states
        sc["scroll_ok"] = top_ok + _scroll_ok(sc, where)
    return {"fonts": fonts, "viewports": [tuple(v) for v in views], "screens": screens}


def _scroll_ok(raw: dict[str, Any], where: str) -> list[str]:
    ok = raw.get("scroll_ok") or []
    if not (isinstance(ok, list) and all(isinstance(q, str) and q for q in ok)):
        raise ValueError(f"`{where}.scroll_ok` must be a list of selectors")
    return list(ok)


def _states(raw: Any, where: str) -> list[dict[str, str]]:
    """`states:` checked: each a name (file-safe, unique), the `go` snippet that sets it up and the
    `ready` selector or `ready_text` that proves it was reached."""
    if raw is None:
        return []
    names: set[str] = set()
    if not isinstance(raw, list):
        raise ValueError(f"`{where}.states` must be a list of states, each with a `name` and `go`")
    for st in raw:
        name = st.get("name") if isinstance(st, dict) else None
        if not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", name)):
            raise ValueError(f"`{where}.states` entries need a `name` of letters, digits, _ . -")
        if not isinstance(st.get("go"), str) or name in names:
            raise ValueError(f"`{where}.states.{name}` needs its own `go` snippet (a string)")
        ready = [st.get(k, "") for k in ("ready", "ready_text")]
        if not all(isinstance(r, str) for r in ready) or not any(ready):
            raise ValueError(
                f"`{where}.states.{name}` needs a `ready` selector or `ready_text` that proves the "
                "state was reached (a state that never applied must not pass)"
            )
        names.add(name)
    return [{k: st.get(k, "") for k in ("name", "go", "ready", "ready_text")} for st in raw]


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
    scroll_ok: list[str] | None = None,
    then: str = "",
    reached: tuple[str, str] = ("", ""),
) -> Any:
    """One fresh session at the viewport: open `url`, run `go` (then a state's `then`), measure,
    photograph, close. `reached` is a state's (selector, text): polled for a few seconds after the
    state's `go`, the outcome lands in the measurement as `state_there`. The measurement, or None
    when the driver gave nothing."""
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
        if then:
            time.sleep(WAIT)
            d.eval(then)
        time.sleep(WAIT)
        there = None
        if any(reached):
            for _ in range(STATE_POLLS):
                there = d.eval(state_script(*reached))
                if there is True:
                    break
                time.sleep(WAIT)
        got = d.eval(measure_script(fonts, ready, scroll_ok))
        if isinstance(got, dict) and any(reached):
            got["state_there"] = there is True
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
            go = str(s.get("go") or "")
            # the default state always runs; each declared state is the same screen after its `go`
            for state in [None, *s.get("states", [])]:
                name = str(s["name"]) + (f"-{state['name']}" if state else "")
                label = str(s["name"]) + (f" [{state['name']}]" if state else "")
                for width, height in cfg["viewports"]:
                    stem = f"{name}-{width}x{height}"
                    reached = (state["ready"], state["ready_text"]) if state else ("", "")
                    url = origin + str(s.get("path") or "/")
                    shot = folder / f"{stem}-app.png"
                    got = capture(driver, cwd, url, width, height, shot, go, cfg["fonts"],
                                  str(s.get("ready") or ""), s.get("scroll_ok") or [],
                                  state["go"] if state else "", reached)  # fmt: skip
                    failures += judge(label, width, height, got)
                    if s.get("board"):
                        board = folder / f"{stem}-board.png"
                        capture(driver, cwd, f"{base}/{s['board']}", width, height, board, "", [])
                    pair_page(folder, name, width, height, bool(s.get("board")))
    finally:
        if server is not None:
            server.terminate()
    return failures
