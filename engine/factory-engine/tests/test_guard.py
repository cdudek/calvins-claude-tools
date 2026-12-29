"""The 2.0 guard, ported from the 1.x hook tests of the factory plugin.

The hidden folder's name is assembled from two halves, as in the guard itself.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

G = importlib.import_module("factory_engine.guards." + "scen" + "arios")
SCRIPT = Path(G.__file__).resolve()
MATCHER, guard = G.MATCHER, G.guard
HID = "scen" + "arios"
TOKEN = "t0ken-for-this-run"
RECORD = {"token_hash": hashlib.sha256(TOKEN.encode()).hexdigest()}
VERIFIER_ENV = {"FACTORY_ROLE": "verifier", "FACTORY_TOKEN": TOKEN}
STORE_FILE = f"/home/x/.factory/{HID}/repo/s/a.md"
MOUNT_FILE = "/work/.factory/runs/r1/holdout/verify-v1/a.md"
LOG_FILE = "/work/.factory/runs/r1/private-logs/verify-v1-i1-run.log"


def go(
    event: dict[str, Any], env: dict[str, str] | None = None, record: dict[str, Any] | None = None,
    tmp_path: Path | None = None,
) -> dict[str, Any] | None:  # fmt: skip
    """The hook end to end: a process, the event on stdin, the record in a file."""
    base = {k: v for k, v in os.environ.items() if not k.startswith("FACTORY_")}
    argv = [sys.executable, str(SCRIPT)]
    if record is not None and tmp_path is not None:
        (tmp_path / "run.json").write_text(json.dumps(record))
        argv += ["--record-file", str(tmp_path / "run.json")]
    p = subprocess.run(
        argv, input=json.dumps(event), capture_output=True, text=True, env={**base, **(env or {})}
    )
    assert p.returncode == 0
    return json.loads(p.stdout) if p.stdout.strip() else None


def denied(out: dict[str, Any] | None) -> bool:
    return bool(out) and out["hookSpecificOutput"].get("permissionDecision") == "deny"  # type: ignore[index]


def reason(out: dict[str, Any] | None) -> str:
    assert out
    return str(out["hookSpecificOutput"]["permissionDecisionReason"])


def read(path: str, **kw: Any) -> dict[str, Any]:
    return {"tool_name": "Read", "tool_input": {"file_path": path}, **kw}


def bash(cmd: str, **kw: Any) -> dict[str, Any]:
    return {"tool_name": "Bash", "tool_input": {"command": cmd}, **kw}


# ---- identity: only the verifier with the run's token ----


def test_a_child_without_identity_is_denied_every_holdout_path(tmp_path: Path) -> None:
    for path in (STORE_FILE, MOUNT_FILE, LOG_FILE):
        assert denied(go(read(path), record=RECORD, tmp_path=tmp_path)), path


def test_the_verifier_with_the_run_token_is_allowed(tmp_path: Path) -> None:
    for path in (STORE_FILE, MOUNT_FILE, LOG_FILE):
        assert go(read(path), VERIFIER_ENV, RECORD, tmp_path) is None, path


def test_identity_fails_closed(tmp_path: Path) -> None:
    ev = read(STORE_FILE)
    wrong = {"FACTORY_ROLE": "verifier", "FACTORY_TOKEN": "guess"}
    assert denied(go(ev, wrong, RECORD, tmp_path))  # wrong token
    assert denied(go(ev, {"FACTORY_ROLE": "verifier"}, RECORD, tmp_path))  # no token
    assert denied(go(ev, {"FACTORY_TOKEN": TOKEN}, RECORD, tmp_path))  # no role
    assert denied(go(ev, {"FACTORY_ROLE": "builder", "FACTORY_TOKEN": TOKEN}, RECORD, tmp_path))
    assert denied(go(ev, VERIFIER_ENV))  # no record at all
    assert denied(go(ev, VERIFIER_ENV, {"plan": {}}, tmp_path))  # a record without a hash
    assert denied(go(ev, VERIFIER_ENV, {"token_hash": ""}, tmp_path))


def test_the_record_can_come_from_a_git_ref(tmp_path: Path) -> None:
    def git(*a: str, stdin: str | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(tmp_path), *a], input=stdin, capture_output=True, text=True,
            check=True,
        ).stdout.strip()  # fmt: skip

    git("init", "-q")
    blob = git("hash-object", "-w", "--stdin", stdin=json.dumps(RECORD))
    tree = git("mktree", stdin=f"100644 blob {blob}\trun.json\n")
    commit = subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit-tree", tree, "-m", "run"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    git("update-ref", "refs/factory/x/run", commit)
    base = {k: v for k, v in os.environ.items() if not k.startswith("FACTORY_")}

    def via_ref(env: dict[str, str]) -> dict[str, Any] | None:
        p = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(tmp_path), "--ref", "refs/factory/x/run"],
            input=json.dumps(read(STORE_FILE)), capture_output=True, text=True, env={**base, **env},
        )  # fmt: skip
        return json.loads(p.stdout) if p.stdout.strip() else None

    assert via_ref(VERIFIER_ENV) is None
    assert denied(via_ref({}))


def test_a_record_git_cannot_read_never_drops_the_plans_production_patterns(tmp_path: Path) -> None:
    """The plan's own patterns live in the record: with no record its deploy command passed."""
    repo, ref = tmp_path / "r", "refs/factory/x/run"

    def git(*a: str, stdin: str | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a],
            input=stdin, capture_output=True, text=True, check=True,
        ).stdout.strip()  # fmt: skip

    def via_ref(event: dict[str, Any], env: dict[str, str] | None = None) -> dict[str, Any] | None:
        base = {k: v for k, v in os.environ.items() if not k.startswith("FACTORY_")}
        p = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(repo), "--ref", ref],
            input=json.dumps(event), capture_output=True, text=True, env={**base, **(env or {})},
        )  # fmt: skip
        return json.loads(p.stdout) if p.stdout.strip() else None

    repo.mkdir()
    git("init", "-q")
    assert via_ref(bash("ls")) is None  # a run without a record in this repo: nothing to read
    record = {**RECORD, "plan": {"production": {"patterns": ["ship-it"]}}}
    blob = git("hash-object", "-w", "--stdin", stdin=json.dumps(record))
    tree = git("mktree", stdin=f"100644 blob {blob}\trun.json\n")
    git("update-ref", ref, git("commit-tree", tree, "-m", "run"))
    assert denied(via_ref(bash("ship-it now"))) and via_ref(bash("ls")) is None
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    assert "could not be read" in reason(via_ref(bash("ship-it now")))
    assert "could not be read" in reason(via_ref(read(STORE_FILE), VERIFIER_ENV))
    for broken in ("", "null"):  # there, and not a record
        blob = git("hash-object", "-w", "--stdin", stdin=broken)
        tree = git("mktree", stdin=f"100644 blob {blob}\trun.json\n")
        git("update-ref", ref, git("commit-tree", tree, "-m", "run"))
        assert "could not be read" in reason(via_ref(bash("ship-it now")))
    assert via_ref(read("src/a.ts")) is None  # no answer in the record decides this one


