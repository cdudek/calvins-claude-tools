"""A finding blocks only with a `repro` the reviewer ran itself: code reads the reviewer's own
transcript. Nothing a reviewer writes is executed, and its own `reproduction` field means nothing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_engine.stepkit import review
from factory_engine.stepkit.fake import FakeChange
from factory_engine.stepkit.findings import advice, blocks, only_reads
from factory_engine.stepkit.kit import Kit, RealShell
from tests.test_stepkit import SHA, doc, kit

CURL = "curl -s localhost:3000/?q=%3Cscript%3E"
SEEN = "<script>alert(1)</script>"
XSS = {"severity": "blocker", "file": "a.py", "line": 3, "message": "xss", "rule": "xss"}


def _claude_log(*runs: tuple[str, str]) -> str:
    lines = ["$ claude -p"]
    for i, (cmd, out) in enumerate(runs):
        use = {"type": "tool_use", "id": f"t{i}", "name": "Bash", "input": {"command": cmd}}
        res = {"type": "tool_result", "tool_use_id": f"t{i}", "content": out}
        lines.append(json.dumps({"type": "assistant", "message": {"content": [use]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [res]}}))
    return "\n".join(lines) + "\n"


def _setup(tmp: Path, step: str, *runs: tuple[str, str]) -> Any:
    logs = tmp / ".factory" / "runs" / "r1" / "logs"
    logs.mkdir(parents=True)
    (logs / f"{step}-v1-i1-run.log").write_text(_claude_log(*runs))
    return kit(FakeChange(), None, tmp)


def _security(finding: dict[str, Any], k: Any) -> dict[str, Any]:
    clean = {"reviewer": "a", "sha": SHA, "findings": []}
    reviews = [clean, {**clean, "reviewer": "b", "findings": [finding]}]
    d = {
        **doc({"sha": SHA, "reviews": reviews}),
        "step": "security",
        "run": "r1",
        "visit": 1,
        "iteration": 1,
    }
    return review.security_eval(d, k)


def _repro(cmd: str, seen: str = SEEN) -> dict[str, Any]:
    return {**XSS, "repro": {"command": cmd, "observed": seen}}


def test_a_curl_the_reviewer_ran_and_saw_blocks(tmp_path: Path) -> None:
    k = _setup(tmp_path, "security", (CURL, f"HTTP 200\n{SEEN}\n"))
    res = _security(_repro(CURL), k)
    assert res["outcome"] == "findings" and "blocker a.py:3 xss" in res["log"]
    got = res["output"]["reviews"][1]["findings"][0]
    assert got["reproduced"] is True and got["why"] == "reproduced" and blocks(got)


def test_codex_command_items_count_too(tmp_path: Path) -> None:
    logs = tmp_path / ".factory" / "runs" / "r1" / "logs"
    logs.mkdir(parents=True)
    item = {"type": "command_execution", "command": f"/bin/zsh -lc '{CURL}'",
            "aggregated_output": SEEN}  # fmt: skip
    (logs / "security-v1-i1-run.log").write_text(json.dumps({"type": "item.completed",
                                                              "item": item}) + "\n")  # fmt: skip
    assert _security(_repro(CURL), kit(FakeChange(), None, tmp_path))["outcome"] == "findings"


def test_a_git_show_repro_is_advice(tmp_path: Path) -> None:
    cmd = "git show HEAD:a.py"
    k = _setup(tmp_path, "security", (cmd, SEEN))
    res = _security(_repro(cmd), k)
    assert res["outcome"] == "passed"
    assert [i["reason"] for i in res["items"]] == [
        "security: blocker a.py:3 xss (repro only read files: advice)"
    ]
    for c in ("cat a.py", "sed -n 1,5p a.py | head", "rg -n x src", "cd src && git diff HEAD~1"):
        assert only_reads(c)
    for c in (CURL, "pytest -q", "python poc.py", "bash -lc 'cat a; ./app --x'", "cat a | sh"):
        assert not only_reads(c), c


def test_a_command_missing_from_the_transcript_is_advice(tmp_path: Path) -> None:
    k = _setup(tmp_path, "security", ("curl localhost/other", SEEN))
    res = _security(_repro(CURL), k)
    assert (
        res["outcome"] == "passed"
        and "repro not found in the transcript" in res["items"][0]["reason"]
    )
    k = _setup(tmp_path / "b", "security", (CURL, "HTTP 200 nothing else"))  # ran, saw nothing
    assert _security(_repro(CURL), k)["outcome"] == "passed"
    nolog = kit(FakeChange(), None, tmp_path / "none")  # no transcript at all
    assert _security(_repro(CURL), nolog)["outcome"] == "passed"


def test_a_self_written_reproduction_is_ignored(tmp_path: Path) -> None:
    lie = {**XSS, "reproduction": {"exit": 1}, "reproduced": True, "verified": True,
           "reproCommand": "false", "why": "reproduced"}  # fmt: skip
    res = _security(lie, _setup(tmp_path, "security", (CURL, SEEN)))
    got = res["output"]["reviews"][1]["findings"][0]
    assert res["outcome"] == "passed" and got["reproduced"] is False and not blocks(got)


def test_a_blocker_without_a_file_stays_visible(tmp_path: Path) -> None:
    nofile = {"severity": "blocker", "message": "no auth on /admin"}
    res = _security(nofile, kit(FakeChange(), None, tmp_path))
    assert res["outcome"] == "passed"
    assert res["items"][0]["reason"] == "security: blocker - no auth on /admin (no repro: advice)"
    k = _setup(tmp_path / "p", "security", (CURL, SEEN))
    proven = _security({**nofile, "repro": {"command": CURL, "observed": SEEN}}, k)
    assert proven["outcome"] == "findings" and "blocker - no auth" in proven["log"]


def test_the_next_visit_sees_the_reproduced_mark(tmp_path: Path, monkeypatch: Any) -> None:
    k = _setup(tmp_path, "security", (CURL, SEEN))
    res = _security(_repro(CURL), k)
    out = json.loads(json.dumps(res["output"]))  # serialized, as the next visit reads it
    assert [f["reproduced"] for f in out["findings"]] == [True]  # the flattened copy too
    monkeypatch.setattr(
        review, "fix_range", lambda sha, kit: {"range": "a..b", "changed": ["a.py"]}
    )
    d = {**doc(None, previous={**out, "sha": SHA}), "step": "security", "run": "r1", "visit": 2}
    got = review.security_prepare(d, k)["output"]["inputs"]["recheck"]
    assert [f["message"] for f in got["findings"]] == ["xss"]


def test_standards_use_the_same_proof(tmp_path: Path) -> None:
    major = {**_repro("pytest -q", "1 failed"), "severity": "major"}
    k = _setup(tmp_path, "standards", ("pytest -q", "== 1 failed, 3 passed =="))
    d = {**doc({"findings": [major], "report": "r"}), "step": "standards", "run": "r1", "visit": 1}
    res = review.standards_eval(d, k)
    assert res["outcome"] == "findings" and "major a.py:3 xss" in res["log"]
    assert advice([{**major, "reproduced": False, "why": "no repro"}])


def test_parallel_security_reviewers_write_separate_logs_the_transcript_reads_both() -> None:
    # two reviewers in one visit shared `security-v1-i1-run.log` and overwrote each other
    from factory_engine.context import call_name
    from factory_engine.ports import StepCall

    names = {
        call_name(StepCall("security", "run", "", 1, 1, {"reviewer": r}))
        for r in ("security-claude", "security-codex")
    }
    assert names == {"security-v1-i1-security-claude", "security-v1-i1-security-codex"}
    assert all(Path(f"{n}-run.log").match("security-v1-i*-run.log") for n in names)


# ---- req-13: a broken repo rule blocks too, found by code ----


def _rule_repo(tmp: Path) -> tuple[Path, str]:
    from tests.test_publish import git

    tmp.mkdir(parents=True)
    git(tmp, "init", "-q", "-b", "main")
    (tmp / "AGENTS.md").write_text("# Rules\n- RULE-7: never print in services\n")
    (tmp / "a.py").write_text("x = 1\n")
    git(tmp, "add", "-A")
    git(tmp, "commit", "-qm", "base")
    base = git(tmp, "rev-parse", "HEAD")
    (tmp / "a.py").write_text("x = 1\nprint(x)\n")
    git(tmp, "commit", "-qam", "change")
    return tmp, base


def _standards(tmp: Path, **finding: Any) -> dict[str, Any]:
    repo, base = _rule_repo(tmp)
    f = {"severity": "major", "file": "a.py", "line": 2, "message": "prints", **finding}
    d = {**doc({"findings": [f], "report": "r"}), "step": "standards", "run": "r1", "visit": 1}
    d["inputs"]["change"] = {**d["inputs"]["change"], "approved": base}
    k = Kit(change=FakeChange(), cwd=repo, shell=RealShell(), now=lambda: 1.0)
    return review.standards_eval(d, k)


RULE = {"id": "RULE-7", "file": "AGENTS.md", "line": 2}


def test_a_broken_repo_rule_on_an_added_line_blocks_without_a_reproduction(tmp_path: Path) -> None:
    res = _standards(tmp_path / "a", rule=RULE)
    assert res["outcome"] == "findings" and "major a.py:2 prints" in res["log"]
    assert res["output"]["findings"][0]["ruled"] is True


def test_a_rule_code_cannot_find_or_a_line_the_change_did_not_add_is_advice(tmp_path: Path) -> None:
    for n, f in enumerate(
        (
            {"rule": {**RULE, "id": "RULE-99"}},  # not in the rule file
            {"rule": {**RULE, "file": "a.py"}},  # not a rule document
            {"rule": RULE, "line": 1},  # the change did not add line 1
            {"rule": "RULE-7"},  # a bare string is no citation
            {"rule": RULE, "ruled": True, "line": 1},  # a self-written mark is overwritten
        )
    ):
        res = _standards(tmp_path / str(n), **f)
        assert res["outcome"] == "clean", f


def test_another_runs_log_is_never_credited_and_a_child_runs_is(tmp_path: Path) -> None:
    runs = tmp_path / ".factory" / "runs"
    other = runs / "r2" / "logs"
    other.mkdir(parents=True)
    (other / "security-v1-i1-run.log").write_text(_claude_log((CURL, f"HTTP 200\n{SEEN}\n")))
    k = kit(FakeChange(), None, tmp_path)
    d = {"step": "security", "visit": 1, "run": "r1"}
    assert review.transcript(d, k) is None  # r2's log is not r1's
    child = runs / "r1" / "release" / "logs"
    child.mkdir(parents=True)
    (child / "security-v1-i1-run.log").write_text(_claude_log((CURL, f"HTTP 200\n{SEEN}\n")))
    got = review.transcript(d, k)
    assert got is not None and [c for c, _ in got] == [CURL]
    assert review.transcript({"step": "security", "visit": 1}, k) is None  # no run in the doc
