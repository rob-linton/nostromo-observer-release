//! Tail the broker's bus log (`~/.observer-term-review/bus-YYYY-MM-DD.jsonl`) and feed
//! the new events to browsers for the NOSTROMO-LINK rail's TRAFFIC LOG. This is
//! read-only on a file the broker already writes — no broker change / restart.
//!
//! The file rows are bus envelopes: `{id, from, kind, payload, ts_ms}`. We track
//! a byte offset so each tick only parses appended bytes, pick the newest
//! `bus-*.jsonl` by mtime (so date rollover is automatic), and reset on a
//! rollover / shorter file (a fresh broker session restarts ids).

use crate::AppState;

use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::Duration;

const BUS_RING_MAX: usize = 100;

pub async fn bus_loop(state: AppState) {
    let mut path: Option<PathBuf> = None;
    let mut offset: u64 = 0;
    let mut last_id: u64 = 0;
    let mut ticker = tokio::time::interval(Duration::from_secs(1));
    ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        ticker.tick().await;
        let Some(file) = newest_bus_file(&state.observer_dir) else {
            continue;
        };
        let len = std::fs::metadata(&file).map(|m| m.len()).unwrap_or(0);
        // New file (rollover) or it shrank (fresh broker session): start over.
        if path.as_deref() != Some(file.as_path()) || len < offset {
            path = Some(file.clone());
            offset = 0;
            last_id = 0;
        }
        if len <= offset {
            continue;
        }
        let mut f = match std::fs::File::open(&file) {
            Ok(f) => f,
            Err(_) => continue,
        };
        if f.seek(SeekFrom::Start(offset)).is_err() {
            continue;
        }
        let mut buf = String::new();
        if f.read_to_string(&mut buf).is_err() {
            continue;
        }
        // Only consume up to the last complete line; leave any partial tail.
        let consume = match buf.rfind('\n') {
            Some(i) => i + 1,
            None => continue,
        };
        offset += consume as u64;
        for line in buf[..consume].lines() {
            let line = line.trim();
            if line.is_empty() {
                continue;
            }
            let Ok(v) = serde_json::from_str::<serde_json::Value>(line) else {
                continue;
            };
            let id = v.get("id").and_then(|x| x.as_u64()).unwrap_or(0);
            if id <= last_id {
                continue;
            }
            last_id = id;
            {
                let mut ring = state.bus_ring.lock().unwrap();
                ring.push_back(v.clone());
                while ring.len() > BUS_RING_MAX {
                    ring.pop_front();
                }
            }
            let _ = state
                .fan_tx
                .send(serde_json::json!({ "t": "bus", "ev": v }).to_string());
        }
    }
}

fn newest_bus_file(dir: &Path) -> Option<PathBuf> {
    let mut best: Option<(std::time::SystemTime, PathBuf)> = None;
    for entry in std::fs::read_dir(dir).ok()?.flatten() {
        let p = entry.path();
        let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
        if name.starts_with("bus-") && name.ends_with(".jsonl") {
            if let Ok(mt) = entry.metadata().and_then(|m| m.modified()) {
                if best.as_ref().map(|(t, _)| mt > *t).unwrap_or(true) {
                    best = Some((mt, p));
                }
            }
        }
    }
    best.map(|(_, p)| p)
}

/// The recent bus events as a `bus_snapshot` envelope for a freshly-connected
/// viewer (so its TRAFFIC LOG populates immediately).
pub fn bus_snapshot(state: &AppState) -> String {
    let events: Vec<serde_json::Value> = state.bus_ring.lock().unwrap().iter().cloned().collect();
    serde_json::json!({ "t": "bus_snapshot", "events": events }).to_string()
}
