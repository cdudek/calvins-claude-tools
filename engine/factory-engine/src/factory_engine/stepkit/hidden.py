"""hidden-tests: the light path's final check, run by code (owner 2026-12-13).

The hidden-test writer stored runnable acceptance tests in the private store. Here code starts the
app on the release candidate (`app.begin`, the same launch and doctor as every checker), runs every
test with a timeout and records one row per test. A test passes when it exits 0. A failing test
prints `FACTORY-OBSERVED: <what it saw>` and exits 1; anything else that goes wrong (a syntax
error, an uncaught exception, no observation) is a writer error: it is dropped from the gate, never
blocks and never goes to the builder; the PR lists it as "Flagged for sampling" with the sample
label. A real failure is told to the builder by the
requirement the test declares and that sanitized observation, never the test, and only the failed
tests run again after each fix. The loop is Lauren Tan's: the builder keeps fixing until the tests
pass and stops the line after STALL_LIMIT consecutive rounds with no newly passing test (`unfixed`,
the run parks naming the requirements). Each round's progress is in `history`. The failing output
stays in the private results file.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from factory_engine.node_pin import node_env
from factory_engine.stepkit import app, proof, shots, uicheck, uimeasure, uireplay
from factory_engine.stepkit.app import repo_config
from factory_engine.stepkit.kit import Kit, inputs, milestone_of, result
from factory_engine.stepkit.simple import status_eval

HELPERS = Path(__file__).parent / "hidden_helpers"  # `import factory_test` in a hidden test
TIMEOUT = 120  # seconds per test (plus shots.ALLOWANCE when it may take captures)
NO_CHECKOUT = "no isolated checkout of the candidate"
TIMED_OUT = f"no answer within {TIMEOUT} s"
OBSERVED = re.compile(r"^FACTORY-OBSERVED:[ \t]*(.+)$", re.M)
# A test whose LAST line is `FACTORY-SETUP: <what>` failed while making its data, finding its page
# or reading a setup response: the test is broken, the product is not at fault. It is a writer
# error (never a failure, never sent to the builder). At the base run it goes back to the writer
# only when it failed making data (a 4xx other than 404/405 on a call to something that exists
# there): a page or control that is "not found" is what a new feature looks like before the build.
# At release it goes back to the writer once (the `repair` outcome); one that still ends in SETUP
# is flagged for sampling, never a park. Except a test that got past its setup on the base commit
# or earlier in this run: its SETUP now is the product breaking (a create that worked and now
# answers 500), so it is a FAIL sent to the builder like any observation.
SETUP = re.compile(r"^FACTORY-SETUP:[ \t]*(.+)$")
STATUS_4XX = re.compile(r"\b4\d\d\b")
REQUIREMENT = re.compile(r"^# requirement:[ \t]*(.+)$", re.M)
COVERS = re.compile(r"^# covers:[ \t]*(.+)$", re.M)
SURFACE = re.compile(r"^# surface:[ \t]*(\w+)$", re.M)
QUOTED = re.compile(r"""(["'`]).*?\1""")
STALL_LIMIT = 2  # consecutive fix rounds without a newly passing test: stop the line
OUTPUT_KEPT = 2000  # characters of a failing test's output, kept private


def sanitize(text: str) -> str:
    """The observation a builder may read: one line, no quoted span (a quote may be the expected
    value, which is the hidden part), at most 160 characters. shortcut: a value written without
    quotes passes, the writer is told to name facts only; upgrade to a fixed vocabulary if a run
    leaks."""
    return " ".join(QUOTED.sub("<value>", text).split())[:160]


@contextmanager
def checkout(cwd: Path, ref: str = "HEAD") -> Iterator[Path | None]:
    """An isolated checkout of `ref` (the candidate, the HEAD of `cwd`, by default) for the
    CLI-surface tests and the writer's read of the base app: a temporary detached git worktree,
    removed after the run. None when git cannot make one."""
    with tempfile.TemporaryDirectory(prefix="factory-candidate-") as tmp:
        wt = Path(tmp) / "candidate"
        git = ["git", "-C", str(cwd)]
        made = subprocess.run([*git, "worktree", "add", "--detach", str(wt), ref],
                              capture_output=True)  # fmt: skip
        try:
            yield wt if made.returncode == 0 else None
        finally:
            subprocess.run([*git, "worktree", "remove", "--force", str(wt)], capture_output=True)


@contextmanager
def snapshot(cwd: Path, ref: str) -> Iterator[Path | None]:
    """The files of commit `ref` in a temporary folder with no git metadata (`git archive`): the
    writer reads the base app there and shares no ref or object with a builder's checkout. None
    when `ref` is empty or git cannot archive it."""
    with tempfile.TemporaryDirectory(prefix="factory-base-") as tmp:
        dest = Path(tmp) / "app"
        dest.mkdir()
        ok = False
        if ref:
            pack = subprocess.run(["git", "-C", str(cwd), "archive", ref], capture_output=True)
            ok = pack.returncode == 0 and (
                subprocess.run(["tar", "-x", "-C", str(dest)], input=pack.stdout,
                               capture_output=True).returncode == 0
            )  # fmt: skip
        yield dest if ok else None


def run_one(
    file: Path, env: dict[str, str], candidate: Path | None = None, fresh_home: bool = False
) -> dict[str, Any]:  # fmt: skip
    """One test: `PASS`, `FAIL` (with its public observation) or `ERROR` (a writer error). A CLI
    test runs in `candidate`, the isolated checkout; every test gets its own scratch folder
    (`FACTORY_SCRATCH`, also `TMPDIR`), which is its cwd unless it is a CLI test."""
    text = file.read_text()
    said = REQUIREMENT.search(text)
    covers = COVERS.search(text)
    ids = [c.strip() for c in covers.group(1).split(",")] if covers else []
    row: dict[str, Any] = {"id": file.stem, "covers": ids,
                           "requirement": said.group(1).strip() if said else ""}  # fmt: skip
    try:
        compile(text, file.name, "exec")
    except SyntaxError as e:
        return {**row, "result": "ERROR", "why": f"does not compile: {e.msg}"}
    cli = (m := SURFACE.search(text)) is not None and m.group(1) == "cli"
    if cli and candidate is None:
        return {**row, "result": "ERROR", "why": NO_CHECKOUT}
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="factory-hidden-") as scratch:
        proc = subprocess.Popen(
            [sys.executable, str(file)], cwd=candidate if cli else scratch,
            env={**node_env(os.environ, candidate or Path(scratch)), **env,
                 "FACTORY_SCRATCH": scratch, "TMPDIR": scratch,
                 **({"HOME": scratch} if cli and fresh_home else {}),  # fresh home: retries only
                 "PYTHONPATH": os.pathsep.join([str(HELPERS), os.environ.get("PYTHONPATH", "")])},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL,
        )  # fmt: skip
        killed = ""
        while True:
            try:
                out, err = proc.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                used = time.monotonic() - start
                # the test's own time: what its captures took is not the product's
                if used - uimeasure.captured_seconds(Path(scratch)) > TIMEOUT:
                    killed = "timeout"
                elif "FACTORY_SHOT" in env and used > TIMEOUT + shots.ALLOWANCE:
                    killed = "held"
                if killed:
                    proc.kill()
                    out, err = proc.communicate()
                    break
    if killed == "held":
        return {**row, "result": "ERROR", "why": "its captures held the test past their allowance"}
    if killed:
        return {**row, "result": "FAIL", "observed": TIMED_OUT,
                "output": (out or "")[-OUTPUT_KEPT:], "seconds": TIMEOUT}  # fmt: skip
    p = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    out = p.stdout + p.stderr
    row["seconds"] = round(time.monotonic() - start, 1)
    if p.returncode == 0:
        return {**row, "result": "PASS"}
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if lines and (setup := SETUP.match(lines[-1])):
        why = f"setup: {sanitize(setup.group(1))}"
        return {**row, "result": "ERROR", "setup": True, "why": why, "output": out[-OUTPUT_KEPT:]}
    if seen := OBSERVED.findall(out):
        return {
            **row,
            "result": "FAIL",
            "observed": sanitize(seen[-1]),
            "output": out[-OUTPUT_KEPT:],
        }
    last = next((ln.strip() for ln in reversed(out.splitlines()) if ln.strip()), "no output")
    return {**row, "result": "ERROR", "why": f"exit {p.returncode}, no observation: {last}",
            "output": out[-OUTPUT_KEPT:]}  # fmt: skip


