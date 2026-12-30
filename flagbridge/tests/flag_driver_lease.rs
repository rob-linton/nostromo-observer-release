//! S8.3/S8.4 (F5): the driver's observe-only gate is LIVE — `sync_lease` reads the fleet
//! lease off `#example-bus` and `can_act()` is false while a peer Flag Bridge holds a
//! live lease, true once it lapses (the driver acquires + acts). Exercised directly
//! against a fake Slack — no `claude` needed.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use axum::{
    extract::{Query, State},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::flagxo::driver::FlagXoDriver;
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

#[derive(Clone, Default)]
struct Store(Arc<Mutex<Vec<(String, String, String)>>>);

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
async fn driver_stays_observe_only_under_a_peer_lease_and_acts_when_free() {
    let base = spawn_stateful_slack().await;
    let dir_a = tempfile::tempdir().unwrap();
    let dir_p = tempfile::tempdir().unwrap();
    let tools = bridge(&base, dir_a.path());
    let peer = bridge(&base, dir_p.path());
    let now = 1_000_000i64;

    // A brand-new driver is observe-only until it reads the lease.
    let mut driver = FlagXoDriver::new(now);
    assert!(!driver.can_act(), "observe-only before reading the lease");

    // A peer holds a live lease → sync_lease keeps the driver observe-only.
    peer.acquire_lease("flag-peer", now).await;
    let acted = driver.sync_lease(&tools, "flag-alpha", now + 1_000).await;
    assert!(!acted, "a peer's live lease keeps the driver observe-only");
    assert!(!driver.can_act(), "still observe-only under a peer lease");

    // Once the peer lease lapses, a fresh sync acquires + acts.
    let mut driver2 = FlagXoDriver::new(now);
    let acted = driver2
        .sync_lease(&tools, "flag-alpha", now + LEASE_TTL_MS + 1)
        .await;
    assert!(acted, "no live peer → the driver acquires + acts");
    assert!(driver2.can_act(), "lease read + acquired → can act");
}
