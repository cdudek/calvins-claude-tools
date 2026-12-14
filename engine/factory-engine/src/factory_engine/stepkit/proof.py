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

from factory_engine import holdouts
from factory_engine.agents.parse import tool_runs
from factory_engine.light import ChangeNotes
from factory_engine.stepkit.app import repo_config
from factory_engine.stepkit.findings import ran_and_saw

Runs = list[tuple[str, str]]
BOARDS_BY_VISION = "boards are compared with the screenshots by vision"
DRIVERS = ("agent-browser",)
_IMAGE = re.compile(r"(\S+\.(?:png|jpe?g|webp))", re.I)
_DOCTOR_OK = re.compile(r"^DOCTOR OK ([0-9a-f]{4,40})\s*$", re.M)
# agent-browser verbs that are not a trigger: they read state or manage the capture
_READS = frozenset(
    {
        "eval",
        "snapshot",
        "get",
        "is",
        "screenshot",
        "record",
        "network",
        "console",
        "doctor",
        "errors",
        "vitals",
        "a11y",
        "trace",
        "profiler",
        "wait",
    }
)
_STATE_READS = frozenset({"eval", "snapshot", "get", "is"})
_FILE_READS = ("cat", "head", "tail", "grep", "jq", "sqlite3", "psql", "redis-cli", "ls", "wc")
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


def writer_states(cwd: Path, slug: str) -> list[dict[str, Any]] | None:
    """The holdout writer's state NAMES for this change (never a test or code): each
    `{name, kind: action | unavailable | observed, covers: [ac ids]}`. None: no writer answer."""
    f = holdouts.states_file(cwd, slug)
    try:
        raw = json.loads(f.read_text()) if f.is_file() else None
    except ValueError:
        return None
    return (
        [s for s in raw if isinstance(s, dict) and s.get("name")] if isinstance(raw, list) else None
    )


def _applies(req: str, w: dict[str, Any], notes: ChangeNotes) -> bool:
    """A writer state applies to a ui-flow requirement only when the acceptance ids its transition
    tests cover overlap the requirement's `ac`; a state with no link applies to none."""
    return bool(set(w.get("covers") or []) & set(notes.acs.get(req) or []))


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
         cwd: Path, drive: tuple[str, ...], own: Runs,
         styles: Path | None = None) -> tuple[str, str]:  # fmt: skip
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
    if kind == "data":
        return _data(runs), ""
    if kind == "perf":
        runs_ = {o.strip() for c, o in runs if _PERF.search(c) and o.strip()}
        return ("" if len(runs_) >= 2 else "fewer than two measurements (before and after)"), ""
    states = notes.states.get(req, [])
    missing = [s for s in states if not find_shot(cwd, runs, "", s)]
    if kind == "design":
        if not notes.boards or notes.bad:
            return "", "the boards are not all mapped or dropped"
        mapped = [v for v in notes.boards.values() if not v.startswith("dropped:")]
        missing = [
            v for v in mapped if not find_shot(cwd, runs, *(x.strip() for x in v.split(",")))
        ]
        if not missing and styles is not None:  # req-12: one style snapshot per mapped screen state
            from factory_engine.stepkit import style  # style imports proof

            names = ["-".join(x.strip() for x in v.split(",")) for v in mapped]
            if lost := style.missing(styles, names):
                return "", "; ".join(f"no style snapshot for {n}" for n in lost)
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


def _flag_cmds(template: str, name: str, value: str) -> list[str]:
    aliases = _ON if value in _ON else _OFF
    return [" ".join(template.replace("{name}", name).replace("{value}", v).split())
            for v in dict.fromkeys([value, *aliases])]  # fmt: skip


