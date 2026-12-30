# NOSTROMO research and engineering records

The [original overview](../ORIGINAL-README.md) describes an earlier installation. The [current README](../README.md) describes this edition. Its walkthrough runs the standalone observer with synthetic events. It leaves the broker, agents and live integrations off.

## Start with the evidence

The [field survey](../RESEARCH.md) compares agent managers and records how candidates were selected, what could be verified and what remained uncertain. Read the comparison alongside the six appendices. They include observations about the test environment, limitations, the candidate index, a verification matrix, workflow notes and sources. A feature reported by another project and one verified directly have different evidentiary weight.

The [implementation plan](../PLAN.md) connects the original questions to the event model, hook inputs, offline fallback, file locking, startup replay, API and test strategy. The [Flag Bridge architecture](../ARCHITECTURE.md) follows the console daemon, browser viewer, pairing and fleet connections. These documents describe different stages of development. A proposal in a plan does not establish that a feature shipped.

## Follow a design question

| Question | Where to look |
| --- | --- |
| What happens between a question in a session and an answer in the fleet console? | [Question tool design and research](../PLANS/nostromo-flag-bridge/research/question-tool-next-gen.md) and [fleet pipeline](../PLANS/nostromo-flag-bridge/research/V4-fleet-inbox-anchors.md) |
| How did a new broker join the fleet? | [Broker evidence](../PLANS/nostromo-flag-bridge/research/G1-mixed-fleet-compat.md) and [deployment verification](../PLANS/nostromo-flag-bridge/research/deploy-verify-independent-2026-09-06.md) |
| Which checks required a running system? | [Tool testing and observed gaps](../PLANS/nostromo-flag-bridge/research/flagxo-confinement.md) and [dependency findings](../PLANS/nostromo-flag-bridge/research/msrv-check.md) |
| How did the desktop and browser views relate? | [Console design overview](../PLANS/nostromo-flag-bridge/design/README.md), [UX review](../PLANS/nostromo-flag-bridge/design/flag-bridge-console-ux-spec-2026-09-06.md), [terminal design](../PLANS/nostromo-flag-bridge/design/term-lcars-recon.md) and [web design](../PLANS/nostromo-flag-bridge/design/web-lcars-recon.md) |
| Which choices shaped the terminal layout? | [Window layout plan](../PLANS/window-layout-presets.md) and [migration plan](../PLANS/nostromo-v3-migration-plan.md) |
| Where were security boundaries recorded? | [Original security model](original-security.md) and [current safety guidance](../SECURITY.md) |

## Implementation notes

These extracts record specific behaviors from the original system. They are quoted here as historical documentation. The active assistant configuration and commands are excluded.

- [Event delivery and sidebar updates](harness/event-delivery.md), [rendering](harness/rendering.md) and [window management](harness/windows.md)
- [Pane input and state](harness/pane-state.md), [model settings](harness/model-effort.md) and [headless turn ownership](harness/headless.md)
- [Flutter end-to-end verification](harness/flutter-verification.md)

## Console design references

The [LCARS mockup](../PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html) and [companion mockup](../PLANS/nostromo-flag-bridge/design/flag-bridge-console-mockup.html) preserve the original HTML structure, typography rules and CSS cascade. Their scripts and external resources are disabled. Font rendering can vary when the original fonts are unavailable. The viewer comparison tools use these documents as static design references.

## Reading the historical material

Names, addresses, account details, private references and selected operational commands have been removed or replaced. The original evidence and source citations remain where they can be shared. Labels of the form `source-revision-…` refer to revisions in the original source history. They are not checkout commands or Git IDs. Some links and internal file references point to material outside this edition. Public references reflect what the authors examined at the time.

The [historical runbooks](../PLANS/nostromo-flag-bridge/runbooks/README.md) document operational assumptions and failure handling. They describe a private installation. Some commands are incomplete and others would affect real services if supplied with credentials. Do not run them as part of the review. The preserved HTML documents are static references with active scripts and remote resources disabled. Binary PDF exports, account inventories, assistant configurations and raw reports are excluded.
