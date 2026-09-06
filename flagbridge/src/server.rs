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
    /// The ship's own background tasks (`run_ship` + `poll_ship_health`). Kept INSIDE
    /// the state so the `ships` map entry is the single atomic registration: whoever
    /// removes the entry (undock, same-id re-dock) holds exactly the tasks to abort.
    tasks: Vec<tokio::task::JoinHandle<()>>,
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
            tasks: vec![],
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
        let t_run = tokio::spawn(run_ship(ship.clone(), inbox, adapter.clone()));
        // Health probe (§9.4.4: DARK within three failed polls).
        let t_poll = tokio::spawn(poll_ship_health(ship.clone(), adapter, self.poll_interval));
        ship.lock().unwrap().tasks = vec![t_run, t_poll];
        if let Some(old) = self.ships.insert(instance_id.clone(), ship) {
            // A re-dock of the same id replaces — and aborts — the previous pair.
            abort_ship_tasks(&old);
        }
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
            return Err(if self.ships.contains_key(id) {
                UndockError::ViewScope
            } else {
                UndockError::Unknown
            });
        };
        let label = ship_label(&ship.lock().unwrap());
        // Stop the tasks that were keeping it alive — they are the ones recorded in the
        // very entry we just removed.
        abort_ship_tasks(&ship);
        // Its Fleet-Inbox questions go with it: with the stream gone nothing could ever
        // answer or resolve them (they would sit open for the daemon's lifetime).
        let dropped = self.inbox.lock().unwrap().remove_ship(id);
        if !dropped.is_empty() {
            tracing::info!(ship = id, questions = ?dropped, "undock dropped the ship's inbox questions");
        }
        let _ = self.audit.append(&crate::audit::AuditRow::undock(
            Some(who.to_string()),
            id,
            label.clone(),
        ));
        Ok(label)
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

    /// The ONE documented ship shape (P1-server, spec §9.1 V10 / §9.4 item 3;
    /// ARCHITECTURE.md "Console API contracts"). `fleet_snapshot` emits exactly this per
    /// ship and `ship_detail` EXTENDS it with the drill-in extras, so a viewer can read
    /// any card field from either route. Every key is always present (`null` where
    /// documented, never absent). `open` is the ship's open Fleet-Inbox count, computed
    /// by the caller under the inbox lock (lock order is always inbox → ship).
    fn ship_card(s: &ShipState, open: usize) -> serde_json::Map<String, Value> {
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
            "health": health_str(&s.health),
            "xo": xo_str(xo),
            "identified": identified,
            "summary_age_ms": summary_age_ms,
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
        });
        match card {
            Value::Object(m) => m,
            _ => unreachable!("json! object literal"),
        }
    }

    /// This ship's OPEN Fleet-Inbox questions (the card's `open_questions`).
    fn open_questions_for(inbox: &FleetInbox, s: &ShipState) -> usize {
        let iid = s.identity.as_ref().map(|i| i.instance_id.as_str());
        inbox
            .active_sorted()
            .iter()
            .filter(|q| Some(q.instance_id.as_str()) == iid && q.is_open())
            .count()
    }

    /// The FLEET snapshot the browser renders (one card per ship).
    pub fn fleet_snapshot(&self) -> Value {
        let inbox = self.inbox.lock().unwrap();
        let ships: Vec<Value> = self
            .ships
            .iter()
            .map(|e| {
                let s = e.value().lock().unwrap();
                Value::Object(Self::ship_card(&s, Self::open_questions_for(&inbox, &s)))
            })
            .collect();
        json!({ "ships": ships })
    }

    /// Per-ship detail for the drill-in (§9.7): the full card (`ship_card`) PLUS the
    /// full crew roster (per-worker label/role/topic/model/status), the full Mission
    /// summary (for mission.mjs), the granted scope and the activity/bus feeds.
    /// Questions are filtered client-side from `/api/questions` by `instance_id`.
    /// `None` if no such ship. (Console-half telemetry — no wire change.)
    pub fn ship_detail(&self, id: &str) -> Option<Value> {
        let inbox = self.inbox.lock().unwrap();
        let ship = self.ships.get(id)?;
        let s = ship.value().lock().unwrap();
        let mut card = Self::ship_card(&s, Self::open_questions_for(&inbox, &s));
        // The scope the ship granted this console (`view`/`control`/`xo`) — drives the
        // drill-in arm-to-type gate (S6 Stage 2b). `view` = read-only, no CONTROL panel.
        card.insert("scope".into(), json!(scope_str(s.adapter.scope())));
        // Full per-worker roster (id/label/role/ready/paused/user_active/topic/model/…).
        card.insert("crew_panes".into(), json!(s.roster));
        // Full Mission summary for mission.mjs (null until the ship reports one).
        card.insert("summary".into(), json!(s.summary));
        // S6 Stage 2a: the live per-worker activity tail + bus/traffic log, folded from
        // the ship's `out`/`bus` frames (bounded rings; oldest→newest). Empty arrays
        // until the ship streams them. Console-only telemetry — no wire change.
        card.insert("activity".into(), json!(s.activity.recent_activity(150)));
        card.insert("bus".into(), json!(s.activity.recent_bus(60)));
        Some(Value::Object(card))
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

/// The card's `summary_age_ms` for a Mission summary stamped `generated_at`, as of
/// `now`: `now − generated_at` clamped at 0 (a ship clock slightly ahead of ours must
/// never read as a negative age), `None` when the stamp is empty/unparseable — so the
/// viewer sees `null` ("never reported"), not a bogus 0.
fn summary_age_ms_at(generated_at: &str, now: i64) -> Option<i64> {
    rfc3339_to_ms(generated_at).map(|g| now.saturating_sub(g).max(0))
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
        .route("/api/ships/:id", get(api_ship).delete(api_undock))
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

/// `GET /login[?next=…&reason=expired]`. The server is the single authority on `next`:
/// a `next` that is not a same-origin relative path (`sanitize_next` refuses it) is
/// stripped by bouncing to a clean `/login` (keeping `reason=expired`), so the login
/// page's own `next` handling can only ever see a value the server already vetted —
/// a crafted `/login?next=/%09/evil.com` never reaches the client regex.
async fn login_page(Query(q): Query<std::collections::HashMap<String, String>>) -> Response {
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
    serve_asset("login.html")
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

async fn api_answer(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<AnswerBody>,
) -> Response {
    match state.manager.answer(&id, &body.text, body.option_key).await {
        Ok(()) => Json(json!({"ok": true})).into_response(),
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
}

async fn api_ship_control(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<ShipControlBody>,
) -> Response {
    let Some(key) = parse_control_key(&body.key) else {
        return json_err(StatusCode::BAD_REQUEST, "unknown control key");
    };
    match state.manager.send_control(&id, &body.pane_id, key).await {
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
    use super::{
        json_err, login_redirect, manager_err, percent_encode_path, reject_in_process_flagxo,
        sanitize_next,
    };
    use axum::http::StatusCode;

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
