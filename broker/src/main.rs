//! `broker` — pseudo-terminal broker for Claude Code orchestrator v2.
//!
//! Hosts a registry of `term` panes (workers + controller) and exposes
//! HTTP + WebSocket APIs so the controller can read screens and inject
//! input. Phase 1 implements the HTTP/WS surface; Phase 3 layers MCP on top.

mod account_switch;
mod audit;
mod auth;
mod bus;
mod error;
#[cfg(test)]
mod fake_slack;
mod headless;
mod identity;
mod inbox;
mod layout;
mod mcp;
mod mcp_session;
mod effort_relay;
mod model_relay;
mod pairing;
mod questions;
mod registry;
mod routes;
mod slack;
mod slots;
mod spawn;
mod state;
mod storage;
mod summary;
mod time_util;
mod usage;
mod ws;

use std::net::SocketAddr;
use tokio::net::TcpListener;
use tracing_subscriber::EnvFilter;

const DEFAULT_BIND: &str = "127.0.0.1:8910";

fn main() -> anyhow::Result<()> {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1")) {
        eprintln!("Review service is off. NOSTROMO_LIVE_OPT_IN=1 is required in an isolated test account.");
        std::process::exit(2);
    }
    // Local timezone offset MUST be captured before tokio spawns its worker
    // threads — `UtcOffset::current_local_offset` is unsound once worker
    // threads exist. Matches the precedent in backend/src/main.rs.
    let local_offset = time::UtcOffset::current_local_offset().unwrap_or(time::UtcOffset::UTC);
    time_util::set_local_offset(local_offset);

    init_tracing();

    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(async_main())
}

async fn async_main() -> anyhow::Result<()> {
    // C1 live proof (Phase C): `nostromo-broker headless-probe <cwd> [prompt]`
    // drives one real headless claude turn through the driver and prints the
    // parsed events — no server, no token, no state.
    let argv: Vec<String> = std::env::args().collect();
    if argv.get(1).map(String::as_str) == Some("headless-probe") {
        return headless_probe(&argv).await;
    }

    let bind: SocketAddr = std::env::var("BROKER_BIND")
        .unwrap_or_else(|_| DEFAULT_BIND.into())
        .parse()?;

    if !bind.ip().is_loopback() { anyhow::bail!("Use a loopback broker address for review"); }
    let state = state::AppState::initialize().await?;
    tracing::info!(
        "slack: {}",
        if state.slack.enabled() {
            "configured (broker-owned token; independent of the Claude account)"
        } else {
            "not configured — add a bot token to ~/.nostromo-review-term/slack.token or $OBSERVER_SLACK_TOKEN"
        }
    );

    let listener = match TcpListener::bind(bind).await {
        Ok(l) => l,
        Err(e) if e.kind() == std::io::ErrorKind::AddrInUse => {
            let existing = std::process::Command::new("lsof")
                .args(["-ti", &format!(":{}", bind.port())])
                .output()
                .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
                .unwrap_or_else(|_| "?".into());
            eprintln!(
                "port {} already in use; existing pid: {}",
                bind.port(),
                if existing.is_empty() { "?" } else { &existing }
            );
            std::process::exit(2);
        }
        Err(e) => return Err(e.into()),
    };

    let app = routes::build_router(state.clone());

    // Background task: every 60 s, purge panes that have been disconnected
    // longer than the reconnect window (5 min). Without this, stale panes
    // accumulate in list_panes forever and /tick wastes cycles inspecting
    // dead workers.
    let purge_state = state.clone();
    tokio::spawn(async move {
        let mut ticker = tokio::time::interval(std::time::Duration::from_secs(60));
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        // First tick fires immediately; skip it so we don't purge things
        // that just registered on broker startup.
        ticker.tick().await;
        loop {
            ticker.tick().await;
            let purged = purge_state.registry.purge_stale();
            if purged > 0 {
                tracing::info!("purged {purged} stale pane(s)");
            }
        }
    });

    // Background task: every few seconds, retry delivery of any queued bus
    // events to panes that were disconnected or guard-blocked when the event
    // was published. This is the reliability win over the old file-poll bus —
    // a pane that reconnects/clears its guards gets its backlog, in order,
    // exactly once (deduped by last_bus_ack_id). Cheap: a no-op lock+retain
    // per pane when the queue is empty.
    let bus_state = state.clone();
    tokio::spawn(async move {
        let mut ticker =
            tokio::time::interval(std::time::Duration::from_secs(bus::BUS_SWEEP_INTERVAL_SECS));
        ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        ticker.tick().await;
        loop {
            ticker.tick().await;
            let mut any = false;
            for pane in bus_state.registry.iter() {
                bus::flush_pane(&bus_state, &pane).await;
                // Refresh the sync-readable headless turn-state cache that
                // build_roster reads lock-free (the ROSTER's idle-vs-working
                // indicator). The derivation is ASYNC (a parse of the NDJSON
                // ring), so it must happen here on the sweep tick — never inside
                // the synchronous, lock-free build_roster.
                if pane
                    .headless
                    .load(std::sync::atomic::Ordering::Relaxed)
                {
                    let s = headless::headless_state_from_pane(&pane).await;
                    pane.store_headless_state(&s);
                }
                any = true;
            }
            // Roster-only refresh each tick so sidebars keep idle counters,
            // connect/disconnect LEDs, queue depth, and the idle-vs-working
            // state live even with zero bus traffic. Cheap (lock-free roster +
            // try_send) at single-user scale.
            if any {
                bus::broadcast_global_feed(
                    &bus_state,
                    None,
                    bus::build_roster(&bus_state.registry),
                );
            }
        }
    });

    // Background task: poll per-account Max usage (5h + weekly windows) and, when
    // armed, fail the active login over to an account with headroom. Reads the
    // OAuth token from ~/.nostromo-review-agent/.credentials.json, calls the beta usage
    // endpoint, dedups by account, and broadcasts to the controller sidebar.
    let usage_state = state.clone();
    tokio::spawn(async move {
        usage::run_poller(usage_state).await;
    });

    // Background task (Phase C): watch the controller's model and propagate a
    // change to every worker term (workers inherit at spawn; this follows a live
    // `/model` in the controller). Cheap — a string scan over the screen text the
    // broker already holds.
    let model_state = state.clone();
    tokio::spawn(async move {
        model_relay::run_model_relay(model_state).await;
    });
    // Background task: the same for the controller's EFFORT level — a live
    // `/effort` in the XO propagates to every worker (ultracode excepted).
    let effort_state = state.clone();
    tokio::spawn(async move {
        effort_relay::run_effort_relay(effort_state).await;
    });

    // Background task (H16): the 20 s Fleet-Inbox Slack timer — posts asks/acks,
    // polls the fleet-ask channel for operator answers + flag candidates +
    // duplicate callsigns. Idles when Slack or the callsign is unset.
    let inbox_state = state.clone();
    tokio::spawn(async move {
        inbox::run_inbox_timer(inbox_state).await;
    });

    tracing::info!(
        "broker listening on http://{} (token: {})",
        bind,
        state.token_path.display()
    );

    axum::serve(listener, app.into_make_service())
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
            tracing::info!("shutdown signal received");
        })
        .await?;
    Ok(())
}

