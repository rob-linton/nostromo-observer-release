//! Account switches as a SEQUENCE with the lanes (operator, 23 Dec 2026, backlog
//! account-switch-context-checkpoint: "make sure this behaviour is accounted for in the token swap
//! code").
//!
//! Every crew lane keeps a checkpoint OUTSIDE its conversation, at a fixed path under its own home
//! (`~/.nostromo-review-term/checkpoints/<label>.md`, on whichever host runs its `claude`; never /var/tmp, never
//! a credential): current task, objectives and constraints; work done and files changed; key
//! decisions and why; rejected approaches and why; verified findings and test results; current
//! stage and exact next action; holds, gates and retry counts in force.
//!
//! - **The broker writes only to HEADLESS lanes on its own** (one stdin turn each). It never types
//!   into a pty lane, whose screen may hold a picker or a half-typed line the Enter would take;
//!   the tick gives a pty lane the same steps through `POST /usage/checkpoint` with `panes`, after
//!   reading its screen (GET /usage `switch.pty_skipped` names them).
//! - **Planned switch** (the 95% line, or one by hand: the ACCOUNTS panel's SWAP, or
//!   `POST /usage/swap {"planned": true}`): in AUTO mode a heads-up goes out at the announce line
//!   (`swap_threshold_pct - checkpoint_announce_margin_pct`, or an `allowed_warning` reading),
//!   once per active account. The switch then asks every lane there afresh to update its
//!   checkpoint and confirm with a one-time code, waits until each confirms (a reply or a local
//!   checkpoint write after THIS request) or `checkpoint_timeout_secs` passes (so no lane holds the
//!   switch past the final threshold), THEN writes the sign-in file. A switch at the final
//!   threshold, or with the active account capped, does not wait.
//! - **After any switch to another account** (planned or not), each worker's FIRST instruction is
//!   to read its checkpoint, check it against its tree and say where it resumes; holds, retry counts,
//!   gates and hold files are not re-derived from memory. The switch is logged complete only after
//!   the lanes are told.
//! - **Unplanned switches** (a cap, a lapsed sign-in) rely on periodic checkpoints: every
//!   `checkpoint_interval_secs` the poller asks each headless lane that is mid-task (`working`)
//!   and whose local checkpoint is older than that (a remote lane's file is on its VM, so it is
//!   always asked). An idle or held lane is never woken for it.
//! - **Never mid-turn**: the sign-in file is read at a turn's next token acquisition (headless
//!   proof 2026-09-04; a long-lived token file the same, observer 23 Dec), and a request injected
//!   while a lane is mid-turn queues behind it; the confirmation wait covers that turn.
//! - Remote lanes are broker panes like local ones, so they get the same before and after steps;
//!   their restart with `--continue` (remote-hands) is followed by the same resume instruction
//!   (`POST /usage/checkpoint {"action":"resume"}`).

use crate::audit::{blake3_hex, AuditKind, AuditRow};
use crate::registry::{check_send_guards, PaneId, PaneState, Role, ServerToTerm};
use crate::state::AppState;
use crate::time_util::now_millis;

use serde::Serialize;
use std::sync::atomic::{AtomicBool, AtomicI64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// How often the confirmation wait re-reads the lanes.
const CONFIRM_POLL_MS: u64 = 1_000;

/// The broker's switch-sequence state (one per `AppState`).
#[derive(Default)]
pub struct SwitchState {
    /// One switch at a time: a second trigger while a sequence runs is skipped.
    in_progress: AtomicBool,
    /// When the poller last sent the periodic checkpoint request, epoch ms.
    last_periodic_ms: AtomicI64,
    /// The active account the "switch coming" heads-up was last sent for (once per account).
    announced_for: Mutex<Option<String>>,
    /// What GET /usage shows while a sequence runs (and after, until the next).
    status: Mutex<Option<SwitchStatus>>,
}

/// A checkpoint request sent to one lane.
#[derive(Clone)]
pub struct LaneAsk {
    pub pane: Arc<PaneState>,
    pub label: String,
    pub code: String,
    pub asked_ms: i64,
    /// False when a guard (paused, user-active, not ready, disconnected) kept it from being sent.
    pub sent: bool,
}

/// The state of the last (or running) switch sequence, for GET /usage. No secrets.
#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct SwitchStatus {
    pub target: String,
    pub planned: bool,
    pub phase: String,
    pub started_ms: i64,
    pub deadline_ms: i64,
    pub confirmed: Vec<String>,
    pub timed_out: Vec<String>,
    pub not_reached: Vec<String>,
    /// pty lanes: the broker never types into one on its own (a picker or a half-typed line
    /// could take the Enter); the tick gives them the steps (`POST /usage/checkpoint` with
    /// `panes`), as for any pty injection.
    pub pty_skipped: Vec<String>,
    pub told_resume: Vec<String>,
    pub error: Option<String>,
}

/// The checkpoint path every instruction names: under the lane's own home on whichever host runs
/// its `claude`.
pub fn checkpoint_path(label: &str) -> String {
    let safe: String = label
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' || c == '.' {
                c
            } else {
                '_'
            }
        })
        .collect();
    let safe = if safe.trim_matches('.').is_empty() {
        "lane".to_string()
    } else {
        safe
    };
    format!("~/.nostromo-review-term/checkpoints/{safe}.md")
}

