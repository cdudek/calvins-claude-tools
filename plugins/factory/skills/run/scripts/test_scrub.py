import pathlib
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent / "scrub.sh"
PLAN = '# Plan\n\n```json factory\n{"change": "2026-11-30-x", "production": {"env": ["MY_LIVE_KEY"], "patterns": []}}\n```\n'


def scrub(cwd, *cmd, env=None):
    base = {k: v for k, v in os.environ.items() if not k.endswith("_PROD") and "PRODUCTION" not in k}
    p = subprocess.run(["bash", str(SCRIPT), *cmd], cwd=cwd, capture_output=True, text=True, env={**base, **(env or {})})
    return p.returncode, p.stdout.strip()


def test_removes_production_names_and_keeps_the_rest(tmp_path):
    env = {"DB_PROD_URL": "x", "APP_PRODUCTION_KEY": "x", "VERCEL_TOKEN": "x", "FLY_API_TOKEN": "x", "NETLIFY_AUTH_TOKEN": "x", "CLOUDFLARE_API_TOKEN": "x",
           "AWS_PROFILE": "acme-prod", "KEEP_ME": "yes", "NODE_ENV": "production"}
    code, out = scrub(tmp_path, "sh", "-c", "env", env=env)
    names = {ln.split("=", 1)[0] for ln in out.splitlines()}
    assert code == 0 and not names & {"DB_PROD_URL", "APP_PRODUCTION_KEY", "VERCEL_TOKEN", "FLY_API_TOKEN", "NETLIFY_AUTH_TOKEN", "CLOUDFLARE_API_TOKEN", "AWS_PROFILE"}
    assert "KEEP_ME=yes" in out and "NODE_ENV=production" in out
    assert scrub(tmp_path, "sh", "-c", "echo $AWS_PROFILE", env={"AWS_PROFILE": "dev"})[1] == "dev"  # only a prod profile goes


def test_plan_names_and_the_override_list_are_removed(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "changes/2026-11-30-x").mkdir(parents=True)
    (tmp_path / "changes/2026-11-30-x/plan.md").write_text(PLAN)
    code, out = scrub(tmp_path, "sh", "-c", "echo [$MY_LIVE_KEY][$OTHER][$KEEP]", env={"MY_LIVE_KEY": "s", "OTHER": "s", "KEEP": "k", "FACTORY_PRODUCTION_ENV": "OTHER"})
    assert code == 0 and out == "[][][k]"


def test_credential_files_point_at_empty_files(tmp_path):
    real = tmp_path / "creds"
    real.write_text("secret")
    names = ("AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE", "GOOGLE_APPLICATION_CREDENTIALS", "KUBECONFIG")
    env = {n: str(real) for n in names}
    for n in names:
        code, out = scrub(tmp_path, "sh", "-c", f'echo "${n}"', env=env)
        assert code == 0 and out == "/dev/null", n  # no fixed temp path another user could plant a file in


def test_the_docker_folder_is_new_private_and_removed_after_each_call(tmp_path):
    env = {"DOCKER_CONFIG": str(tmp_path), "TMPDIR": str(tmp_path)}
    one = scrub(tmp_path, "sh", "-c", 'test -d "$DOCKER_CONFIG" && python3 -c "import os,sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777)[2:])" "$DOCKER_CONFIG"; echo "$DOCKER_CONFIG"', env=env)[1].split()
    two = scrub(tmp_path, "sh", "-c", 'echo secret > "$DOCKER_CONFIG/config.json"; echo "$DOCKER_CONFIG"', env=env)[1]  # a docker login
    assert one[0] == "700" and one[1] != str(tmp_path) and one[1] != two
    assert not pathlib.Path(one[1]).exists() and not pathlib.Path(two).exists()


def test_runs_the_command_with_its_exit_code_and_needs_one(tmp_path):
    assert scrub(tmp_path, "sh", "-c", "exit 7")[0] == 7
    p = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True)
    assert p.returncode == 2 and "NEXT: FIX" in p.stderr
