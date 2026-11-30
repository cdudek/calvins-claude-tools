# Factory 0.15.0: finish what can be done (proposal v3)

Round 1 and round 2 reviews (Codex astra, Fable) returned CHANGES. v3 answers every round-2 point; each answer is tagged `[A<n>]` (astra round 2, in its order) or `[F<n>]` (Fable round 2). v2 is kept as `no-dead-ends-v2.md`.

## The owner's rule (2026-11-30)
- A run never stops while something can still be built. It finishes what can be done and lists the rest.
- The only designed end is **nothing runnable left**, computed by a script.
- Missing credential or tool: one reversible fix attempt, then only the steps that need it wait.
- Money: never spent beyond what the approved plan allows. The paid step waits, the rest continues.
- Irreversible production acts (deleting production data, deploying, mailing real customers, a public promise) are **never part of an autonomous run**.
- Migration rules are FYI: logged and listed on the release PR, never a stop and never an open item.

## D0. The ledger: one durable, script-written record
- A git ref per change, `refs/factory/<slug>/ledger`, holds `ledger.jsonl`, append-only. It lives outside every branch, so committing to it never moves a candidate's HEAD and a parked or unmerged branch still publishes to it. [A9, F3]
- Only scripts write it: `task-step.py open | resolve | attempt | verify | checkpoint | decide`. The coordinator never hand-writes ledger state; the plan.md progress log stays a human-readable copy that scripts may append to, but no script reads it for decisions. 0.14.0 `CARRIED`/`PARKED`/`RESOLVED` log lines are imported once into the ledger on first use. [F1, F note 2]
- Every record carries the **code SHA**: the tree of the candidate with plan.md and `changes/` excluded, so evidence survives log-only commits. 0.14.0's `code_same` becomes this key. [F3, A9]
- Records: `verify {M, req, codeSha, result}` (written by `task-step.py verify` from the verifier's report file), `checkpoint {suite, codeSha, side: candidate|base, result, ids}`, `attempt {M, T?, kind, n}` (written by `finish`, `gate` and `verify` on their own FAIL paths), `open {id, M, kind, req?, rule?, options, retry?}`, `resolve {id, codeSha, evidence}`, `decide {id, M, what, why, revisionSha}`.
- **Default-open.** A requirement in the run's `covers` is delivered only when a `verify PASS` for it exists on the release candidate's code SHA and no unresolved `open` names it. Everything else is open. `resolve` refuses without a `verify PASS` or a security `PASS` on that code SHA. [F1]

## D1. Two outcomes: DECIDE or OPEN
- **DECIDE:** reversible, inside an approved requirement, no protected path (D3). `task-step.py decide` records it.
- **OPEN:** anything else, with plain options, recommended first. The run continues.
- **Retry into a later milestone** (the owner's "take the rest into the next milestone"): `open ... retry=<M>`. The retry runs in that milestone's gap lane as its first gap round, counts against its gap rounds, and stays open when they are spent. [F missing 3]
- **Answered items come back:** when the owner answers an open item, `/factory:run <slug>` turns the answer into a revision (a follow-up task in an existing or new milestone, or a `retry`), and goal-brief briefs an items-only run for merged milestones instead of `BRIEF FAIL every milestone is merged`. [F missing 1]

## D2. Milestones and candidates
- **Partial progress is opt-in at approval.** A plan approved under 0.15.0 carries `continueOnOpen: true` (template default, a protected key). Older plans keep their contract: every earlier milestone is a prerequisite. The owner turns it on for an old plan with its next revision approval. [A5]
- **Readiness** is one function used by briefing, resume and termination: a task is runnable when its milestone is ready (detailed with tasks), every task in its explicit `needs` is merged on the local integration tip, and, without `continueOnOpen`, every earlier milestone is merged. An untasked milestone becomes an open item of kind `plan-next`; with `continueOnOpen`, later detailed milestones whose `needs` allow it still run. [A missing 1, F note 1]
- **The candidate holds only accepted work.** `finish` merges a task into the milestone branch as today. If verification later opens that task's requirement, `task-step.py drop <M> <T>` reverts the task's merge and the merges of tasks that `needs` it, and the verifier runs again on the new candidate. [A6]
- **A milestone with nothing verified** records its open items in the ledger and advances; nothing merges. An open `ruleTest` opens every guarded task of that milestone with it, kind `security`. [F missing 2, A missing 2]
- **Local integration.** With `integration`, milestones merge into the **local** integration ref; each milestone is cut from the local tip, which advances only from the expected previous SHA (compare-and-swap), and integrity and resume read the local tip. Nothing is pushed until the release step. [A3]

## D3. Approval scope and revisions
- **Pinned owner commit.** goal-brief bakes the owner SHA into every script call. `task-step.py` and `test-integrity.sh` validate the current revision against it on every call. [B1, B2 from round 1]
- **Approved-content exemption** applies only to paths the approval itself changed (the diff `base..ownerSha`), and only while the target has not changed that path since; otherwise the protected-path check runs. [A8]
- **Plan keys are a whitelist.** A DECIDED revision may differ from the owner plan only in `files`, `mayTouch`, `allowTestEdits` and `testChanges`; every other key (including `spend`, `continueOnOpen`, `production`, `protected` and future keys) is protected by construction (`strip_decided`). An `allowTestEdits` addition is allowed only paired with a validated `testChanges` entry for the same file. [F4, A missing 3]
- **Each DECIDED entry names a `req`** in the task's `covers` (checked in `strip_decided`).
- **Protected paths**, never self-approved (a change opens an item): `specs/`, `delta.md`, `intent.md`, `.github/`, `.factory/` (except the hook sync, D7), holdout scenarios, and test, lint and build-check config: `vitest.config.*`, `vite.config.*`, `jest.config.*`, `playwright.config.*`, `eslint.config.*`, `.eslintrc*`, `biome.json*`, `knip.*`, `.oxlintrc*`, `tsconfig*.json`, `pytest.ini`, `pyproject.toml`, `conftest.py`, `setup.cfg`, `tox.ini`, `go.mod` test flags, the `scripts` key of `package.json` (a JSON diff, not the whole file), plus the plan's `protected` globs. [F4]
- **Test removals keep coverage:** a deleted file or removed JSON key needs `removed: [cases]` and a replacement for each still-applicable case in the same task; the verifier checks the inventory against the old file. A verifier FAIL on a DECIDED test change drops the decision (D2 `drop`) and opens an item.
- **Baselines:** declared with a direction at approval (`baselines`); an improvement on every entry, or a path-only rename with identical content, is DECIDED. Anything else opens an item.
- **Guards:** a guarded reader counts as covered only with evidence on the candidate code SHA (the milestone's `ruleTest` and security review PASS in the ledger), an owner-approved safe disposition, or an open security item. Assigning a file to a task is not evidence. [A7]

## D4. Budgets, counted by scripts
- Counters are ledger `attempt` records written by the scripts on their own FAIL paths; a worktree reset cannot clear them. [F note 2]
- Defaults (constants in the copied `task-step.py`): builder passes 3 plus 1 with the verifier's counterexample; UX verifier passes the same; security FAIL rounds 3 (0.14.0); gap rounds 5; flaky rerun 1; preflight fix 1; setup retry 1; conflict retry 1 (builder merges the milestone head into its task branch; plan.md conflicts keep both entries); CI wait 30 minutes; release fix rounds 2.
- A spent budget prints `NEXT: OPEN` with the exact `task-step.py open` command. `NEXT: RETRY` is printed only by a path that writes an `attempt`, so a retry cannot repeat past its budget.
- **Deadlines:** every `task-step.py` invocation enforces a 500 s wall clock over setup and every child process (process group, killed at the deadline). The gate runs one suite and one side per call (`gate --suite <s> --side candidate|base`), each checkpointed in the ledger by code SHA, so an outer timeout can never loop on the same unrecorded run and a resume skips recorded results. [A10]

## D5. Test comparison stays strict
- The candidate's failures must be a sub-multiset of the base's, comparing **full diagnostic identities** (tool, rule or test id, file, line, message, normalised) **with counts**. Base is the plan's `base` at the owner SHA. [A11]
- New parsers: Playwright, eslint, tsc, knip.
- Unattributable output (no ids, timeout, fail-fast, an ambiguous match) is inconclusive: one flaky rerun, then an open item of kind `suite`. Integrity, security and holdout checks stay absolute.

## D6. Ends, merges and money
- **End states, both script-checked** by `task-step.py done <plan>`, which covers tasks, retries, verification and release [A12]:
  - `SHIPPED`: every requirement delivered (D0), no open item, and the release merged (merge SHA) or handed to the owner (PR URL, because the plan requires an owner merge).
  - `PARKED`: `runnable none` and at least one open item, listed.
  - The goal condition requires the `done` output. `INCOMPLETE` (the `goalTurns` budget) remains a runtime limit: the launch context (kickoff path, owner SHA, relaunch command) is written to the ledger before the first dispatch, every progress entry repeats the relaunch command, and a relaunch resumes from the ledger. Unattended relaunch after a crash is outside the factory; it is one command. [A missing 5]
- **Every PR into base** (release PR or a single-milestone PR without `integration`) is merged only by an explicit final step: after CI, re-read the current head SHA, the required checks and `task-step.py done`; if all are green and nothing is open and the plan allows an auto merge, run `gh pr merge` (no `--auto` armed during the wait or a rebase). It never merges while any item is open, any owner action exists, `hold` is set, `deployOnMerge` is true, or `merge: owner`. [A1, A2]
- **CI:** BEHIND gets one `gh pr update-branch --rebase` and the verifier runs again on the new head. A required check pending past the budget opens an item with the URL and check name. **A red required check** on the release PR gets up to 2 release fix rounds on the integration head (builder, verifier on the new head), then an open item. A relaunch with an existing release PR reconciles it first. [A missing 4]
- **`hold` keeps its meaning.** A plan with `hold` opens no PR into base and merges nothing into base before the owner's action; with `integration` milestones keep merging into the local integration ref. Its end is `PARKED` with an `owner-action` item, not `HOLD`. `ownerActions` is a new list with the same effect. `needs_human` knows both keys. [F2, A4]
- **Money:** `spend` (protected): `none` (local only, no push that triggers paid CI) or `release-pr`. Absent: the plan's current behaviour, unchanged, except that a `hold` plan is `none` until the owner action. Preflight that pushes runs only inside `spend`. A billing failure opens an item of kind `paid`. The security review's `codex exec` runs on the owner's own Codex login and is not `spend`. [A4, F note 3]
- **Irreversible:** the factory hook denies, in a factory run, Bash commands matching built-in production patterns (`--prod`, `vercel deploy --prod`, `gcloud run deploy`, `terraform apply`, `kubectl apply`, `prisma migrate deploy`, `supabase db push`, `fly deploy`, `DROP DATABASE`, a production `DATABASE_URL`) plus the plan's `production` patterns. check-plan refuses tasks whose `setup` or commands match them. The deny message says it is an owner action, and the step is recorded as an `owner-action` item. [F note 3]
- **Credentials:** `preflight` entries may be `{cmd, neededBy}`; a failing entry after one fix attempt opens a `credential` item and only `neededBy` waits; `build` (and plain strings) means nothing runnable.
- **Delta conflict at the last milestone** opens a `spec-conflict` item; verified work stays merged in integration.

## D7. Smaller fixes (from round 1, unchanged)
- `.factory` refresh: a hash manifest under `~/.factory/`, no sync on a running `milestone/*` branch, exact-hash commits exempt.
- A DECIDED revision is merged into every active task branch by `task-step.py refresh` before their next check.
- `start` reattaches a surviving task branch.
- `ruleTest` no longer blocks siblings; `gate` needs it merged (with D2's open rule).
- `merge: owner` with `--all` requires `integration`.
- The scenario hook resolves paths against the event's cwd, keeps split-command and delegated-agent protection, and gets a test for the `e2e/scenarios/` false positive.
- The verifier selects scenarios by `covers`; the last milestone runs all.
- `BRIEF FAIL` refusals print `NEXT:` with the exact fix.

## D8. Enforced
- Every FAIL/REFUSED path of the scripts and the hook prints `NEXT: DECIDE | OPEN | RETRY <counter> | FIX <command>`; a test drives each path by fixture.
- A test fails on `BLOCKED`, `HOLD` or stop instructions in kickoff, goal-brief strings, agents and references, except an allowlist with reasons.
- Eval fixtures for each avoidable the pilot repo stop class assert the path ends in DECIDE or OPEN.

## Not changing
- Holdout scenarios stay hidden from builders and are never edited by a run.
- The verifier stays independent and read-only.
- One owner approval of intent, delta and requirements.
- An open security item keeps every PR into base for the owner.

## Rollout
- 0.15.0, one PR. Old plans keep their contract (no `continueOnOpen`, `hold` unchanged in effect, `spend` absent = today). 0.14.0 lines import into the ledger. The kickoff is regenerated on every relaunch.

## Implementation notes from round 3
- **Long suites:** `gate --suite <s> --side <x>` starts the suite detached (output to a file, its own timeout of 900 s, `heavy` lock included) and returns; a second call (`gate --poll`) collects the result and checkpoints it. No suite is ever bounded by the 500 s call deadline.
- **Dropped tasks:** `drop` records its revert in the ledger; a later `finish` of the same task reverts the revert first (or the retry starts on a fresh branch from the milestone head).
- **Last milestone with nothing merged:** one verifier pass on the integration tip before `done`, so earlier delivered requirements count.
- **Release merge in a script:** `task-step.py release-merge <plan>` checks `done`, the head SHA and the required checks, then runs `gh pr merge`; the coordinator never runs the merge itself.
- **Local integration:** `target_ok`, `cmd_target` (task-step.py), `done_why` and `preflight_integration` (goal-brief.py) read the local integration ref.
- **Verifier report:** the verifier stays read-only; the coordinator saves its report verbatim to `changes/<slug>/evidence/<M>/verify-<codeSha>.md`, and `task-step.py verify` parses that file. Same trust as today's verdict line.

## v3.1 amendments (astra round 3, tagged [A3-n])
- **Merge receipt [A3-1]:** `task-step.py release-merge` first prints `READY_TO_MERGE <headSha>` (done-checks pass except the merge), then runs `gh pr merge --match-head-commit <headSha>`, then writes a `merged {pr, headSha, mergeSha}` ledger record. `done` reports `SHIPPED` only with that record (or an owner-handoff record when the plan requires an owner merge).
- **Task outcomes are explicit [A3-2]:** the ledger records `accepted {M,T,codeSha}`, `dropped {M,T}` and `nochange {M,T}`. Readiness (`needs`), resume and `finish`'s "already merged" check read the current outcome, never git history. A dropped task is not merged for `needs`.
- **Evidence keyed to its inputs [A3-3]:** `verify` and `checkpoint` records carry the code SHA plus a hash of their inputs: the approved revision's requirement text (delta + covers) for verification, the suite command and config for checkpoints. A changed criterion or command needs fresh evidence.
- **Base for comparison [A3-4]:** the comparison base is the pinned tip receiving the candidate (the local integration tip for a milestone, the PR's base head for a PR into base), refreshed after a rebase. Not the approval-time base. A test fixed by M1 and broken by M2 is a regression.
- **Production credentials out of the build [A3-5]:** `task-step.py` runs setup, builds and tests with a scrubbed environment: built-in production names (`*_PROD*`, `*PRODUCTION*`, `VERCEL_TOKEN`, `FLY_API_TOKEN`, `NETLIFY_AUTH_TOKEN`, `CLOUDFLARE_API_TOKEN`, `GOOGLE_APPLICATION_CREDENTIALS` and `AWS_PROFILE` when they name a prod profile) plus the plan's `production.env` names are removed. Release credentials are available only inside `release-merge`. The hook deny (D6) stays as a second layer.
- **Resolving prerequisites [A3-M1]:** `resolve` takes evidence by kind: `credential` = the `neededBy` preflight command passes now; `paid` = the owner raised `spend` in a revision; `ci` = the named check is green on the current PR head; `owner-action` = the owner's recorded action (`task-step.py resolve <id> --owner-done "<what>"`, run only from the owner's planning session); `security`/`requirement` = a PASS on the code SHA. Readiness is recomputed after every resolve.
- **Named, non-final milestone runs [A3-M2]:** `done <plan> --scope <M>` reports `SHIPPED` when that milestone's `accepted` tasks are merged into the local integration tip and verified, with no open item of that milestone. No release PR is due.
- **`spend: none` [A3-M3]:** before any push that would trigger paid CI, `release-merge` (and any push step) opens a `paid` item with the verified local SHA; the run ends `PARKED` once local work is exhausted.
- **Fix lane for any PR into base [A3-M4]:** the release fix rounds apply to the actual PR head, for the release PR and for a single-milestone PR without `integration`. A rebase that conflicts goes through the conflict budget on the PR head. Spent budgets open a `release` item.

## v3.2 amendments (astra round 4, tagged [A4-n])
- **Scrub every command in a factory run [A4-1]:** the factory hook, in a factory run, rewrites each Bash command (coordinator and subagents alike) through `updatedInput` to run under `.factory/scrub.sh`, which removes the production environment names (built-in plus the plan's `production.env`) and points known credential-file variables (`AWS_SHARED_CREDENTIALS_FILE`, `AWS_CONFIG_FILE`, `GOOGLE_APPLICATION_CREDENTIALS`, `KUBECONFIG`, `DOCKER_CONFIG`) at empty files. `task-step.py` uses the same wrapper. The production-command deny stays. **Known limit, written down:** credentials a tool reads from fixed home-directory paths it does not take from a variable are not removed; full isolation needs a container, which the factory does not provide. The owner's rule that plans contain no production acts (check-plan refusal, D6) is the primary guard; the scrub is defence in depth.
- **Holdout digest [A4-2]:** the verification key includes a digest of the holdout scenarios selected for that milestone (read by the verifier step, never shown to builders). A changed scenario needs a fresh verification.
- **`finish` uses detached checks [A4-3]:** `finish` launches each related and triggered check detached with the same launch, poll and checkpoint mechanism as `gate`, so no single call runs past its deadline.
- **`--all` without `integration` [A4-M1]:** each milestone's PR into base gets a readiness check scoped to that milestone (its `accepted` tasks verified, no open item of that milestone) while every run-wide veto stays (owner actions, `hold`, `deployOnMerge`, `merge: owner`, open security items). Its merge receipt unlocks the next milestone. Whole-run `SHIPPED` needs the final milestone's receipt.
- **Billing restored [A4-M2]:** a billing failure opens kind `billing`, separate from `paid` (a spend limit). `resolve <id> --owner-done "billing restored"` allows one retry within the existing `spend`.

## v3.3 amendments (astra round 5, tagged [A5-n])
- **Delta applies only on whole-run delivery [A5-1]:** the final milestone applies the delta to `specs/` only when `done` shows every requirement of the run delivered. Otherwise its verified code merges, the spec change is left out, and an open item of kind `spec` lists the undelivered requirements. Applied later, in the run that delivers them.
- **Owner merges an intermediate PR [A5-M1]:** a green PR into base that the plan requires the owner to merge (`deployOnMerge`, `merge: owner`) records an `owner-action` item with the PR URL and verified head; the next milestone stays not-runnable until a relaunch or the next `done` reconciles the real merge receipt (`gh pr view --json mergeCommit`), which resolves the item.
- **Required review [A5-M2]:** when `release-merge` is refused by branch protection (a required review or another non-check rule), it opens an `owner-action` item naming the PR and the rule; resume re-reads the PR and merges once the requirement is met on the current head.

## v3.4 amendments (astra round 6, tagged [A6-n])
- **Delta gated on the whole plan [A6-1]:** the delta is applied to `specs/` only when every requirement of the approved plan (not of the invocation's scope) is delivered on the candidate, whatever milestone the run names.
- **Owner merge reconciled exactly [A6-M1]:** the handoff record stores the PR number, verified head SHA and planned base. Reconciling reads `gh pr view --json mergeCommit,headRefOid,baseRefName`; only a merge of that head into that base resolves the item and unlocks the next milestone. A different head opens a `verify` item for the merged head; a different base opens an `owner-action` item naming the base that still needs the change.

## v3.5 amendment (astra round 7, no blockers left)
- **Recovering a mismatched owner merge [A7-M1]:** a verifier PASS on the head actually merged into the planned base supersedes the handoff record, resolves the `verify` item and unlocks the next milestone. For a wrong-base merge, a verified replacement PR's merge receipt on the planned base resolves the `owner-action` item.

## Review record
- Codex astra: rounds 1 to 7. Round 7 had no blocking points; its one missing path is answered in v3.5.
- Fable: rounds 1 to 3 plus a final check of the round-3 notes and v3.1: APPROVE.

## Implementation decision
- **No Bash rewrite in the hook ([A4-1] narrowed):** a PreToolUse rewrite needs an `allow` decision, which would auto-approve every shell command of a run and skip the owner's permission rules. The hook therefore only denies production commands; `task-step.py` runs every setup and check under `scrub.sh`. Commands a builder runs by hand are not scrubbed. This is written down as a known limit next to the home-folder credential files.

## Round 3 decisions (owner, 2026-11-30)
- **No merges into base by the run in 0.15.0.** This supersedes the merge bullets above ("Every PR into base", "Release merge in a script", "Merge receipt [A3-1]"). `release-merge` never runs `gh pr merge`: when everything is ready it records a `handoff {pr, headSha, baseOid, codeSha, specTree}` and prints `HANDOFF <url>`; the owner merges. A handoff is valid only while the PR head equals the local release candidate (integration tip, or the milestone head for a plan without integration), the PR is open and the PR base OID equals the gate receipt's base. `done` re-checks the recorded PR through `gh` every time (state, head, base); a stale or closed PR is not shipped and schedules a new handoff. `merge: auto` now means "handoff ready to merge". Intermediate milestone PRs follow the same rule, then `reconcile` records the owner's merge as already built.
- **Owner trust is a written limit, not code.** The coordinator runs with the owner's git access, so a forged commit cannot be stopped locally (written under `ownerDone` in plan-standard.md). One cheap guard: `task-step.py` refuses an `--approved` SHA that differs from the `launch` record's owner SHA unless that plan validates against it through `check-plan.py --owner`.
- **Holds** and `ownerActions` items, and their resolution, are keyed to the exact action text plus the owner SHA that introduced them.
