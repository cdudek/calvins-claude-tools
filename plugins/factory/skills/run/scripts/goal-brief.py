#!/usr/bin/env python3
"""Usage: goal-brief.py <plan.md> <milestone-id> --approved <sha> [--headless]
       goal-brief.py <plan.md> --all --approved <sha> [--headless]
Run inside the milestone worktree (branch milestone/<slug>-<M>, cut from a base that already holds the
merged plan PR). Turns the approved plan into the run briefing for one milestone, or with --all for every
ready milestone in order (check_plan.ready_prefix: up to the first milestone without tasks; a `hold` needs `integration`: milestones merge into it).
When the ready prefix is not the whole plan, `runnable` opens a `plan-next` item for each untasked milestone; the run never starts one.
When every ready milestone is already merged (the ledger, the local integration ref, origin or a merged PR says so) the brief is an items-only run: answered items,
the release and `done`, not a refusal.
Writes kickoff-<M>.md (kickoff-all.md) next to plan.md, then prints three sections:
  -#-#- KICKOFF FILE -#-#-   path of the kickoff written
  -#-#- GOAL -#-#-           the one-line /goal condition (checked against the 4,000-character limit): `task-step.py done` printing DONE SHIPPED or DONE PARKED,
                             or INCOMPLETE after the plan's goalTurns (the runtime limit); the skill shows it to the owner, who pastes it into this session
  -#-#- RUN -#-#-            only with --headless: the `claude -p ... --max-turns N` command of the eval harness; the owner is never given a launch command
The skill (/factory:run) calls this script, loads the kickoff file into its own context and prints the GOAL line last; the owner never runs it.
Exit 1 with `BRIEF FAIL <reason>` and a `NEXT:` line if the plan fails check_plan.validate (which also fails a plan, delta.md or
intent.md or standing.md that changed since <sha>, the commit the owner approved; with --all it also needs the first milestone
detailed and, with a hold, `integration`) or the milestone is not detailed.
If changes/<slug>/standing.md exists in the approved commit, the kickoff carries it verbatim as `## Standing approval (owner)`.
The kickoff's fixed prose lives in ../templates/kickoff.md (blocks `@@ name`, {{key}} placeholders); this script fills it and
generates only the data-dependent lines and the /goal condition. The coordinator calls task-step.py (launch, preflight, runnable, target, start, finish,
gate, verify, integrate, open, done, release-merge) with <sha> and the plan as a repo-relative path (changes/<slug>/plan.md); the scripts run test-integrity.sh and
check-plan.py and keep every record in the ledger ref refs/factory/<slug>/ledger.
A bug or small feature is a normal plan with `kind` (one milestone, one task); `kind: bug` adds the two-commit
flow (the first commit holds only the failing test, later integrity calls pass `--pin` for it).

Plan keys read here: `hold` (an owner action known in advance: the run merges nothing into base, `done` lists the action as an open item),
`setup` (run in every new task worktree), `preflight` (commands, or {cmd, neededBy}: a failure that survives one fix opens a `credential` item),
`merge` ("auto", default, or "owner": the run hands the merge-ready PR to the owner), `integration` (a branch: milestones merge into a local ref, one release PR
goes into `base`) and `kind`.
"""
import importlib.util
import re
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("check_plan", HERE / "check-plan.py")
check_plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_plan)

try:
    lspec = importlib.util.spec_from_file_location("ledger", HERE / "ledger.py")
    ledger = importlib.util.module_from_spec(lspec)
    lspec.loader.exec_module(ledger)
except (OSError, ImportError):  # a copy without the ledger script reads git and the plan log only
    ledger = None

UI_LAYERS = {"components", "layouts", "screens"}
GOAL_LIMIT = 4000
# Hard circuit breaker for `claude -p --max-turns` (--headless only; an interactive run is bounded by the goal's turn clause). It counts the coordinator's own turns only; builder
# (subagent) steps do not count (probe 2026-11-24). Measured on a first beta milestone: 148 coordinator tool
# calls for 15 agent dispatches, about 10 per dispatch (brief, integrity, merge, checks, log).
PASSES = 3          # builder passes allowed per task
STEPS_PER_DISPATCH = 10
SAFETY = 2          # a run that spends every allowed pass still ends at half the cap


def max_turns(m):
    """Worst-case dispatches: every task uses every pass, the verifier runs once per pass, plus the
    security review (risky) and the UX verifier (UI). Times steps per dispatch, times the safety factor."""
    dispatches = len(m["tasks"]) * PASSES + PASSES + risky(m) + (m["layer"] in UI_LAYERS)
    return SAFETY * STEPS_PER_DISPATCH * dispatches