/// The same file on this box (a local lane's), for the freshness check.
fn local_checkpoint(label: &str) -> Option<std::path::PathBuf> {
    let home = std::env::var_os("HOME")?;
    let rel = checkpoint_path(label);
    Some(std::path::PathBuf::from(home).join(rel.trim_start_matches("~/")))
}

fn local_checkpoint_mtime_ms(label: &str) -> Option<i64> {
    let m = std::fs::metadata(local_checkpoint(label)?).ok()?;
    let t = m.modified().ok()?;
    Some(
        t.duration_since(std::time::UNIX_EPOCH)
            .ok()?
            .as_millis()
            .min(i64::MAX as u128) as i64,
    )
}

const CHECKPOINT_SHAPE: &str = "current task, objectives and constraints; work done and files \
changed; key decisions and WHY; rejected approaches and WHY; verified findings and test results; \
the current stage and the exact next action; and any holds, gates, retry counts and hold files in \
force";

/// The planned-switch request. The confirmation the broker looks for is `CKPT <code> saved`; the
/// request spells it out in words so its own echo on a pty screen never matches.
pub fn request_text(label: &str, reason: &str, code: &str) -> String {
    format!(
        "[account-switch] A planned Claude account switch is coming ({reason}). Before anything \
         else, update your checkpoint file {path} (create it if missing; concise markdown; NO \
         credentials or tokens): {CHECKPOINT_SHAPE}. When it is written, reply on one line with \
         the word CKPT, then the code {code}, then the word saved. Then carry on with your task: \
         the switch takes effect at your next turn and needs nothing else from you.",
        path = checkpoint_path(label)
    )
}

/// The "switch coming" heads-up at the announce line (no confirmation is waited for: the switch
/// itself asks afresh).
pub fn announce_text(label: &str) -> String {
    format!(
        "[account-switch] Heads-up: the active Claude account is near its usage limit, so a \
         planned account switch is coming soon. At your next natural break, update your \
         checkpoint file {path} (create it if missing; concise markdown; NO credentials or \
         tokens): {CHECKPOINT_SHAPE}. Then carry on with your task.",
        path = checkpoint_path(label)
    )
}

/// The periodic request (no confirmation is waited for).
pub fn periodic_text(label: &str) -> String {
    format!(
        "[checkpoint] Periodic checkpoint: update your checkpoint file {path} (create it if \
         missing; concise markdown; NO credentials or tokens): {CHECKPOINT_SHAPE}. Then carry on \
         with your task.",
        path = checkpoint_path(label)
    )
}

/// The post-switch instruction: every lane's FIRST instruction after a switch.
pub fn resume_text(label: &str) -> String {
    format!(
        "[account-switch] The Claude account switch is done. Before anything else: read your \
         checkpoint file {path}, check it against your working tree (git status, git log, the \
         files it names), and reply with one line saying where you resume. Then continue from the \
         last confirmed position without repeating completed work. Holds, retry counts, gates and \
         hold files carry over unchanged: read them from their files, never re-derive them from \
         memory.",
        path = checkpoint_path(label)
    )
}

/// Inject one instruction into a worker, as `send_input` does (guards, audit, traffic log), with
/// the Enter as a separate keystroke for a pty pane (a headless worker takes it as one stdin turn
/// and ignores the Enter). False when a guard or a closed channel kept it out.
pub async fn tell_lane(state: &AppState, pane: &Arc<PaneState>, text: String, kind: &str) -> bool {
    if pane.role != Role::Worker {
        return false;
    }
    if let Err(g) = check_send_guards(&state.registry, pane, None, false, None) {
        tracing::info!(lane = %pane.label, guard = %g, "{kind}: lane not reached");
        return false;
    }
    let len = text.len();
    let hash = blake3_hex(text.as_bytes());
    if pane
        .try_send(ServerToTerm::Input {
            text: text.clone(),
            press_enter: false,
        })
        .is_err()
    {
        tracing::info!(lane = %pane.label, "{kind}: lane not reached (channel closed)");
        return false;
    }
    crate::bus::schedule_submit_enter(state, pane, None, false);
    pane.bump_activity();
    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::SendInput,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&pane.pane_id.to_string()),
            role: Some(pane.role.wire()),
            payload_len: Some(len),
            payload_blake3: Some(hash),
            guard_rejection: None,
            submitted: None,
        })
        .await;
    crate::bus::record_injection(
        state,
        "broker".into(),
        kind.into(),
        text,
        pane.label.clone(),
    )
    .await;
    true
}

/// The workers a message goes to. On its own (`only` = None) the broker writes only to HEADLESS
/// lanes, where a message is one stdin turn: it never types into a pty lane, whose screen may
/// hold a picker or a half-typed line that the Enter would take. Named panes (`only`, from
/// `POST /usage/checkpoint`, after the tick has read their screens) go as named.
fn workers(state: &AppState, only: Option<&[PaneId]>) -> Vec<Arc<PaneState>> {
    state
        .registry
        .iter()
        .filter(|p| p.role == Role::Worker)
        .filter(|p| match only {
            Some(ids) => ids.contains(&p.pane_id),
            None => p.headless.load(Ordering::Relaxed),
        })
        .collect()
}

