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

use super::beat;
use super::{FlagBridgeTools, LEASE_TTL_MS};

/// `/fleet-tick` every 30 min, `/fleet-review` every 4 h (§9.4.4, operator decision).
pub const FLEET_TICK_MS: i64 = 30 * 60 * 1000;
pub const FLEET_REVIEW_MS: i64 = 4 * 60 * 60 * 1000;
/// Alert after this many consecutive skips (the previous turn is still outstanding).
pub const SKIP_ALERT_THRESHOLD: u32 = 2;
/// Consecutive FAILED turns before the driver escalates instead of repeating. Low
/// on purpose: three dead turns on a 30-minute cadence is already 90 minutes of a
/// Flag XO that looks alive and is producing nothing.
pub const FAILURE_ALERT_THRESHOLD: u32 = 3;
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

/// A turn that ENDED IN ERROR but is not an overflow — auth failure, rate limit,
/// anything else. Returns the message so the caller can log the real reason.
///
/// WHY THIS EXISTS (2026-09-07). The Flag XO produced nothing for 18.3 hours. Its
/// credential file had been rewritten with `refreshToken: ""` and `expiresAt: 0`,
/// so 36 consecutive turns ended with "Failed to authenticate: OAuth session
/// expired and could not be refreshed". `is_overflow` matched none of them — it
/// requires "too long" — so every one fell through to `event.is_turn_end()`, which
/// is `matches!(self, Result { .. })` and therefore TRUE FOR AN ERROR RESULT. Each
/// failure was counted as a completed turn: `turn_in_flight` cleared, the skip
/// alert never fired, and nothing was logged. A perfectly working driver and a
/// totally failing one were byte-identical in the journal.
pub fn failure_of(event: &HeadlessEvent) -> Option<&str> {
    if is_overflow(event) {
        return None; // overflow has its own path: respawn + re-orient
    }
    match event {
        HeadlessEvent::Result {
            is_error: true,
            result,
            ..
        } => Some(result.as_deref().unwrap_or("(no message)")),
        _ => None,
    }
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
    /// Turns that ended in error, back to back. 36 identical failures is not a
    /// transient, so this escalates rather than repeating forever.
    consecutive_failures: u32,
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

    // ---- heartbeat evidence (2026-09-07) ------------------------------------------
    // Everything below exists to make a DEAD Flag XO look different from a QUIET one.
    // That distinction is the entire defect: for 21 h the service was `active`, the
    // driver was dispatching on cadence, and every turn was failing — and nothing
    // anywhere could tell that apart from a fleet with nothing to say.
    /// When the last turn ENDED, and whether it ended by working.
    ///
    /// These two are a pair and must never be read apart. A bare `last_turn_end_ms`
    /// stamped on both paths is actively worse than nothing: a Flag XO failing every
    /// single turn would show a *fresh* timestamp and read as the healthiest thing on
    /// the console. `last_turn_ok` is what stops the freshness of a failure being
    /// mistaken for evidence of work.
    last_turn_end_ms: i64,
    last_turn_ok: bool,
    /// Why the last failure failed, truncated. `None` until one happens.
    last_failure: Option<String>,
    /// Lifetime turn counters and cumulative spend. Cheap, and decisive in hindsight:
    /// over the 21 h outage these would have read `ok=0, failed=42, cost=$0.00`, which
    /// no amount of "the process is running" can argue with.
    turns_ok: u64,
    turns_failed: u64,
    cost_usd_total: f64,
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

/// How long after process start the FIRST fleet-tick is due.
///
/// The driver used to seed `last_fleet_tick_ms = now`, so a fresh process waited a FULL
/// `fleet_tick_ms` — 30 minutes — before its first turn, and every restart reset that
/// clock. On 2026-09-07 four restarts inside seven minutes meant the Flag XO never ticked
/// at all: each restart was well inside the window the previous one had not finished
/// waiting out, so the cadence could never begin. A tier that is restarted more often
/// than its own period is, in effect, permanently silent.
///
/// A minute, not zero: firing instantly on boot would make a crash-loop hammer the fleet,
/// and the session needs a moment to become interactive. Long enough to be safe, short
/// enough that a restart is not indistinguishable from a hang.
pub const FIRST_TICK_DELAY_MS: i64 = 60 * 1000;

impl FlagXoDriver {
    /// Seed so the first fleet-tick is due [`FIRST_TICK_DELAY_MS`] after `now` (not
    /// immediately, and NOT a full interval — see the constant).
    ///
    /// The review clock keeps the full interval: a fresh process has nothing to review
    /// yet, and a 4-hour deep pass on every restart would be waste, not diligence.
    pub fn new(now_ms: i64) -> Self {
        let fleet_tick_ms = env_i64("FLAGBRIDGE_FLEET_TICK_MS", FLEET_TICK_MS);
        // Backdate the tick clock so `due_turn` sees the first one owed in a minute.
        // `min` keeps this correct when the cadence is overridden SHORTER than the delay
        // (verification runs do that) — the tick is then simply due at its own period,
        // never backdated into the past.
        let first_tick_backdate = (fleet_tick_ms - FIRST_TICK_DELAY_MS).max(0);
        FlagXoDriver {
            last_fleet_tick_ms: now_ms - first_tick_backdate,
            last_fleet_review_ms: now_ms,
            turn_in_flight: false,
            consecutive_skips: 0,
            consecutive_failures: 0,
            last_respawn_ms: 0,
            shed: false,
            lease_read: false,
            observe_only_peer: false,
            fleet_tick_ms,
            fleet_review_ms: env_i64("FLAGBRIDGE_FLEET_REVIEW_MS", FLEET_REVIEW_MS),
            queued_verbs: Vec::new(),
            // 0 = "no turn has ever ended", which the console renders as such rather
            // than as an epoch-0 timestamp. `last_turn_ok` starts FALSE so a driver
            // that has never completed a turn cannot read as one that just succeeded.
            last_turn_end_ms: 0,
            last_turn_ok: false,
            last_failure: None,
            turns_ok: 0,
            turns_failed: 0,
            cost_usd_total: 0.0,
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

    /// A turn completed SUCCESSFULLY (a `Result` with `is_error: false`).
    pub fn on_turn_end(&mut self, now_ms: i64, cost_usd: f64) {
        self.turn_in_flight = false;
        self.consecutive_skips = 0;
        self.consecutive_failures = 0;
        self.last_turn_end_ms = now_ms;
        self.last_turn_ok = true;
        self.last_failure = None;
        self.turns_ok = self.turns_ok.saturating_add(1);
        self.cost_usd_total += cost_usd;
    }

    /// A turn ENDED IN ERROR. Returns how many have failed back to back.
    ///
    /// `turn_in_flight` clears because the turn genuinely ended — the session is
    /// idle again and refusing to clear it would wedge the driver silently in a
    /// different way, and would also stop it recovering by itself once the fault is
    /// fixed. What must NOT happen is clearing it *as if it succeeded*: the failure
    /// is counted here, `consecutive_skips` is left alone, and the caller logs and
    /// escalates. That is the difference between "the turn is over" and "the turn
    /// worked", which the old code could not express.
    pub fn on_turn_failed(&mut self, now_ms: i64, why: &str) -> u32 {
        self.turn_in_flight = false;
        self.consecutive_failures = self.consecutive_failures.saturating_add(1);
        self.last_turn_end_ms = now_ms;
        // The load-bearing line. The turn ENDED — so the timestamp moves, because
        // pretending otherwise would hide a driver that is alive and churning — but it
        // ended by FAILING, and `last_turn_ok=false` is what keeps those two facts from
        // collapsing into the single misleading "recent activity" the journal showed.
        self.last_turn_ok = false;
        self.last_failure = Some(why.chars().take(300).collect());
        self.turns_failed = self.turns_failed.saturating_add(1);
        self.consecutive_failures
    }

    pub fn consecutive_failures(&self) -> u32 {
        self.consecutive_failures
    }
    pub fn consecutive_skips(&self) -> u32 {
        self.consecutive_skips
    }
    /// Has the fleet lease been read even once? Reported SEPARATELY from
    /// [`Self::observe_only_peer`] on purpose: `can_act()` is the AND of the two, so a
    /// bare `can_act=false` cannot distinguish "the lease has never been read" from "a
    /// peer bridge holds it" — and a heartbeat whose whole job is explaining silence
    /// must not merge two different reasons for silence into one bit.
    pub fn lease_read(&self) -> bool {
        self.lease_read
    }
    pub fn observe_only_peer(&self) -> bool {
        self.observe_only_peer
    }
    /// When the last turn ended (ms epoch), or 0 if none ever has. Only meaningful
    /// beside [`Self::last_turn_ok`] — see the field docs.
    pub fn last_turn_end_ms(&self) -> i64 {
        self.last_turn_end_ms
    }
    pub fn last_turn_ok(&self) -> bool {
        self.last_turn_ok
    }
    pub fn last_failure(&self) -> Option<&str> {
        self.last_failure.as_deref()
    }
    pub fn turns_ok(&self) -> u64 {
        self.turns_ok
    }
    pub fn turns_failed(&self) -> u64 {
        self.turns_failed
    }
    pub fn cost_usd_total(&self) -> f64 {
        self.cost_usd_total
    }

    /// When the next turn is due (ms epoch) — the EARLIER of the two deadlines.
    ///
    /// `due_turn` prefers a review when BOTH are already overdue, but that is a
    /// tie-break for which command to send, not for when the next one is owed, so the
    /// minimum is the right answer here. Read it beside `can_act`/`shed`: while the
    /// driver is observe-only or shed the timer block never runs, so this deadline
    /// slides into the past without anything firing — which is informative, not a bug,
    /// but only if the reader can see why.
    pub fn next_due_ms(&self) -> i64 {
        (self.last_fleet_review_ms + self.fleet_review_ms)
            .min(self.last_fleet_tick_ms + self.fleet_tick_ms)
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

    // The beat: the only channel by which the console can learn this tier is alive (it
    // runs as `flag`, cannot read `/home/reviewer`, and this process writes no file it
    // could read). `None` if it cannot be configured — diagnostics must never be able to
    // stop the Flag XO working.
    let driver_started_ms = now_ms();
    let beat_sender = beat::BeatSender::from_env().map(Arc::new);
    if beat_sender.is_none() {
        tracing::warn!("flagxo beat: not configured — the console cannot see this tier");
    }
    let beat_every = env_i64("FLAGBRIDGE_BEAT_MS", beat::BEAT_EVERY_MS);
    let mut last_beat = 0i64;
    let mut last_auth_probe = 0i64;
    let mut auth: Option<serde_json::Value> = None;
    let mut obs = beat::SessionObs::default();
    let mut last_psi_seen = 0.0f64;

    // A 1 s event poll interleaved with a cadence check — this avoids holding an
    // `events.recv()` borrow across a `send_turn` (both need `&mut session`).
    loop {
        let now = now_ms();

        // The auth probe, on its own cadence and SKIPPED WHILE SHED: `claude auth status`
        // is a Node process with a ~174 MB peak RSS, and spawning one under the very host
        // memory pressure the shed exists to relieve would be precisely wrong. It does not
        // touch the credential file (verified) — which matters, because a rewritten
        // credential file is what caused the outage this beat exists to expose.
        if !driver.is_shed() && now - last_auth_probe >= beat::AUTH_PROBE_EVERY_MS {
            last_auth_probe = now;
            auth = beat::auth_snapshot().await;
        }

        // The beat itself. Emitted at the TOP of the loop body, where no borrow of
        // `session` is live, so reading the child's status cannot collide with
        // `send_turn`/`events.recv()` (both of which need `&mut session`).
        if now - last_beat >= beat_every {
            last_beat = now;
            let (child_pid, child_alive) = session.child_status();
            let body = beat::build_beat(
                &flag_id,
                now,
                driver_started_ms,
                child_pid,
                child_alive,
                last_psi_seen,
                &driver,
                &obs,
                auth.as_ref(),
            );
            // To the journal AND to the console. The journal line is what would have
            // broken the 21-hour silence on its own, and it keeps working when the
            // console is down; the POST is what puts it in front of the operator.
            tracing::info!(
                turns_ok = driver.turns_ok(),
                turns_failed = driver.turns_failed(),
                consecutive_failures = driver.consecutive_failures(),
                last_turn_ok = driver.last_turn_ok(),
                cost_usd_total = driver.cost_usd_total(),
                child_alive,
                shed = driver.is_shed(),
                can_act = driver.can_act(),
                "flagxo beat"
            );
            if let Some(s) = &beat_sender {
                s.send(&body).await;
            }
        }

        // PSI shed gate (≤ every 5 s): under host memory pressure the Flag XO stops
        // dispatching turns (no new heavy work) so it can't add OOM pressure on the shared
        // box; it resumes when pressure clears.
        if now - last_psi >= 5_000 {
            last_psi = now;
            let psi = mem_psi_avg10();
            last_psi_seen = psi;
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
                    // The journal had NO per-dispatch line, so 41 dead ticks and 41 good
                    // ones looked identical: "driver starting", then silence. One line per
                    // dispatch makes the cadence visible on its own.
                    tracing::info!(
                        consecutive_failures = driver.consecutive_failures(),
                        "flagxo dispatching turn: {}",
                        cmd.chars().take(60).collect::<String>()
                    );
                    tools.begin_fleet_tick();
                    if let Err(e) = session.send_turn(&cmd).await {
                        // A send that never left is a FAILED turn, not a completed one.
                        let n = driver.on_turn_failed(now, &format!("send_turn: {e}"));
                        tracing::error!(consecutive = n, "flagxo send_turn failed: {e}");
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
                // EVERY event is observed first. This used to be an `if/else if` chain in
                // which all three arms tested `Result` and there was no terminating
                // `else` — so `Init`, `Assistant`, `User`, `RateLimit` and `Other` ran no
                // code at all and vanished. `observe` is an exhaustive `match`, which
                // makes a future variant a compile error rather than another silent drop.
                if !obs.observe(&event, now) {
                    if let HeadlessEvent::Other { kind, .. } = &event {
                        tracing::debug!(kind = %kind, "flagxo unrecognised stream event");
                    }
                }
                if let HeadlessEvent::Init {
                    session_id, model, ..
                } = &event
                {
                    // The only evidence a respawn happened, and the only report of which
                    // model this tier is actually running — unknowable from outside
                    // /home/flagxo, which the console cannot read.
                    tracing::info!(
                        session_id = %session_id,
                        model = %model,
                        generation = obs.generation,
                        "flagxo session init"
                    );
                }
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
                } else if let Some(why) = failure_of(&event) {
                    // A FAILED turn. `is_turn_end()` is `matches!(self, Result{..})` and
                    // is TRUE here, so without this branch a failure was indistinguishable
                    // from success — which is how 36 dead turns left no trace at all.
                    let why = why.chars().take(300).collect::<String>();
                    let n = driver.on_turn_failed(now, &why);
                    tracing::error!(consecutive = n, "flagxo turn FAILED (not overflow): {why}");
                    if n >= FAILURE_ALERT_THRESHOLD {
                        let msg = format!("Flag XO: {n} consecutive turns FAILED — latest: {why}");
                        tracing::error!("{msg}");
                        let _ = tools.post_flag(&msg, now).await;
                    }
                } else if let HeadlessEvent::Result { cost_usd, .. } = &event {
                    driver.on_turn_end(now, *cost_usd);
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

    // ---- an ERROR turn must not read as a completed one -------------------------
    //
    // THE PRODUCTION SILENCE (2026-09-07). The Flag XO produced nothing for 18.3 h.
    // Its credential file had been rewritten with refreshToken:"" and expiresAt:0, so
    // 36 consecutive turns ended "Failed to authenticate: OAuth session expired and
    // could not be refreshed". `is_overflow` requires "too long" and matched none of
    // them, so each fell through to `event.is_turn_end()` — which is
    // `matches!(self, Result{..})` and is TRUE for an error Result. Every failure was
    // counted as a completed turn. A perfectly working driver and a totally failing
    // one were byte-identical in the journal.

    fn auth_failure() -> HeadlessEvent {
        HeadlessEvent::Result {
            is_error: true,
            result: Some(
                "Failed to authenticate: OAuth session expired and could not be refreshed".into(),
            ),
            cost_usd: 0.0,
            raw: json!({}),
        }
    }

    #[test]
    fn an_auth_failure_is_a_failed_turn_not_a_completed_one() {
        let ev = auth_failure();
        // The premise the old code got wrong, asserted explicitly so this test cannot
        // pass for the wrong reason: the event DOES look like a turn end.
        assert!(
            ev.is_turn_end(),
            "an error Result is still a Result — that is the trap"
        );
        assert!(!is_overflow(&ev), "an auth failure is not an overflow");
        let why = failure_of(&ev).expect("an is_error Result must be classified as a failure");
        assert!(
            why.contains("OAuth session expired"),
            "the real reason survives: {why}"
        );
    }

    #[test]
    fn overflow_keeps_its_own_path_and_is_not_double_counted_as_a_failure() {
        // The control. Without it, `failure_of` could match everything and the overflow
        // respawn would be broken while these tests still passed.
        let ev = HeadlessEvent::Result {
            is_error: true,
            result: Some("prompt is too long: 210000 tokens > maximum 200000".into()),
            cost_usd: 0.0,
            raw: json!({}),
        };
        assert!(is_overflow(&ev));
        assert!(
            failure_of(&ev).is_none(),
            "overflow respawns; it must not also count as a failure"
        );
    }

    #[test]
    fn a_successful_turn_is_not_a_failure_and_clears_the_streak() {
        // The other control: a healthy Result must stay healthy, or the fix would
        // alert forever on a working Flag XO.
        let ok = HeadlessEvent::Result {
            is_error: false,
            result: Some("done".into()),
            cost_usd: 0.01,
            raw: json!({}),
        };
        assert!(ok.is_turn_end());
        assert!(
            failure_of(&ok).is_none(),
            "a non-error Result is not a failure"
        );
        let mut d = FlagXoDriver::new(0);
        d.on_turn_failed(1, "boom");
        d.on_turn_failed(1, "boom");
        assert_eq!(d.consecutive_failures(), 2);
        d.on_turn_end(1, 0.0);
        assert_eq!(
            d.consecutive_failures(),
            0,
            "a real success clears the streak"
        );
    }

    #[test]
    fn consecutive_failures_escalate_rather_than_repeating_forever() {
        let mut d = FlagXoDriver::new(0);
        let mut n = 0;
        for _ in 0..36 {
            n = d.on_turn_failed(1, "boom");
        }
        assert_eq!(
            n, 36,
            "36 identical failures is not a transient and must be counted"
        );
        assert!(
            n >= FAILURE_ALERT_THRESHOLD,
            "and must cross the escalation threshold"
        );
        // A failed turn ENDS the turn — refusing to clear in_flight would wedge the
        // driver silently in a different way and stop it recovering by itself once the
        // operator fixes the credential.
        assert!(!d.in_flight(), "the turn is over, even though it failed");
    }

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
        d.on_turn_end(1, 0.0);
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

    // ---- the beat: a DEAD Flag XO must not be able to look like a QUIET one ----------
    //
    // These assert the properties the 21-hour outage proved were missing. Each one is
    // written so that reverting the fix makes it FAIL, not so that it passes on the
    // current code — a test that cannot go red is not evidence.

    #[test]
    fn a_failing_turn_moves_the_clock_but_is_never_marked_ok() {
        // THE defect, in one assertion. `last_turn_end_ms` deliberately advances on a
        // failure (a driver churning through failed turns is NOT stalled, and pretending
        // its clock is frozen would misreport it). What must never happen is the pair
        // reading as success. If `on_turn_failed` ever set `last_turn_ok = true` — or if
        // a reader consulted the timestamp alone — a totally dead tier would present as
        // the freshest thing on the console, which is exactly what happened for 21 h.
        let mut d = FlagXoDriver::new(0);
        d.on_turn_end(1_000, 0.05);
        assert!(d.last_turn_ok());
        assert_eq!(d.last_turn_end_ms(), 1_000);

        d.on_turn_failed(2_000, "Failed to authenticate: OAuth session expired");
        assert_eq!(
            d.last_turn_end_ms(),
            2_000,
            "the turn genuinely ended, so the clock moves"
        );
        assert!(
            !d.last_turn_ok(),
            "but it ended by FAILING — freshness must never be readable as health"
        );
        assert_eq!(
            d.turns_ok(),
            1,
            "the failure must not be counted as a success"
        );
        assert_eq!(d.turns_failed(), 1);
        assert!(d.last_failure().unwrap().contains("OAuth session expired"));
    }

    #[test]
    fn cost_stays_zero_across_a_day_of_failures_which_is_itself_the_proof() {
        // The cheapest signal that cannot be faked by a healthy-looking process: a Flag
        // XO cannot run 42 fleet-ticks for free. Over the real outage these counters read
        // ok=0 / failed=42 / $0.00 while `systemctl` said `active`.
        let mut d = FlagXoDriver::new(0);
        for i in 0..42 {
            d.on_turn_failed(i, "Failed to authenticate");
        }
        assert_eq!(d.turns_ok(), 0);
        assert_eq!(d.turns_failed(), 42);
        assert_eq!(
            d.cost_usd_total(),
            0.0,
            "no work was done, and the spend says so"
        );
        // The control: a real turn must move the meter, or the assertion above passes
        // for the trivial reason that nothing ever moves it.
        d.on_turn_end(100, 0.087_962);
        assert!(
            d.cost_usd_total() > 0.0,
            "a genuine turn must register spend"
        );
    }

    #[test]
    fn lease_read_and_peer_are_reported_separately_not_collapsed_into_can_act() {
        // `can_act()` is the AND of two independent gates, so a bare `can_act:false`
        // cannot say WHICH one is holding the driver quiet. A beat whose entire job is
        // explaining silence must not merge two reasons for silence into one bit.
        let mut d = FlagXoDriver::new(0);
        assert!(!d.can_act());
        assert!(!d.lease_read(), "never read is distinguishable...");
        assert!(!d.observe_only_peer(), "...from a peer holding the lease");
        d.mark_lease_read();
        assert!(d.can_act());
        assert!(d.lease_read());
        assert!(!d.observe_only_peer());
    }

    #[test]
    fn next_due_is_the_earlier_deadline_not_the_preferred_turn() {
        // `due_turn` prefers a review when BOTH are overdue, but that is a tie-break for
        // which command to send — not for when the next one is owed.
        //
        // Asserted against the SEEDED first-tick deadline rather than a bare
        // `FLEET_TICK_MS`: the constructor deliberately backdates the tick clock so a
        // fresh process ticks within a minute, and pinning the old value here would make
        // this test fail for the seeding fix rather than for the property it names.
        let mut d = FlagXoDriver::new(0);
        const { assert!(FLEET_TICK_MS < FLEET_REVIEW_MS) };
        assert_eq!(
            d.next_due_ms(),
            FIRST_TICK_DELAY_MS,
            "the first tick is owed long before the review"
        );
        // Once the cadence is running, the ordinary interval is what governs.
        let _ = d.on_timer(FIRST_TICK_DELAY_MS + 1);
        d.on_turn_end(FIRST_TICK_DELAY_MS + 2, 0.0);
        assert_eq!(
            d.next_due_ms(),
            FIRST_TICK_DELAY_MS + 1 + FLEET_TICK_MS,
            "the tick is still owed long before the review"
        );
    }

    #[test]
    fn every_stream_event_is_observed_and_none_is_silently_dropped() {
        // The structural defect: the old handler was an if/else-if chain whose every arm
        // tested `Result`, with NO terminating else — so Init/Assistant/User/RateLimit
        // ran no code at all. Each assertion below fails if its variant stops being
        // folded in.
        use super::beat::SessionObs;
        let mut o = SessionObs::default();

        assert!(o.observe(
            &HeadlessEvent::Init {
                session_id: "s1".into(),
                model: "claude-opus-4-8".into(),
                permission_mode: "default".into(),
            },
            10,
        ));
        assert_eq!(o.generation, 1, "a respawn must be countable");
        assert_eq!(
            o.model, "claude-opus-4-8",
            "the tier's model was previously unknowable"
        );
        assert_eq!(o.permission_mode, "default");

        assert!(o.observe(
            &HeadlessEvent::Assistant {
                text: "working".into(),
                tool_uses: vec!["list_harnesses".into(), "list_harnesses".into()],
                raw: json!({}),
            },
            20,
        ));
        assert_eq!(o.last_assistant_ms, 20, "intra-turn liveness");
        assert_eq!(
            o.last_tool_uses,
            vec!["list_harnesses".to_string()],
            "names are deduped — and seeing one at all is the proof the MCP leg works"
        );

        assert!(o.observe(&HeadlessEvent::User { raw: json!({}) }, 30));
        assert_eq!(o.tool_results, 1);

        assert!(o.observe(
            &HeadlessEvent::RateLimit {
                raw: json!({"rate_limit_info": {"rateLimitType": "five_hour"}}),
            },
            40,
        ));
        assert_eq!(
            o.rate_limit_type, "five_hour",
            "a 5h cap and a weekly cap need different operator responses"
        );

        // An unknown kind is the one thing `observe` reports as unrecognised — but it is
        // still RECORDED, so schema drift becomes visible instead of invisible.
        assert!(!o.observe(
            &HeadlessEvent::Other {
                kind: "system/compact_boundary".into(),
                raw: json!({}),
            },
            50,
        ));
        assert_eq!(o.unknown_events, 1);
        assert_eq!(o.unknown_kinds, vec!["system/compact_boundary".to_string()]);
    }

    #[test]
    fn a_result_without_a_cost_field_is_distinguishable_from_a_genuine_zero() {
        // present-but-empty: `parse_event` uses unwrap_or(0.0), so an ABSENT
        // total_cost_usd and a real $0.00 are the same number. The paired count is what
        // keeps "the field was missing" from masquerading as "the turn was free".
        use super::beat::SessionObs;
        let mut o = SessionObs::default();
        o.observe(
            &HeadlessEvent::Result {
                is_error: false,
                result: None,
                cost_usd: 0.0,
                raw: json!({}), // no total_cost_usd
            },
            1,
        );
        assert_eq!(o.turns_with_cost_field, 0, "the field was absent");
        o.observe(
            &HeadlessEvent::Result {
                is_error: false,
                result: None,
                cost_usd: 0.0,
                raw: json!({"total_cost_usd": 0.0}),
            },
            2,
        );
        assert_eq!(o.turns_with_cost_field, 1, "a real zero was reported");
    }

    #[test]
    fn the_beat_never_carries_a_token_or_identifying_account_fields() {
        // The beat is durable and sits behind a SHARED console password, so the auth
        // block is an allowlist, never a passthrough. `orgName` matters specifically:
        // it contains the email verbatim, so dropping `email` alone would not help.
        use super::beat::{build_beat, SessionObs};
        let d = FlagXoDriver::new(0);
        let obs = SessionObs::default();
        let auth = json!({"logged_in": true, "auth_method": "oauth_token"});
        let b = build_beat("flagxo", 1, 0, Some(42), true, 0.0, &d, &obs, Some(&auth));
        let s = serde_json::to_string(&b).unwrap();
        for banned in [
            "CLAUDE_CODE_OAUTH_TOKEN",
            "accessToken",
            "refreshToken",
            "sk-ant-",
            "email",
            "orgId",
            "orgName",
            "FLAGBRIDGE_MCP_TOKEN",
        ] {
            assert!(
                !s.contains(banned),
                "the beat must never carry {banned}: {s}"
            );
        }
        assert!(
            s.contains("\"child_pid\":42"),
            "but it must carry the diagnostics"
        );
        assert!(
            s.contains("\"last_turn_ok\""),
            "and never a bare freshness field"
        );
    }

    // ---- the first tick after a restart ------------------------------------------

    #[test]
    fn a_fresh_process_ticks_within_a_minute_not_within_thirty() {
        // The driver seeded `last_fleet_tick_ms = now`, so a fresh process waited a FULL
        // 30 minutes for its first turn and every restart reset that clock. On
        // 2026-09-07 four restarts inside seven minutes meant it never ticked at all:
        // each restart landed well inside the window the previous one had not finished
        // waiting out. A tier restarted more often than its own period is permanently
        // silent, and nothing about it looks broken.
        let mut d = FlagXoDriver::new(0);
        assert_eq!(
            d.on_timer(FIRST_TICK_DELAY_MS - 1_000),
            DriverAction::Idle,
            "not immediately — a crash-loop must not hammer the fleet"
        );
        let mut d = FlagXoDriver::new(0);
        assert_eq!(
            d.on_timer(FIRST_TICK_DELAY_MS + 1),
            DriverAction::SendTurn("/fleet-tick".into()),
            "but within a minute, not within the full 30-minute cadence"
        );
        // And the cadence is normal from then on: the NEXT one is a full interval away.
        assert_eq!(d.next_due_ms(), FIRST_TICK_DELAY_MS + 1 + FLEET_TICK_MS);
    }

    #[test]
    fn the_review_clock_is_not_backdated_by_the_first_tick_seed() {
        // A fresh process has nothing to review; a 4-hour deep pass on every restart
        // would be waste, not diligence. Only the TICK clock is seeded forward.
        let d = FlagXoDriver::new(0);
        assert_eq!(
            d.due_turn(FIRST_TICK_DELAY_MS + 1),
            Some(Turn::FleetTick),
            "the first due turn after a restart is a tick, never a review"
        );
        assert_eq!(d.due_turn(FLEET_REVIEW_MS - 1), Some(Turn::FleetTick));
        assert_eq!(d.due_turn(FLEET_REVIEW_MS + 1), Some(Turn::FleetReview));
    }
}