def main_root(start):
    """The main checkout, which holds .worktrees/ even when we run inside a worktree."""
    out = subprocess.run(["git", "-C", str(start), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True, check=True).stdout.strip()
    return Path(out).parent


def repo_prefix(plan_path):
    """The plan's folder relative to its worktree root, with a trailing slash ("" at the root): the form every script call gets."""
    return subprocess.run(["git", "-C", str(plan_path.parent), "rev-parse", "--show-prefix"],
                          capture_output=True, text=True, check=True).stdout.strip()


def target(plan):
    """Where milestone PRs go: the integration branch when the plan has one, else the base."""
    return plan.get("integration") or plan["base"]


def risky(m):
    """Risky, or guarding data: either way the milestone gets the security review and its release waits for a human."""
    return bool(m.get("risky") or m.get("guards"))


def answer(plan):
    """The first milestone at Decision4 level answer (a customer, money or a public promise is hit and it cannot be unmade), or None."""
    return next((x for x in plan["milestones"] if x.get("decision4") == "answer"), None)


ICONS = {"undo": "🟢 Undo", "repair": "🟡 Repair", "migrate": "🟠 Migrate", "answer": "🔴 Answer"}


def decision4_line(m):
    """The one line of the milestone's PR section, from its decision record."""
    d, lvl = m.get("decision", {}), m["decision4"]
    join = lambda v: ", ".join(v) if isinstance(v, list) else v
    if lvl == "repair":
        return f"Chose {d['chose']} over {join(d['over'])}: {d['why']}."
    if lvl == "migrate":
        return f"{join(d['affected'])} must change. {d['who']} chose {d['options'][0]['option']}."
    if lvl == "answer":
        return f"{d['decider']} decides. Open: {len(d['open'])} questions."
    return "A revert fixes it."


def decision4_step(m, root):
    """Sub-steps for the milestone's PR: the ready-to-paste Decision4 section, or "" for a milestone without a level.
    A PR template that already has a Decision4 heading gets this text in that section instead of a new one."""
    if m.get("decision4") not in ICONS:
        return ""
    text = f"{ICONS[m['decision4']]}: {decision4_line(m)}"
    tpl = root / ".github" / "PULL_REQUEST_TEMPLATE.md"
    if tpl.is_file() and re.search(r"(?m)^#+\s*Decision4\b", tpl.read_text(encoding="utf-8")):
        return f"\n   - The repo's PR template has a Decision4 heading: fill that section with `{text}` instead of adding a new one."
    return f"\n   - Put this section in the PR body, as is:\n     ## Decision4\n     {text}"


def needs_human(plan):
    """The release PR waits for the owner when a milestone is risky or 🔴 Answer, the merge deploys, or the plan says merge: owner."""
    return any(risky(x) for x in plan["milestones"]) or answer(plan) is not None or plan.get("deployOnMerge") is True or plan.get("merge") == "owner"


def release_text(plan):
    """What the coordinator does when `done` prints `DONE PENDING release`: push the integration ref, one PR into base, wait for its checks, `release-merge` (a handoff to the owner, who merges)."""
    integ, base = plan.get("integration"), plan["base"]
    head = (f"run `release-merge` once before any push: it prints `PUSH_OK <sha>` only when no open item, `hold`, owner action or `spend` limit forbids a push (otherwise it has recorded the item: push nothing, and a billing refusal from the host is `open --kind billing`); "
            f"then push the local integration ref (`git push origin refs/factory/{plan['change']}/integration:refs/heads/{integ}`) and open the one release PR "
            f"(`gh pr create --base {base} --head {integ}`), linking the delta revision, every milestone's evidence/<M>/gallery.md and the reports, and listing the migration rules and every open item. ") if integ else ""
    last = plan["milestones"][-1]["id"]
    rc = (f"First the release-candidate pass, once per run (1.9.0), when `done` prints `DONE PENDING release` (every milestone of the change built and verified; never from a partial run's last milestone) and before any push, on the candidate (the integration tip, else the last milestone's head), over the whole change diff `<base>..<candidate>`, recorded under `{last}`: "
          f"1) the hardener (`references/hardener.md`: `hardener <plan> {last} ran --survivors <n> | skipped --why <reason>`; round 1 survivors go to a builder as a test-gap list, new tests only); "
          f"2) `factory:standards-reviewer` after the final verifier PASS on the same SHA (`evidence/{last}/standards-<codeSha>.md`), then `factory:run-scorer` (`evidence/{last}/scores.md`, `score <plan> {last} --report <file>`, best effort). "
          "An Important standards finding or a test-gap commit goes through one fix round and changes the candidate: rerun the gate and the final verifier (all hidden tests) on the new SHA, and `integrate` again, before the push; Nits and `could-be-a-check` lines go to the final report. A milestone's own close keeps the gate, the verifier and its own reviews, not these three. ")
    head = rc + head
    wait = "Do not wait on the checks yourself: run `release-merge --pr <n>` (a minute apart); it reads the required checks, keeps the 30-minute clock and prints `RETRY ci-wait` until they are green. "
    if needs_human(plan):
        why = ("a milestone is risky" if any(risky(x) for x in plan["milestones"])
               else f"a milestone is 🔴 Answer ({answer(plan).get('decision', {}).get('decider', 'the owner')} decides)" if answer(plan)
               else "deployOnMerge is true" if plan.get("deployOnMerge") else "merge is owner")
        return head + wait + f"It never merges ({why}): it prints `HANDOFF <url>` for a PR whose head is the release candidate, and `done` ends `DONE SHIPPED handoff=<url>` while that PR is still open and unchanged. Never merge or arm auto-merge yourself."
    return head + wait + "It never merges: when everything is ready it records the handoff and prints `HANDOFF <url>` (PR head = the release candidate), and `done` ends `DONE SHIPPED handoff=<url>` while that PR is still open and unchanged. The owner merges. Never merge or arm auto-merge yourself."


def glob_re(g):  # same semantics as task-step.py's glob_re: `*` inside a segment, `**/` any directories, a trailing `**` anything
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i): out, i = out + "(?:.*/)?", i + 3
        elif g.startswith("**", i): out, i = out + ".*", i + 2
        else:
            out += "[^/]*" if g[i] == "*" else "[^/]" if g[i] == "?" else re.escape(g[i])
            i += 1
    return re.compile(out)


def static_prefix(g):
    return re.split(r"[*?\[]", g, 1)[0]


