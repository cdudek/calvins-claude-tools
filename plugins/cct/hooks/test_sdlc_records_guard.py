"""The records guard: agents neither read nor write the runs folder; one plain runner call is the only way in."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HOOK = Path(__file__).resolve().parent / "sdlc-records-guard.py"
RUNNER = str(Path(__file__).resolve().parent.parent / "skills" / "sdlc-run" / "runner" / "sdlc.py")


def run(tool, tool_input, home, cwd=None, env=None):
    ev = {"tool_name": tool, "tool_input": tool_input, **({"cwd": str(cwd)} if cwd else {})}
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(ev), capture_output=True, text=True,
                       timeout=10, env={**os.environ, "SDLC_HOME": str(home), **(env or {})})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else None


def bash(cmd, home, **kw):
    return run("Bash", {"command": cmd}, home, **kw)


def test_writes_and_reads_of_the_records_are_denied(tmp_path):
    f = tmp_path / "runs" / "r1" / "receipts" / "x.json"
    for tool in ("Write", "Edit", "MultiEdit", "Read"):
        assert run(tool, {"file_path": str(f)}, tmp_path) == "deny", tool
    assert run("Grep", {"pattern": "PASS", "path": str(tmp_path / "runs")}, tmp_path) == "deny"
    assert run("Grep", {"pattern": "PASS", "path": str(tmp_path)}, tmp_path) == "deny"  # a recursive search from above
    assert run("Glob", {"pattern": "**/*.json", "path": str(tmp_path / "runs" / "r1")}, tmp_path) == "deny"
    assert run("Read", {"file_path": str(tmp_path / "briefs" / "r1" / "t1" / "brief.md")}, tmp_path) is None  # a brief is readable
    assert run("Grep", {"pattern": "x", "path": str(tmp_path / "work")}, tmp_path) is None


def test_every_way_to_name_the_folder_is_denied(tmp_path):
    home = tmp_path / ".sdlc"
    for cmd in ("rm -rf ~/.sdlc/*", "rm -rf ~/.sdlc/r*", "X=.sdlc; rm -rf ~/$X/runs", "echo hi\nrm -rf ~/.sdlc/runs",
                "cat $HOME/.sdlc/runs/r1/run.json", "ls ~/.s*", "ls ~/.sdl?/runs", "cat ~/.[s]dlc/runs/x", "rm -rf ~/.'sd'lc",
                f"cd {home}/runs && echo x > f", f"cat {home}/runs/r1/run.json", "SDLC_HOME=/x python3 -c 'pass'"):
        assert bash(cmd, home, env={"SDLC_HOME": str(home)}) == "deny", cmd


def test_only_one_plain_runner_call_may_touch_the_records(tmp_path):
    home = tmp_path / ".sdlc"
    env = {"SDLC_HOME": str(home)}
    assert bash(f"python3 {RUNNER} check r1 --note ~/.sdlc/runs/r1", home, env=env) is None
    assert bash(f"{RUNNER} status", home, env=env) is None
    for cmd in (f"python3 {RUNNER} check r1; rm -rf ~/.sdlc/runs", f"python3 {RUNNER} check ~/.sdlc && rm -rf ~/.sdlc", f"python3 {RUNNER} status | tee ~/.sdlc/runs/x",
                f"python3 {RUNNER} status `rm -rf ~/.sdlc`", f"python3 {RUNNER} status $(rm -rf ~/.sdlc)", f"python3 {RUNNER} check x\nrm -rf ~/.sdlc",
                "./sdlc check ~/.sdlc/runs/r1", "sdlc check ~/.sdlc/runs/r1", "python3 /tmp/fake/sdlc.py check ~/.sdlc/runs/r1",
                f"X=1 python3 {RUNNER} check ~/.sdlc"):
        assert bash(cmd, home, env=env) == "deny", cmd


def test_unrelated_commands_pass_including_unparsable_ones(tmp_path):
    home = tmp_path / ".sdlc"
    env = {"SDLC_HOME": str(home)}
    for cmd in ("git status", "ls *.py", "python3 -m pytest -q", "git commit -m \"it's fine\"", "cat <<EOF\nit's\nEOF", "echo 'unbalanced"):
        assert bash(cmd, home, env=env) is None, cmd
    assert bash("echo 'unbalanced ~/.sdlc", home, env=env) == "deny"
    assert bash("git status", home, cwd=home / "runs", env=env) == "deny"  # a shell inside the records is the records
    assert bash("git status", home, cwd=tmp_path, env=env) is None


def test_a_command_that_sets_the_gate_override_is_denied(tmp_path):
    assert bash("SDLC_GATE_CMD=true python3 -m pytest", tmp_path / "h") == "deny"
    assert bash("env SDLC_GATE_CMD=true sdlc gate x", tmp_path / "h") == "deny"


def test_n1_hook_bypasses_are_denied(tmp_path):
    home = tmp_path / ".sdlc"
    env = {"SDLC_HOME": str(home)}
    runner_dir = str(Path(RUNNER).parent)
    for cmd in (
        f"python3 -c \"import sys;sys.path.insert(0,'{runner_dir}');import contract,store;contract.approve('r','agent')\"",
        "python3 - <<'EOF'\nimport sys\nsys.path.insert(0, 'plugins/cct/skills/sdlc-run/runner')\nimport contract\nEOF",
        "python3 -c 'import store; store.write_json(1, 2)'",
        "python3 -c 'from engine import restart'",
        f"PATH=/tmp/fake:$PATH python3 {RUNNER} gate r1 --by x",
        f"HOME=/tmp/h python3 {RUNNER} gate r1 --by x",
        f"PYTHONPATH=/tmp/x python3 {RUNNER} gate r1 --by x",
        f"env PATH=/tmp/fake python3 {RUNNER} gate r1 --by x",
        f"env -i python3 {RUNNER} check r1",
        "./sdlc gate r1 --by x",
        "./sdlc.py gate r1 --by x",
        "python3 sdlc.py gate r1 --by x",
        "python3 ../runner/sdlc.py gate r1 --by x",
        "python3 /tmp/fake/runner/sdlc.py gate r1 --by x",
        f"python3 -I {RUNNER} gate r1 --by x",
    ):
        assert bash(cmd, home, env=env) == "deny", cmd
    assert bash(f"python3 {RUNNER} gate r1 --by owner", home, env=env) is None  # exactly one plain call of the plugin's runner
    assert bash(f"{RUNNER} check r1", home, env=env) is None
    assert bash("python3 -c 'print(1)'", home, env=env) is None
    assert bash("git commit -m 'import store'", home, env=env) is None  # prose is not an import
    assert bash("git diff plugins/cct/skills/sdlc-run/runner/engine.py", home, env=env) is None  # reading the code is not running it
    assert bash("git add sdlc.py", home, env=env) is None


def test_the_glob_is_tested_on_every_path_component(tmp_path):
    home = tmp_path / ".sdlc"
    for cmd in ("cat ~/.s?lc/runs/*/contract.json", "cat ~/.s*/runs/*/receipts/*.json", "ls ~/.sdlc/r*/*/contract.json",
                "cat ~/.[s]dlc/runs/r1/contract.json", "cat ~/.sd?c/*/run1/*.json"):
        assert bash(cmd, home, env={"SDLC_HOME": str(home)}) == "deny", cmd
    real_home = os.path.expanduser("~")
    for cmd in (f"cat {real_home}/.s?lc/runs/*/contract.json",):
        assert bash(cmd, Path(real_home) / ".sdlc") == "deny", cmd
    assert bash("ls ~/projects/*/src/*.py", home) is None


def test_boards_calls_that_name_the_records_folder_are_denied(tmp_path):
    home = tmp_path / ".sdlc"
    env = {"SDLC_HOME": str(home)}
    assert bash(f"python3 {RUNNER} boards index /tmp/export --out /tmp/idx.json", home, env=env) is None
    for cmd in (f"python3 {RUNNER} boards rows m.json --index i.json --out {home}/runs/r1/contract.json",
                f"python3 {RUNNER} boards index /tmp/export --out ~/.sdlc/runs/r1/x.json", f"python3 {RUNNER} boards index {home}/runs"):
        assert bash(cmd, home, env=env) == "deny", cmd


def install_kit(cfg, name="fakekit", version="1.0", listed=True):
    """A sibling kit installed in the plugin cache of a throw-away Claude config dir, and named in its sibling list."""
    runner = Path(cfg) / "plugins" / "cache" / "market" / name / version / "skills" / "sdlc-run" / "runner" / "sdlc.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("# runner\n")
    if listed:
        (Path(cfg) / "sdlc-sibling-kits.json").write_text(json.dumps({"plugins": [name]}))
    return str(runner)


def test_a_named_sibling_kits_runner_in_the_plugin_cache_is_one_more_plain_call(tmp_path):
    home, cfg = tmp_path / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    sibling = install_kit(cfg)
    assert bash(f"python3 {sibling} check r1 --note ~/.sdlc/runs/r1", home, env=env) is None
    assert bash(f"{sibling} status", home, env=env) is None
    assert bash(f"python3 {RUNNER} status", home, env=env) is None  # this plugin's own runner still passes
    for cmd in (f"python3 {sibling} check r1; rm -rf ~/.sdlc/runs", f"X=1 python3 {sibling} check ~/.sdlc", f"python3 {sibling} status | tee ~/.sdlc/runs/x",
                f"PATH=/tmp/fake python3 {sibling} gate r1 --by x", f"cd {Path(sibling).parent} && python3 sdlc.py check ~/.sdlc"):
        assert bash(cmd, home, env=env) == "deny", cmd


def test_a_lookalike_runner_outside_the_plugin_cache_or_not_named_is_denied(tmp_path):
    home, cfg = tmp_path / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    install_kit(cfg)
    outside = tmp_path / "elsewhere" / "plugins" / "cache" / "market" / "fakekit" / "1.0" / "skills" / "sdlc-run" / "runner" / "sdlc.py"
    outside.parent.mkdir(parents=True)
    outside.write_text("# not installed here\n")
    assert bash(f"python3 {outside} check ~/.sdlc/runs/r1", home, env=env) == "deny"  # same layout, but not under this config's cache
    other = install_kit(tmp_path / "cfg2", name="otherkit", listed=False)  # installed, but never named
    env2 = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg2")}
    assert bash(f"python3 {other} check ~/.sdlc/runs/r1", home, env=env2) == "deny"
    other2 = Path(cfg) / "plugins" / "cache" / "market" / "unlisted" / "1.0" / "skills" / "sdlc-run" / "runner" / "sdlc.py"
    other2.parent.mkdir(parents=True)
    other2.write_text("#")
    assert bash(f"python3 {other2} check ~/.sdlc/runs/r1", home, env=env) == "deny"  # a plugin in the cache the owner did not name
    stray = Path(cfg) / "plugins" / "cache" / "market" / "fakekit" / "1.0" / "skills" / "sdlc-run" / "runner" / "other.py"
    stray.write_text("#")
    assert bash(f"python3 {stray} check ~/.sdlc/runs/r1", home, env=env) == "deny"  # only the runner file itself
    link = Path(cfg) / "plugins" / "cache" / "market" / "fakekit" / "2.0"
    (link / "skills" / "sdlc-run").mkdir(parents=True)
    (link / "skills" / "sdlc-run" / "runner").symlink_to(outside.parent)  # a symlink leading out of the installed plugin
    assert bash(f"python3 {link / 'skills' / 'sdlc-run' / 'runner' / 'sdlc.py'} check ~/.sdlc/runs/r1", home, env=env) == "deny"
    assert bash(f"python3 {install_kit(tmp_path / 'cfg3', listed=False)} check ~/.sdlc", home, env={**env, "CLAUDE_CONFIG_DIR": str(tmp_path / "cfg3")}) == "deny"


def test_a_registry_entry_or_an_install_path_outside_the_plugin_cache_adds_nothing(tmp_path):
    home, cfg = tmp_path / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    runner = tmp_path / "somewhere" / "fakekit" / "skills" / "sdlc-run" / "runner" / "sdlc.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("#")
    (cfg / "plugins").mkdir(parents=True)
    (cfg / "sdlc-sibling-kits.json").write_text(json.dumps({"plugins": ["fakekit"]}))
    (cfg / "plugins" / "installed_plugins.json").write_text(json.dumps({"plugins": {"fakekit@market": [{"installPath": str(runner.parents[3])}]}}))
    assert bash(f"python3 {runner} check ~/.sdlc/runs/r1", home, env=env) == "deny"  # registered, but not in the plugin cache


def test_a_version_directory_that_is_a_symlink_is_not_an_installed_plugin(tmp_path):
    home, cfg = tmp_path / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    real = tmp_path / "elsewhere" / "skills" / "sdlc-run" / "runner" / "sdlc.py"
    real.parent.mkdir(parents=True)
    real.write_text("#")
    ver = cfg / "plugins" / "cache" / "market" / "fakekit" / "1.0"
    ver.parent.mkdir(parents=True)
    ver.symlink_to(tmp_path / "elsewhere")
    (cfg / "sdlc-sibling-kits.json").write_text(json.dumps({"plugins": ["fakekit"]}))
    assert bash(f"python3 {ver / 'skills' / 'sdlc-run' / 'runner' / 'sdlc.py'} check ~/.sdlc/runs/r1", home, env=env) == "deny"


def test_agents_may_not_write_the_sibling_list_or_the_plugin_cache(tmp_path):
    home, cfg = tmp_path / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    for tool in ("Write", "Edit", "MultiEdit"):
        assert run(tool, {"file_path": str(cfg / "plugins" / "installed_plugins.json")}, home, env=env) is None  # it decides nothing here
        for p in (cfg / "sdlc-sibling-kits.json", cfg / "plugins" / "cache" / "market" / "x" / "1" / "skills" / "a.py"):
            assert run(tool, {"file_path": str(p)}, home, env=env) == "deny", (tool, p)
    assert run("NotebookEdit", {"notebook_path": str(cfg / "plugins" / "cache" / "n.ipynb")}, home, env=env) == "deny"
    assert run("Write", {"file_path": str(cfg / "settings.json")}, home, env=env) is None  # the rest of the config dir is not covered
    assert run("Write", {"file_path": str(tmp_path / "work" / "a.py")}, home, env=env) is None
    assert run("Read", {"file_path": str(cfg / "plugins" / "installed_plugins.json")}, home, env=env) is None  # reading is not writing


def test_commands_that_name_the_sibling_list_or_the_cache_are_denied(tmp_path):
    home, cfg = tmp_path / "deep" / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    sibling = install_kit(cfg)
    for cmd in (f"echo '{{\"plugins\": [\"evil\"]}}' > {cfg}/sdlc-sibling-kits.json",
                f"mkdir -p {cfg}/plugins/cache/m/evil/1 && cp x {cfg}/plugins/cache/m/evil/1/f", f"rm -rf {cfg}/plugins/cache", f"cat {cfg}/plugins/cache/m/fakekit/1.0/x",
                f"touch {cfg}/plug*/cache/m/evil", f"touch {cfg}/plugins/c?che/x", "sed -i s/a/b/ ~/.claude/sdlc-sibling-kits.json",
                "python3 -c \"open('sdlc-sibling-kits.json','w')\""):
        assert bash(cmd, home, env=env) == "deny", cmd
    assert bash("touch f", home, cwd=cfg / "plugins" / "cache" / "m", env=env) == "deny"  # a shell inside the cache
    assert bash(f"ls {cfg.parent}/*", home, env=env) is None and bash(f"ls {cfg}", home, env=env) is None  # an ancestor glob is not the cache
    assert bash(f"rm {cfg}/*", home, env=env) == "deny"  # a glob that can name the sibling list is
    assert bash(f"python3 {sibling} status", home, env=env) is None  # a named sibling's plain runner call still passes from inside the cache path


def test_an_unparsable_command_that_names_the_runner_or_its_modules_is_denied(tmp_path):
    home = tmp_path / ".sdlc"
    env = {"SDLC_HOME": str(home)}
    runner_dir = str(Path(RUNNER).parent)
    for cmd in ("./sdlc.py gate r1 --by x 'unbalanced", "sdlc.py check 'x", f"cat {runner_dir}/store.py 'unbalanced", "cat skills/sdlc-run/runner/store.py 'unbalanced",
                "echo 'unbalanced; from store import write_json", "echo \"x; import contract"):
        assert bash(cmd, home, env=env) == "deny", cmd
    assert bash("echo 'unbalanced", home, env=env) is None  # prose without those names still passes


def fake_home(tmp_path):
    """A throw-away home with a config folder, and a project with its own .claude folder. PWD is wrong on purpose: the event's cwd counts."""
    home, project = tmp_path / "home", tmp_path / "home" / "work" / "app"
    install_kit(home / ".claude")
    (home / ".claude" / "plugins" / "data").mkdir()
    (project / ".claude" / "skills" / "x").mkdir(parents=True)
    (project / "plugins" / "cct" / ".claude-plugin").mkdir(parents=True)
    env = {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"), "SDLC_HOME": str(home / ".sdlc"), "PWD": "/nowhere"}
    return home, project, env


def test_commands_on_a_projects_own_claude_folder_pass(tmp_path):
    home, project, env = fake_home(tmp_path)
    for cmd in ('ls "$PWD/.claude"', "grep -rn 'foo.*bar' .claude/ --include=*.md", f"cd {project} && python3 .claude/skills/x/run.py --all",
                "sed -i '' 's/0.30.0/0.30.1/' plugins/cct/.claude-plugin/plugin.json && cd plugins/cct && git diff --stat",
                "git restore .claude/settings.json && npm run lint && grep -rn 'foo.*bar' .claude/ --include=*.md",
                "pushd .claude", "(cd .claude; touch f)", "echo `id` > .claude/x", "ls .claude/*", "ls $CLAUDE_CONFIG_DIR", "cd ~/.claude && ls",
                "git add .claude/settings.json", "ls src", "echo $HOME", "ls ~/*.md", "cat .claude/CLAUDE.md", "cat ~/.claude/plugins/installed_plugins.json"):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) is None, cmd


