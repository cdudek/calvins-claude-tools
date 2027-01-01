"""Every app repo the factory works in gets CI and a protected default branch (2.14).

`ensure` runs at `factory init`, `factory plan` and `factory go`. It never blocks and never
raises: a missing piece is reported, then fixed where it can be fixed without the owner.

* **No CI workflow on the default branch:** the engine writes `.github/workflows/ci.yml` and a
  tag-only `.releaserc.json` and opens them as their OWN small PR, never as a task of the
  change. Why: `.github/*` is the `ci` path category (tier high) and a workflow is always an
  `ask` selection in ci_paths, so a first task would lift the whole change above the tier its
  plan was approved at (it would park at release-pr) and could never auto-merge; and the
  ruleset below needs check names that already exist on the default branch, which only a
  merged workflow gives.
* **No protection on the default branch:** once a workflow run has finished on it, a ruleset is
  created (PR required, squash only, the CI jobs required, no deletion, no force-push). A
  repo that refuses rulesets gets classic branch protection plus squash-only repo settings; if
  both are refused (a private repo on a free plan) that is reported and nothing else is tried.

The jobs come from the repo's own files (`repo_commands`), never from a stack the engine knows:
factory.yaml `checks:` first, package.json scripts, Cargo.toml and pyproject.toml for what the
checks leave open. shortcut: only manifests at the repo root are read; a nested workspace needs
a hand-written workflow, and so does a repo whose CI already exists (it is never rewritten).

**Local CI (2.17):** factory.yaml `ci: local` (or `ci: {local: <command>}`), or GitHub Actions
turned off on the repo, means CI runs on this machine: `ensure` sets nothing up (a ruleset would
require checks that never report), and `release-pr` runs the command itself.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from factory_engine import repo_commands
from factory_engine.config import load_auto_merge
from factory_engine.settings import settings_file
from factory_engine.stepkit.kit import RealShell, Shell

WORKFLOW = ".github/workflows/ci.yml"
RELEASERC = ".releaserc.json"
BRANCH = "factory/ci-bootstrap"
TITLE = "ci: add CI workflow and tag-only semantic-release"
RULESET = "factory: default branch"
JOBS = ("format", "lint", "unit", "build", "e2e-smoke")  # chained with `needs`, cheapest first
# semantic-release 26 and its plugins need Node 26 (the reference repo pins it for this reason)
RELEASE_NODE = "26"
LOCAL_CI = "scripts/ci-local --ci"  # what the Actions jobs ran, one `--check` each


def local_ci(sh: Shell, repo: Path) -> str:
    """The command that is the repo's CI when it runs on this machine, else "" (GitHub's CI).
    factory.yaml `ci: local` or `ci: {local: <command>}` says so; so does GitHub Actions turned
    off on the repo, since no check would ever report there."""
    file = settings_file(repo)
    try:
        doc = yaml.safe_load(file.read_text()) if file.is_file() else None
    except yaml.YAMLError:
        doc = None
    ci = doc.get("ci") if isinstance(doc, dict) else None
    if isinstance(ci, dict) and str(ci.get("local") or "").strip():
        return str(ci["local"]).strip()
    if ci == "local":
        return LOCAL_CI
    rc, out = sh.run(["gh", "api", "repos/{owner}/{repo}/actions/permissions"], repo)
    info = _json(out) if rc == 0 else None
    return LOCAL_CI if isinstance(info, dict) and info.get("enabled") is False else ""


# what a command does, by its words: the first match wins
_KINDS = (
    ("e2e-smoke", re.compile(r"e2e|playwright|cypress", re.I)),
    ("format", re.compile(r"format|\bfmt\b|prettier", re.I)),
    ("lint", re.compile(r"lint|clippy|\btsc\b|typecheck|mypy|ruff check|pyright|eslint", re.I)),
    ("build", re.compile(r"\bbuild\b", re.I)),
)
_JS_SCRIPTS = {  # job -> the package scripts that fill it, in order of preference
    "format": ("format:check", "fmt:check", "check:format", "prettier:check"),
    "lint": ("lint",),
    "unit": ("test",),
    "build": ("build",),
}
_TYPECHECK = ("typecheck", "type-check", "check:types", "tsc")
_E2E_SMOKE = ("e2e:smoke", "test:e2e:smoke", "smoke", "e2e", "test:e2e", "playwright")
_EXEC = {"pnpm": "pnpm exec", "npm": "npx", "yarn": "yarn", "bun": "bunx"}
_INSTALL = {
    "pnpm": "pnpm install --frozen-lockfile",
    "npm": "npm ci",
    "yarn": "yarn install --frozen-lockfile",
    "bun": "bun install --frozen-lockfile",
}


def kind_of(command: str) -> str:
    """The job a command belongs to; anything that is not format, lint, build or e2e is a test."""
    return next((job for job, rx in _KINDS if rx.search(command)), "unit")


def _toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def job_commands(root: Path, checks: list[str]) -> dict[str, list[str]]:
    """The command list of each job: factory.yaml `checks:` win for the job they belong to, the
    package scripts, Cargo.toml and pyproject.toml fill the rest."""
    jobs: dict[str, list[str]] = {j: [] for j in JOBS}
    for cmd in checks:
        if "ci-local" not in cmd:  # the repo's own aggregate gate is not one job's command
            jobs[kind_of(cmd)].append(cmd)
    derived: dict[str, list[str]] = {j: [] for j in JOBS}
    pm = repo_commands.package_manager(root)
    if pm:
        scripts = repo_commands.package_scripts(root)
        for job, names in _JS_SCRIPTS.items():
            name = next((n for n in names if n in scripts), None)
            if name and "no test specified" not in scripts[name]:
                derived[job].append(repo_commands.script_command(root, name))
        tc = next((n for n in _TYPECHECK if n in scripts), None)
        if tc:
            derived["lint"].append(repo_commands.script_command(root, tc))
        elif (root / "tsconfig.json").is_file():
            derived["lint"].append(f"{_EXEC[pm]} tsc --noEmit")
        smoke = next((n for n in _E2E_SMOKE if n in scripts), None)
        if smoke:
            derived["e2e-smoke"].append(repo_commands.script_command(root, smoke))
    if (root / "Cargo.toml").is_file():
        derived["format"].append("cargo fmt --all --check")
        derived["lint"].append("cargo clippy --workspace --all-targets -- -D warnings")
        derived["unit"].append("cargo test --workspace")
        derived["build"].append("cargo build --workspace")
    py = _toml(root / "pyproject.toml")
    if py:
        tool = py.get("tool") or {}
        if "ruff" in tool:
            derived["format"].append("uv run ruff format --check .")
            derived["lint"].append("uv run ruff check .")
        if "mypy" in tool:
            derived["lint"].append("uv run mypy .")
        if "pytest" in tool or (root / "tests").is_dir():
            derived["unit"].append("uv run pytest")
    for job in JOBS:
        if not jobs[job]:
            jobs[job] = derived[job]
    return {j: c for j, c in jobs.items() if c}


def _setup_steps(root: Path, job: str) -> list[str]:
    """The checkout and toolchain steps every job starts with, for each stack the root holds."""
    s = ["      - uses: actions/checkout@v4"]
    pm = repo_commands.package_manager(root)
    if pm:
        locked = repo_commands.has_lockfile(root)
        if pm == "pnpm":
            has_field = "packageManager" in (root / "package.json").read_text()
            s += ["      - uses: pnpm/action-setup@v4"]
            if not has_field:
                s += ["        with:", "          version: 10"]
        if pm == "bun":
            s += ["      - uses: oven-sh/setup-bun@v2"]
        node = (
            "          node-version-file: .nvmrc"
            if (root / ".nvmrc").is_file()
            else "          node-version-file: .node-version"
            if (root / ".node-version").is_file()
            else '          node-version: "lts/*"'
        )
        s += ["      - uses: actions/setup-node@v4", "        with:", node]
        if locked and pm != "bun":
            s += [f"          cache: {pm}"]
        s += [f"      - run: {_INSTALL[pm] if locked else pm + ' install'}"]
    if (root / "Cargo.toml").is_file():
        s += [
            "      - uses: dtolnay/rust-toolchain@stable",
            "        with:",
            "          components: rustfmt, clippy",
            "      - uses: Swatinem/rust-cache@v2",
        ]
    if (root / "pyproject.toml").is_file():
        sync = "uv sync --frozen" if (root / "uv.lock").is_file() else "uv sync"
        s += ["      - uses: astral-sh/setup-uv@v5", f"      - run: {sync}"]
    if job == "e2e-smoke" and pm and "playwright" in (root / "package.json").read_text():
        ex = _EXEC[pm]
        s += [
            "      - id: pw",
            f"        run: echo \"version=$({ex} playwright --version | awk '{{print $2}}')\""
            ' >> "$GITHUB_OUTPUT"',
            "      - uses: actions/cache@v4",
            "        id: pw-cache",
            "        with:",
            "          path: ~/.cache/ms-playwright",
            "          key: playwright-${{ runner.os }}-${{ steps.pw.outputs.version }}",
            "      - if: steps.pw-cache.outputs.cache-hit != 'true'",
            f"        run: {ex} playwright install --with-deps chromium",
            "      - if: steps.pw-cache.outputs.cache-hit == 'true'",
            f"        run: {ex} playwright install-deps chromium",
        ]
    return s


def workflow_text(root: Path, checks: list[str], default: str = "main") -> str:
    """The CI workflow: pr-title, then each job that has commands, every one `needs` the one
    before it. Ubuntu only; a push to the default branch is never cancelled, a PR run is."""
    commands = job_commands(root, checks)
    out = [
        "# Written by `factory` (ci_bootstrap). Jobs are chained, cheapest first; a push to the",
        "# default branch releases with semantic-release, tag only: nothing is committed back, so",
        "# branch protection can require pull requests. The version lives in the git tag; version",
        "# fields in manifests are placeholders. Stamp them at build time from",
        "# `git describe --tags --abbrev=0 --match 'v*'`.",
        "name: CI",
        "",
        "on:",
        "  pull_request:",
        "    types: [opened, edited, synchronize, reopened]",
        "  push:",
        f"    branches: [{default}]",
        "",
        "concurrency:",
        "  group: ci-${{ github.workflow }}-${{ github.ref }}",
        "  # a push to the default branch carries a release, so only PR runs are cancelled",
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
        "",
        "permissions:",
        "  contents: read",
        "",
        "jobs:",
        "  pr-title:",
        "    runs-on: ubuntu-latest",
        "    timeout-minutes: 2",
        "    permissions:",
        "      pull-requests: read",
        "    steps:",
        "      - if: github.event_name == 'pull_request'",
        "        uses: amannn/action-semantic-pull-request@v5",
        "        env:",
        "          GITHUB_TOKEN: ${{ github.token }}",
    ]
    prev, last = "pr-title", "pr-title"
    for job in JOBS:
        if job not in commands:
            continue
        out += [
            "",
            f"  {job}:",
            f"    needs: {prev}",
            "    runs-on: ubuntu-latest",
            "    timeout-minutes: 20",
            "    steps:",
            *_setup_steps(root, job),
            *(f"      - run: {json.dumps(c)}" for c in commands[job]),
        ]
        prev = last = job
    out += [
        "",
        "  release:",
        f"    needs: {last}",
        "    if: github.event_name == 'push'",
        "    runs-on: ubuntu-latest",
        "    timeout-minutes: 15",
        "    permissions:",
        "      contents: write",
        "    steps:",
        "      - uses: actions/checkout@v4",
        "        with:",
        "          fetch-depth: 0",
        "          persist-credentials: false",
        "      - uses: actions/setup-node@v4",
        "        with:",
        f'          node-version: "{RELEASE_NODE}"',
        "      - run: npx --yes semantic-release@26",
        "        env:",
        "          GITHUB_TOKEN: ${{ github.token }}",
        "",
    ]
    return "\n".join(out)


def releaserc_text(default_branch: str = "main") -> str:
    return (
        json.dumps(
            {
                "branches": [default_branch],
                "tagFormat": "v${version}",
                "plugins": [
                    "@semantic-release/commit-analyzer",
                    "@semantic-release/release-notes-generator",
                    ["@semantic-release/github", {"successComment": False, "failComment": False}],
                ],
            },
            indent=2,
        )
        + "\n"
    )


def required_contexts(workflows: list[str]) -> list[str]:
    """The check names a PR must pass: every job of a workflow that runs on pull requests, except
    a job that only runs on a push (the release; a skipped required check would never end)."""
    names: list[str] = []
    for text in workflows:
        try:
            doc = yaml.safe_load(text)
        except yaml.YAMLError:
            continue
        if not isinstance(doc, dict):
            continue
        on = doc.get(True, doc.get("on"))  # PyYAML reads the key `on` as True
        triggers = on if isinstance(on, dict | list) else [on]
        if not any(str(t).startswith("pull_request") for t in triggers):
            continue
        for key, job in (doc.get("jobs") or {}).items():
            if not isinstance(job, dict) or "push" in str(job.get("if", "")):
                continue
            name = str(job.get("name") or key)
            if name not in names:
                names.append(name)
    return names


# ---- GitHub: what the repo has, and what it still needs ----


@dataclass
class Repo:
    nwo: str  # owner/name
    default: str


def _json(text: str) -> Any:
    try:
        return json.JSONDecoder().raw_decode(text.lstrip())[0]
    except ValueError:
        return None


def _gh_json(sh: Shell, argv: list[str], cwd: Path) -> Any:
    rc, out = sh.run(argv, cwd)
    return _json(out) if rc == 0 else None


def read_repo(sh: Shell, repo: Path) -> Repo | None:
    data = _gh_json(sh, ["gh", "repo", "view", "--json", "nameWithOwner,defaultBranchRef"], repo)
    if not isinstance(data, dict):
        return None
    nwo, ref = data.get("nameWithOwner"), (data.get("defaultBranchRef") or {}).get("name")
    return Repo(str(nwo), str(ref)) if nwo and ref else None


def workflows_on(sh: Shell, repo: Path, default: str) -> list[str]:
    """The workflow files at the tip of origin's default branch."""
    sh.run(["git", "fetch", "-q", "origin", default], repo)
    rc, out = sh.run(
        ["git", "ls-tree", "--name-only", f"origin/{default}", ".github/workflows/"], repo
    )
    return [p for p in out.split() if p.endswith((".yml", ".yaml"))] if rc == 0 else []


