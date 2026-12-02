import fcntl
import importlib.util
import json
import os
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("ft", Path(__file__).parent / "factory-telegram.py")
ft = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ft)

TOKEN = "123456:FAKE-token_value"
CFG = {"chat_id": 10, "user_id": 20, "paired_at": "x"}


def fake(calls, method, params):
    calls.append((method, params))
    if fake.error and method == "getUpdates" and not fake.updates:
        raise fake.error
    if method == "getMe":
        return {"username": "fac_bot"}
    if method == "sendMessage":
        return {"message_id": 77}
    if method == "getUpdates":
        out, fake.updates = fake.updates, []
        return out
    return True


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ("TELEGRAM_API_TOKEN", "TELEGRAM_BOT_TOKEN", "FACTORY_TELEGRAM_TOKEN_VAR", "FACTORY_TELEGRAM", "FACTORY_TELEGRAM_LOG"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(ft.shutil, "which", lambda n: None)
    calls = []
    monkeypatch.setattr(ft, "api", lambda token, method, params=None, timeout=30: fake(calls, method, params))
    fake.updates = []
    fake.error = None
    return calls


def pair_config():
    ft.write_private(ft.config_path(), json.dumps(CFG))


def ask(tmp_path):
    return ft.main(["ask", "--repo", str(tmp_path), "--slug", "s", "--id", "D1", "--question", "Q?",
                    "--option", "a=Yes", "--option", "b=No", "--recommended", "a"])


def inbox(tmp_path, capsys):
    capsys.readouterr()
    ft.main(["inbox", "--repo", str(tmp_path), "--slug", "s"])
    return [json.loads(x) for x in capsys.readouterr().out.splitlines()]


def cb(user, data, uid=1):
    return {"update_id": uid, "callback_query": {"id": "c1", "from": {"id": user}, "data": data,
                                                  "message": {"message_id": 77, "chat": {"id": 10}}}}


def txt(user, text, uid=1, reply=None, chat=10, kind="private"):
    m = {"from": {"id": user}, "chat": {"id": chat, "type": kind}, "text": text}
    if reply:
        m["reply_to_message"] = {"message_id": reply}
    return {"update_id": uid, "message": m}


def test_token_order_and_redaction(env, monkeypatch):
    assert ft.get_token() is None
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "second")
    assert ft.get_token() == "second"
    monkeypatch.setenv("TELEGRAM_API_TOKEN", "first")
    assert ft.get_token() == "first"
    monkeypatch.setenv("FACTORY_TELEGRAM_TOKEN_VAR", "MY_VAR")
    monkeypatch.setenv("MY_VAR", "custom")
    assert ft.get_token() == "custom"
    out = ft.redact(f"fail https://api.telegram.org/bot{TOKEN}/getMe", TOKEN)
    assert "FAKE" not in out and "123456" not in out


def test_keychain_is_last(env, monkeypatch):
    monkeypatch.setattr(ft.shutil, "which", lambda n: "/usr/bin/security")
    seen = []
    monkeypatch.setattr(ft.subprocess, "run",
                        lambda cmd, **k: seen.append(cmd) or type("R", (), {"returncode": 0, "stdout": "kc\n"})())
    assert ft.get_token() == "kc"
    assert seen[0][:3] == ["security", "find-generic-password", "-s"]


def test_off_without_token_or_pairing(env, monkeypatch, capsys):
    assert ft.main(["notify", "--repo", "r", "--slug", "s", "--text", "t"]) == 0
    assert "TELEGRAM off: no bot token" in capsys.readouterr().out
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    assert ft.main(["poll"]) == 0
    assert "TELEGRAM off: not paired" in capsys.readouterr().out
    assert env == []