/// C1 live proof: spawn a real headless claude via the driver, drive one turn,
/// print the parsed event stream. Proves the read/inject loop end-to-end before
/// any live wiring (C2).
async fn headless_probe(argv: &[String]) -> anyhow::Result<()> {
    use headless::HeadlessEvent::*;
    let cwd = argv.get(2).cloned().unwrap_or_else(|| ".".to_string());
    let prompt = argv.get(3).cloned().unwrap_or_else(|| {
        "Reply with exactly the word PONG and nothing else. Do not use any tools.".to_string()
    });
    eprintln!("headless-probe: spawning claude in {cwd}");
    let mut s = headless::HeadlessSession::spawn(&cwd, false).await?;
    s.send_turn(&prompt).await?;
    while let Some(ev) = s.events.recv().await {
        match &ev {
            Init {
                session_id,
                model,
                permission_mode,
            } => eprintln!(
                "  init      session={} model={} perm={}",
                &session_id[..session_id.len().min(8)],
                model,
                permission_mode
            ),
            Assistant {
                text, tool_uses, ..
            } => eprintln!("  assistant text={text:?} tools={tool_uses:?}"),
            Delta { text } => eprint!("{text}"),
            User { .. } => eprintln!("  user      (tool_result)"),
            RateLimit { .. } => eprintln!("  rate_limit_event"),
            Result {
                is_error,
                result,
                cost_usd,
                ..
            } => {
                eprintln!(
                    "  result    is_error={is_error} cost=${cost_usd:.4} result={result:?}"
                );
                break;
            }
            Other { kind, .. } => eprintln!("  other     {kind}"),
        }
    }
    s.stop().await;
    eprintln!("headless-probe: done");
    Ok(())
}

fn init_tracing() {
    let filter =
        EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info,broker=debug"));
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_target(false)
        .init();
}
