"""L3: a risk tier per milestone, computed in code. The rules are a table in config; the tier picks
which stations run; the release candidate's final verify is always full depth."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from factory_engine import risk
from factory_engine.agents.port import plan
from factory_engine.config import DEFAULT_RISK, Role, SchemaError, load_risk, parse_risk
from factory_engine.context import RunContext
from factory_engine.loader import SHIPPED, load_merged
from factory_engine.ports import StepCall
from factory_engine.stepkit import publish
from factory_engine.stepkit import risk as risk_step
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit
from tests.test_flows import run as walk_flow
from tests.test_flows import tiered

RULES = DEFAULT_RISK


def tier(**sig: Any) -> str:
    return risk.classify(risk.Signals(**sig), RULES)[0]


# ---- tier inputs ----


def test_a_small_plain_diff_is_low() -> None:
    t, why = risk.classify(risk.Signals(lines=12, files=2, paths=("src/a.ts", "src/b.ts")), RULES)
    assert t == "low" and "12 lines in 2 files" in why[0]


@pytest.mark.parametrize(
    ("lines", "want"), [(99, "low"), (100, "normal"), (499, "normal"), (500, "normal")]
)  # size raises a tier to normal at most
def test_the_diff_size_sets_the_tier(lines: int, want: str) -> None:
    assert tier(lines=lines, files=1) == want


@pytest.mark.parametrize(("files", "want"), [(5, "low"), (6, "normal"), (20, "normal")])
def test_the_file_count_sets_the_tier(files: int, want: str) -> None:
    assert tier(lines=1, files=files) == want


def test_the_plan_flags_make_it_high() -> None:
    assert tier(risky=True, lines=1, files=1) == "high"
    assert tier(guards=True, lines=1, files=1) == "high"


@pytest.mark.parametrize(
    ("path", "category"),
    [
        ("pnpm-lock.yaml", "manifests"),
        ("web/package.json", "manifests"),
        ("requirements-dev.txt", "manifests"),
        ("db/migrate/001_users.rb", "migrations"),
        ("app/migrations/0002_x.py", "migrations"),
        ("src/auth/session.ts", "sensitive"),
        ("config/secrets.yml", "sensitive"),
        (".github/workflows/ci.yml", "ci"),
        ("AGENTS.md", None),
    ],
)
def test_a_touched_path_category_makes_it_high(path: str, category: str | None) -> None:
    assert (
        (category in risk.categories(path, RULES)) if category else not risk.categories(path, RULES)
    )
    assert tier(lines=1, files=1, paths=(path,)) == ("high" if category else "low")


def test_the_plans_protected_globs_count_as_protected() -> None:
    assert tier(paths=("legacy/billing.ts",), lines=1, files=1) == "low"
    assert tier(paths=("legacy/billing.ts",), lines=1, files=1, protected=("legacy/*",)) == "high"
    assert "protected" in risk.categories("specs/a.md", RULES)  # the engine's own list


def test_finding_history_on_the_touched_paths_raises_it() -> None:
    recs = [
        {"t": "open", "id": "i1", "file": "src/a.ts"},
        {"t": "open", "id": "i2", "finding": {"file": "src/a.ts"}},
        {"t": "open", "id": "i3", "files": ["src/z.ts"]},
        {"t": "attempt", "file": "src/a.ts"},
    ]
    assert risk.history_count(recs, ["src/a.ts"]) == 2
    assert risk.history_count(recs, ["src/q.ts"]) == 0
    assert tier(history=1, lines=1, files=1) == "normal"
    assert tier(history=3, lines=1, files=1) == "normal"  # history never makes it high


def test_a_diff_that_cannot_be_measured_is_high() -> None:
    t, why = risk.classify(risk.Signals(unmeasured="no base ref found"), RULES)
    assert t == "high" and "cannot be measured" in why[0]


def test_the_highest_rule_wins_and_every_reason_is_listed() -> None:
    sig = risk.Signals(lines=150, files=1, paths=(".github/workflows/x.yml",), history=1)
    t, why = risk.classify(sig, RULES)
    assert t == "high"
    assert len(why) == 4 and all(" -> " in w for w in why)


def test_paths_a_run_writes_are_not_a_signal() -> None:
    assert all(
        risk.is_run_path(p)
        for p in ("changes/x/plan.md", "plan.md", "specs/a.md", ".factory/f.yaml")
    )
    assert not risk.is_run_path("src/plan.md")


# ---- tier to stations ----


def test_the_default_stations_per_tier() -> None:
    low, normal, high = (risk.stations_run(t, RULES) for t in ("low", "normal", "high"))
    # the light path: security (for risky milestones only) and the final verify are all that stay
    assert low == {"security": False, "standards": False, "architecture-check": True,
                   "harden": False, "score": False, "verify": False, "ux": False}  # fmt: skip
    # normal: light path, no prose standards review. Security stays with the flow's risky predicate
    assert normal == {"security": False, "standards": False, "architecture-check": True,
                      "harden": False, "score": True, "verify": False, "ux": False}  # fmt: skip
    # lean cadence: no tier gets the milestone's own agent verifier (the release verifies once)
    assert high == {"security": True, "standards": True, "architecture-check": True,
                    "harden": True, "score": True, "verify": False, "ux": True}  # fmt: skip


def test_decide_names_the_tier_and_why_each_skipped_station_skipped() -> None:
    out = risk.decide(risk.Signals(lines=3, files=1), RULES)
    assert out["tier"] == "low" and out["status"] == "tiered"
    assert set(out["skips"]) == {"security", "standards", "harden", "score", "verify", "ux"}
    assert all(v.startswith("tier low: ") for v in out["skips"].values())
    assert set(risk.decide(risk.Signals(risky=True), RULES)["skips"]) == {"verify"}  # high: ux on


# ---- overrides in factory.yaml ----


def write(root: Path, text: str) -> None:
    (root / ".factory").mkdir(exist_ok=True)
    (root / ".factory" / "factory.yaml").write_text(text)


def test_no_risk_section_gives_the_defaults(tmp_path: Path) -> None:
    assert load_risk(tmp_path) == DEFAULT_RISK
    write(tmp_path, "score: true\n")
    assert load_risk(tmp_path) == DEFAULT_RISK


def test_a_repo_overrides_thresholds_paths_and_the_station_table(tmp_path: Path) -> None:
    write(
        tmp_path,
        "risk:\n"
        "  lines: {normal: 10}\n"
        "  flags: {risky: normal}\n"
        "  paths:\n"
        "    payments: {tier: high, globs: ['billing/*']}\n"
        "    ci: {tier: normal}\n"
        "  stations:\n"
        "    low: {standards: on}\n"
        "    normal: {architecture-check: off}\n",
    )
    rules = load_risk(tmp_path)
    assert rules["lines"] == {"normal": 10}  # no high bound: size never makes a change high
    assert tier_with(rules, risky=True) == "normal"
    assert tier_with(rules, paths=("billing/x.rb",), lines=1, files=1) == "high"
    assert tier_with(rules, paths=(".github/a.yml",), lines=1, files=1) == "high"  # protected too
    assert tier_with(rules, lines=10, files=1) == "normal"
    assert risk.stations_run("low", rules)["standards"] is True
    assert risk.stations_run("normal", rules)["architecture-check"] is False
    assert DEFAULT_RISK["lines"]["normal"] == 100  # the defaults are never mutated


def tier_with(rules: dict[str, Any], **sig: Any) -> str:
    return risk.classify(risk.Signals(**sig), rules)[0]


@pytest.mark.parametrize(
    "text",
    [
        "risk: {bogus: 1}\n",
        "risk: {lines: {normal: many}}\n",
        "risk: {flags: {risky: extreme}}\n",
        "risk: {stations: {middling: {security: on}}}\n",
        "risk: {stations: {low: {security: sometimes}}}\n",
        "risk: {paths: {ci: {color: red}}}\n",
        "risk: 3\n",
    ],
)
def test_a_bad_risk_section_is_refused(tmp_path: Path, text: str) -> None:
    write(tmp_path, text)
    with pytest.raises(SchemaError):
        load_risk(tmp_path)


def test_a_bare_off_in_the_station_table_means_off() -> None:
    rules = parse_risk({"risk": {"stations": {"high": {"security": False}}}})
    assert risk.stations_run("high", rules)["security"] is False


# ---- the step: git in, a tier out ----

SHA = "a" * 40


def kit_for(root: Path, shell: FakeShell, recs: list[dict[str, Any]] | None = None) -> Kit:
    change = FakeChange(recs=recs)
    change.repo = root  # type: ignore[attr-defined]
    return Kit(change=change, cwd=root, shell=shell)


def doc(milestone: dict[str, Any] | None = None, **ins: Any) -> dict[str, Any]:
    return {"inputs": {"change": {"slug": "c"}, "shipping": {"base": "main"},
                       "milestone": milestone or {"id": "M1"}, **ins}}  # fmt: skip


def test_the_step_measures_the_diff_and_ignores_the_runs_own_paths(tmp_path: Path) -> None:
    numstat = "30\t10\tsrc/a.ts\n-\t-\tlogo.png\n5\t0\tchanges/c/plan.md\n2\t2\t.factory/x.yaml\n"
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (0, numstat)})
    out = risk_step.risk_run(doc(), kit_for(tmp_path, sh))["output"]
    assert (out["lines"], out["files"]) == (41, 2)  # 40 lines, and a binary counts as one
    assert out["tier"] == "low"
    assert ["git", "diff", "--numstat", "main...HEAD"] in sh.calls


def test_the_step_reads_the_integration_ref_first(tmp_path: Path) -> None:
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (0, "")})
    risk_step.risk_run(
        doc(shipping={"base": "main", "integration": "integ"}), kit_for(tmp_path, sh)
    )
    assert ["git", "diff", "--numstat", "refs/factory/c/integration...HEAD"] in sh.calls


def test_a_missing_base_or_a_failed_diff_is_high_not_low(tmp_path: Path) -> None:
    sh = FakeShell({"git rev-parse": (1, "")})
    out = risk_step.risk_run(doc(), kit_for(tmp_path, sh))["output"]
    assert out["tier"] == "high" and "no base ref" in out["why"][0]
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (128, "fatal")})
    assert risk_step.risk_run(doc(), kit_for(tmp_path, sh))["output"]["tier"] == "high"


def test_the_step_uses_the_ledger_history_the_flags_and_the_plans_protected(tmp_path: Path) -> None:
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (0, "1\t1\tlegacy/a.ts\n")})
    recs = [{"t": "open", "id": "i1", "file": "legacy/a.ts"}]
    out = risk_step.risk_run(doc(), kit_for(tmp_path, sh, recs))["output"]
    assert out["tier"] == "normal"  # one finding in the ledger on that path
    out = risk_step.risk_run(doc(protected=["legacy/*"]), kit_for(tmp_path, sh))["output"]
    assert out["tier"] == "high"
    out = risk_step.risk_run(doc({"id": "M1", "risky": True}), kit_for(tmp_path, sh))["output"]
    assert out["tier"] == "high" and out["run"]["security"] is True


def test_the_repos_override_reaches_the_step(tmp_path: Path) -> None:
    write(tmp_path, "risk: {lines: {normal: 1}}\n")
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (0, "1\t1\tsrc/a.ts\n")})
    assert risk_step.risk_run(doc(), kit_for(tmp_path, sh))["output"]["tier"] == "normal"


def test_the_release_is_never_below_a_milestone(tmp_path: Path) -> None:
    sh = FakeShell({"git rev-parse": (0, SHA), "git diff": (0, "1\t1\tsrc/a.ts\n")})
    tiers = {"M1": {"tier": "low"}, "M2": {"tier": "high", "why": ["x"]}}
    out = risk_step.risk_run(doc(tiers=tiers), kit_for(tmp_path, sh))["output"]
    assert out["tier"] == "high" and any("milestone M2 is high" in w for w in out["why"])
    tiers = {"M1": {"tier": "low"}}
    assert risk_step.risk_run(doc(tiers=tiers), kit_for(tmp_path, sh))["output"]["tier"] == "low"


# ---- the flows ----


def test_a_low_release_skips_security_and_a_high_one_runs_it_unflagged() -> None:
    from tests.test_flows import SHIPPED_OK

    low = tiered("low", security=False)
    _, path = walk_flow("release", {"harden": ["clean"], **SHIPPED_OK, "risk": [low]})
    assert "security(skipped)" in path
    high = tiered("high", security=True)
    _, path = walk_flow("release", {"harden": ["clean"], **SHIPPED_OK, "security": ["passed"],
                                    "risk": [high]})  # fmt: skip
    assert "security" in path and "security(skipped)" not in path


def test_a_risky_release_keeps_its_security_review_whatever_the_tier_table_says() -> None:
    from tests.test_flows import SHIPPED_OK

    _, path = walk_flow(
        "release",
        {"harden": ["clean"], **SHIPPED_OK, "security": ["passed"],
         "risk": [tiered("low", security=False)]},
        risky=True,
    )  # fmt: skip
    assert "security" in path and "security(skipped)" not in path


def test_a_low_release_skips_the_standards_and_architecture_reviews_but_not_the_final_verify() -> (
    None
):
    from tests.test_flows import SHIPPED_OK

    off = tiered("low", standards=False, **{"architecture-check": False})
    rec, path = walk_flow("release", {"harden": ["clean"], **SHIPPED_OK, "risk": [off]})
    assert rec.status == "done"
    assert "standards(skipped)" in path and "architecture-check(skipped)" in path
    assert "final-verify" in path


def test_a_skipped_station_records_the_reason_the_tier_gave() -> None:
    from tests.test_flows import SHIPPED_OK

    out = risk.decide(risk.Signals(lines=3, files=1), RULES)
    scripted = {"outcome": "tiered", "output": out}
    rec, _ = walk_flow("release", {"harden": ["clean"], **SHIPPED_OK, "risk": [scripted]})
    assert rec.outcomes["standards"] == "skipped"
    assert rec.data["standards"]["log"].startswith("tier low: ")
    assert rec.data["risk"]["output"]["tier"] == "low"  # the run record holds the tier and why


def test_the_release_final_verify_is_given_the_tier_for_the_light_path() -> None:
    release = load_merged(SHIPPED / "flows" / "release.yaml")[0].by_id()
    assert release["final-verify"].with_["tier"] == "steps.risk.output.tier"
    milestone = load_merged(SHIPPED / "flows" / "milestone.yaml")[0].by_id()
    assert milestone["verify"].with_["tier"] == "steps.risk.output.tier"


# ---- the verifier's model ----


def verifier_model(tmp_path: Path, roles: dict[str, Role], **inputs: Any) -> str | None:
    ctx = RunContext(repo=tmp_path, run_id="r", roles=roles)
    call = StepCall("verify", "run", "p.md", 1, 1, inputs, role="verifier")
    argv = plan(ctx, call, None, "base").argv
    return argv[argv.index("--model") + 1] if "--model" in argv else None


def test_a_low_tier_runs_the_verifier_at_its_cheaper_model(tmp_path: Path) -> None:
    roles = {"verifier": Role(model="opus")}
    assert verifier_model(tmp_path, roles, tier="low") == "sonnet"  # the default
    assert verifier_model(tmp_path, roles, tier="normal") == "opus"
    assert verifier_model(tmp_path, roles) == "opus"
    cheaper = {"verifier": Role(model="opus", low_model="haiku")}
    assert verifier_model(tmp_path, cheaper, tier="low") == "haiku"


def test_the_final_verify_runs_at_full_depth_even_when_told_low(tmp_path: Path) -> None:
    roles = {"verifier": Role(model="opus")}
    assert verifier_model(tmp_path, roles, tier="low", scope="final") == "opus"


def test_low_model_is_a_role_setting(tmp_path: Path) -> None:
    from factory_engine.config import load_roles

    write(tmp_path, "roles:\n  verifier: {model: opus, lowModel: haiku}\n")
    assert load_roles(tmp_path)["verifier"].low_model == "haiku"


# ---- the release PR ----


def test_the_release_pr_body_records_each_milestones_tier_and_why() -> None:
    tiers = {"M1": {"tier": "low", "why": ["12 lines in 2 files, no flag, no sensitive path"]},
             "M2": {"tier": "high", "why": ["pnpm-lock.yaml is a manifests path -> high"]}}  # fmt: skip
    release = {"tier": "high", "why": ["milestone M2 is high -> high"]}
    body = publish.pr_body("x", [], tiers, release)
    assert "- **Risk M1:** low (12 lines in 2 files, no flag, no sensitive path)" in body
    assert "- **Risk M2:** high (pnpm-lock.yaml is a manifests path -> high)" in body
    assert "- **Risk release:** high (milestone M2 is high -> high)" in body
    assert "Risk M1" not in publish.pr_body("x")


def test_the_tiers_reach_the_pr_the_release_step_opens() -> None:
    from tests.test_stepkit import SHA as SHA_
    from tests.test_stepkit import full_release_ledger, release_doc
    from tests.test_stepkit import kit as release_kit

    sh = FakeShell({"git rev-parse": (0, SHA_), "gh pr": (0, "https://example.test/o/r/pull/7")})
    sh.replies["gh pr list"] = (1, "")
    leg = FakeChange(recs=full_release_ledger(), holdout="d1")
    tiers = {"M1": {"tier": "low", "why": ["small"]}}
    publish.release_pr_run(release_doc(tiers=tiers, release={"tier": "low", "why": ["small"]}),
                           release_kit(leg, sh))  # fmt: skip
    create = next(c for c in sh.calls if c[:3] == ["gh", "pr", "create"])
    body = create[create.index("--body") + 1]
    assert "- **Risk M1:** low (small)" in body and "- **Risk release:** low (small)" in body


def test_run_flow_collects_each_milestones_tier_and_hands_them_to_the_release(
    tmp_path: Path,
) -> None:
    from factory_engine.record import RunRecord
    from factory_engine.stepkit import native
    from tests.test_native import FakeAgent, FakeTasks, call, env

    seen: dict[str, Any] = {}

    def sub(flow: str, plan: dict[str, Any], key: str, wt: Path | None) -> RunRecord:
        seen[key] = plan.get("tiers")
        out = {"tier": "high" if key == "M2" else "low", "why": [f"why {key}"], "run": {}}
        return RunRecord(run_id=key, flow=flow, status="done", data={"risk": {"output": out}})

    plan = {
        "milestones": [
            {"id": "M1", "tasks": [{"id": "T1"}]},
            {"id": "M2", "risky": True, "tasks": [{"id": "T2"}]},
        ]  # high: kept apart
    }
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan, subflow=sub)
    res = native.run_flow(call("run_flow", flow="milestone"), e)
    assert res.output and res.output["tiers"] == {
        "M1": {"tier": "low", "why": ["why M1"]},
        "M2": {"tier": "high", "why": ["why M2"]},
    }
    e = env(FakeAgent(), FakeTasks(), tmp_path, plan=plan, subflow=sub, shell=FakeShell())
    native.run_flow(call("run_flow", flow="release", tiers=res.output["tiers"]), e)
    assert seen["release"]["M2"]["tier"] == "high"


def test_verifier_and_reviewers_default_to_opus_and_low_tier_stays_sonnet(tmp_path: Path) -> None:
    from factory_engine.config import DEFAULT_ROLES

    for name in ("verifier", "standards-reviewer", "architecture-reviewer", "ux-verifier"):
        assert DEFAULT_ROLES[name].model == "opus", name
    assert DEFAULT_ROLES["hardener"].model == DEFAULT_ROLES["run-scorer"].model == "opus"
    assert DEFAULT_ROLES["verifier"].max_turns == 30
    assert DEFAULT_ROLES["builder"].model == "sonnet"
    defaults = {"verifier": DEFAULT_ROLES["verifier"]}
    assert verifier_model(tmp_path, defaults) == "opus"
    assert verifier_model(tmp_path, defaults, tier="low") == "sonnet"
