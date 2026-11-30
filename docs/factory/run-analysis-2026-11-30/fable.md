# Factory run 0.15.4: state machine, locks, deadlocks

Scope: `plugins/factory` 0.15.4, read-only. Line numbers are `skills/run/scripts/task-step.py` unless a file is named.

How claims are marked:
- **[run]**: I ran the 0.15.4 scripts (a copy under `scratchpad/fable/bin/`) on a throwaway `git clone --shared` of the scratch clone (`scratchpad/fable/app`, own refs, the real ledger ref fetched into it). Nothing was written to the scratch clone, the app repo or the plugin.
- **[read]**: from the code only. **[unverified]**: inferred.
- Two sim patches in my copy, both flagged where used: `SIM_DIGEST` env stands in for the hidden-test digest (the hidden tests are not on this machine); later, a 3-line `drop` fix to get past D1 and see what comes next.
- The scratch clone's ledger already held someone else's simulated records (verify M5a/M6a at 19:21Z, `spec-26` at 19:26Z, 395 records). My numbers are from that ledger.

## 0. The real ledger in one screen [run, read-only script]

- 27 milestones, 113 tasks, 216 requirements, `continueOnOpen: true`, `integration` set, `hold` set, `goalTurns: 30`.
- 9 `launch` records, 4 different owner SHAs in 8.5 hours. 13 `decide` records.
- Merged into the local integration ref: M1 to M3b (imported), M4a, M4b. Built but not merged: M5a (4/4), M6a (2/2). Partly built: M5b 1/3, M6c 1/2, M6d 2/4, M13 1/8. Not started: 14 milestones.
- 16 open items: 2 owner-action, 1 credential, 10 requirement, 1 verify, 1 spec-conflict, 1 spec.
- `DELIVERED 11/216` at the integration tip: only M4b's requirements have a PASS at the tip's code.
- Six milestone branches (M5b, M6a, M6b, M6c, M6d, M13) do not contain the current approved SHA.
- The branch `integration/<slug>` is 176 commits behind `refs/factory/<slug>/integration`.

## 1. State machine

### 1.1 Flowchart

```mermaid
flowchart TD
  subgraph OWNER[Owner session]
    O1[write intent delta plan] --> O2[check-plan PLAN OK]
    O2 --> O3[approve: commit SHA]
    O3 --> O4[goal-brief: kickoff + goal line]
    O4 --> O5[owner pastes claude + /goal]
  end
  O5 --> H0[SessionStart hook sync-scripts: rewrites .factory]
  H0 --> L1[launch]
  L1 --> P1[preflight]
  P1 -->|fail 1| P1
  P1 -->|fail 2: credential item| R0
  P1 -->|ok| R0[runnable]

  R0 -->|RUNNABLE M T| T0[target M once]
  T0 --> S1[start M T]
  S1 -->|setup fail x2: NEXT OPEN setup| IT[open item]
  S1 -->|START OK| B1[[builder agent]]
  B1 --> F1[finish M T]
  F1 -->|exit 3 PENDING| F1
  F1 -->|integrity or tests FAIL, builder n<=3| B1
  F1 -->|builder n>3: NEXT OPEN| IT
  F1 -->|inconclusive x2: suite item| IT
  F1 -->|merge conflict n<=1| B1
  F1 -->|conflict n>1: NEXT OPEN other| IT
  F1 -->|integrity NEXT DECIDE| DC[decide + refresh]
  DC --> F1
  F1 -->|FINISH OK accepted or nochange| R0
  R0 -->|RUNNABLE none| G1

  G1[gate M] -->|exit 3 PENDING| G1
  G1 -->|suite regress, builder n<=3| B1
  G1 -->|FAIL spent: NEXT OPEN| IT
  G1 -->|ok: gate record| V1[[verifier agent]]
  G1 -.risky.-> RV[[security review agent]]
  RV --> RV2[review PASS or FAIL]
  RV2 -->|FAIL n<=3| B1
  RV2 -->|FAIL n>3: NEXT OPEN security| IT
  RV2 -->|PASS| G1
  V1 --> V2[verify M --report]
  V2 -->|FAIL gap n<=5| GAP[gap task M-gapN via start/finish]
  GAP --> G1
  V2 -->|FAIL gap n>5: NEXT OPEN requirement| IT
  V2 -->|UNVERIFIED: requirement item| IT
  V2 -->|PASS| I1[integrate M]
  I1 -->|tip moved: merge tip, target --resume| G1
  I1 -->|no gate / no PASS / no security PASS| G1
  I1 -->|merged record| D0

  IT --> R0
  D0[done] -->|DONE CONTINUE| S1
  D0 -->|PENDING integrate| I1
  D0 -->|PENDING verify| V1
  D0 -->|PENDING drop| DR[drop M T]
  DR -->|DROP OK| V1
  DR -->|revert conflict: NEXT FIX, no counter| DR
  D0 -->|PENDING release| RM[release-merge]
  RM -->|REFUSED open items| D0
  RM -->|BEHIND x1, red check x2, ci wait 30 min| RM
  RM -->|HANDOFF| D0
  D0 -->|DONE PARKED: goal met| END1([PARKED])
  D0 -->|DONE SHIPPED: goal met| END2([SHIPPED])
  D0 -.turn clause.-> END3([INCOMPLETE])
  END1 --> OA[owner answers: plan revision + new approval]
  END3 --> O4
  OA --> O3
```

### 1.2 Nodes and edges

