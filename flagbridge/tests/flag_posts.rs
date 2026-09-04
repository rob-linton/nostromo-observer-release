//! S8.4 (F3): post_flag/post_bus actually DELIVER through the console's Slack app — the
//! both-halves proof (assert on the sink), not a unit test on a fake FleetSource. A fake
//! Slack server records every `chat.postMessage`; post_flag lands `[FLAG]`-prefixed on
//! `#nostromo-fleet-inform`, post_bus lands on `#nostromo-bus`.

use std::sync::{Arc, Mutex};

use axum::{extract::State, routing::post, Json, Router};
use serde_json::{json, Value};

use flagbridge::flagxo::{FlagBridgeSlack, FlagBridgeTools, FleetSource, HarnessView};
use flagbridge::model::{Identity, PaneSummary, Summary};

/// An empty fleet source — the posts carry no fleet data.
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
    fn channel_lines(&self, _channel: &str, _since: &str) -> Vec<String> {
        vec![]
    }
    fn bus_records(&self, _since: u64) -> Vec<Value> {
        vec![]
    }
}

#[derive(Clone)]
struct Recorder(Arc<Mutex<Vec<Value>>>);

async fn chat_post_message(State(rec): State<Recorder>, Json(body): Json<Value>) -> Json<Value> {
    let channel = body["channel"].clone();
    rec.0.lock().unwrap().push(body);
    Json(json!({ "ok": true, "ts": "1700000000.000100", "channel": channel }))
}

async fn spawn_fake_slack() -> (String, Arc<Mutex<Vec<Value>>>) {
    let recorded = Arc::new(Mutex::new(Vec::new()));
    let app = Router::new()
        .route("/chat.postMessage", post(chat_post_message))
        .with_state(Recorder(recorded.clone()));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, app.into_make_service()).await;
    });
    (base, recorded)
}

#[tokio::test]
async fn post_flag_and_post_bus_deliver_to_slack() {
    let (base, recorded) = spawn_fake_slack().await;
    // Channel IDs (≥9 chars, start C, uppercase/digits) so resolve_channel short-circuits
    // without a conversations.list call.
    let inform = "C07A463EA4";
    let bus = "C06D9A12EB";
    let slack = nostromo_slack::Slack::with_base(Some("xoxb-test".into()), base);
    let dir = tempfile::tempdir().unwrap();
    let tools =
        FlagBridgeTools::new(Arc::new(Empty), dir.path().into()).with_slack(FlagBridgeSlack {
            slack,
            inform: inform.into(),
            bus: bus.into(),
        });

    let r = tools.post_flag("Flag XO on station", 1000).await;
    assert_eq!(r["delivered"], true, "post_flag delivered: {r}");

    let r = tools.post_bus("nb1|k=flag_lease|m=held", 1000).await;
    assert_eq!(r["delivered"], true, "post_bus delivered: {r}");

    let msgs = recorded.lock().unwrap();
    assert_eq!(msgs.len(), 2, "two messages delivered to Slack");

    let flag = msgs
        .iter()
        .find(|m| m["channel"] == inform)
        .expect("a post to the inform channel");
    let flag_text = flag["text"].as_str().unwrap();
    assert!(
        flag_text.contains("[FLAG]"),
        "flag prefix present: {flag_text}"
    );
    assert!(flag_text.contains("on station"), "flag body present");

    let bus_msg = msgs
        .iter()
        .find(|m| m["channel"] == bus)
        .expect("a post to the bus channel");
    assert!(
        bus_msg["text"].as_str().unwrap().contains("flag_lease"),
        "bus body present"
    );
}
