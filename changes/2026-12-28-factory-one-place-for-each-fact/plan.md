---
type: plan
status: approved
created: 2026-12-28
author: Claude Opus 5.6 for the owner
project: factory 2.x
supersedes: none
---
# Factory: one place for each fact

**Outcome:** After any interruption, the engine, the issue board and the owner see the same answer to three questions: what was done, what is proven, and what still needs a person. Nothing that finished is paid for twice.

**Where it comes from:** the audit of 2026-12-28 over five real builds. The seven repairs of versions 2.25.22 to 2.25.28 and the five of 2.25.29 to 2.25.33 closed single holes. This plan removes the reason they keep opening: the same fact is worked out in several places, from different signs.

**Approved by the owner on 2026-12-28**, with all three recommended choices (see "Decisions of the owner").

## Inputs

- **Base:** `main`, with repairs 2.25.29 to 2.25.33 merged.
- **Code:** `engine/factory-engine`. The plugin version moves with the engine, as before.
- **Checks for every milestone:** `uv run ruff check .`, `uv run mypy src` with no more errors than `main`, the whole engine suite, `python3 -m unittest discover -s tests`, `scripts/run-plugin-tests.sh factory`.
- **Already done, so not planned again:** one driver for each run, finished reviews kept over a stop, a ledger that cannot be read is an error, an open task stops a milestone before any check is paid, a check that is red on purpose proves nothing, an old pass counts only where the change cannot reach it.

## Not in scope

- A new database, a workflow engine, more reviewers or larger retry budgets.
- The approved plan, the independent verifier, Git history, the match of the PR's head with the checked candidate, and suites that run in their own process. They stay as they are.
- Rewriting the record of any run.

## How runs under way stay safe

These rules hold for every milestone.

- **Read old, write new:** The new code reads the records older engines wrote. It never rewrites them.
- **An unknown is an unknown:** Where an old record does not say something, the engine does the check again or asks. It never fills in a pass.
- **An older engine can still read:** New ledger rows use new types and keep the old ones next to them until M7. A machine that goes back one version goes on working.
- **Real histories first:** Each milestone replays copies of real interrupted runs, reduced to their records, before it merges.
- **One switch-over point:** A run takes up new behaviour only at a resume or at the start of a step, never in the middle of one.

## Milestones

### M1 The interruptions as tests

- **Result:** One test tool stops a small build after every single write (Git, run record, ledger, GitHub), resumes it, and compares the end with an undisturbed build: same code, same proof, no second bill, one question.
- **Tasks:**
  - [x] A stop-after-write tool around the existing stand-ins for Git, the store and the tracker.
  - [x] The audit's histories as fixtures, without names: a fix round that ended before the flow heard of it, a merge followed by a reopening, two resumes at once, a question posted before it was marked as posted, an old release with carried passes.
  - [x] Known gaps are marked as expected failures, each naming the milestone that closes it.
- **Proof:** The tool finds the known gaps on today's code. A fixture that passes today stays green.
- **Useful alone:** Every later repair gets a test for all its interruption points at no extra cost.
- **Runs under way:** Not touched. Tests only.
- **Can go:** Hand-made single-stop tests that the tool covers.

### M2 One place decides what is proven and what is shipped

- **Result:** One function reads the ledger and Git and answers for each requirement (seen here, still valid from an earlier commit, fails on the base too, not verified, waived by the owner) and for each milestone (open, handed over, merged, reopened, held). Each answer carries its reason and the commit it rests on.
- **Tasks:**
  - [x] The function, without any input or output of its own, in a new module next to the receipts.
  - [x] Merging a milestone, the release gate, the release step and the final check ask it. The rule "the change cannot reach it" moves there and exists once.
  - [x] For one version, old and new answers are both worked out and a difference is written to the run's log. The stricter one counts.
  - [x] The next version drops the old answers.
- **Proof:** Replayed histories give the same release decisions as before, except the listed cases where the old answer was wrong.
- **Useful alone:** A release cannot be called proven in one place and unproven in another.
- **Runs under way:** An old report without the needed details counts as not verified and is checked once more, as since 2.25.33.
- **Can go:** The separate rules for "merged" in the receipts, the tasks module and the clean-up; the release step's own look at the last report; the light release's own way of carrying a pass.

### M3 The issue board shows the same facts

- **Result:** Issue state, `factory status` and the list of current runs are drawn from the function of M2. A reopened milestone shows as open. A release waiting for the owner's merge, a merged one and a held one look different.
- **Tasks:**
  - [x] One view from facts to board state, with one writer.
  - [x] An issue the engine creates carries a fixed marker. Before it creates one, it looks for that marker, so a stop in between makes no second issue.
  - [x] A failed read of runs or issues is shown as "unknown", never as "none" or "done".
- **Proof:** The merge-then-reopen history shows "open" in both the gate and the board. A stop right after creating an issue leaves one issue.
- **Useful alone:** The board can be trusted without opening the terminal.
- **Runs under way:** The board corrects itself on the next look. Issues without a marker are matched by the number the run already holds.
- **Can go:** The clean-up's own rule "was ever merged"; the places that set an issue's state on their own.

