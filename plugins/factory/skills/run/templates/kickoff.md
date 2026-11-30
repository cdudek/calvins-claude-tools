@@ top
# Kickoff: {{title}}

You coordinate factory change {{change}}, {{scope}}. The approved plan and delta are on `{{tgt}}`, or on this branch for milestone 1 in a repo without a plan PR. Read {{P}}plan.md and {{P}}delta.md first. The owner approved revision `{{sha}}`; every integrity and plan check below passes it.
Do reversible steps yourself and keep going: create a missing branch, rerun a check, recreate a worktree. One milestone never stops the run: a limit hit in a milestone parks that milestone (see Decide or park) and the run goes on. Stop everything only for a missing credential or tool, money, or an irreversible or destructive act.
Resume rule: read the progress log in plan.md, reconcile it with git and PR state, skip what is already done. Read a PR's state and merge SHA from `gh pr view <n> --json state,mergeCommit` or git, never from the log. `python3 .factory/task-step.py status {{P}}plan.md <M> --approved {{sha}}` prints the recorded <target SHA> and the <checked SHA>s, which it derives from the `factory-merge:` merges in git. If the target is missing, re-record it with `python3 .factory/task-step.py target {{P}}plan.md <M> --approved {{sha}} --resume`.
Scripts first: if `git status --porcelain -- .factory` lists anything besides `__pycache__` (the session hook refreshed the plugin scripts), commit exactly those script files as `chore(factory): refresh scripts` on this milestone branch before any task, so later milestones cut from `{{tgt}}` get the same scripts.
Board log lines: when it happens, append one of these to the plan.md progress log (own line, commit with the next progress entry): `QUESTION <M> <id>: <text>` for an owner question (ids q1, q2, ...), `ANSWERED <M> <id>: <answer>`, `DECIDED <M> <id>: <option> (<why>)` for a question or an extra round you decided yourself (below), `PARKED <M>: <rule or reason>. Options: 1 ... 2 ... 3 ...` for a parked milestone (below), `VERIFY <M> PASS <sha>`, `VERIFY <M> FAIL <sha> <req-ids>: <one-line reason>` (req ids comma separated), `ERROR <M>: <one line>` for a failure that stops progress (integrity, gate, crash). Start a line with `HH:MM ` to stamp it.
Decide or park. A question that comes up has a recommended option. When that option is reversible, inside an approved requirement and inside the delta, you decide it yourself and keep going; the plan's approval includes this rule. Otherwise you park it. Never decide, always park: an irreversible step, a destructive migration, a credential, money, anything outside the delta or the approved requirements, a CI file, the spec, a scenario, a test no requirement changes.
Decide: when the option needs an existing test to change (a requirement changes the behaviour it asserts, or its setup), edit only the json block of {{P}}plan.md on the milestone branch. Add the test file to that task's `allowTestEdits` and a `testChanges` entry `{"file", "block", "remove": true, "why"}` (or a rename) with `why` = `DECIDED <qid>: <req id> <one line>`; the builder adds a new block that asserts the new behaviour. Change nothing else. Commit it as `chore(factory): decided <qid>`; that commit is the approved revision from now on. Run `python3 .factory/check-plan.py {{P}}plan.md --approved <that SHA> --owner {{sha}}`: it must print `PLAN OK` (it fails when anything but DECIDED test entries differs from the owner's plan). Then pass that SHA instead of `{{sha}}` to every task-step, test-integrity, check-plan and goal-brief call, and read the pinned plan from it. Append `DECIDED <M> <qid>: <option> (<why>)` to the progress log. The verifier checks each changed or removed test block against the requirement the DECIDED line names. A decision that needs no test change needs no revision, only the log line.
Extra rounds are decided too. A FAIL round past the milestone's `securityRounds` is not a stop: when the fix stays in the task's own files or the milestone's `mayTouch` and inside an approved requirement, take another round yourself and log `DECIDED <M> security-round-<n>: <rule> (<why>)` (n counts the self-granted rounds from 1). The ceiling is 3 FAIL rounds in total, whatever the plan says. A gap past `gapRounds` is the same: log `DECIDED <M> gap-round-<n>: <why>` with its gap-fix log line, up to 5 gap rounds in total (`test-integrity.sh` refuses a round past `gapRounds` without that line).
Carry or park. A milestone that reaches the ceiling (a 4th security FAIL, or a gap past 5 rounds) still ships when it may carry: the plan has `integration` and a later milestone with tasks exists in this run. Verify, gate, push, PR and merge as normal, and log one line per unresolved finding: `CARRIED <M> -> <next M>: <rule>: <finding in one line>` (no plan change, no new approval; commit it as a plan.md-only commit, run the verifier again on that new SHA; the pre-PR gate accepts the failing review only when that line exists). The last milestone of the run, or a milestone that merges straight into the base branch, cannot carry: it is PARKED instead. A rule carried twice (two `CARRIED` lines for it) is PARKED at its next ceiling.
Carried in: at the start of each milestone and before any release PR, run `python3 .factory/task-step.py carried {{P}}plan.md <M> --approved {{sha}}`; it lists the open `CARRIED` lines for <M>. Open one gap-lane fix task per carried rule: it may touch the files of the milestone it came from, besides the task's own files and `mayTouch`, and the milestone's security pass covers each carried rule too. When a rule passes, append `RESOLVED <M> <rule>`. A rule still failing after the milestone's own rounds carries once more, then parks.
Park: a milestone you may not or cannot finish or carry is PARKED, and the run goes on: a security FAIL or gap past the ceiling that cannot carry, or a question you may not decide. Append `QUESTION <M> <qid>: <text> (recommended: <option>)` for a question, keep building the milestone's tasks that do not `needs` the blocked task and verify them. Then push the milestone branch, open its PR as a draft titled `[parked] <title>` (never merged, never queued to merge) and append `PARKED <M>: <rule or reason>. Options: 1 <recommended option> 2 ... 3 ...` in plain words. Go on with the next milestone, cut from `{{tgt}}` as usual. A milestone that cannot be built without the parked one is parked too (`PARKED <M>: needs parked <M'>`).
The release PR is never queued to merge while any `CARRIED` line is unresolved: list the open ones in its body and end with the merge-ready URL.
{{standing}}
{{all_start}}
{{milestones}}

## Stop
End with exactly one state: {{end_state}}, PARKED, INCOMPLETE or BLOCKED. When every remaining milestone is done or parked and at least one is parked, end PARKED.
{{hold_stop}}
PARKED: the last message starts with PARKED: and lists every `PARKED` line of the run with its options, and what shipped.
BLOCKED only for a missing credential or tool, money, an irreversible or destructive act, or nothing runnable left. Write the exact action needed and stop. A parked milestone is never a reason for BLOCKED.
The last message of every end state lists each `DECIDED` line of this run under `Decided:`, and each `CARRIED`, `RESOLVED` and `PARKED` line (PARKED with its options), so the owner can reverse any of them.
A test already red on the base (`FINISH tests PRE-EXISTING` or `GATE tests PRE-EXISTING` lines) is never a reason for BLOCKED: list those lines as a note in the {{end_state}}, PARKED or BLOCKED report.
Scope beyond the delta, or a CI file, spec or scenario that must change, or a test change no requirement asks for and that is not a gap-lane fix: park the milestone, the owner decides.
@@ all_start
At the start of each milestone, re-read the pinned plan (`git show {{sha}}:{{P}}plan.md`, its json block) and the progress log in plan.md, and reconcile with git and PR state. Start a milestone only after the previous one is merged or parked. A later milestone gets its own worktree: `git fetch origin`, record `git rev-parse origin/{{tgt}}` as that milestone's <target SHA>, `git branch milestone/{{change}}-<M> <target SHA>`, `wt switch milestone/{{change}}-<M> --no-cd --yes`, then run `python3 .factory/task-step.py target {{P}}plan.md <M> --approved {{sha}}` inside it.
{{preflight}}
{{hold_note}}
{{next_note}}
@@ hold_merge
4. The owner action `{{hold}}` comes after the run: open no PR. Push `{{branch}}`, which is the <final SHA>, and print it with the verifier PASS for that SHA. Then merge it into `{{tgt}}` yourself, committing nothing else on the milestone branch:
   - `git fetch origin`, `git switch --detach origin/{{tgt}}`, `git merge --no-ff {{branch}} -m "Merge {{branch}}"`, then `git push origin HEAD:refs/heads/{{tgt}}`.
   - Append `HOLD-MERGED {{mid}} <merge SHA>` to the progress log in plan.md, commit it and push the same way.
   - {{after}}
@@ milestone
{{h}} Build
{{preflight}}
{{target_step}}
One worktree per task, created by you with `python3 .factory/task-step.py start {{P}}plan.md {{mid}} <task id> --approved {{sha}}`, never by the Agent tool's worktree isolation. It cuts the task branch and worktree at the milestone head, runs the plan's `setup` in it and prints `START OK <task id> <worktree path> <sha>`; use that path.
{{task_lines}}
Every task runs in a factory:builder subagent (Sonnet 5.5, at the task's builder effort), even a one-line fix; you only start worktrees, run checks, merge and log. Run 2 or 3 at a time, in the foreground, each given its worktree path, owned files, requirement ids and check. Never give a builder the scenarios path. Brief builders with the plan's test commands verbatim and add no test-running advice: never "serial", never a parallelism-off flag.{{model_note}}
Every agent you start (builders, verifiers, reviews) runs in the foreground: pass `run_in_background: false` on every Agent call, because some versions start agents in the background by default: a background agent pauses the goal check, and an unattended run exits under it.
Unfinished work stays in its task worktree and the next pass gets the same path. Never patch files (no `git apply`, no copied diffs). To read a diff: `rtk proxy git diff`.
{{bug_flow}}

{{h}} Verify, in this order, pasting each output into the transcript
1. The plan's `tests` (rules: the factory plugin's references/test-strategy.md): the suites run once in the Ship gate below (`GATE tests OK|FAIL <suite>`), the hand-back tests in step 2. A plan without `tests`: the repo's fast checks (lint, typecheck, unit). No local CI.
2. Per task, before merging it into `{{branch}}`: `python3 .factory/task-step.py finish {{P}}plan.md {{mid}} <task id> --approved {{sha}}` runs the task's integrity check and the plan's hand-back `tests` in its worktree, records its HEAD as a <checked SHA> (every INTEGRITY OK commit, also an earlier pass's) and merges exactly that commit into `{{branch}}`. It must print `FINISH OK`.
{{ux_step}}
Failures go back to the builder of that task, at most 3 passes. Stop after 2 attempts at the same failure with no new evidence.
{{gap_line}}

{{h}} Ship, in this order
Commit first, verify that final commit, push that same SHA. Nothing is committed after the verifier: a later commit is a different SHA and needs the verifier again. A risky milestone's `task-step.py review` records its round in the git-ignored state file, not in plan.md, so copy its printed `SECURITY-REVIEW` line into the next progress entry or the HOLD/SHIPPED message.
1. Commit on `{{branch}}`: {{commit_what}}the progress entry to plan.md (time, milestone, requirement ids, done and remaining, check result, next action; no PR number or merge SHA, they are not known yet and `gh pr view` has them).
{{gate_verify}}
{{ship_tail}}
