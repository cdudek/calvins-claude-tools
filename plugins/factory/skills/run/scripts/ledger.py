"""The ledger: an append-only JSON-lines file in a git ref, written with git plumbing only.

Ref: refs/factory/<slug>/ledger, a commit whose tree holds one blob, ledger.jsonl. No branch and no worktree HEAD moves when it is
written, so a parked or unmerged branch can still publish to it. Every write is a compare-and-swap (`update-ref <ref> <new> <old>`),
retried on a lost race. Loaded by task-step.py through a path relative to its own file (the scripts are copied into <repo>/.factory/).
"""
import hashlib
import json
import os
import random
import re
import subprocess
import time

ZERO = "0" * 40
FILE = "ledger.jsonl"
ENV = {"GIT_AUTHOR_NAME": "factory", "GIT_AUTHOR_EMAIL": "factory@localhost", "GIT_COMMITTER_NAME": "factory", "GIT_COMMITTER_EMAIL": "factory@localhost"}
TYPES = {"verify", "checkpoint", "attempt", "open", "resolve", "decide", "widen", "accepted", "dropped", "nochange", "merged", "handoff", "launch", "imported", "gate", "retry", "carry", "escalate", "lease", "decided", "fault", "wizard", "reoption", "answer", "rekey", "wait", "waitend", "hardener", "score"}


def ref(slug):
    return f"refs/factory/{slug}/ledger"


def run(repo, *args, input=None):
    env = {**os.environ, **{k: v for k, v in ENV.items() if not os.environ.get(k)}}  # a blank environment still gets an identity
    return subprocess.run(["git", "-C", str(repo), *args], input=input, capture_output=True, text=True, env=env)


def head(repo, slug):
    p = run(repo, "rev-parse", "--verify", "--quiet", f"{ref(slug)}^{{commit}}")
    return p.stdout.strip() if p.returncode == 0 else None


def read(repo, slug):
    """Every record of the ledger, oldest first; [] when it does not exist yet."""
    p = run(repo, "cat-file", "blob", f"{ref(slug)}:{FILE}")
    out = []
    for line in (p.stdout if p.returncode == 0 else "").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass  # a torn line can never have been written by the CAS, so this only skips foreign text
    alias = {r["old"]: r["new"] for r in out if r.get("t") == "rekey"}
    for r in out:  # evidence stored under a legacy key counts under the new one (see rekey)
        if r.get("codeSha") in alias:
            r["codeSha"] = alias[r["codeSha"]]
    return out


def _write(repo, slug, old, text):
    blob = run(repo, "hash-object", "-w", "--stdin", input=text).stdout.strip()
    tree = run(repo, "mktree", input=f"100644 blob {blob}\t{FILE}\n").stdout.strip()
    args = ["commit-tree", tree, "-m", "ledger"] + (["-p", old] if old else [])
    new = run(repo, *args).stdout.strip()
    if not blob or not tree or not new:
        raise OSError("cannot write the ledger objects")
    return new, run(repo, "update-ref", ref(slug), new, old or ZERO).returncode == 0


