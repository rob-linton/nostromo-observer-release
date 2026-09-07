//! The Flag XO **beat** — the driver's periodic self-report, and the only channel by
//! which the console can learn that the AI tier is alive.
//!
//! # Why this exists
//!
//! On 2026-09-07 the Flag XO produced nothing for 21 hours while `systemctl` reported
//! `active`. The driver was running, dispatching on cadence, and every turn was failing
//! to authenticate. The journal held exactly one line — `Flag XO driver starting` — for
//! the whole period, because an error `Result` satisfies `is_turn_end()` and was counted
//! as a completed turn. **A perfectly working driver and a totally failing one were
//! byte-identical in the journal.**
//!
//! The lesson that shapes this module is narrower than "add logging":
//!
//! * **Absence must be legible.** A dead driver stops sending. So the console derives
//!   staleness from *its own* receipt clock at READ time and never stores a verdict —
//!   a stored `state: "live"` would be written only by a living driver and would then
//!   sit frozen on the wall forever once it died.
//! * **A transcript is not liveness.** A frozen tile and a quiet tile look the same, and
//!   silence was the observed defect. So the beat leads with counters and timestamps
//!   (`turns_failed`, `cost_usd_total`, `last_turn_end_ms`), not with prose.
//! * **Never a bare freshness field.** `last_turn_end_ms` moves on failure too, because
//!   hiding that would misrepresent a churning driver as a stalled one — so it is always
//!   paired with `last_turn_ok`. Freshness alone would have read as health for 21 hours.
//!
//! # What is deliberately NOT in the payload
//!
//! No token, ever — not the OAuth token, not the MCP bearer. The auth block carries an
//! **allowlist of four non-identifying fields** from `claude auth status --json`; the
//! command emits `email`, `orgId` and `orgName` too, and those are dropped, because they
//! are fixed deployment constants that cannot vary between beats (so they diagnose
//! nothing) while the beat is a durable record behind a shared console password. Note
//! `orgName` contains the email verbatim, so dropping `email` alone would not help.
//!
//! No model prose. Tool-use *names* are carried (they prove the MCP leg works) but never
//! tool arguments and never assistant text.

use std::sync::Arc;
use std::time::Duration;

use nostromo_headless::HeadlessEvent;
use serde_json::{json, Map, Value};

/// How often the driver emits a beat.
pub const BEAT_EVERY_MS: i64 = 60_000;
/// Bounded recent-raw-event ring carried in each beat (the rolling window the console
/// merges + dedups). Sized to comfortably cover a beat interval of Flag XO activity.
pub const EVENT_RING_CAP: usize = 200;
/// Missed beats before the console calls it STALE / DARK.
///
/// Deliberately **not** the ship constants `STALE_SECS`/`DARK_SECS` (30 min / 2 h). Those
/// are calibrated to a ship's Mission-summary cadence, and 30 min is exactly the Flag XO's
/// own `FLEET_TICK_MS` — so at those thresholds a Flag XO resting between two healthy
/// ticks and one that died 29 minutes ago would be the same value, and a dead driver would
/// read LIVE for half an hour. That is the very ambiguity this module exists to remove.
pub const BEAT_STALE_SECS: i64 = 180;
pub const BEAT_DARK_SECS: i64 = 600;

/// How often the auth probe runs (a `claude auth status --json` subprocess).
pub const AUTH_PROBE_EVERY_MS: i64 = 60_000;

/// Everything learned from the event stream that the driver's cadence state machine does
/// not itself track. Every field here was previously **discarded**: the driver's event
/// handling was an `if/else if` chain in which all three arms tested `Result`, with no
/// terminating `else`, so `Init`, `Assistant`, `User`, `Delta`, `RateLimit` and `Other`
/// executed no code at all.
#[derive(Default)]
pub struct SessionObs {
    /// From `Init` — the only evidence a respawn happened, the only report of which model
    /// the Flag XO is actually on, and the only report of its permission posture.
    pub session_id: String,
    pub model: String,
    pub permission_mode: String,
    /// Bumped on every `Init`. A changed generation is proof of a respawn; an unchanged
    /// one is proof of none — previously answerable only by watching the child pid in `ps`.
    pub generation: u64,
    pub spawned_at_ms: i64,

