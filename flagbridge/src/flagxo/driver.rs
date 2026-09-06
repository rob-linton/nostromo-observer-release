//! The Flag XO headless driver (§9.4.4, S8.3). Drives the `flagxo` headless `claude`
//! session turn-by-turn on a timer — `/fleet-tick` every 30 min, `/fleet-review` every
//! 4 h, NO `/loop` — with skip-if-running (alert after two skips), respawn-on-overflow
//! with a `[recovery]` kickstarter (2-min cooldown), and shed-on-host-pressure.
//!
//! The cadence + lifecycle is a pure state machine ([`FlagXoDriver`]) that node-free
//! unit tests exercise; [`run`] is the live loop that spawns the session (needs a real
//! `claude`; the `flagxo` login is the operator's S8.5).

use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use nostromo_headless::{HeadlessEvent, HeadlessSession};

use super::{FlagBridgeTools, LEASE_TTL_MS};

/// `/fleet-tick` every 30 min, `/fleet-review` every 4 h (§9.4.4, operator decision).
pub const FLEET_TICK_MS: i64 = 30 * 60 * 1000;
pub const FLEET_REVIEW_MS: i64 = 4 * 60 * 60 * 1000;
/// Alert after this many consecutive skips (the previous turn is still outstanding).
pub const SKIP_ALERT_THRESHOLD: u32 = 2;
/// A respawn (context overflow) is rate-limited to one per this window.
pub const RESPAWN_COOLDOWN_MS: i64 = 2 * 60 * 1000;

/// Tools the Flag XO session is DENIED at spawn (`--disallowedTools`), code-enforcing
/// the shipped `flagxo-home/.claude/settings.json` deny-list. Under
/// `normal permission checks` (which the flagxo keeps so it never hangs on a
/// prompt) that settings deny-list is otherwise inert — the CLI emits no permission
/// control-requests and would run these anyway. This makes it actually enforced
/// (defense-in-depth; OS confinement, operator S8.5, remains the primary boundary).
/// MUST stay in sync with the settings.json `permissions.deny` array (asserted by a
/// test). The MCP layer already withholds send_input/read_screen ("the AI never types");
/// this closes the general Bash/WebFetch/WebSearch escape.
pub const FLAGXO_DISALLOWED: &[&str] = &["Bash", "WebFetch", "WebSearch"];

pub fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

/// A scheduled turn.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Turn {
    FleetTick,
    FleetReview,
}

impl Turn {
    pub fn command(&self) -> &'static str {
        match self {
            Turn::FleetTick => "/fleet-tick",
            Turn::FleetReview => "/fleet-review",
        }
    }
}

/// What the driver decides to do on a timer / event.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum DriverAction {
    /// Send this turn command to the headless session's stdin.
    SendTurn(String),
    /// Skip this fire (with a reason); no turn sent.
    Skip(String),
    /// Alert the operator (two-skips / stuck).
    Alert(String),
    /// Respawn the session and kick it with this `[recovery]` prompt.
    Respawn(String),
    /// Post the off-station line and shed (host pressure).
    PostOffStation(String),
    /// Nothing is due.
    Idle,
}

/// Whether a headless event is a context-overflow (terminal for the conversation) —
/// mirrors the term's fatal-context detector: the "too long" phrase AND a corroborating
/// context/token/maximum signal, so prose mentioning it can't trigger a destructive respawn.
pub fn is_overflow(event: &HeadlessEvent) -> bool {
    if let HeadlessEvent::Result {
        is_error: true,
        result: Some(text),
        ..
    } = event
    {
        let t = text.to_ascii_lowercase();
        return t.contains("too long")
            && (t.contains("context") || t.contains("token") || t.contains("maximum"));
    }
    false
}

