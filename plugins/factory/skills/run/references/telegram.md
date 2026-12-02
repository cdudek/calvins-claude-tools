# Optional: Telegram

Off by default. Without a token and a pairing, every `factory-telegram.py` command prints `TELEGRAM off: <reason>` and exits 0, so nothing changes for users who skip it. It long-polls `getUpdates`: no server, no webhook, Python stdlib only.

## Set up

1. Create a bot with @BotFather. Send it `/setjoingroups` and choose Disable, so nobody can add the bot to a group.
2. Put the token in `TELEGRAM_API_TOKEN` (or the variable named by `FACTORY_TELEGRAM_TOKEN_VAR`, or `TELEGRAM_BOT_TOKEN`).
3. macOS: `python3 .factory/factory-telegram.py setup` stores it in the Keychain (service `factory-telegram`, account `bot-token`); later runs need no env var.
4. `python3 .factory/factory-telegram.py pair` prints `/start <code>` and the bot's t.me link. Send that message to the bot within 10 minutes. Only the first private chat that sends exactly that code is paired; the chat and user id are saved in `${XDG_CONFIG_HOME:-~/.config}/factory/telegram.json` (mode 600).

## What it sends

- `notify --repo R --slug S --text T`: one-line notice, prefixed with `[repo/slug]`.
- `ask --repo R --slug S --id D1 --question Q --option a=... --option b=... [--recommended a]`: the question with one button per option (recommended marked with a star). Prints the message id.
- `poll [--seconds N]`: reads the paired user's button presses and replies (`D1=b`, or a reply to the question with `b`), edits the message to show the choice, and appends the answer to a per-run inbox. One poller at a time (a lock in `${XDG_STATE_HOME:-~/.local/state}/factory/telegram/`); a second call exits 0. A 409 (another poller or a webhook on the same bot) also exits 0.
- `inbox --repo R --slug S`: prints the run's answers as JSON lines and consumes them, so none is read twice.

## Safety

One paired user: every update from anyone else is ignored silently. The pairing code is random and single use. The token is never printed and is redacted from error text. State files are mode 600 in a 700 directory.

## Not the official channel

Claude Code's official Telegram channel (`claude-plugins-official`, started with `--channels`) is a different thing. Telegram allows one poller per token, so give that channel its own bot and keep this one separate.

The script is standalone; the stations do not call it yet.
