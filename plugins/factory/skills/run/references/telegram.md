# Optional: Telegram

Off by default. Without a token and a pairing, every `factory-telegram.py` command prints `TELEGRAM off: <reason>` and exits 0, so nothing changes for users who skip it. It long-polls `getUpdates`: no server, no webhook, Python stdlib only.

The script lives at `<plugin>/skills/run/scripts/factory-telegram.py`. Inside a repo the SessionStart hook keeps a copy in `.factory/`, so `python3 .factory/factory-telegram.py ...` works there. Otherwise find the plugin copy with:

```bash
find ~/.claude/plugins -name factory-telegram.py -path '*factory*' | head -1
```

## Set up (two minutes)

**Step 1, the bot.** Open https://t.me/BotFather, send `/newbot`, choose a name and a username ending in `bot`, and copy the token. Then send `/setjoingroups`, pick the bot, choose Disable. Optionally send `/setprivacy`, pick the bot, choose Enable.

**Step 2, the token.**

```bash
python3 .factory/factory-telegram.py setup --shell-rc
```

`setup` asks for the token with a hidden prompt (never echoed, never in argv or shell history), checks it with `getMe`, then stores it in the macOS Keychain (service `factory-telegram`, account `bot-token`; the secret goes through a pty, not argv). With `--shell-rc` (or a `y` at the prompt) it also appends `export TELEGRAM_API_TOKEN='...'` to the rc file of `$SHELL` (zsh `~/.zshrc`, bash `~/.bashrc`, fish `set -gx` in `~/.config/fish/config.fish`), only if no line for that variable exists; the file's mode is left as is. It prints only `token stored in <places>`.

If the pty route fails on a system, setup falls back to `security ... -w <token>`, which shows the token in `ps` for a moment; the code says so.

Manual one-liner without the script (hidden read, nothing in history), zsh:

```zsh
read -rs "?Telegram bot token: " T && print -r -- "export TELEGRAM_API_TOKEN='$T'" >> ~/.zshrc && unset T
```

bash:

```bash
read -rsp "Telegram bot token: " T && printf 'export TELEGRAM_API_TOKEN=%q\n' "$T" >> ~/.bashrc && unset T
```

Token lookup order: the variable named by `FACTORY_TELEGRAM_TOKEN_VAR` (default `TELEGRAM_API_TOKEN`), then `TELEGRAM_BOT_TOKEN`, then the Keychain.

**Step 3, pair.** `factory-telegram.py pair` prints `/start <code>` and the bot's t.me link. Send that message to the bot within 10 minutes. Only the first private chat that sends exactly that code is paired; chat and user id go to `${XDG_CONFIG_HOME:-~/.config}/factory/telegram.json` (mode 600). Pairing also registers the bot's `/status` and `/help` commands.

Alternative to the code: if you already know your numeric id (@userinfobot tells you your id), run `factory-telegram.py pair --chat-id <id>`. Message the bot once first; the script checks with `getChat` that the bot can reach you, saves the pairing, and sends a confirmation. It prints the resolved name and username and asks y/N on a terminal (a mistyped id would otherwise pair a stranger); without a terminal it refuses, so agents and scripts use the code flow. The code stays the default.

**Step 4, test.** `factory-telegram.py test` sends a sample question with buttons. Tap one and the message turns into the question plus your choice.

## What it sends

Every message is HTML (user text is escaped) and starts with a header: factory emoji, repo, change slug, milestone or task, short session id.

- `notify --repo R --slug S --text T [--milestone M] [--session ID]`: header plus one line.
- `ask --repo R --slug S --id D1 --question Q [--why W] --option "a=text|consequence" --option "b=..." [--recommended a] [--milestone M] [--session ID]`: header, the question in one sentence, "Why it matters", each option with its one-line consequence (recommended marked with a star), and the footer "Answer here or in the run chat; first answer wins". One button per option, one per row. Prints the message id.
- A question longer than the message limit is cut safely (before escaping) and gets a "Details" button that replies with the full text.
- After an answer the message is edited to show the choice and the keyboard is removed.
- Bot commands: `/status` lists the open questions and the last notice per run; `/help`.

## Reading answers

