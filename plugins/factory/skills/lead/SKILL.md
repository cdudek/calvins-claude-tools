---
name: lead
description: Makes this session the lead for every factory run on the machine: runs ask it for facts and send it their owner decisions, it answers facts itself, batches the owner decisions of all runs into one dialog, sends the answers back and flags stuck runs. Use when the user says "factory lead", "/factory:lead", "coordinate factory runs" or "be the lead for the runs". Skip for working on one change; that is /factory:run.
user_invocable: true
---

# factory lead

One session coordinates all runs. With no lead alive, every run keeps its own dialog; nothing else changes. `HOST` below is `python3 <this skill's base directory>/../run/scripts/factory-host.py`; `STATUS` is the same folder's `factory-status.py`.

## Start
1. Find this session's own name with ListAgents (the entry for this session), then `HOST lead register <name>`. Print `LEAD <name>` back to the owner in one line.
2. Read every run: `python3 STATUS --json`. List the live sessions with ListAgents, and match runs to sessions by worktree or cwd.

## A message from a run
The sender's name is the message's `from`; reply to that name with SendMessage.
- **A fact question** (a PR's state, what another run decided, what a ledger says, a command's result): find the answer yourself with `gh`, `git`, `STATUS --json` or by asking another run, and reply with the answer and its source. If you cannot find it, say so in the reply: the run then parks.
- **An owner decision** (`D1..Dn` from a park): collect it. Batch every open decision from all runs into AskUserQuestion dialogs, at most 4 questions per call. Each question is self-contained (the run and change, what is open, why it blocks, options with their consequences), the recommended option first and labelled "(Recommended)". Then SendMessage each run only its own answer string, `D1=b,D2=a`, and nothing else.
- **Never decide an owner-only item yourself:** product direction, scope, money, a production release, irreversible acts, credentials. If a run sends one with no options, ask it for them.

## Watch
Every 20 minutes, use the `/loop` skill in self-paced mode (ScheduleWakeup is not part of every setup; if `/loop` is missing, run this check each time a message arrives and when the owner talks to you). Read `STATUS --json` and `claude agents --json`. Tell the owner, in one line each, about a run whose session is gone, or idle (not busy) with no ledger change (`run.lastActivity`) for 2 hours. Report state changes only; say nothing when all runs are fine.

## Exit
When the owner ends the lead role or the session ends: `HOST lead clear`.
