---
type: plan
status: approved
created: 2026-12-13
author: Calvin Dudek (owner), Claude (coordinator)
project: factory engine 2.0.0
supersedes: none (part of changes/2026-12-13-factory-greenfield, "Lauren's model to green")
---

# Factory proof integrity

## Why

Runs merge green while the independent probe fails (w59 58/62, w60 61/62). The astra review traced it to the engine, not the models: one passing hidden test credits every unproved requirement, a repo check credits an unrelated requirement through an id collision, a disabled assertion passes, an errored hidden test drops out of the results, and the fix loops count progress wrongly. Spec: `spec.md` (req-1..req-15).

## What changes for the owner (read before approving)

- **Fewer green merges at first.** Today's false credit becomes UNVERIFIED rows; the receipts refuse those, so such a run parks or goes to you instead of auto-merging. That is "a known failing check never merges" working, not a regression.
- **Same time budget.** No new agent and no new station: every change is code on the existing path, plus a stricter writer answer (one correction turn at most).
- **Rules (owner 2026-12-14):** green is measured on base D (lint rule pack); base C stays the prose-only control and its rule breaks are reported, not chased.

## Milestones

Each milestone: Sonnet builder, tests first (the saved w59/w60 artifacts are the regression fixtures), ruff + format + mypy + pytest in the foreground, one commit per requirement group.

- [x] **M1 Honest credit** (req-1..req-7): acceptance ids from the issue; `covers`/`ac` tags; per-requirement hidden credit; repo `proves` limited to spec ids and the builder numbering from the next free id; ERROR kept and rerun; FAIL→PASS-only progress; constant-false guard check.
- [x] **M2 Stronger proof** (req-8, req-9): writer `states`/`mainAction`/`transition` enforced by code; builder evidence bound to its own command and output.
- [x] **M3 Loops and vetoes** (req-10..req-13): a no-change fix is one no-progress round; heavy bug rounds charged; a residual reproduced finding blocks auto-merge and shows in the PR; a cited, located broken repo rule blocks.
- [ ] **M4 Isolation** (req-15 done d3d2d41c; req-14 waits for the owner to let engine work name the hidden store past the holdout guard): store and results keyed by run id; reproduction lookup scoped to the current run.
- [ ] **Close:** full gates; one Codex (astra) overfit review of the batch (stacks: Rails, Vue, Python, data pipelines, multi-repo); fold its top findings; then one wave of 3 on the chosen base; results into experiments.md.

## Done means

- All 15 requirements have a passing test; the old blanket-credit test is rewritten (intended change, spec req-3).
- Replaying w60's saved evidence no longer credits req-7; w60's test-6 is refused; w59's error test does not count for "add after a failed load".
- A wave of 3: no false PASS in the PR proof (every PASS row names the test or command that exercised it), and every miss the probe finds is either caught by the factory or listed as UNVERIFIED.

## Log

- 2026-12-14: M1-M3 and req-15 built (14/15); astra overfit review, 12 findings fixed (b6f3bc2a, ec953548, 33ba8921); suite 1378 passed.
- 2026-12-14 wave w61-w64 on base D: factory 0/3 merged, each parked at final verify with 1-4 requirements UNVERIFIED (no false PASS); plain agent merged 61/62 in 3.1 min. Causes: an unproven requirement parked with no builder proof round; a retry visit's weaker evidence erased the first visit's PASS. Fixing both, then rerun.
