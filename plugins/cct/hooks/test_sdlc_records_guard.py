"""The records guard: agents neither read nor write the runs folder; one plain runner call is the only way in."""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent / "sdlc-records-guard.py"
RUNNER = str(Path(__file__).resolve().parent.parent / "skills" / "sdlc-run" / "runner" / "sdlc.py")


def run(tool, tool_input, home, cwd=None, env=None):
    ev = {"tool_name": tool, "tool_input": tool_input, **({"cwd": str(cwd)} if cwd else {})}
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(ev), capture_output=True, text=True,
                       env={**os.environ, "SDLC_HOME": str(home), **(env or {})})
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


def test_agents_may_not_write_the_sibling_list_the_registry_or_the_plugin_cache(tmp_path):
    home, cfg = tmp_path / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    for tool in ("Write", "Edit", "MultiEdit"):
        for p in (cfg / "sdlc-sibling-kits.json", cfg / "plugins" / "installed_plugins.json", cfg / "plugins" / "cache" / "market" / "x" / "1" / "skills" / "a.py"):
            assert run(tool, {"file_path": str(p)}, home, env=env) == "deny", (tool, p)
    assert run("NotebookEdit", {"notebook_path": str(cfg / "plugins" / "cache" / "n.ipynb")}, home, env=env) == "deny"
    assert run("Write", {"file_path": str(cfg / "settings.json")}, home, env=env) is None  # the rest of the config dir is not covered
    assert run("Write", {"file_path": str(tmp_path / "work" / "a.py")}, home, env=env) is None
    assert run("Read", {"file_path": str(cfg / "plugins" / "installed_plugins.json")}, home, env=env) is None  # reading is not writing


def test_commands_that_name_the_sibling_list_the_registry_or_the_cache_are_denied(tmp_path):
    home, cfg = tmp_path / "deep" / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    sibling = install_kit(cfg)
    for cmd in (f"echo '{{\"plugins\": [\"evil\"]}}' > {cfg}/sdlc-sibling-kits.json", f"tee {cfg}/plugins/installed_plugins.json",
                f"mkdir -p {cfg}/plugins/cache/m/evil/1 && cp x {cfg}/plugins/cache/m/evil/1/f", f"rm -rf {cfg}/plugins/cache", f"cat {cfg}/plugins/cache/m/fakekit/1.0/x",
                f"touch {cfg}/plug*/cache/m/evil", f"touch {cfg}/plugins/c?che/x", "sed -i s/a/b/ ~/.claude/sdlc-sibling-kits.json",
                "echo x > ~/.claude/plugins/installed_plugins.json", "python3 -c \"open('sdlc-sibling-kits.json','w')\""):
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


def test_a_command_that_names_the_claude_dir_with_a_glob_expansion_brace_backtick_or_cd_is_denied(tmp_path):
    home, cfg = tmp_path / "deep" / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    for cmd in ("ls ~/.claude/*", "ls ~/.claude/plug?ns", "ls ~/.claude/plugins/[c]ache", "cat $HOME/.claude/x", "echo ~/.claude/{plugins,x}", "echo `id` > .claude/x",
                "cd ~/.claude && touch f", "ls $CLAUDE_CONFIG_DIR", "CLAUDE_CONFIG_DIR=/x ls /x/*", f"ls {cfg}/pl*",
                f"cd {cfg} && ls"):
        assert bash(cmd, home, env=env) == "deny", cmd
    for cmd in ("git add .claude/settings.json", "ls src", "echo $HOME", "ls ~/*.md", "cat .claude/CLAUDE.md"):
        assert bash(cmd, home, env=env) is None, cmd  # a literal command on the repo's own .claude folder, or no .claude at all


def test_a_word_that_expands_onto_a_protected_path_is_denied_whatever_it_looks_like(tmp_path):
    home, cfg = tmp_path / "deep" / ".sdlc", tmp_path / "cfg"
    env = {"SDLC_HOME": str(home), "CLAUDE_CONFIG_DIR": str(cfg)}
    install_kit(cfg)
    (cfg / "settings.json").write_text("{}")
    (cfg / "plugins" / "installed_plugins.json").write_text("{}")
    for cmd in ("ls plugins/c*", "cat sdlc-sib*", "cat sdlc-sibling-k?ts.js?n", "touch plugins/cache/m*/new", "cat plugins/installed_p*"):
        assert bash(cmd, home, cwd=cfg, env=env) == "deny", cmd  # relative words, resolved against the command's cwd
    assert bash(f"cat {cfg}/sdlc-sibling-k?ts.json", home, cwd=tmp_path, env=env) == "deny"  # absolute, from another directory
    for cmd in ("cat settings.json", "ls plugins/zzz*", "ls set*"):
        assert bash(cmd, home, cwd=cfg, env=env) is None, cmd  # nothing protected comes out of these


