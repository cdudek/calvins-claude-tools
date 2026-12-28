---
name: run
description: Runs a change through Factory 2.0 from where it stands. A ticket or an idea becomes an approved, committed plan (grill and glossary, intent, delta, hidden holdout scenarios, design note, plan, plan check, one approval for a high-tier plan, none below it), then `factory go` writes the issues and the engine runs headless. A change that already has a run continues: status, the owner's open questions as dialogs, answers, resume. Use when the user says "/factory:run", "factory run", "run the factory on", "spec this with the factory", or starts or continues a change on a repo that has `.factory/factory.yaml` with an `engine:` pin. Skip for ordinary feature work that does not name the factory.
user_invocable: true
---

# factory run

`/factory:run <slug> [intent]`. The visible half of Factory 2.0: you and the owner turn an idea into a plan the owner approves once, or you pick a change up where its run stands. `factory go` then checks the plan, freezes the flows, writes one issue per milestone to the tracker and prints `factory run <issue>`. **You never start the run, never write `/goal` or a kickoff, and never start a lead session:** the engine runs headless after GO.

The slug starts with the date: `2026-12-11-saved-searches`. If an argument is missing, ask once.

## Where the change stands
Look first, then pick the path:
- **No `changes/<slug>/plan.md`, and a ticket** (an issue file or an issue URL): `factory plan --issue <file or url> --slug <slug>` drafts the folder on a `plan/<slug>` branch and then, for a plan below the high tier, records `approved by tier (light): the PR is the approval` in plan.md and goes straight to `factory go`; a high-tier plan stops and prints the `factory go` line for the owner's approval (station 9).
- **No `changes/<slug>/plan.md`, no ticket:** stations 1 to 10 below.
- **A hand-written change folder** (`plan.md` committed by the owner): station 7 (plan check), then 8 to 10.
- **A run record exists** (`factory status` lists the slug): `factory status <slug>`, then by state. `ready`: `factory go` already started it, or says why not (a failing preflight: fix that, run `factory go` again); never hand the owner a `factory run` command. `running`: say so, with the log `.factory/logs/run-<issue>.log`. `parked` with a reason that starts `environment:` (or `tracker:`): no question exists; tell the owner the printed fix, then run `factory resume <issue> --detach`, with no answer. `parked` or `needs answer`: read the open questions from `factory status <slug> --json`, ask each as an `AskUserQuestion` dialog (self-contained, options with consequences, the recommended one first), record each with `factory answer <issue> ITEM=OPTION --rev <digest>`, then run `factory resume <issue> --detach`. A run shown `interrupted` has no engine process: run the command it names, with `--detach`. `done`: say so. A plan that changed after approval needs a new change folder; the engine refuses it. A run the owner drops: `factory end <issue> --reason "<why>"` stops it and everything it started, keeps its branches and every folder with something not committed, and takes it off the active list. The engine removes the folders of merged milestones and finished runs itself; `factory clean` lists what older runs left and how big it is, `factory clean --apply` removes it; never kill the process by hand.
- **A run an earlier version left in flight** (a ledger at `refs/factory/<slug>/ledger`, no run record): `factory adopt <slug> --approved <sha> --dry-run` first, and report it; `factory adopt` without `--dry-run` once the owner agrees.

## Prerequisites
| Need | Check | Fix |
|---|---|---|
| The engine | `command -v factory` | `uv tool install "<path or git url>#subdirectory=engine/factory-engine"` (plugin README, "Factory 2.0 (engine)") |
| Project settings | `.factory/factory.yaml` has `tracker:` and `engine:` | `factory init` writes it and prints the fix for each missing prerequisite |
| Tracker access | Linear default: `LINEAR_API_KEY` is set | the one-line fix `factory init` prints; never fall back to another tracker |

Run `factory init` first when `.factory/factory.yaml` is missing; stop and tell the owner the missing fix when it exits non-zero.

## Stations (in order; the detail lives in `references/`)
1. **Intake.** Run `factory worktype --issue <file or url>` first: it prints the work type (bug, feature, project, migration), the path and the design parts the issue calls for, from the issue's words; override a wrong type with `--type`. A bug gets a repro test first and no plan (code runs the new test on the base commit: it must fail there); a small feature goes the light path (the PR with its proof is the approval); a project or a migration (changing or moving data that already exists: rename or drop, backfill, expand/contract) is heavy, and a migration is never auto-merged. Then size the change, check the merge gate and the fast commands, set `integration` where Actions minutes cost money, ask once about UX checks and where the owner approves. `references/intake.md`.
2. **Grill and glossary.** Rounds of at most 5 numbered questions, each with a recommended answer, until nothing is open. A choice is an open question only when the readings differ in observable behaviour or it is expensive to reverse; everything else is a recorded assumption (`## Assumptions` in `intent.md`). Subagents look up facts. Write `changes/<slug>/glossary.md`. `references/grilling.md`.
3. **Intent and delta.** `intent.md`, then `delta.md` with journeys; every requirement cites an outcome. `references/intent-template.md`, `references/spec-standard.md`.
4. **Hidden holdouts.** A separate agent that never sees builder output drafts 3 to 10 scenarios (one for a bug) into the holdout store outside the repo, never committed. `references/spec-standard.md`, "Holdout scenarios".
5. **Technical design** (when `factory worktype` lists design parts; it never makes a change heavy and adds no approval): the factory decides it and records it. `data` writes `data-model.md` (ERD as a Mermaid `erDiagram`, a migration plan with the rollback of every step), `ux` writes `ux.md` (a `## States` table `| Screen | State | Shown when | Copy | Covers |` and a `## Screen spec` with the exact copy), `architecture` updates `ARCHITECTURE.md` and writes an ADR. Each document ends in a `## Decision` (chose X over Y because Z). On the light path `factory plan` runs this before the build, commits it into the change folder and the PR's Decision record shows it; the PR with proof is the approval. On a heavy plan the owner sees it with the plan. The tool comes from `design: {tool: builtin | impeccable | claude-design}` in `.factory/factory.yaml` (builtin when absent; a missing tool falls back to builtin and the log says so); `claude-design` only works at an interactive heavy plan: take `ux.md` there and write its result back before the approval. Every state in `ux.md` feeds the hidden tests and the builder's proof.
   **Design note** (medium and large changes). `design.md` from `references/design-template.md`, grounded in the real code. Nobody reviews it: the plan check reads its structure and the PR is the review. Each architecture decision in `design.md` writes its ADR under `docs/adr/` now (station 6a).
