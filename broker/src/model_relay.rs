//! Phase C (2026-09-04): controller → worker MODEL inheritance + live propagation.
//!
//! Operator directive: workers inherit whatever model the controller is set to,
//! checked at spawn, and follow it if the controller's model changes. (Effort is
//! separate — fixed per pane by the term's launch `--effort <level>` flag,
//! default xhigh via `OBSERVER_TERM_EFFORT`, and never relayed; only the model
//! is sourced from the controller here.)
//!
//! The controller is a pty pane whose status line the broker already holds as
//! plain text (`PaneState::screen_text`). Its live model appears there as a
//! ` · `-delimited field, e.g. (real capture 2026-09-04):
//!
//! ```text
//!   operator2@reviewnode:~/src/nostromo-observer · nostromo-v3-phase-c · Opus 4.8 · xhigh /rc
//! ```
//!
//! We extract the model DISPLAY ("Opus 4.8") — NOT the launch-time banner (which
//! is static and would miss a live `/model` change) — and ship the raw display to
//! the worker term, which owns the single display→`/model`-arg mapping
//! (`resolveModelArg` in term/lib/src/headless_worker.dart). The broker only
//! identifies the field; it never maps, so the mapping can't drift across the two
//! languages.
//!
//! Two delivery paths, sharing this one source:
//!   - spawn-time seed: `spawn.rs` calls [`controller_model_display`] and puts it
//!     in `ServerToTerm::Spawn { model }`.
//!   - live propagation: [`run_model_relay`] polls the controller model every few
//!     seconds and pushes `ServerToTerm::SetModel { model }` to every worker term
//!     when it changes (never on the first observation — workers already inherited
//!     at spawn).

use std::collections::{HashMap, HashSet};
use std::time::Duration;

use crate::registry::{check_send_guards, PaneId, Role, ServerToTerm};
use crate::state::AppState;

/// How often to re-read the controller's model for live propagation. The operator
/// changes the model rarely; this is a cheap string scan over text the broker
/// already holds, so a few seconds is plenty responsive without being wasteful.
const POLL_INTERVAL_SECS: u64 = 5;

/// The current model DISPLAY shown on the ACTIVE controller's status line, or
/// `None` if there's no controller / it isn't readable yet. Reads the plain-text
/// screen the broker already maintains (no pty round-trip).
pub async fn controller_model_display(state: &AppState) -> Option<String> {
    let ctrl = state.registry.active_controller()?;
    let screen = ctrl.screen_text.lock().await.clone();
    extract_model_from_screen(&screen)
}

/// Pull the model DISPLAY out of a controller screen. Scans lines BOTTOM-UP so the
/// live status line wins over the static launch banner, and returns the first
/// ` · `-delimited field that is exactly a model display (`<Family> <version>`,
/// optionally `(1M context)`, or a `claude-…` id). Returns `None` if nothing on
/// screen looks like a model — the caller then leaves the worker on the account
/// default (a wrong guess would fail the worker's spawn, so "unknown" is safe).
pub fn extract_model_from_screen(screen: &str) -> Option<String> {
    for line in screen.lines().rev() {
        if !line.contains(" · ") {
            continue;
        }
        for field in line.split(" · ") {
            if let Some(m) = model_display(field.trim()) {
                return Some(m);
            }
        }
    }
    None
}

