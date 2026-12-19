---
name: answer
description: Answers the factory's open owner questions in one pass. Lists every question waiting across the repositories the factory has worked in, asks each as a selectable dialog (what it is, why you, options with what they lead to, the recommended one first), records the choices and resumes the stopped runs. Use when the user says "/factory:answer", "answer the factory", "what does the factory need from me", "factory questions", "open factory questions", or a run is parked or needs an answer. Skip for planning or starting a change (use factory:run).
user_invocable: true
allowed-tools: "Bash(factory *) Bash(nohup factory *) AskUserQuestion"
---

# factory answer

`/factory:answer`. Every open question of every factory run, answered here in one sitting.

## Procedure
1. Run `factory questions --all --json`. An empty list: say `No open factory questions` and stop.
2. Ask in `AskUserQuestion` calls of at most 4 questions, one per question:
   - `header`: at most 12 characters, the repo name or the milestone.
   - `question`: the question text, then one line of context (repo, run, milestone, why you).
   - options: the question's own options (at most 4). `label` is the option label; `description` is what it leads to and the reason. The recommended option goes first, with ` (Recommended)` appended to its label.
   - `defaulted` set: say it in the question text: `Taken by default: <label>. Pick to keep or change.`
3. Map each chosen label back to its key and record it:
   `factory answer <issue or run> <id>=<key> --rev <digest> --repo <repo>`
   An "Other" text that names an option counts as that option; anything else is reported and skipped.
4. For each answered run that is stopped (not one the engine is still running), start it detached, one per run:
   `nohup factory resume <issue or run> --repo <repo> > <repo>/.factory/logs/resume-<issue or run>.log 2>&1 &`
5. Report one line per answer: question, choice, resumed or continues.

## Guardrails
- Never show digests, ids or keys as the content the owner reads; they stay in the commands.
- A refused answer (stale digest, already decided) is reported in plain words; re-read the questions and ask again once.
- Never answer for the owner, and never resume a run whose answer was skipped.
