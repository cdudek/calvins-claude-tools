---
type: plan
status: draft
created: 2026-12-12
author: Calvin Dudek
project: factory-engine
supersedes: none
---

# Port Factory 1.x into the engine, then delete 1.x

**Owner decision (2026-12-12):** port what the 2.0 engine still uses from 1.x into native engine code, delete all of 1.x, no shims, no 1.x for old runs. Sous (`.../scratchpad/sous`) is the model only where it has an equivalent: it has plan sections parsed in code (`starters/default/steps/plan/eval.ts`), a checks list with `when` (`verify/eval.ts`) and a merge step. It has **no** test integrity, task ownership, ledger or receipts, so those ports are ours.

**Repo:** `/Users/calvindudek/projects/calvins-claude-tools/.worktrees/factory-engine-live-fixes` (all paths below relative to it). Engine source: `engine/factory-engine/src/factory_engine/` (`E/`). 1.x scripts: `plugins/factory/skills/run/scripts/` (`S/`).

**Method, one rule per batch:** port the *test* first (translate the 1.x tests of the kept behaviour into engine tests), then the code, then run `loop.sh`. A check stays only if the engine or a prompt reads what it validates, or it prevents a defect in `~/.factory/eval/factory-hello/defects.md`. Everything else is dropped as overfit.

## 1. Inventory: where the engine touches 1.x

The single seam is `E/legacy.py`. `Legacy.run` shells out to `S/task-step.py <cmd> <plan> [M] ... --approved <sha>` (`legacy.py:101-120`); `Legacy.ledger` loads `S/ledger.py` by path (`legacy.py:84-97`); `LegacyPort` is the Protocol the steps use (`legacy.py:51-62`). GO writes the scripts folder into the plan as `plan.legacy = {planPath, approved, scripts, slug}` (`cli_go.py:262-265`), and `agents/port.py:146-153` reads `legacy.scripts/../references`.

### 1a. task-step.py commands the engine calls

| 1.x command (S/task-step.py) | Engine caller | Behaviour | Covering test today | Target native module |
|---|---|---|---|---|
| `preflight` (`:3275`) | `stepkit/simple.py:27` | run plan `preflight` entries, a second failure opens a credential item that holds only its `neededBy` | `test_task_step.py` (preflight cases), `test_stepkit.py` | `E/gate_run.py::preflight` (P4) |
| `target [--resume]` (`:1698`) | `stepkit/native.py:113,600`, `simple.py:79` | record the integration tip as the milestone's target SHA; run `setup` once; state in git common dir (`:281`) | `test_task_step.py`, `test_waits.py` | `E/tasks.py::target` (P3) |
| `runnable --scope M` (`:3316`) | `native.py:116` | tasks startable now (deps accepted, not settled) | `test_task_step.py` | `E/tasks.py::runnable` (P3) |
| `start` (`:2042`) | `native.py:170,244` | task branch + worktree at milestone head, `setup`, reattach a surviving branch | `test_task_step.py`, `test_speed_disk.py` | `E/tasks.py::start` (P3) |
| `finish` (`:2712`) | `native.py:187,255` | integrity, hand-back tests (detached), merge, ledger `accepted`/`nochange`; refusal text returned to the builder (defect 33) | `test_task_step.py`, `test_integrity.py`, `test_review_fixes*.py`, `test_gap_rounds.py` | `E/tasks.py::finish` + `E/integrity.py` (P3) |
| `attempt` (`:4269`) | `native.py:225` | count one failed pass per kind, budget exhaustion | `test_task_step.py`, `test_gap_rounds.py` | `E/tasks.py::attempt` (P3) |
| `drop` (`:4218`) | `simple.py:284` | revert a task merge and its dependents | `test_task_step.py` | `E/tasks.py::drop` (P3) |
| `gate`, `gate --poll` (`:2861`, `:2927`) | `stepkit/gate.py:36,89` | detached suites candidate vs base, checkpoints, security + rule test, gate receipt | `test_task_step.py`, `test_speed_disk.py`, `test_e2e_tiers.py` | `E/gate_run.py` (P4) |
| `hardener` (`:3012`), `score` (`:2989`) | `stepkit/review.py:84,121,126,220` | record the result as a ledger record | `test_task_step.py` | ledger append in `stepkit/review.py` (P4) |
| `verify --report` (`:4086`) | `stepkit/verify.py:139` | parse the verifier markdown into `verify` records | `test_task_step.py` | direct ledger write from the findings schema; delete `report.to_legacy_markdown` (`stepkit/report.py:101`) (P4) |
| `digest` (`:3309`) | `legacy.py:128`, `verifier/prompt.md:46` | holdout digest the verifier must repeat | `test_task_step.py` | `E/holdouts.py::digest` (P1); the brief hands it over, the prompt line goes (defects 25, 28) |
| `update` (`:4325`) | `simple.py:76` | merge the integration tip into the milestone branch | `test_task_step.py` | `E/tasks.py::update` (P5) |
| `integrate` (`:1738`) | `stepkit/publish.py:28` | advance the local integration ref by compare-and-swap | `test_task_step.py` | `E/tasks.py::integrate` (P5) |
| `release-merge` (`:4415`) | `publish.py:135-150` (text regex `HANDOFF`) | PR ready, record `handoff`, never merge | `test_task_step.py` | `stepkit/publish.py` writes the record itself (P5) |

### 1b. In-process reads of 1.x code

