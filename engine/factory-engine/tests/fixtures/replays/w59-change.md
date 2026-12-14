<!-- Source: ~/.factory/eval/factory-hello-v4/w59/repo/.worktrees/2026-12-12-hello-v4-w59-M1/changes/2026-12-12-hello-v4-w59/change.md. The saved file has no `ac:` tags; they were added by hand as the builder would today, each requirement mapped to the issue bullet it implements, numbered by light.acceptance(issue.md). Nothing else changed. -->
# Change: 2026-12-12-hello-v4-w59

## Problem
Anyone should be able to open `/greetings`, type a name and see the ten latest greetings, newest first (for example "Hello, Ada"). The page needs an API (`GET` and `POST /api/greetings`, kept in server memory), a page that loads the list in the browser with loading, empty, list and error states, and an always-visible form with field and form errors, a pending state and a clear-and-focus reset after success. Names show as text, the layout holds at 360, 768 and 1280 px, the page passes axe, and `/`, `/hello` and the old API routes stay as they are. No new dependency and no UI kit: styles are CSS modules and CSS variables under `src/ui/`.

## Requirements
- req-1 [api; ac: ac-1]: When a client sends `GET /api/greetings`, the system shall answer 200 `{"greetings":[{"id","greeting","createdAt"}]}`, newest first, at most 10, and `[]` when nothing was added.
- req-2 [api; ac: ac-1]: When a client sends `POST /api/greetings` with a name of 1 to 40 characters after trimming, the system shall answer 201 `{"greeting":{...}}` and add it first to the list.
- req-3 [api; ac: ac-1]: When a client posts an empty, blank, missing or non-string name, the system shall answer 400 `{"error":"name_required"}`.
- req-4 [api; ac: ac-1]: When a client posts a name longer than 40 characters after trimming, the system shall answer 400 `{"error":"name_too_long"}`.
- req-5 [ui-flow; states: empty, loading, error, filled; ac: ac-2]: When a user opens `/greetings`, the system shall load the list from `GET /api/greetings` and show exactly one of loading, empty, list or error (with a retry button that loads the list again), under the one `<h1>` "Recent greetings".
- req-6 [ui-flow; states: filled, error; ac: ac-3]: When a user submits an empty or too long name, the system shall send nothing and show a field error (`aria-invalid`, `aria-describedby` to the error) that goes when the text changes; a 400 from the server shows the same field error.
- req-7 [ui-flow; states: filled, loading, error; ac: ac-4]: When a user submits a valid name, the system shall post once with the button disabled and `aria-busy` while pending, show the new greeting first on 201 and clear and focus the field, and on another failure keep the text, show the `form-error` alert and enable the button again.
- req-8 [ui-flow; states: filled; ac: ac-5, ac-6]: When a name holds markup or is 40 characters without a space, the system shall show it as text without horizontal scroll at 360, 768 and 1280 px, the form left of the list from 768 px and above it below.
- req-9 [other; ac: ac-7]: When a user opens `/`, `/hello` or an old API route, the system shall answer and look as before, and `/greetings` shall pass the axe WCAG 2.2 AA checks.

## Files
- `changes/2026-12-12-hello-v4-w59/change.md`
- `AGENTS.md`
- `src/modules/greetings/greetings.rules.ts`
- `src/modules/greetings/greetings.rules.test.ts`
- `src/modules/greetings/server.ts`
- `src/modules/greetings/public.ts`
- `src/app/api/greetings/route.ts`
- `src/app/api/greetings/route.test.ts`
- `src/app/greetings/page.tsx`
- `src/app/greetings/greetings-view.tsx`
- `src/ui/page-shell.tsx`
- `src/ui/page-shell.module.css`
- `src/ui/button.tsx`
- `src/ui/button.module.css`
- `src/ui/text-field.tsx`
- `src/ui/text-field.module.css`
- `src/ui/notice.tsx`
- `src/ui/notice.module.css`
- `src/ui/item-list.tsx`
- `src/ui/item-list.module.css`

## Check
`scripts/ci-local --cheap`
