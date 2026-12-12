#!/usr/bin/env bash
# Usage: test-integrity.sh <repo-or-worktree> <base-ref> [plan.md [--task <id> | --milestone <id>] [--approved <sha> [--owner <sha>]] [--pin <sha>] [--target <sha>] [--checked <sha>[,<sha>...]] [--carried <task>[,<task>...]] [--grants <path>[,<path>...]]]
# Compares <base-ref>...HEAD of <repo-or-worktree>. Prints one `INTEGRITY FAIL <reason>` per
# violation (exit 1) or `INTEGRITY OK` (exit 0). plan.md is a path inside the repo, relative to its root
# (changes/<slug>/plan.md) or an absolute path in any worktree of it, read at --approved when given
# (else from <repo-or-worktree>; without --approved a plan copy outside every worktree is read as is, for replays). With a plan a test is new when absent on --target <sha>, else on the
# plan's integration (else base) branch; --task/--milestone limit changed paths to the task(s) files,
# new tests (inside a task file's directory; in a gap round anywhere) and allowTestEdits; --milestone requires --approved; --pin <sha> keeps that commit's tests as is; --checked (with
# --milestone) lists the commits the per-task checks passed: every changed implementation path must
# have its HEAD blob in one of them. Plan-gap lane: `GAP-FIX <M> round=<n> files=<a,b> tests=<c,d>` lines in the plan's progress log (read at HEAD) extend
# --milestone <M> (all rounds), and are the whole scope of --task <M>-gap<n> (round n; <M>-gap is round 1), but only for paths matching the approved milestone's files (at the last milestone: its own tasks' files plus any other task file its own GAP-FIX line names; the engine lists every file of each task that owns a path a finding names) or the approved
# milestone's mayTouch and gapRounds, both read from the plan at --approved (a gap task requires it; an invalid gapRounds fails); rounds are numbered 1..n once each (a line without round= is round 1), at most the milestone's gapRounds (default 3), then self-granted rounds with a `DECIDED <M> gap-round-<n>:` line, 5 in all.
#
# --owner <sha> (with --approved): <approved> is the coordinator's decided revision and <sha> the owner's approved commit. The revision only supplies the plan JSON; every call validates it
# against the owner (check-plan.py --approved <rev> --owner <sha>), and the approved-content exemption covers only paths changed by <base>...<sha> that the target has not changed since.
# A `.factory/<file>` whose content is exactly a version the machine's plugin ships (the hash manifest under $HOME/.factory/manifest.json, written by the SessionStart hook) is not a protected change.
# Protected paths (the PROTECTED_GLOBS of check-plan.py, the plan's `protected` globs, the `scripts` key of package.json) are never self-approved: a change prints a FAIL with `NEXT: OPEN`.
# Baselines the plan declares (`baselines`: {path: lower-is-better | higher-is-better}) may change only when no entry gets worse, or by a path-only rename with identical content.
# Every FAIL line is followed by `NEXT: DECIDE|OPEN|FIX ...`: DECIDE what the coordinator may settle (test edits, scope), OPEN what only the owner approves, FIX what the builder repairs.
#
# Test blocks an approved requirement renames or makes obsolete: a task's `testChanges` (read from the plan at --approved only, for files in its allowTestEdits) maps an old block name to a new one, or lets one block go; the counts are then compared as usual.
#
# Threat model. Guards against: a builder agent that, by mistake or to make a check go green, edits or deletes an existing test, skips one,
# adds a lint suppression, or changes files outside its task (CI, .github/, .factory/, the plan, baselines, the spec). It reads committed git
# state only. Not in scope, listed as known limits: an agent that sets out to defeat the check (renamed or generated test files, tests that
# pass vacuously, behaviour changed through files a task legitimately owns), and anything outside git. The verifier and the hidden scenarios
# cover those. A review of this script judges it against this model (references/review-policy.md, "Reviewing a check").
set -euo pipefail

U="usage: test-integrity.sh <repo-or-worktree> <base-ref> [plan.md [--task <id> | --milestone <id>] [--approved <sha> [--owner <sha>]] [--pin <sha>] [--target <sha>] [--checked <sha>[,<sha>...]] [--carried <task>[,<task>...]] [--grants <path>[,<path>...]]]"
usage() { echo "$U" >&2; echo "NEXT: FIX run it again with the arguments its header lists" >&2; exit 2; }
[ "$#" -ge 2 ] || usage
repo="${1:?$U}"
base="${2:?$U}"
plan="${3:-}"
if [ "$#" -ge 3 ]; then shift 3; else shift "$#"; fi
task="" ms="" approved="" owner="" pin="" target="" checked="" carried="" grants=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --task) task="${2:?$U}" ;;
    --milestone) ms="${2:?$U}" ;;
    --approved) approved="${2:?$U}" ;;
    --owner) owner="${2:?$U}" ;;
    --pin) pin="${2:?$U}" ;;
    --target) target="${2:?$U}" ;;
    --checked) checked="${2:?$U}" ;;
    --carried) carried="${2:?$U}" ;;
    --grants) grants="${2:?$U}" ;;
    *) usage ;;
  esac
  shift 2
done
mode=""
[ -n "$task" ] && mode=task
[ -n "$ms" ] && mode=milestone
if [ -n "$mode" ] && [ -z "$plan" ]; then usage; fi
if [ -n "$owner" ] && [ -z "$approved" ]; then echo "--owner requires --approved" >&2; usage; fi
if [ "$mode" = milestone ] && [ -z "$approved" ]; then echo "--milestone requires --approved" >&2; usage; fi
if [[ "$task" =~ ^M[0-9]+[a-z]?-gap[1-9]?[0-9]*$ ]] && [ -z "$approved" ]; then echo "--task $task requires --approved" >&2; usage; fi

fail=0
say() { echo "INTEGRITY FAIL $1"; echo "NEXT: ${2:-FIX undo or repair what the line above names, commit, then run the same check again}"; fail=1; }
OPEN="OPEN record an open item for the owner (task-step.py open): a protected path is never self-approved"
DECIDE="DECIDE record the call in the plan as a DECIDED entry (task-step.py decide), then run the same check again"

# The approved-content exemption and the plan scope trust --approved, so it must be history of the checked tree.
if [ -n "$approved" ]; then
  git -C "$repo" rev-parse --verify --quiet "$approved^{commit}" >/dev/null || { say "cannot resolve approved $approved in $repo"; exit 1; }
  git -C "$repo" merge-base --is-ancestor "$approved" HEAD 2>/dev/null || { say "approved $approved is not an ancestor of HEAD"; exit 1; }
