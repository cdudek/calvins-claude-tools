from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from factory_engine.agents.scripts import CommandPort, parse_stdout
from factory_engine.context import RunContext
from factory_engine.loader import SHIPPED
from factory_engine.ports import StepCall
from factory_engine.scrub import scrub_env, scrubbed

SCRUB_SH = Path(__file__).resolve().parents[3] / "plugins/factory/skills/run/scripts/scrub.sh"
ENV = {
    "PATH": os.environ["PATH"],
    "HOME": "/home/x",
    "DB_PROD_URL": "x",
    "MY_PRODUCTION_KEY": "x",
    "VERCEL_TOKEN": "x",
    "FLY_API_TOKEN": "x",
    "NETLIFY_AUTH_TOKEN": "x",
    "CLOUDFLARE_API_TOKEN": "x",
    "AWS_PROFILE": "acme-Prod",
    "KEEP_ME": "1",
    "KUBECONFIG": "/home/x/.kube/config",
    "FACTORY_PRODUCTION_ENV": "LISTED_SECRET,not valid",
    "LISTED_SECRET": "x",
    "PLAN_SECRET": "x",
}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    plan = tmp_path / "changes" / "c1" / "plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text('# plan\n```json factory\n{"production": {"env": ["PLAN_SECRET"]}}\n```\n')
    return tmp_path


def test_scrub_removes_production_credentials(repo: Path) -> None:
    out = scrub_env(ENV, repo)
    for gone in ("DB_PROD_URL", "MY_PRODUCTION_KEY", "VERCEL_TOKEN", "FLY_API_TOKEN",
                 "NETLIFY_AUTH_TOKEN", "CLOUDFLARE_API_TOKEN", "AWS_PROFILE", "LISTED_SECRET",
                 "PLAN_SECRET"):  # fmt: skip
        assert gone not in out, gone
    assert out["KEEP_ME"] == "1" and out["KUBECONFIG"] == "/dev/null"
    assert scrub_env({"AWS_PROFILE": "dev"}, repo)["AWS_PROFILE"] == "dev"


def test_docker_config_is_private_and_removed(repo: Path) -> None:
    with scrubbed(ENV, repo) as env:
        d = Path(env["DOCKER_CONFIG"])
        assert d.is_dir()
    assert not d.exists()


@pytest.mark.skipif(not SCRUB_SH.is_file(), reason="scrub.sh is not in this checkout")
def test_parity_with_scrub_sh(repo: Path) -> None:
    sh = subprocess.run(
        ["bash", str(SCRUB_SH), "env"], cwd=repo, env=ENV, capture_output=True, text=True,
        check=True,
    )  # fmt: skip
    sh_names = {line.split("=", 1)[0] for line in sh.stdout.splitlines() if "=" in line}
    with scrubbed(ENV, repo) as env:
        py_names = set(env)
    relevant = set(ENV) | {"DOCKER_CONFIG", "AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE",
                           "GOOGLE_APPLICATION_CREDENTIALS"}  # fmt: skip
    assert {n for n in sh_names if n in relevant} == py_names


def ctx_for(repo: Path, tmp_path: Path, **env: str) -> RunContext:
    return RunContext(repo=repo, run_id="r1", base_env={"PATH": os.environ["PATH"], **env})


def call(name: str, phase: str = "run", role: str | None = None) -> StepCall:
    return StepCall("s", phase, name, 1, 1, {"k": "v"}, role=role)


def test_parse_stdout_shapes() -> None:
    assert parse_stdout('{"verdict": "x"}').output == {"verdict": "x"}  # type: ignore[union-attr]
    r = parse_stdout('{"output": {"a": 1}, "outcome": "done", "retry": true, "log": "l"}')
    assert r and r.output == {"a": 1} and r.outcome == "done" and r.retry and r.log == "l"
    assert parse_stdout("plain text") is None and parse_stdout("[1]") is None


