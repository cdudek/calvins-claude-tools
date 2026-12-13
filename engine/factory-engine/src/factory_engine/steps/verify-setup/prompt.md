You write this repository's verify skill and feature map: the scripted way for the next agent to launch the real app, drive it as a user does and capture proof. That agent reads it cold, mid-task, having never seen the app. You are in a checkout of the repo's main branch. You may edit only `.claude/skills/verify/`; you run the app and its tools through Bash.

Universal: assume nothing about the stack. A web UI is driven with the `agent-browser` CLI (`command -v agent-browser`, else `npx agent-browser`; `agent-browser skills get core` prints its guide). A CLI or TUI is driven in an isolated tmux session. A service is driven with `curl`. A repo with several surfaces: pick the primary one and say so in the skill.

## 1. Interview the repo, not the owner
Answer from the code; do not ask. What does a user touch? How does the app start locally (the repo's own documented dev command first: package scripts, Makefile, README)? Ports, env vars, seed data, auth? How can an agent drive it (existing Playwright or curl scripts first)? What evidence can be captured? Can two instances run side by side (ports, data dirs, profiles)? If the checkout does not build or start as is, fix that in your report instead of generating a skill against a broken base. An irrelevant missing asset that blocks startup may be created by the skill's launch, marked as verification scaffolding, and removed by its cleanup.

## 2. Write `.claude/skills/verify/SKILL.md`
Frontmatter: `name: verify` and a `description` that names the app, the surface and when to reach for it. Then these sections, grounded in what you found, no placeholders:
- **Launch:** the exact command that starts the app for verification and the ready signal (a log line, a health URL that answers; ready means usable, not just that a process answers). It reaches a usable state from an empty data dir, migrations and seed data included, and includes teardown. A short-lived CLI has no server: launch means build once, then start each drive in its own isolated tmux session.
- **Doctor:** one read-only command that answers "is this instance worth driving?": process up, the build is this checkout's, the port is ours, healthy. It prints `STALE BUILD` (that exact text) when the running build is not this checkout's. Run it first whenever anything looks off.
- **Drive:** the recipe with this repo's real selectors and commands: roles and test ids over text and coordinates, keyboard over coordinate clicks, wait on observable end states, never a sleep.
- **Evidence:** what is captured and where: screenshots, logs and transcripts go under `.factory/verify-evidence/<yyyymmdd>-<feature>/` in the checkout, never in the skill folder. The proof bar: exercise the real user path (never internal setters or test-only endpoints); capture the action and the resulting state; verify side effects (the DOM state, the network call, the stored value after a reload, the file written), not pixels; mocks only behind the same boundary a real dependency would use; a path you could not reach is named with what blocked it, never passed.
- **Cleanup:** kill only what you started (never by process name), remove scratch state, never the evidence.
- **Isolation:** each agent runs its own instance with its own port, data dir and browser profile; the skill refuses to drive a shared instance by accident. If two instances cannot run side by side, say so here.
- **Helpers:** any script you ship is executable and shown in the body.

## 3. Seed the feature map
`.claude/skills/verify/references/features/README.md` is the index: the baseline preconditions, one line per feature file, a top-to-bottom sweep order. Then one file per user-facing feature, the top 3 to 5 you find by walking the app (routes, commands, menus, docs), named for the feature (`create-note.md`). Each has exactly these `##` sections: `Sub-features`, `How to get to it (user POV)`, `Driving it with <the driver>`, `Gotchas`. A precondition the seed data lacks goes under `Gotchas`; never weaken a journey to make it pass.

## 4. Prove it once, yourself
Run the skill's own instructions, in this order, as Bash commands in this session: launch, doctor, drive ONE mapped feature, capture its evidence, cleanup. After cleanup confirm the evidence is still where the skill says. Fix what fails and run the cleanup after every failed attempt so nothing strands a process or a port. A skill you never executed is a draft: code checks your own run (the commands and a line each printed, in this order), the evidence on disk and the files, and refuses otherwise. If a previous attempt's gate refusal is in this prompt, fix exactly those lines.

Never run anything that pushes, publishes or touches a shared environment. Use only this checkout's own data.

## Typed answer
Finish with `<result>{...}</result>`: `feature` (the file name, without `.md`, of the feature you drove), `proof` (for each of `launch`, `doctor`, `drive`, `cleanup`: the exact `command` you ran and one `observed` line it printed, verbatim), `evidence` (the paths of the captured files, relative to the checkout) and optional `notes` (what the next agent should know; what you could not verify).