fi
if [ -n "$owner" ]; then
  git -C "$repo" rev-parse --verify --quiet "$owner^{commit}" >/dev/null || { say "cannot resolve owner $owner in $repo"; exit 1; }
  git -C "$repo" merge-base --is-ancestor "$owner" "$approved" 2>/dev/null || { say "revision $approved does not descend from the owner's approved $owner" "$OPEN"; exit 1; }
fi

trig="" gapnew="" archdocs="" tchg="" allow="" files="" ofiles="" integ="" pbase="" slug="" last=0 planfile="" builtin="" prot="" baselines=""
if [ -n "$plan" ]; then
  out=$(python3 -c '
import fnmatch, json, os, re, subprocess, sys
plan, repo, approved, task, ms, here, owner, carried, grants = sys.argv[1:10]
grants = set(filter(None, grants.split(",")))  # exact paths the run granted the milestone (ledger `widen`), honoured next to mayTouch; the round caps below are untouched
carried = set(filter(None, carried.split(",")))  # tasks a carry placed in --milestone from another milestone: their files count for it
def git(*a): return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, check=True).stdout
top = os.path.realpath(git("rev-parse", "--show-toplevel").strip())
rel = os.path.normpath(plan)  # repo-relative, the form the coordinator passes
if os.path.isabs(plan):  # a path in any worktree of this repo (the innermost one holds it)
    p = os.path.realpath(plan)
    wts = [os.path.realpath(l[9:]) for l in git("worktree", "list", "--porcelain").splitlines() if l.startswith("worktree ")]
    inside = [w for w in wts if p.startswith(w + os.sep)]
    rel = os.path.relpath(p, max(inside, key=len)) if inside else ".."
loose = os.path.isabs(plan) and rel.startswith("..") and not approved and os.path.isfile(plan)  # replays: a plan copy outside any worktree
if rel.startswith("..") and not loose: sys.exit("plan " + plan + " is not a path inside " + top)
print("PLANFILE\t" + (plan if loose else os.path.join(top, rel)))
text = git("show", approved + ":" + rel) if approved else open(plan if loose else os.path.join(top, rel)).read()
p = json.loads(re.search(r"^```json factory[ \t]*\n(.*?)^```", text, re.S | re.M).group(1))
mss = p.get("milestones", [])
import importlib.util
cp = importlib.util.spec_from_file_location("check_plan", os.path.join(here, "check-plan.py")); cpm = importlib.util.module_from_spec(cp); cp.loader.exec_module(cpm)
if approved and owner:  # the revision is validated against the owner commit on every call, not only when plan.md shows up in the diff
    for e in cpm.owner_errs(os.path.join(top, rel), approved, owner): print("OWNERR\t" + e)
otext = git("show", owner + ":" + rel) if owner else text
omss = json.loads(re.search(r"^```json factory[ \t]*\n(.*?)^```", otext, re.S | re.M).group(1)).get("milestones", [])
for t in ([t for m in omss for t in m.get("tasks", []) if t.get("id") == task] if task else [t for m in omss for t in m.get("tasks", []) if m.get("id") == ms or t.get("id") in carried] if ms else []):
    for f in t.get("files", []): print("OFILE\t" + f)  # what the owner assigned: a protected built-in file is exempt only through this, never through a DECIDED addition
for g in cpm.PROTECTED_GLOBS: print("BUILTIN\t" + g)
for g in (p.get("protected") if isinstance(p.get("protected"), list) else []): print("PROT\t" + str(g))
for k, v in (p.get("baselines") if isinstance(p.get("baselines"), dict) else {}).items(): print("BASELINE\t" + str(k) + "\t" + str(v))
print("BASE\t" + str(p.get("base", ""))); print("INTEG\t" + str(p.get("integration", ""))); print("SLUG\t" + str(p.get("change", "")))
gapm = re.match(r"(.+)-gap\d*$", task or "")  # a gap round of the last milestone is the release own: D12 docs
last = bool(mss) and mss[-1].get("id") == (ms or (gapm and gapm.group(1)))
if last:
    print("LAST\t1")
    # D12: the docs-only architecture-fix visit logs `ARCH-FIX <M> files=<a,b>` (committed with the docs it changed); only those paths are exempt, never a gap round
    try: alog = open(plan).read() if loose else git("show", "HEAD:" + rel)
    except subprocess.CalledProcessError: alog = ""
    for fl in re.findall(r"^ARCH-FIX " + re.escape(mss[-1].get("id", "")) + r" files=(\S*)[ \t]*$", alog, re.M):
        for f in filter(None, fl.split(",")): print("ARCHDOC\t" + f)
fx = os.path.join(os.path.dirname(os.path.join(top, rel)), "fixes.md")  # the own fix tasks of the run (check-plan.py --fixes): their files and tests count like a plan task; a follow-up milestone never takes over LAST
if os.path.isfile(fx):
    try: mss = cpm.merge_fixes(p, open(fx, encoding="utf-8").read()).get("milestones", [])
    except ValueError as e: print("OWNERR\tfixes.md: " + str(e))
