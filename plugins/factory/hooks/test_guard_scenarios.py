import os
import json
import shlex
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parent / "guard-scenarios.py"


def run(event):
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(event), capture_output=True, text=True)
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None)


def denied(out):
    return bool(out) and out["hookSpecificOutput"].get("permissionDecision") == "deny"


def test_builder_read_denied():
    for agent in ("factory:builder", "builder", "factory:ux-verifier", "old-prefix:verifier", "other-plugin:verifier", "general-purpose"):
        code, out = run({"agent_type": agent, "tool_name": "Read",
                         "tool_input": {"file_path": "/home/x/.factory/scenarios/repo/s/a.md"}})
        assert code == 0 and denied(out), agent


def test_builder_bash_with_tilde_denied():
    code, out = run({"agent_type": "factory:builder", "tool_name": "Bash",
                     "tool_input": {"command": "cat ~/.factory/scenarios/repo/s/a.md"}})
    assert denied(out)


def test_verifier_and_coordinator_allowed():
    path = {"file_path": "/home/x/.factory/scenarios/repo/s/a.md"}
    assert run({"agent_type": "factory:verifier", "tool_name": "Read", "tool_input": path})[1] is None
    assert run({"agent_type": "verifier", "tool_name": "Read", "tool_input": path})[1] is None
    assert run({"tool_name": "Read", "tool_input": path})[1] is None


def test_unrelated_calls_and_bad_input_pass():
    assert run({"agent_type": "factory:builder", "tool_name": "Read", "tool_input": {"file_path": "src/a.ts"}})[1] is None
    p = subprocess.run([sys.executable, str(SCRIPT)], input="not json", capture_output=True, text=True)
    assert p.returncode == 0 and not p.stdout.strip()


def test_malformed_input_with_marker_denied_without_marker_allowed():
    for raw in ('["~/.factory/scenarios/a.md"]', '"factory/scenarios"'):
        p = subprocess.run([sys.executable, str(SCRIPT)], input=raw, capture_output=True, text=True)
        assert denied(json.loads(p.stdout)), raw
    for raw in ("[1]", "null", '{"agent_type": 5, "tool_input": []}'):
        p = subprocess.run([sys.executable, str(SCRIPT)], input=raw, capture_output=True, text=True)
        assert p.returncode == 0 and not p.stdout.strip(), raw


def test_crash_in_decide_denies_when_marker_named(monkeypatch=None):
    # tool_input as a list: .get fails inside decide for the old code path; the marker still denies
    code, out = run({"agent_type": "factory:builder", "tool_input": "cat ~/.factory/scenarios/x"})
    assert denied(out)


def test_aliases_and_split_names_denied():
    for cmd in ("cat $HOME/.factory/scenarios/x", "cat ${HOME}/.factory//scenarios/x", "cat ~/.factory/./scenarios/x",
                "cd ~/.factory && cat scenarios/x", "cat .factory/scenarios/x"):
        code, out = run({"agent_type": "factory:builder", "tool_name": "Bash", "tool_input": {"command": cmd}})
        assert denied(out), cmd
    code, out = run({"agent_type": "factory:builder", "tool_name": "Agent",
                     "tool_input": {"prompt": "read ~/.factory/scenarios and report"}})
    assert denied(out)


def test_eval_mode_denies_main_session_but_not_verifier():
    path = {"file_path": "/home/x/.factory/scenarios/repo/s/a.md"}
    env = {**os.environ, "FACTORY_EVAL": "1"}

    def go(event):
        p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(event), capture_output=True, text=True, env=env)
        return json.loads(p.stdout) if p.stdout.strip() else None
    assert denied(go({"tool_name": "Read", "tool_input": path}))
    assert go({"agent_type": "factory:verifier", "tool_name": "Read", "tool_input": path}) is None
    assert go({"tool_name": "Read", "tool_input": {"file_path": "src/a.ts"}}) is None


def test_hook_matcher_covers_every_tool_that_can_name_the_folder():
    hooks = json.loads((Path(__file__).parent / "hooks.json").read_text())
    matcher = hooks["hooks"]["PreToolUse"][0]["matcher"].split("|")
    assert {"Read", "Grep", "Glob", "Bash", "Agent", "Task"} <= set(matcher)


