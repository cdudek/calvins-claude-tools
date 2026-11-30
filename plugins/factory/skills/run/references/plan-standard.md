# Plan standard (`plan.md`)

A fresh engineer who never saw the conversation can execute it. The person can approve it in five minutes. No runner plumbing.

A bug or small feature uses the same file, with `kind` and one milestone with one task: start from `plan-small-template.md`.

## Sections
1. **Outcome:** one observable sentence, plus the requirement ids it covers, each after an explainer: "guests see only their own comments (req-159)". The check fails a bare id in the plan text up to the json block and in `intent.md`; ids in the json block, fenced code, headings and the progress log are free, but the log reads better with explainers too.
2. **Inputs:** delta revision, design boards, target branch, run command, fast-test commands, and whether the repo deploys on merge (readiness URL) or has deploy disabled; with deploy disabled, SHIPPED is merge plus CI.
   - **Multi-repo change:** the sibling repos' delta and plan paths with their revisions, the merge order (producer before consumer, for example the kit before the apps that pin it), and the version or SHA each consumer pins. The joint change is SHIPPED only when every sibling's merge is confirmed from git or `gh`.
3. **Not in scope.**
4. **Milestones:** in layer order, one PR each.
   - Each has an observable result, a validation command with its expected output, and a recovery path: revert, or a forward fix migration where the repo's policy is forward-only. A down-migration only where the repo allows them.
   - Tasks, requirement ids per task, owned files and what runs in parallel are detailed for every milestone you will run. A milestone you will run later, after a separate approval, gets one line. `--all` runs the milestones detailed so far, up to the first one without tasks; the rest wait for their own approval.
5. **Risks:** what would hit a user or data, and how we would notice. Name the riskiest step. Name the options rejected and why. The plan review checks both.
6. **Owner decisions:** each with a recommendation.
7. **Turns:** goal turns per milestone session, plus the critical path.
8. **Progress log,** appended by the coordinator only. Entry fields:
   - time, milestone, requirement ids, done and remaining, PR, check result, decision or surprise, next action;
   - `firstPass`: true when every task passed the verifier on its first pass;
   - `planRevisionsAfterApproval`: how many times the plan needed a new approval after the first;
   - `diffMatchesPlan`: true when the milestone's integrity check found no path outside the tasks.
   - State: `SHIPPED`, `HOLD`, `INCOMPLETE` or `BLOCKED`.
   - The first entry records `approved: <sha>`.

Learn tallies the three numbers every five milestones, together with the `STEPS_PER_DISPATCH` re-measure.

## Layers
Milestones run in this order; an empty layer is skipped; the same layer may repeat:
1. `components`: each on a preview page with sample data
2. `layouts`
3. `backend`
4. `screens`: grouped into series of similar screens
5. `rest`: wiring, E2E journeys, docs

## Rules
- **Dependencies:** a milestone depends on all earlier milestones and nothing else. Array order is the only milestone dependency; `needs` on a milestone fails. Tasks inside a milestone never depend on each other, so a cycle cannot be written.
- **Append points:** shared registries (i18n, routes, nav, migrations index) are split earlier, by their own task, into one file per series. No task owns a folder.
- **Parallelism:** start with 2 or 3 builders; add one only while the owner's queue stays flat. A blocker shared by all tasks is fixed once, by one task.
- **Checks:** every check fails on the base. No `|| true`. The last milestone proves the outcome sentence end to end.
- **Own tests stay green:** a milestone that removes a route moves or deletes its tests in that milestone, and lists them in the `allowTestEdits` of the task that does it.
- **Isolation:** each worktree gets its own app instance, port and test data.
- **Approved means frozen:** after the approval, the json block, `intent.md` and `delta.md` do not change. Any change needs a new approval and a new SHA. Only the progress log is free.
- **Drift:** if the work departs from the plan, the person approves a new revision first. Scope growth goes into the intent and delta first.
- **Who can see what:** a milestone that touches auth, money, consent or data lists every place the actor can see it (see `surface`).
- **E2E:** only critical and highly important journeys. No per-button or per-label E2E.

## Graph block
End the plan body (before the progress log) with one fenced block whose info string is `json factory`. `scripts/check-plan.py` reads the first one.

