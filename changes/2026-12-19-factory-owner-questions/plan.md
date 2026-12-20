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

- **One issue per question** on GitHub: title is the question, labels `factory` and `factory:question`, body links the run issue. Beans keeps the comment on the run issue (the port default). *Changed by M6 (owner 2026-12-19: "this should also work for linear, and beads"): Linear and beads ask the same way, as an issue of their own; "Linear keeps the comment on the run issue" no longer holds.*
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
- **Fix round (2.10.0, owner 2026-12-19: "Fix round, then release")**: the stop question of a release parked at triage and the grouped release questions (security, final-verify, standards) offer first, recommended, "Let a builder fix them (one more round)" (`fix-round`). Answering it writes one ledger `grant` of kind `fix-round` for the release milestone (`park` = triage visit, `rounds` = fix rounds run so far; the grouped questions of one park share one grant), resumes the release like a retry, and `review-triage` allows one more `fix-all` round per grant even when its budget is spent or its last fix was `exhausted`. No visit counter is reset; a grant is spent by the round after it. Never defaulted (it costs money). The items it covers carry `fixRound` until the next triage: gone from its open items they are closed "Fixed in round N"; still failing they are asked again. `factory resume` re-asks open questions an older engine posted without the option (`refresh_fix_offer`).
- **Held task asks the owner (2.10.0)**: a task whose build pass changes a protected path (an owner-only integrity line) now opens the existing `owner-approval` item (milestone, task, exact paths; never defaulted). Approving records the `owner` grant the integrity check already honours; the milestone reopens at build and rebuilds that task.
- **Repo registry**: `~/.cache/factory/repos.txt`, one path per line, written by `factory run`/`go`; read by `factory questions --all`, `factory top` and `watch --answers`.
- **Status on the run issue**: one comment edited in place (marker `<!-- factory:status -->`) with milestone, step, state, open questions; state label kept true (`factory:done` on finish, fixing the stale `factory:running`).
- **Ledger**: every decision is recorded with `by: owner|default`; `factory metrics` counts only `by: owner` as an intervention.

- **Built in M1 (technical calls)**: option keys stay letters `a`..`d` (the `--rev` and `/answer` forms keep working); the recommended option is listed first, so it is `a`. `accept-open` is offered where the run stopped on its milestones step and closes every stopped child record `<run>/<M>` as `done` with an item "accepted as an open item by the owner: <reason>" (the release PR lists it, its branch ships as it stands). `ship-done` is offered on the undetailed-milestones question when a milestone finished; it sets `plan.shipDone`, and the milestones step then returns `partial` instead of `parked`, so the release ships the finished milestones and withholds the rest (a milestone that parks while others are done already ships partial, no question needed). GitHub `create` always adds the origin label `factory` (so `go`, milestones, weekly and sample issues all carry it); `ask` adds `factory:question`; `set_state` removes only the five state labels, never `factory:question`. The port adds `ask`, `upsert_status` and `decided` with comment defaults, and `create(..., labels=())` (ignored outside GitHub). The status comment is written only when its text changed (digest in `issue.status` of the run record). A late answer that differs from the decision gets one "Already decided" reply (kept per comment time in `late`); the answer that decided it is not late. `retry_on_new_engine` records `by: default`. The ledger gets a record type `answer` with `by`. `FACTORY_REPOS` moves the registry for tests (autouse in `tests/conftest.py`).

