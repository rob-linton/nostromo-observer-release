# Observer milestones

The observer has 19 source revisions. They are part of the complete application history. Earlier snapshots are retained to show the development sequence. Use the current checkout for the runnable example.

| Date | Change in the original project |
| --- | --- |
| 20 April 2026 | Rust service, SQLite ingestion, session state, live notifications and desktop integration experiments. |
| 7 May 2026 | Bind before background replay to recover from a growing startup backlog. |
| 7 June 2026 | Evict ended sessions and sweep idle entries from the in-memory metadata cache. |
| 8 June 2026 | Rename the executable to `nostromo-observer`. |
| 27 July 2026 | Generalize the example paths. |
| 17 August 2026 | Separate hook configuration across multiple local instances. |

The two later preparation commits introduced the standalone viewer and its documentation. The review copy keeps this example under `examples/observer/` alongside the full service in `backend/`. The example excludes captured sessions, prompt logging, automatic hook installation, transcript access and desktop control.

See the [repository history notes](../../../docs/history.md) for the filtering process and [protocol notes](protocol.md) for replay behavior.
