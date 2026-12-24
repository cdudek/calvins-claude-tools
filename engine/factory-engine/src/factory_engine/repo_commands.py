"""The commands a repo already has, read from its own files (never from a stack the engine knows).

Two readers share this: the release gate finds the repo's full e2e command here, and the CI
bootstrap derives its jobs from the same sources. The sources are `.factory/factory.yaml`
(`checks:`, `e2e:`), `package.json` scripts, `Cargo.toml` and `pyproject.toml`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from factory_engine.settings import settings_file

# package.json scripts the full e2e run may be, in the order they are tried; `e2e:smoke` is CI's
E2E_SCRIPTS = ("e2e", "test:e2e", "playwright")
_E2E = re.compile(r"e2e|playwright", re.I)
_LOCKS = (
    ("pnpm-lock.yaml", "pnpm"),
    ("yarn.lock", "yarn"),
    ("bun.lock", "bun"),
    ("bun.lockb", "bun"),
    ("package-lock.json", "npm"),
)


def settings(repo: Path) -> dict[str, Any]:
    file = settings_file(repo)
    try:
        doc = yaml.safe_load(file.read_text()) if file.is_file() else None
    except (OSError, yaml.YAMLError):
        return {}
    return doc if isinstance(doc, dict) else {}


def configured_checks(repo: Path) -> list[str]:
    """The commands of factory.yaml's `checks:` (the implicit `scripts/ci-local` is not one)."""
    raw = settings(repo).get("checks")
    return [
        c["command"].strip()
        for c in (raw if isinstance(raw, list) else [])
        if isinstance(c, dict) and isinstance(c.get("command"), str) and c["command"].strip()
    ]


def package_scripts(repo: Path) -> dict[str, str]:
    try:
        data = json.loads((repo / "package.json").read_text())
    except (OSError, ValueError):
        return {}
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in scripts.items()} if isinstance(scripts, dict) else {}


def has_lockfile(repo: Path) -> bool:
    return any((repo / lock).is_file() for lock, _ in _LOCKS)


def package_manager(repo: Path) -> str | None:
    """pnpm, yarn, bun or npm for a repo with a package.json, by its lockfile (else the
    `packageManager` field, else npm)."""
    if not (repo / "package.json").is_file():
        return None
    for lock, name in _LOCKS:
        if (repo / lock).is_file():
            return name
    try:
        field = json.loads((repo / "package.json").read_text()).get("packageManager")
    except (OSError, ValueError, AttributeError):
        field = None
    return field.split("@")[0] if isinstance(field, str) and field else "npm"


def script_command(repo: Path, script: str) -> str:
    return f"{package_manager(repo) or 'npm'} run {script}"


def e2e_command(repo: Path) -> str | None:
    """The command that runs the repo's whole e2e suite: factory.yaml's `e2e:`, else a
    `checks:` command that names e2e or playwright (a smoke subset is not the suite), else the
    first package script of `E2E_SCRIPTS`."""
    explicit = settings(repo).get("e2e")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    for cmd in configured_checks(repo):
        if _E2E.search(cmd) and "smoke" not in cmd.lower():
            return cmd
    scripts = package_scripts(repo)
    name = next((s for s in E2E_SCRIPTS if s in scripts), None)
    return script_command(repo, name) if name else None


def runs_e2e(cmd: str) -> bool:
    return bool(_E2E.search(cmd))


# A script or check body that runs a browser: `playwright test`, `cypress run`, `wdio`, or vitest
# (any: its tests may launch Chromium, which a body cannot tell). The script's name is never read
# (`db:seed:e2e` seeds a database).
# vitest only as a command word (not `tsconfig.vitest.json`), and never its watch or UI mode
_VITEST = r"(?<![\w./@-])vitest(?=\s|$)(?![^&|;]*\s(?:--ui|--watch|watch)\b)"
_BROWSER_RUN = re.compile(rf"\b(playwright test|cypress run|wdio)\b|{_VITEST}", re.I)
_RUNNER_PREFIXES = ("", "npx ", "bunx ", "pnpm ", "pnpm exec ", "yarn ", "yarn exec ")


def browser_test_commands(repo: Path) -> list[str]:
    """The commands that launch a browser, read from the repo's own declarations (factory.yaml's
    `e2e:` and `checks:`, `package.json` scripts): a builder runs only these outside the OS sandbox,
    because Chromium cannot start inside it. `pnpm run x`, `pnpm x` and the runner itself
    (`npx playwright test`) each get a form; nothing else is added."""
    found: list[str] = []
    explicit = settings(repo).get("e2e")
    if isinstance(explicit, str) and explicit.strip():
        found.append(explicit.strip())
    found += [c for c in configured_checks(repo) if _BROWSER_RUN.search(c)]
    pm = package_manager(repo)
    for name, body in package_scripts(repo).items():
        if _BROWSER_RUN.search(body):
            found += [
                script_command(repo, name),
                *([f"{pm} {name}"] if pm in ("pnpm", "yarn") else []),
            ]
    for text in [*found, *package_scripts(repo).values()]:
        if m := re.search(rf"\b(playwright test|cypress run)\b|{_VITEST}", text):
            run = m[1] or "vitest run"  # never watch mode
            found += [f"{pre}{run}" for pre in _RUNNER_PREFIXES]
    return list(dict.fromkeys(c for c in found if not re.search(r"[&|;<>$`()\n]", c)))