def broken_at_base(
    files: list[Path],
    ins: dict[str, Any],
    cwd: Path,
    same: dict[str, str] | None = None,
    past: set[str] | None = None,
    shot_dir: Path | None = None,
    failed: set[str] | None = None,
    fresh: bool = True,
) -> dict[str, str]:
    """Tests that crash against the base commit's app (the feature is absent: a correct test exits
    1 with a `FACTORY-OBSERVED:` line, or 0 for behaviour that exists). A crash, no observation or
    a timeout is a broken test; its output is for the writer's repair turn. An app that cannot
    start checks nothing (the same tests are checked again at the first hidden-test run). `same`,
    when given, is filled with the tests that fail with one identical observation as two or more:
    advisory only (a wrong shared entry point looks like that, and so does a new endpoint), never
    a reason to drop a test. `past`, when given, is filled with the ids that got past their setup
    (they reached an assertion): a later SETUP failure of one is a regression, not a broken test.
    `shot_dir`, when given, is where the tests' `FACTORY_SHOT` calls write their `.ui.json`
    measurement of the base app (the ratchet `uicheck` reads); `failed`, when given, is filled
    with the ids that FAIL on the base with an observation (the feature is absent: the test can
    fail). The folder also gets `base.json` (`uicheck.write_manifest`): the commit measured and
    whether every test got a verdict. A `fresh` run starts the folder over; a partial one (the
    tests a rewrite changed) keeps the other tests' measurements and merges its verdicts."""
    if shot_dir is not None and fresh:
        for old in [*shot_dir.glob("*.ui.json"), *shot_dir.glob("*.style.json"),
                    shot_dir / uicheck.MANIFEST,
                    shot_dir / uimeasure.LEDGER, shot_dir / uireplay.MOBILE]:  # fmt: skip
            old.unlink(missing_ok=True)  # a measurement of an earlier base run is never this run's
    running = app.begin(ins, cwd)
    verdicts: dict[str, str] = {}
    try:
        if "appError" in running:
            _book_base(shot_dir, cwd, False, {}, fresh)
            return {}
        if not running:  # a repo with no app: only a CLI test has anything to run against
            files = [f for f in files if "# surface: cli" in f.read_text()]
        sha = _head(cwd)

        def restart() -> dict[str, str] | None:  # a fresh app for a retry
            got = app.begin(ins, cwd)
            return (
                environment(got, ins, cwd, shot_dir, ui_only=True, sha=sha)
                if "app" in got
                else None
            )

        rows = _drive(files, environment(running, ins, cwd, shot_dir, ui_only=True, sha=sha), cwd,
                      restart)  # fmt: skip
        if shot_dir is not None and "app" in running:  # the same paths, loaded fresh at 360 px
            uireplay.replay(cwd, shot_dir, uireplay.origin(running["app"]["url"]),
                            proof.drivers(cwd)[0], sha)  # fmt: skip
        verdicts = {r["id"]: "ok" if r["result"] in ("PASS", "FAIL")
                    and r.get("observed") != TIMED_OUT else "unavailable"
                    for r in rows}  # fmt: skip
        _book_base(shot_dir, cwd, bool(running), verdicts, fresh)
    finally:
        app.end(ins, cwd)
    if failed is not None:
        failed.update(r["id"] for r in rows if r["result"] == "FAIL" and r["observed"] != TIMED_OUT)
    if past is not None:  # a PASS or a real FAIL got through its setup; a timeout shows nothing
        got = ("PASS", "FAIL")
        past.update(r["id"] for r in rows if r["result"] in got and r.get("observed") != TIMED_OUT)
    if same is not None:
        seen = [r["observed"] for r in rows if r["result"] == "FAIL" and r["observed"] != TIMED_OUT]
        same.update({r["id"]: r["observed"] for r in rows
                     if r["result"] == "FAIL" and seen.count(r["observed"]) > 1
                     and r["observed"] != TIMED_OUT})  # fmt: skip
    return {r["id"]: (r.get("output") or r.get("why") or r["observed"])[-OUTPUT_KEPT:]
            for r in rows if r.get("observed") == TIMED_OUT
            or (r["result"] == "ERROR" and r["why"] != NO_CHECKOUT
                and (not r.get("setup") or data_setup(r["why"])))}  # fmt: skip


