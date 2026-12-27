"""Two defects of run r3's fix round 4: the fix builder was refused the repo's own program
(`cargo`), and a granted finding never reached a builder."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_engine import ledger
from factory_engine.agents.parse import parse_claude_stream
from factory_engine.agents.port import plan
from factory_engine.ports import Result, StepCall
from factory_engine.questions import apply_answers, group_question, record_answer, surfacer
from factory_engine.record import RunRecord
from factory_engine.stepkit import itemreport, native, simple
from factory_engine.stepkit.fake import FakeChange, FakeTasks
from factory_engine.stepkit.receipts import owner_held
from factory_engine.store import GitRefStore
from factory_engine.tasks import Out
from factory_engine.trackers import FakeTracker
from tests.test_agent_port import Env, call
from tests.test_agent_port import env as env  # noqa: F401  (fixture)
from tests.test_fix_item_report import Builder, fixed, todo
from tests.test_native import MS
from tests.test_native import call as native_call
from tests.test_native import env as native_env
from tests.test_owner_questions import repo  # noqa: F401  (fixture)

CARGO_CHECK = (
    "test ! -f src-tauri/Cargo.toml || (cd src-tauri && cargo fmt --check "
    "&& cargo clippy --all-targets -- -D warnings && cargo test)"
)


# ---- defect 1: the profile ----


def test_every_program_of_a_compound_repo_check_is_allowed_for_a_builder_and_a_verifier(
    env: Env,  # noqa: F811
) -> None:
    (env.repo / ".factory").mkdir()
    (env.repo / ".factory/factory.yaml").write_text(f'checks:\n  - command: "{CARGO_CHECK}"\n')
    allow = plan(env.ctx(), call("verifier"), None, "x").profile["permissions"]["allow"]  # type: ignore[index]
    assert {"Bash(cargo)", "Bash(cargo *)"} <= set(allow)
    allow = plan(env.ctx(), call("builder"), None, "x").profile["permissions"]["allow"]  # type: ignore[index]
    assert "Bash(*)" in allow  # a builder runs any program; the deny list is the wall


def test_a_verifier_runs_a_command_with_a_variable_in_front_and_reads_a_signature(
    env: Env,  # noqa: F811
) -> None:
    """Run 140's final verify was refused `E2E_PORT=1 pnpm exec playwright test`,
    `CARGO_TARGET_DIR=x bash scripts/build-signed.sh`, `codesign -d` and `security find-identity`."""
    allow = plan(env.ctx(), call("verifier"), None, "x").profile["permissions"]["allow"]  # type: ignore[index]
    assert {"Bash(*=* pnpm exec *)", "Bash(*=* bash *)", "Bash(codesign *)"} <= set(allow)
    assert "Bash(security find-identity *)" in allow and "Bash(security *)" not in allow


def stream(*events: dict[str, Any]) -> str:
    return "\n".join(json.dumps(e) for e in events)


def test_the_commands_the_profile_refused_are_read_from_the_stream() -> None:
    use = {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "cargo fmt"}}
            ]
        },
    }
    denied = {
        "type": "system",
        "subtype": "permission_denied",
        "tool_name": "Bash",
        "tool_use_id": "t1",
        "message": "This command requires approval",
    }
    edit = {
        "type": "system",
        "subtype": "permission_denied",
        "tool_name": "Edit",
        "tool_use_id": "t2",
        "message": "no",
    }
    done = {"type": "result", "subtype": "success", "result": "x", "session_id": "s"}
    assert parse_claude_stream(stream(use, denied, edit, done)).denied == ["cargo fmt"]


class Refused(Builder):
    """A builder that was refused `cargo` and says every item is blocked, as r3's did."""

    def run(self, c: StepCall) -> Result:
        res = super().run(c)
        return Result(output=res.output, denied=["cargo test --test chords_listen_command"])


def test_a_blocked_report_after_the_profile_refused_a_command_is_never_a_valid_blocked(
    tmp_path: Path,
) -> None:
    items = todo(("item-150", "src/a.ts"))
    blocked = [{"id": "item-150", "status": "blocked", "reason": "cargo fmt was refused"}]
    agent = Refused(lambda got, n: blocked)
    tasks = FakeTasks()
    tasks.replies["start"] = lambda t: Out(True, t, "started", tmp_path / "g")
    res = native.builder_fix(
        native_call("x", milestone=MS, kind="review", log="x", todo=items),
        native_env(agent, tasks, tmp_path),
    )
    assert res.unavailable and "cargo test --test chords_listen_command" in res.unavailable
    assert res.output is None  # nothing is recorded as the item's blocked reason
    assert "finish" not in tasks.cmds()


def test_a_refused_clean_up_does_not_discredit_a_builder_blocked_by_a_file_it_names() -> None:
    needs = {"status": "blocked", "needs": [".config/checks/rules/raw-values.mjs"]}
    said = Result(output=needs, denied=['rm -rf "$TMPDIR/base-abc"'])
    assert native.withheld(said) == said
    assert native.withheld(Result(output={"status": "blocked"}, denied=["cargo fmt"])).unavailable