sel = None
if task: sel = [t for m in mss for t in m.get("tasks", []) if t.get("id") == task]
elif ms: sel = [t for m in mss for t in m.get("tasks", []) if m.get("id") == ms or t.get("id") in carried]
# plan-gap lane: the fix rounds the coordinator logs as `GAP-FIX <M> round=<n> files=<a,b> tests=<c,d>` in the progress log (read at HEAD, not at --approved);
# a legacy line without `round=` is round 1. At most the milestone gapRounds (default 3) plus self-granted DECIDED rounds up to 5, numbered 1..n once each.
# Only paths matching the milestone mayTouch globs the owner approved count; the fix task of round n is `<M>-gap<n>` (`<M>-gap` is round 1).
gm = re.fullmatch(r"(M\d+[a-z]?)-gap([1-9]\d*)?", task)
gap = ms or (gm.group(1) if gm else "")
if gap:
    m0 = next((m for m in mss if m.get("id") == gap), {})
    may, cap = m0.get("mayTouch") or [], m0.get("gapRounds", 3)  # both from the plan at --approved, never from HEAD
    if not (type(cap) is int and 1 <= cap <= 5): print("ERR\tgapRounds for " + gap + " must be a whole number from 1 to 5"); cap = 0
    # The log is read from the committed tree: an uncommitted plan edit must not grant scope. Only a replay copy outside every worktree (loose) is read from disk.
    try: cur = open(plan).read() if loose else git("show", "HEAD:" + rel)
    except subprocess.CalledProcessError: cur = ""
    rounds = [(int(r or 1), a, b) for r, a, b in re.findall(r"^GAP-FIX " + gap + r"(?: round=(\d+))? files=(\S*)(?: tests=(\S*))?[ \t]*$", cur, re.M)]
    # `*` never crosses `/`: a glob matches a path with the same number of segments, each by fnmatchcase; a trailing `/` is a directory prefix.
    # A glob needs a static first segment and no `**`, else it matches nothing (check-plan rejects it at approval too).
    static = lambda g: g != "" and not g.startswith("/") and ".." not in g.split("/") and "**" not in g and not re.search(r"[*?\[]", g.split("/")[0])
    # a rule carried into this milestone (`CARRIED <from> -> <M>:`) may be fixed in the files of the milestone it came from, besides mayTouch
    src = re.findall(r"^(?:\d\d:\d\d )?CARRIED (M\d+[a-z]?) -> " + gap + ":", cur, re.M)
    cf = [f for m in mss if m.get("id") in src for t in m.get("tasks", []) for f in t.get("files", [])]
    cf += [f for t in m0.get("tasks", []) for f in t.get("files", [])]  # the own approved files of the milestone: a repair round fixes its own work
    # the last milestone fixes the release candidate, which holds every milestone: its round may also touch a task file of another milestone, but only one its own GAP-FIX line names (the paths of the findings that triggered it), never every task file
    anyms = {f for m in mss for t in m.get("tasks", []) for f in t.get("files", [])} if last else set()
    def ok(f):
        fs = f.split("/")
        return f in cf or f in grants or any(g.endswith("/") and f.startswith(g) for g in cf) or any(static(g) and ((g.endswith("/") and f.startswith(g)) or (not g.endswith("/") and len(g.split("/")) == len(fs)
                   and all(fnmatch.fnmatchcase(a, b) for a, b in zip(fs, g.split("/"))))) for g in may)
    if sorted(r for r, _, _ in rounds) != list(range(1, len(rounds) + 1)): print("ERR\tgap rounds for " + gap + " must be numbered 1..n, each round once")
    # a round past gapRounds is self-granted by the coordinator, up to the ceiling of 5, and needs its `DECIDED <M> gap-round-<n>:` line in the same log
    decided = {int(n) for n in re.findall(r"^(?:\d\d:\d\d )?DECIDED " + gap + r" gap-round-(\d+):", cur, re.M)}
    if len(rounds) > 5: print("ERR\tmore than 5 gap rounds for " + gap + " (the ceiling)")
    for r in sorted(x for x, _, _ in rounds):
        if r > cap and r not in decided: print("ERR\tmore than " + str(cap) + " gap rounds for " + gap + " (gapRounds " + str(cap) + "): round " + str(r) + " needs a `DECIDED " + gap + " gap-round-" + str(r) + ": <why>` line"); break
    want = rounds if ms else [x for x in rounds if x[0] == int(gm.group(2) or 1)]
    if want:
        print("GAPNEW\t1")  # a gap round may add a test file anywhere: adding a test never weakens one
        extra = {"files": [f for _, a, _ in want for f in a.split(",") if f and (ok(f) or f in anyms)], "allowTestEdits": [t for _, _, b in want for t in b.split(",") if t and (ok(t) or t in anyms)]}
        if task: sel = [extra]
        else: sel.append(extra)
if sel is not None:  # tests.triggers[].edits: existing tests a task touching the trigger paths may grow, approved with the plan like allowTestEdits
    for t in (p.get("tests") or {}).get("triggers", []):
        if isinstance(t, dict) and t.get("edits") and t.get("paths"): print("TRIG\t" + json.dumps({"paths": t["paths"], "edits": t["edits"]}))
if sel is None: sel = [{"allowTestEdits": p.get("allowTestEdits", [])}]  # old plans: top-level list
elif not sel: print("ERR\tno task or milestone " + (task or ms) + " in the plan")
for t in sel:
    for f in t.get("files", []): print("FILE\t" + f)
    for a in t.get("allowTestEdits", []): print("ALLOW\t" + a)
    # testChanges (a listed rename or removal) come from the plan at --approved only, never HEAD or the working file, and only for a file the task may edit
    for e in (t.get("testChanges", []) if approved and isinstance(t.get("testChanges", []), list) else []):
        if isinstance(e, dict) and e.get("file") in t.get("allowTestEdits", []): print("TCHG\t" + json.dumps(e))' "$plan" "$repo" "$approved" "$task" "$ms" "$(dirname "$0")" "$owner" "$carried" "$grants") || { say "cannot read plan $plan"; exit 1; }
  while IFS=$'\t' read -r k v; do
    case "$k" in
      PLANFILE) planfile="$v" ;; BASE) pbase="$v" ;; INTEG) integ="$v" ;; SLUG) slug="$v" ;; LAST) last=1 ;;
      BUILTIN) builtin+="$v"$'\n' ;; PROT) prot+="$v"$'\n' ;; BASELINE) baselines+="$v"$'\n' ;;
      OFILE) ofiles+="$v"$'\n' ;; OWNERR) say "$v" "$OPEN"; exit 1 ;;
      ARCHDOC) archdocs+="$v"$'\n' ;; GAPNEW) gapnew=1 ;; FILE) files+="$v"$'\n' ;; ALLOW) allow+="$v"$'\n' ;; TCHG) tchg+="$v"$'\n' ;; TRIG) trig+="$v"$'\n' ;;
      ERR) say "$v"; exit 1 ;;
    esac
  done <<< "$out"
fi

# A diff that cannot run must fail, never fall through to OK (process substitution hides git errors).
for ref in "$base" HEAD; do
  git -C "$repo" rev-parse --verify --quiet "$ref^{commit}" >/dev/null || { say "cannot resolve $ref in $repo"; exit 1; }
done
iref="" chk=()
if [ -n "$target" ]; then  # the recorded target SHA beats any local branch, which can lag origin
  iref=$(git -C "$repo" rev-parse --verify --quiet "$target^{commit}") || { say "cannot resolve target $target in $repo"; exit 1; }
elif [ -n "$plan" ]; then  # a test is new when absent here
  b="${integ:-$pbase}"
  for c in "refs/heads/$b" "refs/remotes/origin/$b"; do
    if [ -n "$b" ] && git -C "$repo" rev-parse --verify --quiet "$c^{commit}" >/dev/null; then iref="$c"; break; fi
  done
  [ -n "$iref" ] || { say "cannot resolve integration ref $b in $repo"; exit 1; }
fi
if [ "$mode" = milestone ] && [ -n "$checked" ]; then
  IFS=, read -ra chk <<< "$checked"
  for c in "${chk[@]}"; do
    git -C "$repo" rev-parse --verify --quiet "$c^{commit}" >/dev/null || { say "cannot resolve checked commit $c in $repo"; exit 1; }
  done
