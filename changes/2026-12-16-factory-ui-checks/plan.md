---
type: change
status: approved
created: 2026-12-16
author: owner + Claude
version: factory 2.4.0 (minor: new capabilities)
---

# Factory UI checks that can fail (2.4.0)

Owner go: 2026-12-16 ("can we fucking do it"), after the video review in the private research folder (Lauren Tan pstack, Marina Wyss evals course, Bombadil trial). Every new check ships only after it fails on a planted bug and passes on the reference solution ("a check you have never seen fail proves nothing").

## Constraints (owner decisions, do not break)

- **A capture never changes a verdict.** `stepkit/shots.py` docstring, owner call 2026-12-15. New per-state measurements are written as JSON beside the screenshot; a separate code step decides afterwards.
- **Structural checks, never pixels by default.** No video as a gate. No new agent review.
- **Low footprint in app repos.** Anything injected into the page (axe-core) ships inside the engine.
- **Light path speed.** At most 3x the plain agent's time; added cost per PR must be seconds, not minutes.
- **Models never score.** Code decides pass/fail.
- **Bombadil stays out** of this change (owner order 2026-12-14; the owner removed the pass@1 >= 0.8 gate on 2026-12-16). It comes later as a `factory fuzz --ref` adapter.

## Milestones

### M1: Eval can see UI (harness, `~/.factory/eval`, not in this repo)
- [ ] req-1: E3 `01-topics` probe `page-unknown-topic` reads the rendered DOM in a browser (system Chrome via the Playwright in `cases-e4/node_modules`), not raw HTML. Proof: the 8 factory heads that failed (w167, w168, w169, w175, w179, w183, w184, w186) pass; plain-agent w171, w172 still fail.
- [ ] req-2: re-score E3 for both arms; write the new table into `cases-e3/README.md`.
- [ ] req-3: planted UI bug patches on the hello app (one patch each, applied on top of a reference solution): `bad-ui-overflow` (overflow at 360 px), `bad-ui-exception` (uncaught exception on one state), `bad-ui-stuck-error` (an error that never clears after valid input), `bad-ui-double-submit` (double submit writes twice), `bad-ui-no-way-back` (a state with no link back). Each with a one-line note of which check should catch it.

### M2: Per-state robustness (engine)
- [ ] req-4: at each `FACTORY_SHOT`, besides the screenshot and style snapshot, code records `<name>.ui.json`: axe-core violations (engine-shipped axe, injected through the driver's eval), horizontal overflow (`scrollWidth > innerWidth`) at the current width, and uncaught exceptions / unhandled rejections seen on the page. Never raises, never hangs past the existing timeouts; `console.error` and warnings are NOT counted (hydration noise). Overflow at 360/768/1280 only if the driver can resize and restore reliably; else current width only.
- [ ] req-5: a code step after the hidden tests reads the `.ui.json` files and decides with a ratchet: it fails only on violations absent on the base for the same state; a state the base does not have fails only on overflow or an uncaught exception (axe is reported, not blocking, for new states). A failure gives the builder one fix turn like any failed check, and shows in the PR.
- [ ] req-6: the PR shows a per-state UI table (axe count, overflow, exceptions) next to the contact sheet.

### M3: Hidden tests that prove interaction
- [ ] req-7: `steps/holdout-write/prompt.md` asks, where the issue implies them, for: invalid -> valid clears the error; failed save -> retry works; cancel writes nothing; double submit writes once; the value survives a reload.
- [ ] req-8: code counts, per requirement, how many hidden tests fail on the base (reusing the base run in `stepkit/hidden.py`). A requirement for new behaviour with no test failing on the base is rewritten once by the writer, then flagged for sampling. Never a block.

### M4: State chart in the PR
- [ ] req-9: code builds a Mermaid state chart from the hidden tests' `transition {from, action, to}` and puts it in the PR beside the contact sheet. States with no tested way out, or unreachable from the default state, are listed under "Flagged for sampling". Never a block.

## Review decisions (Codex overfitting check, 2026-12-16)

- **req-4 is current width only.** A capture never resizes the page: crossing a breakpoint closed an open drawer the test then clicked in. The 360/768 widths are dropped; the sidecar records the width measured.
- **req-7 needs the issue's own sentence.** An interaction test (double submit, retry, cancel, clear error, reload) is written only when the issue states that guarantee; the writer quotes the whole sentence and code drops a test whose quote is not in the issue.
- **Measurements belong to a commit.** Each `.ui.json` carries its sha; ui-check judges every distinct candidate (only the builder's fix turn is capped at one) and the PR shows a verdict only when its sha is the PR head. A missing or incomplete base (`base.json`) flags states for sampling and never blocks.
- **req-8 is targeted.** The writer says which items add behaviour (`newBehaviour`); only those with all tests passing on the base get their tests (and only those) rewritten, merged by id; the rest is flagged for sampling.
- **req-9 never asks for tests.** Edges come from tests that cover an acceptance item; `terminal` exempts no test.

## Proof
- Each M2-M4 check fails on its planted bug (M1 req-3) and passes on `ref.patch`.
- Engine unit tests for every new function; `python3 -m unittest discover -s tests && scripts/run-plugin-tests.sh` green.
- One quick hello eval run with the planted bugs (not a 12-run round).
- Read-only Codex gpt-6.2-astra overfitting check on the batch before merge.
- One PR, version 2.4.0, then the install is updated.
