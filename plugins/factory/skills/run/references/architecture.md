# ARCHITECTURE.md and ADRs (D12)

`factory go` refuses a repo that has no `ARCHITECTURE.md` (at the root or in `docs/`) in the approved commit, and the release flow checks that it is still true before the release PR. `/factory:plan` is where both are written, so the owner approves them with the plan.

## ARCHITECTURE.md
The repo's map for a reader who has never seen the code. It is not the design note: `design.md` is one change, this file is the whole system today.

**When the repo has none** (the first change, or a small change with no `design.md`): draft it from `design.md` when there is one, else from the code itself (an Explore agent reads the folders, entry points, data stores and boundaries). Put it in the approval with the plan and commit it with `changes/<slug>/`.

**When it exists:** update only what this change makes untrue, in the same commit. The release check reports a section that is still stale and a builder fixes it, but a planner who knows should not leave that to the end.

Sections, each short and checkable against the code (`none` and why when one does not apply):
- **Purpose and scope:** what the system does, for whom, in two or three sentences.
- **Modules and boundaries:** one entry per module with its paths and what it owns; the dependency direction between them (the plan's `checks.dependency_rules` enforce part of it).
- **Interfaces and contracts:** the public APIs, events and files other code or other systems rely on.
- **Data model:** stores and the entities that matter; who may write them.
- **Data flow:** the two or three paths that explain how the system behaves.
- **Deployment and operations:** what runs where, how a release reaches production.
- **Decisions:** a link to `docs/adr/README.md`, the generated index of the ADRs.

## ADRs
Every architecture decision in `design.md` writes one file under `docs/adr/` during planning, and the plan lists it under `adrs`. A decision is a choice a later reader would ask "why" about and could not undo cheaply: a module boundary, a new dependency or datastore, a data model or contract change, a pattern chosen over a named alternative, a rule other code must now follow. A routine choice is not one.

**File:** `docs/adr/NNNN-<slug>.md`. NNNN is the highest number already in `docs/adr/` plus one, four digits, never reused. The slug is lowercase words and hyphens. In `design.md`, list each under `## ADRs raised`.

**Frontmatter and headings:** YAML frontmatter with `status`, `date` (YYYY-MM-DD) and `deciders`, then the headings of the blueprint decision record (DEC-18), each with content. The gate check (`gate-receipt`) fails on a missing frontmatter key or an empty heading. The planner writes the ADR at planning, before approval. A decision the release finds with no ADR is drafted by the release-time fix as `status: proposed`, never `accepted`; the owner accepts it. The engine regenerates `docs/adr/README.md` (the index) from the files: never edit it.

```markdown
---
status: accepted
date: 2026-12-13
deciders: Calvin
---
# 0007 Use a queue for writes

## Context
What forced the decision: the problem, the constraint, the numbers.

## Decision
What we do, in one or two sentences, in the active voice.

## Class
Undo, Repair, Migrate or Answer, and what it takes to put it right.

## Who answers
The person or role who answers for it.

## Rejected alternative
A viable option that was not taken, and why not. A straw man is not an alternative.

## Provenance
What the agent proposed against what the person chose.

## Class history
Escalations and de-escalations, or `None.`

## Commits us to
What this ties the team to, and how it could fail later.

## Last validated
A date.

## Revisit when
A condition, not only a date.
```

**Status** is `proposed`, `accepted`, `superseded`, `retired` or `rejected`. A superseded ADR stays in place and names its successor in the frontmatter: `superseded_by: "0012"` (quote it). Never delete or renumber an ADR, and never edit an accepted one to change its meaning; write the new one, then mark the old one superseded in the same change.

**Plan key:** `"adrs": ["docs/adr/0007-use-a-queue-for-writes.md"]`, the ADR files this change adds. An ADR that only changes status is edited, not listed.

## Commit
`ARCHITECTURE.md` and every file under `docs/adr/` are committed with `changes/<slug>/`, before the approved SHA is taken: GO reads the approved commit.
