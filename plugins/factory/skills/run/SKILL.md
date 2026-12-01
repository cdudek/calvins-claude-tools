---
name: run
description: Runs a lit software factory for product managers, product engineers and UX designers, alone or together. One command, /factory:run <slug> [intent]: grill, write intent, delta, scenarios and plan, approve once, launch one /goal, learn, and continue a change from where it stands. Use when the user says "factory", "/factory:run", "run the factory on", or "spec this with the factory". Skip for ordinary feature work that does not name the factory.
user_invocable: true
allowed-tools: "Bash(python3 *hooks/sync-scripts.py*)"
---

# factory

A lit factory. The person approves intent, requirements, plan and design boards once, never raw diffs. One `/goal`, pasted into the session the owner is already in, then finishes what can be done and lists the rest: it never ends because one thing cannot be done. Branch protection and required CI decide the merge. Every escaped failure improves the harness.

## The command
One command, `/factory:run`. The slug starts with the date: `2026-11-24-saved-searches`. Branches, worktrees and folders all use it. If an argument is missing, ask once.
Step 0 of every call, before anything else: if `changes/<slug>/plan.md` is not in this checkout, find the worktree whose branch holds it (`git worktree list`, then `git cat-file -e <branch>:changes/<slug>/plan.md`, newest `milestone/<slug>-M*` first; `task-step.py` and `goal-brief.py` print `the plan is on <branch>` and the worktree on a missing plan) and work there: `cd` into it for every command of this call. Tell the owner in one line only when the owner's own session has to be in that worktree for the `/goal`. Then run `python3 "${CLAUDE_PLUGIN_ROOT}/hooks/sync-scripts.py" </dev/null` in the repo, the same sync the SessionStart hook runs, so a session that started before a plugin update never writes the goal from stale `.factory/` scripts; if it prints a line, tell the owner to commit `.factory/`.
- `/factory:run <slug> <one-line intent>`: a new change. Stations 0 to 2: intake, grill, write, plan, approve.
- `/factory:run <slug>`: continue a change, by the same person or another. Read `changes/<slug>/` and the plan's progress log. Reconcile with git and PR state: the merge SHA and PR state come from `gh pr view <n> --json state,mergeCommit` or git, never from the log. Then do the next step only:
  First run `python3 .factory/check-plan.py changes/<slug>/plan.md --all --approved <sha>` and tell the owner its result in one line ("M3b to M6d ready, M7 to M13 without tasks") before anything else. Route on its output, not on reading the plan:
  1. Files missing or open (`PLAN FAIL` on intent, delta or plan content, or `[NEEDS CLARIFICATION`): continue the grill (station 1).
  2. Not approved, or changed since the approved SHA: ask for the approval (station 2). The skill commits the approved line and uses that SHA itself; the owner never sees or types it.
  3. Ready milestones not shipped yet and the run is not parked: prepare and print the `/goal` line (station 3). Do not grill. A plan approved before 0.15.0 has no `continueOnOpen`, so one open item in a milestone holds every later one: first propose a revision that adds `"continueOnOpen": true` (and a `decision4` level for each ready milestone that lacks one), get it approved (station 2, in plannotator when `approval` says so), and brief with the new SHA. Never tell the owner later milestones keep building while the plan lacks it.
  4. The run is parked (`task-step.py done` prints `DONE PARKED`, or `items` lists open items): settle the open items first, see "Resume a parked run" below, then prepare and print the `/goal` line.
  5. Every ready milestone shipped and a `PLAN-NEXT` milestone remains: plan only that milestone's tasks (`references/plan-standard.md`; grill only for a decision the plan and delta leave open), get the revision approved (station 2, in plannotator when the plan's `approval` says so), then prepare and print the `/goal` line.
- Auth failure, exhausted credit or context overflow clears a goal: `/factory:run <slug>` starts a new one from the progress log. Every final `INCOMPLETE` message of a run ends with "to continue: /factory:run <slug>", every final `PARKED` one with "to continue: /factory:run <slug> <your answers, e.g. 1a 3b>".