/// The `[recovery]` kickstarter after a respawn on overflow.
pub fn recovery_kickstarter() -> String {
    "[recovery] Context was cleared. Re-orient: read your CLAUDE.md, FLEET_PLAN.md and \
     FLEET_STATUS.md, call list_harnesses(), reconcile the fleet picture, then resume the \
     /fleet-tick cadence. You are observe-only until the fleet lease is read once, and \
     every verb() is refused fleet-gate-not-passed until the gate passes."
        .to_string()
}

/// The cadence + lifecycle state machine.
pub struct FlagXoDriver {
    last_fleet_tick_ms: i64,
    last_fleet_review_ms: i64,
    turn_in_flight: bool,
    consecutive_skips: u32,
    last_respawn_ms: i64,
    shed: bool,
    lease_read: bool,
    /// A DIFFERENT Flag Bridge holds a live fleet lease → this bridge stays observe-only
    /// (§9.4.4 / T15), even after it has read the lease.
    observe_only_peer: bool,
    /// Cadence, env-overridable (`FLAGBRIDGE_FLEET_TICK_MS` / `FLAGBRIDGE_FLEET_REVIEW_MS`);
    /// defaults [`FLEET_TICK_MS`] / [`FLEET_REVIEW_MS`]. Overridden short for verification.
    fleet_tick_ms: i64,
    fleet_review_ms: i64,
    /// Verbs queued by the flagxo (always empty in tier i — verbs are refused); on a
    /// shed they are abandoned and never re-sent on restart (§9.4.4).
    queued_verbs: Vec<String>,
}

fn env_i64(key: &str, default: i64) -> i64 {
    std::env::var(key)
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(default)
}

fn env_f64(key: &str, default: f64) -> f64 {
    std::env::var(key)
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(default)
}

/// `/proc/pressure/memory`'s `some avg10` (0.0 if unavailable) — rising = memory pressure.
fn mem_psi_avg10() -> f64 {
    std::fs::read_to_string("/proc/pressure/memory")
        .ok()
        .and_then(|s| {
            s.lines().find(|l| l.starts_with("some ")).and_then(|l| {
                l.split_whitespace()
                    .find_map(|kv| kv.strip_prefix("avg10="))
                    .and_then(|v| v.parse().ok())
            })
        })
        .unwrap_or(0.0)
}

impl FlagXoDriver {
    /// Seed so the first turn fires one interval after `now` (not immediately).
    pub fn new(now_ms: i64) -> Self {
        FlagXoDriver {
            last_fleet_tick_ms: now_ms,
            last_fleet_review_ms: now_ms,
            turn_in_flight: false,
            consecutive_skips: 0,
            last_respawn_ms: 0,
            shed: false,
            lease_read: false,
            observe_only_peer: false,
            fleet_tick_ms: env_i64("FLAGBRIDGE_FLEET_TICK_MS", FLEET_TICK_MS),
            fleet_review_ms: env_i64("FLAGBRIDGE_FLEET_REVIEW_MS", FLEET_REVIEW_MS),
            queued_verbs: Vec::new(),
        }
    }

    pub fn mark_lease_read(&mut self) {
        self.lease_read = true;
    }
    /// May this bridge dispatch a fleet-tick turn? Observe-only until the fleet lease has
    /// been read once (§9.4.4) AND no peer Flag Bridge holds a live lease.
    pub fn can_act(&self) -> bool {
        self.lease_read && !self.observe_only_peer
    }

    /// Sync the fleet lease off `#nostromo-bus` (§9.4.4 / T15). If a DIFFERENT bridge
    /// holds a still-live lease, stay observe-only; otherwise acquire/renew it. Either
    /// way the lease has now been READ once, lifting the observe-only-until-read gate.
    /// Returns whether this bridge may act. No `claude` needed — testable directly.
    pub async fn sync_lease(&mut self, tools: &FlagBridgeTools, me: &str, now_ms: i64) -> bool {
        let r = tools.read_lease(me, now_ms).await;
        self.lease_read = true;
        if r.get("live_peer")
            .and_then(|v| v.as_bool())
            .unwrap_or(false)
        {
            self.observe_only_peer = true;
            return false;
        }
        tools.acquire_lease(me, now_ms).await;
        self.observe_only_peer = false;
        true
    }
    pub fn is_shed(&self) -> bool {
        self.shed
    }
    pub fn in_flight(&self) -> bool {
        self.turn_in_flight
    }

