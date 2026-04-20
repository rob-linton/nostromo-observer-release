use clap::{Parser, Subcommand};

use observerd::{app, db, hooks, prompt_log};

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

    // Cache the local timezone offset before tokio spawns worker threads —
    // `UtcOffset::current_local_offset` is unsound once threads exist.
    prompt_log::init_local_offset();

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
        Cmd::InstallHooks => hooks::install::install(),
        Cmd::UninstallHooks => hooks::install::uninstall(),
        Cmd::Status => status_cmd(),
    }
}

fn status_cmd() -> anyhow::Result<()> {
    let dir = db::observer_dir();
    let pid_path = dir.join("daemon.pid");
    let db_path = db::db_path();
    let running = std::fs::read_to_string(&pid_path)
        .ok()
        .and_then(|s| s.trim().parse::<i32>().ok())
        .map(|pid| {
            // kill 0 checks existence without signalling.
            // SAFETY: no threading concerns; we're just asking the kernel.
            unsafe { libc::kill(pid, 0) == 0 }
        })
        .unwrap_or(false);
    println!("observer dir : {}", dir.display());
    println!(
        "pid file     : {} (running: {})",
        pid_path.display(),
        running
    );
    println!(
        "database     : {} (exists: {})",
        db_path.display(),
        db_path.exists()
    );
    Ok(())
}

fn init_tracing() {
    let filter = tracing_subscriber::EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info,observerd=debug"));
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_target(false)
        .init();
}
