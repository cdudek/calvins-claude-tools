# Grilling

The first step of every change, every size. The goal: no decision is left for the run to open an item on.

Use `mattpocock-skills:grilling` when it is installed. Otherwise use this method. The result is the same: answers written into `intent.md`.

## Method
- Rounds of at most 5 numbered questions, owner-class only (product direction, scope, release or audience, money, irreversible production acts, credentials), asked as dialogs. Every technical call takes its recommended option and goes into the approval brief's Decided for you (`SKILL.md`, "Who decides").
- Every question has a recommended answer. The person can say "yes" or change it.
- Start from what the person brings: an idea, a journey or screen, or a bug.
- Facts are looked up by subagents (code, routes, specs, tools, billing state). Never ask the person what a subagent can read.
- Write the answers into `intent.md` after each round, as `- outcome-1: ...` and `- constraint-1: ...`.
- Name an id in a question only after an explainer: "who sees invite mail (req-159)?", never a bare id.
- Keep going until no decision is open. Then write delta, scenarios and plan.
- Offer the owner only scope or order options the plan can express: check them against `check-plan.py` first (a later milestone must be detailed; an empty later milestone opens an item that blocks the release PR). When a choice later turns out not to fit, never re-ask: take the closest feasible form (e.g. a separate follow-up change after this one), list it under Decided for you and add a `Follow-ups` line to the approval brief. Follow-ups never interrupt the session.
- **Glossary.** Every term the owner uses that the code will need a name for (and every word they avoid on purpose) goes into `changes/<slug>/glossary.md` as it comes up: `- <term>: <meaning in one line> | code: <the name used in code> | avoid: <words not to use>`. Add the same entries to the repo's own glossary (`GLOSSARY.md` or `docs/glossary.md`) when one exists; never create one. Keep it to the terms that matter, one line each. It is read, not approved: no new owner stop, and it ships with the plan. The plan, the builders, the verifier and the standards reviewer read it, and a name in code that differs from its `code:` entry is a finding.
- Nothing may stay as `[NEEDS CLARIFICATION]`. A question the person cannot answer yet is resolved before approval.

## Asked once per repo
The intake choices about UX checks, design documents, Impeccable and the approval surface are made once per repo, never as a dialog. A later change finds the newest earlier plan in `changes/` (by the date in the slug), proposes its `uxChecks` and `approval` as the recommended answer, and asks again only when the owner changes them or a named file is gone. An earlier plan without `approval` never answered that question: ask it.

## The tree
Walk every branch. Skip one only when a subagent shows it does not apply.

