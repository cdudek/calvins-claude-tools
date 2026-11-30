# Factory 0.15.4: run state machine, deadlocks and fixes

Two independent analyses of the same brief, merged here: [fable.md](fable.md) (Claude Fable 5.2) and [astra.md](astra.md) (Codex gpt-6.2-astra). Both read the plugin source and replayed `done` against a copy of a real 27-milestone run's ledger. Neither wrote to the app or the plugin. Line numbers are `plugins/factory/skills/run/scripts/task-step.py` at 0.15.4 unless named.

## How to read the process

- **Task graph:** acyclic. `check-plan.py` only lets a task name tasks in earlier milestones.
- **Run graph:** a state machine with loops. `done` picks one next action in a fixed order: `CONTINUE` → `integrate` → `release` → `verify` → `drop` → `PARKED` → fallback `verify` → `SHIPPED`/`release` (1636-1683).
- **Full diagrams:** the Mermaid flowchart, the node table, the 13 cycles with their bounds, and the per-command writes and locks are in [fable.md §1-2](fable.md) and [astra.md "Run graph"](astra.md).
- **Unbounded loops:** two cycles have no counter. The only backstop is the `/goal` turn clause: 810 turns for this plan.

## Confirmed deadlocks: the real run is in or next to them

| # | What | Evidence | Smallest fix |
|---|---|---|---|
| 1 | **A drop that conflicts never ends.** After the manual revert the NEXT line asks for, `drop` reverts again. Git says "nothing to commit" (exit 1), and 1790-1795 reads that as a conflict. No budget applies. | Both. Fable replayed it on the ledger; spot-checked. | Treat "already reverted" as done and charge the `conflict` budget. Record a failed drop. |
| 2 | **An owner question reverts verified work.** `droppable()` (1535-1542) runs before PARKED. An open question on req-29 drops all of T36 and T35, which takes 7 delivered requirements out. | Both, on the ledger. | Drop only on a verifier FAIL at the milestone head. An open question parks the task; it does not revert it. |
| 3 | **Items nobody can close.** `evidence_for` (1386) has no route for task-scoped `requirement`/`other`/`ux` items without `req`. `ownerDone` closes only `owner-action` and `billing` (527). requirement-14 to -21 block 8 tasks and, through `needs`, most of the 60 unbuilt ones. Most of them only say "needs milestone X integrated". | Both; spot-checked. | `ownerDone` closes any kind by id. A dependency wait is a structured `needs`, not an item, and it clears when its receipt arrives. |
| 4 | **`done` parks one `gate` away.** `integratable()` needs a gate receipt (1579), but `done` never schedules `gate`. M5a is verified, `integrate` says "no passing gate", and `done` says PARKED. | Both. | Add a `PENDING gate M` step. Better: one action selector shared by `done` and the executors. |
| 5 | **A commit on a merged milestone reopens its verification.** `news()` (1519) uses the branch head. The kickoff orders `.factory/` refresh commits, and `code_sha` includes `.factory/` (`ledger.py:86`). | Both, plus my own replay on M4a. | Use the `merged` receipt's sha for merged milestones. Take `.factory/` out of the code key with a read-time migration of old keys. |
| 6 | **The fallback still loops.** 1664-1668 prints `PENDING verify` when nothing is verifiable and no item is open. `done --scope M6a`: verify, `VERIFY OK`, the same line again. | Fable, run. | Fall through only when every milestone is built; otherwise open one item and park. |
| 7 | **A fix on a merged milestone can't integrate.** `integratable()` skips merged milestones (1574). M1's finished fix for `verify-24` is refused. | Fable, run. | Allow a re-integration of a merged milestone whose head moved, with the same checks. |
| 8 | **Older milestone worktrees reject the approval.** 14 milestone branches don't contain the approved SHA, and every command there aborts at 209-210 with a NEXT that can't fix it. | Fable; spot-checked (14 branches). | Require the ancestor test only for commands that read the plan from HEAD. Otherwise read the plan at `--approved`. |

## Latent deadlocks and failure modes

| # | What | Source | Smallest fix |
|---|---|---|---|
| 9 | **Every release would hang.** `pr_info` (1873) does not request `baseRefOid`. 1976 then compares the gate's base OID with `None`, which fails every time. The test double returns the field anyway, which hid it. | Astra; spot-checked. | Add `baseRefOid` to `--json`, and make the stub return only the requested fields. |
| 10 | **No coordinator lock.** `launch` bypasses `owner_guard` (2079), and the latest launch wins even when it is the older plan (248-251). Two sessions can `start` the same task. | Both. | One lease per slug with a run id. Follow only a launch that descends from the current one. |
| 11 | **The security cap is per checkout.** Round counts live in ignored local state (1135-1147, 1183-1217). A new worktree resets them, and gate (1140) and integrate (695) disagree past the ceiling. | Both. | Count rounds in the ledger. On the 4th FAIL, open the item atomically. |
| 12 | **A requirement covered by two milestones blocks the first.** `verifiable` needs every covering milestone built. | Both. | Judge proof per (milestone, requirement, tree). Aggregate delivery separately. |
| 13 | **A dead detached job waits forever.** A reused PID without a result looks like "running". | Both. | Check job identity, not just the PID, and give it a deadline. |
| 14 | **`NEXT: OPEN` records nothing by itself.** The item exists only if the coordinator runs the printed command. | Both. | Open the item inside the command that hits the cap. |
| 15 | **One unbuildable task holds the whole milestone** and everything that `needs` it. | Both. | Allow a verified partial candidate without the blocked task. |
| 16 | **Release info is unreadable.** Missing auth and a missing PR both look like "no PR", which gives `PUSH_OK`. A merged PR without a merge SHA says "retry in a minute" forever. | Astra. | Budget unreadable host data and open a release item. |
| 17 | **Money: `PUSH_OK` is not single-use.** Repeated pushes, rebases and a second coordinator can each trigger CI. | Astra. | One push receipt per authorised push. |
| 18 | **Production safety is only hooks and pattern scans.** | Astra. | Builders run where there is no production authority. |

## Against the owner rules

- **Never stop while something can be built:** broken by #1-#4, #6, #7 and #15. The run parks or loops with buildable work left.
- **Missing credential parks only what needs it:** mostly holds. One global credential item still vetoes every intermediate PR, and `neededBy: verify` stops verification of every milestone (1491-1499, 1589-1598).
- **No spend beyond approval:** at risk through #17.
- **No irreversible production acts:** enforced by hooks only (#18).
- **Security rounds capped at 3:** not enforced across checkouts (#11).

## Order to fix

1. **Batch A, unblocks the live run:** #1, #2, #3, #4, #6, #8 and #9. These are small to medium, each with a regression test replayed on the copied ledger.
2. **Batch B, correctness of evidence:** #5, #7, #11 and #12.
3. **Batch C, concurrency and money:** #10, #13, #16 and #17.
4. **Batch D, larger design work:** #14, #15 and #18, and one action selector for `done` and the executors (astra rank 4). Also add a replay test: following every `NEXT` must change a durable fact (astra rank 12).