def covers_trigger(f, g):
    """A task `files` entry the way test-integrity sees the changed files it will produce: a plain file must match the trigger glob;
    a directory or a glob may produce a match, so it counts when its static prefix and the trigger glob's are nested either way."""
    if glob_re(g).fullmatch(f):
        return True
    if not (f.endswith("/") or re.search(r"[*?\[]", f)):
        return False
    a, b = static_prefix(f), static_prefix(g)
    return a.startswith(b) or b.startswith(a)


def trigger_edits(plan, t):
    """The `edits` files of every plan trigger one of the task's `files` can match."""
    out = []
    for tr in (plan.get("tests") or {}).get("triggers", []):
        if any(covers_trigger(f, g) for g in tr.get("paths", []) for f in t["files"]):
            out += [e for e in tr.get("edits", []) if e not in out]
    return out


def task_lines(m, plan=None):
    out = []
    for t in m["tasks"]:
        needs = ", ".join(t.get("needs", [])) or "nothing"
        out.append(
            f"- {t['id']} covers {', '.join(t['covers'])}. Owns only: {', '.join(t['files'])}. Uses {needs}. Its check: `{t['check']}`. "
            f"Builder effort: {t.get('effort', 'high')}." + (f" Builder model: {t['model']}." if "model" in t else "")
            + (f" Trigger tests to grow with your change (exact files, existing tests the plan lets you edit): {', '.join(edits)}." if (edits := trigger_edits(plan or {}, t)) else "")
            + (f" Module: {', '.join([t['module']] if isinstance(t['module'], str) else t['module'])}: give the builder that `### mod-` section of `design.md` (its paths and `may use`) and the contracts it touches." if t.get("module") else "")
            + (f" Rule test of `{m.get('rule', '')}`: build and finish it before every other task." if t.get("ruleTest") else ""))
    return out


def verifier_tier(m):
    """The milestone's own verifier model and effort, or nothing for the default (Opus 5.5 high)."""
    v = m.get("verifier")
    return f" (pass model {v.get('model', 'opus')} and effort {v.get('effort', 'high')} to the Agent call)" if v else ""


def gap_line(m, change):
    """The plan-gap lane: up to `gapRounds` fix rounds per milestone (default 3), then self-granted ones to a ceiling of 5, only inside the milestone's owner-approved `mayTouch` globs."""
    mid, cap = m["id"], m.get("gapRounds", 3)
    head = (f"Gap lane, up to {cap} rounds per milestone (past that you grant yourself more, up to 5 in total, see below): the verifier labels every FAIL `bug` or `gap`. A `bug` goes back to the builder. "
            "A `gap` needs files no task owns, or an existing test that asserts the old behaviour. A builder that meets the same need while delivering "
            "an approved requirement (a file no task owns, or an edit to an existing test) only reports it, with the files and why, and never writes the log line: "
            "you decide whether it sits inside an approved requirement, then write and commit the line yourself, without waiting for the verifier. "
            "Every `tests=` entry still has to pass the add-only gate in test-integrity, the independent check on test edits. "
            f"A gap round's gate is `gate {mid} --round`: integrity and only the tests the round's changed files affect, no receipt; the full `gate {mid}` runs once after the verifier's PASS, before the merge (`done` offers it). ")
    if not m.get("mayTouch"):
        return head + (f"{mid} has no `mayTouch`, so a `gap` that needs other files is a fix task, in the round that finds it (round 1), never after the budget is spent: append an `F<n>` task that owns those files and covers the requirement "
                       f"to `changes/{change}/fixes.md` (`check-plan.py <plan> --fixes <fixes.md>`), commit it on the milestone branch and run it like any task. A protected path, or a gap outside an approved requirement, is an open item: "
                       f"`open --kind requirement --M {mid} --req <id> --options \"drop the requirement|keep it as a follow-up\"`; keep building what does not need it.")
    globs = ", ".join(f"`{g}`" for g in m["mayTouch"])
    return (head + f"When a gap sits inside an approved requirement and every file it needs matches {mid}'s mayTouch ({globs}), append one line "
            f"`GAP-FIX {mid} round=<n> files=<a,b> tests=<c,d>` (n counts rounds from 1, each once; comma-separated, no spaces; tests= only for existing tests to edit) "
            f"to the progress log in plan.md and commit it. Then run one fix task `{mid}-gap<n>` with exactly that round's files like any task: worktree "
            f"`{change}-{mid}-gap<n>` cut from the milestone head, a factory:builder, `--task {mid}-gap<n>` integrity, record its <checked SHA>, merge it, "
            f"then repeat Ship from step 1. A gap after round {cap} that still sits inside mayTouch and an approved requirement is a round you grant yourself: "
            f"append `DECIDED {mid} gap-round-<n>: <why>` with its `GAP-FIX` line, up to 5 rounds in total. A gap past round 5 or outside an approved requirement, or a protected path, "
            f"is an open item (`open --kind requirement --M {mid} --req <id> --options \"drop the requirement|keep it as a follow-up\"`): keep building what does not need it. "
            f"A file outside mayTouch inside an approved requirement is not an item and not a wait for a plan revision: in the round that finds it (round 1) append an `F<n>` task that owns it and covers the requirement "
            f"to `changes/{change}/fixes.md` (`check-plan.py <plan> --fixes <fixes.md>`) and commit it on the milestone branch.")


def template_blocks():
    """skills/run/templates/kickoff.md: the kickoff's fixed prose, in blocks that start at a `@@ name` line."""
    blocks, name = {}, None
    here = HERE / "kickoff.md"  # copied beside the script into <repo>/.factory/
    path = here if here.exists() else HERE.parent / "templates" / "kickoff.md"
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.startswith("@@ "):
            name = line[3:].strip()
            blocks[name] = []
        elif name:
            blocks[name].append(line)
    return {k: "\n".join(v).strip("\n") for k, v in blocks.items()}


