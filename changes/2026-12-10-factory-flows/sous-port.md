---
type: plan
status: in-progress
created: 2026-12-11
author: Calvin Dudek
project: factory-engine
supersedes: none
---

# Sous port: what we copy next

**Owner direction (2026-12-11):** copy as much as possible from sous. A model never makes the score or the verdict; code does.

**Sous reference:** `starters/default/steps/*` and `packages/core/src/*` (github.com/sousfactory/sous at 9e58cb5).

**Already done on this branch:**
- Findings schema and eval ported (`stepkit/findings.py`); verdicts are computed in code.
- Clean checkout for the verifier (defect 56).
- Checks run in code in a fresh worktree (`stepkit/checks.py`).

**Kept as our own:** holdout scenarios, the independent verifier, the hardener, test integrity, the architecture check (D12), the handoff end state, parallel task scheduling.

## Batch A: small (S), one builder

- [x] **A1. Review prompt rules.** Copy from sous `review/prompt.md` into standards-review, security-review and verifier:
  - the fixed severity definitions
  - finish every axis over the whole diff before reporting
  - err toward reporting and say why
  - report tautological, weakened or deleted tests
  - the read-only wording
- [x] **A2. The output schema in every prompt.** `agents/port.py::compose_prompt` appends the step's JSON Schema, as sous `outputContract()` does. A unit test checks that every prompt references only declared inputs.
- [x] **A3. The agent cannot set the outcome.** `_result` ignores an `outcome` key in the agent's envelope; only evals and scripts set outcomes.
- [x] **A4. Checks.** Add `when:` (a folder the diff must touch) to `checks.py` entries. With no checks configured, write `WARN: no checks configured` into the evidence file.
- [x] **A5. Conflicts.** Add a conflict section to the builder-fix prompt, copying sous's sync-resolve rules:
  - base behaviour wins unless this spec changes it
  - never abort, reset or rebase
  - one commit per fix
  - do not run the full checks

  Also detect a merge left in progress in `refresh-from-tip`.

## Batch B: medium (M), one builder after A

- [x] **B1. Events.** Emit `span.open` before each agent call, and `run.end` with outcome done, blocked, crashed or interrupted.
- [x] **B2. Crash recovery.** Persist the session id and the iteration after every agent call, so a crash resumes inside the visit.
  - Left out: `span.open` is per step visit (not per agent call); a visit resumes only when an agent call finished (saved session + iteration), otherwise a rerun starts a new visit as before.
- [x] **B3. Refutation path.** The fix output gets `refuted: [{finding, reason}]`; the next review judges the reason, not the diff. The builder gets a `decisions[]` ledger for departures from the spec.
  - Left out: only standards-review (release flow) reads `refuted`; security-review (native) and the milestone flow do not yet. `decisions` is kept in the fix step output, no reviewer reads it yet (B5 divergence lines).
- [x] **B4. Plan rules.** A choice is an open question only if the readings differ in observable behaviour or it is expensive to reverse; everything else is a recorded assumption. Sections are parsed in code, and "None." counts as empty. Each task gets a `## Where` touch list. The applicable blueprint rules are cited as acceptance text.
  - Left out: `## Where` is the task's `files` list, documented as the measured touch list (plan-standard) but not enforced; blueprint-rule citation is documented only, no check.
