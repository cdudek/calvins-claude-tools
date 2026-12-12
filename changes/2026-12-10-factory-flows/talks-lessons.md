---
type: plan
status: in-progress
created: 2026-12-12
author: Calvin Dudek
project: factory-engine
supersedes: none
---

# Lessons from 11 software-factory talks, built into the factory

**Source:** 11 talks from AI Engineer (Sonar, Warp ×2, Tessl, Earendil, Factory ×2, WorkOS, Cursor, Gas Town, Workday), read in full on 2026-12-12. The ranked lessons and per-talk notes live outside the repo with the transcripts.

**Owner direction (2026-12-12):** build all of them. Most important are the baseline with station ablations (L2) and outcome metrics with human interventions (L4).

**Rule for every item:** code decides every number and verdict. An item ships only with a test, and with an eval run that shows it working.

## L2. Prove each station earns its cost (owner priority)

- [x] **Baseline arm** in the eval: the same approved change folder, built by one plain agent with no stations. It is scored by the same probe, blueprint checks, cost and time (`baseline.sh`, `loop.sh --baseline`).
- [x] **Station switch:** `stations: {<step>: off}` in factory.yaml, or `FACTORY_OFF=<step,...>`, routes that station to its `skipped` outcome in code. The run record names every switched-off station, and a release PR from such a run says so. Done: the `skipped` outcome, `off` in the record and in `factory status`, and the release PR's `## Stations off for this run` section.
- [x] **Lean cadence** (default; `cadence: full` in factory.yaml is the old one, and the run record and the release PR body name it): r23 ran the suites about 12 times and the AI verifiers 3 to 4 times, where a plain agent checks once or twice. A milestone's agent verifier now runs on a high risk tier only (a low or normal one gets the project's checks in code plus the suites, and its scenarios run at the release's final verify, which always runs all of them). A same-code sync reuses the gate receipt instead of a regate, and a poll of a running suite is no visit. Not built: narrowing a fix round's reruns (no helper exists), and syncing before the release's verification.
- [ ] **Ablation report:** `ablate.sh` runs the full factory, the baseline, and one run per switched-off station, then writes one table: probe, checks, findings caught, cost and time per arm.
- [ ] **Rule:** keep a station only if it catches what the baseline or the ablated run misses. Record each verdict in this file.

## L4. Outcome metrics, with human interventions (owner priority)

- [x] **Per-run metrics in the run record**, computed in code:
  - wall time, cost, tokens per model and per step
  - fix rounds, open items, parks
  - **human interventions:** owner answers to park questions, owner-resolved items, commits on run branches by anyone but the factory, manual restarts or resumes
- [x] **After the handoff**, `factory metrics` collects from the release PR:
  - human review comments
  - commits pushed by people before the merge
  - time to merge
  - later reverts of the merge commit
- [x] **`factory metrics [--since]`** prints a per-run table and totals: interventions per run, cost per merged PR, time from GO to the release PR and to the merge, revert rate.

## L1. Self-improvement loop

- [x] **`factory improve`** ranks failure patterns in code across run records:
  - findings by rule and file
  - failed verdicts
  - exhausted steps
  - open items, including plan-and-rule conflicts
  - owner overrides
  - human PR comments, from L4
- [x] **A proposal:** an agent turns the top pattern into a PR against the factory (flows, prompts, rules) or the repo's agent docs. A human merges it, and nothing auto-merges.
- [ ] **Proof:** seed one defect type into the eval. The report ranks it, and after the merged PR its rate drops.

## L3. Risk tiers and model routing decided in code

- [x] **Risk tier per milestone:** computed in code from the plan's `risky` flag, the diff size, the touched paths (protected paths, migrations, auth, the dependency manifest) and the finding history. The tier picks the verifier model and effort and the review depth. The final verify of the release candidate always runs the full depth. Done: `risk.py` and the `risk-tier` step (after build, and at the start of the release), rules in `config.DEFAULT_RISK` with `risk:` overrides in factory.yaml, tier gates security, standards and architecture-check by `skipUnless`, a low tier runs the verifier at `roles.verifier.lowModel` (default sonnet), tiers and why in the run record and the release PR body. Defaults: low skips all three reviews; normal as before; high runs them all.
- [ ] **Replay benchmark:** replay recorded tasks and seeded defects across model options. Fill the routing table by catch rate per dollar, scored in code.

## L5. Stall detection

- [x] **`stalled` verdict:** a run is `stalled` when N consecutive visits change neither the candidate SHA nor any verdict, while items stay open. It is surfaced at once, never reported as `done`.

## L6. Memory hygiene and drift sweeps

- [x] **Expiry on stored state:** open items, ledger notes and learned rules carry a source run and an expiry. `factory prune` proposes deletions, and a human approves them. Done for ledger notes and open items: an `expires` date is stamped on write (notes 30 days, open items never, `memory:` in factory.yaml), `factory prune [--repo] [--apply]` lists expired notes, open items whose cited file or line is gone at HEAD, and duplicates, and `--apply` appends `pruned` records (nothing is deleted). Learned rules have no store yet.
- [x] **Drift sweep:** a scheduled run (duplication, test quality, architecture drift) opens findings as a change. It never merges itself. Done as `factory sweep [--repo] [--issue]`: the standards review and the architecture check with `scope: repo` on the whole repo at HEAD, a report in `.factory/sweeps/<date>.md` and with `--issue` the input text for `factory plan --issue`. It is run by a person; scheduling it is not built.

## L7. Repo readiness in preflight

- [x] **Preflight proves the toolchain:** before any build, an agent installs, starts the app and runs one test in a fresh checkout, using the plan's setup and check commands. It fails fast, with the exact missing piece.

## L8. Rebuild per model generation

- [ ] **Procedure:** after each model upgrade, run the L2 ablations, then delete the stations that no longer pay. The 1.x port-and-delete is the first instance of this.

## L9. Ticket to PR

- [x] **`factory plan --issue <file or gh issue url> --slug <slug>`:** the talks' factories go from a ticket to a PR and a human approves at the end. A `plan` step (Opus, read-only) reads the issue, the repo's `AGENTS.md` and linked standards, the specs and the code, and returns `intent.md`, `delta.md`, `design.md` and `plan.md` as text. Code writes them to `changes/<slug>/`, commits them on `plan/<slug>`, and runs `plancheck`. Every task carries `rules` quoted from the repo docs; every requirement has a hidden test.
- [x] **Open questions follow the sous rule:** a choice is an open question only if the readings differ in observable behaviour or are expensive to reverse; everything else is a recorded assumption. Any question left ends the step `questions`, with the readings and the agent's pick. The agent never guesses a product decision.
- [x] **Hidden tests never touch the repo:** the agent returns them in its answer; code writes them to the holdout store the engine already uses, outside the repo. The run record is in memory and the run's logs are deleted, so no ref or file the builder can read holds them.
- [x] **Approval stays human:** the command prints the plan summary and the exact `factory go ... --approved <sha>` line, and never runs GO. `--then-go` exists for the eval harness only: it is refused unless `FACTORY_EVAL_AUTO_APPROVE=1`, and the run record says `approved by the eval harness`.
- [ ] **Eval run:** plan three real issues of one app repo, compare the plans with the hand-made ones (requirements, milestones, `plancheck` first-pass rate), and take the questions-versus-assumptions split as the first measurement.

## Order

1. L2 and L4 (owner priority). The harness parts run in parallel with the engine.
2. L5 and L7 (small).
3. L1, built on the L4 data.
4. L3.
5. L6.
6. L8 is a procedure, run after L2 lands.

The 1.x port (P3 to P7, in port-1x.md) continues between these batches.
