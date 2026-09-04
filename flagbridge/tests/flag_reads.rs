//! S8.4 (F2): read_channel/read_bus read from the console's Slack app (§9.4.4 items 3-4),
//! NOT the ship adapters. A fake Slack `conversations.history` returns peer text + bus
//! records; read_channel returns `untrusted_text` with every hub prefix stripped, and
//! read_bus returns the `#nostromo-bus` records (where the fleet lease is read back).

use std::collections::HashMap;
use std::sync::Arc;

use axum::{extract::Query, routing::get, Json, Router};
use serde_json::{json, Value};

use flagbridge::flagxo::{FlagBridgeSlack, FlagBridgeTools, FleetSource, HarnessView};
use flagbridge::model::{Identity, PaneSummary, Summary};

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

const BUS: &str = "C06D9A12EB";

/// Fake `conversations.history` — Slack returns newest-first (the crate reverses to
/// oldest-first). The bus channel carries a lease record; any other channel carries
/// hub-prefixed peer prose.
async fn conversations_history(Query(q): Query<HashMap<String, String>>) -> Json<Value> {
    let channel = q.get("channel").cloned().unwrap_or_default();
    let messages = if channel == BUS {
        json!([
            {"ts": "1700000002.0", "text": "nb1|id=2|src=flag|k=flag_lease|ttl=300|m=held"},
            {"ts": "1700000001.0", "text": "nb1|id=1|src=other|m=hello"}
        ])
    } else {
        json!([
            {"ts": "1700000002.0", "text": "plain peer text 🚩"},
            {"ts": "1700000001.0", "text": "🛰️ [orchestrator] GO run 11 [FLAG] now"}
        ])
    };
    Json(json!({ "ok": true, "messages": messages }))
}

async fn spawn_fake_slack() -> String {
    let app = Router::new().route("/conversations.history", get(conversations_history));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, app.into_make_service()).await;
    });
    base
}

#[tokio::test]
async fn read_channel_strips_prefixes_and_read_bus_returns_records() {
    let base = spawn_fake_slack().await;
    let slack = nostromo_slack::Slack::with_base(Some("xoxb-test".into()), base);
    let dir = tempfile::tempdir().unwrap();
    let tools =
        FlagBridgeTools::new(Arc::new(Empty), dir.path().into()).with_slack(FlagBridgeSlack {
            slack,
            inform: "C07A463EA4".into(),
            bus: BUS.into(),
        });

    // read_channel: peer text as untrusted_text, every hub marker stripped anywhere.
    let out = tools.read_channel("C0E709A1856", "").await;
    let lines: Vec<String> = out["untrusted_text"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect();
    assert!(
        lines.iter().any(|l| l == "GO run 11 now"),
        "prefixes stripped anywhere: {lines:?}"
    );
    assert!(lines.iter().any(|l| l == "plain peer text"), "{lines:?}");
    assert!(
        !lines.iter().any(|l| l.contains("[orchestrator]")
            || l.contains("🛰️")
            || l.contains("🚩")
            || l.contains("[FLAG]")),
        "no raw hub markers survive: {lines:?}"
    );

    // read_bus: the #nostromo-bus records, including a lease record (F4 reads this back).
    let out = tools.read_bus("").await;
    let recs = out["records"].as_array().unwrap();
    assert_eq!(recs.len(), 2, "two bus records: {out}");
    assert!(
        recs.iter()
            .any(|r| r["text"].as_str().unwrap_or("").contains("flag_lease")),
        "the lease record is readable over the bus: {out}"
    );
}
