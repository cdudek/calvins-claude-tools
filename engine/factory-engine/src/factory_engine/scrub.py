"""Environment scrubbing for children, the same rules as 1.x `scrub.sh` (defence in depth for an
autonomous run, not isolation).

Removed: names matching `*_PROD*` or `*PRODUCTION*`, VERCEL_TOKEN, FLY_API_TOKEN,
NETLIFY_AUTH_TOKEN, CLOUDFLARE_API_TOKEN, an AWS_PROFILE that names a prod profile, every name in
FACTORY_PRODUCTION_ENV (comma separated) and in the `production.env` of the repo's change plans.
Pointed at /dev/null: AWS_SHARED_CREDENTIALS_FILE, AWS_CONFIG_FILE, GOOGLE_APPLICATION_CREDENTIALS,
KUBECONFIG. DOCKER_CONFIG: a new private temp folder that is removed afterwards.
Known limit: a tool that reads a credential from a fixed path under $HOME is not affected.
"""

from __future__ import annotations

import fnmatch
import glob
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from factory_engine.node_pin import node_env

_PATTERNS = ("*_PROD*", "*PRODUCTION*")
_NAMES = {"VERCEL_TOKEN", "FLY_API_TOKEN", "NETLIFY_AUTH_TOKEN", "CLOUDFLARE_API_TOKEN"}
_NULLED = ("AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE", "GOOGLE_APPLICATION_CREDENTIALS",
           "KUBECONFIG")  # fmt: skip
_BLOCK = re.compile(r"```json factory\n(.*?)\n```", re.S)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def toplevel(cwd: Path) -> Path | None:
    p = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    return Path(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else None


def plan_names(top: Path) -> list[str]:
    """`production.env` of every changes/*/plan.md; an unreadable plan adds nothing."""
    names: list[str] = []
    for f in glob.glob(str(top / "changes" / "*" / "plan.md")):
        try:
            m = _BLOCK.search(Path(f).read_text(encoding="utf-8"))
            if m:
                names += [n for n in json.loads(m.group(1)).get("production", {}).get("env", [])]
        except (OSError, ValueError, AttributeError, TypeError):
            pass
    return [n for n in names if isinstance(n, str)]


def scrub_env(env: Mapping[str, str], cwd: Path) -> dict[str, str]:
    """`env` without production credentials. DOCKER_CONFIG is left to `scrubbed`."""
    listed = [n for n in env.get("FACTORY_PRODUCTION_ENV", "").split(",") if n]
    if top := toplevel(cwd):
        listed += plan_names(top)
    out = {}
    for name, value in env.items():
        if name in _NAMES or any(fnmatch.fnmatchcase(name, p) for p in _PATTERNS):
            continue
        if name == "AWS_PROFILE" and re.search("prod", value, re.I):
            continue
        out[name] = value
    for name in listed:
        if _IDENT.match(name):
            out.pop(name, None)
    out.update({n: "/dev/null" for n in _NULLED})
    return node_env(out, cwd)


@contextmanager
def scrubbed(env: Mapping[str, str], cwd: Path) -> Iterator[dict[str, str]]:
    out = scrub_env(env, cwd)
    docker = tempfile.mkdtemp(prefix="factory-scrub.")
    out["DOCKER_CONFIG"] = docker
    try:
        yield out
    finally:
        shutil.rmtree(docker, ignore_errors=True)