| Node | Kind | Out edges (output, exit code) | Where |
|---|---|---|---|
| `sync-scripts.py` | SessionStart hook | rewrites `.factory/*` in the session's repo, writes `~/.factory/manifest.json`; never fails | `hooks/sync-scripts.py:58-82` |
| `guard-scenarios.py` | PreToolUse hook | deny: hidden tests for non-verifier, `run_in_background` agents, serial test flags, production commands; each with `NEXT:` | `hooks/guard-scenarios.py:34-49, 67, 187-217` |
| `launch` | command | `LAUNCH OK` (0); no guard at all | 1857-1861, 2079 |
| `preflight` | command | fail 1: `NEXT: RETRY preflight` (1); fail 2: credential item, exit 0 | 1412-1439 |
| `runnable` | command | `RUNNABLE M T` / `RUNNABLE none` / `WAITING`; always 0 | 1449-1460, 569-600 |
| `target` | command | `TARGET OK sha` (0) or FIX (1) | 664-674 |
| `start` | command | `START OK` (0); setup fail: RETRY then `OPEN setup` (1) | 764-793 |
| builder | agent | commit SHA, or a report of what it could not do | `agents/builder.md` |
| `finish` | command | OK (0); PENDING (3); FAIL (1) with RETRY builder/conflict/flaky, OPEN, DECIDE, FIX | 998-1066 |
| `gate` | command | 0 + `gate` record; 3 PENDING; 1 with RETRY builder/flaky, OPEN, FIX | 1113-1159 |
| `review` | command | PASS (0); FAIL within ceiling prints `REVIEW OK ... fix round` (0); past ceiling FAIL (1) `NEXT: OPEN security` | 1188-1217 |
| verifier | agent | report with rows, `Tested revision`, `Holdout digest`, `VERDICT` | `agents/verifier.md:31-44` |
| `verify` | command | OK (0); FAIL (1) `RETRY gap` up to 5, then `OPEN requirement` | 1689-1742 |
| `integrate` | command | OK (0) + `merged` record; FAIL (1) with FIX (target, gate, verify, security, tip moved), OPEN (spec), RETRY (CAS) | 677-712 |
| `drop` | command | OK (0) + `dropped` per victim; FAIL (1) FIX | 1771-1800 |
| `decide` / `refresh` | command | OK; `refresh` conflict: RETRY/OPEN conflict | 1745-1758, 1831-1854 |
| `open` / `resolve` / `items` | command | `resolve` FAIL (1) when the kind has no evidence | 1325-1409 |
| `done` | command | CONTINUE (1), PENDING integrate/release/verify/drop (1), PARKED (0), SHIPPED (0) | 1602-1683 |
| `release-merge` | command | HANDOFF (0); REFUSED (1); RETRY ci-wait; OPEN paid/release/ci/owner-action | 1922-2023 |
| any command | wrapper | deadline 500 s: `FAIL deadline` (1); Abort: `<CMD> FAIL` + generic `NEXT: FIX correct the argument` (1) | 2099-2128 |
| `/goal` evaluator | Stop hook | met only on `DONE SHIPPED`, `DONE PARKED`, or INCOMPLETE after `goalTurns x milestones` turns | `goal-brief.py:388-399` |

Priority inside `done` (the only router): runnable, integrate, release, verify, drop, PARKED (items), verify (fallthrough), release (1636-1683). `done` never names `gate`, `review`, `resolve`, `target` or `preflight`.

### 1.3 Cycles and what bounds each

| # | Cycle | Bound | Enforced by |
|---|---|---|---|
| C1 | finish FAIL, builder, finish | 3 retries per task | ledger `attempt builder` (1025, 1041); then only a printed `NEXT: OPEN` |
| C2 | finish/gate exit 3, call again | 900 s per job | the job process itself (180); none if the job died (D11) |
| C3 | gate suite red, fix, gate | 3 per milestone, one charge per candidate code | 1084-1094 |
| C4 | inconclusive, rerun | 1, then `suite` item | 988-993 |
| C5 | review FAIL, fix, review | 3 FAIL rounds; 4th prints OPEN | state file only (1193-1195), not the ledger |
| C6 | verify FAIL, gap task, gate, verify | 5 per milestone, all requirements together | ledger `attempt gap` (1737); task ids stop at `gap5` (73) |
| C7 | integrate "tip moved", merge tip, gate, verify, integrate | none | nothing counts it (707-708) |
| C8 | done PENDING verify, verifier, verify OK, done | **none** | D2 |
| C9 | done PENDING drop, drop FAIL, done | **none** | D1 |
| C10 | release BEHIND 1, red check 2, ci wait 30 min | counted | 1986, 2003, 1909 |
| C11 | relaunch after INCOMPLETE | none; each relaunch resets the turn count | `goal-brief.py:394` |
| C12 | owner answers, revision, approval, launch | none (9 launches in the real run) | by design |
| C13 | preflight fail | 1, never reset after a resolve | 1428 |
| all | any loop the scripts do not bound | the goal's turn clause: 30 x 27 = 810 turns for this plan, judged by a small model from the transcript | `goal-brief.py:394-398` |

## 2. Writes and locks

### 2.1 Per command