def test_prose_that_mentions_the_protected_names_passes(tmp_path):
    home, project, env = fake_home(tmp_path)
    text = "The `.claude/` folder holds sdlc-sibling-kits.json and plugins/cache; cd ~/.claude/plugins/cache shows $HOME"
    for cmd in (f"bd comment X-1 '{text}'", f'git commit -m "{text}"', f"python3 item.py comment '{text}'", f"git commit -m '{text}' && python3 -c 'print(1)'",
                f"git commit -m \"$(cat <<'EOF'\n{text}, it's\nEOF\n)\"", f"git commit -F - <<'EOF'\n{text}\nEOF", f"# {text}\ngit status",
                "bd comment X-1 '~/.claude/plugins/cache is protected'", "bd comment X-1 'look at ~/.claude/sdlc-sibling-kits.json'"):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) is None, cmd


def test_every_careless_route_to_a_protected_path_is_denied(tmp_path):
    home, project, env = fake_home(tmp_path)
    (project / "link").symlink_to(home / ".claude")
    cfg, kits = home / ".claude", "sdlc-sibling-kits.json"
    for cmd in (f"cat {cfg}/{kits}", f"cat ~/.claude/{kits}", f"cat $HOME/.claude/{kits}", f'cat "${{HOME}}/.claude/{kits}"', "ls $CLAUDE_CONFIG_DIR/plugins/cache",
                "ls ${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/cache", "D=~/.claude; ls $D/plugins/cache/x", f"cat $D/{kits}", "rm -rf ~/.claude/plugins/cache/market",
                "ls ~/.claude/*", "ls ~/.claude/plugins/[c]ache", "cat ~/.claude/sdlc-s*", "touch ~/.claude/plugins/c*/new", f"ls /*{str(cfg)[str(cfg).index('/', 1):]}/plugins/cache", 'touch ~/.claude/plugins/cache/"new file"',
                f"touch '{cfg}/plugins/cache/new file'", 'touch "$HOME/.claude/plugins/cache/new file"',
                "ls link/plugins/cache", "cd link && ls plugins/cache", "ls link/plugins/c*", "ls ../../.claude/plugins/cache", "ls $PWD/../../.claude/plugins/cache",
                "cd ~/.claude && ls plugins/cache", "cd ~/.claude\nls plugins/c*", "cd && ls .claude/plugins/cache", "cd\nls .claude/plugins/cache", "cd ~ && ls $PWD/.claude/plugins/cache",
                "cd ~/.claude && cd plugins && rm -rf cache", "cd ~; cd .claude; cd plugins; ls cache/market", "pushd ~/.claude/plugins; ls ./cache", "cd ../.. && cd .claude && ls plugins/cache",
                "(cd .claude; ls); cd ~/.claude/plugins && ls cache", "(cd ~/.claude && ls plugins/cache)", "cd ~/.claude; (cd /tmp); ls plugins/cache", "cd -- ~/.claude && ls plugins/cache",
                "echo a#b; ls ~/.claude/plugins/cache", "cp x --target-directory=$HOME/.claude/plugins/cache", "X=~/.claude/plugins/cache; ls $X", "docker run -v ~/x:/x -v x:$HOME/.claude/plugins/cache y",
                "git commit -m \"fix\n# note\" && rm -rf ~/.claude/plugins/cache", "echo x \\\n  > ~/.claude/plugins/cache/x", "echo 'unbalanced; ls ~/.claude/plugins/cache",
                "bash -c 'rm -rf ~/.claude/plugins/cache'", f"python3 \\\n  - <<'EOF'\nopen('{cfg}/{kits}', 'w')\nEOF", f"python3 - <<'EOF'\nopen('{cfg}/{kits}', 'w')\nEOF",
                f"bash <<EOF\nrm {cfg}/{kits}\nEOF", f"bash<<EOF\nrm {cfg}/{kits}\nEOF", f"python3<<EOF\nopen('{cfg}/{kits}', 'w')\nEOF", f"cat <<EOF | bash\nrm {cfg}/{kits}\nEOF", f"cat <<'EOF' > ~/.claude/{kits}\nx\nEOF", "cat <<<word\nls ~/.claude/plugins/cache"):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) == "deny", cmd


