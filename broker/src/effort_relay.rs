//! Controller → worker EFFORT propagation (operator directive 2026-09-24):
//! "pass the effort level set in the XO through to the worker terms
//! automatically — if it changes in the XO it changes in the workers to match".
//!
//! The effort twin of [`crate::model_relay`], with one difference: it compares
//! against each worker's OBSERVED effort, so a worker already at the XO's level
//! (every pane launches at `--effort xhigh`) is never sent a redundant turn.
//!
//! Where the XO's effort is read from: its plain-text screen, which the broker
//! already holds. Claude Code shows the level in four places, none reliable on
//! its own — a mode-line badge (`◉ xhigh · /effort`, fades within seconds), the
//! session banner (`… with max effort · Claude Max`, live but scrolls out), the
//! `/effort` reply (`⎿  Set effort level to max …`, lingers in scrollback) and,
//! on some setups, a custom status-line field. [`EffortTracker`] adopts a level
//! only when one of these CHANGES between polls, and remembers it, so a faded
//! badge or a stale line never flips the reading. The banner is a fallback: it
//! is reprinted when the XO's screen is cleared (an auto-compaction), so once
//! an explicit signal has set the level a banner can no longer change it. See
//! [`EffortSignals`] and [`EffortTracker`].
//!
//! Where a worker's effort is read from: a headless worker's newest `/effort`
//! result in its NDJSON (its opening `/effort current` turn reports the launch
//! level; once that reply has scrolled out of the bounded ring, the level is
//! unknown and the worker is sent the XO's, see [`OPENING_TURN_GRACE_MS`]); a
//! pty worker's screen, parsed like the XO's.
//!
//! Only the five `--effort` levels are relayed. `ultracode` on the XO is NOT
//! propagated (the fleet runs without ultracode, operator 2026-09-23 — every
//! pane launches with `--settings '{"ultracode":false}'`); workers keep their
//! current level while the XO is in ultracode.
//!
//! Two delivery paths, sharing this one source (as for the model):
//!   - spawn-time seed: `spawn.rs` puts [`controller_effort`] in
//!     `ServerToTerm::Spawn { effort }`, so a new worker launches at the XO's
//!     level (`--effort`);
//!   - live propagation: [`run_effort_relay`] polls every few seconds and sends
//!     `ServerToTerm::SetEffort { effort }` to each worker not yet at it.

use std::collections::{HashMap, HashSet};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;

use crate::registry::{check_send_guards, PaneId, PaneState, Role, ServerToTerm};
use crate::state::AppState;

/// Same cadence as the model relay: a cheap scan over text already held.
const POLL_INTERVAL_SECS: u64 = 5;

/// The levels that are propagated to workers (and seeded at spawn).
const RELAYABLE: [&str; 5] = ["low", "medium", "high", "xhigh", "max"];

/// Every level claude can report, `ultracode` included (recognised on screen so
/// the XO's real state is read correctly, then deliberately not relayed).
fn is_level(word: &str) -> bool {
    nostromo_headless::EFFORT_LEVELS.contains(&word)
}

/// Whether `level` may be sent to a worker (a standard `--effort` level).
pub fn relayable(level: &str) -> bool {
    RELAYABLE.contains(&level)
}

/// The effort signals a Claude Code pty screen can carry, each read
/// independently (newest occurrence for the ones that repeat). All strictly
/// shaped so prose, tool output and typed commands never match:
///   - `badge`: the mode-line callout `<glyph> <level> · /effort`
///     (`◉ xhigh · /effort`). Shown at startup and right after a change, then
///     it fades within seconds.
///   - `banner`: the session header `<Model> with <level> effort · …`
///     (`Opus 5.5 (1M context) with max effort · Claude Max`). Re-renders with
///     the CURRENT level, but scrolls out of the shipped window eventually.
///   - `confirm`: claude's reply to an `/effort` command —
///     `⎿  Set effort level to <level> (…)` or `⎿  Current effort level: <level>`
///     — accepted only directly under the typed `❯ /effort …` echo line.
///   - `status`: a custom status line printing the effort as the field right
///     after the model (`… · Opus 4.8 · xhigh /rc`).
///
/// (Formats captured live from claude 2.1.280 on 2026-09-24.)
#[derive(Clone, Debug, Default, PartialEq)]
pub struct EffortSignals {
    pub badge: Option<String>,
    pub banner: Option<String>,
    pub confirm: Option<String>,
    pub status: Option<String>,
}

