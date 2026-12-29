# factory

A lit software factory for one owner: spec-anchored specs and layered plans, independent verifiers, and platform-gated merges. Two halves. The visible half is the `/factory:run` skill in this plugin: grill, intent, delta, hidden holdouts, design, plan, approval, then GO. The headless half is the `factory` engine, a Python package in `engine/factory-engine/` that runs the flows after GO. How the skill works is in `skills/run/SKILL.md` and its `references/`.

## Versioning

Strict semver, one release per batch of changes.

- **Patch (`x.y.Z`):** a fix. Nothing the owner sees changes except that the fault is gone.
- **Minor (`x.Y.0`):** a capability the owner notices: a new command, a new line in the output, a new kind of record or notice.
- **Major (`X.0.0`):** a ledger, plan or run-record format a running run cannot read. 2.0.0 is the engine release: runs an earlier major left in flight move over with `factory adopt`.

The plugin's version lives in its manifest and the engine's in `engine/factory-engine/pyproject.toml`; they move together. A change that touches either ships as one release with the bump in the same pull request.

## Using it

1. **Install the engine** once per machine, from a checkout or a git URL:

```bash
uv tool install "<path or git url>#subdirectory=engine/factory-engine"
```

2. **`factory init`** in the project writes `.factory/factory.yaml` (the tracker block, Linear by default with a `team:` placeholder, the roles block, `engine: 2.x`) and prints the fix for each missing prerequisite, such as `LINEAR_API_KEY`. It never falls back to another tracker.
   `init`, `plan` and `go` also check that the repo has CI and a protected default branch (`ci:` lines, never a refusal). With no workflow on the default branch the engine opens its own small PR (not a task of the change: `.github/*` is a high-tier path and never auto-merges) with `.github/workflows/ci.yml`, built from `.factory/factory.yaml` `checks:`, package scripts, `Cargo.toml` and `pyproject.toml` (jobs `pr-title`, `format`, `lint`, `unit`, `build`, `e2e-smoke`, chained with `needs`, Ubuntu only) and a tag-only `.releaserc.json` (semantic-release, no commit back). After CI has run once on the default branch the next `plan` or `go` creates the ruleset (PR required, squash only, the CI jobs required, no deletion, no force-push), falls back to classic branch protection, and reports it when both are refused.
   **Local CI:** `ci: local` in `.factory/factory.yaml` (command `scripts/ci-local --ci`, the checks the Actions jobs ran), `ci: {local: "<command>"}`, or GitHub Actions turned off on the repo means CI runs on this machine. `init`, `plan` and `go` then set up no workflow, ruleset or auto-merge. `release-pr` ignores the PR's check rows, runs the command in the run's checkout under the machine-wide heavy lock (once per head; a candidate without the base tip syncs first), posts the result as a PR comment, merges a milestone PR with `gh pr merge --squash` and leaves a release PR open for the owner. A red run is `ci-red`, so the fix round gets its output.
3. **`/factory:run <slug> [intent]`** takes a change to an approved, committed plan and ends with `factory go changes/<slug> --approved <sha>`. The release gate runs the repo's whole e2e suite (`e2e:` in factory.yaml, a `checks:` command naming e2e or playwright, or the package script `e2e`, `test:e2e` or `playwright`) on the release candidate, and `release-pr` hands the PR over only when every check on it is green. From a ticket it starts with `factory plan --issue <file or url> --slug <slug>`; from a hand-written change folder it goes straight to the plan check and the approval. GO re-checks the plan, freezes the flow and step digests into the run record, writes one issue plus one child per milestone to the tracker, labels the issue `factory:ready` and prints the run command. A rerun creates nothing twice.
4. **`factory run <issue>`** starts the headless run. GO never starts it.
5. **Continue** with `/factory:run <slug>`: it reads `factory status`, asks the open questions as dialogs, records them with `factory answer ITEM=OPTION --rev <digest>` and goes on with `factory resume <issue>`.

The engine's commands: `factory init | go | adopt | plan | run | status | answer | resume | end | ui | watch | metrics | improve | old-runs | sweep | verify-setup | fuzz`.

## Runtime verification

The runtime verification layer, per repo: a verify skill the agents drive the real app with, a feature map of short files (one per feature), a daily upkeep and a fuzz pass per release (agent, and with `--ui` Bombadil). The default driver for web is the `agent-browser` CLI; a CLI or service repo gets tmux or HTTP driving in the skill instead.