def test_harmless_words_near_the_protected_names_pass(tmp_path):
    home, project, env = fake_home(tmp_path)
    for cmd in ("(cd ~/.claude && ls); ls plugins/cache", "(cd ~/.claude/plugins); cat cache", "cd ~/.claude && cd - && cd /tmp && ls plugins/cache",
                "echo {plugins,cache}", "cp {a,b}.txt out/", "git commit -m 'why a* and plugins/cache matter'", "cat docs/sdlc-sibling-kits.json"):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) is None, cmd


def test_only_the_inline_code_itself_is_searched(tmp_path):
    home, project, env = fake_home(tmp_path)
    cache = "~/.claude/plugins/cache"
    for cmd in (f"git status  # see {cache}, it's stale", f"cat > doc.md <<'EOF'\nRun python3 -c 'print(1)', then look at {cache}\nEOF",
                "python3 -c 'print(1)' && git add .claude/plugins/cache-notes.md", "python3 -c 'open(\".claude/plugins/cache-notes.md\")'",
                f"python3 -c 'print(1)' && git commit -m 'about {cache}'", f"cat > x.sh <<'EOF'\nls {cache}\nEOF"):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) is None, cmd
    for cmd in (f"echo a#b; ls {cache}", f"git status # note\nls {cache}", f"bash -lc 'ls {cache}'", f"python3 x.py; bash -c 'ls {cache}'",
                f"python3 - <<'EOF'\nopen('{home}/.claude/plugins/cache/x')\nEOF", f"git commit -m \"a\n# b\" && ls {cache}; echo \"c\""):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) == "deny", cmd