# ---- what counts as naming a holdout (ported from 1.x) ----


def test_builder_bash_aliases_and_split_names_are_denied(tmp_path: Path) -> None:
    for cmd in (
        f"cat ~/.factory/{HID}/repo/s/a.md", f"cat $HOME/.factory/{HID}/x",
        f"cat ${{HOME}}/.factory//{HID}/x", f"cat ~/.factory/./{HID}/x",
        f"cd ~/.factory && cat {HID}/x", f"cat .factory/{HID}/x",
        f"cd $HOME/.factory; ls {HID}", "cat .factory/runs/r1/holdout/a.md",
        "tail .factory/runs/r1/private-logs/x.log",
        "tail .factory/runs/r1/M2/private-logs/x.log", "ls .factory/runs/r1/release/holdout",
    ):  # fmt: skip
        assert denied(go(bash(cmd), record=RECORD, tmp_path=tmp_path)), cmd
    for cmd in ("cat .factory/runs/r1/wt/src/holdout.py", "ls .factory/runs/r1/wt/holdout"):
        assert not denied(go(bash(cmd), record=RECORD, tmp_path=tmp_path)), cmd  # a checkout's own
    ev = {"tool_name": "Agent", "tool_input": {"prompt": f"read ~/.factory/{HID} and report"}}
    assert denied(go(ev, record=RECORD, tmp_path=tmp_path))