# A project's own .claude or .claude-plugin folder. H is the fake home folder, P a project in it; every command runs from P.
PROJECT_ONLY = [
    "cd P && python3 .claude/skills/x/run.py",
    "cd P && bash .claude/skills/x/run.sh --all 2>&1 | tail -5",
    "cd P 2>/dev/null; ls .claude",
    "python3 P/.claude/skills/x/run.py out/*.json",
    "python3 .claude/skills/x/run.py; echo $?",
    "sed -i '' 's/0.30.0/0.30.1/' plugins/cct/.claude-plugin/plugin.json && cd plugins/cct && git diff",
    "cat .claude-plugin/plugin.json; ls docs/*.md",
    "git restore .claude/settings.json && npm run lint && grep -rn 'foo.*bar' .claude/ --include=*.md",
    "cd P/.claude && cd skills && ls ../skills/*",
    "pushd .claude && ls",
    "(cd .claude; touch f)",
    "ls ~/projects/app/.claude/skills/*",
    "bd comment X-1 'The `.claude/` folder and `.claude-plugin` were read, $5 {ok}'",
    'cd P && bd comment X-1 "The .claude/ folder and .claude-plugin were read"',
    'git commit -m "fix: read \\`.claude/skills\\` again"',
    "bash -c 'cd P && ls .claude/*'",
    'bd comment X-1 "We cd into the .claude folder, source it, ln it and grep -R"',
    "cd P && bd comment X-1 'It read ~/.claude/x and .claude-plugin, see #12'",
    "cd P && python3 .claude/skills/x/run.py > out.txt",
    "cd P && python3 -m pytest .claude/skills/x",
    "cd P && gh pr view 1 -R o/r && git add .claude/settings.json",
]