### M4 Waiting for a suite without thousands of looks

- **Result:** A suite is one job with one small status file. The engine waits for that file, looks less often the longer it takes, and writes to the run record when the job starts and when it ends.
- **Tasks:**
  - [x] The job's process writes its result file last and in one move, so a half-written result cannot be read.
  - [x] The engine waits inside the step. The checks around the suite (scope, rules, target) run once before and once after, not on every look.
  - [x] A resume finds the job by its key (command, code, base) and goes on waiting, or starts it again when its process is gone.
  - [ ] The owner's replies are still read while it waits.
- **Proof:** A suite that takes long gives one start and one end in the run's history. In the audit one build had 10,478 looks. A killed job is noticed and started again once.
- **Useful alone:** Shorter histories, less load on a Mac that runs several builds, and logs a person can read.
- **Runs under way:** Results an older engine stored are found by the same key. A run that waits at the moment of the update goes on at its next resume.
- **Can go:** The special case "a look is not a visit" in the executor; the second full evaluation in the receipt step; the fixed job window.

### M5 Each piece of work has one identity

- **Result:** Everything that costs money or changes something outside (an agent's visit, a fix round, a push, a pull request, a question) is one operation with one id. The ledger holds its start and its end with the result. The run record only points to it.
- **Tasks:**
  - [x] The id is made from the run, the step, what goes in and which attempt it is, so a resume works out the same id again.
  - [x] Start is written before the work, the result right after it. A resume that finds a result uses it. One that finds only a start looks at Git or GitHub by that id and then finishes the entry or does the work.
  - [x] Move one kind at a time, each in its own pull request: fix rounds first, then agent visits, then pushes and pull requests, then questions.
  - [x] Only the process that drives the run may write results.
- **Proof:** The tool of M1 stops after every write of every kind: one logical result, no second bill for finished work.
- **Useful alone:** Each kind closes its own gap as soon as it is moved.
- **Runs under way:** A reader turns old round, retry and grant entries into operations when it reads them. What it cannot match counts as not finished, and Git decides whether its work is there.
- **Can go, once the last kind has moved:** The run record's separate notes for work in flight, progress, finished group members, cut-off visits, sent items and given-up steps.

### M6 Only real decisions reach the owner

- **Result:** A stop says what it waits for: a changed environment, a merge, a measurement on a device, a permission, or a decision about scope. The engine deals with the first two itself. The owner gets the last three, once each.
- **Tasks:**
  - [x] Each stop names its kind and the condition that ends it, as data and not only as a sentence.
  - [x] When that condition changes (disk space, login, a merged pull request, a new engine version), the run goes on by itself, once for each change. It is an entry in the history, not a question.
  - [x] A question belongs to its decision, not to its wording. New wording updates the same question.
  - [x] An answer covers what the question named. The next stop does not ask that part again.
- **Never answered by the engine:** money, production, secrets, security risks, deleting data, scope, protected files, measurements on real devices, shipping something unproven.
- **Proof:** Replaying the audit's 39 stop questions leaves only those that need a person. The same stop replayed gives one question.
- **Useful alone:** Fewer interruptions. In the audit 20 posted stops were answered by the engine itself and 13 by the owner with "retry".
- **Runs under way:** Open questions keep their id and their options. A question the new rules no longer ask is closed with the reason.
- **Can go:** The guard that compares stop reasons by their text; the check that finds a question outdated because its text changed; folding double questions together.

### M7 Take out what is no longer needed

- **Result:** The repairs that rebuild a run's state at every resume are gone, and so are the fields only they used.
- **Tasks:**
  - [x] A command lists the runs on this machine that still need an old reader. It changes nothing.
  - [ ] When the list is empty, or the owner has ended the rest, the old readers and double entries go.
  - [ ] Take out the resume repairs one by one, each in its own commit with the replay that shows it is not needed.
- **Proof:** The whole suite and every replay pass with less code. The pull request states the lines removed.
- **Useful alone:** New work on the engine has one place to read for each question.
- **Runs under way:** This is the only milestone that ends support for old records, and it is held back until none are left.
- **Can go:** Up to 440 lines of resume repairs in the questions module (asking again, narrowing granted rounds, renewing offers, rebuilding what was never built, closing and reopening findings); up to 130 lines in the executor that guess where a retry starts and whether a run is stuck; the scattered hints "reopen at this step".

## Known limits

Found while building the plan. None is started, and each needs a decision of its own.

- **The run record keeps the final checker's full answer:** Whoever can read the repository's Git refs can read it, hidden checks included. Records of older engines keep such words too.
- **Browser tests run outside the sandbox:** What they start is not held back like a builder's own commands.
- **Notes of the hidden tests' writer:** What was left out, and why, can reach the text of the release pull request.
- **After "ship what passes":** The follow-up issue and the note of the waiver can quote the final checker.
- **The wall around a running builder:** It is drawn when the builder starts. A private folder that another change's run makes later is not behind it.
- **The owner's replies during a long wait:** They are read between two steps, not in the middle of one.
- **Runs that stopped before M6:** They do not go on by themselves until they have stopped once more under the new engine.
- **A hidden test that code ran:** On the light path its saved pass still counts when the final checker saw the same test fail later on the same code.
- **A local path in a pull request:** A builder can name an absolute path in the command that proves a requirement, and the release pull request shows that command.

## Order

- **M1 first:** The others use it as their proof.
- **M2 before M3 and M6:** Both show or use its answers.
- **M4:** Needs only M1. It can move forward if load on the machine is the bigger worry.
- **M5 before M7:** The old notes can go only when operations replace them.
- **Stopping after any milestone leaves a working engine.** M7 is the only one that depends on all the others.

## Risks

- **Riskiest step:** M2 changes who says "proven". That is why both answers ran side by side for one version, and the stricter one counted.
- **A hidden difference in old records:** Noticed by the replays and by the logged differences. The answer is a fresh check, which costs one more check and ships nothing wrong.
- **A run that goes on by itself too often:** M6 allows one automatic start for each changed condition. The same stop after that goes to the owner.
- **Rejected, a new store for events:** Two stores would have to agree during the move, which is the fault this plan removes.
- **Rejected, one big rebuild:** Builds are always under way, so there is no moment to switch everything over.

## Decisions of the owner

Decided on 2026-12-28.

1. **Milestones and the default branch:** High-risk milestones collect on a release branch before `main`. Others stay as they are.
2. **Old runs:** They stay supported until no unfinished run needs them. There is no fixed date.
3. **Without asking:** The engine goes on by itself once per change, after a changed environment or a merge. It does nothing from its "never" list in M6.

## How this plan itself is built

- **Straight to `main`:** M1 (tests only) and M4 (waiting for a suite, needs only M1).
- **On the branch `release/one-place-for-each-fact` first:** M2, M3, M5, M6 and M7. They change who says "proven" or "shipped", what is paid for, or what the engine does without asking, or they build on such a milestone. The owner decides when that branch goes into `main`.
- **Each milestone:** Its own pull request, the whole suite, one independent review, and the points left open written into the pull request.
- **Faults that M1 finds:** Each gets its own small fix straight to `main`, with the failing case as its test. Only gaps that a later milestone closes by design stay marked as expected failures.

## Progress log

- 2026-12-28: Draft written.
- 2026-12-28: Approved by the owner with the three recommended choices.
- 2026-12-29: M1 is on `main`, with the repairs its tool led to (2.25.36 to 2.25.39).
- 2026-12-29: M4 built, straight to `main`. The owner's replies are read as before, between the steps of the whole run. Reading them in the middle of a milestone stays open: no milestone ever did, so waiting inside the step loses nothing.
- 2026-12-29: M2 built, for the release branch. Old and new answers were compared on the records of 18 real runs: "merged" and the gates never differ. They differ where the old answer was wrong: a pass that a later look refuted (13 answers about work that needed no change), and a pass the last final check did not see (9 of 54 answers about reports). The old answers go once a real build has run with both.
- 2026-12-29: M3 built, for the release branch. Four of the five gaps that M1 left are closed.
- 2026-12-29: M5, first of four parts, built for the release branch: a fix round, a merge repair, an architecture fix and the owner's retry are each one piece of work with a start and an end.
- 2026-12-29: M5, second part, built: an agent's finished answer is used after a stop. The last of the five gaps is closed.
- 2026-12-29: M5, third part, built: a push, a pull request and its merge are each one operation on record.
- 2026-12-29: M5, fourth part, built: a question is one operation on record. All of M5 is written.
- 2026-12-29: M6 built. The replay covers all 21 runs on the machine, not only the 39 stops of the audit: of 313 stop questions 140 would no longer be asked. Of 30 retries by the owner whose engine is known, 24 followed a new engine, which now goes on without asking.
- 2026-12-29: M7 begun: `factory old-runs` lists the unfinished runs that need an old reader. It names five. The owner dropped two of them; the other three are paused and go on later. The oldest was started by engine 2.20.12, so the two repairs for engines before 2.12.3 are gone. The rest waits for those three runs, and the old answers of M2 wait for a real build that ran with both.
- 2026-12-29: The build that ran with both answers was two small changes in a throwaway repository, with real agents. The engine was killed three times right after an agent had answered: a builder, the milestone's checker and the final check. Each answer was used again. Old and new answers agree on every requirement and every hidden check, and the comparison did report a record that was spoiled on purpose. Not covered: a fix round after a finding, a requirement that needed no change, and a real pull request on GitHub. The old answers of M2 are gone.
- 2026-12-29: The trial also showed that a builder's correct quote of a requirement was refused, only because the number in front was missing. Each refusal cost a builder's visit. Since 2.25.56 the number and the marks behind it are ignored, and the sentence itself must still match completely. That version also keeps a FAIL of the final check whose report was lost in a stop. It went straight to `main`; this branch has both as 2.25.57.
