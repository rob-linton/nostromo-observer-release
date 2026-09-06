//! Broker-owned question inbox — the Fleet Inbox, ship side (MASTER_PLAN H16 /
//! S2.8, spec §9.6.1). A question is a first-class object in the ship's broker,
//! fully-qualified id `<CALLSIGN>-q<n>`, persisted to `~/.nostromo-review-term/questions.json`
//! (0600, atomic). This module (S2.8a) is the persistent **store + core
//! operations**; the MCP tools + HTTP routes (S2.8b), the 20 s Slack timer (S2.8c)
//! and the idle wake nudge (S2.8d) build on it.

// The store's API is consumed incrementally by S2.8b (MCP/HTTP), S2.8c (Slack
// timer) and S2.8d (wake nudge); allow the interim unused-until-wired surface.
#![allow(dead_code)]

use crate::state::observer_term_dir;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;

pub const QUESTION_SCHEMA: &str = "nostromo.question/1";
/// Caps (§9.6.1): at most 20 open questions per ship; `ask_operator` at most 6 per
/// 10-minute window; question text ≤ 4 KB, answer text ≤ 2 KB; 30-day retention.
pub const MAX_OPEN: usize = 20;
pub const ASK_WINDOW_MS: i64 = 10 * 60 * 1000;
pub const ASK_MAX_PER_WINDOW: usize = 6;
pub const MAX_QUESTION_BYTES: usize = 4 * 1024;
pub const MAX_ANSWER_BYTES: usize = 2 * 1024;
pub const RETENTION_MS: i64 = 30 * 24 * 60 * 60 * 1000;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    High,
    Routine,
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    Open,
    Answered,
    Acked,
    Withdrawn,
    Expired,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct QuestionOption {
    pub key: u8,
    pub label: String,
    /// One-line description of the option (what it does / its tradeoff). Accepts
    /// `description` on the wire too — the console's field name for the same thing.
    #[serde(default, alias = "description")]
    pub effect: String,
    /// The preferred choice — the console orders it #1 and badges it "recommended".
    #[serde(default)]
    pub recommended: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Answer {
    pub text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub option_key: Option<u8>,
    /// Provenance stamped by the broker, never the client: `console:<label>` /
    /// `slack:<user>` / `terminal` / `flag:<bot_id>`.
    pub by: String,
    pub at: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct FlagCandidate {
    pub bot_id: String,
    pub text: String,
    pub ts: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Question {
    pub schema: String,
    pub id: String,
    pub instance_id: String,
    pub callsign: String,
    pub severity: Severity,
    pub question: String,
    /// A full plain-English context paragraph shown ABOVE the question in the console — the
    /// situation, why it's asked, and what each choice implies — so the operator can decide
    /// without the terminal (S6 QUESTIONS UX). Empty → the console omits it (legacy questions).
    #[serde(default)]
    pub context: String,
    #[serde(default)]
    pub options: Vec<QuestionOption>,
    pub asked_at: i64,
    /// Monotonic store-level sequence, re-stamped on every state change so the
    /// bridge's `GET /questions?since=<seq>` delta poll sees answers/acks too.
    pub seq: u64,
    pub status: Status,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub answer: Option<Answer>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ack_at: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub slack_ts: Option<String>,
    /// Set once the `🛰️ [id] done: …` ack was posted to Slack (so the timer posts
    /// each ack exactly once).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ack_slack_ts: Option<String>,
    #[serde(default)]
    pub flag_candidates: Vec<FlagCandidate>,
}

impl Question {
    fn is_active(&self) -> bool {
        matches!(self.status, Status::Open | Status::Answered)
    }
}

#[derive(Debug, Default, Serialize, Deserialize)]
pub struct QuestionStore {
    /// Highest `n` ever minted (so a restored/lost file never reuses an id).
    #[serde(default)]
    pub counter: u64,
    /// Monotonic event sequence for the delta feed.
    #[serde(default)]
    pub seq: u64,
    #[serde(default)]
    pub questions: Vec<Question>,
    /// Recent `ask` timestamps (ms) for the rate cap; pruned to the window.
    #[serde(default)]
    ask_times: Vec<i64>,
    /// Cursor (`latest_ts`) for the fleet-ask Slack poll (H16 timer).
    #[serde(default)]
    pub ask_poll_cursor: Option<String>,
    /// Set when the fleet-ask poll saw a `🛰️ [<OUR-CALLSIGN>-q…]` post this ship
    /// did NOT mint — another ship is using our callsign (severity-0). The
    /// operator clears it; until then the ship refuses to take Slack answers.
    #[serde(default)]
    pub duplicate_callsign_alert: bool,
}

impl QuestionStore {
    pub fn path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("questions.json"))
    }

    /// Load the store, or an empty one if the file is missing/corrupt (question
    /// state is never worth crashing the broker over — but a lost file must not
    /// reuse ids, which the persisted `counter` guarantees when present).
    pub fn load() -> Self {
        let Ok(path) = Self::path() else {
            return Self::default();
        };
        match std::fs::read_to_string(&path) {
            Ok(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("questions.json unreadable ({e}); starting empty");
                Self::default()
            }),
            Err(_) => Self::default(),
        }
    }

    /// Atomically persist (`.tmp` + fsync + rename, 0600) — same discipline as
    /// `slots.json`, so a reader never sees a half-written file.
    pub fn save(&self) -> anyhow::Result<()> {
        use std::io::Write;
        let path = Self::path()?;
        let dir = path
            .parent()
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        std::fs::create_dir_all(&dir)?;
        let tmp = path.with_extension("json.tmp");
        let json = serde_json::to_string_pretty(self)?;
        {
            let mut opts = std::fs::OpenOptions::new();
            opts.write(true).create(true).truncate(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                opts.mode(0o600);
            }
            let mut f = opts.open(&tmp)?;
            f.write_all(json.as_bytes())?;
            f.sync_all()?;
        }
        std::fs::rename(&tmp, &path)?;
        Ok(())
    }

    fn next_seq(&mut self) -> u64 {
        self.seq += 1;
        self.seq
    }

    /// Ask a question. Returns the (possibly pre-existing, deduped) id, or an
    /// error reason the XO surfaces. `callsign` is required (a ship without one
    /// refuses `ask_operator`, §9.6.1). Dedups by normalised text while an
    /// open-or-answered-unacked record exists, so a parked XO re-asking each tick
    /// creates nothing.
    #[allow(clippy::too_many_arguments)]
    pub fn ask(
        &mut self,
        instance_id: &str,
        callsign: &str,
        question: &str,
        severity: Severity,
        context: &str,
        options: Vec<QuestionOption>,
        now: i64,
    ) -> Result<String, String> {
        if callsign.trim().is_empty() {
            return Err("callsign-required".to_string());
        }
        let text = redact(question);
        if text.len() > MAX_QUESTION_BYTES {
            return Err(format!("question-too-long (>{MAX_QUESTION_BYTES} bytes)"));
        }
        // Dedup against active records (open or answered-but-unacked) by
        // normalised text, so a parked XO re-asking each tick creates nothing.
        let norm = normalize(&text);
        if let Some(q) = self
            .questions
            .iter()
            .find(|q| q.is_active() && normalize(&q.question) == norm)
        {
            return Ok(q.id.clone());
        }
        // Rate cap: prune the ask window, then check.
        self.ask_times.retain(|t| now - *t < ASK_WINDOW_MS);
        if self.ask_times.len() >= ASK_MAX_PER_WINDOW {
            return Err(format!("rate-limited ({ASK_MAX_PER_WINDOW}/10min)"));
        }
        // Open cap.
        if self.questions.iter().filter(|q| q.status == Status::Open).count() >= MAX_OPEN {
            return Err(format!("too-many-open (>{MAX_OPEN})"));
        }
        self.counter += 1;
        let id = format!("{}-q{}", callsign, self.counter);
        let seq = self.next_seq();
        self.questions.push(Question {
            schema: QUESTION_SCHEMA.to_string(),
            id: id.clone(),
            instance_id: instance_id.to_string(),
            callsign: callsign.to_string(),
            severity,
            question: text,
            context: context.to_string(),
            options,
            asked_at: now,
            seq,
            status: Status::Open,
            answer: None,
            ack_at: None,
            slack_ts: None,
            ack_slack_ts: None,
            flag_candidates: Vec::new(),
        });
        self.ask_times.push(now);
        Ok(id)
    }

    fn get_mut(&mut self, id: &str) -> Option<&mut Question> {
        self.questions.iter_mut().find(|q| q.id == id)
    }

    pub fn get(&self, id: &str) -> Option<&Question> {
        self.questions.iter().find(|q| q.id == id)
    }

    /// Record an answer. Precedence (§9.6.1): an already-answered record refuses a
    /// second answer; a withdrawn one refuses an answer ("XO resolved it").
    pub fn answer(
        &mut self,
        id: &str,
        text: &str,
        option_key: Option<u8>,
        by: &str,
        now: i64,
    ) -> Result<(), String> {
        let seq = self.next_seq();
        let q = self.get_mut(id).ok_or("unknown-question")?;
        match q.status {
            Status::Open => {}
            Status::Answered => return Err("already-answered".to_string()),
            Status::Acked => return Err("already-answered".to_string()),
            Status::Withdrawn => return Err("xo-resolved".to_string()),
            Status::Expired => return Err("expired".to_string()),
        }
        let mut atext = redact(text);
        if atext.len() > MAX_ANSWER_BYTES {
            atext.truncate(MAX_ANSWER_BYTES);
        }
        q.answer = Some(Answer {
            text: atext,
            option_key,
            by: by.to_string(),
            at: now,
        });
        q.status = Status::Answered;
        q.seq = seq;
        Ok(())
    }

    /// Ack a delivered answer. Only an answered record may be acked.
    pub fn ack(&mut self, id: &str, now: i64) -> Result<(), String> {
        let seq = self.next_seq();
        let q = self.get_mut(id).ok_or("unknown-question")?;
        if q.status != Status::Answered {
            return Err("not-answered".to_string());
        }
        q.status = Status::Acked;
        q.ack_at = Some(now);
        q.seq = seq;
        Ok(())
    }

    /// Withdraw an open question (the XO resolved it itself). An answered record
    /// refuses a withdraw — the XO must ack it.
    pub fn withdraw(&mut self, id: &str) -> Result<(), String> {
        let seq = self.next_seq();
        let q = self.get_mut(id).ok_or("unknown-question")?;
        match q.status {
            Status::Open => {
                q.status = Status::Withdrawn;
                q.seq = seq;
                Ok(())
            }
            Status::Answered => Err("answered-ack-first".to_string()),
            _ => Err("not-open".to_string()),
        }
    }

    /// Record a `🚩` Flag-XO answer candidate (never an answer — §9.6.1; the
    /// controller's FLAG-class rules decide whether to act on it).
    pub fn record_flag_candidate(&mut self, id: &str, bot_id: &str, text: &str, ts: &str) -> Result<(), String> {
        let seq = self.next_seq();
        let q = self.get_mut(id).ok_or("unknown-question")?;
        if q.flag_candidates.iter().any(|c| c.bot_id == bot_id && c.ts == ts) {
            return Ok(()); // dedup
        }
        q.flag_candidates.push(FlagCandidate {
            bot_id: bot_id.to_string(),
            text: redact(text),
            ts: ts.to_string(),
        });
        q.seq = seq;
        Ok(())
    }

    /// Set the Slack post ts once the ask post succeeded.
    pub fn set_slack_ts(&mut self, id: &str, ts: &str) {
        let seq = self.next_seq();
        if let Some(q) = self.get_mut(id) {
            q.slack_ts = Some(ts.to_string());
            q.seq = seq;
        }
    }

    pub fn open_ids(&self) -> Vec<String> {
        self.questions
            .iter()
            .filter(|q| q.status == Status::Open)
            .map(|q| q.id.clone())
            .collect()
    }

    /// The delta feed for `GET /questions?since=<seq>`: every question whose
    /// current seq is greater than `since`.
    pub fn since(&self, since: u64) -> Vec<&Question> {
        self.questions.iter().filter(|q| q.seq > since).collect()
    }

    /// `asked_at` of the OLDEST still-open question, or `None` when none are open
    /// (OP-15). Lets a consumer age the backlog and escalate — "a pending question
    /// can never be missed" needs an answer to "pending since when?".
    pub fn oldest_open_asked_at(&self) -> Option<i64> {
        self.questions
            .iter()
            .filter(|q| q.status == Status::Open)
            .map(|q| q.asked_at)
            .min()
    }

    /// For the XO's `poll_answers` (§9.6.1): every answered-but-unacked record and
    /// every open id, regardless of any cursor, so a cleared/overflowed XO
    /// re-orients each tick.
    pub fn answered_unacked(&self) -> Vec<&Question> {
        self.questions
            .iter()
            .filter(|q| q.status == Status::Answered)
            .collect()
    }

    /// Prune acked/withdrawn/expired records older than the retention window;
    /// returns them so the caller can archive to `questions-archive-YYYY-MM.jsonl`.
    pub fn prune(&mut self, now: i64) -> Vec<Question> {
        let mut pruned = Vec::new();
        self.questions.retain(|q| {
            let terminal = matches!(q.status, Status::Acked | Status::Withdrawn | Status::Expired);
            let stamp = q.ack_at.unwrap_or(q.asked_at);
            if terminal && now - stamp > RETENTION_MS {
                pruned.push(q.clone());
                false
            } else {
                true
            }
        });
        pruned
    }
}

