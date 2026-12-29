"""Per-visit permission profiles: the JSON that `claude --settings` loads (D7, D8).

A profile holds the role's `permissions.allow`, the protected paths in `permissions.deny`, and
the PreToolUse guard. Builders write only inside their worktree; every other role (an unknown
one included) is read-only plus the commands its step declares in `with: {commands: [...]}`.
Bypass is switched off explicitly, because `--settings` merges with the user's own settings.
No profile holds a holdout path or the verifier token: the guard finds the token hash itself.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from factory_engine.config import BUILDER_ROLES
from factory_engine.guards import scenarios

BUILDER_COMMANDS = (
    "git", "make", "pnpm", "npx", "npm", "uv", "python3", "pytest", "node", "ruff", "mypy",
    "tsc", "eslint", "bash", "sh", "head", "tail", "curl", "agent-browser", "sleep", "kill",
    "cat", "ls", "grep", "find", "rg", "sed -n", "echo", "mkdir", "test", "wc",
    "factory doctor", "factory style", "factory heavy", "command -v", "which",
)  # fmt: skip
# bash/sh: a task's `check` is often `bash scripts/...`; a builder that cannot run its own check
# hands an unchecked commit to finish (shakedown s12: a format break reached the verifier).
# cat..wc: read-only shell the builder kept asking for (a permission denial is a lost turn). They
# open no path the walls close: the Read denies, the OS sandbox and the guard still refuse the
# hidden-test store and the private logs to every Bash child.
# Edits nobody but the owner makes (the protected globs, relative to the cwd).
PROTECTED = (
    "specs/**", "changes/*/delta.md", "changes/*/intent.md", "changes/*/design.md",
    "changes/*/data-model.md", "changes/*/ux.md",
    "changes/*/plan.md", ".github/**", ".factory/**", ".claude/**",
)  # fmt: skip
# D12: the only paths the architecture fix visit may edit, and the read-only git it may run.
ARCHITECTURE_NAMES = ("architecture.md", "docs/architecture.md")


def architecture_file(git: Callable[..., str], rev: str) -> str | None:
    """The repo's map at `rev`: ARCHITECTURE.md at the root, else in `docs/`, in any letter case.
    `git(*args)` runs git in the repo and returns stdout."""
    names = [
        *git("ls-tree", "--name-only", rev).splitlines(),
        *git("ls-tree", "--name-only", rev, "docs/").splitlines(),
    ]
    return next((n for n in names if n.lower() in ARCHITECTURE_NAMES), None)


AGENT_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
)  # the agent files name the commands: kept true like the map
ARCHITECTURE_EDITS = (
    "ARCHITECTURE.md",  # shortcut: the two common spellings; another letter case is not editable
    "docs/ARCHITECTURE.md",
    *ARCHITECTURE_NAMES,
    *AGENT_FILES,
    *(f"**/{a}" for a in AGENT_FILES),
    "docs/adr/**",
)
EDIT_ONLY_COMMANDS = ("git diff *", "git log *", "git show *", "git status *")


def is_architecture_path(path: str) -> bool:
    return (
        path.lower() in ARCHITECTURE_NAMES
        or path.startswith("docs/adr/")
        or path.rsplit("/", 1)[-1] in AGENT_FILES
    )


# Hosts a sandboxed builder may reach: package registries and git hosts. Everything else is
# refused by the sandbox proxy (checked with a real `claude -p`: example.com got a 403).
# shortcut: one fixed list; read `sandbox.allowedDomains` from factory.yaml when a project
# needs a private registry.
ALLOWED_DOMAINS = (
    "pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com",
    "github.com", "codeload.github.com", "objects.githubusercontent.com",
    "crates.io", "index.crates.io", "static.crates.io", "static.rust-lang.org",
    "proxy.golang.org", "sum.golang.org", "rubygems.org", "index.rubygems.org",
)  # fmt: skip
# crates.io: run 140 M3-T6 could not `cargo add tauri` (CONNECT 403) and parked the milestone.
# Package-manager caches a sandboxed builder may write, so installs use the shared store and
# never a per-worktree copy that a later unsandboxed install wants to purge.
CACHES = tuple(
    Path.home() / p
    for p in ("Library/pnpm", "Library/Caches", ".npm", ".cache", ".local/share/pnpm")
)
# A verifying role runs the app, its suites, the holdout scenarios and the 1.x digest, but never
# edits a file with a tool (Edit/Write stay denied below). 1.x's verifier had plain Bash.
VERIFY_SKILL = ".claude/skills/verify"
# Claude Code asks before it writes under `.claude/` however the allow list reads, and a headless
# child cannot answer: the verify roles edit this plain folder and code installs it (verify_skill).
VERIFY_DRAFT = "verify-skill-draft"
# The roles that make and keep the repo's verify skill: they drive the app, and may edit only the
# skill's own folder (the maintenance pass never touches product code).
VERIFY_EDIT_ROLES = frozenset({"verify-setup", "verify-driver"})
VERIFYING_ROLES = frozenset(
    {scenarios.VERIFIER, "ux-verifier", "hardener", "fuzzer", *VERIFY_EDIT_ROLES}
)
# Roles that start the app on a local port and drive a browser. The OS sandbox refuses both (EPERM
# on the port, no browser launch), so these keep the Read denies and the guard, not the sandbox.
APP_ROLES = frozenset({scenarios.VERIFIER, "ux-verifier", "fuzzer", *VERIFY_EDIT_ROLES})
# codesign, spctl, xcrun, `security find-identity`: a signing requirement is verified by reading the
# bundle and the keychain's identities (run 140's final verify could not, and left it UNVERIFIED).
VERIFY_COMMANDS = (
    *BUILDER_COMMANDS, "mktemp", "pnpm exec", "codesign", "spctl", "xcrun",
    "security find-identity",
)  # fmt: skip
# The verifiers also run the programs the approved plan names (a task's check and setup, the repo's
# `checks:`), as a builder does: r3's final verify was refused `cargo test` and left eleven
# requirements UNVERIFIED. They stay read-only: only Bash rules are added.
PLAN_PROGRAM_VERIFIERS = frozenset({scenarios.VERIFIER, "ux-verifier"})
# A child never starts another agent or asks for a bypass.
NEVER = ("Bash(claude *)", "Bash(codex *)", "Bash(*--dangerously-*)", "Bash(*bypassPermissions*)")


def _deny_bash() -> tuple[str, ...]:
    """What a builder's broad `Bash(*)` never runs (a deny beats an allow): publishing, merging,
    destroying outside the worktree, privilege, secret files, and a download piped to a shell.
    shortcut: command-line patterns, not a parser; the OS sandbox, the Read denies and the
    PreToolUse guard still close the paths. `git rebase` is denied onto a remote ref only (a
    pushed branch cannot be told from a local one here)."""
    readers = (
        "cat",
        "less",
        "more",
        "head",
        "tail",
        "grep",
        "rg",
        "sed",
        "awk",
        "bat",
        "source",
        ".",
    )
    names = (".env", ".zshrc", ".ssh", ".aws")  # a name must start a path part: `grep process.env`
    secrets = (  # is a real builder command
        *(a for n in names for a in (f"*/{n}*", f"{n}*", f"* {n}*")),
        "*.pem", "*.pem *", "*.key", "*.key *",
    )  # fmt: skip
    rm = [
        f"rm {fl} {path}"
        for fl in ("-rf", "-fr", "-Rf", "-fR", "-r -f", "-f -r")
        for path in ("/*", "~*", "$*", "..*", "*../*", "* /*", "* ~*", "* ..*")
    ]
    pipes = [
        f"{dl} * |{sp}{sh}*"
        for dl in ("curl", "wget")
        for sh in ("sh", "bash", "zsh")
        for sp in ("", " ")
    ]
    return (
        "git push", "git push *", "git -C * push*", "git -C * reset --hard*",
        "git rebase origin/*", "git rebase * origin/*", "git rebase --onto *",
        "gh pr merge*", "gh release*", "gh repo delete*", "gh api * DELETE*", "gh api * delete*",
        "sudo", "sudo *", *rm,
        *(f"{r} {s}" for r in readers for s in secrets),
        "security find-generic-password *-w*", *pipes,
    )  # fmt: skip


DENY_BASH = tuple(f"Bash({c})" for c in _deny_bash())


def check_rules(checks: list[str] | tuple[str, ...]) -> list[str]:
    """The configured invocation itself, so a builder can run the repo's own gate: `bundle exec
    rubocop` gives `Bash(bundle exec rubocop)` and `Bash(bundle exec rubocop *)`, never `bundle *`
    (a relative script also gets its `./` form). A compound check (`a && b`) grants each part; a
    program a builder already runs adds nothing; shell substitution, pipes, redirects and `;`
    grant nothing."""
    out: list[str] = []
    for c in checks:
        if any(ch in c.replace("&&", "") for ch in "&|;<>$`()\n"):
            continue
        for part in (p.strip() for p in c.split("&&")):
            prog = part.split(None, 1)[0] if part else ""
            if not prog or prog in BUILDER_COMMANDS:
                continue
            forms = [part, f"./{part}"] if "/" in prog and prog[0] not in "./" else [part]
            out += [f"{f}{sfx}" for f in forms for sfx in ("", " *")]
    return out