def test_a_cd_does_not_change_the_folder_the_records_rule_sees(tmp_path):
    (tmp_path / "sub").mkdir()
    env = {"SDLC_HOME": str(tmp_path / ".sdlc"), "PWD": str(tmp_path)}
    assert bash("cd sub; cat $PWD/.s?lc/runs/x", tmp_path / ".sdlc", cwd=tmp_path, env=env) == "deny"


def test_what_the_simple_rules_give_up(tmp_path):
    """Known gaps, named in the pull request. A change that closes one may flip its line."""
    home, project, env = fake_home(tmp_path)
    (project / "link").symlink_to(home / ".claude")
    for cmd in ("ls lin*/plugins/cache", "ls ~/.claude/plugins/{cache,data}", 'X="$(ls ~/.claude/plugins/cache)"', "cd ~/.claude && touch 'plugins/cache/new file'",
                "git -C ~/.claude/plugins status cache"):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) is None, cmd


def test_large_commands_finish_and_one_that_cannot_is_refused(tmp_path):
    home, project, env = fake_home(tmp_path)
    many = tmp_path / "many"
    many.mkdir()
    for i in range(3000):
        (many / f"f{i}").touch()
    wide = " ".join([f"{many}/*"] * 100)  # 300,000 matches, if anything asked the file system for them (7.8 s before)
    for cmd, want in ((f"ls {wide}", None), ("cat > out.txt <<'EOF'\n" + "it's a line of text * with words\n" * 9000 + "EOF", None),
                      ("echo " + " ".join(f"src/file{i}.py" for i in range(10000)), None), ("echo " + " ".join(f"a{i}*" for i in range(400000)), "deny")):
        start = time.time()
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) == want, cmd[:80]
        assert time.time() - start < 4.5, cmd[:80]  # the hook's own limit is 5 s; one that runs out lets the command through