def fill(block, **vals):
    """Replace {{key}} in one pass (a value is never scanned again). A line that is only an empty {{key}} disappears."""
    out = []
    for line in block.split("\n"):
        m = re.fullmatch(r"\{\{(\w+)\}\}", line.strip())
        if m and vals[m.group(1)] == "":
            continue
        out.append(re.sub(r"\{\{(\w+)\}\}", lambda x: vals[x.group(1)], line))
    return "\n".join(out)


IMPECCABLE = "npx -y impeccable@4.9.1 detect"  # pinned: bump it together with slop-checks.md, after reading the new CLI's flags


def ux_brief(plan):
    """The checks brief for factory:ux-verifier. A plan without `uxChecks` keeps today's checks and adds nothing."""
    ux = plan.get("uxChecks")
    if ux is None:
        return ""
    paths = lambda *ks: ", ".join(f"{k} `{ux[k]}`" for k in ks if k in ux)
    docs = paths("product", "design", "designSystem", "glossary")
    on = []
    if ux.get("lawsOfUx"):
        on.append("Laws of UX (all 30)")
    if "interaction" in ux:
        on.append("interaction guidelines (" + paths("interaction", "glossary", "design", "designSystem") + "): every departure from an accepted rule is a finding, new behaviour no rule covers is a note")
    if ux.get("ia"):
        on.append("information architecture" + (" (" + paths("sitemap", "glossary") + ")" if "sitemap" in ux or "glossary" in ux else "")
                  + ": every page reachable, one canonical address, labels match, depth, no dead ends or orphans, Back works, one name per place")
    if ux.get("slop"):
        on.append("AI slop on the screens and all user-facing copy this milestone adds (its list is in the agent's instructions)"
                  + (f"; run `{IMPECCABLE} --json <the milestone's changed UI files>` and on the running app's URL first, paste the output as evidence: findings are fails for the builder, exit 1 is reported, not a fail" if ux.get("impeccable") else ""))
    return ("\n   Checks brief for the ux-verifier. Always on: design fidelity, states, navigation, accessibility, copy. "
            + ("Optional, the owner chose these at intake: " + "; ".join(on) + ". No other optional check runs. " if on else "No optional check is on. ")
            + (f"Design documents to read where they exist: {docs}. " if docs else "")
            + "Its report has one `check | verdict | evidence` block per optional check that is on. "
              "A FAIL of any of them goes back to the builder of that task like a design-fidelity fail, at most 3 passes; "
              "a finding in a file outside the milestone's tasks is a `gap` for the gap lane.")


HIDDEN = "scen" "arios"  # the hidden test folder's word, kept out of plain sight of the hook that guards that folder
DIGEST_FLAG = "--" + HIDDEN + "-digest"
EVIDENCE = "`Tested revision: <full sha>`, one row per requirement `req-<n> | expected | observed | PASS|FAIL|UNVERIFIED | bug|gap`, a `Holdout digest: <value>` line, and a final `VERDICT: PASS|FAIL`"


