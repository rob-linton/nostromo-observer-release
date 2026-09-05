//! The Fleet-Inbox Slack digest (§9.6.1 "The digest in Slack") — S5.6. One pinned
//! message in `#nostromo-fleet-ask`, edited in place with `chat.update` as the
//! inbox changes, re-found via `pins.list` on restart, edits coalesced to one per
//! 5 s, lease-gated so two consoles never fight, plus the `[FLAG]` heartbeat.
//!
//! The console holds its OWN Slack app token (`~/.nostromo-review-flag/slack.token`);
//! it never holds any ship's token (§9.8 T4). The render is a pure function so the
//! ≤160-char lines / top-15 / 3,800-cap / "No questions pending" rules are tested
//! without Slack; the poster wraps it with `nostromo-slack` (S2.9).

use nostromo_slack::Slack;
use serde_json::Value;

use crate::inbox::{Question, Severity};

/// `chat.update` hard-caps text at 4,000 chars; we truncate at 3,800 to leave room.
const HARD_CAP: usize = 3_800;
/// At most this many question lines before "+K more on the console".
const MAX_LINES: usize = 15;
/// Each digest line is at most this many characters.
const LINE_CAP: usize = 160;
/// Edits are coalesced to at most one per this window (§9.6.1).
const COALESCE_MS: i64 = 5_000;

fn sev_word(s: Severity) -> &'static str {
    match s {
        Severity::High => "high",
        Severity::Routine => "routine",
        Severity::Unknown => "?",
    }
}

/// Human age from a millisecond delta: "5 s", "38 min", "3 h", "2 d".
pub fn fmt_age(ms: i64) -> String {
    let s = ms.max(0) / 1000;
    if s < 60 {
        format!("{s} s")
    } else if s < 3600 {
        format!("{} min", s / 60)
    } else if s < 86_400 {
        format!("{} h", s / 3600)
    } else {
        format!("{} d", s / 86_400)
    }
}