/// Normalise question text for dedup: trim, lowercase, collapse whitespace.
fn normalize(s: &str) -> String {
    s.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase()
}

/// Redact secret-shaped tokens (`xoxb-`, `AKIA…`, `nk1…`, `nkc1_…`) from text
/// before it is stored, served or posted (§9.6.1). No regex dep: token-wise,
/// preserving whitespace.
pub fn redact(s: &str) -> String {
    s.split_inclusive(char::is_whitespace)
        .map(|piece| {
            let trimmed = piece.trim_end_matches(char::is_whitespace);
            let ws = &piece[trimmed.len()..];
            if is_secret_shaped(trimmed) {
                format!("[REDACTED]{ws}")
            } else {
                piece.to_string()
            }
        })
        .collect()
}

fn is_secret_shaped(t: &str) -> bool {
    const PREFIXES: [&str; 6] = ["xoxb-", "xoxp-", "xoxa-", "AKIA", "nkc1_", "nk1"];
    PREFIXES
        .iter()
        .any(|p| t.len() > p.len() && t.starts_with(p))
}

/// The keystroke oracle for a **terminal** answer (§9.6.1): the broker accepts
/// `answer_question` only when a human was at the XO pane within the last 10
/// minutes (`user_active`, or a `last_term_to_server` frame that recent), so a
/// prompt suggestion or a hallucinated "the operator said GO" can never close a
/// question. A `high`-severity answer additionally requires `quoted_operator_text`
/// to be present verbatim in the pane's text ring. Pure so it is directly testable.
pub const TERMINAL_ANSWER_WINDOW_MS: i64 = 10 * 60 * 1000;

