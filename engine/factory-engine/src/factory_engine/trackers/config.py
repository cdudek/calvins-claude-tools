"""The `tracker:` block of .factory/factory.yaml.

    tracker:
      type: linear            # linear (default) | github | beads | beans
      team: ENG               # linear: team key
      api_key_env: LINEAR_API_KEY
      repo: owner/name        # github: defaults to the repository of the working directory
      owner: someone          # who may answer on the issue, checked by the answer command
      author: someone         # beans: the name written into `## Log` entries
      path: .                 # beads, beans: the directory holding .beads or .beans

Standard library only, so this reads just the one block, as a block mapping or an inline
`{type: linear, team: ENG}` mapping. Everything else in the file is not this module's business.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from factory_engine.settings import settings_file

from .port import TrackerError

TYPES: Final = ("linear", "github", "beads", "beans")
DEFAULT_KEY_ENV: Final = "LINEAR_API_KEY"
_FIELDS: Final = ("type", "team", "api_key_env", "repo", "owner", "author", "path")


class ConfigError(TrackerError):
    pass


@dataclass(frozen=True)
class TrackerConfig:
    type: str = "linear"
    team: str | None = None
    api_key_env: str = DEFAULT_KEY_ENV
    repo: str | None = None
    owner: str | None = None
    author: str | None = None
    path: str | None = None


def _scalar(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return re.sub(r"\s+#.*$", "", text).strip()


def _pair(entry: str) -> tuple[str, str]:
    key, sep, value = entry.partition(":")
    if not sep or not key.strip() or " " in key.strip():
        raise ConfigError(f"tracker: cannot read `{entry.strip()}`, expected `key: value`")
    return key.strip(), _scalar(value)


def _block(text: str) -> dict[str, str] | None:
    lines = text.splitlines()
    for n, line in enumerate(lines):
        match = re.match(r"^tracker:(.*)$", line)
        if match is None:
            continue
        rest = _scalar(match.group(1))
        if rest.startswith("{"):
            if not rest.endswith("}"):
                raise ConfigError("tracker: an inline mapping must close on the same line")
            inner = rest[1:-1].strip()
            return dict(_pair(p) for p in inner.split(",")) if inner else {}
        if rest:
            raise ConfigError(
                "tracker: expected a mapping such as `{type: linear}` or an indented block"
            )
        found: dict[str, str] = {}
        for body in lines[n + 1 :]:
            if body.strip() == "" or body.lstrip().startswith("#"):
                continue
            if not body[0].isspace():
                break
            key, value = _pair(body)
            found[key] = value
        return found
    return None


def parse_tracker_config(text: str) -> TrackerConfig:
    """No `tracker:` block means the default, Linear."""
    raw = _block(text)
    if raw is None:
        return TrackerConfig()
    unknown = sorted(set(raw) - set(_FIELDS))
    if unknown:
        raise ConfigError(
            f"tracker: unknown key {', '.join(unknown)} (known: {', '.join(_FIELDS)})"
        )
    kind = raw.get("type", "linear")
    if kind not in TYPES:
        raise ConfigError(f"tracker.type must be one of {', '.join(TYPES)}, got `{kind}`")
    return TrackerConfig(
        type=kind,
        team=raw.get("team") or None,
        api_key_env=raw.get("api_key_env") or DEFAULT_KEY_ENV,
        repo=raw.get("repo") or None,
        owner=raw.get("owner") or None,
        author=raw.get("author") or None,
        path=raw.get("path") or None,
    )


def load_tracker_config(repo_root: Path) -> TrackerConfig:
    """Reads <repo_root>/.factory/factory.yaml; a missing file means the default."""
    file = settings_file(repo_root)
    if not file.exists():
        return TrackerConfig()
    return parse_tracker_config(file.read_text(encoding="utf-8"))
