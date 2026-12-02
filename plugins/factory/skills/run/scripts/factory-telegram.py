#!/usr/bin/env python3
"""Optional Telegram channel for the factory: notices out, answers in. Stdlib only.

Usage: factory-telegram.py setup | pair | notify | ask | poll | inbox   (see --help per command)
Long-polling getUpdates only: no server, no webhook. Without a token or a pairing every
command except setup and pair prints "TELEGRAM off: <reason>" and exits 0.

Output: one line per fact (message id, off reason, inbox JSON lines).
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://api.telegram.org/bot{token}/{method}"
KEYCHAIN = ("factory-telegram", "bot-token")


def _dir(env, default, *sub):
    base = os.environ.get(env) or os.path.expanduser(default)
    return os.path.join(base, "factory", *sub)


def config_path():
    return os.path.join(_dir("XDG_CONFIG_HOME", "~/.config"), "telegram.json")


def state_dir():
    return _dir("XDG_STATE_HOME", "~/.local/state", "telegram")


def private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def write_private(path, text, append=False):
    private_dir(os.path.dirname(path))
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "a" if append else "w") as f:
        f.write(text)


class Off(Exception):
    pass


class ApiError(Exception):
    def __init__(self, code, description):
        super().__init__(f"{code}: {description}")
        self.code = code


def redact(text, token=None):
    text = str(text)
    if token:
        text = text.replace(token, "<token>")
    return re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot<token>", text)


def get_token():
    for name in (os.environ.get("FACTORY_TELEGRAM_TOKEN_VAR") or "TELEGRAM_API_TOKEN", "TELEGRAM_BOT_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    if shutil.which("security"):
        r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN[0], "-a", KEYCHAIN[1], "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


def api(token, method, params=None, timeout=30):
    """One Bot API call; returns `result` or raises ApiError (token redacted)."""
    req = urllib.request.Request(API.format(token=token, method=method),
                                 data=json.dumps(params or {}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
        except Exception:
            raise ApiError(e.code, redact(e, token)) from None
    except Exception as e:  # URLError text carries the URL, which carries the token
        raise ApiError(0, redact(e, token)) from None
    if not body.get("ok"):
        raise ApiError(body.get("error_code", 0), redact(body.get("description", ""), token))
    return body["result"]


def load_config():
    try:
        with open(config_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def need_paired():
    token = get_token()
    if not token:
        raise Off("no bot token (set TELEGRAM_API_TOKEN or run setup)")
    cfg = load_config()
    if not cfg:
        raise Off("not paired (run pair)")
    return token, cfg


def repo_hash(repo):
    return hashlib.sha256(os.path.abspath(repo).encode()).hexdigest()[:12]


def inbox_path(repo, slug):
    return os.path.join(state_dir(), "inbox", f"{repo_hash(repo)}-{slug}.jsonl")


def label(repo, slug):
    return f"[{os.path.basename(os.path.abspath(repo))}/{slug}]"


def cmd_setup(args):
    token = get_token()
    if not token:
        print("TELEGRAM off: no bot token in the environment (export TELEGRAM_API_TOKEN first)")
        return 1
    if not shutil.which("security"):
        print("setup stores the token in the macOS Keychain only; elsewhere keep it in TELEGRAM_API_TOKEN")
        return 0
    # shortcut: `security -w <value>` puts the token in argv (visible to `ps` for a moment); the
    # prompt form needs a tty. Upgrade if the CLI ever reads the password from stdin.
    r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN[0], "-a", KEYCHAIN[1], "-w", token],
                       capture_output=True, text=True)
    print("token stored in the Keychain" if r.returncode == 0 else "Keychain store failed: " + redact(r.stderr.strip(), token))
    return r.returncode


def cmd_pair(args):
    token = get_token()
    if not token:
        print("TELEGRAM off: no bot token (set TELEGRAM_API_TOKEN or run setup)")
        return 1
    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    me = api(token, "getMe")
    api(token, "deleteWebhook")
    print(f"Send this to the bot: /start {code}")
    print(f"https://t.me/{me.get('username', '')}")
    sys.stdout.flush()
    deadline = time.time() + args.minutes * 60
    offset = None
    while time.time() < deadline:
        params = {"timeout": int(min(25, max(1, deadline - time.time()))), "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        for u in api(token, "getUpdates", params, timeout=params["timeout"] + 10):
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            if m.get("chat", {}).get("type") == "private" and m.get("text") == f"/start {code}" and m.get("from"):
                cfg = {"chat_id": m["chat"]["id"], "user_id": m["from"]["id"],
                       "paired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                write_private(config_path(), json.dumps(cfg))
                write_private(os.path.join(state_dir(), "offset"), str(offset))
                api(token, "sendMessage", {"chat_id": cfg["chat_id"], "text": "Paired. The factory can reach you here."})
                print("paired")
                return 0
    print("pairing timed out; run pair again")
    return 1


def cmd_notify(args):
    token, cfg = need_paired()
    api(token, "sendMessage", {"chat_id": cfg["chat_id"], "text": f"{label(args.repo, args.slug)} {args.text}"})
    return 0


def parse_options(items):
    opts = {}
    for it in items:
        k, sep, v = it.partition("=")
        if not sep or not k:
            raise SystemExit(f"--option needs letter=text, got {it!r}")
        opts[k] = v
    return opts


def cmd_ask(args):
    token, cfg = need_paired()
    opts = parse_options(args.option)
    key = secrets.token_hex(4)
    keyboard = [[{"text": ("★ " if k == args.recommended else "") + f"{k}) {v}", "callback_data": f"q:{key}:{k}"}]
                for k, v in opts.items()]
    text = f"{label(args.repo, args.slug)} {args.id}: {args.question}"
    sent = api(token, "sendMessage", {"chat_id": cfg["chat_id"], "text": text,
                                      "reply_markup": {"inline_keyboard": keyboard}})
    q = {"repo": os.path.abspath(args.repo), "slug": args.slug, "id": args.id, "question": text,
         "options": opts, "message_id": sent["message_id"]}
    write_private(os.path.join(state_dir(), "questions", key + ".json"), json.dumps(q))
    print(sent["message_id"])
    return 0


def load_questions():
    d = os.path.join(state_dir(), "questions")
    out = []
    for n in os.listdir(d) if os.path.isdir(d) else []:
        p = os.path.join(d, n)
        try:
            with open(p) as f:
                out.append((n[:-5], os.path.getmtime(p), json.load(f)))
        except (OSError, ValueError):
            pass
    return sorted(out, key=lambda t: t[1], reverse=True)  # newest first


def record(key, q, letter):
    entry = {"id": q["id"], "option": q["options"][letter], "letter": letter,
             "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "source": "telegram"}
    write_private(inbox_path(q["repo"], q["slug"]), json.dumps(entry) + "\n", append=True)
    try:
        os.remove(os.path.join(state_dir(), "questions", key + ".json"))
    except OSError:
        pass
    return entry


def handle_callback(token, cfg, cb):
    if cb.get("from", {}).get("id") != cfg["user_id"]:
        return
    m = re.fullmatch(r"q:([0-9a-f]+):(\w+)", cb.get("data", ""))
    found = next(((k, q) for k, _, q in load_questions() if m and k == m.group(1)), None)
    if not found or m.group(2) not in found[1]["options"]:
        api(token, "answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Expired"})
        return
    key, q = found
    entry = record(key, q, m.group(2))
    api(token, "answerCallbackQuery", {"callback_query_id": cb["id"]})
    msg = cb.get("message") or {}
    api(token, "editMessageText", {"chat_id": msg.get("chat", {}).get("id", cfg["chat_id"]),
                                   "message_id": msg.get("message_id", q["message_id"]),
                                   "text": f"{q['question']}\n✔ {entry['option']}"})


def handle_text(token, cfg, msg):
    if msg.get("from", {}).get("id") != cfg["user_id"] or msg.get("chat", {}).get("id") != cfg["chat_id"]:
        return
    text = (msg.get("text") or "").strip()
    qs = load_questions()
    m = re.fullmatch(r"(\S+?)\s*=\s*(\w+)", text)
    reply_to = (msg.get("reply_to_message") or {}).get("message_id")
    if m:
        found = next(((k, q) for k, _, q in qs if q["id"].lower() == m.group(1).lower()), None)
        letter = m.group(2)
    elif reply_to and re.fullmatch(r"\w+", text):
        found = next(((k, q) for k, _, q in qs if q["message_id"] == reply_to), None)
        letter = text
    else:
        return
    if found and letter in found[1]["options"]:
        entry = record(found[0], found[1], letter)
        api(token, "editMessageText", {"chat_id": cfg["chat_id"], "message_id": found[1]["message_id"],
                                       "text": f"{found[1]['question']}\n✔ {entry['option']}"})


def cmd_poll(args):
    token, cfg = need_paired()
    sd = private_dir(state_dir())
    lock = os.open(os.path.join(sd, "poll.lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock)
        print("another run is polling")
        return 0
    offset_file = os.path.join(sd, "offset")
    try:
        with open(offset_file) as f:
            offset = int(f.read())
    except (OSError, ValueError):
        offset = None
    deadline = time.time() + args.seconds
    try:
        while True:
            wait = int(min(25, max(0, deadline - time.time())))
            params = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            for u in api(token, "getUpdates", params, timeout=wait + 10):
                offset = u["update_id"] + 1
                if u.get("callback_query"):
                    handle_callback(token, cfg, u["callback_query"])
                elif u.get("message"):
                    handle_text(token, cfg, u["message"])
                write_private(offset_file, str(offset))
            if time.time() >= deadline:
                return 0
    except ApiError as e:
        if e.code == 409:
            print("TELEGRAM poll: 409 conflict (another poller or a webhook holds this bot); nothing polled")
            return 0
        raise
    finally:
        os.close(lock)


def cmd_inbox(args):
    path = inbox_path(args.repo, args.slug)
    taken = f"{path}.{secrets.token_hex(4)}.taken"
    try:
        os.rename(path, taken)
    except OSError:
        return 0
    with open(taken) as f:
        sys.stdout.write(f.read())
    os.remove(taken)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").set_defaults(fn=cmd_setup)
    pp = sub.add_parser("pair")
    pp.add_argument("--minutes", type=int, default=10)
    pp.set_defaults(fn=cmd_pair)
    for name, fn in (("notify", cmd_notify), ("ask", cmd_ask), ("inbox", cmd_inbox)):
        s = sub.add_parser(name)
        s.add_argument("--repo", required=True)
        s.add_argument("--slug", required=True)
        s.set_defaults(fn=fn)
        if name == "notify":
            s.add_argument("--text", required=True)
        if name == "ask":
            s.add_argument("--id", required=True)
            s.add_argument("--question", required=True)
            s.add_argument("--option", action="append", required=True)
            s.add_argument("--recommended")
    po = sub.add_parser("poll")
    po.add_argument("--seconds", type=int, default=0)
    po.set_defaults(fn=cmd_poll)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except Off as e:
        print(f"TELEGRAM off: {e}")
        return 0
    except ApiError as e:
        print(f"TELEGRAM error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
