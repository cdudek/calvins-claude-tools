# The hardener (mutation testing at milestone close)

Tests that pass prove little when they would also pass on broken code. At milestone close, before the verifier, the coordinator runs mutation testing on the files the milestone changed and sends the surviving mutants back to the builder once as a test-gap list.

## Run it
- **Tool by stack:** Stryker (JS and TS), mutmut (Python), pitest (JVM). Prefer the one the repo already uses; adding one is allowed only when the plan says so. Go, Rust and the like: skip.
- **Changed files only:** pass the milestone's changed source files (`git diff --name-only <base>...HEAD`, minus tests and config) to the tool's file filter. Never the whole repo.
- **Skip with a reason** when the stack has no tool, or a dry run or the real run would take more than about 15 minutes (set the tool's timeout to 15 minutes and skip on expiry): `task-step.py hardener <plan> <M> skipped --why "<reason>"`. A skip is recorded in the ledger and listed in the final report; it never blocks.
- A milestone that changes no source file (docs, config only) skips with that reason.

## Rounds
1. **Round 1:** run, then `task-step.py hardener <plan> <M> ran --survivors <n>`. With survivors, write the test-gap list: one line per surviving mutant, `file:line | mutation | the behaviour no test pins`. A builder gets the list and adds tests only (new test files, the same add-only rules); it changes no production code and no threshold.
2. **Round 2:** run the tool again on the same files, record `ran --survivors <n>`. Its survivors are recorded, listed in the final report, and never block. There is no third round.
- Equivalent mutants (a change that cannot alter behaviour) are named in the gap list as `equivalent?` and are not sent back.
- The hardener result is not a verifier input: the verifier runs after it on the final candidate and cites the `HARDENER` lines like any station result. A survivor that shows a missing requirement test is a `gap` the usual way.
- The new tests count toward the milestone's `firstPass` like any builder work; the hardener round is not a gap round and does not use `gapRounds`.