### Resume a parked run
1. Run `task-step.py items --sheet` and `task-step.py runnable` (both with `--approved <sha>`). `items --sheet` prints the same decision sheet `done` printed when it parked: `DELIVERED`, numbered `DECISION k (<id>[, also <ids>]) ... | options: a) .. | b) ..` lines (owner questions only, equal questions folded), `RELEASE <id>` (the owner-action checklist), `WAITING` (waits are never owner items) and `RUN`. Each `WAITING` line names what it waits behind.
2. The owner answers the sheet in one message: `/factory:run <slug> 1a 3b` (decision number plus option letter) or by item id (`plan-next-39 b`). Map each answer to its item id from the sheet (rerun `items --sheet` in a new session; the numbering is the open-item order). Without an answer, one AskUserQuestion dialog per DECISION line (each is owner-class by construction) with its options, recommended first. Answering a head item also answers the ones folded under it (`resolve` records a resolve for each, evidence `folded under <id>`).
3. Record the answers the way every owner answer is recorded. An answer that only discharges an item (the owner did the action, supplied the credential) becomes an `ownerDone` entry (`{"item": <id or action text>, "what": ...}`) in a revision the skill commits: the dialog answer is the approval, and that commit's SHA is the one the run uses. An answer that changes scope (a follow-up task, a retry, a dropped requirement) is a plan revision that goes through the normal approval (station 2).
4. Prepare and print the `/goal` line (station 3). A run that is not parked, with a `launch` for the current approval already in the ledger, skips straight to printing the `/goal` line.

## The process, for every size
1. **Grill.** Rounds of at most 5 numbered questions, each with a recommended answer, until no decision is open. Subagents look up facts. Method and question tree: `references/grilling.md` (or `mattpocock-skills:grilling` when installed).
2. **Write.** `intent.md`, `delta.md`, the holdout scenarios and `plan.md`. A bug or small feature is a plan with `kind` and one milestone with one task, from `references/plan-small-template.md`.
3. **Approve once.** The person approves all of it together. The approval is the commit SHA at that moment. It includes the decide-or-open rule (`references/goal-briefing.md`): during the run, a question whose recommended option is reversible, inside an approved requirement and inside the delta, and touches no protected path, is decided (`task-step.py decide`), never asked, and the final report lists every one so the owner can reverse it; anything else becomes an open item and the run goes on.
4. **Run one `/goal`.** Every ready milestone (`--all`: up to the first without tasks) unless the owner names one milestone. You do all the preparation in this session, load the kickoff into your own context and end with one line, `/goal <condition>`, for the owner to paste into this same session (a skill cannot start `/goal` itself). A question is decided (reversible, inside an approved requirement, no protected path) or opened: the run keeps building what does not depend on it. The only end is `task-step.py done` printing `DONE SHIPPED` or `DONE PARKED`, computed from the ledger: nothing runnable left, every requirement delivered or listed. A finding inside an approved requirement goes to the gap lane.
5. **Learn.** An open item that grilling could have prevented becomes a new question in `references/grilling.md`.

