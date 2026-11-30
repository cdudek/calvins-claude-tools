# Goal briefing: three separate pieces

`/factory:run` calls `.factory/goal-brief.py changes/<slug>/plan.md <M> --approved <sha>`, which writes all of it from the approved plan. The owner never runs it and never sees `<sha>`, the commit the person approved. Never hand-write a goal line.

| Piece | Holds | Never holds |
|---|---|---|
| `plan.md` | scope, requirement-to-proof mapping, milestones, risks, progress log | chat history, standing policy |
| `kickoff-<M>.md` | how to run this milestone: the `task-step.py` commands in order, per-task worktree commands, owned files, checks, verify order, release, progress entry | the end state |
| `/goal` line | the end states first, the proof in the transcript, a turn clause | process text: steps, who builds what, style |
| `test-integrity.sh` (exit code) | zero-exception rules: builders cannot change existing tests, CI or spec; every path stays inside its task | anything with exceptions |
| `--max-turns` (`--headless`, eval harness only) | the hard circuit breaker, computed by goal-brief.py; no spend cap | |
| Turn clause in the goal | the bound of an interactive run: the run itself ends INCOMPLETE | |
| CI and branch protection | the merge | |

Why the goal line stays short: after every turn a small model judges it against what the conversation shows. It does not run commands or read files. Every process clause is one more thing it can misjudge.

## The goal line
It starts "Met when any one of these is true." and lists numbered end states, in this order. The end states come from `task-step.py done` (computed from the ledger), not from the coordinator's own words:
1. **SHIPPED:** the transcript shows `done` printing a line that starts with `DONE SHIPPED` (`merge=<sha>`, `handoff=<url>` or `scope=<M>`), and the last message starts with SHIPPED and repeats it; a UI milestone's UX verdict is in the transcript too.
2. **PARKED:** the transcript shows `done` printing `DONE PARKED <n> open` (nothing runnable, items open), and the last message starts with PARKED, lists each `ITEM` line with its options and ends with `to continue: /factory:run <slug>`.
3. **INCOMPLETE:** after `goalTurns` turns (the runtime limit), the last message starts with INCOMPLETE, names the next step and ends with `to continue: /factory:run <slug>`.

