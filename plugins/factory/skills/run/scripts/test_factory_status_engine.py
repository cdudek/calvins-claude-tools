"""2.0 runs: the reader takes the engine's run record (refs/factory/<run>/run) instead of the 1.x ledger."""
import json
import subprocess
import time

from test_factory_board import fb
from test_factory_status import SLUG, fs, git, make_repo


def put_record(repo, rec):
    """What the engine's GitRefStore writes: one commit whose tree holds run.json, at the run's ref."""
    run = lambda *a, inp=None: subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *a], input=inp, capture_output=True, text=True, check=True).stdout.strip()  # noqa: E731
    blob = run("hash-object", "-w", "--stdin", inp=json.dumps(rec))
    tree = run("mktree", inp=f"100644 blob {blob}\trun.json\n")
    run("update-ref", f"refs/factory/{rec['run_id']}/run", run("commit-tree", tree, "-m", "run"))


def ask(**kw):
    return {"id": "stop-1", "kind": "stop", "step": "suites", "text": "Run suites again?", "digest": "abc123def456", "status": "open",
            "options": [], "at": time.time() - 14 * 60, **kw}


def record(run_id, **kw):
    return {"run_id": run_id, "flow": "milestone", "status": "running", "reason": "", "current": "verify", "visits": {"verify": 2}, "started": time.time() - 3600,
            "issue": {}, "questions": [], **kw}


def repo_with_runs(tmp_path):
    repo = make_repo(tmp_path)
    put_record(repo, record("rel", status="blocked", current="suites", visits={"suites": 2}, questions=[ask()], issue={"id": "7"}))
    put_record(repo, record("rel/m1"))
    put_record(repo, record("old", status="done", current=None))
    return repo


def cards(repo):
    return {c["slug"]: c for c in fs.project(repo, with_prs=False)["changes"] if c.get("engine")}


def test_a_2_0_run_is_a_card_read_from_the_record(tmp_path):
    cs = cards(repo_with_runs(tmp_path))
    assert set(cs) == {"rel", "rel-m1", "old"}
    rel = cs["rel"]
    assert (rel["column"], rel["stage"], rel["engine"]["step"], rel["engine"]["visit"]) == ("needs-you", "building", "suites", 2)
    need = rel["needsAll"][0]
    assert need["kind"] == "blocked" and need["short"] == "Run suites again" and not need["agent"]
    assert need["cmd"] == "factory answer 7 stop-1=<option> --rev abc123def456"
    assert cs["rel-m1"]["column"] == "building" and cs["rel-m1"]["ms"] == "m1" and cs["rel-m1"]["needsAll"] == []
    assert cs["old"]["column"] == "done" and cs["old"]["current"] is None


def engine_only(tmp_path):
    repo = tmp_path / "only"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    return repo


def test_the_band_marks_exactly_a_blocked_or_parked_run_with_an_open_question(tmp_path):
    repo = engine_only(tmp_path)
    put_record(repo, record("rel", status="blocked", current="suites", visits={"suites": 2}, questions=[ask()]))
    put_record(repo, record("parked", status="park", current="build", visits={"build": 1}, questions=[ask(text="Take build up again?")]))
    put_record(repo, record("answered", status="blocked", current="gate", visits={"gate": 1}, questions=[ask(status="answered")]))
    put_record(repo, record("busy", questions=[ask()]))  # running: an old open question is not an ask
    put_record(repo, record("busy/m1"))
    put_record(repo, record("old", status="done", current=None))
    lines = fs.line(str(repo)).split("  |  ")
    name = "only"
    assert len(lines) == 5
    assert [s for s in lines if "❗" in s] == lines[:2]  # asks first
    assert any(s == f"{name} · suites #2 · ❗ Run suites again · 14m" for s in lines)
    assert any(s == f"{name} · build #1 · ❗ Take build up again · 14m" for s in lines)
    assert any(s == f"{name} · gate #1 · blocked · 1h00m" for s in lines)  # blocked with nothing to answer: no mark
    assert any(s == f"{name} · verify #2 · 1h00m" for s in lines)
    assert any(s == f"{name} m1 · verify #2 · 1h00m" for s in lines)
    assert not any("old" in s or "done" in s for s in lines)  # a finished run is not on the band


