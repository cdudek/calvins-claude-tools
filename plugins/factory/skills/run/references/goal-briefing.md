# Goal briefing: three separate pieces

`.factory/goal-brief.py changes/<slug>/plan.md <M> --approved <sha>` writes all of it from the approved plan. Never hand-write a goal line. `<sha>` is the commit the person approved.

| Piece | Holds | Never holds |
|---|---|---|
| `plan.md` | scope, requirement-to-proof mapping, milestones, risks, progress log | chat history, standing policy |
| `kickoff-<M>.md` | how to run this milestone: preflight, worktree commands per task, owned files, checks, verify order, PR, progress entry, when to stop | the end state |
| `/goal` line | the end states first, the proof in the transcript, a turn clause | process text: steps, who builds what, style |
| `test-integrity.sh` (exit code) | zero-exception rules: builders cannot change existing tests, CI or spec; every path stays inside its task | anything with exceptions |
| `--max-turns` (`--headless`, eval harness only) | the hard circuit breaker, computed by goal-brief.py; no spend cap | |
| Turn clause in the goal | the bound of an interactive run: the run itself ends INCOMPLETE | |
| CI and branch protection | the merge | |

Why the goal line stays short: after every turn a small model judges it against what the conversation shows. It does not run commands or read files. Every process clause is one more thing it can misjudge.

## The goal line
It starts "Met when any one of these is true." and lists numbered end states, in this order:
1. **SHIPPED:** the PR number, its merge SHA (or the merge-ready URL), and verifier evidence for the requirement ids (`req-<n>`, listed bare in the goal line, which is a machine place). With a `hold` this is **HOLD:** instead: the last message starts with HOLD: and the transcript shows the pushed SHA of the milestone branch and a verifier PASS for that same SHA (under `--all`: for each milestone branch). Order: commit the progress entry, gallery and spec changes first, run the verifier on that final SHA, then push that same SHA.
2. **BLOCKED:** the last message starts with BLOCKED: and names the decision or action the owner must take, whatever the build state. Only a missing credential or tool, money, an irreversible act or nothing runnable left ends the run this way; a milestone's limit never does. With a `hold`, a BLOCKED that only names the hold does not count: the hold can end only the HOLD state.
3. **INCOMPLETE:** after `goalTurns` turns, the last message starts with INCOMPLETE and names the next step.
4. **PARKED:** every milestone is merged or parked, at least one is parked, and the last message starts with PARKED: and lists each `PARKED` line with its options.

