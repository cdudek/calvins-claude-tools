"""M2 measurement: the owner clock (F6), per-step cost and yield (P4), first-turn context (P5) and
the engine revision on every record."""

from __future__ import annotations

import time
from pathlib import Path

from factory_engine import metrics
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore, read_intake, stamp_intake
from tests.test_metrics import START, FakeGh, git, pr_view, repo  # noqa: F401


def test_intake_is_stamped_once_and_survives_a_second_stamp(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    assert read_intake(tmp_path, "chg") is None
    assert stamp_intake(tmp_path, "chg", 100.5) == 100.5
    assert stamp_intake(tmp_path, "chg", 999.0) == 100.5  # a re-plan or retry never moves it
    assert read_intake(tmp_path, "chg") == 100.5


def test_the_owner_clock_runs_from_intake_to_the_last_merge(repo: Path) -> None:  # noqa: F811
    store = GitRefStore(repo, "chg")
    store.update(lambda r: setattr(r, "intake", START - 600))  # 10 minutes of planning
    child = GitRefStore(repo, "chg/release")
    other = "https://github.com/o/r/pull/8"
    child.update(
        lambda r: r.data.update(
            {"second": {"output": {"status": "handoff", "url": other, "verifiedHead": "h" * 40}}}
        )
    )

    class TwoPrs(FakeGh):
        def run(self, argv: list[str], cwd: Path | None = None) -> tuple[int, str]:
            if argv[1:3] == ["pr", "view"]:
                late = "pull/8" in argv[3]  # staggered: +100 s and +300 s after GO
                self.view = pr_view(mergedAt="1970-01-12T14:30:00Z")
                self.view["mergedAt"] = _iso(START + (300 if late else 100))
            return super().run(argv, cwd)

    row = metrics.collect(repo, shell=TwoPrs(None))["runs"][0]
    assert row["secondsToMerge"] == 100  # the GO-based figure stays, as the first merge
    assert row["ownerSecondsToMerge"] == 900  # 600 planning + the LAST merge at +300
    assert metrics.collect(repo, shell=TwoPrs(None))["totals"]["medianOwnerSecondsToMerge"] == 900


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def test_a_record_without_intake_falls_back_to_go(repo: Path) -> None:  # noqa: F811
    row = metrics.collect(repo, shell=FakeGh(pr_view()))["runs"][0]
    assert row["intake"] == START and row["ownerSecondsToMerge"] == row["secondsToMerge"]


def test_a_record_carries_intake_through_json() -> None:
    rec = RunRecord(run_id="r", flow="change", intake=12.0)
    assert RunRecord.from_json(rec.to_json()).intake == 12.0
    assert RunRecord.from_json('{"run_id": "r", "flow": "change"}').intake == 0.0


def test_go_carries_the_intake_stamp_into_the_record_and_keeps_it_on_rerun(tmp_path: Path) -> None:
    from factory_engine.loader import SHIPPED, load_stepdefs
    from factory_engine.trackers import FakeTracker
    from tests import test_go

    git(tmp_path, "init", "-q")
    test_go.write_change(tmp_path, test_go.BLOCK)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "approved plan")
    stamp_intake(tmp_path, test_go.SLUG, 42.0)  # planning began long before GO
    defs, t = load_stepdefs(SHIPPED / "steps"), FakeTracker()
    assert test_go.run_go(tmp_path, t, defs)[0] == 0
    rec = GitRefStore(tmp_path, test_go.SLUG).load()
    assert rec is not None and rec.intake == 42.0 and rec.started > 42.0
    assert test_go.run_go(tmp_path, t, defs)[0] == 0  # a second GO
    rec = GitRefStore(tmp_path, test_go.SLUG).load()
    assert rec is not None and rec.intake == 42.0