fn level_word(s: &str) -> Option<String> {
    let w: String = s.chars().take_while(|c| c.is_ascii_alphabetic()).collect();
    is_level(&w).then_some(w)
}

fn badge_on(line: &str) -> Option<String> {
    let idx = line.find(" · /effort")?;
    let word = line[..idx].split_whitespace().last()?;
    is_level(word).then(|| word.to_string())
}

fn banner_on(line: &str) -> Option<String> {
    let i = line.find(" effort · ")?;
    let prefix = &line[..i];
    let j = prefix.rfind(" with ")?;
    let level = level_word(&prefix[j + 6..])?;
    if level.len() != prefix[j + 6..].len() {
        return None; // extra text between "with" and "effort"
    }
    // The text before " with " must END in a model display ("Opus 4.8" or
    // "Opus 5.5 (1M context)"), after any banner art.
    let toks: Vec<&str> = prefix[..j].split_whitespace().collect();
    let ends_in_model = [2usize, 4].iter().any(|&n| {
        toks.len() >= n
            && crate::model_relay::model_display(&toks[toks.len() - n..].join(" ")).is_some()
    });
    ends_in_model.then_some(level)
}

fn confirm_on(line: &str, prev_nonempty: Option<&str>) -> Option<String> {
    let t = line.trim_start();
    let rest = t.strip_prefix('⎿')?.trim_start();
    let rest = rest
        .strip_prefix("Set effort level to ")
        .or_else(|| rest.strip_prefix("Current effort level: "))?;
    let level = level_word(rest)?;
    // Must be the reply to a typed `/effort` — the line above is its echo.
    let echo = prev_nonempty?.trim_start().strip_prefix('❯')?.trim_start();
    echo.starts_with("/effort").then_some(level)
}

fn status_on(line: &str) -> Option<String> {
    if !line.contains(" · ") {
        return None;
    }
    let fields: Vec<&str> = line.split(" · ").collect();
    fields.windows(2).find_map(|pair| {
        crate::model_relay::model_display(pair[0].trim())?;
        let word = pair[1].split_whitespace().next()?;
        is_level(word).then(|| word.to_string())
    })
}

/// Read every effort signal on a screen (see [`EffortSignals`]).
pub fn effort_signals(screen: &str) -> EffortSignals {
    let lines: Vec<&str> = screen.lines().collect();
    let mut s = EffortSignals::default();
    // Bottom-up: the newest occurrence of each signal wins.
    for (i, line) in lines.iter().enumerate().rev() {
        if s.badge.is_none() {
            s.badge = badge_on(line);
        }
        if s.banner.is_none() {
            s.banner = banner_on(line);
        }
        if s.confirm.is_none() {
            let prev = lines[..i]
                .iter()
                .rev()
                .find(|l| !l.trim().is_empty())
                .copied();
            s.confirm = confirm_on(line, prev);
        }
        if s.status.is_none() {
            s.status = status_on(line);
        }
    }
    s
}

/// A one-shot best reading of a screen's effort (badge > banner > confirm >
/// status). Used for pty WORKERS; the controller goes through
/// [`EffortTracker`], which also handles stale lines.
pub fn extract_effort_from_screen(screen: &str) -> Option<String> {
    let s = effort_signals(screen);
    s.badge.or(s.banner).or(s.confirm).or(s.status)
}