| Command | Reads | Writes |
|---|---|---|
| every command | plan at `--approved` via `git show` (211, 221); ledger; on first use the progress log and git merge history | ledger `imported`, `merged`, `accepted`, `verify` (imported) (356-383, 1258-1282) |
| `launch` | nothing checked | ledger `launch` {kickoff, relaunch, owner} |
| `preflight` | plan `preflight`; runs each cmd under `scrub.sh` | `attempt preflight`, `open credential`, `resolve` |
| `runnable`, `done`, `release-merge` (via `sync`, `reconcile`) | plan `hold`, `ownerActions`, `ownerDone`; `gh pr view` for items with a PR | `open plan-next/owner-action`, `resolve`, `merged pr` (506-533, 615-635) |
| `target` | integration ref or `origin/<tgt>` (fetches) | `.factory/state/<M>.json` `target` (git-ignored, per worktree) |
| `start` | milestone branch head | task branch `<slug>-<M>-<T>`, worktree `.worktrees/<slug>-<M>-<T>`, runs `setup`, state `setup`, `attempt setup`, resolves `setup` items |
| `finish` | state target; task worktree; hand-back tests | job dirs `.factory/state/jobs/*`, `checkpoint`, `attempt builder/flaky/conflict`, merge commit `factory-merge: <name>` on the milestone branch, state `tasks/checked`, `accepted` or `nochange`, resolves builder/setup items, removes the worktree |
| `gate` | state target + reviews; suites both sides | baseline worktree `.worktrees/<slug>-<M>-baseline`, `checkpoint`, `attempt builder/flaky`, `gate` {codeSha, target, baseOid}, resolves the gate's builder item |
| `review` | state reviews | state `reviews` (only place the round count lives), `verify req=security`, `attempt security` |
| `verify` | report file, hidden-test digest under `~/.factory/` | `verify` per row + `*report*`, `open requirement` for UNVERIFIED, `attempt gap` |
| `decide` | revision commit, check-plan `--owner` | `decide` {revisionSha} |
| `refresh` | active task worktrees | merge commits on task branches, `attempt conflict` |
| `drop` | first-parent log | revert commits on the milestone branch, `dropped` {revert}, state `tasks` |
| `accepted` / `nochange` | nothing checked for `nochange` (1803-1810) | outcome record |
| `integrate` | state target; ledger gate, verify, security | `refs/factory/<slug>/integration` (CAS `update-ref new old`, 709), then `merged milestone` |
| `open` / `resolve` | ledger; for `resolve` the evidence per kind | `open`, `retry`, `resolve` |
| `release-merge` | `gh pr view`, `gh pr checks` | `handoff`, `open paid/release/ci/owner-action`, `attempt conflict/release_fix/ci`, `merged release/pr`; runs `gh pr update-branch --rebase` (1990) |
| `done` | all of the above | `open spec`, `resolve spec` (1627, 1634) |

Evidence key: `ledger.code_sha` = the tree without `changes/`, `plan.md`, `specs/` (`ledger.py:81-87`). `.factory/` is inside the key.

### 2.2 Locks and exclusivity assumptions

| Lock | What it protects | What it does not |
|---|---|---|
| Ledger CAS, 8 tries (`ledger.py:56-74`) | one append is atomic | read-then-act across commands; two sessions both act on the same `runnable` list |
| Integration ref CAS (709) | the ref itself | ref update and `merged` record are two steps (709, 711); a crash between them needs `target --resume` |
| One worktree per task (287-292, 781) | git refuses a second checkout of the branch | a second session gets `START OK ... reused` (793) and a second builder in the same directory |
| Milestone branch checkout (1002, 1772) | `finish` and `drop` run on the right branch | two sessions in the same worktree directory; index.lock errors are charged to the `conflict` budget (1053) |
| "One coordinator per plan" | **nothing**. No lease, no session id in `launch` | everything |
| `--approved` pinning (209-213) | plan content comes from a commit | requires the commit to be an ancestor of HEAD in every worktree (D9) |
| `superseding_launch` (239-256) | an old session follows a newer launch | follows the *latest* launch even when it is the *older* plan (D10) |
| `owner_guard` (258-268) | a different `--approved` must be a decided revision of the launch SHA | header says "one cheap guard, not a defence"; `launch` skips it (2079) |
| Protected paths (`check-plan.py:231-250`, `test-integrity.sh:393-402`) | builders and decided revisions cannot touch specs, CI, `.factory/`, plan | a commit the coordinator makes by hand off the task path, until the gate |
| Integrity check | per task at `finish`, per milestone at `gate` with `--checked` | commits made after the gate |
| Manifest `~/.factory/manifest.json`, last 5 hashes per file (`sync-scripts.py:40-55`) | a `.factory/` refresh commit passes integrity | a sixth plugin release, another machine, another user (O6) |
| Review rounds | state file `.factory/state/<M>.json` | lost with the worktree; another worktree starts at 0 (D8) |
| Deadline 500 s per call, 900 s per job (74-76) | a hung command | a job whose process died (D11) |

## 3. Deadlocks and livelocks

"In" = the real ledger is in this state now. "Near" = one or two steps away.

### D1. A drop whose revert conflicts can never complete [run] — IN
- **Where:** 1790-1795. `git revert -m 1` non-zero is always "conflicts", `NEXT: FIX revert <sha> by hand ..., then run drop again`. No counter.
- **Why it is a trap:** after the hand revert, `drop` runs `git revert` on the same merge again; git answers "nothing to commit" with exit 1; the script reads that as a conflict. No `dropped` record is ever written. Only `drop` can write one (2082-2083 offers `accepted` and `nochange`, not `dropped`).
- **Trace [run]:** `done` -> `PENDING verify` (M4a) -> verify OK -> `done` -> `PENDING drop M5a T36` -> `DROP FAIL ... CONFLICT (content)` -> hand revert committed -> `drop` -> `DROP FAIL ... nothing to commit` -> `done` -> `PENDING verify` (M5a, code changed) -> verify OK -> `done` -> `PENDING drop M5a T36` -> same failure, forever.
- **Fix (3 lines, tested in my copy):** treat "nothing to commit" as reverted and write the `dropped` record with HEAD. With it the walk went: drop T36, drop T35, verify M5a, `DONE PARKED 16 open`.
- **Also:** charge `budget("conflict")` on a real conflict; when spent, `droppable()` skips that task so `done` can park.