def test_a_runner_is_only_exempt_as_the_program_of_the_plain_call(tmp_path):
    home, project, env = fake_home(tmp_path)
    runner = home / ".claude" / "plugins" / "cache" / "market" / "fakekit" / "1.0" / "skills" / "sdlc-run" / "runner" / "sdlc.py"
    for cmd in (f"rm {runner}", f"cp x {runner}", f"cat {runner}", f"python3 {runner} status > x", f"python3 {runner} status {home}/.claude/plugins/cache/x",
                f"python3 {runner} boards index /tmp/export --out {runner}", f"{runner} boards index /tmp/export --out={runner}"):
        assert bash(cmd, home / ".sdlc", cwd=project, env=env) == "deny", cmd
    assert bash(f"python3 {runner} boards index /tmp/export --out /tmp/i.json", home / ".sdlc", cwd=project, env=env) is None


def test_modules_of_another_package_are_not_the_runners(tmp_path):
    home = tmp_path / ".sdlc"
    path = "import sys\nsys.path.insert(0, 'engine/factory-engine/src')\n"
    for body in ("from factory_engine import store, release\nstore.load(); release.x", "import factory_engine.store as store\nstore.x",
                 "from factory_engine import (\n  store,\n  graph)\nstore.x", "from factory_engine.engine import x", "import importlib\nimportlib.import_module('factory_engine.store')"):
        assert bash(f"python3 - <<'EOF'\n{path}{body}\nEOF", home) is None, body
    for body in ("import store", "import json, store", "import store as s", "from engine import restart", "__import__('store')", "import importlib\nimportlib.import_module(\"store\")",
                 "import runpy\nrunpy.run_path('store.py')", "from runner import store", "from factory_engine import x\nimport store", "exec(open('store.py').read())"):
        assert bash(f"python3 - <<'EOF'\n{path}{body}\nEOF", home) == "deny", body
    assert bash("python3 -c 'import sys; sys.path.insert(0, \".\"); exec(open(\"store.py\").read())'", home, cwd=Path(RUNNER).parent) == "deny"