/// The pty workers an automatic message skips.
fn pty_workers(state: &AppState) -> Vec<String> {
    state
        .registry
        .iter()
        .filter(|p| p.role == Role::Worker && !p.headless.load(Ordering::Relaxed))
        .map(|p| p.label.clone())
        .collect()
}

fn new_code() -> String {
    use rand::Rng;
    format!("{:06}", rand::thread_rng().gen_range(0..1_000_000u32))
}

/// Ask every worker (or `only` those) to update its checkpoint and confirm with a fresh code.
pub async fn ask_checkpoints(
    state: &AppState,
    reason: &str,
    only: Option<&[PaneId]>,
) -> Vec<LaneAsk> {
    let mut out = Vec::new();
    for pane in workers(state, only) {
        let code = new_code();
        let asked_ms = now_millis();
        let sent = tell_lane(
            state,
            &pane,
            request_text(&pane.label, reason, &code),
            "checkpoint-request",
        )
        .await;
        out.push(LaneAsk {
            label: pane.label.clone(),
            pane,
            code,
            asked_ms,
            sent,
        });
    }
    out
}

/// Whether `text` holds the lane's confirmation for `code`: `CKPT <code> saved` (case, spacing
/// and light punctuation tolerated). The request's own wording never matches.
pub fn holds_confirmation(text: &str, code: &str) -> bool {
    let norm: String = text
        .to_ascii_lowercase()
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { ' ' })
        .collect();
    let words: Vec<&str> = norm.split_whitespace().collect();
    words
        .windows(3)
        .any(|w| w[0] == "ckpt" && w[1] == code && w[2] == "saved")
}

/// What the lane has shown since it was asked: a headless lane's NDJSON, a pty lane's screen and
/// recent lines.
async fn lane_text(pane: &Arc<PaneState>) -> String {
    if pane.headless.load(Ordering::Relaxed) {
        let ring = pane.ring_raw.lock().await;
        let joined: Vec<u8> = ring
            .iter()
            .flat_map(|b| b.as_ref().iter().copied())
            .collect();
        String::from_utf8_lossy(&joined).into_owned()
    } else {
        let mut s = pane.screen_text.lock().await.clone();
        let ring = pane.ring_text.lock().await;
        for l in ring.iter() {
            s.push('\n');
            s.push_str(l);
        }
        s
    }
}

/// A lane has confirmed: its code reply is in its output, or (a local lane) its checkpoint file
/// was written after it was asked.
pub async fn confirmed(ask: &LaneAsk) -> bool {
    if local_checkpoint_mtime_ms(&ask.label).is_some_and(|m| m >= ask.asked_ms) {
        return true;
    }
    holds_confirmation(&lane_text(&ask.pane).await, &ask.code)
}

/// Tell every worker to read its checkpoint and resume. Returns the labels told.
pub async fn tell_resume(state: &AppState, only: Option<&[PaneId]>) -> Vec<String> {
    let mut told = Vec::new();
    for pane in workers(state, only) {
        if tell_lane(state, &pane, resume_text(&pane.label), "checkpoint-resume").await {
            told.push(pane.label.clone());
        }
    }
    told
}

/// The periodic request (from the poller each cycle; acts once per `checkpoint_interval_secs`).
/// Only to headless lanes MID-TASK (`working`): an idle or held lane is never woken just for
/// it (its checkpoint is as current as its last turn). Skips a local lane whose checkpoint is
/// already fresher than the interval.
pub async fn maybe_periodic(state: &AppState) {
    let every = state.usage_config.checkpoint_interval_secs;
    if every <= 0 || state.account_switch.in_progress.load(Ordering::SeqCst) {
        return;
    }
    let now = now_millis();
    let last = state
        .account_switch
        .last_periodic_ms
        .load(Ordering::Relaxed);
    if last == 0 {
        // Not at broker start: the first request comes one interval after it.
        state
            .account_switch
            .last_periodic_ms
            .store(now, Ordering::Relaxed);
        return;
    }
    if now - last < every * 1000 {
        return;
    }
    state
        .account_switch
        .last_periodic_ms
        .store(now, Ordering::Relaxed);
    let mut told = 0;
    for pane in workers(state, None) {
        if pane.headless_state_cached() != "working" {
            continue;
        }
        if local_checkpoint_mtime_ms(&pane.label).is_some_and(|m| now - m < every * 1000) {
            continue;
        }
        if tell_lane(
            state,
            &pane,
            periodic_text(&pane.label),
            "checkpoint-periodic",
        )
        .await
        {
            told += 1;
        }
    }
    tracing::info!(told, "periodic lane checkpoint requested");
}

/// Whether the active account's reading has reached the announce line (or says
/// `allowed_warning`).
pub fn announce_due(active: &crate::usage::AccountUsage, cfg: &crate::usage::UsageConfig) -> bool {
    use crate::usage::UsageState;
    if active.state != UsageState::Fresh {
        return false;
    }
    let line = cfg.swap_threshold_pct - cfg.checkpoint_announce_margin_pct;
    let util =
        active
            .seven_day
            .utilization
            .max(if cfg.swap_windows.iter().any(|w| w == "five_hour") {
                active.five_hour.utilization
            } else {
                0.0
            });
    util >= line || active.usage_status.as_deref() == Some("allowed_warning")
}