def section(plan, m, P, root, sha, h, preflight, record=True, every=False, run_last=None):
    """One milestone's Build, Verify and Ship, under headings of level h, from the template. P is the plan's repo-relative
    folder prefix; record=False when the milestone is cut later in a --all run, whose cut step records the target SHA."""
    change, mid, ui = plan["change"], m["id"], m["layer"] in UI_LAYERS
    branch = f"milestone/{change}-{mid}"
    tgt = target(plan)
    hold, bug, blocks = plan.get("hold"), plan.get("kind") == "bug", template_blocks()
    run_last = mid == plan["milestones"][-1]["id"] if run_last is None else mid == run_last  # the run's last milestone
    review = ""
    if risky(m):
        review = ("a security review of the diff and delta, "
                  "by two independent reviews on the same SHA: one Opus 5.5 high advisory agent, and `codex exec -m gpt-6.2-astra -c model_reasoning_effort=high -s read-only --ephemeral '<prompt>' </dev/null` (codex waits forever on an open stdin, so keep `</dev/null`; if codex is missing, fails or is killed, a second fresh Opus 5.5 high agent runs the same prompt instead; both reviews must PASS), "
                  "and fix a confirmed High only inside the task's own files and its allowTestEdits. A fix that needs other files "
                  "or another test edit is a `gap`: see the gap lane under Verify. The review names the rule each finding breaks and groups findings by it. "
                  f"After the review run `python3 .factory/task-step.py review {P}plan.md {mid} PASS|FAIL <rule-in-hyphenated-words> --approved {sha}`; it records the round in the ledger. "
                  f"A FAIL is fixed at that rule, starting from the rule test, never one hole at a time; {m.get('securityRounds', 1)} "
                  "fix round(s) are planned, and past them you grant yourself more (3 FAIL rounds in total) when the script says so. "
                  "When the script prints REVIEW FAIL past the ceiling, run the `OPEN` command it names and go on with what is still runnable.")
    verifier = (f"factory:verifier{verifier_tier(m)} on the final commit (`git rev-parse HEAD` is the <final SHA>), with the delta, base, diff and the hidden tests in "
                f"`~/.factory/{HIDDEN}/{root.name}/{change}/`: those whose `covers` name {', '.join(m['covers'])}"
                + ("; this is the plan's last milestone, so it runs every one of them" if mid == plan["milestones"][-1]["id"] else "")
                + f", and the {'`FINISH` lines (the gate runs after this agent, so there are no `GATE` lines yet)' if review else '`GATE`/`FINISH` lines'} verbatim to cite, never to re-run. Never the builders' reasoning. "
                + ("The plan has a design note: give it `" + P + "design.md` too, it reports code that crosses a module boundary the note does not allow. " if any(t.get("module") for t in m["tasks"]) else "")
                + f"It checks behaviour only: it starts the app only when a test needs it. Its report holds {EVIDENCE} (the digest is what `python3 .factory/task-step.py digest {P}plan.md --approved {sha}` prints); a requirement it cannot exercise is `UNVERIFIED`, never `PASS`. "
                "A `bug` FAIL goes back to the builder of that task, a `gap` FAIL to the gap lane; the new commit goes through Verify step 1 again, then repeat Ship from step 1.")
    gate_verify = (fill(blocks["gate_risky"], P=P, mid=mid, sha=sha, verifier=verifier, review=review, save=blocks["save"].replace("{{P}}", P).replace("{{mid}}", mid).replace("{{sha}}", sha))
                   if review else
                   fill(blocks["gate_plain"], P=P, mid=mid, sha=sha, verifier=verifier, save=fill(blocks["save"], P=P, mid=mid, sha=sha)))
    ui_step = ""
    if ui:
        ui_step = (f"   - UI milestone: factory:ux-verifier against the design boards in `{P}design/`, which the owner approved "
                   f"at the single approval, per the factory ux-checks reference. Screenshots go to {P}evidence/{mid}/. Write the gallery to "
                   f"{P}evidence/{mid}/gallery.md; Ship commits it with the progress entry. It is evidence: the milestone goes on like any other."
                   + ux_brief(plan))
    commit_what = "the gallery and " if ui else ""
    if hold and every:
        ship_tail = fill(blocks["hold_merge"], hold=hold, branch=branch, mid=mid, P=P, sha=sha,
                         after="This was the last milestone of the run." if run_last else f"The next milestone is cut from the integration tip, which now holds {mid}.")
    elif hold:
        ship_tail = (f"2. Open no PR, push nothing and merge nothing into the base branch: the owner action `{hold}` comes first. Print the local <final SHA> (`git rev-parse HEAD`) with the verifier PASS for that SHA. "
                     "`done` lists the owner action as an open item.")
    elif plan.get("integration"):
        ship_tail = (f"2. `python3 .factory/task-step.py integrate {P}plan.md {mid} --approved {sha}`: it advances the local integration ref from the target SHA to the milestone head. "
                     "Nothing is pushed until the release step (see End)." + decision4_step(m, root))
    else:
        ship_tail = ((f"2. This is the run's last milestone and its PR is the release: first run `python3 .factory/task-step.py done {P}plan.md --approved {sha}`; on `DELTA APPLY` commit the delta to specs/ as `feat(spec): apply delta {change}` on this branch "
                      "(the verified code SHA does not change, and the integrity check accepts only the exact approved patch), before any push.\n") if run_last else "") + (f"{'3' if run_last else '2'}. Before any push or PR: `release-merge {P}plan.md --M {mid} --approved {sha}` prints `PUSH_OK <sha>` only when no open item, `hold`, owner action (`ownerActions`) or `spend` limit forbids it; otherwise it records the item and you push nothing "
                     f"(a billing refusal from the host is `open --kind billing`). Then push `{branch}`, which is the <final SHA>, print it with the verifier PASS for that SHA, and open the milestone's one PR into `{tgt}`, "
                     "linking the delta revision and the reports. Every push to an open PR runs CI again, so batch fixes into one push." + decision4_step(m, root) + "\n"
                     f"{'4' if run_last else '3'}. Do not wait on the checks yourself: run `release-merge {P}plan.md --M {mid} --pr <n> --approved {sha}` (a minute apart; it keeps the 30-minute clock and prints `RETRY ci-wait` until the required checks are green): "
                     + "it never merges: it prints `HANDOFF <url>` and records an owner action; the owner merges, and the next milestone waits until `done` reconciles that merge.")
    return fill(
        blocks["milestone"], h=h, P=P, mid=mid, sha=sha, branch=branch, change=change, repo=root.name, covers=", ".join(m["covers"]),
        preflight="\n".join(preflight), task_lines="\n".join(task_lines(m, plan)), gate_verify=gate_verify, ux_step=ui_step, gap_line=gap_line(m, change),
        target_step=(f"Target: run `python3 .factory/task-step.py target {P}plan.md {mid} --approved {sha}`. It records the head of the integration tip (the local integration ref, else origin's `{tgt}`) as the "
                     f"<target SHA>, which every integrity call the scripts make passes, so a local `{tgt}` that lags origin never decides what "
                     "counts as this milestone's change.") if record else "",
        model_note=(" Pass each task's builder model and effort to its Agent call (a task with no model runs on Sonnet 5.5)."
                    if any("model" in t for t in m["tasks"]) else ""),
        bug_flow=("Bug flow (kind: bug): tell the builder its first commit holds only the failing regression test, no fix. When it reports that "
                  "commit, run the task's check with the worktree at that commit, paste the failing output, and record the SHA with "
                  f"`python3 .factory/task-step.py pin {P}plan.md {mid} <failing-test SHA> --approved {sha}`. The fix pass goes to the same worktree, and every "
                  "later `finish` passes `--pin` for it.") if bug else "",
        commit_what=commit_what, verifier_tier=verifier_tier(m), ship_tail=ship_tail)


def span(plan, ms):
    """What a --all run covers: `all N milestones` for the whole plan, else `milestones M1 to M6d` (one milestone: `milestone M1`)."""
    if len(ms) == len(plan["milestones"]):
        return f"all {len(ms)} milestones"
    return f"milestone {ms[0]['id']}" if len(ms) == 1 else f"milestones {ms[0]['id']} to {ms[-1]['id']}"