def test_shell_step_runs_in_the_worktree_with_json_on_stdin(repo: Path, tmp_path: Path) -> None:
    ctx = ctx_for(repo, tmp_path, DB_PROD_URL="secret")
    cmd = (
        'python3 -c "import sys,json,os;'
        "d=json.load(sys.stdin);"
        "print(json.dumps({'outcome':'ok','output':{'inputs':d['inputs'],'cwd':os.getcwd(),"
        "'prod':os.environ.get('DB_PROD_URL')}}))\""
    )
    res = CommandPort(ctx, "shell").run(call(cmd))
    assert res.outcome == "ok" and res.output is not None
    assert res.output["inputs"] == {"k": "v"}
    assert Path(res.output["cwd"]).resolve() == repo.resolve()
    assert res.output["prod"] is None
    assert (repo / ".factory/runs/r1/logs/s-v1-i1-run.log").is_file()


def test_script_step_found_in_step_dirs(repo: Path, tmp_path: Path) -> None:
    steps = tmp_path / "steps"
    steps.mkdir()
    (steps / "eval.py").write_text(
        "import json, sys\nd = json.load(sys.stdin)\n"
        "print(json.dumps({'outcome': d['phase'] + '-' + d['output']['v'], 'retry': False}))\n"
    )
    ctx = ctx_for(repo, tmp_path)
    ctx.step_dirs = (steps,)
    c = StepCall("s", "eval", "eval.py", 1, 1, {}, output={"v": "x"})
    assert CommandPort(ctx, "script").run(c).outcome == "eval-x"
    missing = CommandPort(ctx, "script").run(call("nope.py"))
    assert missing.outcome is None and "not found" in missing.log


def test_failed_or_non_json_children_name_no_result(repo: Path, tmp_path: Path) -> None:
    ctx = ctx_for(repo, tmp_path)
    port = CommandPort(ctx, "shell")
    r = port.run(call('echo \'{"verdict": "ok"}\' && exit 3'))
    assert r.outcome is None and r.output is None and "exit 3" in r.log
    named = port.run(call('echo \'{"outcome": "failed"}\' && exit 1'))
    assert named.outcome == "failed"  # a gate script may exit non-zero and still name its outcome
    assert port.run(call("echo hello")).output is None


def test_identity_variables_never_reach_a_non_verifier_child(repo: Path, tmp_path: Path) -> None:
    ctx = ctx_for(repo, tmp_path, FACTORY_ROLE="verifier", FACTORY_TOKEN="leaked")
    dump = (
        'python3 -c "import os,json;'
        "print(json.dumps({k:v for k,v in os.environ.items() if k.startswith('FACTORY_')}))\""
    )
    out = CommandPort(ctx, "shell").run(call(dump, role="builder")).output
    assert out == {}
    out = CommandPort(ctx, "shell").run(call(dump, role="verifier")).output
    assert out == {"FACTORY_ROLE": "verifier", "FACTORY_TOKEN": ctx.token}
    assert json.dumps(out).count("leaked") == 0


INTEGRITY = SCRUB_SH.with_name("test-integrity.sh")


@pytest.mark.skipif(not INTEGRITY.is_file(), reason="test-integrity.sh is not in this checkout")
def test_test_integrity_sh_runs_as_a_shell_step(repo: Path, tmp_path: Path) -> None:
    def git(*a: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo, check=True,
            capture_output=True,
        )  # fmt: skip

    (repo / "a.txt").write_text("1")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("branch", "base")
    (repo / "b.txt").write_text("2")
    git("add", "-A")
    git("commit", "-qm", "change")
    wrap = SHIPPED / "shell" / "json-step.sh"
    port = CommandPort(ctx_for(repo, tmp_path), "shell")
    ok = port.run(call(f"bash {wrap} bash {INTEGRITY} {repo} base"))
    assert ok.outcome == "ok" and "INTEGRITY OK" in ok.log
    bad = port.run(call(f"bash {wrap} bash {INTEGRITY} {repo} no-such-ref"))
    assert bad.outcome == "failed"
