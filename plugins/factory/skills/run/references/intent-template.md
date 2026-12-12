# Intent template

Copy to `changes/<slug>/intent.md`. It is written from the grilling answers, in plain words a person without code can approve.

```markdown
---
status: draft
author: <name>
---

# Intent: <slug>

## Problem
What hurts today, and for whom. Two or three sentences.

## Outcome
- outcome-1: A signed-in user can save a search and reopen it from the sidebar.
- outcome-2: A saved search keeps its filters.

## Constraints
- constraint-1: No new paid service.
- constraint-2: Works at 320 px wide.

## Appetite
How big it may get, for example 2 milestones. Beyond that, re-scope.

## Out of scope
No-gos and rabbit holes.

## Affected
Systems, and spec files as paths (`specs/2026-12/2026-12-20__saved-searches.md`).

## Assumptions
One line per choice the intent leaves open that you took by default: the simplest reading that fits the repository's rules and code. The owner sees them at approval.

## Open questions
None. (Every question is answered before approval.)

## Success signal
How we will know it worked, in one observable sentence.
```

## Rules
- A choice is an **open question** only when the readings differ in observable behaviour (the acceptance criteria would differ) or the choice is expensive to reverse (a data model, a public interface, a migration, a recorded decision). Everything else is an assumption under `## Assumptions`. The check parses `## Open questions` in code: anything but `None.` fails it.
- `status` is `draft` until the approval, then `approved`.
- Outcomes are `outcome-1`, `outcome-2`. Constraints are `constraint-1`, `constraint-2`. Ids are never reused.
- Every requirement in `delta.md` cites at least one id that exists here, like `[outcome-1]` or `[constraint-2]`. The check fails a requirement with none.
- Outside the list items that define them, an id in the prose follows an explainer: "the sidebar keeps saved filters (outcome-2)". The check fails a bare id.
- Holdout scenarios are drawn from the outcomes.
- No `[NEEDS CLARIFICATION` may remain at approval. The check fails it.
- The intent stays in the change folder after the change ships.
- A bug or small feature: Problem and Outcome in one or two sentences each; the other sections can say "none".