/// If `field` is exactly a Claude model display, return its normalized form
/// ("Opus 4.8" / "claude-opus-4-8"); else `None`. Strict WHOLE-field match so the
/// banner's embedded "…Opus 4.8 with xhigh effort" and a `/model` confirmation's
/// "Set model to `Opus 4.8`" (neither a standalone ` · ` field) never match.
fn model_display(field: &str) -> Option<String> {
    // Model-id form: `claude-<family>-…`. Require a KNOWN family after the prefix
    // — NOT any `claude-*` token — so a ` · `-delimited field that merely starts
    // with "claude-" (a git branch like `claude-fix-x`, or a bare cwd basename
    // `nostromo-observer` under a non-default statusLine) can't shadow
    // the real model field that follows it in the line.
    let lower = field.to_ascii_lowercase();
    if let Some(rest) = lower.strip_prefix("claude-") {
        let is_model_id = ["opus-", "sonnet-", "haiku-", "fable-"]
            .iter()
            .any(|fam| rest.starts_with(fam));
        return if is_model_id {
            Some(field.to_string())
        } else {
            None
        };
    }
    // Display form: `<Family> <version> [(1M context)]`.
    let mut it = field.split_whitespace();
    let family = it.next()?;
    let is_family = matches!(
        family.to_ascii_lowercase().as_str(),
        "opus" | "sonnet" | "haiku" | "fable"
    );
    if !is_family {
        return None;
    }
    let version = it.next()?;
    // A version starts with a digit and is only digits + dots.
    if !version.chars().next().is_some_and(|c| c.is_ascii_digit())
        || !version.chars().all(|c| c.is_ascii_digit() || c == '.')
    {
        return None;
    }
    // Any trailing words must be exactly the "(1M context)" suffix — otherwise
    // this is prose that merely begins with a family word, not a model field.
    let rest: Vec<&str> = it.collect();
    if !rest.is_empty() && rest != ["(1M", "context)"] {
        return None;
    }
    Some(format!("{family} {version}"))
}