1. **Outcome and size.** What must be true after? A bug, a small feature, a milestone or a project? How many milestones fit the appetite?
2. **Who can see what.** For every actor and role: each page, list, notification, mail and queued job that can show the data. Include role changes (member to guest) and mail already queued. This becomes `surface` and the scenarios. On a milestone with access or privacy requirements also ask which files and tests a late finding may touch, seeded from the files the `guards` check lists; that becomes `mayTouch`, the owner's pre-approved gap rounds (`gapRounds`, default 3). For every access, privacy or billing requirement, ask which data is guarded and how the code reads it, and write that as `guards`: patterns for the query call (generic form: `(from|join)\(orders\b`), not the bare name, which matches comments and tests. The plan check greps the repo for each and fails on any source file nobody owns (listing it in `surface` does not own it): give the files that read it to tasks, one "surfaces" task per feature area so they build in parallel with the core task, or defer them with a probe, or mark a surface entry `safe` with a reason. Then write the access `rule` in one sentence, covering role changes and moves between teams or scopes, and plan one `ruleTest` task that tests it on every read path.
3. **Clause coverage.** Every clause of every requirement maps to a task and a test: each actor, each "shall", each "and/or" branch, each named surface (menu, API, mail). The plan's requirement-to-proof mapping lists clauses, not only requirement ids. A clause with no task or no test is a decision still open.
4. **Test edits.** Which existing tests will this change break on purpose? A subagent greps unit tests and E2E specs for every behaviour the delta changes or removes. Name each file and the task that edits it, and how that task's check runs it (an E2E spec needs an E2E command in the check and its tools in `preflight`). This becomes `allowTestEdits`. An edited test keeps or gains the negative assertion the new rule implies. A block whose assertion or setup a requirement changes goes into the task's `testChanges` as a `remove` (its `why` names the requirement and the decision) and the builder adds a new block that asserts the new behaviour. Resolve every `PLAN NOTE` that `check-plan.py` prints (an existing test references a task's file and no task owns it): own it, or write in the plan that it is kept. The note finds only tests that import or name the file; e2e flow specs often do not, so ask per requirement that changes existing behaviour: which unit tests and which e2e flows (login, consent, reset, checkout) assert the old behaviour? Each one is approved with the plan or noted as kept. What is still missed is decided or parked during the run.
5. **Deferrals.** What is left out for later? For each: run the command that proves the reason, and write what it showed. This becomes `deferred` with a `probe` (numbered `deferred-<n>` in prose).
6. **Merge, money and production.** Does a human merge? Does a merge deploy? Is there an integration branch? A risky milestone or a deploy on merge means the release PR waits for a human, and the run ends at a merge-ready PR. Is spending allowed (`spend`: `none` keeps everything local, `release-pr` allows the one release push)? Which commands are production acts (`production.patterns`) and which variable names hold production credentials (`production.env`)? A run never does a production act: each becomes an owner action.
7. **Holds and owner actions.** Is an owner action already known (billing, access, a key, a production step)? This becomes `hold` or an entry of `ownerActions`: the run builds, merges into the local integration ref and ends `PARKED` with the action listed. Should later milestones run while an earlier one has open items (`continueOnOpen`)? Which paths must no run ever change on its own (`protected`), and which baseline files may only improve (`baselines`)?
8. **Design boards (UI).** Which boards? Each (`board-<n>`) is a screen in this change or dropped. The person approves the boards now. There is no later gallery stop.
9. **Preflight tools.** Which tools and logins must exist (linters, cloud login, CLIs)? Check them now. This becomes `preflight`; for each, which tasks need it (`neededBy`), so a missing one holds back only those.
10. **Test tiers.** Which tests guard repo-wide invariants (schema, migrations, architecture, config), and on which paths? Start from `discover-tests.py`'s proposal (`test-strategy.md`) and confirm or fix only what it leaves open: the `related` command, the `triggers` with their paths and `why`, which existing test files must grow when those paths change (the trigger's `edits`, e.g. a table list or fixture), the full `suites` and which need `lock`.
11. **Setup.** What must run in every new worktree (`npm ci`)? This becomes `setup`.
12. **Scenarios.** Which journeys end to end? Each scenario (`scenario-<n>`) names the first milestone that can run it.
13. **Decision4 level.** For every milestone: how hard is it to put right if it turns out wrong? Unsure: pick the higher. Never below the floor `boundary-map.yaml` gives the milestone's files. This becomes `decision4` and `decision`.
    - 🟢 **Undo:** a revert fixes it. Nothing to record.
    - 🟡 **Repair:** real work, only this team. Record what was chosen, over what, why, and what it ties us to.
    - 🟠 **Migrate:** other teams or people must change something. Grill the options (at least two, each with what it ties us to, or one plus the constraint that forces it) and the affected people, and record who chose.
    - 🔴 **Answer:** someone outside the team is affected and it cannot be unmade (customer data, money, a public promise). Collect the facts, each marked observed, inferred, asked or unknown, the open questions and the named person who decides. Never recommend. The release PR waits for the owner.

## Learn: questions added from open items
Every open item that grilling could have prevented becomes a new question here, with the date and the run. Keep each to one line.

- 2026-11-24, a beta milestone: "Which places can a guest see this data?" (five leaks were found after the build, not before).
- 2026-11-24, a beta milestone: "Which tools and logins does a migration check need?" (SQUAWK and a cloud login were found mid-run).
- 2026-11-24, a beta milestone: "Is billing or another owner action blocking the merge?" (a hold was hand-written into the kickoff).
- 2026-11-25, a beta milestone: "Which existing tests and E2E specs assert what the delta changes?" (six guest E2E specs still expected the old visibility; the verifier found them after the build).
- 2026-11-29, a multi-milestone run: "Which existing unit and e2e tests assert the behaviour each requirement changes?" (a reset test and two e2e consent tests held up the run; both questions had a reversible recommended option inside an approved requirement).