/// "Switch coming": at the announce line, a heads-up to the lanes once per active account, so
/// their checkpoints are close to current when the switch asks. Only in AUTO mode (in MANUAL
/// mode no switch is coming on its own). The switch itself always asks afresh.
pub async fn maybe_announce(state: &AppState, active: &crate::usage::AccountUsage) {
    if !state.usage_autoswap.load(Ordering::Relaxed)
        || !announce_due(active, &state.usage_config)
        || state.account_switch.in_progress.load(Ordering::SeqCst)
    {
        return;
    }
    {
        let mut a = state.account_switch.announced_for.lock().unwrap();
        if a.as_deref() == Some(active.account_key.as_str()) {
            return;
        }
        *a = Some(active.account_key.clone());
    }
    let mut told = 0;
    for pane in workers(state, None) {
        if tell_lane(
            state,
            &pane,
            announce_text(&pane.label),
            "checkpoint-announce",
        )
        .await
        {
            told += 1;
        }
    }
    tracing::info!(
        account = %active.label,
        told,
        "account switch coming (the active account reached the announce line): lanes told to \
         update their checkpoints"
    );
}

fn active_key(state: &AppState) -> Option<String> {
    state
        .usage
        .load()
        .iter()
        .find(|u| u.is_active)
        .map(|u| u.account_key.clone())
}

/// The active account can do no more work, or has reached the final threshold: stop waiting.
fn must_not_wait(state: &AppState) -> bool {
    let cfg = &state.usage_config;
    state.usage.load().iter().any(|u| {
        u.is_active
            && (u.state == crate::usage::UsageState::NeedsLogin
                || u.capped_until_ms > now_millis()
                || u.seven_day.utilization >= cfg.swap_final_threshold_pct
                || u.five_hour.utilization >= 100.0)
    })
}

fn set_status(state: &AppState, s: &SwitchStatus) {
    *state.account_switch.status.lock().unwrap() = Some(s.clone());
}

/// The last or running switch sequence, for GET /usage.
pub fn status(state: &AppState) -> Option<SwitchStatus> {
    state.account_switch.status.lock().unwrap().clone()
}

/// Whether a sequence is running (the poller does not start another).
pub fn in_progress(state: &AppState) -> bool {
    state.account_switch.in_progress.load(Ordering::SeqCst)
}

struct InProgress(AppState);
impl Drop for InProgress {
    fn drop(&mut self) {
        self.0
            .account_switch
            .in_progress
            .store(false, Ordering::SeqCst);
    }
}

/// Run a whole switch sequence onto `target`. `planned`: ask every headless lane afresh, wait
/// for confirmations up to the timeout, then swap; unplanned: swap at once. Either way, when
/// the account changed, tell every lane to read its checkpoint and resume, then log it complete.
/// A switch to the account already active (a credential handover) has no lane steps.
pub async fn switch(
    state: &AppState,
    target: &str,
    planned: bool,
    reason: &str,
) -> anyhow::Result<SwitchStatus> {
    if !cfg!(test) && !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_ACCOUNTS").as_deref() == Ok("1")) { anyhow::bail!("review account switching is disabled"); }
    if state
        .account_switch
        .in_progress
        .swap(true, Ordering::SeqCst)
    {
        anyhow::bail!("an account switch is already in progress");
    }
    let _guard = InProgress(state.clone());
    let from = active_key(state);
    let now = now_millis();
    let mut st = SwitchStatus {
        target: target.to_string(),
        planned,
        phase: "starting".into(),
        started_ms: now,
        deadline_ms: now,
        confirmed: vec![],
        timed_out: vec![],
        not_reached: vec![],
        pty_skipped: pty_workers(state),
        told_resume: vec![],
        error: None,
    };
    if from.as_deref() == Some(target) {
        crate::usage::perform_swap(state, target).await?;
        st.phase = "done (same account: no lane steps)".into();
        set_status(state, &st);
        return Ok(st);
    }

    if planned && !must_not_wait(state) {
        // Always asked afresh, with a fresh code per lane, to every lane there NOW (a lane
        // spawned since the heads-up included): only a reply or a checkpoint write after THIS
        // request counts.
        let asks = ask_checkpoints(state, reason, None).await;
        st.deadline_ms = now_millis() + state.usage_config.checkpoint_timeout_secs * 1000;
        st.not_reached = asks
            .iter()
            .filter(|a| !a.sent)
            .map(|a| a.label.clone())
            .collect();
        st.phase = "waiting for lane checkpoints".into();
        set_status(state, &st);
        tracing::info!(
            target,
            lanes = asks.len(),
            deadline = st.deadline_ms,
            "planned account switch: waiting for lane checkpoints"
        );
        let mut pending: Vec<LaneAsk> = asks.into_iter().filter(|a| a.sent).collect();
        loop {
            let mut still = Vec::new();
            for a in pending {
                if confirmed(&a).await {
                    st.confirmed.push(a.label.clone());
                } else {
                    still.push(a);
                }
            }
            pending = still;
            set_status(state, &st);
            if pending.is_empty() || now_millis() >= st.deadline_ms || must_not_wait(state) {
                break;
            }
            tokio::time::sleep(Duration::from_millis(CONFIRM_POLL_MS)).await;
        }
        st.timed_out = pending.iter().map(|a| a.label.clone()).collect();
        if !st.timed_out.is_empty() {
            tracing::warn!(
                lanes = ?st.timed_out,
                "planned account switch: these lanes did not confirm a checkpoint in time; \
                 switching anyway (they resume from their last checkpoint)"
            );
        }
    }

    st.phase = "writing the sign-in file".into();
    set_status(state, &st);
    if let Err(e) = crate::usage::perform_swap(state, target).await {
        st.phase = "failed".into();
        st.error = Some(e.to_string());
        set_status(state, &st);
        return Err(e);
    }
    st.told_resume = tell_resume(state, None).await;
    // The next account gets its own heads-up.
    *state.account_switch.announced_for.lock().unwrap() = None;
    st.phase = "done".into();
    set_status(state, &st);
    tracing::info!(
        target,
        planned,
        confirmed = st.confirmed.len(),
        timed_out = st.timed_out.len(),
        not_reached = st.not_reached.len(),
        told_resume = st.told_resume.len(),
        pty_skipped = st.pty_skipped.len(),
        "account switch complete: lanes told to read their checkpoints and resume"
    );
    Ok(st)
}

