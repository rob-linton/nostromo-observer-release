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

use crate::registry::ServerToTerm;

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
    broker_headless_state(&lines).to_string()
}

/// [`headless_state`] with one broker refinement: a turn the operator
/// INTERRUPTED is a finished turn, so the pane reads `idle` (awaiting the next
/// turn), not `error`. claude ends an interrupted turn with a result whose
/// `is_error` is true, `subtype` `error_during_execution` and `terminal_reason`
/// `aborted_streaming` or `aborted_tools` (captured live from claude 2.1.318,
/// 2026-11-06; the binary documents both reasons for a stopped turn).
pub fn broker_headless_state(ndjson_lines: &[&str]) -> &'static str {
    let s = headless_state(ndjson_lines);
    if s != "error" {
        return s;
    }
    let last_result = ndjson_lines.iter().rev().find_map(|l| {
        let v: serde_json::Value = serde_json::from_str(l.trim()).ok()?;
        (v.get("type").and_then(serde_json::Value::as_str) == Some("result")).then_some(v)
    });
    let interrupted = last_result
        .as_ref()
        .and_then(|v| v.get("terminal_reason"))
        .and_then(serde_json::Value::as_str)
        .is_some_and(|r| r == "aborted_streaming" || r == "aborted_tools");
    if interrupted {
        "idle"
    } else {
        s
    }
}

/// Prefix of the `request_id` on every interrupt the broker sends, so the
/// `control_response` in a pane's NDJSON is attributable to the broker.
pub const INTERRUPT_REQUEST_ID_PREFIX: &str = "nostromo-interrupt-";

/// The stream-json stdin line that interrupts the current turn and keeps the
/// session: the Agent SDK `control_request` with subtype `interrupt`. claude
/// answers with a `control_response` carrying the same `request_id`, ends the
/// turn with `[Request interrupted by user]` and an aborted result, and takes
/// the next user turn (live-checked 2026-11-06 against claude 2.1.318).
pub fn interrupt_control_request(request_id: &str) -> String {
    serde_json::json!({
        "type": "control_request",
        "request_id": request_id,
        "request": {"subtype": "interrupt"},
    })
    .to_string()
}

/// A control key that means "interrupt the turn": every Ctrl-C spelling
/// ([`crate::routes::is_ctrl_c`]) plus the word `interrupt`.
pub fn is_interrupt_key(key: &str) -> bool {
    crate::routes::is_ctrl_c(key) || key.trim().eq_ignore_ascii_case("interrupt")
}

/// The broker→term message for a control key. A HEADLESS pane's interrupt key
/// becomes [`ServerToTerm::HeadlessInterrupt`] (the stdin control request, with
/// a fresh `request_id`, returned alongside) and NEVER `Control { "C-c" }`: the
/// term answers that with SIGINT, and SIGINT makes `claude -p` EXIT (the
/// 2026-11-05 kill of six busy workers, reproduced 2026-11-06: exit 0 after
/// `[Request interrupted by user]`). Every other key, and every key on a pty
/// pane, is forwarded unchanged as `Control`.
pub fn control_message(headless: bool, key: String) -> (ServerToTerm, Option<String>) {
    if headless && is_interrupt_key(&key) {
        let request_id = format!("{INTERRUPT_REQUEST_ID_PREFIX}{}", uuid::Uuid::now_v7());
        let line = interrupt_control_request(&request_id);
        return (
            ServerToTerm::HeadlessInterrupt {
                request_id: request_id.clone(),
                line,
            },
            Some(request_id),
        );
    }
    (ServerToTerm::Control { key }, None)
}