SHELL_WORDS = frozenset({"cd", "export", "set", "true", "false", "exit", "if", "then", "fi", "for"})
SEPARATORS = re.compile(r"&&|\|\||;|\||\n")


def program_rules(commands: list[str] | tuple[str, ...]) -> list[str]:
    """The program each command of the approved plan runs (task check and setup, plan setup):
    `cargo test --test x && pnpm tsc` gives `Bash(cargo)` and `Bash(cargo *)`, whatever the stack.
    Every part of a compound command (`&&`, `||`, `;`, `|`) grants its first word (a leading
    `VAR=value` is skipped); a program a builder already runs and a shell keyword add nothing. A
    relative script (`scripts/ci`) also gets its `./` form."""
    out: list[str] = []
    for c in commands:
        for part in (p.strip().lstrip("(!").strip() for p in SEPARATORS.split(c)):
            words = part.split()
            while words and re.fullmatch(r"[A-Za-z_]\w*=\S*", words[0]):
                words.pop(0)
            prog = words[0] if words else ""
            if (
                not re.fullmatch(r"[\w.+/-]+", prog)
                or prog in SHELL_WORDS
                or prog in BUILDER_COMMANDS
            ):
                continue
            forms = [prog, f"./{prog}"] if "/" in prog and prog[0] not in "./" else [prog]
            out += [f"{f}{sfx}" for f in forms for sfx in ("", " *")]
    return list(dict.fromkeys(out))


