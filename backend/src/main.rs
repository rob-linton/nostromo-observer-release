use clap::{Parser, Subcommand};

mod app;

#[derive(Parser, Debug)]
#[command(name = "observerd", version, about = "Claude Code Session Observer")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand, Debug)]
enum Cmd {
    /// Run the HTTP + WebSocket daemon.
    Serve {
        /// Bind address.
        #[arg(long, default_value = "127.0.0.1:8787")]
        bind: String,
    },
    /// Install Claude Code hooks into ~/.nostromo-review-agent/settings.json.
    InstallHooks,
    /// Remove Claude Code hooks from ~/.nostromo-review-agent/settings.json.
    UninstallHooks,
    /// Print daemon liveness + stats.
    Status,
}

fn main() -> anyhow::Result<()> {
    if std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() != Ok("1") {
        eprintln!("Live observer disabled. See examples/observer for the offline demo.");
        return Ok(());
    }
    let cli = Cli::parse();
    init_tracing();

    match cli.cmd {
        Cmd::Serve { bind } => {
            if !bind.parse::<std::net::SocketAddr>()?.ip().is_loopback() {
                anyhow::bail!("The review daemon requires a loopback address");
            }
            let rt = tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .build()?;
            rt.block_on(app::serve(&bind))
        }
        Cmd::InstallHooks => {
            eprintln!("install-hooks: not implemented yet (Phase 1)");
            std::process::exit(2);
        }
        Cmd::UninstallHooks => {
            eprintln!("uninstall-hooks: not implemented yet (Phase 1)");
            std::process::exit(2);
        }
        Cmd::Status => {
            eprintln!("status: not implemented yet (Phase 6)");
            std::process::exit(2);
        }
    }
}

fn init_tracing() {
    let filter = tracing_subscriber::EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info,observerd=debug"));
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_target(false)
        .init();
}
