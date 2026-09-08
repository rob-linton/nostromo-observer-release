//! The Flag Bridge console daemon (S5.3) — the runnable `nostromo-flagbridge`.
//!
//! Composes the built library pieces into one console: a [`FleetManager`] that dials
//! each paired ship's bridge (a [`BridgeAdapter`] per ship), feeds the flag-wire v1
//! event stream into the per-ship fleet model + the shared [`FleetInbox`], writes the
//! console [`AuditLog`], and serves the viewer + a login-gated browser API on port
//! 8930.
//!
//! TLS (S5.7, now that w2's bridge serves TLS — #257): the browser-facing endpoint
//! serves **TLS** on 8930 with the console's own identity (`crate::tls`), and the
//! SHIP-side transport is the **pinned-cert `wss`/https** connector (the adapter's
//! `pin` + `https` base). `FLAGBRIDGE_TLS=0` is the plaintext-loopback escape hatch
//! for headless tests.

use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use async_trait::async_trait;
use axum::{
    extract::ws::{Message, WebSocket, WebSocketUpgrade},
    extract::{Path, Query, State},
    http::{header, HeaderMap, StatusCode},
    middleware::{self, Next},
    response::{IntoResponse, Redirect, Response},
    routing::{get, post},
    Json, Router,
};
use base64::Engine as _;
use dashmap::DashMap;
use futures_util::StreamExt;
use hmac::{Hmac, Mac};
use serde_json::{json, Value};
use sha2::Sha256;

use crate::adapter::{
    ControlKey, HarnessAdapter, InputOpts, Origin, OriginKind, PaneRef, Rejection,
};
use crate::audit::AuditLog;
use crate::bridge_adapter::{BridgeAdapter, BridgeConfig};
use crate::digest::{render_digest, DigestPoster};
use crate::flagxo::mcp::FlagBridgeMcp;
use crate::flagxo::{FlagBridgeTools, FleetSource, HarnessView};
use crate::fleet::{controller_pane, derive_xo_state, XoState};
use crate::inbox::{FleetInbox, Question};
use crate::inbox_store::{AnswerOutbox, AnswerStore, PendingAnswer, QuestionStore};
use crate::model::{
    ClientInfo, Health, Identity, PairingRecord, PaneSummary, Scope, Secret, Summary,
};
use crate::pin::{CertError, CertSource};
use nostromo_slack::Slack;
use rmcp::transport::streamable_http_server::{
    session::local::LocalSessionManager, StreamableHttpServerConfig, StreamableHttpService,
};
use time::format_description::well_known::Rfc3339;
use time::OffsetDateTime;

type HmacSha256 = Hmac<Sha256>;

/// The 10-minute `/tick` cadence used to classify STALLED / stale summaries.
const CADENCE_SECS: i64 = 600;
/// How many recent Flag XO raw events the console retains for the wall tile's feed.
const FLAGXO_EVENTS_CAP: usize = 1000;

/// How often the answer outbox is swept for deliverable entries. Short, like the broker
/// bus's 3 s sweeper: the queue only exists because a ship was briefly unreachable, so the
/// answer should go out as soon as it is back.
const ANSWER_SWEEP_INTERVAL: Duration = Duration::from_secs(3);

/// How often anything the console cannot vouch for is written to the log (OP-15 B6).
const INBOX_WATCH_INTERVAL: Duration = Duration::from_secs(60);

/// How often the console stamps its liveness heartbeat file and pings the systemd
/// watchdog (§9.8 console-death watchdog, PART 1). Must stay comfortably under the unit's
/// `WatchdogSec=30`: systemd restarts the service if a `WATCHDOG=1` does not arrive within
/// that window, so 10 s leaves room for a missed ping before the deadline. It is also the
/// max staleness of `console-heartbeat` while the console is healthy, which the external
/// probe `bin/check-flag-console-alive.sh` reads.
const CONSOLE_HEARTBEAT_INTERVAL: Duration = Duration::from_secs(10);
/// Basename of the liveness heartbeat file written under `NOSTROMO_REVIEW_FLAGBRIDGE_DIR`. Holds the
/// console's own `now_ms()` as decimal milliseconds, rewritten every
/// `CONSOLE_HEARTBEAT_INTERVAL`. Its ABSENCE (never written / went stale) is what turns a
/// silent console death into an alarm — the whole point of §9.8.
const CONSOLE_HEARTBEAT_FILE: &str = "console-heartbeat";

#[derive(rust_embed::RustEmbed)]
#[folder = "viewer/"]
struct Assets;

/// Daemon configuration (env + defaults).
#[derive(Clone)]
pub struct FlagbridgeConfig {
    pub bind: SocketAddr,
    pub dir: PathBuf,
    /// The console login password. If unset, a random one is generated and logged
    /// (a bare clone still runs; no committed default — mirrors the bridge gate).
    pub password: String,
    pub client_id: String,
    /// The fleet Slack channel ids for the pinned digest (S5.6). Both must be set
    /// (and a Slack token present in `dir`) for the digest task to run.
    pub slack_ask: Option<String>,
    pub slack_inform: Option<String>,
    /// `#nostromo-bus` channel (name or id) for the Flag XO's `post_bus` + the fleet
    /// lease (§9.4.4). Defaults to `nostromo-bus` when the Slack sink is wired.
    pub slack_bus: Option<String>,
    /// The bearer token guarding the flag-bridge `/mcp` endpoint (S8.4 live). The flagxo
    /// `.mcp.json` presents it as `Authorization: Bearer <token>`. Generated + logged if
    /// unset (mirrors the console password); the flagxo session env must carry the same
    /// value as `FLAGBRIDGE_MCP_TOKEN`.
    pub mcp_token: String,
    /// The Flag XO runtime home (cwd for the headless `claude`, laid down by
    /// `install-flagxo-home.sh`). `None` → the driver is NOT launched (the console + MCP
    /// still serve). S8.5 (the operator `flagxo` login) sets it.
    pub flagxo_home: Option<String>,
    /// Launch the Flag XO headless driver (needs `flagxo_home` + a real `claude`). Off by
    /// default so the console runs standalone until the operator opts in.
    pub flagxo_enable: bool,
    /// Per-ship health-probe cadence in ms (default 30 000). A black-holed ship goes DARK
    /// after three consecutive failures (§9.4.4).
    pub poll_interval_ms: u64,
}

impl FlagbridgeConfig {
    pub fn from_env() -> Self {
        let bind = std::env::var("FLAGBRIDGE_BIND")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or_else(|| "127.0.0.1:8930".parse().unwrap());
        let dir = std::env::var("NOSTROMO_REVIEW_FLAGBRIDGE_DIR")
            .map(PathBuf::from)
            .unwrap_or_else(|_| {
                let home = std::env::var("HOME").unwrap_or_else(|_| ".".into());
                PathBuf::from(home).join(".nostromo-review-flag")
            });
        let password = match std::env::var("FLAGBRIDGE_PASS") {
            Ok(p) if !p.is_empty() => p,
            _ => {
                let p = random_hex(12);
                tracing::warn!("FLAGBRIDGE_PASS unset — generated an unpublished password");
                p
            }
        };
        // The console's identity must OUTLIVE the process. The ship binds a Docking Code
        // to the first client_id that presents it and refuses every other one after that
        // (`broker/src/pairing.rs`: `Some(_) => Err(ConsumeError::BoundElsewhere)`). A
        // freshly-generated id on every start therefore means the console can never
        // re-present a credential it already holds — the durable dock store would restore
        // perfectly and every re-dock would still be rejected. So: the env wins if set,
        // else the id is read from `<dir>/client-id`, else generated once and written
        // there (0600, atomic).
        let client_id = match std::env::var("FLAGBRIDGE_CLIENT_ID") {
            Ok(v) if !v.is_empty() => v,
            _ => stable_client_id(&dir),
        };
        let slack_ask = std::env::var("FLAGBRIDGE_FLEET_ASK")
            .ok()
            .filter(|s| !s.is_empty());
        let slack_inform = std::env::var("FLAGBRIDGE_FLEET_INFORM")
            .ok()
            .filter(|s| !s.is_empty());
        let slack_bus = std::env::var("FLAGBRIDGE_FLEET_BUS")
            .ok()
            .filter(|s| !s.is_empty());
        let mcp_token = match std::env::var("FLAGBRIDGE_MCP_TOKEN") {
            Ok(t) if !t.is_empty() => t,
            _ => {
                let t = random_hex(24);
                tracing::warn!(
                    "FLAGBRIDGE_MCP_TOKEN unset — generated one; set it in the flagxo .mcp.json env"
                );
                t
            }
        };
        let flagxo_home = std::env::var("FLAGBRIDGE_FLAGXO_HOME")
            .ok()
            .filter(|s| !s.is_empty());
        let flagxo_enable = matches!(
            std::env::var("FLAGBRIDGE_FLAGXO").ok().as_deref(),
            Some("1") | Some("true")
        );
        let poll_interval_ms = std::env::var("FLAGBRIDGE_POLL_MS")
            .ok()
            .and_then(|s| s.parse().ok())
            .unwrap_or(30_000);
        FlagbridgeConfig {
            bind,
            dir,
            password,
            client_id,
            slack_ask,
            slack_inform,
            slack_bus,
            mcp_token,
            flagxo_home,
            flagxo_enable,
            poll_interval_ms,
        }
    }
}

fn random_hex(bytes: usize) -> String {
    use rand::RngCore;
    let mut b = vec![0u8; bytes];
    rand::thread_rng().fill_bytes(&mut b);
    hex::encode(b)
}

// ---- per-ship state + the fleet manager -------------------------------------

struct ShipState {
    /// RFC 3339 of the FIRST successful dock of this ship (carried over from the
    /// durable record, so it survives a console restart rather than resetting).
    ///
    /// This is the only clock a ship that never speaks has. `summary_age_ms` is null
    /// for it — there is no summary to age — and `last_seen_ms` keeps ticking because
    /// the LINK is fine, so without this a ship docked six hours ago that never
    /// reported looked exactly like one docked thirty seconds ago. That is how a
    /// silent ship stops being noticeable.
    docked_at: Option<String>,
    endpoint: String,
    nickname: Option<String>,
    identity: Option<Identity>,
    summary: Option<Summary>,
    roster: Vec<PaneSummary>,
    /// The ship's slot inventory (`GET /api/slots` on its bridge). Refreshed on the same
    /// authenticated cadence as the summary; a failed or empty read never replaces what we
    /// hold, so a transient 404 cannot blank a real count.
    slots: Option<crate::adapter::SlotsView>,
    /// Per-account Max usage (5h / weekly %) from the ship's OWN broker `GET /api/usage`
    /// via `adapter.usage()` -> [`crate::model::UsageView`]. Refreshed on the same
    /// authenticated cadence as the summary and slots, and by the SAME rule: only a
    /// successful read replaces what we hold, so a transient failure never blanks a real
    /// number. Surfaced on the ship object (`/api/fleet`) so the per-tile usage bar has
    /// data. `None` until the first successful read.
    usage: Option<crate::model::UsageView>,
    health: Health,
    /// S11 CONNECTED CLIENTS: the ship's OWN list of everyone attached to its fan-out
    /// (`{t:"clients"}`, frozen flag-wire v1). The bridge registers every WS connection —
    /// browser viewers AND consoles — so this console is one of these rows. Folded from a
    /// frame `run_ship` used to drop; console-only, no wire change.
    clients: Vec<ClientInfo>,
    /// This console's id within `clients`, from the ship's `whoami` frame. `None` until
    /// the stream comes up (or on a legacy bridge that sends no `whoami`) — in which case
    /// the viewer must NOT guess which row is itself.
    my_client_id: Option<u64>,
    /// §9.8 / runbook 09 — a console we did NOT dock is bound to this ship. Derived by
    /// `poll_ship_health` from the ship's active-pairings list (`adapter.list_consoles()` ->
    /// `GET /api/pairing/clients/active`): true when any bound `client_id` is not this console's
    /// own (`crate::fleet::foreign_console_present`). Surfaced on the card so `ranking.mjs` raises
    /// the "new console paired" attention row — the alert that had no set-true path before. Only a
    /// successful pairings read updates it (same rule as summary/slots), so a transient failure
    /// never blanks or fabricates the signal. `false` until the first successful read.
    new_console_paired: bool,
    adapter: Arc<BridgeAdapter>,
    /// Consecutive failed health probes — a black-holed ship is DARK within three
    /// (§9.4.4). Incremented by `poll_ship_health`, read by `classify_harness`.
    failed_polls: u32,
    /// Bounded tail of recent per-worker output + bus events for the drill-in feed
    /// (S6 Stage 2a). Folded from the `out`/`bus` flag-wire frames `run_ship` used to
    /// drop; console-only, no wire change.
    activity: crate::activity::ActivityLog,
    /// Per-pane live output buffer + fan-out for the drill-in SHIP terminal (S6.4). Fed
    /// from the same `snap`/`out` stream; a browser WS replays the tail then streams live.
    screens: Arc<crate::screen::PaneScreens>,
    /// The ship's own background tasks (`run_ship` + `poll_ship_health`). Kept INSIDE
    /// the state so the `ships` map entry is the single atomic registration: whoever
    /// removes the entry (undock, same-id re-dock) holds exactly the tasks to abort.
    tasks: Vec<tokio::task::JoinHandle<()>>,

    // ---- OP-15 link freshness -------------------------------------------------
    // `health` above is a LATCHED value: it changes only when the stream says so. On
    // 2026-09-06 that is precisely how the console rendered a confident `online` over a
    // ship it had not read in 47 minutes — the value was written once at dock and nothing
    // ever contradicted it. The four fields below are the evidence `link_view` derives
    // the DISPLAYED state from, so "online" now has to be earned every poll.
    /// Epoch-ms of the last inbound flag-wire frame of any kind.
    last_frame_ms: i64,
    /// Epoch-ms of the last heartbeat round trip (`ping`→`pong`). Proof the ship is
    /// ANSWERING, which an open socket is not.
    last_pong_ms: Option<i64>,
    /// Last measured heartbeat RTT.
    rtt_ms: u32,
    /// When the CURRENT flag-wire link came up; `None` while it is down. The bridge
    /// replays the ship's whole question set on a new connection, so this also dates the
    /// backfill: questions confirmed at or after it are corroborated by this link.
    stream_up_ms: Option<i64>,
    /// Epoch-ms of the last SUCCESSFUL authenticated read (the health probe's
    /// `GET /api/identity`, which carries the console's credential).
    last_authed_ok_ms: Option<i64>,
    /// Why the last authenticated read failed, verbatim from the ship or the transport.
    last_authed_err: Option<String>,
    /// The ship's OWN account of its inbox, off the roster frame (OP-15 ship side, #348).
    /// Authoritative where present: the console's own set is only what it has RECEIVED,
    /// and the gap between the two is exactly what went unnoticed on 2026-09-06.
    ship_inbox: Option<crate::inbox::ShipInbox>,
}

/// How many consecutive failed authenticated probes make a ship DARK (§9.4.4).
const DARK_AFTER_FAILED_POLLS: u32 = 3;

/// A reconnect replay is considered complete this long after the link came up. The
/// bridge's `send_initial` writes the roster, then every question the ship holds, then
/// the pane snapshots, with no end-of-replay marker; rather than guess at a marker the
/// console simply refuses to call the inbox authoritative until the burst has had time to
/// land. Until then the ship's inbox reads `syncing`, never `0`.
const REPLAY_SETTLE_MS: i64 = 1_500;

/// What the console can HONESTLY say about one ship right now — derived every time it is
/// asked, never latched.
#[derive(Clone, Debug, PartialEq, Eq)]
struct LinkView {
    /// The card's `health` enum string.
    health: &'static str,
    /// Can the console currently read this ship? Gates every "known" claim below.
    reachable: bool,
    /// True when the console is showing data it has not been able to refresh.
    stale: bool,
    /// Whether the question set for this ship can be trusted right now (B5): the link is
    /// up, its replay has landed, and authenticated reads are succeeding.
    inbox_known: bool,
    /// `live` | `syncing` | `unknown` — the one field a UI or an oracle can switch on.
    inbox_state: &'static str,
    /// Plain English, for the operator and the alert.
    reason: String,
    /// Epoch-ms we last had ANY evidence this ship was alive.
    last_seen_ms: Option<i64>,
}

/// Derive the ship's link state from evidence, in precedence order.
///
/// The ordering matters and is the whole OP-15 correction: a credential refusal outranks
/// everything (we are not paired), failing AUTHENTICATED reads outrank a live socket (an
/// unauthenticated liveness signal must never mask an authed read that is failing), and a
/// link that is up but not yet replayed is `syncing`, never `live`. Only a ship that is
/// answering on both the socket AND the authenticated path reports `online`.
fn link_view(s: &ShipState, now: i64) -> LinkView {
    let last_seen_ms = [
        s.last_authed_ok_ms,
        s.last_pong_ms,
        Some(s.last_frame_ms).filter(|v| *v > 0),
    ]
    .into_iter()
    .flatten()
    .max();

    // 0. The ship's own background tasks have stopped. `run_ship` ends for good on a
    //    revoked credential, and a panic anywhere in it ends the task with no health
    //    event at all — in which case the LATCHED health stays exactly as it was, which
    //    for a ship that was working is `online`. A ship whose event loop is dead is
    //    receiving nothing, whatever the last frame said.
    if !s.tasks.is_empty() && s.tasks.iter().any(|t| t.is_finished()) {
        return LinkView {
            health: "link-lost",
            reachable: false,
            stale: true,
            inbox_known: false,
            inbox_state: "unknown",
            reason: "this ship's event loop has stopped — the console is no longer receiving anything from it".into(),
            last_seen_ms,
        };
    }

    // 1. The ship refused our credential. Nothing else can be true over the top of it.
    if let Health::Unpaired { .. } = s.health {
        return LinkView {
            health: "unpaired",
            reachable: false,
            stale: true,
            inbox_known: false,
            inbox_state: "unknown",
            reason: "the ship refused this console's credential — re-dock it".into(),
            last_seen_ms,
        };
    }

    // 2. Authenticated reads are failing. This is the signal that was being ignored:
    //    `poll_ship_health` counted the failures and nothing displayed them.
    if s.failed_polls >= DARK_AFTER_FAILED_POLLS {
        let why = s
            .last_authed_err
            .clone()
            .unwrap_or_else(|| "no reply".into());
        return LinkView {
            health: "link-lost",
            reachable: false,
            stale: true,
            inbox_known: false,
            inbox_state: "unknown",
            reason: format!(
                "{} consecutive authenticated reads failed ({why}) — this console cannot see the ship",
                s.failed_polls
            ),
            last_seen_ms,
        };
    }
    if s.failed_polls > 0 {
        let why = s
            .last_authed_err
            .clone()
            .unwrap_or_else(|| "no reply".into());
        return LinkView {
            health: "degraded",
            reachable: false,
            stale: true,
            inbox_known: false,
            inbox_state: "unknown",
            reason: format!(
                "the last authenticated read failed ({why}) — showing the last state this console could read"
            ),
            last_seen_ms,
        };
    }

    // 3. The flag-wire stream is down (dropped, or never came up).
    let Some(up_at) = s.stream_up_ms else {
        return LinkView {
            health: "link-lost",
            reachable: false,
            stale: true,
            inbox_known: false,
            inbox_state: "unknown",
            reason: "the flag-wire link is down — reconnecting".into(),
            last_seen_ms,
        };
    };

    // 4. The link is up but its replay has not landed yet.
    if now.saturating_sub(up_at) < REPLAY_SETTLE_MS {
        return LinkView {
            health: "degraded",
            reachable: true,
            stale: true,
            inbox_known: false,
            inbox_state: "syncing",
            reason: "the link has just come up — reading the ship's pending questions".into(),
            last_seen_ms,
        };
    }

    // 5. A broker-offline `Degraded` reported by the ship itself.
    if matches!(s.health, Health::Degraded) {
        return LinkView {
            health: "degraded",
            reachable: true,
            stale: false,
            inbox_known: ship_inbox_is_fresh(s),
            inbox_state: if ship_inbox_is_fresh(s) {
                "live"
            } else {
                "unknown"
            },
            reason: "the ship reports its broker is offline".into(),
            last_seen_ms,
        };
    }

    // 6. THE INCIDENT SHAPE: socket up, authenticated reads fine — and a Mission summary
    //    45 minutes old. Everything the link can tell us is healthy, and the ship has
    //    still not said anything for three quarters of an hour. Rendering that as `online`
    //    is presenting silence as health, which is what the operator was shown. The rule
    //    (summary older than three `/tick` cadences) is `fleet::derive_health`'s, called
    //    here rather than re-stated so there is one definition of stale.
    let summary_age_secs = s
        .summary
        .as_ref()
        .and_then(|sm| summary_age_ms_at(&sm.generated_at, now))
        .map(|ms| ms / 1000);
    let derived = crate::fleet::derive_health(
        crate::fleet::LinkStatus::Connected,
        true,
        summary_age_secs,
        CADENCE_SECS,
        Some(s.rtt_ms),
        crate::model::LinkPath::Direct,
    );
    if matches!(derived, Health::Degraded) {
        let mins = summary_age_secs.unwrap_or(0) / 60;
        return LinkView {
            health: "degraded",
            reachable: true,
            stale: true,
            // The link is up and answering, so a FRESH ship-side inbox block is still
            // trustworthy even though the ship's summary has gone quiet. Without one, the
            // console cannot vouch for a ship that has stopped reporting.
            inbox_known: ship_inbox_is_fresh(s),
            inbox_state: if ship_inbox_is_fresh(s) { "live" } else { "unknown" },
            reason: format!(
                "the ship has not reported for {mins} minutes — the link is up but its XO has gone quiet"
            ),
            last_seen_ms,
        };
    }

    // 7. The link is healthy — but if the SHIP has told us it cannot read its own inbox,
    //    the console cannot vouch for a count either, however good the link is. Trusting
    //    the link here would reintroduce the incident one hop upstream.
    if !ship_inbox_known(s) {
        let quiet = s
            .ship_inbox
            .as_ref()
            .and_then(|i| i.stale_for_ms)
            .map(human_ms)
            .unwrap_or_else(|| "some time".into());
        return LinkView {
            health: "degraded",
            reachable: true,
            stale: true,
            inbox_known: false,
            inbox_state: "unknown",
            reason: format!(
                "the ship has not been able to read its own question store for {quiet} — its pending count is unknown, not zero"
            ),
            last_seen_ms,
        };
    }

    LinkView {
        health: "online",
        reachable: true,
        stale: false,
        inbox_known: true,
        inbox_state: "live",
        reason: String::new(),
        last_seen_ms,
    }
}

