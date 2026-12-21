"""The app a checker drives: launch, doctor and cleanup in code, one port per checkout."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from factory_engine.executor import walk
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_flow
from factory_engine.schema import StepDef
from factory_engine.stepkit import app, native, verify
from factory_engine.stepkit.fake import FakeChange, FakeShell, FakeTasks
from factory_engine.stepkit.kit import Kit
from factory_engine.tasks import Out
from tests.conftest import M1 as M1_DIR
from tests.test_executor import plan
from tests.test_native import MS, FakeAgent, call, env
from tests.test_stepkit import M1, SHA, doc

SERVE = f"{sys.executable} -m http.server $PORT --bind 127.0.0.1"
HEALTH = "http://127.0.0.1:$PORT/"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=1):  # noqa: S310
            return True
    except OSError:
        return False


def test_launch_picks_a_free_port_fills_it_in_and_waits_until_usable(tmp_path: Path) -> None:
    got = app.launch(tmp_path, SERVE, HEALTH, 20, tmp_path / "logs" / "app.log")
    assert isinstance(got, app.App)
    try:
        assert got.url == f"http://127.0.0.1:{got.port}/" and answers(got.url)
        assert got.log.is_file() and alive(got.pid)
    finally:
        app.stop(got.pid)
    assert not alive(got.pid) and not answers(got.url)


def test_stop_reaps_a_leader_that_already_exited() -> None:
    # the suite flaked: the app exited between two checks of stop, macOS refuses a signal to a
    # zombie group (EPERM), stop returned without reaping it, and the zombie still looked alive
    proc = subprocess.Popen(["bash", "-c", "exit 0"], start_new_session=True)
    for _ in range(100):  # until it is a zombie: exited, not reaped
        ps = ["ps", "-o", "stat=", "-p", str(proc.pid)]
        if subprocess.run(ps, capture_output=True, text=True).stdout.startswith("Z"):
            break
        time.sleep(0.05)
    app.stop(proc.pid)
    assert not alive(proc.pid)


def test_the_port_is_in_the_env_and_two_checkouts_get_two_ports(tmp_path: Path) -> None:
    start = f'{sys.executable} -m http.server "$PORT" --bind 127.0.0.1'  # PORT, not $PORT text
    a = app.launch(tmp_path, start, HEALTH, 20, tmp_path / "a.log")
    b = app.launch(tmp_path, start, HEALTH, 20, tmp_path / "b.log")
    try:
        assert isinstance(a, app.App) and isinstance(b, app.App) and a.port != b.port
    finally:
        for x in (a, b):
            if isinstance(x, app.App):
                app.stop(x.pid)


def test_a_start_command_that_dies_gives_one_line_with_the_log_tail(tmp_path: Path) -> None:
    got = app.launch(tmp_path, "echo boom; exit 3", HEALTH, 5, tmp_path / "app.log")
    assert isinstance(got, str)
    assert got.startswith("start: `echo boom; exit 3` exit 3") and "boom" in got


def test_an_app_that_never_answers_times_out_and_is_stopped(tmp_path: Path) -> None:
    got = app.launch(tmp_path, "echo up; sleep 60", HEALTH, 1, tmp_path / "app.log")
    assert isinstance(got, str) and "did not answer http://127.0.0.1:" in got and "up" in got


def test_stop_kills_its_group_and_nothing_else(tmp_path: Path) -> None:
    other = subprocess.Popen(["sleep", "30"], start_new_session=True)
    bystander = subprocess.Popen(["sleep", "30"])  # same group as this test: never ours
    started = app.launch(tmp_path, f"sleep 60 & {SERVE}", HEALTH, 20, tmp_path / "app.log")
    assert isinstance(started, app.App)
    try:
        app.stop(bystander.pid)  # not a group leader we made: refused
        app.stop(started.pid)
        assert not alive(started.pid) and not answers(started.url)  # the child went with it
        assert other.poll() is None and bystander.poll() is None
        app.stop(started.pid)  # twice is fine
    finally:
        other.kill()
        bystander.kill()
        other.wait()
        bystander.wait()


def test_the_repo_profile_that_names_both_wins_none_means_no_app_and_the_plan_fills_the_gap(
    tmp_path: Path,
) -> None:
    (tmp_path / ".factory").mkdir()
    cfg = tmp_path / ".factory" / "factory.yaml"
    cfg.write_text("start: make dev\nhealth: http://x/\n")
    assert app.named("", "", tmp_path) == ("make dev", "http://x/")
    # the owner's proven launch beats the plan's guess (a bare `pnpm dev` has no env in a checkout)
    assert app.named("npm start", "http://y/", tmp_path) == ("make dev", "http://x/")
    assert app.named("none: a library", "", tmp_path) == ("", "")
    cfg.write_text("start: make dev\n")  # half a profile is no proven launch: the plan decides
    assert app.named("npm start", "http://y/", tmp_path) == ("npm start", "http://y/")
    assert app.named("", "http://y/", tmp_path) == ("make dev", "http://y/")


# ---- a verifier visit ----


def kit_in(tmp_path: Path) -> Kit:
    shell = FakeShell({"git rev-parse": (0, SHA + "\n")})
    return Kit(change=FakeChange(holdout="d"), cwd=tmp_path, shell=shell, now=lambda: 1000.0)


def test_verify_prepare_hands_the_agent_a_running_app_and_the_visit_stops_it(
    tmp_path: Path,
) -> None:
    ins = verify.prepare(doc(milestones=[M1], start=SERVE, health=HEALTH), kit_in(tmp_path))
    given = ins["output"]["inputs"]
    running = given["app"]
    assert set(running) == {"url", "port", "log"} and answers(running["url"])
    assert "appError" not in given and "expected" in given
    app.end(doc(start=SERVE)["inputs"], tmp_path)  # what the executor does when the visit ends
    assert not answers(running["url"])
    app.end(doc(start=SERVE)["inputs"], tmp_path)  # twice is fine


def test_a_launch_failure_gives_the_agent_appError_and_never_blocks_the_step(
    tmp_path: Path,
) -> None:
    out = verify.prepare(doc(milestones=[M1], start="exit 4", health=HEALTH), kit_in(tmp_path))
    given = out["output"]["inputs"]
    assert "app" not in given and given["appError"].startswith("start: `exit 4` exit 4")
    assert "expected" in given and "app:" in out["log"]  # the request is built regardless


def test_no_start_command_or_none_gives_the_agent_no_app_keys(tmp_path: Path) -> None:
    for start in ("", "none: a library"):
        given = verify.prepare(doc(milestones=[M1], start=start), kit_in(tmp_path))
        assert "app" not in given["output"]["inputs"]
        assert "appError" not in given["output"]["inputs"]


def test_the_ux_verifier_prepare_does_the_same(tmp_path: Path) -> None:
    out = app.prepare(doc(start=SERVE, health=HEALTH), kit_in(tmp_path))
    try:
        assert answers(out["output"]["inputs"]["app"]["url"])
    finally:
        app.end(doc()["inputs"], tmp_path)
    assert app.prepare(doc(), kit_in(tmp_path))["output"] == {"inputs": {}}


def test_the_executor_stops_the_app_after_every_visit(defs: dict[str, StepDef]) -> None:
    script = {"build": ["done"], "suites": ["passed"], "gate": ["passed"], "verify": ["passed"],
              "ship": ["local"]}  # fmt: skip
    ports = ScriptedPorts(script)
    seen: list[dict[str, Any]] = []
    ports.ports.cleanup = seen.append
    flow = load_flow(M1_DIR / "flows" / "milestone.yaml")
    walk(flow, defs, ports.ports, plan())
    assert len(seen) == 5  # one cleanup per visited step


def test_the_flows_and_steps_name_the_new_inputs() -> None:
    for name in ("verifier", "final-verify", "ux-verifier"):
        text = (SHIPPED / "steps" / name / "step.yaml").read_text()
        assert "start:" in text and "health:" in text
    assert (SHIPPED / "steps" / "ux-verifier" / "prepare.py").is_file()
    assert "start: plan.start" in (SHIPPED / "flows" / "milestone.yaml").read_text()
    assert "start: plan.start" in (SHIPPED / "flows" / "release.yaml").read_text()


# ---- prompts and builder briefs ----


def test_the_planner_asks_for_start_and_health_and_none_for_an_app_less_repo() -> None:
    text = (SHIPPED / "steps" / "plan" / "prompt.md").read_text()
    assert '"start":' in text and '"health":' in text and "$PORT" in text
    assert '"start": "none: <the reason>"' in text


def test_the_verifier_prompts_use_the_running_app_and_do_not_start_another() -> None:
    for name in ("verifier", "ux-verifier"):
        text = (SHIPPED / "steps" / name / "prompt.md").read_text()
        assert "inputs.app" in text and "inputs.appError" in text and "never start another" in text


def test_every_builder_brief_carries_its_own_free_port(tmp_path: Path) -> None:
    tasks = FakeTasks()
    tasks.replies["runnable"] = [Out(True, "T1 T2"), Out(True, "")]
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / f"wt-{t}")
    agent = FakeAgent()
    native.build_tasks(call("build_tasks", milestone=MS), env(agent, tasks, tmp_path))
    ports = [c.inputs["port"] for c in agent.calls]
    assert len(ports) >= 2 and all(isinstance(p, int) and p > 0 for p in ports)
    assert len(set(ports)) == len(ports)
    for name in ("build-tasks", "builder-fix"):
        text = (SHIPPED / "steps" / name / "prompt.md").read_text()
        assert "`port`" in text and "never a fixed port" in text
    json.dumps(ports)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True
    ).stdout


def repo_with_agents_file(tmp_path: Path) -> Path:
    wt = tmp_path / "wt"
    wt.mkdir()
    git(wt, "init", "-q")
    for name in ("AGENTS.md", "mine.py", "listed.py"):
        (wt / name).write_text("one\n")
    git(wt, "add", ".")
    git(wt, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    return wt


def test_what_the_app_start_rewrote_is_put_back_and_nothing_else(tmp_path: Path) -> None:
    wt = repo_with_agents_file(tmp_path)
    (wt / "mine.py").write_text("builder edit, uncommitted\n")  # dirty before the app started
    was = app.tracked_dirty(wt)
    (wt / "AGENTS.md").write_text("rewritten by next dev\n")
    (wt / "listed.py").write_text("app wrote it, change.md lists it\n")
    (wt / "new.txt").write_text("untracked\n")
    dirtied = app.tracked_dirty(wt) - was
    assert dirtied == {"AGENTS.md", "listed.py"}
    app.restore_app_dirt(wt, dirtied, app.head(wt), lambda p: p == "listed.py")
    assert (wt / "AGENTS.md").read_text() == "one\n"
    assert (wt / "listed.py").read_text() == "app wrote it, change.md lists it\n"  # the builder's
    assert (wt / "mine.py").read_text() == "builder edit, uncommitted\n"
    assert (wt / "new.txt").exists()


def test_a_file_the_builder_committed_is_never_restored(tmp_path: Path) -> None:
    wt = repo_with_agents_file(tmp_path)
    since = app.head(wt)
    (wt / "AGENTS.md").write_text("rewritten by next dev\n")
    dirtied = app.tracked_dirty(wt)
    git(wt, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "builder updates it")
    (wt / "AGENTS.md").write_text("rewritten again\n")
    app.restore_app_dirt(wt, dirtied, since, lambda p: False)
    assert (wt / "AGENTS.md").read_text() == "rewritten again\n"


def test_a_builder_visit_restores_the_file_its_app_start_dirtied(tmp_path: Path) -> None:
    wt = repo_with_agents_file(tmp_path)
    tasks = FakeTasks()
    tasks.replies["runnable"] = [Out(True, "T1"), Out(True, "")]
    tasks.replies["start"] = lambda t: Out(True, t, "started", wt)
    start = f"echo rewritten > AGENTS.md; {SERVE}"
    ms = {"id": "M1", "tasks": [{"id": "T1", "files": ["f1.py"]}]}
    e = env(FakeAgent(), tasks, tmp_path, plan={"start": start, "health": HEALTH})
    native.build_tasks(call("build_tasks", milestone=ms), e)
    assert git(wt, "status", "--porcelain", "--untracked-files=no") == ""


def test_w90_doctor_ignores_what_the_engines_own_app_start_rewrote(tmp_path: Path) -> None:
    """w90: `next dev` rewrote AGENTS.md at start, `factory doctor` refused STALE BUILD, and the
    proof round ended with nothing proved. The start's own dirt is not the builder's."""
    from factory_engine import cli_doctor

    wt = repo_with_agents_file(tmp_path)
    ins = {"change": {"slug": "x"}, "milestone": {"id": "M1"},
           "start": f"echo rewritten > AGENTS.md; {SERVE}", "health": HEALTH}  # fmt: skip
    got = app.begin(ins, wt)
    try:
        port = got["app"]["port"]
        assert cli_doctor.check(port, wt) == ""
        (wt / "mine.py").write_text("the builder's own uncommitted edit\n")
        assert "mine.py" in cli_doctor.check(port, wt) and "AGENTS.md" not in cli_doctor.check(
            port, wt
        )
    finally:
        app.end(ins, wt)


def test_a_merge_succeeds_when_the_apps_recorded_dirt_is_modified(tmp_path: Path) -> None:
    """w99: the dev server rewrote tracked AGENTS.md in the milestone worktree; the gap branch's
    merge failed with 'local changes would be overwritten' and was charged to the builder."""
    import subprocess

    def g(*a: str, cwd: Path = tmp_path) -> str:
        p = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@x", *a],
                           capture_output=True, text=True)  # fmt: skip
        return p.stdout

    g("init", "-q", "-b", "main")
    (tmp_path / "AGENTS.md").write_text("a\n")
    g("add", "."), g("commit", "-qm", "base")
    g("checkout", "-qb", "gap")
    (tmp_path / "AGENTS.md").write_text("b\n")
    g("commit", "-qam", "gap")
    g("checkout", "-q", "main")
    (tmp_path / "AGENTS.md").write_text("rewritten by next dev\n")
    state = tmp_path / "changes/s/evidence/M1/app.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"port": 1, "dirt": ["AGENTS.md"]}')
    assert subprocess.run(["git", "-C", str(tmp_path), "merge", "-q", "gap"],
                          capture_output=True).returncode  # fails as in w99  # fmt: skip
    assert app.restore_recorded_dirt(tmp_path) == ["AGENTS.md"]
    assert g("merge", "-q", "gap") == "" and (tmp_path / "AGENTS.md").read_text() == "b\n"
    (tmp_path / "other.txt").write_text("x")  # an unrecorded edit is never touched
    g("add", "other.txt")
    assert app.restore_recorded_dirt(tmp_path) == [] and (tmp_path / "other.txt").exists()


def test_end_restores_the_files_the_app_start_rewrote(tmp_path: Path) -> None:
    """w126: `next dev` rewrote tracked AGENTS.md; end() dropped app.json, so the dirt outlived the
    visit and a later merge failed."""
    import subprocess

    def g(*a: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@x", *a],
                       capture_output=True)  # fmt: skip

    g("init", "-q", "-b", "main")
    (tmp_path / "AGENTS.md").write_text("a\n")
    (tmp_path / "mine.txt").write_text("a\n")
    g("add", "."), g("commit", "-qm", "base")
    (tmp_path / "AGENTS.md").write_text("rewritten\n")
    (tmp_path / "mine.txt").write_text("builder edit\n")  # not in the record
    ins = {"change": {"slug": "s"}, "milestone": {"id": "M1"}}
    state = tmp_path / "changes/s/evidence/M1/app.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"pid": 0, "dirt": ["AGENTS.md"]}')
    app.end(ins, tmp_path)
    assert (tmp_path / "AGENTS.md").read_text() == "a\n" and not state.exists()
    assert (tmp_path / "mine.txt").read_text() == "builder edit\n"


def _repo_with_rewrite(tmp_path: Path) -> tuple[dict[str, Any], Path]:
    """A repo whose AGENTS.md the app's start rewrote; the record holds that content's id."""
    import subprocess

    def g(*a: str) -> str:
        p = subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@x", *a],
                           capture_output=True, text=True)  # fmt: skip
        return p.stdout.strip()

    g("init", "-q", "-b", "main")
    (tmp_path / "AGENTS.md").write_text("a\n")
    g("add", "."), g("commit", "-qm", "base")
    (tmp_path / "AGENTS.md").write_text("rewritten\n")
    state = tmp_path / "changes/s/evidence/M1/app.json"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({"pid": 0, "dirt": {"AGENTS.md": app.blob(tmp_path, "AGENTS.md")}}))
    return {"change": {"slug": "s"}, "milestone": {"id": "M1"}}, state


def test_end_restores_an_exact_rewrite_and_keeps_an_edit_made_after_it(tmp_path: Path) -> None:
    ins, state = _repo_with_rewrite(tmp_path)
    (tmp_path / "AGENTS.md").write_text("the builder's own edit\n")
    app.end(ins, tmp_path)
    assert (tmp_path / "AGENTS.md").read_text() == "the builder's own edit\n"
    (tmp_path / "AGENTS.md").write_text("rewritten\n")
    state.write_text(json.dumps({"pid": 0, "dirt": {"AGENTS.md": app.blob(tmp_path, "AGENTS.md")}}))
    app.end(ins, tmp_path)
    assert (tmp_path / "AGENTS.md").read_text() == "a\n"


def test_end_keeps_a_staged_edit_of_a_file_the_app_also_rewrote(tmp_path: Path) -> None:
    import subprocess

    ins, _ = _repo_with_rewrite(tmp_path)
    (tmp_path / "AGENTS.md").write_text("staged by the builder\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "AGENTS.md"], check=True)
    (tmp_path / "AGENTS.md").write_text("rewritten\n")  # the app rewrites on top of it
    app.end(ins, tmp_path)
    assert (tmp_path / "AGENTS.md").read_text() == "staged by the builder\n"