/// Tracks the CONTROLLER's effort across polls. A signal is adopted only when it
/// CHANGES (appears, or shows a different level) — so a confirmation line that
/// lingers in scrollback can never override a newer change seen on the badge or
/// banner, and a fading badge or a banner scrolling out changes nothing. The
/// last adopted level is kept while no signal changes.
///
/// The session BANNER is a fallback only (escalation panel4ef5:K2). A banner
/// that returns to the screen after it scrolled away or the screen was cleared
/// is, to this tracker, a signal that "appeared" (absent → present), i.e. a
/// change, and it was adopted even when it carried the old launch level. On
/// 2026-09-28 the XO's auto-compaction (transcript `compact_boundary` at
/// 08:52:02Z) was followed four seconds later by the relay moving every worker
/// from the operator's `/effort high` back to `xhigh`, the launch level
/// (broker.log 08:52:06Z). The post-compaction screen itself was not captured;
/// the reprinted header banner is the only signal that could carry `xhigh`
/// there without the XO really being at `xhigh`. So once an EXPLICIT signal (the badge, a typed `/effort` reply,
/// or a status-line field) has set the level, a banner change is ignored: a
/// banner that reappears after a clear cannot be told apart from one that shows
/// a genuinely new level. A genuinely new session is still followed: claude shows
/// the badge at session start, and a new controller pane gets a fresh tracker.
/// Until an explicit signal has been seen, the banner sets the level as before.
///
/// When several signals change in one poll the priority is
/// badge > confirm > status > banner.
#[derive(Debug, Default)]
pub struct EffortTracker {
    prev: EffortSignals,
    current: Option<String>,
    /// An explicit signal (badge, `/effort` reply, status field) has set the
    /// level at least once; from then on the banner no longer can.
    explicit_seen: bool,
}

impl EffortTracker {
    pub fn observe(&mut self, screen: &str) -> Option<String> {
        let s = effort_signals(screen);
        let changed = |new: &Option<String>, old: &Option<String>| new.is_some() && new != old;
        let explicit = [
            (&s.badge, &self.prev.badge),
            (&s.confirm, &self.prev.confirm),
            (&s.status, &self.prev.status),
        ];
        if let Some((new, _)) = explicit.iter().find(|(new, old)| changed(new, old)) {
            self.current = (*new).clone();
            self.explicit_seen = true;
        } else if !self.explicit_seen && changed(&s.banner, &self.prev.banner) {
            self.current = s.banner.clone();
        }
        self.prev = s;
        self.current.clone()
    }
}

/// The controller's effort as last adopted by the relay's [`EffortTracker`]
/// (shared with the spawn seed). `None` until the relay has read one.
static CONTROLLER_EFFORT: std::sync::Mutex<Option<String>> = std::sync::Mutex::new(None);

fn set_controller_effort(v: Option<String>) {
    if let Ok(mut g) = CONTROLLER_EFFORT.lock() {
        *g = v;
    }
}

/// The ACTIVE controller's current effort: the relay's tracked value, else a
/// one-shot read of its screen. `None` if neither shows one yet.
pub async fn controller_effort(state: &AppState) -> Option<String> {
    if let Some(v) = CONTROLLER_EFFORT.lock().ok().and_then(|g| g.clone()) {
        return Some(v);
    }
    let ctrl = state.registry.active_controller()?;
    let screen = ctrl.screen_text.lock().await.clone();
    extract_effort_from_screen(&screen)
}

/// The controller's effort IF it may be seeded into a new worker at spawn
/// (a standard level; not ultracode). Empty string otherwise.
pub async fn controller_effort_for_spawn(state: &AppState) -> String {
    controller_effort(state)
        .await
        .filter(|e| relayable(e))
        .unwrap_or_default()
}

/// A worker's effort as observed by the broker (see module doc).
#[derive(Debug, PartialEq)]
enum Observed {
    /// The worker reports this level.
    Level(String),
    /// No level visible, and the worker is settled — safe to send one.
    Unknown,
    /// A headless worker that has just launched and whose opening
    /// `/effort current` hasn't replied yet: wait for it rather than send a
    /// redundant `/effort` that would only queue behind that turn.
    NotYet,
}

