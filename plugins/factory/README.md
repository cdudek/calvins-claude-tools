# factory

A lit software factory for one owner: spec-anchored specs and layered plans, builds run as a Claude Code `/goal`, independent verifiers, and platform-gated merges. Start with `/factory:run <slug> <intent>`; resume with `/factory:run <slug>`. How a run works is in `skills/run/SKILL.md` and its `references/`.

## Versioning

Strict semver, one release per batch of changes.

- **Patch (`x.y.Z`):** a fix. A run that is already going keeps going on the new scripts, and nothing the owner sees changes except that the fault is gone.
- **Minor (`x.Y.0`):** a capability the owner notices: a new command, a new line in the output, a new kind of record or notice, a new optional channel.
- **Major (`X.0.0`):** a ledger or plan format a running run cannot read. A run started on an older major finishes on it; a new run starts on the new one.

The plugin's version lives in one place, its manifest (`.claude-plugin/plugin.json`). A change that touches the plugin ships as one release with the version bump in the same pull request; never one release per commit.

## Waiting, faults and notices (1.0.0)

- `done` never ends the goal because something is awaited: it prints `NEXT: WAIT <what> (re-check in N min)` and waits for the producer itself on the next call. The goal ends only when nothing can move and only closed-list questions remain.
- A step that does not advance is retried once after a fresh fetch, then filed as a factory fault and left out for 30 minutes; the run goes on with everything else.
- A wait over 5 minutes, a park and a filed fault each print one `NOTICE <line>`. The coordinator shows it in the chat and sends it with the PushNotification tool when it has one.

## Lead session (1.4.0)

`/factory:lead` makes one session the lead for every run on the machine. Runs ask it for facts and send it their owner decisions with SendMessage; it answers facts itself, batches the decisions of all runs into one dialog, replies with each run's `D1=b,...` answer string and flags a run that is gone or idle for 2 hours. `factory-host.py lead` tells a run whether a lead is alive (`$FACTORY_HOME/lead.json` plus `claude agents --json`); with none, a park opens its own dialog exactly as before. `factory-host.py card` also mirrors a run's state (started, building, parked, shipped) onto the host app's workspace card when the host exports one; it does nothing elsewhere.

## Deterministic checks first (1.6.0)

- **Checks in the plan:** an optional `checks` key holds a complexity limit (cyclomatic 10, or CRAP 6) and a list of dependency rules, written by the design step and reviewed by the architect. Each runs as a gate suite; a threshold only goes down. `references/checks.md`.
- **Hardener:** at milestone close, before the verifier, mutation testing on the changed files (Stryker, mutmut, pitest). Round 1 survivors go back to the builder once as a test-gap list; round 2 is recorded only. `task-step.py hardener`, `references/hardener.md`.
- **Standards reviewer:** judges only what the checks cannot, and lists a `could-be-a-check` line for any standard a tool could enforce.
- **Glossary:** the grill writes `changes/<slug>/glossary.md` (term, meaning, code name, words to avoid); the plan, builders, verifier and standards reviewer read it.
- **Worktree cleanup:** merged, dropped and superseded task worktrees, finished milestone worktrees and plan revision worktrees are removed (branches stay) by `task-step.py clean <slug>`, which also runs at each milestone start and at the run's end; new worktrees copy ignored build output copy-on-write when worktrunk is installed.
- **Run stats:** `factory-status.py --stats` (and `stats` in `--json`) shows first-pass acceptance, owner questions per milestone and time per milestone, from the ledger.

## Wizards, retro and seams (1.5.0)

- **Owner steps as a script:** an `owner-action` or `credential` item made of human-only steps gets `changes/<slug>/wizards/<item-id>.sh`, written from the `wizard.sh` template and attached with `task-step.py open ... --wizard <path>`. The owner runs `bash <path>`; secrets are typed hidden and never reach the chat or a log.
- **Retro:** after `DONE SHIPPED` or `DONE PARKED` a fresh agent reads the run's transcripts and ledger (`retro-inputs.py`) and writes `changes/<slug>/retro.md`: proposed environment changes with evidence, most severe first, factory defects under their own heading. No new owner stop.
- **Test seams:** a milestone's optional `seams` names the interfaces its tests drive. The approval brief lists them, builders test only there, and the new `factory:standards-reviewer` agent reviews the diff against the repo's documented standards (a separate report after the verifier; smells are Nits).

## Readable decision sheets (1.7.0)

- **Identity first:** the sheet is titled `[Project] — [Release or feature] — Decisions needed` and opens with project, repository, change and milestone names, sheet path and revision, session and worktree, and a Berlin weekday date and 12-hour time with CET or CEST. A fact the plan does not record prints `unknown`; the end message opens with the same line (`FOR ...`).
- **Sections in one order:** Context and status, How to answer, Decisions needed, Your actions, Agent work remaining, External dependencies, Deferred work, Previous decisions and standing rules. Empty sections are left out and counts are named, never zero.
- **Answerable questions:** a question of at most 15 words, two or three real options, one `(recommended)` with its reason or a stated reason for none. An item with no real option is never asked: an owner-only act goes to Your actions, the rest to Agent work remaining. `open` takes `--question` and `--norec`.
- **Answers bound to a revision:** `answers --choose D1=a --rev <digest>` (or `--choose <item-id>=a`) refuses an answer made against an older sheet and names the changed decision. Approving the sheet accepts only options marked `(recommended)`. The reply says what was accepted, what is next and what remains.
- **Standing rules:** `decide --standing` lists a rule under Previous decisions and standing rules.
- **Same style elsewhere:** the board's "Data as of" is Berlin time, the kickoff, goal briefing and retro ask first and open with the identity. Rules: `skills/run/references/decision-sheet.md`.
- **Gate fixes:** the add-only check no longer counts `}, property);` closing `evaluate(fn, arg)` as a timeout, and a `testChanges` entry for `<top of file>` with `remove: true` lets a dead top-level helper go.