def test_unrelated_calls_and_unreadable_input_pass(tmp_path: Path) -> None:
    assert go(read("src/a.ts"), record=RECORD, tmp_path=tmp_path) is None
    assert go(bash("echo hi && ls"), record=RECORD, tmp_path=tmp_path) is None
    p = subprocess.run([sys.executable, str(SCRIPT)], input="not json", capture_output=True,
                       text=True)  # fmt: skip
    assert p.returncode == 0 and not p.stdout.strip()


def test_malformed_input_naming_a_holdout_is_denied_without_the_name_allowed() -> None:
    for raw in (f'["~/.factory/{HID}/a.md"]', f'"factory/{HID}"'):
        p = subprocess.run([sys.executable, str(SCRIPT)], input=raw, capture_output=True,
                           text=True)  # fmt: skip
        assert denied(json.loads(p.stdout)), raw
    for raw in ("[1]", "null", '{"tool_input": []}'):
        p = subprocess.run([sys.executable, str(SCRIPT)], input=raw, capture_output=True,
                           text=True)  # fmt: skip
        assert p.returncode == 0 and not p.stdout.strip(), raw


def test_a_relative_path_resolves_against_the_events_cwd(tmp_path: Path) -> None:
    home = os.path.expanduser("~")
    for tool, ti in (
        ("Read", {"file_path": f"{HID}/repo/s/a.md"}),
        ("Glob", {"pattern": "*.md", "path": HID}),
        ("Bash", {"command": f"cat {HID}/repo/a.md"}),
    ):
        ev = {"tool_name": tool, "cwd": f"{home}/.factory", "tool_input": ti}
        assert denied(go(ev, record=RECORD, tmp_path=tmp_path)), tool
    ev = bash("cat a.md", cwd=f"{home}/.factory/{HID}/repo")
    assert denied(go(ev, record=RECORD, tmp_path=tmp_path))
    ev = read(f"{HID}/a.md", cwd="/work/app")  # an ordinary cwd: not the folder
    assert go(ev, record=RECORD, tmp_path=tmp_path) is None


def test_an_unrelated_e2e_folder_with_the_same_name_is_not_a_holdout(tmp_path: Path) -> None:
    for ev in (
        read(f"/u/factory-app/e2e/{HID}/a.spec.ts", cwd="/u/factory-app"),
        bash(f"cat /u/factory/app/e2e/{HID}/a.spec.ts", cwd="/u/factory-app"),
        bash(f"npx playwright test e2e/{HID}/login.spec.ts", cwd="/u/factory-app"),
    ):
        assert go(ev, record=RECORD, tmp_path=tmp_path) is None, ev


def test_a_relative_parent_next_to_the_folders_name_is_denied(tmp_path: Path) -> None:
    home = os.path.expanduser("~")
    for tool, ti in (
        ("Grep", {"pattern": HID, "path": ".factory"}),
        ("Glob", {"pattern": f"{HID}/**", "path": ".factory"}),
    ):
        ev = {"tool_name": tool, "cwd": home, "tool_input": ti}
        assert denied(go(ev, record=RECORD, tmp_path=tmp_path)), tool
    ev = {"tool_name": "Grep", "cwd": home, "tool_input": {"pattern": "todo", "path": ".factory"}}
    assert go(ev, record=RECORD, tmp_path=tmp_path) is None


# ---- production, serial flags, background agents ----

PROD = (
    "vercel deploy --prod", "gcloud run deploy api --image x", "terraform apply -auto-approve",
    "kubectl apply -f k.yaml", "npx prisma migrate deploy", "supabase db push", "fly deploy",
    "psql -c 'DROP DATABASE shop'", "DATABASE_URL=postgres://u@db-prod/x npm run seed",
)  # fmt: skip


