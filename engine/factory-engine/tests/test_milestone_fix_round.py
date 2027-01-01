"""The owner's answer on a stopped milestone's UX check does what it says: `a` runs one builder
round with the reviewer's finding, then the suites and one fresh check; `b` goes on with the item
noted; only a run that comes back round by itself is cycling. The real milestone flow and the real
child runner, with scripted steps."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ledger
from factory_engine.context import RunContext
from factory_engine.executor import Executor, add_item
from factory_engine.fakes import ScriptedPorts
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.portset import PortSet, make_subflow
from factory_engine.questions import (
    apply_answers,
    item_questions,
    milestone_round,
    record_answer,
    settle_fix_rounds,
    stop_question,
    ux_left,
)
from factory_engine.record import RunRecord
from factory_engine.stepkit.native import child_items, explicit_files, round_files
from factory_engine.store import GitRefStore, MemoryStore
from tests.test_executor import custom
from tests.test_flows import PLAN as BASE_PLAN
from tests.test_flows import VALID, tiered

DEFS = load_stepdefs(SHIPPED / "steps")
REMEDY = "To unblock: a styleguide page with working callbacks and a journey that taps the parts"
FINDING = f"nothing tapped an M1 part. {REMEDY}"
CLEAN = {"outcome": "clean", "output": {"status": "clean"}}
MS = {"id": "M1", "ui": True, "tasks": []}
PLAN = {**BASE_PLAN, "change": {"slug": "chg"}, "milestone": MS, "milestones": [MS]}


def ux(outcome: str = "environment", text: str = FINDING) -> dict[str, Any]:
    verdict = {"environment": "BLOCKED", "findings": "FAIL"}.get(outcome, "PASS")
    kept = [{"reason": f"ux, not checked: tap: {text}"}] if verdict == "BLOCKED" else []
    return {
        "outcome": outcome, "log": f"ux: {outcome}", "items": kept,
        "output": {"checks": [{"check": "tap", "verdict": verdict, "evidence": text}]},
    }  # fmt: skip


class World:
    """A parent run waiting on milestone M1, whose ux check has spent its six visits."""

    def __init__(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo = repo
        self.parent, self.child = GitRefStore(repo, "r"), GitRefStore(repo, "r/M1")
        self.ports = ScriptedPorts({})
        monkeypatch.setattr(PortSet, "real", staticmethod(lambda *a, **k: self.ports.ports))
        self.subflow = make_subflow(RunContext(repo=repo, run_id="r"), DEFS)

    def spend(self) -> None:
        self.parent.init(RunRecord(run_id="r", flow="change", status="park", current="milestones",
                                   reason="M1 park", plan=PLAN))  # fmt: skip
        flow = load_merged(SHIPPED / "flows" / "milestone.yaml")[0]
        Executor(flow, DEFS, self.child, ScriptedPorts({}).ports, run_id="r/M1").start(PLAN)
        last = ux()

        def spent(r: RunRecord) -> None:
            r.status, r.reason, r.current = "park", "`handoff` -> refused: x", "handoff"
            r.visits = {"build": 1, "risk": 1, "suites": 6, "ux": 6, "fix-ux": 3, "handoff": 1}
            r.outcomes = {"build": "done", "ux": "environment", "fix-ux": "done"}
            r.data = {
                "build": {"output": {"milestone": MS}}, "risk": tiered("high"),
                "ux": {"log": last["log"], "output": last["output"]},
                "fix-ux": {"output": {"status": "done"}},
            }  # fmt: skip

        self.child.update(spent)
        self.resume([])  # the check is exhausted: its note is an item, the hand-off is refused

    def resume(self, ux: list[Any], handoff: str = "refused", fix: str = "done") -> list[str]:
        """One `factory resume`: the milestone goes on from its record; the steps that ran."""
        apply_answers(self.parent)
        n = 5
        self.ports = ScriptedPorts({
            "refresh": ["clean"], "checks": ["clear"] * n, "suites": ["passed"] * n, "gate": ["passed"] * n,
            "verify": [{"outcome": "passed", "output": VALID["verifier"]}] * n, "ux": ux, "fix-ux": [fix] * n, "visual": [CLEAN] * n,
            "ship": ["handoff"] * n, "handoff": [handoff],
        })  # fmt: skip
        # what the evals would say to the stored outputs: no old verdict may stand in for a visit
        self.ports.current |= {"fix-ux": {"outcome": "done"}, "ux": {"outcome": "environment"}}
        rec = self.subflow("milestone", PLAN, "M1", None)

        def lift(r: RunRecord) -> None:
            r.status, r.current = ("done" if rec.status == "done" else "park"), "milestones"
            r.reason = f"M1 {rec.status}: {rec.reason}"
            for i in child_items("M1", rec):
                add_item(r, i)
            r.questions.extend(item_questions(r))

        self.parent.update(lift)
        return [c.step for c in self.ports.agent_calls()]

    def answer(self, key: str) -> None:
        rec = self.parent.load()
        assert rec is not None
        q = next(q for q in rec.questions if q["status"] == "open")
        assert [o["action"] for o in q["options"]][:2] == ["fix-round", "accept"]
        record_answer(self.parent, q["id"], key, q["digest"])

    def record(self) -> RunRecord:
        rec = self.child.load()
        assert rec is not None
        return rec


@pytest.fixture(scope="module")
def spent(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The stopped run, built once and copied for each test."""
    path = tmp_path_factory.mktemp("spent")
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    with pytest.MonkeyPatch.context() as mp:
        w = World(path, mp)
        w.spend()
        assert "used its 6 visit(s)" in w.record().items[-1]["reason"]
    return path


