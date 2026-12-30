# Source history

This repository extracts the passive Rust backend of a larger session-management project. Its first 19 commits follow the original backend timeline. Each retains the source author and committer display names, both timestamps and their timezone offsets. GitHub-linked identities use their respective noreply addresses. Co-author credits are retained where present.

| Date | Change in the original project |
| --- | --- |
| 20 April 2026 | Rust service, SQLite ingestion, session state, live notifications and desktop integration experiments. |
| 7 May 2026 | Bind before background replay to recover from a growing startup backlog. |
| 7 June 2026 | Evict ended sessions and sweep idle entries from the in-memory metadata cache. |
| 8 June 2026 | Rename the executable to `nostromo-observer`. |
| 27 July 2026 | Generalize the example paths. |
| 17 August 2026 | Separate hook configuration across multiple local instances. |

The standalone tree starts at the backend directory. Captured event payloads, their replay harness, operational scripts and installer code were excluded from the history. A disabled installer stub preserves earlier source references. Two empty commits record the original capture and installer milestones on their actual dates. Personal paths and private workspace references were generalized. These changes produce new Git object IDs.

Historical commit messages sometimes refer to other components in the original project. Those components and its pull requests are outside this repository. Older snapshots include experiments with desktop window focus, transcript reading and prompt logging. Use the current branch tip for the isolated example.

The later release work has its own commit dates. It removes those integrations, limits stored metadata, adds a browser-based synthetic event example, and adds regression checks for replay, failed database writes and local use. The upstream package's MIT declaration is preserved in [Cargo.toml](../Cargo.toml).