def has_run(sh: Shell, gh: Repo, repo: Path) -> bool:
    """A workflow run has finished on the default branch, so its check names exist."""
    rows = _gh_json(
        sh,
        ["gh", "run", "list", "--branch", gh.default, "--status", "completed", "--limit", "1",
         "--json", "conclusion"],
        repo,
    )  # fmt: skip
    return isinstance(rows, list) and bool(rows)


def is_protected(sh: Shell, gh: Repo, repo: Path) -> bool:
    """A ruleset with a pull-request rule applies to the default branch, or classic protection."""
    rules = _gh_json(sh, ["gh", "api", f"repos/{gh.nwo}/rules/branches/{gh.default}"], repo)
    if isinstance(rules, list) and any(r.get("type") == "pull_request" for r in rules):
        return True
    rc, _ = sh.run(["gh", "api", f"repos/{gh.nwo}/branches/{gh.default}/protection"], repo)
    return rc == 0


def ruleset_body(contexts: list[str]) -> dict[str, Any]:
    return {
        "name": RULESET,
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 0,
                    "dismiss_stale_reviews_on_push": False,
                    "require_code_owner_review": False,
                    "require_last_push_approval": False,
                    "required_review_thread_resolution": False,
                    "allowed_merge_methods": ["squash"],
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "required_status_checks": [{"context": c} for c in contexts],
                },
            },
        ],
    }