- [x] **B5. Premise check.** Runs once per milestone when the base moved since GO. A blocking verdict needs evidence. Divergence lines go to the builder and the reviewer, never to the verifier.
  - Left out: the milestone flow's `premise` step runs when `plan.baseMoved` (the engine sets it from the approved commit's merge-base with the base). The builder gets the divergence lines; the reviewer does not yet (the release flow is a separate run, so standards-review cannot read the milestone's step output). No test of `base_moved` against a real git repo.

## Batch C: standards reach the builder, honest checks, tighter scope, cheaper runs

**Why:** r18 to r21 all miss the same two repo rules (STK-4 input validation, STK-14 package manager in the agent files). The plan never assigns them, the builder never reads them, and the standards reviewer sampled the standards and skipped `stack.md`. Codex and a Claude explorer read sous at 9e58cb5: sous also only finds standards by prompt (plan/prompt.md:45-48, review/prompt.md:17-18) and keeps no agent files current, so this batch is stricter than sous, with no rule ids or stack names in code.

**C1 (builder A). Standards reach plan, builder and review.**
- [x] A standards manifest computed in code: root and changed-folder AGENTS.md/CLAUDE.md, the `.md` files they link (one hop), `docs/adr/*`. Input to plan, build-tasks and standards-review.
- [x] Plan rule checked: each task names `standards:` paths from the manifest (or "none" with a reason); the builder brief inlines them.
- [x] Standards-review eval: the report's "Standards read" must cover the manifest, else it is no review (sous review/eval.ts:12-13).
- [x] AGENTS.md and CLAUDE.md join the architecture-check/fix scope; the check compares the commands they name with `plan.setup` and the configured checks.

**C2 (builder B). Honest checks, tighter repair scope, cheaper runs.**
- [x] Check result records ran / skipped / uncovered; zero checks for a changed code path is `unchecked`, never pass, and the receipt says so.
- [x] Last-milestone gap round: grants are the paths named in the triggering findings plus its own milestone's files, not every task's files.
- [x] ARCHITECTURE.md, `docs/adr/*.md`, AGENTS.md, CLAUDE.md are exempt only for a docs-only architecture-fix visit, not every last-milestone gap round.
- [x] `plan.baseMoved` ignores the run's own change folder and `specs/` (same rule as same-code), so the premise agent runs only on real code movement.
- [x] Hardener: an honest `skipped` with no agent call when no mutation tool is configured.
- [x] run-scorer opt-in by config.

C2 decisions (recorded, not asked):
- **`unchecked` blocks the release.** `final-verify` returns `unproven` (the run parks) when no check ran for a change that touches code. A repo opts out with `checks: []` plus a non-empty `checks_reason`; the receipt then reads `RESULT: unchecked (opted out: <reason>)` and the run goes on. A milestone verify never blocks on it; its log says `RESULT: unchecked`. Code means any path outside `changes/`, `specs/`, `.factory/` and `plan.md` (what `code_sha` leaves out). The receipt `checks-<sha>.md` starts with `RESULT`, `ran`, `skipped`, `uncovered`.
- **Gap round files:** its own milestone's files plus any task file the findings name; none named: own files only, logged. test-integrity honours another milestone's file only when the round's `GAP-FIX` line names it.
- **Docs exemption signal:** the docs-only architecture-fix step appends `ARCH-FIX <M> files=<a,b>` to the plan log with its commit; only those paths are exempt.
- **Opt-in keys:** `score: true` in `.factory/factory.yaml` turns the run-scorer on (factory-hello needs it); the hardener skips on its own when `hardenerCommands` is empty or the tools are not installed. Both outcomes are `skipped`.
- **Not done:** `check-plan.py` does not carry `ARCH-FIX` lines across a plan revision (only `GAP-FIX` and `DECIDED`); it is harmless, the line is only read at HEAD.

**Deferred to the generalization issue:** verifier tiering by risk, narrower final verify, one finding schema, one check list, milestone deferral state, UX artifact check, multi-repo release.

## Later

- An idempotent integrate (sous merge: tree-sha "already merged", stale route), with minor findings listed in the release PR body.
- A per-run pid lock that reports a stale lock but never clears it.

## Proof

A live run on factory-hello (r4) must reach `done` after each batch, with the probe at 14/14 and the mechanical blueprint checks at 28/30 or better.

## Batch C follow-up (judge)

An independent judge reviewed Batch C (fe8c7cd6..fdeb6ef7) and found repo standards still missed.

- [x] **Refusal is real.** `standards-review` has `maxIterations: 2`, so executor.py and loader.py re-ask. The last iteration keeps the report's blocking findings and records the unread paths as an open item; the review is never discarded.
- [x] **Typed read proof.** The output has a `read` array; the eval compares sets (manifest minus read, normalised, case-sensitive). The `Standards read:` line is the fallback only when `read` is absent.
- [x] **A finding is fixable where the rule points.** Findings may carry `files`. A repair round owns every file of each task that owns a named path. A blocking finding only in agent or architecture files (`is_architecture_path`) routes to `fix-architecture` through the new `architecture` outcome, with no new step. Unowned named files (a manifest no task owns) stay out of scope: the GAP-FIX lane holds to the approved plan, and the planner must assign them.
- [x] **Premise skip.** `base_moved` uses `only_evidence`: the run's own evidence only, no blanket `specs/`; a delta, a plan-block change, code or specs still run the premise agent.
- [x] **Verifier isolation.** The clean runs only in `<repo>/.worktrees/<slug>-*` of this run; the repo root and a developer's worktree are skipped and the reason is logged.