    /// From `Assistant` — intra-turn liveness, finer-grained than the 30-minute turn
    /// cadence. Distinguishes "a turn is genuinely running" from "a turn is wedged".
    pub last_assistant_ms: i64,
    /// Deduped tool NAMES from the most recent turn. Seeing `list_harnesses` here is
    /// direct proof the TLS + bearer MCP leg to the console is working — the leg that
    /// otherwise fails completely silently. Names only: never arguments.
    pub last_tool_uses: Vec<String>,
    pub tool_uses_last_turn: usize,
    /// `User` events are tool results coming back. Counted, never stored.
    pub tool_results: u64,

    /// From `RateLimit`. Only `rate_limit_info.rateLimitType` is attested by a real
    /// capture; `resetsAt`/`utilization` belong to the separate HTTP usage endpoint the
    /// broker polls, NOT to this stream, so they are not claimed here. The whole
    /// `rate_limit_info` object is logged once per distinct key-set instead, so the
    /// schema discloses itself rather than being asserted.
    pub rate_limit_type: String,
    pub last_rate_limit_ms: i64,
    pub rate_limit_events: u64,

    /// Schema-drift tripwire: the stdout schema is undocumented and will drift.
    pub unknown_kinds: Vec<String>,
    pub unknown_events: u64,

    /// Turns whose `Result` actually carried a `total_cost_usd` field. `parse_event`
    /// uses `unwrap_or(0.0)`, so an ABSENT field and a genuine zero both read `$0.00` —
    /// the present-but-empty class. This count keeps the two distinguishable.
    pub turns_with_cost_field: u64,

    /// A bounded ring of recent RAW events, rendered PRIVACY-SAFE — event KIND plus
    /// metadata only (tool NAMES, model, cost, rate-limit type), never assistant prose and
    /// never tool arguments, the same stance as the rest of this module. Carried in the
    /// beat so the console can retain and serve the Flag XO's live activity feed for its
    /// wall tile. Each entry is `{seq, ts, kind, detail}`.
    pub recent_events: std::collections::VecDeque<Value>,
    /// Monotonic id stamped on each recorded event. `SessionObs` lives for the whole driver
    /// process (a respawn replaces the session, not the obs), so this is monotonic across
    /// respawns and lets the console dedup the overlapping windows successive beats carry.
    pub event_seq: u64,
}

impl SessionObs {
    /// Fold one event into the observations. Returns `true` if the event was recognised;
    /// a `false` has already been recorded as an unknown kind.
    ///
    /// This is an exhaustive `match`, not a boolean chain, so that a future
    /// `HeadlessEvent` variant is a **compile error** here rather than another silent
    /// discard. That property is the point: the previous code could gain a variant and
    /// drop it forever without a single warning.
    pub fn observe(&mut self, event: &HeadlessEvent, now_ms: i64) -> bool {
        self.record_event_line(event, now_ms);
        match event {
            HeadlessEvent::Init {
                session_id,
                model,
                permission_mode,
            } => {
                self.session_id = session_id.clone();
                self.model = model.clone();
                self.permission_mode = permission_mode.clone();
                self.generation = self.generation.saturating_add(1);
                self.spawned_at_ms = now_ms;
                true
            }
            HeadlessEvent::Assistant { tool_uses, .. } => {
                self.last_assistant_ms = now_ms;
                if !tool_uses.is_empty() {
                    self.tool_uses_last_turn = tool_uses.len();
                    let mut names: Vec<String> = Vec::new();
                    for t in tool_uses {
                        if !names.contains(t) {
                            names.push(t.clone());
                        }
                    }
                    self.last_tool_uses = names;
                }
                true
            }
            HeadlessEvent::User { .. } => {
                self.tool_results = self.tool_results.saturating_add(1);
                true
            }
            // Never emitted for the Flag XO — the driver spawns with `partial=false` —
            // but named explicitly so the match stays exhaustive.
            HeadlessEvent::Delta { .. } => true,
            HeadlessEvent::Result { raw, .. } => {
                if raw.get("total_cost_usd").is_some() {
                    self.turns_with_cost_field = self.turns_with_cost_field.saturating_add(1);
                }
                true
            }
            HeadlessEvent::RateLimit { raw } => {
                self.rate_limit_events = self.rate_limit_events.saturating_add(1);
                self.last_rate_limit_ms = now_ms;
                if let Some(t) = raw
                    .get("rate_limit_info")
                    .and_then(|i| i.get("rateLimitType"))
                    .and_then(Value::as_str)
                {
                    self.rate_limit_type = t.to_string();
                }
                true
            }
            HeadlessEvent::Other { kind, .. } => {
                self.unknown_events = self.unknown_events.saturating_add(1);
                if !self.unknown_kinds.iter().any(|k| k == kind) {
                    self.unknown_kinds.push(kind.clone());
                }
                false
            }
        }
    }