def classic_body(contexts: list[str]) -> dict[str, Any]:
    return {
        "required_status_checks": {"strict": False, "contexts": contexts},
        "enforce_admins": True,
        "required_pull_request_reviews": {"required_approving_review_count": 0},
        "restrictions": None,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }


def _api(sh: Shell, repo: Path, method: str, path: str, body: dict[str, Any]) -> tuple[int, str]:
    with tempfile.TemporaryDirectory(prefix="factory-api-") as tmp:
        file = Path(tmp) / "body.json"
        file.write_text(json.dumps(body))
        return sh.run(["gh", "api", "-X", method, path, "--input", str(file)], repo)


def enable_auto_merge(sh: Shell, gh: Repo, repo: Path) -> str:
    """The repo settings `gh pr merge --auto` needs, and branches that delete themselves once
    merged: one idempotent PATCH, a line only when GitHub refuses it."""
    rc, said = sh.run(
        ["gh", "api", "-X", "PATCH", f"repos/{gh.nwo}", "-F", "allow_auto_merge=true",
         "-F", "delete_branch_on_merge=true"],
        repo,
    )  # fmt: skip
    return "" if rc == 0 else f"could not enable auto-merge on the repo: {said.strip()[-160:]}"


def arm_auto_merge(sh: Shell, cwd: Path, pr: str, rev: str) -> str:
    """`gh pr merge --squash --auto` on a PR the factory opened, for the commit `rev` it made
    there; a line only when it is refused (the PR then waits for the owner, as it did before)."""
    rc, said = sh.run(["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"], cwd)
    if not (head := said.strip()) or rc:
        return f"auto-merge was not asked for on {pr}, merge it yourself: its commit is not here"
    arm = ["gh", "pr", "merge", pr, "--squash", "--auto", "--match-head-commit", head]
    rc, said = sh.run(arm, cwd)
    return (
        ""
        if rc == 0
        else f"auto-merge was refused on {pr}, merge it yourself: {said.strip()[-160:]}"
    )


