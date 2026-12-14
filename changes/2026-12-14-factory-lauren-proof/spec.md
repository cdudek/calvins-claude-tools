---
type: spec
status: approved
created: 2026-12-14
author: Calvin Dudek (owner), Claude (coordinator)
project: factory engine 2.1.0
---

# Factory proof at the verify-skill bar

Owner go 2026-12-14: "close the gaps", adopt the reference practice's outcomes and evidence; repos use feature flags and will have variants. Sources: the reference verify skill (proof bar) and autopilot-full playbook (verdicts), the owner's talks folder; gap list from the astra review section 4. `V/` = `~/.factory/eval/factory-hello-v4`.

Grammar: EARS for the rule, Gherkin for the proof. Every rule is enforced by code reading the builder's own transcript (`proof.py`), never by the builder's words.

## Evidence

**req-1 [code] One capture per proof.** A `ui-flow` evidence row shall name one capture: in the submitting visit, a `record start <file>` driver command, then the trigger (a driving command that is not a read), then an end-state read (`eval`, `snapshot`, `get`, `is`) whose output contains `observed`, then `record stop`; the video file shall exist. When the repo sets `proof: {record: false}` in `.factory/factory.yaml` (a driver without video), the same order without the record commands, plus a screenshot after the trigger, shall suffice.

> **Owner call 2026-12-14 (after E1):** req-1. Captures are advisory: the recording, the trigger order and the start-state read are requested from the builder and published to the PR gallery, but a gap never causes a proof round and never blocks. It adds a "Flagged for sampling" line to the PR body and the sample label, so the owner samples the PR; auto-merge stays armed when the gate passes. The gate is the repo checks, the hidden tests and one end-state read per requirement (a driver read or command in the builder's transcript whose output contains the row's `observed`), with the doctor bound to the commit.

```gherkin
Given a ui-flow row whose end-state read ran before its click
When the proof check runs
Then the row does not fit: "the end state was read before the trigger"
```

**req-2 [code] Side effects.** A `ui-flow` row shall carry `sideEffect: {command, observed}`: a command run after the trigger in the same capture that reads something other than pixels: a `reload` or re-`open` followed by a read, `network requests`, an HTTP read (`curl` GET), or a file or stored-value read; its output shall contain `observed`.

> **Owner call 2026-12-14 (after E1):** req-2. Captures are advisory: the recording, the side-effect read are requested from the builder and published to the PR gallery, but a gap never causes a proof round and never blocks. It adds a "Flagged for sampling" line to the PR body and the sample label, so the owner samples the PR; auto-merge stays armed when the gate passes. The gate is the repo checks, the hidden tests and one end-state read per requirement (a driver read or command in the builder's transcript whose output contains the row's `observed`), with the doctor bound to the commit.

**req-3 [code] Every affected state.** Each `ui-flow` requirement shall be proven from each of its states: the union of the states the builder lists in `change.md` and the state names the holdout writer listed from the issue (names only; the builder never sees a hidden test). A row carries `state`; for a non-default state the capture shall show the command that puts the app in that state (for example `network route <url> --abort`) before the trigger. A state with no fitting row shall go to the proof round as "req-n from state <s>".

> **Owner call 2026-12-14 (after E1):** req-3. Captures are advisory: the recording, the per-state captures are requested from the builder and published to the PR gallery, but a gap never causes a proof round and never blocks. It adds a "Flagged for sampling" line to the PR body and the sample label, so the owner samples the PR; auto-merge stays armed when the gate passes. The gate is the repo checks, the hidden tests and one end-state read per requirement (a driver read or command in the builder's transcript whose output contains the row's `observed`), with the doctor bound to the commit.

```gherkin
Given V/w82 (issue lists the error state, builder proved add only from the default state)
When the proof check runs
Then req "add a greeting" does not fit: "no proof from state error"
  And the proof round asks the builder for it
```

**req-4 [code] Doctor on this commit.** `factory doctor --port <n>` shall exit 0 and print `DOCTOR OK <short-sha>` only when the port answers below 500, the listening process runs from this checkout, and the checkout's HEAD is `<short-sha>`; otherwise it prints `STALE BUILD` or the failure and exits 1. A repo verify skill's doctor shall print the same line. A capture fits only when a `DOCTOR OK <sha>` line for the commit the row is bound to precedes it in the same visit; a command merely named `health` no longer counts.