def append(repo, slug, build, tries=30):
    """Append what `build(records)` returns (a list of dicts, or None for nothing) to the ledger as one atomic step.
    `build` runs again on a lost race, so it may decide from the records it is given. Returns the appended records."""
    for attempt in range(tries):
        old = head(repo, slug)
        records = read(repo, slug)
        new = build(records)
        if not new:
            return []
        stamped = []
        for i, r in enumerate(new):
            if r.get("t") not in TYPES:
                raise ValueError(f"unknown ledger record type {r.get('t')!r}")
            stamped.append({"n": len(records) + i + 1, **r, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in records + stamped)
        _, won = _write(repo, slug, old, text)
        if won:
            return stamped
        time.sleep(random.uniform(0, 0.02 * (attempt + 1)))  # two lanes writing at once: the loser re-reads and retries a moment later
    raise OSError("the ledger is being written too fast: could not win the compare-and-swap")


def holder(records, key, now=None):
    """The live lease on key (a milestone id, or "integration"): the newest `lease` record while its `until` is in the future; `until` 0 is a release. None when the key is free or the lease ran out."""
    last = latest(records, "lease", M=key)
    return last if last and last.get("until", 0) > (time.time() if now is None else now) else None


def lease(repo, slug, key, session, minutes=30, release=False):
    """Take, renew or (with release) give up the lease on key as one compare-and-swap append. Returns (mine, record): mine is False when another live session holds it (record is theirs).
    A holder is renewed only once less than half its term is left, so every step of a lane may call this without writing each time."""
    seen = {}

    def build(recs):
        now = time.time()
        h = seen["h"] = holder(recs, key, now)
        if h and h["session"] != session:
            return None
        if release:
            return [{"t": "lease", "M": key, "session": session, "until": 0}] if h else None
        if h and h["until"] - now > minutes * 30:
            return None
        return [{"t": "lease", "M": key, "session": session, "until": int(now + minutes * 60)}]
    new = append(repo, slug, build)
    h = seen["h"]
    return (not h or h["session"] == session), (new[0] if new else h)


def add(repo, slug, rec):
    return append(repo, slug, lambda _: [rec])[0]


def code_sha(repo, rev):
    """The tree of `rev` without plan.md, changes/, specs/ and .factory/ (the delta is applied there after verification, and the run's own scripts are refreshed by the session hook, so neither is the code under test): the key evidence is stored under, so log-only and script-refresh commits keep it valid. test-integrity still guards .factory/. None if rev is unknown."""
    p = run(repo, "ls-tree", rev)
    if p.returncode:
        return None
    keep = [ln for ln in p.stdout.splitlines() if ln.split("\t", 1)[-1] not in ("changes", "plan.md", "specs", ".factory")]
    return run(repo, "mktree", input="\n".join(keep) + "\n").stdout.strip() or None


def rekey(repo, slug):
    """Append one `rekey` {old, new} record per legacy code key still in use: before 0.20.0 the key kept `.factory`, so evidence stored under it stopped matching.
    A legacy key is a tree with a `.factory` entry and none of changes/plan.md/specs; its new key is that same tree without `.factory`, so the alias can never join different code.
    Idempotent: a key already aliased, or already a new key (no `.factory`), writes nothing. `read` then reads every such record under the new key."""
    def build(recs):
        done = {r["old"] for r in recs if r["t"] == "rekey"}
        found = []
        for old in sorted({r["codeSha"] for r in recs if isinstance(r.get("codeSha"), str)} - done):
            p = run(repo, "ls-tree", old)
            if p.returncode:
                continue  # not a tree this repo has (or gone): nothing to map from, leave it
            names = [ln.split("\t", 1)[-1] for ln in p.stdout.splitlines()]
            if ".factory" in names and not {"changes", "plan.md", "specs"} & set(names):
                keep = [ln for ln in p.stdout.splitlines() if ln.split("\t", 1)[-1] != ".factory"]
                new = run(repo, "mktree", input="\n".join(keep) + "\n").stdout.strip()
                if new:
                    found.append({"t": "rekey", "old": old, "new": new})
        return found
    return append(repo, slug, build)


def digest(*parts):
    return hashlib.sha1("\x00".join(str(p) for p in parts).encode()).hexdigest()


# ---- folding the records into the facts the commands need ----

def items(records):
    """{id: item} for every `open` record, with `resolved` set to the resolving record (or None). A resolve may name an item by id or by its `key`."""
    found = {}
    for r in records:
        if r["t"] == "open":
            found[r["id"]] = {**r, "resolved": None}
        elif r["t"] == "retry" and r.get("id") in found:  # the owner's approved retry of an item that was already open
            found[r["id"]]["retry"] = r["retry"]
        elif r["t"] == "wizard" and r.get("id") in found:  # the owner-only steps of the item as a script, written after the item had its id
            found[r["id"]]["wizard"] = r["wizard"]
        elif r["t"] == "reoption" and r.get("id") in found:  # real options given to an item that was opened with none
            found[r["id"]]["options"] = r["options"]
        elif r["t"] == "escalate" and r.get("id") in found:  # a run-class item the run gave up on: only the owner clears it now
            found[r["id"]]["escalated"] = True
        elif r["t"] == "resolve":
            for i in found.values():
                if r.get("id") == i["id"] or (r.get("key") and r["key"] == f"{i.get('M')}:{i.get('rule')}"):
                    i["resolved"] = r
    return found


def unresolved(records):
    return [i for i in items(records).values() if not i["resolved"]]


def outcome(records, m, t):
    """The latest accepted | dropped | nochange record of task t in milestone m, as its type; None when there is none."""
    last = None
    for r in records:
        if r["t"] in ("accepted", "dropped", "nochange") and r.get("M") == m and r.get("T") == t:
            last = r["t"]
    return last


def latest(records, t, **match):
    """The newest record of type t whose fields equal match."""
    for r in reversed(records):
        if r["t"] == t and all(r.get(k) == v for k, v in match.items()):
            return r
    return None


def count(records, kind, **match):
    return sum(1 for r in records if r["t"] == "attempt" and r.get("kind") == kind and all(r.get(k) == v for k, v in match.items()))


def verified(records, req, code, inputs, holdout=None):
    """True when the newest verify record for req at this code SHA and input hash is a PASS that saw exactly this holdout digest (None means there are no hidden tests, and matches only a record made without any)."""
    r = latest(records, "verify", req=req, codeSha=code, inputHash=inputs)
    return bool(r) and r["result"] == "PASS" and r.get("digest") == holdout


def import_lines(log):
    """Records for the 0.14.0 progress-log lines CARRIED, PARKED and RESOLVED (the log text of plan.md), in order."""
    out = []
    for m in re.finditer(r"^(?:\d\d:\d\d )?(CARRIED|PARKED|RESOLVED) (M\d+[a-z]?)(?: -> (M\d+[a-z]?))?[: ]+([a-z0-9]+(?:-[a-z0-9]+)*)", log, re.M):
        kind, a, b, rule = m.groups()
        if kind == "RESOLVED":
            out.append({"t": "resolve", "key": f"{a}:{rule}", "evidence": "imported 0.14.0 RESOLVED line"})
        else:
            out.append({"t": "open", "kind": "security", "M": b or a, "rule": rule, "options": ["Owner decides"], "what": f"imported 0.14.0 {kind} line", "imported": True})
    return out


# ---- what git already says is merged (shared by goal-brief's done_why and task-step's one-time import) ----

def git_merged(repo, change, branch, integration, base):
    """(why, tip): why the milestone `branch` is already merged into its target (the local integration ref, else origin's integration branch or base), "" when it is not; tip is the branch tip.
    Git only: the merged-PR check needs gh and stays with goal-brief."""
    def rev(r):
        p = run(repo, "rev-parse", "-q", "--verify", r)
        return p.stdout.strip() if p.returncode == 0 else ""

    def merged(a, b):
        """a is a merged parent (not the first) of a merge on b's first-parent chain. A branch cut from b and left alone sits on that chain, so it is never merged,
        even after b moves on. shortcut: a fast-forward merge reads as open; the factory's own integrate records its merge in the ledger."""
        if not (a and b and a != b and run(repo, "merge-base", "--is-ancestor", a, b).returncode == 0):
            return False
        return any(a in ln.split()[2:] for ln in run(repo, "rev-list", "--first-parent", "--parents", f"{a}..{b}").stdout.splitlines())
    tip = rev(branch) or rev(f"origin/{branch}")
    local = rev(f"refs/factory/{change}/integration") if integration else ""
    if merged(tip, local):
        return f"{branch} is merged into the local integration ref", tip
    if run(repo, "remote", "get-url", "origin").returncode:
        return "", tip
    target = integration or base
    into = rev(f"origin/{target}")
    for t in dict.fromkeys(x for x in (rev(f"origin/{branch}"), rev(branch)) if x):  # the remote branch is often deleted after the merge: the local tip counts too
        if merged(t, into):
            return f"{branch} is merged into {target}", t
    return "", tip


def shipped(log, mid):
    """True when the last progress-log entry of milestone mid (`### <date>, <M>, <STATE> ...`) says SHIPPED to the integration branch,
    or says HOLD with a merge into it (the 0.14.0 local merge): the fallback for a milestone whose branch git no longer shows as merged."""
    entries = list(re.finditer(rf"^### .*?\b{re.escape(mid)}, ([A-Z]+)\b([^\n]*)\n(.*?)(?=^#{{1,3}} |\Z)", log, re.M | re.S))
    if not entries:
        return False
    state, rest, body = entries[-1].groups()
    if state == "SHIPPED":
        return "integration" in rest.lower() or "integration" in body.lower()
    return state == "HOLD" and bool(re.search(r"merged.{0,200}integration|integration.{0,200}merged", body, re.I | re.S))


def logged_merge(repo, log, mid, tip, under):
    """True when the progress log says milestone mid is merged and git does not contradict it: a `HOLD-MERGED <M> <sha>` line (the 0.14.0 local merge) whose commit holds
    the milestone's tip and sits under one of the revs `under` (HEAD, the integration tip), else the last `shipped` entry."""
    for sha in re.findall(rf"^HOLD-MERGED {re.escape(mid)} ([0-9a-f]{{40}})\b", log, re.M):
        if tip and run(repo, "merge-base", "--is-ancestor", tip, sha).returncode == 0 and any(run(repo, "merge-base", "--is-ancestor", sha, u).returncode == 0 for u in under):
            return True
    return shipped(log, mid)
