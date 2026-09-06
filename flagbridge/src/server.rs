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

use crate::adapter::{ControlKey, HarnessAdapter, InputOpts, Origin, OriginKind, PaneRef};
use crate::audit::AuditLog;
use crate::bridge_adapter::{BridgeAdapter, BridgeConfig};
use crate::digest::{render_digest, DigestPoster};
use crate::flagxo::mcp::FlagBridgeMcp;
use crate::flagxo::{FlagBridgeTools, FleetSource, HarnessView};
use crate::fleet::{controller_pane, derive_xo_state, XoState};
use crate::inbox::{FleetInbox, Question};
use crate::model::{Health, Identity, PairingRecord, PaneSummary, Scope, Secret, Summary};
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
        let client_id = std::env::var("FLAGBRIDGE_CLIENT_ID")
            .unwrap_or_else(|_| format!("flag-console-{}", random_hex(6)));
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
    endpoint: String,
    nickname: Option<String>,
    identity: Option<Identity>,
    summary: Option<Summary>,
    roster: Vec<PaneSummary>,
    health: Health,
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
    ships: DashMap<String, Arc<Mutex<ShipState>>>,
    inbox: Arc<Mutex<FleetInbox>>,
    audit: AuditLog,
    client_id: String,
    /// Per-ship health-probe cadence (default 30 s; tests use a short one).
    poll_interval: Duration,
}

impl FleetManager {
    pub fn new(dir: PathBuf, client_id: String) -> Self {
        FleetManager {
            ships: DashMap::new(),
            inbox: Arc::new(Mutex::new(FleetInbox::new())),
            audit: AuditLog::new(dir.join("audit")),
            client_id,
            poll_interval: Duration::from_secs(30),
        }
    }

    /// Override the per-ship health-poll cadence (tests use a short interval so a
    /// black-holed ship reaches DARK within three polls quickly).
    pub fn with_poll_interval(mut self, d: Duration) -> Self {
        self.poll_interval = d;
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
        let mut cfg = BridgeConfig::new(&base, self.client_id.clone());
        // The pin is enforced by the TLS handshake (pinned config), not the CertSource.
        cfg.verify_pin = false;
        cfg.pin = pin.clone();
        if let Some(label) = &req.client_label {
            cfg.client_label = label.clone();
        }
        let adapter = Arc::new(BridgeAdapter::new(cfg, Arc::new(NoCert)));
        let rec = PairingRecord {
            endpoint: req.endpoint.clone(),
            pin,
            client_id: self.client_id.clone(),
            credential: Secret::new(req.cred_hex),
            colour: None,
            nickname: req.nickname.clone(),
            order: 0,
        };
        adapter.connect(&rec).await.map_err(|e| e.to_string())?;
        let identity = adapter.identity().await.ok();
        let instance_id = identity
            .as_ref()
            .map(|i| i.instance_id.clone())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| req.endpoint.clone());

        let ship = Arc::new(Mutex::new(ShipState {
            endpoint: req.endpoint.clone(),
            nickname: req.nickname,
            identity,
            summary: None,
            roster: vec![],
            health: Health::Online {
                rtt_ms: 0,
                path: crate::model::LinkPath::Direct,
            },
            adapter: adapter.clone(),
            failed_polls: 0,
            activity: crate::activity::ActivityLog::default(),
            screens: Arc::new(crate::screen::PaneScreens::new()),
        }));
        self.ships.insert(instance_id.clone(), ship.clone());
        let _ = self.audit.append(&crate::audit::AuditRow::pairing(
            crate::audit::AuditKind::Pair,
            req.client_label,
        ));