## Starting the run
- **File refresh first:** before `goal-brief.py` runs for a milestone, a read-only agent checks each task's `files` and `allowTestEdits` against the current tree (moved or renamed files, files the requirement obviously needs, existing tests the change will break). The coordinator records the result as a plan revision before cutting the milestone: under the standing approval, or, when it only adds `allowTestEdits` and `testChanges` entries with `DECIDED` reasons, as a decided revision (see Decide or park).
- **Where:** the milestone worktree on `milestone/<slug>-<M>`, cut from a base that already holds the approved plan (or on milestone 1's branch where the plan lives there).
- **Whole plan (default):** `goal-brief.py <plan.md> --all --approved <sha>`. `--all` means every ready milestone: the milestones in plan order up to the first one without tasks (`check_plan.ready_prefix`); the first milestone must have tasks. When some have none yet, the goal names the range (`milestones M1 to M6d`), lists only their requirements, opens no release PR (with `integration` the run ends after the last ready milestone merges into it), and the kickoff has the coordinator append `PLAN-NEXT <id>: <ids> without tasks` to the progress log with the last progress entry; goal-brief prints the same line in a `PLAN-NEXT` section. The run never starts an untasked milestone. It prints one kickoff and one goal. The coordinator runs the milestones in order and, at each milestone start, re-reads the pinned plan and the progress log.
- **One milestone:** `goal-brief.py <plan.md> <M> --approved <sha>`, only when the owner names one.
- **Hold under `--all`:** allowed when the plan has `integration`, refused otherwise. Per milestone: verifier PASS on the final SHA, push the milestone branch, `git merge --no-ff` it into the integration branch, push the integration branch, append `HOLD-MERGED <M> <sha>` to the progress log and commit it; the next milestone is cut from the integration branch (the normal `--all` cut). A `HOLD-MERGED` line means a resumed run skips that milestone. The goal ends HOLD after the last milestone, and the transcript shows each milestone's pushed SHA and verifier PASS for that SHA.
- **Run command (default):** `/factory:run <slug>` ends by printing one command for the owner to paste in a terminal at the worktree: `claude --model sonnet --effort medium --advisor opus --permission-mode auto --append-system-prompt-file <kickoff> '/goal ...'`. The kickoff is system prompt, so it survives compaction; the progress log keeps a run resumable. The coordinator never launches it. "Unattended" means the run finishes without needing the owner mid-run, in a session the owner started and watches. The turn clause in the goal is the only bound (no `--max-turns`, no spend cap).
- **Eval harness:** `goal-brief.py ... --headless` prints the old `claude -p ... --max-turns N ...` command; only `tools/factory-eval/run_eval.py` uses it.
- **By hand:** start `claude`, paste the kickoff file, then paste the `/goal` line.
- **No stop for a gallery.** The ux-verifier checks UI milestones against the boards approved at the single approval, and writes `evidence/<M>/gallery.md`. The person reviews the gallery once, from the release PR.
- **After BLOCKED or INCOMPLETE:** fix the cause, then run the same command again in a fresh session (the command is the same for `--all`). The kickoff's resume rule reads the progress log and git state first.

## Standing approval
- **File:** `changes/<slug>/standing.md`, optional, written by the owner's decision. When it exists in the approved commit, `goal-brief.py` puts it in the kickoff verbatim as `## Standing approval (owner)`. Nobody re-appends it by hand after a regeneration.
- **Source:** read from the approved commit, never from the working file. `check-plan.py --approved` fails when `standing.md` changed, appeared or vanished since that commit, like intent and delta.

## Preflight and the kickoff's stance
- **Integration branch:** when the plan has `integration` and origin lacks it, `goal-brief.py` creates it from the approved SHA and pushes it, but only if that SHA is on the base branch. Otherwise it fails with the one `git push` command the owner runs. It prints a `PREFLIGHT` section saying which case it was.
- **Stance:** every kickoff says "Do reversible steps yourself and keep going: create a missing branch, rerun a check, recreate a worktree. Stop only for a decision the plan does not cover or an irreversible step." The run does not depend on any user's global instructions.

## Merge rules
- **With `integration`:** milestone PRs merge into it on their own, after fast checks, test-integrity and the verifier. No remote CI is required there.
- **The release PR** (integration into base) waits for a human only when a milestone is `risky`, `deployOnMerge` is true or the plan sets `merge: owner`. The run then ends `SHIPPED` with the merge-ready release PR URL. Otherwise it merges on its own after required CI.
- **Paid repos (Actions minutes cost money):** a multi-milestone change always sets `integration`; the human merge decision applies only to the release PR.
- **Without `integration`:** `merge: auto` arms auto-merge; `merge: owner` never does, and the run ends the same way, at SHIPPED with the merge-ready PR URL.
- **With a `hold`:** no PR is opened and nothing merges. The branch is pushed once.

## Plan gaps (the gap lane)
- **Label:** the verifier marks each FAIL `bug` (the code misses an approved requirement; back to the builder) or `gap` (the fix needs files no task owns, or an existing test asserts the old behaviour).
- **Build-time gaps:** the lane also opens when a builder, not only the verifier, reports that delivering an approved requirement needs a file no task owns, or an edit to an existing test. The builder only reports the need; it never writes the log line. The coordinator decides whether the need is inside an approved requirement and `mayTouch`, then writes and commits the `GAP-FIX` line itself, without waiting for the verifier. Same rules, same log line, same `gapRounds` cap. `tests=` stays allowed for build-time gaps, and every `tests=` entry, from any source, must pass the add-only gate in `test-integrity.sh`: that gate is the independent check on test edits. A test block that an approved requirement renames or makes obsolete is not a gap: it goes into the task's `testChanges` (see `plan-standard.md`), approved with the plan or by a self-approved DECIDED revision (see Decide or park).
- **Approval:** a milestone may carry `mayTouch`, path globs the owner approves with the plan, and `gapRounds`, how many rounds it may use (1 to 5, default 3). Together they are the only widening of scope an unattended run gets.
- **A `gap` inside an approved requirement, every file matching `mayTouch`:** the coordinator appends `GAP-FIX <M> round=<n> files=<a,b> tests=<c,d>` to the plan's progress log and commits it, then runs one fix task `<M>-gap<n>` with exactly that round's files like any task, then reruns integrity and the verifier. `<M>-gap` is an alias of round 1.
- **Board log lines:** the board reads these one-line formats from the progress log, one per line: `QUESTION <M> <id>: <text>` (owner question, id q1, q2, ...), `ANSWERED <M> <id>: <answer>`, `VERIFY <M> PASS <sha>`, `VERIFY <M> FAIL <sha> <req-ids>: <one-line reason>`, `DECIDED <M> <id>: <option> (<why>)` (a question the run decided itself: closed, listed as decided, never a need), `ERROR <M>: <one line>` (a failure that stops progress). An optional leading `HH:MM` stamps a line, else the entry heading's date and time is used. `[NEEDS CLARIFICATION: ...]` in delta.md also shows as an open question.
- **Rounds:** numbered 1 to n, each once. A legacy line without `round=` counts as round 1. More rounds than `gapRounds` fail the check.
- **Integrity:** `test-integrity.sh --milestone <M>` reads every `GAP-FIX` line from the plan at HEAD and keeps only paths that match the approved `mayTouch`. `mayTouch` and `gapRounds` come only from the plan at the approved commit, never from HEAD or the working file, so `--task <M>-gap<n>` requires `--approved` like `--milestone`. An invalid `gapRounds` is an error, not the default; `--task <M>-gap<n>` is scoped to exactly that round's line. A line cannot widen scope beyond `mayTouch`.
- **Everything else** (a gap past the ceiling of 5 that cannot carry, file outside `mayTouch`, gap outside an approved requirement, no `mayTouch`) parks the milestone (see the next section), naming the files.

## Decide or park
Questions come up mid-run that grilling did not foresee. The approval of the plan includes this rule, with or without a `standing.md`:
- **Decide:** a question whose recommended option is reversible, inside an approved requirement and inside the delta is decided by the coordinator, never put to the owner. When the option changes an existing test (a requirement changes the behaviour a block asserts, or its setup), the coordinator commits a plan revision: only the json block changes, by an added `allowTestEdits` path and a `testChanges` entry (`remove` the old block, or rename it) whose `why` is `DECIDED <qid>: <req id> <one line>`. The builder adds a new block that asserts the new behaviour (add-only is allowed in an `allowTestEdits` file). It logs `DECIDED <M> <qid>: <option> (<why>)`.
- **The revision is the approved sha from then on.** The scripts read `testChanges` only from the plan at `--approved`, so the coordinator passes the revision's commit to `task-step.py`, `test-integrity.sh`, `check-plan.py` and `goal-brief.py` in place of the owner's sha. The self-approval is checked by `check-plan.py <plan> --approved <revision> --owner <owner sha>`: the revision must descend from the owner's commit, delta.md, intent.md, standing.md and the text before the json block must be unchanged, and the block may differ only by added `allowTestEdits` paths and added `testChanges` entries whose `why` starts with `DECIDED` (each added path needs such an entry for its file). Anything else fails: the owner approves a new revision.
- **The verifier** checks each changed or removed test block against the requirement the DECIDED line names. A block that goes without a requirement behind it is an Important finding.
- **Never decided, always parked:** an irreversible step, a destructive migration, a credential, money, anything outside the delta or the approved requirements, CI files, the spec, the hidden holdout set.
- **Extra rounds:** a security FAIL past `securityRounds` or a gap past `gapRounds` is decided, not asked: when the fix stays in the task's own files or `mayTouch` and inside an approved requirement, take the round and log `DECIDED <M> security-round-<n>: <rule> (<why>)` (3 FAIL rounds in all) or `DECIDED <M> gap-round-<n>: <why>` (5 gap rounds in all). `test-integrity.sh` refuses a gap round past `gapRounds` without its `DECIDED` line; `task-step.py gate` caps security FAIL rounds at 3 but cannot prove the `DECIDED` line (its state file is git-ignored), so that line is the kickoff's duty.
- **Carry:** past the ceiling the milestone still ships (verify, gate, push, PR, merge) when the plan has `integration` and a later milestone with tasks exists. Log `CARRIED <M> -> <next M>: <rule>: <finding>` per finding in a plan.md-only commit, then run the verifier on the new SHA; `gate` accepts the last FAIL review only when that line exists (a rule is carried twice at most). No plan json change, no new approval. The next milestone runs `task-step.py carried <plan> <M>` at its start, fixes each carried rule first in a gap-lane task that may also touch the files of the milestone it came from (`test-integrity.sh` reads the `CARRIED` lines), its security review covers the rule, and a fixed rule gets `RESOLVED <M> <rule>`. The release PR never auto-merges while a `CARRIED` line is unresolved and lists them.
- **Park:** a milestone that cannot carry (last of the run, a merge straight into base, a rule already carried twice) or whose question you may not decide: log `QUESTION <M> <qid>: <text> (recommended: <option>)` for a question, finish and verify the tasks that do not `needs` the blocked task, push the branch, open a draft PR titled `[parked] <title>` (never merged, no auto-merge), log `PARKED <M>: <rule or reason>. Options: 1 ... 2 ... 3 ...` in plain words, recommended first, and go on with the next milestone, cut from the target as usual. A milestone that cannot be built without it is parked too. The run ends `PARKED` when every remaining milestone is done or parked. There is no milestone dependency graph.
- **Reporting:** the final message (SHIPPED, HOLD, PARKED, INCOMPLETE or BLOCKED) lists every `DECIDED`, `CARRIED`, `RESOLVED` and `PARKED` line of the run (PARKED with its options), so the owner can reverse any of them.
- **Prevented at plan time:** `check-plan.py` prints a `PLAN NOTE` for each existing test that references a task's file and no task owns, and grilling asks which existing unit and e2e tests assert the old behaviour (`references/grilling.md`, "Test edits"). What they catch is approved with the plan; this section covers the rest.

## Bug flow (`kind: bug`)
1. The builder's first commit holds only the failing test.
2. The coordinator shows it fails on the base and records that commit SHA.
3. The fix pass runs `test-integrity.sh ... --pin <that sha>`: the test file must keep the same blob.

## Facts the design rests on (code.claude.com/docs/en/goal, checked 2026-11-24)
- The evaluator runs when a turn ends and sees the condition and the conversation; it calls no tools.
- A goal ends when the evaluator says met, on `/goal clear`, on an unrecoverable error, or Ctrl+C in print mode. There is no built-in turn or token cap: bound it with a turn clause in the condition.
- While a subagent or background shell runs at turn end, the evaluation is skipped. The `guard-scenarios.py` hook denies `run_in_background` on Agent calls in a factory run (a background shell only delays the check to the next turn end); `gh pr checks --watch` runs in the foreground.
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
- `--all` in one session is the default: the milestones run in order under one goal, the kickoff (system prompt) survives compaction and the progress log keeps the run resumable.
- Run in auto mode with routine actions allowlisted in the user `autoMode` settings. Auto mode asks after three blocks in a row, which stalls a run.
- Auth failure, exhausted credit or context overflow clears the goal. The progress log is the source of truth for resuming.
