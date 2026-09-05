//! A bounded, per-ship tail of recent worker activity + bus/traffic events for the
//! drill-in feed (S6 Stage 2a). CONSOLE-ONLY telemetry — no wire change: the frozen
//! `flag-wire v1` set already carries `out` (per-pane output) and `bus` events; the
//! adapter already decodes them; `run_ship` merely used to drop both. This retains a
//! bounded tail of each so the drill-in can render a live per-worker activity log and a
//! traffic log without embedding a full terminal renderer.
//!
//! The `out` bytes are raw pane output (may carry ANSI). We distil them into clean
//! single lines (strip escape sequences + control bytes, drop blanks) — good enough for a
//! human-readable activity tail, deliberately NOT a terminal emulator (§ testing-cost:
//! the cheapest sufficient rendering). Bus events are structured JSON, retained verbatim
//! (untrusted data — the browser formats them defensively).

use std::collections::VecDeque;

use serde::Serialize;
use serde_json::{json, Value};

/// Cap on retained activity lines per ship (newest kept, oldest evicted).
const ACTIVITY_CAP: usize = 400;
/// Cap on retained bus events per ship.
const BUS_CAP: usize = 120;

/// One distilled line of worker activity from a flag-wire `out` chunk.
#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct ActivityLine {
    /// The pane's display label if known (e.g. `crew-1`), else its pane id.
    pub pane: String,
    /// The flag-wire `out` seq for the pane the line came from (display/debug only).
    pub seq: u64,
    /// A local monotonic id across all panes — the stable feed ordering key.
    pub n: u64,
    /// The cleaned line text (ANSI + control bytes stripped, trimmed, non-empty).
    pub text: String,
}

/// A bounded per-ship activity + bus tail.
#[derive(Default)]
pub struct ActivityLog {
    lines: VecDeque<ActivityLine>,
    bus: VecDeque<Value>,
    next_n: u64,
}

impl ActivityLog {
    /// Fold one decoded `out` chunk for `pane`: split into lines, clean each, retain the
    /// non-empty ones (capped tail). `pane` is the display label (caller resolves it from
    /// the roster; falls back to the pane id).
    pub fn push_out(&mut self, pane: &str, seq: u64, bytes: &[u8]) {
        let text = String::from_utf8_lossy(bytes);
        for raw in text.split(['\n', '\r']) {
            let clean = strip_ansi(raw);
            let clean = clean.trim();
            if clean.is_empty() {
                continue;
            }
            // Suppress a line identical to the pane's immediately-preceding one — a real
            // pty redraws its status line / spinner constantly, which would otherwise flood
            // the tail with duplicates. (Distinct or interleaved lines are unaffected.)
            if let Some(last) = self.lines.back() {
                if last.pane == pane && last.text == clean {
                    continue;
                }
            }
            let n = self.next_n;
            self.next_n += 1;
            self.lines.push_back(ActivityLine {
                pane: pane.to_string(),
                seq,
                n,
                text: clean.to_string(),
            });
            while self.lines.len() > ACTIVITY_CAP {
                self.lines.pop_front();
            }
        }
    }

    /// Fold one bus event (retained verbatim; the browser formats it defensively).
    pub fn push_bus(&mut self, ev: Value) {
        self.bus.push_back(ev);
        while self.bus.len() > BUS_CAP {
            self.bus.pop_front();
        }
    }

    /// The most-recent `limit` activity lines, oldest→newest (feed order).
    pub fn recent_activity(&self, limit: usize) -> Vec<Value> {
        let start = self.lines.len().saturating_sub(limit);
        self.lines
            .iter()
            .skip(start)
            .map(|l| serde_json::to_value(l).unwrap_or_else(|_| json!({})))
            .collect()
    }

    /// The most-recent `limit` bus events, oldest→newest.
    pub fn recent_bus(&self, limit: usize) -> Vec<Value> {
        let start = self.bus.len().saturating_sub(limit);
        self.bus.iter().skip(start).cloned().collect()
    }

    /// Total activity lines retained (for the drill-in's count badge / tests).
    pub fn activity_len(&self) -> usize {
        self.lines.len()
    }

    /// Total bus events retained.
    pub fn bus_len(&self) -> usize {
        self.bus.len()
    }
}

