from __future__ import annotations

from pathlib import Path

import pytest

from factory_engine.trackers import (
    BeadsTracker,
    BeansTracker,
    ConfigError,
    GitHubTracker,
    LinearTracker,
    MissingKeyError,
    TrackerConfig,
    create_tracker,
)


def test_default_config_without_a_key_fails_loudly_instead_of_falling_back() -> None:
    with pytest.raises(MissingKeyError, match="LINEAR_API_KEY"):
        create_tracker(TrackerConfig(team="ENG"), env={})


def test_linear_needs_a_team() -> None:
    with pytest.raises(ConfigError, match="tracker.team"):
        create_tracker(TrackerConfig(), env={"LINEAR_API_KEY": "k"})


@pytest.mark.parametrize(
    "kind, expected",
    [
        ("linear", LinearTracker),
        ("github", GitHubTracker),
        ("beads", BeadsTracker),
        ("beans", BeansTracker),
    ],
)
def test_each_type_builds_its_adapter(kind: str, expected: type, tmp_path: Path) -> None:
    config = TrackerConfig(type=kind, team="ENG", api_key_env="K")
    assert isinstance(create_tracker(config, tmp_path, env={"K": "secret"}), expected)
