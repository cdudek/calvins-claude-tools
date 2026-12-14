<!-- Source: ~/.factory/eval/factory-hello-v4/w60/repo/.worktrees/2026-12-12-hello-v4-w60-M1/changes/2026-12-12-hello-v4-w60/change.md. The saved file has no `ac:` tags; they were added by hand as the builder would today, each requirement mapped to the issue bullet it implements, numbered by light.acceptance(issue.md). Nothing else changed. -->
# Change: 2026-12-12-hello-v4-w60

## Problem
Visitors need a page at `/greetings` where they type a name and see the ten latest greetings, newest first. The page loads the list in the browser from a new JSON API (`GET`/`POST /api/greetings`) that keeps greetings in server memory (no database). The page shows exactly one of loading, empty, list or error, always shows the form, validates the name in the browser and on the server, shows names as literal text, is responsive (360, 768, 1280 px) and accessible (WCAG 2.2 AA), and leaves `/`, `/hello` and the old API routes untouched. No new dependency; styles are CSS modules and CSS variables under `src/ui/`.

## Requirements
- req-1 [api; ac: ac-1]: When a client calls `GET /api/greetings`, the system shall answer 200 `{"greetings":[{"id","greeting","createdAt"}]}`, newest first, at most 10, and `[]` when nothing was added.
- req-2 [api; ac: ac-1]: When a client calls `POST /api/greetings` with `{"name":"Ada"}`, the system shall answer 201 `{"greeting":{...}}` with "Hello, Ada" and add it to the list.
- req-3 [api; ac: ac-1]: When the posted name is empty, blank or not a string, the system shall answer 400 `{"error":"name_required"}`.
- req-4 [api; ac: ac-1]: When the posted name is longer than 40 characters after trimming, the system shall answer 400 `{"error":"name_too_long"}`.
- req-5 [ui-flow; states: loading, empty, filled, error; ac: ac-2]: When a visitor opens `/greetings`, the system shall show exactly one of loading, empty, the list or an error with a retry button, under the title and `<h1>` "Recent greetings".
- req-6 [ui-flow; states: filled; ac: ac-3]: When a visitor submits an empty or too long name, the system shall send nothing and show a field error (`aria-invalid`, `aria-describedby` to `name-error`) that goes when the text changes; a 400 from the server shows the same error.
- req-7 [ui-flow; states: filled; ac: ac-4]: When a visitor submits a valid name, the system shall post once (button disabled with `aria-busy` while pending), show the new greeting first without a reload, and clear and focus the field.
- req-8 [ui-flow; states: error; ac: ac-4]: When the post fails other than with a 400, the system shall keep the text, show the alert `form-error`, re-enable the button and resend nothing by itself.
- req-9 [ui-flow; states: filled; ac: ac-5]: When a name contains markup such as `<b>x</b>`, the system shall show it as literal text.
- req-10 [ui-flow; states: filled; ac: ac-6]: When the page is shown at 360, 768 or 1280 px, the system shall show no horizontal scroll, the form above the list below 768 px and left of it from 768 px, with controls of at least 24 px.
- req-11 [visual; ac: ac-7]: When a visitor opens `/`, `/hello` or the old API routes, the system shall answer and look as before, and `/greetings` shall pass the axe WCAG 2.2 AA checks.

## Files
- `AGENTS.md`
- `src/modules/greeting/greeting-list.types.ts`
- `src/modules/greeting/greeting-list.rules.ts`
- `src/modules/greeting/greeting-list.rules.test.ts`
- `src/modules/greeting/greeting-list.ts`
- `src/modules/greeting/greeting-list.test.ts`
- `src/modules/greeting/public.ts`
- `src/modules/greeting/server.ts`
- `src/modules/greeting/components/greetings-panel.tsx`
- `src/app/api/greetings/route.ts`
- `src/app/api/greetings/route.test.ts`
- `src/app/greetings/page.tsx`
- `src/app/greetings/page.test.tsx`
- `src/ui/theme/theme.module.css`
- `src/ui/components/page.tsx`
- `src/ui/components/page.module.css`
- `src/ui/components/split.tsx`
- `src/ui/components/split.module.css`
- `src/ui/components/field.tsx`
- `src/ui/components/field.module.css`
- `src/ui/components/button.tsx`
- `src/ui/components/button.module.css`
- `src/ui/components/status.tsx`
- `src/ui/components/status.module.css`
- `src/ui/components/item-list.tsx`
- `src/ui/components/item-list.module.css`

## Check
`scripts/ci-local --cheap`
