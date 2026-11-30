#!/usr/bin/env python3
"""Usage: goal-brief.py <plan.md> <milestone-id> --approved <sha> [--headless]
       goal-brief.py <plan.md> --all --approved <sha> [--headless]
Run inside the milestone worktree (branch milestone/<slug>-<M>, cut from a base that already holds the
merged plan PR). Turns the approved plan into the run briefing for one milestone, or with --all for every
ready milestone in order (check_plan.ready_prefix: up to the first milestone without tasks; a `hold` needs `integration`: each milestone is merged into it).
When the ready prefix is not the whole plan, the kickoff tells the coordinator to append `PLAN-NEXT <id>: <ids> without tasks` to the progress log after the last
ready milestone, and a `-#-#- PLAN-NEXT -#-#-` section prints that line; no release PR opens, the run never starts an untasked milestone.
Writes kickoff-<M>.md (kickoff-all.md) next to plan.md, then prints three sections:
  -#-#- KICKOFF FILE -#-#-   path of the kickoff written
  -#-#- GOAL -#-#-           the /goal line (checked against the 4,000-character limit)
  -#-#- RUN -#-#-            the one command the owner pastes in a terminal at this worktree (interactive, no --max-turns);
                             --headless prints the old `claude -p ... --max-turns N` command instead (the eval harness only)
Exit 1 with `BRIEF FAIL <reason>` if the plan fails check_plan.validate (which also fails a plan, delta.md or
intent.md or standing.md that changed since <sha>, the commit the owner approved; with --all it also needs the first milestone
detailed and, with a hold, `integration`) or the milestone is not detailed.
If changes/<slug>/standing.md exists in the approved commit, the kickoff carries it verbatim as `## Standing approval (owner)`.
The kickoff's fixed prose lives in ../templates/kickoff.md (blocks `@@ name`, {{key}} placeholders); this script fills it and
generates only the data-dependent lines and the /goal condition. The coordinator calls task-step.py (target, start, finish,
gate, status, pin) with <sha> and the plan as a repo-relative path (changes/<slug>/plan.md); it runs test-integrity.sh and
check-plan.py, records the fetched target SHA and every INTEGRITY OK commit in .factory/state/<M>.json.
A bug or small feature is a normal plan with `kind` (one milestone, one task); `kind: bug` adds the two-commit
flow (the first commit holds only the failing test, later integrity calls pass `--pin` for it).

Plan keys read here: `hold` (an owner action known in advance: Ship pushes the milestone branch and opens no PR,
the goal ends HOLD: <hold>), `setup` (run in every new task worktree), `preflight` (commands run first, a failure
is BLOCKED), `merge` ("auto", default, or "owner": never arm auto-merge, end SHIPPED with the merge-ready PR URL),
`integration` (a branch: milestone PRs merge into it on their own; the last milestone opens the one release PR from it
into `base`, auto-merge armed unless a milestone is risky or `deployOnMerge` is true, then the run ends SHIPPED
with the merge-ready release PR URL) and `kind`.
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


def merge_action(plan, tgt):
    if plan.get("integration"):
        return (f"merge the PR yourself with `gh pr merge <n> --squash` (no remote CI is required on `{tgt}`; "
                f"the one release PR from `{tgt}` into `{plan['base']}` runs the full CI)")
    if plan.get("merge") == "owner":
        return ("never arm auto-merge: wait for the required CI, then end with SHIPPED, the merge-ready PR URL "
                "(the real URL) and its CI conclusion")
    return "arm auto-merge"


def release_line(plan):
    integ, base = plan["integration"], plan["base"]
    line = (f"Release: once the milestone PR is merged, open the one release PR from `{integ}` into `{base}` "
            f"(`gh pr create --base {base} --head {integ}`), linking the delta revision, every milestone's "
            "evidence/<M>/gallery.md and the reports. Remote CI runs on it. ")
    if needs_human(plan):
        why = ("a milestone is risky" if any(risky(x) for x in plan["milestones"])
               else f"a milestone is 🔴 Answer ({answer(plan).get('decision', {}).get('decider', 'the owner')} decides)" if answer(plan)
               else "deployOnMerge is true" if plan.get("deployOnMerge") else "merge is owner")
        return line + (f"Do not arm auto-merge ({why}): wait for its required CI in the foreground (`gh pr checks <n> --watch`), "
                       "then end with SHIPPED, the merge-ready release PR URL and its CI conclusion.")
    return line + ("Arm auto-merge (`gh pr merge <n> --merge --auto`), wait for the required CI in the foreground "
                   "(`gh pr checks <n> --watch`), then print the PR number, merge SHA and CI conclusion.")


def wait_line(plan):
    if plan.get("integration"):
        return "Print the PR number and merge SHA."
    wait = "Wait for the required CI in the foreground (`gh pr checks <n> --watch`), then print the PR number, "
    return wait + ("and CI conclusion." if plan.get("merge") == "owner" else "merge SHA and CI conclusion.")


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
            "Every `tests=` entry still has to pass the add-only gate in test-integrity, the independent check on test edits. ")
    if not m.get("mayTouch"):
        return head + f"{mid} has no `mayTouch`, so every `gap` (but the fix of a carried rule) parks the milestone: `PARKED {mid}: owner approves plan revision for <files>. Options: ...`."
    globs = ", ".join(f"`{g}`" for g in m["mayTouch"])
    return (head + f"When a gap sits inside an approved requirement and every file it needs matches {mid}'s mayTouch ({globs}), append one line "
            f"`GAP-FIX {mid} round=<n> files=<a,b> tests=<c,d>` (n counts rounds from 1, each once; comma-separated, no spaces; tests= only for existing tests to edit) "
            f"to the progress log in plan.md and commit it. Then run one fix task `{mid}-gap<n>` with exactly that round's files like any task: worktree "
            f"`{change}-{mid}-gap<n>` cut from the milestone head, a factory:builder, `--task {mid}-gap<n>` integrity, record its <checked SHA>, merge it, "
            f"then repeat Ship from step 1. A gap after round {cap} that still sits inside mayTouch and an approved requirement is a round you grant yourself: "
            f"append `DECIDED {mid} gap-round-<n>: <why>` with its `GAP-FIX` line, up to 5 rounds in total. A gap past round 5 carries (see the kickoff); a file outside mayTouch or a gap outside an approved requirement "
            f"parks the milestone: `PARKED {mid}: owner approves plan revision for <files>. Options: ...`.")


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


def section(plan, m, P, root, sha, h, preflight, record=True, every=False, run_last=None):
    """One milestone's Build, Verify and Ship, under headings of level h, from the template. P is the plan's repo-relative
    folder prefix; record=False when the milestone is cut later in a --all run, whose cut step records the target SHA."""
    change, mid, ui = plan["change"], m["id"], m["layer"] in UI_LAYERS
    branch = f"milestone/{change}-{mid}"
    tgt = target(plan)
    hold, bug = plan.get("hold"), plan.get("kind") == "bug"
    last = mid == plan["milestones"][-1]["id"]  # the plan's last milestone: applies the delta, opens the release PR
    run_last = last if run_last is None else mid == run_last  # the run's last milestone: ends the hold
    ui_step = ""
    review = ""
    if risky(m):
        review = ("a security review of the diff and delta, "
                  "by one Opus 5.5 high advisory agent or `codex exec -m gpt-6.2-astra -c model_reasoning_effort=high -s read-only --ephemeral '<prompt>' </dev/null` (codex waits forever on an open stdin, so keep `</dev/null`; if codex fails or is killed, run the Opus agent instead), "
                  "and fix a confirmed High only inside the task's own files and its allowTestEdits. A fix that needs other files "
                  "or another test edit is a `gap`: see the gap lane under Verify. The review names the rule each finding breaks and groups findings by it. "
                  f"After the review run `python3 .factory/task-step.py review {P}plan.md {mid} PASS|FAIL <rule-in-hyphenated-words> --approved {sha}`; it records the round without a commit. "
                  f"A FAIL is fixed at that rule, starting from the rule test, never one hole at a time; {m.get('securityRounds', 1)} "
                  "fix round(s) are planned, and past them you grant yourself more (3 FAIL rounds in total) when the script says so: log the `DECIDED` line it prints. "
                  "When the script prints REVIEW FAIL, carry the finding into the next milestone or park this one, as it says, and go on.")
    gate = f"`python3 .factory/task-step.py gate {P}plan.md {mid} --approved {sha}`: the pre-PR integrity call (every <checked SHA>, the recorded target) and the plan check; both must print OK."
    verifier = (f"factory:verifier{verifier_tier(m)} on the final commit (`git rev-parse HEAD` is the <final SHA>), with the delta, base, diff and the holdout scenarios in "
                f"`~/.factory/scenarios/{root.name}/{change}/` for {', '.join(m['covers'])}, and the {'`FINISH` lines (the gate runs after this agent, so there are no `GATE` lines yet)' if review else '`GATE`/`FINISH` lines'} verbatim to cite, never to re-run. Never the builders' reasoning. "
                "It checks behaviour only: it starts the app only when a scenario needs it. A `bug` FAIL goes back to the builder of that task, a `gap` FAIL to the gap lane; "
                "the new commit goes through Verify step 2 (per-task integrity, a new <checked SHA>, merge that commit), then repeat Ship from step 1.")
    if review:
        gate_verify = ("2. One message, two Agent calls, both on the <final SHA> (`git rev-parse HEAD`); start them together, never one after the other. "
                       "Your next message holds exactly these two Agent tool calls and nothing else; a verifier sent alone doubles the review time "
                       "(measured: 7 + 7 min instead of 7). This milestone is risky (auth, money, consent or data exposure):\n"
                       f"   - Run {verifier}\n"
                       f"   - Run {review}\n"
                       "   - A FAIL of either: fix, then both run again on the new SHA.\n"
                       "3. Log the review as above (no commit).\n"
                       f"   - Then run {gate}\n"
                       "   - The `gate` needs that PASS, so it comes after the two agents; nothing is committed after them.\n"
                       "   - Copy the printed SECURITY-REVIEW line(s) into your next progress entry or the HOLD/SHIPPED message.")
    else:
        gate_verify = f"2. Run {gate}\n3. {verifier}"
    if ui:
        ui_step = (f"3. factory:ux-verifier against the design boards in `{P}design/`, which the owner approved "
                   f"at the single approval, per the factory ux-checks reference. Screenshots go to {P}evidence/{mid}/. Write the gallery to "
                   f"{P}evidence/{mid}/gallery.md; Ship commits it with the progress entry. It is evidence, not a stop: the milestone merges like any other."
                   + ux_brief(plan))
    commit_what = ""
    if last:
        commit_what = (f"the delta, as your own commit: apply {P}delta.md to the spec files it names (this is the last milestone). "
                       f"First check that every MODIFIED or REMOVED entry's prior text still matches the spec on `{plan['base']}` and "
                       "every ADDED id is unused; on a mismatch stop `BLOCKED: delta conflicts with base, owner re-approves`. Then ")
    commit_what += "the gallery and " if ui else ""
    if hold and every:
        ship_tail = fill(template_blocks()["hold_merge"], hold=hold, branch=branch, tgt=tgt, mid=mid,
                         after="This was the last milestone: end HOLD." if run_last else f"The next milestone is cut from `{tgt}`, which now holds {mid}.")
    elif hold:
        ship_tail = (f"4. Open no PR and merge nothing: the owner action `{hold}` comes first. Then push `{branch}` once, which is the <final SHA>, "
                     "and print the pushed SHA with the verifier PASS for that SHA.")
    else:
        tail = [f"4. Push `{branch}`, which is the <final SHA>, print it with the verifier PASS for that SHA, and open the milestone's one PR into `{tgt}`, "
                "linking the delta revision and the reports. Every push to an open PR runs CI again, so batch fixes into one push." + decision4_step(m, root),
                (lambda a: a[0].upper() + a[1:] + ".")(merge_action(plan, tgt)), wait_line(plan),
                "A parked milestone opens a draft PR titled `[parked]`, arms no auto-merge and merges nothing: see Carry or park in the system prompt."]
        if last and plan.get("integration"):
            tail.append(release_line(plan) + " Exception: when `task-step.py carried` lists an open `CARRIED` line, arm no auto-merge, list the lines in the PR body and end with the merge-ready URL.")
        ship_tail = "\n".join(tail)
    return fill(
        template_blocks()["milestone"], h=h, P=P, mid=mid, sha=sha, branch=branch, change=change, repo=root.name, covers=", ".join(m["covers"]),
        preflight="\n".join(preflight), task_lines="\n".join(task_lines(m, plan)), gate_verify=gate_verify, ux_step=ui_step, gap_line=gap_line(m, change),
        target_step=(f"Target: run `python3 .factory/task-step.py target {P}plan.md {mid} --approved {sha}`. It fetches origin and records the head of `{tgt}` as the "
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
    """The kickoff for the milestones in ms (one, or all in order), filled into skills/run/templates/kickoff.md."""
    change, P, tgt = plan["change"], repo_prefix(plan_path), target(plan)
    hold = plan.get("hold")
    first = f"milestone/{change}-{ms[0]['id']}"
    pre = ([f"First run every preflight command and paste each output: {', '.join(f'`{c}`' for c in plan['preflight'])}. "
            "Any failure ends `BLOCKED: <tool or credential> missing: <exact fix>`."] if plan.get("preflight") else [])
    scope = (f"{'every ready milestone' if len(ms) < len(plan['milestones']) else 'every milestone'} in order ({', '.join(x['id'] for x in ms)}), starting from this worktree on branch `{first}`" if every
             else f"milestone {ms[0]['id']} only, from this worktree on branch `{first}`")
    h = "###" if every else "##"
    stand = check_plan.at_sha(plan_path.parent / "standing.md", sha)  # the approved commit, never the working file
    blocks, secs = template_blocks(), []
    for i, x in enumerate(ms):
        head = f"## Milestone {x['id']} ({x['layer']}), branch `milestone/{change}-{x['id']}`\n" if every else ""
        secs.append(head + section(plan, x, P, root, sha, h, [] if every else pre, record=i == 0, every=every, run_last=ms[-1]["id"]))
    return fill(
        blocks["top"], title=f"{change}, " + (span(plan, ms) if every else f"milestone {ms[0]['id']} ({ms[0]['layer']})"),
        change=change, scope=scope, tgt=tgt, P=P, sha=sha,
        standing=f"## Standing approval (owner)\n\n{stand.strip()}" if stand and stand.strip() else "",
        all_start=fill(blocks["all_start"], P=P, sha=sha, tgt=tgt, change=change, preflight="\n".join(pre),
                       hold_note="A `HOLD-MERGED <M> <sha>` line in the progress log means that milestone is verified, pushed and merged into `" + tgt + "`: skip it." if hold else "",
                       next_note=(f"Only {', '.join(x['id'] for x in ms)} have tasks. After {ms[-1]['id']}, the last of them, is done, append `{log}` to the progress log in plan.md, "
                                  f"commit it with {ms[-1]['id']}'s last progress entry, and end with the normal end state. Never start a milestone without tasks.") if (log := next_log_line(plan)) else "") if every else "",
        milestones="\n\n".join(secs), end_state="HOLD" if hold else "SHIPPED",
        hold_stop=(f"HOLD: {hold}. Only once " + ("each milestone's pushed SHA and verifier PASS for that SHA are in the transcript and the last is merged into `" + tgt + "`."
                   if every else "the pushed SHA and the verifier PASS for that SHA are in the transcript.")) if hold else "") + "\n"


def goal(plan, pick, every=False):
    """pick: the milestones the run covers (one, or with --all the ready prefix, in plan order)."""
    ms, m = pick, pick[0]
    whole = len(ms) == len(plan["milestones"])
    ui = any(x["layer"] in UI_LAYERS for x in ms)
    extra = ", and the UX verdict" if ui else ""
    reqs = plan["requirements"] if whole else list(dict.fromkeys(r for x in ms for r in x["covers"]))
    ids = ", ".join(map(str, reqs if every else m["covers"]))
    # the verifier PASS belongs to the milestone branch's pushed SHA, never to the release PR's head
    ids += " on each milestone branch's pushed SHA" if every else f" on the pushed SHA of branch milestone/{plan['change']}-{m['id']}"
    tgt, base, integ, hold = target(plan), plan["base"], plan.get("integration"), plan.get("hold")
    what = f"{span(plan, ms) if every else 'milestone ' + m['id']} of {plan['change']}"
    be = "are" if every and (whole or len(ms) > 1) else "is"
    if integ and ms[-1]["id"] == plan["milestones"][-1]["id"]:  # the release PR only follows the plan's last milestone
        rel = f"the release PR from {integ} into {base}"
        if needs_human(plan):
            done = (f"{what} {be} built and {rel} is ready for the owner: the transcript shows the PR number, its required CI conclusion, and "
                    f"verifier evidence for {ids}{extra}, and the last message starts with SHIPPED and gives the merge-ready PR URL")
        else:
            done = (f"{what} {be} built and {rel} is merged into {base}: the transcript shows the PR number, its merge SHA, its required CI "
                    f"conclusion, and verifier evidence for {ids}{extra}")
    elif integ:
        done = f"{what} {be} merged into {tgt}: the transcript shows the PR number, its merge SHA, and verifier evidence for {ids}{extra}"
    elif plan.get("merge") == "owner":
        pr = "the last milestone PR" if every else "its PR"
        done = (f"{what} {be} built and {pr} into {tgt} is ready for the owner: the transcript shows the PR number, its required CI conclusion, "
                f"and verifier evidence for {ids}{extra}, and the last message starts with SHIPPED and gives the merge-ready PR URL")
    else:
        done = (f"{what} {be} merged into {tgt}: the transcript shows the PR number, its merge SHA, its required CI conclusion, "
                f"and verifier evidence for {ids}{extra}")
    # numbered end states, the planned hold before BLOCKED: a Haiku evaluator misread parenthetical and
    # "other than" exceptions about half the time (replays 2026-11-25), so the hold rule is a plain sentence of its own
    states = []
    if hold:
        if every:
            branches = ", ".join(f"milestone/{plan['change']}-{x['id']}" for x in ms)
            states.append(f"HOLD: the last message starts with HOLD: and the transcript shows, for each of the branches {branches}, "
                          f"the pushed SHA and a verifier PASS for that same SHA")
        else:
            states.append(f"HOLD: the last message starts with HOLD: and the transcript shows the pushed SHA of branch "
                          f"milestone/{plan['change']}-{m['id']} and a verifier PASS for that same SHA")
    else:
        states.append(f"SHIPPED: {done}")
    # "an exact owner action" failed a BLOCKED that offered the owner a choice (real /goal evaluator, 2026-11-25)
    blocked = ("BLOCKED: the last message starts with BLOCKED: and names the decision or action the owner must take "
               "(one action or a choice of options), whatever the build state; only a missing credential or tool, money, an irreversible act or nothing runnable left ends the run this way")
    if hold:
        blocked += f". In this run, {hold} is not such an action: it is the planned hold, which only 1) can end"
    states.append(blocked)
    turns = plan["goalTurns"] * (len(ms) if every else 1)
    states.append(f"INCOMPLETE: after {turns} turns, the last message starts with INCOMPLETE and names the next step")
    states.append("PARKED: every milestone is merged or parked, at least one is parked, and the last message starts with PARKED: and lists each PARKED line with its options")
    return "/goal Met when any one of these is true. " + " ".join(f"{i}) {s}." for i, s in enumerate(states, 1))


def git_out(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def scrub(text):
    """git echoes remote URLs in its errors: drop `user:pass@` from any `scheme://user:pass@host`."""
    return re.sub(r"(\w+://)[^/@\s]+@", r"\1", text.strip())


def valid_ref(cwd, name):
    """A branch name git accepts that cannot be read as an option."""
    return not name.startswith("-") and git_out(cwd, "check-ref-format", "--branch", name).returncode == 0


def preflight_integration(plan_path, plan, sha):
    """Create the plan's integration branch on origin when it is missing. Returns (ok, line).
    Only a branch named integration/... is pushed here; any other name gets the command to run by hand.
    shortcut: a repo with no origin remote skips this, the run's own `git fetch origin` fails loudly then."""
    integ, base, cwd = plan["integration"], plan["base"], plan_path.parent
    for what, name in (("integration", integ), ("base", base)):
        if not valid_ref(cwd, name):
            return False, f"plan {what} {ascii(name)[:60]} is not a valid branch name"
    if not re.fullmatch(r"[0-9a-f]{7,40}", str(sha)):
        return False, f"approved revision {ascii(sha)[:60]} is not a commit hash"
    if git_out(cwd, "remote", "get-url", "origin").returncode:
        return True, ""
    ls = git_out(cwd, "ls-remote", "--heads", "--", "origin", integ)
    if ls.returncode:
        return False, f"could not read origin (git ls-remote --heads origin {integ} failed): {scrub(ls.stderr)}"
    if ls.stdout.strip():
        return True, f"{integ} exists on origin"
    push = f"git push origin {sha}:refs/heads/{integ}"
    if not integ.startswith("integration/"):
        return False, f"{integ} is missing on origin and is not named integration/...: run `{push}` yourself"
    on_base = (git_out(cwd, "fetch", "-q", "--", "origin", base).returncode == 0
               and git_out(cwd, "merge-base", "--is-ancestor", "--", sha, "FETCH_HEAD").returncode == 0)
    if not on_base:
        return False, f"{integ} is missing on origin and the approved {sha} is not on {base}: run `{push}`"
    done = git_out(cwd, "push", "-q", "origin", f"{sha}:refs/heads/{integ}")
    if done.returncode:
        return False, f"could not push {integ} (`{push}` failed): {scrub(done.stderr)}. Run it yourself"
    return True, f"created {integ} on origin from {sha}"