- **Built in M2 and M3 (technical calls)**:
  - *Parser* (`replies.py`): a letter or number (`option 2`, `Option B`) first; else words, with filler words and a plural/-ed/-ing ending ignored, must hit exactly one label. Plain words count only on a question's own issue; on the run issue only when exactly one question there is open. The engine's own comments (`<!-- factory:`, `Decided:`, `Already decided:`) are never read as answers, because the owner's login writes them too. An answer is read only from comments at or after the question's `postedAt`.
  - *Poll*: `Tracker.comments_since(since, issue_ids)`; GitHub makes one `gh api --paginate --slurp .../issues/comments?since=` call per repo and drops edits of older comments. The last poll time is `issue.polled` in the record; a failing tracker leaves it unchanged. The executor listens before each step, at most every 60 s by its own clock, and a tracker error never fails the run.
  - *Watcher*: it records the answer and starts `factory resume` detached (log `.factory/logs/resume-<issue>.log`) but does not apply it; the resume does. A run whose last resume is still alive is not read at all, so an answer is never recorded without a resume to apply it. The launchd text lives in `watch.py` (`--install` writes it from there) and in `plugins/factory/launchd/`, and a test keeps both equal.
  - *Default*: taken only when the recommended option is `retry` or `accept`; a recommended `park` is a wait, not a way forward. After the surfacer applies it, `Executor.run` goes on (one default per stop, so it ends). The stop key is the run id plus the reason with numbers and hashes taken out, kept in `RunRecord.defaulted`; `retry_on_new_engine` writes the same key. A default question stays open and the question issue stays open until the owner confirms (same option) or the run is done; then it closes.
  - *Late override*: a differing owner answer while the run is not done flips the question to the owner's option (`by: owner`, `overrode: <default key>`), which applies again from the next step; done means run status `done`, and then one `factory:followup` issue is filed (GitHub adds the `factory` label itself) and linked on the question issue. A later reply to it gets "Already decided".
  - *Hardening*: a stop whose reason the owner's own answer wrote (`parked by the owner`, `blocked by the owner`) is never defaulted, so an owner override to park stays parked. A question without `postedAt` (posted before M2) reads from its `at` time. The stop key keeps `M<n>` (only other numbers and hashes are masked), so another milestone's stop gets its own default. The port-default status comment is never read as an answer. `cmd_resume` now takes the run lease like `factory run`, so a watcher resume and a manual one cannot run together; a watcher restarted between recording and the resume applying it leaves the answer recorded until the next resume (known limit).
  - *Tests*: `tests/conftest.py` turns the default off for every test except those marked `defaults`.

- **Fix in 2.9.5 (live on the nymphes r3 run, engine 2.9.3; these change the decisions above)**:
  - *Items are never decided by default.* "Never defaulted: the closed owner list ... plus credential items" is replaced by: only a stop question is ever defaulted (`take_default` returns False for kind `item`). Root cause: the old rule listed item kinds and categories, and the release's security, final-verify and standards items carry neither, so all 25 were accepted at once. An open item still does not stop other milestones; the run goes on.
  - *One question per step.* The items one surface pass finds for one step form ONE grouped question (`items-<step>`, `-2`, ... for a later batch): the step, a count by severity, the five worst findings above the fold, the rest in a collapsible `<details>` list. Options: accept them and go on (`accept`, no state change), review each (`split`, new action: one item question per member, none accepted), block the run. A step with one item, and credential, owner-approval and tier-approval items, stay one question each. No recommended option: no choice is clearly right.
  - *"Let a builder fix them (one fix round)" is not offered.* The release fix round (`triage` -> `fix-all`) lives inside the finished child record `<run>/release`, with its visit counters spent and its reviews' outputs final; re-entering it would need a new reset of that record plus a re-run of the reviews. That is a new mechanism, not an existing path, so the option is left out until it exists.
  - *Stale questions close.* A superseded stop question, and a stop decided by default once a later stop exists, get "No longer asked: the run moved on" and their issue closes (`mirror`; the default is marked `confirmed`, so it is no longer watched or listed). The newest default stays open and listed so the owner can still override it, as decided in M3. `factory questions` lists open questions and unconfirmed defaults only, as before.
  - *Repair on resume.* `reopen_defaulted_items` (called by `factory resume` before it applies answers) supersedes every item question answered `by: default` and not confirmed, asks them grouped per step, and `post_open` posts at once; the old issues close with "Replaced by #<new issue>" once the new one has an issue. No rewind: a default only took `accept`, which `apply_answers` treats as no change except on approval items, and those are never defaulted. A finished run is not repaired.