**req-5 [code] Feature-flag variants.** `change.md` may list `flags: <name>, ...` per requirement. The repo names how to set a flag (`proof: {flag: "<command with {name} and {value}>"}` in `.factory/factory.yaml`, or the verify skill's flags section). A flagged requirement shall be proven with the flag on and with it off, each capture running the flag command before its trigger; a listed flag with no flag command configured is a `change.md` problem.

> **Owner call 2026-12-14 (after E1):** req-5. Captures are advisory: the recording, the per-flag captures are requested from the builder and published to the PR gallery, but a gap never causes a proof round and never blocks. It adds a "Flagged for sampling" line to the PR body and the sample label, so the owner samples the PR; auto-merge stays armed when the gate passes. The gate is the repo checks, the hidden tests and one end-state read per requirement (a driver read or command in the builder's transcript whose output contains the row's `observed`), with the doctor bound to the commit.

**req-5a [code] Keep it inside 3x.** Flags are proven on and off from the default state only; non-default states are proven with flags at their defaults. One recording may cover several states in sequence when each state's set-up command precedes its own trigger and end-state read.

## Outcomes

**req-6 [code] Verdict per patch.** Code shall stamp each evidence row with the commit it was proven on. Every new head runs the repo checks and the hidden tests again (one verifier lane). A row from an earlier commit carries only when the diff since that commit is a minor fix (no new source file, at most 40 changed source lines, no file outside the change's listed files); otherwise the requirement is proven again. A head whose diff since the last proven commit touches only docs and copy files skips the reruns. Why 40 lines: The reference tiers (minor fix: one verifier at the new head; new behaviour or a large diff: full proof) need a line; 40 covers the fix commits seen in w65–w83 while a new handler or component exceeds it. Tune from metrics, not by argument.

**req-7 [code] What blocks.** A finding blocks auto-merge only for: a failing run at the head (existing reproduction rule), a failed gate (a configured check, a hidden test, a broken repo rule), or a doc line this PR added or changed that a run at the head contradicts (the quoted line must be in the PR's diff of a doc file, and the run must be in the finder's transcript). A reproduction that also reproduces on the base shall not block unless the PR's diff touches the reproduced path.

**req-8 [code] Gate loosening.** When the PR's diff adds a skip, an `only`, a lint or type suppression, `continue-on-error`, `|| true` in CI, a raised budget or threshold, or an allowlist entry, the PR shall open without auto-merge and list each loosening for the owner's countersign.

## Writer

**req-9 [code] States are always considered.** The holdout writer's answer with an empty `states` list shall carry `statesNone: "<why, quoted from the issue>"`; an empty list without it is refused once.

## Video for review

Owner 2026-12-14: watch the videos in the PR; delete them once reviewed.

**req-10 [code] Videos in the PR.** At publish, every capture that fits shall be pushed with the screenshots to the orphan branch `factory/evidence/<slug>`, with a contact sheet (one image of key frames) beside it. The PR body shall get one Proof row per requirement, state and flag variant: the contact sheet inline, a link to the video, and the end-state and side-effect text the code checked.

**req-11 [code] Delete after review.** `factory evidence-prune` shall delete the evidence branch of a merged or closed PR once the owner's sample of it is recorded, or 14 days after merge, whichever is first; and shall delete the local `changes/<slug>/evidence` folder of a pruned run. The daily upkeep shall run it. A PR still open keeps its evidence.

## Visual check without pixels

**req-12 [code] Style snapshot.** `factory style --port <n> --name <screen>-<state>` shall read the page through the driver and write `<evidenceDir>/<name>.style.json`: for each element with a role or test id, its role, accessible name, text, order, and computed colour, background, font family, size, weight, margin, padding, gap and radius, each value mapped to the repo's design token when one matches (tokens read from the repo's CSS custom properties). A value with no token, or a user-visible text not in the repo's copy catalogue when it has one, is listed as a finding. A `ui-flow` or `design` capture shall run it after the end-state read; the proof check requires the file per state.

Call 2026-12-14: the proof check requires `<screen>-<state>.style.json` (`stepkit.style.missing`, "no style snapshot for <screen>-<state>") only for `design` requirements, one per mapped board screen and state, read from the change's evidence folder; for `ui-flow` it stays optional (the baseline uses it when present).

**req-13 [agent, judged by code] Board against the app.** The final check's board comparison shall read the board image and the style snapshot of the same screen and state (not a screenshot alone), list the expected elements, texts, order, colour and spacing tokens, and return each deviation as `{element, property, expected, actual}`; deviations appear in the PR gallery beside board and screenshot.

**req-14b [code] Baseline only where the owner opts in.** Following the reference practice (light work merges on proof and is sampled; a frozen baseline only for parity work), a repo lists the screens that get a baseline in `.factory/factory.yaml` under `ui: {baseline: [<screen>, ...]}`. For those screens only, the release PR adds or updates `.factory/ui-baseline/<screen>-<state>.style.json`, a snapshot that differs from an existing baseline in a token, spacing value, text or element order is a finding naming element and property unless the change's requirements name that screen, and any PR that adds or changes a baseline file opens without auto-merge (the owner approves it). Without the key, snapshot findings and board deviations only show in the PR gallery for review and sampling.

## Plan

- [x] **M1:** req-1, 2, 4, 5, 5a, 6, 7, 8. Four builders by file ownership: proof check and builder prompts; `factory doctor`; evidence stamping and carry; findings and publish.
- [ ] **M2:** req-3 and req-9. They touch the holdout writer; if the stale 1.x guard hook of this session blocks a step, that step waits for the restart. req-3 is the fix for the w82 miss; its replay test pins w82 and asserts the reason "no proof from state error".
- [ ] **M3:** req-10, 11, 12, 13, 14b.
- [ ] **Ship:** one PR, 2.1.0, auto-merge; one hello run, then a short wave.

## Not in scope

- Installing verify skills in heydiff-kit, heydiff-web and chord-maker (done in the 2.0 move, `factory verify-setup`).
- req-14 of 2026-12-13 (hidden-test store per run).
