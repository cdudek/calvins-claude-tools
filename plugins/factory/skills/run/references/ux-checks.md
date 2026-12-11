# UX checks per screen

Run by `factory:ux-verifier` for every UI milestone. Never Claude in Chrome. Evidence goes to `changes/<slug>/evidence/<milestone>/`.

## Which checks run
The brief from the coordinator names them. Design fidelity, states, navigation, accessibility and copy are always on. Four checks are optional: Laws of UX, interaction guidelines, information architecture and AI slop. The owner picks them once at intake and the plan records them in `uxChecks`.
- A plan without `uxChecks` runs Laws of UX and the information-architecture basics. It runs no guidelines check and no slop check.
- A plan with `uxChecks` runs exactly the optional checks the brief lists. The brief also names the design documents each check reads, where the repo has them: `interaction.md` (interaction guidelines), `design.md` (visual rules), `product.md` (product, audience, voice), the glossary, the sitemap and the design system.
- A check the brief does not list is not run and not reported.

## Capture path per surface
- **Web:** the `agent-browser` CLI. Check `command -v agent-browser` first; if it is not on PATH, use `npx agent-browser`.
- **Chrome extension:** Playwright with the unpacked extension loaded (`launchPersistentContext` with `--disable-extensions-except=<dir>` and `--load-extension=<dir>`); open the popup, options and side panel by their `chrome-extension://<id>/...` URLs.
- **Electron (Mac app):** Playwright's `_electron.launch({ args: [<main file>] })`, then `firstWindow()` and screenshots.
The checks below apply to every surface.

## Always on

### Design fidelity, self-verified
- The reference is the design boards the person approved at the single approval, as mapped in the delta's design-mapping table.
- Screenshot the app next to its design board at two widths (desktop and 320 px reflow). Compare by vision, not pixel diff.
- Every element exists, with the same structure, hierarchy, spacing rhythm, tokens and copy.
- Perform the primary action and check its effect (for example, data survives a reload).
- Differences go back to the builder, at most 3 passes.

### States
Check each: empty, loading, error, partial, full, no permission. A missing state is a finding.

### Navigation
- Where am I, how did I get here, how do I get back.
- No dead ends, no orphans; deep links and Back work.

### Accessibility
- Keyboard path through the primary action, in a sensible focus order.
- Contrast, accessible names, visible focus.
- Reflow at 320 px without horizontal scroll.

### Copy
In the product's voice (`product.md`, when the brief names it), in every locale the product ships.

## Optional checks
Run each one only when the brief lists it. Every one is reported as its own block.

### Laws of UX
All 30. Each is `pass`, `fail` or `not applicable`, with evidence (screenshot or observed behaviour). No law is skipped silently.

### Interaction guidelines
- Read `interaction.md`, the glossary, `design.md` and the design-system files the brief names. A named file that is missing is one finding; do not guess its rules.
- Every departure from an accepted rule is a finding: quote the rule, show the screen or behaviour that departs from it.
- Behaviour that no rule covers is listed as a note, never as a fail.
- Words on screen match the glossary: a different word for a glossary term is a finding.
- Components, tokens and patterns come from the design system; a one-off look-alike is a finding.

### Information architecture
- Basics, for a plan without `uxChecks`: one purpose per screen, a clear hierarchy, labels from the product glossary.
- Full, when the brief lists it:
  - Every page this milestone adds or changes is reachable from somewhere, by a path you walked.
  - Each page has one canonical address; other addresses redirect to it.
  - Labels match the sitemap (the file the brief names) and the glossary.
  - Depth is no greater than the sitemap allows; no dead ends, no orphans.
  - Back returns to where the person came from; deep links work.
  - One name per place: the same page is called the same thing in the menu, the title, the breadcrumb and the copy.
  - Without a sitemap file, judge against the screens and routes the repo already has, and say so.

### AI slop
Read `slop-checks.md` (the agent carries a copy below). Run it on every screen and on all user-facing copy this milestone adds. When the brief turns on Impeccable, run its detector first, as `slop-checks.md` says.

## Report format
Per screen: board (`board-<n>`), screenshots, open defects as `finding-<n>` after an explainer ("save button hidden at 320 px (finding-1)"), then one line per check: `check | verdict | evidence`. Then one block per enabled optional check, headed by its name (Laws of UX, Interaction guidelines, Information architecture, AI slop), each with its `check | verdict | evidence` lines. End with the open defects. No verdict line: a `FAIL` in any enabled check fails the milestone, and code computes that. Deviations that remain are listed, not hidden. Save the report and the gallery in the evidence folder.

## Findings outside the milestone
A finding in a file the milestone does not own goes to the coordinator as a `gap`, not to the builder. The coordinator decides it or opens an item by the usual rules.

## The gallery (stops nothing)
- One gallery per UI milestone, written to `changes/<slug>/evidence/<milestone>/gallery.md`: each screen next to its board, with only the remaining deviations flagged.
- The release PR links every milestone's gallery. The person reviews them once, there. Nothing waits for it.
- The boards were approved at the single approval, so they are the reference. Earlier galleries are the reference for later milestones. They are not pixel-diff tests.
