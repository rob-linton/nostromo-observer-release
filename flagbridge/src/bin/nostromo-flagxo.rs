//! Optional headless driver. Run it as a dedicated OS user with its own
//! environment. The console never launches this binary. Fleet access uses
//! the console's bearer-authenticated MCP endpoint.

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
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "nostromo_flagxo=info,flagbridge=info".into()),
        )
        .init();

    anyhow::ensure!(
        std::env::var("FLAGBRIDGE_DRIVER_ENABLED").as_deref() == Ok("1"),
        "the optional driver requires FLAGBRIDGE_DRIVER_ENABLED=1"
    );
    let cwd = std::env::var("FLAGBRIDGE_FLAGXO_HOME")?;
    anyhow::ensure!(
        std::path::Path::new(&cwd).is_absolute() && std::path::Path::new(&cwd).is_dir(),
        "FLAGBRIDGE_FLAGXO_HOME must name an existing absolute directory"
    );
    let flag_id = std::env::var("FLAGBRIDGE_FLAG_ID").unwrap_or_else(|_| "flagxo".to_string());
    // Local tools shell — writes only under reports/, the writable part of the read-only home.
    let dir = std::path::PathBuf::from(&cwd).join("reports");
    let tools = Arc::new(FlagBridgeTools::new(Arc::new(NoFleet), dir));

    tracing::info!("Flag XO driver starting");
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(driver::run(cwd, tools, flag_id))
}