/// Whether a COUNT for this ship can be stood behind, as far as the ship itself is
/// concerned. An older bridge sends no block at all, and the console then falls back to
/// its own received set — which the healthy link does vouch for. A block that says
/// `fresh:false` is the ship telling us it could not read its own store, and that must
/// make the console's number unknown too.
fn ship_inbox_known(s: &ShipState) -> bool {
    s.ship_inbox
        .as_ref()
        .is_none_or(|i| i.fresh && i.open.is_some())
}

/// The number of OPEN questions to report for a ship.
///
/// The ship's own figure wins when its bridge vouched for it, because the console's set is
/// only what it has managed to RECEIVE — and a ship's replay is best-effort on the ship's
/// side, so "I have received none" and "there are none" are different statements. Falls
/// back to the console's own count for an older bridge that sends no block.
fn authoritative_open(s: &ShipState, console_count: usize) -> Option<usize> {
    match s.ship_inbox.as_ref() {
        Some(i) if i.fresh => i.open.map(|n| n as usize),
        Some(_) => None, // the ship tried to tell us and could not — that is an UNKNOWN
        None => Some(console_count),
    }
}

/// Question ids the ship says are open that the console has NOT received.
///
/// This is the detector for a hole with no other signal: a ship's reconnect replay is
/// best-effort on the SHIP's side, so if its bridge's own broker read fails at that moment
/// the console gets a roster and no questions — no error, no retry, and the console would
/// report the resulting undercount as fact. Comparing the ship's `open_ids` against what
/// the console actually holds turns that silent gap into a named list.
///
/// Empty when the ship is too old to send `open_ids`, or has not vouched for them.
fn missing_question_ids(s: &ShipState, inbox: &FleetInbox) -> Vec<String> {
    let Some(ship_inbox) = s.ship_inbox.as_ref().filter(|i| i.fresh) else {
        return vec![];
    };
    let Some(ids) = ship_inbox.open_ids.as_ref() else {
        return vec![];
    };
    ids.iter()
        .filter(|id| inbox.get(id).is_none_or(|q| !q.is_open()))
        .cloned()
        .collect()
}

/// Whether the ship itself has vouched for its inbox recently (OP-15 ship side, #348).
/// An older bridge sends no block at all, which is not a vouch.
fn ship_inbox_is_fresh(s: &ShipState) -> bool {
    s.ship_inbox
        .as_ref()
        .is_some_and(|i| i.fresh && i.open.is_some())
}

/// A no-op [`CertSource`] for the plaintext transport — never called while
/// `verify_pin=false` (the pin check is deferred with the wss transport).
struct NoCert;
#[async_trait]
impl CertSource for NoCert {
    async fn peer_spki(&self, _endpoint: &str) -> Result<Vec<u8>, CertError> {
        Ok(vec![])
    }
}

/// The console's fleet: one adapter per docked ship, a shared question inbox, the
/// audit log.
pub struct FleetManager {
    /// The live registrations. This map is the SINGLE atomic unit of registration: a
    /// `ShipState` carries its own background tasks, so removing (or displacing) an
    /// entry hands the remover exactly the tasks to abort (P1-server §9.4 item 4).
    ships: DashMap<String, Arc<Mutex<ShipState>>>,
    inbox: Arc<Mutex<FleetInbox>>,
    audit: AuditLog,
    client_id: String,
    /// Per-ship health-probe cadence (default 30 s; tests use a short one).
    poll_interval: Duration,
    /// Flag-wire heartbeat timing applied to every ship's adapter: `(heartbeat, idle
    /// limit, silent limit)`. Overridable so a test can exercise the real wedge-detection
    /// path in milliseconds instead of the production minute.
    link_timing: Option<(Duration, Duration, Duration)>,
    /// The DURABLE dock records (decision-4 / DoD-3): every dock / re-dock / undock rewrites
    /// `<dir>/peers.json` atomically and `restore_peers` re-docks them on boot, so a
    /// `systemctl restart` never loses the operator's dock (the in-memory-only store did
    /// exactly that until 2026-09-06). Keyed by instance_id.
    peers: Mutex<std::collections::BTreeMap<String, crate::peers::PersistedPeer>>,
    store: crate::peers::PeerStore,
    /// OP-15 B3: the pending question set on disk, so a restart does not reset the
    /// fleet's outstanding work to "nothing pending". Held behind its own `Arc` (rather
    /// than reached through the manager) so a ship task can persist without holding a
    /// reference back to the manager that owns it.
    inbox_persist: Arc<InboxPersist>,
    /// OP-15 B1/B7: answers the operator has given that the ship has not taken yet.
    /// Bounded, deduped, retried and visible — modelled on the broker's push bus.
    outbox: Mutex<AnswerOutbox>,
    answer_store: AnswerStore,
    /// Question ids whose answer is being POSTed to a ship RIGHT NOW. Two paths deliver
    /// answers — the operator's `POST /api/questions/:id/answer` and the outbox sweeper —
    /// and without this they can be in flight for the same question at the same time, so
    /// the ship is asked twice. Held across the await; entries are removed on completion.
    delivering: Mutex<std::collections::HashSet<String>>,
    /// The Flag XO driver's last self-report, and when THIS CONSOLE received it.
    ///
    /// `None` means this console has not heard from the AI tier since boot — which is
    /// deliberately not the same claim as "it died", so the read reports `ever_seen:
    /// false` beside `console_started_ms` rather than inventing an age (the same
    /// never-reported doctrine as `summary_age_ms_at`).
    ///
    /// Nothing is stored pre-classified. Staleness is computed at READ time from
    /// `received_ms` against the console's own clock, because a stored `state:"live"`
    /// could only ever be written by a *living* driver — so the moment the driver died,
    /// that verdict would freeze on the wall and stay green forever. Absence of evidence
    /// is the signal here, and only a read-time derivation can see an absence.
    flagxo_beat: Mutex<Option<FlagXoBeat>>,
    /// Retained recent RAW Flag XO events, merged from each beat's rolling `recent_events`
    /// window (deduped by the driver's monotonic seq; a driver restart resets the seq
    /// space, detected via `driver_started_ms`). Served at GET /api/flagxo/events so the
    /// wall's Flag XO tile has a live activity feed.
    flagxo_events: Mutex<FlagXoEvents>,
    /// Console boot time, so "never seen" can still carry an age.
    console_started_ms: i64,
}

/// The retained Flag XO raw-event ring plus a dedup cursor. Successive beats carry an
/// OVERLAPPING rolling window, so events are appended only when their monotonic `seq`
/// exceeds `last_seq`. A driver RESTART resets that seq space to 1 (which would otherwise
/// look stale and freeze the feed), detected via a changed `driver_started_ms`.
struct FlagXoEvents {
    ring: std::collections::VecDeque<Value>,
    driver_started_ms: i64,
    last_seq: u64,
}

/// One received Flag XO beat.
pub struct FlagXoBeat {
    /// The CONSOLE's clock at receipt — authoritative for ageing. The driver's own
    /// `sent_at_ms` is echoed inside `body` for diagnosis but is never used to age the
    /// beat: a driver with a skewed or frozen clock must not be able to report itself
    /// fresh.
    pub received_ms: i64,
    /// The driver's payload, kept verbatim and never merged into the top level of the
    /// response, so console-derived fields (`state`, `beat_age_ms`) cannot be spoofed by
    /// the driver's own JSON.
    pub body: Value,
}

/// Holds a question id in the manager's in-flight set for the life of one delivery, and
/// releases it however that delivery ends. `None` from [`InFlight::claim`] means another
/// path is already POSTing this answer — the caller must not send a second one.
struct InFlight<'a> {
    set: &'a Mutex<std::collections::HashSet<String>>,
    id: String,
}

impl<'a> InFlight<'a> {
    fn claim(set: &'a Mutex<std::collections::HashSet<String>>, id: &str) -> Option<InFlight<'a>> {
        if set.lock().unwrap().insert(id.to_string()) {
            Some(InFlight {
                set,
                id: id.to_string(),
            })
        } else {
            None
        }
    }
}

impl Drop for InFlight<'_> {
    fn drop(&mut self) {
        self.set.lock().unwrap().remove(&self.id);
    }
}

/// A docked ship whose Fleet-Inbox the console cannot currently vouch for (OP-15 B5/B6).
struct UnreadableShip {
    instance_id: String,
    label: Option<String>,
    health: &'static str,
    reason: String,
    last_seen_ms: Option<i64>,
    /// The last OPEN count the console could stand behind for this ship.
    open_last_known: usize,
    /// A fresh link still pulling the ship's replay — transient, not a fault, so it makes
    /// the count UNKNOWN without raising an alert.
    syncing: bool,
}

/// A duration in words, for operator-facing alert text ("4m", "2h 10m").
fn human_ms(ms: i64) -> String {
    let secs = ms.max(0) / 1000;
    if secs < 60 {
        return format!("{secs}s");
    }
    let mins = secs / 60;
    if mins < 60 {
        return format!("{mins}m");
    }
    let hours = mins / 60;
    let rem = mins % 60;
    if rem == 0 {
        format!("{hours}h")
    } else {
        format!("{hours}h {rem}m")
    }
}

/// Writes the pending question set to disk whenever it changes (OP-15 B3).
///
/// Separate from [`FleetManager`] on purpose: each ship's event task needs to persist the
/// inbox the moment a question arrives, and handing those tasks an `Arc<FleetManager>`
/// would close a reference cycle (manager → ships → task → manager) that outlives an
/// undock. This owns only what the write needs.
struct InboxPersist {
    store: QuestionStore,
    inbox: Arc<Mutex<FleetInbox>>,
    /// The inbox revision last written — a no-change call is a cheap integer compare, not
    /// a file write.
    saved_revision: Mutex<u64>,
}

impl InboxPersist {
    /// Write the current question set if it has moved since the last write. Called
    /// synchronously on every inbox mutation, so a question that reached the console has
    /// reached the disk before the console reports it.
    fn flush(&self) {
        let (revision, snapshot) = {
            let inbox = self.inbox.lock().unwrap();
            (inbox.revision(), inbox.snapshot_pending())
        };
        let mut saved = self.saved_revision.lock().unwrap();
        if *saved == revision {
            return;
        }
        match self.store.save(&snapshot) {
            Ok(()) => *saved = revision,
            Err(e) => {
                // Loud, and NOT recorded as saved, so the next change retries.
                tracing::error!(
                    path = %self.store.path().display(),
                    error = %e,
                    pending = snapshot.len(),
                    "could not persist the fleet inbox — pending questions will NOT survive a restart"
                );
            }
        }
    }

    fn path(&self) -> &std::path::Path {
        self.store.path()
    }
}

impl FleetManager {
    pub fn new(dir: PathBuf, client_id: String) -> Self {
        let inbox = Arc::new(Mutex::new(FleetInbox::new()));
        FleetManager {
            ships: DashMap::new(),
            inbox: inbox.clone(),
            audit: AuditLog::new(dir.join("audit")),
            client_id,
            poll_interval: Duration::from_secs(30),
            link_timing: None,
            peers: Mutex::new(std::collections::BTreeMap::new()),
            store: crate::peers::PeerStore::new(&dir),
            inbox_persist: Arc::new(InboxPersist {
                store: QuestionStore::new(&dir),
                inbox: inbox.clone(),
                saved_revision: Mutex::new(0),
            }),
            outbox: Mutex::new(AnswerOutbox::new()),
            answer_store: AnswerStore::new(&dir),
            delivering: Mutex::new(std::collections::HashSet::new()),
            flagxo_beat: Mutex::new(None),
            flagxo_events: Mutex::new(FlagXoEvents {
                ring: std::collections::VecDeque::new(),
                driver_started_ms: 0,
                last_seq: 0,
            }),
            console_started_ms: now_ms(),
        }
    }

    /// One word for the Slack heartbeat: what the Flag XO tier is actually doing.
    ///
    /// Distinguishes the two axes the outage proved are independent — `dark` (the driver
    /// is not reporting at all) from `failing` (it is reporting, and every turn it takes
    /// fails). Collapsing those into "up" is what let a dead tier ride under a green line.
    pub fn flagxo_heartbeat_word(&self) -> String {
        let s = self.flagxo_snapshot();
        let state = s["state"].as_str().unwrap_or("dark");
        if state != "live" {
            return state.to_string();
        }
        match s["work"].as_str().unwrap_or("unproven") {
            "yes" => "live".to_string(),
            "no" => "FAILING".to_string(),
            _ => "live?".to_string(),
        }
    }

    /// Backdate the stored beat's RECEIPT time. Test-only: this is how a test ages a
    /// beat without sleeping, and it deliberately touches only the console-side clock —
    /// the field the verdict is actually derived from.
    #[doc(hidden)]
    pub fn set_flagxo_beat_received_for_test(&self, received_ms: i64) {
        if let Some(b) = self.flagxo_beat.lock().unwrap().as_mut() {
            b.received_ms = received_ms;
        }
    }

    /// Record a beat from the Flag XO driver. Stamped with the console's own clock.
    pub fn record_flagxo_beat(&self, body: Value) {
        // Retain the beat's rolling raw-event window, deduped by the driver's monotonic
        // seq. A driver RESTART resets that seq to 1, which would otherwise be <= the last
        // seen seq and be silently dropped (a frozen feed) — so a changed
        // `driver_started_ms` resets the cursor; the old driver's lines stay in the ring as
        // the visible history of the restart.
        if let Some(events) = body.get("recent_events").and_then(Value::as_array) {
            let started = body
                .get("driver_started_ms")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            let mut ev = self.flagxo_events.lock().unwrap();
            if ev.driver_started_ms != started {
                ev.driver_started_ms = started;
                ev.last_seq = 0;
            }
            for e in events {
                let seq = e.get("seq").and_then(Value::as_u64).unwrap_or(0);
                if seq > ev.last_seq {
                    ev.last_seq = seq;
                    ev.ring.push_back(e.clone());
                }
            }
            while ev.ring.len() > FLAGXO_EVENTS_CAP {
                ev.ring.pop_front();
            }
        }
        *self.flagxo_beat.lock().unwrap() = Some(FlagXoBeat {
            received_ms: now_ms(),
            body,
        });
    }

    /// The retained Flag XO raw-event ring, oldest first, for the wall tile's activity
    /// feed. `ok:true` means this READ succeeded — an empty feed is `events:[]`, never an
    /// error (the same stance as `flagxo_snapshot`: absence is data, not a transport fault).
    pub fn flagxo_events_snapshot(&self) -> Value {
        let ev = self.flagxo_events.lock().unwrap();
        json!({
            "ok": true,
            "count": ev.ring.len(),
            "events": ev.ring.iter().cloned().collect::<Vec<_>>(),
        })
    }

    /// The Flag XO's liveness, derived fresh on every read.
    ///
    /// **`ok` reports that this READ succeeded — never that the subject is healthy.** A
    /// dead Flag XO returns `200 {"ok":true,"state":"dark"}`, because the viewer's
    /// `failed()` helper treats `ok:false` as "the request failed" and would render a
    /// transport error instead of the very fact this endpoint exists to show. Confusing
    /// "I could not ask" with "the answer is bad" is how a monitor ends up hiding the
    /// outage it was built to surface.
    pub fn flagxo_snapshot(&self) -> Value {
        let now = now_ms();
        let beat = self.flagxo_beat.lock().unwrap();
        let Some(b) = beat.as_ref() else {
            let age_s = (now - self.console_started_ms) / 1000;
            return json!({
                "ok": true,
                // Never seen is DARK, not LIVE and not unknown — the same collapse
                // `classify_harness` makes for a harness that has never reported.
                "state": "dark",
                "ever_seen": false,
                // Always present, so a consumer never has to special-case this branch —
                // an absent field and a real value are exactly the ambiguity this
                // endpoint exists to remove, and it would be poor form to reintroduce it
                // in the endpoint's own shape.
                "work": "unproven",
                "last_beat_ms": null,
                // null, never 0: a fabricated zero age would read as "just heard from it".
                "beat_age_ms": null,
                "console_started_ms": self.console_started_ms,
                "beat": null,
                "reason": format!("no beat since this console started {age_s}s ago"),
            });
        };
        let age_ms = now - b.received_ms;
        let age_s = age_ms / 1000;
        let state = if age_s > crate::flagxo::beat::BEAT_DARK_SECS {
            "dark"
        } else if age_s > crate::flagxo::beat::BEAT_STALE_SECS {
            "stale"
        } else {
            "live"
        };
        // The beat ARRIVING proves the driver process lives. It does NOT prove the AI
        // tier works — for 21 hours the driver was alive and dispatching while every turn
        // failed. So a fresh beat whose own counters say the turns are failing is called
        // out explicitly here rather than left for a reader to notice.
        let body = &b.body;
        let turns_ok = body.get("turns_ok").and_then(Value::as_u64).unwrap_or(0);
        let consecutive_failures = body
            .get("consecutive_failures")
            .and_then(Value::as_u64)
            .unwrap_or(0);
        let last_turn_ok = body
            .get("last_turn_ok")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        // Is the tier WORKING? Three answers, not two.
        //
        // This was a bool, and on the very first live run it returned `true` for a Flag XO
        // with NO CREDENTIAL AT ALL — because it had not failed a turn yet, having not yet
        // attempted one. That is the same false green this endpoint exists to abolish,
        // reproduced inside the fix. A boolean cannot distinguish "proven working" from
        // "nothing has happened yet", and collapsing those is what makes a fresh corpse
        // look healthy for the first 30 minutes — the exact window a restart lands in.
        //
        // `unproven` is not a hedge: it is the accurate answer between a restart and the
        // first completed turn, and it is what stops a restart from laundering a broken
        // tier into a green one.
        let logged_in = body
            .get("auth")
            .and_then(|a| a.get("logged_in"))
            .and_then(Value::as_bool);
        let work = if state != "live" {
            "unproven"
        } else if consecutive_failures > 0 {
            "no"
        } else if logged_in == Some(false) {
            // Decisive without waiting for a turn: a tier with no credential cannot work,
            // and making the operator wait 30 minutes to be told so is the outage again.
            "no"
        } else if turns_ok > 0 {
            "yes"
        } else {
            "unproven"
        };
        let reason = if state != "live" {
            format!("last beat {age_s}s ago")
        } else if consecutive_failures > 0 {
            format!(
                "beating, but {consecutive_failures} consecutive turns FAILED — the driver \
                 is alive and the AI tier is not working"
            )
        } else if logged_in == Some(false) {
            "beating, but NOT LOGGED IN — no turn can succeed until the credential is fixed \
             (DEPLOY.md §8b)"
                .to_string()
        } else if turns_ok == 0 {
            "beating; no turn has completed successfully yet".to_string()
        } else {
            format!("beat {age_s}s ago")
        };
        json!({
            "ok": true,
            "state": state,
            "ever_seen": true,
            "last_beat_ms": b.received_ms,
            "beat_age_ms": age_ms,
            "console_started_ms": self.console_started_ms,
            // Transport liveness and WORK liveness are two different axes and a single
            // green light cannot carry both. `state` says whether the driver is reporting;
            // `work` says whether its turns are actually completing — yes / no / unproven.
            "work": work,
            "last_turn_ok": last_turn_ok,
            "reason": reason,
            "beat": body.clone(),
        })
    }

    /// Where the durable dock records live (`<dir>/peers.json`).
    pub fn peers_path(&self) -> &std::path::Path {
        self.store.path()
    }

    /// The persisted dock records (instance ids), reachable or not.
    pub fn persisted_peer_ids(&self) -> Vec<String> {
        self.peers.lock().unwrap().keys().cloned().collect()
    }

    fn write_peers(&self) {
        let peers = self.peers.lock().unwrap();
        if let Err(e) = self.store.save(&peers) {
            // never fail a dock over the store — but say so loudly: the dock will not survive a restart
            tracing::error!(path = %self.store.path().display(), error = %e, "could not persist the dock records — this dock will NOT survive a restart");
        }
    }

    /// Record a successful dock durably. A record for the same ENDPOINT under a different
    /// id (a re-provisioned ship) is superseded so it can't keep retrying forever.
    fn remember_peer(&self, peer: crate::peers::PersistedPeer) {
        {
            let mut peers = self.peers.lock().unwrap();
            let stale: Vec<String> = peers
                .iter()
                .filter(|(id, p)| **id != peer.instance_id && p.endpoint == peer.endpoint)
                .map(|(id, _)| id.clone())
                .collect();
            for id in stale {
                peers.remove(&id);
            }
            // keep the first dock time across re-docks
            let docked_at = peers
                .get(&peer.instance_id)
                .and_then(|p| p.docked_at.clone())
                .or(peer.docked_at.clone());
            peers.insert(
                peer.instance_id.clone(),
                crate::peers::PersistedPeer { docked_at, ..peer },
            );
        }
        self.write_peers();
    }

    fn forget_peer(&self, id: &str) -> bool {
        let removed = self.peers.lock().unwrap().remove(id).is_some();
        if removed {
            self.write_peers();
        }
        removed
    }

