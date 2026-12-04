# Deterministic checks (`checks` in the plan)

A rule a tool can check is not a reviewer's job. The design step writes these into the plan for a medium or large change, the architect reviews them with the design note, and the milestone's local gate runs them: `task-step.py gate` runs every `tests.suites` entry, so each check is a suite. `check-plan.py` fails a declared check that has no suite.

## The shape
```json
"checks": {
  "complexity": {"tool": "eslint complexity", "max": 10, "metric": "cyclomatic", "was": 12},
  "dependency_rules": [{"from": "src/ui/**", "may_not_import": "src/api/**", "why": "screens go through the service layer"}]
},
"tests": {"suites": [{"name": "check-complexity", "cmd": "npx eslint --rule 'complexity: [error, 10]' src"},
                     {"name": "check-deps", "cmd": "npx depcruise src --config .dependency-cruiser.cjs"}]}
```
- `complexity.max`: the most a function may score. `metric` is `cyclomatic` (default, ceiling 10) or `crap` (change risk, complexity weighed against coverage; ceiling 6, only where the stack has a CRAP tool). Pick the metric the stack's tool gives; do not install a tool for it unless the plan says so.
- `complexity.was`: what the repo enforces today, when it enforces anything. The ratchet: `max` may be at or below `was` (or at or below the ceiling when there is none), never above. A legacy repo at 20 plans 15; the gate never loosens a threshold, and a builder never raises one to get green.
- `dependency_rules`: one entry per forbidden direction, path globs. Derive them from the design note: a module that `may use: none` of another becomes a rule. A rule is a statement the tool checks, not a style preference.
- The key is protected like `baselines`: a revision cannot add or loosen it without the owner.

## Per stack (prefer what the repo already has)
| Stack | Complexity | Dependency rules |
|---|---|---|
| JS / TS | eslint `complexity` rule (`--rule` on the command line needs no config edit) | the repo's `dependency-cruiser` or eslint `no-restricted-imports` / `import/no-restricted-paths` |
| Python | `ruff check --select C901 --config 'lint.mccabe.max-complexity=<n>'` | `import-linter` (needs its contract file) |
| Go | `gocyclo -over <n> .` | `depguard` or `go-arch-lint` |
| JVM | checkstyle `CyclomaticComplexity`, PMD | ArchUnit test |

A command-line flag keeps the repo's lint config untouched: eslint, ruff and similar configs are protected paths, so a config edit is an open item for the owner. When a rule file is unavoidable (import-linter, dependency-cruiser), the plan lists it in the task's `files` and says so in the design note, which the owner approves with the plan.

## What the builder does
The builder (or the close step) adds the suites named above to the milestone, runs them, and fixes the code, never the threshold. Adding a dev dependency is allowed only when the plan names it. The standards reviewer does not repeat what these suites catch; a standard it finds that a tool could check goes to its `could-be-a-check` list (`agents/standards-reviewer.md`), and the planner turns the ones worth it into a check in the next plan.
