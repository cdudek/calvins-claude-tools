"""Runtime verification: the handover gate, the sweep's maintain-verify outcomes, the fuzz
acceptance rule. Agents are fakes that write a Claude transcript where the engine reads it."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factory_engine import sweep
from factory_engine.cli import main
from factory_engine.cli_verify import cmd_fuzz, cmd_verify_setup
from factory_engine.context import call_name
from factory_engine.loader import SHIPPED, load_merged, load_stepdefs
from factory_engine.ports import Result, StepCall
from factory_engine.profiles import build_profile
from factory_engine.stepkit import verify_skill as vs
from factory_engine.stepkit.fake import FakeChange
from factory_engine.trackers.fake import FakeTracker
from factory_engine.validator import validate_file
from tests.test_stepkit import kit

SKILL = Path(".claude/skills/verify")
SKILL_MD = """---
name: verify
description: drive the demo app like a user
---
# Verify
## Launch
`npm start`, ready when `listening` prints. Teardown: `kill $PID`.
## Doctor
`./doctor.sh` prints DOCTOR OK abc1234, or STALE BUILD when the build is old.
## Drive
agent-browser with roles.
## Evidence
`.factory/verify-evidence/`
## Cleanup
Kill only what you started.
## Isolation
Own port and profile.
"""
FEATURE = """# Create note
## Sub-features
- title
## How to get to it (user POV)
Home, New.
## Driving it with agent-browser
click New.
## Gotchas
none
"""


def write_skill(root: Path, features: tuple[str, ...] = ("create-note",)) -> None:
    folder = root / SKILL / "references" / "features"
    folder.mkdir(parents=True, exist_ok=True)
    (root / SKILL / "SKILL.md").write_text(SKILL_MD)
    (folder / "README.md").write_text("\n".join(f"- {f}" for f in features) + "\n")
    for f in features:
        (folder / f"{f}.md").write_text(FEATURE)


def transcript(runs: list[tuple[str, str]]) -> str:
    lines = []
    for i, (cmd, out) in enumerate(runs):
        use = {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}
        res = {"type": "tool_result", "tool_use_id": f"t{i}", "content": out}
        lines.append(json.dumps({"type": "assistant", "message": {"content": [use]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [res]}}))
    return "\n".join(lines) + "\n"


def put_log(root: Path, step: str, runs: list[tuple[str, str]], run: str = "r1") -> None:
    p = root / ".factory" / "runs" / run / "logs" / f"{step}-v1-i1-run.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(transcript(runs))


RUNS = [
    ("npm start", "listening on 4101"),
    ("./doctor.sh", "build ok, port ours"),
    ("agent-browser click New", "clicked New; note saved"),
    ("kill 4242", "stopped"),
]
PROOF = {
    "launch": {"command": "npm start", "observed": "listening on 4101"},
    "doctor": {"command": "./doctor.sh", "observed": "build ok"},
    "drive": {"command": "agent-browser click New", "observed": "note saved"},
    "cleanup": {"command": "kill 4242", "observed": "stopped"},
}


def setup_doc(root: Path, **over: Any) -> dict[str, Any]:
    ev = root / ".factory" / "verify-evidence" / "x" / "shot.txt"
    ev.parent.mkdir(parents=True, exist_ok=True)
    ev.write_text("a screenshot")
    out = {"feature": "create-note", "proof": PROOF, "evidence": [str(ev.relative_to(root))]}
    return {
        "step": "verify-setup",
        "run": "r1",
        "visit": 1,
        "iteration": 1,
        "output": {**out, **over},
    }


# ---- the handover gate ----


def test_the_gate_passes_a_proven_skill(tmp_path: Path) -> None:
    write_skill(tmp_path)
    put_log(tmp_path, "verify-setup", RUNS)
    got = vs.setup_eval(setup_doc(tmp_path), kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "ready", got


def test_the_gate_installs_the_agents_draft_folder_as_the_skill(tmp_path: Path) -> None:
    """Claude Code refuses a child's writes under `.claude/`: the agent writes a plain draft."""
    write_skill(tmp_path / "scratch")
    (tmp_path / "scratch" / SKILL).rename(tmp_path / "verify-skill-draft")
    vs.install(tmp_path)
    assert (tmp_path / SKILL / "SKILL.md").is_file()
    assert (tmp_path / SKILL / "references" / "features" / "README.md").is_file()


