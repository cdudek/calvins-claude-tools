"""The code proof check: does the builder's evidence fit the kind of its requirement?

Code reads the builder's own transcript (`agents.parse.tool_runs` over its run logs), never its
claims. A requirement whose proof is missing or does not fit goes to the final check; it is never
PASS by default. Nothing here is stack-specific: the driver commands are a configurable list
(`proof: {drivers: [...]}` in `.factory/factory.yaml`), agent-browser by default.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory_engine.agents.parse import tool_runs
from factory_engine.light import ChangeNotes
from factory_engine.stepkit.app import repo_config
from factory_engine.stepkit.findings import ran_and_saw

Runs = list[tuple[str, str]]
BOARDS_BY_VISION = "boards are compared with the screenshots by vision"
DRIVERS = ("agent-browser",)
_IMAGE = re.compile(r"(\S+\.(?:png|jpe?g|webp))", re.I)
_DOCTOR = re.compile(r"\b(doctor|health|healthz|readiness)\b", re.I)
_FAILED = re.compile(
    r"\b(fail(?:ed|ures?)?|errors?|assert\w*|traceback|not ok|exit (?:code )?[1-9])\b", re.I
)
_CLEAN = re.compile(r"\b0 (?:failed|failures|errors)\b", re.I)
_WRITE = re.compile(r"\b(POST|PUT|PATCH|DELETE|INSERT|UPDATE)\b|-X\s|--data|\s-d\s|>>?\s*\S", re.I)
_READ = re.compile(r"\b(GET|SELECT|cat|reload|list|show|read)\b|^curl\b", re.I)
_PERF = re.compile(
    r"\b(trace|profil\w*|vitals|lighthouse|benchmark|hyperfine|perf)\b|^time\b", re.I
)


@dataclass
class Fit:
    ok: bool
    why: str = ""


@dataclass
class Check:
    """The verdict per requirement, and the board and screenshot pairs the final check compares."""

    fits: dict[str, Fit] = field(default_factory=dict)
    boards: list[dict[str, Any]] = field(default_factory=list)
    shots: dict[str, str] = field(default_factory=dict)  # state -> app screenshot, resolved
    kinds: dict[str, str] = field(
        default_factory=dict
    )  # requirement -> its kind, for a gap's words

    def gaps(self) -> dict[str, str]:
        return {r: f.why for r, f in self.fits.items() if not f.ok}


def drivers(cwd: Path) -> tuple[str, ...]:
    raw = (repo_config(cwd).get("proof") or {}).get("drivers")
    return tuple(str(d) for d in raw) if isinstance(raw, list) and raw else DRIVERS


def builder_visits(cwd: Path, slug: str) -> dict[str, Runs] | None:
    """What each builder session ran, oldest first, keyed by its log name (`build-v1-i1-<task>`,
    what an evidence record's `log` names): the logs of the `build` and `fix-*` steps in
    `.factory/runs/<slug>/` (children included). None when there is no such log."""
    for root in [cwd.resolve(), *cwd.resolve().parents]:
        logs = sorted(
            (p for p in (root / ".factory" / "runs" / slug).rglob("logs/*-run.log")
             if re.match(r"(build|fix)[-\w]*-v\d+-i\d+", p.name)),
            key=lambda p: p.stat().st_mtime,
        )  # fmt: skip
        if logs:
            out: dict[str, Runs] = {}
            for p in logs:
                out.setdefault(p.name.removesuffix("-run.log"), []).extend(
                    tool_runs(p.read_text(errors="replace"))
                )
            return out
    return None


def builder_runs(cwd: Path, slug: str) -> Runs | None:
    """Everything the builder sessions ran, oldest first. None when there is no such log."""
    visits = builder_visits(cwd, slug)
    return None if visits is None else [r for v in visits.values() for r in v]


def resolve(cwd: Path, path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else cwd / p


def screenshots(runs: Runs) -> list[tuple[str, str]]:
    """(command, image path) for every screenshot command the builder ran."""
    return [(c, m.group(1).strip("'\"")) for c, _ in runs if "screenshot" in c
            for m in [_IMAGE.search(c)] if m]  # fmt: skip


def find_shot(cwd: Path, runs: Runs, screen: str, state: str) -> str | None:
    """The latest screenshot whose command names the state (and, better, the screen) and whose
    file exists."""
    have = [(c.lower(), p) for c, p in screenshots(runs) if resolve(cwd, p).is_file()]
    hit = [(c, p) for c, p in have if state.lower() in c]
    best = [p for c, p in hit if screen and screen.lower() in c] or [p for _, p in hit]
    return str(resolve(cwd, best[-1])) if best else None


def _ran(runs: Runs, command: str) -> list[int]:
    cmd = command.strip()
    return [i for i, (c, _) in enumerate(runs) if cmd and (cmd in c.strip() or c.strip() in cmd)]


def _failing(out: str) -> bool:
    return bool(_FAILED.search(out)) and not _CLEAN.search(out)


def _bugfix(runs: Runs, command: str) -> str:
    seen = _ran(runs, command)
    commits = [i for i, (c, _) in enumerate(runs) if "git commit" in c]
    first = next((i for i in seen if _failing(runs[i][1])), None)
    if first is None:
        return f"`{command}` never showed the bug failing"
    after = [i for i in seen if i > first and not _failing(runs[i][1])]
    if not after or not any(first < c < after[-1] for c in commits):
        return f"`{command}` failed before, but no passing run follows a fix commit"
    return ""


def _data(runs: Runs) -> str:
    w = next((i for i, (c, _) in enumerate(runs) if _WRITE.search(c)), None)
    if w is None or not any(_READ.search(c) for c, _ in runs[w + 1 :]):
        return "no write followed by a read-back"
    return ""


def _fit(kind: str, req: str, evidence: dict[str, Any], notes: ChangeNotes, runs: Runs,
         cwd: Path, drive: tuple[str, ...], own: Runs) -> str:  # fmt: skip
    """Why the proof does not fit `kind`, or "". `own` is what the visit that submitted the
    evidence ran; `runs` is everything the builder ran."""
    command = str(evidence.get("command") or "")
    if kind == "other":
        return ""
    shown = ran_and_saw(command, evidence.get("observed"), own)  # that visit's own run shows it
    unproven = (
        ""
        if shown
        else f"`{command}` was not run in the submitting visit, or its output lacks the observed "
        "text (quote a shorter line, or rerun it with shorter output)"
    )
    if kind in ("api", "cli"):
        return unproven
    if kind == "bugfix":
        return _bugfix(runs, command)
    if kind == "data":
        return _data(runs)
    if kind == "perf":
        runs_ = {o.strip() for c, o in runs if _PERF.search(c) and o.strip()}
        return "" if len(runs_) >= 2 else "fewer than two measurements (before and after)"
    states = notes.states.get(req, [])
    missing = [s for s in states if not find_shot(cwd, runs, "", s)]
    if kind == "ui-flow":
        drive_at = next((i for i, (c, _) in enumerate(runs) if any(d in c for d in drive)
                         and not _DOCTOR.search(c) and "screenshot" not in c), None)  # fmt: skip
        if drive_at is None:
            return "no driver command in the transcript"
        if not any(_DOCTOR.search(c) for c, _ in runs[:drive_at]):
            return "no doctor or health command before the first driving command"
        if unproven:
            return unproven
    if kind == "design":
        if not notes.boards or notes.bad:
            return "the boards are not all mapped or dropped"
        mapped = [v for v in notes.boards.values() if not v.startswith("dropped:")]
        missing = [
            v for v in mapped if not find_shot(cwd, runs, *(x.strip() for x in v.split(",")))
        ]
    if kind == "visual" and not screenshots(runs):
        return "no screenshot"
    return f"no screenshot for: {', '.join(missing)}" if missing else ""


def check(
    notes: ChangeNotes, evidence: list[dict[str, Any]], runs: Runs | None, cwd: Path,
    drive: tuple[str, ...] = DRIVERS, visits: dict[str, Runs] | None = None,
) -> Check:  # fmt: skip
    """Per requirement of change.md: does the latest builder evidence PASS and fit its kind? The
    boards that have an app screenshot are paired for the final check, which compares them by
    vision: those requirements are never carried."""
    by = {str(e.get("req")): e for e in evidence}
    out = Check()
    for req in notes.requirements:
        ev, kind = by.get(req), notes.kind(req)
        out.kinds[req] = kind
        if ev is None or ev.get("result") != "PASS":
            out.fits[req] = Fit(False, "no builder PASS evidence")
        elif kind != "other" and runs is None:
            out.fits[req] = Fit(False, "no builder transcript to judge the proof by")
        else:
            log = str(ev.get("log") or "")
            own = visits.get(log, []) if visits is not None and log else runs or []
            why = _fit(kind, req, ev, notes, runs or [], cwd, drive, own)
            out.fits[req] = Fit(not why, why)
    owner = next((r for k in ("design", "ui-flow", "visual", "other")
                  for r in notes.requirements if notes.kind(r) == k), "")  # fmt: skip
    for board, to in notes.boards.items():
        if to.startswith("dropped:"):
            continue
        screen, state = (x.strip() for x in to.split(","))
        shot = find_shot(cwd, runs or [], screen, state)
        image = str(resolve(cwd, board))
        out.boards.append({"req": owner, "board": board, "screen": screen, "state": state,
                           "boardImage": image, "appScreenshot": shot})  # fmt: skip
        if owner and shot and out.fits.get(owner, Fit(False)).ok:
            out.fits[owner] = Fit(False, BOARDS_BY_VISION)
    for states in notes.states.values():
        for s in states:
            if shot := find_shot(cwd, runs or [], "", s):
                out.shots[s] = shot
    return out