def protect(sh: Shell, gh: Repo, repo: Path, contexts: list[str]) -> str:
    """Create the ruleset, else classic protection with squash-only repo settings; one line."""
    rc, said = _api(sh, repo, "POST", f"repos/{gh.nwo}/rulesets", ruleset_body(contexts))
    if rc == 0:
        return f"protected {gh.default}: ruleset `{RULESET}` ({', '.join(contexts)} required)"
    rc2, said2 = _api(
        sh, repo, "PUT", f"repos/{gh.nwo}/branches/{gh.default}/protection", classic_body(contexts)
    )
    if rc2 == 0:
        sh.run(
            ["gh", "api", "-X", "PATCH", f"repos/{gh.nwo}", "-F", "allow_squash_merge=true",
             "-F", "allow_merge_commit=false", "-F", "allow_rebase_merge=false"],
            repo,
        )  # fmt: skip
        return (
            f"protected {gh.default}: classic branch protection and squash-only merges "
            f"(rulesets were refused: {said.strip()[-120:]})"
        )
    return (
        f"{gh.default} stays UNPROTECTED: GitHub refused a ruleset ({said.strip()[-120:]}) and "
        f"classic protection ({said2.strip()[-120:]}); a private repo on a free plan allows "
        "neither"
    )


def open_pr(sh: Shell, gh: Repo, repo: Path, checks: list[str], auto_merge: bool = False) -> str:
    """Write the workflow and `.releaserc.json` on a branch cut from origin's default branch, in a
    scratch worktree (the owner's checkout is never touched), push it and open the PR."""
    rc, listed = sh.run(
        ["gh", "pr", "list", "--head", BRANCH, "--state", "open", "--json", "url"], repo
    )
    rows = _json(listed) if rc == 0 else None
    if isinstance(rows, list) and rows:
        url = str(rows[0].get("url"))
        if auto_merge and not arm_auto_merge(sh, repo, url, f"refs/heads/{BRANCH}"):
            return f"CI bootstrap PR is open, merging when CI is green: {url}"
        return f"CI bootstrap PR is open, merge it: {url}"
    tmp = Path(tempfile.mkdtemp(prefix="factory-ci-"))
    wt = tmp / "wt"
    try:
        rc, said = sh.run(
            ["git", "worktree", "add", "-q", "-B", BRANCH, str(wt), f"origin/{gh.default}"], repo
        )
        if rc:
            return f"CI bootstrap failed (worktree): {said.strip()[-200:]}"
        (wt / WORKFLOW).parent.mkdir(parents=True, exist_ok=True)
        (wt / WORKFLOW).write_text(workflow_text(wt, checks, gh.default))
        if not (wt / RELEASERC).exists():
            (wt / RELEASERC).write_text(releaserc_text(gh.default))
        steps = [
            ["git", "add", WORKFLOW, RELEASERC],
            ["git", "commit", "-q", "-m", TITLE],
            ["git", "push", "-q", "-u", "origin", BRANCH],
            ["gh", "pr", "create", "--base", gh.default, "--head", BRANCH, "--title", TITLE,
             "--body", _pr_body(wt, checks)],
        ]  # fmt: skip
        said = ""
        for argv in steps:
            rc, said = sh.run(argv, wt)
            if rc:
                return f"CI bootstrap failed ({argv[0]} {argv[1]}): {said.strip()[-200:]}"
        url = next((x for x in said.split() if x.startswith("http")), "")
        if auto_merge and url:  # its own title passes its own check: it merges when CI is green
            refused = arm_auto_merge(sh, wt, url, "HEAD")
            if not refused:
                return f"opened the CI bootstrap PR, merging when CI is green: {url}"
            return f"opened the CI bootstrap PR: {url}; {refused}"
        return f"opened the CI bootstrap PR, merge it (protection follows): {url}".rstrip()
    finally:
        sh.run(["git", "worktree", "remove", "--force", str(wt)], repo)
        shutil.rmtree(tmp, ignore_errors=True)