- **2.11.0 (live on the nymphes r3 run; owner 2026-12-20: "ship unsigned for now ... everything else ships", "one more fix round, then ship")**:
  - *Waive an unproven requirement.* A park at `final-verify -> unproven` offers "Ship without req-65 for now (listed as open)" (action `waive`, never recommended, so never defaulted). Answering writes a ledger `grant` of kind `waive` (`reqs`, `why`, `by`) and resumes like a retry. It is read from the ledger, not from the plan: a stopped child keeps its plan, so a plan edit could go stale. `receipts.waived(recs)` is the one reader; `kept_requirements` leaves a waived requirement out, which is what final-verify asks for, what `release_missing` excuses and what the delta's gap check excuses; `delta.run` also leaves its entries out; `release_body` lists it under Withheld ("waived by the owner: <why>") and drops its outcomes. A waiver is applied before a fix round answered in the same pass, so the round leaves its files out. A review that fails only on findings in the waived requirement's files (or naming it) no longer fails: they stay open items (`owner_held_findings` in triage, from the release's `milestones` input); a review that fails on more keeps its own log without them. The waiver's reason is the stop's own cause ("build-signed.sh stops at preflight ..."). `retry_on_new_engine` never takes the engine's retry over a stop that offers the waiver or a fix round: those are the owner's choices and a retry costs a paid final-verify.
  - *Limit.* A hidden scenario of a waived requirement that stays UNVERIFIED still makes the final check inconclusive; the waiver is per requirement.
  - *Fix-round scope.* The grant also covers open items of a milestone's UI/UX check (`<M>/ux`, offered on its grouped question) and final-verify's majors. Triage runs the round for them even when no review fails (`ASKED`), and takes them only from the newest grant (an older grant was spent and settled). `recheck` stays limited to real reviews. Items the owner's side holds stay open and unasked: text matching `needs an approved/owner ...`, text naming a waived requirement, a finding in a file of a task that covers a waived requirement (the signing script and `entitlements.plist` via T17), and the engine's own "used its N visits" note. A ux item the owner accepted earlier is not reopened (only items of an open or just-answered question). An answer before any release exists records the grant anyway (rounds 0): the release's first triage runs the round. After the round a ux item is marked `worked on in round N, not re-checked`, never "Fixed", because no review looks at it again. A review that fails itself keeps its own log first; the granted findings follow it.
  - *Holdout rule kept.* A final-verify finding quotes hidden scenarios ("Scenario-9 steps 5/7", "scenario-3 step 5"). The grant stores it only as the sentences that do not name a scenario, holdout or hidden check, so the ledger the builder reads never holds them; a finding with nothing public left stays open. What is left follows the house rule for a hidden check's observation (`hidden.sanitize`: one line, quoted spans as `<value>`, 160 characters). A copy that is all scenario text (the newest copy of a carried finding) hands over what its original at the same file:line said in public.
  - *Dedupe.* A review asks again at every visit with the findings it holds now (it carries the old ones forward itself), so the newest open item question of a step replaces the earlier ones: they are superseded (`replacedBy`), their issues close with "Replaced by #<new>" (the existing mirror, engine-marked), and the findings the newest does not hold are closed "Replaced by <id>" so no later grant hands them over. Not replaced: credential and approval items, questions the owner split into single items (`split`), answered or defaulted ones. A finding carried forward ("carried from the previous visit: ...") is the same finding as the original; inside one batch the repeat is closed "Same finding as <id>". `factory resume` repairs a run an older engine left (`dedupe_questions`, then `refresh_fix_offer`, which now also re-asks a question that lacks the waive option).

## Milestones

- [ ] **M0 r3 fixes first** (own patch, 2.8.9): parked milestones retried on a parent retry; release PR body lists only shipped outcomes; missing `checks:` caught at GO/preflight
- [x] **M1 Push and record** (engine; the "taken by default" body line waits for M3, which is what defaults)
  - [x] stop questions with real options per cause, new actions `accept-open` and `ship-done`
  - [x] Tracker port: `ask(run_issue, title, body) -> id` (default: comment on the run issue, returns the run issue id), `upsert_status`, `create` with labels; GitHub implements real issues
  - [x] `factory` origin label on created issues; `factory:done` on a finished run
  - [x] question body with marker, cause in two lines, 2-5 options, recommendation and why, "taken by default" line when defaulted
  - [x] question issue id stored on the question; posting retried from the record
  - [x] mirror-and-close on every answer path; "already decided" on late answers
  - [x] `by` on answers and in the ledger; metrics count owner answers only
  - [x] status comment upserted at each surface
- [x] **M1.5 Pin the `factory questions --json` shape** (so M4 surfaces build in parallel)
  - `factory questions [--all] [--json] [--repo DIR]` prints the questions waiting for the owner: every `open` question of the repo's runs, plus questions the engine decided by default that no owner answered (`defaulted` set). `--all` reads every repository in `~/.cache/factory/repos.txt` (one absolute path per line; `factory run` and `factory go` append theirs once).
  - JSON is one list; one object per question, all keys always present:
    ```json
    {"repo": "/abs/path", "run": "2026-12-19-x", "issue": "12", "questionIssue": "14",
     "id": "stop-1", "digest": "ab12cd34ef56", "text": "Take milestones up again?",
     "reason": "M1 stopped: suites fail", "step": "milestones", "milestone": null,
     "options": [{"key": "a", "label": "Take it up again", "leads": "The step's check runs first, then the run goes on.",
                  "recommended": true, "why": "the check may pass after a fix elsewhere"}],
     "defaulted": null, "url": "https://github.com/o/r/issues/14"}
    ```
  - `issue` is the run's tracker issue (null without one); `questionIssue` is the issue that holds the question (null before it was posted; equal to `issue` on trackers that ask by comment); `milestone` is the milestone key for a child run and null for the run itself; `defaulted` is `{"key": "a", "by": "default"}` when the engine took an option, else null; `url` is the question issue's address on GitHub (needs `tracker.repo` in factory.yaml), else null. Answer with `factory answer <issue> <id>=<key> --rev <digest> --repo <repo>`.
  - The text form is one self-contained block per question: header line, why you, each option with what it leads to, the answer command, the link.
- [x] **M2 Listen**
  - [x] plain-word reply parser with ambiguity reply
  - [x] answers read from question issues (and the run issue, for old questions)
  - [x] executor poll at step boundaries, throttled, applying answers to the live run
  - [x] repo registry; `factory watch --answers` with detached resume; launchd plist template
- [x] **M3 Decide and go on**
  - [x] default decision for safe questions, one per milestone record and reason, loop guard kept, recorded `by: default`
  - [x] late override: reopen an open milestone with the owner's action, or file a `factory:followup` issue
- [x] **M4 Surfaces**
  - [x] `factory questions [--all] --json`: open questions across registered repos with full content
  - [x] `/factory:answer` skill: one AskUserQuestion dialog per question (options with consequences, recommended first), then `factory answer`
  - [x] `factory top`: curses TUI listing runs (repo, run, milestone, step, state, age, cost) and open questions; keys to answer
- [x] **M5 Starting a run (owner 2026-12-19: "Both")**
  - [x] approving the plan starts the run: `factory go` runs the run's own preflight as a dry check, then starts `factory run <issue>` detached with a log; a failing preflight stops GO with the reason, before the owner leaves
  - [x] a `factory:ready` label on GitHub starts it: one launchd service `factory watch --all --follow --answers` over the registry starts ready issues and resumes answered runs
  - [x] `/factory:run` skill: GO ends with "started, log at …", never a command for the owner
  - [x] build output the engine copies into a task checkout (`wt step copy-ignored`) is excluded from git status, so a repo without `.gitignore` cannot park a task
- [x] **M6 Linear and beads (owner 2026-12-19: "this should also work for linear, and beads")**
  - [x] Linear: `create` applies labels (always `factory`, also on milestones); `ask` makes a sub-issue of the run issue labelled `factory` and `factory:question`; `upsert_status` edits one marker comment (`commentUpdate`); `decided` comments, then moves the question to the team's first completed state (labels stay); `comments_since` is one `comments(filter: createdAt)` query for the workspace
  - [x] beads: `create` and milestones carry `factory` (`--labels`); `ask` makes a child bead labelled `factory` and `factory:question`; `upsert_status` writes one status note into the bead's notes field; `decided` comments, then closes the child bead; `comments_since` keeps the port default (local, free)
  - [x] one end-to-end test per tracker (fake GraphQL transport, fake `bd`): asked as its own issue, reply "2" recorded as the owner, mirrored, issue closed
  - Calls: `children()` leaves out question issues on both (a question sub-issue is not a milestone). `COMMENT_TRACKERS` gains `beads`, so replies are read there; beans stays on the defaults (local command only). `bd` has no comment edit, so the status is the notes field (`--notes=`), one note and no history. Linear `close` and bd `close` for a question skip `set_state`, which would strip `factory:question`. Linear reads comments one page deep (250).
  - **`tracker.owner` values**: Linear is the owner's Linear account email (the adapter reports a comment author as the user's email, else name; the check is case-insensitive). beads is bd's actor, by default `git config user.name` of the machine that writes the reply (or `$BEADS_ACTOR`); a reply typed in another clone needs the same actor name.
- [ ] **Ship**: tests per item fail on main first, full suite, 2.9.0 bump in the three places, one PR, auto-merge, install, memory updated

## How the owner uses it

- **Approve:** approving the plan runs `factory go`, which checks the preflight and starts the run by itself (log in `.factory/logs/run-<issue>.log`); `--no-start` opts out.
- **Label:** put `factory:ready` on an issue and the watcher starts it (an issue GO never set up still waits for its plan approval).
- **Questions:** answer with `/factory:answer`, a GitHub reply or `factory top`.
- **Once:** `factory watch --answers --install`, then the printed `launchctl bootstrap` line. The job runs `factory watch --all --follow --answers`.

## Risks

- **Live proof**: FakeTracker tests fail on main first; the live check is r3's first real question, never test issues on app repos.
- **Laptop off**: nothing runs or resumes; answers wait on GitHub and are picked up when it is back.
- **Late override after merge**: can only become a follow-up issue.
- **API cost**: polling uses `gh` with a 60 s throttle per run; one call per open question issue.