    /// Boot: load `peers.json` into the durable map FIRST (so any dock/undock that happens
    /// while a ship is still unreachable never drops it from the file), then re-dock each
    /// record in the background, retrying an unreachable ship every poll interval (min 5 s)
    /// until it answers. Returns how many records were loaded.
    pub fn restore_peers(self: &Arc<Self>) -> usize {
        let loaded = self.store.load();
        let n = loaded.len();
        {
            let mut peers = self.peers.lock().unwrap();
            for p in &loaded {
                peers.insert(p.instance_id.clone(), p.clone());
            }
        }
        if n > 0 {
            tracing::info!(path = %self.store.path().display(), ships = n, "restoring docked ships from peers.json");
        }
        for p in loaded {
            let mgr = self.clone();
            tokio::spawn(async move {
                let every = mgr.poll_interval.max(Duration::from_secs(5));
                let mut attempt: u32 = 0;
                loop {
                    // still wanted? (an undock while unreachable removes the record)
                    if !mgr.peers.lock().unwrap().contains_key(&p.instance_id) {
                        return;
                    }
                    let req = DockRequest {
                        endpoint: p.endpoint.clone(),
                        cred_hex: p.cred_hex.clone(),
                        pin: if p.pin.is_empty() {
                            None
                        } else {
                            Some(p.pin.clone())
                        },
                        nickname: p.nickname.clone(),
                        client_label: p.client_label.clone(),
                        // Replay under the id the ship bound this credential to. Without
                        // it the ship answers `cred-bound-elsewhere` and the restored dock
                        // can never succeed — the store would survive the restart and the
                        // dock still would not.
                        client_id: p.client_id.clone(),
                    };
                    match mgr.dock(req).await {
                        Ok(id) => {
                            tracing::info!(ship = %id, endpoint = %p.endpoint, attempt, "restored docked ship");
                            return;
                        }
                        Err(e) => {
                            attempt += 1;
                            if attempt <= 3 || attempt.is_multiple_of(20) {
                                tracing::warn!(endpoint = %p.endpoint, attempt, error = %e, "restored ship unreachable — keeping its dock record, will retry");
                            }
                            tokio::time::sleep(every).await;
                        }
                    }
                }
            });
        }
        n
    }

    /// Override the per-ship health-poll cadence (tests use a short interval so a
    /// black-holed ship reaches DARK within three polls quickly).
    pub fn with_poll_interval(mut self, d: Duration) -> Self {
        self.poll_interval = d;
        self
    }

    /// Override the flag-wire heartbeat timing for every ship (OP-15 B4). Production uses
    /// the [`BridgeConfig`] defaults (20 s ping / 60 s idle / 600 s silent); tests shrink
    /// them so the genuine wedge-detection path runs, rather than being asserted around.
    pub fn with_link_timing(
        mut self,
        heartbeat: Duration,
        idle: Duration,
        silent: Duration,
    ) -> Self {
        self.link_timing = Some((heartbeat, idle, silent));
        self
    }

    /// Dial a ship's bridge over PLAINTEXT (`verify_pin=false`), pair, and start the
    /// per-ship event task. Returns the ship's `instance_id`.
    pub async fn dock(&self, req: DockRequest) -> Result<String, String> {
        // The nk1 code carries `host:port` + the pin. With a pin the daemon dials the
        // SECURE pinned-cert `https`/`wss` transport (the TLS handshake enforces the
        // pin, S5.7); with no pin it falls back to plaintext `http` (legacy / tests).
        let pin = req.pin.clone().unwrap_or_default();
        let base = if req.endpoint.starts_with("http") {
            req.endpoint.clone()
        } else if !pin.is_empty() {
            format!("https://{}", req.endpoint)
        } else {
            format!("http://{}", req.endpoint)
        };
        // The id this dock will present. A restore replays the id the ship already bound
        // the credential to; anything else is refused as `cred-bound-elsewhere`.
        let client_id = req
            .client_id
            .clone()
            .unwrap_or_else(|| self.client_id.clone());
        let mut cfg = BridgeConfig::new(&base, client_id.clone());
        // The pin is enforced by the TLS handshake (pinned config), not the CertSource.
        cfg.verify_pin = false;
        cfg.pin = pin.clone();
        if let Some(label) = &req.client_label {
            cfg.client_label = label.clone();
        }
        if let Some((hb, idle, silent)) = self.link_timing {
            cfg.heartbeat_every = hb;
            cfg.idle_limit = idle;
            cfg.silent_limit = silent;
        }
        let adapter = Arc::new(BridgeAdapter::new(cfg, Arc::new(NoCert)));
        // the replayable dock record (persisted once the pair succeeds — decision-4 / DoD-3)
        let persisted = crate::peers::PersistedPeer {
            instance_id: String::new(),
            endpoint: req.endpoint.clone(),
            cred_hex: req.cred_hex.clone(),
            pin: pin.clone(),
            nickname: req.nickname.clone(),
            client_label: req.client_label.clone(),
            docked_at: Some(now_rfc3339()),
            client_id: Some(client_id.clone()),
        };
        let rec = PairingRecord {
            endpoint: req.endpoint.clone(),
            pin,
            client_id: client_id.clone(),
            credential: Secret::new(req.cred_hex),
            colour: None,
            nickname: req.nickname.clone(),
            order: 0,
        };
        adapter.connect(&rec).await.map_err(|e| e.to_string())?;
        // GHOST-RECORD FIX (operator 2026-09-06): a dock that PAIRED but never IDENTIFIED used
        // to be registered anyway — keyed by endpoint, identity None, health unpaired — a
        // permanent phantom on the wall that made every real dock look "docked but DARK".
        // The ship's bridge only learns a freshly consumed credential on its next (≤1 s)
        // peer-cache refresh, so the first identity() can race it: retry briefly, and if the
        // ship still does not identify, FAIL the dock honestly — nothing registered, nothing
        // persisted, the DOCK panel shows why.
        let mut identity: Option<Identity> = None;
        let mut last_err = String::from("no identity");
        for attempt in 0..8u32 {
            match adapter.identity().await {
                Ok(id) if !id.instance_id.is_empty() => {
                    identity = Some(id);
                    break;
                }
                Ok(_) => last_err = "the ship returned an empty instance_id".to_string(),
                Err(e) => last_err = e.to_string(),
            }
            tracing::debug!(endpoint = %req.endpoint, attempt, error = %last_err, "ship not identified yet after /pair — retrying");
            tokio::time::sleep(Duration::from_millis(400)).await;
        }
        let Some(identity) = identity else {
            tracing::warn!(endpoint = %req.endpoint, error = %last_err, "dock refused: the ship paired but never identified itself — not registering a ghost");
            return Err(format!(
                "paired, but the ship did not identify itself ({last_err}) — not docked; check the ship's bridge and try again"
            ));
        };
        let instance_id = identity.instance_id.clone();
        let identity = Some(identity);

        // The dock clock. A record restored from peers.json already carries the time of
        // its FIRST dock, and `restore_peers` inserts it before replaying the dock — so
        // reusing it here means a console restart does not reset the age and hide a ship
        // that has been silent for hours. Only a genuinely new dock starts the clock.
        let docked_at = self
            .peers
            .lock()
            .unwrap()
            .get(&instance_id)
            .and_then(|p| p.docked_at.clone())
            .or_else(|| Some(now_rfc3339()));

        let ship = Arc::new(Mutex::new(ShipState {
            docked_at,
            endpoint: req.endpoint.clone(),
            nickname: req.nickname,
            identity,
            summary: None,
            roster: vec![],
            slots: None,
            usage: None,
            clients: vec![],
            my_client_id: None,
            new_console_paired: false,
            health: Health::Online {
                rtt_ms: 0,
                path: crate::model::LinkPath::Direct,
            },
            adapter: adapter.clone(),
            failed_polls: 0,
            activity: crate::activity::ActivityLog::default(),
            screens: Arc::new(crate::screen::PaneScreens::new()),
            tasks: vec![],
            // The dock's own `identity()` above IS an authenticated read, and it just
            // succeeded — that is the ship's first (and, until the stream comes up, only)
            // evidence of life. The stream is NOT up yet, so the inbox reads `syncing`.
            last_frame_ms: 0,
            last_pong_ms: None,
            rtt_ms: 0,
            stream_up_ms: None,
            last_authed_ok_ms: Some(now_ms()),
            last_authed_err: None,
            ship_inbox: None,
        }));
        let _ = self.audit.append(&crate::audit::AuditRow::pairing(
            crate::audit::AuditKind::Pair,
            req.client_label,
        ));

        // Spawn the ship's tasks BEFORE publishing it and keep the handles INSIDE the
        // ShipState, so the `ships` map is the single atomic registration: whatever
        // entry a concurrent `undock` (or a same-id re-dock) removes carries exactly
        // the tasks keeping it alive — a stream can never outlive its registration.
        let inbox = self.inbox.clone();
        let persist = self.inbox_persist.clone();
        let on_inbox_change: Arc<dyn Fn() + Send + Sync> = Arc::new(move || persist.flush());
        let t_run = tokio::spawn(run_ship(
            ship.clone(),
            inbox,
            adapter.clone(),
            on_inbox_change,
        ));
        // Health probe (§9.4.4: DARK within three failed polls).
        let t_poll = tokio::spawn(poll_ship_health(ship.clone(), adapter, self.poll_interval));
        ship.lock().unwrap().tasks = vec![t_run, t_poll];
        if let Some(old) = self.ships.insert(instance_id.clone(), ship) {
            // A re-dock of the same id replaces — and aborts — the previous pair.
            abort_ship_tasks(&old);
        }
        // durable: the dock now survives a restart (peers.json, atomic, 0600)
        self.remember_peer(crate::peers::PersistedPeer {
            instance_id: instance_id.clone(),
            ..persisted
        });
        Ok(instance_id)
    }

    /// Undock a ship (P1-server, §9.4 item 4): drop its live registration so it
    /// disappears from `fleet_snapshot`, stop its background tasks, and write an
    /// `undock` audit row (who / ship id / label). Control-scope only — the same gate
    /// as `/control` (a `view` console is refused). Idempotent: a second call is
    /// `Unknown`. Nothing on disk (audit rows, evidence) is deleted — only the
    /// in-memory registration.
    pub fn undock(&self, id: &str, who: &str) -> Result<Option<String>, UndockError> {
        // ONE atomic map op: the entry is removed only if it passes the scope gate, so
        // the entry we checked is the entry we removed (no TOCTOU against a re-dock).
        let removed = self.ships.remove_if(id, |_, ship| {
            let s = ship.lock().unwrap();
            matches!(s.adapter.scope(), Some(Scope::Control) | Some(Scope::Xo))
        });
        let Some((_, ship)) = removed else {
            if self.ships.contains_key(id) {
                return Err(UndockError::ViewScope);
            }
            // A persisted dock whose ship is unreachable right now (still retrying from
            // restore) has no live registration — an explicit undock must still forget it,
            // or it would come back on the next boot.
            let persisted_label = self
                .peers
                .lock()
                .unwrap()
                .get(id)
                .map(|p| p.nickname.clone().unwrap_or_else(|| p.endpoint.clone()));
            if let Some(label) = persisted_label {
                self.forget_peer(id);
                let _ = self.audit.append(&crate::audit::AuditRow::undock(
                    Some(who.to_string()),
                    id,
                    Some(label.clone()),
                ));
                return Ok(Some(label));
            }
            return Err(UndockError::Unknown);
        };
        let label = ship_label(&ship.lock().unwrap());
        // durable: the undock survives a restart too
        self.forget_peer(id);
        // Stop the tasks that were keeping it alive — they are the ones recorded in the
        // very entry we just removed.
        abort_ship_tasks(&ship);
        // Its Fleet-Inbox questions go with it: with the stream gone nothing could ever
        // answer or resolve them (they would sit open for the daemon's lifetime).
        let dropped = self.inbox.lock().unwrap().remove_ship(id);
        if !dropped.is_empty() {
            self.inbox_persist.flush();
            tracing::info!(ship = id, questions = ?dropped, "undock dropped the ship's inbox questions");
        }
        // …and so do any answers queued for it: with the ship undocked there is nothing
        // left to deliver them to.
        {
            let mut ob = self.outbox.lock().unwrap();
            let orphans: Vec<String> = ob
                .all()
                .iter()
                .filter(|p| p.instance_id == id)
                .map(|p| p.question_id.clone())
                .collect();
            for q in &orphans {
                ob.remove(q);
            }
            if !orphans.is_empty() {
                drop(ob);
                self.persist_outbox();
                tracing::warn!(ship = id, answers = ?orphans, "undock dropped queued answers for that ship");
            }
        }
        let _ = self.audit.append(&crate::audit::AuditRow::undock(
            Some(who.to_string()),
            id,
            label.clone(),
        ));
        Ok(label)
    }

    /// Route an answer to the ship that owns the question (§9.6.1).
    ///
    /// OP-15 B1/B7 — **an answer is delivered or visibly queued, never dropped.** Before
    /// this, an answer given while the ship was unreachable returned an error and was
    /// gone: the operator had typed it, the console had shown a failure, and the question
    /// stayed open with no record that anyone had decided anything. A LINK failure now
    /// enqueues the answer in the durable outbox (bounded, deduped by question id,
    /// retried by the sweeper, listed in `/api/questions`), exactly as the broker's push
    /// bus queues an undeliverable bus event.
    ///
    /// A failure that retrying cannot fix — the ship refused the answer, or this console
    /// is view-scope — is still an immediate error. Queueing those would be theatre.
    pub async fn answer(
        &self,
        id: &str,
        text: &str,
        option_key: Option<u8>,
    ) -> Result<AnswerOutcome, String> {
        let owner = {
            let inbox = self.inbox.lock().unwrap();
            inbox.get(id).map(|q| q.instance_id.clone())
        };
        let owner = owner.ok_or_else(|| "unknown, answered, or expired question".to_string())?;
        let adapter = {
            match self.ships.get(&owner) {
                Some(ship) => {
                    let s = ship.value().lock().unwrap();
                    Some(s.adapter.clone())
                }
                // The question's ship is not docked right now — a restored question whose
                // ship has not come back yet. That is a LINK problem, so it queues.
                None => None,
            }
        };
        // If the sweeper is already POSTing this same answer, do not send a second one —
        // queue this text instead and let the retry carry the operator's latest word.
        let claim = InFlight::claim(&self.delivering, id);
        let failure = match (adapter, claim.is_some()) {
            (_, false) => "a delivery for this question is already in flight".to_string(),
            (None, _) => "ship not docked".to_string(),
            (Some(a), _) => match a.answer_question(id, text, option_key).await {
                Ok(()) => {
                    // Delivered. Drop any earlier queued attempt for the same question.
                    let had_queued = self.outbox.lock().unwrap().remove(id).is_some();
                    if had_queued {
                        self.persist_outbox();
                    }
                    tracing::info!(question = %id, ship = %owner, "answer accepted by the ship");
                    return Ok(AnswerOutcome::Delivered);
                }
                Err(r) if is_retryable(&r) => r.to_string(),
                Err(r) => return Err(r.to_string()),
            },
        };
        drop(claim);
        let entry = self.queue_answer(&owner, id, text, option_key, &failure);
        tracing::warn!(
            question = %id,
            ship = %owner,
            error = %failure,
            attempts = entry.attempts,
            "the ship did not take the answer — QUEUED for retry, not dropped"
        );
        Ok(AnswerOutcome::Queued {
            reason: failure,
            queued_at_ms: entry.queued_at_ms,
        })
    }

    /// Put an answer in the durable outbox (or supersede the one already there).
    fn queue_answer(
        &self,
        owner: &str,
        id: &str,
        text: &str,
        option_key: Option<u8>,
        error: &str,
    ) -> PendingAnswer {
        let now = now_ms();
        let entry = {
            let mut ob = self.outbox.lock().unwrap();
            let attempts = ob.get(id).map(|p| p.attempts).unwrap_or(0) + 1;
            ob.enqueue(PendingAnswer {
                question_id: id.to_string(),
                instance_id: owner.to_string(),
                text: text.to_string(),
                option_key,
                queued_at_ms: now,
                attempts,
                last_attempt_ms: now,
                last_error: error.to_string(),
            })
        };
        self.persist_outbox();
        entry
    }

    /// Persist the answer outbox. Loud on failure — a queued answer that is not on disk
    /// is one restart away from being the silent drop this whole change exists to remove.
    fn persist_outbox(&self) {
        let snapshot = self.outbox.lock().unwrap().snapshot();
        if let Err(e) = self.answer_store.save(&snapshot) {
            tracing::error!(
                path = %self.answer_store.path().display(),
                error = %e,
                pending = snapshot.len(),
                "could not persist the answer outbox — queued answers will NOT survive a restart"
            );
        }
    }

    /// Start the manager's own background work (OP-15 B1/B6). Called by [`run`], and by
    /// any other owner of a `FleetManager` — the retry that makes a queued answer more
    /// than a list, and the alarm that makes an unreadable ship audible, belong to the
    /// manager's lifecycle, not to one particular way of starting the daemon.
    ///
    /// Idempotent in effect: calling it twice merely sweeps twice as often.
    pub fn start_background(self: &Arc<Self>) {
        // The answer sweeper. Same shape as the broker bus's: a short timer that retries
        // every queued item whose target is reachable again.
        tokio::spawn({
            let mgr = self.clone();
            async move {
                let mut ticker = tokio::time::interval(ANSWER_SWEEP_INTERVAL);
                ticker.tick().await;
                loop {
                    ticker.tick().await;
                    mgr.sweep_answers().await;
                }
            }
        });
        // The alarm. The failure this whole change exists to remove was SILENT: the
        // console knew it had not read a ship, and said so nowhere. Every minute,
        // anything it cannot vouch for is written to the log at WARN.
        tokio::spawn({
            let mgr = self.clone();
            async move {
                let mut ticker = tokio::time::interval(INBOX_WATCH_INTERVAL);
                ticker.tick().await;
                loop {
                    ticker.tick().await;
                    for a in mgr.alerts() {
                        let kind = a.get("kind").and_then(Value::as_str).unwrap_or("alert");
                        let msg = a.get("message").and_then(Value::as_str).unwrap_or("");
                        tracing::warn!(alert = kind, "FLEET INBOX: {msg}");
                    }
                }
            }
        });
    }

    /// Boot: re-seat the pending questions and the queued answers (OP-15 B3). Returns
    /// `(questions, answers)` restored.
    pub fn restore_inbox(&self) -> (usize, usize) {
        let stored = self.inbox_persist.store.load();
        let questions = stored.len();
        self.inbox.lock().unwrap().restore(stored);
        // The restored revision is the baseline: nothing has changed yet, so do not
        // rewrite the file until something does.
        *self.inbox_persist.saved_revision.lock().unwrap() = self.inbox.lock().unwrap().revision();

        let pending = self.answer_store.load();
        let answers = pending.len();
        self.outbox.lock().unwrap().restore(pending);
        if questions > 0 || answers > 0 {
            tracing::info!(
                questions,
                answers,
                inbox = %self.inbox_persist.path().display(),
                "restored the fleet inbox — pending work survived the restart"
            );
        }
        (questions, answers)
    }

    /// One sweep of the answer outbox: expire what is too old, then retry every entry
    /// whose ship is docked. Mirrors the broker bus sweeper — a bounded queue plus a
    /// short timer is the whole mechanism.
    pub async fn sweep_answers(&self) {
        let now = now_ms();
        let expired = self.outbox.lock().unwrap().expire(now);
        let due: Vec<PendingAnswer> = self.outbox.lock().unwrap().snapshot();
        let mut changed = !expired.is_empty();
        for p in due {
            let Some(adapter) = self.ships.get(&p.instance_id).map(|ship| {
                let s = ship.value().lock().unwrap();
                s.adapter.clone()
            }) else {
                continue; // ship still not docked — keep waiting, keep showing it
            };
            // The operator may be POSTing this same answer right now; one send, not two.
            let Some(_claim) = InFlight::claim(&self.delivering, &p.question_id) else {
                continue;
            };
            match adapter
                .answer_question(&p.question_id, &p.text, p.option_key)
                .await
            {
                Ok(()) => {
                    self.outbox.lock().unwrap().remove(&p.question_id);
                    changed = true;
                    tracing::info!(
                        question = %p.question_id,
                        waited_ms = now.saturating_sub(p.queued_at_ms),
                        "queued answer delivered on retry"
                    );
                }
                Err(r) if is_retryable(&r) => {
                    self.outbox
                        .lock()
                        .unwrap()
                        .note_failure(&p.question_id, now, &r.to_string());
                    changed = true;
                }
                Err(r) => {
                    // The ship has refused it for good (already answered, expired,
                    // view-scope). Stop retrying, but say so — never silently.
                    self.outbox.lock().unwrap().remove(&p.question_id);
                    changed = true;
                    tracing::warn!(
                        question = %p.question_id,
                        reason = %r,
                        "the ship permanently refused a queued answer — dropping it from the outbox"
                    );
                }
            }
        }
        if changed {
            self.persist_outbox();
        }
    }

    /// Queued answers, for the API and for tests.
    pub fn pending_answers(&self) -> Vec<PendingAnswer> {
        self.outbox.lock().unwrap().snapshot()
    }

    /// How many docked ships the console currently cannot vouch for (drives the digest's
    /// "I cannot know" caveat and the watch task's alarm).
    pub fn unreadable_count(&self) -> usize {
        let now = now_ms();
        let inbox = self.inbox.lock().unwrap();
        self.unreadable_ships(&inbox, now)
            .iter()
            .filter(|u| !u.syncing)
            .count()
    }

