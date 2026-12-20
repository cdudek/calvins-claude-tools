"""Tracker port and adapters for the factory engine."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ._cli import SubprocessRunner
from .beads import BeadsTracker
from .beans import BeansTracker
from .config import ConfigError, TrackerConfig, load_tracker_config, parse_tracker_config
from .fake import FakeTracker
from .github import GitHubTracker
from .linear import LinearTracker, MissingKeyError
from .port import (
    STATES,
    ClaimError,
    Comment,
    Issue,
    IssueNotFound,
    State,
    Tracker,
    TrackerError,
    stamped,
)


def create_tracker(
    config: TrackerConfig, root: Path | None = None, env: Mapping[str, str] | None = None
) -> Tracker:
    """The adapter `config` names. Never falls back to another tracker: a Linear config
    without its key raises MissingKeyError with the one-line fix."""
    cwd = str((root or Path.cwd()) / (config.path or "."))
    match config.type:
        case "linear":
            if not config.team:
                raise ConfigError("tracker.team is required for type linear (the team key)")
            return stamped(LinearTracker(config.team, config.api_key_env, env=env))
        case "github":
            return stamped(GitHubTracker(SubprocessRunner(cwd=cwd), repo=config.repo))
        case "beads":
            return stamped(BeadsTracker(SubprocessRunner(cwd=cwd)))
        case "beans":
            return stamped(BeansTracker(SubprocessRunner(cwd=cwd), author=config.author))
        case other:  # parse_tracker_config rejects this; a hand-built config can still reach it
            raise ConfigError(f"unknown tracker type `{other}`")


__all__ = [
    "STATES",
    "BeadsTracker",
    "BeansTracker",
    "ClaimError",
    "Comment",
    "ConfigError",
    "FakeTracker",
    "GitHubTracker",
    "Issue",
    "IssueNotFound",
    "LinearTracker",
    "MissingKeyError",
    "State",
    "Tracker",
    "TrackerConfig",
    "TrackerError",
    "create_tracker",
    "load_tracker_config",
    "parse_tracker_config",
]