    /// Which turn is due; `/fleet-review` takes precedence when both are due.
    pub fn due_turn(&self, now_ms: i64) -> Option<Turn> {
        if now_ms - self.last_fleet_review_ms >= self.fleet_review_ms {
            Some(Turn::FleetReview)
        } else if now_ms - self.last_fleet_tick_ms >= self.fleet_tick_ms {
            Some(Turn::FleetTick)
        } else {
            None
        }
    }

    /// The timer fired. Skip while a turn is in flight (alert after two skips); else
    /// fire the due turn.
    pub fn on_timer(&mut self, now_ms: i64) -> DriverAction {
        if self.shed {
            return DriverAction::Skip("shed".into());
        }
        let Some(turn) = self.due_turn(now_ms) else {
            return DriverAction::Idle;
        };
        if self.turn_in_flight {
            self.consecutive_skips += 1;
            if self.consecutive_skips >= SKIP_ALERT_THRESHOLD {
                return DriverAction::Alert(format!(
                    "Flag XO turn skipped {} times — the previous turn is still outstanding",
                    self.consecutive_skips
                ));
            }
            return DriverAction::Skip("turn-in-flight".into());
        }
        self.turn_in_flight = true;
        self.consecutive_skips = 0;
        match turn {
            Turn::FleetTick => self.last_fleet_tick_ms = now_ms,
            Turn::FleetReview => {
                // A review resets both clocks (it subsumes a tick).
                self.last_fleet_review_ms = now_ms;
                self.last_fleet_tick_ms = now_ms;
            }
        }
        DriverAction::SendTurn(turn.command().into())
    }

    /// A turn completed (a `Result` event).
    pub fn on_turn_end(&mut self) {
        self.turn_in_flight = false;
        self.consecutive_skips = 0;
    }

    /// Context overflow → respawn with the recovery kickstarter, rate-limited.
    pub fn on_overflow(&mut self, now_ms: i64) -> DriverAction {
        self.turn_in_flight = false;
        if now_ms - self.last_respawn_ms < RESPAWN_COOLDOWN_MS {
            return DriverAction::Skip("respawn-cooldown".into());
        }
        self.last_respawn_ms = now_ms;
        DriverAction::Respawn(recovery_kickstarter())
    }

    /// Host pressure → shed: post off-station, abandon queued verbs (never re-sent).
    pub fn on_host_pressure(&mut self) -> DriverAction {
        self.shed = true;
        self.turn_in_flight = false;
        self.queued_verbs.clear(); // abandoned; never re-sent on restart
        DriverAction::PostOffStation("Flag XO off station (host pressure)".into())
    }
    pub fn on_pressure_clear(&mut self) {
        self.shed = false;
    }
}

