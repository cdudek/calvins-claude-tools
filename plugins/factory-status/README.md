# factory-status

A Claude Code mod that shows where the factory run in your repo stands, inside the session. It only reads: it runs its own bundled reader, `bin/factory-status.py`, with `python3 -I` and never writes anything. It never runs a script from the repo: a repo you open may be untrusted, so nothing in it is executed (the mod only checks that `.factory/` or `changes/` exists at the git root).

`bin/factory-status.py` and `bin/factory-board.py` are byte copies of the files of the same name in `plugins/factory/skills/run/scripts/`; a pytest in the factory plugin fails when they differ. After changing an original run `cp plugins/factory/skills/run/scripts/factory-status.py plugins/factory/skills/run/scripts/factory-board.py plugins/factory-status/bin/`.

## What it shows

- **Band:** one row above the prompt, only in a factory repo with a building, needs-you or parked change: `factory  acme-web M4a 10/27 · T2/6 · 38m`. An owner ask shows as `❗ <ask> · <wait>` (or `❗ 6 asks`) and the line turns red; factory work shows as `fixing: <ask>` without a ❗. Several changes are joined by `  |  `, asks first. It updates at session start, at each turn end and every 20 seconds.
- **2.0 runs:** a repo with run records (`refs/factory/<run>/run`, written by the factory engine) is read from the record, not the 1.x ledger: `acme-web m2 · verify #1 · ❗ Run suites again · 14m`. The `❗` means a blocked or parked run with an open question for you; answer it with `factory answer`. 1.x changes in the same repo show as before.
- **Buttons:** `[pane]` opens the pane, `[board]` opens the factory board in the browser, `[–]` hides the band (remembered between sessions).
- **Pane:** `/factory-status` opens a "Factory" pane. It shows `Loading…` until the first read returns, never opens unasked and is read-only. In a factory repo it shows the change (slug, stage), then:
  - **Needs you:** each need's text, how long it has waited and its exact command.
  - **Now:** the current milestone (id, title, layer), its tasks (id, state, title, model/effort), the verifier and security results with their SHA and the gap round.
  - **Milestones:** open ones one per line; merged and shipped ones collapse to `M1..M3a merged (9)`.
  - **Questions** (open) and **Failures** (latest three) when there are any.
  - Outside a factory repo it lists every project under `~/projects` with a factory change: `project change stage milestone (n/m)`, its needs, and `Board: http://127.0.0.1:8765/`. It says "No factory projects found." when there are none.
- **Closing the pane:** the `[close]` button at its top right, `/factory-status close`, or the close mark the engine draws on every pane.

## Commands

- `/factory-status`: open the pane.
- `/factory-status close`: close it.
- `/factory-status web`: open the board at http://127.0.0.1:8765/. When nothing answers there it first runs `python3 -I bin/factory-board.py install`, which copies the board to `~/.factory/bin` and loads a launchd agent (macOS), then waits for the port. The browser opens with `open` (macOS) or `xdg-open`.
- `/factory-status band on|off`: show or hide the band.

If no git root at or above the session directory holds `.factory/` or `changes/`, the mod does nothing. The reader still calls `git` and `gh` in that repo, so a repo's git config applies.

## Install

```bash
claude plugin marketplace add cdudek/calvins-claude-tools
claude plugin install factory-status@cct
```

Restart Claude Code afterwards so the mod loads. In a terminal session the same works as `/plugin install factory-status@cct`.

## Needs

- **A factory repo:** `changes/<slug>/plan.md` files written by the factory plugin.
- **python3** on your PATH.
- Early access: the mod API is not stable and this build targets Claude Code 2.1.327.
