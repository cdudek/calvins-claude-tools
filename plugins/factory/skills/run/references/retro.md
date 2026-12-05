# Retro (the learn step, station 6)

After `DONE SHIPPED` or `DONE PARKED`, one fresh agent turns what happened in the run into proposed changes to the environment. It runs in the same session with no new owner stop: `changes/<slug>/retro.md` is listed in the final report. Use `mattpocock-skills:retro` for the method when it is installed; this file is the whole method otherwise.

## Inputs
Run `python3 .factory/retro-inputs.py <slug>`. It lists `TRANSCRIPT <path>` (the JSONL session transcripts of every worktree of the run) and a ledger digest: `FAULT`, `STUCK` and `REPEAT` lines. Pass the agent those paths and lines, `changes/<slug>/decisions.md` and `evidence/`. The agent has no builder or verifier context and reads the transcripts itself (Grep for `error`, `denied`, `refused`, `FAIL`, repeated commands).

## Output: `changes/<slug>/retro.md`
Start the file with the identity line `<project> · <change> · <Berlin weekday date, 12-hour time, CET or CEST>` and, under it, one labelled bullet per category with a count (`3 proposals for Navigation`, no zero counts), the ask first. A fact the run did not record prints `unknown`. Same rules as `references/decision-sheet.md`.

Proposed changes to the environment, most severe first, under these headings (omit an empty one):
- **Navigation:** where the agent searched too long or went to the wrong file; a pointer that belongs in AGENTS.md or an index.
- **Automated checks:** a mechanical mistake becomes a deterministic check or hook, never a prose rule.
- **Coding standards:** a convention people and agents broke that is documented nowhere.
- **Steering files:** CLAUDE.md or AGENTS.md lines to add, fix or delete.
- **Tool economy:** the same command failing again and again, a slow loop, a tool run for nothing.
- **No-ops:** instructions nobody needed or followed.
- **Factory:** defects in the factory plugin itself (a script, hook, agent or station rule). These are fixed in the plugin's repo, never in the app.

Each proposal has three lines: the evidence (a quote and where it is: transcript file and line, ledger record or `FAULT`/`STUCK`/`REPEAT` line), the change, and where it goes (the file or hook). A proposal that matches a scorer in `references/scorers.md` carries `scorer: <id>` on its evidence line, so `factory-patterns.py` counts it with the run's score hits. A proposal with no evidence is dropped. retro.md is committed, and transcripts can hold credentials, tokens or customer data a tool printed: quote at most one line of evidence, replace any secret-looking value (keys, tokens, passwords, connection strings, emails of people outside the team) with `[REDACTED]`, and cite the transcript line instead of copying more. The coordinator does not apply the proposals; the owner reads the list and takes what is worth it. An open item that grilling could have prevented still becomes a new question in `references/grilling.md`.