    /// The live Fleet-Inbox alerts (OP-15 B6), for the watch task and for tests.
    pub fn alerts(&self) -> Vec<Value> {
        let now = now_ms();
        let inbox = self.inbox.lock().unwrap();
        let outbox = self.outbox.lock().unwrap();
        let unreadable = self.unreadable_ships(&inbox, now);
        self.inbox_alerts(&inbox, &unreadable, &outbox, now)
    }

    /// The scope the ship granted this console at pair (`view`/`control`/`xo`), or `None`
    /// if not docked. Drives the drill-in arm-to-type gate (S6 Stage 2b).
    pub fn ship_scope(&self, id: &str) -> Option<Scope> {
        let ship = self.ships.get(id)?;
        let s = ship.value().lock().unwrap();
        s.adapter.scope()
    }

    /// The per-pane live output buffer for a docked ship — the drill-in SHIP terminal's WS
    /// reads the tail (first frame) then streams live from it (S6.4).
    pub fn ship_screens(&self, id: &str) -> Option<Arc<crate::screen::PaneScreens>> {
        let ship = self.ships.get(id)?;
        let s = ship.value().lock().unwrap();
        Some(s.screens.clone())
    }

    /// Fetch a pane's deeper scrollback from the ship (S6.4 scrollback-on-demand). Beyond
    /// the SHIP terminal's live buffer; proxies the ship's `/api/panes/:id/scrollback`.
    pub async fn scrollback(&self, id: &str, pane_id: &str, lines: u32) -> Result<String, String> {
        let adapter = {
            let ship = self.ships.get(id).ok_or("ship not docked")?;
            let s = ship.value().lock().unwrap();
            s.adapter.clone()
        };
        let pane = PaneRef::new(id, pane_id);
        adapter
            .scrollback(&pane, lines)
            .await
            .map_err(|e| e.to_string())
    }

    /// Send typed input to a pane on a docked ship — the console→ship CONTROL path (S6
    /// Stage 2b). Scope-gated: a `view` console is refused; typing into the XO
    /// (controller) pane needs the second-arm `confirm` (§9.7). The ship's control window
    /// is the real boundary (it may still return `outside-control-window`); this gate is
    /// defense-in-depth so a view console never even attempts a write.
    pub async fn send_input(
        &self,
        id: &str,
        pane_id: &str,
        text: &str,
        press_enter: bool,
        confirm: bool,
    ) -> Result<(), String> {
        let (adapter, role) = {
            let ship = self.ships.get(id).ok_or("ship not docked")?;
            let s = ship.value().lock().unwrap();
            match s.adapter.scope() {
                Some(Scope::Control) | Some(Scope::Xo) => {}
                _ => return Err("view-scope: this console is paired for VIEW only".into()),
            }
            let role = s
                .roster
                .iter()
                .find(|p| p.id == pane_id)
                .map(|p| p.role.clone());
            (s.adapter.clone(), role)
        };
        // Typing into the XO (controller) pane needs the second-arm confirm.
        if role.as_deref().is_some_and(crate::role::is_controller) && !confirm {
            return Err("xo-confirm-required".into());
        }
        let pane = PaneRef::new(id, pane_id);
        adapter
            .input(
                &pane,
                text,
                InputOpts {
                    press_enter,
                    submit: press_enter,
                    // Forward the operator's confirm to the ship — the console gate above is
                    // satisfied, but the SHIP re-runs the XO-confirm gate and refuses without it.
                    confirm,
                },
            )
            .await
            .map_err(|r| r.to_string())
    }

    /// Send a named control key (`C-c`/`C-d`/`esc`/`enter`) to a pane on a docked ship.
    /// Same scope gate as [`Self::send_input`]; the console stamps its own audit origin.
    /// `confirm` is the operator's second-arm XO confirm — forwarded to the ship so a named
    /// key into a controller pane is not refused `xo-confirm-required` where a char succeeds.
    pub async fn send_control(
        &self,
        id: &str,
        pane_id: &str,
        key: ControlKey,
        confirm: bool,
    ) -> Result<(), String> {
        let adapter = {
            let ship = self.ships.get(id).ok_or("ship not docked")?;
            let s = ship.value().lock().unwrap();
            match s.adapter.scope() {
                Some(Scope::Control) | Some(Scope::Xo) => {}
                _ => return Err("view-scope: this console is paired for VIEW only".into()),
            }
            s.adapter.clone()
        };
        let origin = Origin {
            kind: OriginKind::Human,
            client_id: None,
            label: Some("flag-console".into()),
            ip: None,
        };
        let pane = PaneRef::new(id, pane_id);
        adapter
            .control(&pane, key, origin, confirm)
            .await
            .map_err(|r| r.to_string())
    }

    /// ACTIVATE an account on a docked ship — the console→ship usage CONTROL path (§9.8
    /// accounts panel PR2). Scope-gated exactly like [`Self::send_input`]: a `view` console is
    /// refused here (defense in depth; the ship's bridge re-runs the same gate). Audited as a
    /// `UsageSwap` row before the call. The account uuid never reaches the console, so the
    /// operator activates by the `label` it sees; the bridge resolves that to the account key.
    pub async fn usage_swap(&self, id: &str, label: &str) -> Result<(), String> {
        let (adapter, ship_lbl) = {
            let ship = self.ships.get(id).ok_or("ship not docked")?;
            let s = ship.value().lock().unwrap();
            match s.adapter.scope() {
                Some(Scope::Control) | Some(Scope::Xo) => {}
                _ => return Err("view-scope: this console is paired for VIEW only".into()),
            }
            (s.adapter.clone(), ship_label(&s))
        };
        let _ = self.audit.append(&crate::audit::AuditRow::usage_swap(
            Some("flag-console".into()),
            id,
            ship_lbl,
            label,
        ));
        adapter.usage_swap(label).await.map_err(|r| r.to_string())
    }

    /// Toggle a docked ship's auto-swap AUTO/MANUAL (§9.8). Same scope gate + audit as
    /// [`Self::usage_swap`]; audited as a `UsageAutoswap` row (`on`/`off`).
    pub async fn usage_autoswap(&self, id: &str, enabled: bool) -> Result<(), String> {
        let (adapter, ship_lbl) = {
            let ship = self.ships.get(id).ok_or("ship not docked")?;
            let s = ship.value().lock().unwrap();
            match s.adapter.scope() {
                Some(Scope::Control) | Some(Scope::Xo) => {}
                _ => return Err("view-scope: this console is paired for VIEW only".into()),
            }
            (s.adapter.clone(), ship_label(&s))
        };
        let _ = self.audit.append(&crate::audit::AuditRow::usage_autoswap(
            Some("flag-console".into()),
            id,
            ship_lbl,
            enabled,
        ));
        adapter
            .usage_autoswap(enabled)
            .await
            .map_err(|r| r.to_string())
    }

    /// The ONE documented ship shape (P1-server, spec §9.1 V10 / §9.4 item 3;
    /// ARCHITECTURE.md "Console API contracts"). `fleet_snapshot` emits exactly this per
    /// ship and `ship_detail` EXTENDS it with the drill-in extras, so a viewer can read
    /// any card field from either route. Every key is always present (`null` where
    /// documented, never absent). `open` is the ship's open Fleet-Inbox count and
    /// `pending_answers` its queued answers, both computed by the caller under their locks
    /// (lock order is always inbox → outbox → ship).
    /// Build the S5.2 ATTENTION signals for one ship from its LIVE derived state — the
    /// input to [`crate::fleet::attention_of`]. This is the serve-path caller the model
    /// never had (F1): health/XO come from the same derivations the card renders, the
    /// operator-item / escalation / intent counts from the harness summary's `attention`
    /// block, and usage from the ship's own `/api/usage`. `summary_stale` is the DERIVED
    /// staleness (`link_view`), disaggregated from the ship's self-reported broker-offline
    /// `Degraded`, so the two fire as distinct alerts (§9.4.3).
    fn ship_signals(s: &ShipState, open: usize, xo: XoState) -> crate::fleet::ShipSignals {
        Self::build_ship_signals(
            s.health.clone(),
            xo,
            open,
            s.summary.as_ref().and_then(|sm| sm.extra.get("attention")),
            s.usage.as_ref(),
            &s.roster,
            s.new_console_paired,
            link_view(s, now_ms()).stale,
        )
    }

    /// The PURE half of [`Self::ship_signals`] — extraction over exactly the parts a
    /// `ShipState` can hand it, so the wiring (summary `attention` block → counts, the
    /// higher of the two usage %s, a human on a crew pane → `human_typing`) is unit-tested
    /// without a live adapter. `broker_offline` is the ship's self-reported `Degraded`;
    /// `summary_stale` is the DERIVED staleness passed in by the caller.
    #[allow(clippy::too_many_arguments)]
    fn build_ship_signals(
        health: Health,
        xo: XoState,
        open: usize,
        attention_extra: Option<&Value>,
        usage: Option<&crate::model::UsageView>,
        roster: &[PaneSummary],
        new_console_paired: bool,
        summary_stale: bool,
    ) -> crate::fleet::ShipSignals {
        let att = attention_extra;
        let operator_items = att
            .and_then(|a| a.get("operator_items"))
            .and_then(|v| v.as_array())
            .map(|a| a.len())
            .unwrap_or(0);
        let escalations = att
            .and_then(|a| a.get("escalations_1h"))
            .and_then(|v| v.as_u64())
            .unwrap_or(0) as usize;
        let intent_violated = att
            .and_then(|a| a.get("intent_violated"))
            .map(|v| v.as_u64().unwrap_or(0) > 0 || v.as_bool().unwrap_or(false))
            .unwrap_or(false);
        let usage_pct = usage.and_then(|u| match (u.five_hour_pct, u.weekly_pct) {
            (Some(a), Some(b)) => Some(a.max(b)),
            (a, b) => a.or(b),
        });
        // Per-worker signal the console can stand behind from the roster alone: a human
        // active on a crew pane is the §9.4.3 sev-3 "human typing" alert. (Error/stuck are
        // harness-categorised and fold in when a worker-state field reaches the roster.)
        let workers = roster
            .iter()
            .filter(|p| !crate::role::is_controller(&p.role))
            .map(|p| crate::fleet::WorkerSignal {
                pane: p.id.clone(),
                state: if p.user_active {
                    "human_typing".into()
                } else {
                    "working".into()
                },
            })
            .collect();
        crate::fleet::ShipSignals {
            broker_offline: matches!(health, Health::Degraded),
            health,
            xo,
            operator_items,
            open_questions: open,
            escalations,
            usage_pct,
            summary_stale,
            intent_violated,
            new_console_paired,
            workers,
        }
    }

    fn ship_card(
        s: &ShipState,
        open: usize,
        pending_answers: usize,
        missing: &[String],
    ) -> serde_json::Map<String, Value> {
        let link = link_view(s, now_ms());
        let plan_state = s
            .summary
            .as_ref()
            .map(|sm| sm.plan.state.clone())
            .unwrap_or_default();
        let controller = controller_pane(&s.roster);
        let xo = derive_xo_state(
            controller,
            Some(&plan_state),
            None,
            false,
            None,
            CADENCE_SECS,
        );
        // F1: the LIVE ATTENTION alerts, computed from the real model — no longer a stub.
        let attention_alerts: Vec<Value> =
            crate::fleet::attention_of(&Self::ship_signals(s, open, xo))
                .iter()
                .map(|a| {
                    json!({
                        "severity": a.severity,
                        "kind": a.kind.slug(),
                        "reason": a.kind.reason(),
                        "pane": a.pane,
                    })
                })
                .collect();
        let (label, identified, summary_age_ms) = ship_shape_extras(s);
        let card = json!({
            "instance_id": s.identity.as_ref().map(|i| i.instance_id.clone()),
            "endpoint": s.endpoint,
            "nickname": s.nickname,
            "callsign": s.identity.as_ref().and_then(|i| i.callsign.clone()),
            "label": label,
            "login_host": s.identity.as_ref().map(|i| format!("{}@{}", i.login, i.hostname)),
            // The enum strings: online|degraded|link-lost|unpaired and
            // off|busy|idle|stalled|hung|parked|operator|plan-done.
            //
            // OP-15 B4: this is now DERIVED from evidence (`link_view`), not the latched
            // value the stream last wrote. A ship whose authenticated reads are failing
            // can no longer render "online" over data the console cannot refresh.
            "health": link.health,
            // The latched transport state, kept for diagnosis — `health` above is what
            // the operator is shown.
            "transport_health": health_str(&s.health),
            "stale": link.stale,
            "reachable": link.reachable,
            "link_reason": link.reason,
            "last_seen_ms": link.last_seen_ms,
            "rtt_ms": s.rtt_ms,
            "failed_polls": s.failed_polls,
            "xo": xo_str(xo),
            // The XO's PANE ID, not its state. `xo` above is a derived XoState
            // (fleet.rs:55); the ids lived only on /api/ships/:id, so a wall of N tiles
            // had to poll the fleet and then make N more round trips just to learn which
            // pane to open. With this, N sockets open from ONE poll. Null when the ship
            // has not reported a roster yet — absent, never a guess.
            "xo_pane_id": crate::fleet::controller_pane(&s.roster).map(|p| p.id.clone()),
            "identified": identified,
            "summary_age_ms": summary_age_ms,
            // How long since this ship's dock bound. The companion to `summary_age_ms`,
            // and the ONLY age an unidentified ship has: `summary_age_ms` is null for it
            // (no summary to age) while `last_seen_ms` keeps advancing because the LINK is
            // healthy. Without this the wall cannot tell "just docked" from "docked hours
            // ago and never spoke" — the state the operator's silent ship was in.
            // Null, never 0, when the dock time is unknown (OP-15's rule: an unknown is
            // not a zero).
            "dock_age_ms": s
                .docked_at
                .as_deref()
                .and_then(rfc3339_to_ms)
                .map(|d| now_ms().saturating_sub(d).max(0)),
            "docked_at": s.docked_at,
            "plan": s.summary.as_ref().map(|sm| json!({
                "name": sm.plan.name, "state": sm.plan.state,
                "loaded": sm.plan.loaded, "summary": sm.plan.summary,
                // The ship-plan-header EXPANDER (§ ship-plan-header) reads the fuller picture
                // WITHOUT a per-ship drill-in fetch — same additive pattern as `dod`/`steps`
                // below. `goal`/`live_status_delta` live in the plan block's preserved `extra`
                // map (model.rs PlanSummary.extra); absent on a ship that does not report them,
                // so the expander simply omits that line.
                "goal": sm.plan.extra.get("goal"),
                "live_status_delta": sm.plan.extra.get("live_status_delta"),
            })),
            // Per-worker topics + attention rows for the ship-plan-header expander. Top-level in
            // the harness-summary doc (Summary.extra), like `/api/ships/:id`'s `summary.workers`
            // — surfaced on the fleet object so the HOME wall + SIMPLE header expand from ONE
            // poll (no new endpoint). Null when the ship never reported them.
            "workers": s.summary.as_ref().and_then(|sm| sm.extra.get("workers")).cloned(),
            "attention": s.summary.as_ref().and_then(|sm| sm.extra.get("attention")).cloned(),
            // OP-6 fleet-wall cards: surface the DoD/steps progress already parsed into
            // the plan's `extra` map, so a card shows the progress bar + N/M without a
            // per-ship drill-in fetch (no new endpoint).
            "dod": s.summary.as_ref().and_then(|sm| sm.plan.extra.get("dod")).cloned(),
            "steps": s.summary.as_ref().and_then(|sm| sm.plan.extra.get("steps")).cloned(),
            "crew": s.roster.len(),
            // The crew pane LIST, not just the count — so a fleet tile can render the
            // ship's terms without a per-ship drill-in fetch. `crew` alone tells a wall
            // how many crew a ship has and nothing about who they are, which is why the
            // tiling check reads "the ship card exposes no crew pane list".
            //
            // Cost measured live on reviewnode: ~2 KB/ship here, versus the 120–354 KB
            // `/api/ships/:id` a wall would otherwise fetch per ship to obtain the same
            // ~2 KB (that document is 97%+ activity + bus feed). Six ships: ~13 KB
            // instead of 0.7–2.1 MB.
            "crew_tiles": crate::fleet::crew_tiles(
                &crate::fleet::with_summary_topics(&s.roster, s.summary.as_ref()),
            ),
            // Slot inventory (`GET /api/slots` on the ship) — the capability the original
            // bridge had and the flag bridge dropped. `null` until the first poll answers.
            "slots": crate::fleet::slots_summary(s.slots.as_ref()),
            // Per-ship 5h/weekly Max usage for w1's per-tile bar (shipUsage reads
            // `s.usage.five_hour_pct` / `weekly_pct`). Null until the ship's broker has
            // answered `/api/usage` once — the bar then simply shows nothing, never a zero.
            "usage": s.usage.clone(),
            // What the SHIP says is pending, when its bridge is new enough to tell us —
            // and how far behind the console's own received set is (OP-15 #348).
            "ship_open_questions": s.ship_inbox.as_ref().and_then(|i| i.open),
            "ship_inbox_fresh": s.ship_inbox.as_ref().map(|i| i.fresh),
            "ship_inbox_stale_for_ms": s.ship_inbox.as_ref().and_then(|i| i.stale_for_ms),
            "missing_questions": missing.len(),
            "missing_question_ids": missing,
            // OP-15 B5 — the number is `null` when the console CANNOT KNOW it, never 0.
            // A `0` here used to mean two completely different things: "this ship has
            // nothing pending" and "I have not been able to read this ship". The operator
            // was shown the second as the first, and missed a real question for 47
            // minutes. `null` + `open_questions_known` + `inbox_state` keep them apart;
            // `open_questions_last_known` preserves the last figure we could stand behind.
            "open_questions": match authoritative_open(s, open) {
                Some(n) if link.inbox_known => json!(n),
                _ => Value::Null,
            },
            "open_questions_known": link.inbox_known && authoritative_open(s, open).is_some(),
            "open_questions_last_known": authoritative_open(s, open).unwrap_or(open),
            "inbox_state": link.inbox_state,
            // Answers the operator has given that this ship has not taken yet (B1/B7).
            "pending_answers": pending_answers,
            // §9.8 / runbook 09 — a console we did NOT dock is bound to this ship (a bound
            // `client_id` that is not this console's own). `ranking.mjs` reads `newConsolePaired`
            // (mapped from this in `toRankShape`) and raises the "new console paired" attention row.
            "new_console_paired": s.new_console_paired,
            // F1 (S5.2): the ship's ATTENTION alerts, computed server-side by
            // `fleet::attention_of` from the live signals above — the model that was
            // tested-green but never surfaced. `ranking.mjs` reads `s.alerts` verbatim
            // (server-authoritative) instead of re-deriving a partial set client-side.
            "alerts": attention_alerts,
        });
        match card {
            Value::Object(m) => m,
            _ => unreachable!("json! object literal"),
        }
    }

    /// This ship's OPEN Fleet-Inbox questions (the card's `open_questions`).
    fn open_questions_for(inbox: &FleetInbox, s: &ShipState) -> usize {
        match s.identity.as_ref().map(|i| i.instance_id.as_str()) {
            Some(iid) => inbox.open_count_for_ship(iid),
            None => 0,
        }
    }

    /// Answers queued for this ship (the card's `pending_answers`).
    fn pending_answers_for(outbox: &AnswerOutbox, s: &ShipState) -> usize {
        match s.identity.as_ref().map(|i| i.instance_id.as_str()) {
            Some(iid) => outbox.count_for_ship(iid),
            None => 0,
        }
    }

    /// The FLEET snapshot the browser renders (one card per ship).
    pub fn fleet_snapshot(&self) -> Value {
        let inbox = self.inbox.lock().unwrap();
        let outbox = self.outbox.lock().unwrap();
        let ships: Vec<Value> = self
            .ships
            .iter()
            .map(|e| {
                let s = e.value().lock().unwrap();
                Value::Object(Self::ship_card(
                    &s,
                    Self::open_questions_for(&inbox, &s),
                    Self::pending_answers_for(&outbox, &s),
                    &missing_question_ids(&s, &inbox),
                ))
            })
            .collect();
        json!({ "ships": ships })
    }

    /// Number of docked ships with ≥1 ATTENTION alert — the digest's "N need attention".
    /// F1: computed from the real [`crate::fleet::attention_of`] model, replacing the
    /// literal `0` the digest passed. A ship needs attention when its live signals raise
    /// any alert, exactly as its wall card renders.
    pub fn attention_count(&self) -> usize {
        let inbox = self.inbox.lock().unwrap();
        self.ships
            .iter()
            .filter(|e| {
                let s = e.value().lock().unwrap();
                let open = Self::open_questions_for(&inbox, &s);
                let plan_state = s
                    .summary
                    .as_ref()
                    .map(|sm| sm.plan.state.clone())
                    .unwrap_or_default();
                let xo = derive_xo_state(
                    controller_pane(&s.roster),
                    Some(&plan_state),
                    None,
                    false,
                    None,
                    CADENCE_SECS,
                );
                !crate::fleet::attention_of(&Self::ship_signals(&s, open, xo)).is_empty()
            })
            .count()
    }

