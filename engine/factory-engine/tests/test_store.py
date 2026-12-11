from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from factory_engine.events import EventLog
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore, MemoryStore, Store, StoreError


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def make_stores(repo: Path) -> list[Store]:
    return [MemoryStore(), GitRefStore(repo, "demo")]


def test_round_trip_and_init_never_overwrites(repo: Path) -> None:
    for store in make_stores(repo):
        assert store.load() is None
        first = store.init(RunRecord(run_id="a", flow="f", current="x"))
        again = store.init(RunRecord(run_id="b", flow="g"))
        assert again.run_id == first.run_id == "a"
        store.update(lambda r: r.visits.update(x=2))
        loaded = store.load()
        assert loaded is not None and loaded.visits == {"x": 2}


def test_update_without_a_record_fails(repo: Path) -> None:
    for store in make_stores(repo):
        with pytest.raises(StoreError):
            store.update(lambda r: None)


def test_git_ref_holds_one_json_document_and_moves_no_branch(repo: Path) -> None:
    store = GitRefStore(repo, "demo")
    store.init(RunRecord(run_id="a", flow="f"))
    blob = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "blob", "refs/factory/demo/run:run.json"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert json.loads(blob)["run_id"] == "a"
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "HEAD"], capture_output=True
    )
    assert head.returncode != 0  # no commit on any branch


def test_cas_conflict_retries_on_the_newer_record(repo: Path) -> None:
    a, b = GitRefStore(repo, "demo"), GitRefStore(repo, "demo")
    a.init(RunRecord(run_id="a", flow="f"))
    seen: list[int] = []

    def mutate(r: RunRecord) -> None:
        seen.append(r.visits.get("s", 0))
        if len(seen) == 1:  # a competing writer lands between a's read and a's write
            b.update(lambda other: other.visits.update(s=5))
        r.visits["s"] = r.visits.get("s", 0) + 1

    final = a.update(mutate)
    assert seen == [0, 5]  # the second attempt saw the competing write
    assert final.visits["s"] == 6
    loaded = b.load()
    assert loaded is not None and loaded.visits["s"] == 6


def test_cas_gives_up_after_the_retry_budget(repo: Path) -> None:
    a, b = GitRefStore(repo, "demo", tries=3), GitRefStore(repo, "demo")
    a.init(RunRecord(run_id="a", flow="f"))
    with pytest.raises(StoreError):
        a.update(lambda r: b.update(lambda o: o.visits.update(n=o.visits.get("n", 0) + 1)))


def test_events_are_appended_as_json_lines(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "runs" / "r1" / "events.jsonl")
    log.span(step="a", visit=1, start=1.0, end=2.0, outcome="done", model="m", tokens=5)
    log.span(step="b", visit=1, start=2.0, end=3.0, outcome=None, cost=None)
    lines = [json.loads(x) for x in (tmp_path / "runs/r1/events.jsonl").read_text().splitlines()]
    assert [x["step"] for x in lines] == ["a", "b"]
    assert lines[0]["model"] == "m" and lines[0]["tokens"] == 5
    assert "cost" not in lines[1]  # unknown values are left out
