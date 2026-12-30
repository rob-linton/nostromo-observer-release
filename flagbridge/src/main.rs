//! `nostromo-flagbridge` — the Flag Bridge console daemon (S5.3).
//!
//! Dials each paired ship's bridge, builds the fleet model + Fleet Inbox, writes the
//! console audit log, and serves the viewer + a login-gated browser API on port 8930
//! over **TLS** with the console's own identity (`server.rs` binds via
//! `axum_server::bind_rustls`; `FLAGBRIDGE_TLS=0` is the plaintext-loopback escape
//! hatch for headless tests).

fn main() -> std::io::Result<()> {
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
