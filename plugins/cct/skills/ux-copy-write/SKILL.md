---
name: ux-copy-write
description: "Writes and reworks localized interface wording and owns the product's terminology: titles, labels, buttons, status labels, error, empty-state, toast and dialog copy, onboarding, tooltips and placeholders, by ten rules, in the repo's voice with locale parity. Use when the user says 'UX writing', 'UI text', 'make this label clearer', 'rewrite the words of this dialog', 'write the microcopy', 'better error message', 'label for this button', 'empty state copy', 'toast text', 'what should this interface say'. Skip for: emails, memos, Slack and reports (use a writing skill); judging the wording of a built screen (cct:ux-usability-audit)."
allowed-tools: "Read Grep Glob Edit Write Skill"
user_invocable: true
metadata:
  version: 1.1.0
  author: calvindudek
---

# Write interface copy (microcopy, terminology, i18n)

**Guiding principle:** Make the interface feel intuitive by requiring as little reading and
interpretation as possible.

This skill is the single owner of interface wording, the terminology dictionary and de/en
discipline. It writes the texts it was asked for and starts no audit. An audit reads the rules
here, cites them as UW1 to UW10 and reports; it does not rewrite.

## The ten rules

The owner's rules, word for word. What they mean for a button, an error or a German text is under
"Patterns by element" and "i18n discipline".

### UW1. Clarity over personality
Use straightforward language. Avoid unnecessary conversational or playful phrasing.

- ❌ Another one
- ✅ Other

Use active voice. Say who does what.

- ❌ The folder could not be read.
- ✅ The app can't read this folder.

### UW2. Be as concise as possible
Remove words that don't add information. Every word should earn its place.

- ❌ Works today, by USB
- ✅ USB transfer

### UW3. Be specific and concrete
Use familiar terminology that helps users understand exactly what to expect.

- ❌ On a card or drive
- ✅ SD card or external drive

### UW4. Explain the outcome
Tell users what will happen as a result of their action. Avoid metaphors and ambiguous descriptions.

- ❌ Each one gets its place in Export.
- ✅ Selected samplers will appear in Export.

### UW5. Maintain consistency
Use the same terminology, grammatical structure, capitalization, and level of detail across comparable elements.

### UW6. Follow established conventions
Prefer familiar UI patterns and terminology over creative alternatives.

- ❌ Coming
- ✅ Coming soon

### UW7. Design for scanning
Users scan interfaces. Put the most important information first.

- **Titles:** Identify the object or action.
- **Subtext:** Provide additional context or capabilities.
- **Buttons:** Describe the action or outcome.
- **Status labels:** Communicate availability or state.

### UW8. Avoid redundancy
Don't repeat information already communicated through the title, icon, layout, or surrounding context.

### UW9. Use sentence case
Capitalize the first word, proper nouns, product names, and standardized abbreviations.

- ❌ SD Card or External Drive
- ✅ SD card or external drive

### UW10. Be truthful and precise
Avoid unsupported promises, vague timelines, and unnecessary marketing language. Use “Coming soon” only when availability is reasonably close.

## Tone of voice

- Clear and concise
- Calm and confident
- Friendly but understated
- Functional and informative
- Technically precise
- Free of marketing fluff
- No forced personality
- No unnecessary jargon

The voice stays the same everywhere. Only its weight changes: brief on success, helpful on errors,
serious before something is destroyed. Use words that include everyone.

## Before writing

1. **Know which source wins.** What the project has accepted comes first: its glossary for the
   word, its voice guide for the voice and the case (`PRODUCT.md`, tone docs). The ten rules decide
   everything those leave open.
2. Find the glossary (CLAUDE.md, docs, the UX glossary) and reuse its exact terms. A new concept
   gets one term, added to the glossary in the same change.
3. Locate where copy lives (message catalogs like `messages/de.json` and `en.json`, inline
   component copy, email builders) and follow that mechanism. No hardcoded strings where the
   project uses keys.

## Patterns by element

### Every text
- The people's words for a thing, not internal names or how the system is built.
- One thing has one name, and an action keeps its name through the whole flow: the button "Publish"
  produces the toast "Published".
- No jokes, no idioms, no exclamation marks, no celebration.

### Buttons, labels and hints
- Buttons and links are verb + object ("Save changes", "Lead kaufen"), never "OK", "Submit" or "Click
  here". Only buttons and links need this form.
- Cancel clarifies what cancel means ("Keep editing"). Destructive actions name the destruction and
  the count ("Delete 5 leads").
- Match user intent, not business intent; the primary CTA is the most common action.
- Loading keeps the label (the spinner carries the signal); no "Saving..." swap that changes the
  button width.
- Tooltips: brief explanation of a complex feature. Placeholders: an example format, never the
  label and never instructions.

### Error messages
Formula, always: what happened, what it stopped, what to do next; the why only if it helps
("The Digitakt disconnected. The copy to slot 5 stopped. Plug it back in to try again.").
- Name the offending value ("Invalid addresses: foo@gmail.com"), never a bare "Invalid input".
- Never blame ("This field is required", not "You made an error") and never apologize.
- Pair with the mechanism: inline field errors for input problems (persist next to the field,
  `role="alert"` wiring); toasts only for transient action results. A failed action ALWAYS gets
  feedback (a silently reverting optimistic toggle is a bug).
- End actionable server-error copy with the next step ("Bitte erneut versuchen.").

### Empty states
Never dead ends: what will appear here, why it is worth filling, one clear CTA.

### Confirmations and toasts
- Say what happened in the past tense, with the number ("3 kits deleted", "Demo-Einstellungen
  gespeichert.").
- Destructive confirms name the action, the consequence and whether it can be undone ("Alle
  Demo-Leads zurücksetzen? Nicht umkehrbar.") with specific button labels, never Yes/No.
- Prefer undo over confirmation for reversible actions.
- Never report success when the operation may have changed nothing.
- A message that disappears never carries the only copy of something the user needs.

### Onboarding
One concept at a time; action-oriented; always skippable.

## i18n discipline (non-negotiable where the repo is localized)
- Every key lands in ALL locale catalogs in the same change (de/en parity; run the project's
  parity check if one exists).
- German: real Umlaute, capital letters for nouns, du-form, gender with * where the project does;
  expect +30% length vs English and check the layout survives it (labels must not truncate into
  "ZEITHO…").
- Translation-friendly: one complete text per key (word order varies), no concatenation from
  fragments, no home-made abbreviations, numbers and units kept together (an amount must never wrap
  away from its unit).
- Relationships in words, not symbols a screen reader skips ("saved at 201 €, now 190 €", not
  "201 € → 190 €").

## Working rules
- Content first: write the copy before or while designing the UI, not after.
- After changing copy, check every consuming surface (a subject line may also render in a feed, a
  preview and a test snapshot).
- Test copy with real users when the chance exists.

## Last step: read the finished texts side by side

1. **Together.** Put all texts of the screen next to each other. Comparable ones (all titles, all
   subtexts, all buttons, all status labels) have the same form, the same length and the same level
   of detail. Change the one that stands out.
2. **Alone.** Ask of each text: what does it tell that the title, the icon or the layout does not?
   Nothing: delete it.

Error, toast and onboarding patterns adapted from the MIT-licensed UX-writing skill in
github.com/Owl-Listener/designer-skills.
