//! `flag-wire v1` — the frozen bridge envelope set the console consumes (§9.4.3).
//!
//! Frozen set: `{whoami, clients, bus_snapshot, roster, snap, out, bus}` plus
//! `ping`/`pong` for RTT, `roster.identity`, `roster.summary`, and `snap/out.kind`.
//! **`question` and `sub`/`unsub` are intentionally absent** — they are added when
//! w2's S4.5 freezes flag-wire v1 (the bridge emits them from `GET /questions`).
//! Every added field here is optional so the current (pre-S4) bridge and the fake
//! ship both parse: an old bridge omits `identity`/`summary`/`kind` and the
//! console degrades to "XO has not reported yet" rather than failing (§9.6).
//!
//! This module only DESERIALISES. Namespacing pane ids to `<instance_id>/<pane>`
//! and seq-dedupe live in the adapter, which knows the ship's identity and the
//! per-pane cursor.

use serde::Deserialize;

use crate::model::{ClientInfo, Identity, PaneSummary, Summary};

/// One decoded flag-wire frame. Internally tagged on `t`; unknown `t` values
/// deserialise to [`Envelope::Unknown`] so a newer bridge (e.g. one already
/// emitting `question`) never crashes an older console — it is ignored, not fatal.
#[derive(Debug, Deserialize)]
#[serde(tag = "t", rename_all = "snake_case")]
pub enum Envelope {
    Whoami {
        id: u64,
        #[serde(default)]
        ip: String,
    },
    Clients {
        #[serde(default)]
        clients: Vec<ClientInfo>,
    },
    BusSnapshot {
        #[serde(default)]
        events: Vec<serde_json::Value>,
    },
    Roster {
        #[serde(default)]
        panes: Vec<PaneSummary>,
        #[serde(default)]
        broker: String,
        /// Embedded by H10 in the new bridge; absent on the legacy bridge. Boxed
        /// because these structs dwarf the other (tiny) frame variants.
        #[serde(default)]
        identity: Option<Box<Identity>>,
        #[serde(default)]
        summary: Option<Box<Summary>>,
        /// The ship's own account of its Fleet Inbox (OP-15 ship side, #348): how many
        /// questions are open on the ship RIGHT NOW and whether the bridge could actually
        /// read them. Absent on an older bridge, which is why it is optional — the
        /// console then falls back to counting what it has received.
        #[serde(default)]
        inbox: Option<Box<crate::inbox::ShipInbox>>,
    },
    Snap {
        id: String,
        seq: u64,
        b64: String,
        /// `pty` (default) | `ndjson`; H8/flag-wire tag. Legacy bridge omits it.
        #[serde(default)]
        kind: Option<String>,
    },
    Out {
        id: String,
        seq: u64,
        b64: String,
        #[serde(default)]
        kind: Option<String>,
    },
    Bus {
        ev: serde_json::Value,
    },
    /// Fleet-Inbox delta (flag-wire v1, S4.5). `event` is
    /// `opened|answered|acked|withdrawn|expired`; the question is a
    /// `nostromo.question/1`. Boxed — it dwarfs the other frame variants.
    Question {
        #[serde(default)]
        event: String,
        question: Box<crate::inbox::Question>,
    },
    Ping {
        #[serde(default)]
        ts: Option<i64>,
    },
    Pong {
        #[serde(default)]
        ts: Option<i64>,
    },
    /// Any `t` this console version does not model (e.g. a future `question`,
    /// `sub`, `unsub`). Forward-compatible: ignored, never fatal.
    #[serde(other)]
    Unknown,
}

impl Envelope {
    /// Parse a text frame. Returns `None` for malformed JSON (a hostile or
    /// half-written frame must never crash the stream — §9.8 T5).
    pub fn parse(text: &str) -> Option<Envelope> {
        serde_json::from_str(text).ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_each_frozen_variant() {
        let cases = [
            r#"{"t":"whoami","id":3,"ip":"192.0.2.11"}"#,
            r#"{"t":"clients","clients":[{"id":1,"ip":"x","since_ms":0}]}"#,
            r#"{"t":"bus_snapshot","events":[]}"#,
            r#"{"t":"roster","panes":[],"broker":"online"}"#,
            r#"{"t":"snap","id":"p1","seq":1,"b64":""}"#,
            r#"{"t":"out","id":"p1","seq":2,"b64":""}"#,
            r#"{"t":"bus","ev":{"id":1}}"#,
            r#"{"t":"ping"}"#,
            r#"{"t":"pong","ts":123}"#,
        ];
        let mut matched = 0;
        for c in cases {
            let e = Envelope::parse(c).unwrap_or_else(|| panic!("failed to parse {c}"));
            assert!(
                !matches!(e, Envelope::Unknown),
                "{c} fell through to Unknown"
            );
            matched += 1;
        }
        assert_eq!(
            matched,
            cases.len(),
            "non-vacuity: every frozen variant parsed"
        );
    }

    #[test]
    fn future_and_deferred_variants_are_ignored_not_fatal() {
        // `sub`/`unsub` are console→bridge only, so a console never RECEIVES them;
        // if it somehow does, and for any future `t`, decode to Unknown, not fatal.
        for c in [
            r#"{"t":"sub","panes":["a/b"]}"#,
            r#"{"t":"unsub","panes":["a/b"]}"#,
            r#"{"t":"totally_new_2027_frame","x":1}"#,
        ] {
            assert!(matches!(Envelope::parse(c), Some(Envelope::Unknown)), "{c}");
        }
    }

    #[test]
    fn parses_question_delta() {
        let c = r#"{"t":"question","event":"opened","question":{
            "schema":"nostromo.question/1","id":"DALLAS-q17","instance_id":"iid",
            "callsign":"DALLAS","severity":"high","question":"merge?","asked_at":1,"seq":2,"status":"open"}}"#;
        match Envelope::parse(c).expect("parses") {
            Envelope::Question { event, question } => {
                assert_eq!(event, "opened");
                assert_eq!(question.id, "DALLAS-q17");
                assert_eq!(question.severity, crate::inbox::Severity::High);
            }
            other => panic!("expected Question, got {other:?}"),
        }
        // A malformed question (missing the object) is dropped, never fatal.
        assert!(Envelope::parse(r#"{"t":"question","event":"opened"}"#).is_none());
    }

    #[test]
    fn roster_reads_embedded_identity_and_summary_when_present() {
        let e = Envelope::parse(
            r#"{"t":"roster","panes":[],"broker":"online",
                "identity":{"instance_id":"iid","login":"sample-user","hostname":"test-host"},
                "summary":{"generated_at":"2026-09-04T12:00:00+10:00",
                           "plan":{"loaded":true,"name":"NOSTROMO Flag Bridge","state":"IN_FLIGHT"}}}"#,
        )
        .unwrap();
        match e {
            Envelope::Roster {
                identity, summary, ..
            } => {
                assert_eq!(identity.unwrap().login, "sample-user");
                let s = summary.unwrap();
                assert_eq!(s.plan.name, "NOSTROMO Flag Bridge");
                assert_eq!(s.plan.state, "IN_FLIGHT");
            }
            _ => panic!("expected roster"),
        }
    }
}