def _side_effect(row: dict[str, Any], own: Runs, t: int, stop: int | None,
                 drive: tuple[str, ...]) -> str:  # fmt: skip
    se = row.get("sideEffect")
    if not isinstance(se, dict) or not se.get("command") or not se.get("observed"):
        return "no sideEffect {command, observed} (reload then read, network requests, curl, file)"
    cmd = str(se["command"])
    hits = [i for i in _match(own, cmd, se["observed"]) if i > t and (stop is None or i < stop)]
    if not hits:
        return (
            f"the side effect `{cmd}` was not run after the trigger inside the capture, "
            "or its output lacks the observed text"
        )
    d, c = _drv(cmd, drive), " ".join(cmd.split())
    for i in hits:
        if d and d[0] == "network" and d[1][:1] == ["requests"]:
            return ""
        if (
            d
            and d[0] in _STATE_READS
            and any(
                (x := _drv(own[j][0], drive)) and x[0] in ("reload", "open")
                for j in range(t + 1, i)
            )
        ):
            return ""
        if not d and not _WRITE.search(c) and (c.startswith("curl") or c.split()[0] in _FILE_READS):
            return ""
    return (
        f"the side effect `{cmd}` reads only pixels (reload then a read, network requests, "
        "a curl GET or a file read)"
    )


def _row_fit(row: dict[str, Any], flag: tuple[str, str], setup: str, own: Runs, cwd: Path,
             drive: tuple[str, ...], cfg: dict[str, Any]) -> tuple[str, str]:  # fmt: skip
    """(hard, soft). Hard, the merge gate: the row's end-state command ran in the submitting visit
    and its output holds the observed text, and a `DOCTOR OK` line bound to the row's commit came
    before the capture. Soft, advisory (owner call 2026-12-14): the recording, trigger, start
    state, side effect and flag captures."""
    command, observed = str(row.get("command") or ""), row.get("observed")
    ends = _match(own, command, observed)
    if not ends:
        return (
            f"`{command}` was not run in the submitting visit, or its output lacks the observed "
            "text (quote a shorter line, or rerun it with shorter output)"
        ), ""
    marks = [i for i, (c, _) in enumerate(own) if (x := _drv(c, drive)) and x[0] == "record"
             and x[1][:1] == ["start"] and i < ends[-1]]  # fmt: skip
    sha = str(row.get("sha") or "")
    oks = [m.group(1) for c, o in own[: marks[-1] if marks else ends[-1]] if "DOCTOR OK" not in c
           for m in _DOCTOR_OK.finditer(o)]  # fmt: skip
    if not oks:
        return "no `DOCTOR OK <sha>` line (`factory doctor --port <port>`) before the capture", ""
    if sha and not any(sha.startswith(k) for k in oks):
        return f"doctor ran on {oks[-1]}, not on the commit {sha[:12]} the proof is bound to", ""
    return "", _capture_why(row, flag, setup, own, cwd, drive, cfg)