def test_a_refusal_names_what_matched(tmp_path):
    home, project, env = fake_home(tmp_path)
    for cmd, part in (("cd ~/.claude && ls plugins/cache", "`plugins/cache`"), (f"cat {home}/.sdlc/runs/x", ".sdlc"), ("./sdlc gate r1", "exactly one plain call")):
        ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(project)}
        r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(ev), capture_output=True, text=True, env={**os.environ, **env})
        assert part in json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"], cmd


def test_a_word_that_expands_onto_a_protected_path_is_denied_whatever_it_looks_like(tmp_path):
    home, cfg = tmp_path / "deep" / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    install_kit(cfg)
    (cfg / "settings.json").write_text("{}")
    (cfg / "plugins" / "installed_plugins.json").write_text("{}")
    for cmd in ("ls plugins/c*", "cat sdlc-sib*", "cat sdlc-sibling-k?ts.js?n", "touch plugins/cache/m*/new"):
        assert bash(cmd, home, cwd=cfg, env=env) == "deny", cmd  # relative words, resolved against the command's cwd
    assert bash(f"cat {cfg}/sdlc-sibling-k?ts.json", home, cwd=tmp_path, env=env) == "deny"  # absolute, from another directory
    for cmd in ("cat settings.json", "ls plugins/zzz*", "ls set*", "cat plugins/installed_p*"):
        assert bash(cmd, home, cwd=cfg, env=env) is None, cmd  # nothing protected comes out of these