    /// Append a PRIVACY-SAFE rendering of one event to the recent-events ring: KIND plus
    /// metadata only — tool NAMES, model, cost, rate-limit type — NEVER assistant text and
    /// NEVER tool arguments. Bounded; the oldest line drops past `EVENT_RING_CAP`.
    fn record_event_line(&mut self, event: &HeadlessEvent, now_ms: i64) {
        let (kind, detail): (&str, String) = match event {
            HeadlessEvent::Init {
                model,
                permission_mode,
                ..
            } => ("init", format!("model={model} mode={permission_mode}")),
            HeadlessEvent::Assistant { tool_uses, .. } => {
                let mut names: Vec<&str> = Vec::new();
                for t in tool_uses {
                    let n = t.as_str();
                    if !names.contains(&n) {
                        names.push(n);
                    }
                }
                (
                    "assistant",
                    if names.is_empty() {
                        String::new()
                    } else {
                        format!("tools={}", names.join(","))
                    },
                )
            }
            HeadlessEvent::User { .. } => ("tool_result", String::new()),
            HeadlessEvent::Delta { .. } => ("delta", String::new()),
            HeadlessEvent::Result { raw, .. } => (
                "result",
                match raw.get("total_cost_usd").and_then(Value::as_f64) {
                    Some(c) => format!("cost=${c:.4}"),
                    None => String::new(),
                },
            ),
            HeadlessEvent::RateLimit { raw } => (
                "ratelimit",
                raw.get("rate_limit_info")
                    .and_then(|i| i.get("rateLimitType"))
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string(),
            ),
            HeadlessEvent::Other { kind, .. } => ("other", kind.clone()),
        };
        self.event_seq = self.event_seq.saturating_add(1);
        self.recent_events.push_back(json!({
            "seq": self.event_seq,
            "ts": now_ms,
            "kind": kind,
            "detail": detail,
        }));
        while self.recent_events.len() > EVENT_RING_CAP {
            self.recent_events.pop_front();
        }
    }
}

/// The four fields of `claude auth status --json` that are safe to publish, as a JSON
/// object. `None` when the probe could not be run or parsed — reported as such rather
/// than as a fabricated "not logged in", which would be a different (and alarming) claim.
///
/// 🚨 **This proves a credential is PRESENT, not that it WORKS.** Measured on reviewnode
/// 2026-09-07: with a deliberately invalid `CLAUDE_CODE_OAUTH_TOKEN`, this command
/// returns `loggedIn: true, authMethod: "oauth_token"` while every real turn fails
/// `401 OAuth access token is invalid`. So `logged_in: true` here is necessary but not
/// sufficient — the turn counters in the same beat are what actually prove the tier
/// works, and a reader must not treat this block as a health verdict on its own.
pub async fn auth_snapshot() -> Option<Value> {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_WORKERS").as_deref() == Ok("1")) { return None; }
    let agent_dir = std::env::var_os("NOSTROMO_REVIEW_AGENT_DIR").map(std::path::PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(|p| std::path::PathBuf::from(p).join(".nostromo-review-agent")))?;
    if !agent_dir.is_absolute() { return None; }
    let out = tokio::time::timeout(
        Duration::from_secs(20),
        tokio::process::Command::new("claude")
            .env("CLAUDE_CONFIG_DIR", &agent_dir)
            .env("CLAUDE_SECURESTORAGE_CONFIG_DIR", &agent_dir)
            .env_remove("ANTHROPIC_API_KEY")
            .env_remove("ANTHROPIC_AUTH_TOKEN")
            .env_remove("CLAUDE_CODE_OAUTH_TOKEN")
            .args(["auth", "status", "--json"])
            .output(),
    )
    .await
    .ok()?
    .ok()?;
    let v: Value = serde_json::from_slice(&out.stdout).ok()?;
    // An explicit allowlist, never a passthrough of the parsed object: a future CLI
    // version that adds a field must not be able to silently widen what we publish.
    let mut m = Map::new();
    for (out_key, in_key) in [
        ("logged_in", "loggedIn"),
        ("auth_method", "authMethod"),
        ("api_provider", "apiProvider"),
        ("subscription_type", "subscriptionType"),
    ] {
        if let Some(x) = v.get(in_key) {
            m.insert(out_key.to_string(), x.clone());
        }
    }
    Some(Value::Object(m))
}

