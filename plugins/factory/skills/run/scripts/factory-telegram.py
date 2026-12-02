#!/usr/bin/env python3
"""Optional Telegram channel for the factory: notices out, answers in. Stdlib only.

Usage: factory-telegram.py setup | pair | test | notify | ask | poll | serve | close | inbox   (see --help per command)
Long-polling getUpdates only: no server, no webhook. Without a token or a pairing every
command except setup and pair prints "TELEGRAM off: <reason>" and exits 0.

Output: one line per fact (message id, off reason, inbox JSON lines).
"""
import argparse
import fcntl
import getpass
import hashlib
import html
import json
import os
import pty
import re
import secrets
import select
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://api.telegram.org/bot{token}/{method}"
KEYCHAIN = ("factory-telegram", "bot-token")
LIMIT = 4096
RESERVE = 200  # room for the answer line added on edit
COMMANDS = [{"command": "status", "description": "Open questions and last notice per run"},
            {"command": "help", "description": "What this bot does"}]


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


def safe_name(text, cap=40):
    """Remote text for the terminal: no control, bidi or zero-width characters, capped."""
    bad = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
    return bad.sub("", str(text))[:cap]


def get_token(use_env=True):
    """use_env=False: Keychain only, what a launchd service sees (no shell rc variables)."""
    for name in (os.environ.get("FACTORY_TELEGRAM_TOKEN_VAR") or "TELEGRAM_API_TOKEN", "TELEGRAM_BOT_TOKEN"):
        if use_env and os.environ.get(name):
            return os.environ[name]
    if shutil.which("security"):
        r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN[0], "-a", KEYCHAIN[1], "-w"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    return None


def api(token, method, params=None, timeout=30):
    """One Bot API call; returns `result` or raises ApiError (token redacted)."""
    if os.environ.get("FACTORY_TELEGRAM", "").lower() == "off":
        raise Off("FACTORY_TELEGRAM=off")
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


RC = {"zsh": ".zshrc", "bash": ".bashrc", "fish": ".config/fish/config.fish"}
TOKEN_VAR = "TELEGRAM_API_TOKEN"


def add_to_rc(token):
    """Append the export to the rc file of $SHELL unless a line for the variable exists. Returns a note."""
    shell = os.path.basename(os.environ.get("SHELL", ""))
    if shell not in RC:
        return None, f"no rc file known for shell {shell or '?'}"
    path = os.path.join(os.path.expanduser("~"), RC[shell])
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        text = ""
    if re.search(rf"^\s*(export\s+)?{TOKEN_VAR}=|^\s*set\s+(-\w+\s+)*{TOKEN_VAR}\b", text, re.M):
        return None, f"{path} already sets {TOKEN_VAR}; left alone"
    line = f"set -gx {TOKEN_VAR} '{token}'" if shell == "fish" else f"export {TOKEN_VAR}='{token}'"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:  # mode of an existing file is kept
        f.write(("\n" if text and not text.endswith("\n") else "") + line + "\n")
    return path, None


def keychain_store(token, service=KEYCHAIN[0], account=KEYCHAIN[1]):
    """Store via `security ... -w` prompt mode: the token goes through a pty, never argv. Returns (ok, error)."""
    base = ["security", "add-generic-password", "-U", "-s", service, "-a", account]
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp("security", base + ["-w"])
    sent, end = 0, time.time() + 10  # bounded: a stuck prompt must not hang setup
    try:
        while time.time() < end:
            if not select.select([fd], [], [], 1)[0]:
                continue
            raw = os.read(fd, 1024)
            if not raw:
                break
            chunk = raw.decode(errors="replace").lower()
            if "password" in chunk and sent < 2:  # prompt, then retype
                os.write(fd, (token + "\n").encode())
                sent += 1
    except OSError:
        pass
    try:
        os.kill(pid, 9)
    except OSError:
        pass
    os.waitpid(pid, 0)
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                       capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip() == token:
        return True, ""
    # shortcut: the pty route failed on this system; argv exposes the token to `ps` for a moment.
    r = subprocess.run(base + ["-w", token], capture_output=True, text=True)
    return r.returncode == 0, r.stderr.strip()


