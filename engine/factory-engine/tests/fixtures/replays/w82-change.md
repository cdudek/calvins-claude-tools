# Change: 2026-12-12-hello-v4-w82
## Problem
Anyone should be able to open `/greetings`, type a name and see the ten latest greetings, newest first (for example "Hello, Ada"). The page shows loading, empty, list and error states and a form with field and form errors. (Excerpt of the saved run's change.md: requirements and files kept as saved, the Problem shortened, the file list cut to its first entries.)
## Requirements
- req-9 [api; ac: ac-1]: When a client sends `GET /api/greetings`, the system shall answer 200 `{"greetings":[{"id","greeting","createdAt"}]}`, newest first, at most 10, and `[]` when nothing was added yet.
- req-10 [api; ac: ac-1]: When a client sends `POST /api/greetings` with `{"name":"Ada"}`, the system shall answer 201 `{"greeting":{...}}` and add it to the list kept in server memory.
- req-12 [ui-flow; ac: ac-2; states: loading, empty, filled, error]: When the page opens, the system shall load the list from `GET /api/greetings` in the browser and show exactly one of loading, empty, the list or an error with a retry button that loads the list again, inside `<main data-testid="greetings-page">` titled "Recent greetings" with one `<h1>`.
- req-13 [ui-flow; ac: ac-3]: When the name is empty or too long on submit, or the server answers 400, the system shall send nothing (or keep the text) and show a field error (`aria-invalid`, `aria-describedby` to `name-error`) that goes when the text changes.
- req-14 [ui-flow; ac: ac-4]: When a valid name is submitted, the system shall post once with the button disabled and `aria-busy="true"` while pending, show the new greeting first, clear and focus the field on 201, and on any other failure keep the text, show the `form-error` alert and re-enable the button without resending.
- req-15 [ui-flow; ac: ac-5]: When a greeting contains markup such as `<b>x</b>`, the system shall show it literally as text.
## Files
- `changes/2026-12-12-hello-v4-w82/change.md`
- `src/modules/greeting/greeting.service.ts`
- `src/modules/greeting/components/greetings-view.tsx`
- `src/app/api/greetings/route.ts`
## Check
`scripts/ci-local --cheap`
