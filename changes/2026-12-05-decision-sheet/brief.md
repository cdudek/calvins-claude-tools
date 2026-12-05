---
type: brief
status: approved
created: 2026-12-05
author: owner
project: factory
---

# Decision sheet rules (factory 1.7.0)

Owner feedback 2026-12-05: "the decision sheet sucks". The current sheet opens with a change id only, shows `Owner decides` as the only option, puts diagnostic codes in the question, mixes owner actions with agent work and standing rules, and counts things nobody can act on ("0 waiting, 0 run").

These rules apply to the agent instructions AND the sheet generator (`task-step.py`, `factory-board.py`, references). Generated wording, answer handling and approval behaviour must agree. The owner also asked to carry the general ideas (identity header, ask first, labelled bullets, routing, short, verified) into the other owner-facing documents: the board, the end message, kickoff, goal briefing, status, retro.

## Decision sheet generation instructions

- **Purpose:** Create a sheet the owner can understand while managing several projects and sessions. The first screen must explain which project this concerns, why attention is needed, and what to do next.
- **Human readability:** Keep the sheet short, simple, and easy to scan. Use labeled bullets instead of long prose; put supporting detail behind links. Section 7 defines the writing rules.
- **When to apply:** Apply these rules whenever a decision sheet is created, regenerated, reopened, or handed over. Include the same project and change identity in the message announcing it.
- **Implementation:** Apply the rules to both the agent instructions and the sheet generator. Generated wording, answer handling, and approval behavior must agree.

## 1. Verify context before writing

- **Source of truth:** Read the current plan, recorded decisions, open items, and available session metadata. Check whether items are still unresolved before presenting them.
- **Evidence:** Distinguish observed facts, recorded owner decisions, inferences, and unknowns. A pasted historical sheet is not proof of the current release state.
- **Freshness:** Record the source revision or snapshot and when status was last verified. A new sheet-generation timestamp must not imply that historical evidence was rechecked.
- **Missing information:** Retrieve information available in project records. Label anything still unavailable; never invent session links, paths, timestamps, estimates, or release readiness.
- **Existing decisions:** Reuse the owner's recorded preferences. Ask again only when circumstances have materially changed, and explain the change.

## 2. Start with project identity and purpose

- **Title:** Use `[Project] — [Release or feature] — Decisions needed`. A change ID alone is insufficient.
- **Project and repository:** State the product name and repository. For work spanning repositories, name the primary repository and the other affected repositories.
- **Change and milestone:** Include the change ID and a plain-language milestone name. Example: `2026-11-24-v1-beta · M13: final release check`.
- **Sheet:** Give the absolute sheet path or canonical document URL as a clickable link, plus its revision identifier.
- **Origin:** Give the originating session name and link, and the worktree name or path. Session and worktree identify different things; include both when available.
- **Timestamp:** Show when the sheet was generated, using weekday, date, and 12-hour time in `Europe/Berlin`, with the applicable CET or CEST label.
- **Purpose:** In at most two sentences, explain what the work delivers and why this sheet needs attention now.
- **Status:** State what is blocked, the specific answer or action it needs, what can continue meanwhile, and the next step after an answer. Distinguish a blocked task from a blocked release.
- **Changes since last review:** On later revisions, briefly name new questions, changed recommendations, completed actions, and consequential changes.

## 3. Route each item to the right place

- **Decisions needed:** Include choices that require the owner's preference, business judgment, or authorization. Explain why the agent cannot resolve each one under existing authority.
- **Your actions:** Include actions requiring the owner's account access, credentials, or personal review. Separate these from choices about what should happen.
- **Agent work remaining:** Keep debugging, preparing commits, repairing test connections, and other authorized engineering work with the agent.
- **External dependencies:** Identify the responsible party and what evidence or event will unblock the work. Do not present waiting as a choice unless the owner has a real alternative.
- **Previous decisions:** Put standing rules and already-answered questions under `Previous decisions and standing rules`, with their source and date.
- **Deferred work:** Name what remains unfinished, who owns it, its acceptance criteria, and when it will be reconsidered. Deferral does not mean completion.
- **Factory defects:** Label problems in the factory explicitly. Investigate and repair them within existing authorization; escalate only the specific missing access, authority, or scope decision.
- **Failed checks:** Preserve required checks. A faulty check needs an evidenced repair; shipping with a known failing required check must not be invented as a convenience option.

