# factory

A lit software factory for one owner: spec-anchored specs and layered plans, builds run as a Claude Code `/goal`, independent verifiers, and platform-gated merges. Start with `/factory:run <slug> <intent>`; resume with `/factory:run <slug>`. How a run works is in `skills/run/SKILL.md` and its `references/`.

## Versioning

Strict semver, one release per batch of changes.

- **Patch (`x.y.Z`):** a fix. A run that is already going keeps going on the new scripts, and nothing the owner sees changes except that the fault is gone.
- **Minor (`x.Y.0`):** a capability the owner notices: a new command, a new line in the output, a new kind of record or notice, a new optional channel.
- **Major (`X.0.0`):** a ledger or plan format a running run cannot read. A run started on an older major finishes on it; a new run starts on the new one.

The plugin's version lives in one place, its manifest (`.claude-plugin/plugin.json`). A change that touches the plugin ships as one release with the version bump in the same pull request; never one release per commit.

## Waiting, faults and notices (1.0.0)

- `done` never ends the goal because something is awaited: it prints `NEXT: WAIT <what> (re-check in N min)` and waits for the producer itself on the next call. The goal ends only when nothing can move and only closed-list questions remain.
- A step that does not advance is retried once after a fresh fetch, then filed as a factory fault and left out for 30 minutes; the run goes on with everything else.
- A wait over 5 minutes, a park and a filed fault each print one `NOTICE <line>`. The coordinator shows it in the chat and sends it with the PushNotification tool when it has one.

## Lead session (1.4.0)

`/factory:lead` makes one session the lead for every run on the machine. Runs ask it for facts and send it their owner decisions with SendMessage; it answers facts itself, batches the decisions of all runs into one dialog, replies with each run's `D1=b,...` answer string and flags a run that is gone or idle for 2 hours. `factory-host.py lead` tells a run whether a lead is alive (`$FACTORY_HOME/lead.json` plus `claude agents --json`); with none, a park opens its own dialog exactly as before. `factory-host.py card` also mirrors a run's state (started, building, parked, shipped) onto the host app's workspace card when the host exports one; it does nothing elsewhere.