@pytest.fixture
def world(spent: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(Path(shutil.copytree(spent, tmp_path / "repo")), monkeypatch)


ROUND = ["refresh", "checks", "suites", "gate", "verify", "fix-ux",
         "checks", "suites", "gate", "verify", "ux", "visual", "ship", "handoff"]  # fmt: skip


def test_a_runs_one_builder_round_with_the_finding_then_one_fresh_check(world: World) -> None:
    world.answer("a")
    assert world.resume([ux("passed")], "handoff") == ROUND
    brief = next(c for c in world.ports.agent_calls() if c.step == "fix-ux")
    assert REMEDY in brief.inputs["log"]
    assert brief.inputs["retry"]  # a fresh attempt budget, or the fix stops at once
    assert world.record().status == "done"
    # the round is the milestone's: the release is not granted a second one for it
    assert not [r for r in ledger.read(world.repo, "chg") if r.get("kind") == "fix-round"]


def test_a_second_a_gives_one_more_round_and_never_a_loop(world: World) -> None:
    for n in (7, 8):  # the reviewer says the same words every time
        world.answer("a")
        assert world.resume([ux()]) == ROUND
        assert world.record().visits["ux"] == n
        assert world.record().reason.startswith("`handoff` -> refused")
    # with no new answer the same milestone gets no more rounds
    assert "fix-ux" not in world.resume([]) and world.record().visits["ux"] == 8


def test_what_still_fails_after_the_round_is_asked_again_not_fixed_again(world: World) -> None:
    world.answer("a")
    assert world.resume([ux("findings", "the row is cut off")]) == ROUND
    assert any("the row is cut off" in i["reason"] for i in world.record().items)
    world.answer("a")


def test_under_the_cap_the_check_after_the_round_keeps_its_normal_fixes(world: World) -> None:
    world.child.update(lambda r: r.visits.update(ux=2))
    world.answer("a")
    ran = world.resume([ux("findings", "cut off"), ux("passed")], "handoff")
    assert ran == [*ROUND[:11], "fix-ux", *ROUND[6:]]


def test_an_engine_stopped_in_the_check_after_the_round_runs_it_again(world: World) -> None:
    world.answer("a")
    real = ScriptedPorts.run

    def killed(self: ScriptedPorts, call: Any) -> Any:
        if call.step == "ux" and call.phase == "run":
            raise KeyboardInterrupt
        return real(self, call)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ScriptedPorts, "run", killed)
        with pytest.raises(KeyboardInterrupt):
            world.resume([])
    assert world.record().status == "running"
    # the old verdict is still stored, and its eval would route the run past the check
    assert world.resume([ux("passed")], "handoff") == ["ux", "visual", "ship", "handoff"]


