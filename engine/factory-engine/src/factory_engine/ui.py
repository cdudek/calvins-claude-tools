"""`factory ui`: a static HTML timeline of one run, served on 127.0.0.1 (D9).

Built from events.jsonl (one span per step visit) and the agent log files next to it. No script,
no external resource. Every string that came from a run is escaped. Verifier logs sit in
`private-logs/` because they may quote holdouts: they are neither linked nor served.
"""

from __future__ import annotations

import glob
import html
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from factory_engine.record import RunRecord
from factory_engine.runs import events_of

CSS = """
:root{--bg:#fff;--fg:#1a1a1a;--dim:#666;--line:#ddd;--ok:#1a7f37;--bad:#b42318;--warn:#9a6700}
@media(prefers-color-scheme:dark){:root{--bg:#161616;--fg:#eee;--dim:#999;--line:#333;
--ok:#4ac26b;--bad:#ff7b72;--warn:#d4a72c}}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0 auto;
max-width:70rem;padding:1rem 16px}
table{border-collapse:collapse;width:100%}th,td{border-bottom:1px solid var(--line);
padding:.35rem .5rem;text-align:left;vertical-align:top}th{color:var(--dim);font-weight:600}
.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}.dim{color:var(--dim)}
.wrap{overflow-x:auto}a{color:inherit}
"""
CSP = "default-src 'none'; style-src 'unsafe-inline'"
_GOOD = {"passed", "done", "merged", "local", "skipped", "clean"}
_BAD = {"failed", "blocked", "exhausted", "loop-guard", "invalid", "bug"}


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


def _logs(runs: Path, step: str, visit: int) -> tuple[list[str], bool]:
    """(public log file names of this visit, whether it also has private ones)."""
    pattern = f"{glob.escape(step)}-v{visit}-i*.log"
    public = (
        sorted(p.name for p in (runs / "logs").glob(pattern)) if (runs / "logs").is_dir() else []
    )
    private = (
        any((runs / "private-logs").glob(pattern)) if (runs / "private-logs").is_dir() else False
    )
    return public, private


def _row(runs: Path, ev: dict[str, Any], t0: float) -> str:
    step, visit, outcome = ev.get("step", ""), ev.get("visit", 0), ev.get("outcome")
    seconds = float(ev.get("end", 0)) - float(ev.get("start", 0))
    cls = "ok" if outcome in _GOOD else "bad" if outcome in _BAD else "warn"
    logs, private = _logs(runs, str(step), int(visit)) if isinstance(visit, int) else ([], False)
    links = [f'<a href="logs/{e(n)}">{e(n)}</a>' for n in logs]
    links += ['<span class="dim">private log</span>'] if private else []
    cost = ev.get("cost")
    return (
        f"<tr><td>{e(step)}</td><td>#{e(visit)}</td>"
        f'<td class="{cls}">{e(outcome)}{" (" + e(ev["note"]) + ")" if ev.get("note") else ""}</td>'
        f"<td>+{float(ev.get('start', t0)) - t0:.0f}s</td><td>{seconds:.1f}s</td>"
        f"<td>{e(ev.get('model', ''))}</td>"
        f"<td>{'' if cost is None else '$' + format(float(cost), '.4f')}</td>"
        f"<td>{'<br>'.join(links)}</td></tr>"
    )


def render(run_id: str, rec: RunRecord, events: list[dict[str, Any]], runs: Path) -> str:
    t0 = min((float(ev.get("start", 0)) for ev in events), default=0.0)
    rows = "\n".join(_row(runs, ev, t0) for ev in events)
    asks = [q for q in rec.questions if q["status"] == "open"]
    ask = f"<p class='warn'>Open question: {e(asks[0]['text'])}</p>" if asks else ""
    why = f" <span class='dim'>{e(rec.reason)}</span>" if rec.reason else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Run timeline</title><style>{CSS}</style></head><body>"
        f"<h1>{e(run_id)}</h1><p>Flow {e(rec.flow)}, status <b>{e(rec.status)}</b>{why}</p>{ask}"
        '<div class="wrap"><table><thead><tr><th>Step</th><th>Visit</th><th>Outcome</th>'
        "<th>Start</th><th>Took</th><th>Model</th><th>Cost</th><th>Logs</th></tr></thead>"
        f"<tbody>\n{rows}\n</tbody></table></div></body></html>\n"
    )


def write(repo: Path, run_id: str, rec: RunRecord) -> Path:
    runs = repo / ".factory" / "runs" / run_id
    runs.mkdir(parents=True, exist_ok=True)
    out = runs / "ui.html"
    out.write_text(render(run_id, rec, events_of(repo, run_id), runs))
    return out


def serve(runs: Path, port: int = 0) -> ThreadingHTTPServer:
    """GET / is the timeline, GET /logs/<file> a public log; everything else is a 404. Binds
    127.0.0.1 only. The caller runs `serve_forever` (or a thread) and closes it."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?")[0]
            target = runs / "ui.html" if path in ("/", "/ui.html") else None
            if path.startswith("/logs/"):
                name = Path(path.removeprefix("/logs/")).name  # no traversal: only a file name
                target = runs / "logs" / name
            if target is None or not target.is_file():
                self.send_error(404)
                return
            body = target.read_bytes()
            self.send_response(200)
            kind = "text/html" if target.suffix == ".html" else "text/plain"
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header(
                "Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'"
            )
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve_in_thread(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return t
