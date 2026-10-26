//! The broker's Fleet-Inbox Slack timer (MASTER_PLAN H16 / S2.8 part d, §9.6.1).
//!
//! Every 20 s the broker: posts pending asks + acks to the fleet-ask channel,
//! polls it top-level for replies naming this ship's own open ids, takes the
//! first reply from an **allowlisted operator** (a bot is never an answer — a
//! `🚩` bot reply is recorded as a `flag_candidate` for the controller's FLAG
//! rules), and raises a **duplicate-callsign** alert if it sees a `🛰️` ask post
//! bearing our callsign that we did not mint. Standalone ships work through this
//! path without a console.
//!
//! The per-cycle logic is factored into [`inbox_slack_cycle`] so it is a
//! `cargo test` against the fake-slack server; the 20 s loop in `main.rs` is a
//! thin wrapper. It never holds a borrow across an `.await` (gather → await Slack
//! → mutate).

use crate::questions::{QuestionStore, Severity, Status};
use crate::slack::Slack;
use crate::state::AppState;
use std::time::Duration;

/// The fleet-ask channel name: the fixed fleet channel once migrated, else the
/// per-login channel (§9.6.2, `NOSTROMO_FLEET_CHANNELS`).
pub fn ask_channel(fleet: bool, login: &str) -> String {
    if fleet {
        "#nostromo-fleet-ask".to_string()
    } else {
        format!("nostromo-{login}-ask")
    }
}

fn severity_word(s: Severity) -> &'static str {
    match s {
        Severity::High => "high",
        Severity::Routine => "routine",
    }
}

/// The `🛰️` ask post for a question (§9.6.1 format).
pub fn format_ask_post(callsign_id: &str, severity: Severity, question: &str, options: &[(u8, String)]) -> String {
    let mut s = format!("🛰️ [{callsign_id} · {}] {question}", severity_word(severity));
    if !options.is_empty() {
        let opts: Vec<String> = options.iter().map(|(k, l)| format!("({k}) {l}")).collect();
        s.push_str(&format!(" — {}", opts.join(" ")));
    }
    s.push_str(&format!(" — reply \"{callsign_id}: <answer>\""));
    s
}

/// §9.8 PART 2 — the console-death note appended to an operator ask post.
///
/// One fleet-tick is 30 s (PART 1's probe uses the same 90 s / 3-fleet-tick window). Returns
/// `Some(" (Flag Bridge not seen for N min)")` — a leading space so it appends onto the ask —
/// only when the console PATH has been silent for ≥3 fleet-ticks. A never-seen console
/// (`last_seen_ms <= 0`, e.g. before the bridge's first announce after a broker start) returns
/// `None`: the note means "the console DIED", not "no console has connected yet", and the
/// bridge announces within one fleet-tick of coming up, so the 0-window is tiny. `N` is floor
/// minutes of silence.
pub const FLEET_TICK_MS: i64 = 30_000;
pub const CONSOLE_STALE_MS: i64 = 3 * FLEET_TICK_MS; // 90 s — matches PART 1's probe window

pub fn console_unseen_note(last_seen_ms: i64, now_ms: i64) -> Option<String> {
    if last_seen_ms <= 0 {
        return None; // never announced — not "died"
    }
    let elapsed = now_ms - last_seen_ms;
    if elapsed < CONSOLE_STALE_MS {
        return None; // fresh — the console path is alive
    }
    Some(format!(
        " (Flag Bridge not seen for {} min)",
        elapsed / 60_000
    ))
}

/// The `🛰️` ack line posted once the XO acted.
pub fn format_ack_post(id: &str, answer: &str) -> String {
    format!("🛰️ [{id}] done: {answer}")
}

/// True iff `s` is a valid question id for `callsign` (`<CALLSIGN>-q<digits>`).
fn is_valid_id(s: &str, callsign: &str) -> bool {
    let prefix = format!("{callsign}-q");
    s.len() > prefix.len()
        && s.starts_with(&prefix)
        && s[prefix.len()..].chars().all(|c| c.is_ascii_digit())
}