    /// Per-ship detail for the drill-in (§9.7): the full card (`ship_card`) PLUS the
    /// full crew roster (per-worker label/role/topic/model/status), the full Mission
    /// summary (for mission.mjs), the granted scope and the activity/bus feeds.
    /// Questions are filtered client-side from `/api/questions` by `instance_id`.
    /// `None` if no such ship. (Console-half telemetry — no wire change.)
    pub fn ship_detail(&self, id: &str) -> Option<Value> {
        let inbox = self.inbox.lock().unwrap();
        let outbox = self.outbox.lock().unwrap();
        let ship = self.ships.get(id)?;
        let s = ship.value().lock().unwrap();
        let mut card = Self::ship_card(
            &s,
            Self::open_questions_for(&inbox, &s),
            Self::pending_answers_for(&outbox, &s),
            &missing_question_ids(&s, &inbox),
        );
        // The scope the ship granted this console (`view`/`control`/`xo`) — drives the
        // drill-in arm-to-type gate (S6 Stage 2b). `view` = read-only, no CONTROL panel.
        card.insert("scope".into(), json!(scope_str(s.adapter.scope())));
        // Full per-worker roster (id/label/role/ready/paused/user_active/topic/model/…).
        card.insert(
            "crew_panes".into(),
            json!(crate::fleet::with_summary_topics(
                &s.roster,
                s.summary.as_ref()
            )),
        );
        // Full Mission summary for mission.mjs (null until the ship reports one).
        card.insert("summary".into(), json!(s.summary));
        // S6 Stage 2a: the live per-worker activity tail + bus/traffic log, folded from
        // the ship's `out`/`bus` frames (bounded rings; oldest→newest). Empty arrays
        // until the ship streams them. Console-only telemetry — no wire change.
        card.insert("activity".into(), json!(s.activity.recent_activity(150)));
        card.insert("bus".into(), json!(s.activity.recent_bus(60)));
        // S11 CONNECTED CLIENTS: the ship's real attached-client list plus this console's
        // own id within it, so the bar can mark "(you)" by id exactly as the original
        // bridge viewer does instead of appending a synthetic "this console" row that
        // double-counts the connection the console is already holding.
        card.insert("clients".into(), json!(s.clients));
        card.insert("console_client_id".into(), json!(s.my_client_id));
        Some(Value::Object(card))
    }

    /// The Fleet-Inbox snapshot (the QUESTIONS screen).
    ///
    /// The shape is deliberately unable to state a number it cannot stand behind. The
    /// incident this route caused read `{"open_badge":0,"questions":[]}` while a ship the
    /// console had not read in 47 minutes held a live question — a `0` that meant "I
    /// cannot see", rendered to the operator as "nothing pending". So the count now
    /// travels with `badge_state` (`known` | `partial` | `unknown`), the list of ships
    /// that could not be read, and the alerts that say so out loud (OP-15 B5/B6).
    pub fn questions_snapshot(&self) -> Value {
        let now = now_ms();
        let inbox = self.inbox.lock().unwrap();
        let outbox = self.outbox.lock().unwrap();
        // The panel render set: open/answered PLUS the bounded recently-resolved trail,
        // so a question answered away from this console (XO terminal / Slack / Flag XO)
        // stays visible instead of vanishing on its `acked` delta. The `open_badge` below
        // still counts `is_open` only, so the trail never inflates the `? N` badge.
        let list: Vec<Value> = inbox
            .render_sorted()
            .iter()
            .map(|e| {
                let mut v = serde_json::to_value(&e.question).unwrap_or(json!({}));
                if let Value::Object(m) = &mut v {
                    m.insert("first_seen_ms".into(), json!(e.first_seen_ms));
                    m.insert("last_confirmed_ms".into(), json!(e.last_confirmed_ms));
                    // Whether the OWNING ship has corroborated this question on its
                    // current link. False = carried over (a restart, or a link that has
                    // since dropped) and still pending, but not freshly confirmed.
                    let confirmed = self
                        .ships
                        .get(&e.question.instance_id)
                        .and_then(|sh| sh.value().lock().unwrap().stream_up_ms)
                        .is_some_and(|up| e.last_confirmed_ms >= up);
                    m.insert("confirmed_by_ship".into(), json!(confirmed));
                    m.insert(
                        "answer_pending".into(),
                        json!(outbox.get(&e.question.id).is_some()),
                    );
                }
                v
            })
            .collect();

        let unreadable = self.unreadable_ships(&inbox, now);
        let ships_total = self.ships.len();
        let badge_state = if unreadable.is_empty() {
            "known"
        } else if unreadable.len() >= ships_total.max(1) {
            "unknown"
        } else {
            "partial"
        };
        let unknown_ships: Vec<Value> = unreadable
            .iter()
            .map(|u| {
                json!({
                    "instance_id": u.instance_id,
                    "label": u.label,
                    "health": u.health,
                    "reason": u.reason,
                    "last_seen_ms": u.last_seen_ms,
                    "open_questions_last_known": u.open_last_known,
                })
            })
            .collect();
        let alerts = self.inbox_alerts(&inbox, &unreadable, &outbox, now);
        let known = unreadable.is_empty();
        json!({
            // The fleet's pending total. Where a ship's own bridge vouched for its count
            // that figure is used, because the console's received set is only a lower
            // bound on it. Read it together with `badge_state` — a number alone is what
            // caused the incident.
            "open_badge": self.fleet_open_badge(&inbox),
            // What this console has actually RECEIVED, for comparison with the above.
            "open_badge_received": inbox.open_count(),
            // False whenever ANY docked ship could not be read — the count is then a
            // lower bound, not the fleet's pending total.
            "open_badge_known": known,
            // The same fact under the two names a consumer is most likely to test for.
            // A badge that cannot be trusted must be obvious however it is read.
            "unknown": !known,
            "unreachable": unreadable.len(),
            "badge_state": badge_state,
            "ships_total": ships_total,
            "ships_unreadable": unreadable.len(),
            "unknown_ships": unknown_ships,
            "alerts": alerts,
            "pending_answers": outbox.snapshot(),
            "questions": list,
        })
    }

    /// The fleet-wide open-question total: each ship's own figure where its bridge
    /// vouched for one, else what this console has received from it.
    fn fleet_open_badge(&self, inbox: &FleetInbox) -> usize {
        let mut total = 0usize;
        let mut counted_ships = std::collections::HashSet::new();
        for e in self.ships.iter() {
            let s = e.value().lock().unwrap();
            let console_count = Self::open_questions_for(inbox, &s);
            total += authoritative_open(&s, console_count).unwrap_or(console_count);
            counted_ships.insert(e.key().clone());
        }
        // Questions the console holds for a ship that is no longer docked (restored from
        // disk before its ship came back) are still pending work and still counted.
        total
            + inbox
                .active_sorted()
                .iter()
                .filter(|e| {
                    e.question.is_open() && !counted_ships.contains(&e.question.instance_id)
                })
                .count()
    }

    /// Every docked ship whose Fleet-Inbox the console cannot currently vouch for.
    ///
    /// Takes the inbox by reference rather than locking it: the caller already holds that
    /// lock, and `std::sync::Mutex` is not reentrant.
    fn unreadable_ships(&self, inbox: &FleetInbox, now: i64) -> Vec<UnreadableShip> {
        self.ships
            .iter()
            .filter_map(|e| {
                let s = e.value().lock().unwrap();
                let link = link_view(&s, now);
                if link.inbox_known {
                    return None;
                }
                Some(UnreadableShip {
                    instance_id: e.key().clone(),
                    label: ship_label(&s),
                    health: link.health,
                    reason: link.reason,
                    last_seen_ms: link.last_seen_ms,
                    open_last_known: Self::open_questions_for(inbox, &s),
                    syncing: link.inbox_state == "syncing",
                })
            })
            .collect()
    }

    /// OP-15 B6 — the console must SAY when it cannot know.
    ///
    /// Three things get an alert: a ship that cannot be read while it is known to be
    /// holding questions (the operator is waiting on something we cannot deliver), a ship
    /// that cannot be read at all (we cannot even tell whether it is holding questions —
    /// the actual 2026-09-06 failure), and an answer the operator gave that the ship has
    /// not taken. `syncing` is not alerted: it is a normal sub-3-second state on a fresh
    /// link, and alerting it would train the operator to ignore the channel.
    fn inbox_alerts(
        &self,
        inbox: &FleetInbox,
        unreadable: &[UnreadableShip],
        outbox: &AnswerOutbox,
        now: i64,
    ) -> Vec<Value> {
        let mut alerts = Vec::new();
        // THE SHIP SAYS IT HAS QUESTIONS THIS CONSOLE HAS NEVER RECEIVED. There is no other
        // signal for this: the ship's replay is best-effort on its own side, so a failed
        // read there leaves the console quietly short and confident. Now it is named.
        for e in self.ships.iter() {
            let (iid, label, missing) = {
                let s = e.value().lock().unwrap();
                (
                    e.key().clone(),
                    ship_label(&s),
                    missing_question_ids(&s, inbox),
                )
            };
            if missing.is_empty() {
                continue;
            }
            let name = label.unwrap_or_else(|| iid.clone());
            alerts.push(json!({
                "kind": "questions_missing_from_console",
                "severity": "high",
                "instance_id": iid,
                "ship": name,
                "missing": missing.len(),
                "missing_question_ids": missing,
                "message": format!(
                    "{name} reports {} question(s) open that this console has NEVER received: {}. The count shown comes from the ship, not from what arrived here — open the ship's XO if you need the text.",
                    missing.len(),
                    missing.join(", ")
                ),
            }));
        }
        // A ship whose link is UP and settled, but which has not re-sent questions this
        // console is still holding. The ship's own replay is best-effort: its bridge reads
        // its broker once at connect and, if that read fails, sends the console a roster
        // and NO questions — no error, no retry, and the delta feed never re-sends what it
        // has already sent. Keeping the questions is the safe half (the console never
        // drops to a false zero); saying they are uncorroborated is the honest half.
        for e in self.ships.iter() {
            let (iid, label, up_at) = {
                let s = e.value().lock().unwrap();
                if !link_view(&s, now).inbox_known {
                    continue; // already covered by the unreadable list
                }
                (e.key().clone(), ship_label(&s), s.stream_up_ms)
            };
            let Some(up_at) = up_at else { continue };
            let carried = inbox.unconfirmed_for_ship(&iid, up_at);
            if carried == 0 {
                continue;
            }
            let name = label.unwrap_or_else(|| iid.clone());
            alerts.push(json!({
                "kind": "inbox_unconfirmed",
                "severity": "routine",
                "instance_id": iid,
                "ship": name,
                "unconfirmed": carried,
                "message": format!(
                    "{name} has not re-sent {carried} question(s) this console is still holding since its link came up {} ago. They are shown as pending because dropping them would be a false all-clear — but they may already be resolved on the ship.",
                    human_ms(now.saturating_sub(up_at))
                ),
            }));
        }
        for u in unreadable.iter().filter(|u| !u.syncing) {
            let name = u.label.clone().unwrap_or_else(|| u.instance_id.clone());
            let quiet = u
                .last_seen_ms
                .map(|t| format!("{} ago", human_ms(now.saturating_sub(t))))
                .unwrap_or_else(|| "never".into());
            if u.open_last_known > 0 {
                alerts.push(json!({
                    "kind": "unreachable_with_pending",
                    "severity": "high",
                    "instance_id": u.instance_id,
                    "ship": name,
                    "open_questions_last_known": u.open_last_known,
                    "message": format!(
                        "{name} is UNREACHABLE and was last known to be holding {} question(s). \
                         They cannot be answered from here until the link is back. \
                         Last heard from {quiet}: {}",
                        u.open_last_known, u.reason
                    ),
                }));
            } else {
                alerts.push(json!({
                    "kind": "inbox_unknown",
                    "severity": "high",
                    "instance_id": u.instance_id,
                    "ship": name,
                    "message": format!(
                        "{name} cannot be read, so this console CANNOT KNOW whether it has \
                         questions pending — treat its count as unknown, not zero. \
                         Last heard from {quiet}: {}",
                        u.reason
                    ),
                }));
            }
        }
        for p in outbox.all() {
            alerts.push(json!({
                "kind": "answer_undelivered",
                "severity": if p.attempts > 3 { "high" } else { "routine" },
                "instance_id": p.instance_id,
                "question_id": p.question_id,
                "attempts": p.attempts,
                "message": format!(
                    "an answer to {} has been queued for {} and not yet accepted by the ship ({} attempt(s){}) — it is NOT lost, it will be delivered when the ship answers",
                    p.question_id,
                    human_ms(now.saturating_sub(p.queued_at_ms)),
                    p.attempts,
                    if p.last_error.is_empty() { String::new() } else { format!(": {}", p.last_error) },
                ),
            }));
        }
        alerts
    }

    /// The OPEN questions (owned) for the digest render (S5.6).
    pub fn digest_pending_owned(&self) -> Vec<Question> {
        let inbox = self.inbox.lock().unwrap();
        inbox.digest_pending().into_iter().cloned().collect()
    }

    pub fn ship_count(&self) -> usize {
        self.ships.len()
    }
}

/// The card's `summary_age_ms` for a Mission summary stamped `generated_at`, as of
/// `now`: `now − generated_at` clamped at 0 (a ship clock slightly ahead of ours must
/// never read as a negative age), `None` when the stamp is empty/unparseable — so the
/// viewer sees `null` ("never reported"), not a bogus 0.
fn summary_age_ms_at(generated_at: &str, now: i64) -> Option<i64> {
    rfc3339_to_ms(generated_at).map(|g| now.saturating_sub(g).max(0))
}

/// This console's durable identity: `<dir>/client-id`, generated once.
///
/// Not cosmetic. Every docked ship has bound this console's credential to this exact
/// string, and will refuse a different one — so an identity that changes on restart
/// silently un-docks the whole fleet on the next boot no matter how well the dock records
/// themselves are persisted. A write failure is logged loudly and falls back to a
/// per-process id, which still works for THIS run.
fn stable_client_id(dir: &std::path::Path) -> String {
    let path = dir.join("client-id");
    if let Ok(existing) = std::fs::read_to_string(&path) {
        let trimmed = existing.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    let fresh = format!("flag-console-{}", random_hex(6));
    match crate::store::write_atomic_0600(&path, fresh.as_bytes()) {
        Ok(()) => {
            tracing::info!(path = %path.display(), client_id = %fresh, "generated this console's durable identity")
        }
        Err(e) => tracing::error!(
            path = %path.display(),
            error = %e,
            "could not persist the console identity — docks made in THIS run will not be restorable after a restart"
        ),
    }
    fresh
}

/// The current wall-clock time as RFC 3339 (the dock record's `docked_at`).
fn now_rfc3339() -> String {
    OffsetDateTime::now_utc()
        .format(&Rfc3339)
        .unwrap_or_else(|_| String::from("1970-01-01T00:00:00Z"))
}

/// Parse a ship summary's rfc3339 `generated_at` into epoch-ms (drives LIVE/STALE/DARK).
/// Returns `None` for an empty/unparseable stamp → the harness classifies as DARK.
fn rfc3339_to_ms(s: &str) -> Option<i64> {
    if s.is_empty() {
        return None;
    }
    OffsetDateTime::parse(s, &Rfc3339)
        .ok()
        .map(|dt| (dt.unix_timestamp_nanos() / 1_000_000) as i64)
}

/// The console IS the live fleet source the flag-bridge MCP tools read (§9.4.4). This
/// wires S8.4's `FleetSource` seam onto the real per-ship cache the FleetManager folds
/// from the flag-wire stream — so `FlagBridgeTools` return real fleet state, not a fake.
///
/// `channel_lines` / `bus_records` are empty until the console holds a Slack
/// channel-history reader + a `#nostromo-bus` ring (a follow-on wiring; the tools return
/// well-formed empty results meanwhile — `read_channel` → `{untrusted_text:[]}`).
impl FleetSource for FleetManager {
    fn harnesses(&self, _now_ms: i64) -> Vec<HarnessView> {
        self.ships
            .iter()
            .map(|e| {
                let id = e.key().clone();
                let s = e.value().lock().unwrap();
                HarnessView {
                    instance_id: id,
                    callsign: s.identity.as_ref().and_then(|i| i.callsign.clone()),
                    endpoint: s.endpoint.clone(),
                    summary_generated_at_ms: s
                        .summary
                        .as_ref()
                        .and_then(|sm| rfc3339_to_ms(&sm.generated_at)),
                    failed_polls: s.failed_polls,
                }
            })
            .collect()
    }

    fn identity(&self, id: &str) -> Option<Identity> {
        self.ships
            .get(id)
            .and_then(|s| s.lock().unwrap().identity.clone())
    }

    fn summary(&self, id: &str) -> Option<Summary> {
        self.ships
            .get(id)
            .and_then(|s| s.lock().unwrap().summary.clone())
    }

    fn roster(&self, id: &str) -> Vec<PaneSummary> {
        self.ships
            .get(id)
            .map(|s| s.lock().unwrap().roster.clone())
            .unwrap_or_default()
    }

    fn digest(&self) -> Value {
        self.fleet_snapshot()
    }
}

/// The digest task (S5.6): every 30 s, render the Fleet-Inbox digest from the open
/// questions and edit the pinned Slack message + post the `[FLAG]` heartbeat. Runs
/// only when Slack is configured; the DigestPoster's coalesce/lease logic is tested
/// standalone in `digest_slack.rs`.
async fn digest_task(
    manager: Arc<FleetManager>,
    mut poster: DigestPoster,
    operators: Vec<nostromo_slack::OperatorEntry>,
) {
    let _ = poster.ensure_digest("No questions pending · 0 ships").await;
    let mut ticker = tokio::time::interval(Duration::from_secs(30));
    loop {
        ticker.tick().await;
        let ships = manager.ship_count();
        let pending = manager.digest_pending_owned();
        // S5.6 4th answer channel: ingest operator replies in the pinned digest THREAD and route
        // each into the SAME `answer` path the console / `-ask` answers use, so it reaches the
        // ship (previously stubbed — replies() had no production caller). A bot reply is never an
        // operator answer; a reply must name an open question id.
        let open_ids: Vec<String> = pending.iter().map(|q| q.id.clone()).collect();
        for intent in poster.poll_thread_answers(&operators, &open_ids).await {
            match manager
                .answer(&intent.question_id, &intent.text, intent.option_key)
                .await
            {
                Ok(_) => tracing::info!(
                    question = %intent.question_id, by = %intent.by,
                    "digest-thread operator reply routed to the ship"
                ),
                Err(e) => tracing::warn!(
                    question = %intent.question_id, by = %intent.by, error = %e,
                    "digest-thread operator reply could not be delivered"
                ),
            }
        }
        let refs: Vec<&Question> = pending.iter().collect();
        let now = now_ms();
        // OP-15: the digest is the operator's off-console view of the fleet inbox, so it
        // must carry the same "I cannot know" that the console does — a Slack line
        // reading "No questions pending" over an unreadable ship is the incident again,
        // in the one place the operator is most likely to trust it unexamined.
        let unreadable = manager.unreadable_count();
        // F1: the fleet's "N need attention" — the real count from `attention_of`, not the
        // literal 0 the digest carried while the whole S5.2 model went unsurfaced.
        let text = render_digest(
            &refs,
            now,
            &hhmm_utc(),
            ships,
            manager.attention_count(),
            unreadable,
        );
        let _ = poster.update(&text, now, true).await;
        let _ = poster.flush(now).await;
        // Report the AI tier's REAL state, not merely that this console is up. See
        // `DigestPoster::heartbeat` — the old line vouched for the wrong subject.
        let _ = poster
            .heartbeat(ships, refs.len(), &manager.flagxo_heartbeat_word())
            .await;
    }
}

/// §9.8 console-death watchdog, PART 1 — the console's own liveness signal.
///
/// The plan's fleet heartbeat (a Slack post every fleet-tick, `digest.rs::heartbeat`) only
/// runs when Slack is configured, and its absence is caught only by an operator noticing a
/// missing message — nothing turns a silent console death into an alarm. This task is the
/// mechanical half, and it is deliberately INDEPENDENT of Slack, the fleet, and the digest:
/// it proves the console's tokio runtime is still scheduling work at all.
///
/// Every `CONSOLE_HEARTBEAT_INTERVAL` it does two things:
///   1. Stamps `<dir>/console-heartbeat` with the current `now_ms()` (atomic tmp+rename),
///      which the external probe `bin/check-flag-console-alive.sh` reads — a dead runtime
///      stops advancing it, so the file goes stale and the probe alarms.
///   2. Pings systemd `sd_notify(WATCHDOG=1)` so a `WatchdogSec=30` unit restarts the
///      service if the runtime hangs, deadlocks, or is OOM-near and stops scheduling.
///
/// Both signals fail the SAFE way — a hung/dead runtime cannot forge a fresh timestamp or
/// a ping, so the failure is a stale file + a missed ping, never a false "alive".
async fn console_liveness_task(dir: PathBuf) {
    let hb = dir.join(CONSOLE_HEARTBEAT_FILE);
    let tmp = dir.join(format!(".{CONSOLE_HEARTBEAT_FILE}.tmp"));
    let mut ticker = tokio::time::interval(CONSOLE_HEARTBEAT_INTERVAL);
    loop {
        ticker.tick().await;
        // Atomic replace so a probe never reads a half-written timestamp.
        match std::fs::write(&tmp, now_ms().to_string()) {
            Ok(()) => {
                if let Err(e) = std::fs::rename(&tmp, &hb) {
                    tracing::warn!(error = %e, path = %hb.display(), "console heartbeat: rename failed");
                }
            }
            Err(e) => {
                tracing::warn!(error = %e, path = %tmp.display(), "console heartbeat: write failed");
            }
        }
        sd_notify_watchdog();
    }
}

/// Best-effort `sd_notify(WATCHDOG=1)` over the raw `$NOTIFY_SOCKET` datagram — no
/// `sd-notify`/`libsystemd` crate (would add a dep + Cargo.lock churn for one 11-byte
/// send). systemd sets `NOTIFY_SOCKET` only when the unit asks for notifications
/// (`WatchdogSec=` / `NotifyAccess=`), so outside systemd this is a silent no-op.
fn sd_notify_watchdog() {
    let path = match std::env::var("NOTIFY_SOCKET") {
        Ok(p) if !p.is_empty() => p,
        _ => return,
    };
    let sock = match std::os::unix::net::UnixDatagram::unbound() {
        Ok(s) => s,
        Err(_) => return,
    };
    const MSG: &[u8] = b"WATCHDOG=1";
    // systemd passes either a filesystem path (system services, e.g. /run/systemd/notify)
    // or, prefixed with '@', an abstract-namespace socket (some user sessions).
    if let Some(name) = path.strip_prefix('@') {
        #[cfg(target_os = "linux")]
        {
            use std::os::linux::net::SocketAddrExt;
            if let Ok(addr) = std::os::unix::net::SocketAddr::from_abstract_name(name.as_bytes()) {
                let _ = sock.send_to_addr(MSG, &addr);
            }
        }
    } else {
        let _ = sock.send_to(MSG, &path);
    }
}

fn hhmm_utc() -> String {
    let d = time::OffsetDateTime::now_utc();
    format!("{:02}:{:02}", d.hour(), d.minute())
}

/// What happened to an answer the operator gave (OP-15 B1/B7).
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AnswerOutcome {
    /// The ship accepted it.
    Delivered,
    /// The ship could not take it right now. It is on disk in the outbox and the sweeper
    /// will keep trying — this is a "not yet", never a loss.
    Queued { reason: String, queued_at_ms: i64 },
}

/// Whether a rejection is worth retrying.
///
/// Retryable = a state that clears on its own: the link, the ship's broker, a pane guard.
/// Not retryable = a decision that will read the same on every attempt (this console is
/// view-scope, the credential is refused, the write needs a confirm). Queueing one of
/// those would tell the operator their answer is on its way when it never will be — the
/// same false reassurance OP-15 exists to remove, pointed the other way.
fn is_retryable(r: &Rejection) -> bool {
    matches!(
        r,
        Rejection::Transport(_)
            | Rejection::BrokerUnreachable
            | Rejection::NotReady
            | Rejection::Paused
            | Rejection::UserActive
            | Rejection::ConsoleActive
            | Rejection::InactiveController
            | Rejection::OutsideControlWindow
    )
}

/// Why an undock was refused (P1-server). Mapped to HTTP by `api_undock`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UndockError {
    /// No ship registered under that id (also the idempotent second-call result).
    Unknown,
    /// This console is paired for VIEW only — undock needs control scope.
    ViewScope,
}

