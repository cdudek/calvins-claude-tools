from pathlib import Path

from factory_engine.tasks import hand_back_cmds

TESTS = {
    "triggers": [
        {"paths": ["src/ui/**"], "run": "pnpm exec playwright test e2e/visual.spec.ts", "why": "x"}
    ]
}


def test_a_trigger_waits_for_the_test_file_a_later_task_writes(tmp_path: Path) -> None:
    # nymphes run 8: T18 (M1) touched src/ui, the trigger ran a spec T29 (M13) writes
    planned = {"e2e/visual.spec.ts"}
    assert hand_back_cmds(TESTS, tmp_path, ["src/ui/a.ts"], planned) == []
    (tmp_path / "e2e").mkdir()
    (tmp_path / "e2e" / "visual.spec.ts").write_text("")
    assert hand_back_cmds(TESTS, tmp_path, ["src/ui/a.ts"], planned) == [
        "pnpm exec playwright test e2e/visual.spec.ts"
    ]


def test_a_missing_file_no_task_writes_still_runs_and_fails_loudly(tmp_path: Path) -> None:
    assert hand_back_cmds(TESTS, tmp_path, ["src/ui/a.ts"], set()) == [
        "pnpm exec playwright test e2e/visual.spec.ts"
    ]
