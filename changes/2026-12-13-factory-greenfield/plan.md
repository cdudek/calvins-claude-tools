---
type: plan
status: in-progress
created: 2026-12-13
author: Calvin Dudek (owner), Claude (coordinator)
project: factory engine 2.0.0
supersedes: the station-heavy flow of changes/2026-12-10-factory-flows (kept for history)
---

# Factory 2.0.0: the greenfield cut

## Why

The engine took 7 to 12 times the plain agent's time and never showed better quality on hidden tests (v4: 31 min vs 2.4; 1 pass in 11 full runs). The owner's bar: issue to merged PR, planning included, at most 3x the plain agent, at equal or better quality. The concept (greenfield, reviewed by Codex astra and Fable) and the experiments live in the owner's talks repo (`~/Downloads/factory-talks-2026-12/`: concept.md, experiments.md, conductor-guide.md).

## Owner decisions (2026-12-13 dialogs)

- **Light path is the default** (Lauren Tan's model): one builder session that proves its change in the running app, repo checks, one final check. Heavy path only for security, data, infrastructure, deployment and irreversible changes.
- **Rules:** lint plus a path map; the rules agent step goes.
- **Approval:** none on the light path, the PR with proof is the approval; heavy keeps plan approval.
- **Reviews:** no agent review of design notes or plans; a second security model only if an experiment shows extra catches.
- **ARCHITECTURE.md:** a script check; the agent read moves to a periodic sweep.
- **Sampling:** the owner reads 1 in 5 light PRs; findings become lint rules or tests.
- **CI and factory share** one check command and `.github/ci-paths.json`.
- **Eval:** one stopwatch from issue to confirmed merge; three-run screen, cases a plain agent fails, a seeded-defect bench, two fresh confirmation cases.

## Steps

- [x] Light path built (ff8953cb): tier by kind, ux only on high, one final check, code starts the app for the builder, one builder session.
- [x] Codex findings on the light path fixed; the session merges as one unit (no per-task merge chain) (64cea7e0).
- [x] Rules agent step removed (plan time and GO); rules reach tasks by lint and a path map; plancheck stops requiring per-task rule quotes.
- [x] Architect review of design notes removed; `architecture-check` agent replaced by a script check (new module, dependency, route or datastore not written up fails); the agent read moves to the sweep flow.
- [x] Light path skips plan approval: `factory plan --issue` goes straight to GO when the tier is not high; high parks for approval. A diff that leaves the approved scope stops as `ask`.
- [x] The factory gate reads `.github/ci-paths.json` and runs the repo's one check command (the same as CI); non-code changes skip the suites.
- [x] The release PR body is the proof surface: What, Why, one Proof line per requirement from the ledger (builder evidence, final-check rows, holdout results), Decision4 and a Decision record.
- [x] One ADR policy: `docs/adr` only, frontmatter plus the blueprint headings, written at planning, `proposed` when drafted at release.
- [x] Planner span persisted; the engine revision pinned in every run record.
- [x] Eval harness: one stopwatch (issue intake to confirmed merge) for every arm, per-run base branches, EVAL_CI=local|remote (default local, no Actions minutes), a non-merged outcome fails the run (~/.factory/eval/clock.sh). Dry runs only so far.
- [ ] CQ-2 lint rule for hello: belongs to experiment E2 (plain agent + lint pack), not to the base.
- [ ] Gates green (pytest, ruff, format, mypy); one Codex overfit review of the batch; push; PR with the version bump to 2.0.0; install; prune `.factory/` 1.x scripts in the repos; heydiff and chord-maker adopt.
- [ ] First experiment window (E1 stopwatch baseline, E0 light spike, E17 sous as shipped, E4 case screening), results into experiments.md.

## Lauren's model to green (owner 2026-12-13: "bring all to green")

Spec: `~/Downloads/factory-talks-2026-12/ui-proof.md`. Parallel worktrees, merged into factory-2-0-1.

- [ ] **Proof (worktree lauren-proof):** proof kinds per requirement in `change.md` (ui-flow, design, visual, api, cli, bugfix, data, perf), states and board mapping; a code proof check (evidence bound to the commit, doctor before drive, failing-then-passing repro for bug fixes, every state and board covered, checked against the builder's transcript); the final check covers only gaps and compares screenshots with boards by vision; the PR gallery (board next to app per state).
- [ ] **Runtime verification (worktree lauren-verify):** `factory init` / `factory verify-setup` generate a per-repo verify skill (launch, doctor, drive with agent-browser, evidence, cleanup) and a feature map, proven once before handover; builders use it; `factory sweep` keeps it current (read-only readers plus one live drive, one PR inside the skill folder); `factory fuzz` per release drives the app like a user and turns reproduced regressions into issues.
- [ ] **Sampling loop (worktree lauren-sample):** `factory sample` lists the 1-in-5 merged PRs to read with their proof; `factory miss <pr> "<what>"` files an "add a check" issue at the cheapest level (lint, test, runtime, prose last); misses counted for `factory improve`.
- [ ] **Rules as checks:** the Next.js rule pack in the blueprint (draft PR in progress), installed with a baseline in factory-hello and the TypeScript repos; measured by eval arms D and E.
- [ ] **Proof integrity:** a PASS means a check exercised it (`changes/2026-12-13-factory-proof-integrity/`, spec req-1..15).
- [ ] **Measured:** a factory run reaches a merge on the one stopwatch; compared with plain and plain + scoped rules.
