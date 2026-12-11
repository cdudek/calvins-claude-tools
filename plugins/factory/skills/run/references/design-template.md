# Design note (`design.md`)

Copy this file to `changes/<slug>/design.md` and replace the example. A medium or large change (a plan without `kind`) writes it after the delta and before the tasks are cut; a bug or small feature skips it. It is software design, not UX: the screens live in the boards.

Ground every line in the real code: read the repo first (an Explore agent), name paths that exist. A fresh `factory:architect` agent reviews the note before the plan is written (`SKILL.md`, station 2); the planner fixes what it finds in this file.

## Format `check-plan.py` reads
- The eight `## ` sections below, each filled. A section that does not apply says `none` and why.
- Under Modules and boundaries, one heading per module: `### mod-<id>: <title>` (`mod-` then lowercase words and digits). The module section holds a line `- paths:` with its path globs in backticks: `*` stays in one folder, `**` spans folders, a trailing `/` is the whole folder. A new file is in a module when a glob matches it.
- A task in the plan names its modules in the json block: `"module": "mod-api"` or `"module": ["mod-api", "mod-db"]`. Every id must be defined here, and every file the task owns must match the paths of some module. A file no module covers: widen a module's paths or add a module.
- Optional per module: `- may use:` the modules it may call. The verifier reports code that reaches a module not listed there.
- Backticked paths under Existing code reused must exist in the repo.
- Boundaries a tool can check go into the plan's `checks.dependency_rules` (a module that `may use: none` of another is a rule), next to a complexity limit: `references/checks.md`. Terms and the names used in code come from `changes/<slug>/glossary.md`.
- Approved with the plan: after the approval this file is frozen like `delta.md`. A change needs a new revision and approval.

## Modules and boundaries
### mod-ui: Saved-search components
- **Owns:** the chip and the save button, nothing that talks to the API.
- paths: `src/ui/SavedSearch*`, `src/ui/SaveButton*`, `src/app/preview/saved-search/`
- may use: none

### mod-api: Saved-search storage and endpoints
- **Owns:** the table, the create and list endpoints, the rule that a user lists only their own searches.
- paths: `db/migrations/*saved_searches*`, `src/api/saved-searches*`
- may use: none

### mod-screens: Search screen wiring
- **Owns:** the sidebar list and the save flow on the search screen.
- paths: `src/app/search/`
- may use: mod-ui, mod-api

## Interfaces and contracts
- `GET /api/saved-searches` returns `[{id, name, filters}]` for the caller only; 401 when signed out. New.
- `POST /api/saved-searches` takes `{name, filters}`, returns the row; 422 over the limit of 20. New.
- `SearchScreen` takes an optional `savedSearchId` prop. Changed: existing callers pass nothing.

## Data model and migrations
- New table `saved_searches(id, user_id, name, filters jsonb, created_at)`, one migration, forward only, no backfill.
- Rollout order: migration, then API, then screens. A revert of the screens leaves the table unused.

## Data flow
Save button, `POST /api/saved-searches`, table row. Sidebar load, `GET /api/saved-searches`, list, click, `SearchScreen` with the filters applied.

## Error handling
- API validation errors return 422 with a field name; the save button shows them inline and stays enabled.
- A removed filter in a stored search is dropped on load and the rest apply; nothing throws.

## Existing code reused
- `src/ui/Button.tsx`: the save button wraps it.
- `src/api/session.ts`: the caller's user id for the privacy rule.

## Rejected alternatives
- **Storage:** a JSON column on the user row. Rejected: it cannot be listed or limited cheaply.
- **Where the limit lives:** in the screen only. Rejected: the API must enforce it for every client.

## ADRs raised
- none. (A choice that is expensive to reverse becomes an ADR file `docs/adr/NNNN-<slug>.md` with Context, Decision, Alternatives, Consequences and Status, listed under the plan's `adrs`: `../../plan/references/architecture.md`. A 1.x run keeps `specs/adr/`.)
