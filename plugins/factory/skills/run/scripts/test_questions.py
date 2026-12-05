"""Owner questions: each is printed once in the chat while the run keeps working, a question with one option is a plain notice, the first answer is recorded."""
import importlib.util

import test_task_step as T
from test_task_step import P, ledger_recs, milestone_repo, pw, step, two_ms_plan


def question_repo(tmp_path, n=1):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    for k in range(1, n + 1):
        pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", f"req-{k}", "--options", "a one|b two", "--what", f"accept the High risk {k}")
    return repo, sha


def done(repo, sha, *extra):
    return step(repo, "done", P, "--approved", sha, *extra)


def load_task_step():
    spec = importlib.util.spec_from_file_location("ts_q", T.SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_question_is_shown_in_the_chat_once(tmp_path):
    repo, sha = question_repo(tmp_path)
    out = done(repo, sha)[1]
    assert "QUESTION D1 (requirement-1): Accept the High risk 1" in out and "Refs: M1, req-1" in out and "a) a one" in out and "b) b two" in out and "Answer with D1=b" in out and "keeps working" in out, out
    assert "QUESTION D1" not in done(repo, sha)[1]  # once, not on every call
    assert not [r for r in ledger_recs(repo) if r["t"] == "answer"]


def test_items_md_shows_the_question_too(tmp_path):
    repo, sha = question_repo(tmp_path)
    out = step(repo, "items", P, "--approved", sha, "--md", "--out", str(tmp_path / "sheet.md"))[1]
    assert "QUESTION D1" in out and "SHEET " in out


def test_an_item_with_no_real_option_is_never_asked_and_never_says_owner_decides(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "Owner decides", "--what", "req-1 fails")
    out = done(repo, sha)[1] + step(repo, "items", P, "--approved", sha, "--sheet")[1]
    assert "QUESTION" not in out and "NOTICE D1" not in out and "DECISION 1" not in out and "Owner decides" not in out, out
    assert "AGENT requirement-1: req-1 fails | no options were recorded" in out and "0 questions" not in out, out


def test_a_single_real_option_is_an_authorization_request_with_one_letter(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "accept the High risk now", "--what", "accept the High risk of slow search")
    out = done(repo, sha)[1]
    assert "NOTICE D1 (requirement-1)" in out and "needs your authorization: accept the High risk now" in out, out


def test_a_question_is_self_contained_in_the_chat(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--what", "accept the open risk of slow search",
       "--why", "M2 cannot start until you decide", "--options", "accept the High risk now - search is slow for large accounts (recommended) fastest|wait - one more week")
    out = done(repo, sha)[1]
    assert "QUESTION D1" in out and "Accept the open risk of slow search" in out, out
    assert "Why it blocks: M2 cannot start until you decide" in out and "a) accept the High risk now - search is slow" in out and "b) wait - one more week" in out and "(recommended)" in out


def test_a_question_without_a_why_still_says_what_waits(tmp_path):
    repo, sha = question_repo(tmp_path)
    out = done(repo, sha)[1]
    assert "Accept the High risk 1" in out and "Why it blocks: M1 waits for your answer" in out


def test_a_security_item_past_the_ceiling_is_a_real_question_with_a_recommendation(tmp_path):
    repo, sha = milestone_repo(tmp_path, T.with_ms(risky=True))
    T.ok(repo, sha, "target")
    for _ in range(3):
        T.ok(repo, sha, "review", "FAIL", "refresh-token-reuse")
    code, out = T.ok(repo, sha, "review", "FAIL", "refresh-token-reuse")
    assert code == 1 and "NEXT: OPEN" in out and "Owner decides" not in out, out
    cmd = out.split("NEXT: OPEN ")[1].splitlines()[0]
    import shlex
    parts = shlex.split(cmd)
    assert parts[2] in ("open",) or "open" in parts
    opts = parts[parts.index("--options") + 1].split("|")
    assert len(opts) == 3 and opts[0].startswith("fix round M1-F:") and opts[0].endswith("(recommended)")
    assert opts[1].startswith("accept the High and Medium findings for this release") and opts[2].startswith("drop refresh-token-reuse from this release")
    assert "cannot be integrated" in parts[parts.index("--why") + 1]
    rec = T.step(repo, *parts[2:parts.index("--approved")], "--approved", sha)
    assert rec[0] == 0, rec
    item = [r for r in ledger_recs(repo) if r["t"] == "open" and r["kind"] == "security"][-1]
    assert item["options"] == opts and item.get("why")
    out = done(repo, sha)[1]
    assert "(recommended)" in out and "Why it blocks: M1 cannot be integrated" in out


def test_recording_owner_decides_as_an_answer_does_not_resolve_the_item(tmp_path):
    ts = load_task_step()
    groups = [({"id": "security-9", "options": ["Owner decides"]}, [])]
    add, _, closed, err = ts.record_answers(groups, [], [("D", 1, "a", "", "chat")])
    assert add == [] and closed == [] and err and "no option a" in err[0]  # `Owner decides` is not an option at all
    groups = [({"id": "security-9", "options": ["fix it (recommended)", "accept"]}, [])]
    add, _, closed, err = ts.record_answers(groups, [], [("D", 1, "b", "", "chat")])
    assert err is None and closed and any(r["t"] == "resolve" for r in add)
