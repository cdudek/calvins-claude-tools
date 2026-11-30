---
name: run
description: Runs a lit software factory for product managers, product engineers and UX designers, alone or together. One command, /factory:run <slug> [intent]: grill, write intent, delta, scenarios and plan, approve once, launch one /goal, learn, and continue a change from where it stands. Use when the user says "factory", "/factory:run", "run the factory on", or "spec this with the factory". Skip for ordinary feature work that does not name the factory.
user_invocable: true
---

# factory

A lit factory. The person approves intent, requirements, plan and design boards once, never raw diffs. One `/goal` then runs without a foreseeable stop. Branch protection and required CI decide the merge. Every escaped failure improves the harness.

## The command
One command, `/factory:run`. The slug starts with the date: `2026-11-24-saved-searches`. Branches, worktrees and folders all use it. If an argument is missing, ask once.
- `/factory:run <slug> <one-line intent>`: a new change. Stations 0 to 2: intake, grill, write, plan, approve.
- `/factory:run <slug>`: continue a change, by the same person or another. Read `changes/<slug>/` and the plan's progress log. Reconcile with git and PR state: the merge SHA and PR state come from `gh pr view <n> --json state,mergeCommit` or git, never from the log. Then do the next step only:
  First run `python3 .factory/check-plan.py changes/<slug>/plan.md --all --approved <sha>` and tell the owner its result in one line ("M3b to M6d ready, M7 to M13 without tasks") before anything else. Route on its output, not on reading the plan:
  1. Files missing or open (`PLAN FAIL` on intent, delta or plan content, or `[NEEDS CLARIFICATION`): continue the grill (station 1).
  2. Not approved, or changed since the approved SHA: ask for the approval (station 2).
  3. Ready milestones not shipped yet: cut and print the `--all` run command (station 3). Do not grill.
  4. Every ready milestone shipped and a `PLAN-NEXT` milestone remains: plan only that milestone's tasks (`references/plan-standard.md`; grill only for a decision the plan and delta leave open), get the revision approved (station 2, in plannotator when the plan's `approval` says so), then run.
- Auth failure, exhausted credit or context overflow clears a goal: `/factory:run <slug>` starts a new one from the progress log.

## The process, for every size
1. **Grill.** Rounds of at most 5 numbered questions, each with a recommended answer, until no decision is open. Subagents look up facts. Method and question tree: `references/grilling.md` (or `mattpocock-skills:grilling` when installed).
2. **Write.** `intent.md`, `delta.md`, the holdout scenarios and `plan.md`. A bug or small feature is a plan with `kind` and one milestone with one task, from `references/plan-small-template.md`.
3. **Approve once.** The person approves all of it together. The approval is the commit SHA at that moment. It includes the decide-or-park rule (`references/goal-briefing.md`): during the run, a question whose recommended option is reversible, inside an approved requirement and inside the delta is decided and logged as `DECIDED`, never asked, and the final report lists every one so the owner can reverse it; anything else is parked.
4. **Run one `/goal`.** Every ready milestone (`--all`: up to the first without tasks) unless the owner names one milestone. The owner starts it: you print the command. A question is decided (reversible, inside an approved requirement) or parked: the run keeps building what does not depend on it and ends BLOCKED only when nothing runnable is left (an owner decision, a credential, money or an irreversible act). A finding inside an approved requirement goes to the gap lane.
5. **Learn.** A BLOCKED that grilling could have prevented becomes a new question in `references/grilling.md`.

## Who uses it
- Product managers, product engineers and UX designers all run this one skill, alone or together. There are no role fields and no file ownership.
- Intake asks what the person brings: an idea, a journey or screen, or a bug. All work is spec-driven: a behaviour change starts as a delta.
- Several people continue one change with `/factory:run <slug>`. The change folder and git are the shared state. Whoever runs the session approves, or names who should.
- The approval is readable without code: intent, requirements, boards and a plain summary of the plan. Engineering detail stays in the plan.

## Files
Specs in `specs/`, one folder per change in `changes/<slug>/` (intent, delta, plan, kickoff, evidence), the plugin's scripts in `.factory/` (copied at session start, commit it), holdout scenarios outside the repo in `~/.factory/scenarios/`.
Layout, spec lifecycle, ADRs and the one-time rename of old repos: `references/files.md`.