/// A ship's display label: callsign → nickname → `None`. Empty strings count as
/// absent so an un-reported ship never gets an empty-string "label".
fn ship_label(s: &ShipState) -> Option<String> {
    s.identity
        .as_ref()
        .and_then(|i| i.callsign.clone())
        .filter(|c| !c.is_empty())
        .or_else(|| s.nickname.clone().filter(|n| !n.is_empty()))
}

/// The ONE documented ship-shape extras (P1-server, spec §9.1 V10 / §9.4 item 3):
/// `(label, identified, summary_age_ms)`.
/// - `identified`: the ship has a label AND at least one crew pane or an XO report
///   (a Mission summary) — i.e. it has said who it is and shown some life; the viewer
///   renders anything else as `UNIDENTIFIED · <id6>`.
/// - `summary_age_ms`: `now - summary.generated_at`, clamped at 0; `None` when the
///   ship has never reported a summary (or its stamp is unparseable).
fn ship_shape_extras(s: &ShipState) -> (Option<String>, bool, Option<i64>) {
    let label = ship_label(s);
    let reported = !s.roster.is_empty() || s.summary.is_some();
    let identified = label.is_some() && reported;
    let summary_age_ms = s
        .summary
        .as_ref()
        .and_then(|sm| summary_age_ms_at(&sm.generated_at, now_ms()));
    (label, identified, summary_age_ms)
}

fn health_str(h: &Health) -> &'static str {
    match h {
        Health::Online { .. } => "online",
        Health::Degraded => "degraded",
        Health::LinkLost { .. } => "link-lost",
        Health::Unpaired { .. } => "unpaired",
    }
}
fn xo_str(x: XoState) -> &'static str {
    match x {
        XoState::Off => "off",
        XoState::Busy => "busy",
        XoState::Idle { .. } => "idle",
        XoState::Stalled => "stalled",
        XoState::Hung => "hung",
        XoState::Parked => "parked",
        XoState::Operator => "operator",
        XoState::PlanDone => "plan-done",
    }
}
/// The console's granted scope as a display token (`view`/`control`/`xo`); an un-reported
/// scope degrades to `view` (no CONTROL affordance) — the safe default (S6 Stage 2b).
fn scope_str(s: Option<Scope>) -> &'static str {
    match s {
        Some(Scope::Control) => "control",
        Some(Scope::Xo) => "xo",
        _ => "view",
    }
}

/// One ship's event loop: fold the flag-wire stream into the ship model + inbox.
/// Probe a ship's liveness on a cadence (§9.4.4: a black-holed ship is DARK within three
/// polls). Each probe is a live `GET /api/identity`; an error or a >5 s timeout increments
/// `failed_polls`, a success resets it. `classify_harness` turns three failures into DARK.
async fn poll_ship_health(
    ship: Arc<Mutex<ShipState>>,
    adapter: Arc<BridgeAdapter>,
    interval: Duration,
) {
    let mut ticker = tokio::time::interval(interval);
    ticker.tick().await; // consume the immediate first tick
    loop {
        ticker.tick().await;
        // An AUTHENTICATED read, deliberately: an unauthenticated liveness check (a bare
        // `/healthz`) can answer 200 from a ship whose credential we no longer hold or
        // whose broker is gone, which is exactly how a console ends up rendering a
        // confident "online" over data it cannot actually fetch (OP-15 B4).
        let outcome = tokio::time::timeout(Duration::from_secs(5), adapter.identity()).await;
        let err = match outcome {
            Ok(Ok(_)) => None,
            Ok(Err(e)) => Some(e.to_string()),
            Err(_) => Some("timed out after 5 s".to_string()),
        };
        // Re-read the Mission summary on the same authenticated cadence.
        //
        // The summary used to arrive ONLY on the roster frame, which the bridge re-sends
        // only when the roster actually changes — and which stops entirely while the
        // ship's broker is down. So the console could hold a stamp from whenever the link
        // last happened to speak and have no way to learn the ship's XO had gone quiet
        // since. Pulling it here gives the freshness signal a second, independent path
        // instead of resting on one push that can silently stop. A failed or empty read
        // NEVER replaces what we have — a transient 404 must not erase a real summary
        // (the same rule the bridge applies to its own inbox snapshot).
        if err.is_none() {
            if let Ok(Ok(Some(fresh))) =
                tokio::time::timeout(Duration::from_secs(5), adapter.summary()).await
            {
                ship.lock().unwrap().summary = Some(fresh);
            }
            // Slot inventory on the same cadence, same rule: only a successful read replaces
            // what we hold. This is the fetch that existed and went nowhere.
            if let Ok(Ok(Some(slots))) =
                tokio::time::timeout(Duration::from_secs(5), adapter.slots()).await
            {
                ship.lock().unwrap().slots = Some(slots);
            }
            // Per-account Max usage on the same authenticated cadence, same rule: only a
            // successful read replaces what we hold, so a capped account's transient read
            // failure never blanks the last-known bar. Feeds w1's per-tile usage display.
            if let Ok(Ok(Some(usage))) =
                tokio::time::timeout(Duration::from_secs(5), adapter.usage()).await
            {
                ship.lock().unwrap().usage = Some(usage);
            }
            // §9.8 / runbook 09 — the ship's active-pairings list (who is BOUND to it). Same
            // authenticated cadence and only-success-updates rule as the reads above. A bound
            // console whose `client_id` is not this console's own is one we did not dock:
            // `foreign_console_present` sets the "new console paired" signal the card surfaces.
            // This is the set-true path that never existed (fleet.rs `new_console_paired` was only
            // ever set false by a test); an older bridge with no pairings endpoint returns an empty
            // list -> no signal, never a false alarm.
            if let Ok(Ok(consoles)) =
                tokio::time::timeout(Duration::from_secs(5), adapter.list_consoles()).await
            {
                ship.lock().unwrap().new_console_paired =
                    crate::fleet::foreign_console_present(&consoles, adapter.client_id());
            }
        }
        let mut s = ship.lock().unwrap();
        match err {
            None => {
                s.failed_polls = 0;
                s.last_authed_ok_ms = Some(now_ms());
                s.last_authed_err = None;
            }
            Some(e) => {
                s.failed_polls = s.failed_polls.saturating_add(1);
                s.last_authed_err = Some(e.clone());
                let failed = s.failed_polls;
                drop(s);
                // Say it out loud EVERY time. The failure that started this was silent:
                // the counter went up and nothing anywhere reported it.
                tracing::warn!(
                    failed_polls = failed,
                    error = %e,
                    "authenticated read of a docked ship FAILED — the console cannot see this ship"
                );
            }
        }
    }
}

async fn run_ship(
    ship: Arc<Mutex<ShipState>>,
    inbox: Arc<Mutex<FleetInbox>>,
    adapter: Arc<BridgeAdapter>,
    on_inbox_change: Arc<dyn Fn() + Send + Sync>,
) {
    use crate::adapter::HarnessEvent as Ev;
    let mut stream = adapter.subscribe(&[]);
    while let Some(ev) = stream.next().await {
        // EVERY event is evidence the link is delivering. Recorded before the match so no
        // variant can be added later that forgets to refresh it.
        ship.lock().unwrap().last_frame_ms = now_ms();
        match ev {
            Ev::Identity(id) => ship.lock().unwrap().identity = Some(*id),
            Ev::Summary(s) => ship.lock().unwrap().summary = s.map(|b| *b),
            Ev::Roster(r) => ship.lock().unwrap().roster = r,
            // S11: the ship's own account of who is attached to it, and which of
            // those rows is this console. Both were dropped by the catch-all below.
            Ev::Clients(c) => ship.lock().unwrap().clients = c,
            Ev::Whoami { id, .. } => ship.lock().unwrap().my_client_id = Some(id),
            Ev::Health(h) => {
                let mut s = ship.lock().unwrap();
                // A link-lost / unpaired stream event also ends the backfill window: the
                // question set stops being corroborated by a live link at that moment.
                if !matches!(h, Health::Online { .. }) {
                    s.stream_up_ms = None;
                }
                s.health = h;
            }
            // OP-15 B2: a fresh connection. The bridge answers it with the ship's CURRENT
            // full state — including every question it still holds — so anything raised
            // while this console was disconnected lands right here. `stream_up_ms` dates
            // that window; until it settles the ship's inbox reads `syncing`, never `0`.
            Ev::StreamUp { generation } => {
                let mut s = ship.lock().unwrap();
                s.stream_up_ms = Some(now_ms());
                s.health = Health::Online {
                    rtt_ms: s.rtt_ms,
                    path: crate::model::LinkPath::Direct,
                };
                let ep = s.endpoint.clone();
                drop(s);
                tracing::info!(endpoint = %ep, generation, "flag-wire link up — reading the ship's pending questions");
            }
            Ev::ShipInbox(b) => ship.lock().unwrap().ship_inbox = Some(*b),
            Ev::Pong { rtt_ms } => {
                let mut s = ship.lock().unwrap();
                s.last_pong_ms = Some(now_ms());
                s.rtt_ms = rtt_ms;
            }
            Ev::Question { event, question } => {
                let id = question.id.clone();
                let transition = inbox.lock().unwrap().apply(event, *question, now_ms());
                // Persist immediately: a question that reached the console but not the
                // disk would vanish on the next restart — the hole this closes.
                on_inbox_change();
                tracing::info!(question = %id, ?event, ?transition, "fleet inbox updated");
            }
            // S6 Stage 2a: fold the per-worker output + bus events into the drill-in feed
            // (these were dropped before). Resolve the pane's display label from the live
            // roster so the feed reads "crew-1", not the regenerated pane id. S6.4: the same
            // output also feeds the per-pane live SHIP terminal buffer.
            Ev::Out {
                pane, seq, bytes, ..
            } => {
                let (label, screens) = {
                    let mut s = ship.lock().unwrap();
                    // Resolve the pane's display label AND whether it is HEADLESS from the live
                    // roster. A headless pane's `out` is NDJSON stream-json, not terminal bytes —
                    // route it through the headless projector so the feed shows readable lines,
                    // not the raw `{"type":"result",...}` blob (S14). PTY panes are unchanged.
                    let rp = s.roster.iter().find(|p| p.id == pane.pane_id);
                    let label = rp
                        .map(|p| p.label.clone())
                        .filter(|l| !l.is_empty())
                        .unwrap_or_else(|| pane.pane_id.clone());
                    let headless = rp.map(|p| p.headless).unwrap_or(false);
                    if headless {
                        s.activity.push_headless_out(&label, seq, &bytes);
                    } else {
                        // A PTY controller/XO emits fullscreen-TUI redraws (spinner + OSC title
                        // animation); the cursor-aware derivation collapses them instead of
                        // flooding the feed a line per frame and leaking the title text.
                        s.activity.push_out_pty(&label, seq, &bytes);
                    }
                    (label, s.screens.clone())
                };
                let _ = label;
                screens.push(&pane.pane_id, false, seq, &bytes);
            }
            // S6.4: a full-screen snapshot for the live SHIP terminal (clears the tail).
            Ev::Snap {
                pane, seq, bytes, ..
            } => {
                let screens = ship.lock().unwrap().screens.clone();
                screens.push(&pane.pane_id, true, seq, &bytes);
            }
            Ev::Bus(ev) => ship.lock().unwrap().activity.push_bus(ev),
            // NO catch-all. Every flag-wire event now has a home, and `clients`/`whoami`
            // sat in the `_ => {}` that used to be here — silently, for as long as the
            // console has existed, which is why S11 could only ever show an approximation
            // of who was on a ship. An exhaustive match makes the next dropped event a
            // COMPILE ERROR at the one place that has to decide what to do with it,
            // instead of a feature that quietly renders less than the truth.
        }
    }
    // The subscription ended for good (a revoked credential — `subscribe` deliberately
    // does not retry that). Nothing used to notice: the task simply completed, the ship
    // stayed on the wall, and its card kept rendering whatever the last frame said while
    // its question feed was permanently dead. Record it in the state the card is derived
    // from, and say so.
    {
        let mut s = ship.lock().unwrap();
        s.stream_up_ms = None;
        let ep = s.endpoint.clone();
        drop(s);
        tracing::error!(
            endpoint = %ep,
            "the flag-wire subscription for a docked ship has ENDED — this console will receive no further questions from it until it is re-docked"
        );
    }
}

/// A docking request from the DOCK screen (the browser decoded the nk1 code).
#[derive(serde::Deserialize)]
pub struct DockRequest {
    pub endpoint: String,
    pub cred_hex: String,
    #[serde(default)]
    pub pin: Option<Vec<u8>>,
    #[serde(default)]
    pub nickname: Option<String>,
    #[serde(default)]
    pub client_label: Option<String>,
    /// Present a SPECIFIC console client_id rather than this console's current one.
    /// Set only by `restore_peers`, replaying a dock under the id its credential is
    /// already bound to on the ship. A browser never sends it.
    #[serde(skip)]
    pub client_id: Option<String>,
}

// ---- auth (password gate + signed cookie), mirroring bridge/src/auth.rs -------

const COOKIE: &str = "nostromo_flag_session";

pub struct Auth {
    password: String,
    secret: [u8; 32],
}

impl Auth {
    pub fn new(password: String) -> Self {
        use rand::RngCore;
        let mut secret = [0u8; 32];
        rand::thread_rng().fill_bytes(&mut secret);
        Auth { password, secret }
    }
    fn check_password(&self, given: &str) -> bool {
        use subtle::ConstantTimeEq;
        given.as_bytes().ct_eq(self.password.as_bytes()).into()
    }
    fn mint_cookie(&self) -> String {
        let payload = format!("ok:{}", now_ms());
        let mut mac = HmacSha256::new_from_slice(&self.secret).expect("hmac");
        mac.update(payload.as_bytes());
        let sig = hex::encode(mac.finalize().into_bytes());
        format!("{payload}:{sig}")
    }
    fn valid_cookie(&self, value: &str) -> bool {
        let Some((payload, sig)) = value.rsplit_once(':') else {
            return false;
        };
        let mut mac = HmacSha256::new_from_slice(&self.secret).expect("hmac");
        mac.update(payload.as_bytes());
        let expected = hex::encode(mac.finalize().into_bytes());
        use subtle::ConstantTimeEq;
        sig.as_bytes().ct_eq(expected.as_bytes()).into()
    }
    fn session_ok(&self, headers: &HeaderMap) -> bool {
        cookie_value(headers)
            .map(|v| self.valid_cookie(&v))
            .unwrap_or(false)
    }
}

fn cookie_value(headers: &HeaderMap) -> Option<String> {
    let raw = headers.get(header::COOKIE)?.to_str().ok()?;
    for part in raw.split(';') {
        let part = part.trim();
        if let Some(v) = part.strip_prefix(&format!("{COOKIE}=")) {
            return Some(v.to_string());
        }
    }
    None
}

/// The console's clock, exposed for tests that need to construct an age.
#[doc(hidden)]
pub fn now_ms_for_test() -> i64 {
    now_ms()
}

