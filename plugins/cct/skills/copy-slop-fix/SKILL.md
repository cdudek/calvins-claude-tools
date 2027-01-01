---
name: copy-slop-fix
description: 'Edits a draft so it stops reading as AI-written: reviews it for its reader, scores it with a regex checker for AI vocabulary, sentence patterns, punctuation, three-item lists and unsupported proof, rewrites, gets a second pass from a different model family (Codex for a Claude draft, Claude for a GPT draft), and checks again. For READMEs, landing pages, emails and scripts; the checker is English only. Use when the user says "de-slop this", "antislop", "humanize this", "does this sound like AI", "remove the AI tells", "slop check", or "run slopmonster".'
allowed-tools: "Bash(python3 */copy-slop-fix/scripts/*) Bash(bash */copy-slop-fix/scripts/*) Bash(DESLOP_WRITER=* bash */copy-slop-fix/scripts/*) Read Write Edit Grep Glob"
user_invocable: true
metadata:
  version: 1.0.0
  author: calvindudek
---

# Fix AI slop in copy

Edit a draft for its reader and purpose, find the patterns that make text read as
machine-written, get a second pass from a different model family, and check again.
Works on READMEs, landing pages, emails and scripts. Ported from SlopMonster (MIT);
see [references/sources.md](references/sources.md). Interface text (labels, buttons, dialogs,
errors) is written and judged by `cct:ux-copy-write`: run that one first.

A 5/5 score means no scored pattern matched. It does not mean the copy is clear or true.

The checker rules are **English only**. For German copy, run steps 1 to 4 as an
editorial review without the score, and lean on the pattern catalogue by meaning.

The user input is: $ARGUMENTS

## Prerequisites

| Requirement | How to check | If missing |
|---|---|---|
| Python 3 | `python3 --version` | Install Python 3. The checker uses the standard library only. |
| A rival-family CLI, for step 3 only | `codex --version` (Claude draft) or `claude --version` (GPT draft) | Skip the CLI: paste the prompt from the script's output into the other family's chat, or report the pass as not done. |

## Step 1: Establish the context and run the checker

Identify the reader, the format and what the reader needs from the text, from the
user's brief and the draft. Ask one focused question only when missing context would
change the edit.

A README explains what the project does, how to use it and its limits. A sales page
may open on a problem. An email may open on the request.

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/deslop.py draft.md
python3 ${CLAUDE_SKILL_DIR}/scripts/deslop.py page.html
python3 ${CLAUDE_SKILL_DIR}/scripts/deslop.py page.html --view view-site
python3 ${CLAUDE_SKILL_DIR}/scripts/deslop.py --text "paste a draft"
```

The checker scores five categories: vocabulary, sentence patterns, punctuation,
three-item lists and possible unsupported proof. Each category with a match costs one
point. Below 5/5 it exits 1. Empty input also fails. For Markdown pass the file path,
so code and quoted specimens are skipped.

## Step 2: Review and rewrite

Read [references/principles.md](references/principles.md) for the editorial checks and
[references/signs-of-ai-writing.md](references/signs-of-ai-writing.md) for the pattern
catalogue. [references/worked-example.md](references/worked-example.md) shows a full
before and after.

Work in this order:

1. **Purpose and structure.** Answer the reader's first question early. Remove
   duplicate hooks and curiosity gaps. Keep each paragraph on one useful point.
2. **Meaning and evidence.** Each sentence adds information and follows from the one
   before. Keep conditions on claims. Remove empty contrasts, repeated metaphors and
   comparisons that explain nothing. Preserve facts, technical behaviour and the
   author's position.
3. **Wording and rhythm.** Work through the checker findings and replace vague words
   with direct ones. Read adjacent sentences together for repeated shapes. Keep
   useful lists and punctuation.

Do not manufacture personality: no added opinion, mistake, fragment or quota of short
sentences, and no number added to every claim. Use only facts the author supplied or
that you verified.

The checker can flag valid language: read the match before changing it. Never hide
prose in code formatting to raise the score. If a necessary phrase still triggers a
rule, tell the user why it stays.

## Step 3: Request a second editing pass

Use a different model family from the one that wrote the draft, and inspect its
suggestions before accepting them.

| Draft written with | Command |
|---|---|
| Claude | `DESLOP_WRITER=claude bash ${CLAUDE_SKILL_DIR}/scripts/cleanse.sh draft.md > cleansed.md 2> notes.txt` |
| GPT / Codex / ChatGPT | `DESLOP_WRITER=gpt bash ${CLAUDE_SKILL_DIR}/scripts/cleanse.sh draft.md > cleansed.md 2> notes.txt` |
| Gemini | Either command; it picks an installed rival CLI. |

The script sends [references/cleanse-prompt.txt](references/cleanse-prompt.txt) plus the
draft to the CLI's configured model. Standard output is the edited copy, standard error
the change notes.

Check the exit status. 124 is a timeout (raise it with `TIMEOUT=240`). 127 means no
rival CLI: the output is the prompt and draft, not an edit. Paste it into the other
family's chat, or report that the pass was not done and continue. Any other failure
must be resolved before using the file. A warning about a missing
`<<<SLOPMONSTER-NOTES>>>` marker means notes may sit inside the copy: inspect the tail.

## Step 4: Compare the edit and check again

Compare the result with the source: facts and commands unchanged, links and
placeholders intact, the opening right in context. Read the notes for deletions that
removed necessary information.

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/deslop.py cleansed.md
```

Resolve the findings without changing the meaning, and report justified exceptions.
The final editorial read is required even at 5/5.

If you change a regex, run `python3 ${CLAUDE_SKILL_DIR}/scripts/test_deslop.py`. If you
change the cleanse script, run `bash ${CLAUDE_SKILL_DIR}/scripts/test_cleanse.sh`.

## Factual claims

Never invent evidence: no customer counts, testimonials, ratings or results. When the
draft needs missing information, flag it with a placeholder such as `[needs number]`
and never publish an unresolved placeholder as a verified claim.

The proof rule only sees number-and-noun patterns and cannot tell whether a claim is
true. Use `--allow-proof` only after checking the evidence; it keeps the warning and
drops the score penalty.

## Output

Return the rewritten copy, or save the edited file as asked. Then up to five short
notes on substantive changes and the check results. Say whether the second model pass
completed. Keep unresolved claims and remaining findings visible. Never claim the edit
proves human authorship.
