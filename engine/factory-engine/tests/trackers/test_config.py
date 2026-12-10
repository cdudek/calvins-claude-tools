from __future__ import annotations

from pathlib import Path

import pytest

from factory_engine.trackers.config import (
    ConfigError,
    TrackerConfig,
    load_tracker_config,
    parse_tracker_config,
)


def test_default_is_linear_when_there_is_no_block() -> None:
    assert parse_tracker_config("roles:\n  builder: {kind: claude}\n") == TrackerConfig()
    assert TrackerConfig().type == "linear"
    assert TrackerConfig().api_key_env == "LINEAR_API_KEY"


def test_block_mapping_with_comments_and_quotes() -> None:
    text = """\
version: 2
tracker:
  type: linear   # the default
  team: "ENG"

  # the variable, not the key
  api_key_env: MY_LINEAR_KEY
roles:
  builder: {kind: claude}
"""
    cfg = parse_tracker_config(text)
    assert (cfg.type, cfg.team, cfg.api_key_env) == ("linear", "ENG", "MY_LINEAR_KEY")


def test_inline_mapping() -> None:
    cfg = parse_tracker_config("tracker: {type: github, repo: acme/widgets, owner: jo}\n")
    assert (cfg.type, cfg.repo, cfg.owner) == ("github", "acme/widgets", "jo")


@pytest.mark.parametrize("kind", ["beads", "beans"])
def test_local_types(kind: str) -> None:
    cfg = parse_tracker_config(f"tracker:\n  type: {kind}\n  path: work\n")
    assert (cfg.type, cfg.path) == (kind, "work")


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("tracker:\n  type: jira\n", "must be one of"),
        ("tracker:\n  tpye: linear\n", "unknown key tpye"),
        ("tracker: linear\n", "expected a mapping"),
        ("tracker:\n  - linear\n", "expected `key: value`"),
        ("tracker: {type: linear\n", "must close"),
    ],
)
def test_bad_config_is_a_clear_error(text: str, fragment: str) -> None:
    with pytest.raises(ConfigError, match=fragment):
        parse_tracker_config(text)


def test_load_reads_the_repo_file_and_defaults_without_one(tmp_path: Path) -> None:
    assert load_tracker_config(tmp_path) == TrackerConfig()
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "factory.yaml").write_text("tracker:\n  type: beans\n")
    assert load_tracker_config(tmp_path).type == "beans"
