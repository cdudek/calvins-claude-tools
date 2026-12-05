---
name: improve
description: Turns recurring factory failures into a pull request against the factory plugin. Runs the cross-run aggregator over the run scores and retro tags, takes the top candidates (3 or more hits in 2 or more runs), fixes the factory on a branch with a failing test first for a script fix, and opens one PR per batch with the counts. Use when the user says "factory improve", "/factory:improve", "improve the factory" or "what keeps going wrong in the factory". Skip for working on one change; that is /factory:run.
user_invocable: true
---

# factory improve

Run from a checkout of the factory plugin repo (the repo with `plugins/factory/`). `PATTERNS` below is `python3 plugins/factory/skills/run/scripts/factory-patterns.py`. The owner reviews every change the factory makes to itself: **never arm auto-merge on these PRs and never merge them.**

## Steps
1. `PATTERNS` (add `--repo <dir>` for a repo outside `~/projects`, `--json` for the structured form). Read `CANDIDATES` and `WATCHING`. With no candidate, say so in one line and stop; do not touch the plugin.
2. Pick the top candidates, at most 3 per batch. For each, the report names the likely factory file (`cause`) and the proposed change. Treat both as a draft: read the file, confirm the cause, adjust the change.
3. Branch from a fresh `origin/main` (`git fetch origin`, then `wt switch -c improve-<scorer-id>`). One logical change per candidate.
4. Where the fix is a script check (a check in `task-step.py`, `test-integrity.sh`, `check-plan.py`): write the failing test first, see it fail, then fix. Where it is skill, agent or reference text: edit the text and keep it as short as the sentence it replaces.
5. Run the affected tests, then the full suite: `cd plugins/factory/skills/run/scripts && rtk proxy python3 -m pytest -q 2>&1 | tail -15`.
6. Open one PR for the batch. The body states, per candidate, the scorer id, the count (`seen 7 times in 3 runs`) and the change. Do not arm auto-merge.

## Privacy
The factory repo is public; run data comes from private repos. Use only what `PATTERNS` prints: scorer ids, counts, dates and its anonymised examples (it already hides repo names, run slugs, file paths and secrets). Never open a run's ledger, retro or transcript to quote it, and never put an app name, a repo name or a file's contents in a branch name, commit, PR body or test fixture. Fixtures use invented names.

## Not here
Raising a threshold or deleting a scorer to make a count go down. A candidate whose cause is the app, not the factory: skip it.