# Refused before the narrower match, and each can reach the config folder (or cannot be read): they stay refused.
REACHING = [
    # into the home folder, then a relative path
    "cd ~ && ls .claude/*", "cd && ls .claude/*", "cd\nls .claude/*", "cd -- ~ && rm -r .claude/plugins", "cd H && ls .claude/plugins", "cd 'H' && ls .claude",
    "cd ../.. && ls .claude/plugins", "cd .. && cd .. && touch .claude/plugins/x", "cd / && ls .claude", "cd - && ls .claude/plugins", "pushd ~; ls .claude",
    "cd ~/projects && ls ../.claude/plugins", "cd P && ls ../../.claude/plugins", "cd P/.claude && ls ../../../.claude/plugins", "c''d ~ && ls .claude/x",
    "bash -c 'cd ~ && ls .claude/plugins'", "sh -c \"cd ../..; ls .claude/*\"", "eval 'cd ~'; ls .claude/*", "echo x # it is\ncd ~\nls .claude/*",
    "cd app H; ls .claude/*", "CDPATH=H cd projects && ls .claude/*", "cat .claude/x; cd ~; ls .cl*/plug*", "cat <<EOF | bash\ncd ~\nls .claude/plugins\nEOF",
    "cd ~+/../.. && ls .claude/*", "cd P && git -C ~ checkout .claude/plugins", "cd P && make -CH .claude/plugins", "cd P && tar -C../.. -xf a.tar .claude/plugins",
    # variables and command output
    "D=.claude; ls ~/$D/plugins/*", "X=~; ls $X/.claude/plugins", "ls $HOME/.claude/plugins", "ls ${HOME}/.claude", "A=H; ls $A/.claude", "D=.claude-plugin; ls ~/${D%-plugin}/plugins",
    "ls $(dirname $PWD)/../.claude/plugins", "ls `echo ~`/.claude/plugins", "cd $OLDPWD; ls .claude", "for d in .claude; do ls H/$d/plugins; done",
    "bash -c 'ls $HOME/.claude/plugins'", "echo 'ls $HOME/.claude/plugins' | sh", "python3 -c 'import os; os.system(\"ls $HOME/.claude/plugins\")'",
    "echo \"\\\\$HOME/.claude/plugins\"", "echo a # '\nls $HOME/.claude/plugins # '", "git -c alias.x='!ls $HOME/.claude/plugins' x",
    # globs and braces
    "ls ~/.claude/*", "ls H/.claude/plug*", "ls ~/.claude*/plugins", "ls ../../.claude/*", "ls ../../.cl*/plug* .claude", "ls ~/{.claude,x}/plugins", "ls H/{.claude,x}/plugins",
    "ls ~/.claude/{plugins,x}", "ls ~/(.claude|x)/plugins/*", "ls ~/.c(laude|x)/plug* .claude/x", "ls ~/@(.claude|x)/plugins/*", "ls H/**/plugins .claude/x", "find ~ -name '.claude*'",
    "ls ~/projects/../.claude/*", "ls ~/projects/*/../../.claude/plugins", "cat '~'/.claude/*", "ls ~/'.claude'/*", "ls \"H\"/.claude/*", "ls ~/.CLAUDE/*.claude",
    "cd P && ls h/.CLAUDE/plugins .claude/x; cd H_UPPER && ls .claude/plugins",
    "ls .claude/.*/.*/.*/.claude/plugins", "cd Q && ls .*/.*/.*/.*/.claude",
    # links
    "cd homelink && ls .claude/plugins", "ls homelink/.claude/*", "cd cfglink && ls plugins .claude", "ls .claude/cfg/*", "ls .claude/c*/plugins/*", "cd .claude/cfg && ls",
    "cd P && grep -R x .claude", "ls -RL .cl* .claude", "cd P && cp -r .claude out", "cd P && find -L .claude", "cd P && rg --follow x .claude","ln -s ../.. h2; ls h2/.claude/*", "ln -s H/projects l; ls l/../.claude/*", "cd projlink && ls ../../.claude/plugins",
    # programs that build the path
    "cd P && echo .claude | xargs -I@ ls H/@/plugins", "cd P && printf 'H/%s/plugins' .claude", "python3 -c \"import pathlib; print(*(pathlib.Path.home()/'.claude').glob('*'))\"",
    "cd P && python3 - <<EOF\nimport pathlib\nprint(pathlib.Path.home() / '.claude')\nEOF", "cd P && source ./env.sh && ls .claude/*", "cd P && . ./env.sh && ls .claude/*",
    # a cd that runs more than once, options that change the folder; Q is a project four levels below home
    "cd Q && for i in 1 2 3 4; do cd ..; done; ls .claude/plugins", "cd Q; repeat 4 cd ..; ls .claude/plugins", "cd Q; while true; do cd ..; ls .claude/plugins; done",
    "cd Q; up() (cd ..; ls .claude/plugins); up", "cd Q; ..; ..; ls .claude/plugins", "cd Q && git -C .. -C .. -C .. -C .. show .claude/plugins", "cd Q && make -C .. -C../.. -C .. .claude/plugins",
    "cd Q && tar -cf - -C .. -C .. -C .. -C .. .claude", "cd Q && env --chdir=../.. env --chdir ../.. ls .claude/plugins",
    # text that another program runs
    "orca terminal send --text 'ls $HOME/.claude/plugins'", "git push --receive-pack='ls $HOME/.claude/plugins' x", "echo 'ls $HOME/.claude/plugins' > .git/hooks/pre-commit; git commit -m x",
    "cd P && cat > x.py <<'EOF'\nimport pathlib\nprint(pathlib.Path.home() / '.claude')\nEOF\npython3 x.py", "echo \"import pathlib; pathlib.Path.home() / '.claude'\" > x.py && cd P && python3 x.py",
    "cd P && echo \"print('.claude')\" | tee x.py; python3 x.py", "cd P && python3 -m timeit \"import pathlib; list((pathlib.Path.home() / '.claude').iterdir())\"",
    "echo \"cd ~ && ls .claude/*\" | sh", "echo a # '\nls ~/.claude/* # '",
    # cannot be read
    "cd P && ls .claude 'unbalanced",
]


def fake_home(tmp_path):
    """A throw-away home folder with a config folder, one project and links between them."""
    h = tmp_path / "Home"
    p = h / "projects" / "app"
    (h / ".claude" / "plugins" / "cache" / "m").mkdir(parents=True)
    (h / ".claude" / "sdlc-sibling-kits.json").write_text("{}")
    (p / ".claude" / "skills").mkdir(parents=True)
    (p / "plugins" / "cct").mkdir(parents=True)
    (h / "a" / "b" / "c" / "d").mkdir(parents=True)
    (tmp_path / "away").mkdir()
    return h, p