        let inbox = self.inbox.clone();
        tokio::spawn(run_ship(ship.clone(), inbox, adapter.clone()));
        // Health probe (§9.4.4: DARK within three failed polls).
        tokio::spawn(poll_ship_health(ship, adapter, self.poll_interval));
        Ok(instance_id)
    }

    /// Route an answer to the ship that owns the question (§9.6.1).
    pub async fn answer(&self, id: &str, text: &str, option_key: Option<u8>) -> Result<(), String> {
        let owner = {
            let inbox = self.inbox.lock().unwrap();
            inbox.get(id).map(|q| q.instance_id.clone())
        };
        let owner = owner.ok_or_else(|| "unknown, answered, or expired question".to_string())?;
        let adapter = {
            let ship = self.ships.get(&owner).ok_or("ship not docked")?;
            let s = ship.value().lock().unwrap();
            s.adapter.clone()
        };
        adapter
            .answer_question(id, text, option_key)
            .await
            .map_err(|r| r.to_string())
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
        if role.as_deref() == Some("controller") && !confirm {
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
                },
            )
            .await
            .map_err(|r| r.to_string())
    }

    /// Send a named control key (`C-c`/`C-d`/`esc`/`enter`) to a pane on a docked ship.
    /// Same scope gate as [`Self::send_input`]; the console stamps its own audit origin.
    pub async fn send_control(
        &self,
        id: &str,
        pane_id: &str,
        key: ControlKey,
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
            .control(&pane, key, origin)
            .await
            .map_err(|r| r.to_string())
    }

    /// The FLEET snapshot the browser renders (one card per ship).
    pub fn fleet_snapshot(&self) -> Value {
        let inbox = self.inbox.lock().unwrap();
        let ships: Vec<Value> = self
            .ships
            .iter()
            .map(|e| {
                let s = e.value().lock().unwrap();
                let plan_state = s
                    .summary
                    .as_ref()
                    .map(|sm| sm.plan.state.clone())
                    .unwrap_or_default();
                let controller = controller_pane(&s.roster);
                let xo = derive_xo_state(controller, Some(&plan_state), None, false, None, CADENCE_SECS);
                let open = inbox
                    .active_sorted()
                    .iter()
                    .filter(|q| Some(q.instance_id.as_str()) == s.identity.as_ref().map(|i| i.instance_id.as_str()) && q.is_open())
                    .count();
                json!({
                    "instance_id": s.identity.as_ref().map(|i| i.instance_id.clone()),
                    "endpoint": s.endpoint,
                    "nickname": s.nickname,
                    "callsign": s.identity.as_ref().and_then(|i| i.callsign.clone()),
                    "login_host": s.identity.as_ref().map(|i| format!("{}@{}", i.login, i.hostname)),
                    "health": health_str(&s.health),
                    "xo": xo_str(xo),
                    "plan": s.summary.as_ref().map(|sm| json!({
                        "name": sm.plan.name, "state": sm.plan.state,
                        "loaded": sm.plan.loaded, "summary": sm.plan.summary,
                    })),
                    // OP-6 fleet-wall cards: surface the DoD/steps progress already parsed into
                    // the plan's `extra` map, so a card shows the progress bar + N/M without a
                    // per-ship drill-in fetch (no new endpoint).
                    "dod": s.summary.as_ref().and_then(|sm| sm.plan.extra.get("dod")).cloned(),
                    "steps": s.summary.as_ref().and_then(|sm| sm.plan.extra.get("steps")).cloned(),
                    "crew": s.roster.len(),
                    "open_questions": open,
                })
            })
            .collect();
        json!({ "ships": ships })
    }

    /// Per-ship detail for the drill-in (§9.7): the full crew roster (per-worker
    /// label/role/topic/model/status) + the full Mission summary (for mission.mjs) + the
    /// derived health/xo. Questions are filtered client-side from `/api/questions` by
    /// `instance_id`. `None` if no such ship. (Console-half telemetry — no wire change.)
    pub fn ship_detail(&self, id: &str) -> Option<Value> {
        let ship = self.ships.get(id)?;
        let s = ship.value().lock().unwrap();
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
        Some(json!({
            "instance_id": s.identity.as_ref().map(|i| i.instance_id.clone()),
            "callsign": s.identity.as_ref().and_then(|i| i.callsign.clone()),
            "endpoint": s.endpoint,
            "nickname": s.nickname,
            "login_host": s.identity.as_ref().map(|i| format!("{}@{}", i.login, i.hostname)),
            "health": health_str(&s.health),
            "xo": xo_str(xo),
            // The scope the ship granted this console (`view`/`control`/`xo`) — drives the
            // drill-in arm-to-type gate (S6 Stage 2b). `view` = read-only, no CONTROL panel.
            "scope": scope_str(s.adapter.scope()),
            // Full per-worker roster (id/label/role/ready/paused/user_active/topic/model/…).
            "crew_panes": s.roster,
            // Full Mission summary for mission.mjs (null until the ship reports one).
            "summary": s.summary,
            // S6 Stage 2a: the live per-worker activity tail + bus/traffic log, folded from
            // the ship's `out`/`bus` frames (bounded rings; oldest→newest). Empty arrays
            // until the ship streams them. Console-only telemetry — no wire change.
            "activity": s.activity.recent_activity(150),
            "bus": s.activity.recent_bus(60),
        }))
    }

    /// The Fleet-Inbox snapshot (the QUESTIONS screen).
    pub fn questions_snapshot(&self) -> Value {
        let inbox = self.inbox.lock().unwrap();
        let list: Vec<Value> = inbox
            .active_sorted()
            .iter()
            .map(|q| serde_json::to_value(q).unwrap_or(json!({})))
            .collect();
        json!({ "open_badge": inbox.open_count(), "questions": list })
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
async fn digest_task(manager: Arc<FleetManager>, mut poster: DigestPoster) {
    let _ = poster.ensure_digest("No questions pending · 0 ships").await;
    let mut ticker = tokio::time::interval(Duration::from_secs(30));
    loop {
        ticker.tick().await;
        let ships = manager.ship_count();
        let pending = manager.digest_pending_owned();
        let refs: Vec<&Question> = pending.iter().collect();
        let now = now_ms();
        let text = render_digest(&refs, now, &hhmm_utc(), ships, 0);
        let _ = poster.update(&text, now, true).await;
        let _ = poster.flush(now).await;
        let _ = poster.heartbeat(ships, refs.len()).await;
    }
}

fn hhmm_utc() -> String {
    let d = time::OffsetDateTime::now_utc();
    format!("{:02}:{:02}", d.hour(), d.minute())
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
        let ok = matches!(
            tokio::time::timeout(Duration::from_secs(5), adapter.identity()).await,
            Ok(Ok(_))
        );
        let mut s = ship.lock().unwrap();
        if ok {
            s.failed_polls = 0;
        } else {
            s.failed_polls = s.failed_polls.saturating_add(1);
        }
    }
}

