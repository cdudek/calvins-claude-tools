@@ top
# Kickoff: {{title}}

You coordinate factory change {{change}}, {{scope}}. The approved plan and delta are on `{{tgt}}`, or on this branch for milestone 1 in a repo without a plan PR. Read {{P}}plan.md and {{P}}delta.md first. The owner approved revision `{{sha}}`; every script call below passes it.
The run finishes what can be done and lists the rest. One thing that cannot be done becomes an open item and the run goes on with whatever is still runnable. The only end is `task-step.py done` printing `DONE SHIPPED` or `DONE PARKED`.
Every script is called as `python3 .factory/task-step.py <command> {{P}}plan.md [<M> [<T>]] [flags] --approved {{sha}}`. Exit 0 is ok, 1 a FAIL, 3 PENDING (a detached run has not finished: call the same command again). Every FAIL ends with one `NEXT:` line; do what it says: `DECIDE` (record it with `decide`, below, and go on), `OPEN <command>` (run that command, then ask `runnable` what is next), `RETRY <counter>` (do the one thing it names, then run the failing step again), `FIX <command>` (run it), `WAIT <what> (re-check in N min)` (nothing can run until a producer merges: run `done` again at once, that call waits for the producer itself; it is never an end and never an owner question). A line `APPROVAL <old> superseded by the owner's launch <new>` means the owner approved a newer plan in another session: re-read the plan at `<new>`, pass `--approved <new>` from then on, and keep going. The `done` in the /goal condition still counts with the old SHA, so never stop for it.
Ledger: the scripts keep one append-only ledger in the git ref `refs/factory/{{change}}/ledger`. You never write or edit ledger state by hand: you run commands. The progress log in plan.md is a human copy only: append one short entry after each milestone step and end every entry with `to continue: {{relaunch}}`.
Commands, in the order a run uses them:
1. `launch --kickoff {{kickoff_file}} --relaunch "{{relaunch}}"` first, before any dispatch.
2. `preflight` runs the plan's `preflight` entries. A failing entry gets one fix attempt; the next failure opens a `credential` item that holds back only the tasks it names. Everything else goes on.
3. `runnable` prints `RUNNABLE <M> <T>` for every task that can start now (or `RUNNABLE none`) and `WAITING <M> <T>: <why>` for the rest. Start, build and finish what it lists, then ask again.
4. Per milestone: `target <M>` (once), `start <M> <T>`, a factory:builder, `finish <M> <T>` (exit 3: call it again), `refresh <M>` after a decision, `gate <M>` (exit 3 `GATE PENDING`: call it again, or `gate <M> --poll`), the verifier, `verify <M> --report <file>`, then `integrate <M>` (a plan with `integration`).
5. `open --kind K [--M M] [--T T] [--req R] --options "recommended|other" --what "plain words"` records anything you may not or cannot settle. `resolve <id>` closes an item when its evidence exists. `items` lists them.
6. `done` ends the run. `release-merge` never merges into the base branch: it records a handoff and prints `HANDOFF <url>`; the owner merges.
Decide or open. A question that comes up has a recommended option. When it is reversible, inside an approved requirement and the delta, and touches no protected path (`specs/`, `delta.md`, `intent.md`, `.github/`, `.factory/`, the hidden tests, test, lint and build config, the plan's `protected` globs), you DECIDE it: edit only the plan's json block (`files`, `mayTouch`, `allowTestEdits` and `testChanges`, each entry with a `req` that the task covers and a `why` starting `DECIDED`), commit it as `chore(factory): decided <what>`, run `python3 .factory/check-plan.py {{P}}plan.md --approved <that SHA> --owner {{sha}}` (it must print `PLAN OK`), record it with `decide <M> --what <text> --why <text> --revision <that SHA>`, and run `refresh <M>`. The scripts use the newest decided revision themselves; you keep passing `--approved {{sha}}`. Anything else you OPEN: an irreversible or destructive step, a credential, money, anything outside the delta or the approved requirements, a CI file, the spec, a hidden test, a test change no requirement asks for. A gap inside an approved requirement (an edge case or a detail the delta leaves open, contradicting nothing) you decide yourself: append `- addendum-<n> (req-<id>): <text>` under `## Addenda (decided during the run)` at the end of `delta.md`, commit it, `decide` it with that commit as `--revision`, and build against it; it is listed under Decided for you. New behaviour or a changed meaning is never an addendum: write the proposed delta patch and its tasks into the change folder without applying them, open one `spec` item pointing at it, and only the dependent tasks wait. An open item costs nothing but its own work: carry on with `runnable`.
Retries are counted by the scripts. A spent budget prints `NEXT: OPEN <command>`; run it. An open item may name the milestone to retry in (`--retry <M>`): it then runs as that milestone's next gap round.
A `DONE PENDING repair <M>` step is ordinary work: dispatch a builder for it like any task (it merges the integration tip into the task worktree, resolves the conflict, commits; then `finish` and `target --resume`). `done` itself quarantines and carries a task whose budget is spent, and `PARKED` means every blocker left is the owner's.
A failing verifier row is a gap or a bug: a `bug` goes back to the builder, a `gap` to the gap lane (below). When the gap rounds are spent the requirement becomes an open item. `drop <M> <T>` reverts a task that verification opened (and the tasks that need it), so the candidate holds accepted work only; run the verifier again afterwards.
Migration rules are for information: list them in the release PR body; never open an item for one and never wait for one.
Production acts are never part of a run: a command that deploys, applies infrastructure, deletes production data or mails real customers is refused by the hook. Record it as an owner action, `open --kind owner-action --what "<exact command>"`, and go on. A missing tool or credential: fix it once if the fix is reversible; the second failure is an open item (`preflight` does this for its entries).
Scripts first: if `git status --porcelain -- .factory` lists anything besides `__pycache__` (a hook refreshed them from the installed plugin when a command ran one; nobody runs a sync by hand), commit exactly those files as `chore(factory): refresh scripts` on this milestone branch before any task, so later milestones cut from the integration tip get the same scripts. A merge of the tip may bring old copies back; the next script command refreshes them again, and a script refresh never changes the code hash, so it costs no round.
Lanes: a second session may run other milestones of this change. Your milestone is leased to you while you take steps; a step that prints `is held by session ...` is another lane's, leave it. `done` ending `DONE PENDING lanes: ...` means this lane has nothing left while another still works: wait, run `done` again, and never end with `PARKED` or `SHIPPED` for it.
{{standing}}
{{all_start}}
{{milestones}}

## End
Run `python3 .factory/task-step.py done {{P}}plan.md{{scope_flag}} --approved {{sha}}` when `runnable` prints `RUNNABLE none`, and again after every `release-merge`. Its output decides:
- `DONE CONTINUE <n> runnable`: build what it lists, then run `done` again.
- `DONE PENDING release`: {{release}}
- `DONE PENDING <what>`: follow its `NEXT:` line (verify a requirement, gate, integrate or refresh a milestone), then run `done` again. Every `NEXT:` must add a ledger record: the same one twice in a row is retried once after a fresh fetch, then filed as a factory fault and left out for 30 minutes (the run goes on with everything else, then offers it again).
- `DONE PENDING wait <what>` with `NEXT: WAIT ...`: nothing is runnable and something is awaited (a producer's merge, a wait item). Run `done` again at once: each call re-checks for a few minutes itself, so you need no `sleep`. Do not end the goal and do not open an item; the goal ends only when nothing can move and only closed-list questions remain.
- `NOTICE <line>`: a wait over 5 minutes, a park or a filed fault. Show the line in the chat as it is, and when you have the PushNotification tool call it with that line (no tool: print it again with a terminal bell). One line, once; the run goes on.
- `DONE SHIPPED ...`: end with a last message that starts with `SHIPPED` and repeats that line; give the merge-ready PR URL when it says `handoff=`.
- `DONE PARKED <n> open`: end with a last message that starts with `PARKED`, copies the decision sheet `done` printed (`DELIVERED`, each `DECISION` with its lettered options, `RELEASE`, `WAITING`, `RUN`), and ends with `to continue: {{relaunch}} <your answers, e.g. 1a 3b>`: the owner resumes by answering the decisions, one number and letter each. `done` and `runnable` print one `PROGRESS` line first: tasks accepted, integrated and unbuilt (by class: `wait` a producer's merge clears it, `run` the run can do it, `owner` only the owner can), requirements verified, and the owner requests ranked by the tasks behind each. An owner item parks only the task, requirement or release it names; a dependency you discover is `open --kind wait --T <task> --until <task or milestone>`, never an owner question.
The verifier's report carries `Holdout digest: <value>`, the value `python3 .factory/task-step.py digest {{P}}plan.md --approved {{sha}}` prints. `verify` refuses a report whose value is not the current one, and `done` reads the same digest itself: never pass it by hand.
The `DELTA` line before the verdict says whether the delta may reach `specs/`: only on `DELTA APPLY` (every requirement of the whole plan is delivered on the candidate). Apply it once, as your own commit `feat(spec): apply delta <slug>` on the branch of the milestone integrated last (first check that every MODIFIED or REMOVED entry's prior text still matches the spec and every ADDED id is unused; on a mismatch open a `spec-conflict` item and go on). A spec-only commit leaves the verified code unchanged. With `integration`, then run `integrate <M>` for that milestone again (it accepts the milestone's own newer head) so the release carries it, and run `done` again. A later `DELTA APPLY` after that commit exists needs nothing. On `DELTA WITHHOLD` leave `specs/` alone: `done` opens a `spec` item that lists what is undelivered and closes it when they are delivered.
{{hold_stop}}
At the `goalTurns` limit the last message starts with `INCOMPLETE`, names the next step and ends with `to continue: {{relaunch}}`.
The last message lists each decision of this run under `Decided:` (the `decide` records), each open item with its options, and the `FINISH tests PRE-EXISTING` and `GATE tests PRE-EXISTING` lines as a note: a test already red on the base is not a reason to hold anything back.
@@ all_start
At the start of each milestone, re-read the pinned plan (`git show {{sha}}:{{P}}plan.md`, its json block) and ask `runnable`. A later milestone gets its own worktree, cut from the integration tip (the local integration ref once `integrate` has run, else origin's `{{tgt}}`): `git branch milestone/{{change}}-<M> <target SHA>`, `wt switch milestone/{{change}}-<M> --no-cd --yes`, then `target {{P}}plan.md <M> --approved {{sha}}` inside it, which records the target SHA.
{{preflight}}
{{hold_note}}
{{next_note}}
@@ milestone
{{h}} Build
{{preflight}}
{{target_step}}
One worktree per task, created by `start {{P}}plan.md {{mid}} <task id> --approved {{sha}}` (never by the Agent tool's worktree isolation). It cuts the task branch at the milestone head, runs the plan's `setup` and prints `START OK <task id> <worktree path> <sha>`; use that path. A surviving task branch with commits is reattached.
{{task_lines}}
Every task runs in a factory:builder subagent (Sonnet 5.5, at the task's builder effort), even a one-line fix; you only start worktrees, run checks, merge and log. Run 2 or 3 at a time, in the foreground, each given its worktree path, owned files, requirement ids and check. Never give a builder the hidden tests' path. Brief builders with the plan's test commands verbatim and add no test-running advice: never "serial", never a parallelism-off flag.{{model_note}}
During the goal never ask the owner a dialog (AskUserQuestion) until `done` prints DONE PARKED or DONE SHIPPED: `done` takes the recommended option of every question outside the closed owner list (money, production release, a real secret, a known High or Critical risk, deleting data, scope beyond `widen`) and records it in `changes/<slug>/decisions.md`; open an item with `open` and go on. After that line, run the end-of-goal review in this session (SKILL.md, "The end of a goal"): the decision sheet in Plannotator when `command -v plannotator` finds it, else AskUserQuestion dialogs, and record the answers with `task-step.py answers`.

Every agent you start (builders, verifiers, reviews) runs in the foreground: pass `run_in_background: false` on every Agent call, because some versions start agents in the background by default and a background agent pauses the goal check.
Unfinished work stays in its task worktree and the next pass gets the same path. Never patch files (no `git apply`, no copied diffs). To read a diff: `rtk proxy git diff`.
{{bug_flow}}

{{h}} Verify, in this order
1. Per task: `finish {{P}}plan.md {{mid}} <task id> --approved {{sha}}` runs the integrity check and the hand-back tests (detached; exit 3 `FINISH PENDING`: call it again), merges exactly that commit into `{{branch}}` and records `accepted` or `nochange`. It must print `FINISH OK`. A FAIL goes back to the builder (3 passes, then its `NEXT: OPEN`).
{{ux_step}}
{{gate_verify}}
{{gap_line}}

{{h}} Ship
Commit first, verify that final commit, push that same SHA. Nothing is committed after the verifier: a later commit is a different SHA and needs the verifier again.
1. Commit on `{{branch}}`: {{commit_what}}the progress entry to plan.md (time, milestone, requirement ids, done and remaining, next action, `to continue: /factory:run {{change}}`).
{{ship_tail}}
@@ gate_plain
2. `gate {{P}}plan.md {{mid}} --approved {{sha}}`: integrity over every checked commit, every suite on the candidate and on the base (each run detached and checkpointed in the ledger; exit 3 `GATE PENDING`: call it again), the rule test, the security rounds and the plan check. A suite that fails on both sides is `PRE-EXISTING`: listed, never a reason to hold anything back. Read the lines it prints and follow its `NEXT:`.
3. {{verifier}}
{{save}}
@@ gate_risky
2. One message, two Agent calls, both on the <final SHA> (`git rev-parse HEAD`); start them together, never one after the other (a verifier sent alone doubles the time). This milestone is risky (auth, money, consent or data exposure):
   - Run {{verifier}}
   - Run {{review}}
   - A FAIL of either: fix, then both run again on the new SHA.
3. Then `gate {{P}}plan.md {{mid}} --approved {{sha}}` (it needs the review's PASS, recorded by `review`, so it comes after the two agents; exit 3: call it again). Read the lines it prints and follow its `NEXT:`.
{{save}}
@@ save
4. Save the verifier's report verbatim to `{{P}}evidence/{{mid}}/verify-<codeSha>.md` (`verify` prints the right file name when it differs), then run `verify {{P}}plan.md {{mid}} --report {{P}}evidence/{{mid}}/verify-<codeSha>.md --approved {{sha}}`. A PASS is the evidence a requirement is delivered. A FAIL counts a gap round and prints what to do. An UNVERIFIED row is not a pass: it becomes an open requirement.
@@ hold_merge
4. The owner action `{{hold}}` comes after the run: open no PR into the base branch and merge nothing into it. Push nothing: print the local <final SHA> with the verifier PASS for that SHA, and run `integrate {{P}}plan.md {{mid}} --approved {{sha}}` so the next milestone builds on it. {{after}}