fi
names=$(git -C "$repo" diff --no-renames --name-status "$base...HEAD") || { say "git diff failed"; exit 1; }
if [ -n "$trig" ]; then  # a trigger whose paths match a changed file lets the task edit that trigger's `edits` files
  allow+=$(TRIG="$trig" python3 -c '
import json, os, re, sys
def glob_re(g):  # same semantics as task-step.py: `*` inside a segment, `**/` any directories, a trailing `**` anything
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i): out, i = out + "(?:.*/)?", i + 3
        elif g.startswith("**", i): out, i = out + ".*", i + 2
        else:
            out += "[^/]*" if g[i] == "*" else "[^/]" if g[i] == "?" else re.escape(g[i])
            i += 1
    return re.compile(out)
changed = [l.split("\t")[-1] for l in sys.stdin.read().splitlines() if l]
for l in os.environ["TRIG"].splitlines():
    t = json.loads(l)
    if any(glob_re(g).fullmatch(f) for g in t["paths"] for f in changed):
        for e in t["edits"]: print(e)' <<< "$names")
  allow+=$'\n'
fi
scan=()  # test files and package.json: the only places a skip or `|| true` weakens a test
code=()  # non-test source: where a lint suppression hides a defect

is_test() {  # path segments and suffixes only, so latest.ts or inspector.ts never match
  case "/$1" in
    */test/*|*/tests/*|*/__tests__/*|*/e2e/*|*.test.*|*.spec.*|*_test.*|*/test_*.py) return 0 ;;
  esac
  return 1
}

is_new() {  # $1 status, $2 path
  if [ -n "$iref" ]; then ! git -C "$repo" cat-file -e "$iref:$2" 2>/dev/null; else case "$1" in A*) return 0 ;; *) return 1 ;; esac; fi
}

in_files() {  # exact path, directory prefix ending in /, or glob
  local g
  while IFS= read -r g; do
    [ -n "$g" ] || continue
    case "$g" in
      */) [[ "$1" == "$g"* ]] && return 0 ;;
      *) [ "$1" = "$g" ] && return 0; case "$1" in $g) return 0 ;; esac ;;
    esac
  done <<< "$files"
  return 1
}

in_ofiles() {  # like in_files, over the files the owner assigned
  local f="$files"
  files="$ofiles"
  in_files "$1" && { files="$f"; return 0; }
  files="$f"
  return 1
}

unbuilt() {  # $1 path, implementation paths in milestone mode with --checked: its HEAD blob must be in a checked commit
  [ "${#chk[@]}" -gt 0 ] || return 1
  local h c
  h=$(git -C "$repo" rev-parse --verify --quiet "HEAD:$1" || echo gone)
  for c in "${chk[@]}"; do
    [ "$(git -C "$repo" rev-parse --verify --quiet "$c:$1" || echo gone)" = "$h" ] && return 1
  done
  say "changed after the builder check: $1"
}