/// Send a control key to `pane` through [`control_message`] (shared by the MCP
/// `send_control` tool and `POST /panes/:id/control`). Returns the interrupt's
/// `request_id` for a headless interrupt, `None` for a plain key.
pub fn send_control_key(
    pane: &crate::registry::PaneState,
    key: String,
) -> Result<Option<String>, &'static str> {
    let headless = pane.headless.load(std::sync::atomic::Ordering::Relaxed);
    let (msg, request_id) = control_message(headless, key);
    pane.try_send(msg)?;
    Ok(request_id)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::registry::{PaneState, Role};
    use std::sync::atomic::Ordering;

    fn pane(headless: bool) -> std::sync::Arc<PaneState> {
        let p = PaneState::new(
            Role::Worker,
            "w".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        p.headless.store(headless, Ordering::Relaxed);
        p
    }

    #[test]
    fn headless_ctrl_c_writes_the_stdin_control_request_and_never_a_control_key() {
        let mut checked = 0;
        for key in [
            "C-c",
            "c-c",
            "ctrl-c",
            "Ctrl+C",
            "^c",
            "interrupt",
            " Interrupt ",
        ] {
            let p = pane(true);
            let (mut rx, _n) = p.open_ws_channel();
            let rid = send_control_key(&p, key.to_string())
                .expect("send")
                .expect("a headless interrupt returns its request_id");
            assert!(rid.starts_with(INTERRUPT_REQUEST_ID_PREFIX), "{rid}");
            match rx.try_recv().expect("one message queued") {
                ServerToTerm::HeadlessInterrupt { request_id, line } => {
                    assert_eq!(request_id, rid);
                    let v: serde_json::Value = serde_json::from_str(&line).unwrap();
                    assert_eq!(v["type"], "control_request");
                    assert_eq!(v["request_id"], rid.as_str());
                    assert_eq!(v["request"]["subtype"], "interrupt");
                    assert!(
                        !line.contains('\n'),
                        "one NDJSON line; the term adds the newline"
                    );
                }
                // `Control` is the SIGINT path in the term: it must never be sent.
                other => panic!("{key:?}: headless interrupt must not be {other:?}"),
            }
            assert!(
                rx.try_recv().is_err(),
                "{key:?}: exactly one message, no Control after it"
            );
            checked += 1;
        }
        assert_eq!(
            checked, 7,
            "non-vacuity: every interrupt spelling exercised"
        );
    }

    #[test]
    fn each_headless_interrupt_gets_a_unique_request_id() {
        let p = pane(true);
        let (_rx, _n) = p.open_ws_channel();
        let a = send_control_key(&p, "C-c".into()).unwrap().unwrap();
        let b = send_control_key(&p, "C-c".into()).unwrap().unwrap();
        assert_ne!(a, b);
    }

    #[test]
    fn headless_non_interrupt_keys_and_every_pty_key_are_unchanged() {
        let cases: [(bool, &str); 8] = [
            (true, "enter"),
            (true, "esc"),
            (true, "C-d"),
            (false, "C-c"),
            (false, "ctrl-c"),
            (false, "enter"),
            (false, "esc"),
            (false, "C-d"),
        ];
        for (headless, key) in cases {
            let p = pane(headless);
            let (mut rx, _n) = p.open_ws_channel();
            assert_eq!(send_control_key(&p, key.to_string()), Ok(None), "{key:?}");
            match rx.try_recv().expect("one message queued") {
                ServerToTerm::Control { key: k } => assert_eq!(k, key, "forwarded verbatim"),
                other => panic!("headless={headless} {key:?}: expected Control, got {other:?}"),
            }
        }
    }

    #[test]
    fn headless_interrupt_wire_shape_is_snake_case_tagged() {
        let (msg, rid) = control_message(true, "C-c".into());
        let v = serde_json::to_value(&msg).unwrap();
        assert_eq!(v["type"], "headless_interrupt");
        assert_eq!(v["request_id"], rid.unwrap().as_str());
        assert!(v["line"]
            .as_str()
            .unwrap()
            .contains("\"subtype\":\"interrupt\""));
    }

    #[test]
    fn send_control_key_on_a_disconnected_pane_errors() {
        let p = pane(true);
        assert_eq!(send_control_key(&p, "C-c".into()), Err("disconnected"));
    }

    // Lines captured live from claude 2.1.318 on 2026-11-06 (an own
    // `claude -p --input-format stream-json` child interrupted mid-turn with
    // the control request above), trimmed to the fields the state reads.
    const INIT: &str = r#"{"type":"system","subtype":"init","session_id":"s1","model":"claude-haiku-4-5","permissionMode":"default"}"#;
    const ASSISTANT: &str = r#"{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"one\ntwo"}]},"session_id":"s1"}"#;
    const CONTROL_RESPONSE: &str = r#"{"type":"control_response","response":{"subtype":"success","request_id":"nostromo-int-1","response":{"still_queued":[]}}}"#;
    const INTERRUPTED_USER: &str = r#"{"type":"user","message":{"role":"user","content":[{"type":"text","text":"[Request interrupted by user]"}]},"parent_tool_use_id":null,"session_id":"s1"}"#;
    const INTERRUPTED_RESULT: &str = r#"{"type":"result","subtype":"error_during_execution","is_error":true,"result":null,"stop_reason":null,"terminal_reason":"aborted_streaming","num_turns":2,"session_id":"s1"}"#;

    #[test]
    fn an_interrupted_turn_reads_idle_not_error() {
        let lines = [
            INIT,
            ASSISTANT,
            CONTROL_RESPONSE,
            ASSISTANT,
            INTERRUPTED_USER,
            INTERRUPTED_RESULT,
        ];
        // The shared crate alone reports the aborted result as an error ...
        assert_eq!(headless_state(&lines), "error");
        // ... the broker view treats it as a finished turn.
        assert_eq!(broker_headless_state(&lines), "idle");
        let tools = INTERRUPTED_RESULT.replace("aborted_streaming", "aborted_tools");
        let lines = [INIT, ASSISTANT, INTERRUPTED_USER, tools.as_str()];
        assert_eq!(broker_headless_state(&lines), "idle");
    }

    #[test]
    fn a_real_error_and_a_running_turn_are_unchanged() {
        // Synthetic: any terminal_reason other than the two aborted_* values.
        let real_error = r#"{"type":"result","subtype":"error_during_execution","is_error":true,"terminal_reason":"model_error","session_id":"s1"}"#;
        assert_eq!(
            broker_headless_state(&[INIT, ASSISTANT, real_error]),
            "error"
        );
        let no_reason =
            r#"{"type":"result","subtype":"error_max_turns","is_error":true,"session_id":"s1"}"#;
        assert_eq!(broker_headless_state(&[INIT, no_reason]), "error");
        // A new turn after the interrupt is working, then idle on its own result.
        let ok = r#"{"type":"result","subtype":"success","is_error":false,"result":"PONG","terminal_reason":"completed","session_id":"s1"}"#;
        assert_eq!(
            broker_headless_state(&[INIT, INTERRUPTED_RESULT, INIT, ASSISTANT]),
            "working"
        );
        assert_eq!(
            broker_headless_state(&[INIT, INTERRUPTED_RESULT, INIT, ASSISTANT, ok]),
            "idle"
        );
        assert_eq!(broker_headless_state(&[]), "starting");
    }
}