/// How long after a headless worker registers it may still be on its opening
/// `/effort current` turn (a local command that replies within seconds).
///
/// Past this, "no level on record" means the reply has scrolled out of the
/// bounded NDJSON ring (`RING_RAW_MAX_BYTES`, 1 MB), not that it is pending:
/// on 2026-11-04 every crew lane had 2.9-4.8 MB of transcript after its 00:25Z
/// opening reply and was mid-turn, so treating that as NotYet held the XO's
/// `/effort high` back for as long as each lane kept working
/// (effort-relay-silent-20261104). Such a lane is sent the change; the
/// `/effort` queues behind its running turn, as a hand-sent one does.
const OPENING_TURN_GRACE_MS: i64 = 120_000;

async fn worker_effort(pane: &Arc<PaneState>) -> Observed {
    if pane.headless.load(Ordering::Relaxed) {
        if let Some(l) = crate::headless::headless_effort_from_pane(pane).await {
            return Observed::Level(l);
        }
        let age_ms = crate::time_util::now_millis() - pane.started_at_ms;
        let busy = matches!(
            crate::headless::headless_state_from_pane(pane)
                .await
                .as_str(),
            "starting" | "working"
        );
        if busy && age_ms < OPENING_TURN_GRACE_MS {
            Observed::NotYet
        } else {
            Observed::Unknown
        }
    } else {
        let screen = pane.screen_text.lock().await.clone();
        extract_effort_from_screen(&screen).map_or(Observed::Unknown, Observed::Level)
    }
}

