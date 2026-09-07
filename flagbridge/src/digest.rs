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
use nostromo_slack::{classify_author, OperatorEntry};

/// `chat.update` hard-caps text at 4,000 chars; we truncate at 3,800 to leave room.
const HARD_CAP: usize = 3_800;
/// At most this many question lines before "+K more on the console".
const MAX_LINES: usize = 15;
/// Each digest line is at most this many characters.
const LINE_CAP: usize = 160;
/// Edits are coalesced to at most one per this window (§9.6.1).
const COALESCE_MS: i64 = 5_000;

/// Slack `ts` values are `"<secs>.<micros>"` strings; compare them numerically.
fn ts_cmp(a: &str, b: &str) -> std::cmp::Ordering {
    let f = |s: &str| s.parse::<f64>().unwrap_or(0.0);
    f(a).partial_cmp(&f(b)).unwrap_or(std::cmp::Ordering::Equal)
}
fn ts_after(a: &str, b: &str) -> bool {
    ts_cmp(a, b) == std::cmp::Ordering::Greater
}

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
    unreadable_ships: usize,
) -> String {
    // OP-15 B5/B6 — "No questions pending" is a CLAIM about the whole fleet, and the
    // console may not be entitled to make it. On 2026-09-06 this line was posted while a
    // ship the console had not read in 47 minutes was holding a live question: an empty
    // list rendered as an all-clear. When any ship cannot be read the digest now says so
    // FIRST, and never says "no questions pending".
    if unreadable_ships > 0 {
        let seen = if pending.is_empty() {
            "none visible".to_string()
        } else {
            format!("{} visible", pending.len())
        };
        let mut out = format!(
            "⚠️ *PENDING QUESTIONS UNKNOWN* — {unreadable_ships} of {total_ship_count} ships cannot be read, so this is NOT an all-clear · {seen} · updated {updated_hhmm} by Flag Bridge"
        );
        for q in pending.iter().take(MAX_LINES) {
            out.push('\n');
            out.push_str(&digest_line(q, now_ms));
        }
        if pending.len() > MAX_LINES {
            out.push_str(&format!(
                "\n+{} more on the console",
                pending.len() - MAX_LINES
            ));
        }
        if out.chars().count() > HARD_CAP {
            out = take_chars(&out, HARD_CAP);
        }
        return out;
    }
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
    // "PENDING QUESTIONS UNKNOWN" contains neither of the original markers, so it is
    // matched explicitly — otherwise a restart while the fleet is unreadable would fail
    // to re-find the pinned message and post a second one.
    text.contains("questions pending")
        || text.contains("digest paused")
        || text.contains("PENDING QUESTIONS UNKNOWN")
}

/// One operator answer extracted from a digest-thread reply, ready to route into the SAME
/// answer path the console / `-ask` answers use (`AppState::answer`). `by` is the Slack
/// provenance (`slack:<user>`), matching the inbox's other answer sources.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AnswerIntent {
    pub question_id: String,
    pub text: String,
    pub option_key: Option<u8>,
    pub by: String,
}

/// Parse a digest-thread reply into `(question_id, answer_text, option_key)`. The operator sees
/// each question's id at the head of its digest line (`DALLAS-q1 · high · …`), so a reply that
/// answers one NAMES it: `DALLAS-q1 go ahead`, `DALLAS-q1: 2`, `DALLAS-q1 option 2`. The id must
/// be one of the currently-open ids (so a stray number or chat line is ignored) and must sit at
/// the START of the reply. A bare number / `option N` / `#N` tail becomes the `option_key`;
/// anything else is free-text. Returns `None` when no open id is named.
pub fn parse_digest_reply(text: &str, open_ids: &[String]) -> Option<(String, String, Option<u8>)> {
    let t = text.trim();
    // longest id first, so `DALLAS-q12` is not shadowed by `DALLAS-q1`
    let mut ids: Vec<&String> = open_ids.iter().collect();
    ids.sort_by_key(|id| std::cmp::Reverse(id.len()));
    for id in ids {
        if let Some(rest) = t.strip_prefix(id.as_str()) {
            // the id must be a whole token: next char is a separator or end-of-string
            match rest.chars().next() {
                None => return Some((id.clone(), String::new(), None)),
                Some(c) if c.is_whitespace() || c == ':' || c == '-' || c == '.' => {}
                _ => continue, // e.g. `DALLAS-q1x` is a different token
            }
            let ans = rest.trim_start_matches([':', ' ', '\t', '-', '.']).trim();
            return Some((id.clone(), ans.to_string(), option_key_of(ans)));
        }
    }
    None
}

