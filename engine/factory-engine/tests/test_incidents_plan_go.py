"""Incidents from real runs that the planning stage or GO could have named: one test per incident,
each red before its fix, generic fixtures only. The last test runs every planning and GO fault
through one `factory check --ready`."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from factory_engine import cli_go, holdouts
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.stepkit import publish
from factory_engine.stepkit.fake import FakeChange
from factory_engine.store import GitRefStore
from factory_engine.trackers import FakeTracker
from tests.test_go import BLOCK, SLUG, git
from tests.test_incidents_readiness import _commit, make_repo, readiness
from tests.test_plancheck import mutated, run, says
from tests.test_publish import Gh, ship_it

WIDE = (
    "# delta\n### ADDED Requirements\n"
    "- req-1: Every link in the app uses the shared primitive [outcome-1]\n"
    "- req-2: When ..., it shall ... [outcome-1]\n"
)


# ---- 1. a whole-app rule that no task or mayTouch owns ----


def test_incident_app_wide_requirement_without_an_owner_fails_the_plan(tmp_path: Path) -> None:
    res = run(tmp_path, mutated(lambda p: None), delta=WIDE)
    assert says(res, "req-1") and says(res, "mayTouch"), res.errors
    narrow = mutated(lambda p: p["milestones"][0].update(mayTouch=["src/components/*"]))
    assert says(run(tmp_path, narrow, delta=WIDE), "req-1")  # a folder deep down is not the app
    wide = mutated(lambda p: p["milestones"][0].update(mayTouch=["src/*"]))
    assert not says(run(tmp_path, wide, delta=WIDE), "req-1")
    other = mutated(lambda p: p["milestones"][1].update(mayTouch=["src/*"]))
    assert says(run(tmp_path, other, delta=WIDE), "req-1")  # only a milestone covering it counts


# ---- 2. the alias a task names, resolved and recorded ----


def _models_repo(tmp: Path) -> Path:
    ms = copy.deepcopy(BLOCK["milestones"])
    ms[0]["tasks"][0]["model"] = "sonnet"
    return make_repo(tmp, milestones=ms)


def test_incident_model_alias_resolution_is_recorded_and_drift_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_engine import models

    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "model-one")
    repo = _models_repo(tmp_path)
    lines: list[str] = []
    cli_go.go(
        repo, f"changes/{SLUG}", tracker=FakeTracker(), defs=load_stepdefs(SHIPPED / "steps"),
        out=lines.append,
    )  # fmt: skip
    assert any("sonnet" in ln and "model-one" in ln for ln in lines), lines
    rec = GitRefStore(repo, SLUG).load()
    assert rec is not None and rec.plan["resolvedModels"] == {"sonnet": "model-one"}
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "model-two")
    (line,) = models.resume_notes(rec.plan)
    assert "sonnet" in line and "model-one" in line and "model-two" in line
    monkeypatch.delenv("ANTHROPIC_DEFAULT_SONNET_MODEL")
    assert models.resolve(["sonnet"]) == {"sonnet": "unresolved"}


# ---- 3. the repo's own deny rules against the paths a task owns ----


def test_incident_repo_deny_rule_matching_a_task_path_is_a_readiness_failure(
    tmp_path: Path,
) -> None:
    ms = copy.deepcopy(BLOCK["milestones"])
    ms[0]["tasks"][0]["files"] = ["a.tsx", ".env.example"]
    repo = make_repo(tmp_path, milestones=ms)
    assert readiness(repo).ok
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"deny": ["Read(./.env*)", "Edit(./other/**)"]}})
    )
    git(repo, "add", "-f", "--", ".claude")  # a global ignore may hide it
    _commit(repo, "repo settings")
    (line,) = [f for f in readiness(repo).failures if "deny" in f]
    assert "T1" in line and ".env.example" in line and "Read(./.env*)" in line


# ---- 4. a hidden scenario that needs more than one milestone ----


def test_incident_hidden_scenario_spanning_milestones_is_noted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    res = run(repo, mutated(lambda p: None))
    assert not any("scenario" in n for n in res.notes)
    store = holdouts.store_dir(repo, "x")
    store.mkdir(parents=True)
    (store / "s1.md").write_text("A user saves a search (req-1), then it lists (req-2).\n")
    (store / "s2.md").write_text("Only req-1 matters here.\n")
    res = run(repo, mutated(lambda p: None))
    (note,) = [n for n in res.notes if "scenario" in n]
    assert "s1" in note and "M1" in note and "M2" in note and "s2" not in note


# ---- 5. comment answers need a tracker owner ----


def test_incident_missing_tracker_owner_is_a_readiness_failure(tmp_path: Path) -> None:
    yaml = "tracker:\n  type: github\nchecks:\n  - command: 'true'\n"
    repo = make_repo(tmp_path, yaml)
    (line,) = [f for f in readiness(repo).failures if "owner" in f]
    assert "tracker" in line and "comment" in line
    (repo / ".factory" / "factory.yaml").write_text(yaml.replace("github", "github\n  owner: me"))
    _commit(repo, "owner")
    assert not [f for f in readiness(repo).failures if "owner" in f]
    (tmp_path / "b").mkdir()
    local = make_repo(tmp_path / "b", "tracker:\n  type: beans\n  path: .\n")  # beans: no comments
    assert not [f for f in readiness(local).failures if "owner" in f]


# ---- 6. release evidence: risk is the maximum, an unverified release is parked ----


def test_incident_release_risk_is_the_maximum_over_the_milestones() -> None:
    tiers = {"M1": {"tier": "normal", "why": ["a"]}, "M2": {"tier": "high", "why": ["db"]}}
    release = {"tier": "normal", "why": ["small diff"]}
    top = publish.top_release({"tiers": tiers, "release": release})
    assert top["tier"] == "high" and "M2" in " ".join(top["why"])
    assert "- **Risk release:** high" in publish.pr_body("x", None, tiers, top)
    assert publish.top_release({"tiers": tiers, "release": {"tier": "high"}})["tier"] == "high"
    assert publish.top_release({"release": release}) == release


def test_incident_unverified_release_is_parked_until_waived() -> None:
    sh = Gh(checks=[])
    out, _ = ship_it(sh, unverified=["final check unverified after a re-check: no proof"])
    got = out["output"]
    assert got["status"] == "refused" and "Not verified" in got["why"]
    assert not any(c[:2] == ["git", "push"] for c in sh.calls)
    item = out["items"][0]
    assert "ship it anyway" in item["reason"] and "hold" in item["reason"]
    shipping = {"integration": "integ", "spend": "release-pr", "base": "main",
                "shipUnverified": "owner saw the proof by hand"}  # fmt: skip
    waived, _ = ship_it(Gh(checks=[]), shipping=shipping, unverified=["final check unverified"])
    assert waived["output"]["status"] == "handoff"


def test_incident_zero_test_final_check_is_not_verified_and_the_body_says_so() -> None:
    leg = FakeChange(holdout="d1", tests=[Path("test-1.py")])
    ins = {"hiddenRun": {"ran": 0, "seconds": 0}}
    (why,) = publish.not_verified(leg, ins, "c0de")
    assert "0 tests" in why
    assert publish.not_verified(leg, {"hiddenRun": {"ran": 3}}, "c0de") == []
    assert publish.not_verified(FakeChange(), ins, "c0de") == []  # no hidden test: nothing to run
    assert "## Not verified\n- **Not verified:** " + why in publish.pr_body("x", not_verified=[why])


# ---- one `factory check --ready` names every planning and GO fault ----


def test_incident_one_ready_check_names_every_planning_and_go_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ANTHROPIC_DEFAULT_SONNET_MODEL", "model-one")
    ms = copy.deepcopy(BLOCK["milestones"])
    ms[0]["tasks"][0].update(files=["a.tsx", ".env.example"], model="sonnet")
    repo = make_repo(
        tmp_path, "tracker:\n  type: github\nchecks:\n  - command: 'true'\n", milestones=ms
    )
    delta = repo / "changes" / SLUG / "delta.md"
    delta.write_text(delta.read_text().replace("req-1: When ...", "req-1: Every row in the app"))
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text(
        json.dumps({"permissions": {"deny": ["Read(./.env*)"]}})
    )
    store = holdouts.store_dir(repo, SLUG)
    store.mkdir(parents=True)
    (store / "s1.md").write_text("req-1 and req-2 together\n")
    git(repo, "add", "-f", "--", ".claude")
    _commit(repo, "every fault")
    lines: list[str] = []
    code = cli_go.check(
        repo, f"changes/{SLUG}", defs=load_stepdefs(SHIPPED / "steps"), out=lines.append,
        readiness=True, tracker=FakeTracker(),
    )  # fmt: skip
    err = capsys.readouterr().err
    assert code == 1
    for needle in ("req-1", "mayTouch", "deny", ".env.example", "owner"):
        assert needle in err, (needle, err)
    out = "\n".join(lines)
    assert "s1" in out and "sonnet" in out and "model-one" in out  # the note and the models