/// POSTs the beat to the console. Built once and reused.
///
/// The driver is the ONLY component that can carry this data across the login boundary:
/// the console runs as `flag` with `ProtectHome=read-only` and `/home/reviewer` is `0750
/// flagxo:flagxo`, so no file the driver writes is readable by the console. The network
/// is the only channel, and this is it.
pub struct BeatSender {
    http: reqwest::Client,
    url: String,
    token: String,
}

/// Derive the beat URL from the MCP URL's origin, unless overridden.
///
/// `FLAG_BRIDGE_MCP_URL` is `https://127.0.0.1:8930/mcp`; the beat lands on the same
/// origin at `/flagxo/beat`. It is NOT under `/api/`, deliberately: `/api/*` carries a
/// contract that every non-2xx body is JSON, enforced by a middleware that wraps only
/// the console's own router — a merged sibling route would return a text/plain 401 and
/// quietly break that invariant.
pub fn beat_url_from_env() -> Option<String> {
    if let Ok(u) = std::env::var("FLAGBRIDGE_BEAT_URL") {
        if !u.is_empty() {
            return Some(u);
        }
    }
    let mcp = std::env::var("FLAG_BRIDGE_MCP_URL").ok()?;
    let rest = mcp.split("://").nth(1)?;
    let origin = rest.split('/').next()?;
    let scheme = mcp.split("://").next()?;
    Some(format!("{scheme}://{origin}/flagxo/beat"))
}

impl BeatSender {
    /// Build from the driver's own environment. Returns `None` (with a log) when the beat
    /// cannot be configured, so the driver runs on unchanged — a beat is diagnostics, and
    /// must never be able to stop the Flag XO from working.
    pub fn from_env() -> Option<Self> {
        let url = beat_url_from_env()?;
        let token = std::env::var("FLAGBRIDGE_MCP_TOKEN").ok()?;
        crate::tls::ensure_ring_provider();
        let mut b = reqwest::Client::builder().timeout(Duration::from_secs(5));
        // Trust the console's own CA. NOT `tls::pinned_client_config`: that verifier pins
        // the SPKI of the LEAF certificate, but the deployed anchor
        // (`NODE_EXTRA_CA_CERTS`) is the CA certificate — a different SPKI — so pinning
        // against it would fail every handshake. CA-trust is the correct shape here.
        match std::env::var("NODE_EXTRA_CA_CERTS") {
            Ok(path) if !path.is_empty() => match std::fs::read(&path) {
                Ok(pem) => match reqwest::Certificate::from_pem(&pem) {
                    Ok(cert) => b = b.add_root_certificate(cert),
                    Err(e) => {
                        tracing::error!("flagxo beat: CA at {path} is not valid PEM: {e}");
                        return None;
                    }
                },
                Err(e) => {
                    tracing::error!("flagxo beat: cannot read CA {path}: {e}");
                    return None;
                }
            },
            // No CA + an https console would silently fall back to the webpki roots and
            // fail to verify a self-signed console. Fail loudly instead of beating into
            // the void. Plain http is the legitimate FLAGBRIDGE_TLS=0 dev path.
            _ if url.starts_with("https") => {
                tracing::error!(
                    "flagxo beat: {url} is https but NODE_EXTRA_CA_CERTS is unset — refusing \
                     to send beats that cannot verify the console"
                );
                return None;
            }
            _ => {}
        }
        match b.build() {
            Ok(http) => Some(BeatSender { http, url, token }),
            Err(e) => {
                tracing::error!("flagxo beat: client build failed: {e}");
                None
            }
        }
    }