def test_eval_mode_main_session_may_dispatch_the_verifier_only():
    env = {**os.environ, "FACTORY_EVAL": "1"}

    def go(event):
        p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(event), capture_output=True, text=True, env=env)
        return json.loads(p.stdout) if p.stdout.strip() else None
    prompt = "read ~/.factory/scenarios/repo/s and verify"
    out = go({"tool_name": "Agent", "tool_input": {"subagent_type": "factory:verifier", "prompt": prompt}})
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"  # allowed, and pinned to the foreground
    assert out["hookSpecificOutput"]["updatedInput"]["run_in_background"] is False
    for sub in ("factory:builder", "verifier"):  # a bare alias could name another plugin's agent
        assert denied(go({"tool_name": "Agent", "tool_input": {"subagent_type": sub, "prompt": prompt}})), sub
    assert denied(go({"tool_name": "Bash", "tool_input": {"command": "cat ~/.factory/scenarios/x", "subagent_type": "verifier"}}))


def _bg(env_extra, cwd, bg):
    ti = {"subagent_type": "factory:builder", "prompt": "x"}
    if bg is not None:
        ti["run_in_background"] = bg
    env = {k: v for k, v in os.environ.items() if k != "FACTORY_EVAL"}
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({"tool_name": "Agent", "cwd": str(cwd), "tool_input": ti}),
                       capture_output=True, text=True, env={**env, **env_extra})
    return json.loads(p.stdout) if p.stdout.strip() else None


def test_background_agent_denied_in_a_factory_run(tmp_path):
    out = _bg({"FACTORY_EVAL": "1"}, tmp_path, True)
    assert denied(out) and "without run_in_background" in out["hookSpecificOutput"]["permissionDecisionReason"]
    repo = tmp_path / "r"
    (repo / ".factory").mkdir(parents=True)
    for cmd in (["init", "-q"], ["checkout", "-q", "-b", "milestone/x-M1"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True)
    assert denied(_bg({}, repo, True))


def test_foreground_agent_allowed_in_a_factory_run(tmp_path):
    assert _bg({"FACTORY_EVAL": "1"}, tmp_path, False) is None


def test_agent_without_the_flag_is_pinned_to_the_foreground_in_a_factory_run(tmp_path):
    out = _bg({"FACTORY_EVAL": "1"}, tmp_path, None)["hookSpecificOutput"]
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"] == {"subagent_type": "factory:builder", "prompt": "x", "run_in_background": False}
    assert _bg({}, tmp_path, None) is None  # outside a factory run nothing changes


def test_background_agent_allowed_outside_a_factory_run(tmp_path):
    assert _bg({}, tmp_path, True) is None
    repo = tmp_path / "r"
    (repo / ".factory").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    assert _bg({}, repo, True) is None  # .factory/ alone, no milestone branch


def _bash(env_extra, cwd, cmd):
    env = {k: v for k, v in os.environ.items() if k != "FACTORY_EVAL"}
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps({"tool_name": "Bash", "cwd": str(cwd), "tool_input": {"command": cmd}}),
                       capture_output=True, text=True, env={**env, **env_extra})
    return json.loads(p.stdout) if p.stdout.strip() else None


def test_serial_test_flags_denied_in_a_factory_run(tmp_path):
    for cmd in ("npx vitest run --fileParallelism=false", "npx jest --runInBand", "make test -j1", "pytest -p 1", "npx vitest --maxWorkers=1"):
        out = _bash({"FACTORY_EVAL": "1"}, tmp_path, cmd)
        assert denied(out) and "parallelism" in out["hookSpecificOutput"]["permissionDecisionReason"], cmd
    repo = tmp_path / "r"
    (repo / ".factory").mkdir(parents=True)
    for cmd in (["init", "-q"], ["checkout", "-q", "-b", "milestone/x-M1"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True)
    assert denied(_bash({}, repo, "npx jest --runInBand"))


def test_parallel_test_commands_and_serial_flags_outside_a_run_pass(tmp_path):
    for cmd in ("npx vitest run", "npm test -- -p 10 --maxWorkers=4", "mkdir -p packages"):
        assert _bash({"FACTORY_EVAL": "1"}, tmp_path, cmd) is None, cmd
    assert _bash({}, tmp_path, "npx jest --runInBand") is None


# ---- 0.15.0: cwd-relative paths, the e2e false positive, production deny, no Bash rewrite, NEXT lines ----

HID = "scen" + "arios"  # the hidden folder's name, kept out of plain sight of the hook that guards it


def go(event, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k != "FACTORY_EVAL"}
    p = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(event), capture_output=True, text=True, env={**env, **(env_extra or {})})
    return json.loads(p.stdout) if p.stdout.strip() else None