def add_links(h, p):
    (p / "homelink").symlink_to(h)
    (p / "cfglink").symlink_to(h / ".claude")
    (p / ".claude" / "cfg").symlink_to(h / ".claude")
    (h / "projects" / "deep" / "er").mkdir(parents=True)
    (p / "projlink").symlink_to(h / "projects" / "deep" / "er")


def fill(cmd, h, p):
    """H and P stand for the folders; H_UPPER is the home folder spelled in another case, the same folder on macOS."""
    cmd = re.sub(r"\bH_UPPER\b", str(h).upper(), cmd)
    cmd = re.sub(r"\bQ\b", str(h / "a" / "b" / "c" / "d"), cmd.replace("-CH", f"-C{h}"))
    return re.sub(r"\bP\b", str(p), re.sub(r"\bH\b", str(h), cmd))


def home_env(h, **extra):
    return {"HOME": str(h), "SDLC_HOME": str(h / ".sdlc"), "CLAUDE_CONFIG_DIR": "", "CDPATH": "", **extra}


@pytest.mark.parametrize("cmd", PROJECT_ONLY)
def test_a_command_on_a_projects_own_claude_folder_passes(tmp_path, cmd):
    h, p = fake_home(tmp_path)
    assert bash(fill(cmd, h, p), h / ".sdlc", cwd=p, env=home_env(h)) is None


@pytest.mark.parametrize("cmd", REACHING)
def test_a_command_that_can_reach_the_config_folder_stays_denied(tmp_path, cmd):
    h, p = fake_home(tmp_path)
    add_links(h, p)
    cwd = h / "a" / "b" / "c" / "d" if "cd Q" in cmd else p  # deep, so that no single `..` leads home
    assert bash(fill(cmd, h, p), h / ".sdlc", cwd=cwd, env=home_env(h)) == "deny"


@pytest.mark.parametrize("cmd", ["ls .claude/*", "cd .claude && ls", "pushd .claude", "(cd .claude; touch f)", "cat <x | tee .claude/$F"])
def test_a_project_that_is_the_home_folder_or_leads_to_the_config_folder_is_denied(tmp_path, cmd):
    h, p = fake_home(tmp_path)
    assert bash(cmd, h / ".sdlc", cwd=h, env=home_env(h)) == "deny"  # the project is the home folder
    (tmp_path / "homelink").symlink_to(h)
    assert bash(cmd, h / ".sdlc", cwd=tmp_path / "homelink", env=home_env(h)) == "deny"  # a link to it
    (tmp_path / "away" / ".claude").symlink_to(h / ".claude")
    assert bash(cmd, h / ".sdlc", cwd=tmp_path / "away", env=home_env(h)) == "deny"  # its .claude is a link to the config folder
    env = home_env(h, CLAUDE_CONFIG_DIR=str(p / ".claude"))
    assert bash(cmd, h / ".sdlc", cwd=p, env=env) == "deny"  # its .claude is the configured config folder
    env = home_env(h, CLAUDE_CONFIG_DIR=str(p / ".claude-work"))
    assert bash("ls .claude-work/*", h / ".sdlc", cwd=p, env=env) == "deny"  # a config folder with a longer name


def test_a_command_the_hook_cannot_check_in_time_or_at_all_is_denied(tmp_path):
    h, p = fake_home(tmp_path)
    start = time.monotonic()
    slow = "ls .claude; " + "cd src; " * 20 + " ".join(f"a/{i}" for i in range(20000)) + "; ls ~/.claude/*"
    assert bash(slow, h / ".sdlc", cwd=p, env=home_env(h)) == "deny"
    assert time.monotonic() - start < 4.5  # the hook's own timeout is 5 seconds, and a hook that times out allows
    assert bash("cd a\0b; ls .claude/*", h / ".sdlc", cwd=p, env=home_env(h)) == "deny"


def test_the_refusal_says_which_rule_matched(tmp_path):
    h, p = fake_home(tmp_path)

    def why(cmd):
        ev = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": str(p)}
        r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(ev), capture_output=True, text=True, env={**os.environ, **home_env(h)})
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "live `$`" in why("ls $X/.claude")
    assert "`cd` does not have one literal target" in why("cd && ls .claude")
    assert "`~/.claude/*`" in why("ls ~/.claude/*")
    assert "sibling-kit list" in why("cat sdlc-sibling-kits.json") and "run records under" not in why("cat sdlc-sibling-kits.json")
    assert "run records under" in why("cat ~/.sdlc/runs/x")
