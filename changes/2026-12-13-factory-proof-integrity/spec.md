---
type: spec
status: approved
created: 2026-12-13
author: Calvin Dudek (owner), Claude (coordinator)
project: factory engine 2.0.0
---

# Factory proof integrity: a PASS means a check exercised it

Grammar: EARS for the rule, Gherkin for the proof. Every requirement names the saved eval artifact that shows the defect today (`V/` = `~/.factory/eval/factory-hello-v4`). Source: the astra review `factory-vs-sous-lauren-astra.md` (owner's talks folder), findings 1–7 and 10, checked against the code on 2026-12-13.

## Acceptance ids (shared by writer and builder)

**req-1 [code]:** When a change starts, the engine shall derive acceptance ids `ac-1..n` from the issue body, one per top-level list item (bullet or numbered); when the issue has no list, one per paragraph; and shall hand the same numbered list to the holdout writer and the builder.

```gherkin
Given V/issue.md (8 bullets under "What must hold")
When the change starts
Then the writer and the builder both receive ac-1..ac-8 with the bullet texts
```

**req-2 [code]:** The holdout writer shall tag every test with `covers: [ac-k, ...]` and the builder shall tag every requirement in `change.md` with `ac: [ac-k, ...]`; when a tag names an id that does not exist, the step's answer shall be refused once and corrected.

## Honest credit

**req-3 [code]:** When the light final check carries requirements from hidden tests, it shall credit a requirement only when every `ac` it names is covered by at least one hidden test that passed on this candidate; a requirement with no `ac`, or with an uncovered `ac`, shall not be credited by hidden tests.

```gherkin
Given w60's change.md, builder evidence and hidden results, with req-7 tagged ac-4
  And no passing hidden test covers ac-4 from the error state
When light_carry runs
Then req-7 is not labelled hidden-tests
```

Intended change: `tests/test_hidden_tests.py::test_hidden_tests_that_all_pass_carry_the_requirements_the_builder_did_not_prove` encodes the old blanket credit and is rewritten to this rule; it is not a weakened test.

**req-4 [code]:** A repo check's `proves` shall credit only ids from the repo's own specs (`specs/`); the light builder shall number its new requirements from the next free id the engine computes (as the heavy planner does), so a change requirement never shares an id with a repo check.

```gherkin
Given w60's .factory/factory.yaml (cheap suite proves req-3, workflow grep proves req-4)
  And the builder's req-3/req-4 are the 400 name responses
When the final check runs
Then neither builder requirement is credited by "the project's check passes"
```

**req-5 [code]:** When a hidden test errors (cannot run), the engine shall keep it in the results as ERROR until a later run of it passes or fails; it shall rerun errored tests with the failed ones after a fix; and the writer-error note that stops auto-merge shall stay while any test is ERROR.

```gherkin
Given visit 1: test A ERROR, test B FAIL
When a fix lands and visit 2 runs B, which passes
Then A runs again, and if A still errors the status is writer-error and the note stays
```

**req-6 [code]:** Progress in a fix round shall count only tests that went from FAIL to PASS; FAIL to ERROR is no progress.

**req-7 [code]:** Before hidden tests are stored, the engine shall reject a test file that contains a condition that is constant false (`if False`, `X and False`, `if 0`) or an assertion that is constant true, and ask the writer once to correct it.

```gherkin
Given V/../scenarios/repo/2026-12-12-hello-v4-w60/tests/test-6.py line 33 (`if ... and False: fail(...)`)
When the writer's answer is checked
Then the answer is refused with "test-6: constant-false condition at line 33"
```

## Stronger proof

**req-8 [writer]:** When the issue names states a screen or resource is in, the writer shall return `states` (the non-default states it found) and `mainAction`; for each state, at least one test shall declare `transition: {from: <state>, action: <mainAction>, to: <end state>}`; the engine shall refuse an answer where a listed state has no such test.

```gherkin
Given V/issue.md (states loading, empty, list, error; main action: submit a name)
When the writer answers with only a retry test for the error state
Then the answer is refused: "error: no test takes submit from this state"
```

**req-9 [code]:** For a `ui-flow`, `api` or `cli` requirement, builder evidence shall count only when its `command` appears in the builder's own transcript and that run's output contains its `observed` text (the check the reviewer's reproduction already gets, `findings.prove`).

```gherkin
Given w60's builder evidence for req-7 whose observed text is not in the output of its command
When the proof check runs
Then req-7's builder row is not credited
```

## Loops end as decided (D27: stop after two rounds with no progress)

**req-10 [code]:** A fix that commits no change shall count as one round with no progress, not end the loop; the loop shall park after two consecutive rounds with no progress.

**req-11 [code]:** Each heavy milestone `bug` repair round shall be charged to its budget, so the round count rises on every visit and the loop parks when the budget is spent.

```gherkin
Given a verifier that reports the same bug after every fix that lands
When the milestone loop runs
Then it parks after RETRY_LIMIT["builder"] rounds (today: never, the count stays 1)
```

## A known failure never auto-merges (D19, D27)

**req-12 [code]:** When triage leaves a reproduced blocking finding as an open item, the PR shall not be armed for auto-merge and the release inputs shall carry the residual items into the PR body.

**req-13 [code]:** A standards or security finding shall block when it cites a repo rule that code finds in the repo's rule files (AGENTS.md/CLAUDE.md chain or the rules docs they link) and a `file:line` that code finds among the change's added lines, as well as when it is reproduced.

## Runs never share private state

**req-14 [code]:** The hidden-test store and its results file shall be keyed by the run id, not by the main checkout's folder name and slug; two runs started in parallel from clones with the same folder name shall never read or write each other's tests.

**req-15 [code]:** A review's reproduction check shall read only the current run's logs.

## Out of scope (backlog, recorded so nothing is silently dropped)

- Carry-over of a PASS across a code change (astra 8): kept, owner decision D19 "re-check only failures".
- Heavy intake downgraded by the measured tier (astra 9), architecture freshness coverage (astra 11), metrics de-duplication and pagination, reuse of identical check receipts, builder session resume on ordinary fixes, base sync skipping reviews: backlog.
- Rule packs per stack stay in the repos (blueprint), never in the engine.
