---
type: proposal
status: approved
created: 2026-12-14
author: Claude (coordinator), for Calvin Dudek (owner)
project: factory engine 2.2.0
---

# Factory learning loop: per run and weekly

## The ask

Turn every miss into a check without anyone having to remember to, and show each week whether the factory got better. Today the pieces exist as commands (`factory sample`, `miss`, `metrics`, `improve`, `sweep`). But nothing runs on a schedule, and nothing proves that a filed "Add a check" issue ever produced a check that catches the miss.

## Principles

- **Code records, code ranks, agents only draft.** No model scores or decides (owner rule, copied from sous).
- **Cheapest check first.** The order is lint, types, a test, then a runtime check. Prose is the last resort (reference practice).
- **A learning is done when it is proven.** The new check must fail on the commit that had the miss and pass on main.
- **The run stays fast.** Nothing here adds time inside the 3x budget. Per-run work happens after the PR opens.
- **Two homes.** A repo miss becomes a check in that repo. An engine pattern (proof rounds, parks, time) becomes an issue on the engine. Repo knowledge never goes into the engine (universal engine rule).

## Two cadences

Owner, 2026-12-14:
- **No daily job.** There is one weekly pass on Fridays.
- **Only when new.** The pass runs only when there are new runs or data since the last one.
- **Orca bot.** It runs as an Orca automation, not on launchd or CI.

| When | Who | Cost |
|---|---|---|
| **Per finished run** | Code, automatic | Seconds, no tokens |
| **Weekly, Friday** | Orca bot (code plus one agent session); owner about 15 min | About 30-45 min machine time; skipped when nothing is new |

### Per finished run (automatic, after the PR opens)

1. **Run record.** The engine writes one `retro` ledger record. `factory improve` and `factory metrics` read it, so no logs need parsing later. It holds:
   - wall time per step
   - proof rounds and their reasons
   - fix rounds
   - hidden-test failures (ids only)
   - findings that blocked
   - gate loosenings
   - board deviations
   - park reasons
   - cost
2. **Known-pattern note.** When the run hit a pattern that already has an open issue, the PR body says so in one line. Example: "recurring: no proof from state error, issue <link>". A sampled PR then points at the open fix.
3. **Nothing else.** No agent and no new issue. One run is not a pattern.

### Weekly (Friday, Orca bot)

0. **Anything new?** The bot first checks for anything since the last report: finished runs, sampled PRs, filed misses, or closed "Add a check" issues. If there is nothing, it posts one line ("nothing new since <date>") and stops.
1. **Housekeeping.**
   - **`factory evidence-prune`:** deletes videos of sampled PRs and of PRs merged more than 14 days ago.
   - **Verify-skill upkeep:** drives every feature in each repo's map and opens a fix PR for any that drifted.
   - **Sampling:** stays with the owner, whenever convenient. `factory sample` lists what is waiting.
2. **Scorecard.** `factory metrics --since <last report>`, per repo and overall. Each figure is shown next to the previous report's.
   - miss rate against the 2% line
   - median time against 3x the plain agent
   - proof rounds per run
   - share of PRs that auto-merged
   - cost per merged PR
3. **Pattern ranking.** `factory improve` ranks the patterns since the last report. Each of the top 5 becomes one issue, with links to the runs that showed it and the level of check it should get:
   - a repo pattern becomes an "Add a check" issue in that repo
   - an engine pattern becomes an issue on the engine
4. **Closure check (new).** For every "Add a check" issue closed since the last report, code finds the check that landed (the PR that closed it) and runs it twice:
   - **On the commit that had the miss:** it must fail.
   - **On main:** it must pass.
   - **If either is wrong:** the issue reopens with the output. Only proven closures count as learned.
5. **Engine screen.** Three factory runs and one plain-agent run on the hello case, compared with the previous report on pass rate, time and rule breaks. A drop opens an engine issue with the diffs. This replaces ad hoc waves.
6. **Weekly report.** One page in the engine repo at `docs/factory-learning/weekly/YYYY-MM-DD.md`. It is linked from a GitHub issue that the owner closes after reading. It contains:
   - the scorecard
   - patterns filed
   - closures proven or reopened
   - the screen result
   - only the decisions that are the owner's (a change of model, station or blocking rule)
7. **Fixes run as factory work.** Repo "Add a check" issues and engine issues go through `factory plan --issue`, with the same gates, proof and sampling as any change. The learning loop never edits code itself.

## How it is scheduled

- **Orca bot (owner's choice).**
  - **When:** one Orca automation, Fridays at 08:00. A missed Friday runs at the next start.
  - **What:** it runs `factory weekly` in the engine repo's workspace, then replies through the bot with the report link.
  - **History:** Orca keeps the run history of each automation.
- **Not used:** launchd, GitHub Actions schedules and cloud scheduled agents.

## Plan

- [ ] **M1 Run record and honest metrics.**
  - **Retro record:** written after the PR opens.
  - **Metrics fixes:** a miss and its fix count once; no cap of 200 PRs.
  - **PR note:** the known-pattern line in the PR body.
- [ ] **M2 `factory weekly`.**
  - **Command:** the "anything new?" gate, then prune, upkeep, metrics and improve.
  - **Issues:** improve files its top 5 with check level and run links, deduplicated against open issues.
- [ ] **M3 Closure check.**
  - **Find:** the PR that closed an "Add a check" issue.
  - **Prove:** run its check on the miss commit (must fail) and on main (must pass); reopen the issue with the output if either is wrong.
- [ ] **M4 Engine screen and report.**
  - **Screen:** 3 factory runs and 1 plain-agent run on hello, compared with the previous report.
  - **Report:** written to `docs/factory-learning/weekly/`, with a GitHub issue as the notification.
- [ ] **M5 Orca bot.**
  - **Automation:** Fridays, running `factory weekly` and replying with the report link.
  - **Setup:** documented in the plugin README, so another repo owner can add it.
- [ ] **Ship.** One PR, 2.2.0, auto-merge. Proof:
  - one simulated week on the hello eval history (w58-w87)
  - one real `factory weekly` run

## Decisions (owner, 2026-12-14)

- **Approved:** build it after 2.1.0 ships, as 2.2.0.
- **Cadence:** weekly on Fridays, only when there is something new; no daily job.
- **Scheduler:** an Orca bot.
- **Report:** a file in the engine repo plus a GitHub issue, in a clearly named folder (`docs/factory-learning/weekly/`).
- **Auto-filing:** the weekly job files its top-5 issues itself.

## Not in scope

- **Self-tuning:** no model or prompt self-tuning. Prompt changes come from engine issues and go through the normal run and eval.
- **Dashboards:** no cross-repo dashboard. The weekly report is enough until there are more than four repos.