def abs_rule(path: Path) -> str:
    """Claude's absolute path syntax: a leading double slash."""
    return "//" + str(path).lstrip("/")


def guard_command(repo: Path, record_ref: str | None) -> str:
    argv = [sys.executable, str(Path(scenarios.__file__).resolve())]
    if record_ref:
        argv += ["--repo", str(repo), "--ref", record_ref]
    return shlex.join(argv)


def build_profile(
    role: str | None,
    *,
    worktree: Path,
    repo: Path,
    runs: Path,
    record_ref: str | None,
    commands: list[str] | tuple[str, ...] = (),
    protected: list[str] | tuple[str, ...] = (),
    mount: Path | None = None,
    deny_read: list[Path] | tuple[Path, ...] = (),
    edit_only: list[str] | tuple[str, ...] = (),
    owned: list[str] | tuple[str, ...] = (),
    read_extra: list[Path] | tuple[Path, ...] = (),
    checks: list[str] | tuple[str, ...] = (),
    programs: list[str] | tuple[str, ...] = (),
    sockets: Path | None = None,
    evidence: Path | None = None,
    browser_commands: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """`edit_only` narrows a builder: it may edit those paths of its worktree and run read-only
    git, nothing else (a deny cannot narrow an allow, so the broad allow is never written)."""
    wt = abs_rule(worktree.resolve())
    builder = role in BUILDER_ROLES
    allow = [f"Read({wt}/**)", *(f"Read({abs_rule(p.resolve())}/**)" for p in read_extra)]
    deny = [*NEVER]
    if builder and edit_only:
        allow += [f"{tool}({wt}/{p})" for p in edit_only for tool in ("Edit", "Write")]
        allow += [f"Bash({c})" for c in EDIT_ONLY_COMMANDS]
    elif builder:
        allow += [f"Edit({wt}/**)", f"Write({wt}/**)"]
        # Listing programs one by one kept refusing ordinary commands (cargo, sed -n, `P=...; ls`,
        # `cd x && ...`) and each refusal parked a run. The wall: DENY_BASH, sandbox, guard.
        allow.append("Bash(*)")
    if builder:
        # Edit(path) covers every file-editing tool; claude ignores Write(path) deny rules.
        # A protected glob that covers a file the approved plan gives this task stays editable
        # (1.x: such a change opens an owner item at the gate, it is never blocked here).
        kept = [g for g in (*PROTECTED, *protected) if not any(fnmatchcase(f, g) for f in owned)]
        deny += [f"Edit({p})" for p in kept]
        if not edit_only:
            deny += DENY_BASH
        # its own run's, those of every other run, and those of a run's parts
        all_runs = abs_rule(repo / ".factory" / "runs")
        for logs in (abs_rule(runs / "private-logs"), f"{all_runs}/*/private-logs",
                     f"{all_runs}/*/*/private-logs"):  # fmt: skip
            deny += [f"Read({logs}/**)", f"Edit({logs}/**)"]
    elif role in VERIFY_EDIT_ROLES:  # allow-only: a deny cannot narrow an allow
        allow += [f"{tool}({wt}/{VERIFY_DRAFT}/**)" for tool in ("Edit", "Write")]
    else:
        deny += ["Edit", "Write", "NotebookEdit"]
    if role in VERIFYING_ROLES:
        allow += [f"Bash({c} *)" for c in VERIFY_COMMANDS]
        # `E2E_PORT=1 pnpm exec playwright test`: Claude Code does not match a command with a
        # variable in front against `Bash(pnpm exec *)`, and run 140's verifier was refused both
        # that and `CARGO_TARGET_DIR=x bash scripts/...`
        allow += [f"Bash(*=* {c} *)" for c in VERIFY_COMMANDS]
    if mount is not None and role == scenarios.VERIFIER:
        allow.append(f"Read({abs_rule(mount)}/**)")
    if role in PLAN_PROGRAM_VERIFIERS:
        plan_rules = [f"Bash({c})" for c in (*check_rules(checks), *program_rules(programs))]
        allow += [r for r in dict.fromkeys(plan_rules) if r not in allow]
        allow += [f"Bash(*=* {r[5:-1]})" for r in plan_rules if r.endswith(" *)")]
    allow += [f"Bash({c})" for c in commands]
    profile: dict[str, Any] = {
        "permissions": {
            "defaultMode": "default",
            "disableBypassPermissionsMode": "disable",
            "allow": allow,
            "deny": deny,
        },
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": scenarios.MATCHER,
                    "hooks": [
                        {
                            "type": "command",
                            "command": guard_command(repo, record_ref),
                            "timeout": 10,
                        }
                    ],
                }
            ]
        },
    }
    if role != scenarios.VERIFIER and deny_read:
        deny += [f"Read({abs_rule(d)}/**)" for d in deny_read]
        if role not in APP_ROLES:
            writable = (
                [
                    repo / ".git",
                    *CACHES,
                    *([sockets] if sockets else []),
                    *([evidence] if evidence else []),
                ]  # recordings and screenshots (w86)
                if builder and not edit_only
                else []
            )
            profile["sandbox"] = sandbox_wall(
                deny_read, writable, live=builder and not edit_only, browser=browser_commands
            )
    return profile