- **`ledger.py`** (`legacy.py:84-97`, calls `read`, `code_sha`, `digest`): copy into `E/ledger.py` byte-compatible (same ref `refs/factory/<slug>/ledger`, same JSONL, same `code_sha`). Test: golden test that the native `code_sha` and `digest` equal the 1.x values on a fixture repo. This is what keeps a migrated run's evidence valid (section 6). Covered by: `test_stepkit.py` receipts cases; parity fixtures.
- **`spec-patch.py`** (`stepkit/delta.py:24-29,87,98,125`): copy parse/apply/check into `E/spec_patch.py` (83 lines). Test: `test_stepkit.py:803-832` already runs it for real.
- **`check-plan.py`** (`cli_go.py:147-170`, subprocess, `--all --approved`): port the kept checks to `E/plancheck.py` (section 3b). Covered by `test_go.py`, `S/test_check_plan.py` (1,515 lines, port only the kept cases).
- **`test-integrity.sh`** (via `task-step.py:2102`, `shell/json-step.sh` + `tests/test_scripts_scrub.py:162`): port to `E/integrity.py` (section 3a). Covered by `S/test_integrity.py` (1,537 lines).
- **`read_block` / `engine_plan`** (`cli_go.py:38-50,64-83`) already native; they stay and gain the `standards` rule.

### 1c. Plan, ledger and progress-log formats the engine parses

- **plan.md**: the fenced ```` ```json factory ```` block (`cli_go.py:36`); `intent.md` outcomes; `## Outcome` fallback (`cli_go.py:117-123`). Kept as is: the block is the interface for every approved plan, including heydiff's.
- **Plan progress log** (a comment block in plan.md): `native.py:372-414` reads and **writes** `GAP-FIX <M> round=n files=... tests=...` lines and `ARCH-FIX <M> files=...` (`native.py:457-472`) and commits them to the plan; 1.x test-integrity reads them at HEAD. Dropped in the port (section 3, "gap rounds"): grants live in the ledger, not in plan.md. This also ends the plan-moves-the-base class (defects 41, 60, 63).
- **Ledger** `refs/factory/<slug>/ledger` (`S/ledger.py:1-17,23`): the engine reads record types `verify`, `gate`, `accepted`, `nochange`, `dropped`, `attempt`, `hardener`, `merged` (`stepkit/receipts.py:15-16,46-94`, `native.py:221`, `review.py:77-117`, `gate.py:76`, `simple.py:276-289`). Native writer also needs `checkpoint`, `score`, `widen`/`grant`, `handoff`, `decided`, `open`, `resolve` only if grep shows a reader.
- **Engine record** `refs/factory/<slug>/run` (`store.py`), key `plan.legacy` read at `native.py:62,389,460,579,609`, `adr.py:30-75`, `verify.py:89-106`, `review.py:28`, `standards.py:88`, `cli_owner.py:129`, `delta.py:56,83`, `publish.py:53-125`; 28 `legacy:` lines in the three flows (`flows/*.yaml`).
- **`--scripts` plumbing**: `cli_go.py:376-379,389-396,416`, `FACTORY_SCRIPTS`, `.factory/check-plan.py` lookup, `new-run.sh` (`~/.factory/eval/factory-hello/new-run.sh`, `scripts-path.txt`), 1.x hook `hooks/sync-scripts.py` copying scripts into `<repo>/.factory/`.
- **Script copying into run checkouts**: only the 1.x hook (`hooks/sync-scripts.py:15-20`, a manifest at `~/.factory/manifest.json` that `test-integrity.sh` reads). The engine itself copies nothing; the verifier prompt calls `python3 .factory/task-step.py digest` (`steps/verifier/prompt.md:46`), which is why `.factory/__pycache__` dirtied the tree (defect 49).
- **References**: `agents/port.py:146-153` exposes `<scripts>/../references` to every role; prompts name `references/scorers.md` (`steps/run-scorer/prompt.md:4`), `references/review-policy.md` (`steps/standards-review/prompt.md:39`), `references/hardener.md` (`steps/hardener/step.yaml:1`).
- **Prompts that name 1.x**: `steps/build-tasks/prompt.md:22`, `builder-fix/prompt.md:21` ("test-integrity refuses"), `hardener/prompt.md:12` (`task-step.py hardener ...`), `run-scorer/prompt.md:8` (`task-step.py items --all`), `verifier/prompt.md:23,35,46`. Rewrite in P3-P5 as each command goes native.
- **Tests that import 1.x**: `tests/parity_1x.py`, `tests/test_parity.py` (shadow parity, the whole point is 1.x), `tests/test_go.py:19,98,184,196,247` (`--scripts`), `tests/test_stepkit.py:35,803-832`, `tests/test_owner.py:455` (reads `factory-status.py`), `tests/test_scripts_scrub.py:16,162`.

## 2. 1.x only: delete

Deleted in the last batch (P7), after the grep gate in section 7 is clean. Everything under `plugins/factory/` unless noted.

