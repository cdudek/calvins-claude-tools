from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from factory_engine.loader import load_stepdefs, parse_flow
from factory_engine.schema import Flow, StepDef

M1 = Path(__file__).parent / "fixtures" / "m1"  # the M1 stub flow and steps the executor tests walk


@pytest.fixture(autouse=True)
def _repo_registry(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test writes the owner's real `~/.cache/factory/repos.txt`."""
    monkeypatch.setenv("FACTORY_REPOS", str(tmp_path_factory.mktemp("registry") / "repos.txt"))


@pytest.fixture(autouse=True)
def _heavy_lock(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test queues behind the machine's real heavy lock (a setup now takes it)."""
    lock = tmp_path_factory.mktemp("heavy") / "heavy.lock"
    monkeypatch.setenv("FACTORY_HEAVY_LOCK", str(lock))


@pytest.fixture(autouse=True)
def _temp_places(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test sees, let alone removes, the temp folders of real engines on this machine."""
    place = tmp_path_factory.mktemp("temp")
    monkeypatch.setattr("factory_engine.cleanup._temp_places", lambda: {place})


@pytest.fixture(autouse=True)
def _no_defaults(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Questions wait for the owner in every test, except those marked `defaults`, which test
    the engine taking the recommended option itself."""
    if "defaults" not in request.keywords:
        monkeypatch.setattr("factory_engine.questions.take_default", lambda r, q: False)


@pytest.fixture(autouse=True)
def _roomy_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Readiness sees a roomy disk unless a test passes its own `free_bytes`: the suite must not
    pass or fail with the free space on the machine running it."""
    monkeypatch.setattr("factory_engine.ready._free", lambda path: 1 << 50)


@pytest.fixture
def defs() -> dict[str, StepDef]:
    return load_stepdefs(M1 / "steps")


@pytest.fixture
def milestone_doc() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load((M1 / "flows" / "milestone.yaml").read_text()))


def gate_row(ms: str = "M1", scope: str = "milestone", tree: str = "c0de") -> dict[str, Any]:
    """The record that every check is good, as `gate_run.record_gate` writes it (no target: these
    checkouts have no state file that names one)."""
    return {"t": "gate", "M": ms, "scope": scope, "approved": "b" * 40, "commit": "a" * 40,
            "tree": tree, "codeSha": tree, "target": "",
            "repo": {"commands": ["make check"], "result": "PASS", "knownRed": []},
            "suites": {"unit": {"cmd": "x", "result": "passed"}}}  # fmt: skip


def flow_of(doc: dict[str, Any]) -> Flow:
    return parse_flow(doc, "test.yaml")


def step_of(doc: dict[str, Any], sid: str) -> dict[str, Any]:
    return next(s for s in doc["steps"] if s["id"] == sid)


@pytest.fixture
def write(tmp_path: Path):  # type: ignore[no-untyped-def]
    def _write(name: str, text: str) -> Path:
        p = tmp_path / name
        p.write_text(text)
        return p

    return _write