/// The live loop: spawn the `flagxo` headless session and drive it on the cadence.
/// Needs a real `claude` in `cwd` (the operator's `flagxo` home, S8.5). `flag_id` is this
/// bridge's stable fleet-lease holder id. Returns on a fatal spawn error; otherwise runs
/// until the process is dropped.
pub async fn run(cwd: String, tools: Arc<FlagBridgeTools>, flag_id: String) -> anyhow::Result<()> {
    let mut driver = FlagXoDriver::new(now_ms());
    let mut session =
        HeadlessSession::spawn_with_disallowed(&cwd, false, FLAGXO_DISALLOWED).await?;
    let mut last_timer = now_ms();
    // Seed so the fleet lease is synced on the FIRST iteration (before any turn fires),
    // then renewed every TTL/2 (5-min TTL → ~2.5 min) so it never lapses between ticks.
    let mut last_lease = now_ms() - LEASE_TTL_MS;
    // Memory-pressure shed: above `psi_shed` (some avg10) the Flag XO stops dispatching
    // turns; it resumes below `psi_clear`. systemd MemoryMax hard-caps the cgroup regardless.
    let psi_shed = env_f64("FLAGBRIDGE_PSI_SHED", 30.0);
    let psi_clear = psi_shed / 3.0;
    let mut last_psi = 0i64;

    // A 1 s event poll interleaved with a cadence check — this avoids holding an
    // `events.recv()` borrow across a `send_turn` (both need `&mut session`).
    loop {
        let now = now_ms();

        // PSI shed gate (≤ every 5 s): under host memory pressure the Flag XO stops
        // dispatching turns (no new heavy work) so it can't add OOM pressure on the shared
        // box; it resumes when pressure clears.
        if now - last_psi >= 5_000 {
            last_psi = now;
            let psi = mem_psi_avg10();
            if !driver.is_shed() && psi >= psi_shed {
                if let DriverAction::PostOffStation(msg) = driver.on_host_pressure() {
                    tracing::warn!(psi, "host memory pressure — Flag XO off station: {msg}");
                    let _ = tools.post_flag(&msg, now).await;
                }
            } else if driver.is_shed() && psi <= psi_clear {
                driver.on_pressure_clear();
                tracing::info!(psi, "host pressure cleared — Flag XO back on station");
            }
        }

        // Observe-only until the fleet lease is read once; a peer's live lease keeps this
        // bridge observe-only (§9.4.4 / T15).
        if now - last_lease >= LEASE_TTL_MS / 2 {
            last_lease = now;
            driver.sync_lease(&tools, &flag_id, now).await;
        }

        // Gate the cadence on the lease: no fleet-tick turn is dispatched while
        // observe-only (lease unread, a peer holds a live lease, or shed under pressure —
        // on_timer returns Skip while shed).
        if now - last_timer >= 1_000 && driver.can_act() {
            last_timer = now;
            match driver.on_timer(now) {
                DriverAction::SendTurn(cmd) => {
                    tools.begin_fleet_tick();
                    if let Err(e) = session.send_turn(&cmd).await {
                        tracing::warn!("flagxo send_turn failed: {e}");
                        driver.on_turn_end();
                    }
                }
                DriverAction::Alert(msg) => tracing::warn!("{msg}"),
                DriverAction::PostOffStation(msg) => {
                    let _ = tools.post_flag(&msg, now).await;
                }
                _ => {}
            }
        }

        match tokio::time::timeout(Duration::from_secs(1), session.events.recv()).await {
            Ok(Some(event)) => {
                if is_overflow(&event) {
                    if let DriverAction::Respawn(kick) = driver.on_overflow(now_ms()) {
                        let old = std::mem::replace(
                            &mut session,
                            HeadlessSession::spawn_with_disallowed(&cwd, false, FLAGXO_DISALLOWED)
                                .await?,
                        );
                        old.stop().await;
                        let _ = session.send_turn(&kick).await;
                    }
                } else if event.is_turn_end() {
                    driver.on_turn_end();
                }
            }
            Ok(None) => {
                // stdout closed → the process exited; respawn + re-orient.
                tracing::warn!("flagxo session exited; respawning");
                let old = std::mem::replace(
                    &mut session,
                    HeadlessSession::spawn_with_disallowed(&cwd, false, FLAGXO_DISALLOWED).await?,
                );
                old.stop().await;
                let _ = session.send_turn(&recovery_kickstarter()).await;
            }
            Err(_) => {} // 1 s timeout — loop to re-check the cadence
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn fires_the_due_turn_and_resets_the_clock() {
        let mut d = FlagXoDriver::new(0);
        // Nothing due immediately after seeding.
        assert_eq!(d.on_timer(1000), DriverAction::Idle);
        // A fleet-tick is due after 30 min.
        assert_eq!(
            d.on_timer(FLEET_TICK_MS),
            DriverAction::SendTurn("/fleet-tick".into())
        );
        assert!(d.in_flight());
        // The clock reset → nothing due 1 s later (a fresh interval must elapse).
        assert_eq!(d.on_timer(FLEET_TICK_MS + 1000), DriverAction::Idle);
        // The NEXT interval, still in flight → skip-if-running.
        assert_eq!(
            d.on_timer(FLEET_TICK_MS * 2),
            DriverAction::Skip("turn-in-flight".into())
        );
    }

    #[test]
    fn skip_if_running_alerts_after_two_skips() {
        let mut d = FlagXoDriver::new(0);
        d.on_timer(FLEET_TICK_MS); // fires, in flight
                                   // Next due tick while in flight → skip (1).
        let t2 = FLEET_TICK_MS * 2;
        assert_eq!(d.on_timer(t2), DriverAction::Skip("turn-in-flight".into()));
        // Second skip → alert.
        let t3 = FLEET_TICK_MS * 3;
        assert!(matches!(d.on_timer(t3), DriverAction::Alert(_)));
        // The turn ends → the next due tick fires normally.
        d.on_turn_end();
        assert_eq!(
            d.on_timer(FLEET_TICK_MS * 4),
            DriverAction::SendTurn("/fleet-tick".into())
        );
    }

    #[test]
    fn fleet_review_takes_precedence_when_both_due() {
        let mut d = FlagXoDriver::new(0);
        assert_eq!(
            d.on_timer(FLEET_REVIEW_MS),
            DriverAction::SendTurn("/fleet-review".into())
        );
    }

    #[test]
    fn overflow_respawns_with_cooldown() {
        let mut d = FlagXoDriver::new(0);
        d.on_timer(FLEET_TICK_MS); // in flight
        let now = FLEET_TICK_MS + 5000;
        assert!(matches!(d.on_overflow(now), DriverAction::Respawn(_)));
        assert!(!d.in_flight(), "overflow clears in-flight");
        // A second overflow within the cooldown is skipped.
        assert_eq!(
            d.on_overflow(now + 1000),
            DriverAction::Skip("respawn-cooldown".into())
        );
        // After the cooldown, respawn again.
        assert!(matches!(
            d.on_overflow(now + RESPAWN_COOLDOWN_MS + 1),
            DriverAction::Respawn(_)
        ));
    }

    #[test]
    fn host_pressure_sheds_and_skips_turns() {
        let mut d = FlagXoDriver::new(0);
        assert!(matches!(
            d.on_host_pressure(),
            DriverAction::PostOffStation(_)
        ));
        assert!(d.is_shed());
        // While shed, even a due turn is skipped.
        assert_eq!(d.on_timer(FLEET_TICK_MS), DriverAction::Skip("shed".into()));
        d.on_pressure_clear();
        assert!(!d.is_shed());
        assert_eq!(
            d.on_timer(FLEET_TICK_MS),
            DriverAction::SendTurn("/fleet-tick".into())
        );
    }

    #[test]
    fn observe_only_until_lease_read() {
        let mut d = FlagXoDriver::new(0);
        assert!(!d.can_act(), "observe-only until the lease is read");
        d.mark_lease_read();
        assert!(d.can_act());
    }

    #[test]
    fn overflow_detection_needs_both_signals() {
        let overflow = HeadlessEvent::Result {
            is_error: true,
            result: Some("Prompt is too long: 250000 tokens > maximum".into()),
            cost_usd: 0.0,
            raw: json!({}),
        };
        assert!(is_overflow(&overflow));
        // Prose mentioning "too long" without a context/token signal does NOT trip it.
        let benign = HeadlessEvent::Result {
            is_error: false,
            result: Some("that plan is too long to summarise".into()),
            cost_usd: 0.0,
            raw: json!({}),
        };
        assert!(!is_overflow(&benign));
    }
}