def _capture_why(row: dict[str, Any], flag: tuple[str, str], setup: str, own: Runs, cwd: Path,
                 drive: tuple[str, ...], cfg: dict[str, Any]) -> str:  # fmt: skip
    """Why the row's capture is incomplete, or "": the recording, trigger, start state, side
    effect and flag. `setup` is the non-default state this capture starts in: the row's
    `stateObserved` read must have run after `record start` and before the trigger."""
    command, observed = str(row.get("command") or ""), row.get("observed")
    ends = _match(own, command, observed)
    d = _drv(command, drive)
    if not d or d[0] not in _STATE_READS:
        return f"the end-state read `{command}` is not a driver eval, snapshot, get or is command"
    drv = [(i, x) for i, (c, _) in enumerate(own) if (x := _drv(c, drive))]
    if not drv:
        return "no driver command in the transcript"
    lo, hi, cap = -1, len(own), str(row.get("capture") or "")
    if not cap and cfg.get("record") is not False:
        return "the row has no `capture` (the recording file) the PR could publish"
    if cap and cfg.get("record") is not False:
        # the row's `capture` is the file the PR publishes: the checked interval is its own
        want = resolve(cwd, cap)
        marks = [i for i, x in drv if x[0] == "record" and x[1][:1] == ["start"]
                 and len(x[1]) > 1 and resolve(cwd, x[1][1]) == want]  # fmt: skip
        if not marks:
            return f"the capture `{cap}` is not a recording the submitting visit started"
        lo = marks[-1]
        hi = next((i for i, x in drv if x[0] == "record" and x[1][:1] == ["stop"] and i > lo), hi)
        if not (ends := [e for e in ends if lo < e < hi]):
            return f"the end-state read `{command}` did not run inside the recording `{cap}`"
    triggers = [i for i, x in drv if x[0] not in _READS and lo < i < hi]
    t = next((max(x for x in triggers if x < e) for e in reversed(ends)
              if any(x < e for x in triggers)), None)  # fmt: skip
    if t is None:
        return (
            "the end state was read before the trigger"
            if triggers
            else "no trigger (a driver command that is not a read) before the end-state read"
        )
    e = max(e for e in ends if e > t)
    start, stop = t, None
    if cfg.get("record") is not False:
        starts = (
            [lo]
            if lo >= 0
            else [i for i, x in drv if x[0] == "record" and x[1][:1] == ["start"] and i < t]
        )
        if not starts:
            return "no `record start <file>` before the trigger"
        start = starts[-1]
        stops = [i for i, x in drv if x[0] == "record" and x[1][:1] == ["stop"] and i > start]
        stop = stops[0] if stops else None
        if stop is None or stop < e:
            return "no `record stop` after the end-state read"
        video = _drv(own[start][0], drive)
        name = video[1][1] if video and len(video[1]) > 1 else ""
        if not name or not resolve(cwd, name).is_file():
            return f"the recording `{name or 'record start <file>'}` does not exist"
    elif not any(
        (x := _drv(c, drive))
        and x[0] == "screenshot"
        and (m := _IMAGE.search(c))
        and resolve(cwd, m.group(1).strip("'\"")).is_file()
        for c, _ in own[t + 1 :]
    ):
        return "no screenshot after the trigger"
    if setup and (
        why := _start_state(
            row, own, start if cfg.get("record") is not False else -1, t, setup, drive
        )
    ):
        return why
    if flag[0]:
        template = str(cfg.get("flag") or "")
        cmds = [c for v in (_ON, _OFF) for a in v for c in _flag_cmds(template, flag[0], a)]
        mine = _flag_cmds(template, flag[0], flag[1])
        ran = [i for i, (c, _) in enumerate(own[:t]) if " ".join(c.split()) in cmds]
        if not ran or " ".join(own[ran[-1]][0].split()) not in mine:
            return f"the flag command for {flag[0]} {flag[1]} did not run before the trigger"
    return _side_effect(row, own, t, stop, drive)


def _start_state(row: dict[str, Any], own: Runs, lo: int, t: int, state: str,
                 drive: tuple[str, ...]) -> str:  # fmt: skip
    """Why the row does not show the app in `state` before the trigger, or "". Any way of getting
    there is fine; what counts is a driver state read strictly between `lo` (the recording's
    start) and the trigger `t` that showed it."""
    so = row.get("stateObserved")
    if not isinstance(so, dict) or not so.get("command") or not so.get("observed"):
        return (
            f"no stateObserved {{command, observed}} for state {state} (a read before the trigger)"
        )
    shape = _drv(str(so["command"]), drive)
    if not shape or shape[0] not in _STATE_READS:
        return (
            f"the start-state read `{so['command']}` is not a driver eval, snapshot, get or is "
            "command: set the state any way (a route abort, a click, seeded data), then read it "
            "with one of those after `record start` and before the trigger, and give that read"
        )
    if not any(
        lo < i < t and (d := _drv(own[i][0], drive)) and d[0] in _STATE_READS
        for i in _match(own, so["command"], so["observed"])
    ):
        return (
            f"the start-state read `{so['command']}` was not run after `record start` and before "
            "the trigger, or its output lacks the observed text"
        )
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


