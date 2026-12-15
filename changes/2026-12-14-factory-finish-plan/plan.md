---
type: plan
status: approved
created: 2026-12-14
author: Claude (coordinator), for Calvin Dudek (owner)
project: factory engine 2.2.0 to 2.4.0
supersedes: the order in changes/2026-12-14-factory-learning-loop/proposal.md (content unchanged)
---

# Factory: finish plan

Owner, 2026-12-14: "full plan now, then implementation and then experiments with performance measurement." Runs must mostly finish with success; the technical design step (data modeller, UX/UI designer, architecture) is approved; no Warp Factories for now; no OMR skill is ever required.

## Order change (owner, 2026-12-15)

- **Owner:** "lets do phase 3 and phase 5 now", after E2 ended at factory 4/8 clean (pass@1 0.50, plain 0.75). Phase 3 and Phase 5 start before the 0.8 target; Phase 4 stays after.
- **Versions shifted:** E2 fixes shipped as 2.2.1-2.2.3 (PRs #184-#186). Phase 3 is 2.3.0 and carries the two open E2 bugs: dispute on contradicting live proof after a commit (false parks 06, 07) and a broken repo rule that did not block (08, CQ-7).
- **Design step vs light path:** a change that touches schema, or UI without a design, goes to the heavy path, so its design is approved with the plan (the light path has no plan approval).
- **Open owner questions kept out:** case 05 test-edit grant and case 08 clarify check; the small-feature template leaves a seam for the clarify check.

## Success bar (every experiment)

- **Pass:** merged PR, all hidden tests of the case green, no rule break.
- **Target:** pass@1 >= 0.8 per arm and at or above the plain agent on the same cases.
- **Time:** median wall time (issue to merged) <= 3x the plain agent on the same case.
- **Recorded per run:** pass, hidden tests, wall and work seconds, cost, proof rounds, fix rounds, park reasons. Results go to `docs/factory-learning/experiments/YYYY-MM-DD-<exp>.md`.
- **Stop rule (reference practice):** fix the commonest failure, rerun; stop after two rounds without progress and report.

## Phase 1: runs succeed (2.2.0, PR #183)

- [ ] **Codex findings 1-12** (`scratchpad/overfit-183-report.md`), each with a test that fails without it:
  1. evidence and corrections keyed by requirement, state and flag
  2. a missing required capture keeps a ui-flow requirement in the proof round, even when hidden tests pass
  3. start state proven by a driver read between capture start and trigger, tied to the state
  4. the accepted capture is the one published
  5. writer quotes validated against the issue; only issue text reaches the builder
  6. style collector and readers share one schema (real fixture end to end)
  7. a design snapshot is validated, not just present
  8. resumed visits follow explicit lineage, stop at the submitting attempt
  9. any PR touching `.factory/ui-baseline/` loses auto-merge
  10. terminal states link to acceptance IDs and are proven by an end-state read
  11. prompts stack-neutral; style only for design requirements
  12. PR number stored with evidence; prune checks that PR
- [ ] **No proof rounds** for requirements with nothing observable (kind `other` without evidence): reported, not looped.
- [ ] **Full suite**, Codex re-review of the fix commits (one round), install the engine from the branch head (measure before merge).
- [ ] **E1 hello screen:** 5 factory runs + 3 plain-agent runs (`wave.sh factory-hello-v4`). Done at >= 4/5 passing, median <= 3x the plain agent, and every PR body has a video and contact-sheet row per requirement and state. Report proof rounds and per-step times next to the pass rate.
- [ ] **Then** PR #183 ready, auto-merge, reinstall from main. Below the bar: nothing ships, the stop rule decides.

## Phase 2: beyond hello (no version)

- [ ] **E2 case bank:** `~/.factory/eval/cases-e4` (8 cases), factory vs plain agent, 1 run each first; then 3 runs on the cases the plain agent fails. This is the real test of the factory's value.
- [ ] Fix loop on the commonest E2 failure under the stop rule.

## Phase 3: adapt to the work (2.3.0)

- [ ] **Work-type templates:** bug (repro test first, no plan), small feature (light path, PR proof is the approval), milestone/project (grill, technical design, plan, one approval, goal loop), migration (expand/contract, backfill, rollback; always heavy, never auto-merge).
- [ ] **Technical design step in planning:** runs only when the change touches schema, architecture, or UI without a design. Writes the data model (ERD, migration plan), the architecture delta (ARCHITECTURE.md, ADR when needed) and the UX state table plus screen spec with copy. Approved with the plan. Its states feed proof and hidden tests.
- [ ] **Providers:** `.factory/factory.yaml` `design: {tool: builtin | impeccable | claude-design}`; builtin default; fallback to builtin when missing. Claude Design only on the heavy path (interactive). Data modelling builtin.
- [ ] **Data rule pack (code checks):** pk, `created_at`/`updated_at` UTC, FK with index, one id type, NOT NULL by default, 3NF unless a reason is written, no rename/drop in one step once users exist, idempotent backfill, written rollback, money not float, PII tagged; soft delete only with `data: {soft_delete: true}` (then `deleted_at` + partial unique index). Squawk / strong_migrations where the stack has them.
- [ ] **E3:** one case with a schema change and a new screen, factory vs plain agent, 3 runs; measure design-step time and pass.

## Phase 4: learning loop (2.4.0)

- [ ] M1-M5 of `changes/2026-12-14-factory-learning-loop/proposal.md` (run record, `factory weekly`, closure check, engine screen and report, Orca bot on Fridays).
- [ ] **E4:** one simulated week on hello history plus one real `factory weekly`.

## Phase 5: real repos (after the owner restarts Claude Code)

- [ ] 2.0 move of heydiff-kit, heydiff-web, chord-maker; one PR each; `factory verify-setup`.
- [ ] **E5:** first `/factory:run` goal loop on a real issue per repo; same measures.

## Not in scope

- Warp Factories / Open Factory Spec (revisit after Phase 2).
- OMR kit skills as dependencies.