/// Parse a top-level operator reply `"<ID>: <answer>"` or `"<ID> <n>"` (option
/// key) or bare `"<ID>"`, returning `(id, answer_text, option_key)` only when the
/// id is one of `open_ids`. A bare `q17` (not fully qualified) never matches.
pub fn parse_operator_reply(
    text: &str,
    callsign: &str,
    open_ids: &[String],
) -> Option<(String, String, Option<u8>)> {
    let t = text.trim();
    let (id_part, rest) = match t.split_once(':') {
        Some((a, b)) => (a.trim(), b.trim()),
        None => match t.split_once(char::is_whitespace) {
            Some((a, b)) => (a.trim(), b.trim()),
            None => (t, ""),
        },
    };
    if !is_valid_id(id_part, callsign) || !open_ids.iter().any(|o| o == id_part) {
        return None;
    }
    let option_key = if rest.len() == 1 {
        rest.chars()
            .next()
            .filter(|c| ('1'..='9').contains(c))
            .map(|c| c as u8 - b'0')
    } else {
        None
    };
    let answer_text = if rest.is_empty() { id_part.to_string() } else { rest.to_string() };
    Some((id_part.to_string(), answer_text, option_key))
}

/// If `text` is a `🛰️` ask post bearing an id for `callsign`, return that id (for
/// duplicate-callsign detection).
pub fn own_ask_post_id(text: &str, callsign: &str) -> Option<String> {
    if !text.trim_start().starts_with('🛰') {
        return None;
    }
    let start = text.find('[')? + 1;
    let tail = &text[start..];
    let end = tail
        .find(|c: char| c == ' ' || c == '·' || c == ']' || c == '\t')
        .unwrap_or(tail.len());
    let cand = tail[..end].trim();
    if is_valid_id(cand, callsign) {
        Some(cand.to_string())
    } else {
        None
    }
}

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

/// One 20 s cycle. Returns `true` if the store changed (the caller persists).
/// Gather → await Slack → mutate, so no borrow is held across an await.
pub async fn inbox_slack_cycle(
    store: &mut QuestionStore,
    slack: &Slack,
    channel: &str,
    callsign: &str,
    now: i64,
    console_last_seen: i64,
) -> bool {
    if !slack.enabled() {
        return false;
    }
    let mut changed = false;

    // 1. Post pending asks (open, no slack_ts yet).
    let pending_asks: Vec<(String, Severity, String, Vec<(u8, String)>)> = store
        .questions
        .iter()
        .filter(|q| q.status == Status::Open && q.slack_ts.is_none())
        .map(|q| {
            (
                q.id.clone(),
                q.severity,
                q.question.clone(),
                q.options.iter().map(|o| (o.key, o.label.clone())).collect(),
            )
        })
        .collect();
    // §9.8 PART 2: if the console path has gone dark, warn the operator ON the ask post
    // itself — the one place they are looking when a question needs an answer.
    let console_note = console_unseen_note(console_last_seen, now);
    for (id, sev, question, opts) in pending_asks {
        let mut msg = format_ask_post(&id, sev, &question, &opts);
        if let Some(note) = &console_note {
            msg.push_str(note);
        }
        if let Ok(v) = slack.post_message(channel, &msg).await {
            if let Some(ts) = v.get("ts").and_then(|t| t.as_str()) {
                store.set_slack_ts(&id, ts);
                changed = true;
            }
        }
    }

    // 2. Post pending acks (answered→acked, no ack_slack_ts yet).
    let pending_acks: Vec<(String, String)> = store
        .questions
        .iter()
        .filter(|q| q.status == Status::Acked && q.ack_slack_ts.is_none())
        .map(|q| {
            let ans = q.answer.as_ref().map(|a| a.text.clone()).unwrap_or_default();
            (q.id.clone(), ans)
        })
        .collect();
    for (id, ans) in pending_acks {
        let msg = format_ack_post(&id, &ans);
        if let Ok(v) = slack.post_message(channel, &msg).await {
            if let Some(ts) = v.get("ts").and_then(|t| t.as_str()) {
                if let Some(q) = store.questions.iter_mut().find(|q| q.id == id) {
                    q.ack_slack_ts = Some(ts.to_string());
                    changed = true;
                }
            }
        }
    }

    // 3. Poll the channel top-level for replies + duplicate-callsign posts.
    let cursor = store.ask_poll_cursor.clone();
    let poll = slack.history(channel, cursor.as_deref(), 50).await;
    let Ok(poll) = poll else {
        return changed; // transient Slack error — retry next cycle (natural backoff)
    };
    let messages = poll
        .get("messages")
        .and_then(|m| m.as_array())
        .cloned()
        .unwrap_or_default();
    let open_ids = store.open_ids();
    for m in &messages {
        let text = m.get("text").and_then(|t| t.as_str()).unwrap_or("");
        let author_kind = m.get("author_kind").and_then(|a| a.as_str()).unwrap_or("user");
        let is_operator = m.get("is_operator").and_then(|b| b.as_bool()).unwrap_or(false);
        let user = m.get("user").and_then(|u| u.as_str()).unwrap_or("");
        let bot_id = m.get("bot_id").and_then(|b| b.as_str()).unwrap_or("");
        let ts = m.get("ts").and_then(|t| t.as_str()).unwrap_or("");

        // Duplicate callsign: a 🛰️ ask post with our callsign that we did not mint.
        if let Some(id) = own_ask_post_id(text, callsign) {
            if store.get(&id).is_none() && !store.duplicate_callsign_alert {
                store.duplicate_callsign_alert = true;
                changed = true;
            }
            continue; // a 🛰️ post is never an operator reply
        }
        if text.trim_start().starts_with('🛰') {
            continue; // our own / other 🛰️ posts
        }

        if let Some((id, answer, option_key)) = parse_operator_reply(text, callsign, &open_ids) {
            match author_kind {
                // A bot 🚩 reply is a candidate for the controller's FLAG rules, never an answer.
                "bot" => {
                    let _ = store.record_flag_candidate(&id, bot_id, text, ts);
                    changed = true;
                }
                // An allowlisted operator's first reply wins (store refuses a 2nd);
                // refused entirely while a duplicate-callsign alert stands.
                _ if is_operator && !store.duplicate_callsign_alert => {
                    if store.answer(&id, &answer, option_key, &format!("slack:{user}"), now).is_ok() {
                        changed = true;
                    }
                }
                // A non-allowlisted human is ignored.
                _ => {}
            }
        }
    }
    if let Some(latest) = poll.get("latest_ts").and_then(|t| t.as_str()) {
        if !latest.is_empty() {
            store.ask_poll_cursor = Some(latest.to_string());
            changed = true;
        }
    }
    changed
}