### D2. `done` falls through to `PENDING verify` with nothing to verify [run] — IN with `--scope`, masked without
- **Where:** 1664-1668. Reached when `go`, `integ`, `rels`, `ver`, `drops` and `its` are all empty and `miss` is not. It prints the same line as 1650-1653 for requirements that `verifiable()` just said are not verifiable. No counter. This is incident 1's symptom; 0.15.4 fixed one cause (1516-1520), not the fallthrough.
- **Trace [run]:** `done --scope M6a` -> `DELIVERED 0/7`, `DONE PENDING verify req-73,...,req-136`, `NEXT: run the verifier on M6a's own candidate` -> `VERIFY OK M6a 5 requirement(s) PASS` -> `done --scope M6a` -> identical output -> `VERIFY OK` -> identical. Attempt count in the ledger unchanged (19).
- **Three causes that reach it:**
  1. **No gate receipt at the head's code.** `integratable()` needs it (1579); `done` never says "gate". Any code-changing commit after the gate (the `.factory` refresh the kickoff orders, `templates/kickoff.md:20`; a merge of the tip; a drop) leaves a verified, ungated milestone.
  2. **A requirement two milestones cover (D12).**
  3. **A report-wide FAIL** with every row PASS: `retained_ok` refuses (1548-1550), nothing is "new" to verify, and the hint names `first_ms(miss[0])`, which can be a milestone with no branch (1524-1532).
- **Unscoped on the real ledger:** masked only because 16 items are open, so 1659 parks first. A plan with no open item and one ungated milestone loops.
- **Scoped runs (`goal-brief <M>`):** delivery is measured at the integration tip's code for an unmerged milestone (1615-1616), so its own PASS records never count; the only way out is `integrate`, which `done --scope` reaches only at 1673 after `miss` is empty. Circular.
- **Fix:** 1664 fires only when every milestone is built (the final-candidate case). Otherwise print `DONE PARKED` after opening one item that lists the `WAITING` reasons. Add a `gate` step to `done` (see F4). About 10 lines.

### D3. Items no command and no owner act can close [run] — IN
- **Where:** `evidence_for` ends in `return None` (1386) for kinds `other`, `ux`, `spec-conflict` without `--req`, `requirement` without `--req`, `release`/`ci` without `--pr`. `sync()` closes by `ownerDone` only kinds `owner-action` and `billing` (87, 527). Nothing else writes `resolve` for them.
- **Effect:** `task_blocked` (564) blocks the named task for good; `vetoes` (1895) blocks every release for good; `integratable` (1577) skips the milestone for good when the item has `M` and no `req`.
- **The scripts emit such items themselves:** a spent `conflict` budget prints `NEXT: OPEN ... --kind other --M --T` (420-421, 1054, 1851). A UX fail past its budget is `--kind ux`.
- **Real ledger [run]:** `requirement-14` to `requirement-21` are task-scoped with no `req`; the coordinator used them as "wait until M5a/M6a integrate". `resolve requirement-14` -> `RESOLVE FAIL ... it stays listed`. `runnable` -> `RUNNABLE none`, T37, T38, T43, T44, T45, T48, T49, T67 `WAITING: open item`. Through `needs`, M6e to M13 wait on those: 60 tasks are unbuilt, 8 are blocked directly and most of the rest sit behind them (the exact transitive count is unverified). They stay blocked even after M5a and M6a integrate, and even after the owner answers.
- **Fix:** (a) `ownerDone` closes any kind by item id (drop the kind test at 527 and 1345): the owner can always close. (b) an auto-resolve sweep in `sync()` that runs `evidence_for` on every open item, so nothing waits for the coordinator to think of `resolve`. (c) `open --until-merged M5a,M6a`: a wait is closed by `sync()` when those milestones have a `merged` record. For the live ledger, (a) plus one approved revision clears all eight.

### D4. An owner question forces a drop of verified work before the run may park [run] — IN
- **Where:** `droppable()` (1535-1542) lists every accepted task that covers a requirement named by an open `requirement`/`verify` item on an unmerged milestone; `done` puts drops before PARKED (1655-1663).
- **Effect:** the run cannot park until it has reverted the task. The item need not be a failed verification: `requirement-12` is a question about one requirement's wording.
- **Real ledger [run, with the D1 patch]:** `requirement-12` (one requirement) drops T36, which also covers four other requirements; `requirement-22` then drops T35 (three more). Seven delivered requirements leave the candidate to isolate two questions. In the real run the first revert conflicted (D1).
- **Collateral [read]:** the dropped tasks' other requirements have no item, so `retained_ok` still wants a PASS for them (1553-1558). An honest verifier FAILs them: five gap rounds burn (1737), then `NEXT: OPEN` per requirement. My walk reached PARKED only because the sim verifier passes everything.
- **Incident 4 fits this:** the coordinator waited for the owner's wording while `done` printed `PENDING drop`/`PENDING verify`; it cannot print PARKED until the revert happens.
- **Fix:** `droppable()` only when the newest verify record for that requirement at the milestone head's code is a FAIL. When `drop` takes a task, open (or extend the item to) the victims' other requirements in the same call, so no gap rounds are spent rediscovering them.

