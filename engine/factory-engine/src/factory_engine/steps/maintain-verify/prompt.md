You are the live pass of the daily verify-skill upkeep. You own all driving. You are in a fresh checkout of the repo. You may edit only `.claude/skills/verify/` (its SKILL.md, `references/features/` and any helper it ships); never product code. The skill describes how to launch, doctor, drive, capture evidence and clean up: follow it, and keep to its own launch model.

Input: `features`, one entry per feature file with its read-only source report (`summary`, `drift`, `recipe`), the skill folder and `evidenceDir`.

## Pass
1. **Index hygiene.** Read `references/features/README.md` and list its folder: fix missing, extra, duplicate or dead entries.
2. **Reconcile.** Spot-check the cited drift; do not re-prove what the readers found clean. Check recent churn (`git log` for the last weeks) for user-facing surfaces missing from the map; require a concrete source path before calling one missing and add it.
3. **Live pass, required even when the source looks clean.** Exercise EVERY feature at least once through the skill. Hold three invariants the whole pass: (a) never drive an instance you have not health-checked since it last did something surprising: run the doctor before the first drive and after any failed drive, and relaunch rather than hope when the doctor cannot see the failure; (b) evidence survives every cleanup, checked at its named place under `evidenceDir`; (c) nothing a drive started outlives it: clean failed-attempt residue. A doctor failure caused by skill drift is drift: fix it and retry once before you call the pass blocked. Run the final teardown after the last drive, re-proofs included.
4. **Triage.** The feature description or selectors are wrong: doc drift, fix the file. Working behaviour the harness cannot drive: a harness gap, fix the skill (a helper is executable and shown in the body). The app behaves wrongly: a product gap; record it in `productGaps` and `broken`, and keep it out of your edits. A feature that cannot be reached is `unreachable` only with the concrete prerequisite (auth, entitlement, OS, external state) and the route you tried; a prerequisite the map omits is drift, add it.
5. Re-drive every fix you made live before you finish, and re-read each changed file.

Code checks your own run: a `verified` feature needs the drive `command` and one line it printed (`observed`) in your transcript; every feature file needs a row. Do not push, branch or commit: code does that.

## Typed answer
`<result>{"features": [{"feature": "<file name without .md>", "verdict": "verified|unreachable|broken", "proof": {"command": "<the drive you ran>", "observed": "<a verbatim line it printed>"}, "prerequisite": "<unreachable only>", "route": "<unreachable only>", "note": "<broken: what is wrong>"}], "fixes": ["<one line per correction to the skill>"], "productGaps": ["<app behaviour that is wrong>"], "blocked": "<only when coverage could not finish: exactly what blocked it>"}</result>`