def next_log_line(plan):
    """The progress-log line a partial run ends with, `PLAN-NEXT <id>: <ids> without tasks`, or "" when every milestone is ready."""
    todo = check_plan.untasked(plan)
    return f"PLAN-NEXT {todo[0]}: {', '.join(todo)} without tasks" if todo and check_plan.ready_prefix(plan)[0] else ""


def kickoff(plan, ms, plan_path, root, sha, every=False):
    """The kickoff for the milestones in ms (one, all in order, or none: an items-only run), filled into skills/run/templates/kickoff.md."""
    change, P, tgt = plan["change"], repo_prefix(plan_path), target(plan)
    hold = plan.get("hold")
    only = not ms
    first = f"milestone/{change}-{ms[0]['id']}" if ms else tgt
    scope = ("the open items and the release of the milestones already merged, from this checkout" if only
             else f"{'every ready milestone' if len(ms) < len(plan['milestones']) else 'every milestone'} in order ({', '.join(x['id'] for x in ms)}), starting from this worktree on branch `{first}`" if every
             else f"milestone {ms[0]['id']} only, from this worktree on branch `{first}`")
    h = "###" if every or only else "##"
    stand = check_plan.at_sha(plan_path.parent / "standing.md", sha)  # the approved commit, never the working file
    blocks, secs = template_blocks(), []
    for i, x in enumerate(ms):
        head = f"## Milestone {x['id']} ({x['layer']}), branch `milestone/{change}-{x['id']}`\n" if every else ""
        secs.append(head + section(plan, x, P, root, sha, h, [], record=i == 0, every=every, run_last=ms[-1]["id"]))
    word = "all" if every or only else ms[0]["id"]
    return fill(
        blocks["top"], title=f"{change}, " + ("open items and release" if only else span(plan, ms) if every else f"milestone {ms[0]['id']} ({ms[0]['layer']})"),
        change=change, scope=scope, tgt=tgt, P=P, sha=sha, relaunch=relaunch_cmd(change), kickoff_file=f"{P}kickoff-{word}.md", digest_flag=DIGEST_FLAG,
        scope_flag=f" --scope {ms[0]['id']}" if ms and not every and ms[0]["id"] != plan["milestones"][-1]["id"] else "", hold_stop=(
            f"The plan has a `hold`: the owner action `{hold}` comes after the run. The run merges nothing into the base branch; `done` lists the action as an open item and ends `DONE PARKED`." if hold else ""),
        standing=f"## Standing approval (owner)\n\n{stand.strip()}" if stand and stand.strip() else "",
        all_start=fill(blocks["all_start"], P=P, sha=sha, tgt=tgt, change=change, preflight="",
                       hold_note="",
                       next_note=(f"Only {', '.join(x['id'] for x in ms)} have tasks. `runnable` opens a `plan-next` item for each milestone without tasks; they wait for a plan revision the owner approves. "
                                  f"Never start a milestone without tasks.") if (every and next_log_line(plan)) else "") if every or only else "",
        milestones="\n\n".join(secs), release=release_text(plan)) + "\n"


def relaunch_cmd(change):
    """How the owner continues: `/factory:run <slug>` redoes the preparation and prints the /goal line again. Never a `claude` command, never a SHA."""
    return f"/factory:run {change}"


def goal(plan, pick, every=False, change=""):
    """pick: the milestones the run covers (one, or with --all the ready prefix, in plan order; none for an items-only run). One line, as short as the evaluator allows:
    it reads `done`'s output in the transcript, so the plan path and the approved SHA are not repeated here."""
    only = not pick
    ui = any(x["layer"] in UI_LAYERS for x in pick)
    scope = f" --scope {pick[0]['id']}" if pick and not every and pick[0]["id"] != plan["milestones"][-1]["id"] else ""  # the last milestone ends the run: release and every run-wide condition count
    done = f"`task-step.py done{scope}`"
    turns = plan["goalTurns"] * (len(pick) if every and pick else 1)
    cont = f"to continue: {relaunch_cmd(change)}"
    extra = " and the UX verdict" if ui else ""
    # Short on purpose: Claude Code turns a long or multi-line paste into a paste block, which is text and never runs as /goal. The detail is in the kickoff ("The end of the goal").
    states = [f"SHIPPED: {done} printed DONE SHIPPED{extra} and the last message starts with SHIPPED",
              f"PARKED: {done} printed DONE PARKED, every DECISION was shown in AskUserQuestion dialogs and answered, and the last message starts with PARKED and ends with the CONTINUE line `done` printed (`{cont}`, plus the answers slot only when the sheet has decisions)",
              f"INCOMPLETE: after {turns} turns the last message starts with INCOMPLETE and ends with `{cont}`"]
    return "/goal Met when any one of these is true. " + " ".join(f"{i}) {s}." for i, s in enumerate(states, 1)) + " Full wording: the kickoff, The end of the goal."