## 4. Make every decision answerable

- **Question:** Use a plain-language question of at most 15 words. Keep diagnostic codes and internal references out of its wording; retain a separate visible answer token such as `D1`.
- **Context:** Use at most two sentences to explain the issue, its consequence for the project, and why the owner is needed.
- **Options:** Offer two or three genuinely available choices when alternatives exist. Each option must name an executable outcome and its consequences. `Owner decides` is not an option.
- **Recommendation:** Mark one option `(recommended)` when the evidence supports it, with a one-line reason. If facts or the applicable decision policy prevent a recommendation, explain that and require an explicit answer.
- **Recovery policy:** Follow the repository's Decision4 rules where applicable. A 🔴 Answer decision presents evidence and challenges for the named decision-maker, without a recommendation.
- **Single available path:** Present the actual action or a precise authorization request. Do not manufacture an alternative to satisfy an option count.
- **Tradeoffs:** Explain relevant scope, quality, cost, delay, or recovery consequences. Label unestimated effort explicitly; do not invent duration or call an issue acceptable for beta without evidence or an existing owner decision.
- **Next step:** State who will act and what they will do after each choice. An answer authorizes the described next step; it does not prove that step has succeeded.
- **References:** Put milestone, requirement, and item IDs on a final `Refs:` line. Link relevant evidence and place code-level diagnostics beneath the main explanation.

## 5. Organize actions by urgency and dependency

- **Order:** Within owner actions, show `Blocked now` first, then actions required before the release PR, before merge, or before deployment. Use the actual deadline for each action.
- **Action detail:** Every action names the responsible person or agent, concrete next step, affected project, timing or dependency, and observable completion condition.
- **Commands:** Include an exact command and working directory only when verified and appropriate for the owner. Never present `cd ...` or an incomplete command as executable.
- **Agent limitations:** If an approval system blocks an agent action, identify the exact action and stated reason. Prepare the work first, then ask for the smallest necessary owner action; a refusal alone does not make all remaining work the owner's responsibility.
- **Related items:** Combine overlapping instructions into one coherent task while preserving all requirements and source IDs. Show dependent steps in order rather than losing them through deduplication.
- **Credentials:** Direct the owner to the approved secure setup flow. Never ask them to paste secret values into the sheet or chat.

## 6. Explain answering and approval

- **Answer location:** State exactly where to respond: a selected option line in the review surface, the originating chat, or a supported command in a named working directory.
- **Answer syntax:** Show one valid example using the actual interface. Verify command names and syntax; do not invent shorthand such as `answers D1=A`.
- **Custom answers:** Explain the supported way to give a different answer or request clarification. Keep the question open if the response does not resolve it.
- **Approval scope:** List the specific recommendations accepted by blanket approval. Only explicitly marked recommendations qualify; questions without one remain unanswered.
- **Boundaries:** Explain whether the sheet concerns a decision, a plan revision, or a release authorization. Approval must not silently complete checklist items, reapprove previous decisions, merge code, or deploy a release.
- **Identity:** Bind each response to the project, change, stable item ID, and sheet revision. Display tokens such as `D1` must not become the sole identity when sheets are regenerated.
- **Stale or conflicting answers:** Detect changed options, outdated revisions, and conflicting responses. Identify the affected decision instead of silently applying an answer to different work.
- **Confirmation:** After recording an answer, report what was accepted, what happens next, and what remains unresolved. Explain how the owner can change a recorded decision through the supported interface.

## 7. Keep it short, simple, and easy to scan

