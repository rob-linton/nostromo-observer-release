//! The console RETAINS + SERVES the Flag XO's raw event stream (worker-6 data-path gap,
//! 2026-09-07). The headless Flag XO has no pty; its raw events were consumed by the driver
//! for overflow/failure classification and never left the process except as beat counters.
//! This proves the console now keeps a deduped ring across the OVERLAPPING windows
//! successive beats carry, and resets the seq space on a driver restart so the feed never
//! freezes.

use serde_json::json;

use flagbridge::server::FleetManager;

fn seqs(snapshot: &serde_json::Value) -> Vec<u64> {
    snapshot["events"]
        .as_array()
        .unwrap()
        .iter()
        .map(|e| e["seq"].as_u64().unwrap())
        .collect()
}

#[test]
fn the_console_retains_dedups_and_serves_the_raw_flagxo_event_stream() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = FleetManager::new(dir.path().into(), "c".into());

    // Empty before any beat: a read that succeeds with no data, never an error.
    let snap = mgr.flagxo_events_snapshot();
    assert_eq!(snap["ok"], true);
    assert_eq!(seqs(&snap), Vec::<u64>::new(), "no events before any beat");

    // First beat: two events land.
    mgr.record_flagxo_beat(json!({
        "driver_started_ms": 1000,
        "recent_events": [
            {"seq": 1, "ts": 1, "kind": "init", "detail": "model=x mode=y"},
            {"seq": 2, "ts": 2, "kind": "assistant", "detail": "tools=list_harnesses"},
        ],
    }));
    assert_eq!(seqs(&mgr.flagxo_events_snapshot()), vec![1, 2]);

    // Second beat: window OVERLAPS (seq 2 again) — must dedup, appending only seq 3.
    mgr.record_flagxo_beat(json!({
        "driver_started_ms": 1000,
        "recent_events": [
            {"seq": 2, "ts": 2, "kind": "assistant", "detail": "tools=list_harnesses"},
            {"seq": 3, "ts": 3, "kind": "result", "detail": "cost=$0.0100"},
        ],
    }));
    assert_eq!(
        seqs(&mgr.flagxo_events_snapshot()),
        vec![1, 2, 3],
        "overlapping window must dedup by seq, not double-append"
    );

    // Driver RESTART: new driver_started_ms, seq resets to 1. Without the cursor reset the
    // seq-1 event would be <= last_seq (3) and be silently dropped — a frozen feed. It must
    // append, and the prior driver's lines stay as the restart's visible history.
    mgr.record_flagxo_beat(json!({
        "driver_started_ms": 2000,
        "recent_events": [
            {"seq": 1, "ts": 9, "kind": "init", "detail": "model=x mode=y"},
        ],
    }));
    assert_eq!(
        seqs(&mgr.flagxo_events_snapshot()),
        vec![1, 2, 3, 1],
        "a driver restart resets the seq space; the feed keeps flowing, history retained"
    );
}
