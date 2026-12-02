"""0.22 batch B: a gap round's verify is narrowed (failed rows, rows the round touched, two neighbours), a sweep requirement lists every failing instance, evidence is rekeyed on every `done`."""
import json
import subprocess

from test_task_step import PLAN, SLUG, P, TS, git, ok, pw, ledger_recs, milestone_repo, build


def four_row_repo(tmp_path):
    plan = json.loads(json.dumps(PLAN))
    plan["requirements"] = [f"req-{n}" for n in range(1, 6)]
    plan["milestones"][0]["covers"] = plan["requirements"]
    plan["milestones"][0]["tasks"] = [{"id": f"T{n}", "covers": [f"req-{n}"], "files": [f"src/{'abcde'[n - 1]}.ts"], "check": "true"} for n in range(1, 6)]
    repo, sha = milestone_repo(tmp_path, plan)
    ok(repo, sha, "target")
    for n in range(1, 6):
        ok(repo, sha, "nochange", f"T{n}")
    return repo, sha


def write_report(repo, rows, verdict, extra="", name="report.md"):
    rev = git(repo, "rev-parse", "HEAD")
    body = "\n".join(f"{r} | exp | obs | {res} | cmd {rev}" + (" | gap" if res == "FAIL" else "") for r, res in rows)
    (repo / name).write_text(f"{extra}{body}\nTested revision: {rev}\nVERDICT: {verdict}\n")
    return name


def test_a_gap_round_verifies_only_the_failed_touched_and_neighbour_rows_then_the_close_verify_covers_the_rest(tmp_path):
    repo, sha = four_row_repo(tmp_path)
    rows = [("req-1", "PASS"), ("req-2", "PASS"), ("req-3", "FAIL"), ("req-4", "PASS"), ("req-5", "PASS")]
    assert ok(repo, sha, "verify", "--report", write_report(repo, rows, "FAIL"))[0] == 1
    build(repo, "src/e.ts", "fixed\n")  # the gap fix touches req-5's file; req-3 failed; req-2 and req-4 are its neighbours
    out = pw(repo, sha, "done")[1]
    assert "narrowed to req-3,req-5,req-2" in out and "req-1" not in out.split("NEXT:")[1].split("narrowed to")[1].split("(the failed")[0], out
    narrow = [("req-3", "PASS"), ("req-5", "PASS"), ("req-2", "PASS")]
    code, text = ok(repo, sha, "verify", "--report", write_report(repo, narrow, "PASS", "Scope: narrowed\n", "n.md"))
    assert code == 0 and "2 row(s) CARRIED" in text, text
    res = {r["req"]: r["result"] for r in ledger_recs(repo) if r["t"] == "verify" and r["req"] != "*report*" and r["codeSha"] == TS.ledger.code_sha(repo, "HEAD")}
    assert res == {"req-3": "PASS", "req-5": "PASS", "req-2": "PASS", "req-1": "CARRIED", "req-4": "CARRIED"}, res
    out = pw(repo, sha, "done")[1]
    assert "narrowed" not in out and "PENDING verify" in out, out  # the carried rows are not delivered: the next verify covers them at this code
    assert "DELIVERED 3/5" in out, out
    assert ok(repo, sha, "verify", "--report", write_report(repo, [(r, "PASS") for r in ("req-1", "req-4")], "PASS", name="close.md"))[0] == 0
    out = pw(repo, sha, "done")[1]
    assert "DELIVERED 5/5" in out and "PENDING verify" not in out, out


def test_a_narrowed_report_must_still_cover_the_failed_and_touched_rows(tmp_path):
    repo, sha = four_row_repo(tmp_path)
    ok(repo, sha, "verify", "--report", write_report(repo, [("req-1", "PASS"), ("req-2", "FAIL"), ("req-3", "PASS"), ("req-4", "PASS"), ("req-5", "PASS")], "FAIL"))
    build(repo, "src/d.ts", "fixed\n")
    code, out = ok(repo, sha, "verify", "--report", write_report(repo, [("req-2", "PASS")], "PASS", "Scope: narrowed\n", "n.md"))
    assert code == 1 and "leaves out req-4" in out, out  # req-4's file changed in the round


def test_a_sweep_requirement_lists_every_failing_instance_and_the_first_gap_round_gets_them_all(tmp_path):
    repo, sha = four_row_repo(tmp_path)
    rev = git(repo, "rev-parse", "HEAD")
    (repo / "r.md").write_text(f"req-1 | exp | obs | PASS | c\nreq-2 | contrast | 3 fail | FAIL | cmd {rev} | gap\n"
                               "  - instance: .btn-primary 3.19:1\n  - instance: .link 2.9:1\n  - instance: .badge 2.4:1\n"
                               f"req-3 | exp | obs | PASS | c\nreq-4 | exp | obs | PASS | c\nreq-5 | exp | obs | PASS | c\nTested revision: {rev}\nVERDICT: FAIL\n")
    code, out = ok(repo, sha, "verify", "--report", "r.md")
    assert code == 1 and "INSTANCES req-2 (3 failing): .btn-primary 3.19:1 | .link 2.9:1 | .badge 2.4:1" in out and "every failing instance of req-2" in out, out
    assert [r["instances"] for r in ledger_recs(repo) if r["t"] == "verify" and r["req"] == "req-2"] == [[".btn-primary 3.19:1", ".link 2.9:1", ".badge 2.4:1"]]


def test_done_rekeys_legacy_evidence(tmp_path):
    repo, sha = four_row_repo(tmp_path)
    (repo / ".factory").mkdir(exist_ok=True)
    (repo / ".factory" / "s.py").write_text("a\n")
    git(repo, "add", "-f", ".factory")
    git(repo, "commit", "-qm", "scripts")
    lines = git(repo, "ls-tree", "HEAD").splitlines()
    old = subprocess.run(["git", "-C", str(repo), "mktree"], input="\n".join(ln for ln in lines if ln.split("\t", 1)[-1] not in ("changes", "plan.md", "specs")) + "\n", capture_output=True, text=True).stdout.strip()
    TS.ledger.add(repo, SLUG, {"t": "verify", "M": "M1", "req": "req-1", "codeSha": old, "inputHash": "i", "digest": None, "result": "PASS"})
    pw(repo, sha, "done")
    assert [r["old"] for r in ledger_recs(repo) if r["t"] == "rekey"] == [old]