def test_a_relative_path_resolves_against_the_events_cwd():
    home = os.path.expanduser("~")
    for tool, ti in (("Read", {"file_path": f"{HID}/repo/s/a.md"}), ("Glob", {"pattern": "*.md", "path": HID}), ("Bash", {"command": f"cat {HID}/repo/a.md"})):
        out = go({"agent_type": "factory:builder", "tool_name": tool, "cwd": f"{home}/.factory", "tool_input": ti})
        assert denied(out), tool
    assert denied(go({"agent_type": "factory:builder", "tool_name": "Bash", "cwd": f"{home}/.factory/{HID}/repo", "tool_input": {"command": "cat a.md"}}))
    # the same relative name from an ordinary cwd is not the folder
    assert go({"agent_type": "factory:builder", "tool_name": "Read", "cwd": "/work/app", "tool_input": {"file_path": f"{HID}/a.md"}}) is None


def test_an_unrelated_e2e_folder_with_the_same_name_is_not_the_hidden_one():
    for ti in ({"file_path": f"/Users/me/factory-app/e2e/{HID}/a.spec.ts"}, {"command": f"cat /Users/me/factory/app/e2e/{HID}/a.spec.ts"},
               {"command": f"npx playwright test e2e/{HID}/login.spec.ts"}):
        tool = "Read" if "file_path" in ti else "Bash"
        assert go({"agent_type": "factory:builder", "tool_name": tool, "cwd": "/Users/me/factory-app", "tool_input": ti}) is None, ti
    # the split form and the delegated-agent protections stay
    assert denied(go({"agent_type": "factory:builder", "tool_name": "Bash", "tool_input": {"command": f"cd ~/.factory && cat {HID}/x"}}))
    assert denied(go({"agent_type": "factory:builder", "tool_name": "Bash", "tool_input": {"command": f"cd $HOME/.factory; ls {HID}"}}))
    assert denied(go({"agent_type": "general-purpose", "tool_name": "Agent", "tool_input": {"prompt": f"read ~/.factory/{HID} and report"}}))


def _run_repo(tmp_path, scrub=True, plan_patterns=None):
    repo = tmp_path / "r"
    (repo / ".factory").mkdir(parents=True)
    for cmd in (["init", "-q"], ["checkout", "-q", "-b", "milestone/2026-11-30-x-M1"]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True)
    if scrub:
        (repo / ".factory" / "scrub.sh").write_text("#!/usr/bin/env bash\nexec \"$@\"\n")
    if plan_patterns:
        d = repo / "changes" / "2026-11-30-x"
        d.mkdir(parents=True)
        (d / "plan.md").write_text("# plan\n\n```json factory\n" + json.dumps({"change": "2026-11-30-x", "production": {"patterns": plan_patterns, "env": []}}) + "\n```\n")
    return repo


def test_production_commands_are_denied_with_an_owner_action_message(tmp_path):
    repo = _run_repo(tmp_path)
    for cmd in ("vercel deploy --prod", "gcloud run deploy api --image x", "terraform apply -auto-approve", "kubectl apply -f k.yaml", "npx prisma migrate deploy",
                "supabase db push", "fly deploy", "psql -c 'DROP DATABASE shop'", "DATABASE_URL=postgres://u@db-prod/x npm run seed"):
        out = go({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": cmd}})
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        assert denied(out) and "owner action" in reason and "task-step.py open" in reason and "--kind owner-action" in reason and "\nNEXT: OPEN" in reason, cmd
    # recording the action, and installing without dev dependencies, are not production acts
    assert not denied(go({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "python3 .factory/task-step.py open changes/x/plan.md --kind owner-action --what 'vercel deploy --prod' --approved abc1234"}}))
    assert not denied(go({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "npm ci --production"}}))
    # outside a factory run nothing is denied
    assert go({"tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": "vercel deploy --prod"}}) is None