def print_run(out, g, turns, headless=False, nxt="", skipped=()):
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
    print("-#-#- RUN -#-#-")
    if headless:
        print(f"# eval harness only, unattended, from this worktree; --max-turns {turns} is the hard breaker (coordinator turns only, "
              "2 x 10 x worst-case dispatches), the goal's turn clause the soft one")
        print(f"claude -p --model sonnet --effort medium --permission-mode auto --max-turns {turns} "
              f"--append-system-prompt \"$(cat {shlex.quote(str(out))})\" --output-format stream-json --verbose {shlex.quote(g)}")
        return
    print(f"# paste in a terminal at {Path.cwd()}; the goal's turn clause is the bound. If the /goal line is not taken from the command line, start claude without it and paste the GOAL line")
    print(f"claude --model sonnet --effort medium --advisor opus --permission-mode auto "
          f"--append-system-prompt-file {shlex.quote(str(out))} {shlex.quote(g)}")


def factory_dirty(start):
    """An uncommitted .factory/ (the SessionStart hook refreshed the scripts): later milestones are cut from the target and would
    run the old committed copies, so the refresh must be committed on this milestone branch before the run."""
    p = subprocess.run(["git", "-C", str(start), "status", "--porcelain", "--untracked-files=all", "--", ":/.factory"],
                       capture_output=True, text=True)
    files = [x[3:] for x in p.stdout.splitlines() if x.strip() and "__pycache__/" not in x]  # importing check-plan writes a cache
    return ([f".factory/ has uncommitted script changes ({', '.join(files[:5])}): commit them on this milestone branch first: "
             f"`git add {' '.join(files)} && git commit -m \"chore(factory): refresh scripts\"`"] if files else [])