def test_a_refused_command_does_not_discredit_a_builder_that_finished() -> None:
    out = {"status": "built", "report": [fixed("a")]}
    assert not itemreport.claims_blocked(out)
    assert itemreport.claims_blocked({"status": "blocked"})
    assert itemreport.claims_blocked({"report": [{"id": "a", "status": "blocked"}]})


# ---- defect 2: the granted item ----

WAIVED = ["req-64"]
FILES = ["src/screens/connect/Connect.tsx", "scripts/build-signed.sh"]


def test_a_finding_that_names_its_own_requirement_is_not_held_by_the_file_of_a_waived_one() -> None:
    gone = {"req-64": "later"}
    files = set(FILES)
    connect = "verify: major src/screens/connect/Connect.tsx:157 finding-1: dead end (req-63)"
    assert not owner_held(connect, "src/screens/connect/Connect.tsx", gone, files)
    bare = "security: major scripts/build-signed.sh:32 verify-current-release: x"
    assert owner_held(bare, "scripts/build-signed.sh", gone, files)  # names no requirement
    named = "verify: major src/a.ts:1 finding-1: about req-64 and req-63"
    assert owner_held(named, "src/a.ts", gone, files)  # its text names the waived one


PLAN = {
    "change": {"slug": "chg"},
    "milestones": [{"id": "M12", "covers": ["req-63", "req-64"],
                    "tasks": [{"id": "T28", "covers": ["req-63", "req-64"], "files": FILES}]}],
}  # fmt: skip
CONNECT = (
    "verify: major src/screens/connect/Connect.tsx:157 finding-1: the first-launch walk "
    "dead-ends after a No to the cutoff sweep (req-63)."
)
SIGNING = "verify: major scripts/build-signed.sh:9 finding-2: the signing script fails."
CHORDS = "verify: major src/screens/chords/ChordDialog.tsx:190 finding-3: preview goes nowhere."


def parked(repo: Path) -> GitRefStore:  # noqa: F811
    items = [{"id": f"item-{n}", "step": "release/final-verify", "reason": r}
             for n, r in enumerate((CONNECT, SIGNING, CHORDS), 149)]  # fmt: skip
    parent = GitRefStore(repo, "r")
    parent.init(
        RunRecord(
            run_id="r",
            flow="change",
            status="park",
            current="release",
            reason="parked",
            issue={"id": "1"},
            plan=PLAN,
            items=items,
        )
    )
    GitRefStore(repo, "r/release").init(
        RunRecord(
            run_id="r/release",
            flow="release",
            status="park",
            current="triage",
            plan={"milestone": {"id": "M13"}},
            visits={"triage": 1, "fix-all": 1},
        )
    )
    ledger.add(repo, "chg", {"t": "grant", "kind": "waive", "reqs": WAIVED, "why": "later"})
    t = FakeTracker(author="owner")
    t.create("run", "b")
    surfacer(parent, t)(parent.load())  # type: ignore[arg-type]
    return parent


def test_every_granted_item_reaches_a_builder_or_the_round_says_why_not(
    repo: Path,  # noqa: F811
) -> None:
    parent = parked(repo)
    rec = parent.load()
    assert rec is not None
    q = next(x for x in rec.questions if x["kind"] == "item")
    assert q["members"] == ["item-149", "item-150", "item-151"]
    record_answer(parent, q["id"], "a", q["digest"])
    apply_answers(parent)
    (g,) = [r for r in ledger.read(repo, "chg") if r.get("kind") == "fix-round"]
    sent = {c["id"] for c in g["items"]}
    assert sent == {"item-149", "item-151"}  # Connect.tsx names req-63: it is a builder's
    assert set(g["left"]) == {"item-150"} and "waived" in g["left"]["item-150"]
    assert sent | set(g["left"]) == set(q["members"])  # dispatched + said == granted
    got = simple.triage_run(
        {
            "inputs": {
                "milestone": {"id": "M13"},
                "rounds": 1,
                "security": "passed",
                "verify": "passed",
                "standards": "clean",
                "architecture": "current",
            }
        },
        simple_kit(ledger.read(repo, "chg")),
    )["output"]
    assert got["status"] == "fix"
    assert {t["id"] for t in got["todo"]} == sent
    assert got["notSent"] == g["left"] and "item-150" in got["note"]


def simple_kit(recs: list[dict[str, Any]]) -> Any:
    from tests.test_stepkit import kit

    return kit(FakeChange(recs))


def test_the_group_question_offers_accept_for_what_moved_out_of_the_release() -> None:
    q = group_question(
        "release/final-verify",
        [
            {"id": "item-1", "step": "release/final-verify", "reason": CONNECT},
            {"id": "item-2", "step": "release/final-verify", "reason": CHORDS},
        ],
        "items-x",
    )
    actions = {o["key"]: o["action"] for o in q["options"]}
    assert actions == {"a": "fix-round", "b": "accept", "c": "split", "d": "block"}
