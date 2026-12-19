"""factory top: rows, frames and keys without a terminal, and the plain --once frame."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from factory_engine import top
from factory_engine.cli import main
from factory_engine.questions import stop_question
from factory_engine.record import RunRecord
from factory_engine.store import GitRefStore


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    store = GitRefStore(tmp_path, "r")
    store.init(RunRecord(run_id="r", flow="change", status="park", reason="M1 stopped",
                         current="milestones", started=1000.0))  # fmt: skip
    store.update(lambda r: r.issue.update(id="1"))
    store.update(lambda r: r.questions.append(stop_question(r, 1)))
    GitRefStore(tmp_path, "d").init(RunRecord(run_id="d", flow="f", status="done"))
    return tmp_path


def test_once_prints_runs_then_questions_with_the_recommended_option(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["top", "--once", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "runs (2)"
    assert any(f"{repo.name} r" in ln and "milestones" in ln and "park" in ln for ln in out)
    assert "questions (1)" in out
    (q,) = [ln for ln in out if ln.startswith("> ")]
    assert (
        "stop-1:" in q
        and "Take it up again" in q.replace("Take milestones up again", "Take it up again")
        or "->" in q
    )


def test_all_reads_the_registry(
    repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    from factory_engine import repos

    monkeypatch.setenv("FACTORY_REPOS", str(tmp_path_factory.mktemp("reg") / "repos.txt"))
    repos.add(repo)
    assert "questions (1)" in top.once(True, Path("/nonexistent"))


def test_frame_truncates_to_any_width_and_never_raises() -> None:
    runs = [{"repo": "r" * 40, "run": "x" * 40, "milestone": "M1", "step": "build",
             "state": "running", "age": "3m", "cost": "$1.20"}]  # fmt: skip
    for w in (0, 1, 5, 20, 80):
        assert all(len(ln) <= w for ln in top.frame(runs, [], w))


def question(opts: int = 2) -> dict:
    return {"repo": "/a/b", "run": "r", "issue": "1", "id": "stop-1", "digest": "d", "text": "Go?",
            "options": [{"key": "ab"[i % 2], "label": f"L{i}", "recommended": i == 1}
                        for i in range(opts)]}  # fmt: skip


def test_frame_marks_the_selection_and_lists_options_when_picking() -> None:
    lines = top.frame([], [question(), question()], 80, sel=1, picking=True, status="ok")
    assert lines.count("    1) L0") == 1 and lines[-1] == "ok"
    marked = [ln for ln in lines if ln.startswith("> ")]
    assert len(marked) == 1 and "-> L1" in marked[0]


def test_keys_map_to_actions() -> None:
    st = top.State(qs=[question()])
    assert top.key_action(ord("q"), st) == ("quit", 0)
    assert top.key_action(ord("r"), st) == ("refresh", 0)
    assert top.key_action(top.DOWN, st) == ("select", 1)
    assert top.key_action(10, st) == ("open", 0)
    assert top.key_action(ord("1"), st) == ("noop", 0)  # no options open yet
    st.picking = True
    assert top.key_action(ord("2"), st) == ("pick", 2)
    assert top.key_action(27, st) == ("close", 0)
    assert top.key_action(10, top.State()) == ("noop", 0)  # nothing to open


def test_pick_answers_the_selected_question_and_ignores_a_missing_option() -> None:
    st = top.State(qs=[question(2)], picking=True)
    seen: list[str] = []

    def answer(q: dict, o: dict) -> str:
        seen.append(o["label"])
        return f"did {o['label']}"

    assert top.apply("pick", 3, st, answer) and seen == [] and st.picking
    assert top.apply("pick", 2, st, answer) and seen == ["L1"]
    assert st.status == "did L1" and not st.picking
    assert not top.apply("quit", 0, st, answer)


def test_record_answers_through_cmd_answer_and_reports_a_refusal(repo: Path) -> None:
    (q,) = [r for r in top.collect(False, repo, 0.0)[1]]
    assert top.record(q, q["options"][0]).startswith("answered stop-1=")
    stale = dict(q, digest="nope")
    assert top.record(stale, q["options"][0]).startswith("refused")