fn now_ms() -> i64 {
    use std::time::{SystemTime, UNIX_EPOCH};
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

// ---- the axum app -----------------------------------------------------------

#[derive(Clone)]
pub struct AppState {
    pub manager: Arc<FleetManager>,
    pub auth: Arc<Auth>,
}

/// Build the router. Public: `/healthz`, `/login`, `/assets/*`. Everything else is
/// session-gated.
pub fn app(manager: Arc<FleetManager>, auth: Arc<Auth>) -> Router {
    let state = AppState { manager, auth };
    let gated = Router::new()
        .route("/", get(index))
        .route("/api/fleet", get(api_fleet))
        .route("/api/ships/:id", get(api_ship).delete(api_undock))
        .route("/api/ships/:id/ws", get(api_ship_ws))
        .route("/api/ships/:id/scrollback", get(api_ship_scrollback))
        .route("/api/ships/:id/input", post(api_ship_input))
        .route("/api/ships/:id/control", post(api_ship_control))
        // §9.8 accounts panel PR2 — the console usage CONTROLS (ACTIVATE / AUTO-MANUAL). Scope-
        // gated (control/xo) like input; the ARM + confirm interlock is client-side.
        .route("/api/ships/:id/usage/swap", post(api_ship_usage_swap))
        .route(
            "/api/ships/:id/usage/autoswap",
            post(api_ship_usage_autoswap),
        )
        .route("/api/questions", get(api_questions))
        .route("/api/questions/:id/answer", post(api_answer))
        .route("/api/dock", post(api_dock))
        .route("/api/flagxo", get(api_flagxo))
        .route("/api/flagxo/events", get(api_flagxo_events))
        .route_layer(middleware::from_fn_with_state(
            state.clone(),
            require_session,
        ));
    Router::new()
        .route("/healthz", get(|| async { "ok" }))
        .route("/login", get(login_page).post(login))
        .route("/logout", post(logout))
        .route("/assets/*path", get(asset))
        .merge(gated)
        // Outermost on purpose: it sees every `/api/*` response, including extractor
        // rejections, 405s and the unmatched-path fallback (`Router::layer` wraps the
        // fallback too; `route_layer` would not).
        .layer(middleware::from_fn(jsonify_api_errors))
        .with_state(state)
}

/// Bearer state for the `/mcp` guard.
#[derive(Clone)]
struct McpAuth {
    token: Arc<String>,
}

/// Guard the `/mcp` endpoint with a constant-time bearer check (`Authorization: Bearer
/// <FLAGBRIDGE_MCP_TOKEN>`). The flag-bridge tools are NOT browser-cookie-gated (that is
/// the human viewer's auth) — the flagxo session presents this token instead.
async fn require_mcp_bearer(
    State(auth): State<McpAuth>,
    req: axum::extract::Request,
    next: Next,
) -> Response {
    use subtle::ConstantTimeEq;
    let ok = req
        .headers()
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .map(|t| bool::from(t.as_bytes().ct_eq(auth.token.as_bytes())))
        .unwrap_or(false);
    if ok {
        next.run(req).await
    } else {
        (StatusCode::UNAUTHORIZED, "unauthorized").into_response()
    }
}

/// The `/mcp` router: the rmcp streamable-HTTP service serving the flag-bridge tools
/// (S8.4) behind the bearer guard. Merged into the app by [`run`].
///
/// Takes the `Arc<FlagBridgeTools>` from the caller ([`run`] owns it) rather than
/// building its own, so the SAME tools instance — one fleet lease, one hash-chained
/// audit, one per-fleet-tick counter set — is shared across every MCP session AND (at
/// S8.5) the headless driver that resets the per-tick counters via `begin_fleet_tick`.
/// The factory then constructs a fresh handler per session over that shared state
/// (the broker's `/mcp` pattern). Building the tools internally here would give the
/// driver a *separate* instance (two audit chains, two leases) — the bug this avoids.
pub fn mcp_router(tools: Arc<FlagBridgeTools>, mcp_token: String) -> Router {
    // Match the broker's `/mcp`: bump the rmcp session keep-alive to 1 h (the default
    // 5 min is shorter than a fleet-review turn's worst case).
    let session_manager = {
        let mut mgr = LocalSessionManager::default();
        mgr.session_config.keep_alive = Some(Duration::from_secs(3600));
        mgr
    };
    let svc = StreamableHttpService::new(
        move || Ok(FlagBridgeMcp::new(tools.clone())),
        session_manager.into(),
        StreamableHttpServerConfig::default(),
    );
    let auth = McpAuth {
        token: Arc::new(mcp_token),
    };
    Router::new()
        .nest_service("/mcp", svc)
        .route_layer(middleware::from_fn_with_state(auth, require_mcp_bearer))
}

/// The Flag XO driver's beat ingest, bearer-guarded by the SAME `FLAGBRIDGE_MCP_TOKEN`
/// the `/mcp` leg uses — the driver already holds it in its own environment, so this
/// introduces no new secret and no new trust boundary.
///
/// Two placement decisions that are easy to get wrong:
///
/// * **The route is registered BEFORE `route_layer`.** `route_layer` applies only to
///   routes added before it; anything added after is silently UNAUTHENTICATED, with no
///   panic and no warning. `beat_ingest_is_401_without_the_bearer` exists solely to
///   catch a future reorder.
/// * **The path is NOT under `/api/`.** `jsonify_api_errors` is applied inside `app()`
///   and so does not wrap a merged sibling router; a bearer rejection here returns
///   text/plain, which under `/api/*` would quietly break the §9.2 C3 invariant that
///   every non-2xx API body is JSON. This caller is a machine, so text/plain is fine —
///   at a path that never promised otherwise.
pub fn flagxo_beat_router(manager: Arc<FleetManager>, mcp_token: String) -> Router {
    let auth = McpAuth {
        token: Arc::new(mcp_token),
    };
    Router::new()
        .route("/flagxo/beat", post(ingest_flagxo_beat))
        .route_layer(middleware::from_fn_with_state(auth, require_mcp_bearer))
        .with_state(manager)
}

async fn ingest_flagxo_beat(
    State(manager): State<Arc<FleetManager>>,
    Json(body): Json<Value>,
) -> Response {
    manager.record_flagxo_beat(body);
    (StatusCode::OK, Json(json!({ "ok": true }))).into_response()
}

async fn require_session(
    State(state): State<AppState>,
    req: axum::extract::Request,
    next: Next,
) -> Response {
    if state.auth.session_ok(req.headers()) {
        return next.run(req).await;
    }
    // API → JSON 401 (the viewer's `api()` contract, never HTML); browser navigations →
    // the login page carrying `next=<original path+query>` so a successful login returns
    // the operator to where they were, plus `reason=expired` when a session cookie WAS
    // presented but no longer verifies — the tell that the login *expired* rather than
    // never happened (spec §9.1 V10 / §9.4 item 10).
    let had_cookie = cookie_value(req.headers()).is_some();
    if req.uri().path().starts_with("/api/") {
        // The same `expired` tell as the page redirect, so a running SPA (which only
        // ever makes API calls) can route itself to `/login?reason=expired&next=…`.
        if had_cookie {
            (
                StatusCode::UNAUTHORIZED,
                Json(json!({
                    "ok": false, "status": 401, "error": "unauthorized", "reason": "expired"
                })),
            )
                .into_response()
        } else {
            json_err(StatusCode::UNAUTHORIZED, "unauthorized")
        }
    } else {
        let next_path = req
            .uri()
            .path_and_query()
            .map(|pq| pq.as_str())
            .unwrap_or("/");
        Redirect::to(&login_redirect(had_cookie, next_path)).into_response()
    }
}

/// The `/login` URL a page navigation is bounced to: `reason=expired` only when a
/// session cookie was presented (it failed `session_ok` → expired / invalid), and
/// `next=<percent-encoded original path>` so login can return there.
fn login_redirect(had_cookie: bool, next_path: &str) -> String {
    let next = percent_encode_path(next_path);
    if had_cookie {
        format!("/login?reason=expired&next={next}")
    } else {
        format!("/login?next={next}")
    }
}

/// Percent-encode a request path+query for use as a query VALUE: RFC 3986 unreserved
/// bytes and `/` pass through; everything else (`?`, `&`, `=`, `#`, spaces, non-ASCII…)
/// is `%XX`-encoded so the embedded `next` can't be confused with the login URL's own
/// query parameters. (`percent-encoding` is only a transitive dep here — this is the
/// whole of what we need from it.)
fn percent_encode_path(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'.' | b'_' | b'~' | b'/' => {
                out.push(b as char)
            }
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

/// The §9.2 C3 guarantee enforced MECHANICALLY for every `/api/*` route: a non-2xx
/// response that is not already JSON — an axum extractor rejection (missing/malformed
/// JSON body, wrong content-type, a bad query), a 405, an unmatched `/api/…` path —
/// is rewritten into the `{"ok":false,"status":N,"error":msg}` body, so the viewer's
/// `api()` never sees text/plain or an empty error body. Handler-authored JSON errors
/// pass through untouched; 2xx/3xx/101 (the terminal WS upgrade) are never touched.
async fn jsonify_api_errors(req: axum::extract::Request, next: Next) -> Response {
    let is_api = req.uri().path().starts_with("/api/");
    let resp = next.run(req).await;
    let status = resp.status();
    if !is_api || !(status.is_client_error() || status.is_server_error()) {
        return resp;
    }
    let is_json = resp
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .is_some_and(|ct| ct.starts_with("application/json"));
    if is_json {
        return resp;
    }
    let bytes = axum::body::to_bytes(resp.into_body(), 64 * 1024)
        .await
        .unwrap_or_default();
    let text = String::from_utf8_lossy(&bytes).trim().to_string();
    let msg = if text.is_empty() {
        status
            .canonical_reason()
            .unwrap_or("error")
            .to_ascii_lowercase()
    } else {
        text
    };
    json_err(status, &msg)
}

/// Abort a ship's background tasks (`run_ship` + `poll_ship_health`) — called with the
/// ShipState the caller has just REMOVED from (or displaced in) the `ships` map, so the
/// tasks aborted are exactly the ones that belonged to that registration.
fn abort_ship_tasks(ship: &Arc<Mutex<ShipState>>) {
    for h in ship.lock().unwrap().tasks.drain(..) {
        h.abort();
    }
}

async fn index(headers: HeaderMap) -> Response {
    serve_asset("index.html", &headers)
}

async fn asset(Path(path): Path<String>, headers: HeaderMap) -> Response {
    serve_asset(&format!("assets/{path}"), &headers)
}

fn serve_asset(path: &str, headers: &HeaderMap) -> Response {
    match Assets::get(path) {
        Some(content) => {
            let mime = mime_guess::from_path(path).first_or_octet_stream();
            // CACHE-BUST (the reported live bug): the viewer assets are referenced BARE and
            // unversioned (`assets/app.js`), and were served with NO cache headers — so a
            // RETURNING browser kept running a STALE cached app.js across deploys. That old
            // app.js sent `confirm:false`, and the console's XO gate correctly refused it, so
            // the operator's XO typing was rejected until a manual hard-refresh. `no-cache`
            // forces the browser to revalidate on every load; the content ETag makes that a
            // cheap 304 when unchanged, so EVERY deploy reaches returning browsers at once.
            const CACHE: &str = "no-cache, must-revalidate";
            let etag = format!("\"{}\"", hex::encode(content.metadata.sha256_hash()));
            let unchanged = headers
                .get(header::IF_NONE_MATCH)
                .and_then(|v| v.to_str().ok())
                .is_some_and(|inm| inm == etag);
            if unchanged {
                return (
                    StatusCode::NOT_MODIFIED,
                    [
                        (header::ETAG, etag.as_str()),
                        (header::CACHE_CONTROL, CACHE),
                    ],
                )
                    .into_response();
            }
            (
                [
                    (header::CONTENT_TYPE, mime.as_ref()),
                    (header::CACHE_CONTROL, CACHE),
                    (header::ETAG, etag.as_str()),
                ],
                content.data.into_owned(),
            )
                .into_response()
        }
        None => (StatusCode::NOT_FOUND, "not found").into_response(),
    }
}

/// `GET /login[?next=…&reason=expired]`. The server is the single authority on `next`:
/// a `next` that is not a same-origin relative path (`sanitize_next` refuses it) is
/// stripped by bouncing to a clean `/login` (keeping `reason=expired`), so the login
/// page's own `next` handling can only ever see a value the server already vetted —
/// a crafted `/login?next=/%09/evil.com` never reaches the client regex.
async fn login_page(
    Query(q): Query<std::collections::HashMap<String, String>>,
    headers: HeaderMap,
) -> Response {
    if let Some(next) = q.get("next") {
        if sanitize_next(Some(next)) != *next {
            let clean = if q.get("reason").map(String::as_str) == Some("expired") {
                "/login?reason=expired"
            } else {
                "/login"
            };
            return Redirect::to(clean).into_response();
        }
    }
    serve_asset("login.html", &headers)
}

#[derive(serde::Deserialize)]
struct LoginBody {
    password: String,
    /// Where to go after a successful login (the `next` the login page was opened
    /// with). Sanitised server-side — only a same-origin relative path is honoured.
    #[serde(default)]
    next: Option<String>,
}

async fn login(State(state): State<AppState>, Json(body): Json<LoginBody>) -> Response {
    // Blunt brute force with a fixed delay on failure (mirrors the bridge gate).
    if !state.auth.check_password(&body.password) {
        tokio::time::sleep(std::time::Duration::from_millis(600)).await;
        return json_err(StatusCode::UNAUTHORIZED, "unauthorized");
    }
    let cookie = format!(
        "{COOKIE}={}; HttpOnly; SameSite=Strict; Path=/",
        state.auth.mint_cookie()
    );
    let next = sanitize_next(body.next.as_deref());
    (
        [(header::SET_COOKIE, cookie)],
        Json(json!({"ok": true, "next": next})),
    )
        .into_response()
}

/// Only a same-origin RELATIVE path is honoured as the post-login destination: it must
/// start with a single `/` — not `//` or `/\` (protocol-relative → open redirect) —
/// carry no scheme (`https://…`, `javascript:…` can't start with `/` anyway; `://` is
/// refused as belt-and-braces), no backslash and no control characters. Anything else
/// falls back to `/` (spec §9.4 item 10 — reject open redirects).
fn sanitize_next(next: Option<&str>) -> String {
    let Some(n) = next else {
        return "/".into();
    };
    let ok = n.starts_with('/')
        && !n.starts_with("//")
        && !n.contains('\\')
        && !n.contains("://")
        && !n.chars().any(char::is_control);
    if ok {
        n.to_string()
    } else {
        "/".into()
    }
}

async fn logout() -> Response {
    let cookie = format!("{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0");
    ([(header::SET_COOKIE, cookie)], Json(json!({"ok": true}))).into_response()
}

async fn api_fleet(State(state): State<AppState>) -> Json<Value> {
    Json(state.manager.fleet_snapshot())
}

/// The Flag XO tier's liveness. See `FleetManager::flagxo_snapshot` for why a dead Flag
/// XO is still a `200 {"ok":true}`.
async fn api_flagxo(State(state): State<AppState>) -> Json<Value> {
    Json(state.manager.flagxo_snapshot())
}

async fn api_flagxo_events(State(state): State<AppState>) -> Json<Value> {
    Json(state.manager.flagxo_events_snapshot())
}

/// The viewer's `api()` error contract (spec §9.2 C3): every non-2xx from an API route
/// is a JSON body `{"ok":false,"status":<code>,"error":<msg>}` — never HTML, never
/// empty — so the client can render the failure instead of parsing garbage.
fn json_err(status: StatusCode, error: &str) -> Response {
    (
        status,
        Json(json!({ "ok": false, "status": status.as_u16(), "error": error })),
    )
        .into_response()
}

/// Map a `FleetManager` error string to the JSON error contract: an unknown ship is
/// an explicit **404 `unknown ship`** (spec §9.3 I3 — no more phantom ships), a
/// view-scope refusal is **403**, anything else keeps the handler's `default` status
/// with the manager's message.
fn manager_err(e: String, default: StatusCode) -> Response {
    if e == "ship not docked" {
        json_err(StatusCode::NOT_FOUND, "unknown ship")
    } else if e.starts_with("view-scope") {
        json_err(StatusCode::FORBIDDEN, &e)
    } else {
        json_err(default, &e)
    }
}

async fn api_ship(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    match state.manager.ship_detail(&id) {
        Some(v) => Json(v).into_response(),
        None => json_err(StatusCode::NOT_FOUND, "unknown ship"),
    }
}

/// `DELETE /api/ships/:id` — undock a ship (P1-server, spec §9.4 item 4). Control
/// scope only (403 for a view console), 404 for an unknown id (idempotent second
/// call), `{"ok":true}` on success; audited as an `undock` row.
async fn api_undock(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    match state.manager.undock(&id, "flag-console") {
        Ok(_) => Json(json!({ "ok": true })).into_response(),
        Err(UndockError::Unknown) => json_err(StatusCode::NOT_FOUND, "unknown ship"),
        Err(UndockError::ViewScope) => json_err(
            StatusCode::FORBIDDEN,
            "view-scope: this console is paired for VIEW only",
        ),
    }
}

async fn api_questions(State(state): State<AppState>) -> Json<Value> {
    Json(state.manager.questions_snapshot())
}

#[derive(serde::Deserialize)]
struct AnswerBody {
    text: String,
    #[serde(default)]
    option_key: Option<u8>,
}

/// `POST /api/questions/:id/answer`.
///
/// `200 {"ok":true,"delivered":true}` — the ship took it.
/// `202 {"ok":true,"delivered":false,"queued":true,"reason":…}` — the ship could not be
/// reached, so the answer is in the durable outbox and will be retried (OP-15 B1). A 202
/// rather than a 200 so a client can tell "accepted" from "delivered" without guessing,
/// and rather than an error because the answer is NOT lost.
/// Anything else is a real refusal and keeps the existing error contract.
async fn api_answer(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<AnswerBody>,
) -> Response {
    match state.manager.answer(&id, &body.text, body.option_key).await {
        Ok(AnswerOutcome::Delivered) => {
            Json(json!({"ok": true, "delivered": true, "queued": false})).into_response()
        }
        Ok(AnswerOutcome::Queued {
            reason,
            queued_at_ms,
        }) => (
            StatusCode::ACCEPTED,
            Json(json!({
                "ok": true,
                "delivered": false,
                "queued": true,
                "reason": reason,
                "queued_at_ms": queued_at_ms,
                "message": "the ship could not be reached — your answer is saved and will be delivered when it comes back",
            })),
        )
            .into_response(),
        // An unknown/expired question is 400; a question whose ship is gone is the 404
        // `unknown ship` contract; a view-scope refusal is 403.
        Err(e) => manager_err(e, StatusCode::BAD_REQUEST),
    }
}

async fn api_dock(State(state): State<AppState>, Json(req): Json<DockRequest>) -> Response {
    match state.manager.dock(req).await {
        Ok(instance_id) => Json(json!({"ok": true, "instance_id": instance_id})).into_response(),
        // A dock failure is the ship (transport/pair) refusing us: 502 with the reason.
        Err(e) => json_err(StatusCode::BAD_GATEWAY, &e),
    }
}

/// The arm-to-type send body (S6 Stage 2b). `pane_id` is the ship-local pane id; `confirm`
/// is the second-arm confirmation required to type into the XO (controller) pane.
#[derive(serde::Deserialize)]
struct ShipInputBody {
    pane_id: String,
    text: String,
    #[serde(default = "default_true_input")]
    press_enter: bool,
    #[serde(default)]
    confirm: bool,
}
fn default_true_input() -> bool {
    true
}

async fn api_ship_input(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<ShipInputBody>,
) -> Response {
    match state
        .manager
        .send_input(
            &id,
            &body.pane_id,
            &body.text,
            body.press_enter,
            body.confirm,
        )
        .await
    {
        Ok(()) => Json(json!({"ok": true})).into_response(),
        // `xo-confirm-required` (400) / `view-scope` (403) are actionable client states,
        // not server faults — surface the reason so the UI can re-prompt (confirm) or
        // disable; an unknown ship is the 404 `unknown ship` contract.
        Err(e) => manager_err(e, StatusCode::BAD_REQUEST),
    }
}

#[derive(serde::Deserialize)]
struct ShipControlBody {
    pane_id: String,
    /// `C-c` | `C-d` | `esc` | `enter` (the broker's frozen control-key set).
    key: String,
    /// The operator's second-arm XO confirm, forwarded to the ship (parity with `/input`).
    #[serde(default)]
    confirm: bool,
}

async fn api_ship_control(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<ShipControlBody>,
) -> Response {
    let Some(key) = parse_control_key(&body.key) else {
        return json_err(StatusCode::BAD_REQUEST, "unknown control key");
    };
    match state
        .manager
        .send_control(&id, &body.pane_id, key, body.confirm)
        .await
    {
        Ok(()) => Json(json!({"ok": true})).into_response(),
        Err(e) => manager_err(e, StatusCode::BAD_REQUEST),
    }
}

/// The console ACTIVATE body (§9.8 accounts panel PR2): the target account's LABEL (the console
/// never holds the account uuid — the ship's bridge resolves the label to the key). The ARM +
/// confirm interlock is enforced client-side; the scope gate is server- + bridge-side.
#[derive(serde::Deserialize)]
struct UsageSwapBody {
    label: String,
}

async fn api_ship_usage_swap(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<UsageSwapBody>,
) -> Response {
    match state.manager.usage_swap(&id, &body.label).await {
        Ok(()) => Json(json!({"ok": true})).into_response(),
        // An unknown ship is the 404 `unknown ship` contract; `view-scope` is 403; every other
        // adapter rejection (an unknown/ambiguous account label the bridge answered 404/409, a
        // broker error) collapses to 400 here, with the bridge's human-readable reason forwarded
        // in `error` so the UI can show it.
        Err(e) => manager_err(e, StatusCode::BAD_REQUEST),
    }
}

/// The console AUTO/MANUAL body (§9.8): `enabled` = AUTO on|off.
#[derive(serde::Deserialize)]
struct UsageAutoswapBody {
    enabled: bool,
}

async fn api_ship_usage_autoswap(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<UsageAutoswapBody>,
) -> Response {
    match state.manager.usage_autoswap(&id, body.enabled).await {
        Ok(()) => Json(json!({"ok": true})).into_response(),
        Err(e) => manager_err(e, StatusCode::BAD_REQUEST),
    }
}

/// Parse the frozen control-key wire token into a [`ControlKey`] (the inverse of
/// `ControlKey::wire`); anything else is refused rather than guessed.
fn parse_control_key(s: &str) -> Option<ControlKey> {
    match s {
        "C-c" => Some(ControlKey::CtrlC),
        "C-d" => Some(ControlKey::CtrlD),
        "esc" => Some(ControlKey::Esc),
        "enter" => Some(ControlKey::Enter),
        // Editing keys for the "type into the selected tile" path (S2.13). The bridge maps each to
        // a fixed byte sequence via `NamedKey`; the console never emits a raw escape.
        "backspace" => Some(ControlKey::Backspace),
        "tab" => Some(ControlKey::Tab),
        "up" => Some(ControlKey::Up),
        "down" => Some(ControlKey::Down),
        "left" => Some(ControlKey::Left),
        "right" => Some(ControlKey::Right),
        // Fuller terminal fidelity for the console home (PR-B): line nav + readline editing +
        // newline-without-submit. Each still maps to a fixed byte sequence via NamedKey.
        "home" => Some(ControlKey::Home),
        "end" => Some(ControlKey::End),
        "c-a" => Some(ControlKey::CtrlA),
        "c-e" => Some(ControlKey::CtrlE),
        "c-k" => Some(ControlKey::CtrlK),
        "c-u" => Some(ControlKey::CtrlU),
        "newline" => Some(ControlKey::Newline),
        "alt-enter" => Some(ControlKey::AltEnter),
        _ => None,
    }
}

#[derive(serde::Deserialize)]
struct PaneQuery {
    #[serde(default)]
    pane: String,
}

fn b64(bytes: &[u8]) -> String {
    base64::engine::general_purpose::STANDARD.encode(bytes)
}

/// The live SHIP terminal WebSocket (S6.4): the browser opens it for a pane, receives the
/// current byte tail as a `snap` first frame, then a live `out`/`snap` stream. Output-only
/// (typing goes through `/input`); the session guard already gated the upgrade.
async fn api_ship_ws(
    ws: WebSocketUpgrade,
    State(state): State<AppState>,
    Path(id): Path<String>,
    Query(q): Query<PaneQuery>,
) -> Response {
    let Some(screens) = state.manager.ship_screens(&id) else {
        return json_err(StatusCode::NOT_FOUND, "unknown ship");
    };
    let pane = q.pane;
    ws.on_upgrade(move |socket| ship_terminal_ws(socket, screens, pane))
}

async fn ship_terminal_ws(
    mut socket: WebSocket,
    screens: Arc<crate::screen::PaneScreens>,
    pane: String,
) {
    use tokio::sync::broadcast::error::RecvError;
    // First frame: the pane's current byte tail as a snapshot (reconstructs the screen).
    // Stamp the snapshot with the seq its bytes already account for, so the viewer can
    // drop anything at or below it. A `0` here makes every still-queued chunk look new.
    let (tail, tail_seq) = screens.tail_at(&pane);
    let first = json!({ "t": "snap", "id": pane, "seq": tail_seq, "b64": b64(&tail) }).to_string();
    if socket.send(Message::Text(first)).await.is_err() {
        return;
    }
    // Per-pane channel: this receiver carries ONLY `pane`'s chunks, so there is no
    // cross-pane filtering and a Lagged reflects only this pane's backlog (screen.rs).
    let mut rx = screens.subscribe(&pane);
    loop {
        tokio::select! {
            r = rx.recv() => match r {
                // The channel is this pane's own, so every chunk is for `pane` — no filter.
                Ok(chunk) => {
                    let t = if chunk.is_snapshot { "snap" } else { "out" };
                    let msg = json!({ "t": t, "id": pane, "seq": chunk.seq, "b64": b64(&chunk.bytes) }).to_string();
                    if socket.send(Message::Text(msg)).await.is_err() {
                        break;
                    }
                }
                // RESYNC, and SAY SO. Terminal output is a byte stream where every escape
                // sequence matters: silently skipping chunks leaves the client screen
                // PERMANENTLY diverged from the ship — not visibly broken, just quietly
                // wrong. On a single drill-in a human notices; on a WALL of N tiles nobody
                // is staring at any one, so a diverged tile can misreport a ship
                // indefinitely. Same class as an instrument that looks fine after it has
                // stopped being true.
                //
                // Rebuilding from the current tail costs one frame and restores truth.
                // `resync`/`dropped` are additive: today viewer repaints correctly with no
                // change (writeSnap resets unconditionally) and a later one can mark the
                // tile as having lost sync.
                Err(RecvError::Lagged(n)) => {
                    let (tail, tail_seq) = screens.tail_at(&pane);
                    let msg = json!({ "t": "snap", "id": pane, "seq": tail_seq,
                                      "b64": b64(&tail), "resync": true, "dropped": n })
                        .to_string();
                    if socket.send(Message::Text(msg)).await.is_err() {
                        break;
                    }
                }
                Err(RecvError::Closed) => break,
            },
            m = socket.recv() => match m {
                // Output-only: a client close (or any inbound) ends the stream. Typing is a
                // separate POST /input, never this socket.
                Some(Ok(Message::Close(_))) | None => break,
                Some(Err(_)) => break,
                Some(Ok(_)) => {}
            },
        }
    }
}

async fn api_ship_scrollback(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Query(q): Query<ScrollbackQuery>,
) -> Response {
    match state.manager.scrollback(&id, &q.pane, q.lines).await {
        Ok(text) => Json(json!({ "ok": true, "text": text })).into_response(),
        // An unknown ship is 404; a docked ship whose bridge failed the proxy is 502.
        Err(e) => manager_err(e, StatusCode::BAD_GATEWAY),
    }
}

#[derive(serde::Deserialize)]
struct ScrollbackQuery {
    #[serde(default)]
    pane: String,
    #[serde(default = "default_scrollback_lines")]
    lines: u32,
}
fn default_scrollback_lines() -> u32 {
    500
}

/// Build the manager + auth and serve until Ctrl-C. Serves **TLS by default** (the console's
/// own `console.crt` leaf+CA chain from `tls.rs`); `FLAGBRIDGE_TLS=0` is the plaintext-loopback
/// escape hatch for headless tests. The in-process flagxo `claude` trusts the TLS endpoint via
/// `NODE_EXTRA_CA_CERTS=<dir>/console-ca.crt` (set on the spawn env when TLS is on).
/// Decision-6 hard gate. The console must NEVER spawn the Flag XO in-process (that
/// runs the AI's `claude` under the console login — sharing FLAGBRIDGE_PASS, the
/// console TLS key, and the human `/input`+`/control` creds). Returns the fatal
/// message when the operator tried to enable it (`FLAGBRIDGE_FLAGXO`), `None`
/// otherwise. The compliant tier runs under its own `flagxo` login via
/// `nostromo-flagxo.service` (DEPLOY.md §8).
pub(crate) fn reject_in_process_flagxo(enable: bool, home: &Option<String>) -> Option<String> {
    if !enable {
        return None;
    }
    Some(format!(
        "FLAGBRIDGE_FLAGXO is set (home={home:?}) — the in-process Flag XO spawn is \
         REJECTED (decision-6: it runs the AI's `claude` under the console login, sharing \
         FLAGBRIDGE_PASS + the console TLS key + the human /input+/control creds). Unset \
         FLAGBRIDGE_FLAGXO and run the Flag XO under its own `flagxo` login via \
         nostromo-flagxo.service (see DEPLOY.md §8)."
    ))
}

pub async fn run(cfg: FlagbridgeConfig) -> std::io::Result<()> {
    if !cfg.bind.ip().is_loopback() {
        return Err(std::io::Error::new(std::io::ErrorKind::PermissionDenied, "Use a loopback console address for review"));
    }
    // HARD GATE (decision-6): the console must NEVER spawn the Flag XO in-process —
    // that runs the AI's `claude` under the CONSOLE login, sharing FLAGBRIDGE_PASS,
    // the console TLS key, and the human /input+/control creds (decision-6 REJECTED).
    // Refuse to START rather than let any deploy select the rejected topology; the
    // compliant tier runs under its own `flagxo` login via nostromo-flagxo.service.
    if let Some(msg) = reject_in_process_flagxo(cfg.flagxo_enable, &cfg.flagxo_home) {
        return Err(std::io::Error::new(std::io::ErrorKind::Unsupported, msg));
    }
    std::fs::create_dir_all(&cfg.dir)?;
    let manager = Arc::new(
        FleetManager::new(cfg.dir.clone(), cfg.client_id.clone())
            .with_poll_interval(Duration::from_millis(cfg.poll_interval_ms)),
    );
    // Durable inbox (OP-15 B3) — BEFORE the docks, so a ship that reconnects immediately
    // re-confirms questions the console is already holding rather than racing an empty
    // set. A restart must never reset the fleet's pending work to "nothing pending".
    let (restored_questions, restored_answers) = manager.restore_inbox();
    tracing::info!(
        questions = restored_questions,
        answers = restored_answers,
        "fleet inbox restored"
    );

    // Durable docks (decision-4 / DoD-3): re-dock every ship recorded in peers.json so a
    // restart never loses the operator's dock; unreachable ships keep retrying in the background.
    let restored = manager.restore_peers();
    tracing::info!(peers = %manager.peers_path().display(), restored, "docked-ship records loaded");

    // OP-15 B1/B6 — the answer sweeper and the alarm.
    manager.start_background();

    // §9.8 console-death watchdog (PART 1) — the console's Slack-independent liveness
    // signal: a heartbeat file the external probe reads + a systemd WATCHDOG=1 ping. Spawn
    // it after the dir is created (above) so the first write always lands.
    tokio::spawn(console_liveness_task(cfg.dir.clone()));

    // Digest poster (S5.6) — runs only when Slack is configured (token + channels).
    let slack = Slack::load(&cfg.dir);
    match (
        slack.enabled(),
        cfg.slack_ask.clone(),
        cfg.slack_inform.clone(),
    ) {
        (true, Some(ask), Some(inform)) => {
            tokio::spawn(digest_task(
                manager.clone(),
                DigestPoster::new(slack.clone(), ask, inform),
                nostromo_slack::load_operators(&cfg.dir),
            ));
            tracing::info!("Fleet-Inbox digest poster started");
        }
        (true, _, _) => {
            tracing::info!("Slack token present but FLEET_ASK/FLEET_INFORM unset — digest off");
        }
        _ => {}
    }

    let auth = Arc::new(Auth::new(cfg.password.clone()));
    // ONE FlagBridgeTools, owned here and shared by the MCP transport now and the S8.5
    // headless driver later (one fleet lease, one hash-chained audit, one per-tick
    // counter set). The console IS the live FleetSource.
    let fleet_source: Arc<dyn FleetSource> = manager.clone();
    let mut tools = FlagBridgeTools::new(fleet_source, cfg.dir.clone());
    // Wire the console's Slack sink so post_flag/post_bus actually deliver (§9.4.4 §7):
    // [FLAG] status → #nostromo-fleet-inform, peer records + fleet lease → #nostromo-bus.
    if slack.enabled() {
        if let Some(inform) = cfg.slack_inform.clone() {
            let bus = cfg
                .slack_bus
                .clone()
                .unwrap_or_else(|| "nostromo-bus".to_string());
            tools = tools.with_slack(crate::flagxo::FlagBridgeSlack {
                slack: slack.clone(),
                inform,
                bus,
            });
            tracing::info!("flag-bridge Slack sink wired (post_flag/post_bus deliver)");
        } else {
            tracing::info!("Slack present but FLEET_INFORM unset — post_flag/post_bus audit-only");
        }
    }
    let tools = Arc::new(tools);

    // NOTE (decision-6): the console does NOT spawn the Flag XO in-process — that path
    // was removed and is hard-gated at the top of `run()` (`reject_in_process_flagxo`).
    // The Flag XO runs under its OWN `flagxo` login via `nostromo-flagxo.service`
    // (`src/bin/nostromo-flagxo.rs`), which sets the MCP handshake env
    // (FLAG_BRIDGE_MCP_URL / FLAGBRIDGE_MCP_TOKEN / NODE_EXTRA_CA_CERTS) from its own
    // EnvironmentFile — never from this console process. See DEPLOY.md §8.

    // The flag-bridge MCP (`/mcp`, bearer-authed) alongside the browser console: the
    // Flag XO session dials it; the human viewer uses the cookie-gated `/api/*`.
    tracing::info!("flag-bridge MCP mounted at /mcp (bearer FLAGBRIDGE_MCP_TOKEN)");
    // …and the Flag XO's beat ingest beside it. The driver runs as `flagxo` and this
    // console as `flag` with ProtectHome=read-only, so no file the driver writes is
    // readable here — the network is the only channel by which the operator can learn
    // the AI tier is alive.
    tracing::info!("flag-bridge beat ingest mounted at /flagxo/beat (same bearer)");
    let router = app(manager.clone(), auth)
        .merge(mcp_router(tools, cfg.mcp_token.clone()))
        .merge(flagxo_beat_router(manager, cfg.mcp_token.clone()));

    // FLAGBRIDGE_TLS=0 is the plaintext-loopback escape hatch (headless tests / dev).
    if std::env::var("FLAGBRIDGE_TLS").as_deref() == Ok("0") {
        let listener = tokio::net::TcpListener::bind(cfg.bind).await?;
        tracing::info!(bind = %cfg.bind, "listening PLAINTEXT (FLAGBRIDGE_TLS=0)");
        return axum::serve(listener, router.into_make_service())
            .with_graceful_shutdown(async {
                let _ = tokio::signal::ctrl_c().await;
            })
            .await;
    }

    // Default: serve TLS on 8930 with the console's own identity (S5.7, mirroring the
    // bridge's H9 pattern). The console shows the pin so the operator can trust it.
    crate::tls::ensure_ring_provider();
    let id = crate::tls::load_or_generate_identity(&cfg.dir)?;
    let tls = axum_server::tls_rustls::RustlsConfig::from_pem(
        id.cert_pem.into_bytes(),
        id.key_pem.into_bytes(),
    )
    .await?;
    tracing::info!(bind = %cfg.bind, pin = %id.pin_hex, "listening TLS with the console identity");
    let handle = axum_server::Handle::new();
    let h = handle.clone();
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        h.graceful_shutdown(Some(Duration::from_secs(2)));
    });
    axum_server::bind_rustls(cfg.bind, tls)
        .handle(handle)
        .serve(router.into_make_service())
        .await
}

