//! Per-pane live output buffer for the drill-in SHIP terminal (S6.4 / §9.9). CONSOLE-ONLY:
//! the console's per-ship subscription already receives each pane's `snap`/`out` output;
//! this keeps a bounded byte tail per pane (for the terminal's first frame when a viewer
//! opens mid-stream) and fans new output out to any live viewers over a broadcast channel.
//! The browser writes the bytes into an xterm.js terminal — a real live screen, not a
//! summary. No wire change (the frozen flag-wire set already carries `snap`/`out`).

use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};

use tokio::sync::broadcast;

/// Per-pane retained byte tail for the first frame a viewer replays (a real terminal
/// redraws within this, so a tail reconstructs the current screen). 256 KiB per pane.
const TAIL_CAP: usize = 256 * 1024;
/// Broadcast backlog before a slow viewer is signalled `Lagged` (it just refetches state).
const FANOUT_CAP: usize = 2048;

/// One chunk of a pane's output, fanned out to live viewers.
#[derive(Clone)]
pub struct PaneChunk {
    pub pane_id: String,
    /// A full-screen snapshot (the viewer clears before writing) vs an incremental chunk.
    pub is_snapshot: bool,
    pub seq: u64,
    pub bytes: Arc<Vec<u8>>,
}

/// The per-ship live-output store: a bounded byte tail per pane + a fan-out channel.
/// A pane's retained tail, and the SEQ those bytes already account for.
///
/// The seq is load-bearing for resync. The viewer drops any `out` whose seq is
/// <= the last one it applied, so a snapshot must be stamped with the seq its
/// bytes already contain. Stamping a resync `0` would make every still-queued
/// chunk look new and re-paint bytes the tail already has — divergence in the
/// other direction, and just as invisible.
#[derive(Default)]
struct Tail {
    bytes: VecDeque<u8>,
    last_seq: u64,
}

pub struct PaneScreens {
    tails: Mutex<HashMap<String, Tail>>,
    /// One broadcast channel PER pane, created on first push/subscribe. NOT one shared
    /// channel filtered by `pane_id`: at wall scale that made every socket process the
    /// whole ship's byte stream and fire `Lagged` on AGGREGATE output, so one busy pane
    /// spuriously resynced every other pane's tile. Per-pane isolates each tile — a
    /// `Lagged(n)` reflects only that pane's backlog, and a subscriber never has to filter.
    channels: Mutex<HashMap<String, broadcast::Sender<PaneChunk>>>,
}

impl Default for PaneScreens {
    fn default() -> Self {
        Self::new()
    }
}

impl PaneScreens {
    pub fn new() -> Self {
        PaneScreens {
            tails: Mutex::new(HashMap::new()),
            channels: Mutex::new(HashMap::new()),
        }
    }

    /// The broadcast sender for ONE pane, created on first use. Per-pane delivery is the
    /// wall-scale fix: a subscriber gets only this pane's bytes and a `Lagged` reflects
    /// only this pane's backlog, so a busy pane can no longer lag every other tile.
    fn sender_for(&self, pane_id: &str) -> broadcast::Sender<PaneChunk> {
        self.channels
            .lock()
            .unwrap()
            .entry(pane_id.to_string())
            .or_insert_with(|| broadcast::channel(FANOUT_CAP).0)
            .clone()
    }

    /// Record a pane's output chunk: a snapshot clears the pane's tail first; an
    /// incremental chunk appends. Retain a bounded tail, then fan the chunk out.
    pub fn push(&self, pane_id: &str, is_snapshot: bool, seq: u64, bytes: &[u8]) {
        {
            let mut tails = self.tails.lock().unwrap();
            let tail = tails.entry(pane_id.to_string()).or_default();
            if is_snapshot {
                tail.bytes.clear();
            }
            tail.bytes.extend(bytes.iter().copied());
            while tail.bytes.len() > TAIL_CAP {
                tail.bytes.pop_front();
            }
            tail.last_seq = tail.last_seq.max(seq);
        }
        // Fan out on THIS pane's OWN channel. A send error only means no viewers are
        // attached — the tail still updated.
        let _ = self.sender_for(pane_id).send(PaneChunk {
            pane_id: pane_id.to_string(),
            is_snapshot,
            seq,
            bytes: Arc::new(bytes.to_vec()),
        });
    }

    /// The pane's current byte tail — the first frame a newly-opened viewer replays.
    pub fn tail(&self, pane_id: &str) -> Vec<u8> {
        self.tail_at(pane_id).0
    }

