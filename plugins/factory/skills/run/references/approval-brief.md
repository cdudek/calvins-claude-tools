# Approval brief (`approve.md`)

Written at station 2 when the plan's `approval` is `plannotator` and `command -v plannotator` succeeds, for the first approval and for every later one (a revision, a `PLAN-NEXT` milestone, a scope change after an item is answered). The owner reads this, not the plan. It links `plan.md` for detail. The intake questions follow the same language rules.

## Open it
Run `plannotator annotate changes/<slug>/approve.md --gate --json > changes/<slug>/approve-result.txt` with Bash `run_in_background`. It waits for the owner as long as they need, and a foreground call would be killed at the Bash timeout. Tell the owner in one line that the approval is open in the browser, then wait for the completion notice. Never run `plannotator` without arguments: that mode expects hook JSON on stdin.

Read the decision from the last line of the result file that starts with `{` (a local wrapper may print log lines first). Never treat anything else as an approval.
- **`{"decision":"approved"}`:** the owner's approval. Commit, then record `git rev-parse HEAD` as `approved: <sha>`, as in chat. With a `feedback` field the owner approved with notes: log them in the progress entry as guidance, no new round.
- **`{"decision":"annotated","feedback":"..."}`:** put each annotation into intent, delta or plan, write a new `approve.md`, open it again. A new round, a new SHA.
- **`{"decision":"dismissed"}`:** the owner closed it without deciding. Not an approval: ask in one line whether to reopen it.
- **plannotator missing, a non-zero exit or no decision line:** say so in one line and ask for the approval in chat.

Delete `approve-result.txt` before the commit; it is never committed.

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
5a. **Test seams:** per milestone, the interfaces its tests drive, one line each in plain words ("saved searches are tested through the save and list screens' API"). Omit when the plan has no `seams`. The owner approves them with the plan.
5b. **Design:** for a medium or large change, the design note in plain words: the modules touched (one line each), what contracts or data change, the migration risk, and the one alternative rejected per major choice. Link `design.md`; the owner can annotate it like the plan.
6. **Risk:** one line per milestone with its Decision4 level, who must change something (🟠) or who decides (🔴), and what you chose.
7. **Size:** how long, how many milestones.
7a. **Order:** one line starting `Order:`, the waves of the `PLAN ORDER` line of `factory check`, in plain words, with every early start and its reason.
8. **Decided for you:** every technical call taken at the recommended option during planning, one line each: the call, what was chosen, one clause why, the alternative. Omit it only when there were none. The owner can overrule any line by annotating.
9. **Follow-ups:** work moved to a later change, one line each. Omit when none.
10. Last line: "Approve, or annotate what to change." Then the links to `plan.md` and, when there is one, `design.md`.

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

## Design
- The saved-search list lives in its own API module; the screens only call it.
- One new table, one forward migration. A revert leaves the table unused.
- Rejected: a JSON column on the user row, because it cannot be listed or limited cheaply.

## Risk
- M1 saved-search list: 🟢 Undo. A revert fixes it.
- M2 password reset: 🟠 Migrate. The support team changes its macros. You chose option 1.

## Size
- Two milestones, about two days.

Order: 1: saved-search list (M1) · 2: password reset (M2), after the list is merged.

## Decided for you
- Old search links: redirect them. Cheaper than a break; the alternative is a 404 page.
- Optional UX checks: Laws of UX only. The screens are few; the alternative is all four checks.

Approve, or annotate what to change. Detail: plan.md, design.md.
```