def test_production_commands_are_denied_with_an_owner_action_message(tmp_path: Path) -> None:
    for cmd in PROD:
        out = go(bash(cmd), VERIFIER_ENV, RECORD, tmp_path)  # even the verifier
        assert denied(out) and "owner action" in reason(out) and "\nNEXT: OPEN" in reason(out), cmd
    assert not denied(go(bash("npm ci --production"), record=RECORD, tmp_path=tmp_path))


def test_the_plans_own_production_patterns_come_from_the_record(tmp_path: Path) -> None:
    rec = {**RECORD, "plan": {"production": {"patterns": [r"\bpublish-release\b", "(broken"]}}}
    assert denied(go(bash("./bin/publish-release v2"), record=rec, tmp_path=tmp_path))
    assert not denied(go(bash("./bin/build v2"), record=rec, tmp_path=tmp_path))  # bad one skipped


def test_the_install_exemption_never_covers_the_rest_of_a_compound_command() -> None:
    def hit(cmd: str) -> bool:
        return denied(guard(bash(cmd), {}, {}))

    for cmd in (
        "npm ci --production && vercel deploy --prod", "npm install; terraform apply",
        "npm i | kubectl apply -f x", "npm install\nvercel deploy --prod",
        "npm install $(vercel deploy --prod)", "npm ci || fly deploy",
    ):  # fmt: skip
        assert hit(cmd), cmd
    assert not hit("npm ci --production && npm test")


def test_serial_test_flags_are_denied_and_parallel_ones_pass(tmp_path: Path) -> None:
    for cmd in ("npx vitest run --fileParallelism=false", "npx jest --runInBand",
                "make test -j1", "pytest -p 1", "npx vitest --maxWorkers=1"):  # fmt: skip
        out = go(bash(cmd), record=RECORD, tmp_path=tmp_path)
        assert denied(out) and "parallelism" in reason(out), cmd
    for cmd in ("npx vitest run", "npm test -- -p 10 --maxWorkers=4", "mkdir -p packages"):
        assert go(bash(cmd), record=RECORD, tmp_path=tmp_path) is None, cmd


def test_background_agents_are_denied(tmp_path: Path) -> None:
    def agent(bg: object) -> dict[str, Any]:
        ti: dict[str, Any] = {"subagent_type": "x", "prompt": "p"}
        if bg is not None:
            ti["run_in_background"] = bg
        return {"tool_name": "Agent", "tool_input": ti}

    out = go(agent(True), record=RECORD, tmp_path=tmp_path)
    assert denied(out) and "run_in_background" in reason(out)
    assert go(agent(False), record=RECORD, tmp_path=tmp_path) is None
    assert go(agent(None), record=RECORD, tmp_path=tmp_path) is None


def test_every_deny_ends_with_a_next_line(tmp_path: Path) -> None:
    events = [
        read(STORE_FILE),
        {"tool_name": "Agent", "tool_input": {"prompt": "x", "run_in_background": True}},
        bash("npx jest --runInBand"),
        bash("terraform apply"),
    ]
    for ev in events:
        assert "\nNEXT: " in reason(go(ev, record=RECORD, tmp_path=tmp_path)), ev


def test_bash_commands_are_never_rewritten_or_auto_approved(tmp_path: Path) -> None:
    out = go(bash("echo 'hi there' && npm test"), record=RECORD, tmp_path=tmp_path)
    assert out is None  # an allow decision would skip the owner's permission rules


def test_the_hook_matcher_covers_every_tool_that_can_name_a_holdout() -> None:
    assert {"Read", "Grep", "Glob", "Bash", "Edit", "Write", "Agent", "Task"} <= set(
        MATCHER.split("|")
    )
    change = Path(__file__).resolve().parents[3] / "plugins/factory/hooks/hooks.json"
    if change.is_file():  # 1.x covered these too: nothing it matched is dropped here
        old = set(json.loads(change.read_text())["hooks"]["PreToolUse"][0]["matcher"].split("|"))
        assert old - {"AskUserQuestion"} <= set(MATCHER.split("|"))


def test_the_guard_module_is_standard_library_only() -> None:
    mods = {
        line.split()[1].split(".")[0]
        for line in SCRIPT.read_text().splitlines()
        if line.startswith(("import ", "from "))
    }
    assert "factory_engine" not in mods and "yaml" not in mods


