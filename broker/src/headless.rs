//! Broker-side headless glue (S8.1 seam).
//!
//! The headless `claude` driver + its pure NDJSON event parsing, turn-state
//! derivation, and transcript rendering now live in the standalone
//! `nostromo-headless` crate, shared byte-for-byte with the console's Flag XO
//! headless driver (w4). This module keeps only the broker-specific adapters
//! that read a broker `PaneState`'s NDJSON ring, plus re-exports so
//! `crate::headless::*` resolves unchanged for existing consumers (main.rs,
//! mcp.rs, routes.rs).

// `parse_event` stays crate-private to `nostromo-headless` (broker consumes only
// the derived views + the session type); re-exporting it here would be an unused
// import in this bin crate.
pub use nostromo_headless::{
    headless_effort, headless_model, headless_state, render_transcript, HeadlessEvent,
    HeadlessSession,
};

/// C2b: build the read_screen transcript for a headless pane — gather the raw
/// NDJSON the term shipped (`ring_raw`), split into lines, and render. The ring
/// is bounded, so this is the recent transcript (like screen scrollback).
pub async fn transcript_from_pane(pane: &std::sync::Arc<crate::registry::PaneState>) -> String {
    let joined: Vec<u8> = {
        let ring = pane.ring_raw.lock().await;
        ring.iter().flat_map(|b| b.as_ref().iter().copied()).collect()
    };
    let text = String::from_utf8_lossy(&joined);
    let lines: Vec<&str> = text.split('\n').collect();
    render_transcript(&lines)
}

/// The MODEL a headless pane is running, read from the same NDJSON ring as
/// [`headless_state_from_pane`]. `None` until the session has emitted its first
/// `system/init`.
pub async fn headless_model_from_pane(
    pane: &std::sync::Arc<crate::registry::PaneState>,
) -> Option<String> {
    let joined: Vec<u8> = {
        let ring = pane.ring_raw.lock().await;
        ring.iter().flat_map(|b| b.as_ref().iter().copied()).collect()
    };
    let text = String::from_utf8_lossy(&joined);
    let lines: Vec<&str> = text.split('\n').collect();
    headless_model(&lines)
}

/// The EFFORT a headless pane last reported (its newest `/effort` result — the
/// opening `/effort current` turn reports the launch level). `None` until one
/// has completed.
pub async fn headless_effort_from_pane(
    pane: &std::sync::Arc<crate::registry::PaneState>,
) -> Option<String> {
    let joined: Vec<u8> = {
        let ring = pane.ring_raw.lock().await;
        ring.iter().flat_map(|b| b.as_ref().iter().copied()).collect()
    };
    let text = String::from_utf8_lossy(&joined);
    let lines: Vec<&str> = text.split('\n').collect();
    headless_effort(&lines)
}

/// C-T: the [`headless_state`] of a pane, read from the NDJSON ring the term
/// ships (mirrors [`transcript_from_pane`]'s ring read). Call only for a pane
/// whose `headless` flag is set.
pub async fn headless_state_from_pane(
    pane: &std::sync::Arc<crate::registry::PaneState>,
) -> String {
    let joined: Vec<u8> = {
        let ring = pane.ring_raw.lock().await;
        ring.iter().flat_map(|b| b.as_ref().iter().copied()).collect()
    };
    let text = String::from_utf8_lossy(&joined);
    let lines: Vec<&str> = text.split('\n').collect();
    headless_state(&lines).to_string()
}
