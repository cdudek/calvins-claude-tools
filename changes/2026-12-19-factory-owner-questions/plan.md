---
type: plan
status: in-progress
created: 2026-12-19
author: Claude Opus 5.5 for the owner
project: factory 2.x
supersedes: none
---
# Factory owner questions: GitHub mirror, decide-and-go-on, /factory:answer, factory top

Owner, 2026-12-19: "I just want /answer and respond in a dialog. also I dont want that factory runs stop for it ... tag the issues accordingly so I know they are from my factory", "will it pick up if I respond on github issues?", "it would need to push stuff there, also to record things, but also listen there during runs". Design approved with "go".

The run record stays the source of truth. GitHub (and Linear) mirror it and can answer into it. Every tracker write may fail without stopping the run: an unposted write stays in the record and is retried at the next surface (the existing outbox, `posted: false`).

Ships as one PR, factory 2.9.0 (minor: new capabilities, no format break).

## Decisions taken (technical calls, recorded)

- **One issue per question** on GitHub: title is the question, labels `factory` and `factory:question`, body links the run issue. Linear, beads and beans keep the comment on the run issue (the port default); Linear reads replies there.
- **Hidden marker** in every question body: `<!-- factory:question run=<run> id=<qid> rev=<digest> -->`, so a reply needs no code.
- **Origin label** `factory` on every issue the factory creates (run issues from `factory go`, milestones, questions, follow-ups).
- **Answers in plain words**: `a`, `b`, `1`, `2`, `option 2`, or words of one option's label. Ambiguous or unmatched replies get one reply comment listing the options; nothing is guessed. `/answer id=k --rev d` keeps working.
- **Only `tracker.owner`** counts; bot comments, edits and replies on closed question issues are ignored.
- **Mirror and close**: whatever surface answered (CLI, dialog, GitHub reply, default), the question issue gets "Decided: <option> (by owner|default)" and closes. A late second answer on a closed decision gets "Already decided: X".
- **Real options, never a/b**: a stop question offers the ways forward that fit its cause (retry after a fix, let a builder fix it, accept as an open item and go on, ship what is done, park), 2-4 options (AskUserQuestion takes 4), one recommended with why. Every option has an engine effect in `apply_answers`; new actions `accept-open` (the milestone closes as an open item and the parent goes on) and `ship-done` (the release ships what passed) are added for that.
- **Decide and go on**: a question whose recommended option is safe is decided by default at once (`by: default`) and the run goes on. Never defaulted: the closed owner list `OWNER_CATEGORIES` in `stepkit/plan.py` (money, production-release, secret, security-risk, data-deletion, scope) plus credential items, owner-approval and tier-approval, and questions with no recommended option. Those wait, and only their milestone waits.
- **Default retries cannot loop**: at most one default per milestone record and stop reason (not per step name, which a fix/check cycle changes). A default retry keeps the loop guard (`recent` is not cleared, `reopened` stays false); only an owner retry clears it. A default and `retry_on_new_engine` never both fire on one park.
- **Late override**: an owner answer that differs from an applied default changes the run from the next step if the milestone is still open (reopen with the owner's action); if the work merged, it becomes a `factory:followup` issue. Merged work is never rewound.
- **Listening**: the executor polls the tracker for owner replies at every step boundary, throttled to once per 60 s per run, with one `issues/comments?since=` call per repo, not one per question. Between runs, `factory watch --answers` polls the registered repos every 60 s and starts `factory resume <issue>` detached when an answer lands on a stopped run.
- **Repo registry**: `~/.cache/factory/repos.txt`, one path per line, written by `factory run`/`go`; read by `factory questions --all`, `factory top` and `watch --answers`.
- **Status on the run issue**: one comment edited in place (marker `<!-- factory:status -->`) with milestone, step, state, open questions; state label kept true (`factory:done` on finish, fixing the stale `factory:running`).
- **Ledger**: every decision is recorded with `by: owner|default`; `factory metrics` counts only `by: owner` as an intervention.

## Milestones

- [ ] **M0 r3 fixes first** (own patch, 2.8.9): parked milestones retried on a parent retry; release PR body lists only shipped outcomes; missing `checks:` caught at GO/preflight
- [ ] **M1 Push and record** (engine)
  - [ ] stop questions with real options per cause, new actions `accept-open` and `ship-done`
  - [ ] Tracker port: `ask(run_issue, title, body) -> id` (default: comment on the run issue, returns the run issue id), `upsert_status`, `create` with labels; GitHub implements real issues
  - [ ] `factory` origin label on created issues; `factory:done` on a finished run
  - [ ] question body with marker, cause in two lines, 2-5 options, recommendation and why, "taken by default" line when defaulted
  - [ ] question issue id stored on the question; posting retried from the record
  - [ ] mirror-and-close on every answer path; "already decided" on late answers
  - [ ] `by` on answers and in the ledger; metrics count owner answers only
  - [ ] status comment upserted at each surface
- [ ] **M1.5 Pin the `factory questions --json` shape** (so M4 surfaces build in parallel)
- [ ] **M2 Listen**
  - [ ] plain-word reply parser with ambiguity reply
  - [ ] answers read from question issues (and the run issue, for old questions)
  - [ ] executor poll at step boundaries, throttled, applying answers to the live run
  - [ ] repo registry; `factory watch --answers` with detached resume; launchd plist template
- [ ] **M3 Decide and go on**
  - [ ] default decision for safe questions, one per milestone record and reason, loop guard kept, recorded `by: default`
  - [ ] late override: reopen an open milestone with the owner's action, or file a `factory:followup` issue
- [ ] **M4 Surfaces**
  - [ ] `factory questions [--all] --json`: open questions across registered repos with full content
  - [ ] `/factory:answer` skill: one AskUserQuestion dialog per question (options with consequences, recommended first), then `factory answer`
  - [ ] `factory top`: curses TUI listing runs (repo, run, milestone, step, state, age, cost) and open questions; keys to answer
- [ ] **Ship**: tests per item fail on main first, full suite, 2.9.0 bump in the three places, one PR, auto-merge, install, memory updated

## Risks

- **Live proof**: FakeTracker tests fail on main first; the live check is r3's first real question, never test issues on app repos.
- **Laptop off**: nothing runs or resumes; answers wait on GitHub and are picked up when it is back.
- **Late override after merge**: can only become a follow-up issue.
- **API cost**: polling uses `gh` with a 60 s throttle per run; one call per open question issue.