## Stations

### 0. Intake
Ask what the person brings and size it. Check the merge gate, the fast commands and, in repos where Actions minutes cost money, set `integration`. For a UI change ask once, after detecting what the repo has: which optional UX checks to run (Laws of UX, interaction rules, information architecture, AI slop), whether to use Impeccable (recommended, set up only on a yes), and which design documents exist (design system, `design.md`, `product.md`, `interaction.md`, glossary); the planner drafts a missing glossary. For every change, UI or not, ask once per repo where the owner approves: plannotator (recommended, installed only on a yes) or chat. The plugin's scripts reach `.factory/` by a SessionStart hook; nobody copies them by hand. Detail: `references/intake.md`.

### 1. Grill and spec
- Grill per `references/grilling.md`. The tree covers test edits, who can see what, deferrals with probes, merge and production gate, holds, design boards and preflight tools.
- Write `intent.md` (`references/intent-template.md`), then `delta.md` with journeys and the design mapping (`references/spec-standard.md`). Every requirement `req-<n>` (the next free number in the repo) cites `[outcome-<n>]` or `[constraint-<n>]`.
- Ids in prose come after an explainer of two to eight words: "guests see only their own comments in mail (req-159)". The check enforces the two; the eight is guidance. No `[NEEDS CLARIFICATION` may remain.
- Draft holdout scenarios with a separate agent that never sees builder output. Each names its `milestone`.
- Every milestone gets a Decision4 level in the grill (`decision4`, with its `decision` record); `check-plan.py` enforces the level and the record (and the floor in the repo's `boundary-map.yaml`), and a 🔴 Answer milestone means the owner merges the release PR (`references/plan-standard.md`).
- For a risky milestone, one read-only sweep of the base (an Explore agent) lists every place an actor can see the data. It becomes the plan's `surface`.
- The pattern for how the guarded data is read goes in `guards`; `check-plan.py` fails on any source file that matches it and that no task, surface exposure or probed deferral covers.
- On a milestone with access or privacy requirements, also ask for `mayTouch`, the files a late finding may touch.

### 2. Plan and approval
- Copy `references/plan-template.md` (or `plan-small-template.md`) to `changes/<slug>/plan.md` and fill it per `references/plan-standard.md`, including the `json factory` block.
  - The planner sizes each task by judgement: effort and model default to Sonnet 5.5 high and are lowered only for mechanical tasks.
- Run `python3 .factory/check-plan.py changes/<slug>/plan.md`, with `--all` when the run will be `--all`. It must print `PLAN OK`. Resolve every `PLAN NOTE` before approval: each names an existing test that references a task's file and that no task owns. Put it in the task's `allowTestEdits` (with a `testChanges` entry when a requirement changes what it asserts) or say in the plan that it is kept. The note only sees tests that import or name the file: e2e flow specs often have no such link, so also ask, for every requirement that changes existing behaviour, which existing unit and e2e tests assert the old behaviour, and put each into `allowTestEdits`/`testChanges` or note it as kept. What still slips through is covered by decide or park at run time. Run every `preflight` command now. A `hold` under `--all` needs `integration` (each milestone is merged into it, the run ends HOLD); without `integration` settle owner actions during grilling.
- One fresh plan review by Codex `gpt-6.2-astra`, correctness against the intent and delta only. It checks the riskiest step and the options rejected in Risks. On a risky milestone it also asks "how can this leak?" against the `rule`: every way found becomes a case in the `ruleTest` task now, not a security finding later. Apply `references/review-policy.md`. When `codex` is absent, skip it.
- **PRs: one per milestone, nothing else.** Where Actions minutes cost money there is no plan PR: commit intent, delta, plan, `.factory/` and any new ADRs (as `proposed`) on milestone 1's branch, push it without a PR, and they merge with milestone 1's PR.
  - Elsewhere a plan PR on `plan/<slug>` holds them.
- Check every new ADR number is unused on the base.
- **The approval.** The person approves intent, delta, plan and boards together.
  - With `"approval": "plannotator"` and `command -v plannotator` succeeding, write `changes/<slug>/approve.md` (`references/approval-brief.md`) and open it with `plannotator annotate changes/<slug>/approve.md --gate --json` in the background (it waits for the owner; how to read the decision: `references/approval-brief.md`). Only `"decision":"approved"` is the owner's approval; annotations go into the plan, then a new brief and a new round. Never ask for this approval in chat as well. The same holds for every later approval of the change: a revision, a `PLAN-NEXT` milestone, a scope change after BLOCKED. Without the CLI, or when the call fails, say so in one line and ask in chat.
  - Set new ADRs to `accepted` first, so milestone 1 carries the exact approved blobs.
  - Commit, then record the SHA (`git rev-parse HEAD`) as `approved: <sha>` in the plan's first progress entry.
  - Changed scope later means a new revision and a new approval.

### 3 to 6. Build, verify, ship, learn
The run is a separate session the owner starts and watches, never under `/goal` in this session. Cut the first milestone, then:
`wt switch -c milestone/<slug>-<first M>` from a fresh base, then `python3 .factory/goal-brief.py changes/<slug>/plan.md --all --approved <sha>`; with `<M>` instead of `--all` only when the owner names one milestone. It writes `kickoff-all.md` (`kickoff-<M>.md`) and prints the `/goal` line and the run command.
Never hand-write a goal line. END by printing the RUN command for the owner to paste in a terminal at that worktree. Never launch it: no Bash call for it, no `run_in_background`, no `claude -p`. The owner watches the run and reports back.

The run, in short:
- The coordinator calls `task-step.py` for worktrees, integrity and merges; every task runs in a `factory:builder` subagent, in the foreground (a hook denies background agents).
- Verify: the gate's test suites (`tests` in the plan, rules in `references/test-strategy.md`; else the fast checks), per-task integrity, `factory:verifier`, a security review on a risky milestone (logged with `task-step.py review`, at most `securityRounds` fix rounds, default 1), `factory:ux-verifier` on a UI milestone, briefed with the plan's `uxChecks`. Each FAIL is labelled `bug` or `gap`, and a builder's report of a file no task owns or a test edit lets the coordinator open a `gap` too (the builder never writes the log line); up to `gapRounds` gap rounds per milestone (default 3), inside the owner-approved `mayTouch`.
- Ship: commit, verify that SHA, push it, one PR per milestone. The release PR waits for a human only when a milestone is `risky`, `deployOnMerge` is true or the plan sets `merge: owner`.

Every rule, with the merge matrix, the bug flow and the learn loop: `references/run-stations.md` and `references/goal-briefing.md`.

## Models and effort
Defaults: Sonnet 5.5 medium for the coordinator, Sonnet 5.5 high for builders (the eval grid: cheaper and faster than medium at the same solve rate); stations 0 to 2 run at high effort. Verifier, advisor and second opinions: Opus 5.5 high. Codex doing work: `gpt-6.2-sol` high; Codex advisory:
`gpt-6.2-astra` high, run as `codex exec -m <model> -c model_reasoning_effort=high -s read-only --ephemeral '<prompt>' </dev/null`: codex reads an open stdin and waits forever; a failed or killed codex run falls back to the Opus agent. A task's `effort` or `model` and a milestone's `verifier` in the plan override the default.

## The approval
One approval, one SHA. The person sees four short things: intent, requirements, boards, a plain plan summary. Everything else is an exit code or the platform. The gallery is reviewed once, from the release PR, and stops nothing.

## Stop and ask
- A decision the run cannot take itself (not reversible, outside the approved requirements and delta, a credential, money, a destructive migration) is parked: the milestone is `PARKED` (draft PR, never merged, options in plain words) and the run goes on. A reversible one inside an approved requirement is decided and logged (`DECIDED`). One milestone never stops the run: only a missing credential or tool, money, an irreversible act or nothing runnable left ends it `BLOCKED`.
- A limit hit in a milestone is not a stop. A security FAIL past `securityRounds` or a gap past `gapRounds` is a round the run grants itself (`DECIDED`, 3 security and 5 gap rounds at most). Past those ceilings the milestone still ships when the plan has `integration` and a later milestone exists: the finding is `CARRIED` into that milestone, fixed there first, and `RESOLVED`. Otherwise (last milestone, or a merge straight into base) it is parked. Open `CARRIED` lines keep the release PR from auto-merging.
- Scope grows beyond the approved intent and delta, or a fix needs files or tests outside the milestone's `mayTouch` (or a gap past its ceiling that cannot carry): the milestone is parked: `PARKED <M>: owner approves plan revision for <finding>. Options: ...`.
- The merge gate is missing or unreadable: the owner merges by hand.
- A CI file, spec, ADR or scenario must change: only the owner decides, and the coordinator makes the change, never a builder.
- Verifier and builder disagree after 3 passes.
- A preflight command fails: `BLOCKED: <tool or credential> missing: <exact fix>`.
- State at any stop is `SHIPPED`, `HOLD`, `PARKED` (every milestone done or parked, one parked), `INCOMPLETE` or `BLOCKED`, appended to the plan's progress log.

## References (read when the station needs it)
- `references/intake.md`: station 0, script delivery. `references/files.md`: layout, lifecycle, old repos.
- `references/grilling.md`: method, question tree, questions learned from BLOCKED runs. Station 1.
- `references/intent-template.md`, `references/spec-standard.md`: intent file; delta format, EARS, journeys, design mapping, holdouts, bug specs. Station 1.
- `references/plan-standard.md`, `references/plan-template.md`, `references/plan-small-template.md`: every key of the JSON block, a filled plan, a small plan. Station 2.
- `references/run-stations.md`: build, verify, ship, learn, the gap lane, known limit. Stations 3 to 6.
- `references/goal-briefing.md`: goal line, merge rules, `--all`, hold under `--all`, gap lane, bug flow, max-turns math (eval harness only).
- `references/review-policy.md`, `references/ux-checks.md`, `references/slop-checks.md`: Important versus Nit; per-screen UX checks and the AI slop list (the verifier agents carry a copy).
- `references/approval-brief.md`: the plain-language approve.md for plannotator.
- `references/research.md`: why each rule exists, with sources. Read before changing a rule.
- `references/board.md`: where things stand. The `factory-status` mod shows a status line and a pane in the session; `factory-board.py install` runs a local board across projects with a "needs you" column.

## Scripts
Run from `<repo>/.factory/`, where the SessionStart hook keeps them equal to the plugin's copies:
- `check-plan.py <plan.md> [--all] [--approved <sha> [--owner <owner sha>]]`: validates the plan, delta and intent, and that the approved files did not change (only appended progress entries may differ). With `--all` it also prints `PLAN-NEXT ...` when later milestones have no tasks. With `--owner`, `<sha>` is the run's own decided revision and may differ from the owner's plan only by `DECIDED` test entries. Prints `PLAN NOTE` lines for unowned tests that reference a task's file.
- `goal-brief.py <plan.md> <M> --approved <sha>` or `<plan.md> --all --approved <sha>` (the ready milestones): kickoff file (from `kickoff.md`), `/goal` line, run command. The plan path is repo-relative.
- `task-step.py target|start|pin|finish|gate|status <plan.md> <M> [<T>] --approved <sha>`: the coordinator's per-task mechanics; reads the approved plan and derives checked commits from git.
- `test-integrity.sh <worktree> <base-ref> [plan.md [--task <id> | --milestone <id>] [flags]]`: touched tests, paths outside the task (plus the logged gap rounds inside `mayTouch`), CI, `.github/`, `.factory/`, plan, baselines, spec, skips and added lint suppressions, and for every existing test a task may edit, anything but add-only changes (no test block removed, no fewer assertions, no new skip, no looser matcher, no longer timeout). The flags are in its header.
  Flags are documented in its header.
- `factory-status.py --json [--roots DIR ...]` or `--repo DIR --line`: reads plans, progress logs, state files and open PRs; stores nothing. The board reads the `QUESTION`, `ANSWERED`, `DECIDED`, `VERIFY` and `ERROR` log lines (references/board.md).
- `factory-board.py serve|install|uninstall [--dry-run]`: the local read-only board on 127.0.0.1, with a macOS notification when something needs you.
- `migrate-name.py <repo> | --home`: one-shot rename of a pre-0.3.0 repo or home folder; commits nothing.
