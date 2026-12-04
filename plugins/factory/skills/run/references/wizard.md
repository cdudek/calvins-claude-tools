# Owner wizard (an owner action as a script)

An `owner-action` or `credential` item that is made of steps only a human can do (register an app, add secrets through terraform, create scheduler jobs, run `gh auth refresh`) gets a script the owner runs in a terminal, so it never sits on the board as prose. The owner never pastes a secret into chat and Claude never sees a secret value.

## Write it
1. Open the item as usual (`task-step.py open --kind owner-action ...`). It prints the item id.
2. `mkdir -p changes/<slug>/wizards && cp .factory/wizard.sh changes/<slug>/wizards/<item-id>.sh` (`.factory/wizard.sh` is the plugin's `templates/wizard.sh`, kept current by the session hook). Use `mattpocock-skills:wizard` to draft the stages when it is installed; the template alone is enough.
3. Fill `ITEM` and `CLOSE`, then write the preflight `check` lines (one copy-paste fix each) and one `stage` per human step, below `# ---- STAGES ----`. Helpers: `stage`, `open_url`, `ask`, `ask_secret` (hidden, never echoed or logged), `write_env FILE KEY VAR` (git-ignored env file only, refuses a tracked one), `printf %s "$VAR" | set_secret CMD...` (the value goes in on stdin, never an argument), `confirm`, `run CMD...` (shows, asks y/N, runs), `already "what" CMD...` (skip a stage that is done).
4. Each stage checks first (`already ...`) so a second run repeats nothing. `CLOSE` is the exact command that closes the item: the credential's `task-step.py resolve <plan> <id> --approved <sha>`, or for an owner-action the `/factory:run <slug>` answer (`answers --choose "D1=<letter>"`) the item's options name.
5. Verify with `bash -n` and `shellcheck` when installed. Never run the wizard: it needs the owner's terminal and secrets.
6. Attach it: run the same `open` again with `--wizard changes/<slug>/wizards/<item-id>.sh`. The command refuses a file that does not exist. The item then prints "(run it with: bash <path>)" in `items`, the DECISION and QUESTION lines, the RELEASE checklist and the board.
7. Commit the script on the milestone branch (it is not a protected path). Put the one command, `bash changes/<slug>/wizards/<item-id>.sh`, in the item's text, the dialog option and the final message; never the secret steps in prose.
