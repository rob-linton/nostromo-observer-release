//! Retry locally spooled questions, including asks waiting for a callsign.

use crate::state::AppState;
use std::time::Duration;

/// What the last `QUESTIONS UNDELIVERED` WARN said, and when.
#[derive(Debug, Clone, PartialEq)]
pub struct UndeliveredWarn {
    pub held: usize,
    pub reason: String,
    pub at_ms: i64,
}

/// An unchanged spool repeats its WARN at most this often.
pub const UNDELIVERED_WARN_INTERVAL_MS: i64 = 60 * 60 * 1000;

/// Whether this cycle logs `QUESTIONS UNDELIVERED`: when the held count or the reason
/// changed since the last WARN, else once per [`UNDELIVERED_WARN_INTERVAL_MS`]. It was
/// every 20 s for days on 2026-10-11, which buried it (and everything else) in the log.
pub fn undelivered_warn_due(
    last: Option<&UndeliveredWarn>,
    held: usize,
    reason: &str,
    now: i64,
) -> bool {
    if held == 0 {
        return false;
    }
    match last {
        None => true,
        Some(l) => {
            l.held != held
                || l.reason != reason
                || now < l.at_ms // clock set back: say it again rather than go quiet
                || now - l.at_ms >= UNDELIVERED_WARN_INTERVAL_MS
        }
    }
}

/// Run the 20 s retry loop even while the callsign is empty, so held questions expire.
pub async fn run_inbox_timer(state: AppState) {
    let mut interval = tokio::time::interval(Duration::from_secs(20));
    interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut last_warn: Option<UndeliveredWarn> = None;
    loop {
        interval.tick().await;
        let callsign = crate::identity::callsign().unwrap_or_default();
        {
            let mut store = state.questions.lock().await;
            if store.pending.is_empty() {
                last_warn = None;
            } else {
                let now = crate::time_util::now_millis();
                let instance_id = crate::identity::instance_id().to_string();
                let expired_before = store.pending_expired;
                let minted = store.drain_pending(&instance_id, &callsign, now);
                let held = store.pending.len();
                if !minted.is_empty() || held > 0 || store.pending_expired != expired_before {
                    if let Err(e) = store.save() {
                        tracing::warn!("questions.json save failed: {e}");
                    }
                }
                if !minted.is_empty() {
                    tracing::info!(ids = ?minted, "spooled question(s) minted — a question the ship could not ask has reached the inbox");
                }
                let reason = store
                    .pending
                    .first()
                    .map(|p| p.last_error.clone())
                    .unwrap_or_default();
                if undelivered_warn_due(last_warn.as_ref(), held, &reason, now) {
                    // Loud in the log too, not only in poll_answers: a question nobody can
                    // see is the failure mode this whole mechanism exists to remove. Once per
                    // change (or hour), not every cycle.
                    let oldest = store
                        .pending
                        .iter()
                        .map(|p| now - p.first_attempt_ms)
                        .max()
                        .unwrap_or(0);
                    tracing::warn!(
                        held,
                        oldest_ms = oldest,
                        reason = %reason,
                        "QUESTIONS UNDELIVERED — this ship has question(s) it cannot mint; the fleet cannot see them yet"
                    );
                    last_warn = Some(UndeliveredWarn {
                        held,
                        reason,
                        at_ms: now,
                    });
                } else if held == 0 {
                    last_warn = None;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn undelivered_warn_fires_on_change_and_then_rarely() {
        let r = "callsign-required";
        assert!(
            undelivered_warn_due(None, 4, r, 0),
            "the first sighting warns"
        );
        let last = UndeliveredWarn {
            held: 4,
            reason: r.into(),
            at_ms: 0,
        };
        let mut warns = 0;
        for cycle in 1..=180 {
            // one hour of 20 s cycles with nothing changing
            if undelivered_warn_due(Some(&last), 4, r, cycle * 20_000) {
                warns += 1;
            }
        }
        assert!(
            warns <= 1,
            "an unchanged spool warned {warns} times in an hour"
        );
        assert!(
            undelivered_warn_due(Some(&last), 5, r, 20_000),
            "a new held count warns"
        );
        assert!(
            undelivered_warn_due(Some(&last), 4, "rate-limited (6/10min)", 20_000),
            "a new reason warns"
        );
        assert!(
            !undelivered_warn_due(Some(&last), 0, r, 20_000),
            "nothing held, nothing to warn"
        );
    }
}