/// Read a leading option choice from an answer body: a bare `2`, `#2`, or `option 2` / `opt 2`.
fn option_key_of(ans: &str) -> Option<u8> {
    let a = ans.trim().to_ascii_lowercase();
    let digits = a
        .strip_prefix("option")
        .or_else(|| a.strip_prefix("opt"))
        .unwrap_or(&a)
        .trim_start_matches(['#', ' ', ':']);
    // only when the WHOLE remaining body is that number (a free-text answer keeps option_key None)
    digits.parse::<u8>().ok().filter(|_| digits == digits.trim())
        .filter(|_| digits.chars().all(|c| c.is_ascii_digit()) && !digits.is_empty())
}

/// Turn one thread reply into an `AnswerIntent`, or `None`. Mechanical, R-3.1: a `bot` reply is
/// NEVER an operator answer; a non-operator user reply is ignored; the console's own `🛰️` posts
/// are skipped; and the reply must name an open question id.
pub fn reply_to_intent(
    msg: &Value,
    operators: &[OperatorEntry],
    open_ids: &[String],
) -> Option<AnswerIntent> {
    let text = msg.get("text").and_then(Value::as_str).unwrap_or("");
    if text.trim_start().starts_with('\u{1f6f0}') {
        return None; // NOSTROMO's own marker — never treat our post as an operator answer
    }
    let (kind, is_operator) = classify_author(msg, operators);
    if kind != "user" || !is_operator {
        return None;
    }
    let user = msg.get("user").and_then(Value::as_str).unwrap_or("");
    let (question_id, ans, option_key) = parse_digest_reply(text, open_ids)?;
    Some(AnswerIntent {
        question_id,
        text: ans,
        option_key,
        by: format!("slack:{user}"),
    })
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
    /// The `ts` of the newest digest-thread reply already ingested (S5.6 4th answer
    /// channel). `None` until the first poll; advanced past every reply seen so an
    /// operator answer is routed to the ship exactly once.
    reply_cursor: Option<String>,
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
            reply_cursor: None,
        }
    }

    pub fn digest_ts(&self) -> Option<&str> {
        self.digest_ts.as_deref()
    }

    /// Poll the pinned digest THREAD for new operator replies and return the answers to route
    /// (S5.6, the Fleet-Inbox's 4th answer channel — previously stubbed with no ingestion). Reads
    /// `conversations.replies` on the digest message, skips the parent (the digest itself) and any
    /// reply at or before the cursor, classifies each mechanically (a bot is never the operator),
    /// and maps a genuine operator reply that names an open question id to an `AnswerIntent`. The
    /// caller routes each into `AppState::answer` — the SAME path the console / `-ask` answers use.
    /// Advances the cursor past every reply seen, so an answer is ingested exactly once. No digest
    /// thread yet (or Slack error) -> empty, never a failed tick.
    pub async fn poll_thread_answers(
        &mut self,
        operators: &[OperatorEntry],
        open_ids: &[String],
    ) -> Vec<AnswerIntent> {
        let Some(ts) = self.digest_ts.clone() else {
            return Vec::new();
        };
        let cursor = self.reply_cursor.clone();
        let payload = match self
            .slack
            .replies(&self.channel, &ts, cursor.as_deref(), 200)
            .await
        {
            Ok(v) => v,
            Err(_) => return Vec::new(),
        };
        let msgs = payload
            .get("messages")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        let mut intents = Vec::new();
        for m in &msgs {
            let mts = m.get("ts").and_then(Value::as_str).unwrap_or("");
            // the parent (the digest message itself) shares the thread ts; never an answer
            if mts == ts {
                continue;
            }
            // only replies strictly newer than the cursor (replies() `oldest` is exclusive, but
            // guard anyway so a re-poll without a cursor cannot double-ingest)
            if let Some(c) = cursor.as_deref() {
                if !ts_after(mts, c) {
                    continue;
                }
            }
            if let Some(intent) = reply_to_intent(m, operators, open_ids) {
                intents.push(intent);
            }
        }
        // advance the cursor to the newest reply ts seen (answered or not — a non-answer reply
        // must not be re-examined forever)
        if let Some(newest) = msgs
            .iter()
            .filter_map(|m| m.get("ts").and_then(Value::as_str))
            .filter(|t| *t != ts)
            .max_by(|a, b| ts_cmp(a, b))
        {
            match &self.reply_cursor {
                Some(c) if !ts_after(newest, c) => {}
                _ => self.reply_cursor = Some(newest.to_string()),
            }
        }
        intents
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

    /// The `🛰️ [FLAG] on station · N ships · M pending · XO <state>` heartbeat to
    /// `#nostromo-fleet-inform` every fleet-tick (§9.6.1 "Who watches the console").
    ///
    /// **`flagxo` is not decoration — it is the correction of a wrong-subject defect.**
    /// This line used to report only `ship_count` and `pending`, both of which are
    /// properties of the CONSOLE's view of the ships. Neither says anything about the AI
    /// tier. Through the 21-hour Flag XO outage of 2026-09-07 this heartbeat would have
    /// posted a cheerful "on station" roughly 2,500 times while the thing an operator
    /// would reasonably assume it was vouching for was completely dead. A green heartbeat
    /// about the adjacent subject is worse than no heartbeat, because it is trusted.
    pub async fn heartbeat(
        &self,
        ship_count: usize,
        pending: usize,
        flagxo: &str,
    ) -> Result<(), String> {
        self.slack
            .post_message(
                &self.inform_channel,
                &format!(
                    "🛰️ [FLAG] on station · {ship_count} ships · {pending} pending · XO {flagxo}"
                ),
            )
            .await?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::inbox::Status;
    use nostromo_slack::operators_from_env;
    use serde_json::json;

    fn open_ids() -> Vec<String> {
        vec!["DALLAS-q1".to_string(), "DALLAS-q12".to_string(), "KANE-q3".to_string()]
    }

    #[test]
    fn parse_digest_reply_names_an_open_id_and_reads_an_option() {
        let ids = open_ids();
        // bare option
        assert_eq!(parse_digest_reply("DALLAS-q1 2", &ids), Some(("DALLAS-q1".into(), "2".into(), Some(2))));
        // colon + "option N"
        assert_eq!(parse_digest_reply("KANE-q3: option 3", &ids), Some(("KANE-q3".into(), "option 3".into(), Some(3))));
        // free text -> no option_key
        assert_eq!(parse_digest_reply("DALLAS-q1 go ahead and merge", &ids), Some(("DALLAS-q1".into(), "go ahead and merge".into(), None)));
        // longest-id-first: q12 is not shadowed by q1
        assert_eq!(parse_digest_reply("DALLAS-q12 yes", &ids).unwrap().0, "DALLAS-q12");
        // a reply naming NO open id -> None (a stray chat line is ignored)
        assert_eq!(parse_digest_reply("thanks!", &ids), None);
        // a number alone -> None (must name a question)
        assert_eq!(parse_digest_reply("2", &ids), None);
        // an id that is only a prefix of a longer token -> None
        assert_eq!(parse_digest_reply("DALLAS-q1x whatever", &ids), None);
    }

    #[test]
    fn reply_to_intent_operator_yes_bot_no_stranger_no_selfpost_no() {
        let ids = open_ids();
        let ops = operators_from_env(Some("U_OP"));
        // GENUINE operator reply naming a question -> an ingestable answer
        let intent = reply_to_intent(&json!({"user":"U_OP","text":"DALLAS-q1 option 2"}), &ops, &ids);
        assert_eq!(intent, Some(AnswerIntent {
            question_id: "DALLAS-q1".into(), text: "option 2".into(), option_key: Some(2), by: "slack:U_OP".into(),
        }), "an operator thread-reply becomes an ingested answer");
        // a BOT reply (even carrying an operator `user`) -> NEVER an answer (R-3.1)
        assert_eq!(reply_to_intent(&json!({"bot_id":"B1","user":"U_OP","text":"DALLAS-q1 option 2"}), &ops, &ids), None,
            "a bot reply does not become an answer");
        // a non-operator human -> ignored
        assert_eq!(reply_to_intent(&json!({"user":"U_STRANGER","text":"DALLAS-q1 2"}), &ops, &ids), None);
        // the console's OWN 🛰️ post -> never treated as an operator answer
        assert_eq!(reply_to_intent(&json!({"user":"U_OP","text":"\u{1f6f0} DALLAS-q1 2"}), &ops, &ids), None);
        // an operator reply that names no open question -> nothing to route
        assert_eq!(reply_to_intent(&json!({"user":"U_OP","text":"looks good"}), &ops, &ids), None);
    }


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
        let out = render_digest(&[], 0, "14:12", 7, 2, 0);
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
        let out = render_digest(&[&a, &b], now, "14:12", 3, 1, 0);
        assert!(
            out.starts_with("*2 questions pending* across 2 ships · updated 14:12 by Flag Bridge")
        );
        assert!(out.contains("DALLAS-q17 · high · 38 min · merge #6931 before or after?"));
    }

    #[test]
    fn lines_are_capped_at_160_chars() {
        let long = "x".repeat(400);
        let a = q("DALLAS-q1", "DALLAS", Severity::High, 0, &long);
        let out = render_digest(&[&a], 0, "00:00", 1, 0, 0);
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
        let out = render_digest(&refs, 100, "00:00", 5, 0, 0);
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
        let out = render_digest(&refs, 0, "00:00", 1, 0, 0);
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

    #[test]
    fn an_unreadable_ship_never_renders_as_an_all_clear() {
        // OP-15 B5/B6: the exact 2026-09-06 shape — nothing visible, but a ship the
        // console cannot read. Saying "No questions pending" here is the incident.
        let out = render_digest(&[], 0, "22:33", 3, 0, 1);
        assert!(
            !out.contains("No questions pending"),
            "must not claim an all-clear it cannot support: {out}"
        );
        assert!(out.contains("UNKNOWN"), "says it cannot know: {out}");
        assert!(
            out.contains("1 of 3 ships cannot be read"),
            "names the gap: {out}"
        );
        assert!(
            is_digest_message(&out),
            "still re-findable as our pinned digest"
        );
    }

    #[test]
    fn visible_questions_still_listed_when_other_ships_are_unreadable() {
        let a = q("DALLAS-q1", "DALLAS", Severity::High, 0, "merge #6931?");
        let out = render_digest(&[&a], 1_000, "22:33", 4, 0, 2);
        assert!(out.contains("UNKNOWN"), "the caveat leads: {out}");
        assert!(out.contains("1 visible"), "counts what it can see: {out}");
        assert!(out.contains("DALLAS-q1"), "and still lists it: {out}");
    }

    #[test]
    fn a_fully_readable_fleet_keeps_the_plain_all_clear() {
        let out = render_digest(&[], 0, "14:12", 7, 2, 0);
        assert!(out.starts_with("No questions pending"), "{out}");
    }
}
