"""A fix round accounts for every item of its brief: code compares the builder's report with the
list, sends what is missing back to a builder, and splits a large round into groups."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from factory_engine.loader import SHIPPED
from factory_engine.ports import Result, StepCall
from factory_engine.stepkit import itemreport, native, simple
from factory_engine.stepkit.fake import FakeChange, FakeTasks
from factory_engine.tasks import Out
from tests.test_native import MS, FakeAgent, call, env
from tests.test_stepkit import kit

SHA = "abc1234"


def todo(*rows: tuple[str, str]) -> list[dict[str, str]]:
    return [itemreport.item(i, f"blocker {f}:1 {i} is broken") for i, f in rows]


def fixed(i: str) -> dict[str, Any]:
    return {"id": i, "status": "fixed", "commit": SHA}


class Builder(FakeAgent):
    """Answers each visit from `decide(items, visit number)`: the report rows it returns."""

    def __init__(self, decide: Callable[[list[dict[str, Any]], int], list[dict[str, Any]]]) -> None:
        super().__init__()
        self.decide = decide

    def run(self, c: StepCall) -> Result:
        super().run(c)
        rows = self.decide(c.inputs["items"], len(self.calls))
        return Result(output={"status": "built", "commits": [SHA], "refuted": [], "report": rows})


def fix(
    tmp: Path, agent: Builder, items: list[dict[str, str]], tasks: FakeTasks | None = None
) -> Result:
    tasks = tasks or FakeTasks()
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp / "g")
    return native.builder_fix(
        call("x", milestone=MS, kind="review", log="all of it", todo=items), env(agent, tasks, tmp)
    )


def asked(agent: Builder) -> list[list[str]]:
    return [[t["id"] for t in c.inputs["items"]] for c in agent.calls]


def test_a_builder_that_says_built_but_skips_items_is_not_done_until_it_reaches_them(
    tmp_path: Path,
) -> None:
    items = todo(("item-98", "src/a.ts"), ("item-100", "src/a.ts"), ("item-101", "src/a.ts"))
    # the r3 builder: fixes the first item and calls the round built
    agent = Builder(lambda got, n: [fixed("item-98")] if n == 1 else [fixed(t["id"]) for t in got])
    res = fix(tmp_path, agent, items)
    assert asked(agent) == [["item-98", "item-100", "item-101"], ["item-100", "item-101"]]
    assert agent.calls[1].inputs["missed"] == {
        "item-100": "not reported", "item-101": "not reported"}  # fmt: skip
    assert res.output is not None and res.output["status"] == "done"


def test_an_exhausted_budget_names_the_items_left_and_is_not_done(tmp_path: Path) -> None:
    items = todo(("item-98", "src/a.ts"), ("item-100", "src/a.ts"))
    tasks = FakeTasks()
    tasks.replies["attempt"] = [Out(True, "", n=1), Out(True, "", n=4, spent=True)]
    agent = Builder(lambda got, n: [fixed("item-98")])  # never reaches item-100
    res = fix(tmp_path, agent, items, tasks)
    assert len(agent.calls) == 1  # the budget was spent before a second builder
    assert res.output is not None and res.output["status"] == "exhausted"
    assert res.output["left"] == ["item-100"] and "item-100 (not reported)" in res.log
    assert simple.fix_eval({"output": {"status": "done", "left": ["item-100"]}}, kit(FakeChange()))[
        "outcome"
    ] == "exhausted"  # fmt: skip


def test_a_refutation_with_reason_and_evidence_counts_and_reaches_the_next_review(
    tmp_path: Path,
) -> None:
    items = todo(("item-98", "src/a.ts"), ("item-100", "src/a.ts"))
    rows = [fixed("item-98"), {"id": "item-100", "status": "refuted", "reason": "already there",
                               "evidence": "grep -n Frame src/a.ts: 12:<AppFrame>"}]  # fmt: skip
    res = fix(tmp_path, Builder(lambda got, n: rows), items)
    assert res.output is not None and res.output["status"] == "done"
    assert [r["finding"] for r in res.output["refuted"]] == [items[1]["text"]]
    assert "already there" in res.output["refuted"][0]["reason"]


def test_a_skip_without_a_valid_reason_is_not_an_account(tmp_path: Path) -> None:
    items = todo(("a", "f1"), ("b", "f2"), ("c", "f3"))
    bad = [
        {"id": "a", "status": "refuted", "reason": "no"},  # no evidence
        {"id": "b", "status": "blocked", "reason": " "},
        {"id": "c", "status": "fixed"},  # no commit
    ]
    left = itemreport.unaccounted(items, {"report": bad}, lambda sha: len(sha) >= 7)
    assert left == {
        "a": "refuted without a reason and evidence",
        "b": "blocked without a reason",
        "c": "reported fixed without a commit",
    }
    ok = [{"id": "b", "status": "blocked", "reason": "needs the signing key: gpg: no secret key"}]
    assert itemreport.unaccounted(items[1:2], {"report": ok}, lambda sha: True) == {}


def test_a_blocked_item_with_its_exact_reason_is_accounted_and_reported(tmp_path: Path) -> None:
    items = todo(("a", "f1"), ("b", "f2"))
    why = "needs the signing key: gpg: no secret key"
    rows = [fixed("a"), {"id": "b", "status": "blocked", "reason": why}]
    res = fix(
        tmp_path,
        Builder(lambda got, n: [r for r in rows if r["id"] in {t["id"] for t in got}]),
        items,
    )
    assert res.output is not None and res.output["status"] == "done"
    assert res.output["blocked"] == {"b": why}


def test_a_large_round_goes_to_one_builder_per_group_on_the_same_branch(tmp_path: Path) -> None:
    items = todo(
        ("i1", "src/App.tsx"), ("i2", "src/App.tsx"), ("i3", "src/App.tsx"), ("i4", "src/App.tsx"),
        ("i5", "src/index.css"), ("i6", "src/Panel.tsx"),
    )  # fmt: skip
    tasks = FakeTasks()
    agent = Builder(lambda got, n: [fixed(t["id"]) for t in got])
    res = fix(tmp_path, agent, items, tasks)
    # one file over the limit splits in chunks of GROUP_MAX; separate files never share a builder
    assert asked(agent) == [["i1", "i2", "i3"], ["i4"], ["i5"], ["i6"]]
    assert {c.cwd for c in agent.calls} == {f"{tmp_path}/g"}  # one worktree, one task
    assert tasks.cmds().count("start") == 1 and tasks.cmds().count("finish") == 1
    assert res.output is not None and res.output["status"] == "done"
    assert [r["id"] for r in itemreport.merge(None, {"report": [fixed("i1")]})["report"]] == ["i1"]


def test_a_fix_with_no_item_list_runs_as_before(tmp_path: Path) -> None:
    agent = FakeAgent()
    tasks = FakeTasks()
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "g")
    res = native.builder_fix(
        call("x", milestone=MS, kind="review", log="x"), env(agent, tasks, tmp_path)
    )
    assert len(agent.calls) == 1 and res.output is not None and res.output["status"] == "done"


def test_triage_lists_each_granted_finding_by_its_item_id_once() -> None:
    held = [
        {"review": "owner", "reason": "owner: blocker src/App.tsx:20 never mounts the shell",
         "id": "item-100"},
        {"review": "verify", "reason": "verify: blocker src/save.ts:5 save fails", "id": "item-98"},
    ]  # fmt: skip
    got = simple.round_todo({}, ["owner", "verify"], {}, held)
    assert [(t["id"], t["file"]) for t in got] == [
        ("item-100", "src/App.tsx"),
        ("item-98", "src/save.ts"),
    ]
    assert got[0]["text"] == "blocker src/App.tsx:20 never mounts the shell"


def test_the_prompt_says_every_listed_item_is_required_and_how_to_report_it() -> None:
    text = (SHIPPED / "steps" / "builder-fix" / "prompt.md").read_text()
    assert "required, not optional" in text and '"status": "refuted"' in text
    assert '"status": "blocked"' in text and '"status": "fixed"' in text
