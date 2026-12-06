import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
SCRIPT = HERE / "factory-status.py"
spec = importlib.util.spec_from_file_location("factory_status", SCRIPT)
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)

SLUG = "2026-11-28-saved-searches"
SHA = "a" * 40


def plan_of(n=2, **extra):
    ms = [{"id": f"M{i}", "layer": "backend", "covers": ["req-1"],
           "tasks": [{"id": "T1", "covers": ["req-1"], "files": [f"src/a{i}.ts"], "check": "true"},
                     {"id": "T2", "covers": ["req-1"], "files": [f"src/b{i}.ts"], "check": "true"}]} for i in range(1, n + 1)]
    return {"change": SLUG, "base": "main", "goalTurns": 12, "requirements": ["req-1"], "milestones": ms, **extra}


def plan_text(plan, log="", title="Saved searches"):
    return f"# {title}\n\nbody\n\n```json factory\n{json.dumps(plan, indent=1)}\n```\n\n## Progress log\n{log}\n"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.email=t@t", "-c", "user.name=t", *args], capture_output=True, text=True, check=True).stdout.strip()


def make_repo(root, name="app", plan=None, log="", slug=SLUG, text=None):
    repo = Path(root) / name
    (repo / "changes" / slug).mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "changes" / slug / "plan.md").write_text(text if text is not None else plan_text(plan or plan_of(), log))
    (repo / "changes" / slug / "intent.md").write_text("# Intent\n- outcome-1: x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "plan")
    (repo / ".git" / "info" / "exclude").write_text(".worktrees/\n")
    return repo


def add_worktree(repo, branch, dirname=None):
    path = repo / ".worktrees" / (dirname or branch.replace("/", "-"))
    git(repo, "worktree", "add", "-q", "-b", branch, str(path))
    return path


def write_state(wt, ms, state, age=0):
    f = wt / ".factory" / "state" / f"{ms}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(state))
    t = time.time() - age
    os.utime(f, (t, t))


def fake_gh(tmp_path, prs, monkeypatch, fail=False):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    gh = d / "gh"
    gh.write_text("#!/bin/sh\n" + ("exit 1\n" if fail else f"cat <<'EOF'\n{json.dumps(prs)}\nEOF\n"))
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")


def card_of(tmp_path, monkeypatch, repo, prs=(), fail=False):
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh"))
    fake_gh(tmp_path, list(prs), monkeypatch, fail)
    out = fs.status([repo.parent])
    cards = [c for p in out["projects"] for c in p["changes"]]
    return cards[0], out


def pr(number, head, draft=False):
    return {"number": number, "title": f"PR {number}", "url": f"https://example.test/acme/app/pull/{number}", "headRefName": head, "isDraft": draft, "reviewDecision": ""}


def test_backlog_draft_plan_without_block(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, text="# Draft\n\nno block yet\n")
    c, out = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "backlog" and not c["approved"] and c["needs"] is None and out["warnings"] == []


def test_backlog_intent_only(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    (repo / "changes" / SLUG / "plan.md").unlink()
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "backlog" and c["title"] == "Intent"


def test_needs_you_approve_plan(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "needs-you" and c["needs"]["kind"] == "approve-plan" and c["needs"]["cmd"] == f"/factory:run {SLUG}"
    assert [m["state"] for m in c["milestones"]] == ["pending", "pending"] and c["current"] is None


def test_ready_when_approved_and_not_started(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"- approved: {SHA}\n")
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "ready" and c["approved"] and c["needs"] is None


def test_merged_branch_without_log_line_is_done(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n")
    git(repo, "checkout", "-q", "-b", f"milestone/{SLUG}-M1")
    (repo / "m1.txt").write_text("m1")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "m1")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge m1", f"milestone/{SLUG}-M1")
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert [m["state"] for m in c["milestones"]] == ["merged", "pending"]
    assert c["column"] == "ready"  # M1 is done, M2 is next


def test_building_by_recent_state_file_and_current(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n### 2026-11-28 10:00 M1\nState: SHIPPED\n")
    wt = add_worktree(repo, f"milestone/{SLUG}-M2")
    write_state(wt, "M2", {"target": SHA, "checked": [], "tasks": {"T1": {"builder": "b", "merged": "m"}}}, age=60)
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "building"
    assert [m["state"] for m in c["milestones"]] == ["shipped", "building"]
    assert [t["state"] for t in c["milestones"][0]["tasks"]] == ["done", "done"]
    assert [t["state"] for t in c["milestones"][1]["tasks"]] == ["done", "pending"]
    cur = c["current"]
    assert (cur["milestone"], cur["milestoneIndex"], cur["milestoneCount"], cur["task"], cur["taskIndex"], cur["taskCount"]) == ("M2", 2, 2, "T2", 2, 2)
    assert cur["gapRound"] == 0 and cur["gapRounds"] == 3 and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", cur["since"])


def test_building_by_task_worktree_and_old_state_file(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n")
    wt = add_worktree(repo, f"milestone/{SLUG}-M1")
    write_state(wt, "M1", {"tasks": {}}, age=3600)  # stale file alone is not activity
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "ready"
    add_worktree(repo, f"{SLUG}-M1-T2")
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "building" and c["current"]["task"] == "T2"
    assert [t["state"] for t in c["milestones"][0]["tasks"]] == ["pending", "building"]


def test_gap_rounds(tmp_path, monkeypatch):
    log = f"approved: {SHA}\nGAP-FIX M1 round=1 files=a tests=\nGAP-FIX M1 round=2 files=b tests=\n"
    repo = make_repo(tmp_path, log=log)
    add_worktree(repo, f"{SLUG}-M1-gap2")
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "building" and c["current"]["gapRound"] == 2 and c["current"]["task"] == "M1-gap2" and c["current"]["taskIndex"] is None


def test_needs_you_blocked(tmp_path, monkeypatch):
    log = f"approved: {SHA}\n### 2026-11-28 M1\n- done T1\n- BLOCKED: owner decides the retention period\n"
    repo = make_repo(tmp_path, log=log)
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "needs-you" and c["needs"]["kind"] == "blocked"
    assert "retention period" in c["needs"]["text"] and c["needs"]["cmd"] == f"/factory:run {SLUG}" and "new Claude session in app" in c["needs"]["where"]
    assert c["current"]["milestone"] == "M1"


def test_parked_and_open_carried_lines_need_you(tmp_path, monkeypatch):
    log = (f"approved: {SHA}\n### 2026-11-28 M1\nPARKED M1: guest-reads-moved-comment. Options: 1 move it to a later milestone 2 accept it\n"
           "CARRIED M1 -> M2: other-rule: digest mail\nCARRIED M1 -> M2: fixed-rule: x\nRESOLVED M2 fixed-rule\n")
    repo = make_repo(tmp_path, log=log)
    c, _ = card_of(tmp_path, monkeypatch, repo)
    kinds = [n["kind"] for n in c["needsAll"]]
    assert c["column"] == "needs-you" and kinds.count("parked") == 1 and kinds.count("carried") == 1
    parked = next(n for n in c["needsAll"] if n["kind"] == "parked")
    assert "guest-reads-moved-comment" in parked["text"] and parked["milestone"] == "M1" and parked["cmd"] == f"/factory:run {SLUG}"
    assert "other-rule" in next(n for n in c["needsAll"] if n["kind"] == "carried")["text"]


def test_blocked_but_running_again_is_building(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n### M1\nBLOCKED: x\n")
    add_worktree(repo, f"{SLUG}-M1-T1")
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "building"


def test_needs_you_hold_review(tmp_path, monkeypatch):
    log = f"approved: {SHA}\n### M1\nHOLD-MERGED M1 abc1234\n### M2\nHOLD: pushed sha abc, verifier PASS\n"
    repo = make_repo(tmp_path, log=log)
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert [m["state"] for m in c["milestones"]] == ["merged", "hold"]
    assert c["column"] == "needs-you" and c["needs"]["kind"] == "hold-review" and c["current"]["milestone"] == "M2"


def test_release_pr_and_gallery(tmp_path, monkeypatch):
    plan = plan_of(1, integration="integration/saved", merge="owner")
    repo = make_repo(tmp_path, plan=plan, log=f"approved: {SHA}\n### M1\nSHIPPED, release PR is merge-ready\n")
    prs = [pr(7, "integration/saved"), pr(8, "someone-elses-branch")]
    c, _ = card_of(tmp_path, monkeypatch, repo, prs)
    assert c["column"] == "needs-you" and c["needs"]["kind"] == "release-pr" and c["needs"]["cmd"] == "gh pr view https://example.test/acme/app/pull/7 --web"
    assert c["prs"] == [{"number": 7, "url": "https://example.test/acme/app/pull/7", "title": "PR 7", "state": "open"}]
    g = repo / "changes" / SLUG / "evidence" / "M1"
    g.mkdir(parents=True)
    (g / "gallery.md").write_text("# gallery\n")
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh2"))  # fresh gh cache
    c, _ = card_of(tmp_path, monkeypatch, repo, prs)
    assert c["needs"]["kind"] == "gallery"


def test_auto_merge_pr_is_not_a_need_and_done(tmp_path, monkeypatch):
    plan = plan_of(1)
    repo = make_repo(tmp_path, plan=plan, log=f"approved: {SHA}\n### M1\nSHIPPED\n")
    c, _ = card_of(tmp_path, monkeypatch, repo, [pr(3, f"milestone/{SLUG}-M1")])
    assert c["column"] == "done" and c["needs"] is None and c["prs"][0]["number"] == 3


def test_done_without_gh(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, plan=plan_of(1), log=f"approved: {SHA}\n### M1\nSHIPPED\n")
    c, out = card_of(tmp_path, monkeypatch, repo, fail=True)
    assert c["column"] == "done" and c["prs"] == [] and out["warnings"] == []


def test_malformed_plan_is_a_warning_not_a_crash(tmp_path, monkeypatch):
    good = make_repo(tmp_path, name="good", plan=plan_of(), log=f"approved: {SHA}\n")
    make_repo(tmp_path, name="bad", text="# Broken\n\n```json factory\n{not json\n```\n")
    make_repo(tmp_path, name="empty", slug="2026-11-28-other", text="# E\n\n```json factory\n{\"milestones\": []}\n```\n")
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh"))
    fake_gh(tmp_path, [], monkeypatch)
    out = fs.status([good.parent])
    assert len(out["warnings"]) == 2 and any("bad/changes" in w for w in out["warnings"])
    cols = {p["name"]: p["changes"][0]["column"] for p in out["projects"]}
    assert cols == {"good": "ready", "bad": "backlog", "empty": "backlog"}


def test_bad_state_file_warns(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n")
    wt = add_worktree(repo, f"milestone/{SLUG}-M1")
    (wt / ".factory" / "state").mkdir(parents=True)
    (wt / ".factory" / "state" / "M1.json").write_text("{oops")
    c, out = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "ready" and any("M1.json" in w for w in out["warnings"])


def test_find_repos_depth_and_skips(tmp_path):
    a = make_repo(tmp_path / "x" / "y", name="deep")  # depth 3 from tmp_path
    make_repo(tmp_path / "x" / "y" / "z", name="too-deep")
    (tmp_path / "node_modules").mkdir()
    make_repo(tmp_path / "node_modules", name="skipped")
    assert fs.find_repos([tmp_path]) == [a]


def test_progress_log_comment_and_lowercase_hold_ignored(tmp_path, monkeypatch):
    log = f"<!-- ends SHIPPED, INCOMPLETE or BLOCKED -->\napproved: {SHA}\nno hold in this plan\n"
    repo = make_repo(tmp_path, log=log)
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "ready"


def run_cli(*args, env=None):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env={**os.environ, **(env or {})})


def test_cli_json_and_line(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, plan=plan_of(20), log=f"approved: {SHA}\n")
    log = f"approved: {SHA}\n### M1\nSHIPPED\n### M2\nSHIPPED\n"
    (repo / "changes" / SLUG / "plan.md").write_text(plan_text(plan_of(20), log))
    wt = add_worktree(repo, f"milestone/{SLUG}-M3")
    write_state(wt, "M3", {"tasks": {"T1": {"builder": "b", "merged": "m"}}}, age=30)
    env = {"FACTORY_HOME": str(tmp_path / "fh")}
    d = tmp_path / "bin"
    d.mkdir()
    (d / "gh").write_text("#!/bin/sh\necho '[]'\n")
    (d / "gh").chmod(0o755)
    env["PATH"] = f"{d}{os.pathsep}{os.environ['PATH']}"
    p = run_cli("--json", "--roots", str(tmp_path), env=env)
    data = json.loads(p.stdout)
    assert p.returncode == 0 and data["projects"][0]["changes"][0]["column"] == "building" and "generated" in data
    for target in (repo, wt):  # the main checkout and a worktree give the same line
        p = run_cli("--repo", str(target), "--line", env=env)
        assert p.returncode == 0
        assert re.fullmatch(r"app M3 3/20 · T2/2 · \d+m", p.stdout.strip()), p.stdout


def test_line_names_a_gap_task_without_a_count(tmp_path):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n")
    add_worktree(repo, f"milestone/{SLUG}-M1")
    add_worktree(repo, f"{SLUG}-M1-gap3")
    p = run_cli("--repo", str(repo), "--line", env={"FACTORY_HOME": str(tmp_path / "fh")})
    assert re.fullmatch(r"app M1 1/\d+ · gap fix 3/3( · \d+m)?", p.stdout.strip()), p.stdout


def test_line_is_empty_when_nothing_runs(tmp_path):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n")
    p = run_cli("--repo", str(repo), "--line", env={"FACTORY_HOME": str(tmp_path / "fh")})
    assert p.returncode == 0 and p.stdout == ""
    p = run_cli("--repo", str(tmp_path / "does-not-exist"), "--line")
    assert p.returncode == 0 and p.stdout == ""


def test_fmt_age():
    assert fs.fmt_age(38 * 60 + 5) == "38m" and fs.fmt_age(65 * 60) == "1h05m" and fs.fmt_age(-5) == "0m"


def test_gh_cache_is_used_for_a_minute(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh"))
    fake_gh(tmp_path, [pr(1, "x")], monkeypatch)
    assert fs.open_prs(tmp_path)[0]["number"] == 1
    fake_gh(tmp_path, [pr(2, "x")], monkeypatch)
    assert fs.open_prs(tmp_path)[0]["number"] == 1


def test_foreign_changes_folder_is_ignored(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, text="# Some other tool's plan\n\nno factory block\n")
    (repo / "changes" / SLUG / "intent.md").write_text("# Intent\nfree text, no ids\n")
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh"))
    assert fs.status([repo.parent])["projects"] == []


def test_change_only_in_a_worktree_and_old_cfactory_fence(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, text="# empty main\n")
    (repo / "changes" / SLUG / "intent.md").unlink()
    wt = add_worktree(repo, f"milestone/{SLUG}-M1")
    d = wt / "changes" / SLUG
    d.mkdir(parents=True, exist_ok=True)
    (d / "plan.md").write_text(plan_text(plan_of(1), f"approved: {SHA}\n").replace("```json factory", "```json cfactory"))
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["slug"] == SLUG and c["column"] == "ready" and c["title"] == "Saved searches"


def test_repo_with_changes_only_in_worktrees_is_found(tmp_path, monkeypatch):
    repo = tmp_path / "wtonly"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    (repo / ".git" / "info" / "exclude").write_text(".worktrees/\n")
    wt = add_worktree(repo, f"milestone/{SLUG}-M1")
    (wt / "changes" / SLUG).mkdir(parents=True)
    (wt / "changes" / SLUG / "plan.md").write_text(plan_text(plan_of(1), f"approved: {SHA}\n"))
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh"))
    fake_gh(tmp_path, [], monkeypatch)
    assert [c["column"] for p in fs.status([tmp_path])["projects"] for c in p["changes"]] == ["ready"]


def test_leftover_task_worktrees_are_not_building(tmp_path, monkeypatch):
    log = f"approved: {SHA}\n### M1\nSHIPPED\n"
    repo = make_repo(tmp_path, log=log)
    add_worktree(repo, f"{SLUG}-M1-T1")  # leftover of a shipped milestone
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["column"] == "ready" and c["milestones"][0]["state"] == "shipped"
    # current milestone M1 (nothing logged): a merged task's worktree is done, an unmerged one is building
    repo2 = make_repo(tmp_path, name="app2", log=f"approved: {SHA}\n")
    mwt = add_worktree(repo2, f"milestone/{SLUG}-M1")
    t1 = add_worktree(repo2, f"{SLUG}-M1-T1")
    (t1 / "t1.txt").write_text("x")
    git(t1, "add", "-A")
    git(t1, "commit", "-qm", "t1")
    git(mwt, "merge", "--no-ff", "-q", "-m", f"factory-merge: {SLUG}-M1-T1", f"{SLUG}-M1-T1")
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "fh3"))
    fake_gh(tmp_path, [], monkeypatch)
    cards = {p["name"]: p["changes"][0] for p in fs.status([tmp_path])["projects"]}
    c2 = cards["app2"]
    assert c2["column"] == "ready" and [t["state"] for t in c2["milestones"][0]["tasks"]] == ["done", "pending"]
    add_worktree(repo2, f"{SLUG}-M1-T2")
    c2 = {p["name"]: p["changes"][0] for p in fs.status([tmp_path])["projects"]}["app2"]
    assert c2["column"] == "building" and c2["current"]["task"] == "T2"


def test_real_style_log_headings_decide_state(tmp_path, monkeypatch):
    log = (f"approved: {SHA}\n### 2026-11-25 15:10, M1, HOLD (owner restores billing)\n- **Next action:** push, HOLD.\n"
           "### 2026-11-25 15:30, M1, SHIPPED to the integration branch (local merge)\n"
           "### 2026-11-26 02:55, M2, ready for verifier (HOLD pending)\n- **Next action:** verify, push and HOLD, or BLOCKED.\n")
    repo = make_repo(tmp_path, log=log)
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert [m["state"] for m in c["milestones"]] == ["shipped", "pending"] and c["column"] == "ready"


def test_untrusted_gap_rounds_and_ids_render_escaped(tmp_path, monkeypatch):
    evil = "<img src=x onerror=alert(1)>"
    plan = plan_of()
    plan["milestones"][0]["gapRounds"] = evil
    plan["milestones"][1]["id"] = "M2<b>"  # not a milestone id: dropped, never rendered
    repo = make_repo(tmp_path, plan=plan, log=f"approved: {SHA}\n")
    add_worktree(repo, f"{SLUG}-M1-T1")
    c, _ = card_of(tmp_path, monkeypatch, repo)
    assert c["current"]["gapRounds"] == 3 and all(m["gapRounds"] == 3 for m in c["milestones"])
    s = importlib.util.spec_from_file_location("fb", HERE / "factory-board.py")
    fb = importlib.util.module_from_spec(s)
    s.loader.exec_module(fb)
    page = fb.render({"generated": "x", "warnings": [], "projects": [{"repo": str(repo), "name": "app", "changes": [c]}]})
    assert "<img" not in page and "M2<b>" not in page


def test_bundled_copies_in_the_mod_are_identical():
    for name in ("factory-status.py", "factory-board.py"):
        bundled = HERE.parents[3] / "factory-status" / "bin" / name
        assert bundled.read_bytes() == (HERE / name).read_bytes(), f"cp plugins/factory/skills/run/scripts/{name} plugins/factory-status/bin/"


# ---- 0.15.0: the ledger ref is read first; open items are needs by kind ----

def _ledger(repo, *recs):
    spec_ = importlib.util.spec_from_file_location("ledger", HERE / "ledger.py")
    led = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(led)
    for r in recs:
        led.add(repo, SLUG, r)


def test_open_ledger_items_are_needs_by_kind_and_resolved_ones_are_not(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n### 2026-11-28 M1\nPARKED M1: old log line. Options: 1 a 2 b\n")
    _ledger(repo, {"t": "open", "id": "credential-1", "kind": "credential", "options": ["Provide it", "Drop it"], "what": "gcloud auth fails", "M": "M1"},
            {"t": "open", "id": "owner-action-2", "kind": "owner-action", "options": ["Run it"], "what": "deploy to production"},
            {"t": "open", "id": "paid-3", "kind": "paid", "options": ["Raise spend"], "what": "a push starts paid CI"},
            {"t": "resolve", "id": "paid-3", "evidence": "spend raised"})
    card, _ = card_of(tmp_path, monkeypatch, repo)
    kinds = [n["kind"] for n in card["needsAll"]]
    assert kinds.count("credential") == 1 and kinds.count("owner-action") == 1 and "paid" not in kinds
    assert "parked" not in kinds  # the ledger replaces the log lines it covers
    cred = next(n for n in card["needsAll"] if n["kind"] == "credential")
    assert "gcloud auth fails" in cred["text"] and "Provide it | Drop it" in cred["text"] and cred["milestone"] == "M1" and cred["cmd"].startswith("/factory:run")
    assert card["column"] == "needs-you" and [i["id"] for i in card["items"]] == ["credential-1", "owner-action-2"]
    assert card["run"]["lastEndState"] == "PARKED"


def test_needs_you_lists_only_folded_owner_items_and_waits_and_run_items_are_counts(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n")
    _ledger(repo, {"t": "open", "id": "requirement-1", "kind": "requirement", "M": "M1", "req": "req-1", "options": ["a", "b"], "what": "which one? release to production now"},
            {"t": "open", "id": "requirement-5", "kind": "requirement", "M": "M1", "req": "req-2", "options": ["a", "b"], "what": "a choice the run takes itself"},
            {"t": "open", "id": "requirement-2", "kind": "requirement", "M": "M1", "req": "req-1", "options": ["a", "b"], "what": "same choice as requirement-1"},
            {"t": "open", "id": "wait-3", "kind": "wait", "T": "T2", "until": "T1", "options": ["x"], "what": "T2 waits for T1"},
            {"t": "open", "id": "builder-4", "kind": "builder", "M": "M1", "options": ["x"], "what": "retries spent"})
    card, _ = card_of(tmp_path, monkeypatch, repo)
    assert [n["kind"] for n in card["needsAll"]] == ["requirement"] and "which one?" in card["needsAll"][0]["text"]
    assert card["waitCount"] == 1 and card["runCount"] == 1 and {i["id"]: i["class"] for i in card["items"]}["wait-3"] == "wait"
    assert {i["id"]: i["class"] for i in card["items"]}["requirement-5"] == "decide"


def test_without_a_ledger_the_log_lines_still_drive_the_needs(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n### 2026-11-28 M1\nPARKED M1: old log line. Options: 1 a 2 b\n")
    card, _ = card_of(tmp_path, monkeypatch, repo)
    assert "parked" in [n["kind"] for n in card["needsAll"]] and card["items"] == []


def test_a_release_merge_in_the_ledger_ends_shipped(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    _ledger(repo, {"t": "merged", "kind": "release", "pr": 3, "mergeSha": "b" * 40})
    card, _ = card_of(tmp_path, monkeypatch, repo)
    assert card["run"]["lastEndState"] == "SHIPPED" and card["items"] == []


def test_a_waiting_run_is_waiting_with_its_reason_and_since_not_parked(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, log=f"approved: {SHA}\n")
    _ledger(repo, {"t": "open", "id": "wait-1", "kind": "wait", "until": "M2", "what": "the seed data lands", "M": "M1"},
            {"t": "wait", "key": "k", "what": "wait-1 (until M2)", "head": "h"})
    card, _ = card_of(tmp_path, monkeypatch, repo)
    assert card["run"]["lastEndState"] == "WAITING" and card["run"]["waiting"]["what"] == "wait-1 (until M2)" and card["run"]["waiting"]["since"]
    _ledger(repo, {"t": "waitend", "why": "the run moves again"})
    card, _ = card_of(tmp_path, monkeypatch, repo)
    assert card["run"]["lastEndState"] != "WAITING" and card["run"]["waiting"] is None


# ---- 1.6.0: run stats from the ledger ----
def _rec(t, ts, **kw):
    return {"t": t, "ts": ts, **kw}


def test_run_stats_first_pass_questions_and_durations():
    ms = plan_of(3)["milestones"]
    ids = {"M1", "M2", "M3", "T1", "T2"}
    recs = [_rec("attempt", "2026-12-01T10:00:00Z", M="M1", kind="builder"),
            _rec("verify", "2026-12-01T10:20:00Z", M="M1", req="*report*", result="PASS"),
            _rec("merged", "2026-12-01T10:30:00Z", kind="milestone", M="M1"),
            _rec("attempt", "2026-12-01T11:00:00Z", M="M2", kind="builder"),
            _rec("verify", "2026-12-01T11:20:00Z", M="M2", req="*report*", result="FAIL"),
            _rec("verify", "2026-12-01T11:50:00Z", M="M2", req="*report*", result="PASS"),  # a later PASS is not a first pass
            _rec("merged", "2026-12-01T12:05:00Z", kind="milestone", M="M2"),
            _rec("verify", "2026-12-01T12:10:00Z", M="M3", req="req-1", result="PASS"),  # a per-requirement row is not a report
            _rec("open", "2026-12-01T12:11:00Z", id="requirement-1", kind="requirement", M="M3", options=["a", "b"], what="release to production now"),  # closed list: the owner's
            _rec("open", "2026-12-01T12:12:00Z", id="builder-1", kind="builder", M="M3")]  # a run item, not a question
    st = fs.run_stats(recs, ms, ids)
    assert st["firstPass"] == {"passed": 1, "total": 2}
    assert st["parks"] == {"count": 1, "milestones": 3}
    assert st["durations"] == [{"id": "M1", "seconds": 1800}, {"id": "M2", "seconds": 3900}]
    assert fs.run_stats([], ms, ids) is None
    assert fs.stats_text({"stats": st}) == "first pass 1/2 · questions 0.3 per milestone (1/3) · M1 30m, M2 1h05m"


def test_stats_reach_the_card_and_the_stats_flag(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    _ledger(repo, {"t": "attempt", "M": "M1", "kind": "builder"}, {"t": "verify", "M": "M1", "req": "*report*", "codeSha": SHA, "result": "PASS"})
    card, _ = card_of(tmp_path, monkeypatch, repo)
    assert card["stats"]["firstPass"] == {"passed": 1, "total": 1}
    assert fs.main(["--stats", "--roots", str(tmp_path)]) == 0
    assert "app/" + SLUG + ": first pass 1/1 · questions 0.0 per milestone (0/2)" in capsys.readouterr().out


# ---- 1.8.1: the band line is one short segment per change: project, milestone, progress, the ask, the wait ----

LONG = "unit suite: tests/x.test.ts fails only in the gate's candidate run, on its afterAll browser.close() hitting the default 10 s hook timeout while the machine is loaded"


def test_short_is_a_label_of_at_most_32_characters():
    s = fs._label(LONG)
    assert len(s) <= 32 and s.startswith("Unit suite") and s[0].isupper()
    assert fs._label("Question: Which colour (red or blue)? See https://example.com/x for owner-action-27 and req-12.") == "Which colour?"
    assert fs._label("Owner registers the Acme App (webhook) before M4a merges") == "Registers the Acme App before…"
    assert fs._label("hold: local merge while Actions billing is broken") == "Local merge while Actions…"
    assert fs._label("") == "Open question" and fs._label("req-12") == "Open question"
    assert fs._label("x" * 50) == "X" + "x" * 30 + "…"


def test_short_prefers_the_items_own_question_field():
    n = fs._need("requirement", "a long diagnostic paragraph that nobody can scan at a glance", "c", "w", question="Ship the red one?")
    assert n["short"] == "Ship the red one?"


def test_agent_routing_is_display_only_and_never_claims_an_owner_ask():
    assert fs._need("other", LONG, "c", "w")["agent"] is True
    assert fs._need("suite", "anything", "c", "w")["agent"] is True
    for kind in ("owner-action", "approve-plan", "release-pr", "billing", "credential", "paid", "gallery", "hold-review"):
        assert fs._need(kind, LONG, "c", "w")["agent"] is False
    assert fs._need("other", "flaky test; release to production now", "c", "w")["agent"] is False  # CLOSED stays the owner's
    assert fs._need("other", "Pick a colour", "c", "w")["agent"] is False


def test_ledger_question_field_reaches_the_need(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, name="acme-web", log=f"approved: {SHA}\n")
    _ledger(repo, {"t": "open", "id": "owner-action-2", "kind": "owner-action", "options": ["Run it"], "what": "a very long explanation of the production deploy " * 3, "question": "Deploy to production?"})
    card, _ = card_of(tmp_path, monkeypatch, repo)
    assert card["needsAll"][0]["short"] == "Deploy to production?" and card["needsAll"][0]["agent"] is False


def _cur(**kw):
    return {"milestone": "M4a", "milestoneIndex": 10, "milestoneCount": 27, "task": "T2", "taskIndex": 2, "taskCount": 6, "gapRound": 0, "gapRounds": 3,
            "since": fs.iso(time.time() - 38 * 60), **kw}


def _card(column="building", cur=None, needs=(), end=None):
    return {"column": column, "current": cur, "needsAll": list(needs), "run": {"lastEndState": end}}


def _n(short, agent=False, since=None, ms=None):
    return {"kind": "x", "text": short, "short": short, "agent": agent, "since": since, "milestone": ms}


def test_line_segments():
    now = time.time()
    ago = lambda secs: fs.iso(now - secs)  # noqa: E731
    seg = lambda c: fs._segment("acme-web", c, now)  # noqa: E731
    assert seg(_card(cur=_cur())) == "acme-web M4a 10/27 · T2/6 · 38m"
    assert seg(_card(cur=_cur(task="M4a-gap2", taskIndex=None, gapRound=2))) == "acme-web M4a 10/27 · gap fix 2/3 · 38m"
    asks = [_n(f"q{i}", since=ago(7 * 86400 + i)) for i in range(6)]
    assert seg(_card(cur=_cur(), needs=asks)) == "acme-web M4a 10/27 · T2/6 · ❗ 6 asks · 7d"
    assert seg(_card("needs-you", needs=[_n("Approve the visual review?", since=ago(14 * 60), ms="M3")])) == "acme-web M3 · ❗ Approve the visual review? · 14m"
    assert seg(_card("needs-you", needs=[_n("Approve the visual review?", ms="M3")])) == "acme-web M3 · ❗ Approve the visual review?"  # no since, no age
    assert seg(_card("needs-you", needs=[_n("Flaky test", agent=True, since=ago(12 * 60), ms="M1")])) == "acme-web M1 · fixing: Flaky test · 12m"
    assert "❗" not in seg(_card("needs-you", needs=[_n("Flaky test", agent=True, ms="M1")]))
    assert seg(_card("ready", needs=[_n("x", agent=True)], end="PARKED")) == "acme-web · parked"
    assert seg(_card("needs-you", needs=[_n("x", agent=True, ms="M4")], end="PARKED")) == "acme-web · M4 parked"
    assert seg(_card("done")) is None and seg(_card("ready")) is None and seg(_card("backlog")) is None


def test_line_orders_asks_first_and_joins_changes(monkeypatch):
    building = _card(cur=_cur())
    asking = _card("needs-you", needs=[_n("Pick one", ms="M2")])
    monkeypatch.setattr(fs, "project", lambda repo, **k: {"name": "acme-web", "changes": [building, asking, _card("done")]})
    out = fs.line("/nonexistent")
    assert out.split("  |  ")[0] == "acme-web M2 · ❗ Pick one" and out.split("  |  ")[1].startswith("acme-web M4a 10/27") and out.count("  |  ") == 1
    monkeypatch.setattr(fs, "project", lambda repo, **k: {"name": "acme-web", "changes": [_card("done")]})
    assert fs.line("/nonexistent") == ""


def test_line_of_a_real_repo_with_an_owner_ask(tmp_path):
    repo = make_repo(tmp_path, name="acme-web", log=f"approved: {SHA}\n")
    add_worktree(repo, f"milestone/{SLUG}-M1")
    _ledger(repo, {"t": "open", "id": "owner-action-2", "kind": "owner-action", "options": ["Run it"], "what": "deploy to production", "M": "M1", "question": "Deploy to production?"})
    p = run_cli("--repo", str(repo), "--line", env={"FACTORY_HOME": str(tmp_path / "fh")})
    assert re.fullmatch(r"acme-web M1 · ❗ Deploy to production\? · \d+m", p.stdout.strip()), p.stdout


def test_line_leaves_out_todos_due_at_release(tmp_path):
    """An owner to-do due before the release PR is not a ❗ ask while the run goes on."""
    repo = make_repo(tmp_path, name="acme-web", log=f"approved: {SHA}\n")
    add_worktree(repo, f"milestone/{SLUG}-M1")
    _ledger(repo, {"t": "open", "id": "owner-action-2", "kind": "owner-action", "M": "M1", "what": "Owner registers the GitHub App before the release PR merges"})
    _ledger(repo, {"t": "open", "id": "owner-action-3", "kind": "owner-action", "M": "M1", "what": "When you register the app (with owner-action-2): give it Members read"})
    p = run_cli("--repo", str(repo), "--line", env={"FACTORY_HOME": str(tmp_path / "fh")})
    assert "❗" not in p.stdout, p.stdout