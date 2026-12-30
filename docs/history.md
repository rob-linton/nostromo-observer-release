# Development history

The imported history contains 1,265 original commits dated 20 April through 30 December 2026. The original default branch has 1,132 commits through 29 December. A later documentation change was on a separate branch. The review keeps those lines of development separate.

## Reading the graph

- The first parent of the integration commit is the rebuilt application tip. Its second parent carries the four earlier review preparation commits. The earlier offline edition is also reachable at `review/offline`.
- The default branch and 124 other branch tips account for all source branches. Other branches and the six source tags have neutral names under `history/branch-*` and `history/tag-*`. The labels convey no release status.
- The original author and committer timestamps include their original time zone offsets. Parent order and the 24 original merges are preserved. Private identities and free-form commit messages have been replaced with public identities, neutral contributor labels and descriptions derived from retained file changes. Git object IDs have changed. Original signatures do not carry over.
- A revision with no surviving file difference is retained as a timeline entry. This happens most often when the only content was private agent instructions or operational records. Preparation work and the final integration have their own dates.

## Scope of the review

The current tree represents all 260 application and test source paths from the input snapshot, all 251 programs under `bin/` and 28 other scripts. Two of the latter are [static workflow excerpts](workflows/) with dispatch and validation logic. Other changes include opt-in checks, aliases, example configuration and generated test inputs.

The review retains the field survey, design studies, technical plans, implementation notes, source citations and selected historical setup evidence. See the [research guide](README.md). Project-specific agent instructions, live configuration, account data, raw sessions, logs, screenshots, private deployment records, unrelated product material and unreviewed binary publications are excluded. The historical record may describe workflows that require these missing resources.

The [previous offline walkthrough](../examples/observer/) has its own copy of the reduced observer. The original service is in [backend](../backend/). The fleet viewer carries forward the accessibility improvements from the earlier review.

Earlier technical passages on event delivery, storage, alerts and terminal transport appear in the history of `docs/harness/historical-architecture.md`. The upstream file later became an instruction index, so those extracts have no current counterpart. Use `git log --all -p -- docs/harness/historical-architecture.md` to follow them.

## How much of the source remains

Of the 1,265 original commits, 886 still change at least one file compared with their first parent. Of the 379 entries where the filtered trees are identical, 342 changed only the assistant configuration, instruction files or operator home. The remaining 37 include private records, deployment material and edits whose differences disappear after redaction. These counts exclude review preparation commits.

At the imported default branch tip, 167,380 of 169,141 code and script lines have exact corresponding lines in the review. This comparison aligns each original file with its retained path, including renamed paths, and counts unchanged lines in order. It excludes the added example, third-party terminal bundle, prose and release scaffolding. An unchanged line count measures source retention. It cannot establish feature parity with a private installation.