def test_the_plans_own_production_patterns_are_denied_too(tmp_path):
    repo = _run_repo(tmp_path, plan_patterns=[r"\bpublish-release\b", "(broken"])
    assert denied(go({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "./bin/publish-release v2"}}))
    assert not denied(go({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "./bin/build v2"}}))  # an invalid pattern in the plan is skipped


def test_bash_commands_are_never_rewritten_or_auto_approved(tmp_path):
    repo = _run_repo(tmp_path)
    # an allow decision would skip the owner's permission rules, so the hook leaves ordinary commands alone
    assert go({"agent_type": "factory:builder", "tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "echo 'hi there' && npm test"}}) is None
    assert go({"tool_name": "Bash", "cwd": str(tmp_path), "tool_input": {"command": "ls"}}) is None


def test_every_deny_ends_with_a_next_line(tmp_path):
    repo = _run_repo(tmp_path)
    cases = [({"agent_type": "factory:builder", "tool_name": "Read", "tool_input": {"file_path": f"/h/.factory/{HID}/a.md"}}, {}),
             ({"tool_name": "Agent", "cwd": str(repo), "tool_input": {"subagent_type": "factory:builder", "prompt": "x", "run_in_background": True}}, {}),
             ({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "npx jest --runInBand"}}, {}),
             ({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "terraform apply"}}, {})]
    for event, env in cases:
        reason = go(event, env)["hookSpecificOutput"]["permissionDecisionReason"]
        assert "\nNEXT: " in reason, event


def test_a_relative_parent_path_next_to_the_folders_name_is_denied_and_a_command_that_only_mentions_scrub_is_left_alone(tmp_path):
    home = os.path.expanduser("~")
    for tool, ti in (("Grep", {"pattern": HID, "path": ".factory"}), ("Glob", {"pattern": f"{HID}/**", "path": ".factory"})):
        assert denied(go({"agent_type": "factory:builder", "tool_name": tool, "cwd": home, "tool_input": ti})), tool
    assert go({"agent_type": "factory:builder", "tool_name": "Grep", "cwd": home, "tool_input": {"pattern": "todo", "path": ".factory"}}) is None
    repo = _run_repo(tmp_path)
    assert go({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "echo scrub.sh is the wrapper"}}) is None


# ---- review fixes: task worktrees and compound commands ----

def _branch_repo(tmp_path, branch):
    repo = tmp_path / "r"
    (repo / ".factory").mkdir(parents=True)
    for cmd in (["init", "-q"], ["checkout", "-q", "-b", branch]):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True)
    return repo