in_file_dirs() {  # a directory of one of the task's files globs (its static prefix), so a new test sits beside the code it covers
  local g d
  while IFS= read -r g; do
    [ -n "$g" ] || continue
    case "$g" in */) d="${g%/}" ;; */*) d="${g%/*}" ;; *) d="" ;; esac
    case "$d" in *[*?[]*) d="${d%%[*?[]*}"; case "$d" in */) d="${d%/}" ;; */*) d="${d%/*}" ;; *) d="" ;; esac ;; esac
    if [ -z "$d" ]; then case "$1" in */*) ;; *) return 0 ;; esac
    elif [[ "$1" == "$d"/* ]]; then return 0; fi
  done <<< "$files"
  return 1
}

outside() {  # $1 status, $2 path: task and milestone modes only
  [ -n "$mode" ] || return 0
  in_files "$2" && return 0
  is_test "$2" && is_new "$1" "$2" && in_file_dirs "$2" && return 0  # a new test elsewhere is not exempt by its name
  case "$1" in A*) [ -n "$gapnew" ] && is_test "$2" && is_new "$1" "$2" && return 0 ;; esac  # a gap round adds a test where the bug is (defect 66)
  is_test "$2" && ! is_new "$1" "$2" && ! grep -qxF -- "$2" <<< "$allow" && return 0  # reported as an existing test change
  grep -qxF -- "$2" <<< "$allow" && return 0
  if [ "$mode" = task ]; then say "outside task $task: $2" "$DECIDE (a files entry with a req in covers) or hand the path to the task that owns it"; else say "outside milestone $ms: $2" "$DECIDE (a files entry with a req in covers) or hand the path to the task that owns it"; fi
}

blob() { git -C "$repo" rev-parse --verify --quiet "$1:$2" || echo gone; }

manifest_ok() {  # $1 .factory/<file>: its HEAD content is exactly a version the plugin on this machine ships (the hash manifest the SessionStart hook writes under $HOME/.factory)
  local m="${HOME:-/nonexistent}/.factory/manifest.json"
  [ -f "$m" ] && git -C "$repo" cat-file -e "HEAD:$1" 2>/dev/null || return 1
  git -C "$repo" show "HEAD:$1" | python3 -c 'import hashlib, json, sys; m = json.load(open(sys.argv[1])); sys.exit(0 if hashlib.sha256(sys.stdin.buffer.read()).hexdigest() in m.get(sys.argv[2], []) else 1)' "$m" "${1#.factory/}"
}

owner_names=""
[ -z "$owner" ] || owner_names=$(git -C "$repo" diff --no-renames --name-only "$base...$owner") || { say "git diff failed"; exit 1; }

approved_content() {  # $1 path: milestone 1 carries the content the approval itself added
  [ -n "$approved" ] || return 1
  if [ -z "$owner" ]; then [ "$(blob HEAD "$1")" = "$(blob "$approved" "$1")" ]; return; fi
  # with an owner: only paths the owner's approval changed (base...owner), and only while the target has not changed them since (its blob is the owner's or the pre-approval one)
  grep -qxF -- "$1" <<< "$owner_names" || return 1
  [ "$(blob HEAD "$1")" = "$(blob "$owner" "$1")" ] || return 1
  [ -z "$iref" ] || [ "$(blob "$iref" "$1")" = "$(blob "$owner" "$1")" ] || [ "$(blob "$iref" "$1")" = "$(blob "$(git -C "$repo" merge-base "$base" "$owner")" "$1")" ]
}

delta_addenda_ok() {  # $1 path: delta.md at HEAD differs from the approved text only by appended addenda (check-plan.py delta_same)
  [ -n "$approved" ] || return 1
  python3 - "$(dirname "$0")/check-plan.py" "$repo" "${owner:-$approved}" "$1" <<'PY'
import importlib.util, subprocess, sys
spec = importlib.util.spec_from_file_location("cp", sys.argv[1]); cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
show = lambda ref: (lambda r: r.stdout if r.returncode == 0 else None)(subprocess.run(["git", "-C", sys.argv[2], "show", f"{ref}:{sys.argv[4]}"], capture_output=True, text=True))
sys.exit(0 if cp.delta_same(show(sys.argv[3]), show("HEAD")) else 1)
PY
}

is_prot() {  # $1 path: protected by the plan's `protected` globs (never exempt) or a built-in glob not owned by the task (rc 0 protected, rc 2 built-in and task-owned)
  local g
  while IFS= read -r g; do [ -n "$g" ] || continue; case "$1" in $g) return 0 ;; esac; done <<< "$prot"
  while IFS= read -r g; do [ -n "$g" ] || continue; case "$1" in $g) in_ofiles "$1" && return 2; return 0 ;; esac; done <<< "$builtin"
  return 1
}

spec_patch_ok() {  # $1 path: the last milestone applies the delta to specs/. Every changed line must be exactly what the approved delta says for THIS file: an added line is an ADDED or MODIFIED entry (same id and text) listed under this file,
  # a removed line is the prior line of a MODIFIED or REMOVED entry listed under this file, a REMOVED id may leave `req-n: removed ...`; blank lines are free, headings only in a file the delta creates.
  [ -n "$approved" ] || return 1
  python3 "$(dirname "$0")/spec-patch.py" "$repo" "$mb" "${owner:-$approved}:changes/$slug/delta.md" "$1"
}

is_baseline() { grep -qxF -- "$1" < <(cut -f1 <<< "$baselines"); }

baseline_dir() { awk -F'\t' -v p="$1" '$1 == p {print $2; exit}' <<< "$baselines"; }

baseline_renamed() {  # $1 status, $2 path: a path-only rename (a declared baseline deleted, a file with the same blob added, or the reverse) is fine
  local st p
  while IFS=$'\t' read -r st p _; do
    case "$1" in
      D*) is_baseline "$2" || return 1; case "$st" in A*) [ "$(blob HEAD "$p")" = "$(blob "$mb" "$2")" ] && return 0 ;; esac ;;
      A*) case "$st" in D*) is_baseline "$p" && [ "$(blob "$mb" "$p")" = "$(blob HEAD "$2")" ] && return 0 ;; esac ;;
    esac
  done <<< "$names"
  return 1
}

# stdout: why the new JSON is worse than the old one for direction $4 (nothing when no entry gets worse). Numbers compare, lists compare as sets, a new key or a changed string is worse.
baseline_worse() {
  python3 - "$repo" "$mb" "$1" "$2" <<'PY'
import json, subprocess, sys
repo, mb, path, direction = sys.argv[1:5]
def show(ref):
    p = subprocess.run(["git", "-C", repo, "show", ref + ":" + path], capture_output=True, text=True)
    return json.loads(p.stdout) if p.returncode == 0 else None
lower = direction == "lower-is-better"
def worse(o, n, at):
    if isinstance(o, dict) and isinstance(n, dict):
        for k in o:
            if k not in n: return at + "/" + k + " was removed"  # a dropped threshold is the worst a baseline can get
        for k, v in n.items():
            if k not in o: return at + "/" + k + " is new"
            w = worse(o[k], v, at + "/" + k)
            if w: return w
        return None
    if isinstance(o, list) and isinstance(n, list):
        a, b = {json.dumps(x, sort_keys=True) for x in o}, {json.dumps(x, sort_keys=True) for x in n}
        return at + " grew" if lower and not b <= a else at + " shrank" if not lower and not a <= b else None
    if isinstance(o, (int, float)) and isinstance(n, (int, float)) and not isinstance(o, bool):
        return at + " got worse (" + str(o) + " to " + str(n) + ")" if (n > o if lower else n < o) else None
    return None if o == n else at + " changed"
try:
    o, n = show(mb), show("HEAD")
except ValueError:
    print("is not valid JSON"); sys.exit()
if o is None or n is None: print("was added or deleted")
else: print(worse(o, n, "") or "", end="")
PY
}

baseline_check() {  # $1 status, $2 path
  local why
  if baseline_renamed "$1" "$2"; then return 0
  elif is_baseline "$2"; then
    case "$1" in
      D*) say "declared baseline deleted: $2" "$OPEN" ;;
      *) why=$(baseline_worse "$2" "$(baseline_dir "$2")"); [ -z "$why" ] || say "declared baseline got worse: $2 $why" "$OPEN" ;;
    esac
  else say "baseline changed: $2" "$OPEN"; fi
}

# 1 when the `scripts` key of package.json differs between the merge base and HEAD (the rest of the file is the task's business)
scripts_changed() {
  python3 - "$repo" "$mb" "$1" <<'PY'
import json, subprocess, sys
repo, mb, path = sys.argv[1:4]
def scripts(ref):
    p = subprocess.run(["git", "-C", repo, "show", ref + ":" + path], capture_output=True, text=True)
    if p.returncode: return None
    try: return json.loads(p.stdout).get("scripts")
    except (ValueError, AttributeError): return "unparseable"
old = scripts(mb)  # a package.json the merge base lacks has no test command to weaken
sys.exit(0 if old is not None and old != scripts("HEAD") else 1)
PY
}

mb=$(git -C "$repo" merge-base "$base" HEAD 2>/dev/null || echo "$base")

# Any status counts for the harness, plan, CI, baselines, specs and deltas; new test files are fine.
while IFS=$'\t' read -r status path _; do
  if [ "$mode" = milestone ]; then  # coordinator paths
    case "$path" in
      "changes/$slug/plan.md")
        if [ -n "$approved" ]; then
          # The engine checks the approved plan once at GO; during a run only the plan block must stay the approved one (log lines below it may grow).
          python3 - "$(dirname "$0")/check-plan.py" "$repo" "$approved" "$planfile" "$path" <<'PY' || say "plan changed: $path changes the approved plan block"
import importlib.util, json, subprocess, sys
spec = importlib.util.spec_from_file_location("check_plan", sys.argv[1]); cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
repo, approved, planfile, rel = sys.argv[2:6]
old = subprocess.run(["git", "-C", repo, "show", f"{approved}:{rel}"], capture_output=True, text=True).stdout
try:
    same = json.loads(cp.block_text(old)) == json.loads(cp.block_text(open(planfile, encoding="utf-8").read()))
except Exception:
    same = False
sys.exit(0 if same else 1)
PY
        fi
        continue ;;
      "changes/$slug/evidence/"*) continue ;;
      # one path segment only (a case `*` also matches `/`): kickoff-a/plan.md or handover-x/delta.md fall through to the checks below, the plan, delta and spec rules among them
      "changes/$slug/kickoff-"*.md|"changes/$slug/handover-"*.md) case "${path#changes/$slug/}" in */*) ;; *) continue ;; esac ;;
      # `done` and `items --md` write these two in the checkout they run from, exactly these names
      "changes/$slug/decisions.md"|"changes/$slug/decision-sheet.md"|"changes/$slug/fixes.md") continue ;;
      "changes/$slug/delta.md") delta_addenda_ok "$path" && continue ;;
      specs/adr/*) ;;
      specs/*) [ "$last" -eq 1 ] && spec_patch_ok "$path" && continue ;;
      # D12: at the last milestone the docs-only architecture-fix visit keeps the architecture docs and the agent files current after the builders; its architecture check reviews the edit. Only the paths its own ARCH-FIX line names, never a gap round's edit.
      ARCHITECTURE.md|docs/ARCHITECTURE.md|docs/adr/*.md|AGENTS.md|CLAUDE.md|*/AGENTS.md|*/CLAUDE.md) [ "$last" -eq 1 ] && grep -qxF -- "$path" <<< "$archdocs" && continue ;;
    esac
    # approved content: milestone 1 carries the approved delta, intent, ADRs and .factory/ when there is no plan PR
    if approved_content "$path"; then continue; fi
  fi
  if is_baseline "$path"; then baseline_check "$status" "$path"; continue; fi  # a declared baseline is checked by its declared path, whatever it is called
  case "$path" in
    .factory/*) manifest_ok "$path" || say "harness changed: $path" "$OPEN" ;;
    changes/*/plan.md) say "plan changed: $path" "$OPEN" ;;
    .github/*) say "CI config changed: $path" "$OPEN" ;;
    .fitness/*|*baseline*.json) baseline_check "$status" "$path" ;;
    specs/adr/*) say "ADR changed: $path" "$OPEN" ;;
    specs/*)  # a spec file the owner's approved plan names exactly in the task's files is the task's own (never a DECIDED addition, a gap round or a folder)
      if [ -n "$approved" ] && grep -qxF -- "$path" <<< "$ofiles"; then unbuilt "$path" || :; else say "spec changed: $path" "$OPEN"; fi ;;
    changes/*/delta.md) say "delta changed: $path" "$OPEN" ;;
    package.json|*/package.json)
      unbuilt "$path" && continue
      if scripts_changed "$path"; then say "protected path changed: the scripts of $path" "$OPEN"; fi  # a deleted package.json that had scripts counts too
      outside "$status" "$path"
      case "$status" in D*) ;; *) scan+=("$path"); code+=("$path") ;; esac ;;
    *)
      is_prot "$path" && rc=0 || rc=$?
      if [ "$rc" -eq 0 ]; then say "protected path changed: $path" "$OPEN"; continue; fi
      unbuilt "$path" && continue
      outside "$status" "$path"
      case "$status:$path" in D*|*:*.md) ;; *)  # every new file gets both scans, whatever is_test says
        if is_new "$status" "$path"; then scan+=("$path"); code+=("$path"); fi ;; esac
      if ! is_test "$path"; then
        case "$status:$path" in D*|*:*.md) ;; *) code+=("$path") ;; esac
        continue
      fi
      case "$status" in D*) ;; *) scan+=("$path") ;; esac
      if is_new "$status" "$path"; then continue; fi
      if ! grep -qxF -- "$path" <<< "$allow"; then say "existing test changed or deleted: $path" "$DECIDE (allowTestEdits plus a testChanges entry with a req in covers), or restore the test"; fi ;;
  esac
