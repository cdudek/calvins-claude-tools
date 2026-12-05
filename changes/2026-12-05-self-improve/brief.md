---
type: brief
status: approved
created: 2026-12-05
author: owner
project: factory
---

# Run scores and the self-improvement loop (factory 1.8.0)

Owner 2026-12-05: "go with your recommendation" — items 1 and 2 from the review of Zach Lloyd's talk "How to Build a Software Factory That Improves Itself" (Warp, AI Engineer).

## Problem

- **One retro per change, no tally:** the factory learns only when the owner spots a defect by hand (a test-integrity miscount, a decision sheet posing a factory bug as an owner choice). Nobody counts how often the same failure happens across runs.
- **The data is already there:** every run leaves a ledger, decisions.md, evidence and a retro, but nothing reads them across runs.

## 1. Run scores (online evals)

- **Scorer catalogue:** `references/scorers.md` names each failure mode with an id, what counts as a hit, what does not, and the evidence to cite. Start with: `redundant-test` (a test that re-asserts what another test already covers), `test-weakened`, `owner-decides-park` (a park or question without real options), `question-not-self-contained`, `factory-defect-as-owner-ask` (a factory bug or refused commit handed to the owner), `scope-creep` (edits outside the owned files), `gate-workaround` (retry loops, skipped checks), `rework-round` (a gap or repair round caused by a missed requirement). Keep it a list a judge can apply, not prose.
- **Judge:** a read-only agent `agents/run-scorer.md` (Sonnet, effort medium) scores one finished milestone against the catalogue from the ledger, the diff, the verifier and UX reports and the decision records. It never sees the builder's reasoning. Output: one record per hit, each with scorer id, milestone, task, one-sentence evidence and a path or line to it; plus an explicit "no hits" record so a clean milestone is counted too.
- **Where it runs:** once per milestone, after verify and before the milestone closes, in the existing station flow. Best effort: a scorer failure never blocks or parks a milestone.
- **Storage:** score records go in the ledger through the existing ledger helper (a new record kind), so `factory-status --stats` can show hits per scorer for the run.

## 2. Self-improvement loop

- **Aggregator:** `scripts/factory-patterns.py` reads every run it can find (reuse however factory-status/lead already discovers runs and change folders; accept explicit repo paths too), and counts score hits and retro findings by scorer id across runs. It reports each pattern with its count, the number of runs it appears in, the first and last date, and up to three example citations.
- **Threshold:** a pattern becomes an improvement candidate at 3 or more hits across 2 or more runs. Below that it is listed as "watching".
- **Proposal:** for each candidate, the aggregator writes a proposal: the pattern, the count, the examples, which factory file most likely causes it (skill text, agent prompt, script check) and the proposed change. Proposals are drafts; they never edit the factory by themselves.
- **Closing the loop:** a new skill `/factory:improve` runs the aggregator, picks the top candidates, makes the change in the factory plugin repo on a branch, with a failing test first where the fix is a script, and opens one PR per batch with the counts in its body. Self-improvement PRs are NOT auto-merged: the owner reviews a change the factory makes to itself.
- **Automatic trigger:** at the end of every run (after the retro), the run prints the top improvement candidates with their counts in the end message, so the owner sees "seen 7 times in 3 runs" without asking.
- **Privacy:** run data comes from private app repos and the factory repo is public. Proposal text, PR bodies and examples pass through the existing `scrub.sh`; app names, repo names and file contents never leave the app repo, only scorer ids, counts and anonymised descriptions.

## Out of scope

- **Benchmarks from past runs (replay with other models):** later, when the factory eval resumes.
- **Cost per PR:** later, as a `--stats` extension.
- **Cloud sandboxes or central dashboards.**

## Done when

- **Scorer:** a fixture milestone with a redundant test and an "Owner decides" park yields both hits with evidence; a clean fixture yields a "no hits" record.
- **Aggregator:** fixture ledgers from three runs produce the correct counts, the threshold split, and a scrubbed proposal.
- **End message:** shows the top candidates with counts.
- **Tests:** the full suite passes.
