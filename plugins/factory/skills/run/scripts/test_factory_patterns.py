import contextlib
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from test_task_step import PLAN, SLUG, TS, git, milestone_repo, ok

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parents[2]
FIX = HERE / "fixtures"


def load(name, file):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FP, FS, LEDGER = load("factory_patterns", "factory-patterns.py"), load("factory_status", "factory-status.py"), load("ledger_t", "ledger.py")


def scores(repo):
    return [(r["scorer"], r.get("M"), r.get("task")) for r in TS.ledger.read(repo, SLUG) if r["t"] == "score"]


def test_score_records_every_hit_with_evidence_and_drops_unknown_ids(tmp_path):
    repo, sha = milestone_repo(tmp_path, PLAN)
    code, out = ok(repo, sha, "score", "--report", str(FIX / "score-hits-report.md"))
    assert code == 0 and "SCORE OK M1: redundant-test, owner-decides-park" in out
    assert scores(repo) == [("redundant-test", "M1", "T1"), ("owner-decides-park", "M1", None)]
    rec = [r for r in TS.ledger.read(repo, SLUG) if r["t"] == "score"][0]
    assert rec["evidence"].startswith("tests/cart.test.ts") and rec["where"] == "tests/cart.test.ts:42"
    assert "already scored" in ok(repo, sha, "score", "--report", str(FIX / "score-hits-report.md"))[1] and len(scores(repo)) == 2  # a milestone is scored once


def test_score_records_none_for_a_clean_milestone(tmp_path):
    repo, sha = milestone_repo(tmp_path, PLAN)
    code, out = ok(repo, sha, "score", "--report", str(FIX / "score-clean-report.md"))
    assert code == 0 and scores(repo) == [("none", "M1", None)]


def test_score_never_fails_on_a_missing_or_empty_report(tmp_path):
    repo, sha = milestone_repo(tmp_path, PLAN)
    code, out = ok(repo, sha, "score", "--report", "no-such-file.md")
    assert code == 0 and "skipped" in out
    (repo / "empty.md").write_text("the judge said nothing useful\n")
    code, out = ok(repo, sha, "score", "--report", "empty.md")
    assert code == 0 and "skipped" in out and scores(repo) == []


def test_catalogue_scorer_script_and_agent_agree():
    ids = set(re.findall(r"^## ([a-z-]+)$", (PLUGIN.parents[1] / "engine/factory-engine/src/factory_engine/references/scorers.md").read_text(), re.M))
    assert len(ids) == 8 and ids == TS.SCORERS == set(FP.CAUSE)
    agent = (PLUGIN / "agents/run-scorer.md").read_text()
    head = agent.split("---")[1]
    assert "model: sonnet" in head and "effort: medium" in head
    assert re.search(r"^tools: Read, Grep, Glob, Bash$", head, re.M) and "Edit" not in head and "Write" not in head  # read-only
    assert "SCORE none" in agent and "scorers.md" in agent


def make_run(tmp_path, name, slug, recs):
    repo = tmp_path / name
    (repo / "changes" / slug).mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main", str(repo))
    for r in recs:
        LEDGER.add(repo, slug, {"t": "score", **r})
    return repo


def three_runs(tmp_path):
    e = "acme-checkout tests/cart.test.ts:42 repeats a test, token=abc123secret"
    return [make_run(tmp_path, "acme-app", "2026-12-01-acme-checkout", [{"scorer": "redundant-test", "M": "M1", "evidence": e}, {"scorer": "redundant-test", "M": "M2", "evidence": e},
                                                                        {"scorer": "scope-creep", "M": "M1", "evidence": "edited src/other.ts"}]),
            make_run(tmp_path, "acme-web", "2026-12-02-acme-login", [{"scorer": "redundant-test", "M": "M1", "evidence": "a duplicate case"}, {"scorer": "none", "M": "M2"}]),
            make_run(tmp_path, "acme-api", "2026-12-03-acme-sync", [{"scorer": "scope-creep", "M": "M1", "evidence": "another file"}, {"scorer": "none", "M": "M1"}])]


def patterns(*args):
    return subprocess.run([sys.executable, str(HERE / "factory-patterns.py"), *args], capture_output=True, text=True)


def test_aggregator_counts_split_at_the_threshold_and_scrubs_the_proposal(tmp_path):
    runs = [str(r) for r in three_runs(tmp_path)]
    p = patterns("--json", "--repo", *runs)
    assert p.returncode == 0, p.stderr
    agg = json.loads(p.stdout)
    assert agg["runs"] == 3
    (cand,), (watch,) = agg["candidates"], agg["watching"]
    assert (cand["id"], cand["hits"], cand["runs"]) == ("redundant-test", 3, 2) and (watch["id"], watch["hits"], watch["runs"]) == ("scope-creep", 2, 2)  # 3 hits in 2 runs vs 2 hits
    assert cand["first"] and cand["last"] and len(cand["examples"]) == 3
    assert cand["proposal"]["cause"] and cand["proposal"]["change"]
    for private in ("acme", "cart.test", "abc123secret", "other.ts"):  # app names, repo names, files and secrets never leave
        assert private not in p.stdout
    assert "[REDACTED]" in p.stdout and "run-1" in p.stdout
    text = patterns("--repo", *runs).stdout
    assert "- redundant-test: 3 hits in 2 runs" in text and "WATCHING 1" in text and "acme" not in text


def test_lines_print_only_the_top_candidates(tmp_path):
    runs = [str(r) for r in three_runs(tmp_path)]
    assert patterns("--lines", "--repo", *runs).stdout == "IMPROVE redundant-test seen 3 times in 2 runs\n"
    assert patterns("--lines", "--repo", runs[2]).stdout == ""


def test_retro_tags_count_with_the_score_hits(tmp_path):
    runs = [str(r) for r in three_runs(tmp_path)]
    (Path(runs[2]) / "changes" / "2026-12-03-acme-sync" / "retro.md").write_text("## Factory\n- evidence: gate looped; scorer: gate-workaround\n- evidence: again; scorer: gate-workaround\n- scorer: gate-workaround\n")
    agg = json.loads(patterns("--json", "--repo", *runs).stdout)
    assert next(p for p in agg["watching"] if p["id"] == "gate-workaround")["hits"] == 3  # one run only: watching, not a candidate


def test_done_end_message_lists_top_candidates(tmp_path):
    three_runs(tmp_path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        TS.improve_say(SimpleNamespace(root=tmp_path / "acme-app"))
    assert buf.getvalue() == "IMPROVE redundant-test seen 3 times in 2 runs\n"


def test_stats_show_hits_per_scorer():
    recs = [{"t": "score", "scorer": "redundant-test", "M": "M1"}, {"t": "score", "scorer": "redundant-test", "M": "M2"}, {"t": "score", "scorer": "none", "M": "M3"}]
    st = FS.run_stats(recs, [], set())
    assert st["scores"] == {"redundant-test": 2}
    assert "scores redundant-test x2" in FS.stats_text({"stats": st})
    assert "scores" not in FS.run_stats([{"t": "verify", "M": "M1"}], [], set())


def test_new_script_is_synced_and_status_copies_match():
    hook = load("sync_scripts", "../../../hooks/sync-scripts.py")
    assert "factory-patterns.py" in hook.FILES
    assert (HERE / "factory-status.py").read_bytes() == (PLUGIN.parent / "factory-status/bin/factory-status.py").read_bytes()