def test_pair_accepts_only_the_right_code(env, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    monkeypatch.setattr(ft.secrets, "choice", lambda s: "A")
    fake.updates = [txt(5, "/start ZZZZZZ", 1),
                    txt(7, "/start AAAAAA", 2, chat=8, kind="group"),
                    txt(30, "/start AAAAAA", 3, chat=31)]
    assert ft.main(["pair", "--minutes", "1"]) == 0
    cfg = json.load(open(ft.config_path()))
    assert cfg["user_id"] == 30 and cfg["chat_id"] == 31
    assert oct(os.stat(ft.config_path()).st_mode & 0o777) == "0o600"
    assert "/start AAAAAA" in capsys.readouterr().out


def test_pair_wrong_code_does_not_pair(env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    fake.updates = [txt(5, "/start WRONG1", 1)]
    t = iter([0, 0, 1000])
    monkeypatch.setattr(ft.time, "time", lambda: next(t, 1000))
    assert ft.main(["pair", "--minutes", "1"]) == 1
    assert not os.path.exists(ft.config_path())


def test_callback_edits_and_writes_inbox(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ask(tmp_path)
    kb = env[-1][1]["reply_markup"]["inline_keyboard"]
    assert kb[0][0]["text"].startswith("★")
    assert all(len(b[0]["callback_data"].encode()) <= 64 for b in kb)
    data = kb[0][0]["callback_data"]
    fake.updates = [cb(99, data, 1), cb(20, data, 2)]  # foreign user first
    assert ft.main(["poll"]) == 0
    edits = [c for c in env if c[0] == "editMessageText"]
    assert len(edits) == 1 and "✔ Yes" in edits[0][1]["text"]
    lines = inbox(tmp_path, capsys)
    assert len(lines) == 1 and lines[0]["id"] == "D1" and lines[0]["letter"] == "a" and lines[0]["source"] == "telegram"
    assert inbox(tmp_path, capsys) == []  # consumed once


def test_text_reply_forms(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ask(tmp_path)
    fake.updates = [txt(99, "D1=a", 1), txt(20, "D1=b", 2)]
    ft.main(["poll"])
    assert [x["letter"] for x in inbox(tmp_path, capsys)] == ["b"]
    ask(tmp_path)
    fake.updates = [txt(20, "a", 3, reply=77)]
    ft.main(["poll"])
    assert [x["letter"] for x in inbox(tmp_path, capsys)] == ["a"]


def test_lock_held_exits_zero(env, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    fd = os.open(os.path.join(ft.private_dir(ft.state_dir()), "poll.lock"), os.O_WRONLY | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    assert ft.main(["poll"]) == 0
    assert "another run is polling" in capsys.readouterr().out
    assert not any(c[0] == "getUpdates" for c in env)
    os.close(fd)


def test_409_exits_zero(env, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    fake.error = ft.ApiError(409, "Conflict")
    assert ft.main(["poll"]) == 0
    assert "409" in capsys.readouterr().out


def test_setup_stores_keychain_and_rc_without_printing_the_token(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setattr(ft.getpass, "getpass", lambda prompt="": TOKEN)
    monkeypatch.setattr(ft.shutil, "which", lambda n: "/usr/bin/security")
    stored = []
    monkeypatch.setattr(ft, "keychain_store", lambda t: stored.append(t) or (True, ""))
    (tmp_path / ".zshrc").write_text("# mine\n")
    os.chmod(tmp_path / ".zshrc", 0o640)
    assert ft.main(["setup", "--shell-rc"]) == 0
    io = capsys.readouterr()
    assert TOKEN not in io.out + io.err and "token stored in macOS Keychain" in io.out
    assert stored == [TOKEN]
    assert f"export TELEGRAM_API_TOKEN='{TOKEN}'" in (tmp_path / ".zshrc").read_text()
    assert oct(os.stat(tmp_path / ".zshrc").st_mode & 0o777) == "0o640"
    ft.main(["setup", "--shell-rc"])  # second run adds no second line
    assert (tmp_path / ".zshrc").read_text().count("TELEGRAM_API_TOKEN") == 1


def test_setup_fish_and_bad_token(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SHELL", "/usr/bin/fish")
    monkeypatch.setattr(ft.getpass, "getpass", lambda prompt="": TOKEN)
    assert ft.main(["setup", "--shell-rc"]) == 0
    assert f"set -gx TELEGRAM_API_TOKEN '{TOKEN}'" in (tmp_path / ".config/fish/config.fish").read_text()
    monkeypatch.setattr(ft, "api", lambda *a, **k: (_ for _ in ()).throw(ft.ApiError(401, "Unauthorized")))
    assert ft.main(["setup"]) == 1
    assert TOKEN not in capsys.readouterr().out


def test_message_context_and_escaping(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ft.main(["ask", "--repo", str(tmp_path / "my<repo>"), "--slug", "s", "--id", "D1", "--milestone", "M2/T3",
             "--session", "abcdef123456", "--question", "Use <b>x</b> & y?", "--why", "Because <i>.",
             "--option", "a=Yes|Fast & cheap", "--option", "b=No|Slow", "--recommended", "a"])
    method, p = env[-1]
    t = p["text"]
    assert p["parse_mode"] == "HTML"
    assert "my&lt;repo&gt;" in t and "M2/T3" in t and "<code>abcdef12</code>" in t
    assert "Use &lt;b&gt;x&lt;/b&gt; &amp; y?" in t and "Why it matters:" in t
    assert "\u2605 <b>a)</b> Yes \u2014 Fast &amp; cheap" in t and "first answer wins" in t
    assert [len(r) for r in p["reply_markup"]["inline_keyboard"]] == [1, 1]  # one per row, no Details


def test_long_question_is_truncated_with_details_button(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    long = "<&>" * 3000
    ft.main(["ask", "--repo", str(tmp_path), "--slug", "s", "--id", "D1", "--question", long,
             "--option", "a=Yes", "--option", "b=No"])
    p = env[-1][1]
    assert len(p["text"]) <= ft.LIMIT - ft.RESERVE
    details = p["reply_markup"]["inline_keyboard"][-1][0]
    assert details["text"] == "Details" and len(details["callback_data"].encode()) <= 64
    fake.updates = [cb(20, details["callback_data"], 1)]
    before = len(env)
    ft.main(["poll"])
    sent = [c[1]["text"] for c in env[before:] if c[0] == "sendMessage"]
    assert sum(len(x) for x in sent) >= len(long) and all(len(x) <= 4096 for x in sent)


def test_answer_removes_the_keyboard(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ask(tmp_path)
    data = env[-1][1]["reply_markup"]["inline_keyboard"][1][0]["callback_data"]
    fake.updates = [cb(20, data, 1)]
    ft.main(["poll"])
    edit = [c for c in env if c[0] == "editMessageText"][0][1]
    assert edit["reply_markup"] == {"inline_keyboard": []} and "\u2714 No" in edit["text"]


def test_status_command_lists_open_questions_and_last_notice(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ft.main(["notify", "--repo", str(tmp_path), "--slug", "s", "--text", "M1 shipped"])
    ask(tmp_path)
    fake.updates = [txt(99, "/status", 1), txt(20, "/status", 2), txt(20, "/help", 3)]
    ft.main(["poll"])
    replies = [c[1]["text"] for c in env if c[0] == "sendMessage" and "reply_markup" not in c[1] and "parse_mode" not in c[1]]
    assert len(replies) == 2  # foreign user got nothing
    assert "Open questions: 1" in replies[0] and "D1: Q?" in replies[0] and "M1 shipped" in replies[0]
    assert "/status" in replies[1]


def test_serve_loops_until_409_and_respects_the_lock(env, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    fake.updates = [txt(20, "/help", 1)]
    fake.error = ft.ApiError(409, "Conflict")
    assert ft.main(["serve"]) == 0
    assert any(c[0] == "sendMessage" for c in env) and "409" in capsys.readouterr().out
    fd = os.open(os.path.join(ft.state_dir(), "poll.lock"), os.O_WRONLY | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    assert ft.main(["serve"]) == 0
    assert "another run is polling" in capsys.readouterr().out
    os.close(fd)


def test_test_command_sends_a_sample_question(env, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    assert ft.main(["test"]) == 0
    assert env[-1][0] == "sendMessage" and len(env[-1][1]["reply_markup"]["inline_keyboard"]) == 2


class Tty:
    def isatty(self):
        return True


def chat_api(monkeypatch):
    orig = ft.api

    def api(token, method, params=None, timeout=30):
        if method == "getChat":
            if params["chat_id"] == 5:
                raise ft.ApiError(400, "chat not found")
            return {"id": 42, "type": "private", "first_name": "Ada", "username": "ada"}
        return orig(token, method, params, timeout)
    monkeypatch.setattr(ft, "api", api)


def test_pair_with_chat_id(env, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    chat_api(monkeypatch)
    monkeypatch.setattr(ft.sys, "stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": answers.pop(0))
    answers = []
    assert ft.main(["pair", "--chat-id", "5"]) == 1
    assert "send any message to the bot first" in capsys.readouterr().out
    assert not os.path.exists(ft.config_path())
    answers[:] = ["y"]
    assert ft.main(["pair", "--chat-id", "42"]) == 0
    cfg = json.load(open(ft.config_path()))
    assert cfg["user_id"] == 42 and cfg["chat_id"] == 42
    assert {c[0] for c in env} >= {"setMyCommands", "sendMessage"}


def test_pair_chat_id_refuses_without_tty_and_on_no(env, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    chat_api(monkeypatch)
    assert ft.main(["pair", "--chat-id", "42"]) == 1  # pytest stdin is not a tty
    assert "interactive terminal" in capsys.readouterr().out
    monkeypatch.setattr(ft.sys, "stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    assert ft.main(["pair", "--chat-id", "42"]) == 1
    assert "not paired" in capsys.readouterr().out
    assert not os.path.exists(ft.config_path())
    assert not any(c[0] == "sendMessage" for c in env)


def test_pair_chat_id_prompt_strips_control_and_bidi(env, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    orig = ft.api

    def api(token, method, params=None, timeout=30):
        if method == "getChat":
            return {"id": 42, "type": "private", "first_name": "Ev\x1b[2Kil\u202e", "username": "x\u200by" + "z" * 80}
        return orig(token, method, params, timeout)
    monkeypatch.setattr(ft, "api", api)
    monkeypatch.setattr(ft.sys, "stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    ft.main(["pair", "--chat-id", "42"])
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u202e" not in out and "\u200b" not in out
    assert "Found: Ev[2Kil (@xy" in out and "Chat id: 42" in out and "z" * 41 not in out


def close_args(tmp_path, answer="No", source="chat"):
    return ["close", "--repo", str(tmp_path), "--slug", "s", "--id", "D1", "--answer", answer, "--source", source]


def test_close_edits_message_and_removes_keyboard(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ask(tmp_path)
    assert ft.main(close_args(tmp_path)) == 0
    edit = [c for c in env if c[0] == "editMessageText"][0][1]
    assert edit["reply_markup"] == {"inline_keyboard": []} and "\u2714 No (answered in chat)" in edit["text"]
    n = len(env)
    assert ft.main(close_args(tmp_path)) == 0  # already closed: nothing more
    assert len(env) == n


def test_late_tap_and_late_text_after_close_are_refused(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ask(tmp_path)
    data = env[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    ft.main(close_args(tmp_path, "No", "plannotator"))
    fake.updates = [cb(20, data, 1), txt(20, "D1=a", 2)]
    ft.main(["poll"])
    answers = [c[1].get("text") for c in env if c[0] == "answerCallbackQuery"]
    assert answers == ["already answered: No"]
    assert any(c[0] == "sendMessage" and c[1]["text"] == "already answered: No" for c in env)
    assert inbox(tmp_path, capsys) == []


def test_double_tap_second_is_refused(env, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    ask(tmp_path)
    kb = env[-1][1]["reply_markup"]["inline_keyboard"]
    fake.updates = [cb(20, kb[0][0]["callback_data"], 1), cb(20, kb[1][0]["callback_data"], 2)]
    ft.main(["poll"])
    assert [x["letter"] for x in inbox(tmp_path, capsys)] == ["a"]
    assert [c[1].get("text") for c in env if c[0] == "answerCallbackQuery"][-1] == "already answered: Yes"


def test_close_when_off_and_tombstone_pruning(env, monkeypatch, tmp_path):
    assert ft.main(close_args(tmp_path)) == 0  # no token: no-op
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    assert ft.main(close_args(tmp_path)) == 0  # no such question
    ask(tmp_path)
    ft.main(close_args(tmp_path))
    f = next(Path(ft.state_dir(), "questions").iterdir())
    old = ft.time.time() - 31 * 86400
    os.utime(f, (old, old))
    ft.main(["poll"])
    assert not f.exists()


def test_enable_writes_the_run_marker_only_when_paired(env, tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    assert ft.main(["enable", "--repo", str(tmp_path)]) == 0
    assert not (tmp_path / ".factory" / "state" / "telegram-on").exists()  # not paired
    pair_config()
    assert ft.main(["enable", "--repo", str(tmp_path)]) == 0
    assert (tmp_path / ".factory" / "state" / "telegram-on").is_file()


def test_factory_telegram_off_does_nothing_and_logs_the_call(env, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    monkeypatch.setenv("FACTORY_TELEGRAM", "off")
    monkeypatch.setenv("FACTORY_TELEGRAM_LOG", str(tmp_path / "log"))
    assert ask(tmp_path) == 0 and env == []  # no API call at all
    assert "TELEGRAM off" in capsys.readouterr().out
    assert json.loads((tmp_path / "log").read_text())["off"] is True


def test_enable_from_a_worktree_writes_the_marker_in_the_main_checkout(env, tmp_path, monkeypatch):
    import subprocess
    monkeypatch.setenv("TELEGRAM_API_TOKEN", TOKEN)
    pair_config()
    main, wt = tmp_path / "main", tmp_path / "wt"
    main.mkdir()
    g = ["git", "-C", str(main), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*g, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*g, "commit", "-q", "--allow-empty", "-m", "i"], check=True)
    subprocess.run([*g, "worktree", "add", "-q", "-b", "side", str(wt)], check=True)
    assert ft.main(["enable", "--repo", str(wt)]) == 0
    assert (main.resolve() / ".factory" / "state" / "telegram-on").is_file() and not (wt / ".factory").exists()
