# Writing for the interface

The rules for interface words are in one place, `../skills/ux-copy-write/SKILL.md` from this folder:
the ten rules (UW1 to UW10), the tone of voice, the patterns by element and the last step. **Read it
as a file**, every time you write or judge a word on screen. To judge, do not invoke it as a skill:
it would start writing. What the project itself has accepted wins over it: the voice section, the
glossary and the writing-style file named in `docs/ux/setup.md`.

This file says how to check the words.

## Writing for the audience

Read every word on screen as the person in the project's audience file would read it.

- **Their nouns:** the words they use for their own things, not the system's. A producer has
  one-shots and kits, not assets and items.
- **Their level:** no jargon they would not use; no hand-holding they do not need.
- **Their tone:** the same voice on every screen, dialog, toast and error.
- **No system words:** no IDs, codes, status enums, stack traces, internal names.

## One vocabulary

- One word per meaning, one meaning per word, everywhere: screens, dialogs, toasts, menus,
  settings, tooltips, documents.
- Build a **term × place table** for every object, action and state. Every row that uses a
  different word, or the same word for a different thing, is a finding.
- Flag misspellings and outdated text (words for features that changed or no longer exist).

## The Words pass

**It runs in every UX audit, review and validation, whether or not anybody asked for it.** "The
screen has hardly any text" is no reason to leave it out: few words carry more weight. It judges. It
proposes new words in a finding and changes nothing in the product, the spec or the plan.

1. **List every text** of every screen and state in scope: titles, subtext, labels, buttons, status
   labels, placeholders, tooltips, empty states, errors, toasts, dialogs. No text named yet (a
   drawing or a plan without words) is a finding of its own.
2. **Side by side.** Put comparable texts next to each other (all titles, all subtexts, all buttons,
   all status labels) and compare form, length and level of detail.
3. **Each text alone** against UW1 to UW10 and the pattern for its element. Then ask: what does it
   tell that the title, the icon or the layout does not?
   Active voice (UW1) counts for whole sentences. No finding: a short result or state ("12 samples
   added", "Not connected"), or a sentence where naming who did it would blame the person.
4. **Write one finding per text that fails**, in the finding format and the severity scale of the
   audit that runs the pass: the old words, the new words, the rule it breaks. It breaks several
   rules: name the one that matters most first. A matter of taste is not a finding.
5. **Say that it ran**, in every report, also with no finding: `Words: ran, <n> texts, <k> findings`.
   Without this line the audit is not finished.

| Severity | When |
|---|---|
| High | The words mislead about what will happen, or hide a loss, a cost or a next step |
| Medium | The user has to guess or reads twice; one thing has two names |
| Low | Correct and understood, but longer, louder or in another form than its neighbours |

- **In `findings.schema.json`:** `id` is the rule (`UW3`), `lens` is `writing`, `current` quotes the
  old words, `recommendation` gives the new ones, `rung` is `R4` when the project's own rule says it
  too, otherwise `R5`. Every rule with no finding goes in `passed`; the file passes
  `findings.py validate <file> --expect UW1-UW10`. The line from step 5 is its `method`.
- **One pass per review.** In a combined review that has a `words` pass of its own (`dispatch.md`),
  that pass owns the wording findings. Every other pass leaves them to it and says
  `Words: in the words pass`.

Always show the exact text before and after, and where it appears:

| Where | Before | After | Rule |
|---|---|---|---|
| Footer | "Digitakt II detected" | "Digitakt II · connected" | UW5 |
