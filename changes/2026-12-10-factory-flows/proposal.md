---
type: plan
status: draft
created: 2026-12-10
author: Calvin Dudek
project: factory
supersedes: none
---

# Factory 2.0.0: flows run by code (proposal v1.1)

## Why

- **The model routes the run today.** In 1.x a model inside the owner's session reads the station order from prose and runs it. Sixteen places decide control flow that way: the resume router, the station order after the gate (hardener, verifier, standards, scorer, UX), bug-versus-gap, the decide-or-open test, extra security rounds, fix tasks, delta apply, release steps and park handling.
- **That is where the defects come from.** Steps get skipped silently: the hardener and the standards reviewer have no script gate. The run waits in loops. Owner asks go stale. Security PASS is read from two sources (state file for the gate, ledger for integrate). The owner class of an item is picked by a regex over its text.
- **sous shows the other way** (https://github.com/sousfactory/sous, MIT). Flows are YAML. A program picks the next step. Every agent call is one headless step with a typed result. An issue tracker shows the state. The owner chose this direction on 2026-12-10, in Python, not Rust: engine time is milliseconds against minutes per agent call and test suite.

## Decisions taken

- **D0 Direction:** rebuild the engine sous-style in Python (stdlib plus `pyyaml`, `jsonschema`), typed with mypy strict. No Rust.
- **D0b Tracker is a project choice:** beads, beans, Linear or GitHub issues, behind one port.

## D1. Two phases

- **Interactive, before GO.** These stay in a visible session as the `/factory:plan` skill: grill, glossary, intent, delta, hidden holdouts, design and architect review, plan, `check-plan.py`, Codex plan review, approval. It ends with the GO gate: the approved plan is committed, the issue (and one child per milestone) is written to the tracker and labelled `factory:ready`.
- **Headless, after GO.** `factory run <issue>` (or `factory watch`, see D9) executes the YAML flows. No model decides what runs next.

## D2. The executor

- **Per visit:** resolve `with` → `prepare` (optional script that may skip the agent) → run (agent, script or shell) → `eval` (script that turns the result into one named outcome) → record → follow the route for that outcome.
- **Retries inside a visit:** a failed eval retries the agent in the same session with the eval log, up to `maxIterations`. Output that fails its JSON schema gets one correction request.
- **Budgets across visits:** `maxVisits` on a flow entry, with `onExhausted: <target>`. This replaces the per-kind attempt caps in `budget()`.
- **Exits:** `done`, `blocked` (stop, comment on the issue, keep the worktree), `park` (this milestone stops, others go on). `park` keeps the 1.x rule that one stuck milestone never stops the run.
- **Resume:** re-run the current step's `eval` first. Work fixed by hand passes without a new agent call.
- **Loop guard:** the same entry with the same input digest three times in a row goes to `blocked` with the history.
- **Concurrency:** one run per issue. Milestones run in parallel where the plan's dependency graph allows, under the existing machine-wide heavy lock.

## D3. Flow schema (named outcomes, no expressions)

Routing is by named outcome under `next:`, so every route is checked before approval. No `when:` expressions and no `eval` of strings.

```yaml
# flows/milestone.yaml  (the key is `next`, never a bare `on`: YAML 1.1 reads `on` as true)
version: 1
entry: build
steps:
  - id: build
    uses: build-tasks          # fans out tasks 2-3 at a time; per-task outcomes in the run record
    next: { done: suites, partial: suites, none: park }
  - id: suites
    uses: gate-suites          # candidate vs base, detached job, checkpointed
    next: { passed: security, failed: repair, pending: suites }
  - id: repair
    uses: builder-fix
    agent: builder
    with: { log: steps.suites.log }
    budget: per-task-and-kind  # 1.x attempt kinds
    onExhausted: drop-task     # drop the task and its dependents, keep the rest
    next: { done: suites }
  - id: security
    uses: security-review      # Claude and Codex in parallel, same candidate SHA
    skipUnless: plan.milestone.risky or plan.milestone.guards
    maxVisits: plan.securityRounds
    onExhausted: open-item
    next: { passed: gate, findings: repair }
  - id: gate
    uses: gate-receipt         # needs suites + integrity + security on this SHA
    next: { passed: verify, failed: repair }
  - id: verify
    uses: verifier
    agent: verifier            # fresh session, holdouts mounted only here
    next: { passed: ux, bug: repair, gap: gap-round, unverified: open-item }
  - id: gap-round
    uses: builder-fix
    agent: builder
    maxVisits: plan.gapRounds
    onExhausted: open-item
    next: { done: suites }
  - id: ux
    uses: ux-verifier
    skipUnless: plan.milestone.ui
    maxVisits: 3
    onExhausted: open-item
    next: { passed: ship, findings: repair }
  - id: ship
    uses: ship-policy          # routes by the approved shipping policy (A1-3)
    next: { integrate: integrate, handoff: done, hold: done, local: done }
  - id: integrate
    uses: integrate
    next: { merged: done, moved: refresh }
  - id: refresh
    uses: refresh-from-tip     # merge the new tip, conflict repair, then fresh receipts
    next: { clean: suites, conflict: repair }
```

The hardener, standards reviewer, scorer and final verify run once on the release candidate in `flows/release.yaml`, in the 1.x order: harden, send survivors back once, rerun mutation testing, gate, verify all holdouts, standards (a fix needs fresh evidence), score.

- **`with` references** are dotted paths into the run record (`steps.<id>.log|output|commits`, `plan.*`, `issue.*`). Nothing else.
- **Flows shipped:** `change` (milestones in dependency order, then release candidate), `milestone` (above), `release` (the release-candidate stations, release PR, CI, merge hand-off), `bench` (smoke test, touches nothing).
- **Project override:** a repo may add `.factory/flows/*.yaml` that `extends:` a shipped flow and inserts or replaces entries by id. The validator runs on the merged result.

## D4. Step schema

```yaml
# steps/verifier/step.yaml
inputs: { milestone: {required: true}, holdoutDigest: {required: true} }
run:
  prompt: prompt.md            # or: script: verify.py | shell: "..."
  output:                      # JSON Schema of the result envelope
    required: [verdict, requirements]
    properties:
      verdict: { enum: [passed, bug, gap, unverified] }
      requirements: { type: array }
eval: eval.py                  # result + repo state -> one outcome name
maxIterations: 2
```

- **Typed reports.** The verifier, standards reviewer and scorer return JSON in one `<result>` envelope instead of `VERDICT:` text lines.
- **One store.** The security result has one store, the run record. That ends the state-file versus ledger split.

## D5. Run record

- **Control state:** `refs/factory/<slug>/run` holds one JSON document per run, written atomically (compare-and-swap on the ref). It replaces the 29-type ledger, `.factory/state/*.json`, `done-next.json`, `fixes.md` and the progress-log lines that scripts read today (`GAP-FIX`, `DECIDED gap-round`).
  - **The document holds:** current step, visits per step, last outcome, sessions, budgets and leases.
- **Events:** `.factory/runs/<id>/events.jsonl` records spans with start, end, model, tokens and cost when the CLI reports them, plus the log path. Nothing reads it to decide anything.
- **Evidence:** stays keyed by code SHA, as in 1.x.
- **Agent logs:** one log file per agent call under `.factory/runs/<id>/logs/`.

## D6. Tracker port

- **Port:** `get`, `children`, `blockers`, `claim`, `set_state`, `comment`, `block`, `close`, `create`, `create_child`, `set_body`, `list_ready`.
  - **Derived from the flows,** not copied from sous's 19 methods.
- **State labels:** `factory:ready`, `factory:running`, `factory:blocked`, `factory:parked`, `factory:done`. The tracker mirrors the run record; the run record wins on conflict.
- **Adapters:**
  - **GitHub issues:** `gh`, with sub-issues for milestones.
  - **beads:** the `bd` CLI, with epic and children.
  - **beans:** the `beans` CLI, with parent, blocked-by, tags and `--if-match` etags. beans has no comments, so comments append to a `## Log` section of the body.
  - **Linear:** the GraphQL API with `LINEAR_API_KEY` from the environment. The engine never reads secret files and never prints the key.
- **One contract test suite** runs against an in-memory fake and against every adapter. It runs live only when the CLI or key is present.
- **Config:** `.factory/factory.yaml` sets `tracker: {type: beans|beads|linear|github, ...}`.

## D7. Agents per step

- **Kinds:** `claude` runs `claude -p --output-format stream-json`; `codex` runs `codex exec --json`. Each kind is selected by role in `factory.yaml` (`roles: {builder: {kind: claude, model: …, effort: …}}`), not hard-coded per step.
- **Permissions:**
  - **No bypass mode:** no `bypassPermissions`, no `--dangerously-bypass-approvals-and-sandbox`.
  - **Per-step profile:** each step runs with its own permission profile, a generated settings file passed with `--settings`. The profile holds an allowlist of tools and paths, scoped to the step's worktree.
  - **Codex:** uses `--sandbox workspace-write` for builders and `read-only` for reviewers.
- **Independence:**
  - **Reviewers:** the verifier, the security reviewers, the standards reviewer and the scorer always start a fresh session.
  - **Builders:** only a builder retry resumes its own session.
- **Two models:** security and plan review run Claude and Codex in parallel, as in 1.x.

## D8. Guards carried over

- **Kept as is:**
  - `test-integrity.sh` (scope, protected paths, add-only tests)
  - the gate's candidate-versus-base suite comparison
  - holdout digest matching
  - `scrub.sh`
  - deadlines and process-group kill
  - heavy lock
  - leases
  - worktree sweep
- **Hooks:** `guard-scenarios.py` keeps its denies. The executor ships them in every step profile.
- **Verifier identity:** today the guard trusts the subagent type. In 2.0 the executor sets `FACTORY_ROLE=verifier` and a per-run token on that child process only. The guard checks both, and agents cannot set them for themselves.
- **Open check, first task of M1:** prove in a scratch repo that `PreToolUse` hooks deny in `claude -p` with a profile. If they do not, holdouts move to a directory only the verifier's profile can read.
- **The Stop hook park dialog** is retired with the in-session coordinator (see D9).

## D9. Owner surfaces

- **Questions:** a step that needs the owner ends in `blocked` or `park`. Its comment on the issue holds the question, the options, the recommendation and the reason, under the 1.7.0 decision-sheet rules.
  - **Answer:** the owner replies on the issue with `factory answer <issue> D1=a`.
  - **Resume:** `factory resume <issue>` re-runs the eval and goes on.
- **Status:** `factory status` and the band, board and lead read the run record and the tracker. The band's `❗` means exactly "an issue labelled `factory:blocked` or `factory:parked`".
- **Viewer:** `factory ui`, a static HTML timeline from `events.jsonl` and the agent logs, served on 127.0.0.1. It follows sous's run viewer.
- **`factory watch` (optional):** picks up `factory:ready` issues, one heavy job at a time. Off by default.

## D10. What happens to 1.x code

- **Kept as step modules:** gate suites and `check_one`, `test-integrity.sh`, `check-plan.py`, `discover-tests.py`, `spec-patch.py`, integrate compare-and-swap, release-merge, `goal-brief.py` (as the builder brief), `factory-patterns.py`, retro inputs, and all agent prompts.
- **Replaced by the executor:**
  - `cmd_done` and its NEXT derivation, `runnable` ordering, `budget()` and `item_class`
  - settle and carry logic
  - `parked()` dialog text and the `done-next.json` memo
  - the kickoff and `/goal` brief
  - every section 6 prose rule:
    - **Resume router:** `factory resume`.
    - **Station order, the hardener send-back, standards gap rounds and UX passes:** `milestone.yaml`.
    - **Bug versus gap:** verifier outcome.
    - **Decide-or-open:** a step outcome plus a `decide` record.
    - **Security rounds:** `maxVisits`.
    - **Fix tasks:** the `builder-fix` step.
    - **Delta apply:** a `delta-apply` script step in `release.yaml`.
    - **Release:** `release.yaml`.
    - **Progress log:** events.
    - **Preflight:** the `preflight` step.
    - **Park:** D9.
- **Deleted:**
  - the ledger types that only existed for prose routing (`retry`, `carry`, `escalate`, `reoption`, `widen` as a log line)
  - `sync-scripts.py` self-refresh (the engine is a versioned package, D11)
  - the Stop hook

## D11. Packaging and versions

- **2.0.0 is a major release:** the plan, ledger and run format change. Runs started on 1.x finish on 1.x. The 1.x plugin stays installable as `factory@1` until no run uses it.
- **Engine:** a Python package `factory-engine`, run with `uv tool run`. It is pinned per project in `.factory/factory.yaml` (`engine: 2.0.x`).
- **Plugin:** keeps the interactive skills (`/factory:plan`, `/factory:status`, `/factory:improve`), the agents' prompts and the hooks. The engine reads prompts from its own package, so a plugin update never changes a running run's steps.
- **Patch fixes:** a 2.0.x patch applies to running runs on their next step, because steps are resolved when they are visited. A flow change (minor) applies only to runs started after it. That replaces "scripts self-refresh" with an explicit rule.

## Rules this supersedes (owner confirms each)

1. **Goals run interactive:** steps after GO run headless. The run stays visible through the tracker, `factory status` and `factory ui`.
2. **Factory scripts self-refresh into every run checkout:** replaced by the engine pin plus the patch rule (D11).
3. **Factory fixes reach live runs with no plan revision:** kept for patches, not for flow changes (D11).
4. **Decide or park, with the end-of-goal dialog in the run chat:** decide-by-default stays. The dialog becomes a `blocked`/`park` comment on the issue (D9).
5. **No foreman, queue or status page unless asked:** `factory watch` exists but is off by default. Confirm or drop it.

## Owner decisions still open

1. **Mid-run questions:**
   - a. a comment on the issue plus `factory answer` (recommended: it matches headless runs)
   - b. keep a batched decision sheet in a session
2. **Packaging:**
   - a. engine as a `uv tool` package, plus the plugin for the interactive phase (recommended)
   - b. everything inside the plugin
3. **Default tracker for a new project:**
   - a. beans (recommended: local files, no account, etags)
   - b. GitHub issues
   - c. beads
   - d. Linear
4. **Lead session and board:**
   - a. drop the lead and keep the board, reading the run record (recommended)
   - b. keep both

## Milestones (in order)

1. **M1 Executor core.**
   - The hook check from D8 comes first.
   - Flow and step schema, validator (reachable, targets exist, every outcome routed, caps present, inputs match), `factory graph` (Mermaid).
   - The executor, the run record, and walk tests with a scripted fake agent.
2. **M2 Agents and guards.**
   - `claude` and `codex` agent kinds with per-step permission profiles and the verifier identity.
   - The guards from D8 ported, with their 1.x tests passing against the new entry points.
3. **M3 Tracker port.** The contract suite and the fake, then the GitHub, beads, beans and Linear adapters.
4. **M4 Milestone and release flows.**
   - The gate, hardener, verifier, security, UX, integrate, delta-apply and release steps as modules over the kept 1.x code.
   - A shadow test feeds recorded 1.x ledgers to the new flows and checks that they pick the same next station as `cmd_done`.
5. **M5 Interactive plan skill.** `/factory:plan` ends in GO and writes to the tracker.
6. **M6 Owner surfaces.** `factory status`, band, board, `factory answer`, `factory resume`, `factory ui`.
7. **M7 Shadow run.** One small real change runs on 2.0 next to a 1.x run of the same kind. Compare skipped stations, asks, wall time and result.
8. **M8 Cutover.** New runs start on 2.0. 1.x stays for runs already going. Release notes and the README cover both.

## Verification

- **Walk tests:** every shipped flow is walked with scripted outcomes, including the cap and loop-guard exits.
- **Contract suite:** green on the fake and on each adapter that has its CLI or key.
- **Shadow test:** the M4 test reproduces 1.x station choices on recorded ledgers, or each difference is listed as intended.
- **Shadow run:** the M7 run reaches `done` with no station skipped and every ask on the issue.
- **Guards:** the hidden-holdout guard is proven in headless mode before M2 ends.

## Not changing

- **Kept from 1.x:** spec-anchored intent and delta, hidden holdouts, an independent verifier, the gate's candidate-versus-base comparison, add-only tests, one approval before build, the owner merges the release PR, strict semver.

## Owner decisions (2026-12-11)

- **Approved:** build M1 to M8 in order. The superseded rules 1 to 5 are accepted.
- **Mid-run questions:** a comment on the issue plus `factory answer` (1a).
- **Packaging:** the engine is a `uv tool` package, plus the plugin for the interactive phase (2a).
- **Default tracker:** Linear (3d), changed from GitHub issues on 2026-12-11.
  - **Without a key:** if `LINEAR_API_KEY` is missing, `factory init` and `factory validate` say so and print the one-line fix. They never fall back to another tracker silently.
  - **Build order:** the Linear adapter is built first in M3, before the others.
- **Lead and board:** drop the lead session and keep the board, which reads the run record. `factory watch` is off by default.
- **Hook check (D8), done 2026-12-11:**
  - **Test:** a `PreToolUse` hook passed through `--settings` to `claude -p` denied a Bash call, and the agent saw the reason.
  - **Result:** this holds for Claude step profiles. Codex isolation is still checked in M2, as [A1-7] says.

## v1.1 amendments (Codex round 1, tagged [A1-n])

- **[A1-1] Security before the gate receipt.** Security runs when a milestone is `risky` **or** `guards`. The two reviews must be on the same candidate SHA, and only then is the gate receipt issued (D3 example).
- **[A1-2] Release-candidate order restored.** The hardener, standards reviewer, scorer and final verify run once, in the 1.x order, in `release.yaml`. Every fix commit sends the change back through the suites (D3).
- **[A1-3] Shipping policy decides the route before any push.** One `ship-policy` step reads the approved plan and routes to one of: local only, a held branch with no PR, owner handoff per milestone, or the integration branch and a release PR. `spend: none` and `hold` are checked before the first push. `integrate` is reached only when the plan has `integration`.
- **[A1-4] A moved integration tip is refreshed, not retried.** If the tip moved (compare-and-swap lost), the run goes through `refresh-from-tip`, then conflict repair if needed, then fresh suites, security and verifier receipts.
- **[A1-5] Partial delivery stays.** Outcomes are recorded per task. Budgets count per task and failure kind, as in 1.x. When a budget runs out, that task and its dependents are dropped and the run opens a requirement item. The rest is reverified and ships. A milestone parks only when nothing runnable is left. `open-item` is an exit that records an item and goes on.
- **[A1-6] Reports are checked against the request.** The verifier result must name the revision it tested, the holdout digest and every expected requirement id. Each PASS is matched to that requirement's input hash and the candidate SHA. A missing requirement fails the report. Delta apply needs fresh full coverage.
- **[A1-7] Holdouts are hidden from builders by the filesystem, not only by hooks.**
  - **Mounting:** holdouts are copied into a per-visit directory that only the verifier step gets. It is deleted after the visit.
  - **Logs:** verifier logs go to a directory builders' profiles cannot read.
  - **Codex:** runs builders in its sandbox with that directory outside the writable and readable roots.
  - **Check:** M2 tests both providers' builder profiles against the holdout path.
- **[A1-8] Overrides cannot weaken gates.** The merged flow and the step code digests are frozen at GO and recorded in the run record. `integrate` and the handoff check mandatory receipts themselves (gate, security when required, verify, integrity), whatever the flow says. The validator rejects an override that removes a mandatory step.
- **[A1-9] Answers are bound to an item.**
  - **Format:** an answer names the stable item id and the options digest (`factory answer <issue> <item-id>=a --rev <digest>`), as 1.7.0 does. It is applied atomically, and the first valid answer wins.
  - **Who may answer:**
    - **GitHub and Linear:** the comment author must be the configured owner.
    - **beans and beads:** only the local `factory answer` CLI is accepted, never body text.
- **[A1-10] Live waits are not loops.** A pending detached job records its job id and deadline. Polls of a live job are exempt from the loop guard, and other runnable tasks are dispatched meanwhile.
- **[A1-11] Parity is checked on traces, not ledgers alone.** The M4 shadow test captures git refs, live jobs, PR state and the stations 1.x actually ran, from the transcripts of real runs. It includes a parked partial delivery and a moved integration tip.
- **[A1-12] YAML key.** Routes use `next:`. M1 parses every published example in its tests.

## D12. Architecture and ADRs (owner, 2026-12-11)

- **`ARCHITECTURE.md` required at GO.**
  - **Where:** the repo root or `docs/ARCHITECTURE.md`.
  - **Missing file:** `factory go` refuses without it and prints the fix. `/factory:plan` drafts it from `design.md` and the architect review, and the owner approves it with the plan.
- **Kept current before release.**
  - **Step:** `release.yaml` runs an `architecture-check` step after standards. A fresh, read-only architect compares base..candidate with `ARCHITECTURE.md`.
  - **Outcomes:** `current`, `stale` (names the sections) or `adr-missing` (names the decisions).
  - **On `stale` or `adr-missing`:** a builder visit (`fix-architecture`) may edit only `ARCHITECTURE.md` and `docs/adr/**`, then the check reruns.
  - **Budget:** 2 visits, then `open-item`.
- **An ADR for every architecture decision.**
  - **Format:** each decision in `design.md` marked as architecture writes `docs/adr/NNNN-<slug>.md` in the planning phase, with context, decision, alternatives, consequences and status.
  - **Superseded ADRs:** they stay, marked superseded.
  - **Plan key:** the plan lists the ADR files it adds under `adrs`.
  - **Gate check:** a deterministic gate check fails when a listed ADR is missing or has an empty section. The architecture check reports a decision in the diff with no ADR as `adr-missing`.

## Review record

- **Inputs:** a Claude and a Codex analysis of sous (2026-12-10), and an inventory of 1.x stations and the places where the model routes.
- **Codex review:** one round (gpt-6.2-astra), 10 High, 1 Medium, 1 Low, all folded in as v1.1 [A1-1..12].