```json factory
{"change": "2026-11-24-saved-searches", "base": "main", "goalTurns": 12,
 "setup": "npm ci", "preflight": ["command -v npm"], "deployOnMerge": false,
 "requirements": ["req-1", "req-2"],
 "milestones": [
   {"id": "M1", "layer": "components", "covers": ["req-1"], "decision4": "undo",
    "tasks": [{"id": "T1", "covers": ["req-1"], "files": ["src/ui/Chip.tsx"], "check": "npm test -- Chip", "needs": [], "allowTestEdits": ["src/ui/old-chip.test.tsx"]}]},
   {"id": "M2", "layer": "backend", "covers": ["req-2"], "risky": true,
    "decision4": "repair", "decision": {"chose": "one table per user", "over": ["a JSON column"], "why": "cheap to list and limit", "tiesUs": "the table name"},
    "surface": [{"exposure": "GET /api/saved-searches", "requirement": "req-2", "scenario": "scenario-2 another user sees none"},
                {"exposure": "weekly digest mail", "requirement": "req-2", "deferred": {"reason": "no digest exists yet", "probe": "rg -n digest src/ shows no match"}}],
    "deferred": [{"item": "sharing", "reason": "out of appetite", "probe": "rg -n share src/ shows no route"}]}]}
```

### Plan keys
- `change`: the dated slug, `YYYY-MM-DD-words`. `base`: the target branch.
- `goalTurns`: goal-loop turns per milestone session (a turn ends each time Claude stops and the evaluator checks; one turn holds many tool steps). It goes into the goal line's INCOMPLETE clause (the soft breaker). The hard breaker, `--max-turns`, is computed by goal-brief.py from the milestone's tasks (formula in goal-briefing.md); the plan never sets it. There is no spend cap.
- `kind` (optional): `"bug"` or `"feature"`. Both need exactly one milestone with one task and at most 3 requirements. `bug` turns on the two-commit flow.
- `merge` (optional): `"auto"` (default) arms auto-merge on the PR; `"owner"` never does, and the run ends `SHIPPED` with the merge-ready PR URL and its CI conclusion (with `integration`, this applies to the release PR only). Use `"owner"` when intake found no merge gate.
- `integration` (optional): a branch name other than `base`. Milestone PRs target it and merge on their own after fast checks, test-integrity and the verifier, with no remote CI required there. One release PR from it into `base` runs the full required CI and is the only PR that needs the merge gate.
- `deployOnMerge` (optional, default false): the repo deploys when the release PR merges. With a risky milestone it makes the release PR wait for a human; the run ends `SHIPPED` with the merge-ready URL.
- `hold` (optional): an owner action known in advance, for example `"owner restores GitHub billing on the account"`. Ship becomes push-only: no PR. The run ends `HOLD` with the pushed SHA and a verifier PASS for it.
- `setup` (optional): a command run in every new task worktree, for example `"npm ci"`.
- `tests` (optional): the repo's test tiers, `{related, triggers, suites}`. Rules and per-stack defaults: `references/test-strategy.md`. `related` is a command with `{files}`. `triggers` is `[{paths, run, why, edits?}]`: `paths` are globs (`**` allowed), `why` is required, `edits` is a list of exact existing test files (no globs) with the same add-only rules as `allowTestEdits`. `suites` is `[{name, cmd, lock?}]`; `lock` is a boolean. Example: `{"related": "npx vitest related --run {files}", "triggers": [{"paths": ["db/**"], "run": "npm run test:schema", "why": "tests read the schema"}], "suites": [{"name": "unit", "cmd": "npm test"}, {"name": "arch", "cmd": "npm run arch", "lock": true}]}`. `check-plan.py` fails a command that switches parallelism off. Without `tests` the run uses the repo's fast checks.
- `preflight` (optional): commands that prove tools and credentials exist, and never print secrets: `"command -v squawk"`, `"gcloud auth print-access-token >/dev/null"`. They run at approval and as the first step of the kickoff. Not the task checks: those are meant to fail first.
- `uxChecks` (optional): the owner's intake answer, for example `{"lawsOfUx": true, "interaction": "docs/ux/interaction.md", "glossary": "docs/ux/glossary.md", "sitemap": "docs/ux/sitemap.md", "designSystem": "docs/design", "design": "docs/ux/design.md", "product": "docs/ux/product.md", "ia": true, "slop": true, "impeccable": true}`. Every key is optional. `lawsOfUx`, `ia`, `slop` and `impeccable` are booleans and turn that check on; `impeccable` runs inside the slop check and needs `slop`. `interaction` is a repo-relative path and turns the interaction-guidelines check on. `glossary`, `sitemap`, `designSystem`, `design` and `product` are design documents the checks read; the ones that exist are named in the brief. `check-plan.py` fails an unknown key, a wrong type, an absolute or `..` path, and a path that does not exist in the repo (a glossary or draft the planner creates is committed with the plan, so it exists by then). Without `uxChecks` the UI milestones run Laws of UX and the information-architecture basics, as before; with it, exactly the listed checks run, on top of the always-on design fidelity, states, navigation, accessibility and copy. The kickoff briefs `factory:ux-verifier` with them (`ux-checks.md`).
- `approval` (optional): `"plannotator"` or `"chat"` (default). With `"plannotator"` and the CLI installed, every approval of the change (station 2, revisions, `PLAN-NEXT` milestones) opens `changes/<slug>/approve.md` in plannotator (`approval-brief.md`); without the CLI it falls back to chat.
- `layer`: `components`, `layouts`, `backend`, `screens` or `rest`.
- `decision4` (milestone, required once it has tasks; a missing level is a `PLAN FAIL` before approval and only a `PLAN NOTE` under `--approved`, so older approved plans still pass): how hard the milestone is to put right if it turns out wrong. One of `"undo"`, `"repair"`, `"migrate"`, `"answer"`; definitions in the repo's `AGENTS.md`. It measures reversibility, not plan size, and is separate from `risky`. When unsure, pick the higher level.
- `decision` (milestone, object): the record the level needs. `undo`: nothing. `repair`: `chose`, `over` (string or list), `why`, `tiesUs` (what it ties us to). `migrate`: `options` (a list of `{option, tiesUs}`, at least two, or one plus a non-empty `constraint`), `affected` (the teams or people who must change something), `who` (who chose). `answer`: `facts` (a non-empty list of `{fact, basis}`, basis `observed`, `inferred`, `asked` or `unknown`), `open` (a list, may be empty), `decider` (a named person); no `recommendation` key. A milestone at `answer` makes the release PR wait for the owner, as `risky` does. The plan's level is its riskiest milestone's.
- **Boundary-map floor:** when the repo root has `boundary-map.yaml` (entries with `select.paths` globs and a `floor` of Undo, Repair, Migrate or Answer), a file's floor is the highest floor among the entries that match it, and a milestone's floor is the highest of the files its tasks own (`files`, `allowTestEdits`). `**` spans folders, `*` stays in one. A `decision4` below that floor is a `PLAN FAIL` (it names one file that sets the floor), with or without `--approved`. No map: no check. A map that cannot be read is a `PLAN NOTE` and the check is skipped.
- `risky` (milestone, optional): `true` when it touches auth, money, consent or data; adds a security review by an Opus 5.5 high advisory agent or the Codex `gpt-6.2-astra` pass, capped by `securityRounds`. A risky milestone needs `surface`.
- `surface` (milestone, required when `risky`): every place an actor can see the data, from the sweep of the base: routes and pages, lists, notifications, mail, queues, role changes (member to guest). Each entry is `{exposure, requirement, scenario, safe?}` or `{exposure, requirement, deferred: {reason, probe}}`. `requirement` is a requirement this milestone covers.
- `guards` (milestone, required when `risky` and a requirement is about access, privacy, visibility or billing): regular expressions (PCRE) for how the guarded data is read: the query call, not the bare name. Generic form: `(from|join|findAll)\\(orders\\b` matches the code that queries `orders`; the bare word `orders` also matches every comment, type and test. `check-plan.py` runs `git grep -l -P` for each over tracked and untracked files (gitignore respected; not the change folder, not `.factory/`) and fails on an invalid pattern. A source file it finds must be a task's `files` or `allowTestEdits` path of this or an earlier milestone, a `surface` `exposure`, or a `deferred` `item` (which has a probe); the path must equal the entry, or the entry ends in `/` and is its folder. When many files read the guarded data, give each feature area one "surfaces" task that owns them, so they are built in parallel with the core task and not found as a gap after verification. A test file (under `test/`, `tests/`, `__tests__/`, `e2e/`, or named `*.test.*` or `*.spec.*`) that no task owns is only a `PLAN NOTE`: if it asserts the old behaviour, add it to `allowTestEdits`.
- `mayTouch` (milestone, optional): path globs (`src/api/*`, `tests/api/`) the owner approves with the plan, for the plan-gap fix rounds: the files and existing tests a `gap` may touch without a new approval. Relative, no spaces or commas, never everything. Ask for it on milestones with access or privacy requirements, seeded from the files the `guards` check listed. Without it a gap parks the milestone. `test-integrity.sh` reads the coordinator's logged `GAP-FIX` lines and keeps only paths matching it.
- `gapRounds` (milestone, optional): how many gap rounds the milestone may log, a whole number 1 to 5, default 3. The run grants itself rounds past it up to 5 in all, each logged `DECIDED <M> gap-round-<n>`; past 5 the milestone carries or parks.
- `rule` (milestone, required with `guards`): who may read or change the guarded data, in one sentence, including role changes and moves between scopes ("a guest reads only comments they wrote, wherever the comment moves"). The security review judges findings against it.
- `ruleTest` (task, `true` on exactly one task of a milestone with `guards`): the test of `rule` across every read path in `surface` and every file `guards` found. It is built and finished before the other tasks (`task-step.py start` refuses them until then), so later fixes start from the rule, not from one hole at a time.
- `securityRounds` (milestone, optional): how many security fix rounds a risky milestone may use, a whole number 1 to 3, default 1. The coordinator logs every review with `task-step.py review`; the run grants itself rounds past it up to 3 FAIL rounds in all (`DECIDED <M> security-round-<n>`); past 3 the finding is carried into the next milestone or the milestone is parked, and `gate` needs a last PASS or a `CARRIED` line for the failing rule.
- Task prose and json agree: every backticked path in a task bullet's `Owns`, `Edits`, `Creates` or `Adds` sentence is in that task's `files` or `allowTestEdits`, or `check-plan.py` fails. The scripts read only the json.
- `deferred` (milestone, optional): `{item, reason, probe}`. `probe` is the command you ran and what it showed. A reason written as a fact without a probe fails.
- `effort` (task, optional): `low` for mechanical code or text replacement, `medium` for routine work, default `high`. The builder runs on Sonnet 5.5 at this effort.
- `model` (task, optional): `haiku`, `sonnet` or `opus`, default `sonnet`. The builder dispatch passes it with `effort`.
- `verifier` (milestone, optional): `{"model": "sonnet" | "opus", "effort": "medium" | "high"}`, default Opus 5.5 high. The verifier dispatch passes it. Security review of a risky milestone is not affected.
- `allowTestEdits` (task, optional): existing test files this task edits, nothing else. A top-level `allowTestEdits` fails. `test-integrity.sh` reads it per task. An edited test must only add (blocks, assertions); a JSON fixture must keep every key and list item it had.
- `testChanges` (task, optional): the existing test blocks this task may rename or remove, because an approved requirement changed them: `{"file": "<path>", "block": "<old name>", "to": "<new name>", "why": "<reason>"}` for a rename (the assertions stay), `{"file", "block", "remove": true, "why"}` for a removal. `file` must be in the task's `allowTestEdits`, `why` is non-empty, and exactly one of `to` and `remove` is given (`check-plan.py` fails otherwise). A removal's `why` names the owner decision or the requirement change that makes the test obsolete. Block names match as the gate reads them (whitespace collapsed). The gate reads `testChanges` only from the plan at `--approved`, so the key is approved with the plan, or by a self-approved revision under a change's standing approval, or by the run's own DECIDED revision (`why` starts `DECIDED <qid>: <req id>`, see goal-briefing.md, "Decide or park"). A changed assertion or changed setup is a `remove` of the old block plus a new block the builder adds in the same file (add-only is allowed there), not a new kind of entry; a rename still may not weaken the block (fewer assertions, strict matchers traded for loose ones, an added skip or a raised timeout still fail), and anything not listed fails as before. `check-plan.py` fails a task whose prose has a sentence that renames or removes an existing test (`renames six test titles`) while the task has no `testChanges`; negated sentences and `skip` markers do not count.
- Milestone `tasks` only on detailed milestones. When present, their `covers` union equals the milestone's `covers`, and every `check` is non-empty.
- Task `needs` is a list and references tasks of earlier milestones only. Milestone ids are unique. A milestone has no `needs`.
- `files` are disjoint within a milestone. Task files are required once a milestone is detailed.
- Requirement ids are `req-<n>`, unique across the repo (`references/spec-standard.md`, "Ids and explainers"). The old `<spec>/R<n>`, `I<n>` and `C<n>` forms fail with a rewrite hint.
- Every requirement is covered by at least one milestone; every `covers` id exists in `requirements`. The plan's `requirements` equal the delta's ADDED, MODIFIED and REMOVED ids. A REMOVED id is covered by a task like any other: the task proves the old behaviour is gone.
