"""L2: stations switched off by factory.yaml or FACTORY_OFF end `skipped`, run no agent, and are
listed in the run record and in `factory status`."""

from __future__ import annotations

from pathlib import Path

import pytest

from factory_engine.config import stations_off
from factory_engine.loader import SHIPPED, apply_off, load_merged, load_stepdefs
from factory_engine.runs import find_run, line, status_json
from factory_engine.schema import SchemaError
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests import test_go
from tests.test_go import SLUG, run_go

repo = test_go.repo  # the same approved-plan fixture


@pytest.fixture
def defs():  # type: ignore[no-untyped-def]
    return load_stepdefs(SHIPPED / "steps")


def flow(name: str):  # type: ignore[no-untyped-def]
    return load_merged(SHIPPED / "flows" / f"{name}.yaml")[0]


def write_yaml(root: Path, text: str) -> None:
    (root / ".factory").mkdir(exist_ok=True)
    (root / ".factory" / "factory.yaml").write_text(text)


def test_off_by_config(tmp_path: Path) -> None:
    write_yaml(tmp_path, "stations:\n  standards: off\n  architecture-check: on\n")
    assert stations_off(tmp_path, {}) == {"standards"}


def test_off_by_env(tmp_path: Path) -> None:
    assert stations_off(tmp_path, {"FACTORY_OFF": "standards, ux ,"}) == {"standards", "ux"}
    write_yaml(tmp_path, "stations:\n  harden: off\n")
    assert stations_off(tmp_path, {"FACTORY_OFF": "ux"}) == {"harden", "ux"}


def test_a_bad_value_is_refused(tmp_path: Path) -> None:
    write_yaml(tmp_path, "stations:\n  standards: maybe\n")
    with pytest.raises(SchemaError):
        stations_off(tmp_path, {})


def test_an_off_station_ends_skipped_with_the_skip_route(defs) -> None:  # type: ignore[no-untyped-def]
    out = apply_off(flow("release"), defs, {"standards"}).by_id()["standards"]
    assert out.skip_unless == "plan.stationOff"
    assert out.next == flow("release").by_id()["standards"].next  # the route is untouched


def test_a_station_without_a_skip_route_is_refused(defs) -> None:  # type: ignore[no-untyped-def]
    f = flow("release")
    f.by_id()["standards"].next.clear()
    with pytest.raises(SchemaError, match="no skip route"):
        apply_off(f, defs, {"standards"})


def test_a_mandatory_station_is_refused(defs) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(SchemaError, match="mandatory"):
        apply_off(flow("release"), defs, {"release-pr"})


def test_go_records_the_off_stations_and_status_shows_them(
    repo: Path,
    defs,
    monkeypatch: pytest.MonkeyPatch,  # type: ignore[no-untyped-def]
) -> None:
    monkeypatch.setenv("FACTORY_OFF", "standards")
    code, lines = run_go(repo, FakeTracker(), defs)
    assert code == 0 and "stations off: standards" in lines
    run_id, rec = find_run(repo, SLUG)
    assert rec.off == ["standards"]
    assert line("p", run_id, rec, rec.started).endswith("off: standards")
    runs = [(run_id, rec)]
    card = status_json(repo, runs, rec.started)["board"]["ready"][0]
    assert card["off"] == ["standards"]
    assert GitRefStore(repo, SLUG).load().off == ["standards"]  # type: ignore[union-attr]


def test_go_refuses_an_unknown_and_an_unswitchable_station(
    repo: Path,
    defs,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],  # type: ignore[no-untyped-def]
) -> None:
    for name, why in (("no-such-step", "no station named"), ("release-pr", "mandatory")):
        monkeypatch.setenv("FACTORY_OFF", name)
        code, _ = run_go(repo, FakeTracker(), defs)
        assert code == 1 and why in capsys.readouterr().err
        assert GitRefStore(repo, SLUG).load() is None  # refused at GO: nothing was created