def _head(cwd: Path) -> str:
    done = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "HEAD"], capture_output=True, text=True
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def _book_base(
    shot_dir: Path | None, cwd: Path, started: bool, verdicts: dict[str, str], fresh: bool
) -> None:
    if shot_dir is None:
        return
    old = {} if fresh else uicheck.base_manifest(shot_dir).get("tests") or {}
    try:
        uicheck.write_manifest(shot_dir, _head(cwd), started, {**old, **verdicts})
    except OSError:
        pass


KEEPS = re.compile(
    r"\b(still|keeps?|unchanged|remains?|no longer|does not change|never)\b", re.I
)  # a hint only: an item worded as what must stay; never decides a rewrite


def base_failing(
    acceptance: list[dict[str, str]], tests: list[dict[str, Any]], failed: set[str]
) -> dict[str, int]:
    """Per acceptance id, how many of the tests covering it fail on the base app (`failed` holds
    ids named `test-N`, N the 1-based position in `tests`). An id no test covers is absent."""
    out: dict[str, int] = {}
    for a in acceptance:
        cover = [f"test-{n}" for n, t in enumerate(tests, 1) if a["id"] in (t.get("covers") or [])]
        if cover:
            out[a["id"]] = sum(1 for c in cover if c in failed)
    return out


def base_gaps(
    acceptance: list[dict[str, str]],
    tests: list[dict[str, Any]],
    failed: set[str],
    past: set[str],
    new: set[str],
) -> dict[str, Any]:
    """What the base run says about each acceptance item. `past` holds the tests that reached an
    assertion there (a pass or a failure with an observation), `failed` those that failed, `new`
    the items the writer says add behaviour. `rewrite`: items it says are new whose covering tests
    ALL pass on the unchanged app, so none can show the change. `sample`: item -> why, for an item
    no test covers, one a covering test could not check (an error, a timeout, never run) and one
    that passes everywhere and is not said to be new (and does not read as one to keep: a hint
    only, never a rewrite)."""
    rewrite: list[dict[str, str]] = []
    sample: dict[str, str] = {}
    for a in acceptance:
        cover = [f"test-{n}" for n, t in enumerate(tests, 1) if a["id"] in (t.get("covers") or [])]
        if not cover:
            sample[a["id"]] = "no test covers it"
        elif any(c in failed for c in cover):
            continue
        elif not all(c in past for c in cover):
            sample[a["id"]] = (
                "a test that covers it could not be checked on the unchanged app "
                "(it did not reach an assertion)"
            )
        elif a["id"] in new:
            rewrite.append(a)
        elif not KEEPS.search(a["text"]):
            sample[a["id"]] = (
                "every test for it passes on the unchanged app; it may be new behaviour with no "
                "check that shows the change"
            )
    return {"rewrite": rewrite, "sample": sample}