## Who decides
**Dialog only for owner-class questions:** product direction, scope (what is in or out), release, launch or audience, money, irreversible production acts, credentials. Nothing else gets `AskUserQuestion`, in planning or anywhere in this skill.
- **Every technical call takes the recommended option** and goes into the **Decided for you** section of the approval brief (`references/approval-brief.md`): one line each with the call, what was chosen, one clause why, and the alternative. The owner can overrule any of them at approval; that is the one place they see them.
- **Widening a milestone's files for an approved requirement is a technical call**, decided by the run and listed under **Decided for you**: `task-step.py widen <plan> <M> --files a,b --req R --why W` records a ledger grant (no plan edit, so no protected-path block). `finish` and `gate` honour the grant next to the plan's `mayTouch`. Limits, enforced by the command: `R` is a requirement the milestone covers; exact new files or non-test source files only (an existing test file is the owner's, so is a migration already integrated; a new forward migration file is fine); never a protected path; it never lifts `gapRounds` or the 3 security rounds.
- **Housekeeping is never a question** (worktree cleanup, branch pruning, stale files). Remove only what is clean and already contained in a kept branch (`wt remove` without `--force`), never discard uncommitted files, leave the rest untouched and name what was kept in one line at the end.
- **A failing check or gate is never a question.** Read why it fails. Code wrong: fix the code. Check wrong (false positive) in a repo the owner owns: fix the check there in its own PR and re-pin; not owned: open an item. Only the step that needs that check waits. Never "merge as is" around a red check, never rename files to dodge a rule.
- **A preference the owner already answered** (where to approve, which UX checks) is reused, never asked again: ask once per repo, record it in the change folder (`approval`, `uxChecks` in the plan; `references/grilling.md`).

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
- Run `python3 .factory/check-plan.py changes/<slug>/plan.md`, with `--all` when the run will be `--all`. It must print `PLAN OK`. Resolve every `PLAN NOTE` before approval: each names an existing test that references a task's file and that no task owns. Put it in the task's `allowTestEdits` (with a `testChanges` entry when a requirement changes what it asserts) or say in the plan that it is kept. The note only sees tests that import or name the file: e2e flow specs often have no such link, so also ask, for every requirement that changes existing behaviour, which existing unit and e2e tests assert the old behaviour, and put each into `allowTestEdits`/`testChanges` or note it as kept. What still slips through is covered by decide or park at run time. Run every `preflight` command now. A `hold` under `--all` needs `integration` (each milestone is merged into the local integration ref; the run ends PARKED with an `owner-action` item); without `integration` settle owner actions during grilling.
- One fresh plan review by Codex `gpt-6.2-astra`, correctness against the intent and delta only. It checks the riskiest step and the options rejected in Risks. On a risky milestone it also asks "how can this leak?" against the `rule`: every way found becomes a case in the `ruleTest` task now, not a security finding later. Apply `references/review-policy.md`. When `codex` is absent, skip it.
- **PRs: one per milestone, nothing else.** Where Actions minutes cost money there is no plan PR: commit intent, delta, plan, `.factory/` and any new ADRs (as `proposed`) on milestone 1's branch, push it without a PR, and they merge with milestone 1's PR.
  - Elsewhere a plan PR on `plan/<slug>` holds them.
- Check every new ADR number is unused on the base.
- **The approval.** The person approves intent, delta, plan and boards together.
  - With `"approval": "plannotator"` and `command -v plannotator` succeeding, write `changes/<slug>/approve.md` (`references/approval-brief.md`) and open it with `plannotator annotate changes/<slug>/approve.md --gate --json` in the background (it waits for the owner; how to read the decision: `references/approval-brief.md`). Only `"decision":"approved"` is the owner's approval; annotations go into the plan, then a new brief and a new round. Never ask for this approval in chat as well. The same holds for every later approval of the change: a revision, a `PLAN-NEXT` milestone, a scope change after an item is answered. Without the CLI, or when the call fails, say so in one line and ask in chat.
  - Set new ADRs to `accepted` first, so milestone 1 carries the exact approved blobs.
  - Commit, then record the SHA (`git rev-parse HEAD`) as `approved: <sha>` in the plan's first progress entry.
  - Changed scope later means a new revision and a new approval.

### 3 to 6. Build, verify, ship, learn
The run happens in this same session, under a `/goal` the owner pastes. The owner never runs `goal-brief.py`, a `claude ...` command or handles a SHA. When the plan is approved (station 2), or the parked run is settled, do all of this yourself:
1. Refresh the task files (a read-only agent checks each task's `files` and `allowTestEdits`; record the result as a revision, `references/goal-briefing.md`) and cut the first milestone: `wt switch -c milestone/<slug>-<first M>` from a fresh base.
2. `python3 .factory/goal-brief.py changes/<slug>/plan.md --all --approved <sha>` (with `<M>` instead of `--all` only when the owner names one milestone). It writes `kickoff-all.md` (`kickoff-<M>.md`) and prints the `GOAL` line. When every ready milestone is already merged it briefs an items-only run (answered items, the release, `done`).
3. `python3 .factory/task-step.py launch changes/<slug>/plan.md --kickoff <kickoff file> --relaunch "/factory:run <slug>" --approved <sha>`.
4. Read the kickoff file so it is in your context (no new session, no launch flag). You are the coordinator from here on.
5. END with exactly one fenced block holding one line, the `GOAL` line, as the last thing you print, and nothing after it. Never hand-write it, never print a `claude ...` command, a `goal-brief` command or a SHA. Never start the run yourself: only the owner's paste starts it.

The run, in short (every command is `python3 .factory/task-step.py <command> <plan.md> ... --approved <sha>`; every FAIL ends with a `NEXT:` line: `DECIDE`, `OPEN <command>`, `RETRY <counter>` or `FIX <command>`):
- Start: `launch` (writes the kickoff path, owner SHA and the `/factory:run <slug>` continue line to the ledger; the skill already ran it, a repeat is harmless), `preflight` (a failing entry gets one fix, then a `credential` item that holds back only what needs it).
- Loop: `runnable` lists the tasks that can start; each runs in a `factory:builder` subagent in the foreground (a hook denies background agents) through `start`, `finish`. `gate` runs the suites on the candidate and the base, detached and checkpointed (exit 3 PENDING: call again). The verifier's saved report goes through `verify`; `integrate` merges the milestone into the local integration ref.
- Items: `open` records anything the run may not or cannot settle, `resolve` closes it when its evidence exists, `decide` records a reversible in-scope call. The coordinator never writes ledger state by hand.
- Verify: per-task integrity, the gate, `factory:verifier` (hidden tests selected by `covers`, all of them on the last milestone), a security review on a risky milestone (`review`), `factory:ux-verifier` on a UI milestone. Each FAIL is labelled `bug` or `gap`; up to `gapRounds` gap rounds per milestone (default 3, 5 at most), inside `mayTouch`; spent budgets print `NEXT: OPEN`.
- Ship: with `integration` nothing is pushed until the release step; then one PR into base and `release-merge`, which never merges: it hands the PR to the owner (`HANDOFF <url>`). Production acts are never part of a run: the hook denies them and the step becomes an `owner-action` item.
- End: `done`. `DONE SHIPPED` (every requirement delivered and the release PR handed to the owner, still open and unchanged, or merged by them) or `DONE PARKED` (nothing runnable, items open, listed). The delta reaches `specs/` only on `DELTA APPLY`.

Every rule, with the merge matrix, the bug flow and the learn loop: `references/run-stations.md` and `references/goal-briefing.md`.

## Models and effort
Defaults: Sonnet 5.5 medium for the coordinator, Sonnet 5.5 high for builders (the eval grid: cheaper and faster than medium at the same solve rate); stations 0 to 2 run at high effort. Verifier, advisor and second opinions: Opus 5.5 high. Codex doing work: `gpt-6.2-sol` high; Codex advisory:
`gpt-6.2-astra` high, run as `codex exec -m <model> -c model_reasoning_effort=high -s read-only --ephemeral '<prompt>' </dev/null`: codex reads an open stdin and waits forever; a failed or killed codex run falls back to the Opus agent. A task's `effort` or `model` and a milestone's `verifier` in the plan override the default.

## The approval
One approval, one SHA. The person sees four short things: intent, requirements, boards, a plain plan summary. Everything else is an exit code or the platform. The gallery is reviewed once, from the release PR, and stops nothing.

## Decide or open
- **Decide** what is reversible, inside an approved requirement and the delta, and touches no protected path (`specs/`, `delta.md`, `intent.md`, `.github/`, `.factory/`, hidden tests, test, lint and build config, the plan's `protected` globs). `task-step.py decide` records it; the plan changes only in `files`, `mayTouch`, `allowTestEdits` and `testChanges`, each entry citing a `req` its task covers.
- **Gap in an approved requirement.** A clarification inside an approved requirement (an edge case, an error state, a detail the delta leaves open; it contradicts no requirement and touches no hidden test) is decided by the coordinator, never a builder: append `- addendum-<n> (req-<id>): <text>` to the `## Addenda (decided during the run)` section at the end of `delta.md` (the approved-files check and test-integrity accept appended addenda and still refuse any edit to an existing delta or addendum line), commit it, record it with `task-step.py decide --revision <that commit>`, and build against it. It is listed under **Decided for you** on the release PR and in the final message, so the owner can revert it. **New behaviour or a changed meaning** is not a gap: write the proposed delta patch and the tasks it needs into the change folder (`proposed-<n>.md`, not applied), open one `spec` item that points at it (`task-step.py open --kind spec --options "Approve this spec change|..." --what "..."`), and let only the dependent tasks wait. At the next `/factory:run` the parked-run dialog for that item offers "Approve this spec change" first; approval applies the patch as a plan revision (station 2) without a new grill. Applying the patch is the coordinator's work from the prose; no script applies it.
- **Widen before you open.** A fix that needs one more file outside the milestone's `mayTouch` is `task-step.py widen` (see "Who decides"), listed under **Decided for you**. An item "approve the files in a plan revision" is only for what `widen` refuses: an existing test file, an integrated migration, a protected path, a requirement the milestone does not cover.
- **Open** everything else, with options in plain words, recommended first: `task-step.py open --kind <kind> --options "a|b" --what "..."`. The run goes on with what is still runnable. Kinds: requirement, security, suite, credential, paid, billing, owner-action, plan-next, spec, spec-conflict, release, verify, ci, builder, setup, ux, other.
- **Retries are counted by scripts.** A spent budget prints `NEXT: OPEN <command>`; a retry never repeats past its budget. `open ... --retry <M>` takes the rest into that milestone as its next gap round.
- **Limits are not stops.** Security rounds past `securityRounds` (3 at most) and gap rounds past `gapRounds` (5 at most) are rounds the run grants itself with `decide`; past the ceiling the requirement or guarded task becomes an open item and the run goes on. An open security item keeps every PR into base for the owner.
- **Money.** `spend: none` keeps everything local (a push that starts paid CI becomes a `paid` item); `release-pr` allows the one release push.
- **Missing tool or credential:** one reversible fix, then a `credential` item holding back only the steps that need it.
- **A CI file, spec, ADR or hidden test must change:** an open item; only the owner decides, and the coordinator makes the change, never a builder.
- **Migration rules** are for information: listed on the release PR, never an item.
- **The end** is `task-step.py done`: `SHIPPED` or `PARKED`. `INCOMPLETE` is only the `goalTurns` runtime limit; every progress entry and every final `PARKED` or `INCOMPLETE` message ends with `to continue: /factory:run <slug>`, which resumes from the ledger.

## References (read when the station needs it)
- `references/intake.md`: station 0, script delivery. `references/files.md`: layout, lifecycle, old repos.
- `references/grilling.md`: method, question tree, questions learned from runs that opened items. Station 1.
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
- `goal-brief.py <plan.md> <M> --approved <sha>` or `<plan.md> --all --approved <sha>` (the ready milestones): kickoff file (from `kickoff.md`) and the `/goal` line, for the skill to use (the owner never runs it). The plan path is repo-relative.
- `task-step.py <command> <plan.md> [<M> [<T>]] --approved <sha>`: the coordinator's mechanics and the ledger (git ref `refs/factory/<slug>/ledger`). Per task: target, start, pin, finish, gate, review, status. Per milestone: verify, decide, drop, refresh, integrate. Plan-wide: launch, preflight, open, resolve, items, runnable, done, release-merge. The header lists every flag. `ledger.py`, `compare.py` (test comparison), `spec-patch.py` (the exact spec patch) and `scrub.sh` (takes production credentials out of a command's environment) sit beside it.
- `test-integrity.sh <worktree> <base-ref> [plan.md [--task <id> | --milestone <id>] [flags]]`: touched tests, paths outside the task (plus the logged gap rounds inside `mayTouch`), CI, `.github/`, `.factory/`, plan, baselines, spec, skips and added lint suppressions, and for every existing test a task may edit, anything but add-only changes (no test block removed, no fewer assertions, no new skip, no looser matcher, no longer timeout). The flags are in its header.
  Flags are documented in its header.
- `factory-status.py --json [--roots DIR ...]` or `--repo DIR --line`: reads plans, progress logs, state files and open PRs; stores nothing. The board reads the ledger ref first (open items by kind, decisions, verification) and falls back to the `QUESTION`, `ANSWERED`, `DECIDED`, `VERIFY` and `ERROR` log lines of older runs (references/board.md).
- `factory-board.py serve|install|uninstall [--dry-run]`: the local read-only board on 127.0.0.1, with a macOS notification when something needs you.
- `migrate-name.py <repo> | --home`: one-shot rename of a pre-0.3.0 repo or home folder; commits nothing.