## Run scores and self-improvement (1.8.0)

- **Run scores:** after the verifier and the standards report, the read-only `factory:run-scorer` agent (Sonnet, effort medium) scores each finished milestone against the catalogue in `skills/run/references/scorers.md` (`redundant-test`, `test-weakened`, `owner-decides-park`, `question-not-self-contained`, `factory-defect-as-owner-ask`, `scope-creep`, `gate-workaround`, `rework-round`). `task-step.py score` records one `score` ledger record per hit, or `none` for a clean milestone. Best effort: a scorer failure never blocks or parks a milestone. `factory-status.py --stats` adds `scores <id> xN`.
- **Aggregator:** `skills/run/scripts/factory-patterns.py` counts hits and tagged retro findings by scorer id across every run it finds (`--roots`, `--repo`). A pattern with 3 or more hits in 2 or more runs is a candidate with a draft proposal (likely file, proposed change); below that it is `watching`. Output hides repo names, run slugs, file paths and secrets.
- **End message:** `done` prints `IMPROVE <scorer> seen <n> times in <r> runs` for the top candidates when a run ends.
- **`/factory:improve`:** runs the aggregator in the plugin repo, fixes the top candidates on a branch (a failing test first for a script fix) and opens one PR per batch with the counts. These PRs are never auto-merged.

## A band line you can read (1.8.1)

- **Band line:** `factory-status.py --line` now prints one short segment per change, with the project: `acme-web M4a 10/27 · T2/6 · 38m`, `acme-web M3 · ❗ Approve the visual review? · 14m`, `acme-web M4a 10/27 · T2/6 · ❗ 6 asks · 7d`, `acme-web · M4 parked`. Changes with an owner ask (❗) come first.
- **Need fields:** each need carries `short` (the ask in at most 32 characters, from the item's `question` when it has one) and `agent` (factory work such as a suite timeout, shown as `fixing: <short>` without a ❗, never as an owner ask).

## Faster runs, less disk (1.9.0)

- **One machine-wide heavy lock:** `lock: true` suites and every full gate suite take one `flock` at `~/.cache/factory/heavy.lock`, whichever session runs them. A queued job returns `PENDING` at once and says `queued behind <suite> in <repo>`; its 900 s limit starts when it holds the lock. Admission pauses while macOS memory pressure is critical. The `heavy` PATH tool is no longer used.
- **No wait loops:** the guard hook denies a Bash command that wraps `task-step.py` in `for`, `while`, `until` or `sleep`; it waits itself.
- **Narrow hand-back tests:** `finish` runs the task's own tests and each changed source's nearby tests through `tests.unit`, and `related` only for sources with no test. A plan with only `vitest related ... {files}` or `jest --findRelatedTests {files}` gets its file runner derived, with no plan revision. The gate still runs the full suites.
- **Verifier scope:** a milestone close checks that milestone's requirements and holdouts plus two neighbouring flows; earlier milestones' holdouts run only at the final verify of the release candidate.
- **Release-candidate stations:** the hardener, standards reviewer and run scorer run once on the release candidate, not at every milestone close.
- **Cleanup sooner:** `finish` and `integrate` sweep finished worktrees; a milestone worktree goes once `integrate` merged it, a plan worktree once a newer revision is decided. Worktrees in use by a live job or another session's lease stay.
- **Shared dependencies (opt-in):** `"cloneDeps": true` in the plan clones the main checkout's verified `node_modules` copy-on-write into new worktrees; setup still runs with `FACTORY_DEPS_CLONED` set.
- **Timings:** each job and step writes enqueue, start and end to `.factory/state/timings.jsonl`, outside the ledger.
- **Band line:** owner to-dos due before the release PR, standing hold rules and old questions of a shipped change no longer show as ❗ asks.

## Factory 2.0 (engine), pre-release 2.0.0-rc.2

Factory 2.0 splits the work in two. The visible half is the `/factory:plan` skill in this plugin: grill, intent, delta, hidden holdouts, design, plan, approval, then GO. The headless half is the `factory` engine, a Python package that runs the flows from `engine/factory-engine/` after GO. `/factory:run` is unchanged and finishes every run that started on 1.x.

1. **Install the engine** once per machine, from a checkout or a git URL:

```bash
uv tool install "<path or git url>#subdirectory=engine/factory-engine"
```

2. **`factory init`** in the project writes `.factory/factory.yaml` (the tracker block, Linear by default with a `team:` placeholder, the roles block, `engine: 2.0.x`) and prints the fix for each missing prerequisite, such as `LINEAR_API_KEY`. It never falls back to another tracker.
3. **`/factory:plan <slug> [intent]`** takes the change to an approved, committed plan and ends with `factory go changes/<slug> --approved <sha>`. GO re-checks the plan, freezes the flow and step digests into the run record, writes one issue plus one child per milestone to the tracker, labels the issue `factory:ready` and prints the run command. A rerun creates nothing twice.
4. **`factory run <issue>`** starts the headless run. GO never starts it.

New optional plan keys for the engine (`uxCommands`, `hardenerCommands`, `releaseBranch`, a milestone's `ui`) are in `skills/run/references/plan-standard.md`. Not in 2.0: `/goal`, the kickoff and the lead session.