def data_setup(why: str) -> bool:
    """A SETUP line that names a refused request (a 4xx other than 404/405): the test failed making
    its data. 404 and 405 are what an endpoint the change adds looks like before the build."""
    return any(c not in ("404", "405") for c in STATUS_4XX.findall(why))


def _drive(
    todo: list[Path], env: dict[str, str], cwd: Path,
    restart: Callable[[], dict[str, str] | None] | None = None,
) -> list[dict[str, Any]]:  # fmt: skip
    """Run the tests; a failing one gets one rerun on FRESH state (a new checkout of the candidate,
    a new scratch folder and, for a CLI test, HOME, a restarted app: `restart` returns the new
    environment, None when the app did not come back). A pass on state the runner could not
    renew is not trusted
    (a first launch that leaves its data behind passes the second time): the row stays a FAIL,
    marked `flaky_suspect`."""
    cli = any((m := SURFACE.search(f.read_text())) and m.group(1) == "cli" for f in todo)
    with checkout(cwd) if cli else nullcontext(None) as candidate:
        rows = [run_one(f, env, candidate) for f in todo]
        for n, (f, r) in enumerate(zip(todo, rows, strict=True)):
            # one rerun, like a suite's: only a test that fails twice is a FAIL; a pass is kept
            # on the row as `flaky`, never silent. A timeout is a hang, not a flake: no rerun.
            if r["result"] == "FAIL" and r["observed"] != TIMED_OUT:
                renewed = (restart() if restart else None) if "FACTORY_APP_URL" in env else env
                with checkout(cwd) if cli else nullcontext(None) as fresh:
                    again = run_one(f, env if renewed is None else renewed, fresh, fresh_home=True)
                if again["result"] == "PASS":
                    rows[n] = (
                        {**again, "flaky": True}
                        if renewed is not None
                        else {**r, "flaky_suspect": True}
                    )
        return rows