The line is one line, short on purpose: it names `task-step.py done` without the plan path or the SHA (the evaluator reads `done`'s output in the transcript), and a PARKED message also ends with `to continue: /factory:run <slug>`.

## Starting the run
- **File refresh first:** before `goal-brief.py` runs for a milestone, a read-only agent checks each task's `files` and `allowTestEdits` against the current tree (moved or renamed files, files the requirement obviously needs, existing tests the change will break). The coordinator records the result as a plan revision before cutting the milestone: under the standing approval, or, when it only adds `files`, `mayTouch`, `allowTestEdits` and `testChanges` entries with `DECIDED` reasons, as a decided revision (see Decide or open).
- **Where:** the milestone worktree on `milestone/<slug>-<M>`, cut from a base that already holds the approved plan (or on milestone 1's branch where the plan lives there).
- **Whole plan (default):** `goal-brief.py <plan.md> --all --approved <sha>`. `--all` means every ready milestone: the milestones in plan order up to the first one without tasks (`check_plan.ready_prefix`); the first milestone must have tasks. When some have none yet, the goal names the range (`milestones M1 to M6d`), lists only their requirements, opens no release PR (with `integration` the run ends after the last ready milestone merges into it), and the kickoff has the coordinator append `PLAN-NEXT <id>: <ids> without tasks` to the progress log with the last progress entry; goal-brief prints the same line in a `PLAN-NEXT` section. The run never starts an untasked milestone. It prints one kickoff and one goal. The coordinator runs the milestones in order and, at each milestone start, re-reads the pinned plan and the progress log.
- **One milestone:** `goal-brief.py <plan.md> <M> --approved <sha>`, only when the owner names one.
- **Hold under `--all`:** allowed when the plan has `integration`, refused otherwise. Milestones keep merging into the local integration ref; only the merge into base waits for the owner's action, which `done` lists as an open item.
- **Start (default):** `/factory:run <slug>` runs in the session the owner is already in. It does all preparation (check, approval, `launch`, file refresh, milestone cut, `goal-brief.py`), reads the kickoff file into its own context and ends by printing one fenced line, the `/goal` condition, for the owner to paste into the same session (a skill cannot start `/goal`). The progress log keeps a run resumable. The skill never starts the run itself. "Unattended" means the run finishes without needing the owner mid-run, in a session the owner watches. The turn clause in the goal is the only bound (no `--max-turns`, no spend cap). No `claude ...` command, no `goal-brief` command and no SHA is ever given to the owner.
- **Eval harness:** `goal-brief.py ... --headless` prints the old `claude -p ... --max-turns N ...` command; only `tools/factory-eval/run_eval.py` uses it. Nothing in the owner's path reads it.
- **A gallery stops nothing.** The ux-verifier checks UI milestones against the boards approved at the single approval, and writes `evidence/<M>/gallery.md`. The person reviews the gallery once, from the release PR.
- **After INCOMPLETE, a crash or an answered item:** the owner runs `/factory:run <slug>` (also the last line of every progress entry and of every PARKED or INCOMPLETE message). On a parked run it first asks one dialog per open item, ranked by the tasks waiting behind it; a discharge becomes an `ownerDone` entry (the answer is the approval), a scope answer goes through the normal approval. Then it regenerates the kickoff, runs `launch` and prints the `/goal` line again. The ledger tells the run where it stands.

## Standing approval
- **File:** `changes/<slug>/standing.md`, optional, written by the owner's decision. When it exists in the approved commit, `goal-brief.py` puts it in the kickoff verbatim as `## Standing approval (owner)`. Nobody re-appends it by hand after a regeneration.
- **Source:** read from the approved commit, never from the working file. `check-plan.py --approved` fails when `standing.md` changed, appeared or vanished since that commit, like intent and delta.

## Preflight and the kickoff's stance
- **Integration branch:** when the plan has `integration` and neither the local integration ref nor origin has it, `goal-brief.py` seeds the local integration ref (the comparison target) at the fork point of the approved SHA and `base`; milestone 1 carries the approval, so it need not be on `base`. Nothing is pushed. It prints a `PREFLIGHT` section saying which case it was.
- **Stance:** every kickoff says the run finishes what can be done and lists the rest. The run does not depend on any user's global instructions.

## Merge rules
- **The run never merges into base.** `task-step.py release-merge` re-reads the PR head SHA, base OID and required checks, requires the PR head to equal the local release candidate and the gate receipt's base to equal the PR's base OID, then records the handoff (PR number, head SHA, base OID, code SHA) and prints `HANDOFF <url>`. It refuses while an item is open, an owner action exists or `hold` is set. `done` re-checks the recorded PR through `gh` every time: a stale or closed PR is not shipped and schedules a new handoff.
- **With `integration`:** milestones merge into the local integration ref (`integrate`), each cut from its tip. No PR and no remote CI per milestone. The one release PR (pushed from the local ref into base) runs the full CI.
- **The release PR** is always merged by the owner (`merge: auto` means only "handoff ready to merge"; a risky milestone, `deployOnMerge`, an Answer level or `merge: owner` change nothing the run does): the run ends `DONE SHIPPED handoff=<url>` while that PR is open, unchanged and merge-ready.
- **Without `integration`:** each milestone's PR into base gets its own readiness check (its accepted tasks verified, no open item of that milestone) and is handed to the owner, who merges it. The handoff records an `owner-action` item with the PR, head and base; the next milestone waits until `done` reconciles the real merge as already built (`gh pr view --json mergeCommit,headRefOid,baseRefName`).
- **Paid repos (Actions minutes cost money):** a multi-milestone change always sets `integration`; `spend: none` keeps everything local and a push that would start paid CI opens a `paid` item.
- **With a `hold`:** no PR is opened and nothing merges into base. The plan's `hold` is an `owner-action` item and the run ends `DONE PARKED` with it listed.

## Plan gaps (the gap lane)
- **Label:** the verifier marks each FAIL `bug` (the code misses an approved requirement; back to the builder) or `gap` (the fix needs files no task owns, or an existing test asserts the old behaviour).
- **Build-time gaps:** the lane also opens when a builder, not only the verifier, reports that delivering an approved requirement needs a file no task owns, or an edit to an existing test. The builder only reports the need; it never writes the log line. The coordinator decides whether the need is inside an approved requirement and `mayTouch`, then writes and commits the `GAP-FIX` line itself, without waiting for the verifier. Same rules, same log line, same `gapRounds` cap. `tests=` stays allowed for build-time gaps, and every `tests=` entry, from any source, must pass the add-only gate in `test-integrity.sh`: that gate is the independent check on test edits. A test block that an approved requirement renames or makes obsolete is not a gap: it goes into the task's `testChanges` (see `plan-standard.md`), approved with the plan or by a self-approved DECIDED revision (see Decide or open).
- **Approval:** a milestone may carry `mayTouch`, path globs the owner approves with the plan, and `gapRounds`, how many rounds it may use (1 to 5, default 3). Together they are the only widening of scope an unattended run gets.
- **A `gap` inside an approved requirement, every file matching `mayTouch`:** the coordinator appends `GAP-FIX <M> round=<n> files=<a,b> tests=<c,d>` to the plan's progress log and commits it, then runs one fix task `<M>-gap<n>` with exactly that round's files like any task, then reruns integrity and the verifier. `<M>-gap` is an alias of round 1.
- **Board and progress log:** the board reads the ledger ref first (`git show refs/factory/<slug>/ledger:ledger.jsonl`): open items by kind, decisions, verification. Older runs fall back to these one-line formats in the progress log: `QUESTION <M> <id>: <text>`, `ANSWERED <M> <id>: <answer>`, `VERIFY <M> PASS <sha>`, `VERIFY <M> FAIL <sha> <req-ids>: <one-line reason>`, `DECIDED <M> <id>: <option> (<why>)`, `ERROR <M>: <one line>`. An optional leading `HH:MM` stamps a line. Every progress entry of a 0.15.0 run ends with the relaunch command. `[NEEDS CLARIFICATION: ...]` in delta.md also shows as an open question.
- **Rounds:** numbered 1 to n, each once. A legacy line without `round=` counts as round 1. More rounds than `gapRounds` fail the check.
- **Integrity:** `test-integrity.sh --milestone <M>` reads every `GAP-FIX` line from the plan at HEAD and keeps only paths that match the approved `mayTouch`. `mayTouch` and `gapRounds` come only from the plan at the approved commit, never from HEAD or the working file, so `--task <M>-gap<n>` requires `--approved` like `--milestone`. An invalid `gapRounds` is an error, not the default; `--task <M>-gap<n>` is scoped to exactly that round's line. A line cannot widen scope beyond `mayTouch`.
- **Everything else** (a gap past the ceiling of 5, a file outside `mayTouch`, a gap outside an approved requirement, no `mayTouch`) is an open `requirement` item naming the files (see the next section). The run goes on.

## Decide or open
Questions come up mid-run that grilling did not foresee. The approval of the plan includes this rule, with or without a `standing.md`. The run never asks and never stops: it decides or opens, and goes on with what is still runnable.
- **Decide:** a question whose recommended option is reversible, inside an approved requirement and the delta, and touches no protected path. `task-step.py decide <plan> <M> --what W --why Y --revision <sha>` records it. When the option changes an existing test (a requirement changes the behaviour a block asserts, or its setup) or a task's files, the coordinator commits a plan revision: only the json block changes, by an added `files` path, `mayTouch` glob, `allowTestEdits` path or `testChanges` entry, each citing a `req` the task covers (`decided: [{file, req, why}]` for files, `req` on a `testChanges` entry, `decided: [{mayTouch, req, why}]` for globs), with a `why` starting `DECIDED`. A removal needs `removed: [cases]` and a replacement in the same task: `{file, deleteFile: true, removed, why}` or `{file, jsonKey, remove: true, removed, why}`.
- **The revision is current from then on.** The scripts pick the newest `decide` revision themselves (`--approved <revision> --owner <owner sha>` to `check-plan.py` and `test-integrity.sh`); the coordinator keeps passing the owner's sha to `task-step.py` and runs `refresh <M>` so active task branches contain it. The self-approval is checked by `check-plan.py <plan> --approved <revision> --owner <owner sha>`: the revision must descend from the owner's commit, delta.md, intent.md, standing.md and the text before the json block must be unchanged, and the block may differ only in the whitelist keys (`files`, `mayTouch`, `allowTestEdits`, `testChanges`; every other key, `spend`, `continueOnOpen`, `production`, `protected` included, is protected by construction). The approved-content exemption covers only paths the owner's approval itself changed. A verifier FAIL on a decided test change drops the decision (`drop`) and opens an item.
- **The verifier** checks each changed or removed test block against the requirement the decision names. A block that goes without a requirement behind it is an Important finding.
- **Protected paths are never self-approved**, a change opens an item: `specs/`, `delta.md`, `intent.md`, `.github/`, `.factory/` (except the hook's own sync), the hidden holdout set, test, lint and build config (`vitest.config.*`, `tsconfig*.json`, `pyproject.toml`, the `scripts` key of `package.json` ...), the plan's `protected` globs. Baselines (`baselines`: path to `lower-is-better` or `higher-is-better`) may improve or be renamed without a change of content; anything else opens an item.
- **Always open:** an irreversible step, a destructive migration, a credential, money, anything outside the delta or the approved requirements, CI files, the spec, the hidden holdout set. A production act (deploy, `terraform apply`, a production `DATABASE_URL`, deleting production data, mailing real customers) is an `owner-action` item and never part of a run; the hook denies it.
- **Retry into a later milestone:** `open ... --retry <M>` takes the rest into that milestone's gap lane as its first gap round; it counts against that milestone's rounds and stays open when they are spent.
- **Extra rounds:** a security FAIL past `securityRounds` or a gap past `gapRounds` is decided, not asked: when the fix stays in the task's own files or `mayTouch` and inside an approved requirement, take the round (3 security FAIL rounds, 5 gap rounds at most; `test-integrity.sh` refuses a gap round past `gapRounds` without its `DECIDED gap-round-<n>` log line). Past the ceiling `task-step.py` prints `NEXT: OPEN <command>`: the requirement, or the guarded tasks of the milestone, become open items; an open `ruleTest` opens every guarded task of its milestone, kind `security`. The milestone's verified work still merges.
- **Budgets are counted by the scripts** as `attempt` records in the ledger (builder 3, ux 3, security 3, gap 5, flaky 1, preflight 1, setup 1, conflict 1, release fix 2, CI wait 30 minutes), so a worktree reset cannot clear them. `NEXT: RETRY` is printed only by a path that wrote an attempt.
- **The last milestone with nothing merged:** one verifier pass on the integration tip before `done`, so earlier delivered requirements count.
- **Answered items come back:** when the owner answers an open item, `/factory:run <slug>` turns the answer into a revision (an `ownerDone` entry for a discharge, a follow-up task in an existing or new milestone, or a `retry`); `goal-brief.py` then briefs an items-only run for milestones that are merged.
- **Reporting:** the final message (`SHIPPED`, `PARKED` or `INCOMPLETE`) lists every decision (`Decided:`) and every open item with its options, so the owner can reverse or answer any of them.
- **Prevented at plan time:** `check-plan.py` prints a `PLAN NOTE` for each existing test that references a task's file and no task owns, and grilling asks which existing unit and e2e tests assert the old behaviour (`references/grilling.md`, "Test edits"). What they catch is approved with the plan; this section covers the rest.

## Bug flow (`kind: bug`)
1. The builder's first commit holds only the failing test.
2. The coordinator shows it fails on the base and records that commit SHA.
3. The fix pass runs `test-integrity.sh ... --pin <that sha>`: the test file must keep the same blob.

## Facts the design rests on (code.claude.com/docs/en/goal, checked 2026-11-24)
- The evaluator runs when a turn ends and sees the condition and the conversation; it calls no tools.
- A goal ends when the evaluator says met, on `/goal clear`, on an unrecoverable error, or Ctrl+C in print mode. There is no built-in turn or token cap: bound it with a turn clause in the condition.
- While a subagent or background shell runs at turn end, the evaluation is skipped. The `guard-scenarios.py` hook denies `run_in_background` on Agent calls in a factory run (a background shell only delays the check to the next turn end); CI is waited on inside `release-merge`, which polls the required checks, keeps the 30-minute clock and prints `RETRY ci-wait` between calls (the kickoff never runs `gh pr checks --watch`: it would sit outside that clock).
- If Claude makes no tool use for several turns, the loop stops with the goal still set.
- `--resume` and `--continue` restore an active goal but reset its turn count, timer and spend baseline. Met or cleared goals are not restored.
- The condition can be up to 4,000 characters; the script refuses longer and the generated lines are about 400.
- `--max-turns` counts the coordinator's own tool turns, not goal turns and not subagent steps. A probe with `--max-turns 3` and six one-call steps stopped with `error_max_turns` after 4; a probe with `--max-turns 4` whose one subagent made 8 tool calls ended `success` at 2 turns (both 2026-11-24). The owner rejected a spend cap (`--max-budget-usd`, 2026-11-24).

## The circuit breaker, as math (eval harness only)
With `--headless`, `goal-brief.py` prints `--max-turns = SAFETY x STEPS_PER_DISPATCH x D`, where D is the worst-case number of agent dispatches the kickoff allows:

- `D = tasks x 3 + 3 + risky + ui`. Every task uses all 3 builder passes, the verifier runs once per pass, then one security review on a risky milestone and one UX verifier on a UI milestone.
- `STEPS_PER_DISPATCH = 10`, measured on a first beta milestone (2026-11-24): 148 coordinator tool calls for 15 dispatches (brief, integrity check, merge, fast checks, progress log).
- `SAFETY = 2`: a run that spends every allowed pass ends at about half the cap, while a coordinator looping on one step hits it.
- `--all`: the sum of each milestone's value.
- Examples: the template M1 (3 tasks, UI) gives 260. A real M1 (5 tasks, risky) gives 380; it used 148 across two sessions with all of T5's passes spent. A small change (one task) gives 120.
- Re-measure `STEPS_PER_DISPATCH` after five milestones, with the progress-log tally (`firstPass`, `planRevisionsAfterApproval`, `diffMatchesPlan`). Raise it only when a healthy run hit the cap.

## Rules
- `--all` in one session is the default: the milestones run in order under one goal; the kickoff is read into the session's context and the progress log keeps the run resumable after compaction.
- Run in auto mode with routine actions allowlisted in the user `autoMode` settings. Auto mode asks after three blocks in a row, which stalls a run.
- Auth failure, exhausted credit or context overflow clears the goal. The progress log is the source of truth for resuming.