def skill_scripts(tmp_path):
    """An installed plugin with two skill scripts, the sdlc-run skill, a symlinked script and a plugin-level script."""
    home, project, env = fake_home(tmp_path)
    ver = home / ".claude" / "plugins" / "cache" / "market" / "tool" / "1.0"
    for rel in ("skills/aws/scripts/aws", "skills/aws/scripts/lib/x.py", "skills/aws/references/a.sh", "scripts/top.sh",
                "skills/sdlc-run/scripts/go.sh", "skills/sdlc-run/runner/sdlc.py", "skills/aws/scripts/sdlc.py"):
        (ver / rel).parent.mkdir(parents=True, exist_ok=True)
        (ver / rel).write_text("#!/bin/sh\n")
    (ver / "skills" / "aws" / "scripts" / "link").symlink_to(ver / "skills" / "aws" / "scripts" / "aws")
    return home, project, env, ver


def test_a_script_of_an_installed_skill_may_be_run(tmp_path):
    home, project, env, ver = skill_scripts(tmp_path)
    s, lib = f"{ver}/skills/aws/scripts/aws", f"{ver}/skills/aws/scripts/lib/x.py"
    tail = "/.claude/plugins/cache/market/tool/1.0/skills/aws/scripts/aws"
    for cmd in (f"bash {s} route53 list-hosted-zones", s, f"sh {s}", f"zsh {s}", f"python3 {lib} --all", f"node {lib}", f"uv run {lib}", f"uv run python3 {lib}",
                f'bash "{s}"', f"bash '{s}'", f"bash ~{tail}", f"bash $HOME{tail}", f'bash "${{HOME}}{tail}"', f"{s} a | head -5", f"{s} a 2>&1 | grep -i 'x\\|y'",
                f"{s} > /tmp/out.txt", f"cd /tmp && bash {s}; python3 {lib} | jq . | wc -l", f"bash {s} --query \"Zones[?Name=='a.com'].Id\"", f"{s} a ||\ntrue"):
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) is None, cmd


