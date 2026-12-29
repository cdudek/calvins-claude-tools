"""Approved documents are read from the approved commit, not only from the checkout: a plan
approved on a branch whose documents the base does not have yet. A test edit is granted on the
approved text alone; a refusal that comes back unchanged is not retried a third time."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from factory_engine import ledger
from factory_engine.stepkit import boards, native, publish, shots
from factory_engine.stepkit.fake import FakeTasks
from factory_engine.stepkit.native import issue_sentence
from factory_engine.tasks import TEST_EDIT_REQUEST, Out, Tasks
from tests.test_native import FakeAgent, call, env
from tests.test_tasks import SLUG, World, git

SAID = "the a value shall be two"
NEW_TEST = "it('a', () => { expect(a).toBe(2) })\n"
DOCS = {
    "delta.md": f"# delta\n- req-1: {SAID}. [outcome-1]\n",
    "intent.md": "## Problem\nslow\n\n## Outcome\n- outcome-1: it is fast\n",
    "ux.md": "see boards/a.html\n",
}


def approve_elsewhere(w: World) -> str:
    """The approval commit holds the documents; the base and every checkout cut from it do not."""
    git(w.main, "checkout", "-q", "-b", "plan")
    folder = w.main / "changes" / SLUG
    folder.mkdir(parents=True)
    for name, text in DOCS.items():
        (folder / name).write_text(text)
    git(w.main, "add", "changes")
    git(w.main, "commit", "-qm", "plan")
    sha = git(w.main, "rev-parse", "HEAD")
    git(w.main, "checkout", "-q", "main")
    return sha


def world(tmp: Path, approved: str | None = None) -> World:
    w = World(tmp)
    w.plan["change"]["approved"] = approved or approve_elsewhere(w)
    w.t = Tasks(w.ms, w.plan, "M1")
    assert w.t.target().ok
    return w


def ask(w: World, quote: str, forged: str = "") -> Out:
    wt = w.build("T1", {"src/a.ts": "2\n", "src/a.test.ts": NEW_TEST})
    if forged:  # the builder writes the sentence it wants into its own checkout
        (wt / "changes" / SLUG).mkdir(parents=True)
        (wt / "changes" / SLUG / "delta.md").write_text(forged)
    (wt / TEST_EDIT_REQUEST).write_text(
        json.dumps({"test": "src/a.test.ts", "quote": quote, "block": "a"})
    )
    return w.t.finish("T1")


def test_a_quote_of_the_approved_delta_is_granted_though_the_base_lacks_it(tmp_path: Path) -> None:
    out = ask(world(tmp_path), f"req-1: {SAID}. [outcome-1]")
    assert out.ok, out.text


WORDS = "The system shall print `<open> of <all>` below the title."
REQUIREMENT = f"- req-2: {WORDS} [outcome-1] [constraint-2]"


@pytest.mark.parametrize(
    "quote",
    [
        "The system shall print `<open> of <all>` below the title.",
        "the system shall print `<open> of <all>` below the title",
        "req-2: The system shall print `<open> of <all>` below the title.",
        "The system shall print `<open> of <all>` below the title. [outcome-1] [constraint-2]",
        REQUIREMENT,
    ],
)
def test_a_requirement_is_quoted_with_or_without_its_id_and_marks(quote: str) -> None:
    assert issue_sentence(f"# Delta\n{REQUIREMENT}\n", quote)
    assert issue_sentence(f"# Delta\n{REQUIREMENT.replace('title.', 'title')}\n", quote)


@pytest.mark.parametrize(
    "quote",
    [
        "The system shall print `<open> of <all>` above the title.",  # another sentence
        "req-2: The system shall print `<open> of <all>` above the title. [outcome-1]",
        "The system shall print `<open> of <all>`",  # a part of it
        "shall print `<open> of <all>` below the title.",
        "The system shall print `<open> of <all>` below the title. It may print nothing.",
        "req-2:",
        "[outcome-1]",
        "req-2: [outcome-1]",
        "",
    ],
)
def test_a_wrong_sentence_is_refused_whatever_stands_around_it(quote: str) -> None:
    assert issue_sentence(f"# Delta\n{REQUIREMENT}\n", quote) == ""


def test_a_changed_requirement_is_quoted_by_its_new_text_only() -> None:
    delta = "- req-2: (was) Show the total. (now) Show the open count. [outcome-1, constraint-2]\n"
    assert issue_sentence(delta, "Show the open count.")
    assert issue_sentence(delta, "Show the total.") == ""
    assert issue_sentence(delta, "[outcome-1, constraint-2]") == ""


def test_the_id_of_a_requirement_states_no_guarantee() -> None:
    said = {"kind": "double-submit", "quote": "Show the saved note."}
    out = {"tests": [{"requirement": "x", "interaction": said}]}
    left = native.without_unstated_interactions(out, "- duplicate-check/R1: Show the saved note.\n")
    assert left["tests"] == []


def test_the_requirement_without_its_id_opens_the_test_it_changes(tmp_path: Path) -> None:
    out = ask(world(tmp_path), f"{SAID}.")
    assert out.ok, out.text


def test_a_sentence_only_the_builders_checkout_holds_is_refused(tmp_path: Path) -> None:
    w = world(tmp_path)
    out = ask(w, "the a value may be anything", forged="the a value may be anything\n")
    assert not out.ok and "is not a sentence of the issue or delta" in out.text, out.text


def test_an_unreadable_approval_stops_at_once_and_charges_no_attempt(tmp_path: Path) -> None:
    w = world(tmp_path, approved="f" * 40)
    out = ask(w, SAID)
    assert out.kind == "blocked" and "engine error: cannot read the approved" in out.text
    assert [r for r in ledger.read(w.main, SLUG) if r["t"] == "attempt"] == []


def test_the_engine_error_parks_the_build(tmp_path: Path) -> None:
    tasks = FakeTasks()
    rounds = ["T1 T2", ""]
    tasks.replies["runnable"] = lambda *a: Out(True, rounds.pop(0))

    def finish(t: str) -> Out:
        if t == "T2":
            return Out(False, "T2 blocked: engine error: cannot read the approved x", "blocked")
        tasks.recs.append({"t": "accepted", "M": "M1", "T": t})
        return Out(True, "done", "accepted")

    tasks.replies["finish"] = finish
    ms = {"id": "M1", "tasks": [{"id": "T1"}, {"id": "T2"}]}
    res = native.build_tasks(call("x", milestone=ms), env(FakeAgent(), tasks, tmp_path))
    assert res.output is not None and res.output["status"] == "none"


def test_the_same_refusal_twice_ends_the_tasks_retries(tmp_path: Path) -> None:
    tasks = FakeTasks({"runnable": Out(True, "T1")})
    n = iter(range(1, 9))
    tasks.replies["finish"] = lambda t: Out(
        False, f"T1 refused (retry {next(n)} of 3):\ntest edit refused: no such sentence", "refused"
    )
    agent = FakeAgent()
    native.build_tasks(call("x", milestone={"id": "M1", "tasks": [{"id": "T1"}]}),
                       env(agent, tasks, tmp_path))  # fmt: skip
    assert len(agent.calls) == 2


def test_readers_of_approved_documents_find_them_in_the_approval(tmp_path: Path) -> None:
    w = World(tmp_path)
    sha = approve_elsewhere(w)
    what, why = publish.what_why(w.ms, SLUG, None, approved=sha)
    assert what == ["- **Outcome:** it is fast"] and why == ["- **Problem:** slow"]
    (w.ms / "boards").mkdir()
    (w.ms / "boards/a.html").write_text("<p/>")
    assert [f.name for f in boards.board_files(w.ms, SLUG, approved=sha)] == ["a.html"]
    assert shots.wanted(w.ms, SLUG, ["t"], approved=sha) == ["t"]


def test_the_engine_error_stops_a_fix_round_too(tmp_path: Path) -> None:
    tasks = FakeTasks()
    text = "M1-gap1 blocked: engine error: cannot read the approved x"
    tasks.replies["finish"] = Out(False, text, "blocked")
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path)
    ms = {"id": "M1", "tasks": [{"id": "T1", "files": ["a"]}]}
    agent = FakeAgent()
    res = native.builder_fix(
        call("x", milestone=ms, kind="gap", log="req-1 fails"), env(agent, tasks, tmp_path)
    )
    assert res.output is not None and res.output["status"] == "exhausted"
    assert "engine error" in res.log and len(agent.calls) == 1
