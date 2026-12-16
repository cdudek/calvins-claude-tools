"""req-9: the state chart from the hidden tests' transitions, and the sampling hints."""

from __future__ import annotations

from pathlib import Path

from factory_engine import light
from factory_engine.stepkit import publish, statechart
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.kit import Kit

TR = lambda a, b, c: {"transition": {"from": a, "action": b, "to": c}}  # noqa: E731


def make(tmp_path: Path, answer: dict, tests: list[dict]) -> list[Path]:  # type: ignore[type-arg]
    dest = tmp_path / "store"
    base = {"requirement": "r", "surface": "browser", "covers": ["ac-1"], "code": "pass"}
    light.write_hidden(dest, ["s"], [{**base, **t} for t in tests])
    statechart.write_states(dest / "tests", answer)
    return sorted((dest / "tests").glob("test-*.py"))


def test_a_test_file_carries_its_transition_and_nothing_else_changes() -> None:
    t = {"requirement": "r", "surface": "http", "covers": [], "code": "x = 1"}
    assert "transition" not in light.render_test(t)
    got = light.render_test({**t, **TR("empty", "add | item", "list")})
    assert "# transition: empty | add / item | list\nx = 1" in got
    assert light.render_test({**t, "transition": {"from": "a"}}) == light.render_test(t)


def test_the_chart_and_the_hints_come_from_the_stored_transitions(tmp_path: Path) -> None:
    files = make(
        tmp_path,
        {"states": ["error", {"name": "done", "observedOnly": True}, "orphan"]},
        [
            TR("empty", "save", "list"),
            TR("list", "open", "detail"),
            TR("error", "retry", "list"),
            TR("orphan", "leave", "empty"),
        ],  # fmt: skip
    )
    lines, flags = statechart.section(files)
    assert lines[:2] == ["```mermaid", "stateDiagram-v2"] and lines[-1] == "```"
    assert '    state "empty" as s1' in lines and "    [*] --> s1" in lines
    assert "    s1 --> s2: save" in lines
    # error and orphan are the `from` of a test: that test puts the app there (a URL, data), so a
    # state entered that way is reachable; only a declared state no test starts from is not
    assert flags == [
        "state chart: detail has no tested way out",
        "state chart: done is unreachable from the default state",  # declared, no test starts there
    ]


def test_a_terminal_state_needs_no_way_out_and_no_transition_means_no_chart(tmp_path: Path) -> None:
    files = make(tmp_path, {"states": [{"name": "saved", "observedOnly": True}]},
                 [TR("empty", "save", "saved")])  # fmt: skip
    assert statechart.section(files)[1] == []
    assert statechart.section(make(tmp_path / "b", {}, [{}])) == ([], [])


def test_the_default_is_the_writers_and_a_declared_state_without_edges_is_flagged(
    tmp_path: Path,
) -> None:
    edges = [TR("list", "open", "detail"), TR("detail", "back", "list"), TR("home", "go", "list")]
    files = make(tmp_path, {"states": ["error"], "defaultState": "home"}, edges)
    lines, flags = statechart.section(files)
    assert "    [*] --> s3" in lines  # home, not whichever `from` the tests list first
    assert flags == ["state chart: error has no tested way out",
                     "state chart: error is unreachable from the default state"]  # fmt: skip
    # no explicit default: the state nothing leads into, not the first test's `from`
    guess = statechart.analyze([("list", "open", "detail"), ("home", "go", "list")], [], [])
    assert guess["default"] == "home"


def test_an_action_that_leads_back_to_the_same_state_is_no_way_out(tmp_path: Path) -> None:
    files = make(tmp_path, {}, [TR("empty", "save", "list"), TR("error", "retry", "error"),
                                TR("empty", "fail", "error")])  # fmt: skip
    assert statechart.section(files)[1] == [
        "state chart: list has no tested way out",
        "state chart: error has no tested way out",
    ]


def test_only_a_test_an_acceptance_item_justifies_draws_an_edge(tmp_path: Path) -> None:
    files = make(
        tmp_path, {}, [TR("empty", "save", "list"), {**TR("list", "open", "detail"), "covers": []}]
    )
    lines, flags = statechart.section(files)
    assert "detail" not in "\n".join(lines) and flags == ["state chart: list has no tested way out"]


def test_an_end_state_the_writer_marks_terminal_is_not_flagged(tmp_path: Path) -> None:
    edges = [TR("list", "sign", "saved"), TR("list", "open", "detail")]
    marked = make(tmp_path / "a", {"states": [{"name": "saved", "terminal": True}]}, edges)
    assert statechart.section(marked)[1] == ["state chart: detail has no tested way out"]
    plain = make(tmp_path / "b", {"states": ["saved"]}, edges)  # not marked: still a hint
    assert "state chart: saved has no tested way out" in statechart.section(plain)[1]


def test_the_pr_body_puts_the_chart_under_ui_states_and_the_flags_never_set_the_sample_label(
    tmp_path: Path,
) -> None:
    files = make(tmp_path, {}, [TR("empty", "save", "list")])
    lines, flags = statechart.section(files)
    kit = Kit(cwd=tmp_path, shell=None, change=FakeChange(tests=files))  # type: ignore[arg-type]
    assert statechart.section(kit.change.hidden_tests()) == (lines, flags)
    body = publish.pr_body("x", ui=lines, flagged=flags)
    assert "## UI states\n```mermaid" in body
    assert "- **Flagged for sampling:** state chart: list has no tested way out" in body
