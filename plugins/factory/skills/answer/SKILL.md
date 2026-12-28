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
4. For each answered run that is stopped (not one the engine is still running), start it on its own, one per run, so it outlives this session (output: `<repo>/.factory/logs/resume-<issue or run>.log`):
   `factory resume <issue or run> --repo <repo> --detach`
5. Report one line per answer: question, choice, resumed or continues.

## The owner's own findings
When the owner has findings of their own about a parked run (a design review, a screen they looked at), they are not in the run until they are filed. File them, never by hand:
`factory finding <issue or run> --repo <repo> --from <findings.md>` where each finding is `## <blocker|major> <file[:line]> <title>` and the lines under it are the body, or one at a time with `--severity`, `--file <file[:line]>` (repeat it for every file the fix touches), `--title` and `--body`.
Filing is the decision: the findings are recorded on the release, the fix round is granted for them (it supersedes the run's open stop question, which then needs no answer), a builder gets them with the next resume, and the verify after the round re-checks each one. An open question about them is mirrored on the tracker issue. Then resume the run as in step 4. Refused while the run is not waiting on the owner.

## Guardrails
- Never show digests, ids or keys as the content the owner reads; they stay in the commands.
- A refused answer (stale digest, already decided) is reported in plain words; re-read the questions and ask again once.
- Never answer for the owner, and never resume a run whose answer was skipped.
