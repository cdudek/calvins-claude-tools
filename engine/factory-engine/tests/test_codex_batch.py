"""The Codex overfit review of the 2.0 batch: one test per finding, each failing without its fix."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ci_paths, holdouts, risk
from factory_engine.change import Change
from factory_engine.config import DEFAULT_RISK
from factory_engine.stepkit import adr, architecture, plan, publish, report, standards, verify
from factory_engine.stepkit import risk as risk_step
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_adr import GOOD as GOOD_ADR
from tests.test_decisions_1213 import BOUND, MAP, RULES, candidate, ci_repo, git, put, selected
from tests.test_publish import Gh, ship_it
from tests.test_stepkit import SHA

PASS = [{"name": "ci", "bucket": "pass"}]


# ---- 1: the scope is the PR base to the candidate ----


def test_1_the_scope_ignores_an_integration_ref_that_already_points_at_the_candidate(
    tmp_path: Path,
) -> None:
    kit = candidate(tmp_path, {"src/ui/a.tsx": "x\n"}, {"src/auth/session.ts": "y\n"})
    git(kit.cwd, "update-ref", "refs/remotes/origin/main", "main")
    git(kit.cwd, "update-ref", "refs/factory/x/integration", "HEAD")
    ins = {"plannedTier": "low", "change": {"slug": "x"},
           "shipping": {"base": "main", "integration": "i"}}  # fmt: skip
    assert "src/auth/session.ts" in risk_step.scope_problem(kit, ins)


def test_1_a_diff_git_cannot_list_refuses_to_publish() -> None:
    kit = Kit(change=FakeChange(), cwd=Path("."), shell=FakeShell({"git rev-parse": (1, "")}),
              now=lambda: 1.0)  # fmt: skip
    why = risk_step.scope_problem(kit, {"plannedTier": "low", "shipping": {"base": "main"}})
    assert "scope is unchecked" in why
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (128, "fatal")})
    kit = Kit(change=FakeChange(), cwd=Path("."), shell=sh, now=lambda: 1.0)
    assert "scope is unchecked" in risk_step.scope_problem(kit, {"plannedTier": "low"})


# ---- 2: the CI selection belongs to its base and its candidate ----


def test_2_a_selection_is_recomputed_when_the_candidate_or_the_base_moves(tmp_path: Path) -> None:
    kit = ci_repo(tmp_path, {"README.md": "changed\n"})
    git(kit.cwd, "update-ref", "refs/remotes/origin/main", "main")
    ci = ci_paths.for_candidate(kit.shell, kit.cwd, "origin/main")
    assert ci is not None and ci["docsOnly"] and ci["head"] and ci["base"]
    assert ci_paths.current(kit.shell, kit.cwd, ci) == ci  # nothing moved
    put(kit.cwd, {"src/a.py": "new\n"})
    git(kit.cwd, "add", "-A")
    git(kit.cwd, "commit", "-qm", "a fix adds code")
    fixed = ci_paths.current(kit.shell, kit.cwd, ci)
    assert fixed is not None and not fixed["docsOnly"] and fixed["head"] != ci["head"]
    git(kit.cwd, "update-ref", "refs/remotes/origin/main", "HEAD~1")  # the base moved
    moved = ci_paths.current(kit.shell, kit.cwd, fixed)
    assert moved is not None and moved["base"] != fixed["base"]


def test_2_a_stale_selection_never_arms_auto_merge() -> None:
    stale = {"tier": "ship", "docsOnly": False, "jobs": [], **{**BOUND, "head": "f" * 40}}
    sh = Gh(checks=PASS)
    out, _ = ship_it(sh, ci=stale)  # recomputed against the fake base: its rules are unreadable
    assert out["output"]["status"] == "handoff"
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in sh.calls)
    assert ci_paths.current(sh, Path("."), {"tier": "ship"})["tier"] == "ask"  # type: ignore[index]


# ---- 3: a broad ownership glob covers the high-tier files under it ----


def test_3_a_glob_that_covers_a_sensitive_file_makes_the_plan_high(tmp_path: Path) -> None:
    kit = candidate(
        tmp_path, {"src/auth/session.py": "x\n", "src/ui/a.py": "y\n"}, {"z.txt": "z\n"}
    )
    ms = [{"tasks": [{"id": "T1", "files": ["src/**"]}]}]
    assert risk.plan_tier(ms, [], DEFAULT_RISK, kit.cwd) == "high"
    assert risk.plan_tier(ms, [], DEFAULT_RISK) == "low"  # without the tree: what it said before
    narrow = [{"tasks": [{"id": "T1", "files": ["src/ui/*"]}]}]
    assert risk.plan_tier(narrow, [], DEFAULT_RISK, kit.cwd) == "low"


# ---- 4: an empty selection skips the suites only for documentation ----


def test_4_a_no_job_selection_skips_only_documentation(tmp_path: Path) -> None:
    rules = {**RULES, "rules": [*RULES["rules"], {"paths": ["tools/*"], "tier": "ship", "run": []}]}
    code = selected(ci_repo(tmp_path / "a", {"tools/run.sh": "x\n"}, rules))
    assert code is not None and code["jobs"] == [] and code["docsOnly"] is False
    docs = selected(ci_repo(tmp_path / "b", {"docs/pic.png": "x\n", "README.md": "z\n"}, rules))
    assert docs is not None and docs["docsOnly"] is True


def test_4_a_docs_only_diff_skips_the_suites_never_the_verifier(tmp_path: Path) -> None:
    from tests.test_stepkit import M1, accepted, doc

    shell = FakeShell({"git rev-parse": (0, SHA + "\n")})
    kit = Kit(change=FakeChange(recs=[accepted("M1", "T1"), accepted("M1", "T2")]),
              cwd=tmp_path, shell=shell, now=lambda: 1.0)  # fmt: skip
    ci = {"docsOnly": True, "tier": "ship", "jobs": [], **BOUND}
    final = doc(milestones=[M1], scope="final", tier="high", ci=ci)  # a behavioural plan
    out = verify.prepare(final, kit)
    assert not out.get("skip") and out["output"]["inputs"]["expected"]["requirements"]
    # no verifier report, so no PASS row: the release has no result for the requirement
    res = verify.evaluate(doc(None, milestones=[M1], scope="final", ci=ci), kit)
    assert res["outcome"] != "passed"
    assert not [r for r in kit.change.records() if r.get("t") == "verify" and r["req"] == "req-1"]
    body = publish.pr_body("x", ci=ci)
    assert "- **Policy skip:** suites skipped (docs-only)" in body


# ---- 5: every hidden check owes a result ----


def test_5_every_hidden_check_of_the_private_store_needs_a_result(tmp_path: Path) -> None:
    store = tmp_path / "store"
    put(store, {"scenario-1.md": "a\n", "scenario-2.md": "b\n"})
    assert holdouts.ids(store) == ["scenario-1", "scenario-2"]
    exp = {"candidate": SHA, "holdoutDigest": None, "requirements": []}
    rep = {"testedRevision": SHA, "requirements": [],
           "scenarios": [{"id": "scenario-1", "result": "PASS"}]}  # fmt: skip
    chk = report.check(rep, exp, holdouts.ids(store))
    assert not chk.ok and "scenario-2" in chk.problems[0]
    both = {**rep, "scenarios": [*rep["scenarios"], {"id": "x/scenario-2.md", "result": "PASS"}]}
    assert report.check(both, exp, holdouts.ids(store)).ok
    carried = {**exp, "carriedScenarios": [{"id": "scenario-2", "result": "PASS"}]}
    assert report.check(rep, carried, holdouts.ids(store)).ok  # a carried PASS answers too


# ---- 6: auto-merge is bound to the verified head ----


class Refusing(Gh):
    def run(self, argv: list[str], cwd: Any = None) -> tuple[int, str]:
        if argv[:3] == ["gh", "pr", "merge"]:
            self.calls.append(argv)
            return 1, "head branch was modified"
        return super().run(argv, cwd)


def test_6_auto_merge_names_the_verified_head_and_a_refusal_leaves_the_pr_to_the_owner() -> None:
    ci = {"tier": "ship", "docsOnly": False, "jobs": ["static"], **BOUND}
    sh = Gh(checks=PASS)
    ship_it(sh, ci=ci)
    merge = next(c for c in sh.calls if c[:3] == ["gh", "pr", "merge"])
    assert merge[-2:] == ["--match-head-commit", SHA]
    sh = Refusing(checks=PASS)
    out, _ = ship_it(sh, ci=ci)
    assert out["output"]["status"] == "handoff" and "auto-merge was refused" in out["log"]


# ---- 7: per-hidden-check rows are verifier-private ----


def test_7_hidden_rows_never_reach_the_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leg = FakeChange()
    exp = {"candidate": SHA, "holdoutDigest": None, "requirements": []}
    chk = report.Checked(scenarios=[{"id": "scenario-1.md", "result": "FAIL"}])
    verify.record_verify(Kit(change=leg, cwd=tmp_path, shell=FakeShell(), now=lambda: 1.0),
                         "M1", exp, chk, "c0de", "FAIL")  # fmt: skip
    assert leg.hidden == [{"M": "M1", "check": "scenario-1", "codeSha": "c0de", "result": "FAIL"}]
    assert not any("hidden" in json.dumps(r) or "scenario" in json.dumps(r) for r in leg.recs)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    real = Change(repo=repo, plan_path="p", approved="a", slug="x")
    real.add_hidden(leg.hidden[0])
    assert real.hidden_results() == leg.hidden
    assert holdouts.results_file(repo, "x").is_relative_to(tmp_path / "home")  # outside the repo
    assert not (repo / ".factory").exists()


# ---- 8: a reused PR gets this candidate's proof ----


def test_8_a_reused_pr_body_is_refreshed_with_the_verified_head() -> None:
    sh = Gh(checks=PASS)  # `gh pr list` answers PR 7: it is reused, not created
    ship_it(sh)
    edit = next(c for c in sh.calls if c[:4] == ["gh", "pr", "edit", "7"])
    assert edit[4] == "--body" and f"**Verified head:** {SHA}" in edit[5]
    assert not any(c[:3] == ["gh", "pr", "create"] for c in sh.calls)


# ---- 9: sensitive names are words, not substrings ----


def test_9_sensitive_names_match_whole_words_and_repo_overrides_stay_globs() -> None:
    def hit(path: str, rules: dict[str, Any] = DEFAULT_RISK) -> bool:
        return "sensitive" in risk.categories(path, rules)

    assert not hit("docs/authors.md") and not hit("src/tokenizer.py")
    assert hit("src/auth/login.ts") and hit("src/api-token.ts") and hit("src/authService.ts")
    assert hit("config/secrets.yml") and hit("keys/server.pem") and hit(".env.local")
    over = {**DEFAULT_RISK, "paths": {"sensitive": {"tier": "high", "globs": ["*auth*"]}}}
    assert hit("docs/authors.md", over)  # a repo that writes a glob keeps substring matching


# ---- 10: the architecture check reads runtime manifests and source only ----


def test_10_fixtures_assets_and_generated_dirs_are_not_runtime_changes(tmp_path: Path) -> None:
    deps = json.dumps({"dependencies": {"left-pad": "1"}})
    kit = candidate(tmp_path, {**MAP, "a.py": "x\n"},
                    {"tests/fixtures/package.json": deps, "vendor/x/package.json": deps,
                     "media/logo.webp": "x\n", "gen/tests/t.py": "x\n", "real/package.json": deps,
                     "real/a.py": "x\n"})  # fmt: skip
    assert architecture.missing(kit, "main") == [
        "dependency left-pad (real/package.json)",
        "top-level directory real/",
    ]


def test_10_a_directory_a_check_declares_counts_as_source(tmp_path: Path) -> None:
    files = {**MAP, ".factory/factory.yaml": "checks:\n  - command: make\n    when: widget\n"}
    kit = candidate(tmp_path, files, {"widget/data.bin": "x\n", "other/data.bin": "x\n"})
    assert architecture.missing(kit, "main") == ["top-level directory widget/"]


# ---- 11: old ADRs are grandfathered; the planner can write new ones ----


def test_11_an_untouched_legacy_adr_is_not_revalidated_an_edited_one_is(tmp_path: Path) -> None:
    old = "docs/adr/0001-old.md"
    block = "```json factory\n" + json.dumps({"milestones": [], "adrs": [old]}) + "\n```"
    kit = candidate(tmp_path, {"changes/x/plan.md": block, old: "# 0001 old\n\n## Context\nx\n"},
                    {"src/a.py": "x\n"})  # fmt: skip
    change = {"planPath": "changes/x/plan.md", "approved": git(kit.cwd, "rev-parse", "main")}
    assert adr.adr_problems(change, kit.cwd, RealShell()) == []
    put(kit.cwd, {old: "# 0001 old\n\n## Context\nedited\n"})
    git(kit.cwd, "commit", "-qam", "edit the ADR")
    assert "frontmatter" in adr.adr_problems(change, kit.cwd, RealShell())[0]


def test_11_the_planner_may_return_adr_files() -> None:
    path = "docs/adr/0007-use-a-queue.md"
    assert plan.adr_errs(path, GOOD_ADR) == []
    assert "not docs/adr/NNNN" in plan.adr_errs("notes/x.md", GOOD_ADR)[0]
    assert plan.adr_errs(path, "# no frontmatter")


# ---- 12: nested instructions are found under a glob and for allowTestEdits ----


def test_12_a_glob_finds_the_nested_agent_files_of_what_it_matches(tmp_path: Path) -> None:
    kit = candidate(tmp_path, {"AGENTS.md": "r\n", "packages/api/AGENTS.md": "a\n",
                               "packages/api/x.py": "x\n", "packages/web/y.py": "y\n"},
                    {"z.txt": "z\n"})  # fmt: skip
    assert standards.agent_files(kit.cwd, ["packages/**"]) == [
        "packages/api/AGENTS.md",
        "AGENTS.md",
    ]
    assert standards.agent_files(kit.cwd, ["packages/web/*"]) == ["AGENTS.md"]
    assert standards.agent_files(kit.cwd, ["newdir/**"]) == ["AGENTS.md"]  # matches nothing yet
    from factory_engine.stepkit.native import owned_files

    task = {"files": ["a.py"], "allowTestEdits": ["packages/api/test_x.py"]}
    assert owned_files(task) == ["a.py", "packages/api/test_x.py"]


# ---- 13: a malformed rule selects everything and asks ----


def test_13_a_rule_with_a_list_for_its_tier_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    bad = {"jobs": ["unit"], "rules": [{"paths": ["*"], "tier": ["ship"], "run": []}]}
    got = selected(ci_repo(tmp_path, {"README.md": "z\n"}, bad))
    assert got is not None and got["tier"] == "ask" and got["jobs"] == ci_paths.STAGES
    assert not got["docsOnly"]