def test_the_gate_refuses_a_proof_the_agent_never_ran(tmp_path: Path) -> None:
    write_skill(tmp_path)
    put_log(tmp_path, "verify-setup", RUNS[:3])  # no cleanup in its own run
    got = vs.setup_eval(setup_doc(tmp_path), kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "refused" and got["retry"] and "proof.cleanup" in got["log"]


def test_the_gate_refuses_a_proof_out_of_order(tmp_path: Path) -> None:
    write_skill(tmp_path)
    put_log(tmp_path, "verify-setup", [RUNS[0], RUNS[3], RUNS[1], RUNS[2]])  # cleanup before drive
    got = vs.setup_eval(setup_doc(tmp_path), kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "refused" and "proof." in got["log"]


def test_the_gate_refuses_when_cleanup_ate_the_evidence(tmp_path: Path) -> None:
    write_skill(tmp_path)
    put_log(tmp_path, "verify-setup", RUNS)
    doc = setup_doc(tmp_path)
    (tmp_path / doc["output"]["evidence"][0]).unlink()
    got = vs.setup_eval(doc, kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "refused" and "missing or empty after cleanup" in got["log"]


def test_the_gate_refuses_evidence_inside_the_skill_folder(tmp_path: Path) -> None:
    write_skill(tmp_path)
    put_log(tmp_path, "verify-setup", RUNS)
    shot = tmp_path / SKILL / "shot.png"
    shot.write_text("x")
    got = vs.setup_eval(
        setup_doc(tmp_path, evidence=[str(SKILL / "shot.png")]), kit(FakeChange(), tmp=tmp_path)
    )
    assert got["outcome"] == "refused" and "would ship in the PR" in got["log"]


def test_the_gate_checks_the_skill_and_every_feature_file(tmp_path: Path) -> None:
    write_skill(tmp_path)
    (tmp_path / SKILL / "SKILL.md").write_text(
        SKILL_MD.replace("STALE BUILD", "").replace("## Isolation", "## Other")
    )
    f = tmp_path / SKILL / "references" / "features" / "create-note.md"
    f.write_text(FEATURE.replace("## Gotchas", "## Notes"))
    bad = "\n".join(vs.check_skill(tmp_path))
    assert "STALE BUILD" in bad and "`isolation` section" in bad
    assert "create-note.md: no `## gotchas` section" in bad
    assert vs.check_skill(tmp_path / "nowhere") == [f"{SKILL}/SKILL.md does not exist"]


def test_a_real_log_with_string_messages_still_reads(tmp_path: Path) -> None:
    """A hook event carries `message` as plain text: the live proof crashed on it."""
    write_skill(tmp_path)
    put_log(tmp_path, "verify-setup", RUNS)
    p = next((tmp_path / ".factory" / "runs").glob("*/logs/*.log"))
    p.write_text('{"type": "system", "message": "a hook said hi"}\n' + p.read_text())
    assert vs.setup_eval(setup_doc(tmp_path), kit(FakeChange(), tmp=tmp_path))["outcome"] == "ready"


# ---- the sweep: maintain-verify ----

AGENTS = {"standards": {"findings": [], "report": "ok"},
          "architecture-check": {"stale": [], "missing": [], "report": "ok"}}  # fmt: skip


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return p.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "AGENTS.md").write_text("# rules\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("one\n")
    write_skill(tmp_path, ("create-note", "search"))
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


class Agent:
    """Answers the two review steps and the verify readers and driver. `drive` receives the
    driver's worktree and returns the driver's answer; its Bash run is written as its transcript."""

    def __init__(self, drive: Callable[[Path], dict[str, Any]] | None = None) -> None:
        self.drive, self.calls = drive, []  # type: ignore[var-annotated]

    def run(self, call: StepCall) -> Result:
        self.calls.append(call)
        if call.step in AGENTS:
            return Result(output=AGENTS[call.step], log="ok")
        wt = Path(call.cwd or ".")
        if call.role == "verify-reader":
            return Result(output={"feature": "f", "summary": "s", "drift": [], "recipe": "r"})
        assert call.role == "verify-driver" and self.drive is not None
        out = self.drive(wt)
        log = wt.parent / "logs" / f"{call_name(call)}-run.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(
            transcript([(f"agent-browser open {r}", f"page {r} ok") for r in ("a", "b")])
        )
        return Result(output=out, log="driven")


def rows(*names: str, verdict: str = "verified") -> list[dict[str, Any]]:
    return [{"feature": n, "verdict": verdict, "proof": {"command": "agent-browser open a",
             "observed": "page a ok"}} for n in names]  # fmt: skip


def test_a_repo_without_a_skill_skips_the_upkeep(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "AGENTS.md").write_text("# r\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "b")
    agent = Agent()
    assert sweep.cmd_sweep(tmp_path, agent=agent) == 0
    assert [c.role for c in agent.calls if c.role and c.role.startswith("verify")] == []


def test_clean_when_every_feature_is_read_and_driven_and_nothing_is_wrong(repo: Path) -> None:
    agent = Agent(lambda wt: {"features": rows("create-note", "search")})
    rec = sweep.run_sweep(repo, agent)
    out = rec.data["maintain-verify"]["output"]
    assert out["status"] == "clean", out
    readers = [c for c in agent.calls if c.role == "verify-reader"]
    assert len(readers) == 2 and all(c.cwd and "verify-wt" in c.cwd for c in readers)
    assert git(repo, "branch", "--list") == "* main"  # no branch for a clean pass
    assert git(repo, "worktree", "list").count("\n") == 0


def test_changed_is_one_commit_touching_only_the_skill_folder(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def drive(wt: Path) -> dict[str, Any]:
        f = wt / "verify-skill-draft" / "references" / "features" / "search.md"
        f.write_text(FEATURE.replace("none", "the box is labelled Find now"))
        (wt / "src" / "a.ts").write_text("stray\n")  # product code: never in the PR
        return {"features": rows("create-note", "search"), "fixes": ["search: label is Find"]}

    monkeypatch.setattr(vs, "open_pr", lambda *a: ("https://example/pr/1", ""))
    rec = sweep.run_sweep(repo, Agent(drive))
    out = rec.data["maintain-verify"]["output"]
    assert out["status"] == "changed" and out["pr"] == "https://example/pr/1"
    changed = git(repo, "diff", "--name-only", f"main..{out['branch']}").splitlines()
    assert changed == [f"{SKILL}/references/features/search.md"]
    assert (repo / "src" / "a.ts").read_text() == "one\n"


@pytest.mark.parametrize(
    "answer, why",
    [
        ({"features": rows("create-note")}, "search: not driven"),
        ({"features": [*rows("create-note"), {"feature": "search", "verdict": "verified",
          "proof": {"command": "agent-browser open zzz", "observed": "nope"}}]},
         "search: `verified` without a drive"),
        ({"features": [*rows("create-note"), {"feature": "search", "verdict": "unreachable"}]},
         "search: `unreachable` needs the prerequisite"),
        ({"features": rows("create-note", "search"), "blocked": "the app would not start"},
         "the app would not start"),
    ],
)  # fmt: skip
def test_blocked_names_the_reason(repo: Path, answer: dict[str, Any], why: str) -> None:
    out = sweep.run_sweep(repo, Agent(lambda wt: answer)).data["maintain-verify"]["output"]
    assert out["status"] == "blocked" and why in out["why"]
    assert git(repo, "branch", "--list") == "* main"


def test_a_correction_that_cannot_ship_is_blocked_and_kept_on_its_branch(repo: Path) -> None:
    def drive(wt: Path) -> dict[str, Any]:
        draft = wt / "verify-skill-draft" / "references" / "features" / "search.md"
        draft.write_text(FEATURE + "\nmore\n")
        return {"features": rows("create-note", "search")}

    out = sweep.run_sweep(repo, Agent(drive)).data["maintain-verify"]["output"]  # no remote
    assert out["status"] == "blocked" and "could not ship" in out["why"]
    assert git(repo, "branch", "--list", "factory/verify-*")


def test_an_unreachable_feature_with_its_prerequisite_is_covered(repo: Path) -> None:
    ans = {"features": [*rows("create-note"), {"feature": "search", "verdict": "unreachable",
           "prerequisite": "an admin login", "route": "tried /admin"}]}  # fmt: skip
    out = sweep.run_sweep(repo, Agent(lambda wt: ans)).data["maintain-verify"]["output"]
    assert out["status"] == "clean"


def test_a_broken_feature_is_a_product_gap_not_a_doc_change(repo: Path) -> None:
    ans = {"features": [*rows("create-note"), {"feature": "search", "verdict": "broken",
           "note": "empty result crashes"}]}  # fmt: skip
    rec = sweep.run_sweep(repo, Agent(lambda wt: ans))
    assert rec.data["maintain-verify"]["output"]["status"] == "clean"
    assert any("empty result crashes" in i["reason"] for i in rec.items)


def test_the_sweep_flow_is_valid_and_the_report_names_the_outcome(repo: Path) -> None:
    defs = load_stepdefs(SHIPPED / "steps")
    for flow in ("sweep", "verify-setup", "fuzz"):
        assert validate_file(SHIPPED / "flows" / f"{flow}.yaml", defs) == []
    assert (
        load_merged(SHIPPED / "flows" / "sweep.yaml")[0].by_id()["maintain-verify"].next["blocked"]
        == "done"
    )
    agent = Agent(lambda wt: {"features": rows("create-note", "search")})
    assert sweep.cmd_sweep(repo, agent=agent, now=0) == 0
    text = next((repo / ".factory" / "sweeps").iterdir()).read_text()
    assert "## Verify skill: clean" in text


def test_the_verify_roles_edit_only_the_skill_folder(tmp_path: Path) -> None:
    def prof(role: str) -> dict[str, Any]:
        return build_profile(
            role, worktree=tmp_path, repo=tmp_path, runs=tmp_path / "runs", record_ref=None
        )["permissions"]

    for role in ("verify-setup", "verify-driver"):
        p = prof(role)
        wt = "//" + str(tmp_path.resolve()).lstrip("/")
        assert f"Edit({wt}/verify-skill-draft/**)" in p["allow"]
        assert "Edit" not in p["deny"] and f"Edit({wt}/**)" not in p["allow"]
    assert "Edit" in prof("verify-reader")["deny"] and "Edit" in prof("fuzzer")["deny"]


# ---- verify-setup end to end ----


def wt_of(repo: Path) -> Path:
    """The worktree a command made for its one agent step (the step call carries no cwd)."""
    return next((repo / ".factory" / "runs").glob("*/wt"))


def test_verify_setup_commits_only_the_skill_and_keeps_the_evidence(repo: Path) -> None:
    import shutil

    shutil.rmtree(repo / ".claude")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "no skill")

    class Setup:
        def run(self, call: StepCall) -> Result:
            wt = wt_of(repo)
            write_skill(wt)
            (wt / "src" / "a.ts").write_text("stray build output\n")
            doc = setup_doc(wt)
            log = wt.parent / "logs" / f"{call_name(call)}-run.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(transcript(RUNS))
            return Result(output=doc["output"], log="proved")

    assert cmd_verify_setup(repo, pr=False, agent=Setup()) == 0  # type: ignore[arg-type]
    branch = git(repo, "branch", "--list", "factory/verify-setup-*").strip("* ").strip()
    files = git(repo, "diff", "--name-only", f"main..{branch}").splitlines()
    assert files and all(f.startswith(f"{SKILL}/") for f in files)
    assert list((repo / ".factory" / "verify-evidence").rglob("shot.txt"))
    write_skill(repo)
    assert cmd_verify_setup(repo, pr=False) == 1  # an existing skill is left to the sweep


def test_a_refused_gate_blocks_the_setup_and_leaves_no_commit(repo: Path) -> None:
    import shutil

    shutil.rmtree(repo / ".claude")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "no skill")

    class Lazy:
        def run(self, call: StepCall) -> Result:
            write_skill(wt_of(repo))
            return Result(output={"feature": "create-note", "proof": PROOF, "evidence": ["x"]})

    assert cmd_verify_setup(repo, pr=False, agent=Lazy()) == 1  # type: ignore[arg-type]
    assert git(repo, "branch", "--list", "factory/verify-setup-*") != ""
    assert git(repo, "rev-list", "--count", "main") == git(repo, "rev-list", "--count", "HEAD")


# ---- fuzz ----

REG = {
    "feature": "create-note", "title": "saving twice loses the note", "steps": ["New", "Save", "Save"],
    "expected": "one note", "actual": "none",
    "repro": {"command": "agent-browser eval count", "observed": "notes: 0"},
}  # fmt: skip


DOCTOR = ("./doctor.sh", "DOCTOR OK abc1234")
DRIVE = ("agent-browser click New", "clicked New; note saved")
DRIVEN = {"feature": "create-note", "verdict": "verified",
          "proof": {"command": DRIVE[0], "observed": "clicked New"}}  # fmt: skip


def fuzz_doc(
    tmp_path: Path, runs: list[tuple[str, str]], regs: list[dict[str, Any]], **over: Any
) -> Any:
    """A usable, complete drive by default: the doctor line and one driven feature in the run."""
    put_log(tmp_path, "fuzz", [DOCTOR, DRIVE, *runs])
    out = {"regressions": regs, "build": "abc1234", "features": [DRIVEN],
           "checks": ["a saved note survives a reload"], **over}  # fmt: skip
    return {"step": "fuzz", "run": "r1", "visit": 1, "iteration": 1, "output": out}


def _fuzz(
    tmp_path: Path, regs: list[dict[str, Any]] | None = None, head: str = "", **over: Any
) -> Any:
    from factory_engine.stepkit.fake import FakeShell

    shell = FakeShell({"git rev-parse": (0, head)})
    return vs.fuzz_eval(
        fuzz_doc(tmp_path, [], regs or [], **over), kit(FakeChange(), shell, tmp_path)
    )


def test_a_complete_clean_drive_is_clean_and_says_what_it_covered(tmp_path: Path) -> None:
    got = _fuzz(tmp_path, head="abc1234" + "0" * 33)
    assert got["outcome"] == "clean" and got["output"]["coverage"] == "complete"
    assert got["output"]["build"] == "abc1234" and got["output"]["unreachable"] == []
    assert got["output"]["driven"] == [
        {"feature": "create-note", "command": DRIVE[0], "observed": "clicked New"}
    ]


def test_an_empty_drive_is_unusable_not_clean(tmp_path: Path) -> None:
    got = _fuzz(tmp_path, features=[])
    assert got["outcome"] == "unusable" and "drove no feature" in got["log"]


def test_one_doctor_output_reused_as_every_rows_proof_is_an_empty_drive(tmp_path: Path) -> None:
    write_skill(tmp_path, ("create-note", "search"))
    proof = {"command": DOCTOR[0], "observed": DOCTOR[1]}
    feats = [{**DRIVEN, "feature": n, "proof": proof} for n in ("create-note", "search")]
    got = _fuzz(tmp_path, features=feats)
    assert got["outcome"] == "unusable" and "drove no feature" in got["log"]


def test_two_rows_sharing_one_run_count_once_and_the_other_is_undriven(tmp_path: Path) -> None:
    write_skill(tmp_path, ("create-note", "search"))
    got = _fuzz(tmp_path, features=[DRIVEN, {**DRIVEN, "feature": "search"}])
    assert got["outcome"] == "partial" and "search" in got["log"]
    assert [r["feature"] for r in got["output"]["driven"]] == ["create-note"]


def test_a_row_proved_before_the_build_was_identified_does_not_count(tmp_path: Path) -> None:
    put_log(tmp_path, "fuzz", [DRIVE, DOCTOR])
    out = {"regressions": [], "build": "abc1234", "features": [DRIVEN], "checks": ["a property"]}
    doc = {"step": "fuzz", "run": "r1", "visit": 1, "iteration": 1, "output": out}
    got = vs.fuzz_eval(doc, kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "unusable" and "drove no feature" in got["log"]


def test_a_cli_proves_its_build_with_the_repos_own_build_id_command(tmp_path: Path) -> None:
    put_log(tmp_path, "fuzz", [("./build-id", "notes 0.3.1 (commit abc1234)"), DRIVE])
    out = {"regressions": [], "build": "abc1234", "features": [DRIVEN], "checks": ["a property"]}
    doc = {"step": "fuzz", "run": "r1", "visit": 1, "iteration": 1, "output": out}
    got = vs.fuzz_eval(doc, kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "clean" and got["output"]["identity"]["command"] == "./build-id"


def test_an_echoed_sha_is_not_a_build_identity(tmp_path: Path) -> None:
    put_log(tmp_path, "fuzz", [("echo build-id abc1234", "build-id abc1234"), DRIVE])
    out = {"regressions": [], "build": "abc1234", "features": [DRIVEN], "checks": ["a property"]}
    doc = {"step": "fuzz", "run": "r1", "visit": 1, "iteration": 1, "output": out}
    assert vs.fuzz_eval(doc, kit(FakeChange(), tmp=tmp_path))["outcome"] == "unusable"


def test_a_reproduced_regression_of_an_unusable_drive_is_reported_unfiled_with_the_reason(
    tmp_path: Path,
) -> None:
    ran = [("agent-browser eval count", "notes: 0")]
    got = vs.fuzz_eval(fuzz_doc(tmp_path, ran, [REG], features=[]), kit(FakeChange(), tmp=tmp_path))
    (row,) = got["output"]["regressions"]
    assert not row["accepted"] and "unusable drive" in row["why"]
    assert "saving twice loses the note" in got["items"][0]["reason"]


def test_fuzz_of_an_unusable_drive_writes_the_report_and_files_nothing(repo: Path) -> None:
    class Fuzzer:
        def run(self, call: StepCall) -> Result:
            log = wt_of(repo).parent / "logs" / f"{call_name(call)}-run.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(transcript([("agent-browser eval count", "notes: 0")]))
            return Result(output={"regressions": [REG], "build": "", "features": [], "checks": []})

    tracker = FakeTracker()
    assert cmd_fuzz(repo, "HEAD", 3, agent=Fuzzer(), tracker=tracker) == 0  # type: ignore[arg-type]
    assert not tracker._rows  # noqa: SLF001
    (report,) = (repo / ".factory" / "fuzz").glob("*.md")
    assert "saving twice loses the note" in report.read_text()


def test_a_drive_of_another_build_is_unusable(tmp_path: Path) -> None:
    got = _fuzz(tmp_path, head="f" * 40)
    assert got["outcome"] == "unusable" and "not the checkout" in got["log"]


def test_a_drive_with_no_doctor_line_for_its_build_is_unusable(tmp_path: Path) -> None:
    got = _fuzz(tmp_path, build="deadbee")
    assert got["outcome"] == "unusable" and "DOCTOR OK" in got["log"]


def test_a_drive_that_names_no_build_is_unusable(tmp_path: Path) -> None:
    assert _fuzz(tmp_path, build="")["outcome"] == "unusable"


def test_features_left_undriven_make_a_partial_drive(tmp_path: Path) -> None:
    write_skill(tmp_path, ("create-note", "search"))
    got = _fuzz(tmp_path)
    assert got["outcome"] == "partial" and "search: not driven" in got["log"]
    assert got["output"]["coverage"] == "partial"


def test_an_unreachable_feature_is_named_and_the_drive_is_partial(tmp_path: Path) -> None:
    write_skill(tmp_path, ("create-note", "search"))
    gone = {
        "feature": "search",
        "verdict": "unreachable",
        "prerequisite": "an index",
        "route": "seed",
    }
    got = _fuzz(tmp_path, features=[DRIVEN, gone])
    assert got["outcome"] == "partial" and got["output"]["unreachable"] == ["search"]


def test_no_properties_checked_is_a_partial_drive(tmp_path: Path) -> None:
    assert _fuzz(tmp_path, checks=[])["outcome"] == "partial"


def test_a_regression_on_an_unusable_drive_is_not_taken(tmp_path: Path) -> None:
    ran = [("agent-browser eval count", "notes: 0")]
    got = vs.fuzz_eval(fuzz_doc(tmp_path, ran, [REG], features=[]), kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "unusable"


def test_a_regression_is_accepted_only_with_its_repro_in_the_agents_own_run(tmp_path: Path) -> None:
    ran = [("agent-browser eval count", "notes: 0")]
    got = vs.fuzz_eval(fuzz_doc(tmp_path, ran, [REG]), kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "regressions" and got["output"]["regressions"][0]["accepted"]


@pytest.mark.parametrize(
    "ran, why",
    [
        ([("agent-browser eval count", "notes: 3")], "not found in the transcript"),
        ([("agent-browser snapshot", "notes: 0")], "not found in the transcript"),
        ([], "not found in the transcript"),
    ],
)
def test_a_regression_the_agent_never_ran_is_advice(
    tmp_path: Path, ran: list[tuple[str, str]], why: str
) -> None:
    got = vs.fuzz_eval(fuzz_doc(tmp_path, ran, [REG]), kit(FakeChange(), tmp=tmp_path))
    assert got["outcome"] == "clean" and why in got["items"][0]["reason"]
    assert not got["output"]["regressions"][0]["accepted"]


def test_a_repro_that_only_reads_a_file_is_not_a_reproduction(tmp_path: Path) -> None:
    reg = {**REG, "repro": {"command": "cat notes.txt", "observed": "notes: 0"}}
    got = vs.fuzz_eval(
        fuzz_doc(tmp_path, [("cat notes.txt", "notes: 0")], [reg]), kit(FakeChange(), tmp=tmp_path)
    )
    assert got["outcome"] == "clean" and "only read" in got["items"][0]["reason"]


def test_fuzz_files_each_accepted_regression_and_fixes_nothing(repo: Path) -> None:
    class Fuzzer:
        def __init__(self) -> None:
            self.call: StepCall | None = None

        def run(self, call: StepCall) -> Result:
            self.call = call
            wt = wt_of(repo)
            log = wt.parent / "logs" / f"{call_name(call)}-run.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            sha = git(repo, "rev-parse", "HEAD")[:12]
            log.write_text(
                transcript(
                    [
                        ("./doctor.sh", f"DOCTOR OK {sha}"),
                        DRIVE,
                        ("agent-browser eval count", "notes: 0"),
                    ]
                )
            )
            ghost = {
                **REG,
                "title": "never ran",
                "repro": {"command": "curl /x", "observed": "500"},
            }
            return Result(
                output={
                    "regressions": [REG, ghost],
                    "report": "drove create-note",
                    "build": git(repo, "rev-parse", "HEAD")[:12],
                    "features": [
                        {**DRIVEN, "feature": "create-note"},
                        {**DRIVEN, "feature": "search"},
                    ],
                    "checks": ["a saved note survives a reload"],
                }
            )

    agent, tracker = Fuzzer(), FakeTracker()
    head = git(repo, "rev-parse", "HEAD")
    assert cmd_fuzz(repo, "HEAD", 3, agent=agent, tracker=tracker) == 0  # type: ignore[arg-type]
    assert agent.call and agent.call.inputs["budget"] == 3
    issues = tracker._rows  # noqa: SLF001
    assert len(issues) == 1
    (row,) = issues.values()
    assert "saving twice loses the note" in row.title and "agent-browser eval count" in row.body
    assert row.state == "ready"  # the build path (`factory watch`) only picks up ready issues
    report = next((repo / ".factory" / "fuzz").glob("*.md")).read_text()
    assert "Not filed (1)" in report and "never ran" in report
    assert (
        git(repo, "rev-parse", "HEAD") == head
        and git(repo, "status", "--porcelain", "--", ".", ":!.factory") == ""
    )


def test_fuzz_needs_a_verify_skill(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["fuzz", "--repo", str(tmp_path)]) == 1
    assert "factory verify-setup" in capsys.readouterr().out


# ---- per-feature drive scripts, run by code; the agent only where a script is missing or fails ----


def script(repo: Path, feature: str, body: str, name: str | None = None) -> None:
    """A feature file naming an executable drive script (`script: <file>` beside it)."""
    folder = repo / SKILL / "references" / "features"
    name = name or f"{feature}.drive.sh"
    (folder / name).write_text(f"#!/bin/sh\n{body}\n")
    (folder / name).chmod(0o755)
    md = folder / f"{feature}.md"
    md.write_text(md.read_text() + f"\nscript: {name}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"script for {feature}")


def test_features_whose_scripts_pass_are_never_driven_by_an_agent(repo: Path) -> None:
    script(repo, "create-note", "echo note saved")
    script(repo, "search", "echo found 2")
    agent = Agent(lambda wt: {"features": []})
    out = sweep.run_sweep(repo, agent).data["maintain-verify"]["output"]
    assert out["status"] == "clean", out
    assert not [c for c in agent.calls if c.role == "verify-driver"]
    assert {r["feature"]: r["verdict"] for r in out["features"]} == {
        "create-note": "verified",
        "search": "verified",
    }


def test_a_failing_or_missing_script_falls_back_to_the_agent_for_that_feature_only(
    repo: Path,
) -> None:
    script(repo, "create-note", "echo note saved")
    script(repo, "search", "echo the box is gone; exit 3")
    seen: list[Any] = []

    class Spy(Agent):
        def run(self, call: StepCall) -> Result:
            if call.role == "verify-driver":
                seen.append([f["name"] for f in call.inputs["features"]])
            return super().run(call)

    out = sweep.run_sweep(repo, Spy(lambda wt: {"features": rows("search")}))
    assert seen == [["search"]]  # create-note's script passed: only search is driven
    done = out.data["maintain-verify"]["output"]
    assert done["status"] == "clean" and {r["feature"] for r in done["features"]} == {
        "create-note",
        "search",
    }


def test_a_script_line_naming_a_missing_file_is_no_script(repo: Path) -> None:
    folder = repo / SKILL / "references" / "features"
    md = folder / "search.md"
    md.write_text(md.read_text() + "\nscript: nowhere.sh\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "dangling script")
    agent = Agent(lambda wt: {"features": rows("create-note", "search")})
    out = sweep.run_sweep(repo, agent).data["maintain-verify"]["output"]
    assert (
        out["status"] == "clean" and len([c for c in agent.calls if c.role == "verify-driver"]) == 1
    )


def test_passing_scripts_cost_no_source_reader_and_only_the_rest_are_read(repo: Path) -> None:
    script(repo, "create-note", "echo note saved")
    script(repo, "search", "echo the box is gone; exit 3")
    agent = Agent(lambda wt: {"features": rows("search")})
    sweep.run_sweep(repo, agent)
    readers = [c.inputs["reviewer"] for c in agent.calls if c.role == "verify-reader"]
    assert readers == ["search"]


def test_all_passing_scripts_launch_no_agent_at_all(repo: Path) -> None:
    script(repo, "create-note", "echo note saved")
    script(repo, "search", "echo found 2")
    agent = Agent(lambda wt: {"features": []})
    sweep.run_sweep(repo, agent)
    assert not [c for c in agent.calls if c.role and c.role.startswith("verify")]


def test_a_sweep_runs_the_committed_script_never_one_edited_in_the_owners_checkout(
    repo: Path,
) -> None:
    script(repo, "create-note", "echo note saved")
    script(repo, "search", "echo the box is gone; exit 3")
    folder = repo / SKILL / "references" / "features"
    (folder / "search.drive.sh").write_text("#!/bin/sh\necho edited, uncommitted\n")  # passes
    agent = Agent(lambda wt: {"features": rows("search")})
    sweep.run_sweep(repo, agent)
    assert [f["name"] for c in agent.calls if c.role == "verify-driver" for f in c.inputs["features"]] == ["search"]  # fmt: skip


def test_covered_is_the_features_code_saw_driven_and_it_closes_only_those_findings(
    tmp_path: Path,
) -> None:
    from factory_engine.stepkit import sandcastle

    write_skill(tmp_path, ("create-note", "search"))
    claimed = ["create-note", "search"]  # the agent claims both; only one has its own drive
    got = _fuzz(tmp_path, features=[DRIVEN, {**DRIVEN, "feature": "search"}], covered=claimed)
    assert got["output"]["covered"] == ["create-note"]
    open_ = {f"agent:{f}": f for f in ("create-note", "search")}
    history = {
        fp: {"title": f, "property": fp, "path": "", "severity": "medium", "source": "agent",
             "status": "open", "first_seen": {}, "last_seen": {}, "issue": "1"}
        for fp, f in open_.items()
    }  # fmt: skip
    covered = {"agent": {f"agent:{f}" for f in got["output"]["covered"]}}
    fixed = sandcastle.update(history, [], "s", "d", {"agent"}, covered=covered)["fixed"]
    assert [h["property"] for h in fixed] == ["agent:create-note"]
    assert history["agent:search"]["status"] == "open"
