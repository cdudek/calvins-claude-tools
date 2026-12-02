"""1.0.0: NOTICE lines reach Telegram, owner questions are on every surface, the first answer wins. A fake factory-telegram.py (FACTORY_TELEGRAM_SCRIPT) stands in for the bot: no network."""
import json
import os

import test_task_step as T
from test_waits import held_repo
from test_task_step import P, SLUG, git, ledger_recs, milestone_repo, ok, pw, report, step, two_ms_plan

FAKE = '''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write(json.dumps(a) + "\\n")
if os.environ.get("FAKE_MODE") == "off":
    print("TELEGRAM off: not paired")
elif os.environ.get("FAKE_MODE") == "fail":
    print("secret-token-123", file=sys.stderr)
    sys.exit(1)
elif a[0] == "ask":
    print(42)
elif a[0] == "inbox" and os.path.exists(os.environ["FAKE_INBOX"]):
    print(open(os.environ["FAKE_INBOX"]).read(), end="")
    os.remove(os.environ["FAKE_INBOX"])
'''


def fake(tmp_path, mode=None):
    script = tmp_path / "fake-telegram.py"
    script.write_text(FAKE)
    marker = tmp_path / "repo" / ".factory" / "state" / "telegram-on"  # what `factory-telegram.py enable` writes at kickoff
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    env = {**os.environ, "FACTORY_TELEGRAM_SCRIPT": str(script), "FAKE_LOG": str(tmp_path / "log"), "FAKE_INBOX": str(tmp_path / "inbox")}
    if mode:
        env["FAKE_MODE"] = mode
    return env


def calls(tmp_path, cmd=None):
    try:
        rows = [json.loads(x) for x in (tmp_path / "log").read_text().splitlines()]
    except OSError:
        return []
    return [r for r in rows if not cmd or r[0] == cmd]


def tap(tmp_path, iid, letter, option="x"):
    with open(tmp_path / "inbox", "a") as f:
        f.write(json.dumps({"id": iid, "option": option, "letter": letter, "source": "telegram"}) + "\n")


def question_repo(tmp_path, n=1):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    for k in range(1, n + 1):
        pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", f"req-{k}", "--options", "a one|b two", "--what", f"accept the High risk {k}")
    return repo, sha


def done(repo, sha, env, *extra):
    return step(repo, "done", P, "--approved", sha, *extra, env=env)


def test_a_notice_is_pushed_to_telegram_and_a_failing_channel_changes_nothing(tmp_path):
    for mode in (None, "fail", "off"):
        repo, sha = held_repo(tmp_path / (mode or "on"))  # nothing can run but a wait: a NOTICE once the wait is old enough
        env = fake(tmp_path / (mode or "on"), mode)
        env["FACTORY_NOTICE_AFTER"] = "-1"
        code, out = done(repo, sha, env)
        assert code == 1 and "NOTICE waiting" in out and "NEXT: WAIT" in out and "secret-token" not in out, out
    sent = calls(tmp_path / "on", "notify")
    assert len(sent) == 1 and sent[0][sent[0].index("--slug") + 1] == SLUG and sent[0][sent[0].index("--text") + 1].startswith("waiting")
    assert calls(tmp_path / "fail", "notify") and calls(tmp_path / "off", "notify")


def test_without_the_channel_everything_behaves_as_before(tmp_path):
    repo, sha = question_repo(tmp_path)
    env = {**os.environ, "FACTORY_TELEGRAM_SCRIPT": str(tmp_path / "missing.py")}
    code, out = done(repo, sha, env)
    assert "QUESTION D1" in out and "Traceback" not in out, out
    assert done(repo, sha, env)[0] == code


def test_a_question_is_shown_in_the_chat_and_posted_once(tmp_path):
    repo, sha = question_repo(tmp_path)
    env = fake(tmp_path)
    out = done(repo, sha, env)[1]
    assert "QUESTION D1 (requirement-1): accept the High risk 1" in out and "a) a one" in out and "b) b two" in out and "Answer with D1=b" in out and "keeps working" in out, out
    ask = calls(tmp_path, "ask")
    assert len(ask) == 1 and ask[0][ask[0].index("--id") + 1] == "requirement-1" and "a=a one" in ask[0] and "b=b two" in ask[0] and "--recommended" not in ask[0]
    out = done(repo, sha, env)[1]
    assert "QUESTION D1" not in out and len(calls(tmp_path, "ask")) == 1  # once, not on every call
    assert not [r for r in ledger_recs(repo) if r["t"] == "answer"]


