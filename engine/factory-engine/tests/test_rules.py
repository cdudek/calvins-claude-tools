"""The `rules` step: skipped when the plan has them, an agent assigns them otherwise, code checks
every quote against the approved commit and parks the run when it stays wrong."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from factory_engine.config import DEFAULT_ROLES
from factory_engine.context import RunContext
from factory_engine.loader import SHIPPED, load_stepdefs
from factory_engine.stepkit import rules
from factory_engine.stepkit.fake import FakeChange, FakeShell
from factory_engine.stepkit.kit import Kit

STACK = "# Stack\n\n## edge\n\nParse   every input with zod at the edge.\n\n- Use pnpm only.\n"
RULE = {"source": "docs/stack.md#edge", "rule": "Parse every input with zod at the edge."}
PNPM = {"source": "docs/stack.md", "rule": "Use pnpm only."}


def repo(tmp: Path, agent_files: bool = True) -> str:
    files = {"docs/stack.md": STACK, "README.md": "x\n"}
    if agent_files:
        files["AGENTS.md"] = "# Rules\nSee [stack](docs/stack.md).\n"
    for name, text in files.items():
        (tmp / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp / name).write_text(text)
    git = ["git", "-C", str(tmp), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    return subprocess.run(
        [*git, "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()


def doc(sha: str, milestones: list[dict[str, Any]], out: dict[str, Any] | None = None) -> Any:
    return {"inputs": {"change": {"approved": sha}, "milestones": milestones}, "output": out}


def kit(tmp: Path) -> Kit:
    return Kit(FakeChange(), tmp, FakeShell({}))


def ms(*tasks: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"id": "M1", "tasks": list(tasks)}]


T1 = {"id": "T1", "files": ["src/a.ts"]}
T2 = {"id": "T2", "files": ["src/b.ts"], "rules": [RULE]}
DOCS = {"id": "T3", "files": ["README.md"]}


def test_every_code_task_having_rules_skips_the_agent(tmp_path: Path) -> None:
    sha = repo(tmp_path)
    res = rules.prepare(doc(sha, ms(T2, DOCS)), kit(tmp_path))
    assert res["skip"] is True and res["outcome"] == "skipped"
    assert res["output"] == {"tasks": [], "skipped": True}
    assert rules.evaluate(doc(sha, ms(T2), res["output"]), kit(tmp_path))["outcome"] == "skipped"


def test_a_repo_without_agent_files_documents_no_rules_and_skips(tmp_path: Path) -> None:
    sha = repo(tmp_path, agent_files=False)
    assert rules.prepare(doc(sha, ms(T1)), kit(tmp_path))["skip"] is True


def test_a_code_task_without_rules_goes_to_the_agent_with_the_manifest(tmp_path: Path) -> None:
    sha = repo(tmp_path)
    res = rules.prepare(doc(sha, ms(T1, T2, DOCS)), kit(tmp_path))
    assert "skip" not in res
    ins = res["output"]["inputs"]
    assert [t["task"] for t in ins["tasks"]] == ["M1/T1"] and ins["tasks"][0]["files"] == [
        "src/a.ts"
    ]
    assert ins["standards"] == ["AGENTS.md", "docs/stack.md"]  # the manifest feeds only this step


def test_the_eval_accepts_quoted_rules_and_a_reasoned_none(tmp_path: Path) -> None:
    sha = repo(tmp_path)
    two = ms(T1, {"id": "T4", "files": ["src/c.ts"]})
    out = {"tasks": [{"task": "M1/T1", "rules": [RULE, PNPM]},
                     {"task": "M1/T4", "rules": "none: generated bindings"}]}  # fmt: skip
    res = rules.evaluate(doc(sha, two, out), kit(tmp_path))
    assert res["outcome"] == "ready" and "retry" not in res


def test_the_eval_refuses_with_a_retry_on_a_bad_quote_a_bad_source_or_a_missing_task(
    tmp_path: Path,
) -> None:
    sha = repo(tmp_path)
    two = ms(T1, {"id": "T4", "files": ["src/c.ts"]})
    invented = {"source": "docs/stack.md", "rule": "Use bun only."}
    out = {"tasks": [{"task": "M1/T1", "rules": [RULE, invented]}]}  # T4 is left out
    res = rules.evaluate(doc(sha, two, out), kit(tmp_path))
    assert res["outcome"] == "refused" and res["retry"] is True
    assert 'M1/T1 rule "Use bun only." is not quoted from docs/stack.md' in res["log"]
    assert "M1/T4 has no rules" in res["log"]
    ghost = {"tasks": [{"task": "M9/T9", "rules": "none: x"},
                       {"task": "M1/T1", "rules": [{"source": "docs/gone.md", "rule": "x"}]},
                       {"task": "M1/T4", "rules": "none:"}]}  # fmt: skip
    res = rules.evaluate(doc(sha, two, ghost), kit(tmp_path))
    assert "M9/T9 is not a task of the plan" in res["log"]
    assert "docs/gone.md does not exist in the repo at the approved commit" in res["log"]
    assert "M1/T4 rules" in res["log"]


def test_merge_gives_rules_to_the_tasks_without_and_keeps_the_plans_own() -> None:
    other = [{"source": "x.md", "rule": "x"}]
    plan = ms(T1, {**T2, "rules": other}, DOCS)
    out = {"tasks": [{"task": "M1/T1", "rules": [RULE]}, {"task": "M1/T2", "rules": [RULE]}]}
    got = rules.merge(plan, out)[0]["tasks"]
    assert [t.get("rules") for t in got] == [[RULE], other, None]
    assert rules.merge(plan, {"tasks": [], "skipped": True}) == plan
    assert rules.merge(plan, None) == plan
    assert "rules" not in plan[0]["tasks"][0]  # the plan itself is never changed


def test_the_step_is_wired_with_two_iterations_a_prepare_skip_and_the_owners_models() -> None:
    sd = load_stepdefs(SHIPPED / "steps")["rules"]
    assert sd.max_iterations == 2 and sd.prepare and sd.eval
    assert sd.outcomes == ("ready", "skipped", "refused")
    ctx = RunContext(repo=Path("/r"), run_id="r1")
    # owner 2026-12-13: Sonnet builders, the rules planner on Opus, no fast mode
    assert ctx.role("builder").model == "sonnet" and ctx.role("rules-planner").model == "opus"
    assert not ctx.role("builder").fast and not ctx.role("rules-planner").fast


# ---- conflicts: a rule the approved plan contradicts is reported, never dropped ----

PLAN_TEXT = (
    "# Design\n\nM1 T1 declares every dependency; M2 adds none, because T3 owns no manifest.\n"
)
PLAN_QUOTE = "M2 adds none, because T3 owns no manifest."
CONFLICT = {"task": "M1/T1", "source": "docs/stack.md", "rule": "Use pnpm only.",
            "plan": PLAN_QUOTE, "why": "no task owns the agent files"}  # fmt: skip


def conflict_repo(tmp: Path) -> str:
    (tmp / "changes/hello").mkdir(parents=True)
    (tmp / "changes/hello/design.md").write_text(PLAN_TEXT)
    return repo(tmp)


def conflict_doc(sha: str, *conflicts: dict[str, Any]) -> Any:
    d = doc(
        sha, ms(T1), {"tasks": [{"task": "M1/T1", "rules": [RULE]}], "conflicts": list(conflicts)}
    )
    d["inputs"]["change"]["slug"] = "hello"
    return d


def test_a_conflict_with_both_quotes_real_is_ready_and_becomes_an_open_item(tmp_path: Path) -> None:
    sha = conflict_repo(tmp_path)
    res = rules.evaluate(conflict_doc(sha, CONFLICT), kit(tmp_path))
    assert res["outcome"] == "ready" and "retry" not in res
    assert [i["reason"] for i in res["items"]] == [
        'plan contradicts repo rule: "Use pnpm only." (docs/stack.md) vs plan '
        f'"{PLAN_QUOTE}" [M1/T1]: no task owns the agent files'
    ]


def test_an_invented_plan_quote_or_rule_quote_is_refused_with_a_retry(tmp_path: Path) -> None:
    sha = conflict_repo(tmp_path)
    for bad, why in (({**CONFLICT, "plan": "M2 adds a manifest."}, "plan text"),
                     ({**CONFLICT, "rule": "Use bun only."}, "conflict rule"),
                     ({**CONFLICT, "task": "M9/T9"}, "not a task"),
                     ({**CONFLICT, "why": ""}, "needs a non-empty")):  # fmt: skip
        res = rules.evaluate(conflict_doc(sha, bad), kit(tmp_path))
        assert res["outcome"] == "refused" and res["retry"] is True and why in res["log"]


def test_no_conflicts_gives_no_items(tmp_path: Path) -> None:
    sha = conflict_repo(tmp_path)
    assert rules.evaluate(conflict_doc(sha), kit(tmp_path))["items"] == []


def test_run_flow_hands_the_conflicts_on_to_the_release_plan() -> None:
    from factory_engine.stepkit import native

    seen: dict[str, Any] = {}

    def sub(flow: str, plan: dict[str, Any], *a: Any) -> Any:
        seen[flow] = plan
        return type("R", (), {"status": "done", "reason": "", "items": []})()

    env = native.NativeEnv.__new__(native.NativeEnv)
    env.subflow, env.plan = sub, {"milestones": []}  # type: ignore[assignment]
    env.ctx = type("X", (), {"off": frozenset({"ux"})})()  # type: ignore[assignment]
    native.release_checkout = lambda *a, **k: Path("/w")  # type: ignore[assignment]
    call = type("C", (), {"inputs": {"flow": "release", "rules": {"conflicts": [CONFLICT]}}})()
    native.run_flow(call, env)  # type: ignore[arg-type]
    assert seen["release"]["ruleConflicts"] == [CONFLICT]
    assert seen["release"]["off"] == ["ux"]