done <<< "$names"

# Add-only gate: an existing test file a task or gap round may edit (allowTestEdits, tests=) may only grow. Input: the allowed paths in $ALLOW, argv: repo, base commit.
# shortcut: a line-based parser, not a language parser: a block runs from its `it(`/`test(`/`describe(`/`def test_` line to the next one, totals and block counts are summed per
# block name, comments and strings (also multi-line ones) are stripped by a small scanner. It is a floor, not the proof: the independent checks behind it are the verifier and the
# Codex pass. Known limits, not fixed: `it.each` and dynamic names, an aliased `test`, assertions moved into helpers or between blocks, `expect.assertions`, snapshot matchers, regex
# literals holding quotes, Python line continuations and nested describe scopes. Upgrade to a real parser when a real edit trips it.
addonly_py() {
  python3 - "$@" <<'PY'
import json, os, re, subprocess, sys
repo, base = sys.argv[1:3]
JS_HEAD = re.compile(r"^\s*x?(?:it|test|describe)\b")
MODIFIER = re.compile(r"\.\w+")
NAME = re.compile(r"\s*\(\s*([\"'`])((?:\\.|(?!\1).)*)\1", re.S)
PY_START = re.compile(r"\s*(?:async\s+)?def (test_\w*)")
SKIP = re.compile(r"\.(?:skip|only|todo|fixme)\b|\.(?:skipIf|runIf)\(|\bthis\.skip\(|\btest\.fixme\(|\b(?:xit|xdescribe|xtest)\(|pytest\.(?:skip|importorskip)\(|@pytest\.mark\.(?:skip|xfail)|@unittest\.skip(?:If|Unless)?\b")
STRICT = re.compile(r"\.(?:toBe|toEqual|toStrictEqual|toHaveLength)\(|\.toThrow\(\s*[^)\s]|\bassertEqual\b|\bassert\.(?:equal|strictEqual|deepStrictEqual)\(")
LOOSE = re.compile(r"\.(?:toBeTruthy|toBeDefined|toContain|toMatch|toBeGreaterThan)\(")
JS_ASSERT = re.compile(r"\bexpect\s*\(|\bassert\b\s*(?:\.\w+\s*)?\(")
NUM = r"0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?"
# a timeout: `timeout: X`, `jest|test|vitest.setTimeout(X)`, and the whole third argument of it/test (`}, X)` on its own closing line, or on a test line). X that is not a literal is unverifiable.
TIMEOUT = [re.compile(r"\btimeout:\s*([^,})\s]+)"), re.compile(r"\b(?:jest|test|vitest)\.setTimeout\(\s*([^,)]+)"), re.compile(r"^\s*\}\s*,\s*([^)]+?)\s*\)\s*;?\s*$")]
TIMEOUT_ON_TEST_LINE = re.compile(r",\s*([^,()]+?)\s*\)\s*;?\s*$")
EARLY = [re.compile(r"^\s*return\s*;?\s*$"), re.compile(r"\bif\s*\(\s*false\s*\)"), re.compile(r"^\s*if\s+(?:0|False)\s*:")]
INF = float("inf")
TC = [json.loads(l) for l in os.environ.get("TESTCHANGES", "").split("\n") if l]

def show(ref, path):
    p = subprocess.run(["git", "-C", repo, "show", ref + ":" + path], capture_output=True, text=True)
    return p.stdout if p.returncode == 0 else None

def scan(lines, py):
    """[(cleaned line, started outside a comment or string)]: comments dropped, string literals reduced to "". A /* */ comment, a template literal or a Python
    triple-quoted string carries over to the next lines; a plain quote ends with its line."""
    out, q, blk = [], None, False
    for l in lines:
        clean, fresh, i = [], q is None and not blk, 0
        while i < len(l):
            c = l[i]
            if blk:
                j = l.find("*/", i)
                if j < 0: i = len(l); continue
                blk, i = False, j + 2; continue
            if q:
                if c == "\\": i += 2; continue
                if l.startswith(q, i): i += len(q); q = None; clean.append('""'); continue
                i += 1; continue
            tri = next((t for t in ('"""', "\'\'\'") if py and l.startswith(t, i)), None)
            if tri: q = tri; i += 3; continue
            if c in ("\"'" if py else "\"'`"): q = c; i += 1; continue
            if (py and c == "#") or (not py and l.startswith("//", i)): break
            if not py and l.startswith("/*", i): blk = True; i += 2; continue
            clean.append(c); i += 1
        if q in ('"', "'"): q = None
        out.append(("".join(clean), fresh))
    return out

def skip_group(t, i):
    """t[i] opens a group (or a tagged template): the index after its balanced close, string-aware; -1 when unbalanced."""
    depth = 0
    while i < len(t):
        c = t[i]
        if c in "\"'`":
            j = i + 1
            while j < len(t) and t[j] != c: j += 2 if t[j] == "\\" else 1
            i = j + 1
            if depth == 0: return i
            continue
        depth += c in "([{"
        depth -= c in ")]}"
        i += 1
        if depth == 0: return i
    return -1

def block_name(text):
    """The normalised name of the JS block that starts `text`: it/test/describe, then `.modifier` and `.modifier(args)` parts (each, concurrent, skipIf(...), runIf(...), only, skip),
    then `(` and a string literal. For `.each` the table is skipped, so the name is the first string literal after it. None for a dynamic name."""
    i = JS_HEAD.match(text).end()
    while True:
        m = MODIFIER.match(text, i)
        if not m: break
        i = m.end()
        if m.group(0) in (".each", ".skipIf", ".runIf") and text.startswith(("(", "`"), i):  # these take arguments before the call; for the rest `(` is the call
            i = skip_group(text, i)
            if i < 0: return None
    m = NAME.match(text, i)
    return " ".join(m.group(2).split()) if m else None

def num(tok):
    t = tok.replace("_", "")
    try: return float(int(t, 16)) if t[:2].lower() == "0x" else float(t)
    except ValueError: return INF

def closes_test_call(sc, i):
    """True unless the `)` that ends line i closes a plain call that is not it/test/describe, e.g. `page.evaluate(fn, arg)`: its last argument is not a timeout. An unreadable owner counts as a test."""
    depth = 0
    for j in range(i, -1, -1):
        l = sc[j][0]
        for k in range(len(l) - 1, -1, -1):
            if l[k] == ")": depth += 1
            elif l[k] == "(":
                depth -= 1
                if depth == 0:
                    m = re.search(r"([\w$.]+)\s*$", l[:k])
                    return not m or re.fullmatch(r"x?(?:it|test|describe)(?:\.\w+)*", m.group(1)) is not None
    return True

def parse(text, py):
    """{block name: totals summed over every block with that name}; the lines before the first block are <top of file>."""
    lines = text.split("\n")
    sc = scan(lines, py)
    starts = []
    for i, l in enumerate(lines):
        if py:
            m = PY_START.match(l) if sc[i][1] else None
            nm = m.group(1) if m else None
        else:
            nm = block_name("\n".join(lines[i:i + 40])) if sc[i][1] and JS_HEAD.match(l) else None
        if nm:
            while py and i > 0 and lines[i - 1].strip().startswith("@") and (not starts or starts[-1][0] < i - 1):
                i -= 1  # decorators belong to the test below them
            starts.append((i, nm))
    cuts = [(0, "<top of file>")] + starts + [(len(lines), None)]
    out = {}
    for (a, name), (b, _) in zip(cuts, cuts[1:]):
        c = out.setdefault(name, dict(blocks=0, assertions=0, skips=0, strict=0, loose=0, timeout=0.0, ntimeouts=0, odd=[], early=0))
        c["blocks"] += 1
        seen = False
        for i in range(a, b):
            l = sc[i][0]
            n = len(re.findall(r"^\s*assert\b|\bself\.assert\w*\(", l)) if py else len(JS_ASSERT.findall(l))
            c["assertions"] += n
            c["skips"] += len(SKIP.findall(l))
            bare = py and re.match(r"\s*assert\b", l) is not None
            c["strict"] += len(STRICT.findall(l)) + (1 if bare and "==" in l else 0)
            c["loose"] += len(LOOSE.findall(l)) + (1 if bare and "==" not in l else 0)
            if not py:
                pats = TIMEOUT + ([TIMEOUT_ON_TEST_LINE] if JS_HEAD.match(lines[i]) else [])
                other = set(tok.strip() for t in pats if t is not TIMEOUT[2] for tok in t.findall(l))
                for tok in set(tok.strip() for t in pats for tok in t.findall(l)):  # one count per token per line, whichever pattern saw it
                    if tok not in other and num(tok) == INF and not closes_test_call(sc, i): continue  # `}, property);` closing evaluate(fn, arg) is an argument, not a timeout
                    c["ntimeouts"] += 1
                    v = num(tok)
                    if v == INF: c["odd"].append(tok)
                    else: c["timeout"] += v
            if not seen and not name.startswith("<"):
                c["early"] += sum(1 for e in EARLY if e.search(l))
            if n: seen = True
    return out

for path in sorted(set(p for p in os.environ.get("ALLOW", "").split("\n") if p)):
    ext = path.rsplit(".", 1)[-1]
    py = ext == "py"
    old, new = show(base, path), show("HEAD", path)
    if old is None or new == old:
        continue  # a new file has nothing to keep, an untouched one nothing to verify
    mine = [e for e in TC if e.get("file") == path]
    if new is None and any(e.get("deleteFile") is True and e.get("removed") for e in mine):
        # the plan lets the file go and names the cases; every test block the old file had must be named, else the rest would vanish unseen (the verifier then checks each one's replacement)
        if not py and ext not in ("js", "jsx", "ts", "tsx", "mjs", "cjs", "mts", "cts"):
            print("add-only gate: " + path + ": unsupported file type, cannot verify the removed cases")
            continue
        listed = {" ".join(str(x).split()) for e in mine if e.get("deleteFile") is True for x in (e.get("removed") or [])}
        unlisted = sorted(n for n in (" ".join(k.split()) for k in parse(old, py)) if not n.startswith("<") and n not in listed)
        if unlisted: print("add-only gate: " + path + ": the deleted file has test blocks no `removed` entry names: " + ", ".join(unlisted[:5]))
        continue
    if ext == "json" and new is not None:  # a fixture: every key and list item it had must still be there
        def kept(o, n):
            if isinstance(o, dict): return isinstance(n, dict) and all(k in n and kept(v, n[k]) for k, v in o.items())
            if isinstance(o, list): return isinstance(n, list) and all(any(kept(x, y) for y in n) for x in o)
            return o == n
        def drop(o, key):  # a jsonKey entry of the plan lets that key (a.b.c) go
            ks = key.split(".")
            for k in ks[:-1]:
                o = o.get(k) if isinstance(o, dict) else None
            if isinstance(o, dict): o.pop(ks[-1], None)
        try:
            oj = json.loads(old)
            for e in mine:
                if isinstance(e.get("jsonKey"), str) and e.get("remove") is True and e.get("removed"): drop(oj, e["jsonKey"])
            ok = kept(oj, json.loads(new))
        except ValueError: ok = False
        if not ok: print("add-only gate: " + path + ": a JSON fixture may only gain keys and list items")
        continue
    if not py and ext not in ("json", "js", "jsx", "ts", "tsx", "mjs", "cjs", "mts", "cts"):
        print("add-only gate: " + path + ": unsupported file type, cannot verify")
        continue
    if new is None:
        print("add-only gate: " + path + ": the file is deleted")
        continue
    ob, nb = parse(old, py), parse(new, py)
    def bad(name, why): print("add-only gate: " + path + ": block " + name + ": " + why)
    ren, rem = {}, set()  # the plan's testChanges for this file: old name -> new name, and the blocks that may disappear
    for e in TC:
        if e.get("file") == path and isinstance(e.get("block"), str):
            if isinstance(e.get("to"), str) and "remove" not in e: ren[" ".join(e["block"].split())] = " ".join(e["to"].split())
            elif e.get("remove") is True and "to" not in e: rem.add(" ".join(e["block"].split()))
    for name, o in ob.items():
        target = ren.get(name, name)
        if target != name and target in ob:
            bad(name, "rename target " + target + " already exists")
            continue
        if target not in nb:
            if name not in rem or name in ren: bad(name, "test block removed or renamed")
            continue
        if name == "<top of file>" and name in rem:
            continue  # the plan lists the file's top level for removal (a dead helper goes): its assertions and timeouts may drop; blocks are checked on their own
        n = nb[target]
        if n["blocks"] < o["blocks"]: bad(name, "block count dropped from %d to %d" % (o["blocks"], n["blocks"]))
        if n["assertions"] < o["assertions"]: bad(name, "assertions dropped from %d to %d" % (o["assertions"], n["assertions"]))
        if n["skips"] > o["skips"]: bad(name, "skip or focus marker added")
        if n["strict"] < o["strict"] and n["loose"] > o["loose"]: bad(name, "strict matchers replaced by loose ones")
        if n["timeout"] > o["timeout"]: bad(name, "timeout raised from %d to %d" % (o["timeout"], n["timeout"]))
        if o["ntimeouts"] and n["ntimeouts"] < o["ntimeouts"]: bad(name, "timeout removed, cannot verify")
        for tok in n["odd"]:
            if n["odd"].count(tok) > o["odd"].count(tok): bad(name, "timeout " + tok + " is not a literal and changed"); break
        if n["early"] > o["early"]: bad(name, "early exit added before the first assertion")
    for name, n in nb.items():
        if name not in ob and name not in ren.values() and n["skips"]: bad(name, "skip or focus marker added")
PY
}
if [ -n "$allow" ]; then
  mb=$(git -C "$repo" merge-base "$base" HEAD 2>/dev/null || echo "$base")
  addonly=$(ALLOW="$allow" TESTCHANGES="$tchg" addonly_py "$repo" "$mb") || { say "add-only gate could not run"; exit 1; }
  while IFS= read -r line; do if [ -n "$line" ]; then say "$line" "$DECIDE (a testChanges entry, or removed: [cases] for a deleted file or key), or restore the test content"; fi; done <<< "$addonly"