- `poll [--seconds N]`: one pass (N seconds, default one call). Button presses and replies (`D1=b`, or a reply to the question with `b`) are appended to a per-run inbox. One poller at a time (a lock in `${XDG_STATE_HOME:-~/.local/state}/factory/telegram/`); a second call prints "another run is polling" and exits 0. A 409 (another poller or a webhook on the same bot) also exits 0.
- `close --repo R --slug S --id D1 --answer "<option text>" --source chat|plannotator|telegram|board`: first answer wins, other surfaces update. When a question is answered somewhere else, this edits the Telegram message to "answered in <source>" and removes the buttons. A later tap or `D1=b` reply gets "already answered: <answer>" and writes nothing to the inbox. An answer given in Telegram is closed the same way, so a second tap is refused. Closed questions stay as small tombstones for 30 days (pruned on `poll`). A no-op exit 0 when Telegram is off or the question does not exist.
- `inbox --repo R --slug S`: prints the run's answers as JSON lines and consumes them, so none is read twice.
- `serve`: the same loop forever (blocking long-poll; network blips retry). When `serve` holds the lock, a run's `poll` returns at once and the run just reads its `inbox`. Without a server, each run keeps using the lock-based `poll`.

## With the board service

`factory-board.py install --port 8765` installs the board as a user service (launchd on macOS) and copies `factory-telegram.py` next to it. While the board runs and Telegram is on (a token and a pairing, found by `factory-telegram.py`'s own lookup, rechecked every 5 s), the board runs `factory-telegram.py serve` as a supervised child and is then the single poller; runs only read `inbox`. When Telegram is off nothing starts.

- Exit non-zero (crash): restart with backoff, 5 s doubling to 5 min, reset after a child ran a minute.
- Exit 0 (another process holds the poll lock, or a 409): retry after 60 s.
- Telegram turned off, or the board stops: the child is terminated.
- The board overview header shows "Telegram: on" or "Telegram: off". `install` prints whether serve will run and why not.

A launchd service has no shell rc variables, so only the Keychain token counts for it. That is why `setup` stores the token in the Keychain even when you also write the rc line. If you only set `TELEGRAM_API_TOKEN` in a shell, `install` says "off (no bot token in the Keychain)"; run `setup` and the board picks it up without a restart.

## Safety

One paired user: every update from anyone else is ignored silently. The pairing code is random and single use. The token is never printed and is redacted from error text. State files are mode 600 in a 700 directory. Disable groups in @BotFather with `/setjoingroups`.

## Not the official channel

Claude Code's official Telegram channel (`claude-plugins-official`, started with `--channels`) is a different thing. Telegram allows one poller per token, so give that channel its own bot and keep this one separate.

## What a run does with it (1.0.0)

**Per run, opt-in.** `task-step.py` calls the script only for a repo holding `.factory/state/telegram-on` in its main checkout (one switch for the main checkout and every milestone worktree, found through `git rev-parse --git-common-dir`); the coordinator writes it at kickoff with `factory-telegram.py enable --repo .` from any of them (only when paired). A repo without it, a test fixture for one, is silent by construction. A question counts as posted only when Telegram took it: `questions-posted.json` keeps the message id (or `notice`), and a record that says plain `true` (written by 1.1.0 when the call was silenced) is posted again on the next `done`. `FACTORY_TELEGRAM=off` makes the script itself do nothing (no token lookup, no network, exit 0; the test suite sets it), and `FACTORY_TELEGRAM_LOG=<file>` appends one line per call. A question with fewer than two real options is shown as a plain `NOTICE` and a notice message, never as a question with buttons.

`task-step.py` talks to the script next to it (`.factory/factory-telegram.py`, kept current by the SessionStart hook), always best effort: a missing script, an unpaired bot, a timeout or any failure is silent, and nothing the script prints is shown, so a token can never reach the chat. With no token and no pairing nothing changes.

- **Notices.** Every `NOTICE` line (a wait over 5 minutes, a park, a filed fault) is sent with `notify`, 8 seconds at most.
- **Questions.** A closed-list owner question (`items --md`, `answers --choose`) is posted once with `ask` (the item id is the question id; the post is remembered in `.factory/state/questions-posted.json`, so a repeated `done` does not post again, and an off channel is asked again once it is on). The chat shows it at once as `QUESTION D1 (<id>)` and the run keeps working; the Plannotator sheet stays a background surface.
- **Answers.** Every `done` and `answers` call reads `inbox` first and records each tap as an `answer` record (source `telegram`) that resolves the item. The first recorded answer for a question wins; a later one (a chat answer after a tap, a tap after a chat answer) is ignored with one `NOTE` line. After recording, `close --source chat|plannotator|telegram` updates the Telegram message, and an answer that came from Telegram prints `D1 answered from Telegram: b` in the chat.
- A board service running `serve` is the single poller; without it a tap is only seen after a `poll` (`factory-telegram.py poll --seconds 30`).

The board service is the only thing that starts `serve`.
