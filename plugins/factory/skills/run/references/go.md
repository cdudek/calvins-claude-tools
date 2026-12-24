# The GO gate

`factory go <change-folder> [--approved <sha>] [--repo <dir>]`. The folder holds the committed, approved `plan.md`, `intent.md`, `delta.md` and `design.md`. Exit 0: GO done. Exit 1: a check failed and nothing was written to the tracker. Exit 2: the tracker is not configured.

## Order
1. **Tracker config first.** `.factory/factory.yaml` `tracker:` (Linear by default; the `team: TEAM` placeholder stops GO with the fix). A Linear config without its key stops here: `export LINEAR_API_KEY=<key>`. There is no fallback to another tracker.
2. **The commit.** The approval SHA is `--approved`, else `HEAD`. `plan.md` must be in that commit and the change folder must have no uncommitted change.
2a. **`ARCHITECTURE.md`** must be in the approved commit, at the root or in `docs/` (checked on a first GO only). Missing: `factory go: no ARCHITECTURE.md at the root or in docs/ in commit <sha>: run /factory:run to draft it from design.md, commit it with the plan, approve, then run GO again`. Nothing is written. `architecture.md` says what goes in it.
3. **The plan check** (built into the engine) on the plan, intent, delta and design note of the approved commit. Its `PLAN FAIL` lines are printed on failure, after a `PLAN ORDER` line that names the milestones by start wave and the builders per wave. The order fails with `<id> (<layer>) can start before <ids> is merged` (add a `needs`, or `startsEarly` where allowed) and `<id>/<task> names <path>, which <id>/<task> creates, and nothing makes it wait`. A `PLAN-NEXT` line (a milestone without tasks) also stops GO: 2.0 has no per-milestone re-approval yet.
4. **`factory validate`** on `change`, `milestone`, `release` and every `.factory/flows/*.yaml`.
5. **The run record** at `refs/factory/<slug>/run` is created with the engine plan and the digests of the merged flows and of the step definitions they use (`frozen`). An existing record is kept.
6. **The tracker.** One issue titled with the slug (body: intent, milestone list, approval SHA), then one child per milestone in plan order with its blockers. Every id goes into the run record the moment it exists. Last, the parent gets `factory:ready` (only when it has no factory state, so a rerun never resets a running issue).
7. **Dry preflight, then starts the run** (unless `--no-start`; with `--no-start` the run issue is labelled `factory:queued`, not `factory:ready`, so `factory watch` never starts it: it shows Todo and waits until `factory run <issue>` starts it): the plan at the approved commit is usable, checks are named, setup/start/health are known and the plan's `preflight` commands pass. A failure prints the reason and exits 1 with nothing started. Otherwise `factory run <issue>` starts detached (log `.factory/logs/run-<issue>.log`); a run that holds its lease is not started again. Prints `GO <slug>: ...` and `started <issue>, log <path>; answer questions with /factory:answer`.

## `factory check <change-folder> [--approved <sha>] [--repo <dir>]`
Runs steps 2 to 4 alone, with the code GO uses, and refuses a repo without `checks:` as GO does. It writes nothing: no run record, no issue, no CI set-up, and it needs no tracker key. Exit 0 prints `PLAN OK <slug>: <sha>, <n> milestone(s), <n> task(s)` after any `PLAN NOTE`; exit 1 prints the refusal or the `PLAN FAIL` lines. Use it on every commit of a plan before you ask for the approval. The plan's `preflight` commands (step 7) are not part of it.

## Long plans
A plan may declare any number of moved tests (`testChanges`, `allowTestEdits`). The plan, the run record and the gates keep every entry. When the inputs of one prompt pass 100,000 characters, its longest file and test lists show as a count, three examples and a file under `.factory/runs/<run>/plan-lists/`, one entry per line, which every agent may read.

## Reruns
A rerun reads the run record: issues already there are not created again, missing children are completed, the recorded approval SHA wins over `HEAD`. A different `--approved` after GO is refused: a new approval means a new change folder. A crash between a tracker create and its record write can leave one stray issue; delete it by hand.

## `factory init [--tracker linear|github|beads|beans]`
Writes `.factory/factory.yaml` when absent (the tracker block with a `team:` placeholder for Linear, a `roles:` block with the builder on claude and `security-codex` on codex, and `engine: 2.x`), keeps an existing file, then prints one `missing:` line with the fix per missing prerequisite. Exit 1 when something is missing; `codex` missing is a note only.

## `factory adopt <slug> --approved <sha> [--dry-run] [--repo <dir>]`
Takes a run an earlier version left in flight (the approved plan in `changes/<slug>/`, the ledger at `refs/factory/<slug>/ledger`) onto the engine. It runs the plan check at the approved commit, writes the run record and the issues like GO, closes the issue of every milestone whose tasks are settled and merged, and records each open ledger item as an open item for `factory answer`. Unbuilt tasks get the `rules` step. `--dry-run` reads and prints what it would do, and writes nothing (no ref, no tracker call). A plan that fails the check stops it with the list: the owner approves a revision and adopt runs again with the new SHA.