pub fn terminal_answer_ok(
    now_ms: i64,
    last_term_to_server_ms: i64,
    user_active: bool,
    severity: Severity,
    quoted_operator_text: Option<&str>,
    pane_text: &str,
) -> Result<(), String> {
    let human_recent =
        user_active || (now_ms - last_term_to_server_ms) <= TERMINAL_ANSWER_WINDOW_MS;
    if !human_recent {
        return Err("no-human-keystroke".to_string());
    }
    if severity == Severity::High {
        match quoted_operator_text {
            Some(q) if !q.trim().is_empty() && pane_text.contains(q) => {}
            _ => return Err("high-severity-needs-quoted-operator-text".to_string()),
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ask(store: &mut QuestionStore, text: &str, now: i64) -> Result<String, String> {
        store.ask("iid", "DALLAS", text, Severity::Routine, "", vec![], now)
    }

    #[test]
    fn ask_mints_fq_id_and_dedups() {
        let mut s = QuestionStore::default();
        let id1 = ask(&mut s, "Merge #6931 before or after?", 1000).unwrap();
        assert_eq!(id1, "DALLAS-q1", "fully-qualified id");
        // Same normalised text while open -> same id, no new record.
        let id2 = ask(&mut s, "  merge   #6931 BEFORE or after?  ", 1001).unwrap();
        assert_eq!(id2, "DALLAS-q1", "dedup by normalised text");
        assert_eq!(s.questions.len(), 1);
        // A different question mints q2.
        let id3 = ask(&mut s, "Split the PR?", 1002).unwrap();
        assert_eq!(id3, "DALLAS-q2");
    }

    #[test]
    fn ask_stores_context_and_recommended_options_in_the_wire_json() {
        // The PRODUCER half of the rich-QUESTIONS UX: a real ask() with a context paragraph +
        // preferred-first options must SERIALIZE them into the `nostromo.question/1` JSON the
        // bridge fanout embeds verbatim and the console renders — the exact end-to-end gap
        // (#308 shipped only the renderer). Asserts the REAL serialized output, not a hand-
        // crafted JSON.
        let ctx = "The cert run rotates the console TLS identity (~2 min restart). #6931 \
                   changes the served asset path — landing it mid-rotation risks a stale \
                   asset cache.";
        let options: Vec<QuestionOption> = serde_json::from_str(
            r#"[{"key":1,"label":"After the cert run","description":"Safest — no churn.","recommended":true},
                {"key":2,"label":"Before","effect":"Ships sooner, riskier."}]"#,
        )
        .expect("options_json parses (recommended + description alias)");
        let mut s = QuestionStore::default();
        let id = s
            .ask("iid", "RIPLEY", "Merge #6931 before or after the cert run?", Severity::High, ctx, options, 1000)
            .expect("ask");
        let q = s.questions.iter().find(|q| q.id == id).unwrap();
        // Serialize exactly as the fanout does (question_envelope embeds this Value verbatim).
        let v = serde_json::to_value(q).unwrap();
        assert_eq!(v["context"], ctx, "the context paragraph is in the wire JSON");
        assert!(!v["context"].as_str().unwrap().is_empty());
        assert_eq!(v["options"][0]["label"], "After the cert run");
        assert_eq!(v["options"][0]["effect"], "Safest — no churn.", "description alias landed in effect");
        assert_eq!(v["options"][0]["recommended"], true, "the preferred option is flagged");
        assert_eq!(v["options"][1]["recommended"], false);
    }

    #[test]
    fn a_question_asked_with_no_context_serializes_empty_context() {
        // BACKWARD-COMPAT: a legacy ask() with no context → empty string (console omits it).
        let mut s = QuestionStore::default();
        let id = ask(&mut s, "Merge #6931 before or after?", 1000).unwrap();
        let q = s.questions.iter().find(|q| q.id == id).unwrap();
        let v = serde_json::to_value(q).unwrap();
        assert_eq!(v["context"], "", "no context → empty, not absent");
    }

    #[test]
    fn callsign_required() {
        let mut s = QuestionStore::default();
        assert_eq!(
            s.ask("iid", "  ", "anything", Severity::Routine, "", vec![], 1),
            Err("callsign-required".to_string())
        );
    }

    #[test]
    fn open_cap_and_rate_cap() {
        let mut s = QuestionStore::default();
        // Rate cap: 6 asks in the window, the 7th is refused.
        let mut ok = 0;
        for i in 0..ASK_MAX_PER_WINDOW {
            assert!(ask(&mut s, &format!("q number {i}"), 1000 + i as i64).is_ok());
            ok += 1;
        }
        assert_eq!(ok, ASK_MAX_PER_WINDOW);
        let refused = ask(&mut s, "one too many", 1000 + ASK_MAX_PER_WINDOW as i64);
        assert!(refused.unwrap_err().contains("rate-limited"));
        // After the window advances, asking works again.
        assert!(ask(&mut s, "after the window", 1000 + ASK_WINDOW_MS + 1).is_ok());
    }

    #[test]
    fn answer_ack_withdraw_precedence() {
        let mut s = QuestionStore::default();
        let id = ask(&mut s, "GO for run 11?", 1).unwrap();
        // Answer once.
        assert!(s.answer(&id, "after the cert run", None, "slack:U_OP", 2).is_ok());
        // A second answer is refused.
        assert_eq!(s.answer(&id, "again", None, "console:mac", 3), Err("already-answered".to_string()));
        // Withdraw is refused on an answered record (must ack first).
        assert_eq!(s.withdraw(&id), Err("answered-ack-first".to_string()));
        // Ack succeeds; the record leaves answered_unacked.
        assert!(s.ack(&id, 4).is_ok());
        assert!(s.answered_unacked().is_empty());
        assert_eq!(s.get(&id).unwrap().status, Status::Acked);
    }

    #[test]
    fn withdraw_then_answer_refused() {
        let mut s = QuestionStore::default();
        let id = ask(&mut s, "self-resolved?", 1).unwrap();
        assert!(s.withdraw(&id).is_ok());
        assert_eq!(s.answer(&id, "late", None, "slack:U_OP", 2), Err("xo-resolved".to_string()));
    }

    #[test]
    fn since_delta_sees_state_changes() {
        let mut s = QuestionStore::default();
        let id = ask(&mut s, "q", 1).unwrap();
        let after_create = s.get(&id).unwrap().seq;
        // No change since its own seq.
        assert!(s.since(after_create).is_empty());
        // Answering bumps the seq so the delta poll sees it again.
        s.answer(&id, "yes", None, "slack:U_OP", 2).unwrap();
        assert_eq!(s.since(after_create).len(), 1, "answer is a delta");
    }

    #[test]
    fn flag_candidate_recorded_and_deduped() {
        let mut s = QuestionStore::default();
        let id = ask(&mut s, "q", 1).unwrap();
        s.record_flag_candidate(&id, "BFLAG", "nf1|verb=ask.answer", "111.1").unwrap();
        s.record_flag_candidate(&id, "BFLAG", "nf1|verb=ask.answer", "111.1").unwrap(); // dedup
        assert_eq!(s.get(&id).unwrap().flag_candidates.len(), 1);
        // A flag candidate is NOT an answer — the question stays open.
        assert_eq!(s.get(&id).unwrap().status, Status::Open);
    }

    #[test]
    fn redaction_removes_secret_shapes_keeps_rest() {
        let service_sample = format!("{}-{}", "xoxb", "123-example-only");
        let cloud_sample = format!("{}{}", "AKIA", "X".repeat(16));
        let r = redact(&format!("token {service_sample} and {cloud_sample} and nk1-ys9qqq-qvytvk done"));
        assert!(!r.contains(service_sample.as_str()), "slack token redacted: {r}");
        assert!(!r.contains(cloud_sample.as_str()), "aws key redacted: {r}");
        assert!(!r.contains("nk1-ys9qqq"), "docking code redacted: {r}");
        assert!(r.contains("token") && r.contains("and") && r.contains("done"), "prose kept: {r}");
        // A bare "nk1" (no payload) is not redacted (avoids over-eager matches).
        assert_eq!(redact("nk1"), "nk1");
    }

    #[test]
    fn terminal_oracle_requires_recent_human_and_quote_for_high() {
        let now = 1_000_000;
        let recent = now - 60_000; // 1 min ago
        let stale = now - (TERMINAL_ANSWER_WINDOW_MS + 1);
        let mut checked = 0;

        // Routine: a recent term frame is enough.
        assert!(terminal_answer_ok(now, recent, false, Severity::Routine, None, "").is_ok());
        checked += 1;
        // Routine: user_active is enough even with a stale frame.
        assert!(terminal_answer_ok(now, stale, true, Severity::Routine, None, "").is_ok());
        checked += 1;
        // No human keystroke at all -> refused.
        assert_eq!(
            terminal_answer_ok(now, stale, false, Severity::Routine, None, ""),
            Err("no-human-keystroke".to_string())
        );
        checked += 1;
        // High severity needs quoted operator text present verbatim in the pane.
        assert_eq!(
            terminal_answer_ok(now, recent, true, Severity::High, None, "operator said GO run 11"),
            Err("high-severity-needs-quoted-operator-text".to_string())
        );
        checked += 1;
        assert_eq!(
            terminal_answer_ok(now, recent, true, Severity::High, Some("GO run 11"), "the operator said GO run 11 now"),
            Ok(())
        );
        checked += 1;
        // High severity with a quote NOT in the pane text -> refused.
        assert_eq!(
            terminal_answer_ok(now, recent, true, Severity::High, Some("GO run 99"), "operator said GO run 11"),
            Err("high-severity-needs-quoted-operator-text".to_string())
        );
        checked += 1;

        assert_eq!(checked, 6, "non-vacuity: every oracle branch exercised");
    }
}