- [x] **Scripts** (`skills/run/scripts/`, 22,487 lines in all): `task-step.py` (4,682), `check-plan.py` (1,654), `test-integrity.sh`, `goal-brief.py`, `factory-board.py`, `factory-status.py`, `factory-host.py`, `ledger.py` (after P1), `spec-patch.py` (after P1), `compare.py`, `discover-tests.py`, `factory-patterns.py`, `retro-inputs.py`, `migrate-name.py`, `scrub.sh`, `conftest.py`, and all 27 `test_*.py` there (incl. `test_task_step.py` 2,915, `test_integrity.py`, `test_check_plan.py`, `test_goal_brief.py`, `test_factory_status*.py`, `test_waits.py`, `test_speed_disk.py`, `test_e2e_tiers.py`).
- [x] **Skills**: `skills/run/SKILL.md` (162 lines, the `/goal` flow; replaced, section 5), `skills/lead/` (SendMessage coordination of `/goal` sessions, needs `factory-host.py` and `factory-status.py`), `skills/improve/` (needs `factory-patterns.py` and `task-step.py` checks; see P7 note), `skills/plan/test_plan_skill.py` after rewrite.
- [x] **Templates**: `skills/run/templates/kickoff.md`, `wizard.sh`.
- [x] **References only 1.x**: `goal-briefing.md` (26K), `run-stations.md` (24K), `decision-sheet.md` (14K; the engine's `questions.py` owns owner questions), `board.md`, `wizard.md`, `retro.md`, `research.md`, `checks.md`, `files.md`. **Keep and move** (plan skill and prompts use them): `intake.md`, `grilling.md`, `intent-template.md`, `spec-standard.md`, `design-template.md`, `plan-template.md`, `plan-small-template.md`, `plan-standard.md` (strip the keys that go in 3b), `review-policy.md`, `approval-brief.md`, `scorers.md`, `hardener.md`, `ux-checks.md`, `slop-checks.md`, `test-strategy.md` (only if `tests` key stays; else delete). Decide each by grep, not by this list alone.
- [x] **Hooks**: `hooks/hooks.json`, the 1.x PreToolUse hook file (replaced by the engine's own hook module under `E/guards/`, whose docstring says so at line 4), `stop-park-dialog.py` (1.x `/goal` Stop hook; the engine asks through the tracker and `questions.py`), `sync-scripts.py` and the four `test_*` files in `hooks/`.
- [x] **Agents**: `agents/builder.md`, `verifier.md`, `ux-verifier.md` (142 lines), `run-scorer.md`, `standards-reviewer.md` (the engine has its own `steps/*/prompt.md` for each). Keep `agents/architect.md` (plan station 5 uses `factory:architect`).
- [x] **Outside the plugin**: committed copies `.factory/{task-step,check-plan,goal-brief,ledger,compare,spec-patch,factory-status,factory-patterns}.py`, `test-integrity.sh`, `scrub.sh`, `wizard.sh`, `kickoff.md` at the repo root; `plugins/factory-status/bin/factory-board.py`, `factory-status.py` (the statusline plugin becomes a 3-line call to `factory status`, or goes); `tools/factory-eval/` (the 1.x eval harness, 18 files; `.github/workflows/ci.yml:61-62` runs it); `ci.yml:47-60` (three 1.x pytest jobs and the "plan check, integrity, status, hooks" job); `README.md` and `plugins/factory/README.md:74-88` 1.x text; marketplace entry text.
- [x] **Engine-side 1.x**: `E/legacy.py`, `E/shell/json-step.sh`, `E/stepkit/report.py::to_legacy_markdown` (`:101`), `E/stepkit/fake.py` LegacyResult fakes, `tests/parity_1x.py`, `tests/test_parity.py`, the `--scripts` option and `FACTORY_SCRIPTS`, `legacy:` in the three flows, `tests/test_scripts_scrub.py`.
- [x] **Eval entries**: the plugin-suite lines `ok factory: validate / pytest / eval` in `~/.factory/eval/factory-hello/plugin-suite.log` (what runs them: `ci.yml` jobs above), and the `scripts-path.txt` / `--scripts` lines of `new-run.sh` (`loop.sh:18-30` only needs `factory`).
- [x] **Keep, not 1.x**: `E/guards/`, `E/scrub.py` (env scrub, not `scrub.sh`), `E/trackers/`, `changes/` and `docs/factory/` history, `plugins/factory/skills/plan/references/{architecture,go}.md`.

**Grep of `plugins/factory/**` for references that would dangle** (each is fixed by the batch named):
`skills/plan/SKILL.md:12,19,43` (`.factory/check-plan.py`, `../run/references`, `../run/scripts`; P2/P6), `skills/lead/SKILL.md` (`factory-host.py`, `factory-status.py`), `skills/improve/SKILL.md` (`factory-patterns.py`, `task-step.py`, `test-integrity.sh`, `check-plan.py`), `hooks/hooks.json` (three hooks), `hooks/sync-scripts.py:15-20`, `README.md:74-88`, `agents/*.md` (verifier/builder name `task-step.py`).

## 3. What 1.x still guarantees, and the smallest native form

### 3a. Test integrity (finish and gate rounds) -> `E/integrity.py`

Input is explicit arguments, not plan.md progress lines: `repo`, `base`, `task` (its `files`, `allowTestEdits`, `testChanges`), `grants` (ledger), `protected` globs, `baselines`. Output is a typed result `{ok, violations:[{kind: fix|owner, path, why}]}`. `fix` goes back to the builder as `refused` text (defects 20, 32, 33 behaviour kept); `owner` opens an item through `questions.py`.

Keep:
- [ ] **No weakened tests:** an existing test file edited or deleted unless in `allowTestEdits` with a matching `testChanges` entry (rename/remove, non-empty `why`); new tests only in a task file's directory (anywhere in a gap round); added `skip`/`only`/`xit`/`xdescribe`/`@pytest.mark.skip`/lint-suppression/`|| true` lines, with a word boundary (defect 17: `exit(` must not match `xit(`); count of test blocks per file may not drop.
- [ ] **Scope:** every changed path is in the task's `files`, a new test, `allowTestEdits`, a ledger grant (`widen`, gap round) or the architecture-fix set (`profiles.is_architecture_path`, `profiles.py:50-60`); a path of another milestone or task is refused.
- [ ] **Protected paths:** `PROTECTED` from `profiles.py:27-31` (specs, delta, intent, design, plan, `.github/**`, `.factory/**`) plus the plan's `protected` and root `package.json` `scripts`; a change opens an owner item unless the approved task `files` lists exactly that path (defect 9, already in profiles). Native owner approval of a protected change = the question answer recorded in the ledger as a grant (defect 19, 45), not a plan revision.
- [ ] **Baselines:** `baselines` entries may change only when none gets worse, or by path-only rename with identical content (cheap, 40 lines).

Drop as overfit:
- `--owner` self-approved plan revisions, `DECIDED` JSON entries and `strip_decided`, `--carried`, `--pin` (bug flow), `--checked` (per-commit check chain), the `$HOME/.factory/manifest.json` shipped-bytes exemption, `NEXT: DECIDE` as a third class (defect 32 proved it only caused parking), progress-line parsing of the gap and architecture lines.
- The "test titles must carry the covered req id" refusal added for blueprint rule TEST-14 (defects 72-74): blueprint-specific; the plan's `standards:` plus the standards review now cover it. **Owner to confirm.**

Tests: translate from `S/test_integrity.py` only the cases for the four kept rules, plus regression cases for defects 17, 18, 37, 59, 61. Provable by: a task that edits an existing test is refused; a task that touches a sibling's file is refused.

### 3b. Plan checks -> `E/plancheck.py`, called by `go` (replaces `cli_go._check_plan`)

Rule for what stays: the engine or a prompt reads the key, or a defect needs it. Input is the committed plan at the approved SHA.

Keep (from the 29 `*_errs` in `S/check-plan.py`):
- [ ] **Structure:** the json block parses; milestone and task ids; every task has `files`; no file owned by two tasks of the same milestone; `needs` acyclic and resolvable (feeds `deps_of`, `cli_go.py:263-280`); the first milestone has tasks; `PLAN-NEXT` (untasked milestone) blocks GO (kept as is, `cli_go.py:162-168`).
- [ ] **Traceability** (`intent_errs`, `id_errs`, `approved_errs`): every requirement `req-<n>` cites an outcome or constraint; no `[NEEDS CLARIFICATION` left; plan, delta and intent equal the approved commit (GO already insists on a clean folder, `cli_go.py:236-239`).
- [ ] **Keys the engine reads, range-checked:** `mayTouch` (narrow globs), `gapRounds` 1-5, `securityRounds` 1-3, `layer`/`ui`, `risky`, `guards` + one `ruleTest` task, `seams`, `testChanges` (feeds 3a), `preflight`, `production` patterns (the engine hook module in `E/guards/` reads them, lines 70-75), `tests.suites` (no parallelism switched off), `checks`, `adrs`, `uxCommands`, `hardenerCommands`, `shipping` keys, `setup`, `continueOnOpen`, `baselines`, `protected`, `design.md` modules and `module` ownership for M/L changes (`design_errs`).
- [ ] **Requirement coverage:** a requirement whose delta line names a backticked file no task or `mayTouch` covers is a fail (a gap fix could not own it).

Drop: `decision4` and the `boundary-map.yaml` floor (`decision4_errs`, `boundary_errs`), `decided_errs`/`owner_errs`/`strip_decided`, `fixes_errs`/`--revises`/`--carry` (the carry of gap lines across revisions, `check-plan.py:15-16`), `task_prose_errs` (prose bullets matching the json), `prose_errs` (id-in-parentheses style), `deferred_errs`/`surface_errs` unless a grep shows an engine reader, `ready_prefix`/`briefed` (goal-brief only).

Tests: port the kept cases of `S/test_check_plan.py`; add the new rule below.

### 3c. Task ownership

Native in `integrity.py` (scope rule above) plus `tasks.py::runnable/finish`: one task owns its `files`; a gap or fix round owns its milestone's files plus any file the finding names (`native.py:278-306` `round_files`, already native, keeps its C2 decisions); the last-milestone gap round does not own every task's files. Per-round grants are ledger `grant` records `{M, round, files, why}` read by integrity, so no plan.md write. Docs-only architecture-fix visit: a ledger `grant` of kind `arch` replaces the plan-log line (`native.py:457-472`).

### 3d. Gap rounds

Native form: round number = number of `attempt` records of kind `gap` for the milestone + 1 (replaces `next_gap_round`, `native.py:372-382`); cap = `plan.gapRounds`; numbering past the cap is not a task id and never reaches finish (defect 59, 37); exhausted goes to `drop-failed` exactly as the flow already says (`flows/milestone.yaml`). Drop the 1.x "self-granted rounds with a DECIDED" and the commit of plan-log lines. Tests: `S/test_gap_rounds.py` (76 lines) translated whole; it is already the right size.

### 3e. Receipts and ledger

Keep `E/stepkit/receipts.py` as is (pure over the record list). `E/ledger.py` = the 1.x file (260 lines): CAS append in a git ref, `read`, `code_sha`, `digest`, `ZERO`, `TYPES`; trim `TYPES` to what the engine reads or writes; `rekey` stays only inside `read` while a migrated ledger may carry it. Drop: `launch`, `imported`, `retry`, `carry`, `escalate`, `lease`, `fault`, `wizard`, `reoption`, `answer`, `wait`, `waitend`, `items --sheet`, `lane`, `done`, `answers` (the engine record, `questions.py` and the executor own questions, waits and the run outcome). Mandatory-receipt rule (A1-8: integrate and release-pr refuse without suites + integrity + security + gate + verify at this code SHA and holdout digest, `receipts.py:50-94`) is unchanged and is the guarantee to protect. Tests: `test_stepkit.py` receipts cases + the golden `code_sha`/`digest` equality test (P1).

## 4. Plan-side rule: `standards:` refuses at GO

Today it is a note: `S/check-plan.py:519-545` (`standards_errs`; the NOTE at `:533`). The engine has the manifest (`E/stepkit/standards.py`, `manifest()`, root + changed-folder AGENTS.md/CLAUDE.md, one-hop links, ADRs) and `stepkit/checks.py:86` `is_code`, but nothing that refuses.

- [ ] In `plancheck.py`: **refuse** (`PLAN FAIL`, GO stops with one line) when the repo has `AGENTS.md` or `CLAUDE.md` at the approved commit and a task whose `files` include a code path (`checks.is_code`) has neither a non-empty `standards: [<repo path>[#anchor]]` (each path must exist at the approved commit) nor `standards: "none: <reason>"` (a non-empty reason). Message names task id and the manifest paths it could cite.
- [ ] The rule computes the manifest from the task's folders with the existing `standards.manifest` (no rule ids, no stack names in code; C1 of `sous-port.md`).
- [ ] `build-tasks` and `builder-fix` already inline `standards`; `standards-review` eval already requires "Standards read" to cover the manifest. No change there.
- [ ] Tests (`tests/test_plancheck.py`): repo with AGENTS.md and a code task without `standards` -> refused; with `none: reason` -> ok; repo with no agent files -> ok; docs-only task -> ok; named path missing -> refused.
- [ ] **Eval consequence (owner to decide):** the frozen base plan `changes/2026-12-11-hello-base` (`loop.sh` note, 2026-12-12: "base plan stays frozen as the 'plan missed it' case") no longer passes GO because it assigns no standards. Recommendation: update the base plan to name `standards:` from the manifest, and keep the "plan missed it" case as a unit test of the review-and-fix net, not a live GO. Alternative: keep one frozen plan with `standards: "none: <reason>"`, which defeats the point of the rule. Do not weaken the check.

## 5. Run entry point after 1.x

One command, one skill, engine only. Today: `/factory:plan` (2.0, `skills/plan/SKILL.md`) ends in `factory go`, then the owner runs `factory run <issue>`; `/factory:run` (1.x, `skills/run/SKILL.md`) is the `/goal` flow. After:

- [ ] **`/factory:run <slug> [intent]`** is the 2.0 skill: the content of `skills/plan/SKILL.md` moved to `skills/run/SKILL.md`, `skills/plan/` deleted (a rename means everything: folder, name, description, README, `ci.yml` pytest path for `test_plan_skill.py`). Name `run` because the owner types `/factory:run`; "plan" is what its first half does.
- [ ] **Starts:** a slug with no `changes/<slug>/plan.md` -> stations 1-10 of the current plan skill (grill ... approval, commit, `factory go changes/<slug> --approved <sha>`), last line the printed `factory run <issue>`.
- [ ] **Continues:** a slug with a run record -> `factory status` (engine, `cli_owner.py:65-68`, per-run line), then by state: `ready/running` -> print `factory run <issue>`; `parked/needs answer` -> ask the open questions as `AskUserQuestion` dialogs from `factory status --json` and record each with `factory answer ITEM=OPTION` (`cli_owner.py:57-60`), then `factory resume`; plan changed after approval -> new change folder (engine rule, `cli_go.py:236-239`).
- [ ] **Removed from the skill:** the `check-plan.py --all` routing, `goal-brief.py`, the kickoff, `/goal`, `task-step.py done/answers/items`, lead sessions, the "1.x runs" rule, "Resume a parked run", the end-of-goal review (`SKILL.md:24-36`), the Stop hook. `Prerequisites` table keeps the engine and tracker rows, drops "The 1.x scripts".
- [ ] **Commands:** none exist in `plugins/factory` (there is no `commands/` folder); `/factory:lead` and `/factory:improve` are skills and go (P7). The engine CLI is the command surface: `factory init | go | run | status | answer | resume | ui | watch`.
- [ ] **Plan step 10** drops "record `approved: <sha>` in the plan's first progress entry and commit that too (the 1.x board reads it)": that second commit moved the base (defect 63). GO takes `--approved` and the run record carries it.
- [ ] **`plan-standard.md`** (31K) loses the 1.x keys listed under "Drop" in 3b, so the plan skill never teaches a key `plancheck` ignores.

## 6. Migrating an in-flight 1.x run (heydiff)

Minimal procedure, one command `factory adopt <slug> --approved <sha>` (P6), run once per run. Heydiff's run state is not visible from this checkout (`~/projects/heydiff/*` repos have no `refs/factory/*` and no `changes/` locally), so **confirm which repo and which checkout holds it before P6**; the procedure assumes the 1.x layout in `S/ledger.py:1-17` and `task-step.py:281`.

What carries over unchanged, and why it is safe: `plan.md` json block and `intent.md`/`delta.md` (the engine reads the same block, `cli_go.py:36`), the approved SHA, the ledger ref `refs/factory/<slug>/ledger` (P1 keeps its format and `code_sha`, so every `verify`/`gate`/`accepted` receipt still matches its code), the integration ref `refs/factory/<slug>/integration` and milestone branches `milestone/<slug>-M*`, and the hidden-test store outside the repo (the default path `go` and `run` already use, defect 3).

- [ ] **Stop 1.x cleanly:** end the `/goal` session; no detached suite running (`task-step.py status` shows none, or wait for `PENDING` to clear); worktrees committed or clean.
- [ ] **Park the loose ends:** any ledger item the 1.x run left open stays in the ledger; the owner answers them after adoption through `factory answer` (they appear as questions because adopt writes each open `open` record without a matching `resolve` into the run record `issue.items`).
- [ ] **Plan check at the approved SHA:** `adopt` runs `plancheck` on it. Tasks with an `accepted` record are exempt from the `standards:` rule (their code exists); every unbuilt code task must name `standards:`. If any does not, adopt stops with the list: the owner approves a plan revision (the normal approval dialog), and adopt is rerun with the new SHA. The ledger needs no change: receipts are keyed by code SHA and `req_hash` (`legacy.py:134-146`, to be moved to `E/ledger.py::req_hash`), not by the plan's SHA.
- [ ] **Write the run record:** `adopt` builds `plan` via `engine_plan(block, {planPath, approved, slug})` (the new `change` key, no `scripts`), `status=READY`, `frozen` digests of the shipped flows, and creates the tracker parent plus one child per milestone through the code `go` uses (`cli_go.py:262-290`); children of milestones whose tasks are all `accepted`/`dropped` in the ledger and that carry a `merged` record are set to the done state.
- [ ] **Resume point:** `factory run <issue>` walks the milestone flow: `build-tasks` asks the ledger which tasks are settled (`native.py:139`, `receipts.py:15-16`) and only builds the rest; `verify` reuses a `verify PASS` at the same code SHA and holdout digest (`receipts.verified`, `receipts.py:45`); `integrate` refuses without the receipts, so nothing ships unproven.
- [ ] **Delete the 1.x leftovers of that repo:** `.factory/{task-step,check-plan,...}.py` (committed copies) in one commit, `kickoff.md`; `changes/<slug>/plan.md` progress log stays as history, never read again.
- [ ] **Proof:** `factory status` shows the run with the right milestone states; a dry run (`factory run <issue> --dry-run`, read-only per defect 2) lists the next steps and no step the ledger already settles. Unit-test `adopt` on a fixture repo made by the (still present) 1.x code in P6, **before** P7 deletes it: build a 1.x-state repo, adopt, assert the next step equals what 1.x `done` would have named (the cases in `tests/test_parity.py`). After P7 that test keeps its fixture as committed JSON.

## 7. Ordered batches

Each batch is one PR, a vertical cut: the engine runs end to end after it, `loop.sh` passes, and the 1.x scripts still exist untouched until P7. `Legacy.run` shrinks command by command (the only transitional seam, deleted in P6). Proof for every batch: `bash ~/.factory/eval/factory-hello/loop.sh <next suffix>` prints `PASS` (11-12 min, ~$5), plus `uv run pytest`, `uv run mypy src` and `uv run ruff check .` in `engine/factory-engine`, and the 1.x suite, which still passes because nothing of it changes.

### P1 (S): ledger, digest, spec-patch native
- [x] `E/ledger.py` (copy of `S/ledger.py`, `TYPES` trimmed), `E/holdouts.py::digest` (the `digest` command's logic), `E/spec_patch.py`; `Legacy.records/code_sha/holdout_digest/req_hash` and `stepkit/delta.load_spec_patch` call them; `legacy.py:84-97` and `delta.py:24-29` loaders go.
- [x] Tests: golden equality of `code_sha`/`digest`/`req_hash` against `S/ledger.py` on a fixture repo (the one test that needs both sides; deleted in P7 and replaced by committed expected values); `test_stepkit.py:803-832` runs on the native module.
- [ ] Eval: fresh `loop.sh` run; verdict unchanged. (pending: not run in the P1 batch, a live eval run uses the installed engine; also, `holdouts.store_dir` names the main checkout, `Legacy.run` no longer gets a `digest` command.)

### P2 (M): plan checks native, `standards:` refuses, `--scripts` gone from `go`
- [x] `E/plancheck.py` per 3b and section 4; `cli_go._check_plan` calls it in-process; `--scripts`, `FACTORY_SCRIPTS`, the `.factory/check-plan.py` lookup (`cli_go.py:376-396,416`) and the `scripts` param of `go()` (`:205,212,221`) removed; `legacy.scripts` stays in the record for now only as the path P3-P5 still need (set by `Legacy.from_inputs`, until P6).
- [x] (plan-standard.md only; `new-run.sh` and the base plan live outside this repo, owner to update) Update `new-run.sh` (no `check-plan.py`, no `--scripts`), the base plan (section 4), `plan-standard.md`.
- [x] Tests: `tests/test_plancheck.py` ported from the kept `S/test_check_plan.py` cases + the standards cases; `test_go.py` passes without `--scripts`.
- [ ] Eval: fresh run; GO output unchanged except check source.
- Note for P3-P5: `go` still records `legacy.scripts`, found by `cli_go.legacy_scripts(repo)`: `$FACTORY_LEGACY_SCRIPTS`, then `<repo>/.factory/`, then the engine checkout's own `plugins/factory/skills/run/scripts`. It is the only hook left; delete it in P6 with `Legacy`.

### P3 (L): task lifecycle and integrity native
- [x] `E/integrity.py` (3a), `E/tasks.py` with `target`, `runnable`, `start`, `finish`, `attempt`, `drop` (state per milestone in the git common dir as today, `task-step.py:281`); gap grants and arch grants as ledger records, `next_gap_round`/`_commit_gap_line`/`_arch_fix_line` rewritten (`native.py:372-472`) with no plan.md write; `finish` returns the refusal text (defect 33).
- [x] Prompts: `build-tasks/prompt.md:22`, `builder-fix/prompt.md:21` say what is refused in native terms.
- [x] (`test_gap_rounds.py` of 1.x tests verify narrowing and `done`, which the engine does not have; round numbering and grants are covered in `test_tasks.py` and `test_native.py`) Tests: `test_integrity.py` (4 kept rules + defect regressions), `test_tasks.py` (from `S/test_task_step.py` start/finish/attempt/drop cases only), `test_gap_rounds.py` ported whole, `test_native.py` updated.
- [ ] Eval: fresh run; M1/M2 build through native finish; the loop's "no lost findings" and probe checks pass. If the size forces a split, split at `integrity` (P3a, M) then `tasks` (P3b, M); P3a alone is not a vertical cut (finish calls it), so split only if the diff passes about 1,500 lines.


### P4 (M): gate, preflight, verify records
- [x] `E/gate_run.py`: launch suites candidate/base detached, checkpoints (`checkpoint` records), `--poll`, security + rule test, the gate receipt; preflight; `hardener`/`score` records appended directly in `stepkit/review.py`; `verify` records written from the findings schema in `stepkit/verify.py`, `report.to_legacy_markdown` deleted; verifier prompt loses the digest command (`verifier/prompt.md:46`) and the brief carries it.
- [x] Tests: `test_gate_run.py` from `S/test_speed_disk.py`, `S/test_e2e_tiers.py` (kept tiers only); environment-failure routing (defects 23, 31, 57, 58) as cases.
- [ ] Eval: fresh run; final-verify and the release gate pass; `.factory/__pycache__` no longer appears (defect 49).
- [x] Preflight is native (`stepkit/readiness.py::plan_problem`, `run_preflight`): the plan must exist at the approved commit and the commit must be reachable from HEAD, the base or `plan/<slug>`; a failing entry stops the build unless `neededBy` names only later work, which becomes a `credential` item. Test: `test_readiness.py` (plan on `plan/x`, unreachable plan, entries).
- Done in P4 beyond the list: the security `review` record (`verify req=security` + `attempt security`) is written by `stepkit/review.py`; `verify` appends its `attempt gap` charge itself; gate-suites has a new `environment` outcome that both flows route to `park` (defects 23, 31), after one retry of the plan's `setup`.
- Dropped from the gate on purpose: the `--round` narrow gate, `setup_current` (re-run setup when manifests changed), `clone_deps` for the baseline, the per-suite builder-attempt charge (builder-fix charges itself), the `narrow` verify report (the engine never briefs a narrowed round).
- Seam left for P3: `gate_run.integrity` calls `Legacy.integrity` (1.x `test-integrity.sh`); `gate_run.state`/`target_ok` read the 1.x milestone state file. P3 replaces those three and nothing else in `gate_run`.
- Eval: not run in this batch (a live run uses the installed engine, which this worktree does not install).

### P5 (M): update, integrate, release-merge native
- [x] (native in `E/integrate.py`, not tasks.py, to keep P3 apart; release-merge too, in `stepkit/publish.py`) `::update`, `::integrate` (compare-and-swap on the integration ref); `stepkit/publish.py` writes `merged`/`handoff` itself and drops the `HANDOFF` regex (`:135-150`), so defect 55 cannot recur; the release PR comes from the integration branch (defect 39) and `release-pr` stays idempotent (defect 64, listed as "Later" in `sous-port.md`; do it here if small).
- [x] After P5 the engine does not call task-step.py for update, integrate or release-merge. Still on `Legacy.run`: `target` in `refresh_run` (P3), plus the P3/P4 commands.
- [x] Tests: `test_publish.py` from `S/test_task_step.py` integrate cases; `test_parity.py` keeps passing against the still-present 1.x.
- [ ] Eval: fresh run reaches `done` with a handoff PR, probe 14/14, blueprint passed == applicable.

### P6 (M): run entry, `legacy` -> `change`, `factory adopt`
- [x] `plan.legacy` renamed `plan.change` `{planPath, approved, slug}` everywhere (all `legacy:` lines in the flows, `validator.py:32`, every reader in section 1c); `Legacy` class, `LegacyPort`, `scripts` and `_references` (`agents/port.py:146-153`) removed; the kept references move to `E/references/` (or the step folders) and the agent port exposes that folder; `factory adopt <slug> --approved <sha>` per section 6 with its test.
- [x] Skill: `skills/plan/SKILL.md` becomes `skills/run/SKILL.md` per section 5; `plan/references/{architecture,go}.md` move to `run/references/`; `ci.yml` path updated.
- [x] (dry run only; the real adopt and first step wait for the owner, see the notes below) Heydiff: adopt it (section 6), proof by dry run and by the first real step, only after the owner confirms the checkout.
- [ ] Eval: fresh run through the new skill text start to finish (`new-run.sh` calls `factory go`), `PASS`.
- Done in P6 beyond the list: `E/change.py` (`Change`, `ChangePort`: records, add, code SHA, holdout digest, requirement hash) replaces `Legacy`; `kit.legacy` is `kit.change`; `FakeLegacy` is `FakeChange` and has no command replies. `cli_go.write_issues` is the tracker half of GO, shared with `E/adopt.py`. `E/references/` holds `scorers.md`, `hardener.md`, `slop-checks.md` and `review-policy.md` (the skill keeps a byte-identical `review-policy.md` for the architect agent, a test compares them); the agent port exposes the folder. `ux-checks.md` and `test-strategy.md` are named by nothing (grep), so they go in P7 with the rest of the 1.x references.
- Adopt decisions: it never demands `rules` (GO does not either); `stuck` and `plan-next` ledger items describe the 1.x loop and are not carried over; `--dry-run` needs no tracker and reports what the plan check would refuse. Test: `tests/test_adopt.py` builds the in-flight state with the engine's own ledger module (byte-compatible), so it survives P7; the 1.x-generated parity cross-check was not added.
- Heydiff dry run (read-only): all three runs stop at the plan check, because the approved plans carry 1.x-era content the engine refuses (`testChanges` entries with `deleteFile`/`removed`, an intent.md line "None." read as an open question, a task with no `files`, milestones without tasks, a requirement path no task owns). Each needs a plan revision the owner approves, then adopt with the new SHA.
- Eval: not run (a live run uses the installed engine).


### P7 (S): delete 1.x
- [x] Delete everything in section 2, the 1.x committed copies in `.factory/`, `tools/factory-eval/` (with its CI line), the four 1.x CI jobs, `tests/parity_1x.py`, `tests/test_parity.py`, `tests/test_scripts_scrub.py` (the env scrub is covered by `E/scrub.py` tests), `E/shell/json-step.sh`; README text; bump `engine/factory-engine/pyproject.toml` and the plugin version (major: the run format changed; one release per batch).
- [x] `skills/improve`: gone now. A native `factory patterns` (reads `score` records across run records, prints candidates) is a new feature and not part of this port; record it as a follow-up, not as a deletion hedge.
- [x] **Grep gate (must be empty):** `grep -rnE "task-step|check-plan|goal-brief|factory-board|factory-status\.py|factory-host|test-integrity|ledger\.py|spec-patch|skills/run/scripts|FACTORY_SCRIPTS|--scripts|\.factory/(task|check)|legacy" plugins engine tools .github .factory`, excluding `changes/`, `docs/`, changelogs.
- [ ] Eval: a last fresh `loop.sh` run on the installed (`uv tool install`) engine plus the plugin from the marketplace path: `PASS`. The `plugin-suite.log` lines become `ok engine: pytest / mypy / ruff` and `ok plugin: validate`.
- Done in P7: the plugin hooks folder went whole (hooks.json, the guard hook, the Stop hook, sync-scripts and their tests); `ux-checks.md` and `test-strategy.md` went with the 1.x references (named by nothing); the `.factory/` committed copies and `kickoff.md` did not exist in this repo, so nothing to delete there. The golden tests of `test_ledger.py` hold committed expected values now; the status-line comparison test is gone with `factory-status.py`. CI: the four 1.x jobs and the eval harness job are replaced by one `factory plugin` job (`pytest plugins/factory`). Versions: engine `2.0.0`, plugin `2.0.0`.
- Grep gate scope: `plugins/factory engine .github README.md` through `git grep` (tracked files). `plugins/cct` is out of scope: its own `sdlc-run` uses the words `task-step` and `legacy`.
- Left to the owner or a later batch: the final eval run on the installed engine (`plugin-suite.log` lines), and `steps/plan/prompt.md`, which still shows `goalTurns` and `decision4` in its example block (the plan check ignores them).


## 8. Decisions this plan takes (reversible, recorded) and what needs the owner

**Taken:**
- Ledger format, ref name and `code_sha` stay byte-compatible (the migration depends on it).
- Grants and gap rounds live in the ledger; the run never writes plan.md again.
- `/factory:plan` becomes `/factory:run`; `lead` and `improve` go; a native patterns report is a follow-up.
- A check survives only with an engine reader or a defect-log entry; the dropped list is in 3a/3b.

**Owner to confirm (one dialog each, none blocks P1):**
1. The test-title/req-id refusal (defects 72-74) is dropped: the standards plan rule and review replace it. Recommended: drop.
2. The frozen "plan missed it" base plan (section 4): recommended: update it to name standards, keep the miss as a unit test.
3. Which checkout holds heydiff's in-flight 1.x run (none visible here); needed before P6.
4. `plugins/factory-status`: recommended: keep as a thin wrapper over `factory status`; alternative: delete the plugin.

## 9. Owner decision and the calls taken (2026-12-12)

- **Owner (dialog):** port, then delete all 1.x; in-flight runs move to 2.0, no parallel versions.
- **Req id in test titles:** dropped with 1.x; the standards plan rule and the typed standards review replace it.
- **Eval base plan:** gets `standards:` paths per task (which files to read, never which rule to apply); the "plan missed it" case stays as a unit test.
- **heydiff:** the factory runs live in `heydiff-web` and `heydiff-kit`; P6 adopts them.
- **plugins/factory-status:** deleted with 1.x; `factory status` is the one status surface.

### Rules per task: the plan assigns rules (owner decision, 2026-12-12)

- **Owner:** "the plan assigns rules." This replaces the P2 `standards` task field and the standards review's read-everything duty.
- **Evidence (eval run r22, `factory-hello/.factory/runs/2026-12-11-hello-r22/release/logs/`):** the `read` coverage eval made the standards review read all 52 standards files (`stepkit/standards.py` manifest, `maxIterations: 2`). Cost went from $5.33 to $12.84 and time from 11 to 24 minutes. The reviewer read `docs/blueprint/core/references/stack.md` and still skipped its two rules, STK-4 (zod at the edge) and STK-14 (package manager in the agent files). A reviewer cannot reliably apply 370 KB of standards. Sous puts rules into the spec the planner writes.
- **Plan format:** a task carries `"rules": [{"source": "path#anchor", "rule": "<the rule's own words>"}]` or `"rules": "none: <reason>"`. `source` exists at the approved commit; `rule` appears in that file (whitespace-normalised substring). Renamed everywhere (`plancheck.py`, `native.py`, `plan-standard.md`); no alias.
- **GO** validates the rules a plan carries and never demands them (correction from the coordinator: approved and old plans must run). The hard requirement sits in the `rules` step's eval.
- **`rules` step** (change flow, after `preflight`, before `milestones`; agent `rules-planner`, opus by default, `maxIterations: 2`): prepare skips the agent (outcome `skipped`) when every code task already has rules, or the repo has no `AGENTS.md`/`CLAUDE.md`. Otherwise the agent gets the tasks lacking rules, their files and the standards manifest, and quotes the applicable rules per task. The eval runs the plancheck source and quote check and refuses with a retry on a bad quote, an unknown task or a missing task; still wrong after the retry: `refused`, the run parks before any milestone. The output is run evidence (`steps.rules.output`), never written into plan.md; `run-flow` merges it into the tasks every milestone and release run sees (a plan's own rules win).
- **Builder brief** carries the task's `rules` and says each must be met (`build-tasks/prompt.md`).
- **Standards review** gets the rules of every task in the diff (dropped tasks excluded) and returns `rules: [{source, rule, verdict: met|broken|not-applicable, evidence}]` plus its usual `findings`. Code refuses a report with no verdict for an assigned rule (retry, then one open item), and turns each `broken` verdict into a blocker on the evidence's file (`files` routing to the architecture fix kept). The `read` coverage eval and the read-everything prompt text are gone; the manifest is now input to the `rules` step and the architecture check only.

- **Rule conflicts (eval run r23, 2026-12-12):** the approved plan's design note (one task declares every dependency, no task owns the agent files) contradicted two repo rules, and every step obeyed the plan without saying so. The `rules` step now also returns `conflicts: [{task, source, rule, plan, why}]`; the eval refuses (retry) a `rule` not in its source or a `plan` text not in the change's plan.md, design.md or delta.md. Each conflict is an open item `plan contradicts repo rule: "<rule>" (<source>) vs plan "<plan>" [<task>]: <why>` and a line under `## Plan contradicts repo rules` in the release PR body (the PR body had no open-item path before; the release flow now hands `plan.ruleConflicts` to `release-pr`). The run is not parked: the plan is owner-approved. Shortcut: the body is written when the PR is created, so a PR that already exists keeps its body.


- **Owner, 2026-12-12 evening (eval f10, f7):** a fix round may edit a test this change wrote (not in the approved plan commit); tests from before the change stay locked (`integrity.Scope.before`). The release runs every review once on one candidate, then one fix round with all findings, then the chain once more; only a still-failing requirement gets a second round, what is left after that is an open item, or a park for a requirement (`review-triage`, `fix-all`).
