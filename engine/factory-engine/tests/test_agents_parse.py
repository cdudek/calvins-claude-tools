from __future__ import annotations

from pathlib import Path

from factory_engine.agents.claude import build_argv as claude_argv
from factory_engine.agents.codex import build_argv as codex_argv
from factory_engine.agents.parse import (
    extract_envelope,
    parse_claude_stream,
    parse_codex_stream,
)
from factory_engine.config import Role

FIX = Path(__file__).parent / "fixtures"


def test_claude_stream_ok() -> None:
    run = parse_claude_stream((FIX / "claude-ok.jsonl").read_text())
    assert run.error is None
    assert run.session == "3f1c2a9e-0000-4000-8000-000000000001"
    assert run.model == "claude-sonnet-5-5"
    assert run.cost == 0.0123
    assert run.tokens == 40 + 16 + 100 + 200
    assert extract_envelope(run.text) == ({"verdict": "passed", "requirements": []}, None)


def test_claude_error_result_gives_no_text_even_when_an_envelope_was_streamed() -> None:
    run = parse_claude_stream((FIX / "claude-error.jsonl").read_text())
    assert run.text == ""
    assert run.error and "error_max_turns" in run.error
    assert run.session == "3f1c2a9e-0000-4000-8000-000000000002"
    assert run.cost == 0.5


def test_claude_stream_without_a_result_event_is_an_error() -> None:
    assert parse_claude_stream("not json\n{}\n").error


def test_codex_stream_ok() -> None:
    run = parse_codex_stream((FIX / "codex-ok.jsonl").read_text())
    assert run.error is None
    assert run.session == "0199a213-81c0-7800-8aa1-bbab2a035a53"
    assert run.tokens == 1290
    assert extract_envelope(run.text)[0] == {"outcome": "done", "commits": ["abc123"]}


def test_codex_stream_error() -> None:
    run = parse_codex_stream((FIX / "codex-error.jsonl").read_text())
    assert run.error and "disconnected" in run.error and run.text == ""
    assert run.session == "0199a213-81c0-7800-8aa1-bbab2a035a54"


def test_envelope_uses_the_last_one_and_refuses_plain_text() -> None:
    text = 'first <result>{"a": 1}</result> then <result>{"a": 2}</result>'
    assert extract_envelope(text)[0] == {"a": 2}
    assert extract_envelope("verdict: passed")[0] is None
    assert extract_envelope("<result>not json</result>")[0] is None
    assert extract_envelope("<result>[1]</result>")[0] is None


def test_claude_argv() -> None:
    argv = claude_argv(Role(model="m", effort="high"), Path("/p/s.json"), resume="sid")
    assert argv[:5] == ["claude", "-p", "--output-format", "stream-json", "--verbose"]
    assert argv[argv.index("--settings") + 1] == "/p/s.json"
    assert argv[argv.index("--permission-mode") + 1] == "default"
    assert argv[argv.index("--resume") + 1] == "sid"
    assert "--model" in argv and "--effort" in argv
    assert "--resume" not in claude_argv(Role(), Path("/p/s.json"))


def test_codex_argv() -> None:
    argv = codex_argv(Role(kind="codex", model="m"), Path("/w"), sandbox="workspace-write")
    assert argv[:3] == ["codex", "exec", "--json"]
    assert argv[argv.index("--sandbox") + 1] == "workspace-write"
    assert argv[-1] == "-"
    resumed = codex_argv(Role(kind="codex"), Path("/w"), sandbox="read-only", resume="tid")
    assert resumed[:4] == ["codex", "exec", "resume", "tid"] and "--sandbox" not in resumed
    assert 'sandbox_mode="read-only"' in resumed
