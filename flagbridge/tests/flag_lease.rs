//! S8.4 (F4): the fleet lease is PUBLISHED on `#example-bus` (§9.4.4 / T15) and read
//! back, so a second Flag Bridge on another host starts observe-only. A stateful fake
//! Slack stores posted messages and serves them via conversations.history; one Flag
//! Bridge acquires the lease, a second reads it back and sees the live peer.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use axum::{
    extract::{Query, State},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::flagxo::{
    FlagBridgeSlack, FlagBridgeTools, FleetSource, HarnessView, LEASE_TTL_MS,
};
use flagbridge::model::{Identity, PaneSummary, Summary};

const BUS: &str = "CEXAMPLE1";

struct Empty;
impl FleetSource for Empty {
    fn harnesses(&self, _now_ms: i64) -> Vec<HarnessView> {
        vec![]
    }
    fn identity(&self, _id: &str) -> Option<Identity> {
        None
    }
    fn summary(&self, _id: &str) -> Option<Summary> {
        None
    }
    fn roster(&self, _id: &str) -> Vec<PaneSummary> {
        vec![]
    }
    fn digest(&self) -> Value {
        json!({})
    }
}

/// A stateful fake Slack: chat.postMessage appends, conversations.history serves the
/// store newest-first (the crate reverses to oldest-first).
#[derive(Clone, Default)]
struct Store(Arc<Mutex<Vec<(String, String, String)>>>); // (channel, ts, text)

async fn post_message(State(s): State<Store>, Json(b): Json<Value>) -> Json<Value> {
    let channel = b["channel"].as_str().unwrap_or("").to_string();
    let text = b["text"].as_str().unwrap_or("").to_string();
    let mut g = s.0.lock().unwrap();
    let ts = format!("17000000{:02}.0", g.len());
    g.push((channel.clone(), ts.clone(), text));
    Json(json!({ "ok": true, "ts": ts, "channel": channel }))
}

async fn history(State(s): State<Store>, Query(q): Query<HashMap<String, String>>) -> Json<Value> {
    let channel = q.get("channel").cloned().unwrap_or_default();
    let g = s.0.lock().unwrap();
    let messages: Vec<Value> = g
        .iter()
        .rev()
        .filter(|(c, _, _)| *c == channel)
        .map(|(_, ts, text)| json!({ "ts": ts, "text": text }))
        .collect();
    Json(json!({ "ok": true, "messages": messages }))
}

async fn spawn_stateful_slack() -> String {
    let app = Router::new()
        .route("/chat.postMessage", post(post_message))
        .route("/conversations.history", get(history))
        .with_state(Store::default());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, app.into_make_service()).await;
    });
    base
}

fn bridge(base: &str, dir: &std::path::Path) -> FlagBridgeTools {
    let slack = nostromo_slack::Slack::with_base(Some("fixture-token".into()), base.to_string());
    FlagBridgeTools::new(Arc::new(Empty), dir.into()).with_slack(FlagBridgeSlack {
        slack,
        inform: "CEXAMPLE3".into(),
        bus: BUS.into(),
    })
}

#[tokio::test]
async fn fleet_lease_publishes_to_bus_and_a_second_bridge_reads_the_live_peer() {
    let base = spawn_stateful_slack().await;
    let dir_a = tempfile::tempdir().unwrap();
    let dir_b = tempfile::tempdir().unwrap();
    let alpha = bridge(&base, dir_a.path());
    let beta = bridge(&base, dir_b.path());
    let now = 1_000_000i64;

    // beta acquires the fleet lease → it lands on #example-bus.
    let r = beta.acquire_lease("flag-beta", now).await;
    assert_eq!(r["acquired"], true);
    assert_eq!(r["delivered"], true, "lease published to the bus: {r}");
    assert_eq!(r["holder"], "flag-beta");

    // alpha reads the lease back → sees beta's still-live lease → stays observe-only.
    let r = alpha.read_lease("flag-alpha", now + 1_000).await;
    assert_eq!(r["read"], true, "the lease was read");
    assert_eq!(r["live_peer"], true, "a peer holds a live lease: {r}");
    assert_eq!(r["holder"], "flag-beta");
    // The read lifts alpha's observe-only-until-lease-read gate.
    assert!(alpha.lease.lock().unwrap().has_been_read());

    // beta reading its OWN lease is not a peer.
    let r = beta.read_lease("flag-beta", now + 1_000).await;
    assert_eq!(r["live_peer"], false, "own lease is not a peer: {r}");

    // Once the TTL lapses, the lease is no longer a live peer for anyone.
    let r = alpha.read_lease("flag-alpha", now + LEASE_TTL_MS + 1).await;
    assert_eq!(r["live_peer"], false, "expired lease is not live: {r}");
}