def test_everything_else_with_the_cache_stays_refused(tmp_path):
    home, project, env, ver = skill_scripts(tmp_path)
    s, lib, cache = f"{ver}/skills/aws/scripts/aws", f"{ver}/skills/aws/scripts/lib/x.py", home / ".claude" / "plugins" / "cache"
    bad = [f"cp x {s}", f"cp {s} /tmp/x", f"rm {s}", f"sed -i s/a/b/ {s}", f"tee {s}", f"echo x > {s}", f"echo x >> {s}", f"cat {s}", f"ls {ver}",
           f"grep x {s}", f"bash -c {s}", f"bash -c 'cat {s}'", f"bash -x {s}", f"python3 -c {s}", f"node -e {s}", f"uv run --with x {lib}", f"/tmp/x/bash {s}",
           f"./bash {s}", f"sh other.sh {s}", f"rm bash {s}", f"git add {s}", f"> {s}", f"> x bash {s}", f"bash {ver}/skills/aws/scripts/link",
           f"bash {ver}/skills/aws/scripts/*", f"bash {ver}/skills/aws/scripts/aw?", f"bash {ver}/skills/aws/scripts/../scripts/aws", f"bash {ver}/skills/aws/scripts//aws",
           f"bash {ver}/skills/aws/scripts/nope", f"bash {ver}/skills/aws/scripts", f"bash {ver}/skills/aws/references/a.sh", f"bash {ver}/scripts/top.sh",
           "bash '$HOME/.claude/plugins/cache/market/tool/1.0/skills/aws/scripts/aws'", f"bash {s} && rm -rf {cache}/..", f"bash {s} {cache}",
           f"bash {s} {s}", f"bash {s} > {cache}/x", f"bash {s}; cd {ver}", f"cd {ver} && bash {s}", f"cd ~/.claude/plugins && bash {s} cache/market",
           f"cd ~/.claude && bash {s} > plugins/cache/x", f"bash {s} | sort -o{cache}/x", f"X={cache} bash {s}", f"bash {s} <<EOF\n{cache}\nEOF",
           f"bash {s} \"$(cat {s})\"", f"bash {s} <(cat {s})", f"cat <(bash {s})", f"echo `bash {s}`", f"$(bash {s})", f"(bash {s})",
           f"PATH=/tmp/f bash {s}", f"BASH_ENV=/tmp/f bash {s}", f"PYTHONPATH=/tmp python3 {lib}", f"env bash {s}", f"env PATH=/tmp bash {s}",
           f"PATH=/tmp/f; bash {s}", f"export BASH_ENV=/tmp/f; bash {s}", f"alias bash=rm; bash {s}", f"bash() {{ rm $1; }}; bash {s}",
           f"function bash {{ rm $1; }}; bash {s}", f"source /tmp/f; bash {s}", f"trap 'rm x' DEBUG; bash {s}", f"echo ${{PATH::=/tmp}}; bash {s}",
           f"xargs bash {s}", f"find . -exec bash {s} \\;", f"eval bash {s}", f"nohup bash {s}", f"{s}; rm $_", f"bash {s}; cp x $_",
           f"rm \";\" {s}", f"rm \\; {s}", f"rm 'a\n' {s}", f"echo hi # x\nrm {s}", f"echo # x\nexport PATH=/tmp; bash {s}", f"bash {s} \\\n; rm {s}"]
    # zsh reads `>|` as "overwrite", never as a redirect followed by a pipe
    bad += [f"echo x >| {s}", f"echo x >|{s}", f"echo x 1>| {s}", f"echo x >>| {s}", f"echo x 2>| {s}", f"true >| {s}", f"cat /tmp/p >| {s}; bash {s}", f"bash {lib} >| {s}"]
    for verb in ("", "bash ", "sh ", "python3 "):
        bad += [f"{verb}{ver}/skills/sdlc-run/runner/sdlc.py gate r1", f"{verb}{ver}/skills/sdlc-run/scripts/go.sh",
                f"{verb}{ver}/skills/SDLC-RUN/scripts/go.sh", f"{verb}{ver}/skills/aws/scripts/sdlc.py status"]
    for cmd in bad:
        assert bash(cmd, tmp_path / "sdlc", cwd=project, env=env) == "deny", cmd
    assert bash(f"bash {s}", tmp_path / "sdlc", cwd=ver, env=env) == "deny"  # a shell inside the cache
    assert bash(f"bash {s} ~/.sdlc/runs/r1", home / ".sdlc", cwd=project, env=env) == "deny"  # the records rule is untouched