- **`factory verify-setup [--no-pr] [--force]`** (also `factory init --verify-setup`): an Opus agent writes `.claude/skills/verify/SKILL.md` (launch, doctor, drive, evidence, cleanup, isolation) and `references/features/` (an index plus the top 3 to 5 features: Sub-features, How to get to it, Driving it, Gotchas). **The handover gate is code:** the skill and every feature file must have their sections, and the agent's own transcript must show launch, doctor, one feature driven and cleanup, in that order, with the evidence still on disk afterwards. It runs in a worktree, commits only the skill folder on a branch and opens one PR (`--no-pr` stops at the commit). The evidence is kept in `.factory/verify-evidence/`.
- **Builders and the final check use it:** the builder, the verifier and the UX verifier open only the feature file(s) of what the change touches, and the builder updates that file when its task lists it.
- **`factory sweep`** also runs `maintain-verify` (skipped when the repo has no verify skill): one read-only reader per feature in parallel, then one live drive over every feature. Outcome `clean`, `changed` (one PR, one commit, only `.claude/skills/verify/`) or `blocked` (the reason, printed and written to the sweep report). A feature broken in the app is a product gap, listed and never papered over in the docs.
- **`factory fuzz [--ref <release>] [--minutes 10]`:** one agent drives the release build through the feature map like a user for the time budget. Code accepts a regression only when its repro command is in the agent's own transcript with the failing line; each accepted one becomes an issue in the configured tracker (`.factory/fuzz/<date>-<sha>.md` holds the full report). Nothing is fixed automatically.
- **`factory fuzz --ui [--base <ref>]`:** [Bombadil](https://github.com/antithesishq/bombadil) (property-based UI testing, pinned v0.8.1) drives the **production** build like a user, headless, once per start URL within `--minutes`. The engine downloads the release binary into `~/.factory/cache/bombadil/0.8.1/` on first use and checks its sha256 on every use; no npm and no spec file in your repo. The vendored spec is Bombadil's defaults (HTTP error codes, uncaught exceptions, unhandled rejections, default actions) plus `noHorizontalOverflow`; `noConsoleErrors` is left out (dev and hydration warnings are noise). **Code decides from `bombadil trace --json`:** violations in the trace count even when the exit code was 0; exit 1, a run that did not stop, a missing trace, or exit 2 with no violation is `invalid`, never `clean` (exit code 1 on the command, no history change). It never runs per PR and never gates a merge.
  - **Start URLs and app:** `ui.fuzz.paths` in `.factory/factory.yaml`, else the pages the latest runs recorded (`<name>.ui.json` states, minus pages found absent), else `/`; at most 8. The app starts in production mode when `package.json` has `build` and `start` (dependencies are installed first when the checkout has no `node_modules`), else with the plan's `start` and `health`. One optional block overrides it: `ui: { fuzz: { paths: [/, /pricing], start: "node server.js", build: "make build" } }`.
  - **Sandcastle report:** findings are fingerprinted (property, page path without query, message with digits, hex ids, timestamps and the origin removed), so one bug seen 40 times is one item with a count. `.factory/fuzz/findings.json` keeps the history; the report `.factory/fuzz/<date>-<sha>.md` has the ref, sha, minutes and URLs, counts per bucket and severity, then one item per bug: **NEW** first, then **PRE-EXISTING**, then **FIXED** (seen before, not now), worst first (uncaught exception and HTTP 5xx high, unhandled rejection and 4xx medium, overflow low). With `--base <ref>` a bug the base ref also has is PRE-EXISTING, not NEW. Traces stay in `.factory/fuzz/<date>-<sha>/run-N.bin` (`bombadil trace <file>` replays them).
  - **Issues:** only NEW items file an issue, with a `fuzz-fingerprint: <id>` line in the body; an item whose issue is still open is never filed again. The fuzzing agent's findings go through the same path, so a weekly run does not file the same regression twice.
  - **An app property** (kept only if it fails on a planted bug): add a `.ts` spec of your own beside the generic one and pass it to `bombadil browser test`; the engine itself only ships the generic one.

**Scheduling the daily upkeep.** No scheduler is installed. Run `factory sweep --repo <path>` once a day from whatever you use, for example cron:

```
# every weekday at 06:30
30 6 * * 1-5 cd /path/to/repo && factory sweep >> .factory/sweep.log 2>&1
```

or a scheduled GitHub Actions workflow (`on: schedule` with a cron expression) that checks the repo out, authenticates the agent and runs `factory sweep`. Run `factory fuzz --ref <tag>` from the release pipeline after the build is tagged.

## The weekly learning pass

Every finished run writes a retro record into its run record (outcome, failure-mode label, seconds, fix rounds, parks), by code. There is no daily job: one pass per week, on Fridays, and only when something is new.

- **`factory weekly [--repo]`:** stops with `weekly: nothing new since <date>` when no run, sampled miss or recorded check is newer than the last report. Otherwise it runs `prune --apply`, the sweep (with the verify upkeep), `metrics` and `improve`, files the top 5 patterns as tracker issues (a pattern whose issue is still open is not filed again), proves each recorded check, writes `docs/factory-learning/weekly/<date>.md` and files one issue that points at it. It never edits code; the issues it files go through `factory plan --issue` like any change.
- **Closure check, automatic:** each closed `Add a check` or weekly-pattern issue is matched to its merged PR (`gh pr list`: `closingIssuesReferences`, or a PR body that names the issue). The repo's shared check command (`check:` in `.factory/factory.yaml`, else `scripts/ci-local --cheap`, else the newest plan's `tests.suites`) runs with that PR's test and lint-config files applied at the miss commit (must fail) and on main (must pass). A wrong side comments the output on the issue and sets it `ready` again; only a proven closure counts as learned. `factory check-added <issue> "<command>" [--file <path>]...` is an optional override that pins the command for one issue.
- **Screen (optional):** set `weekly: {screen: "<command>"}` in `.factory/factory.yaml` for a comparison you run by hand each week (for example a fixed case run a few times with the factory and once with a plain agent). `factory weekly` prints that command and writes it into the report; it never runs it. With no `weekly.screen`, nothing about a screen is printed.