def environment(
    running: dict[str, Any], ins: dict[str, Any], cwd: Path, shot_dir: Path | None = None,
    ui_only: bool = False, sha: str = "",
) -> dict[str, str]:  # fmt: skip
    """What a test is told: the app's base URL and port, the browser driver of the repo and (at
    release) the command that photographs the state it observes; on the base (`ui_only`) the
    command only measures it."""
    env = {"FACTORY_DRIVER": proof.drivers(cwd)[0]}
    if shot_dir is not None:
        env["FACTORY_SHOT"] = shots.command(cwd, shot_dir, env["FACTORY_DRIVER"], ui_only, sha)
    if "app" in running:
        got = running["app"]
        parts = urlsplit(got["url"])
        env |= {"FACTORY_APP_URL": f"{parts.scheme}://{parts.netloc}",
                "FACTORY_APP_PORT": str(got["port"]), "FACTORY_APP_HEALTH": got["url"]}  # fmt: skip
    return env


def named(failure: dict[str, Any], fix: dict[str, Any]) -> list[dict[str, Any]]:
    """The refutations whose finding line names this failure's requirement (the builder's finding
    is the line it was told: `feedback`, which quotes the requirement)."""
    req = " ".join(str(failure.get("requirement") or "").lower().split())
    return [
        r for r in fix.get("refuted") or []
        if req and req in " ".join(str(r.get("finding") or "").lower().split())
    ]  # fmt: skip


def proof_of(failure: dict[str, Any], fix: dict[str, Any]) -> list[dict[str, Any]]:
    """The live evidence for this failure's refutation: the rows of the requirement the refutation
    binds (`req`) that the builder actually drove (a PASS or FAIL row, never INCONCLUSIVE)."""
    reqs = {str(r["req"]) for r in named(failure, fix) if r.get("req")}
    return [
        e for e in fix.get("evidence") or []
        if str(e.get("req")) in reqs and str(e.get("result", "")).upper() in ("PASS", "FAIL")
    ]  # fmt: skip


def refutation(fix: dict[str, Any], failure: dict[str, Any]) -> str:
    """What the fix builder said against this failure, in its own words: each refuted finding that
    names it with its reason, and the commands it ran for it with what they printed. Never the
    test."""
    lines = [f"- {r['finding']}: {r['reason']}" for r in named(failure, fix)]
    lines += [f"- ran `{e['command']}`, saw: {e['observed']}" for e in proof_of(failure, fix)]
    return "\n".join(lines)[:1500]


def one_line(error: dict[str, Any]) -> str:
    """A PR line for a hidden test that could not run: the id and one line of why."""
    return f"hidden test {error['id']} could not run: {' '.join(str(error['why']).split())[:160]}"


def feedback(failed: list[dict[str, Any]]) -> str:
    """What the builder is told: per failed test the requirement in the test's own words and the
    public observation. Never the test, its id or its output."""
    return "\n".join(
        f"- hidden acceptance check failed: {f['requirement'] or 'a requirement of the issue'}. "
        f"Observed: {f['observed']}"
        for f in failed
    )