    /// The pane's byte tail AND the seq those bytes already account for. A viewer
    /// handed this pair can drop everything at or below that seq, which is what
    /// makes a resync idempotent rather than a double-paint.
    pub fn tail_at(&self, pane_id: &str) -> (Vec<u8>, u64) {
        self.tails
            .lock()
            .unwrap()
            .get(pane_id)
            .map(|t| (t.bytes.iter().copied().collect(), t.last_seq))
            .unwrap_or_default()
    }

    /// Attach a live viewer to ONE pane. The returned receiver gets ONLY that pane's
    /// chunks, so the caller never filters and a `Lagged` reflects only this pane's
    /// backlog — the wall-scale fix consumed by `ship_terminal_ws`.
    pub fn subscribe(&self, pane_id: &str) -> broadcast::Receiver<PaneChunk> {
        self.sender_for(pane_id).subscribe()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tail_accumulates_incremental_output_per_pane() {
        let s = PaneScreens::new();
        s.push("p-w1", false, 1, b"hello ");
        s.push("p-w1", false, 2, b"world");
        s.push("p-xo", false, 1, b"other pane");
        assert_eq!(s.tail("p-w1"), b"hello world");
        assert_eq!(s.tail("p-xo"), b"other pane");
        assert_eq!(s.tail("p-none"), b"");
    }

    #[test]
    fn a_snapshot_clears_the_pane_tail_before_writing() {
        let s = PaneScreens::new();
        s.push("p-w1", false, 1, b"stale output that should be replaced");
        s.push("p-w1", true, 2, b"FRESH SCREEN");
        assert_eq!(s.tail("p-w1"), b"FRESH SCREEN");
    }

    #[test]
    fn the_tail_is_bounded() {
        let s = PaneScreens::new();
        let big = vec![b'x'; TAIL_CAP + 5000];
        s.push("p-w1", false, 1, &big);
        assert_eq!(s.tail("p-w1").len(), TAIL_CAP, "tail capped");
        // The newest bytes are kept: append a marker and confirm it survives at the end.
        s.push("p-w1", false, 2, b"END");
        let t = s.tail("p-w1");
        assert_eq!(&t[t.len() - 3..], b"END");
        assert_eq!(t.len(), TAIL_CAP, "still capped after append");
    }

    #[tokio::test]
    async fn a_subscriber_receives_pushed_chunks() {
        let s = PaneScreens::new();
        let mut rx = s.subscribe("p-w1");
        s.push("p-w1", false, 7, b"live bytes");
        let chunk = rx.recv().await.expect("chunk");
        assert_eq!(chunk.pane_id, "p-w1");
        assert!(!chunk.is_snapshot);
        assert_eq!(chunk.seq, 7);
        assert_eq!(&*chunk.bytes, b"live bytes");
    }

    #[tokio::test]
    async fn a_snapshot_chunk_is_flagged_for_the_viewer() {
        let s = PaneScreens::new();
        let mut rx = s.subscribe("p-w1");
        s.push("p-w1", true, 1, b"SCREEN");
        let chunk = rx.recv().await.expect("chunk");
        assert!(chunk.is_snapshot, "viewer clears before writing a snapshot");
    }
    #[tokio::test]
    async fn a_subscriber_receives_only_its_own_panes_bytes() {
        // The wall-scale fix, behaviourally: with per-pane channels a viewer on p-w1 must
        // NOT see p-xo's output at all (previously every socket saw every pane and filtered,
        // so p-xo's traffic counted against p-w1's backlog and could Lag its tile).
        let s = PaneScreens::new();
        let mut rx_w1 = s.subscribe("p-w1");
        let mut rx_xo = s.subscribe("p-xo");
        s.push("p-xo", false, 1, b"XO output");
        s.push("p-w1", false, 1, b"W1 output");
        // p-w1's receiver gets W1 first and only — never XO.
        let c = rx_w1.recv().await.expect("w1 chunk");
        assert_eq!(c.pane_id, "p-w1");
        assert_eq!(&*c.bytes, b"W1 output");
        assert!(rx_w1.try_recv().is_err(), "p-w1 must not receive p-xo's bytes");
        // p-xo's receiver got exactly its own one chunk.
        let x = rx_xo.recv().await.expect("xo chunk");
        assert_eq!(x.pane_id, "p-xo");
        assert_eq!(&*x.bytes, b"XO output");
    }
}
