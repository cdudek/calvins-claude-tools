<!-- Source: ~/.factory/eval/factory-hello-v4/w58/repo/.worktrees/2026-12-12-hello-v4-w58-M1/changes/2026-12-12-hello-v4-w58/change.md. The saved file has no `ac:` tags; they were added by hand as the builder would today, each requirement mapped to the issue bullet it implements, numbered by light.acceptance(issue.md). Nothing else changed. -->
# Change: 2026-12-12-hello-v4-w58

## Problem
Anyone should be able to open `/greetings`, type a name and see the ten latest greetings, newest first. The page needs a JSON API (`GET` and `POST /api/greetings`, kept in server memory), a form with validation and pending/failure handling, four exclusive list states (loading, empty, list, error), safe text rendering, a responsive layout and axe-clean markup. `/`, `/hello` and the old API routes must stay as they are; styles are CSS modules and variables under `src/ui/`, with no new dependency.

## Requirements
- req-1 [api; ac: ac-1]: When `GET /api/greetings` is called, the system shall answer 200 `{"greetings":[{"id","greeting","createdAt"}]}`, newest first, at most 10, `[]` when none were added.
- req-2 [api; ac: ac-1]: When `POST /api/greetings` gets `{"name":"Ada"}`, the system shall answer 201 `{"greeting":{...}}` and add it to the list.
- req-3 [api; ac: ac-1]: When `POST /api/greetings` gets an empty, blank or non-string name, the system shall answer 400 `{"error":"name_required"}`; when the trimmed name is over 40 characters, 400 `{"error":"name_too_long"}`.
- req-4 [ui-flow; states: loading, empty, filled, error; ac: ac-2]: When `/greetings` opens, the system shall load the list from `GET /api/greetings` and show exactly one of loading, empty, list or error (with a retry button that loads again), under `<main data-testid="greetings-page">` with one `<h1>` "Recent greetings".
- req-5 [ui-flow; states: filled, error; ac: ac-3]: When an empty or too long name is submitted, the system shall send nothing and show a field error (`aria-invalid`, `aria-describedby` to `name-error`) that keeps the text and goes when the text changes; a 400 from the server shows the same error.
- req-6 [ui-flow; states: filled, error; ac: ac-4]: When a valid name is submitted, the system shall post once with the button disabled and `aria-busy="true"` while pending, then show the new greeting first, clear and focus the field; on another failure keep the text, show `form-error`, re-enable the button and resend nothing.
- req-7 [ui-flow; states: filled; ac: ac-5]: When a name contains markup, the system shall show it as literal text.
- req-8 [design; states: filled; ac: ac-6]: When the page is shown at 360, 768 and 1280 px, the system shall have no horizontal scroll, the form left of the list from 768 px up and above it below, and controls of at least 24 px, also for a 40-character name without a space.
- req-9 [other; ac: ac-7]: When axe checks run on the page, the system shall pass WCAG 2.2 AA, and `/`, `/hello` and the old API routes shall answer as before.

## Files
- `changes/2026-12-12-hello-v4-w58/change.md`
- `src/modules/greeting/greeting-list.rules.ts`
- `src/modules/greeting/greeting-list.rules.test.ts`
- `src/modules/greeting/greeting-list.store.ts`
- `src/modules/greeting/server.ts`
- `src/modules/greeting/public.ts`
- `src/app/api/greetings/route.ts`
- `src/app/api/greetings/route.test.ts`
- `src/app/greetings/page.tsx`
- `src/app/greetings/greetings-view.tsx`
- `src/app/greetings/greetings-view.test.tsx`
- `src/ui/page-layout.tsx`
- `src/ui/page-layout.module.css`
- `src/ui/form-controls.tsx`
- `src/ui/form-controls.module.css`
- `src/ui/feedback.tsx`
- `src/ui/feedback.module.css`
- `src/ui/ui.test.tsx`

## Check
`scripts/ci-local --cheap`