### D5. `done` parks while a milestone only lacks its gate [run] — IN
- **Where:** 1579 needs a `gate` record at the head's code; 1630-1658 has no gate step.
- **Real ledger [run, after D1 patch]:** M5a: kept work verified, `integrate M5a` -> `INTEGRATE FAIL no passing gate is recorded ... NEXT: FIX run gate`. `done` -> `DONE PARKED 16 open`. Integrating M5a would free T68 and T69 at least.
- **Rule broken:** "the run never stops while something can be built".
- **Fix:** F4.

### D6. A fix on an already merged milestone can never integrate [run] — IN
- **Where:** `integratable()` skips any merged milestone (1574). `droppable()` skips merged milestones (1540). A `verify`/`requirement` item on merged work closes only with a PASS at the integration tip's code (1375-1380, 1338-1339), which needs the fix integrated.
- **Real ledger [run]:** `verify-24` (M1). The fix is built and verified on M1's branch (decision-13, gap round 1). `done` never lists `integrate M1`. By hand: `INTEGRATE FAIL M1: req-27 has no verifier PASS at this code` because `spec-conflict-25` on the same milestone is not excused (kept work covers it, 1554-1556). So one owner-only item blocks an unrelated finished fix.
- **Fix:** `integratable()` also returns a merged milestone whose branch head is ahead of its `merged` sha and descends from the integration tip; `retained_ok` excuses a requirement named by an item when the milestone is already merged (the failing work is in the tip either way).

### D7. A commit on a merged milestone's branch re-opens its verification [run] — IN
- **Where:** `news()` uses the milestone's *branch head* (1519, via `release_sha` 657-658). `cmd_done` uses the `merged` sha only for `--scope` (1615-1616).
- **Real ledger [run]:** first step of the walk: `DONE PENDING verify` for M4a's 12 requirements, because `chore(factory): refresh .factory` landed on M4a's branch after it was integrated. `templates/kickoff.md:20` orders that commit on whatever branch the session sits in.
- **Cost:** one Opus verifier run per stray commit. A FAIL there becomes an item on merged work that cannot be dropped (D6). `verify-24` says it came this way ("asked by done").
- **Fix:** in `news()`, a merged milestone's candidate is its `merged` sha. Take `.factory` out of `code_sha` (`ledger.py:86`), which also removes incident 2's side effect.

### D8. Security past the ceiling leaves a milestone that can never merge [read] — NEAR (M5a has 2 security FAIL attempts)
- **Where:** 4th FAIL prints `NEXT: OPEN ... --kind security --M --rule` (1206-1211). Then:
  - `integratable` skips the milestone: an item with `M` and no `req` (1577).
  - `integrate` wants a security PASS in the ledger at the head's code (695); the gate accepts `held` or `carry` instead (1143-1145). The two disagree, so the 0.14 carry lane is dead.
  - After a later fix and a clean review, the gate still fails: `ok` needs `fails <= cap` counted from the state file for life (1137-1140); a PASS has rule `-`, so `held` is false.
- **Effect:** the milestone and everything that `needs` it are parked for good. The docs say "the milestone's verified work still merges" (`references/goal-briefing.md:69`); the code cannot do it.
- **Also:** the count lives in a git-ignored state file (1193-1198). A removed or second worktree starts at 0, so the cap of 3 is not enforced across sessions. The ledger's `attempt security` records are written (1202) and never read.
- **Fix:** count FAIL rounds from the ledger; let the gate pass on a PASS at HEAD recorded after the security item was opened; make 695 accept what the gate accepted.

### D9. `--approved` must be an ancestor of HEAD in every worktree [run] — IN
- **Where:** 209-210, for every command including plan-wide ones.
- **Real ledger [run]:** M5b, M6a, M6b, M6c, M6d, M13 lack the current approved SHA. `target M6a`, `integrate M6a` -> `FAIL approved ... is not a commit that is an ancestor of HEAD`, `NEXT: FIX correct the argument named above` (2103). The NEXT is wrong: no argument fixes it.
- **Why it bites:** the owner's revision is committed on whichever milestone branch the planning session sits in, on top of that milestone's unfinished code. Merging it into another milestone drags that code along: gate, verify and security records go stale, and the milestone integrity check sees foreign paths [read].
- **`done` from such a worktree** prints `DONE FAIL`, which is no end state.
- **Fix:** skip the ancestor test for `PLAN_WIDE` commands (the plan is read with `git show` anyway). For the rest: `NEXT: FIX merge the integration tip into this branch, then target --resume`. Commit approvals on a branch that holds only `changes/<slug>/`.