def test_a_check_that_stops_the_engine_every_time_blocks_until_the_owner_answers(
    world: World,
) -> None:
    world.answer("a")
    real, deaths = ScriptedPorts.run, 0

    def killed(self: ScriptedPorts, call: Any) -> Any:
        if call.step == "ux" and call.phase == "run":
            raise KeyboardInterrupt
        return real(self, call)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ScriptedPorts, "run", killed)
        for _ in range(6):
            try:
                world.resume([])
            except KeyboardInterrupt:
                deaths += 1
    assert deaths == 3 and world.record().visits["ux"] == 9
    assert "stopped inside `ux` 3 times" in world.record().reason
    assert "ux" not in world.resume([])  # a bare resume
    rec = world.parent.update(lambda r: r.questions.append(stop_question(r, 1)))
    record_answer(world.parent, "stop-1", "a", rec.questions[-1]["digest"])
    assert "ux" in world.resume([ux("passed")], "handoff")


def both(world: World, first: str) -> tuple[RunRecord, list[dict[str, Any]]]:
    """`a` on the item and `accept it as an open item and go on` on the later stop, answered in
    either order and applied in one resume: the parent's record and the release's grants."""
    rec = world.parent.update(lambda r: r.questions.append(stop_question(r, 1)))
    stop = rec.questions[-1]
    accept = next(o["key"] for o in stop["options"] if o["action"] == "accept-open")
    steps = [lambda: world.answer("a"),
             lambda: record_answer(world.parent, "stop-1", accept, stop["digest"])]  # fmt: skip
    for answer in steps if first == "round" else reversed(steps):
        answer()
    after = apply_answers(world.parent)
    grants = [r for r in ledger.read(world.repo, "chg") if r.get("kind") == "fix-round"]
    return after, grants


def test_a_milestone_accepted_as_it_is_after_the_round_was_asked_gets_no_round(
    world: World,
) -> None:
    after, grants = both(world, "round")
    assert after.status == "running" and grants == []
    assert world.record().status == "done"  # the later word: it closes as it stands
    milestone_round(after, world.child, "M1")
    assert world.record().rounds == {}
    (item,) = after.items
    assert not item.get("closed")  # and the finding stays on record


def test_a_round_asked_after_the_milestone_was_accepted_runs_once_in_the_milestone(
    world: World,
) -> None:
    after, grants = both(world, "accept")
    assert after.status == "running" and grants == []
    assert world.record().status == "park"
    assert world.resume([ux("passed")], "handoff") == ROUND


def row(verdict: str, evidence: str, file: str = "") -> dict[str, Any]:
    return {"check": "look", "verdict": verdict, "evidence": evidence, "file": file}


def test_the_brief_names_the_files_and_leaves_out_what_is_older_than_the_change(
    world: World,
) -> None:
    rows = [row("FAIL", "cut off", "src/ui/Row.tsx"), row("BLOCKED", FINDING),
            row("OUT-OF-SCOPE", "old", "src/old.ts"), row("PASS", "fine", "src/ok.ts")]  # fmt: skip
    world.child.update(lambda r: r.data["ux"].update(output={"checks": rows}))
    world.answer("a")
    apply_answers(world.parent)
    parent = world.parent.load()
    assert parent is not None
    milestone_round(parent, world.child, "M1")
    log = world.record().rounds["ux"]["log"]
    named = explicit_files(log)
    assert "src/ui/Row.tsx" in named and "src/old.ts" not in named and REMEDY in log
    # one finding taken by itself: its row alone, with the file it may edit
    assert ux_left(world.record(), ["ux: look (src/ui/Row.tsx): cut off"]) == [
        "major src/ui/Row.tsx look: cut off"
    ]


def test_the_same_finding_back_after_the_round_is_open_and_asked_again(world: World) -> None:
    def state() -> list[bool]:
        settle_fix_rounds(world.parent)
        rec = world.parent.update(lambda r: r.questions.extend(item_questions(r)))
        return [bool(i.get("closed")) for i in rec.items]

    finding = {"step": "M1/ux", "reason": f"ux, not checked: tap: {FINDING}"}
    world.parent.update(lambda r: add_item(r, {**finding, "closed": "Replaced by item-1"}))
    world.answer("a")
    world.resume([ux("passed")])
    assert state() == [True, True]
    # a later check of the same milestone says the very same thing
    last = ux()
    world.child.update(lambda r: (r.outcomes.update(ux="environment"),
                                  r.data["ux"].update(output=last["output"])) and None)  # fmt: skip
    assert state() == [True, False]
    assert state() == [True, False]  # once
    world.answer("a")  # it is asked again, and gets one more round
    assert world.resume([ux("passed")]) == ROUND
    assert state() == [True, True]
    assert "fix-ux" not in world.resume([])  # and no round nobody asked for