/// Background task: keep every worker's effort RECONCILED with the XO's. Each
/// tick, for the XO's current level E (a relayable one): skip a worker already
/// sent E, record-and-skip one already OBSERVED at E, and otherwise send
/// `SetEffort(E)` through the same send-guards as every other injection (a
/// paused / user-active / not-ready worker is retried on a later tick). Like
/// the model relay, E is sent once per worker per change: a worker whose
/// operator later sets its effort by hand keeps that until the XO changes again.
pub async fn run_effort_relay(state: AppState) {
    let mut ticker = tokio::time::interval(Duration::from_secs(POLL_INTERVAL_SECS));
    ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    // Skip the immediate first fire.
    ticker.tick().await;
    // pane_id → the effort we've sent to (or observed on) that worker.
    let mut synced: HashMap<PaneId, String> = HashMap::new();
    let mut tracker = EffortTracker::default();
    let mut tracked_ctrl: Option<PaneId> = None;
    loop {
        ticker.tick().await;
        let Some(ctrl) = state.registry.active_controller() else {
            continue;
        };
        if tracked_ctrl != Some(ctrl.pane_id) {
            // A different controller: start tracking it from scratch.
            tracker = EffortTracker::default();
            tracked_ctrl = Some(ctrl.pane_id);
            set_controller_effort(None);
        }
        let screen = ctrl.screen_text.lock().await.clone();
        let observed = tracker.observe(&screen);
        set_controller_effort(observed.clone());
        // No readable XO effort, or ultracode (not relayed) → leave workers as-is.
        let Some(target) = observed else {
            continue;
        };
        if !relayable(&target) {
            continue;
        }
        let workers = state.registry.list_with_role(Some(Role::Worker));
        let live: HashSet<PaneId> = workers.iter().map(|w| w.pane_id).collect();
        synced.retain(|id, _| live.contains(id));
        for w in workers {
            if synced.get(&w.pane_id).map(String::as_str) == Some(target.as_str()) {
                continue;
            }
            match worker_effort(&w).await {
                Observed::Level(l) if l == target => {
                    synced.insert(w.pane_id, target.clone());
                    continue; // already there (e.g. its launch --effort) — no turn
                }
                Observed::NotYet => continue, // re-check next tick
                _ => {}
            }
            if check_send_guards(&state.registry, &w, None, false, None).is_err() {
                continue; // retried next tick
            }
            if w.try_send(ServerToTerm::SetEffort {
                effort: target.clone(),
            })
            .is_ok()
            {
                synced.insert(w.pane_id, target.clone());
                tracing::info!(
                    "effort-relay: set worker {} to controller effort '{target}'",
                    w.pane_id
                );
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Real screen lines captured from claude 2.1.280 on 2026-09-23/24.
    const BADGE_XHIGH: &str =
        "  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← 1 agent      ◉ xhigh · /effort";
    const BADGE_MAX: &str = "                                                   ◈ max · /effort";
    const BANNER_MAX: &str = "           Opus 5.5 (1M context) with max effort · Claude Max";
    const BANNER_OLD: &str = "▝▜██████▀  Opus 4.8 with xhigh effort · Claude Max";
    const STATUS: &str = "  operator2@reviewnode:~/src/nostromo-observer · nostromo-v3-phase-c · Opus 4.8 · xhigh /rc";
    const MODE_NO_BADGE: &str = "  ⏵⏵ bypass permissions on (shift+tab to cycle)       /rc";

    fn confirm(level: &str) -> String {
        format!("❯ /effort {level}\n  ⎿  Set effort level to {level} (this session only): …")
    }

    #[test]
    fn reads_each_signal_shape() {
        assert_eq!(effort_signals(BADGE_XHIGH).badge.as_deref(), Some("xhigh"));
        assert_eq!(effort_signals(BADGE_MAX).badge.as_deref(), Some("max"));
        assert_eq!(effort_signals(BANNER_MAX).banner.as_deref(), Some("max"));
        assert_eq!(effort_signals(BANNER_OLD).banner.as_deref(), Some("xhigh"));
        assert_eq!(effort_signals(STATUS).status.as_deref(), Some("xhigh"));
        assert_eq!(
            effort_signals(&confirm("high")).confirm.as_deref(),
            Some("high")
        );
        let current = "❯ /effort current\n  ⎿  Current effort level: medium (…)";
        assert_eq!(effort_signals(current).confirm.as_deref(), Some("medium"));
    }

    #[test]
    fn prose_tool_output_and_typed_text_never_match() {
        for s in [
            "❯ /effort high",                                           // typed, not confirmed
            "  ⎿  Set effort level to high (this session only)",        // no /effort echo above
            "❯ grep -rn effort docs\n  ⎿  Set effort level to max (…)", // tool output
            "⏺ I'll proceed with high effort · then report back",       // prose
            "the effort was high · but not a badge",
            "branch · high · Opus 4.8", // level BEFORE the model, not after
            MODE_NO_BADGE,
        ] {
            assert_eq!(effort_signals(s), EffortSignals::default(), "matched: {s}");
        }
    }

    #[test]
    fn one_shot_reading_prefers_badge_then_banner_then_confirm_then_status() {
        let s = format!("{BANNER_OLD}\n{}\n{STATUS}\n{BADGE_MAX}", confirm("low"));
        assert_eq!(extract_effort_from_screen(&s).as_deref(), Some("max"));
        let s = format!("{BANNER_MAX}\n{}\n{MODE_NO_BADGE}", confirm("low"));
        assert_eq!(extract_effort_from_screen(&s).as_deref(), Some("max"));
    }

    #[test]
    fn tracker_follows_a_change_and_keeps_it_after_the_badge_fades() {
        let mut t = EffortTracker::default();
        // Startup: badge + banner at xhigh.
        let s1 = format!("{BANNER_OLD}\n{BADGE_XHIGH}");
        assert_eq!(t.observe(&s1).as_deref(), Some("xhigh"));
        // Badge fades: still xhigh.
        assert_eq!(t.observe(BANNER_OLD).as_deref(), Some("xhigh"));
        // Operator runs /effort max: banner re-renders, reply + badge appear.
        let s3 = format!("{BANNER_MAX}\n{}\n{BADGE_MAX}", confirm("max"));
        assert_eq!(t.observe(&s3).as_deref(), Some("max"));
        // Badge fades and the banner scrolls away: still max (remembered).
        assert_eq!(t.observe(&confirm("max")).as_deref(), Some("max"));
        assert_eq!(t.observe("").as_deref(), Some("max"));
    }

    #[test]
    fn a_stale_confirmation_never_overrides_a_newer_badge() {
        let mut t = EffortTracker::default();
        // /effort max earlier → reply lingers in scrollback.
        assert_eq!(t.observe(&confirm("max")).as_deref(), Some("max"));
        // Effort changed another way (e.g. the /model picker): badge shows high.
        let s = format!("{}\n{MODE_NO_BADGE}\n  ● high · /effort", confirm("max"));
        assert_eq!(t.observe(&s).as_deref(), Some("high"));
        // Badge fades; the old max reply is still on screen but unchanged → high.
        let s = format!("{}\n{MODE_NO_BADGE}", confirm("max"));
        assert_eq!(t.observe(&s).as_deref(), Some("high"));
        // A NEW /effort reply (different level) is adopted.
        let s = format!("{}\n{}", confirm("max"), confirm("low"));
        assert_eq!(t.observe(&s).as_deref(), Some("low"));
    }

    /// The XO's screen right after an auto-compaction: claude clears the
    /// screen and reprints the header, whose banner carries the LAUNCH level.
    fn compacted_screen(banner: &str) -> String {
        format!("{banner}\n\n✻ Conversation compacted · ctrl+o for history\n\n❯ \n{MODE_NO_BADGE}")
    }

    /// panel4ef5:K2: the operator's `/effort high` must survive an XO
    /// auto-compaction that reprints the launch-level (`xhigh`) banner.
    #[test]
    fn operator_level_survives_a_compaction_banner_reprint() {
        let mut t = EffortTracker::default();
        // Startup at the launch level.
        let s = format!("{BANNER_OLD}\n{BADGE_XHIGH}");
        assert_eq!(t.observe(&s).as_deref(), Some("xhigh"));
        // Operator types /effort high; the header banner is static.
        let s = format!(
            "{BANNER_OLD}\n{}\n  ⏵⏵ bypass permissions on   ● high · /effort",
            confirm("high")
        );
        assert_eq!(t.observe(&s).as_deref(), Some("high"));
        // Work scrolls the banner and the reply out; the badge fades.
        assert_eq!(t.observe(MODE_NO_BADGE).as_deref(), Some("high"));
        // Mid-clear poll, then the reprinted header with the launch level.
        assert_eq!(t.observe("").as_deref(), Some("high"));
        assert_eq!(
            t.observe(&compacted_screen(BANNER_OLD)).as_deref(),
            Some("high"),
            "a banner reprinted by a compaction must not undo the operator's level"
        );
        // It stays there while the reprinted banner lingers or scrolls out.
        assert_eq!(
            t.observe(&compacted_screen(BANNER_OLD)).as_deref(),
            Some("high")
        );
        assert_eq!(t.observe(MODE_NO_BADGE).as_deref(), Some("high"));
    }

    /// Same, when the banner HAD re-rendered at the operator's level before
    /// the compaction: the reprint showing a different (launch) level still
    /// must not win over the explicit `/effort` reply.
    #[test]
    fn operator_level_survives_a_compaction_even_when_the_banner_tracked_it() {
        let mut t = EffortTracker::default();
        assert_eq!(t.observe(BANNER_OLD).as_deref(), Some("xhigh"));
        let high_banner = "▝▜██████▀  Opus 4.8 with high effort · Claude Max";
        let s = format!("{high_banner}\n{}", confirm("high"));
        assert_eq!(t.observe(&s).as_deref(), Some("high"));
        assert_eq!(t.observe(MODE_NO_BADGE).as_deref(), Some("high"));
        assert_eq!(
            t.observe(&compacted_screen(BANNER_OLD)).as_deref(),
            Some("high")
        );
    }

    /// With no explicit signal ever seen, the banner is still the source, and a
    /// banner change is still followed (the pre-fix behaviour, kept).
    #[test]
    fn banner_alone_still_sets_and_changes_the_level() {
        let mut t = EffortTracker::default();
        assert_eq!(t.observe(BANNER_OLD).as_deref(), Some("xhigh"));
        assert_eq!(t.observe(BANNER_MAX).as_deref(), Some("max"));
        assert_eq!(t.observe(MODE_NO_BADGE).as_deref(), Some("max"));
    }

    /// A genuinely new session shows the badge at startup, and that is still
    /// followed after an explicit level was set.
    #[test]
    fn a_new_session_badge_still_overrides_the_operator_level() {
        let mut t = EffortTracker::default();
        assert_eq!(t.observe(&confirm("high")).as_deref(), Some("high"));
        assert_eq!(t.observe(MODE_NO_BADGE).as_deref(), Some("high"));
        let s = format!("{BANNER_OLD}\n{BADGE_XHIGH}");
        assert_eq!(t.observe(&s).as_deref(), Some("xhigh"));
    }

    /// In one poll an explicit signal outranks a banner (e.g. the relay
    /// starts while an old header and a newer `/effort` reply are both on
    /// screen).
    #[test]
    fn explicit_reply_outranks_banner_in_the_same_poll() {
        let mut t = EffortTracker::default();
        let s = format!("{BANNER_OLD}\n{}", confirm("high"));
        assert_eq!(t.observe(&s).as_deref(), Some("high"));
    }

    #[test]
    fn nothing_read_yet_is_none() {
        let mut t = EffortTracker::default();
        assert_eq!(t.observe(MODE_NO_BADGE), None);
        assert_eq!(t.observe(""), None);
    }

    /// The XO side of effort-relay-silent-20261104 reads fine on claude
    /// 2.1.318: the `/effort` picker (no args; transcript 2026-11-04T01:44:09Z:
    /// "Set effort level to high (saved as your default for new sessions): …")
    /// and the XO's status line as captured live from the broker on 2026-11-05.
    #[test]
    fn reads_the_2_1_318_picker_reply_and_status_line() {
        let picker = "❯ /effort\n  ⎿  Set effort level to high (saved as your default for new sessions): Comprehensive…";
        assert_eq!(effort_signals(picker).confirm.as_deref(), Some("high"));
        let status = "  ~/src/nostromo-observer · nostromo-observer · ⎇ main · Opus 5.5 · high · 37% …";
        assert_eq!(effort_signals(status).status.as_deref(), Some("high"));
        let mut t = EffortTracker::default();
        assert_eq!(
            t.observe(&status.replace("· high ·", "· xhigh ·"))
                .as_deref(),
            Some("xhigh")
        );
        assert_eq!(t.observe(status).as_deref(), Some("high"));
    }

    // ----- headless workers: what the relay reads off the NDJSON ring -------

    fn ndjson(v: serde_json::Value) -> bytes::Bytes {
        bytes::Bytes::from(format!("{v}\n"))
    }

    fn effort_result(text: &str) -> bytes::Bytes {
        ndjson(serde_json::json!({
            "type": "result", "is_error": false, "total_cost_usd": 0.0, "result": text
        }))
    }

    /// One completed model turn whose tool output is `pad` bytes (a big `Bash`
    /// or `Read` result, as a working lane produces all day).
    fn tool_turn(pad: usize) -> Vec<bytes::Bytes> {
        vec![
            ndjson(
                serde_json::json!({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}}),
            ),
            ndjson(serde_json::json!({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "x".repeat(pad)}]}})),
            ndjson(
                serde_json::json!({"type": "assistant", "message": {"content": [
                {"type": "text", "text": "next step"}]}}),
            ),
            effort_result("done"),
        ]
    }

    /// A headless worker registered `age_ms` ago whose ring got `chunks`.
    async fn headless_worker(age_ms: i64, chunks: Vec<bytes::Bytes>) -> Arc<PaneState> {
        let mut pane = PaneState::new(
            Role::Worker,
            "w".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        Arc::get_mut(&mut pane).expect("fresh pane").started_at_ms =
            crate::time_util::now_millis() - age_ms;
        pane.headless.store(true, Ordering::Relaxed);
        {
            let mut ring = pane.ring_raw.lock().await;
            for c in chunks {
                ring.push(c);
            }
        }
        pane
    }

    /// The opening `/effort current` reply, then a turn still running.
    fn opening_then_working(work_bytes: usize) -> Vec<bytes::Bytes> {
        let mut v = vec![effort_result(
            "Current effort level: xhigh (Deeper reasoning than high)",
        )];
        let turns = work_bytes / 64_000 + 1;
        for _ in 0..turns {
            v.extend(tool_turn(64_000));
        }
        // A new turn in progress (assistant event after the last result).
        v.push(ndjson(
            serde_json::json!({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t2", "name": "Bash", "input": {}}]}}),
        ));
        v
    }

    /// effort-relay-silent-20261104: on 2026-11-04 the XO's `/effort high`
    /// (01:44:09Z) reached none of the 8 headless crew. Each lane's opening
    /// `/effort current` reply was at 00:25Z with 2.9-4.8 MB of transcript after
    /// it, past the broker's 1 MB NDJSON ring, and every lane was mid-turn, so
    /// the relay read "no level on record + working" as NotYet and waited, every
    /// 5 s, until the operator set each lane by hand. A lane long past its
    /// opening turn whose level has scrolled out must be sent the change.
    #[tokio::test]
    async fn a_busy_worker_whose_effort_reply_scrolled_out_is_still_sent_the_change() {
        let eighty_minutes = 80 * 60 * 1000;
        let pane = headless_worker(eighty_minutes, opening_then_working(3_000_000)).await;
        assert_eq!(
            crate::headless::headless_effort_from_pane(&pane).await,
            None,
            "precondition: the opening reply has rolled out of the 1 MB ring"
        );
        assert_eq!(
            crate::headless::headless_state_from_pane(&pane).await,
            "working"
        );
        assert_eq!(
            worker_effort(&pane).await,
            Observed::Unknown,
            "a lane 80 min into its session is past its opening turn: an unknown level \
             must be sent the XO's level, not waited on while it keeps working"
        );
    }

    /// The case NotYet exists for is kept: a worker that has just launched and
    /// whose opening `/effort current` has not replied yet is waited on, not
    /// sent a redundant `/effort` that would queue behind that turn.
    #[tokio::test]
    async fn a_just_launched_worker_is_still_waited_on() {
        let starting = headless_worker(2_000, vec![]).await;
        assert_eq!(worker_effort(&starting).await, Observed::NotYet);
        let init = ndjson(serde_json::json!({
            "type": "system", "subtype": "init", "session_id": "s", "model": "opus"
        }));
        let opening_turn = headless_worker(5_000, vec![init]).await;
        assert_eq!(
            crate::headless::headless_state_from_pane(&opening_turn).await,
            "working"
        );
        assert_eq!(worker_effort(&opening_turn).await, Observed::NotYet);
    }

    /// A level still in the ring is read as before, at any age.
    #[tokio::test]
    async fn a_worker_level_still_in_the_ring_is_read() {
        let pane = headless_worker(80 * 60 * 1000, opening_then_working(100_000)).await;
        assert_eq!(worker_effort(&pane).await, Observed::Level("xhigh".into()));
    }

    #[test]
    fn ultracode_is_read_but_not_relayable() {
        let s = "  ⏵⏵ bypass permissions on   ◉ ultracode · /effort";
        assert_eq!(extract_effort_from_screen(s).as_deref(), Some("ultracode"));
        assert!(!relayable("ultracode"));
        for l in ["low", "medium", "high", "xhigh", "max"] {
            assert!(relayable(l), "{l}");
        }
    }
}