def run(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    ins = inputs(doc)
    files = kit.change.hidden_tests()
    if not files:
        return result(
            output={"status": "none", "ran": 0, "tests": [], "failed": [], "errors": [],
                    "flagged": _uncaptured(kit, ins)},
            log="no runnable hidden test in the store",
        )  # fmt: skip
    prev: dict[str, Any] = ins["previous"] if isinstance(ins.get("previous"), dict) else {}
    failed_before = {str(f.get("id")) for f in prev.get("failed") or []}
    # after a fix: only the failed tests run again; an errored test is dropped from the gate for
    # this run (flagged in the PR, never sent to the builder)
    again = failed_before
    if again - {f.stem for f in files}:  # the app itself failed to start: everything runs again
        again = set()
    todo = [f for f in files if f.stem in again] if again else files
    just = prev.get("status")
    if just == "repair":  # the writer repaired the tests that ended in SETUP: only they run again
        pending = {str(t["id"]) for t in prev.get("pending") or []}
        todo = [f for f in files if f.stem in pending]
    elif just == "dispute":  # the writer's answer to the builder's refutation: only rewrites run
        rewrite: dict[str, Any] = ins["rewrite"] if isinstance(ins.get("rewrite"), dict) else {}
        todo = [f for f in files if f.stem in {str(i) for i in rewrite.get("rewritten") or []}]
    code = kit.change.code_sha("HEAD", kit.cwd)
    # a fix round that left the code as it was cannot change a result: the same failing tests on
    # the same code are not run again (no app start), the round counts as no progress
    same = (
        bool(code) and prev.get("sha") == code and bool(failed_before) and "app" not in again
        and just not in ("repair", "dispute")
    )  # fmt: skip
    fix: dict[str, Any] = ins["fix"] if isinstance(ins.get("fix"), dict) else {}
    disputed = {str(i) for i in prev.get("disputed") or []}
    todo = [] if same else todo
    ms = str(milestone_of(doc).get("id") or "")
    start = time.monotonic()
    running = {} if same or not todo else app.begin(ins, kit.cwd)
    try:
        rows: list[dict[str, Any]]
        if "appError" in running:  # the candidate does not start: a product failure, public text
            rows = [
                {
                    "id": "app",
                    "result": "FAIL",
                    "observed": sanitize(running["appError"]),
                    "covers": [],
                    "requirement": "the app starts on the candidate and answers its health URL",
                }
            ]
        else:
            slug = str((ins.get("change") or {}).get("slug") or "")
            shot_dir = _shot_dir(kit, slug, code, prev, todo, files) if "app" in running else None
            env = environment(running, ins, kit.cwd, shot_dir, sha=code or "")

            def restart() -> dict[str, str] | None:  # a fresh app for a retry
                got = app.begin(ins, kit.cwd)
                return (
                    environment(got, ins, kit.cwd, shot_dir, sha=code or "")
                    if "app" in got
                    else None
                )

            rows = _drive(todo, env, kit.cwd, restart)
            # the last failure cleared: a pass carried from another sha is run here before it can
            # count for this one (fix rounds stay fast: only the failed tests run until then). A
            # writer error does not hold it back: that outcome can still advance to review
            if todo and code and not any(r["result"] == "FAIL" for r in rows):
                done = {r["id"] for r in rows}
                old = {
                    str(t["id"]) for t in prev.get("tests") or []
                    if t.get("result") == "PASS" and t.get("sha", prev.get("sha")) != code
                } - done  # fmt: skip
                rows += _drive([f for f in files if f.stem in old], env, kit.cwd, restart)
            past = kit.change.setup_passed() | {
                str(t["id"]) for t in prev.get("tests") or [] if t.get("result") in ("PASS", "FAIL")
            }
            rows = [
                {**{k: v for k, v in r.items() if k not in ("setup", "why")},
                 "result": "FAIL", "observed": r["why"]}
                if r.get("setup") and r["id"] in past else r
                for r in rows
            ]  # fmt: skip
    finally:
        app.end(ins, kit.cwd)
    for r in rows:  # private: the failing output stays here, beside the store
        if r["id"] != "app":
            rec = {"M": ms, "check": r["id"], "codeSha": code, "result": r["result"]}
            kit.change.add_hidden({**rec, "output": r.get("output", "")})
    keys = ("id", "requirement", "covers", "result", "sha")  # an ERROR row stays until it ...
    # a test that did not run keeps its last result (an app that cannot start ran none of them)
    ran = {r["id"] for r in rows}
    stems = {f.stem for f in files}
    kept = {str(t.get("id")) for t in prev.get("tests") or []} & stems - ran
    carried = [t for t in prev.get("tests") or [] if str(t.get("id")) in kept]
    # `sha`: the code a result was run on; a carried row keeps the sha it really ran on
    carried = [{**t, "sha": t.get("sha", prev.get("sha"))} for t in carried]
    tests = [*carried, *({k: r[k] for k in keys if k != "sha"} | {"sha": code} for r in rows)]
    failed = [f for f in prev.get("failed") or [] if str(f.get("id")) in kept]
    failed += [{k: r[k] for k in ("id", "requirement", "observed")} for r in rows
               if r["result"] == "FAIL"]  # fmt: skip
    # Dispute (once per test per run): a test that still fails after a fix round whose builder
    # refuted it with live evidence, whether or not that round committed, is no stall. The test,
    # its (new) output and the refutation go to the writer, who rewrites the test (it runs again)
    # or confirms it (the round then counts as no progress). Only a test whose public finding a
    # refutation names, and only with evidence (a command and what it printed): a bare claim, or
    # a claim about another test, disputes nothing.
    due = (
        [f for f in failed if str(f["id"]) in (failed_before & stems) - disputed
         and named(f, fix) and proof_of(f, fix)]
        if fix.get("evidence") else []
    )  # fmt: skip
    dispute = just == "failed" and bool(due)
    errors = [e for e in prev.get("errors") or [] if str(e.get("id")) in kept]
    errors += [{"id": r["id"], "why": r["why"], **({"setup": True} if r.get("setup") else {})}
               for r in rows if r["result"] == "ERROR"]  # fmt: skip
    seconds = round(float(prev.get("seconds") or 0) + time.monotonic() - start, 1)
    flaky = [r["id"] for r in rows if r.get("flaky")]
    # every flake of this change, by test id and the sha it was seen on: a later round's clean
    # pass does not make the owner forget it
    flakes = list(prev.get("flakes") or [])
    flakes += [{"id": i, "sha": code} for i in flaky if {"id": i, "sha": code} not in flakes]
    flagged = [one_line(e) for e in errors]
    flagged += [
        f"hidden test {f['id']} failed once and passed on the rerun at {f['sha']} (flaky)"
        for f in flakes
    ]
    flagged += [f"hidden test {r['id']} failed once and passed on a rerun with "
                "no fresh state (flaky-suspect): kept as a failure" for r in rows
                if r.get("flaky_suspect")]  # fmt: skip
    note = "; ".join(flagged)
    history = list(prev.get("history") or [])
    stalled = int(prev.get("stalled") or 0)
    if prev.get("failed") and just != "repair":  # a fix round ran: progress is...
        gained = len(failed_before & {r["id"] for r in rows if r["result"] == "PASS"})
        if gained or not dispute:  # a dispute round with no fixed test is no stall yet
            stalled = 0 if gained else stalled + 1
            row = {"round": len(history) + 1, "failing": len(failed), "progress": gained}
            history.append(row)
    repaired = {str(i) for i in prev.get("repaired") or []} | (
        {str(t["id"]) for t in prev.get("pending") or []} if just == "repair" else set()
    )
    broken = [e["id"] for e in errors if e.get("setup") and e["id"] not in repaired]
    pending_out = (  # for the writer: tests broken by setup, or failures the builder refuted
        [{"id": f["id"], "observed": f["observed"], "refutation": refutation(fix, f)} for f in due]
        if dispute and not broken
        else [{"id": i} for i in broken]
    )
    status = (
        "repair"
        if broken
        else "dispute"
        if dispute
        else ("unfixed" if stalled >= STALL_LIMIT else "failed")
        if failed
        else "writer-error"
        if errors
        else "passed"
        if tests
        else "none"
    )  # unfixed: the line stops, the run parks
    flagged += _captured(kit, ins, files, code) if status == "passed" else []
    out = {
        "status": status, "tests": tests, "failed": failed, "errors": errors,
        "ran": len(tests), "seconds": seconds, "note": note, "feedback": feedback(failed),
        "history": history, "stalled": stalled, "sha": code, "flagged": flagged,
        "pending": pending_out, "flaky": flaky, "flakes": flakes,
        "disputed": sorted(disputed | ({str(f["id"]) for f in due} if dispute else set())),
        "repaired": sorted(repaired),
    }  # fmt: skip
    stop = (  # one line: a park reason shows its first line, and it names the requirements
        f"stop the line: no progress in {stalled} consecutive fix rounds; still failing: "
        + "; ".join(f["requirement"] or f["id"] for f in failed)
        if status == "unfixed" else ""
    )  # fmt: skip
    log = stop or feedback(failed) or note or f"{len(tests)} hidden test(s) PASS in {seconds} s"
    return result(output=out, log=log)


def _uncaptured(kit: Kit, ins: dict[str, Any]) -> list[str]:
    """With no hidden test nothing is photographed: a change with designed states, or a repo that
    opted into the UI baseline, says so in the PR instead of passing silently."""
    slug = str((ins.get("change") or {}).get("slug") or "")
    approved = (ins.get("change") or {}).get("approved")
    owed = shots.wanted(kit.cwd, slug, [], approved) if slug else []
    ui = repo_config(kit.cwd).get("ui")
    if not (owed or (isinstance(ui, dict) and ui.get("baseline"))):
        return []
    return [f"UI captures: no runnable hidden test, so {', '.join(owed) or 'the screens'} "
            "were not photographed"]  # fmt: skip


def _shot_dir(
    kit: Kit, slug: str, code: str | None, prev: dict[str, Any], todo: list[Path], files: list[Path]
) -> Path | None:
    """This candidate's screenshot folder; None when it cannot be made (the tests still run, the
    PR flags the missing captures). A partial re-run carries the earlier candidate's pictures of
    the tests it does not run again, as it carries their results; their UI measurements stay with
    the commit that made them (`ui-check` flags the states the new commit did not measure)."""
    try:
        folder = shots.folder(kit.cwd, slug, code) if slug else None
        old = (
            shots.folder(kit.cwd, slug, str(prev.get("sha") or ""))
            if folder and prev.get("sha")
            else None
        )
        if folder and old and old != folder and len(todo) < len(files):
            for f in old.glob("*"):  # pictures only: a measurement is never carried across commits
                if not f.name.endswith(".ui.json") and not (folder / f.name).exists():
                    shutil.copy(f, folder / f.name)
    except OSError:
        return None
    return folder


def _captured(kit: Kit, ins: dict[str, Any], files: list[Path], code: str | None) -> list[str]:
    """After the tests pass: the contact sheet of the states they photographed, and the PR flags
    for the designed states with no screenshot (never a block)."""
    slug = str((ins.get("change") or {}).get("slug") or "")
    browser = [f.stem for f in files if (m := SURFACE.search(f.read_text())) and m[1] == "browser"]
    approved = (ins.get("change") or {}).get("approved")
    if not (slug and (owed := shots.wanted(kit.cwd, slug, browser, approved))):
        return []
    try:
        folder = shots.folder(kit.cwd, slug, code)
    except OSError:
        return [f"UI states {', '.join(owed)}: the capture folder is unusable"]
    shots.sheet(kit.shell, folder)
    evidence = folder.parent.parent  # the style snapshots the UI baseline reads
    for f in folder.glob("*.style.json"):
        shutil.copy(f, evidence / f.name)
    return shots.flags(folder, owed)


def evaluate(doc: dict[str, Any], kit: Kit) -> dict[str, Any]:
    if doc.get("output") is None:  # the run ended before its verdict: no test was judged
        return {"outcome": "invalid", "log": "the hidden tests gave no result: run them again"}
    return status_eval(
        doc,
        ("passed", "failed", "unfixed", "writer-error", "none", "repair", "dispute"),
        "writer-error",
    )
