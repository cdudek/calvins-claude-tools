"""The code proof check: does the builder's evidence fit the kind of its requirement?

Code reads the builder's own transcript (`agents.parse.tool_runs` over its run logs), never its
claims. A requirement whose proof is missing or does not fit goes to the final check; it is never
PASS by default. Nothing here is stack-specific: the driver commands are a configurable list
(`proof: {drivers: [...]}` in `.factory/factory.yaml`), agent-browser by default.
"""

from __future__ import annotations

import json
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
_DOCTOR_OK = re.compile(r"^DOCTOR OK ([0-9a-f]{4,40})\s*$", re.M)
_STATE_READS = frozenset({"eval", "snapshot", "get", "is"})
_TEST_RUN = re.compile(r"\b(pytest|vitest|jest|mocha|go test|cargo test|rspec|phpunit|test)\b")
_ON, _OFF = ("on", "true", "1", "yes"), ("off", "false", "0", "no", "")
_FAILED = re.compile(
    r"\b(fail(?:ed|ures?)?|errors?|assert\w*|traceback|not ok|exit (?:code )?[1-9])\b", re.I
)
_CLEAN = re.compile(r"\b0 (?:failed|failures|errors)\b", re.I)
_WRITE = re.compile(r"\b(POST|PUT|PATCH|DELETE|INSERT|UPDATE)\b|-X\s|--data|\s-d\s|>>?\s*\S", re.I)
_READ = re.compile(r"\b(GET|SELECT|cat|reload|list|show|read)\b|^curl\b", re.I)
_PERF = re.compile(
    r"\b(trace|profil\w*|vitals|lighthouse|benchmark|hyperfine|perf)\b|^time\b", re.I
)
_UNIT = r"ms|µs|us|ns|s|sec|req/s|rps|ops/s|fps|MB|KB|GB"
_MEASURE = re.compile(rf"(\d[\d,]*(?:\.\d+)?)\s*({_UNIT})(?![\w/])", re.I)
_RATES = frozenset({"req/s", "ops/s", "fps"})
_URL = re.compile(
    r"https?://[^/\s'\"]+(/[^\s'\"?#]*)?|(?<=\s)(/[\w./-]+)|\b[\w.-]+:\d+(/[^\s'\"?#]*)"
)
_TABLE = re.compile(r"\b(?:INTO|UPDATE|FROM)\s+[`\"]?(\w+)", re.I)
_PAYLOAD = re.compile(
    r"(?:--data(?:-raw|-binary|-urlencode)?|-d)\s+(?:(['\"])(.*?)\1|([^\s'\"@]\S*))"
    r"|VALUES\s*\((.*?)\)|echo\s+(['\"]?)(.*?)\5\s*>",
    re.I | re.S,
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
    flags: dict[str, str] = field(default_factory=dict)  # requirement -> capture gaps, advisory

    def gaps(self) -> dict[str, str]:
        return {r: f.why for r, f in self.fits.items() if not f.ok}

    def flagged(self) -> dict[str, str]:
        """Capture gaps (recording, start state, side effect, flag and state captures, style
        snapshots). Owner call 2026-12-14: they never block and never cause a proof round; the PR
        names them and the owner samples it."""
        return dict(self.flags)


def drivers(cwd: Path) -> tuple[str, ...]:
    raw = (repo_config(cwd).get("proof") or {}).get("drivers")
    return tuple(str(d) for d in raw) if isinstance(raw, list) and raw else DRIVERS


def proof_config(cwd: Path) -> dict[str, Any]:
    """`proof:` of .factory/factory.yaml: `drivers`, `record` (false: a driver without video) and
    `flag` (the command that sets a feature flag, with `{name}` and `{value}`)."""
    raw = repo_config(cwd).get("proof")
    return raw if isinstance(raw, dict) else {}


def own_runs(visits: dict[str, Runs], log: str) -> Runs:
    """What the session that wrote `log` ran: every visit whose name differs from it only by an
    `-a<n>` attempt suffix (a resumed session) belongs together, oldest first, up to the attempt
    `log` names: a later attempt cannot supply proof to a row submitted in an earlier one."""

    def split(name: str) -> tuple[str, int]:
        m = re.fullmatch(r"(.*)-a(\d+)", name)
        return (m[1], int(m[2])) if m else (name, 1)

    base, last = split(log)
    return [r for k, v in visits.items() if split(k)[0] == base and split(k)[1] <= last
            for r in v]  # fmt: skip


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
    """A relative evidence path, from the checkout or the repo above it: a builder writes into
    the main repo's `changes/<slug>/evidence`, and the check runs in a worktree under it (w86)."""
    p = Path(path)
    if p.is_absolute():
        return p
    here = cwd.resolve()
    return next((r / p for r in [here, *here.parents] if (r / p).exists()), cwd / p)


def evidence_dir(cwd: Path, slug: str) -> Path:
    """The change's evidence folder, found the way a capture is (`resolve`)."""
    return resolve(cwd, f"changes/{slug}/evidence")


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
    return [i for i, (c, out) in enumerate(runs)
            if cmd and (cmd in c.strip() or c.strip() in cmd)
            # `factory heavy` did not run it, or not to its end
            and "HEAVY BUSY" not in out and "HEAVY LIMIT" not in out]  # fmt: skip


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


def _objects(cmd: str) -> set[str]:
    """What a command touches: URL paths, tables, redirect targets (lower-case)."""
    out = {(m[1] or m[2] or m[3]).strip("/").lower() for m in _URL.finditer(cmd)
           if m[1] or m[2] or m[3]}  # fmt: skip
    out |= {m[1].lower() for m in _TABLE.finditer(cmd)}
    out |= {m[1].strip("'\"").lower() for m in re.finditer(r">>?\s*(\S+)", cmd)}
    return {o for o in out if o}


def _leaves(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [x for v in node.values() for x in _leaves(v)]
    if isinstance(node, list):
        return [x for v in node for x in _leaves(v)]
    return [] if node is None else [str(node)]


def _values(cmd: str) -> set[str]:
    """What a write stores (a --data body, VALUES list or echoed text), lower-case. A JSON body or
    a `k=v&k=v` form gives its values only: a read may select one field without printing its
    name."""
    m = _PAYLOAD.search(cmd)
    text = next((g for g in (m.group(2), m.group(3), m.group(4), m.group(6)) if g), "") if m else ""
    try:
        parts = _leaves(json.loads(text))
    except ValueError:
        parts = re.findall(r"(?:^|&)[\w.-]+=([^&]*)", text) or [text]
    return {w.lower() for p in parts for w in re.findall(r"[\w.@-]+", p)}


_BAD_STATUS = re.compile(r"(?:HTTP/[\d.]+\s+|status\W+|code\W+)[45]\d\d\b|\A\s*[45]\d\d\s*\Z", re.I)
_ROUND_TRIP = re.compile(r"round[\s_-]?trip", re.I)


def _succeeded(out: str) -> bool:
    return not (_failing(out) or _BAD_STATUS.search(out) or "HEAVY LIMIT" in out)


def _data(runs: Runs) -> tuple[str, str]:
    """(why not, flag): a write that succeeded, then a read that succeeded of the same object
    showing what was written. A write whose value cannot be read off the command (`-d @file`) is
    flagged for the owner's sample, never passed; a passing round-trip test run also proves it."""
    if any(_TEST_RUN.search(c) and _ROUND_TRIP.search(c + o) and _succeeded(o) for c, o in runs):
        return "", ""
    writes = [i for i, (c, _) in enumerate(runs) if _WRITE.search(c)]
    reads = [i for i, (c, _) in enumerate(runs) if _READ.search(c)]
    if not any(r > w for w in writes for r in reads):
        return "no write followed by a read-back", ""
    ok = [w for w in writes if _succeeded(runs[w][1])]
    if not ok:
        return "the write failed (a non-2xx status or an error), so nothing was stored", ""
    unread = False
    for w in ok:
        objs, vals = _objects(runs[w][0]), _values(runs[w][0])
        for r in (r for r in reads if r > w and _succeeded(runs[r][1])):
            cmd, out = runs[r][0].lower(), runs[r][1].lower()
            if not (not objs or any(o in cmd for o in objs)):
                continue
            if vals and all(v in out for v in vals):
                return "", ""
            unread = unread or not vals
    if unread:
        return "", "the stored value could not be read off the write command: sample the round trip"
    return "no read-back of the object the write changed shows the value it wrote", ""


_CD = re.compile(r"^\s*cd\s+(\S+)\s*&&\s*")
_REV_MOVES = re.compile(
    r"\bgit\s+(?:-C\s+\S+\s+)?(?:checkout|switch|stash|worktree|reset|cherry-pick|merge|rebase|"
    r"commit|apply|am|pull)\b"
)
_SHA = re.compile(r"\b[0-9a-f]{40}\b")
_DECL = re.compile(r"\b(metric|unit|direction)\s*[:=]\s*([^\s,;]+)", re.I)
_BARE = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?![\w.])")
# unit -> (family, size in the family's base unit): only units of one family compare
_SCALE: dict[str, tuple[str, float]] = {
    "s": ("time", 1.0), "sec": ("time", 1.0), "ms": ("time", 1e-3), "us": ("time", 1e-6),
    "\u00b5s": ("time", 1e-6), "ns": ("time", 1e-9),
    "kb": ("size", 1e3), "mb": ("size", 1e6), "gb": ("size", 1e9),
    "rps": ("req/s", 1.0), "req/s": ("req/s", 1.0), "ops/s": ("ops/s", 1.0), "fps": ("fps", 1.0),
}  # fmt: skip


def _measure(out: str, unit: str = "", metric: str = "") -> tuple[float, str] | None:
    """The number (and its unit) of a run's output: the line of the declared `metric` when there is
    one; a bare number takes the declared `unit`."""
    lines = [ln for ln in out.splitlines() if metric.lower() in ln.lower()] if metric else [out]
    for text in lines:
        if m := _MEASURE.search(text):
            return float(m[1].replace(",", "")), m[2].lower()
        if unit and (b := _BARE.search(text)):
            return float(b[1].replace(",", "")), unit.lower()
    return None


def _revisions(runs: Runs) -> list[tuple[str, int, str]]:
    """Per run, the revision it ran on: its `cd <dir> &&`, how many revision-moving git commands
    came before it, and the last `git rev-parse` sha printed."""
    moves, sha, out = 0, "", []
    for c, o in runs:
        out.append((m[1] if (m := _CD.match(c)) else "", moves, sha))
        moves += bool(_REV_MOVES.search(c))
        if "rev-parse" in c and (found := _SHA.search(o)):
            sha = found[0]
    return out


def _perf(runs: Runs, claim: str) -> tuple[str, str]:
    """(why not, flag) for the before and after of one workload on two revisions, in one unit
    family, moving the way the check declares (`direction: lower|higher`, `unit:`, `metric:` in
    the claim, a command or its output) or its unit implies. A bare number with no declared unit
    or direction cannot be judged: flagged for the owner's sample, never refused or passed."""
    decl = {
        k.lower(): v.lower()
        for k, v in _DECL.findall("\n".join([claim, *(c + "\n" + o for c, o in runs)]))
    }
    revs = _revisions(runs)
    by: dict[str, list[int]] = {}
    for i, (c, o) in enumerate(runs):
        if _PERF.search(c) and o.strip():
            by.setdefault(" ".join(_CD.sub("", c).split()), []).append(i)
    pairs = [v for v in by.values() if len(v) >= 2]
    if not pairs:
        # one command whose output carries both measurements (hyperfine with two commands, a
        # compare tool): it cannot be bound to revisions from the transcript, so it is sampled
        if any(len(_MEASURE.findall(runs[v[0]][1])) >= 2 for v in by.values()):
            return "", "one benchmark command measured both sides: sample it, it is not judged"
        return "fewer than two measurements of the same workload command (before and after)", ""
    why, flag, hard = "no measured number with a unit in the before and after output", "", False
    for v in pairs:
        i, j = v[0], v[-1]
        if revs[i] == revs[j]:
            why = (
                "both measurements ran on the same revision: measure the base, move to the "
                "candidate (checkout, stash, worktree or `cd` into it), then measure again"
            )
            hard = True
            continue
        a = _measure(runs[i][1], decl.get("unit", ""), decl.get("metric", ""))
        b = _measure(runs[j][1], decl.get("unit", ""), decl.get("metric", ""))
        if not a or not b:
            if _BARE.search(runs[i][1]) and _BARE.search(runs[j][1]):
                flag = "the benchmark printed bare numbers: declare `unit:` and `direction:`"
            continue
        (fa, sa), (fb, sb) = _SCALE.get(a[1], (a[1], 1.0)), _SCALE.get(b[1], (b[1], 1.0))
        if fa != fb:
            why, hard = f"before is in {a[1]}, after in {b[1]}: not the same unit", True
            continue
        direction = decl.get("direction") or (
            "higher" if fa in _RATES else "lower" if fa in ("time", "size") else ""
        )
        if direction not in ("lower", "higher"):
            flag = f"no declared direction for {a[1]}: declare `direction: lower|higher`"
            continue
        x, y = a[0] * sa, b[0] * sb
        if (y > x) if direction == "higher" else (y < x):
            return "", ""
        why = f"{a[0]:g} to {b[0]:g} {a[1]} does not move {direction}, the way the check needs"
        hard = True
    return ("", flag) if flag and not hard else (why, "")


def _fit(kind: str, req: str, evidence: dict[str, Any], notes: ChangeNotes, runs: Runs,
         cwd: Path, own: Runs) -> tuple[str, str]:  # fmt: skip
    """(why the proof does not fit `kind`, advisory capture gap): both "" when it fits. `own` is
    what the visit that submitted the evidence ran; `runs` is everything the builder ran. A
    screenshot, board or style snapshot gap is advisory (never blocks)."""
    command = str(evidence.get("command") or "")
    if kind == "other":
        return "", ""
    shown = ran_and_saw(command, evidence.get("observed"), own)  # that visit's own run shows it
    unproven = (
        ""
        if shown
        else f"`{command}` was not run in the submitting visit, or its output lacks the observed "
        "text (quote a shorter line, or rerun it with shorter output)"
    )
    if kind in ("api", "cli"):
        return unproven, ""
    if kind == "bugfix":
        return _bugfix(runs, command), ""
    if kind == "data":  # a write then a read back, or the requirement's own passing test run
        return ("", "") if shown and _TEST_RUN.search(command) else _data(runs)
    if kind == "perf":
        return _perf(runs, notes.requirements.get(req, ""))
    states = notes.states.get(req, [])
    missing = [s for s in states if not find_shot(cwd, runs, "", s)]
    if kind == "design":
        if not notes.boards or notes.bad:
            return "", "the boards are not all mapped or dropped"
        mapped = [v for v in notes.boards.values() if not v.startswith("dropped:")]
        missing = [
            v for v in mapped if not find_shot(cwd, runs, *(x.strip() for x in v.split(",")))
        ]
    if kind == "visual" and not screenshots(runs):
        return "", "no screenshot"
    return "", f"no screenshot for: {', '.join(missing)}" if missing else ""


def _drv(command: str, drive: tuple[str, ...]) -> tuple[str, list[str]] | None:
    """(verb, arguments) of a driver command, None when it is not one."""
    wrapped = re.fullmatch(r"\s*\S*sh\s+-l?c\s+(['\"])(.*)\1\s*", command, re.S)
    toks = (wrapped.group(2) if wrapped else command).split()
    # a configured driver may be several words (`npx agent-browser`): its words match consecutive
    # tokens, each as a substring (so a path to the binary still counts)
    hits = []
    for d in drive:
        w = d.split()
        hits += [(i, len(w)) for i in range(len(toks) - len(w) + 1)
                 if w and all(x in toks[i + j] for j, x in enumerate(w))]  # fmt: skip
    at, n = min(hits) if hits else (None, 0)
    rest = (
        [t.strip("'\"") for t in toks[at + n :] if not t.startswith("-")] if at is not None else []
    )
    return (rest[0], rest[1:]) if rest else None


def _match(runs: Runs, command: Any, observed: Any) -> list[int]:
    return [i for i, r in enumerate(runs) if ran_and_saw(command, observed, [r])]


def _row_fit(row: dict[str, Any], own: Runs, drive: tuple[str, ...]) -> str:
    """Why the row does not hold, or "" (the merge gate, one read per requirement): the row's
    end-state command ran in the submitting visit and its output holds the observed text, and a
    `DOCTOR OK` line bound to the row's commit came before it. Recordings, per-state and per-flag
    captures and style snapshots are no longer the builder's: code captures them after the hidden
    tests pass (`stepkit/shots.py`)."""
    command, observed = str(row.get("command") or ""), row.get("observed")
    ends = _match(own, command, observed)
    if not ends:
        return (
            f"`{command}` was not run in the submitting visit, or its output lacks the observed "
            "text (quote a shorter line, or rerun it with shorter output)"
        )
    d = _drv(command, drive)
    if not d or d[0] not in _STATE_READS:
        return f"the end-state read `{command}` is not a driver eval, snapshot, get or is command"
    sha = str(row.get("sha") or "")
    oks = [m.group(1) for c, o in own[: ends[-1]] if "DOCTOR OK" not in c
           for m in _DOCTOR_OK.finditer(o)]  # fmt: skip
    if not oks:
        return "no `DOCTOR OK <sha>` line (`factory doctor --port <port>`) before the read"
    if sha and not any(sha.startswith(k) for k in oks):
        return f"doctor ran on {oks[-1]}, not on the commit {sha[:12]} the proof is bound to"
    return ""


def _norm(row: dict[str, Any]) -> tuple[str, str, str]:
    raw = row.get("flag")
    f: dict[str, Any] = raw if isinstance(raw, dict) else {}
    v = str(f.get("value", "")).strip().lower()
    return (str(row.get("state") or "default").strip().lower(), str(f.get("name") or ""),
            "on" if v in _ON else "off" if f else "")  # fmt: skip


def row_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    """An evidence row's identity: its requirement, state and flag variant."""
    return (str(row.get("req")), *_norm(row))


def _ui_flow(rows: list[dict[str, Any]], runs: Runs, visits: dict[str, Runs] | None,
             drive: tuple[str, ...]) -> str:  # fmt: skip
    """The gap of a `ui-flow` requirement: "" when one passing row has an end-state read (owner
    call 2026-12-14: one read per requirement is the gate), else why the rows do not hold."""
    whys: list[str] = []
    for r in reversed(rows):
        log = str(r.get("log") or "")
        own = own_runs(visits, log) if visits is not None and log else runs
        if not (why := _row_fit(r, own, drive)):
            return ""
        whys.append(why)
    return whys[0] if whys else "no end-state read"


def check(
    notes: ChangeNotes, evidence: list[dict[str, Any]], runs: Runs | None, cwd: Path,
    drive: tuple[str, ...] = DRIVERS, visits: dict[str, Runs] | None = None,
) -> Check:  # fmt: skip
    """Per requirement of change.md: does the latest builder evidence PASS and fit its kind? The
    boards that have an app screenshot are paired for the final check, which compares them by
    vision: those requirements are never carried."""
    by = {str(e.get("req")): e for e in evidence}
    allrows: dict[str, list[dict[str, Any]]] = {}
    for e in evidence:
        allrows.setdefault(str(e.get("req")), []).append(e)
    out = Check()
    for req in notes.requirements:
        ev, kind = by.get(req), notes.kind(req)
        out.kinds[req] = kind
        passing = [e for e in allrows.get(req, []) if e.get("result") == "PASS"]
        if kind == "ui-flow" and runs is not None and passing:
            why = _ui_flow(passing, runs, visits, drive)
            out.fits[req] = Fit(not why, why)
        elif ev is None or ev.get("result") != "PASS":
            out.fits[req] = Fit(False, "no builder PASS evidence")
        elif kind != "other" and runs is None:
            out.fits[req] = Fit(False, "no builder transcript to judge the proof by")
        else:
            log = str(ev.get("log") or "")
            own = own_runs(visits, log) if visits is not None and log else runs or []
            why, flagged = _fit(kind, req, ev, notes, runs or [], cwd, own)
            out.fits[req] = Fit(not why, why)
            if flagged and not why:
                out.flags[req] = flagged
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
