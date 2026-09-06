//! `nostromo-flagbridge` — the Flag Bridge console daemon (S5.3).
//!
//! Dials each paired ship's bridge, builds the fleet model + Fleet Inbox, writes the
//! console audit log, and serves the viewer + a login-gated browser API on port 8930
//! over **TLS** with the console's own identity (`server.rs` binds via
//! `axum_server::bind_rustls`; `FLAGBRIDGE_TLS=0` is the plaintext-loopback escape
//! hatch for headless tests).

fn main() -> std::io::Result<()> {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1")) {
        eprintln!("Review service is off. NOSTROMO_LIVE_OPT_IN=1 is required in an isolated test account.");
        std::process::exit(2);
    }
    if std::env::var("FLAGBRIDGE_PASS").unwrap_or_default().is_empty() {
        return Err(std::io::Error::new(std::io::ErrorKind::InvalidInput, "Supply an isolated FLAGBRIDGE_PASS"));
    }
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "nostromo_flagbridge=info,flagbridge=info".into()),
        )
        .init();

    let cfg = flagbridge::server::FlagbridgeConfig::from_env();
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(flagbridge::server::run(cfg))
}