def cmd_setup(args):
    token = getpass.getpass("Telegram bot token (hidden): ").strip()
    if not token:
        print("no token entered")
        return 1
    try:
        me = api(token, "getMe")
    except ApiError as e:
        print(f"token check failed: {safe_name(e, 300)}")
        return 1
    places, notes = [], []
    if shutil.which("security"):
        ok, err = keychain_store(token)
        if ok:
            places.append("macOS Keychain")
        else:
            notes.append("Keychain store failed: " + redact(err, token))
    want_rc = args.shell_rc
    if not want_rc and sys.stdin.isatty():
        want_rc = input("Also add an export line to your shell rc file? [y/N] ").strip().lower() == "y"
    if want_rc:
        path, note = add_to_rc(token)
        if path:
            places.append(path)
        if note:
            notes.append(note)
    print(f"bot @{safe_name(me.get('username', '?'))} ok; token stored in " + (", ".join(places) or "nowhere (use --shell-rc or run on macOS)"))
    for n in notes:
        print(n)
    return 0 if places else 1


def save_pairing(token, chat_id, user_id, offset=None):
    cfg = {"chat_id": chat_id, "user_id": user_id, "paired_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    write_private(config_path(), json.dumps(cfg))
    if offset is not None:
        write_private(os.path.join(state_dir(), "offset"), str(offset))
    api(token, "setMyCommands", {"commands": COMMANDS})
    api(token, "sendMessage", {"chat_id": chat_id, "text": "Paired. The factory can reach you here."})
    print("paired")


def pair_direct(token, chat_id):
    if not sys.stdin.isatty():
        print("pair --chat-id needs an interactive terminal to confirm the person; use the code flow (pair) instead")
        return 1
    try:
        chat = api(token, "getChat", {"chat_id": chat_id})
    except ApiError:
        print("send any message to the bot first, then run this again")
        return 1
    if chat.get("type") != "private":
        print("that id is not a private chat; pair with a private chat id")
        return 1
    who = safe_name(" ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)) or "?"
    if chat.get("username"):
        who += f" (@{safe_name(chat['username'])})"
    print(f"Found: {who}")
    print(f"Chat id: {int(chat['id'])}")
    if input("Pair with this person? [y/N] ").strip().lower() != "y":
        print("not paired")
        return 1
    save_pairing(token, chat["id"], chat["id"])  # in a private chat the user id equals the chat id
    return 0


def cmd_pair(args):
    token = get_token()
    if not token:
        print("TELEGRAM off: no bot token (set TELEGRAM_API_TOKEN or run setup)")
        return 1
    if args.chat_id:
        return pair_direct(token, args.chat_id)
    code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
    me = api(token, "getMe")
    api(token, "deleteWebhook")
    print(f"Send this to the bot: /start {code}")
    print(f"https://t.me/{safe_name(me.get('username', ''))}")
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
                save_pairing(token, m["chat"]["id"], m["from"]["id"], offset)
                return 0
    print("pairing timed out; run pair again")
    return 1


esc = html.escape


def header(args):
    parts = [f"\U0001F3ED <b>{esc(os.path.basename(os.path.abspath(args.repo)))}</b>", esc(args.slug)]
    for v in (getattr(args, "milestone", None),):
        if v:
            parts.append(esc(v))
    if getattr(args, "session", None):
        parts.append(f"<code>{esc(args.session[:8])}</code>")
    return " \u00b7 ".join(parts)


def run_key(repo, slug):
    return f"{repo_hash(repo)}-{slug}"


def cmd_notify(args):
    token, cfg = need_paired()
    text = header(args) + "\n" + esc(args.text)
    api(token, "sendMessage", {"chat_id": cfg["chat_id"], "text": text[:LIMIT], "parse_mode": "HTML"})
    write_private(os.path.join(state_dir(), "notices", run_key(args.repo, args.slug) + ".json"),
                  json.dumps({"repo": os.path.abspath(args.repo), "slug": args.slug, "text": args.text,
                              "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
    return 0


def parse_options(items):
    """--option 'a=text|consequence' -> {letter: (text, consequence)}"""
    opts = {}
    for it in items:
        k, sep, v = it.partition("=")
        if not sep or not k:
            raise SystemExit(f"--option needs letter=text[|consequence], got {it!r}")
        text, _, cons = v.partition("|")
        opts[k] = (text.strip(), cons.strip())
    return opts


def render(args, opts):
    """Build the HTML message; truncate the question (before escaping) to fit. Returns (html, truncated)."""
    def build(question):
        lines = [header(args), "", esc(question)]
        if args.why:
            lines += ["", f"<i>Why it matters:</i> {esc(args.why)}"]
        lines.append("")
        for k, (t, c) in opts.items():
            star = "\u2605 " if k == args.recommended else ""
            lines.append(f"{star}<b>{esc(k)})</b> {esc(t)}" + (f" \u2014 {esc(c)}" if c else ""))
        lines += ["", "<i>Answer here or in the run chat; first answer wins</i>"]
        return "\n".join(lines)

    question, msg = args.question, build(args.question)
    cut = len(question)
    while len(msg) > LIMIT - RESERVE and cut > 0:
        cut = max(0, cut - (len(msg) - (LIMIT - RESERVE)) - 1)
        msg = build(question[:cut].rstrip() + "\u2026")
    return msg, cut < len(question)


def cmd_ask(args):
    token, cfg = need_paired()
    opts = parse_options(args.option)
    key = secrets.token_hex(4)
    text, truncated = render(args, opts)
    keyboard = [[{"text": (("\u2605 " if k == args.recommended else "") + f"{k}) {t}")[:60], "callback_data": f"q:{key}:{k}"}]
                for k, (t, _) in opts.items()]
    if truncated:
        keyboard.append([{"text": "Details", "callback_data": f"d:{key}"}])
    sent = api(token, "sendMessage", {"chat_id": cfg["chat_id"], "text": text, "parse_mode": "HTML",
                                      "reply_markup": {"inline_keyboard": keyboard}})
    full = "\n\n".join([args.question] + ([args.why] if args.why else [])
                        + [f"{k}) {t}" + (f" - {c}" if c else "") for k, (t, c) in opts.items()])
    q = {"repo": os.path.abspath(args.repo), "slug": args.slug, "id": args.id, "html": text, "full": full,
         "options": {k: t for k, (t, _) in opts.items()}, "message_id": sent["message_id"],
         "summary": args.question[:80]}
    write_private(os.path.join(state_dir(), "questions", key + ".json"), json.dumps(q))
    print(sent["message_id"])
    return 0


def main_root(path):
    """The repo's main checkout (the parent of the git common dir), so every milestone worktree shares one switch; the path itself when it is not a git repo. Same helper in task-step.py."""
    p = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True)
    return os.path.dirname(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else path


def cmd_enable(args):
    """Kickoff step: opt this run's repo in. The marker is written (in the main checkout, shared by every worktree) only when the bot is paired; task-step.py talks to Telegram for no repo without it."""
    need_paired()
    args.repo = main_root(args.repo)
    marker = os.path.join(args.repo, ".factory", "state", "telegram-on")
    os.makedirs(os.path.dirname(marker), exist_ok=True)
    open(marker, "w").close()
    print(f"TELEGRAM on for {os.path.abspath(args.repo)}")
    return 0


def cmd_test(args):
    args.repo, args.slug, args.id = os.getcwd(), "test", "T1"
    args.milestone, args.session, args.recommended = "M0", "test", "a"
    args.question = "This is a test question. Does the factory reach you here?"
    args.why = "It proves buttons and replies work before a real run needs you."
    args.option = ["a=Yes, it works|Nothing changes", "b=No|Check the bot token and pairing"]
    return cmd_ask(args)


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
    mark_answered(key, q, entry["option"], "telegram")
    return entry


def mark_answered(key, q, answer, source):
    """Keep the mapping as a tombstone so a late tap can be told it is too late."""
    q["answered"] = {"id": q["id"], "answer": answer, "source": source,
                     "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    write_private(os.path.join(state_dir(), "questions", key + ".json"), json.dumps(q))


def prune_tombstones(days=30):
    d = os.path.join(state_dir(), "questions")
    for k, mtime, q in load_questions():
        if q.get("answered") and time.time() - mtime > days * 86400:
            try:
                os.remove(os.path.join(d, k + ".json"))
            except OSError:
                pass


def cmd_close(args):
    token, cfg = need_paired()
    repo = os.path.abspath(args.repo)
    for key, _, q in load_questions():
        if q["repo"] == repo and q["slug"] == args.slug and q["id"] == args.id and not q.get("answered"):
            try:
                api(token, "editMessageText", {
                    "chat_id": cfg["chat_id"], "message_id": q["message_id"], "parse_mode": "HTML",
                    "text": f"{q['html']}\n\n\u2714 {esc(args.answer)} (answered in {esc(args.source)})",
                    "reply_markup": {"inline_keyboard": []}})
            except ApiError as e:
                if e.code != 400:  # 400: message gone or unchanged; still close the mapping
                    raise
            mark_answered(key, q, args.answer, args.source)
    return 0


def show_choice(token, q, entry, chat_id, message_id):
    api(token, "editMessageText", {"chat_id": chat_id, "message_id": message_id, "parse_mode": "HTML",
                                   "text": f"{q['html']}\n\n\u2714 {esc(entry['option'])}",
                                   "reply_markup": {"inline_keyboard": []}})


def handle_callback(token, cfg, cb):
    if cb.get("from", {}).get("id") != cfg["user_id"]:
        return
    m = re.fullmatch(r"([qd]):([0-9a-f]+)(?::(\w+))?", cb.get("data", ""))
    found = next(((k, q) for k, _, q in load_questions() if m and k == m.group(2)), None)
    if not found:
        api(token, "answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Expired"})
        return
    key, q = found
    if q.get("answered"):
        api(token, "answerCallbackQuery", {"callback_query_id": cb["id"],
                                           "text": ("already answered: " + q["answered"]["answer"])[:200]})
        return
    msg = cb.get("message") or {}
    chat_id = msg.get("chat", {}).get("id", cfg["chat_id"])
    if m.group(1) == "d":
        api(token, "answerCallbackQuery", {"callback_query_id": cb["id"]})
        for i in range(0, len(q["full"]), 4000):
            api(token, "sendMessage", {"chat_id": chat_id, "text": q["full"][i:i + 4000]})
        return
    if m.group(3) not in q["options"]:
        api(token, "answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Expired"})
        return
    entry = record(key, q, m.group(3))
    api(token, "answerCallbackQuery", {"callback_query_id": cb["id"]})
    show_choice(token, q, entry, chat_id, msg.get("message_id", q["message_id"]))


HELP = ("Factory bot. Tap a button under a question, or reply 'D1=b'. "
        "/status lists open questions and the last notice per run.")


def status_text():
    qs = [t for t in load_questions() if not t[2].get("answered")]
    lines = [f"Open questions: {len(qs)}"] + [f"- {q['repo'].rsplit('/', 1)[-1]}/{q['slug']} {q['id']}: {q['summary']}" for _, _, q in qs]
    d = os.path.join(state_dir(), "notices")
    notes = []
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        try:
            with open(os.path.join(d, n)) as f:
                v = json.load(f)
            notes.append(f"- {v['repo'].rsplit('/', 1)[-1]}/{v['slug']} {v['at']}: {v['text'][:80]}")
        except (OSError, ValueError, KeyError):
            pass
    return "\n".join(lines + ["Last notice per run:"] + (notes or ["- none"]))[:LIMIT]


def handle_text(token, cfg, msg):
    if msg.get("from", {}).get("id") != cfg["user_id"] or msg.get("chat", {}).get("id") != cfg["chat_id"]:
        return
    text = (msg.get("text") or "").strip()
    cmd = text.split("@")[0].split()[0] if text.startswith("/") else ""
    if cmd in ("/status", "/help", "/start"):
        api(token, "sendMessage", {"chat_id": cfg["chat_id"], "text": status_text() if cmd == "/status" else HELP})
        return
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
    if found and found[1].get("answered") and letter in found[1]["options"]:
        api(token, "sendMessage", {"chat_id": cfg["chat_id"],
                                   "text": "already answered: " + found[1]["answered"]["answer"]})
    elif found and letter in found[1]["options"]:
        entry = record(found[0], found[1], letter)
        show_choice(token, found[1], entry, cfg["chat_id"], found[1]["message_id"])


def run_poll(args, forever):
    token, cfg = need_paired()
    sd = private_dir(state_dir())
    lock = os.open(os.path.join(sd, "poll.lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock)
        print("another run is polling")
        return 0
    prune_tombstones()
    offset_file = os.path.join(sd, "offset")
    try:
        with open(offset_file) as f:
            offset = int(f.read())
    except (OSError, ValueError):
        offset = None
    deadline = float("inf") if forever else time.time() + args.seconds
    try:
        while True:
            wait = int(min(25, max(0, deadline - time.time())))
            params = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            try:
                updates = api(token, "getUpdates", params, timeout=wait + 10)
            except ApiError as e:
                if forever and (e.code == 0 or e.code >= 500):
                    time.sleep(5)  # network blip: a server keeps going
                    continue
                raise
            for u in updates:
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


def cmd_poll(args):
    return run_poll(args, False)


def cmd_serve(args):
    return run_poll(args, True)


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
    ps = sub.add_parser("setup")
    ps.add_argument("--shell-rc", action="store_true", help="also append the export line to your shell rc file")
    ps.set_defaults(fn=cmd_setup)
    sub.add_parser("test").set_defaults(fn=cmd_test)
    pe = sub.add_parser("enable", help="opt a run's checkout in (kickoff, only when paired)")
    pe.add_argument("--repo", required=True)
    pe.set_defaults(fn=cmd_enable)
    sub.add_parser("serve").set_defaults(fn=cmd_serve)
    pp = sub.add_parser("pair")
    pp.add_argument("--minutes", type=int, default=10)
    pp.add_argument("--chat-id", type=int, help="pair directly with this chat id, no code")
    pp.set_defaults(fn=cmd_pair)
    for name, fn in (("notify", cmd_notify), ("ask", cmd_ask), ("inbox", cmd_inbox)):
        s = sub.add_parser(name)
        s.add_argument("--repo", required=True)
        s.add_argument("--slug", required=True)
        s.set_defaults(fn=fn)
        if name in ("notify", "ask"):
            s.add_argument("--milestone")
            s.add_argument("--session")
        if name == "notify":
            s.add_argument("--text", required=True)
        if name == "ask":
            s.add_argument("--id", required=True)
            s.add_argument("--question", required=True)
            s.add_argument("--option", action="append", required=True)
            s.add_argument("--why")
            s.add_argument("--recommended")
    pc = sub.add_parser("close", help="another surface answered: update the Telegram message")
    pc.add_argument("--repo", required=True)
    pc.add_argument("--slug", required=True)
    pc.add_argument("--id", required=True)
    pc.add_argument("--answer", required=True)
    pc.add_argument("--source", required=True, choices=["chat", "plannotator", "telegram", "board"])
    pc.set_defaults(fn=cmd_close)
    po = sub.add_parser("poll")
    po.add_argument("--seconds", type=int, default=0)
    po.set_defaults(fn=cmd_poll)
    args = p.parse_args(argv)
    log = os.environ.get("FACTORY_TELEGRAM_LOG")  # one line per call, for a test run to prove what it did
    off = os.environ.get("FACTORY_TELEGRAM", "").lower() == "off"
    if log:
        with open(log, "a") as f:
            f.write(json.dumps({"cmd": args.cmd, "off": off, "xdg": os.environ.get("XDG_CONFIG_HOME"), "test": os.environ.get("PYTEST_CURRENT_TEST")}) + "\n")
    if off:
        print("TELEGRAM off: FACTORY_TELEGRAM=off")
        return 0
    try:
        return args.fn(args)
    except Off as e:
        print(f"TELEGRAM off: {e}")
        return 0
    except ApiError as e:
        print(f"TELEGRAM error: {safe_name(e, 300)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