- **Ten-second check:** The owner must be able to find the project, requested action, and answer method within ten seconds of scanning.
- **No long prose:** Use short, labeled bullets instead of narrative paragraphs. Keep one idea per bullet, normally one sentence and never more than two short sentences.
- **Plain language:** Use familiar words and active verbs. Aim for sentences of 20 words or fewer. Explain necessary jargon and put IDs after their meaning.
- **Lead with the ask:** Put the decision or action first, followed by only the context needed to understand it. Remove repeated context, filler, and narration of the agent's work.
- **Short opening:** Keep the top summary within 150 words. Include compact identity lines, current status, the immediate request, and how to answer.
- **Decision format:** Use a question of at most 15 words, up to two context sentences, and one sentence per option. Add a brief recommendation and reason where permitted, then the next step and references.
- **Decision length:** Target at most 120 words of main text per decision. Link supporting evidence and split independent questions into separate decisions.
- **Essential consequences:** Keep material risks, tradeoffs, and approval scope visible. If these require exceeding the word target, use additional short bullets rather than hiding them.
- **Sections:** Use H2 headings and bold bullet labels. Avoid nested lists and wide tables; keep related facts together.
- **Section order:** Use `Context and status`, `How to answer`, `Decisions needed`, `Your actions`, `Agent work remaining`, `External dependencies`, `Deferred work`, and `Previous decisions and standing rules`. Omit empty sections.
- **Counts:** Use named categories, such as `2 questions awaiting your answer` or `8 actions required before release`. Explain what a counter counts and omit unhelpful zero counts.
- **Accuracy:** Derive counts from the displayed categories. When several records become one grouped action, distinguish action groups from underlying records if both counts are shown.
- **History:** Show consequential previous decisions and link the full record. Use wording such as `80 previous decisions recorded`; describe them as automatic only when that is verified.
- **Supporting detail:** Put logs, code snippets, full paths, and historical records behind descriptive links or expandable details. Keep exact commands visible when the owner needs to run them.

## 8. Worked example (anonymised)

The sheet that triggered this brief, with names replaced:

- **Identity:** product `Acme`, primary repository `acme-web`, change `2026-11-24-v1-beta`, milestone `M13: final release check`.
- **D1 was a factory defect, not an owner decision:** the test-integrity add-only check counted a closing `}, property);` of a top-level `evaluate(fn, arg)` call as a timeout, and a `<top of file>` testChanges entry had no removal path, so deleting a dead e2e helper could not pass. It must go to "Agent work remaining" (factory repair), never offer shipping with the failing test.
- **D2 question:** `Should we run a final visual review of the complete release candidate?` Options: a release-wide review (recommended: none ran on the integrated candidate; effort not estimated), or accept the per-milestone reviews with the three visual leftovers explicitly deferred.
- **Actions:** GitHub App registration and its permissions (two records) become one task; secrets and scheduler jobs are dependent steps after it; reviewing four draft blog posts stays its own action with approve/revise/drop per draft.
- **Agent work:** the cross-client test wiring and a commit the classifier refused stay with the agent, with the exact refused action named if the owner must step in.
- **Standing rule:** "local merge while CI billing is broken" is a recorded rule with date, not a release action.

## 9. Completion check before presenting

- **Readability:** Can the owner find the project, ask, and answer method in ten seconds? Rewrite long prose, repeated explanations, and unexplained jargon before presenting.
- **Orientation:** Can the owner identify the project, repository, release, originating session, and exact sheet without opening another conversation?
- **Actionability:** Does every question require owner judgment, and does every option describe a real outcome?
- **Ownership:** Are technical work, owner actions, dependencies, and standing rules separated correctly?
- **Evidence:** Are recommendations justified, unknowns visible, and current status verified?
- **Consistency:** Do counts, grouped items, deadlines, and release claims agree with the underlying records?
- **Answer handling:** Are the answering instructions supported, approval boundaries explicit, and responses bound to the correct item and revision?
- **Release integrity:** Does the sheet preserve required checks and distinguish selecting work from completing it?
- **Publication:** Present the sheet only after these checks pass. Resolve fixable gaps first; make any remaining missing information explicit in the affected item.