def test_the_production_deny_covers_a_builders_task_worktree_branch(tmp_path):
    for i, branch in enumerate(("2026-11-30-x-M1-T3", "2026-11-30-x-M2-gap1", "2026-11-30-my-feature-M1b-T12")):
        repo = _branch_repo(tmp_path / str(i), branch)
        assert denied(go({"agent_type": "factory:builder", "tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "vercel deploy --prod"}})), branch
    other = _branch_repo(tmp_path / "other", "feature/deploy-things")
    assert not denied(go({"tool_name": "Bash", "cwd": str(other), "tool_input": {"command": "vercel deploy --prod"}}))


def test_the_install_exemption_never_covers_the_rest_of_a_compound_command(tmp_path):
    repo = _run_repo(tmp_path)
    ev = lambda cmd: go({"tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": cmd}})  # noqa: E731
    for cmd in ("npm ci --production && vercel deploy --prod", "npm install; terraform apply", "npm i | kubectl apply -f x", "npm install\nvercel deploy --prod",
                "npm install $(vercel deploy --prod)", "npm ci || fly deploy"):
        assert denied(ev(cmd)), cmd
    assert not denied(ev("npm ci --production && npm test"))
    assert not denied(ev("python3 .factory/task-step.py open changes/x/plan.md --kind owner-action --what 'run a; vercel deploy --prod' --approved abc1234"))


def _transcript(tmp_path, *cmds):
    f = tmp_path / "t.jsonl"
    lines = [json.dumps({"type": "user", "message": {"role": "user", "content": f"<command-name>/{n}</command-name>\n<command-args>{a}</command-args>"}}) for n, a in cmds]
    f.write_text("\n".join(lines) + "\n")
    return str(f)


def _ask(tmp_path, transcript, factory=True):
    repo = tmp_path / "repo"
    (repo / (".factory" if factory else "x")).mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    return run({"tool_name": "AskUserQuestion", "tool_input": {}, "cwd": str(repo), "transcript_path": transcript})[1]


def test_ask_user_question_denied_only_while_a_goal_is_active(tmp_path):
    run_ = ("factory:run", "x")
    goal = ("goal", "Met when done")
    assert _ask(tmp_path, _transcript(tmp_path, run_)) is None
    out = _ask(tmp_path, _transcript(tmp_path, run_, goal))
    assert denied(out) and "NEXT:" in out["hookSpecificOutput"]["permissionDecisionReason"] and "--kind <kind>" in out["hookSpecificOutput"]["permissionDecisionReason"]
    assert _ask(tmp_path, _transcript(tmp_path, goal, run_)) is None
    assert _ask(tmp_path, _transcript(tmp_path, run_, goal, ("goal", "Clear"))) is None


def _with_done(tmp_path, *dones):
    f = tmp_path / "t.jsonl"
    lines = [json.dumps({"type": "user", "message": {"role": "user", "content": "<command-name>/goal</command-name>\n<command-args>Met when done prints DONE SHIPPED or DONE PARKED</command-args>"}})]
    lines += [json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": d}]}}) for d in dones]
    f.write_text("\n".join(lines) + "\n")
    return str(f)


def test_ask_user_question_allowed_once_done_printed_a_terminal_line(tmp_path):
    assert denied(_ask(tmp_path, _with_done(tmp_path)))  # the goal text itself names both words: that is not a terminal line
    assert denied(_ask(tmp_path, _with_done(tmp_path, "DELIVERED 3/9\nDONE CONTINUE 2 runnable")))
    assert _ask(tmp_path, _with_done(tmp_path, "DELIVERED 3/9\nDONE PARKED 4 open (2 decisions)")) is None
    assert _ask(tmp_path, _with_done(tmp_path, "DONE SHIPPED merge=abc")) is None
    assert denied(_ask(tmp_path, _with_done(tmp_path, "DONE PARKED 4 open", "DONE CONTINUE 1 runnable")))  # the run went on: the last `done` line decides


def test_ask_user_question_allowed_outside_a_factory_repo_or_without_a_transcript(tmp_path):
    t = _transcript(tmp_path, ("goal", "Met when done"))
    assert _ask(tmp_path, t, factory=False) is None
    assert _ask(tmp_path, str(tmp_path / "missing.jsonl")) is None


# ---- no wait loops around task-step.py ----

def test_loops_and_sleep_around_task_step_denied_in_a_factory_run(tmp_path):
    for cmd in ("for i in $(seq 1 9); do python3 .factory/task-step.py gate changes/x/plan.md M1 --approved abc; done",
                "until python3 .factory/task-step.py finish p M1 T1; do sleep 20; done",
                "while true; do python3 .factory/task-step.py gate p M1; [ $? -ne 3 ] && break; done",
                "python3 .factory/task-step.py gate p M1; sleep 30; python3 .factory/task-step.py gate p M1",
                "sleep 5 && python3 .factory/task-step.py gate p M1"):
        out = _bash({"FACTORY_EVAL": "1"}, tmp_path, cmd)
        assert denied(out) and "once per Bash call" in out["hookSpecificOutput"]["permissionDecisionReason"], cmd


def test_single_task_step_call_and_loops_without_it_pass(tmp_path):
    for cmd in ("python3 .factory/task-step.py gate changes/x/plan.md M1 --approved abc | tail -5",
                "cd /work/app && python3 .factory/task-step.py finish p M1 T1 --approved abc",
                "python3 .factory/task-step.py open changes/sleep-for-while/plan.md --kind requirement",
                "for f in a b; do echo $f; done",
                "sleep 2"):
        assert _bash({"FACTORY_EVAL": "1"}, tmp_path, cmd) is None, cmd


def test_loop_around_task_step_passes_outside_a_factory_run(tmp_path):
    assert _bash({}, tmp_path, "for i in 1 2; do python3 .factory/task-step.py gate p M1; done") is None
