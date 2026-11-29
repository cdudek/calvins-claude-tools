# Approval brief (`approve.md`)

Written at station 2 when the plan's `approval` is `plannotator` and `command -v plannotator` succeeds, for the first approval and for every later one (a revision, a `PLAN-NEXT` milestone, a scope change after BLOCKED). The owner reads this, not the plan. It links `plan.md` for detail. The intake questions follow the same language rules.

## Open it
`plannotator annotate changes/<slug>/approve.md --gate` waits until the owner approves or sends feedback. Add `--json` for machine output. Never run `plannotator` without arguments: that mode expects hook JSON on stdin.
- **Approve:** counts as the owner's approval. Commit, then record `git rev-parse HEAD` as `approved: <sha>`, as in chat.
- **Feedback:** put each annotation into intent, delta or plan, write a new `approve.md`, open it again. A new round, a new SHA.
- **plannotator missing or the call fails:** say so in one line and ask for the approval in chat.

## Language
- Plain words. Short sentences, 15 words or fewer. One idea per sentence. Active voice.
- No jargon and no script or file names the owner never uses.
- Every id comes after an explainer: "password reset keeps this device signed in (req-103)".
- No table wider than three short columns. Prefer short lists.
- Under one screen where possible.

## Structure
1. **What you get:** the outcomes, one line each.
2. **What changes for users.**
3. **What it will not do.**
4. **Decisions you make by approving:** each with the recommended option.
5. **Risks:** one line each.
6. **Size:** how long, how many milestones.
7. Last line: "Approve, or annotate what to change." Then the link to `plan.md`.

A later approval starts with **What changed since you approved**, one line per change, and keeps the other sections only where they changed.

## Example
```markdown
# Saved searches: approval

## What you get
- People save a search and run it again in one click (outcome-1).

## What changes for users
- A new "Saved" list sits under the search box.
- Guests see no change.

## What it will not do
- It will not email results. That comes later.

## Decisions you make by approving
- Each person keeps at most 20 saved searches. Recommended: 20.
- Deleting a saved search cannot be undone. Recommended: no undo.

## Risks
- Old search links may break. We add a redirect.

## Size
- Two milestones, about two days.

Approve, or annotate what to change. Detail: plan.md.
```
