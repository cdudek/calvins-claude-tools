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
    if fake.error and method == "getUpdates":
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
    for k in ("TELEGRAM_API_TOKEN", "TELEGRAM_BOT_TOKEN", "FACTORY_TELEGRAM_TOKEN_VAR"):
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