fi

if [ -n "$pin" ]; then  # the bug flow's failing test must reach HEAD untouched
  pinned=$(git -C "$repo" diff-tree --root --no-commit-id --no-renames --name-only -r "$pin") || { say "cannot read pin $pin"; exit 1; }
  while IFS= read -r path; do
    [ -n "$path" ] && is_test "$path" || continue
    want=$(git -C "$repo" rev-parse --verify --quiet "$pin:$path" || true)
    [ -n "$want" ] || continue
    [ "$(git -C "$repo" rev-parse --verify --quiet "HEAD:$path" || true)" = "$want" ] || say "pinned regression test changed: $path"
  done <<< "$pinned"
fi

added=""
if [ "${#scan[@]}" -gt 0 ]; then
  patch=$(git -C "$repo" diff -U0 "$base...HEAD" -- "${scan[@]}") || { say "git diff failed"; exit 1; }
  added=$(printf '%s\n' "$patch" | grep -E '^\+[^+]' || true)
fi
for pat in '|| true' '.skip(' 'xit(' 'it.only(' 'test.only(' 'describe.only(' '@pytest.mark.skip'; do
  if [ "$pat" = 'xit(' ]; then  # the jasmine/jest skip, never the tail of exit( or sys.exit(
    grep -qE '(^|[^A-Za-z0-9_$.])xit\(' <<< "$added" && say "added line contains $pat"
    continue
  fi
  if grep -qF -- "$pat" <<< "$added"; then say "added line contains $pat"; fi
done

sup=""
if [ "${#code[@]}" -gt 0 ]; then
  patch=$(git -C "$repo" diff -U0 "$base...HEAD" -- "${code[@]}") || { say "git diff failed"; exit 1; }
  sup=$(printf '%s\n' "$patch" | grep -E '^\+[^+]' || true)
fi
for pat in 'biome-ignore' 'eslint-disable' 'oxlint-disable' '@ts-ignore' '@ts-expect-error' '# noqa'; do
  if grep -qF -- "$pat" <<< "$sup"; then say "added lint suppression $pat"; fi
done

[ "$fail" -eq 0 ] && echo "INTEGRITY OK"
exit "$fail"
