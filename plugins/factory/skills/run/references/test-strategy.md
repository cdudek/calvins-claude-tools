# Test strategy (any stack)

The single source for how the factory runs tests. `plan-standard.md` holds the `tests` schema; this file holds the rules.

## Three tiers
- **After an edit:** run only the touched test or the related ones. Never the full suite.
- **Task hand-back:** `task-step.py finish` runs `tests.related` on the changed files, plus every `tests.triggers` entry whose `paths` match a changed file.
- **Milestone close:** `task-step.py gate` runs every `tests.suites` entry once. Nothing else runs the full suite.

## Seams
The plan names the test seams of every milestone (`seams`, `plan-standard.md`): the public interface a requirement's tests drive (an HTTP route, an exported function, a screen), one per requirement where possible, the highest seam that is fast and deterministic. The owner approves them with the plan (`approval-brief.md`). Builders test only at the approved seams (`agents/builder.md`); a test that reaches into an internal, or at a seam the plan does not name, is an Important finding of the standards reviewer.

## Rules
- **Scripts run the tests, not memory.** `finish` and `gate` are the runners. A task that breaks an old test is not merged.
- **Parallel by default.** Serial flags are banned (`check-plan.py` fails the plan, the guard hook denies the call). Isolation (a database or port per worker) is the project's job. Use `lock: true` only for a truly shared resource: E2E, an app server, a fixed port.
- **Pre-existing failures** are compared by failing test ids against the base, reported as `PRE-EXISTING`, and never a reason to hold anything back. The `PRE-EXISTING` lines are listed as a note in the final message. The candidate's failures must be a sub-multiset of the base's, compared by full diagnostic identity (tool, rule or test id, file, line, normalised message) with counts, against the tip that receives the candidate; output that cannot be attributed (no ids, a timeout, fail-fast) is inconclusive: one rerun, then an open `suite` item. Integrity, security and the hidden tests stay absolute.
- **Path triggers** cover tests coupled to files they read: schema, migrations, config, directories loaded by glob. A trigger's `edits` names exact test files (a table list, a fixture) that may grow with those paths. The owner approves them once, with the plan.
- **The verifier does not rerun repo checks.** It cites the `FINISH` and `GATE` lines.
- **No related-tests tool on the stack:** `tests.unit` (a command with `{tests}`) runs the test files that sit beside or are named after the changed files, plus the triggers. `discover-tests.py` proposes it for pytest and go, and for vitest or jest when the app is in a subdirectory.

## Defaults per ecosystem
Unverified entries are marked. `discover-tests.py` proposes these from the manifests.

| Stack | `related` | Suite |
|---|---|---|
| vitest | `npx vitest related --run --passWithNoTests {files}` | `npx vitest run` |
| jest | `npx jest --passWithNoTests --findRelatedTests {files}` | `npx jest` |
| pytest | none yet (`pytest --testmon` takes no `{files}`, so `related` cannot express it; unverified) | `pytest -n auto` if xdist, else `pytest` |
| go | none (fallback; `go test` takes packages, not files) | `go test ./...` |
| cargo | none (fallback) | `cargo nextest run` if installed, else `cargo test` |
| nx / turbo | `nx affected -t test` / `turbo run test --filter=...[base]` (unverified) | the same without the affected filter |

Lint and typecheck are suites too: they run once at the gate, not per task.