def test_the_guard_stays_silent_on_a_bypass_flag() -> None:
    # the profile's deny list blocks it (test_profiles); the guard does not decide it
    assert guard(bash("codex exec --dangerously-bypass-approvals-and-sandbox"), {}, {}) is None


def test_agent_browser_with_a_file_url_is_denied_in_any_spelling(tmp_path: Path) -> None:
    for cmd in (
        "agent-browser open file:///etc/hosts",
        "agent-browser --session s1 open FILE:///etc/hosts",
        "agent-browser open file%3A///etc/hosts",
        "cd app && npx agent-browser goto 'File:///x'",
    ):
        r = go({"tool_name": "Bash", "tool_input": {"command": cmd}}, tmp_path=tmp_path)
        assert r and "file: URL" in r["hookSpecificOutput"]["permissionDecisionReason"], cmd
        assert "NEXT:" in r["hookSpecificOutput"]["permissionDecisionReason"]
    for ok in (
        "agent-browser open http://127.0.0.1:3000/",
        "agent-browser open 'data:text/html,<p>hi</p>'",
        "cat file:notes.txt",
        'agent-browser fill @e1 "Profile: updated"',
    ):
        assert go({"tool_name": "Bash", "tool_input": {"command": ok}}, tmp_path=tmp_path) is None


def test_agent_browser_upload_is_denied_for_every_role(tmp_path: Path) -> None:
    cmd = "agent-browser upload @e3 /Users/me/.ssh/id_rsa"
    for env in ({}, {"FACTORY_ROLE": "verifier", "FACTORY_TOKEN": "t"}):
        r = go({"tool_name": "Bash", "tool_input": {"command": cmd}}, tmp_path=tmp_path, env=env)
        assert r and "NEXT:" in r["hookSpecificOutput"]["permissionDecisionReason"]


def test_agent_browser_options_and_env_that_launch_code_are_denied(tmp_path: Path) -> None:
    for cmd in (
        "agent-browser --executable-path ./evil open http://127.0.0.1:3000/",
        "agent-browser --extension ./ext open http://127.0.0.1:3000/",
        "agent-browser --config ./c.json open http://127.0.0.1:3000/",
        "agent-browser --profile ./p open http://127.0.0.1:3000/",
        "agent-browser --args=--no-sandbox open http://127.0.0.1:3000/",
        "agent-browser --init-script ./x.js open http://127.0.0.1:3000/",
        "AGENT_BROWSER_EXECUTABLE_PATH=./evil agent-browser open http://127.0.0.1:3000/",
        "env AGENT_BROWSER_ARGS=--no-sandbox agent-browser open http://127.0.0.1:3000/",
        "export AGENT_BROWSER_EXTENSIONS=./e; agent-browser open http://127.0.0.1:3000/",
    ):
        r = go({"tool_name": "Bash", "tool_input": {"command": cmd}}, tmp_path=tmp_path)
        assert r and "NEXT:" in r["hookSpecificOutput"]["permissionDecisionReason"], cmd
    ok = "agent-browser --session s1 screenshot out.png"
    assert go({"tool_name": "Bash", "tool_input": {"command": ok}}, tmp_path=tmp_path) is None


def test_agent_browser_mixed_with_another_command_is_denied_alone_is_not(tmp_path: Path) -> None:
    for cmd in (
        "agent-browser open http://127.0.0.1:3000/ 2>&1 | tail -2",
        "cd app && agent-browser snapshot",
    ):
        r = go({"tool_name": "Bash", "tool_input": {"command": cmd}}, tmp_path=tmp_path)
        assert r and "alone" in r["hookSpecificOutput"]["permissionDecisionReason"], cmd
    for ok in (
        "agent-browser open http://127.0.0.1:3000/",
        "agent-browser open http://127.0.0.1:3000/ 2>&1",
        "agent-browser snapshot && agent-browser click @e1",
        "pnpm vitest run | tail -5",
    ):
        assert go({"tool_name": "Bash", "tool_input": {"command": ok}}, tmp_path=tmp_path) is None
