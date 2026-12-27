import json
from pathlib import Path

import pytest

from factory_engine import gate_run, tasks
from factory_engine.agents import codex
from factory_engine.config import Role
from factory_engine.node_pin import missing, node_env
from factory_engine.scrub import scrub_env
from factory_engine.stepkit.kit import RealShell


def fake(home: Path, *versions: str, under: str = ".nvm/versions/node", inner: str = "bin") -> None:
    for v in versions:
        d = home / under / v / inner
        d.mkdir(parents=True)
        (d / "node").write_text(f"#!/bin/sh\necho {v}\n")
        (d / "node").chmod(0o755)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in ("NVM_DIR", "FNM_DIR", "VOLTA_HOME", "ASDF_DATA_DIR", "MISE_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    fake(tmp_path / "home", "v22.1.0", "v24.9.0", "v24.22.3", "v26.13.0")
    return tmp_path / "home"


def repo(tmp_path: Path, name: str = ".nvmrc", text: str = "24\n") -> Path:
    wt = tmp_path / "wt"
    (wt / ".git").mkdir(parents=True)
    (wt / "web").mkdir()
    (wt / name).write_text(text)
    return wt


def first(home: Path, wt: Path) -> str:
    env = node_env({"HOME": str(home), "PATH": "/usr/bin"}, wt)
    return env["PATH"].split(":")[0].removeprefix(f"{home}/")


@pytest.mark.parametrize(
    "spec,version",
    [("24", "v24.22.3"), ("v24", "v24.22.3"), ("24.x", "v24.22.3"), ("24.9.0", "v24.9.0"),
     ("v24.9.0", "v24.9.0"), ("^24.1", "v24.22.3"), ("~24.9", "v24.9.0"), ("22", "v22.1.0")],
)  # fmt: skip
def test_picks_highest_match(tmp_path: Path, home: Path, spec: str, version: str) -> None:
    assert first(home, repo(tmp_path, text=spec)) == f".nvm/versions/node/{version}/bin"


@pytest.mark.parametrize("spec", ["lts/*", "lts/iron", "node", ">=18", "22 || 24"])
def test_unsupported_spec_changes_nothing(tmp_path: Path, home: Path, spec: str) -> None:
    wt = repo(tmp_path, text=spec)
    env = {"HOME": str(home), "PATH": "/usr/bin"}
    assert node_env(env, wt) == env and missing(env, wt) == ""


def test_engines_from_a_subfolder_and_nvmrc_first(tmp_path: Path, home: Path) -> None:
    wt = repo(tmp_path, ".node-version", "22")
    (wt / "web" / "package.json").write_text(json.dumps({"engines": {"node": "24.x"}}))
    assert first(home, wt / "web") == ".nvm/versions/node/v22.1.0/bin"
    (wt / ".node-version").unlink()
    assert first(home, wt / "web") == ".nvm/versions/node/v24.22.3/bin"


def test_other_managers_and_idempotence(tmp_path: Path, home: Path) -> None:
    fake(home, "v20.1.0", under=".local/share/fnm/node-versions", inner="installation/bin")
    fake(home, "20.3.0", under=".volta/tools/image/node")
    wt = repo(tmp_path, text="20")
    once = node_env({"HOME": str(home), "PATH": "/usr/bin"}, wt)
    assert once["PATH"] == f"{home}/.volta/tools/image/node/20.3.0/bin:/usr/bin"
    assert node_env(once, wt) == once


def test_not_installed_says_so(tmp_path: Path, home: Path) -> None:
    wt = repo(tmp_path, text="18.x")
    env = {"HOME": str(home), "PATH": "/nowhere"}
    assert node_env(env, wt) == env
    assert missing(env, wt) == (
        "repo pins Node 18.x (.nvmrc); not installed; install with `nvm install 18`"
    )
    other = home / "system"
    fake(other, "v18.0.0", under=".")
    assert missing({**env, "PATH": str(other / "v18.0.0" / "bin")}, wt) == ""


def test_repo_commands_and_scrubbed_children_get_the_pin(tmp_path: Path, home: Path) -> None:
    wt = repo(tmp_path)
    assert RealShell().run(["bash", "-c", "node"], wt / "web") == (0, "v24.22.3\n")
    assert scrub_env({"HOME": str(home), "PATH": "/usr/bin"}, wt)["PATH"].startswith(f"{home}/.nvm")


def test_shell_note_only_on_failed_shell_commands(tmp_path: Path, home: Path) -> None:
    wt = repo(tmp_path, text="18")
    assert RealShell().run(["bash", "-c", "echo ok"], wt) == (0, "ok\n")
    code, out = RealShell().run(["bash", "-c", "echo no; exit 1"], wt)
    assert code == 1 and out.endswith("install with `nvm install 18`")


def test_note_never_reads_as_an_environment_failure(tmp_path: Path, home: Path) -> None:
    wt = repo(tmp_path, text="18")
    note = missing({"HOME": str(home), "PATH": "/nowhere"}, wt)
    assert note
    for pattern in (tasks.ENV_FAIL, tasks.NO_PROJECT, gate_run.ENV_FAIL):
        assert not pattern.search(note)


def test_codex_skips_its_login_shell_only_for_a_pinned_repo(tmp_path: Path) -> None:
    wt = repo(tmp_path)
    off = "allow_login_shell=false"
    for resume in (None, "tid"):
        assert off in codex.build_argv(Role(), wt, sandbox="read-only", resume=resume)
    (wt / ".nvmrc").unlink()
    assert off not in codex.build_argv(Role(), wt, sandbox="read-only")
