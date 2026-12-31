"""The owner's 2026-12-13 decisions: the architecture check is code, a diff that leaves the approved
scope parks, and the gate shares CI's `.github/ci-paths.json`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factory_engine import ci_paths
from factory_engine.config import DEFAULT_RISK
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.stepkit import architecture, publish, verify
from factory_engine.stepkit import risk as risk_step
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit, RealShell
from tests.conftest import gate_row
from tests.test_publish import Gh, ship_it
from tests.test_stepkit import SHA, doc, full_release_ledger, release_doc

# ---- a throwaway repo with a base commit and a candidate on a branch ----


def git(repo: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


def put(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)


def candidate(tmp: Path, base: dict[str, str], work: dict[str, str]) -> Kit:
    """`main` holds `base`; the checked-out branch `work` adds `work` on top of it."""
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    put(repo, base)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "checkout", "-qb", "work")
    put(repo, work)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "work")
    return Kit(change=FakeChange(), cwd=repo, shell=RealShell(), now=lambda: 1.0)


MAP = {"ARCHITECTURE.md": "# Architecture\n\nThe app talks to postgres.\n"}
PKG = json.dumps({"dependencies": {"express": "1"}, "devDependencies": {"vitest": "1"}})


def lacking(kit: Kit) -> list[str]:
    return architecture.missing(kit, "main")


# ---- 3: the ARCHITECTURE.md check is a script ----


def test_a_new_runtime_dependency_the_map_does_not_name_is_listed(tmp_path: Path) -> None:
    more = json.dumps({"dependencies": {"express": "1", "left-pad": "1"}})
    kit = candidate(tmp_path, {**MAP, "package.json": PKG}, {"package.json": more})
    assert lacking(kit) == ["dependency left-pad (package.json)"]
    put(kit.cwd, {"ARCHITECTURE.md": MAP["ARCHITECTURE.md"] + "Padding: left_pad.\n"})
    git(kit.cwd, "commit", "-qam", "document it")
    assert lacking(kit) == []  # `_` and `-` are one name


def test_a_dev_dependency_and_an_unchanged_manifest_name_nothing(tmp_path: Path) -> None:
    dev = json.dumps(
        {"dependencies": {"express": "1"}, "devDependencies": {"vitest": "1", "x": "1"}}
    )
    kit = candidate(tmp_path, {**MAP, "package.json": PKG}, {"package.json": dev})
    assert lacking(kit) == []


@pytest.mark.parametrize(
    ("manifest", "before", "after", "name"),
    [
        ("pyproject.toml", '[project]\ndependencies = ["requests>=2"]\n',
         '[project]\ndependencies = ["requests>=2", "httpx>=0.27"]\n', "httpx"),
        ("requirements.txt", "requests==2\n", "requests==2\nrich==13  # pretty\n", "rich"),
        ("requirements-dev.txt", "pytest\n", "pytest\nhypothesis\n", ""),
        ("Gemfile", "gem 'rails'\n", "gem 'rails'\ngem 'sidekiq'\ngroup :test do\n  gem 'rspec'\nend\n",
         "sidekiq"),
        ("go.mod", "module m\nrequire (\n\ta.io/x v1\n)\n",
         "module m\nrequire (\n\ta.io/x v1\n\tb.io/y v2\n\tc.io/z v3 // indirect\n)\n", "b.io/y"),
        ("Cargo.toml", '[dependencies]\nserde = "1"\n', '[dependencies]\nserde = "1"\ntokio = "1"\n',
         "tokio"),
        ("composer.json", '{"require": {"php": "8", "a/b": "1"}}',
         '{"require": {"php": "8", "a/b": "1", "c/d": "2"}}', "c/d"),
    ],
)  # fmt: skip
def test_every_common_manifest_is_read(
    tmp_path: Path, manifest: str, before: str, after: str, name: str
) -> None:
    kit = candidate(tmp_path, {**MAP, manifest: before}, {manifest: after})
    assert lacking(kit) == ([f"dependency {name} ({manifest})"] if name else [])


def test_a_new_top_level_source_directory_is_listed_but_docs_and_tests_are_not(
    tmp_path: Path,
) -> None:
    kit = candidate(tmp_path, {**MAP, "src/a.py": "x\n"},
                    {"billing/charge.py": "x\n", "docs/guide.md": "x\n", "tests/t.py": "x\n",
                     "assets/logo.png": "x\n", ".github/w.yml": "x\n"})  # fmt: skip
    assert lacking(kit) == ["top-level directory billing/"]
    put(kit.cwd, {"ARCHITECTURE.md": MAP["ARCHITECTURE.md"] + "`billing/` charges cards.\n"})
    git(kit.cwd, "commit", "-qam", "document it")
    assert lacking(kit) == []


def test_a_repo_with_no_manifest_and_no_new_directory_skips_both_parts(tmp_path: Path) -> None:
    kit = candidate(tmp_path, {**MAP, "main.c": "int x;\n"}, {"main.c": "int y;\n"})
    assert lacking(kit) == []


def test_the_script_names_each_missing_item_and_stales_the_run(tmp_path: Path) -> None:
    more = json.dumps({"dependencies": {"express": "1", "left-pad": "1"}})
    kit = candidate(tmp_path, {**MAP, "package.json": PKG, "a/x.py": "x\n"},
                    {"package.json": more, "b/y.py": "x\n"})  # fmt: skip
    git(kit.cwd, "update-ref", "refs/remotes/origin/main", "main")
    ins = {"shipping": {"base": "main"}, "change": {"slug": "x"}}
    out = architecture.script_run(doc(**ins), kit)
    assert out["output"]["status"] == "stale"
    assert out["output"]["missing"] == ["dependency left-pad (package.json)",
                                        "top-level directory b/"]  # fmt: skip
    assert "left-pad" in out["log"] and "b/" in out["log"]
    assert architecture.script_eval(out, kit)["outcome"] == "stale"


def test_the_release_checks_the_document_in_code_and_only_the_sweep_runs_the_agent() -> None:
    steps = load_merged(SHIPPED / "flows" / "release.yaml")[0].by_id()
    assert steps["architecture-check"].uses == "architecture-script"
    assert steps["architecture-check"].agent is None
    assert set(steps["architecture-check"].next) == {"current", "stale"}
    # free code: no visit cap a resume could spend before the check after the fix (run 8)
    assert steps["architecture-check"].max_visits is None
    sweep = load_merged(SHIPPED / "flows" / "sweep.yaml")[0].by_id()
    assert sweep["architecture-check"].uses == "architecture-check"
    assert sweep["architecture-check"].agent == "architecture-reviewer"
    assert load_stepdefs(SHIPPED / "steps")["architecture-script"].run.kind == "script"


# ---- 5: a diff that leaves the approved scope parks ----


def kit_for(tmp: Path, numstat: str) -> Kit:
    names = "\n".join(row.split("\t")[-1] for row in numstat.splitlines())  # `diff --name-only`
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (0, names)})
    return Kit(change=FakeChange(), cwd=tmp, shell=sh, now=lambda: 1.0)


SHIP = {"base": "main", "integration": "integ"}


def final_kit(tmp: Path, numstat: str) -> Kit:
    return kit_for(tmp, numstat)


def test_a_light_plan_whose_final_diff_touches_a_sensitive_path_parks_before_the_pr(
    tmp_path: Path,
) -> None:
    ok = kit_for(tmp_path, "3\t1\tsrc/ui/a.tsx\n")
    assert risk_step.scope_problem(ok, {"plannedTier": "normal", "shipping": SHIP}) == ""
    # a fix round added src/auth/session.ts after the release began: only the final check sees it
    k = kit_for(tmp_path, "3\t1\tsrc/ui/a.tsx\n4\t0\tsrc/auth/session.ts\n")
    why = risk_step.scope_problem(k, {"plannedTier": "normal", "shipping": SHIP})
    assert (
        "src/auth/session.ts" in why and "src/ui/a.tsx" not in why and "approved as normal" in why
    )
    out = publish.release_pr_run(release_doc(plannedTier="low", shipping=SHIP), k_release(k))
    assert out["output"]["status"] == "refused" and "src/auth/session.ts" in out["output"]["why"]
    assert not any(c[:2] == ["git", "push"] for c in k.shell.calls)  # nothing was published


def k_release(k: Kit) -> Kit:
    k.change = FakeChange(recs=full_release_ledger(), holdout="d1")
    return k


def test_a_diff_inside_the_plan_a_high_plan_and_a_big_light_diff_release(tmp_path: Path) -> None:
    ins = {"shipping": SHIP}
    assert (
        risk_step.scope_problem(
            kit_for(tmp_path, "3\t1\tsrc/ui/a.tsx\n"), {**ins, "plannedTier": "low"}
        )
        == ""
    )
    sensitive = kit_for(tmp_path, "3\t1\tsrc/auth/login.ts\n")
    assert risk_step.scope_problem(sensitive, {**ins, "plannedTier": "high"}) == ""
    big = "".join(f"60\t60\tsrc/f{i}.ts\n" for i in range(8))  # size reaches normal, never exceeds
    assert risk_step.scope_problem(kit_for(tmp_path, big), {**ins, "plannedTier": "low"}) == ""
    # no recorded tier never releases a high diff (the release computes it from the diff)
    assert "No tier was recorded" in risk_step.scope_problem(sensitive, ins)
    assert risk_step.scope_problem(kit_for(tmp_path, "3\t1\tsrc/ui/a.tsx\n"), ins) == ""


def test_the_scope_is_checked_once_on_the_final_candidate_by_the_release_pr_step() -> None:
    steps = load_merged(SHIPPED / "flows" / "release.yaml")[0].by_id()
    assert steps["release-pr"].with_["plannedTier"] == "plan.plannedTier"
    assert "plannedTier" not in steps["risk"].with_ and "scope" not in steps


def test_the_planned_tier_is_the_plans_own_not_the_diffs() -> None:
    assert DEFAULT_RISK["paths"]["migrations"]["tier"] == "high"  # what the check reuses


# ---- 6: the gate shares CI's rules file ----

RULES = {
    "jobs": ["static", "unit", "build"],
    "rules": [
        {"paths": ["docs/*", "*.md"], "tier": "ship", "run": []},
        {"paths": ["src/*"], "tier": "show", "run": ["static", "unit"]},
    ],
}


def ci_repo(tmp: Path, work: dict[str, str], rules: Any = RULES) -> Kit:
    base = {".github/ci-paths.json": rules if isinstance(rules, str) else json.dumps(rules)}
    return candidate(tmp, {"README.md": "r\n", "src/a.py": "x\n", **base}, work)


def selected(kit: Kit) -> dict[str, Any] | None:
    return ci_paths.for_candidate(kit.shell, kit.cwd, "main")


def test_a_docs_only_candidate_selects_no_job_and_a_code_one_selects_its_jobs(
    tmp_path: Path,
) -> None:
    docs = selected(ci_repo(tmp_path / "a", {"README.md": "changed\n", "docs/x.md": "y\n"}))
    assert docs is not None and docs["jobs"] == [] and docs["docsOnly"] and docs["tier"] == "ship"
    code = selected(ci_repo(tmp_path / "b", {"src/a.py": "y\n", "README.md": "z\n"}))
    assert code is not None and code["jobs"] == ["static", "unit"] and code["tier"] == "show"
    assert not code["docsOnly"]


def test_an_unknown_path_and_the_gate_files_select_every_job_and_ask(tmp_path: Path) -> None:
    unknown = selected(ci_repo(tmp_path / "a", {"lib/b.py": "y\n"}))
    assert unknown is not None and unknown["jobs"] == ["static", "unit", "build"]
    assert unknown["tier"] == "ask" and not unknown["docsOnly"]
    for n, path in enumerate((".github/workflows/ci.yml", "terraform/main.tf", "scripts/ci-local",
                              ".github/ci-paths.json")):  # fmt: skip
        got = selected(ci_repo(tmp_path / f"g{n}", {"README.md": "z\n", path: "{}\n"}))
        assert got is not None and got["tier"] == "ask" and got["jobs"] == RULES["jobs"], path


def test_the_first_matching_rule_wins_and_the_rules_come_from_the_base(tmp_path: Path) -> None:
    first = {**RULES, "rules": [{"paths": ["src/*"], "tier": "ship", "run": []}, *RULES["rules"]]}
    got = selected(ci_repo(tmp_path / "a", {"src/a.py": "y\n"}, first))
    # no job, but a source file is no documentation: its checks still run
    assert got is not None and got["jobs"] == [] and not got["docsOnly"] and got["tier"] == "ship"
    # the candidate rewrites the rules to relabel its own path: the base's rules still apply
    relaxed = {"rules": [{"paths": ["lib/*"], "tier": "ship", "run": []}]}
    got = selected(ci_repo(tmp_path / "b", {"lib/b.py": "y\n", ".github/ci-paths.json":
                                            json.dumps(relaxed)}))  # fmt: skip
    assert got is not None and got["tier"] == "ask" and not got["docsOnly"]


def test_no_rules_file_at_the_base_behaves_as_before_and_unreadable_rules_ask(
    tmp_path: Path,
) -> None:
    kit = candidate(tmp_path / "a", {"README.md": "r\n"}, {"README.md": "z\n"})
    assert selected(kit) is None
    kit = candidate(tmp_path / "b", {"README.md": "r\n"}, {".github/ci-paths.json": "{}"})
    assert selected(kit) is None  # a file the candidate adds is not the base's
    bad = selected(ci_repo(tmp_path / "c", {"README.md": "z\n"}, "{not json"))
    assert bad is not None and bad["tier"] == "ask" and not bad["docsOnly"]


def test_the_release_risk_step_reads_the_rules_for_the_pr_base(tmp_path: Path) -> None:
    kit = ci_repo(tmp_path, {"README.md": "changed\n"})
    git(kit.cwd, "update-ref", "refs/remotes/origin/main", "main")
    ins = {"shipping": {"base": "main"}, "ci": True}
    out = risk_step.risk_run(doc(**ins), kit)["output"]
    assert out["ci"]["docsOnly"] is True and out["ci"]["tier"] == "ship"
    assert "ci" not in risk_step.risk_run(doc(shipping={"base": "main"}), kit)["output"]
    bare = candidate(tmp_path / "bare", {"README.md": "r\n"}, {"README.md": "z\n"})
    git(bare.cwd, "update-ref", "refs/remotes/origin/main", "main")
    assert "ci" not in risk_step.risk_run(doc(**ins), bare)["output"]  # no file: as today


BOUND = {"baseRef": "origin/main", "base": SHA, "head": SHA}  # the selection's own commits
DOCS = {"docsOnly": True, "tier": "ship", "jobs": [], **BOUND}


def test_a_docs_only_candidate_skips_the_suites_only(tmp_path: Path) -> None:
    from factory_engine import gate_run

    k = Kit(change=FakeChange(), cwd=tmp_path, shell=FakeShell({"git rev-parse": (0, SHA)}),
            now=lambda: 1.0)  # fmt: skip
    assert gate_run.Gate.from_doc(doc(ci=DOCS), k).docs_only is True
    assert gate_run.Gate.from_doc(doc(ci=None), k).docs_only is False


def test_a_code_candidate_still_runs_the_final_check_in_full(tmp_path: Path) -> None:
    code = {"docsOnly": False, "tier": "show", "jobs": ["static"], **BOUND}
    k = Kit(change=FakeChange(), cwd=tmp_path, shell=FakeShell({"git rev-parse": (0, SHA)}),
            now=lambda: 1.0)  # fmt: skip
    assert verify.docs_only({"scope": "final", "ci": code}, k) is False
    assert verify.docs_only({"scope": "final"}, k) is False
    assert verify.docs_only({"scope": "milestone", "ci": DOCS}, k) is False  # the release's only


def test_the_release_flow_hands_the_ci_selection_to_every_station_that_uses_it() -> None:
    steps = load_merged(SHIPPED / "flows" / "release.yaml")[0].by_id()
    for sid in ("suites", "gate", "regate", "final-verify", "release-pr"):
        assert steps[sid].with_["ci"] == "steps.risk.output.ci", sid


# ---- 6: auto-merge only for ship or show ----


def armed(sh: Gh) -> bool:
    return any(c[:3] == ["gh", "pr", "merge"] and "--auto" in c for c in sh.calls)


@pytest.mark.parametrize(("tier", "arms"), [("ship", True), ("show", True), ("ask", False)])
def test_auto_merge_is_armed_for_ship_and_show_never_for_ask(tier: str, arms: bool) -> None:
    sh = Gh(checks=[{"name": "ci", "bucket": "pass"}])
    out, _ = ship_it(sh, ci={"tier": tier, "docsOnly": False, "jobs": ["static"], **BOUND})
    assert out["output"]["status"] == "handoff" and armed(sh) is arms


def test_a_reproduced_blocking_finding_left_open_is_never_auto_merged_and_reaches_the_pr() -> None:
    finding = {
        "severity": "major",
        "file": "a.py",
        "line": 3,
        "message": "leaks",
        "reproduced": True,
    }
    ci = {"tier": "ship", "docsOnly": False, "jobs": ["static"], **BOUND}
    sh = Gh(checks=[{"name": "ci", "bucket": "pass"}])
    out, _ = ship_it(sh, ci=ci, triageItems=[{"reason": "security: major a.py:3 leaks",
                                              "finding": finding}])  # fmt: skip
    assert out["output"]["status"] == "handoff" and not armed(sh)
    assert any("security: major a.py:3 leaks" in a for c in sh.calls for a in c)  # the PR body
    plain = Gh(checks=[{"name": "ci", "bucket": "pass"}])  # an item with no finding stays armed
    ship_it(plain, ci=ci, triageItems=[{"reason": "architecture: stale"}])
    assert armed(plain)


def test_no_rules_file_arms_nothing_and_an_armed_pr_is_not_armed_twice() -> None:
    sh = Gh(checks=[])
    ship_it(sh)
    assert not armed(sh)
    again = Gh(view={"autoMergeRequest": {"mergeMethod": "SQUASH"}}, checks=[])
    ship_it(again, ci={"tier": "ship", "docsOnly": False, "jobs": [], **BOUND})
    assert not armed(again)


# ---- the release PR body is the proof surface; one ADR policy; the run record ----

LEDGER = [
    {"t": "evidence", "M": "M1", "req": "req-1", "command": "npm test", "result": "PASS"},
    {"t": "verify", "M": "M1", "req": "req-1", "codeSha": "c0de", "result": "PASS",
     "label": "builder", "observed": "3 passed"},
    {"t": "evidence", "kind": "checks", "M": "M1", "codeSha": "c0de", "result": "PASS",
     "command": "make check"},
]  # fmt: skip


def test_the_proof_has_one_line_per_requirement_and_never_a_hidden_checks_contents() -> None:
    hidden = [{"check": "scenario-1", "codeSha": "c0de", "result": "FAIL", "text": "never shown"}]
    row = {**gate_row(), "target": "b" * 40}
    lines = publish.proof_lines(LEDGER, ["req-1", "req-2"], "c0de", hidden, gate=row)
    assert lines == [
        "- **req-1:** builder `npm test` PASS; final check PASS (builder) saw `3 passed`",
        "- **req-2:** builder none; final check none",
        "- **hidden test scenario-1:** FAIL",
        "- **Repo checks:** PASS (make check)",
        "- **Suite unit:** passed",
        "- **Checked commit:** aaaaaaaaaaaa, compared with bbbbbbbbbbbb",
    ]
    assert "never shown" not in "\n".join(lines)


def test_the_body_has_the_sections_and_open_items_only_when_something_is_open() -> None:
    undo, chosen = publish.undo_lines([
        {"id": "M1", "decision4": "undo"},
        {"id": "M2", "decision4": "repair", "recovery": "drop the column", "decision": "Chose A"},
    ])  # fmt: skip
    body = publish.pr_body(
        "x", what=["- **Outcome:** o"], why=["- **Problem:** p"], proof=["- **req-1:** ok"],
        ci={"tier": "show", "jobs": ["unit"]}, undo=undo, record=chosen,
    )  # fmt: skip
    heads = [ln for ln in body.splitlines() if ln.startswith("## ")]
    assert heads == ["## What", "## Why", "## Proof",
                     "## How hard is it to undo this PR after merging?", "## Decision record"]  # fmt: skip
    assert "- **CI tier:** show (jobs: unit)" in body and "- **Level:** repair" in body
    assert "- **M2 recovery:** drop the column" in body and "- **M2 (repair):** Chose A" in body
    assert all(ln.startswith("- **") for ln in body.splitlines() if ln.startswith("- "))
    assert "## Before merge" in publish.pr_body("x", items=["a"])


def test_one_in_five_light_prs_is_sampled_by_a_stable_hash_and_labelled(tmp_path: Path) -> None:
    slugs = [f"change-{n}" for n in range(200)]
    hits = [s for s in slugs if publish.sampled(s, {"tier": "low"})]
    assert 20 < len(hits) < 60 and hits == [s for s in slugs if publish.sampled(s, None)]
    assert not any(publish.sampled(s, {"tier": "high"}) for s in slugs)  # only light PRs
    slug = hits[0]
    sh = FakeShell({"git rev-parse": (0, SHA), "gh pr": (0, "https://example.test/o/r/pull/7")})
    sh.replies["gh pr list"] = (1, "")
    d = release_doc(release={"tier": "low"})
    d["inputs"]["change"] = {**d["inputs"]["change"], "slug": slug}
    publish.release_pr_run(d, Kit(change=FakeChange(recs=full_release_ledger(), holdout="d1"),
                                  cwd=tmp_path, shell=sh, now=lambda: 1.0))  # fmt: skip
    create = next(c for c in sh.calls if c[:3] == ["gh", "pr", "create"])
    assert "factory:sample" in create[create.index("--body") + 1]
    assert ["gh", "pr", "edit", "7", "--add-label", "factory:sample"] in sh.calls


def test_the_architecture_map_is_found_in_any_letter_case_at_the_root_or_in_docs(
    tmp_path: Path,
) -> None:
    from factory_engine.profiles import architecture_file, is_architecture_path

    kit_ = candidate(
        tmp_path, {"docs/architecture.md": "# map\n", "a.txt": "a\n"}, {"b.txt": "b\n"}
    )
    find = lambda *a: git(kit_.cwd, *a)  # noqa: E731
    assert architecture_file(find, "HEAD") == "docs/architecture.md"
    assert is_architecture_path("Docs/Architecture.MD") and not is_architecture_path("src/a.md")


def test_a_run_record_pins_the_engine_revision() -> None:
    from factory_engine.record import RunRecord, engine_revision

    rec = RunRecord(run_id="r", flow="change")
    assert rec.engine == engine_revision() and rec.engine.startswith("2.")
    old = json.loads(rec.to_json())
    del old["engine"]  # a record written before the pin
    assert RunRecord.from_json(json.dumps(old)).engine == ""