/// Strip ANSI/CSI escape sequences and remaining non-printable control chars, leaving a
/// clean single line. A conservative allocation-light pass — not a terminal emulator.
fn strip_ansi(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut chars = s.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            // ESC — drop a CSI (`ESC [ … <final 0x40..=0x7e>`) or a 2-char escape.
            match chars.peek() {
                Some('[') => {
                    chars.next();
                    while let Some(&nc) = chars.peek() {
                        chars.next();
                        if ('\x40'..='\x7e').contains(&nc) {
                            break;
                        }
                    }
                }
                Some(_) => {
                    chars.next();
                }
                None => {}
            }
            continue;
        }
        // Keep printable characters (incl. non-ASCII); drop control bytes like \t handling
        // is folded to a space so words don't run together.
        if c == '\t' {
            out.push(' ');
        } else if !c.is_control() {
            out.push(c);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn push_out_splits_lines_strips_ansi_and_drops_blanks() {
        let mut log = ActivityLog::default();
        // Two real lines wrapped in colour codes, a blank line, and a bare CR split.
        log.push_out(
            "crew-1",
            7,
            b"\x1b[32mbuilding release\x1b[0m\n\n   \r\x1b[1mtests: 82 pass\x1b[22m\n",
        );
        let lines = log.recent_activity(10);
        assert_eq!(lines.len(), 2, "blank + whitespace-only lines dropped");
        assert_eq!(lines[0]["text"], "building release", "ANSI stripped");
        assert_eq!(lines[1]["text"], "tests: 82 pass");
        assert_eq!(lines[0]["pane"], "crew-1");
        assert_eq!(lines[0]["seq"], 7);
        // Monotonic n orders the feed even across panes.
        assert_eq!(lines[0]["n"], 0);
        assert_eq!(lines[1]["n"], 1);
    }

    #[test]
    fn strip_ansi_folds_tabs_and_drops_control_bytes() {
        // Tab → single space; BEL (and other control bytes) dropped.
        assert_eq!(strip_ansi("a\tb\x07c"), "a bc");
        // A clear-line CSI + a colour CSI are both removed.
        assert_eq!(strip_ansi("\x1b[2K\x1b[31mred\x1b[0m"), "red");
        assert_eq!(strip_ansi("plain"), "plain");
    }

    #[test]
    fn activity_ring_caps_at_the_bound_keeping_newest() {
        let mut log = ActivityLog::default();
        for i in 0..(ACTIVITY_CAP + 50) {
            log.push_out("p", 1, format!("line {i}\n").as_bytes());
        }
        assert_eq!(log.activity_len(), ACTIVITY_CAP, "capped");
        let all = log.recent_activity(ACTIVITY_CAP);
        // Oldest 50 evicted → the first retained line is #50.
        assert_eq!(all.first().unwrap()["text"], "line 50");
        assert_eq!(
            all.last().unwrap()["text"],
            format!("line {}", ACTIVITY_CAP + 49)
        );
    }

    #[test]
    fn bus_ring_caps_and_returns_recent_in_order() {
        let mut log = ActivityLog::default();
        for i in 0..(BUS_CAP + 10) {
            log.push_bus(json!({ "id": i, "kind": "heads_up" }));
        }
        assert_eq!(log.bus_len(), BUS_CAP, "bus capped");
        let recent = log.recent_bus(5);
        assert_eq!(recent.len(), 5);
        // Newest five, oldest→newest.
        assert_eq!(recent[0]["id"], BUS_CAP + 10 - 5);
        assert_eq!(recent[4]["id"], BUS_CAP + 10 - 1);
    }

    #[test]
    fn consecutive_identical_lines_are_suppressed_per_pane() {
        let mut log = ActivityLog::default();
        // A pane redrawing the same status line thrice → one entry.
        log.push_out("crew-1", 1, b"working...\n");
        log.push_out("crew-1", 2, b"working...\n");
        log.push_out("crew-1", 3, b"working...\n");
        assert_eq!(log.activity_len(), 1, "consecutive duplicates collapsed");
        // A different line, then the same text again → kept (not immediately consecutive).
        log.push_out("crew-1", 4, b"done\n");
        log.push_out("crew-1", 5, b"working...\n");
        assert_eq!(log.activity_len(), 3);
        // The same text from a DIFFERENT pane is NOT suppressed.
        log.push_out("crew-2", 6, b"working...\n");
        let rows = log.recent_activity(10);
        assert_eq!(rows.len(), 4);
        assert_eq!(rows[3]["pane"], "crew-2");
        assert_eq!(rows[3]["text"], "working...");
    }

    #[test]
    fn recent_activity_limit_returns_the_tail() {
        let mut log = ActivityLog::default();
        for i in 0..10 {
            log.push_out("p", 1, format!("l{i}\n").as_bytes());
        }
        let tail = log.recent_activity(3);
        assert_eq!(tail.len(), 3);
        assert_eq!(tail[0]["text"], "l7");
        assert_eq!(tail[2]["text"], "l9");
    }
}