**Scheduling it as an Orca automation.** Use an Orca automation, not cron, launchd or a CI schedule. Create it once, from the repo's own worktree (`--workspace` is an existing worktree, so `.factory/weekly/state.json` persists between runs; `orca worktree list` shows the selector):

```
orca automations create --name "factory weekly" --trigger weekly --day 5 --time 08:00 --missed-run-grace-minutes 10080 --provider claude --workspace <worktree-selector> --prompt "Run factory weekly --repo . and reply with the report path and the report issue link. If it prints 'nothing new', say so and stop."
```

`--day 5` is Friday (Sunday is 0), `--time` is the host's local time, and the 7-day grace window runs a missed Friday at the next start. Check it with `orca automations list` and try it with `orca automations run <automation-id>`; `orca automations runs --id <automation-id>` is the history.

Orca keeps the run history of the automation, so the line `weekly: nothing new since <date>` in it is the normal quiet week.

**Scheduling the UI fuzz.** No CI workflow and no per-PR run: a weekly Orca automation on the main branch, created the same way as the weekly pass:

```
orca automations create --name "factory fuzz" --trigger weekly --day 5 --time 07:00 --missed-run-grace-minutes 10080 --provider claude --workspace <worktree-selector> --prompt "Run factory fuzz --ui --ref main --base <last release tag> --minutes 10 and reply with the report path and any filed issue links."
```

## Adopting a run from an earlier major

`factory adopt <slug> --approved <sha> [--dry-run]` takes a run an earlier version left in flight (the approved plan and the ledger at `refs/factory/<slug>/ledger`) onto the engine: it runs the plan check at the approved commit, writes the run record and the issues, closes the issue of every milestone already merged, and records each open ledger item for `factory answer`. Unbuilt tasks get the `rules` step. `--dry-run` writes nothing. A run blocked or parked at its first step (`preflight` refused the approved commit) with nothing built is adopted again with a plan revision: the new SHA must be a descendant of the old approval, the run record is replaced, and the issues and open items are kept.

## Plan keys

The engine reads the `json factory` block of `plan.md`; every key is in `skills/run/references/plan-standard.md`, including the keys 2.0 adds (`uxCommands`, `hardenerCommands`, `releaseBranch`, `adrs`, a milestone's `ui`, a task's `rules`).

## Agents

The engine has its own agents for build, verify, review and scoring, with their prompts under `engine/factory-engine/src/factory_engine/steps/`.