fn take_chars(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// One digest line: `DALLAS-q17 · high · 38 min · <question>`, capped to 160 chars
/// (the question is truncated with an ellipsis; full context lives in the ask post).
fn digest_line(q: &Question, now_ms: i64) -> String {
    let head = format!(
        "{} · {} · {} · ",
        q.id,
        sev_word(q.severity),
        fmt_age(now_ms - q.asked_at)
    );
    let room = LINE_CAP.saturating_sub(head.chars().count());
    let qtext = if q.question.chars().count() > room {
        let keep = room.saturating_sub(1);
        format!("{}…", take_chars(&q.question, keep))
    } else {
        q.question.clone()
    };
    take_chars(&format!("{head}{qtext}"), LINE_CAP)
}

fn distinct_ships(pending: &[&Question]) -> usize {
    let mut set = std::collections::HashSet::new();
    for q in pending {
        set.insert(q.callsign.as_str());
    }
    set.len()
}

/// Render the pinned-digest text from the OPEN questions (pre-sorted by the inbox:
/// severity-first then oldest-first). `updated_hhmm` is the caller's clock string.
pub fn render_digest(
    pending: &[&Question],
    now_ms: i64,
    updated_hhmm: &str,
    total_ship_count: usize,
    attention_count: usize,
) -> String {
    if pending.is_empty() {
        return format!(
            "No questions pending · {total_ship_count} ships · {attention_count} need attention (see console) · updated {updated_hhmm}"
        );
    }
    let n = pending.len();
    let ships = distinct_ships(pending);
    let mut out = format!(
        "*{n} questions pending* across {ships} ships · updated {updated_hhmm} by Flag Bridge"
    );
    for q in pending.iter().take(MAX_LINES) {
        out.push('\n');
        out.push_str(&digest_line(q, now_ms));
    }
    if n > MAX_LINES {
        out.push_str(&format!("\n+{} more on the console", n - MAX_LINES));
    }
    if out.chars().count() > HARD_CAP {
        out = take_chars(&out, HARD_CAP);
    }
    out
}

/// Whether a pinned message's text is (probably) our own digest — used to re-find
/// it after a restart via `pins.list` (§9.6.1).
fn is_digest_message(text: &str) -> bool {
    text.contains("questions pending") || text.contains("digest paused")
}

/// Posts and maintains the single pinned digest message, coalescing edits and
/// gating them on a fleet lease.
pub struct DigestPoster {
    slack: Slack,
    channel: String,
    inform_channel: String,
    digest_ts: Option<String>,
    last_edit_ms: i64,
    pending: Option<String>,
}

impl DigestPoster {
    pub fn new(
        slack: Slack,
        channel: impl Into<String>,
        inform_channel: impl Into<String>,
    ) -> Self {
        DigestPoster {
            slack,
            channel: channel.into(),
            inform_channel: inform_channel.into(),
            digest_ts: None,
            last_edit_ms: 0,
            pending: None,
        }
    }

    pub fn digest_ts(&self) -> Option<&str> {
        self.digest_ts.as_deref()
    }

    /// Re-find our pinned digest via `pins.list`; if absent, post `initial_text`
    /// and pin it. Idempotent across restarts (the pin survives).
    pub async fn ensure_digest(&mut self, initial_text: &str) -> Result<String, String> {
        if let Ok(list) = self.slack.pins_list(&self.channel).await {
            if let Some(items) = list.get("items").and_then(Value::as_array) {
                for it in items {
                    let msg = it.get("message");
                    let text = msg
                        .and_then(|m| m.get("text"))
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    if is_digest_message(text) {
                        if let Some(ts) = msg.and_then(|m| m.get("ts")).and_then(Value::as_str) {
                            self.digest_ts = Some(ts.to_string());
                            return Ok(ts.to_string());
                        }
                    }
                }
            }
        }
        // Not found → post + pin.
        let posted = self.slack.post_message(&self.channel, initial_text).await?;
        let ts = posted
            .get("ts")
            .and_then(Value::as_str)
            .ok_or("no ts from chat.postMessage")?
            .to_string();
        let _ = self.slack.pin(&self.channel, &ts).await; // best-effort
        self.digest_ts = Some(ts.clone());
        Ok(ts)
    }

    /// True once the coalesce window has elapsed since the last edit.
    pub fn should_edit(&self, now_ms: i64) -> bool {
        now_ms - self.last_edit_ms >= COALESCE_MS
    }

    /// Queue `text` as the digest; edit immediately if the coalesce window has
    /// elapsed, else defer to a later [`flush`]. Lease-gated: a non-holder no-ops
    /// so two consoles never fight over the pinned message.
    ///
    /// Returns `Ok(true)` if an edit was sent, `Ok(false)` if coalesced / no lease /
    /// no digest yet.
    pub async fn update(
        &mut self,
        text: &str,
        now_ms: i64,
        is_lease_holder: bool,
    ) -> Result<bool, String> {
        if !is_lease_holder {
            return Ok(false);
        }
        self.pending = Some(text.to_string());
        self.flush(now_ms).await
    }

    /// Apply the pending edit if the coalesce window has elapsed and a digest
    /// exists. Call on the fleet-tick to drain a coalesced edit. Caller holds the lease.
    pub async fn flush(&mut self, now_ms: i64) -> Result<bool, String> {
        let Some(ts) = self.digest_ts.clone() else {
            return Ok(false);
        };
        if !self.should_edit(now_ms) {
            return Ok(false);
        }
        let Some(text) = self.pending.take() else {
            return Ok(false);
        };
        self.slack.update_message(&self.channel, &ts, &text).await?;
        self.last_edit_ms = now_ms;
        Ok(true)
    }

    /// On graceful shutdown, edit the digest to say it is paused (§9.6.1).
    pub async fn shutdown(&mut self) -> Result<(), String> {
        if let Some(ts) = self.digest_ts.clone() {
            self.slack
                .update_message(
                    &self.channel,
                    &ts,
                    "digest paused, see the ships' own posts",
                )
                .await?;
        }
        Ok(())
    }

    /// The `🛰️ [FLAG] on station · N ships · M pending` heartbeat to
    /// `#nostromo-fleet-inform` every fleet-tick (§9.6.1 "Who watches the console").
    pub async fn heartbeat(&self, ship_count: usize, pending: usize) -> Result<(), String> {
        self.slack
            .post_message(
                &self.inform_channel,
                &format!("🛰️ [FLAG] on station · {ship_count} ships · {pending} pending"),
            )
            .await?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::inbox::Status;

    fn q(id: &str, callsign: &str, sev: Severity, asked_at: i64, question: &str) -> Question {
        Question {
            schema: "nostromo.question/1".into(),
            id: id.into(),
            instance_id: "iid".into(),
            callsign: callsign.into(),
            severity: sev,
            question: question.into(),
            context: String::new(),
            options: vec![],
            asked_at,
            seq: 1,
            status: Status::Open,
            answer: None,
            ack_at: None,
            slack_ts: None,
            ack_slack_ts: None,
            flag_candidates: vec![],
        }
    }

    #[test]
    fn fmt_age_buckets() {
        assert_eq!(fmt_age(5_000), "5 s");
        assert_eq!(fmt_age(38 * 60_000), "38 min");
        assert_eq!(fmt_age(3 * 3_600_000), "3 h");
        assert_eq!(fmt_age(2 * 86_400_000), "2 d");
    }

    #[test]
    fn empty_digest_says_none_pending() {
        let out = render_digest(&[], 0, "14:12", 7, 2);
        assert_eq!(
            out,
            "No questions pending · 7 ships · 2 need attention (see console) · updated 14:12"
        );
    }

    #[test]
    fn header_counts_questions_and_ships() {
        let a = q(
            "DALLAS-q17",
            "DALLAS",
            Severity::High,
            0,
            "merge #6931 before or after?",
        );
        let b = q("KANE-q9", "KANE", Severity::Routine, 0, "split the PR?");
        let now = 38 * 60_000;
        let out = render_digest(&[&a, &b], now, "14:12", 3, 1);
        assert!(
            out.starts_with("*2 questions pending* across 2 ships · updated 14:12 by Flag Bridge")
        );
        assert!(out.contains("DALLAS-q17 · high · 38 min · merge #6931 before or after?"));
    }

    #[test]
    fn lines_are_capped_at_160_chars() {
        let long = "x".repeat(400);
        let a = q("DALLAS-q1", "DALLAS", Severity::High, 0, &long);
        let out = render_digest(&[&a], 0, "00:00", 1, 0);
        let line = out.lines().nth(1).unwrap();
        assert!(
            line.chars().count() <= 160,
            "line was {} chars",
            line.chars().count()
        );
        assert!(
            line.ends_with('…'),
            "a truncated question ends with an ellipsis"
        );
    }

    #[test]
    fn top_15_then_plus_k_more() {
        let qs: Vec<Question> = (0..25)
            .map(|i| q(&format!("S-q{i}"), "S", Severity::Routine, i, "hi"))
            .collect();
        let refs: Vec<&Question> = qs.iter().collect();
        let out = render_digest(&refs, 100, "00:00", 5, 0);
        // header + 15 lines + "+10 more"
        let lines: Vec<&str> = out.lines().collect();
        assert_eq!(lines.len(), 1 + 15 + 1);
        assert_eq!(*lines.last().unwrap(), "+10 more on the console");
    }

    #[test]
    fn hard_capped_at_3800_chars() {
        let long = "y".repeat(200);
        let qs: Vec<Question> = (0..15)
            .map(|i| q(&format!("S-q{i}"), "S", Severity::Routine, i, &long))
            .collect();
        let refs: Vec<&Question> = qs.iter().collect();
        let out = render_digest(&refs, 0, "00:00", 1, 0);
        assert!(out.chars().count() <= 3_800);
    }

    #[test]
    fn coalesce_predicate() {
        let slack = Slack::disabled();
        let mut p = DigestPoster::new(slack, "C0CCC5CEFD", "C032B4EF30");
        p.last_edit_ms = 10_000;
        assert!(!p.should_edit(12_000), "within 5 s window → coalesced");
        assert!(p.should_edit(15_000), "after 5 s → editable");
    }
}