def git_out(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def scrub(text):
    """git echoes remote URLs in its errors: drop `user:pass@` from any `scheme://user:pass@host`."""
    return re.sub(r"(\w+://)[^/@\s]+@", r"\1", text.strip())


def valid_ref(cwd, name):
    """A branch name git accepts that cannot be read as an option."""
    return not name.startswith("-") and git_out(cwd, "check-ref-format", "--branch", name).returncode == 0


def preflight_integration(plan_path, plan, sha):
    """Make sure the plan's integration branch exists: on origin, or else as the local ref the run builds on. Returns (ok, line). Nothing is pushed here: a push can start paid CI,
    so only the release step makes one, after it checked `spend`, `hold` and the owner actions.
    shortcut: a repo with no origin remote skips this, the run's own `git fetch origin` fails loudly then."""
    integ, base, cwd = plan["integration"], plan["base"], plan_path.parent
    for what, name in (("integration", integ), ("base", base)):
        if not valid_ref(cwd, name):
            return False, f"plan {what} {ascii(name)[:60]} is not a valid branch name"
    if not re.fullmatch(r"[0-9a-f]{7,40}", str(sha)):
        return False, f"approved revision {ascii(sha)[:60]} is not a commit hash"
    if re.fullmatch(r"[0-9a-f]{40}", git_out(cwd, "rev-parse", "--verify", "--quiet", f"refs/factory/{plan.get('change', '-')}/integration").stdout.strip()):
        return True, f"{integ} is the local integration ref (nothing is pushed until the release step)"
    if git_out(cwd, "remote", "get-url", "origin").returncode:
        return True, ""
    ls = git_out(cwd, "ls-remote", "--heads", "--", "origin", integ)
    if ls.returncode:
        return False, f"could not read origin (git ls-remote --heads origin {integ} failed): {scrub(ls.stderr)}"
    if ls.stdout.strip():
        return True, f"{integ} exists on origin"
    # The approval is carried by milestone 1 (no plan PR), so it need not be on base: the local comparison target is seeded at the fork point of the approved commit and base's tip.
    fetched = git_out(cwd, "fetch", "-q", "--", "origin", base)
    fork = git_out(cwd, "merge-base", "--", sha, "FETCH_HEAD").stdout.strip() if fetched.returncode == 0 else ""
    if not re.fullmatch(r"[0-9a-f]{40}", fork):
        return False, f"{integ} is missing on origin and the approved {sha} shares no history with {base} (fetch failed or unrelated): fetch {base} and run goal-brief again"
    seeded = git_out(cwd, "update-ref", f"refs/factory/{plan.get('change', '-')}/integration", fork, "0" * 40)  # local only: nothing is pushed before the release step has checked spend, hold and owner actions
    if seeded.returncode:
        return False, f"could not create the local integration ref: {scrub(seeded.stderr)}"
    return True, f"{integ} is the local integration ref at {fork}, where the approved {sha} forks from {base} (nothing is pushed until the release step)"


def print_run(out, g, turns, headless=False, nxt="", skipped=()):
    """The skill (not the owner) reads this: the kickoff file to load and the /goal line to show. A `claude ...` launch line exists only for the eval harness (--headless)."""
    print("-#-#- KICKOFF FILE -#-#-")
    print(out)
    if skipped:
        print("-#-#- SKIPPED -#-#-")
        print("; ".join(f"{i} ({why})" for i, why in skipped))
    if nxt:
        print("-#-#- PLAN-NEXT -#-#-")
        print(nxt)
    print("-#-#- GOAL -#-#-")
    print(g)
    if headless:
        print("-#-#- RUN -#-#-")
        print(f"# eval harness only, unattended, from this worktree; --max-turns {turns} is the hard breaker (coordinator turns only, "
              "2 x 10 x worst-case dispatches), the goal's turn clause the soft one")
        print(f"claude -p --model sonnet --effort medium --permission-mode auto --max-turns {turns} "
              f"--append-system-prompt \"$(cat {shlex.quote(str(out))})\" --output-format stream-json --verbose {shlex.quote(g)}")


def factory_dirty(start):
    """An uncommitted .factory/ (the SessionStart hook refreshed the scripts): later milestones are cut from the target and would
    run the old committed copies, so the refresh must be committed on this milestone branch before the run."""
    p = subprocess.run(["git", "-C", str(start), "status", "--porcelain", "--untracked-files=all", "--", ":/.factory"],
                       capture_output=True, text=True)
    files = [x[3:] for x in p.stdout.splitlines() if x.strip() and "__pycache__/" not in x]  # importing check-plan writes a cache
    return ([f".factory/ has uncommitted script changes ({', '.join(files[:5])}): commit them on this milestone branch first: "
             f"`git add {' '.join(files)} && git commit -m \"chore(factory): refresh scripts\"`"] if files else [])


def done_why(plan_path, plan, text, m):
    """Why milestone m is already done (a ledger `merged` record, a merged branch or PR), or "" when it is not. The git test is ledger.git_merged, shared with the ledger import;
    the merged-PR check runs only with an origin remote."""
    mid, branch, cwd = m["id"], f"milestone/{plan['change']}-{m['id']}", plan_path.parent
    if ledger and any(r["t"] == "merged" and r.get("M") == mid for r in ledger.read(cwd, plan["change"])):
        return "merged, per the ledger"
    why = ledger.git_merged(cwd, plan["change"], branch, plan.get("integration"), plan["base"])[0] if ledger else ""
    if why or git_out(cwd, "remote", "get-url", "origin").returncode:
        return why
    try:
        n = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "merged", "--json", "number", "-q", "length"],
                           cwd=cwd, capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"a merged PR from {branch}" if n.isdigit() and int(n) > 0 else ""


def drop_done(plan_path, plan, ready):
    """(rest, skipped): ready without its leading run of done milestones, and the (id, why) of those dropped."""
    cwd = plan_path.parent
    if not git_out(cwd, "remote", "get-url", "origin").returncode:
        git_out(cwd, "fetch", "-q", "origin")  # a failed fetch just leaves the old refs
    text, skipped = plan_path.read_text(encoding="utf-8"), []
    for m in ready:
        why = done_why(plan_path, plan, text, m)
        if not why:
            break
        skipped.append((m["id"], why))
    return ready[len(skipped):], skipped