def _ui_flow(req: str, rows: list[dict[str, Any]], notes: ChangeNotes, runs: Runs,
             visits: dict[str, Runs] | None, cwd: Path, drive: tuple[str, ...],
             cfg: dict[str, Any],
             writer: list[dict[str, Any]] | None = None) -> tuple[str, str]:  # fmt: skip
    """(gap, flagged). The gap: no passing row has an end-state read at all (owner call
    2026-12-14: one read per requirement is the gate). The flagged text: what the recordings and
    captures lack, for the states (change.md's and the applicable writer states, `default` when
    none are listed), the flags on and off, and the start-state read of a non-default state. A
    state other than `default` is read from its start state, except one the writer marked
    observed-only."""
    flags = notes.flags.get(req, [])
    names = [s.lower() for s in notes.states.get(req) or ([] if flags else ["default"])]
    seen_only, quote = set(), {}
    for w in writer or []:
        n = str(w["name"]).strip().lower()
        if _applies(req, w, notes):
            names += [n] * (n not in names)
            quote[n] = str(w.get("from") or "").strip()
            if w.get("kind") == "observed":
                seen_only.add(n)
    need = [(s, "", "") for s in names]
    need += [("default", f, v) for f in flags for v in ("on", "off")]
    soft: list[str] = []
    if flags and not cfg.get("flag"):
        soft.append("flags are listed but `proof: {flag: ...}` is not set in .factory/factory.yaml")
    read, gap = False, ""
    for key in need:
        got = [r for r in rows if _norm(r) == key]
        setup = "" if key[0] == "default" or key[1] or key[0] in seen_only else key[0]
        whys: list[str] = []
        for r in reversed(got):
            log = str(r.get("log") or "")
            own = own_runs(visits, log) if visits is not None and log else runs
            hard, advice = _row_fit(r, (key[1], key[2]), setup, own, cwd, drive, cfg)
            if not hard:
                read = True
                soft += [advice if key == ("default", "", "") else f"{key[0]}: {advice}"] * bool(
                    advice
                )
                break
            whys.append(hard)
        else:
            what = (
                f"no proof from state {key[0]}"
                + (f' ("{quote[key[0]]}")' if quote.get(key[0]) else "")
                if not key[1]
                else f"no proof with flag {key[1]} {key[2]}"
            )
            gap = gap or (whys[0] if whys else what)
            soft.append(whys[0] if whys else what)
    return ("" if read else gap or "no end-state read"), "; ".join(soft)


def check(
    notes: ChangeNotes, evidence: list[dict[str, Any]], runs: Runs | None, cwd: Path,
    drive: tuple[str, ...] = DRIVERS, visits: dict[str, Runs] | None = None,
    cfg: dict[str, Any] | None = None, writer: list[dict[str, Any]] | None = None,
    styles: Path | None = None,
) -> Check:  # fmt: skip
    """Per requirement of change.md: does the latest builder evidence PASS and fit its kind? The
    boards that have an app screenshot are paired for the final check, which compares them by
    vision: those requirements are never carried."""
    by = {str(e.get("req")): e for e in evidence}
    allrows: dict[str, list[dict[str, Any]]] = {}
    for e in evidence:
        allrows.setdefault(str(e.get("req")), []).append(e)
    cfg = proof_config(cwd) if cfg is None else cfg
    out = Check()
    for req in notes.requirements:
        ev, kind = by.get(req), notes.kind(req)
        out.kinds[req] = kind
        passing = [e for e in allrows.get(req, []) if e.get("result") == "PASS"]
        if kind == "ui-flow" and runs is not None and passing:
            why, flagged = _ui_flow(req, passing, notes, runs, visits, cwd, drive, cfg, writer)
            out.fits[req] = Fit(not why, why)
            if flagged and not why:
                out.flags[req] = flagged
        elif ev is None or ev.get("result") != "PASS":
            out.fits[req] = Fit(False, "no builder PASS evidence")
        elif kind != "other" and runs is None:
            out.fits[req] = Fit(False, "no builder transcript to judge the proof by")
        else:
            log = str(ev.get("log") or "")
            own = own_runs(visits, log) if visits is not None and log else runs or []
            why, flagged = _fit(kind, req, ev, notes, runs or [], cwd, drive, own, styles)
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