/// `switch` in the background (the poller, a planned route call, the panel's SWAP).
pub fn spawn_switch(state: &AppState, target: String, planned: bool, reason: String) {
    let state = state.clone();
    tokio::spawn(async move {
        if let Err(e) = switch(&state, &target, planned, &reason).await {
            tracing::warn!("account switch to {target} failed: {e}");
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_checkpoint_path_is_fixed_under_the_lane_home_and_safe() {
        assert_eq!(checkpoint_path("L9"), "~/.nostromo-review-term/checkpoints/L9.md");
        assert_eq!(checkpoint_path("a/b c"), "~/.nostromo-review-term/checkpoints/a_b_c.md");
        assert_eq!(checkpoint_path(".."), "~/.nostromo-review-term/checkpoints/lane.md");
        assert!(!checkpoint_path("w1").contains("/var/tmp"));
    }

    #[test]
    fn the_confirmation_matches_the_reply_and_never_the_request_echo() {
        let req = request_text("w1", "test", "123456");
        assert!(
            !holds_confirmation(&req, "123456"),
            "the echoed request is no reply"
        );
        assert!(holds_confirmation("CKPT 123456 saved", "123456"));
        assert!(holds_confirmation("ckpt: 123456 — saved.", "123456"));
        assert!(holds_confirmation(
            r#"{"text":"CKPT 123456 saved"}"#,
            "123456"
        ));
        assert!(
            !holds_confirmation("CKPT 654321 saved", "123456"),
            "another lane's code"
        );
        assert!(!holds_confirmation("CKPT 123456", "123456"));
    }

    #[test]
    fn the_instructions_say_what_the_operator_ordered() {
        let r = resume_text("w1");
        assert!(r.contains("read your checkpoint file ~/.nostromo-review-term/checkpoints/w1.md"));
        assert!(r.contains("check it against your working tree"));
        assert!(r.contains("without repeating completed work"));
        assert!(r.contains("Holds, retry counts, gates and hold files carry over unchanged"));
        let q = request_text("w1", "test", "1");
        for part in [
            "current task",
            "work done and files",
            "decisions and WHY",
            "rejected approaches and WHY",
            "test results",
            "exact next action",
            "NO credentials",
        ] {
            assert!(q.contains(part), "{part}");
        }
    }

    // ---- the switch sequence, end to end (fake lanes, throwaway credentials file) ----------

    use crate::usage::{LongLivedToken, VaultEntry};

    const TOK_A: &str = concat!("synthetic-", "review-fixture-", "TOK_A");
    const TOK_B: &str = concat!("synthetic-", "review-fixture-", "TOK_B");

    fn row(key: &str, active: bool) -> crate::usage::AccountUsage {
        serde_json::from_value(serde_json::json!({
            "account_key": key, "label": key, "email": null,
            "five_hour": {"utilization": 0.0, "resets_at_ms": null, "open": false},
            "seven_day": {"utilization": 40.0, "resets_at_ms": null},
            "subscription_type": "max", "is_active": active, "auto_enabled": true,
            "updated_at_ms": 0, "state": "fresh", "usage_unmeasurable": true,
            "usage_source": "stream"
        }))
        .unwrap()
    }

    /// Two long-lived accounts (a active, b reserve), a throwaway credentials file holding a's
    /// token, and `timeout_secs` for the lanes.
    async fn setup(dir: &std::path::Path, timeout_secs: i64) -> AppState {
        let mut state = AppState::for_test();
        {
            let cfg = &mut Arc::get_mut(&mut state.inner).unwrap().usage_config;
            cfg.credential_path = Some(dir.join(".credentials.json").to_string_lossy().into());
            cfg.profile_url = Some("http://127.0.0.1:9/never".into());
            cfg.token_urls = Some(vec!["http://127.0.0.1:9/never".into()]);
            cfg.checkpoint_timeout_secs = timeout_secs;
        }
        let exp = now_millis() + 86_400_000;
        {
            let mut v = state.usage_vault.lock().await;
            for (k, t) in [("a", TOK_A), ("b", TOK_B)] {
                v.accounts.insert(
                    k.into(),
                    VaultEntry {
                        account_key: k.into(),
                        long_lived: Some(LongLivedToken {
                            access_token: t.into(),
                            minted_ms: 1,
                            expires_ms: exp,
                        }),
                        ..Default::default()
                    },
                );
            }
        }
        std::fs::write(
            dir.join(".credentials.json"),
            serde_json::json!({"claudeAiOauth": {"accessToken": TOK_A, "refreshToken": ""}})
                .to_string(),
        )
        .unwrap();
        state
            .usage
            .store(Arc::new(vec![row("a", true), row("b", false)]));
        state
    }

    fn live_token(dir: &std::path::Path) -> String {
        let v: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(dir.join(".credentials.json")).unwrap())
                .unwrap();
        v["claudeAiOauth"]["accessToken"]
            .as_str()
            .unwrap()
            .to_string()
    }

    fn lane(
        state: &AppState,
        label: &str,
        headless: bool,
    ) -> (Arc<PaneState>, tokio::sync::mpsc::Receiver<ServerToTerm>) {
        let p = PaneState::new(
            Role::Worker,
            label.into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        p.ready.store(true, Ordering::Relaxed);
        p.headless.store(headless, Ordering::Relaxed);
        let (rx, _n) = p.open_ws_channel();
        state.registry.insert(p.clone());
        (p, rx)
    }

    /// The next `Input` frame's text (the Enter frames are skipped).
    async fn next_input(rx: &mut tokio::sync::mpsc::Receiver<ServerToTerm>) -> String {
        loop {
            let m = tokio::time::timeout(Duration::from_secs(10), rx.recv())
                .await
                .expect("an instruction within 10 s")
                .expect("channel open");
            if let ServerToTerm::Input { text, .. } = m {
                return text;
            }
        }
    }

    fn code_in(text: &str) -> String {
        let i = text.find("then the code ").expect("a code") + "then the code ".len();
        text[i..i + 6].to_string()
    }

    /// Long enough for a scheduled Enter (`bus::schedule_submit_enter`) to have fired.
    const BUS_FLUSH_WAIT_MS: u64 = 600;

    fn unique(tag: &str) -> String {
        format!("ckpt-test-{}-{tag}", std::process::id())
    }

    /// A lane that CONFIRMS: asked first, the sign-in file is untouched until its reply, then it
    /// is written, and the lane's next instruction is read-verify-continue.
    #[tokio::test]
    async fn a_planned_switch_waits_for_a_lane_that_confirms_then_tells_it_to_resume() {
        let dir = tempfile::tempdir().unwrap();
        let state = setup(dir.path(), 30).await;
        let label = unique("confirm");
        let (pane, mut rx) = lane(&state, &label, true);
        let st2 = state.clone();
        let task = tokio::spawn(async move { switch(&st2, "b", true, "test").await });

        let req = next_input(&mut rx).await;
        assert!(req.starts_with("[account-switch] A planned"), "{req}");
        assert!(req.contains(&checkpoint_path(&label)));
        tokio::time::sleep(Duration::from_millis(1500)).await;
        assert_eq!(
            live_token(dir.path()),
            TOK_A,
            "no switch before the lane confirms"
        );
        assert!(in_progress(&state));
        let code = code_in(&req);
        let reply = format!(
            "{{\"type\":\"assistant\",\"message\":{{\"content\":[{{\"type\":\"text\",\"text\":\"CKPT {code} saved\"}}]}}}}\n"
        );
        pane.ring_raw.lock().await.push(bytes::Bytes::from(reply));

        let st = tokio::time::timeout(Duration::from_secs(10), task)
            .await
            .expect("the switch finishes once the lane confirms")
            .unwrap()
            .unwrap();
        assert_eq!(st.confirmed, vec![label.clone()]);
        assert!(st.timed_out.is_empty() && st.not_reached.is_empty());
        assert_eq!(
            live_token(dir.path()),
            TOK_B,
            "switched after the confirmation"
        );
        let resume = next_input(&mut rx).await;
        assert!(resume.contains("read your checkpoint file"), "{resume}");
        assert!(resume.contains("Holds, retry counts, gates and hold files carry over"));
        assert_eq!(st.told_resume, vec![label]);
        assert_eq!(st.phase, "done");
        assert!(!in_progress(&state));
        assert_eq!(status(&state).unwrap(), st);
    }

    /// A lane that TIMES OUT (it never replies; its output holds only the echoed request): the
    /// switch goes ahead at the stated timeout, and the lane is still told to resume.
    #[tokio::test]
    async fn a_planned_switch_goes_ahead_at_the_timeout_when_a_lane_never_confirms() {
        let dir = tempfile::tempdir().unwrap();
        let state = setup(dir.path(), 2).await;
        let label = unique("silent");
        let (pane, mut rx) = lane(&state, &label, true);
        let t0 = now_millis();
        let st2 = state.clone();
        let task = tokio::spawn(async move { switch(&st2, "b", true, "test").await });
        let req = next_input(&mut rx).await;
        let echo = serde_json::json!({"type": "user", "message": {"content": req}}).to_string();
        pane.ring_raw.lock().await.push(bytes::Bytes::from(echo));
        let st = tokio::time::timeout(Duration::from_secs(10), task)
            .await
            .expect("bounded by the timeout")
            .unwrap()
            .unwrap();
        let took = now_millis() - t0;
        assert!(
            (1_900..9_000).contains(&took),
            "waited {took} ms for a 2 s timeout"
        );
        assert_eq!(st.timed_out, vec![label.clone()]);
        assert!(st.confirmed.is_empty());
        assert_eq!(live_token(dir.path()), TOK_B);
        assert!(next_input(&mut rx)
            .await
            .contains("read your checkpoint file"));
        assert_eq!(st.told_resume, vec![label]);
    }

    /// An UNPLANNED switch (a cap, a lapsed sign-in): no request and no wait; the file is written
    /// at once and the lanes are told to resume from their last (periodic) checkpoint. A paused
    /// lane is not reached and does not block.
    #[tokio::test]
    async fn an_unplanned_switch_swaps_at_once_and_tells_the_lanes_to_resume() {
        let dir = tempfile::tempdir().unwrap();
        let state = setup(dir.path(), 60).await;
        let label = unique("unplanned");
        let (_pane, mut rx) = lane(&state, &label, true);
        let (paused, _rx2) = lane(&state, &unique("paused"), true);
        paused.paused.store(true, Ordering::Relaxed);
        let st = tokio::time::timeout(Duration::from_secs(5), switch(&state, "b", false, "cap"))
            .await
            .expect("no wait")
            .unwrap();
        assert_eq!(live_token(dir.path()), TOK_B);
        let first = next_input(&mut rx).await;
        assert!(
            first.contains("read your checkpoint file"),
            "the FIRST instruction is the resume, no request: {first}"
        );
        assert!(!st.planned && st.confirmed.is_empty() && st.timed_out.is_empty());
        assert_eq!(st.told_resume, vec![label]);
    }

    /// A planned switch with the active account already at the final threshold does not wait.
    #[tokio::test]
    async fn a_planned_switch_at_the_final_threshold_does_not_wait() {
        let dir = tempfile::tempdir().unwrap();
        let state = setup(dir.path(), 60).await;
        let mut a = row("a", true);
        a.seven_day.utilization = 98.0;
        state.usage.store(Arc::new(vec![a, row("b", false)]));
        let (_pane, _rx) = lane(&state, &unique("final"), true);
        tokio::time::timeout(Duration::from_secs(5), switch(&state, "b", true, "test"))
            .await
            .expect("no lane holds the switch past the final threshold")
            .unwrap();
        assert_eq!(live_token(dir.path()), TOK_B);
    }

    /// The same account (a credential handover) has no lane steps; a second switch while one
    /// runs is refused.
    #[tokio::test]
    async fn a_same_account_switch_has_no_lane_steps_and_switches_never_overlap() {
        let dir = tempfile::tempdir().unwrap();
        let state = setup(dir.path(), 60).await;
        let (_pane, mut rx) = lane(&state, &unique("same"), true);
        let st = switch(&state, "a", true, "handover").await.unwrap();
        assert!(st.phase.starts_with("done (same account"));
        while let Ok(m) = rx.try_recv() {
            assert!(
                !matches!(m, ServerToTerm::Input { .. }),
                "no instruction for a same-account write"
            );
        }
        state
            .account_switch
            .in_progress
            .store(true, Ordering::SeqCst);
        assert!(switch(&state, "b", false, "x").await.is_err());
    }

    #[test]
    fn the_announce_line_is_just_under_the_threshold_or_allowed_warning() {
        let cfg = crate::usage::UsageConfig::default();
        let mut a = row("a", true);
        a.seven_day.utilization = 92.9;
        assert!(!announce_due(&a, &cfg));
        a.seven_day.utilization = 93.0;
        assert!(announce_due(&a, &cfg), "95 - 2");
        a.seven_day.utilization = 50.0;
        a.usage_status = Some("allowed_warning".into());
        assert!(announce_due(&a, &cfg));
        a.state = crate::usage::UsageState::Stale;
        assert!(!announce_due(&a, &cfg), "only a real reading announces");
    }

    /// "Switch coming": in AUTO mode the heads-up goes once per active account; the switch then
    /// asks afresh (a fresh code; a lane spawned since is asked too), and a reply to an EARLIER
    /// request does not count. In MANUAL mode there is no heads-up.
    #[tokio::test]
    async fn the_switch_asks_afresh_after_the_heads_up_and_counts_only_this_requests_reply() {
        let dir = tempfile::tempdir().unwrap();
        let state = setup(dir.path(), 3).await;
        let label = unique("announce");
        let (pane, mut rx) = lane(&state, &label, true);
        let mut a = row("a", true);
        a.seven_day.utilization = 93.5;
        maybe_announce(&state, &a).await;
        assert!(
            !std::iter::from_fn(|| rx.try_recv().ok())
                .any(|m| matches!(m, ServerToTerm::Input { .. })),
            "no heads-up in MANUAL mode"
        );
        state.usage_autoswap.store(true, Ordering::Relaxed);
        maybe_announce(&state, &a).await;
        let heads_up = next_input(&mut rx).await;
        assert!(
            heads_up.starts_with("[account-switch] Heads-up"),
            "{heads_up}"
        );
        maybe_announce(&state, &a).await;
        assert!(
            !std::iter::from_fn(|| rx.try_recv().ok())
                .any(|m| matches!(m, ServerToTerm::Input { .. })),
            "once per account"
        );
        // A lane spawned after the heads-up, and an old reply sitting in the first lane's output.
        let late = unique("late");
        let (_late_pane, mut late_rx) = lane(&state, &late, true);
        pane.ring_raw
            .lock()
            .await
            .push(bytes::Bytes::from("CKPT 000000 saved\n"));

        let st2 = state.clone();
        let task = tokio::spawn(async move { switch(&st2, "b", true, "t").await });
        let req = next_input(&mut rx).await;
        assert!(
            req.starts_with("[account-switch] A planned"),
            "asked afresh: {req}"
        );
        let late_req = next_input(&mut late_rx).await;
        assert!(
            late_req.starts_with("[account-switch] A planned"),
            "the late lane is asked"
        );
        let code = code_in(&req);
        pane.ring_raw
            .lock()
            .await
            .push(bytes::Bytes::from(format!("CKPT {code} saved\n")));
        let st = tokio::time::timeout(Duration::from_secs(10), task)
            .await
            .unwrap()
            .unwrap()
            .unwrap();
        assert_eq!(st.confirmed, vec![label]);
        assert_eq!(st.timed_out, vec![late], "the late lane never replied");
    }

    /// HIGH 2 (review of 4604282b): the broker never types into a pty lane on its own (a picker
    /// would take the Enter), and the periodic request goes only to lanes mid-task.
    #[tokio::test]
    async fn automatic_messages_never_type_into_a_pty_lane_and_periodic_skips_idle_lanes() {
        let dir = tempfile::tempdir().unwrap();
        let state = setup(dir.path(), 1).await;
        let (_pty, mut pty_rx) = lane(&state, &unique("pty"), false);
        let (idle, mut idle_rx) = lane(&state, &unique("idle"), true);
        let (busy, mut busy_rx) = lane(&state, &unique("busy"), true);
        idle.headless_state_cache
            .store(crate::registry::HEADLESS_STATE_IDLE, Ordering::Relaxed);
        busy.headless_state_cache
            .store(crate::registry::HEADLESS_STATE_WORKING, Ordering::Relaxed);
        let inputs = |rx: &mut tokio::sync::mpsc::Receiver<ServerToTerm>| {
            std::iter::from_fn(|| rx.try_recv().ok())
                .filter(|m| matches!(m, ServerToTerm::Input { .. }))
                .count()
        };
        let every = state.usage_config.checkpoint_interval_secs * 1000;
        state
            .account_switch
            .last_periodic_ms
            .store(now_millis() - every - 1, Ordering::Relaxed);
        maybe_periodic(&state).await;
        assert_eq!(inputs(&mut pty_rx), 0, "periodic: no pty typing");
        assert_eq!(
            inputs(&mut idle_rx),
            0,
            "periodic: an idle lane is not woken"
        );
        assert_eq!(
            inputs(&mut busy_rx),
            1,
            "periodic: a lane mid-task is asked"
        );

        state.usage_autoswap.store(true, Ordering::Relaxed);
        let mut a = row("a", true);
        a.seven_day.utilization = 94.0;
        maybe_announce(&state, &a).await;
        assert_eq!(inputs(&mut pty_rx), 0, "heads-up: no pty typing");

        let st = switch(&state, "b", true, "t").await.unwrap();
        tokio::time::sleep(Duration::from_millis(BUS_FLUSH_WAIT_MS)).await;
        assert_eq!(
            inputs(&mut pty_rx),
            0,
            "switch request and resume: no pty typing"
        );
        assert!(
            !std::iter::from_fn(|| pty_rx.try_recv().ok())
                .any(|m| matches!(m, ServerToTerm::Control { .. })),
            "and no Enter"
        );
        assert_eq!(st.pty_skipped.len(), 1, "named in the status for the tick");
        assert_eq!(st.told_resume.len(), 2);
    }

    /// The periodic request: never at broker start, then once per interval.
    #[tokio::test]
    async fn the_periodic_request_waits_an_interval_and_then_asks_once() {
        let state = AppState::for_test();
        let (pane, mut rx) = lane(&state, &unique("periodic"), true);
        pane.headless_state_cache
            .store(crate::registry::HEADLESS_STATE_WORKING, Ordering::Relaxed);
        let inputs = |rx: &mut tokio::sync::mpsc::Receiver<ServerToTerm>| {
            std::iter::from_fn(|| rx.try_recv().ok())
                .filter_map(|m| match m {
                    ServerToTerm::Input { text, .. } => Some(text),
                    _ => None,
                })
                .collect::<Vec<_>>()
        };
        maybe_periodic(&state).await;
        assert!(inputs(&mut rx).is_empty(), "not at start");
        let every = state.usage_config.checkpoint_interval_secs * 1000;
        state
            .account_switch
            .last_periodic_ms
            .store(now_millis() - every - 1, Ordering::Relaxed);
        maybe_periodic(&state).await;
        let got = inputs(&mut rx);
        assert_eq!(got.len(), 1, "{got:?}");
        assert!(got[0].starts_with("[checkpoint] Periodic checkpoint"));
        maybe_periodic(&state).await;
        assert!(inputs(&mut rx).is_empty(), "once per interval");
    }
}
