---
type: proposal
status: draft
created: 2026-12-14
author: Claude (coordinator), for Calvin Dudek (owner)
project: factory engine 2.2.0
---

# Factory learning loop: per run, daily, weekly

## The ask

Turn every miss into a check without anyone having to remember to, and show each week whether the factory got better. Today the pieces exist as commands (`factory sample`, `miss`, `metrics`, `improve`, `sweep`), but nothing runs on a schedule, and nothing proves that a filed "Add a check" issue ever produced a check that catches the miss.

## Principles

- **Code records, code ranks, agents only draft.** No model scores or decides (owner rule, copied from sous).
- **Cheapest check first.** The ladder is lint, then types, then a test, then a runtime check; prose is the last resort (reference practice).
- **A learning is done when it is proven.** The new check must fail on the commit that had the miss and pass on main.
- **The run stays fast.** Nothing here adds time inside the 3x budget: per-run work happens after the PR opens.
- **Two homes.** A repo miss becomes a check in that repo. An engine pattern (proof rounds, parks, time) becomes an issue on the engine. Repo knowledge never goes into the engine (universal engine rule).

## Three cadences

| When | Who | Cost |
|---|---|---|
| **Per finished run** | Code, automatic | Seconds, no tokens |
| **Daily** | Code, scheduled; owner about 10 min | No tokens |
| **Weekly** | Code plus one agent session; owner about 15 min | About 30-45 min machine time |

### Per finished run (automatic, after the PR opens)

1. **Run record.** The engine writes one `retro` ledger record: wall time per step, proof rounds and their reasons, fix rounds, hidden-test failures (ids only), findings that blocked, gate loosenings, board deviations, park reasons, cost. `factory improve` and `factory metrics` read it; no parsing of logs later.
2. **Known-pattern note.** When the run hit a pattern that is already in the open "Add a check" or engine issues, the PR body says so in one line ("recurring: no proof from state error, issue <link>"), so a sampled PR points at the open fix.
3. **Nothing else.** No agent, no new issue. One run is not a pattern.

### Daily (scheduled, code only)

1. **Sampling sheet.** `factory sample` writes the sheet of yesterday's sampled PRs, with the proof rows (contact sheet, video link, checked end state) at the top. The owner reads it in the morning, then runs `factory miss` per miss or `factory sample --done <PR> --clean`.
2. **Evidence prune.** `factory evidence-prune` deletes videos of sampled PRs and of PRs merged more than 14 days ago.
3. **Verify-skill upkeep.** The existing daily pass drives every feature in each repo's map and opens a fix PR when one drifted.

### Weekly (scheduled, Monday morning)

1. **Scorecard.** `factory metrics --since <7 days>` per repo and overall:
   - miss rate against the 2% line
   - median time against 3x the plain agent
   - proof rounds per run
   - share of PRs that auto-merged
   - cost per merged PR
   - Each figure is shown next to last week's.
2. **Pattern ranking.** `factory improve` ranks the week's patterns. The top 5 each become one issue, with links to the runs that showed it and the ladder level the check should take:
   - a repo pattern becomes an "Add a check" issue in that repo
   - an engine pattern becomes an issue on the engine
3. **Closure check (new).** For every "Add a check" issue closed since last week, code finds the check that landed (the PR that closed it) and runs that check twice:
   - **On the commit that had the miss:** it must fail.
   - **On main:** it must pass.
   - **If it doesn't:** the issue reopens with the output. Only proven closures count as learned.
4. **Engine screen.** Three factory runs plus one plain-agent run on the hello case. The result is compared with last week's: pass rate, time, rule breaks. A drop opens an engine issue with the diffs. This replaces ad hoc waves.
5. **Weekly report.** One page in the engine repo (`reports/weekly/<date>.md`, linked from a GitHub issue that is closed on read):
   - the scorecard
   - patterns filed
   - closures proven or reopened
   - the screen result
   - only the decisions that are the owner's (a model, station or blocking-rule change)
6. **Fixes run as factory work.** Repo "Add a check" issues and engine issues go through `factory plan --issue`, the same gates, proof and sampling as any change. The learning loop never edits code itself.

## How it is scheduled

- **Recommended: launchd on the owner's Mac.**
  - **What:** `factory daily` at 07:00 and `factory weekly` on Mondays at 07:30. These are two new wrapper commands over the existing ones.
  - **Pros:** local repos and auth are already there. No CI minutes on private repos. The engine already runs headless steps.
  - **Cons:** it runs only while the Mac is awake; launchd runs a missed job at the next wake.
- **Not recommended: GitHub Actions on a schedule.**
  - **Pros:** it runs when the Mac is off.
  - **Cons:** it costs Actions minutes on private repos, needs Claude and repo auth on runners, and needs a clone per repo.
- **Not recommended: cloud scheduled agents.** They have no access to the local evidence, ledgers or eval cases.

## Plan

- [ ] **M1 Run record and honest metrics.**
  - **Retro record:** written after the PR opens.
  - **Metrics fixes:** a miss and its fix count once; no cap of 200 PRs.
  - **PR note:** the known-pattern line in the PR body.
- [ ] **M2 `factory daily` and `factory weekly`.**
  - **Commands:** they wrap sample, prune, upkeep, metrics and improve.
  - **Issues:** improve files its top 5 with ladder level and run links, deduplicated against open issues.
- [ ] **M3 Closure check.**
  - **Find:** the PR that closed an "Add a check" issue.
  - **Prove:** run its check on the miss commit (fail) and on main (pass); reopen with the output when it doesn't hold.
- [ ] **M4 Weekly engine screen and report.**
  - **Screen:** 3 factory runs plus 1 plain-agent run on hello, compared with last week.
  - **Report:** written to `reports/weekly/`, with a GitHub issue as the notification.
- [ ] **M5 Scheduling.**
  - **launchd:** plists installed by `factory schedule install`, with a log per run.
  - **Status:** `factory schedule status` shows the last run and its result.
- [ ] **Ship.** One PR, version 2.2.0, auto-merge. Proof:
  - one simulated week on the hello eval history (w58-w87)
  - one real `factory weekly` run

## Decisions for the owner

1. **Scheduler:** launchd on your Mac (recommended), or GitHub Actions.
2. **Weekly report:** a file in the engine repo plus a GitHub issue (recommended), or a local file in ~/Downloads only.
3. **Auto-filing:** improve files its top 5 issues by itself (recommended; they are only issues, and fixes still go through a run), or it drafts them and you confirm each one.

## Not in scope

- Model or prompt self-tuning. Prompt changes come from engine issues and go through the normal run and eval.
- Cross-repo dashboards. The weekly report is enough until there are more than four repos.