def done_why(plan_path, plan, text, m):
    """Why milestone m is already done (log, merged branch, merged PR), or "" when it is not. Git/gh checks run only with an origin remote."""
    mid, branch, cwd = m["id"], f"milestone/{plan['change']}-{m['id']}", plan_path.parent
    if re.search(rf"HOLD-MERGED\s+{re.escape(mid)}\s+[0-9a-f]{{7,40}}\b", text):
        return "HOLD-MERGED in the log"
    if git_out(cwd, "remote", "get-url", "origin").returncode:
        return ""
    tips = [git_out(cwd, "rev-parse", "-q", "--verify", f"origin/{r}").stdout.strip() for r in (branch, target(plan))]
    # a branch at the target's tip was just cut, not merged (shortcut: a fast-forward merge reads as open until the target moves on)
    if all(tips) and tips[0] != tips[1] and git_out(cwd, "merge-base", "--is-ancestor", *tips).returncode == 0:
        return f"{branch} is merged into {target(plan)}"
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


def main():
    args = sys.argv[1:]
    headless = "--headless" in args
    args = [a for a in args if a != "--headless"]
    sha = args[3] if len(args) == 4 and args[2] == "--approved" else None
    if len(args) not in (2, 4) or (len(args) == 4 and sha is None):
        print("usage: goal-brief.py <plan.md> <milestone-id | --all> --approved <sha> [--headless]", file=sys.stderr)
        return 2
    path, mid = Path(args[0]), args[1]
    if sha is None:
        print("BRIEF FAIL pass --approved <sha>, the commit the owner approved")
        return 1
    try:
        plan = check_plan.load(path)
        root = main_root(path.parent)
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"BRIEF FAIL {e}")
        return 1
    every = mid == "--all"
    errs = check_plan.validate(path, sha, every)[0]  # --all: every milestone detailed, no hold
    mss = plan.get("milestones", [])
    pick = check_plan.ready_prefix(plan)[0] if every else [x for x in mss if x.get("id") == mid]
    skipped = []
    if every and pick and not errs:
        pick, skipped = drop_done(path, plan, pick)
        if not pick:
            todo = check_plan.untasked(plan)
            print(f"BRIEF FAIL every ready milestone is merged; next: plan {todo[0]} (its tasks) and get the revision approved" if todo
                  else "BRIEF FAIL every milestone is merged: nothing to run")
            return 1
    if not pick and not every:
        errs.append(f"no milestone {mid}")
    if not every:
        errs += [f"{x.get('id')} has no tasks: detail it in plan.md and get the plan revision approved first" for x in pick if not x.get("tasks")]
    errs += factory_dirty(path.parent)
    g = goal(plan, pick, every) if not errs else ""
    if len(g) > GOAL_LIMIT:
        errs.append(f"goal is {len(g)} characters, the limit is {GOAL_LIMIT}")
    if errs:
        for e in errs:
            print(f"BRIEF FAIL {e}")
        return 1
    if plan.get("integration"):
        ok, msg = preflight_integration(path, plan, sha)
        if not ok:
            print(f"BRIEF FAIL {msg}")
            return 1
        if msg:
            print(f"-#-#- PREFLIGHT -#-#-\n{msg}")
    out = path.parent / f"kickoff-{'all' if every else mid}.md"
    out.write_text(kickoff(plan, pick, path, root, sha, every), encoding="utf-8")
    print_run(out, g, sum(max_turns(x) for x in pick), headless, next_log_line(plan) if every else "", skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
