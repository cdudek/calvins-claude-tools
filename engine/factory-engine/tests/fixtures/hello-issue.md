# A page that lists the latest greetings, with a form to add one

We want a page at `/greetings` where anyone types a name and sees the ten latest greetings, newest first (for example "Hello, Ada").

What must hold:
- `GET /api/greetings` answers 200 `{"greetings":[{"id","greeting","createdAt"}]}`, newest first, at most 10, `[]` when nothing was added yet. `POST /api/greetings` with `{"name":"Ada"}` answers 201 `{"greeting":{...}}` and adds it to the list. An empty, blank or non-string name answers 400 `{"error":"name_required"}`; more than 40 characters (after trimming) answers 400 `{"error":"name_too_long"}`. Kept in server memory, no database.
- The page loads the list in the browser from `GET /api/greetings` and shows exactly one of: loading (`role="status"`, `data-testid="greetings-loading"`), empty (`role="status"`, `data-testid="greetings-empty"`), the list (`<ul data-testid="greetings-list">` with `<li data-testid="greeting-item">`), or an error (`role="alert"`, `data-testid="greetings-error"`, with a button `data-testid="retry"` that loads the list again). The page root is `<main data-testid="greetings-page">`, the title and the one `<h1>` are "Recent greetings".
- A `<form data-testid="greeting-form">` with one labelled text field and one submit button is always shown. An empty or too long name sends nothing and shows a field error (`aria-invalid="true"`, `aria-describedby` pointing at `data-testid="name-error"`); the text stays; the error goes when the text changes. A 400 from the server shows the same field error.
- A valid submit (button or Enter) posts once; while pending the button is disabled with `aria-busy="true"`. On 201 the new greeting appears first without a reload, the field is cleared and focused. If the post fails otherwise, the text stays, an alert `data-testid="form-error"` shows in the form, the button works again, and nothing is resent by itself.
- Names are shown as text (a name like `<b>x</b>` appears literally).
- No horizontal scroll and nothing outside the screen at 360, 768 and 1280 px wide, also for a 40-character name without a space; the form is left of the list from 768 px up and above it below that; controls are at least 24 px.
- The page passes the automatic WCAG 2.2 AA checks (axe) and `/`, `/hello` and the old API routes answer and look exactly as before: no style of the new page may reach them.
- No new dependency, no UI kit; styles are CSS modules and CSS variables under `src/ui/`.