def test_a_check_that_could_not_run_opens_no_file_by_naming_it(
    world: World, tmp_path: Path
) -> None:
    said = ("CLAUDE.md:3 and docs/ai/CLAUDE.md:12 say how, tests/e2e/buys.swift:7 taps nothing "
            "docs/ai/AGENTS.md:12:4: error, tests/e2e/x.spec.ts:7:1:2 "
            "(the fix touches AGENTS.md, tests/e2e/keeps.swift)\nmajor CLAUDE.md x: y\n"
            "INTEGRITY FAIL outside M1: tests/e2e/a.swift")  # fmt: skip
    rows = [row("BLOCKED", said, "tests/e2e/buys.swift"), row("FAIL", "cut off", "src/Row.tsx")]
    world.child.update(lambda r: r.data["ux"].update(output={"checks": rows}))
    world.answer("a")
    parent = apply_answers(world.parent)
    milestone_round(parent, world.child, "M1")
    log = world.record().rounds["ux"]["log"]
    assert "docs/ai/CLAUDE.md" in log and "buys.swift" in log  # the builder still reads them
    files, _ = round_files({"id": "M1", "tasks": [{"id": "T1", "files": ["src/own.ts"]}]},
                           None, log, tmp_path)  # fmt: skip
    assert files == ["src/Row.tsx", "src/own.ts"]  # a failing row's file, as in any fix round


def test_an_item_older_than_the_change_is_not_closed_by_the_round(world: World) -> None:
    old = "ux, already so before this change: look: old"
    world.child.update(lambda r: add_item(r, {"step": "ux", "reason": old}))
    world.parent.update(lambda r: add_item(r, {"step": "M1/ux", "reason": old}))
    world.parent.update(lambda r: r.questions[0].update(members=[i["id"] for i in r.items]))
    world.answer("a")
    world.resume([ux("passed")])
    settle_fix_rounds(world.parent)
    rec = world.parent.load()
    assert rec is not None and [bool(i.get("closed")) for i in rec.items] == [True, False]


def test_a_round_whose_builder_lands_nothing_is_asked_again(world: World) -> None:
    world.answer("a")
    ran = world.resume([], fix="exhausted")
    assert ran == ["refresh", "checks", "suites", "gate", "verify", "fix-ux", "ship", "handoff"]
    world.answer("a")


def test_b_goes_on_to_the_handoff_with_the_item_on_record(world: World) -> None:
    before = world.record().items
    world.answer("b")
    ran = world.resume([], "handoff")
    assert ran == ["refresh", "checks", "suites", "gate", "verify", "visual", "ship", "handoff"]
    assert world.record().status == "done" and world.record().items == before


def test_a_round_an_older_engine_only_recorded_starts_on_the_next_resume(world: World) -> None:
    """The real case: the item was answered `a` and applied, then the milestone stopped again."""
    world.answer("a")
    apply_answers(world.parent)
    world.child.update(lambda r: setattr(r, "current", "ux"))
    assert world.resume([ux("passed")], "handoff") == ROUND


def test_a_passed_check_closes_the_items_the_round_was_for(world: World) -> None:
    world.answer("a")
    world.resume([ux("passed")])
    settle_fix_rounds(world.parent)
    rec = world.parent.load()
    assert rec is not None and [i.get("closed") for i in rec.items] == ["Fixed in round 1"]


def test_a_finished_milestones_note_reaches_the_release_round_as_the_finding(
    world: World,
) -> None:
    world.child.update(lambda r: setattr(r, "status", "done"))
    world.answer("a")
    apply_answers(world.parent)
    (g,) = [r for r in ledger.read(world.repo, "chg") if r.get("kind") == "fix-round"]
    assert [i["review"] for i in g["items"]] == ["ux"] and REMEDY in g["items"][0]["reason"]


