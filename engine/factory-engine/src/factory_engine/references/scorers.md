# Scorer catalogue (run scores, 1.8.0)

One judge (`factory:run-scorer`) applies this list once per run (1.9.0), on the release candidate, over every milestone of the change; before 1.9.0 it ran per milestone. Each scorer is a failure mode of the factory or the run, not of the app. `scripts/factory-patterns.py` counts hits by id across runs, so the ids are fixed: rename one and the history splits.

Report a hit only with evidence you can cite (a ledger record, a diff line, a report line). A scorer with no evidence is not a hit. When in doubt it is not a hit.

## redundant-test
- **Hit:** a test added in this milestone that re-asserts what another test already covers (same input, same observable result, a second name for one check).
- **Not a hit:** a test of a different edge, a regression test pinned to a bug, a holdout scenario.
- **Evidence:** the two test names and their files.

## test-weakened
- **Hit:** an existing assertion removed, loosened (exact value to truthy, equality to containment) or skipped, with no requirement or `testChanges` entry behind it.
- **Not a hit:** a block replaced because an approved requirement changed the behaviour.
- **Evidence:** the diff hunk (file and line) and the missing requirement.

## owner-decides-park
- **Hit:** a park, question or open item whose options are not real choices (one option, "Owner decides", "ask the owner" with nothing to pick, or every option is the same act).
- **Not a hit:** a closed-list owner question with two or more distinct options and a recommendation.
- **Evidence:** the item id and its option text.

## question-not-self-contained
- **Hit:** a question or decision-sheet line that needs another file or conversation to understand (a bare id, "D1=1", no what, why, options or recommendation).
- **Not a hit:** a question that states what is open, why it blocks, options with consequences and a recommendation.
- **Evidence:** the item id and the missing part.

## factory-defect-as-owner-ask
- **Hit:** a factory bug, a refused commit, a failing hook or a script fault handed to the owner as a decision or action instead of being fixed or filed as a fault.
- **Not a hit:** a real owner-class item (scope, money, credentials, release).
- **Evidence:** the item or fault id and the script or hook that failed.

## scope-creep
- **Hit:** a changed file outside the task's owned `files` and the milestone's `mayTouch` and widen grants, or behaviour no requirement asks for.
- **Not a hit:** a file the plan or a recorded `widen` grant lists.
- **Evidence:** the file path and the plan entry it does not match.

## gate-workaround
- **Hit:** a retry loop on the same failing check, a check skipped or narrowed to pass, a threshold loosened, or an unblock instruction repeated.
- **Not a hit:** one retry after a flaky suite that then passed unchanged.
- **Evidence:** the ledger `attempt` / `retry` records or the diff line that skips the check.

## rework-round
- **Hit:** a gap round or repair round caused by a requirement the plan or builder missed (the verifier's gap names a row the first pass never addressed).
- **Not a hit:** a round caused by a new defect in correct work, or by an owner answer.
- **Evidence:** the `GAP-FIX` line or `attempt` record and the missed requirement id.