def test_an_off_channel_is_asked_again_once_it_is_on(tmp_path):
    repo, sha = question_repo(tmp_path)
    done(repo, sha, fake(tmp_path, "off"))
    assert len(calls(tmp_path, "ask")) == 1
    out = done(repo, sha, fake(tmp_path))[1]
    assert len(calls(tmp_path, "ask")) == 2 and "QUESTION D1" not in out  # shown in the chat before; now also in Telegram
    done(repo, sha, fake(tmp_path))
    assert len(calls(tmp_path, "ask")) == 2


def test_items_md_posts_the_question_too(tmp_path):
    repo, sha = question_repo(tmp_path)
    env = fake(tmp_path)
    out = step(repo, "items", P, "--approved", sha, "--md", "--out", str(tmp_path / "sheet.md"), env=env)[1]
    assert "QUESTION D1" in out and "SHEET " in out and len(calls(tmp_path, "ask")) == 1


def test_a_telegram_answer_is_recorded_by_done_and_closed_on_the_other_surfaces(tmp_path):
    repo, sha = question_repo(tmp_path, 2)
    env = fake(tmp_path)
    done(repo, sha, env)
    tap(tmp_path, "requirement-1", "b", "b two")
    out = done(repo, sha, env)[1]
    recs = ledger_recs(repo)
    ans = [r for r in recs if r["t"] == "answer"]
    assert len(ans) == 1 and ans[0]["item"] == "requirement-1" and ans[0]["option"] == "b two" and ans[0]["source"] == "telegram", ans
    assert any(r["t"] == "resolve" and r["id"] == "requirement-1" and "Telegram" in r["evidence"] for r in recs)
    assert "D1 answered from Telegram: b" in out, out
    close = calls(tmp_path, "close")
    assert len(close) == 1 and close[0][close[0].index("--id") + 1] == "requirement-1" and close[0][close[0].index("--source") + 1] == "telegram"


def test_the_first_answer_wins_a_later_chat_answer_is_ignored_with_a_note(tmp_path):
    repo, sha = question_repo(tmp_path)
    env = fake(tmp_path)
    done(repo, sha, env)
    tap(tmp_path, "requirement-1", "a", "a one")
    code, out = step(repo, "answers", P, "--approved", sha, "--choose", "D1=b", env=env)
    ans = [r for r in ledger_recs(repo) if r["t"] == "answer"]
    assert code == 0 and len(ans) == 1 and ans[0]["letter"] == "a" and ans[0]["source"] == "telegram", (out, ans)
    assert "NOTE D1 (requirement-1) was answered first from telegram; the chat answer is ignored" in out and "D1 answered from Telegram: a" in out, out


def test_a_chat_answer_closes_the_telegram_message_and_a_stale_tap_is_dropped(tmp_path):
    repo, sha = question_repo(tmp_path)
    env = fake(tmp_path)
    done(repo, sha, env)
    code, out = step(repo, "answers", P, "--approved", sha, "--choose", "D1=b", env=env)
    close = calls(tmp_path, "close")
    assert code == 0 and close and close[-1][close[-1].index("--answer") + 1] == "b two" and close[-1][close[-1].index("--source") + 1] == "chat"
    assert "answered from Telegram" not in out
    tap(tmp_path, "requirement-1", "a", "a one")  # tapped after the chat answer won
    out = done(repo, sha, env)[1]
    assert "NOTE the Telegram answer a for requirement-1 is ignored" in out, out
    assert len([r for r in ledger_recs(repo) if r["t"] == "answer"]) == 1


def test_a_run_without_the_kickoff_marker_never_calls_the_script(tmp_path):
    repo, sha = question_repo(tmp_path)
    env = fake(tmp_path)
    (repo / ".factory" / "state" / "telegram-on").unlink()
    out = done(repo, sha, env)[1]
    assert "QUESTION D1" in out and calls(tmp_path) == [], calls(tmp_path)


def test_a_question_with_one_option_is_a_plain_notice_not_a_question(tmp_path):
    repo, sha = milestone_repo(tmp_path, two_ms_plan())
    pw(repo, sha, "open", "--kind", "requirement", "--M", "M1", "--req", "req-1", "--options", "Owner decides", "--what", "req-1 fails")
    env = fake(tmp_path)
    out = done(repo, sha, env)[1]
    assert "NOTICE D1 (requirement-1): req-1 fails" in out and "QUESTION" not in out and "a) " not in out, out
    assert not calls(tmp_path, "ask") and len(calls(tmp_path, "notify")) == 1
    done(repo, sha, env)
    assert len(calls(tmp_path, "notify")) == 1  # once