/// The 20 s Fleet-Inbox Slack loop (H16). A ship without a Slack token or without
/// a callsign idles here (`ask_operator` refuses without a callsign anyway). NOTE:
/// the store Mutex is held across the cycle's Slack IO — acceptable at 20 s cadence;
/// a future optimisation releases it across the awaits.
pub async fn run_inbox_timer(state: AppState) {
    let mut interval = tokio::time::interval(Duration::from_secs(20));
    interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut last_warn: Option<UndeliveredWarn> = None;
    loop {
        interval.tick().await;
        let callsign = crate::identity::callsign().unwrap_or_default();

        // THE SPOOL DRAIN RUNS FIRST, ABOVE BOTH GUARDS BELOW.
        //
        // This loop `continue`s when Slack is disabled and again when the callsign is
        // empty — so a re-attempt placed inside the Slack cycle would be DEAD CODE in
        // exactly the case it exists for: `callsign-required` is the fault that spooled the
        // question, and it is also the fault that skips this loop. Re-attempting is not a
        // Slack concern; a standalone ship with no token must still recover its questions.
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

        if !state.slack.enabled() {
            continue;
        }
        if callsign.is_empty() {
            continue;
        }
        let fleet = std::env::var("NOSTROMO_FLEET_CHANNELS").ok().as_deref() == Some("1");
        let channel = ask_channel(fleet, &crate::identity::login());
        let now = crate::time_util::now_millis();
        let mut store = state.questions.lock().await;
        let console_last_seen = state
            .console_last_seen_ms
            .load(std::sync::atomic::Ordering::Relaxed);
        let changed = inbox_slack_cycle(
            &mut store,
            &state.slack,
            &channel,
            &callsign,
            now,
            console_last_seen,
        )
        .await;
        if changed {
            if let Err(e) = store.save() {
                tracing::warn!("questions.json save failed: {e}");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::questions::QuestionStore;
    use serde_json::json;

    fn store_with_open() -> (QuestionStore, String) {
        let mut s = QuestionStore::default();
        let id = s
            .ask("iid", "DALLAS", "Merge #6931 before or after?", Severity::Routine, "", vec![], 1000)
            .unwrap();
        (s, id)
    }

    #[test]
    fn parse_reply_accepts_qualified_ids_only() {
        let open = vec!["DALLAS-q17".to_string()];
        assert_eq!(
            parse_operator_reply("DALLAS-q17: after the cert run", "DALLAS", &open),
            Some(("DALLAS-q17".into(), "after the cert run".into(), None))
        );
        // option key
        assert_eq!(
            parse_operator_reply("DALLAS-q17 2", "DALLAS", &open),
            Some(("DALLAS-q17".into(), "2".into(), Some(2)))
        );
        // a bare q17 is never accepted
        assert_eq!(parse_operator_reply("q17: after", "DALLAS", &open), None);
        // an id we don't have open
        assert_eq!(parse_operator_reply("DALLAS-q99: x", "DALLAS", &open), None);
    }

    #[test]
    fn own_ask_post_id_detects_our_callsign() {
        assert_eq!(
            own_ask_post_id("🛰️ [DALLAS-q17 · high] Merge?", "DALLAS"),
            Some("DALLAS-q17".to_string())
        );
        // another callsign's post is not ours
        assert_eq!(own_ask_post_id("🛰️ [KANE-q3 · high] x", "DALLAS"), None);
        // a plain operator reply is not an ask post
        assert_eq!(own_ask_post_id("DALLAS-q17: after", "DALLAS"), None);
    }

    #[tokio::test]
    async fn cycle_posts_ask_then_takes_operator_answer() {
        let fake = crate::fake_slack::spawn().await;
        let ch = "C0CCC5CEFD";
        let slack = Slack::for_test(
            fake.base(),
            Some("xoxb-test"),
            vec![crate::slack::OperatorEntry { user: "U_OP".into(), scopes: vec!["answer".into()] }],
        );
        let (mut store, id) = store_with_open();

        // Cycle 1: posts the ask.
        assert!(inbox_slack_cycle(&mut store, &slack, ch, "DALLAS", 2000, 2000).await);
        assert!(store.get(&id).unwrap().slack_ts.is_some(), "ask got a slack_ts");
        assert_eq!(fake.state().lock().unwrap().posted.len(), 1, "one ask posted");

        // Seed an allowlisted operator reply into the channel history, then cycle.
        fake.seed_history(
            ch,
            vec![json!({"ts": "3000.0001", "user": "U_OP", "text": format!("{id}: after the cert run")})],
        );
        assert!(inbox_slack_cycle(&mut store, &slack, ch, "DALLAS", 3000, 3000).await);
        let q = store.get(&id).unwrap();
        assert_eq!(q.status, Status::Answered);
        assert_eq!(q.answer.as_ref().unwrap().by, "slack:U_OP");
    }

    #[tokio::test]
    async fn cycle_bot_reply_is_flag_candidate_not_answer() {
        let fake = crate::fake_slack::spawn().await;
        let ch = "C0CCC5CEFD";
        let slack = Slack::for_test(fake.base(), Some("xoxb-test"), vec![]);
        let (mut store, id) = store_with_open();
        store.set_slack_ts(&id, "1.0"); // pretend already posted
        fake.seed_history(
            ch,
            vec![json!({"ts": "3000.1", "bot_id": "BFLAG", "user": "U_OP", "text": format!("{id}: 🚩 do it")})],
        );
        inbox_slack_cycle(&mut store, &slack, ch, "DALLAS", 3000, 3000).await;
        let q = store.get(&id).unwrap();
        assert_eq!(q.status, Status::Open, "a bot reply never answers");
        assert_eq!(q.flag_candidates.len(), 1, "recorded as a flag candidate");
    }

    #[tokio::test]
    async fn cycle_non_operator_human_ignored() {
        let fake = crate::fake_slack::spawn().await;
        let ch = "C0CCC5CEFD";
        let slack = Slack::for_test(fake.base(), Some("xoxb-test"), vec![]); // U_STRANGER not allowlisted
        let (mut store, id) = store_with_open();
        store.set_slack_ts(&id, "1.0");
        fake.seed_history(
            ch,
            vec![json!({"ts": "3000.2", "user": "U_STRANGER", "text": format!("{id}: sneaky")})],
        );
        inbox_slack_cycle(&mut store, &slack, ch, "DALLAS", 3000, 3000).await;
        assert_eq!(store.get(&id).unwrap().status, Status::Open, "non-operator ignored");
    }

    #[tokio::test]
    async fn cycle_detects_duplicate_callsign() {
        let fake = crate::fake_slack::spawn().await;
        let ch = "C0CCC5CEFD";
        let slack = Slack::for_test(fake.base(), Some("xoxb-test"), vec![]);
        let mut store = QuestionStore::default(); // we minted nothing
        fake.seed_history(
            ch,
            vec![json!({"ts": "3000.3", "user": "USLACKBOT", "text": "🛰️ [DALLAS-q42 · high] a post we never minted"})],
        );
        inbox_slack_cycle(&mut store, &slack, ch, "DALLAS", 3000, 3000).await;
        assert!(store.duplicate_callsign_alert, "another ship using our callsign is flagged");
    }

    // broker-pending-asks-stale-unminted (2026-10-11): `QUESTIONS UNDELIVERED held=4` every
    // 20 s for days. The WARN fires when what is held changes, and otherwise at most once
    // per UNDELIVERED_WARN_INTERVAL_MS.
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

    // ---- §9.8 PART 2: console-death note ------------------------------------------------

    #[test]
    fn console_unseen_note_fires_only_after_three_stale_fleet_ticks() {
        let now = 1_000_000_i64;
        // never announced -> no note (not "died", just not connected yet)
        assert_eq!(console_unseen_note(0, now), None);
        // just seen -> no note
        assert_eq!(console_unseen_note(now, now), None);
        // seen 2 fleet-ticks ago (60 s < 90 s window) -> still fresh, no note
        assert_eq!(console_unseen_note(now - 2 * FLEET_TICK_MS, now), None);
        // 1 ms short of the 3-tick threshold -> no note (boundary is exclusive-below)
        assert_eq!(console_unseen_note(now - (CONSOLE_STALE_MS - 1), now), None);
        // exactly 3 fleet-ticks -> the note fires
        let at_threshold = console_unseen_note(now - CONSOLE_STALE_MS, now);
        assert!(at_threshold
            .as_deref()
            .unwrap()
            .contains("Flag Bridge not seen for"));
        // 5 minutes dark -> "5 min", and the leading space lets it append onto an ask
        assert_eq!(
            console_unseen_note(now - 5 * 60_000, now).as_deref(),
            Some(" (Flag Bridge not seen for 5 min)")
        );
    }

    // The full RED-then-GREEN the requirement asks for: the note is ABSENT on the posted ask
    // while the console is fresh, and PRESENT once it has been unseen for >= 3 fleet-ticks.
    #[tokio::test]
    async fn cycle_appends_console_death_note_only_when_stale() {
        // GREEN/fresh arm: console last seen `now` -> the ask post carries NO note.
        {
            let fake = crate::fake_slack::spawn().await;
            let ch = "C0CCC5CEFD";
            let slack = Slack::for_test(fake.base(), Some("xoxb-test"), vec![]);
            let (mut store, _id) = store_with_open();
            let now = 10 * 60_000; // 10 min in ms
            inbox_slack_cycle(&mut store, &slack, ch, "DALLAS", now, now).await;
            let posted = fake.state().lock().unwrap().posted.clone();
            assert_eq!(posted.len(), 1, "one ask posted");
            let text = posted[0].get("text").and_then(|t| t.as_str()).unwrap_or("");
            assert!(text.starts_with("🛰️"), "it is the ask post");
            assert!(
                !text.contains("not seen"),
                "FRESH console must NOT append the death note, got: {text}"
            );
        }
        // RED/stale arm: console last seen 3 fleet-ticks ago -> the note is appended.
        {
            let fake = crate::fake_slack::spawn().await;
            let ch = "C0CCC5CEFD";
            let slack = Slack::for_test(fake.base(), Some("xoxb-test"), vec![]);
            let (mut store, _id) = store_with_open();
            let now = 10 * 60_000;
            let stale_since = now - CONSOLE_STALE_MS; // exactly 3 fleet-ticks dark
            inbox_slack_cycle(&mut store, &slack, ch, "DALLAS", now, stale_since).await;
            let posted = fake.state().lock().unwrap().posted.clone();
            assert_eq!(posted.len(), 1, "one ask posted");
            let text = posted[0].get("text").and_then(|t| t.as_str()).unwrap_or("");
            assert!(
                text.contains("(Flag Bridge not seen for"),
                "STALE console MUST append the death note, got: {text}"
            );
        }
    }
}