# ---- every step that gives up and goes on ----


def looped(exit_: str, end: list[str], shas: str) -> Executor:
    """chk gives up after one visit; `end` may send the run round again, through `mk`."""
    flow, defs = custom(
        {"chk": {"outcomes": ["passed", "failed"]}, "end": {"outcomes": ["ok", "again", "no"]},
         "mk": {"outcomes": ["done"]}},
        [
            {"id": "chk", "uses": "chk", "maxVisits": 1, "onExhausted": exit_,
             "next": {"passed": "end", "failed": exit_}},
            {"id": "end", "uses": "end", "next": {"ok": "done", "again": "mk", "no": "park"}},
            {"id": "mk", "uses": "mk", "next": {"done": "chk"}},
        ],
    )  # fmt: skip
    made = [{"outcome": "done", "output": {"sha": x}} for x in shas]
    ports = ScriptedPorts({"chk": ["failed"], "end": end, "mk": made})
    ex = Executor(flow, defs, MemoryStore(), ports.ports)
    ex.start()
    return ex


@pytest.mark.parametrize("exit_", ["open-item", "drop-task"])
def test_coming_back_round_alone_is_cycling_and_an_owners_resume_is_not(exit_: str) -> None:
    ex = looped(exit_, ["again", "again", "no", "ok"], "aa")
    rec = ex.run()
    assert rec.status == "blocked" and "cycling" in rec.reason
    rec = ex.run(resume=True)  # the owner takes it up again: the step is passed by, once
    assert rec.status == "park" and "`end` -> no" in rec.reason
    assert ex.run(resume=True).status == "done"


def test_a_step_given_up_on_is_not_cycling_when_the_code_changed_since() -> None:
    rec = looped("open-item", ["again"] * 3, "abb").run()
    assert "cycling" in rec.reason and rec.visits["end"] == 3


def test_stops_inside_a_step_that_drives_child_runs_count_only_while_no_child_gets_further(
    repo_: Path,
) -> None:
    flow, defs = custom({"run-flow": {"outcomes": ["done"]}},
                        [{"id": "ms", "uses": "run-flow", "next": {"done": "done"}}])  # fmt: skip
    child = GitRefStore(repo_, "r/M1")
    child.init(RunRecord(run_id="r/M1", flow="milestone"))
    moves = True

    class Killed(ScriptedPorts):
        def run(self, call: Any) -> Any:
            if moves:  # the child ended a visit before the owner stopped the engine
                child.update(lambda r: r.budgets.update(x=r.budgets.get("x", 0) + 1))
            raise KeyboardInterrupt

    ex = Executor(flow, defs, GitRefStore(repo_, "r"), Killed({}).ports, run_id="r")
    ex.start()
    for _ in range(5):
        with pytest.raises(KeyboardInterrupt):
            ex.run(resume=True)
    moves = False
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            ex.run(resume=True)
    assert "stopped inside `ms` 3 times" in ex.run(resume=True).reason


@pytest.mark.parametrize("review", ["security", "standards"])
def test_a_granted_release_round_reviews_again_past_the_cap(repo_: Path, review: str) -> None:
    from tests.test_fix_round import parked_release

    parent, _ = parked_release(repo_)
    rec = parent.load()
    assert rec is not None
    q = next(q for q in rec.questions if q["id"] == "items-release-security")
    record_answer(parent, q["id"], "a", q["digest"])
    apply_answers(parent)
    child = GitRefStore(repo_, "r/release").load()
    assert child is not None
    flow, defs = custom(
        {"rev": {"outcomes": ["passed", "findings"]}},
        [{"id": review, "uses": "rev", "maxVisits": 2, "countVisits": "rejected",
          "onExhausted": "open-item", "next": {"passed": "done", "findings": review}}],
    )  # fmt: skip
    ex = Executor(flow, defs, MemoryStore(), ScriptedPorts({review: ["findings"] * 2}).ports)
    ex.start()

    def capped(r: RunRecord) -> None:
        r.rejections, r.rounds = {review: 2}, child.rounds

    ex.store.update(capped)
    rec = ex.run()
    assert rec.visits == {review: 1} and rec.status == "done"  # once more, then the cap holds


@pytest.fixture
def repo_(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path