    /// Fire one beat. Errors are logged and swallowed: a wedged console must never stall
    /// the driver's cadence, and a failed beat is itself visible as a gap in the arrival
    /// times the console measures.
    pub async fn send(&self, body: &Value) {
        match self
            .http
            .post(&self.url)
            .bearer_auth(&self.token)
            .json(body)
            .send()
            .await
        {
            Ok(r) if r.status().is_success() => {}
            Ok(r) => tracing::warn!("flagxo beat: console returned {}", r.status()),
            Err(e) => tracing::warn!("flagxo beat: POST {} failed: {e}", self.url),
        }
    }
}

/// Assemble the beat body. Pure: every input is passed in, so this is unit-testable
/// without a driver, a session or a console.
#[allow(clippy::too_many_arguments)]
pub fn build_beat(
    flag_id: &str,
    now_ms: i64,
    driver_started_ms: i64,
    child_pid: Option<u32>,
    child_alive: bool,
    psi_avg10: f64,
    d: &super::driver::FlagXoDriver,
    obs: &SessionObs,
    auth: Option<&Value>,
) -> Value {
    json!({
        "flag_id": flag_id,
        "sent_at_ms": now_ms,
        "driver_started_ms": driver_started_ms,
        "driver_pid": std::process::id(),
        "child_pid": child_pid,
        "child_alive": child_alive,

        // ---- the turn record: what actually proves the tier is doing work ----
        "turn_in_flight": d.in_flight(),
        "last_turn_end_ms": d.last_turn_end_ms(),
        // Never read the timestamp above without this. A driver failing every turn keeps
        // a FRESH last_turn_end_ms, and for 21 hours that freshness was exactly what made
        // total failure look like health.
        "last_turn_ok": d.last_turn_ok(),
        "last_failure": d.last_failure(),
        "turns_ok": d.turns_ok(),
        "turns_failed": d.turns_failed(),
        "consecutive_failures": d.consecutive_failures(),
        "consecutive_skips": d.consecutive_skips(),
        // A cumulative $0.0000 across a day of due turns is proof of death that no
        // "the process is running" can argue with. Paired with the count of turns that
        // actually carried the field, so a missing field can't masquerade as a real zero.
        "cost_usd_total": d.cost_usd_total(),
        "turns_with_cost_field": obs.turns_with_cost_field,

        // ---- the cadence gates: why a quiet driver is quiet ----
        "next_due_ms": d.next_due_ms(),
        "shed": d.is_shed(),
        "psi_avg10": psi_avg10,
        "can_act": d.can_act(),
        // Reported separately, never collapsed into can_act: that is an AND of the two,
        // so a bare `can_act:false` cannot say whether the lease was never read or a peer
        // holds it — and a beat whose job is explaining silence must not merge two
        // different reasons for silence into one bit.
        "lease_read": d.lease_read(),
        "observe_only_peer": d.observe_only_peer(),

        // ---- the session: previously unknowable outside /home/reviewer ----
        "session": {
            "session_id": obs.session_id,
            "model": obs.model,
            "permission_mode": obs.permission_mode,
            "generation": obs.generation,
            "spawned_at_ms": obs.spawned_at_ms,
        },
        "last_assistant_ms": obs.last_assistant_ms,
        "last_tool_uses": obs.last_tool_uses,
        "tool_uses_last_turn": obs.tool_uses_last_turn,
        "tool_results": obs.tool_results,
        // The recent RAW event stream (privacy-safe: KIND + metadata, never prose/args), a
        // rolling window the console retains + dedups by `seq` and serves as the Flag XO's
        // live activity feed for its wall tile.
        "recent_events": obs.recent_events,

        "rate_limit": {
            "type": obs.rate_limit_type,
            "last_ms": obs.last_rate_limit_ms,
            "events": obs.rate_limit_events,
        },
        "unknown_event_kinds": obs.unknown_kinds,
        "unknown_events": obs.unknown_events,

        // Presence, not validity — see `auth_snapshot`.
        "auth": auth,
    })
}

/// Shared handle so `run()` can hold an optional sender without `Option` gymnastics.
pub type MaybeSender = Option<Arc<BeatSender>>;