#[cfg(test)]
mod tests {
    use super::{
        json_err, login_redirect, manager_err, percent_encode_path, reject_in_process_flagxo,
        sanitize_next,
    };
    use axum::http::StatusCode;

    // parse_control_key accepts exactly the core keys + the editing keys the type-into-tile path
    // needs, and each parsed key's wire() token ROUND-TRIPS to the same string — the token the
    // bridge's NamedKey deserializer accepts (console-auth/src/body.rs). A drift here silently
    // drops the key on the wire, so the round-trip is the tripwire.
    #[test]
    fn parse_control_key_round_trips_the_full_editing_key_set() {
        use super::parse_control_key;
        for tok in [
            "C-c",
            "C-d",
            "esc",
            "enter",
            "backspace",
            "tab",
            "up",
            "down",
            "left",
            "right",
            // PR-B fuller-fidelity keys (console home): line nav + readline editing + newline-no-submit
            "home",
            "end",
            "c-a",
            "c-e",
            "c-k",
            "c-u",
            "newline",
            "alt-enter",
        ] {
            let k = parse_control_key(tok).unwrap_or_else(|| panic!("{tok} must parse"));
            assert_eq!(k.wire(), tok, "{tok} must round-trip to its wire token");
        }
        assert!(
            parse_control_key("f13").is_none(),
            "an unknown key is refused, never guessed"
        );
        assert!(parse_control_key("").is_none());
    }

    // The card's summary age: clamped at 0 for a ship clock ahead of ours, `None` (→
    // `null`, "never reported") for an unparseable stamp — never a bogus 0.
    #[test]
    fn summary_age_is_clamped_and_null_when_unparseable() {
        use super::summary_age_ms_at;
        let now = super::rfc3339_to_ms("2026-09-06T12:00:00+10:00").unwrap();
        assert_eq!(
            summary_age_ms_at("2026-09-06T11:59:00+10:00", now),
            Some(60_000),
            "a minute-old summary is 60 000 ms old"
        );
        assert_eq!(
            summary_age_ms_at("2026-09-06T12:05:00+10:00", now),
            Some(0),
            "a future stamp (ship clock ahead) clamps to 0, never negative"
        );
        assert_eq!(summary_age_ms_at("", now), None, "empty → null");
        assert_eq!(
            summary_age_ms_at("yesterday-ish", now),
            None,
            "garbage → null"
        );
    }

    // F1 (S5.2): the ATTENTION model must be WIRED to the serve path, not just computed. A
    // ship carrying real signals produces real alerts through `build_ship_signals` +
    // `attention_of` — this is the caller the model never had, the reason the digest passed a
    // literal `attention_count=0` and the console hardcoded `alerts:[]`. If either the
    // extraction or the model is reverted to a stub, this fails.
    #[test]
    fn attention_alerts_wire_from_live_signals_f1() {
        use super::FleetManager;
        use crate::fleet::{attention_of, AlertKind, XoState};
        use crate::model::{Health, LinkPath, PaneSummary, UsageView};
        use serde_json::json;

        let attention =
            json!({ "operator_items": ["ship #6931"], "escalations_1h": 2, "intent_violated": 1 });
        let usage = UsageView {
            five_hour_pct: Some(40),
            weekly_pct: Some(95),
            ..Default::default()
        };
        let roster = vec![PaneSummary {
            id: "crew-1".into(),
            role: "worker".into(),
            user_active: true,
            ..Default::default()
        }];
        let sig = FleetManager::build_ship_signals(
            Health::Online {
                rtt_ms: 5,
                path: LinkPath::Direct,
            },
            XoState::Off,
            1, // open questions
            Some(&attention),
            Some(&usage),
            &roster,
            true, // new console paired
            true, // summary stale (derived)
        );
        let alerts = attention_of(&sig);
        assert!(
            !alerts.is_empty(),
            "F1: a ship needing attention must raise alerts — not a literal 0 / hardcoded []"
        );
        for want in [
            AlertKind::XoOff,
            AlertKind::OperatorItem,
            AlertKind::Escalation,
            AlertKind::OpenQuestion,
            AlertKind::IntentViolated,
            AlertKind::UsageHigh, // 95% is the higher of the two usage figures
            AlertKind::SummaryStale,
            AlertKind::NewConsole,
            AlertKind::HumanTyping, // the user-active crew pane
        ] {
            assert!(
                alerts.iter().any(|a| a.kind == want),
                "the serve path dropped the {want:?} signal"
            );
        }

        // A clean ship raises NOTHING, so it cannot inflate the digest's "N need attention".
        let clean = FleetManager::build_ship_signals(
            Health::Online {
                rtt_ms: 5,
                path: LinkPath::Direct,
            },
            XoState::Busy,
            0,
            None,
            None,
            &[],
            false,
            false,
        );
        assert!(
            attention_of(&clean).is_empty(),
            "a healthy ship raises no attention — the count is real, not a constant"
        );
    }

    // The reported live bug: a returning browser ran a STALE cached app.js (pre-confirm:true)
    // because the viewer assets were served with NO cache headers and referenced unversioned.
    // Every viewer asset must now carry `no-cache` + a content ETag so a deploy reaches a
    // returning browser at once, with a cheap 304 when unchanged.
    #[test]
    fn viewer_assets_are_no_cache_with_an_etag_so_deploys_reach_returning_browsers() {
        use super::{header, serve_asset};
        use axum::http::HeaderMap;
        let resp = serve_asset("index.html", &HeaderMap::new());
        assert_eq!(resp.status(), StatusCode::OK);
        let cc = resp
            .headers()
            .get(header::CACHE_CONTROL)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        assert!(
            cc.contains("no-cache"),
            "a bare-referenced asset must be no-cache, or a stale build persists in the browser: {cc:?}"
        );
        let etag = resp
            .headers()
            .get(header::ETAG)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string();
        assert!(
            !etag.is_empty(),
            "the asset carries a content ETag for revalidation"
        );

        // A conditional request with the matching ETag revalidates cheaply to 304.
        let mut inm = HeaderMap::new();
        inm.insert(header::IF_NONE_MATCH, etag.parse().unwrap());
        let resp2 = serve_asset("index.html", &inm);
        assert_eq!(
            resp2.status(),
            StatusCode::NOT_MODIFIED,
            "an unchanged asset revalidates to 304, not a full re-serve"
        );
    }

    async fn body_json(resp: axum::response::Response) -> serde_json::Value {
        let bytes = axum::body::to_bytes(resp.into_body(), usize::MAX)
            .await
            .expect("body");
        serde_json::from_slice(&bytes).expect("a JSON body")
    }

    // P1-server §9.2 C3: every API error is `{"ok":false,"status":N,"error":"…"}`.
    #[tokio::test]
    async fn json_err_carries_the_documented_contract() {
        let resp = json_err(StatusCode::NOT_FOUND, "unknown ship");
        assert_eq!(resp.status(), StatusCode::NOT_FOUND);
        assert_eq!(
            resp.headers()
                .get(axum::http::header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok()),
            Some("application/json"),
            "a JSON body, never HTML/empty"
        );
        let v = body_json(resp).await;
        assert_eq!(v["ok"], false);
        assert_eq!(v["status"], 404);
        assert_eq!(v["error"], "unknown ship");
    }

    // The manager's string errors map onto the contract: unknown ship → 404 (never the
    // handler's default), view-scope → 403, anything else keeps the default status.
    #[tokio::test]
    async fn manager_err_maps_unknown_ship_and_view_scope() {
        let r = manager_err("ship not docked".into(), StatusCode::BAD_REQUEST);
        assert_eq!(r.status(), StatusCode::NOT_FOUND);
        assert_eq!(body_json(r).await["error"], "unknown ship");

        let r = manager_err(
            "view-scope: this console is paired for VIEW only".into(),
            StatusCode::BAD_GATEWAY,
        );
        assert_eq!(r.status(), StatusCode::FORBIDDEN);
        assert!(body_json(r).await["error"]
            .as_str()
            .unwrap()
            .starts_with("view-scope"));

        let r = manager_err("xo-confirm-required".into(), StatusCode::BAD_REQUEST);
        assert_eq!(r.status(), StatusCode::BAD_REQUEST);
        let v = body_json(r).await;
        assert_eq!(v["status"], 400);
        assert_eq!(v["error"], "xo-confirm-required");
    }

    // §9.4 item 10: only a same-origin relative path survives; every open-redirect
    // shape collapses to `/`.
    #[test]
    fn sanitize_next_rejects_open_redirects() {
        assert_eq!(sanitize_next(None), "/");
        assert_eq!(sanitize_next(Some("")), "/");
        assert_eq!(sanitize_next(Some("/")), "/");
        assert_eq!(sanitize_next(Some("/fleet?x=1")), "/fleet?x=1");
        assert_eq!(
            sanitize_next(Some("/ships/iid-1#pane")),
            "/ships/iid-1#pane"
        );
        let rejected = [
            "//evil.com",
            "//evil.com/x",
            "/\\evil.com",
            "/\\\\evil.com",
            "https://evil.com",
            "http://evil.com/",
            "javascript:alert(1)",
            "fleet",
            "evil.com",
            "/ok\nSet-Cookie: x=y",
            "/ok\r\n",
            "/a\tb",
        ];
        for bad in rejected {
            assert_eq!(sanitize_next(Some(bad)), "/", "must reject {bad:?}");
        }
        assert_eq!(
            rejected.len(),
            12,
            "non-vacuity: every shape above was checked"
        );
    }

    // The `next` value is percent-encoded so it can't be confused with the login URL's
    // own query; unreserved bytes + `/` stay readable.
    #[test]
    fn percent_encode_path_keeps_unreserved_and_slash() {
        assert_eq!(percent_encode_path("/"), "/");
        assert_eq!(percent_encode_path("/fleet"), "/fleet");
        assert_eq!(
            percent_encode_path("/fleet?x=1&y=2"),
            "/fleet%3Fx%3D1%26y%3D2"
        );
        assert_eq!(percent_encode_path("/a b#c"), "/a%20b%23c");
        assert_eq!(percent_encode_path("/é"), "/%C3%A9");
        assert_eq!(percent_encode_path("/-._~AZaz09"), "/-._~AZaz09");
    }

    // §9.1 V10: `reason=expired` only when a session cookie was presented; `next`
    // always carries the original path+query.
    #[test]
    fn login_redirect_marks_expired_only_with_a_cookie() {
        assert_eq!(login_redirect(false, "/"), "/login?next=/");
        assert_eq!(
            login_redirect(true, "/fleet?x=1"),
            "/login?reason=expired&next=/fleet%3Fx%3D1"
        );
        assert!(
            !login_redirect(false, "/fleet").contains("expired"),
            "no cookie → not 'expired', just not logged in"
        );
    }

    // Decision-6 hard gate fires: an operator who sets FLAGBRIDGE_FLAGXO gets a fatal
    // refusal (the console never spawns the AI in-process under its own login).
    #[test]
    fn in_process_flagxo_is_hard_rejected() {
        // Disabled → no rejection (the normal, compliant case).
        assert!(reject_in_process_flagxo(false, &None).is_none());
        assert!(
            reject_in_process_flagxo(false, &Some("/home/reviewer/nostromo-flag".into())).is_none()
        );
        // Enabled → a fatal message that names the compliant path.
        let msg = reject_in_process_flagxo(true, &Some("/home/reviewer/nostromo-flag".into()))
            .expect("enabling the in-process Flag XO must be rejected");
        assert!(
            msg.contains("REJECTED"),
            "message names the rejection: {msg}"
        );
        assert!(
            msg.contains("nostromo-flagxo.service"),
            "message points to the compliant unit: {msg}"
        );
    }
}
