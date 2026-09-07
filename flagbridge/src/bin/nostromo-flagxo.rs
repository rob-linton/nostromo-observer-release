//! `nostromo-flagxo` — the Flag XO driver as a standalone **`flagxo`-owned process** (S8.5).
//!
//! Running under login `flagxo` means the headless `claude` this process spawns is
//! `flagxo`-owned by construction — the console (login `flag`) never spawns across the
//! login boundary, so there is **no cross-login sudo and no privilege grant** (the
//! preferred close of the S8.5 run-as gap). The console runs separately as `flag`; the two
//! coordinate only over the console's loopback `/mcp` (this process sets the MCP env the
//! spawned `claude` inherits) and the bus.
//!
//! The fleet WORK is done by the `claude` session over the console's `/mcp` tools + the
//! console's Slack app. This process only manages the session lifecycle + cadence + the
//! PSI shed. It holds a LOCAL [`FlagBridgeTools`] shell with no ship fleet and no Slack —
//! its lease/counter/status calls are local no-ops (writing only under the writable
//! `reports/`); the real fleet reads/posts flow through the console.

use std::sync::Arc;

use flagbridge::flagxo::driver;
use flagbridge::flagxo::{FlagBridgeTools, FleetSource, HarnessView};
use flagbridge::model::{Identity, PaneSummary, Summary};
use serde_json::{json, Value};

/// This process does not dial ships (the console does); the `claude` session reads fleet
/// state through the console's `/mcp` tools, never this source.
struct NoFleet;
impl FleetSource for NoFleet {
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

fn main() -> anyhow::Result<()> {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1")) {
        eprintln!("Review service is off. NOSTROMO_LIVE_OPT_IN=1 is required in an isolated test account.");
        std::process::exit(2);
    }
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                // `nostromo_headless=debug` is deliberate and load-bearing: the spawned
                // `claude`'s own stderr — where a login/OAuth/network banner prints — is
                // logged there, and only there. Without it DEPLOY.md's instruction to
                // look for "OAuth session expired" in `journalctl -u nostromo-flagxo`
                // was telling operators to grep for a string that had no path to the
                // journal at all. That crate has exactly one debug call site (the stderr
                // relay), so this is precise rather than chatty.
                .unwrap_or_else(|_| {
                    "nostromo_flagxo=info,flagbridge=info,nostromo_headless=debug".into()
                }),
        )
        .init();

    let cwd = std::env::var("FLAGBRIDGE_FLAGXO_HOME")?;
    if !std::path::Path::new(&cwd).is_absolute() { anyhow::bail!("Specify an absolute review directory"); }
    let flag_id = std::env::var("FLAGBRIDGE_FLAG_ID").unwrap_or_else(|_| "flagxo".to_string());
    // Local tools shell — writes only under reports/, the writable part of the read-only home.
    let dir = std::path::PathBuf::from(&cwd).join("reports");
    let tools = Arc::new(FlagBridgeTools::new(Arc::new(NoFleet), dir));

    tracing::info!(cwd, flag_id, "Flag XO driver starting (login flagxo)");
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(driver::run(cwd, tools, flag_id))
}