/// Background task: keep every worker's model RECONCILED with the controller's,
/// per-worker (not a single global "last"). Each tick, for the current controller
/// model M, push `SetModel(M)` to any worker not yet confirmed on M — but only
/// through the same send-guards every other injection path honors (skip a paused
/// / user_active / not-ready worker and retry it on a later tick), and never to a
/// worker already on M. This design fixes three coupled gaps a global push-on-
/// change had: a worker that registers AFTER a change is synced on its first tick
/// (`pushed` has no entry → push); a guard-skipped worker is retried until it
/// lands (its `pushed` entry never advances to M); and no unguarded fan-out into
/// user-active / paused / mid-work panes. A redundant `/model M` to a worker the
/// spawn already seeded with M is a harmless $0 no-op confirm, and it closes the
/// spawn-vs-change race where a worker could otherwise be stranded on a stale
/// model. Effort is never touched here (fixed at the launch `--effort` level).
pub async fn run_model_relay(state: AppState) {
    let mut ticker = tokio::time::interval(Duration::from_secs(POLL_INTERVAL_SECS));
    ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    ticker.tick().await; // skip the immediate first fire
    // pane_id → the model we've confirmed sent to that worker.
    let mut pushed: HashMap<PaneId, String> = HashMap::new();
    loop {
        ticker.tick().await;
        // No readable controller model → leave every worker as-is (a transient
        // blank screen must not reset anyone).
        let Some(current) = controller_model_display(&state).await else {
            continue;
        };
        let workers = state.registry.list_with_role(Some(Role::Worker));
        // Forget workers that are gone so `pushed` can't grow unbounded and a
        // slot reused by a new pane starts fresh.
        let live: HashSet<PaneId> = workers.iter().map(|w| w.pane_id).collect();
        pushed.retain(|id, _| live.contains(id));
        for w in workers {
            if pushed.get(&w.pane_id).map(String::as_str) == Some(current.as_str()) {
                continue; // already confirmed on the current model
            }
            // Respect the same guard precedence as send_input/bus delivery. A
            // guarded worker keeps NO `pushed` entry for M, so it's retried next
            // tick until it clears its guards.
            if check_send_guards(&state.registry, &w, None, false, None).is_err() {
                continue;
            }
            if w
                .try_send(ServerToTerm::SetModel {
                    model: current.clone(),
                })
                .is_ok()
            {
                pushed.insert(w.pane_id, current.clone());
                tracing::info!(
                    "model-relay: reconciled worker {} to controller model '{current}'",
                    w.pane_id
                );
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // The real controller screen captured live 2026-09-04.
    const REAL_SCREEN: &str = "\
 ▐▛███▛█   Claude Code v2.1.259
▝▜██████▀  Opus 4.8 with xhigh effort · Claude Max
  ▝▝ ▝▝    ~/src/nostromo-observer

❯ /effort ultracode
  ⎿  Set effort level to ultracode (this session only): xhigh + dynamic workflow orchestration

──────────────────────────────── ultracode ─
❯
──────────────────────────────────────────────
  operator2@reviewnode:~/src/nostromo-observer · nostromo-v3-phase-c · Opus 4.8 · xhigh /rc
  ⏵⏵ bypass permissions on (shift+tab to cycle) · 2 memories recalled · ← for agents";

    #[test]
    fn extracts_model_from_the_real_status_line() {
        assert_eq!(
            extract_model_from_screen(REAL_SCREEN),
            Some("Opus 4.8".to_string())
        );
    }

    #[test]
    fn ignores_the_static_banner_and_model_confirmation() {
        // Banner form ("Opus 4.8 with xhigh effort") and a /model confirmation
        // ("Set model to `Opus 5`") must NOT be mistaken for the live field.
        let screen = "\
▝▜██████▀  Opus 5 with xhigh effort · Claude Max
❯ /model opus
  ⎿  Set model to `Opus 5` for this session only
  dev@host:~/x · main · Opus 4.8 · xhigh";
        // The live status line (bottom) is Opus 4.8, not the banner's Opus 5.
        assert_eq!(
            extract_model_from_screen(screen),
            Some("Opus 4.8".to_string())
        );
    }

    #[test]
    fn model_display_strict_whole_field() {
        assert_eq!(model_display("Opus 4.8"), Some("Opus 4.8".to_string()));
        assert_eq!(model_display("Sonnet 5"), Some("Sonnet 5".to_string()));
        assert_eq!(
            model_display("Opus 4.8 (1M context)"),
            Some("Opus 4.8".to_string())
        );
        assert_eq!(
            model_display("claude-opus-4-8"),
            Some("claude-opus-4-8".to_string())
        );
        // Not model fields:
        assert_eq!(model_display("Opus 4.8 with xhigh effort"), None);
        assert_eq!(model_display("nostromo-v3-phase-c"), None);
        assert_eq!(model_display("xhigh /rc"), None);
        assert_eq!(model_display("operator2@reviewnode:~/src/x"), None);
        assert_eq!(model_display(""), None);
    }

    #[test]
    fn none_when_no_model_on_screen() {
        assert_eq!(extract_model_from_screen("just some · random · text"), None);
        assert_eq!(extract_model_from_screen(""), None);
    }

    #[test]
    fn a_claude_prefixed_branch_does_not_shadow_the_real_model() {
        // Field order is <path> · <branch> · <model> · <effort>; the branch is
        // iterated first. A branch named "claude-fix-status-line" must NOT be
        // mistaken for a model id — the real "Opus 4.8" field must win.
        let screen =
            "  dev@host:~/x · claude-fix-status-line · Opus 4.8 · xhigh /rc";
        assert_eq!(
            extract_model_from_screen(screen),
            Some("Opus 4.8".to_string())
        );
        // model_display itself rejects a non-model claude- token but accepts a
        // real claude-<family>- id.
        assert_eq!(model_display("claude-fix-status-line"), None);
        assert_eq!(model_display("nostromo-observer"), None);
        assert_eq!(
            model_display("claude-opus-4-8"),
            Some("claude-opus-4-8".to_string())
        );
        assert_eq!(
            model_display("claude-haiku-4-5-20251001"),
            Some("claude-haiku-4-5-20251001".to_string())
        );
    }

    #[test]
    fn handles_one_meg_context_suffix_on_status_line() {
        let screen = "  dev@host:~/x · main · Opus 4.8 (1M context) · xhigh";
        assert_eq!(
            extract_model_from_screen(screen),
            Some("Opus 4.8".to_string())
        );
    }
}
