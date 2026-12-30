use clap::Parser;
use observerd::{app, db, ingest::AppState};

#[derive(Parser)]
#[command(version, about)]
struct Cli {
    /// Loopback port. Let the operating system pick a free port by default.
    #[arg(long, default_value_t = 0)]
    port: u16,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args = Cli::parse();
    db::harden_umask();
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .init();

    // Never open a real observer's database or consume its pending events.
    let dir = tempfile::TempDir::new()?;
    let pool = db::open_pool_in(dir.path()).await?;
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", args.port)).await?;
    println!(
        "Open http://{}/ to run the synthetic example.",
        listener.local_addr()?
    );
    println!("Press Ctrl+C to stop and remove the temporary database.");
    let state = AppState::new(pool.clone());
    tokio::select! {
        result = app::serve_on_listener(state, listener, dir.path().to_owned()) => result?,
        signal = tokio::signal::ctrl_c() => signal?,
    }
    pool.close().await;
    dir.close()?;
    Ok(())
}