async fn run_ship(
    ship: Arc<Mutex<ShipState>>,
    inbox: Arc<Mutex<FleetInbox>>,
    adapter: Arc<BridgeAdapter>,
) {
    use crate::adapter::HarnessEvent as Ev;
    let mut stream = adapter.subscribe(&[]);
    while let Some(ev) = stream.next().await {
        match ev {
            Ev::Identity(id) => ship.lock().unwrap().identity = Some(*id),
            Ev::Summary(s) => ship.lock().unwrap().summary = s.map(|b| *b),
            Ev::Roster(r) => ship.lock().unwrap().roster = r,
            Ev::Health(h) => ship.lock().unwrap().health = h,
            Ev::Question { event, question } => {
                inbox.lock().unwrap().apply(event, *question);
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
                    let label = s
                        .roster
                        .iter()
                        .find(|p| p.id == pane.pane_id)
                        .map(|p| p.label.clone())
                        .filter(|l| !l.is_empty())
                        .unwrap_or_else(|| pane.pane_id.clone());
                    s.activity.push_out(&label, seq, &bytes);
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
            _ => {}
        }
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
        .route("/api/ships/:id", get(api_ship))
        .route("/api/ships/:id/ws", get(api_ship_ws))
        .route("/api/ships/:id/scrollback", get(api_ship_scrollback))
        .route("/api/ships/:id/input", post(api_ship_input))
        .route("/api/ships/:id/control", post(api_ship_control))
        .route("/api/questions", get(api_questions))
        .route("/api/questions/:id/answer", post(api_answer))
        .route("/api/dock", post(api_dock))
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

async fn require_session(
    State(state): State<AppState>,
    req: axum::extract::Request,
    next: Next,
) -> Response {
    if state.auth.session_ok(req.headers()) {
        return next.run(req).await;
    }
    // Browser navigations → login page; API → 401.
    if req.uri().path().starts_with("/api/") {
        (
            StatusCode::UNAUTHORIZED,
            Json(json!({"error": "unauthorized"})),
        )
            .into_response()
    } else {
        Redirect::to("/login").into_response()
    }
}

async fn index() -> Response {
    serve_asset("index.html")
}

async fn asset(Path(path): Path<String>) -> Response {
    serve_asset(&format!("assets/{path}"))
}

fn serve_asset(path: &str) -> Response {
    match Assets::get(path) {
        Some(content) => {
            let mime = mime_guess::from_path(path).first_or_octet_stream();
            (
                [(header::CONTENT_TYPE, mime.as_ref())],
                content.data.into_owned(),
            )
                .into_response()
        }
        None => (StatusCode::NOT_FOUND, "not found").into_response(),
    }
}

async fn login_page() -> Response {
    serve_asset("login.html")
}

#[derive(serde::Deserialize)]
struct LoginBody {
    password: String,
}

async fn login(State(state): State<AppState>, Json(body): Json<LoginBody>) -> Response {
    // Blunt brute force with a fixed delay on failure (mirrors the bridge gate).
    if !state.auth.check_password(&body.password) {
        tokio::time::sleep(std::time::Duration::from_millis(600)).await;
        return (StatusCode::UNAUTHORIZED, Json(json!({"ok": false}))).into_response();
    }
    let cookie = format!(
        "{COOKIE}={}; HttpOnly; SameSite=Strict; Path=/",
        state.auth.mint_cookie()
    );
    ([(header::SET_COOKIE, cookie)], Json(json!({"ok": true}))).into_response()
}

async fn logout() -> Response {
    let cookie = format!("{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0");
    ([(header::SET_COOKIE, cookie)], Json(json!({"ok": true}))).into_response()
}

async fn api_fleet(State(state): State<AppState>) -> Json<Value> {
    Json(state.manager.fleet_snapshot())
}

async fn api_ship(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    match state.manager.ship_detail(&id) {
        Some(v) => Json(v).into_response(),
        None => (
            StatusCode::NOT_FOUND,
            Json(json!({ "error": "no such ship" })),
        )
            .into_response(),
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

async fn api_answer(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<AnswerBody>,
) -> Response {
    match state.manager.answer(&id, &body.text, body.option_key).await {
        Ok(()) => Json(json!({"ok": true})).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": e})),
        )
            .into_response(),
    }
}

async fn api_dock(State(state): State<AppState>, Json(req): Json<DockRequest>) -> Response {
    match state.manager.dock(req).await {
        Ok(instance_id) => Json(json!({"ok": true, "instance_id": instance_id})).into_response(),
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Json(json!({"ok": false, "error": e})),
        )
            .into_response(),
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
        // `xo-confirm-required` / `view-scope` are actionable client states, not server
        // faults — surface the reason so the UI can re-prompt (confirm) or disable.
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": e})),
        )
            .into_response(),
    }
}

#[derive(serde::Deserialize)]
struct ShipControlBody {
    pane_id: String,
    /// `C-c` | `C-d` | `esc` | `enter` (the broker's frozen control-key set).
    key: String,
}

async fn api_ship_control(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<ShipControlBody>,
) -> Response {
    let Some(key) = parse_control_key(&body.key) else {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": "unknown control key"})),
        )
            .into_response();
    };
    match state.manager.send_control(&id, &body.pane_id, key).await {
        Ok(()) => Json(json!({"ok": true})).into_response(),
        Err(e) => (
            StatusCode::BAD_REQUEST,
            Json(json!({"ok": false, "error": e})),
        )
            .into_response(),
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
        return (StatusCode::NOT_FOUND, "no such ship").into_response();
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
    let tail = screens.tail(&pane);
    let first = json!({ "t": "snap", "id": pane, "seq": 0, "b64": b64(&tail) }).to_string();
    if socket.send(Message::Text(first)).await.is_err() {
        return;
    }
    let mut rx = screens.subscribe();
    loop {
        tokio::select! {
            r = rx.recv() => match r {
                Ok(chunk) if chunk.pane_id == pane => {
                    let t = if chunk.is_snapshot { "snap" } else { "out" };
                    let msg = json!({ "t": t, "id": pane, "seq": chunk.seq, "b64": b64(&chunk.bytes) }).to_string();
                    if socket.send(Message::Text(msg)).await.is_err() {
                        break;
                    }
                }
                Ok(_) => {} // a chunk for another pane — ignore
                Err(RecvError::Lagged(_)) => {} // a slow viewer skipped some — keep going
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
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Json(json!({ "ok": false, "error": e })),
        )
            .into_response(),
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
    let router = app(manager, auth).merge(mcp_router(tools, cfg.mcp_token.clone()));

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
    use super::reject_in_process_flagxo;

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