def test_ask_segments_come_first_and_1x_changes_are_unchanged(tmp_path):
    repo = repo_with_runs(tmp_path)
    segs = fs.line(str(repo)).split("  |  ")
    assert "❗" in segs[0]
    one_x = [c for c in fs.project(repo, with_prs=False)["changes"] if not c.get("engine")]
    assert [c["slug"] for c in one_x] == [SLUG]  # the 1.x change of the fixture is still read from changes/


def test_a_repo_with_only_run_records_is_found(tmp_path):
    repo = engine_only(tmp_path)
    put_record(repo, record("r"))
    assert fs.find_repos([tmp_path]) == [repo]
    assert fs.status([tmp_path])["projects"][0]["changes"][0]["engine"]["status"] == "running"


def test_stats_come_from_the_record_and_events(tmp_path, capsys):
    repo = repo_with_runs(tmp_path)
    ev = repo / ".factory" / "runs" / "rel"
    ev.mkdir(parents=True)
    (ev / "events.jsonl").write_text(json.dumps({"step": "suites", "visit": 1, "start": 10.0, "end": 70.0, "outcome": "failed", "cost": 0.25}) + "\ntruncated")
    st = cards(repo)["rel"]["engine"]["stats"]
    assert st == {"visits": 2, "asksOpen": 1, "asksAnswered": 0, "cost": 0.25, "seconds": 60.0}
    assert fs.engine_stats_text(cards(repo)["rel"]) == "2 visits · questions 1 open, 0 answered · cost $0.25 · took 1m"
    assert fs.main(["--stats", "--roots", str(tmp_path)]) == 0
    assert f"{repo.name}/rel: 2 visits" in capsys.readouterr().out


def test_the_board_renders_2_0_runs(tmp_path):
    repo = repo_with_runs(tmp_path)
    data = fs.status([tmp_path])
    html = fb.render(data)
    assert "Run suites again?" in html and "factory answer 7 stop-1" in html
    ps = fb.project_index(data)[0][0]
    for slug in ("rel", "rel-m1", "old"):
        assert fb.render_project(data, ps, slug) is not None
    assert fb.needs_keys(data)  # the notifier sees the question
    assert repo.name in html


def test_a_change_a_2_0_run_works_on_is_not_also_read_from_its_1x_plan(tmp_path):
    repo = make_repo(tmp_path)  # changes/<SLUG>/plan.md, not approved: 1.x would ask `Approve the plan`
    put_record(repo, record(SLUG, status="blocked", current="build", visits={"build": 1}, questions=[ask(text="Take build up again?")]))
    put_record(repo, record("other", plan={"change": SLUG}))  # claimed through its plan too
    changes = fs.project(repo, with_prs=False)["changes"]
    assert sorted(c["slug"] for c in changes) == sorted([SLUG, "other"])
    assert all(c.get("engine") for c in changes)
    assert not any(n["kind"] == "approve-plan" for c in changes for n in c["needsAll"])
    assert fs.line(str(repo)).count("Approve") == 0


def test_a_run_go_set_up_is_ready_not_running(tmp_path):
    repo = make_repo(tmp_path)
    put_record(repo, record("2026-12-11-search", flow="change", status="ready", current=None, visits={}, issue={"id": "7"}))
    c = cards(repo)["2026-12-11-search"]
    assert (c["column"], c["stage"], c["current"], c["run"]["state"], c["engine"]["status"]) == ("ready", "ready", None, "idle", "ready")
    assert fs.line(str(repo)).endswith("· ready")
    data = fs.status([tmp_path])
    ps = fb.project_index(data)[0][0]
    assert fb.render(data) and fb.render_project(data, ps, "2026-12-11-search") is not None