def sandbox_wall(
    paths: list[Path] | tuple[Path, ...],
    writable: list[Path] | None = None,
    live: bool = False,
    browser: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """The filesystem wall: Claude Code's OS sandbox (Seatbelt, bubblewrap) denies a Bash child
    every read under these paths. Checked against claude 2.1.332: `sandbox.filesystem.denyRead`
    gave `Operation not permitted` to `cat`. The Read tool is not covered by it, so the same
    paths are also `Read(...)` denies. Strict: no unsandboxed retry, no start without a sandbox."""
    wall: dict[str, Any] = {
        "enabled": True,
        "failIfUnavailable": True,
        "allowUnsandboxedCommands": False,
        "filesystem": {
            "denyRead": [str(p.resolve()) for p in paths],
            # a task worktree commits into the main repo's .git, outside its own folder
            **({"allowWrite": [str(p.resolve()) for p in writable]} if writable else {}),
        },
        "network": {"allowedDomains": list(ALLOWED_DOMAINS)},
    }
    if live:  # a builder proves its change in the running app: listen on and reach localhost
        wall["network"]["allowLocalBinding"] = True
        # Chrome cannot start inside Claude Code's macOS sandbox through any setting (measured,
        # claude 2.1.332): the profile allows only a fixed sysctl list (hw.model, kern.boottime,
        # sysctl.proc_translated are EPERM, a Chromium CHECK then aborts) and never mach-register
        # (crashpad). So the browser driver runs outside the OS sandbox, with Chrome's own sandbox
        # on. Only a call made of `agent-browser` commands alone is exempt; the PreToolUse guard
        # still reads every call, and a holdout path in it is denied.
        # The repo's own browser test commands (Playwright, vitest browser mode) are exempt the
        # same way, so a builder proves browser behaviour in its round (heapthat, Nymphes). The
        # exact command and `command *` only; an `rtk` twin because a user's rtk hook rewrites the
        # command before the sandbox decides (measured: `ls` ran sandboxed until `rtk ls *`).
        # shortcut: a piped or `&&` call is never exempt (measured), so it stays sandboxed.
        wall["excludedCommands"] = [
            "agent-browser *",
            *(f"{pre}{c}{sfx}" for c in browser for pre in ("", "rtk ") for sfx in ("", " *")),
            *(f"{pre}factory heavy -- {shlex.quote(c)}" for c in browser for pre in ("", "rtk ")),
        ]
    return wall


def write_profile(path: Path, profile: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile, indent=1, sort_keys=True) + "\n")
    return path