6. **Plan.** Copy `references/plan-template.md` (or `plan-small-template.md`) to `changes/<slug>/plan.md`. Every key is in `references/plan-standard.md`; the keys the 2.0 steps add are below.
6a. **ARCHITECTURE.md and ADRs.** `factory go` refuses a repo without `ARCHITECTURE.md` (root or `docs/`). When it is missing, draft it from `design.md` (from the code when the change is small and has no design note); when it exists, update what this change makes untrue. Write one `docs/adr/NNNN-<slug>.md` per architecture decision (4-digit repo numbering, frontmatter and the decision-record headings the gate checks), list them under `adrs`, and keep superseded ADRs, marked as such. How, with the ADR template: `references/architecture.md`.
6b. **Order.** Write which milestone starts when and why (`needs`), commit the plan folder, run `factory check changes/<slug>`, then read the waves of its `PLAN ORDER` line aloud against what the owner said comes first. A wave that contradicts their words is a plan error even when the check passes. `references/plan-standard.md`, "Start order".
7. **Plan check.** `factory check changes/<slug>` runs it on the committed plan and writes nothing; `factory go` runs it again at the approved commit and refuses on any `PLAN FAIL`; settle every `PLAN NOTE` first and run every `preflight` command now. Then run `factory check changes/<slug> --ready`: it runs GO's readiness on the approved commit (every configured check, the app start, the base against its remote, node, free disk, the tracker) and prints every problem at once. Every check that is red on the base is fixed first on the base, or listed under `knownRed` with its reason. It also names a tracker with no `owner:`, a task path the repo's deny rules refuse, and the model each task alias resolves to; the plan check fails an app-wide requirement no milestone owns. Do not ask for approval while it prints a problem.
8. **No plan review.** No agent reviews the intent, delta, design note or plan (owner decision 2026-12-13); the plan check and the owner's approval are the whole review.
9. **Approval, in this session** (a high-tier plan only: a plan below it is approved by its tier and goes to GO; `factory check --ready` is green first). Intent, delta, design note, plan, boards, `ARCHITECTURE.md` and the new ADRs, together, with `references/approval-brief.md` (plannotator when the plan's `approval` says so, chat otherwise). Annotations go into the files and the round repeats.
10. **GO.** Run `factory check changes/<slug> --ready` once more on the commit you are about to approve. Commit `changes/<slug>/`, `ARCHITECTURE.md` and `docs/adr/` (the holdouts stay outside the repo), then take the approved commit:

```bash
git rev-parse HEAD
factory go changes/<slug> --approved <the approved sha>
```

`factory go` refuses without `ARCHITECTURE.md` in the approved commit, re-runs the plan check on it (every milestone must have tasks: `PLAN-NEXT` blocks GO), validates the merged flows, runs the same readiness before it writes anything (a refusal leaves no run record and no issue: fix the base or the plan and run `factory go` again with the same approval), records the flow and step digests in the run record, creates one issue plus one child per milestone (blockers from the plan's `needs`) labelled `factory:ready` (`factory:queued` with `--no-start`: Todo, never started by the watcher), then starts the run detached (`--no-start` skips that) and prints `started <issue>, log <path>`. A rerun creates nothing twice and never starts a run twice. A failing check, a failing preflight or a missing tracker key stops it with one line; fix that and run `factory go` again. Last thing you say: the run started (or the one-line reason it did not), the log path, that a `factory:ready` label on an issue starts a run too, and that questions are answered with `/factory:answer`. No command for the owner to run. Detail and failure messages: `references/go.md`.

## Plan keys the 2.0 steps read
The `json factory` block is the plan. These keys are optional and checked by the plan check; `factory go` derives the rest of the engine's plan from the block.
- `uxCommands` (list of strings): commands the UX verifier runs on a UI milestone. Default none.
- `hardenerCommands` (list of strings): commands the hardener runs on the release candidate (mutation testing). Default none.
- `adrs` (list of `docs/adr/NNNN-<slug>.md` paths): the ADR files this change adds. The gate fails when a listed file is missing or has an empty Context, Decision, Alternatives, Consequences or Status section. Default none.
- `releaseBranch` (string): the release PR's branch. Default `release/<slug>`.
- A milestone's `ui` (bool): turns on the UX verifier for that milestone. Default: true for the `components`, `layouts` and `screens` layers.
- Derived at GO, never written by hand: `securityRounds` (the largest milestone value, default 1), `gapRounds` (the largest, default 3), `shipping` (`base`, `integration`, `hold`, `spend`, `merge`, `releaseBranch`), and the milestone dependencies (a task's `needs` makes its milestone depend on the milestone that owns the needed task).

## Rules
- **Approval stays here.** The engine never asks for it and never changes an approved plan. A different approval after GO needs a new change folder.
- **The approval SHA is the approved commit** (not the progress-entry commit after it). The run record and the issue body carry it.
- **Public repo.** No employer, client or private names in files that get committed.
- **Questions to the owner** are `AskUserQuestion` dialogs: self-contained, options with consequences, the recommended one first.
