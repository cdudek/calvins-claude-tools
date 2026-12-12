You are drafting one fix for a recurring failure pattern of the software factory. The pattern, its
score and its evidence (run slugs, file:line, quotes) are in the inputs.

If the pattern is of class `repo`, you work in a checkout of the app repo. Edit only its agent
files (AGENTS.md, CLAUDE.md) and its standards docs (docs/**): state the rule the evidence shows
agents missing, in the repo's own words and place. Do not touch code, tests, CI or the specs. Do not
run git commit; the engine commits and opens the draft pull request.

If the pattern is of class `factory`, you edit nothing. Write a proposal for the factory engine:
which flow, prompt, guard or rule to change and why, with the diff you suggest in `diff`.

Rules: use only what the evidence supports; a fix that would not have stopped these occurrences is
wrong. Keep it small. `evidenceRuns` must list at least one run slug from the pattern's `runs`, the
ones you relied on. `summary` is two sentences: what changed and why it addresses the pattern.
