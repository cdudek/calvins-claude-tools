# AI slop checks

Run by `factory:ux-verifier` when the plan's `uxChecks` turns on `slop`. It covers every screen and all user-facing copy the milestone adds: labels, headings, empty states, errors, mail, release text. Each finding quotes the exact text or names the exact element, with a screenshot or the file and line. A vague "feels generic" is not a finding.

## Impeccable detector (when the brief turns it on)
Impeccable is a deterministic detector for AI-generated UI tells and design-quality problems. Run it before the lists below, with the pinned version, and paste the output into the report as evidence.
- Files: `npx -y impeccable@4.12.0 detect --json <the milestone's changed UI files>`.
- The running app: `npx -y impeccable@4.12.0 detect --json <app URL>` (it uses an installed Chrome, Chromium or Edge).
- Exit 0: no findings. Exit 2: findings; each is a fail that goes back to the builder. Exit 1: a target could not be scanned; report it, it is not a fail.
- The lists below stay as the judgement layer for copy and for what the detector does not cover. Without Impeccable they are the whole check.

## Copy
- Generic filler: "seamless", "unlock", "elevate", "empower", "supercharge", "game-changer", "in today's fast-paced world", "take it to the next level".
- Empty hedges: "simply", "just", "easily", "powerful", "robust", "a variety of" where nothing specific follows.
- Rule-of-three padding: three adjectives or three benefits in a row where one or two carry the meaning.
- Overused em dashes: more than one in a short paragraph, or one that joins what a full stop would.
- Emoji used as icons or bullets in product text.
- The same sentence shape repeated across items ("Easily X. Quickly Y. Securely Z.").
- Text that says nothing specific to this product: swap in a competitor's name and it still reads true.
- Error and empty-state text that apologises or cheers without telling the person what happened or what to do next.

## Visual
- Default purple or blue gradients on backgrounds, buttons or headings with no link to the product's tokens.
- A generic stock-like hero: abstract shapes, an unlabelled device mock-up, an illustration that fits any product.
- Everything centred, with no left edge to read along.
- Card grids with no hierarchy: same size, same weight, no primary item.
- Inconsistent radii, shadows or spacing between components on one screen.
- Decorative icons that carry no meaning, or one icon per card just to fill space.
- Placeholder data on a shipped screen: lorem ipsum, "John Doe", "Acme Inc", "user@example.com", round numbers like 1,234.

## Verdict
- `fail`: at least one finding the builder can fix inside this milestone's files.
- `pass`: no finding.
- Findings in files the milestone does not own go to the coordinator as a `gap`.
- Seed data or sample text in a test fixture or a preview page is not slop; the same text on a shipped screen is.
- Product copy the owner approved word for word in the design boards is not a finding; note it once.