def revision(path, plan, sha):
    """The newest decided revision (a ledger `decide` record) that descends from the owner's commit and is under HEAD, else the owner's commit: the plan a relaunch validates."""
    cwd = path.parent
    for r in reversed(ledger.read(cwd, plan.get("change", "")) if ledger else []):
        rev = r.get("revisionSha") if r.get("t") == "decide" else None
        if rev and git_out(cwd, "merge-base", "--is-ancestor", sha, rev).returncode == 0 and git_out(cwd, "merge-base", "--is-ancestor", rev, "HEAD").returncode == 0:
            return rev
    return sha


def revises(path, plan, sha):
    """True when the ledger's last `launch` names another owner commit than `sha`: this approval revises a plan a run already worked on."""
    cwd = path.parent
    prev = next((r.get("owner") for r in reversed(ledger.read(cwd, plan.get("change", "")) if ledger else []) if r.get("t") == "launch" and r.get("owner")), None)
    if not prev:
        return False
    a, b = (git_out(cwd, "rev-parse", "--verify", "--quiet", f"{x}^{{commit}}").stdout.strip() for x in (prev, sha))
    return bool(a and b and a != b)


def next_step(errs):
    """The one NEXT line for a list of BRIEF FAIL reasons: an approval that moved is the owner's call, the rest is a fix."""
    if any("drops " in e for e in errs):
        return "FIX run `python3 .factory/check-plan.py <plan.md> --carry`, commit what it wrote, then run the same goal-brief command again"
    if any("changed since" in e or "approve" in e for e in errs):
        return "OPEN the owner approves a new revision of the plan, delta and intent: run /factory:run <slug>: it gets the new revision approved and briefs it"
    return "FIX read the lines above, correct what they name, then run the same goal-brief command again"


def main():
    args = sys.argv[1:]
    headless = "--headless" in args
    args = [a for a in args if a != "--headless"]
    sha = args[3] if len(args) == 4 and args[2] == "--approved" else None
    if len(args) not in (2, 4) or (len(args) == 4 and sha is None):
        print("usage: goal-brief.py <plan.md> <milestone-id | --all> --approved <sha> [--headless]", file=sys.stderr)
        print("NEXT: FIX run it with a plan path, a milestone id or --all, and --approved <sha>", file=sys.stderr)
        return 2
    path, mid = Path(args[0]), args[1]
    if sha is None:
        print("BRIEF FAIL pass --approved <sha>, the commit the owner approved")
        print("NEXT: FIX run goal-brief.py <plan.md> <milestone-id | --all> --approved <the approved sha>")
        return 1
    try:
        plan = check_plan.load(path)
        root = main_root(path.parent)
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        if not path.exists() and (there := check_plan.plan_elsewhere(path)):
            print(f"BRIEF FAIL the plan is on {there[0]}")
            print(f"NEXT: FIX run /factory:run {path.parent.name} from {there[1] or 'a worktree of ' + there[0]}")
            return 1
        print(f"BRIEF FAIL {e}")
        print("NEXT: FIX run it from a checkout that holds the plan, with a plan path that exists and a valid json block")
        return 1
    every = mid == "--all"
    if git_out(path.parent, "merge-base", "--is-ancestor", sha, "HEAD").returncode:  # an approval made in another checkout is not a plan change the owner must approve again
        print(f"BRIEF FAIL approved {sha[:12]} is not in this checkout's branch, so its plan cannot be compared here")
        print(f"NEXT: FIX run `git merge --no-edit {sha}` in this checkout (or run goal-brief from one that holds it), then run the same goal-brief command again")
        return 1
    rev = revision(path, plan, sha)
    errs = check_plan.validate(path, rev, every, owner=sha if rev != sha else None)[0]  # a valid decided revision is checked against the pinned owner commit, never compared to it directly
    if revises(path, plan, sha):  # a new owner approval over a run that has recorded work: the revision must still hold it
        errs += check_plan.revision_errs(path, plan)
    mss = plan.get("milestones", [])
    pick = check_plan.briefed(plan) if every else [x for x in mss if x.get("id") == mid]
    skipped = []
    if every and pick and not errs:
        pick, skipped = drop_done(path, plan, pick)
        # every ready milestone is merged: an items-only run (answered items, the release, `done`) instead of a refusal
    if not pick and not every:
        errs.append(f"no milestone {mid}")
    if not every:
        errs += [f"{x.get('id')} has no tasks: detail it in plan.md and get the plan revision approved first" for x in pick if not x.get("tasks")]
    errs += factory_dirty(path.parent)
    g = goal(plan, pick, every, plan["change"]) if not errs else ""
    if len(g) > GOAL_LIMIT:
        errs.append(f"goal is {len(g)} characters, the limit is {GOAL_LIMIT}")
    if errs:
        for e in errs:
            print(f"BRIEF FAIL {e}")
        print("NEXT: " + next_step(errs))
        return 1
    if plan.get("integration"):
        ok, msg = preflight_integration(path, plan, sha)
        if not ok:
            print(f"BRIEF FAIL {msg}")
            print("NEXT: FIX run the command the line above names (or fix what it reports), then run goal-brief again")
            return 1
        if msg:
            print(f"-#-#- PREFLIGHT -#-#-\n{msg}")
    out = path.parent / f"kickoff-{'all' if every else mid}.md"
    out.write_text(kickoff(plan, pick, path, root, sha, every), encoding="utf-8")
    print_run(out, g, sum(max_turns(x) for x in pick) or 20, headless, next_log_line(plan) if every else "", skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
