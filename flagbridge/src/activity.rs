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

use std::collections::{HashMap, VecDeque};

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
    /// Per-pane carry buffer for a HEADLESS pane's NDJSON `out`: an event can straddle two
    /// `out` chunks, so bytes are accumulated here and only COMPLETE lines are parsed (mirrors
    /// the bridge's per-pane streaming decoder). Keyed by the pane's display label.
    ndj: HashMap<String, String>,
    /// Per-PTY-pane virtual screen for the cursor-aware derivation (the controller/XO's
    /// fullscreen-TUI redraws). Headless panes use `ndj` above; a PTY pane's cursor-
    /// addressed redraws are folded here so an in-place spinner repaint does not append a
    /// feed line per frame. Keyed by the pane's display label.
    pty: HashMap<String, PtyScreen>,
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

    /// Fold one decoded `out` chunk for a HEADLESS (stream-json) pane. Its `out` is NDJSON
    /// events, not terminal bytes — so `push_out`'s line-split-and-strip would store the raw
    /// `{"type":"result",...}` blob as an activity line (S14, the operator's bug). This parses
    /// each COMPLETE event and stores the readable projection instead (ndjEventToLines /
    /// render_transcript semantics): a `result` -> a compact "turn done · $cost · Ntok" line,
    /// assistant text -> its text, tool_use -> a one-line label, init -> a short banner. Events
    /// with no readable form (partials, rate-limit, unknown) are skipped, never dumped raw.
    pub fn push_headless_out(&mut self, pane: &str, seq: u64, bytes: &[u8]) {
        let chunk = String::from_utf8_lossy(bytes);
        let mut ready: Vec<String> = Vec::new();
        {
            let buf = self.ndj.entry(pane.to_string()).or_default();
            buf.push_str(&chunk);
            while let Some(idx) = buf.find('\n') {
                let line = buf[..idx].trim().to_string();
                buf.replace_range(..=idx, "");
                if !line.is_empty() {
                    ready.push(line);
                }
            }
            // Guard the carry buffer against an event so large (or a stream with no newline) that
            // it would grow without bound; a real event line is well under this.
            if buf.len() > 64 * 1024 {
                buf.clear();
            }
        }
        for line in ready {
            let Ok(v) = serde_json::from_str::<Value>(&line) else {
                continue; // not valid JSON (a partial frame we could not reassemble) — skip
            };
            for text in headless_event_to_lines(&nostromo_headless::parse_event(&v)) {
                self.push_clean(pane, seq, &text);
            }
        }
    }

    /// Fold one decoded `out` chunk for a PTY/controller pane (`headless == false`).
    ///
    /// A PTY pane's `out` is not newline-delimited content — it is a fullscreen-TUI byte
    /// stream that redraws a fixed region in place (Claude Code's "working" spinner reprints
    /// its status line + cycles a glyph many times a second via cursor-up + carriage-return),
    /// and sets the window title with OSC `ESC ] 0 ; ... BEL`. The plain `push_out` split
    /// (`split(['\n','\r'])` + a CSI-only strip) turned every redraw frame into a NEW feed
    /// line and leaked the OSC title text ("0;... Example documentation website") — captured
    /// on the live controller (137 spinner reprints + 24 title-sets in one 25 s window ->
    /// 245 flood lines + 24 OSC leaks). This routes such panes through a small cursor-aware
    /// virtual screen so: (a) OSC/DCS are fully consumed and dropped; (b) an in-place redraw
    /// overwrites rather than appends — a line reaches the feed only when it SCROLLS off the
    /// bounded screen, so a spinning-but-not-progressing controller adds nothing; (c) a
    /// partial escape or UTF-8 sequence split across chunk boundaries is carried, not leaked.
    pub fn push_out_pty(&mut self, pane: &str, seq: u64, bytes: &[u8]) {
        let emitted = self.pty.entry(pane.to_string()).or_default().feed(bytes);
        for clean in emitted {
            self.push_clean(pane, seq, &clean);
        }
    }

    /// Store one already-clean line with the same dedup + ring discipline `push_out` uses. A
    /// separate helper (not a `push_out` edit) so the PTY path stays owned by its own function.
    fn push_clean(&mut self, pane: &str, seq: u64, text: &str) {
        let clean = text.trim();
        if clean.is_empty() {
            return;
        }
        if let Some(last) = self.lines.back() {
            if last.pane == pane && last.text == clean {
                return;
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
/// Project one parsed headless event to zero or more readable activity lines. Mirrors the
/// bridge's `ndjEventToLines` / the headless crate's `render_transcript`, minus ANSI colour
/// (the activity tail is plain text). The `result` line is the operator's requested compact
/// shape: `turn done · $cost · Ntok` (or `turn FAILED …`), NOT the raw event object.
fn headless_event_to_lines(ev: &nostromo_headless::HeadlessEvent) -> Vec<String> {
    use nostromo_headless::HeadlessEvent as E;
    match ev {
        E::Init {
            session_id, model, ..
        } => {
            let sid: String = session_id.chars().take(12).collect();
            let model = if model.is_empty() {
                "?"
            } else {
                model.as_str()
            };
            vec![format!("[init] session={sid} model={model}")]
        }
        E::Assistant {
            text, tool_uses, ..
        } => {
            let mut out = Vec::new();
            let t = text.trim();
            if !t.is_empty() {
                out.push(format!("\u{25b8} {t}"));
            }
            for tn in tool_uses {
                out.push(format!("\u{2699} {tn}"));
            }
            out
        }
        E::User { .. } => vec!["\u{21b3} tool_result".to_string()],
        E::Result {
            is_error,
            cost_usd,
            raw,
            ..
        } => {
            // Tokens the turn touched, summed from the result event's `usage` (each field
            // optional; a turn that reports none reads as "0 tok" rather than lying).
            let toks = raw
                .get("usage")
                .map(|u| {
                    [
                        "input_tokens",
                        "output_tokens",
                        "cache_read_input_tokens",
                        "cache_creation_input_tokens",
                    ]
                    .iter()
                    .filter_map(|k| u.get(*k).and_then(Value::as_u64))
                    .sum::<u64>()
                })
                .unwrap_or(0);
            let head = if *is_error {
                "turn FAILED"
            } else {
                "turn done"
            };
            vec![format!("{head} \u{b7} ${cost_usd:.4} \u{b7} {toks} tok")]
        }
        // Partial deltas, rate-limit/usage events and unknown types are transcript noise — the
        // bridge skips them too. Never dumped raw.
        E::Delta { .. } | E::RateLimit { .. } | E::Other { .. } => Vec::new(),
    }
}

/// Rows retained in a PTY pane's virtual screen. A bound only — completed lines are emitted
/// as the cursor advances past them (not on scroll-off), so already-emitted rows below the
/// live region are dropped from the front once the buffer exceeds this. Generously larger
/// than any spinner/input-box region.
const PTY_SCREEN_ROWS: usize = 256;

/// A bounded, cursor-aware virtual screen that distils a PTY pane's cursor-addressed
/// output into feed lines. Deliberately NOT a full terminal — just enough of a cursor
/// model (relative moves, CR/LF, erase-line, OSC/DCS drop, partial-sequence carry) that an
/// in-place redraw overwrites instead of appending, and a title-set never leaks as text.
#[derive(Default)]
struct PtyScreen {
    /// A partial escape or UTF-8 sequence at the end of a chunk, prepended to the next.
    carry: Vec<u8>,
    /// The virtual screen; row 0 is the top. Bounded to `PTY_SCREEN_ROWS`.
    rows: Vec<Vec<char>>,
    cur_row: usize,
    cur_col: usize,
    /// The highest row the cursor has reached. A newline that advances the cursor PAST this
    /// (to fresh ground) completes a real line and emits it; a newline that stays at or below
    /// it is part of an in-place redraw (a spinner returns to its rows via cursor-up, so they
    /// never reach a new max) and emits nothing — the wall-scale collapse of c8cad2e.
    max_row: usize,
    /// The last line emitted to the feed, so an unchanged row committed twice does not
    /// duplicate (the ring dedups too; this is the screen's own consecutive guard).
    last_emitted: Option<String>,
}

/// First decimal parameter of a CSI param slice (e.g. `b"7"` from `ESC[7A`).
fn csi_first_num(params: &[u8]) -> Option<usize> {
    let mut n: Option<usize> = None;
    for &b in params {
        if b.is_ascii_digit() {
            n = Some(n.unwrap_or(0) * 10 + (b - b'0') as usize);
        } else {
            break;
        }
    }
    n
}

/// The `;`-separated decimal parameters of a CSI param slice (for `ESC[r;cH`).
fn csi_nums(params: &[u8]) -> Vec<usize> {
    params
        .split(|&b| b == b';')
        .map(|p| {
            p.iter()
                .take_while(|b| b.is_ascii_digit())
                .fold(0usize, |acc, &b| acc * 10 + (b - b'0') as usize)
        })
        .collect()
}

/// Byte-length of a UTF-8 sequence from its lead byte.
fn utf8_len(lead: u8) -> usize {
    if lead < 0x80 {
        1
    } else if lead >= 0xf0 {
        4
    } else if lead >= 0xe0 {
        3
    } else {
        2
    }
}

impl PtyScreen {
    fn ensure_row(&mut self, r: usize) {
        while self.rows.len() <= r {
            self.rows.push(Vec::new());
        }
    }

    /// Push `ch` at the cursor (overwrite in place, or extend the row with spaces to reach
    /// the column), then advance the column — a real terminal's overwrite semantics.
    fn put(&mut self, ch: char) {
        let r = self.cur_row;
        self.ensure_row(r);
        let row = &mut self.rows[r];
        if self.cur_col < row.len() {
            row[self.cur_col] = ch;
        } else {
            while row.len() < self.cur_col {
                row.push(' ');
            }
            row.push(ch);
        }
        self.cur_col += 1;
    }

    /// Emit ONE completed row (trimmed, non-empty, consecutive-deduped). Called when a
    /// newline advances the cursor past this row to fresh ground — the line is finished —
    /// so real output populates the feed promptly, while an in-place spinner redraw (which
    /// never reaches a new max row) commits nothing.
    fn commit(&mut self, idx: usize, out: &mut Vec<String>) {
        let Some(row) = self.rows.get(idx) else {
            return;
        };
        let text: String = row.iter().collect();
        let t = text.trim();
        if t.is_empty() {
            return;
        }
        if self.last_emitted.as_deref() != Some(t) {
            self.last_emitted = Some(t.to_string());
            out.push(t.to_string());
        }
    }

    /// Bound the buffer: rows below the live region are already committed, so drop the
    /// oldest and shift the cursor/max indices down with them.
    fn trim(&mut self) {
        while self.rows.len() > PTY_SCREEN_ROWS {
            self.rows.remove(0);
            self.cur_row = self.cur_row.saturating_sub(1);
            self.max_row = self.max_row.saturating_sub(1);
        }
    }

    /// Fold one chunk of PTY bytes, returning the completed lines (feed order).
    fn feed(&mut self, bytes: &[u8]) -> Vec<String> {
        let mut out = Vec::new();
        let mut buf = std::mem::take(&mut self.carry);
        buf.extend_from_slice(bytes);
        let n = buf.len();
        let mut i = 0;
        while i < n {
            let b = buf[i];
            if b == 0x1b {
                if i + 1 >= n {
                    self.carry = buf[i..].to_vec();
                    return out;
                }
                match buf[i + 1] {
                    b'[' => {
                        // CSI: params then a final byte 0x40..=0x7e.
                        let mut j = i + 2;
                        while j < n && !(0x40..=0x7e).contains(&buf[j]) {
                            j += 1;
                        }
                        if j >= n {
                            self.carry = buf[i..].to_vec();
                            return out;
                        }
                        let final_b = buf[j];
                        let params = &buf[i + 2..j];
                        let num = csi_first_num(params);
                        match final_b {
                            b'A' => self.cur_row = self.cur_row.saturating_sub(num.unwrap_or(1)),
                            b'B' => {
                                self.cur_row += num.unwrap_or(1);
                                self.ensure_row(self.cur_row);
                                if self.cur_row > self.max_row {
                                    self.max_row = self.cur_row;
                                }
                                self.trim();
                            }
                            b'C' => self.cur_col += num.unwrap_or(1),
                            b'D' => self.cur_col = self.cur_col.saturating_sub(num.unwrap_or(1)),
                            b'G' => self.cur_col = num.unwrap_or(1).saturating_sub(1),
                            b'H' | b'f' => {
                                let nums = csi_nums(params);
                                self.cur_row = nums.first().copied().unwrap_or(1).saturating_sub(1);
                                self.cur_col = nums.get(1).copied().unwrap_or(1).saturating_sub(1);
                                self.ensure_row(self.cur_row);
                                if self.cur_row > self.max_row {
                                    self.max_row = self.cur_row;
                                }
                                self.trim();
                            }
                            b'K' => {
                                self.ensure_row(self.cur_row);
                                let col = self.cur_col;
                                let row = &mut self.rows[self.cur_row];
                                match num.unwrap_or(0) {
                                    0 => row.truncate(col),
                                    1 => {
                                        for c in row.iter_mut().take(col) {
                                            *c = ' ';
                                        }
                                    }
                                    _ => row.clear(),
                                }
                            }
                            b'J' => {
                                if num.unwrap_or(0) == 2 {
                                    self.rows.clear();
                                    self.cur_row = 0;
                                    self.cur_col = 0;
                                    self.max_row = 0;
                                }
                            }
                            _ => {}
                        }
                        i = j + 1;
                        continue;
                    }
                    b']' | b'P' => {
                        // OSC / DCS: consume through BEL (0x07) or ST (ESC \\). Dropped whole.
                        let mut j = i + 2;
                        while j < n
                            && buf[j] != 0x07
                            && !(buf[j] == 0x1b && j + 1 < n && buf[j + 1] == b'\\')
                        {
                            j += 1;
                        }
                        if j >= n {
                            self.carry = buf[i..].to_vec();
                            return out;
                        }
                        i = j + if buf[j] == 0x1b { 2 } else { 1 };
                        continue;
                    }
                    _ => {
                        // A 2-char escape (e.g. ESC =). Dropped.
                        i += 2;
                        continue;
                    }
                }
            }
            match b {
                0x0d => {
                    self.cur_col = 0;
                    i += 1;
                }
                0x0a => {
                    let old = self.cur_row;
                    self.cur_row += 1;
                    self.ensure_row(self.cur_row);
                    // A newline reaching FRESH ground (a new max row) finished the line we
                    // just left — emit it. A newline that stays within an already-drawn
                    // region (a spinner's cursor-up redraw never reaches a new max) does not.
                    if self.cur_row > self.max_row {
                        self.max_row = self.cur_row;
                        self.commit(old, &mut out);
                    }
                    self.trim();
                    self.cur_col = 0;
                    i += 1;
                }
                0x09 => {
                    self.put(' ');
                    i += 1;
                }
                _ if b < 0x20 || b == 0x7f => {
                    i += 1;
                }
                _ => {
                    let len = utf8_len(b);
                    if i + len > n {
                        self.carry = buf[i..].to_vec();
                        return out;
                    }
                    let ch = std::str::from_utf8(&buf[i..i + len])
                        .ok()
                        .and_then(|s| s.chars().next())
                        .unwrap_or('\u{fffd}');
                    self.put(ch);
                    i += len;
                }
            }
        }
        out
    }
}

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
    fn s14_a_real_headless_result_event_becomes_a_compact_line_not_raw_json() {
        // A REAL captured Claude Code stream-json `result` event, as the operator saw it in
        // Image #54: `type` is NOT the first key, and it carries duration/usage/modelUsage.
        let result_event = concat!(
            r#"{"duration_api_ms":8123,"stop_reason":"end_turn","type":"result","subtype":"success","#,
            r#""is_error":false,"num_turns":4,"session_id":"abc123def456ghi","total_cost_usd":0.0187,"#,
            r#""result":"FLAGXO OK","usage":{"input_tokens":1200,"output_tokens":340,"cache_read_input_tokens":8800},"#,
            r#""modelUsage":{"claude-opus-4":{"inputTokens":1200}}}"#,
            "\n",
        );

        // RED — the PTY path (`push_out`) stores the event VERBATIM as an activity line: the raw
        // JSON blob the operator photographed. This documents the bug this change fixes.
        let mut pty = ActivityLog::default();
        pty.push_out("crew-1", 1, result_event.as_bytes());
        let raw_rows = pty.recent_activity(10);
        assert_eq!(
            raw_rows.len(),
            1,
            "the PTY path keeps the whole event as one line"
        );
        let raw_text = raw_rows[0]["text"].as_str().unwrap();
        assert!(
            raw_text.contains(r#""type":"result""#) && raw_text.contains("total_cost_usd"),
            "RED: through push_out the feed shows the RAW JSON blob: {raw_text}"
        );

        // GREEN — the HEADLESS path projects it to the operator's compact line.
        let mut hl = ActivityLog::default();
        hl.push_headless_out("crew-1", 1, result_event.as_bytes());
        let rows = hl.recent_activity(10);
        assert_eq!(rows.len(), 1, "one readable line, not the raw object");
        let text = rows[0]["text"].as_str().unwrap();
        assert!(
            !text.contains('{') && !text.contains("total_cost_usd"),
            "GREEN: no raw JSON survives to the feed: {text}"
        );
        assert!(
            text.starts_with("turn done"),
            "compact 'turn done' head: {text}"
        );
        assert!(text.contains("$0.0187"), "carries the cost: {text}");
        // 1200 + 340 + 8800 = 10340 tokens summed from usage
        assert!(text.contains("10340 tok"), "sums usage tokens: {text}");
    }

    #[test]
    fn s14_assistant_tool_and_init_events_project_to_readable_lines() {
        let mut log = ActivityLog::default();
        let stream = concat!(
            r#"{"type":"system","subtype":"init","session_id":"sess987654321zzz","model":"claude-opus-4"}"#,
            "\n",
            r#"{"type":"assistant","message":{"content":[{"type":"text","text":"Rebasing onto main"},{"type":"tool_use","name":"Bash"}]}}"#,
            "\n",
            r#"{"type":"user","message":{"content":[{"type":"tool_result"}]}}"#,
            "\n",
            r#"{"type":"stream_event","event":{"delta":{"text":"partial"}}}"#,
            "\n",
        );
        log.push_headless_out("crew-2", 7, stream.as_bytes());
        let rows: Vec<String> = log
            .recent_activity(20)
            .into_iter()
            .map(|r| r["text"].as_str().unwrap().to_string())
            .collect();
        // init banner, assistant text, tool label, tool_result — the stream_event is skipped, and
        // no line is raw JSON.
        assert!(
            rows.iter()
                .any(|t| t.starts_with("[init] session=sess98765432 ")
                    && t.contains("model=claude-opus-4")),
            "init banner: {rows:?}"
        );
        assert!(
            rows.iter().any(|t| t.contains("Rebasing onto main")),
            "assistant text: {rows:?}"
        );
        assert!(
            rows.iter().any(|t| t.contains("Bash")),
            "tool label: {rows:?}"
        );
        assert!(
            rows.iter().any(|t| t.contains("tool_result")),
            "tool_result: {rows:?}"
        );
        assert!(
            rows.iter().all(|t| !t.contains(r#""type":"#)),
            "no raw JSON in any line: {rows:?}"
        );
        assert_eq!(
            rows.len(),
            4,
            "the stream_event partial is skipped, not dumped: {rows:?}"
        );
    }

    #[test]
    fn s14_a_headless_event_split_across_two_chunks_is_reassembled() {
        // The `result` event arrives in TWO `out` chunks (straddles the boundary). The carry
        // buffer must reassemble it into one readable line, not drop it or emit two raw halves.
        let mut log = ActivityLog::default();
        let a = r#"{"type":"result","is_error":false,"total_cost_usd":0.5,"usage":{"inpu"#;
        let b = concat!(r#"t_tokens":10,"output_tokens":5}}"#, "\n");
        log.push_headless_out("crew-3", 1, a.as_bytes());
        assert_eq!(
            log.activity_len(),
            0,
            "no line until the event line is complete"
        );
        log.push_headless_out("crew-3", 2, b.as_bytes());
        let rows = log.recent_activity(10);
        assert_eq!(rows.len(), 1, "one line once reassembled: {rows:?}");
        let text = rows[0]["text"].as_str().unwrap();
        assert!(
            text.starts_with("turn done") && text.contains("$0.5000") && text.contains("15 tok"),
            "reassembled compact line: {text}"
        );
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
    const CAP: &[u8] = include_bytes!("../tests/fixtures/controller_pty_capture.bin");

    #[test]
    fn pty_derivation_collapses_the_spinner_and_strips_osc_over_a_synthetic_redraw() {
        // NON-VACUITY: the fixture really is a live controller spinner storm with OSC title-sets.
        let raw = String::from_utf8_lossy(CAP);
        assert!(
            raw.matches("thinking with xhigh effort").count() > 50,
            "fixture must be a synthetic spinner storm"
        );
        assert!(
            CAP.windows(4).filter(|w| *w == b"\x1b]0;").count() > 5,
            "fixture must carry OSC title-sets"
        );
        assert!(
            raw.contains("Example documentation website"),
            "fixture must contain the leaking title text"
        );

        // RED behaviour, proven on the real bytes: the plain derivation FLOODS + LEAKS OSC.
        let mut old = ActivityLog::default();
        old.push_out("ctl", 1, CAP);
        let old_lines = old.recent_activity(100_000);
        let old_osc = old_lines
            .iter()
            .filter(|l| l["text"].as_str().unwrap_or("").contains("Example"))
            .count();
        assert!(
            old_lines.len() > 100,
            "the old derivation floods (got {} lines)",
            old_lines.len()
        );
        assert!(
            old_osc > 0,
            "the old derivation leaks OSC title text (got {old_osc})"
        );

        // GREEN: the cursor-aware PTY derivation neither floods nor leaks.
        let mut new = ActivityLog::default();
        new.push_out_pty("ctl", 1, CAP);
        let new_lines = new.recent_activity(100_000);
        let new_osc = new_lines
            .iter()
            .filter(|l| l["text"].as_str().unwrap_or("").contains("Example"))
            .count();
        let new_think = new_lines
            .iter()
            .filter(|l| {
                l["text"]
                    .as_str()
                    .unwrap_or("")
                    .contains("thinking with xhigh effort")
            })
            .count();
        assert_eq!(new_osc, 0, "pty derivation must not leak OSC title text");
        assert!(
            new_lines.len() < 20,
            "pty derivation must not flood the feed (got {} lines)",
            new_lines.len()
        );
        assert!(
            new_think <= 1,
            "the in-place spinner must not flood (got {new_think} thinking lines)"
        );
    }

    #[test]
    fn pty_derivation_emits_real_progress_overwrites_on_cr_and_carries_split_escapes() {
        // Real net-advancing content scrolls off and IS emitted (not vacuously empty).
        let mut log = ActivityLog::default();
        let mut real = Vec::new();
        for i in 0..60 {
            real.extend_from_slice(format!("progress line {i}\n").as_bytes());
        }
        log.push_out_pty("ctl", 1, &real);
        let lines = log.recent_activity(100_000);
        assert!(
            lines.len() >= 10,
            "real content must emit (got {})",
            lines.len()
        );
        assert_eq!(lines[0]["text"], "progress line 0");

        // CR + erase-line (the real spinner idiom) overwrites to the FINAL content.
        let mut log2 = ActivityLog::default();
        let mut b = b"downloading 10%\r\x1b[Kdownloading 99%\r\x1b[Kdone\n".to_vec();
        for _ in 0..60 {
            b.extend_from_slice(b"x\n");
        }
        log2.push_out_pty("ctl", 1, &b);
        assert_eq!(log2.recent_activity(100_000)[0]["text"], "done");

        // A partial escape split ACROSS chunk boundaries must not leak its tail as text.
        let mut log3 = ActivityLog::default();
        log3.push_out_pty("ctl", 1, b"hello\x1b[3"); // chunk ends mid-CSI
        log3.push_out_pty("ctl", 2, b"1mWORLD\n"); // the next chunk completes it
        for _ in 0..60 {
            log3.push_out_pty("ctl", 3, b"z\n");
        }
        let l3 = log3.recent_activity(100_000);
        assert!(
            l3.iter()
                .all(|l| !l["text"].as_str().unwrap().contains("1m")),
            "a split CSI must not leak '1m' as text"
        );
        assert!(
            l3.iter().any(|l| l["text"] == "helloWORLD"),
            "the split-escape line must reassemble to 'helloWORLD'"
        );
    }
}
