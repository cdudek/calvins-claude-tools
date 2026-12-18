---
type: plan
status: in-progress
created: 2026-12-17
author: Claude Opus 5.5 for the owner
project: factory 2.x
supersedes: none
---
# Factory reassessment: build every open item

Source: fresh Claude + Codex review of four videos (Lauren Tan x3, Marina Wyss evals) and an implementation audit of engine 2.4.1 against every owner decision. Owner: "implement this and make this proper" (2026-12-17). Decisions 2026-12-17: carried hidden-test passes rerun once at the final commit before a receipt; repo-specific checks live in the repo's normal lint config and tests.

Every item lands with a test that fails on main first. Models never score; code decides.

## Milestones (in sequence of merge; M2-M5 build in parallel worktrees)

- [x] **M1 Decided gaps and correctness** (branch fix/factory-decided-gaps)
  - [x] D2 Opus for verifier and reviewers in DEFAULT_ROLES; L3 low model kept
  - [x] D1 case 05 gated test-edit grant (quote check, ledger record, sampled PR, hidden tests decide auto-merge)
  - [x] F7 one rerun of a failing hidden test, flaky recorded
  - [x] F4 bug repro must fail by assertion, twice
  - [x] F2 fuzz issues set ready
  - [x] F1 carried passes rerun at the final commit before a receipt
  - [x] D5 improve/miss propose lint rules and tests (fail on bad, pass on base); could-be-a-check lines filed
- [x] **M2 Measurement** (branch factory-measure)
  - [x] F6 owner clock from intake to the last required merge, across planning, retries and resume
  - [x] P4 per-step cost and yield in `factory metrics` (seconds, tokens, heavy-lock wait, caught-nothing-in-N flag)
  - [x] P5 first-turn context tokens per headless step recorded; `--strict-mcp-config` only if measurement shows connectors load
  - [x] engine SHA written into every run record
- [x] **M3 Proof integrity** (branch factory-proof-fit)
  - [x] F5 storage proof matches the object and value read back; speed proof compares the same workload on base and candidate and checks direction
  - [x] F3 fuzz report states build identity, features driven, properties exercised, unreachable; empty drive is never `clean`
  - [x] D8 `factory calibrate`: stored hidden tests on a reference patch and seeded bad patches, TPR/TNR per surface
- [x] **M4 Intake and pin** (branch factory-intake)
  - [x] P3 duplicate-work gate at intake: open or merged PR, claimed issue, already-fixed; verify-only outcome
  - [x] D9 `engine:` major pin read and enforced
- [x] **M5 Learning loop** (branch factory-weekly)
  - [x] D4 `factory weekly`: prune + verify upkeep + metrics + improve, top-5 issues filed, closure check (new check fails on the miss commit, passes on main), report in docs/factory-learning/weekly/, skips when no new data; scheduling by an Orca automation (owner 2026-12-14)
- [x] **M6 Drivers** (after M1, touches hidden.py)
  - [x] P1 engine-owned driver helpers for the hidden-test writer; prompt shrinks to action + expected result
  - [x] P2 per-feature drive scripts in the verify skill run by code; agent only when a script fails
- [ ] **M7 Eval harness** (~/.factory/eval, not versioned)
  - [ ] D6 E3 in passk, steps.py, engine-sha.txt, failure-mode label in verdict.json, D-variant bases for E3/E4

## Ship
Rebase onto the factory-bombadil branch when it lands (it holds Bombadil, the miss-rate fix and 2.5.0); this batch takes the next minor. One Codex review round, full suite, one PR with the version bump, auto-merge, update the install.