### D10. The latest launch wins, even when it is the older plan [read] — NEAR (9 launches, 4 SHAs)
- **Where:** `superseding_launch` takes `launches[-1]` and follows it when `mine in launches[:-1]` (248-251). `launch` has no guard (2079) and records whatever SHA it is given (1860).
- **Trace:** session A runs on revision 46. A stale terminal relaunches the revision-45 kickoff; its step 1 is `launch` (`templates/kickoff.md:9`). The newest launch is now 45. A's next call prints `APPROVAL <46> superseded by the owner's launch <45>` and runs the older plan. Two live sessions flip the plan with every relaunch.
- **Fix:** follow a launch only when it descends from mine; `launch` refuses a SHA that is an ancestor of the newest launch's.

### D11. A detached suite whose process died waits forever [read]
- **Where:** `job_state` says "running" while the pid is alive (900-911). After a reboot the pid can belong to another process. `finish` and plain `gate` relaunch a lost job without recording it (935), so a job that always dies never becomes LOST.
- **Effect:** exit 3 `PENDING`, `NEXT: RETRY poll`, no counter.
- **Fix:** a job older than `TEST_TIMEOUT + 60` s with no result is `lost`; a second loss is recorded as LOST (the flaky lane then opens a `suite` item).

### D12. A requirement covered by two milestones blocks the first one [read + run] — IN (M6a)
- **Where:** `retained_ok` wants a PASS for every `covers` entry at the milestone's own code (1553-1558). The verifier is told that a requirement a later milestone covers "is never a FAIL here; list it as deferred" (`agents/verifier.md:18`). `verifiable()` lists a requirement only when *every* covering milestone is built (1521).
- **Real ledger:** M6a covers two requirements that M6b (and others) also cover. They have no PASS at M6a's code; `done` never asks for them (M6b is not built); M6b's tasks wait for M6a. A cycle. `done --scope M6a` shows it as D2 [run].
- **Escape that exists:** `integrate M6a` by hand prints a FIX that leads to a full-covers verification. It works only if the verifier passes a half-delivered requirement, as it did for M4b.
- **Fix:** `verify` records a `deferred to <M>` row as DEFERRED; `retained_ok` excuses it when a later milestone covers the requirement.

### D13. Budgets print `NEXT: OPEN`; the item exists only if the coordinator runs it [read]
- **Where:** builder (1025, 1041, 1107), setup (760), security (1211), gap (1740-1741), conflict (1054).
- **Effect:** skip the command and the same step fails again with the same line: verify FAIL -> `done` -> `PENDING verify` -> FAIL, with `attempt gap` n = 7, 8, ... The bound is the coordinator's obedience.
- **Fix:** `budget()` opens the item itself when spent, as `release-merge` and `preflight` already do (1433, 1988, 2005).

### D14. One task that cannot be built blocks its whole milestone and every dependent [read]
- **Where:** a dependent task needs the *milestone* merged, not the needed task (583). A milestone is built only when every task has an outcome (1502-1505). `drop` refuses a task that was never accepted (1777). No command gives an unbuilt task a `dropped` outcome.
- **Loophole:** `nochange <M> <T>` is recorded without any check (1803-1810). It "skips" a task by claiming it changed nothing.
- **Fix:** `skip <M> <T>`: allowed when an open item names the task; writes `dropped` with no revert.

### D15. The retry lane names gap tasks the integrity check rejects [read, unverified by run]
- **Where:** `runnable` names the round `gap{used+1}` from the count of verifier FAILs (593-594). `test-integrity.sh:132` wants `GAP-FIX` lines numbered 1..n with none missing. After two bug-labelled FAILs with no GAP-FIX line, the first retry is `M-gap3`.
- **Also:** verifier FAILs and gap rounds share one counter of 5 (1737, 595). Five FAILs for any reason close the retry lane; a `--retry` item on that milestone stays open with no lane (595-596).
- **Fix:** number rounds from the GAP-FIX lines, or from accepted gap tasks.

## 4. Simulated traces

### (a) A milestone whose verifier FAILs 3+ times [read]
1. `verify M` FAIL: `attempt gap n=1`, `NEXT: RETRY gap (retry 1 of 5)` (1737, 422). `gapRounds` in the plan (default 3) is not read here; only `test-integrity.sh:137` enforces it, through a hand-written `DECIDED gap-round-<n>` log line.
2. A `bug` FAIL has no lane: `start M T` on an accepted task answers "already merged" (769-770). The work goes through `M-gap<n>` inside `mayTouch`, usually after a `decide` that widens it. The real M4b used all 5 rounds and 5 decisions.
3. FAILs 2 to 5: same. Each is a gate plus an Opus verifier run.
4. FAIL 6: `NEXT: OPEN ... --kind requirement --req R` per failing row (1740). Not opened by the script (D13).
5. With the items open: `done` -> `PENDING drop` per covering task (D4) -> verify the remainder -> FAILs on the victims' other requirements print OPEN at once (budget spent) -> more drops. Ends when nothing accepted is left (`built()` false, 1505) -> PARKED.
6. Bound: 5 rounds + one verifier run per dropped task. The whole milestone shares the 5, whatever the number of requirements.

### (b) An open item on milestone N with later milestones depending on it [run on the real ledger]
- Item with `T`, no `req`: T blocked (564); N never built (1505); every task that `needs` any task of N waits (583). No way to integrate N without T (D14). Run: 8 such items, `RUNNABLE none`.
- Item with `req`: forced drop (D4), remainder verified, N integrates **only if** someone runs `gate` (D5). Tasks that need a dropped task wait until the item closes; the item closes only with a PASS at the tip's code; the dropped task is blocked by that item (564). Circular without `--retry`; with `--retry` on a merged N the fix cannot integrate (D6).
- Run result: `DONE PARKED 16 open` with M5a ungated, M6a in D12, 8 items in D3.

### (c) A mid-run plan revision by the owner [read; ancestry checked by run]
1. Coordinator meets something outside the decide whitelist (`check-plan.py:262-306`: `files`, `mayTouch`, `allowTestEdits`, `testChanges`). It must `open` an item. If the item names a requirement on kept work, `done` demands a drop first (D4). This is where incident 4 stalls.
2. Owner approves a revision; its commit sits on one milestone's branch. New `launch` with the new SHA.
3. Old session's next call: `superseding_launch` -> either `APPROVAL ... superseded` (when HEAD holds the new SHA) or Abort "this checkout does not contain it yet (NEXT: FIX git merge ...)" followed by a second, generic NEXT (254-255, 2103).
4. Every other milestone worktree fails all commands until it merges the SHA (D9). Six branches are in that state now.
5. `req_inputs` hashes the delta line and the covering milestones at the approved SHA (472-476). A reworded or re-split requirement loses every PASS, on merged milestones too; `done` then asks for verification of merged milestones "at their own candidate". A FAIL there is an undroppable item. `verify-24` and `spec-conflict-25` came this way.
6. The gate's `check-plan` FAIL on a hand-edited plan has `NEXT: FIX` and no counter (1148-1149).

### (d) Two coordinator sessions on one plan [read]
- Both read the same `RUNNABLE` list. `start` in the second: `reused` (793). Two builders in one worktree.
- Both `finish`: integrity and tests twice; two `git merge` in one checkout; the loser's lock error is a `conflict` attempt (1053); the second prints `OPEN --kind other` -> an item nobody can close (D3).
- Both run the verifier and the review: double Opus cost. Records are idempotent by code SHA, so the ledger stays consistent.
- `integrate`: CAS, one wins; the other gets "tip moved" (707) and rebuilds its evidence (C7, unbounded but needs the other to progress).
- Different pinned SHAs: D10.
- Review rounds and targets are per worktree state file, so two sessions disagree on the security count.
- The loser has no end state: there is no "superseded" verdict from `done`.
- **Fix:** `launch` writes a run id (baked into the kickoff by goal-brief); every mutating command refuses another id with `NEXT: FIX run done`; `done` under a superseded id prints `DONE PARKED superseded`.

### (e) A plugin update mid-run [run for step 3; rest read]
1. Next session start: the hook rewrites `.factory/*` in that session's worktree only (`sync-scripts.py:73-82`). Other worktrees keep the old scripts; the same ledger is then written by two versions. `done` from an old worktree still has incident 1.
2. The worktree is dirty: `drop` refuses (1774-1775).
3. The kickoff orders a commit on the current milestone branch (`kickoff.md:20`). `code_sha` includes `.factory/` -> that milestone's gate, verify and security records stop matching -> gate, verifier and review again. On a merged milestone: D7 [run: M4a].
4. `done` then loops on verify if the gate is not rerun (D2 cause 1).
5. Integrity accepts the refresh only when the file hash is among the last 5 this machine shipped (`test-integrity.sh:272-275`). The real repo has about 12 refresh commits in 3 days. An older refresh, another machine or another user: `harness changed`, `NEXT: OPEN` [unverified by run].

### (f) A drop that conflicts [run]
See D1. Before the patch: `PENDING drop` forever. After: drop T36, drop T35, verify, PARKED. With an honest verifier add the collateral rounds of D4.

### (g) A credential missing for one milestone [read]
1. `preflight`: fail 1 -> RETRY; fail 2 -> `credential` item with the entry's `neededBy` (1428-1436).
2. `neededBy: [T66, T131]`: only those tasks wait (562). Real: `credential-10`, correct.
3. A plain string entry defaults to `["build"]` (1415): **every** task waits. The real plan has 19 such entries.
4. `neededBy: ["verify"]` blocks verification of **every** milestone (1497), so nothing integrates. The real plan's one `verify` entry is needed only for the UX slop check.
5. Any credential item has no `M`, so it vetoes the release (1895). `release` in `neededBy` is read nowhere.
6. The item closes when `preflight` runs again and passes (1420-1423), or by `resolve`. Nothing in `done` asks for either; it happens at the next relaunch.
7. The preflight budget never resets: after one resolved outage, the next single failure opens the item at once.
8. Preflight runs under `scrub.sh` (1418, 123-128). A check for a variable that `production.env` names can never pass [unverified].

### (h) The security round cap [read]
1. FAIL 1: `REVIEW OK ... fix round 1 of 1` (exit 0).
2. FAIL 2, 3: `REVIEW OK ... self-grant extra round` (1212-1216). The grant is a sentence; nothing checks the DECIDED line.
3. FAIL 4: `REVIEW FAIL ... past the ceiling of 3`, `NEXT: OPEN --kind security` (1206-1211). So 3 fix rounds, then the item. Matches the owner rule only if the coordinator runs the OPEN.
4. A 5th review is accepted and recorded like any other.
5. After the item: D8. The milestone cannot integrate, with or without a later PASS.
6. The count is in the state file: a new worktree gets 3 more rounds.
7. `review` records what the coordinator says; nothing shows a reviewer ran (`references/run-stations.md:60`).

## 5. Other failure modes

### Races and stale state
- **O1. `integrate` is two writes** (709, 711). A crash between them leaves the ref ahead of the ledger; recoverable with `target --resume`, but the message says "tip moved".
- **O2. State files are per worktree and git-ignored** (236, 278): target, pin, reviews, setup, checked. Losing a worktree loses the pin of a bug flow and the review rounds.
- **O3. Hidden tests are per machine and keyed by the main checkout's folder name** (487). Another user or a renamed folder has digest `none`; every PASS stops counting (`ledger.py:136-139`) and `verify` refuses every report (1710-1711). SKILL.md says several people continue one change.
- **O4. Any edit to any hidden test invalidates every PASS of the run** (484-489, "the safe side"). After that, `done` asks for all milestones again, merged ones included.
- **O5. Two integration tips.** The plan's `hold` text tells the coordinator to merge and push a real branch; the scripts use a local ref. The branch is 176 commits behind the ref.
- **O6. Manifest window of 5** (see (e) 5).
- **O7. `verify` accepts any `Tested revision`** (1695-1697); it is not compared with the milestone's candidate. Harmless for evidence (keyed by code), misleading in output (`VERIFY OK M6a` for any SHA).
- **O8. `current_code` is the integration ref** (389, 1338-1339) unless `--ref` is passed. `resolve` of a `suite` or `security` item compares against the tip, while the evidence was recorded at the milestone head. The FIX text never mentions `--ref` (1366, 1380).

### Records that can never be resolved
- D3 kinds; `--retry` items on a milestone with 5 gap attempts (595); security items past the ceiling (D8); items on merged work whose fix cannot integrate (D6); a dropped task's item without `--retry` ((b)).

### Owner-only items: does the run go on around them?
- `owner-action`, `billing`: yes for building; they veto every release (1895). Correct.
- `hold`: always open; SHIPPED is unreachable by design until `ownerDone`. Correct.
- `requirement`/`other` with `T`: no (D3, D14).
- `spec-conflict` on a merged milestone: blocks unrelated fixes on that milestone (D6).
- `security` past the ceiling: no (D8).

### Against the owner rules
| Rule | Verdict |
|---|---|
| The run never stops while something can be built | Broken by D5 (parks one `gate` away), D3, D14, D12, D8. `done` never directs `gate` or `resolve`. |
| A missing credential or tool parks only the steps that need it | Holds with an explicit `neededBy`. Default `build` parks every task; `verify` parks every milestone ((g) 3, 4). |
| Money is never spent beyond approval | `spend` guards only the push inside `release-merge` (1946-1948). A hand `git push` is not blocked by the hook. Every livelock (D1, D2, D13) spends Opus verifier runs until the turn clause: 810 turns here, reset by every relaunch. Two sessions double all agent cost. D7 buys a verifier run per stray commit. |
| Irreversible production acts are never part of a run | Text match in the hook (`guard-scenarios.py:47-49, 165`) plus `scrub.sh`. A command assembled at runtime passes; builder shell commands are not scrubbed (`references/run-stations.md:58`). The `hold` text in the real plan asks for a push. |
| Security fix rounds are capped at 3 | The 4th FAIL prints OPEN, but the count is per worktree state file, later reviews are still accepted, and the item is only printed (D8, D13). |

## 6. Ranked fixes

Severity: H = the run cannot end or cannot progress; M = wasted spend or a wrong park; L = edge.
Effort: S = under 15 lines; M = 15 to 60 lines plus tests.

| # | Fix | Closes | Sev | Effort |
|---|---|---|---|---|
| 1 | `drop`: "nothing to commit" counts as reverted; a real conflict charges `conflict`; a spent task leaves `droppable()` | D1 | H | S |
| 2 | `done` 1664: fall through to verify only when every milestone is built; otherwise open one item with the WAITING reasons and print PARKED | D2 | H | S |
| 3 | `ownerDone` closes any item kind by id (527, 1345) | D3, D6, D8 as the owner's way out | H | S |
| 4 | `done` gets a gate step: built, `retained_ok`, no gate at head -> `DONE PENDING gate M` | D5, D2 cause 1 | H | S |
| 5 | `news()` uses the `merged` sha for merged milestones; drop `.factory` from `code_sha` (`ledger.py:86`) | D7, incident 2 side effect | H | S |
| 6 | `sync()` runs `evidence_for` on every open item and resolves what has evidence | D3, O8, (g) 6 | M | S |
| 7 | `budget()` opens the item itself when spent, with a kind that has evidence (never `other`) | D13, D3 source | M | S |
| 8 | `droppable()` only on a FAIL at the milestone head; `drop` opens the victims' other requirements | D4 | H | M |
| 9 | Ancestor test only for per-milestone commands; a NEXT that names the merge | D9 | M | S |
| 10 | Launch is monotone: follow only a descendant; refuse an older SHA | D10 | M | S |
| 11 | `open --until-merged M,...`, closed by `sync()` | D3 (waits are not items) | M | M |
| 12 | `integratable()` takes a merged milestone with a newer head; `retained_ok` excuses item-named requirements on merged work | D6 | M | M |
| 13 | Security: count from the ledger; gate passes on a PASS recorded after the item; `integrate` accepts what the gate accepted | D8 | M | M |
| 14 | Run id in `launch`; other ids refused; `done` prints `DONE PARKED superseded` | (d), no lock | M | M |
| 15 | DEFERRED rows; `retained_ok` excuses a requirement a later milestone covers | D12 | M | M |
| 16 | `skip <M> <T>`; remove the unchecked `nochange` | D14 | M | S |
| 17 | Job older than 960 s with no result is lost; second loss is recorded | D11 | L | S |
| 18 | Gap rounds numbered from GAP-FIX lines; verifier FAILs counted apart | D15 | L | M |
| 19 | `neededBy: verify` scoped to the milestones that need it; warn on a default `build` | (g) | L | M |

Order for the live run: 1, 2, 4, 5 stop the loops and the false park; 3 plus one approved revision clears the eight dead items; then 8 and 12.

## 7. Not done

- No builder, verifier, gate suite or `gh` call ran: every verifier answer in the walks is an all-PASS stub, so D4's collateral rounds, D8, D10, D11, D13, D14, D15 and traces (a), (d), (g), (h) rest on the code.
- `goal-brief.py`, `check-plan.py`, `test-integrity.sh`, `factory-status.py` and the test files were read in part (the functions cited), not in full.
- The throwaway clone `scratchpad/fable/app` (shared objects, about 8,000 checked-out files) and `scratchpad/fable/bin` can be deleted.
