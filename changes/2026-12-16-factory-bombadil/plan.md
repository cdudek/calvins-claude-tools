---
type: change
status: approved
created: 2026-12-16
author: owner + Claude
version: factory 2.5.0 (minor: new capabilities)
---

# Bombadil UI fuzz, sandcastle report, 768 px (2.5.0)

Owner go: 2026-12-16 dialog, "build it now ... and remove the reach pass 1 > 0.8 rule". Source: Lauren Tan's talk ("ui property based testing": github.com/antithesishq/bombadil; sandcastle release-fuzz report) and the Bombadil trial (v0.8.1 found a planted stuck-error 3/3; defaults noisy on dev builds through `noConsoleErrors`; a failed replay exits 0).

## Constraints (owner decisions, do not break)

- **Never per PR, never a merge gate.** Runs on main or a release ref through `factory fuzz`, scheduled weekly (Orca automation, not CI) or per release.
- **Models never score.** Code decides from `bombadil trace <file> --json` violations. Exit code is not trusted alone: exit 2 = violations, exit 0 with violations in the trace still counts, exit 1 or any tool failure = `invalid`, never `clean`.
- **Low footprint in app repos.** No per-repo spec files required. The generic spec ships in the engine (vendored like axe-core). At most one optional `.factory/factory.yaml` key block.
- **A check you have never seen fail proves nothing.** Every shipped property is proven on a planted bug and stays quiet on the reference.
- **Production build.** Fuzz a production server, not a dev server (dev hydration warnings were the trial's noise).

## Milestones

### M1: Bombadil adapter (engine, code step)
- [x] req-1: engine installs Bombadil v0.8.1 on demand: download the release binary for the platform into the engine cache, verify a pinned sha256, reuse when present. No npm needed at run time (types only matter for authoring; the vendored spec is plain JS/TS Bombadil accepts).
- [x] req-2: vendored generic spec: Bombadil defaults `noHttpErrorCodes`, `noUncaughtExceptions`, `noUnhandledPromiseRejections`, default actions, plus `noHorizontalOverflow` (scrollWidth > innerWidth + 1). `noConsoleErrors` is excluded.
- [x] req-3: start URLs: the paths recorded in the latest runs' `<name>.ui.json` / `mobile.json` (path -> state map via `uicheck.mobile_states`), else `/`; optional `ui.fuzz.paths` in factory.yaml overrides. App start: reuse how the engine already starts the app for hidden tests / replay, in production mode when the repo has a build script.
- [x] req-4: `factory fuzz --ui` (and the fuzz flow when `ui` is on) runs Bombadil per start URL within `--minutes`, headless, `--output-path` per URL, then `trace --json` and turns violations into findings `{property, path, condition, first_seen_action_index, trace}`. Tool failure -> `invalid`.

### M2: Sandcastle report
- [x] req-5: fingerprint = sha of property + path (query stripped) + normalized condition/message (digits, hex ids, timestamps removed). Findings with one fingerprint are one item with a count.
- [x] req-6: store `.factory/fuzz/findings.json` (history: fingerprint -> first_seen sha/date, last_seen, status). Buckets vs the previous report: NEW, PRE-EXISTING, FIXED (seen before, not now). When `--base <ref>` is given, NEW also requires absence on the base run.
- [x] req-7: markdown report in the sandcastle shape: header (ref, sha, minutes, URLs), counts per bucket and severity, then one item per bug, NEW first then by severity (uncaught exception / http 5xx = high, unhandled rejection / http 4xx = medium, overflow = low). Same file location as today's fuzz report.
- [x] req-8: tracker issues only for NEW items, deduped against open issues by a `fuzz-fingerprint: <id>` line in the body; a PRE-EXISTING item with an open issue gets no new issue.
- [x] req-9: the existing agent fuzz findings go through the same fingerprint/bucket/dedupe path (no duplicate issues every week).

### M3: 768 px replay
- [x] req-10: `uireplay` measures each path fresh at 360 and 768; `mobile.json` keeps overflow per width (`overflow: {"360": bool, "768": bool}`), reading old single-value files as 360. `uimeasure.TOTAL` budget grows, not split. `judge_mobile`, PR column text and tests updated.

### M4: Metrics fix
- [x] req-11: `metrics.miss_rate` counts one miss once (a sample-log miss and the PR fixing its "Add a check" issue are the same miss), counts only merged fix PRs, and excludes fuzz issues from the light-PR miss numerator (reported on their own line).

### M5: Proof and release
- [ ] req-12: eval harness `~/.factory/eval/cases-e3/01-topics`: on a production build, the generic spec reports a violation on `bad-ui-overflow` and `bad-ui-exception` and none on `ref.patch` (3 runs each, 60 s). Recorded in the eval README.
- [ ] req-13: `bad-ui-stuck-error` needs an app property; an example property in the README shows how a repo adds one, kept only if it fails on that patch.
- [x] req-14: engine pytest green; ruff clean; version 2.5.0 in pyproject.toml, uv.lock, plugins/factory/.claude-plugin/plugin.json; plugin README documents `factory fuzz --ui` and a Friday Orca automation line.

## Not in this change
- `factory weekly` (the 2.2.0 learning loop, approved 2026-12-14, design on branch `factory-learning-loop`): separate change. Bombadil plugs into it later as one section.
- Case 05 gated test edit; `improve` proposing checks instead of prose.
