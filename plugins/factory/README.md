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

2. **`factory init`** in the project writes `.factory/factory.yaml` (the tracker block, Linear by default with a `team:` placeholder, the roles block, `engine: 2.0.x`) and prints the fix for each missing prerequisite, such as `LINEAR_API_KEY`. It never falls back to another tracker.
3. **`/factory:run <slug> [intent]`** takes a change to an approved, committed plan and ends with `factory go changes/<slug> --approved <sha>`. From a ticket it starts with `factory plan --issue <file or url> --slug <slug>`; from a hand-written change folder it goes straight to the plan check and the approval. GO re-checks the plan, freezes the flow and step digests into the run record, writes one issue plus one child per milestone to the tracker, labels the issue `factory:ready` and prints the run command. A rerun creates nothing twice.
4. **`factory run <issue>`** starts the headless run. GO never starts it.
5. **Continue** with `/factory:run <slug>`: it reads `factory status`, asks the open questions as dialogs, records them with `factory answer ITEM=OPTION --rev <digest>` and goes on with `factory resume <issue>`.

The engine's commands: `factory init | go | adopt | plan | run | status | answer | resume | ui | watch | metrics | improve`.

## Adopting a run from an earlier major

`factory adopt <slug> --approved <sha> [--dry-run]` takes a run an earlier version left in flight (the approved plan and the ledger at `refs/factory/<slug>/ledger`) onto the engine: it runs the plan check at the approved commit, writes the run record and the issues, closes the issue of every milestone already merged, and records each open ledger item for `factory answer`. Unbuilt tasks get the `rules` step. `--dry-run` writes nothing.

## Plan keys

The engine reads the `json factory` block of `plan.md`; every key is in `skills/run/references/plan-standard.md`, including the keys 2.0 adds (`uxCommands`, `hardenerCommands`, `releaseBranch`, `adrs`, a milestone's `ui`, a task's `rules`).

## Agents

`architect` reviews a design note before the plan is written. The engine has its own agents for build, verify, review and scoring, with their prompts under `engine/factory-engine/src/factory_engine/steps/`.