def _pr_body(root: Path, checks: list[str]) -> str:
    jobs = job_commands(root, checks)
    rows = "\n".join(f"- **{j}:** `{'; '.join(c)}`" for j, c in jobs.items()) or "- none found"
    return (
        "## What\n"
        "- **CI:** one workflow, jobs chained cheapest first, Ubuntu only, PR runs cancel.\n"
        f"{rows}\n"
        "- **Release:** semantic-release on a push to the default branch, tag only, no commit "
        "back.\n"
        "- **Version:** the git tag. Stamp manifests at build time, never commit them.\n\n"
        "## Why its own PR\n"
        "- **Tier:** `.github/*` is a high-tier path, so it stays out of the change that "
        "triggered it.\n"
        "- **Protection:** the factory adds the ruleset once this workflow has run on the "
        "default branch.\n"
    )


def ensure(
    repo: Path,
    shell: Shell | None = None,
    out: Callable[[str], None] = print,
) -> list[str]:
    """Check CI and default-branch protection, fix what can be fixed, say the rest. Returns the
    lines it printed; never raises, never refuses."""
    sh = shell or RealShell()
    lines: list[str] = []

    def say(text: str) -> None:
        lines.append(text)
        out(f"ci: {text}")

    rc, _ = sh.run(["git", "remote", "get-url", "origin"], repo)
    if rc:
        say("no origin remote: CI and branch protection not checked")
        return lines
    gh = read_repo(sh, repo)
    if gh is None:
        say("could not read the GitHub repo (`gh auth login`?): CI and protection not checked")
        return lines
    if command := local_ci(sh, repo):
        say(f"CI runs locally (`{command}`): no workflow, ruleset or auto-merge is set up")
        return lines
    auto_merge = load_auto_merge(repo)
    if auto_merge and (refused := enable_auto_merge(sh, gh, repo)):
        say(refused)
    files = workflows_on(sh, repo, gh.default)
    if not files:
        say(f"no CI workflow on {gh.default}")
        say(open_pr(sh, gh, repo, repo_commands.configured_checks(repo), auto_merge))
        return lines
    if is_protected(sh, gh, repo):
        return lines
    if not has_run(sh, gh, repo):
        say(f"{gh.default} is unprotected; the ruleset follows once CI has run on it once")
        return lines
    texts = []
    for f in files:
        rc, text = sh.run(["git", "show", f"origin/{gh.default}:{f}"], repo)
        if rc == 0:
            texts.append(text)
    contexts = required_contexts(texts)
    if not contexts:
        say(f"{gh.default} is unprotected, and no CI job runs on pull requests to require")
        return lines
    say(protect(sh, gh, repo, contexts))
    return lines
