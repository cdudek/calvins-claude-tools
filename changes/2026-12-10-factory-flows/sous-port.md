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

## Later

- An idempotent integrate (sous merge: tree-sha "already merged", stale route), with minor findings listed in the release PR body.
- A per-run pid lock that reports a stale lock but never clears it.

## Proof

A live run on factory-hello (r4) must reach `done` after each batch, with the probe at 14/14 and the mechanical blueprint checks at 28/30 or better.
