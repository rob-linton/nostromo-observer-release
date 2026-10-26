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
/// How many un-mintable questions the spool holds. Bounded so a broker stuck without a
/// callsign for a week cannot grow questions.json without limit — but an overflow is
/// COUNTED (`pending_overflow`), never silently discarded, because silence is the defect
/// this whole mechanism exists to remove.
pub const MAX_PENDING: usize = 50;
/// How long a spooled question may wait to mint before it EXPIRES unsent (24 h; override
/// with `NOSTROMO_PENDING_ASK_MAX_AGE_SECS`). Without it a per-login ship held 4 decided
/// questions from closed plans for up to 7 days (2026-10-06..10-11), every one of them
/// ready to post the moment a callsign was set. A question that old is history, not a
/// blocker: the ship has asked again, or decided, through another path by then.
pub const PENDING_MAX_AGE_MS: i64 = 24 * 60 * 60 * 1000;
pub const PENDING_MAX_AGE_ENV: &str = "NOSTROMO_PENDING_ASK_MAX_AGE_SECS";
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
    /// The option's NUMBER — 1, 2, 3 … — not a name. The console renders it as the
    /// keystroke the operator presses, and [`Answer::option_key`] echoes the same `u8`
    /// back, so the type is load-bearing on both halves of the wire.
    ///
    /// Accepts a numeric STRING too (`"1"`), because `options_json` is hand-written JSON
    /// and quoting a number there is a natural slip. A non-numeric key like `"go"` is
    /// still refused — there is nothing to map it to — but now with a message that says
    /// what the field is instead of a raw serde type error. (2026-09-07: `"key":"go"`
    /// failed with `invalid type: string "go", expected u8`, and the tool description
    /// documented the field only as `{key,label,…}`, which reads as a string key. That
    /// cost a round trip.)
    #[serde(deserialize_with = "de_option_key")]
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

/// `key` is a number on the wire. Accept `1` and `"1"`; refuse `"go"` by name.
fn de_option_key<'de, D>(d: D) -> Result<u8, D::Error>
where
    D: serde::Deserializer<'de>,
{
    use serde::de::Error as _;
    match serde_json::Value::deserialize(d)? {
        serde_json::Value::Number(n) => n
            .as_u64()
            .filter(|v| *v <= u8::MAX as u64)
            .map(|v| v as u8)
            .ok_or_else(|| D::Error::custom("option `key` must be a whole number 0-255")),
        serde_json::Value::String(s) => s.trim().parse::<u8>().map_err(|_| {
            D::Error::custom(format!(
                "option `key` must be the option's NUMBER (1, 2, 3 …), not a name — got {s:?}. \
                 The operator presses this digit in the console and it comes back as `option_key`."
            ))
        }),
        other => Err(D::Error::custom(format!(
            "option `key` must be a number (1, 2, 3 …), got {other}"
        ))),
    }
}

/// A question the ship COULD NOT MINT, held so it is delayed rather than deleted.
///
/// The incident this exists for (2026-09-07): two `ask_operator` calls returned
/// `{"ok":false,"error":"callsign-required"}` because the broker started before
/// `NOSTROMO_CALLSIGN` was in `.env`. Both questions then ceased to exist — no artifact,
/// no retry, no alarm. The consumer-side protections all guard questions that reached the
/// inbox; this guards the ones that never got in.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct PendingAsk {
    /// Stable handle (`spool-<n>`) returned by `ask_operator` and listed in `pending_asks`,
    /// so `withdraw_question` can clear a question that never got a minted id. Empty only
    /// in a file written before ids existed; `load` assigns one.
    #[serde(default)]
    pub id: String,
    pub question: String,
    pub severity: Severity,
    #[serde(default)]
    pub context: String,
    #[serde(default)]
    pub options: Vec<QuestionOption>,
    /// When the ship FIRST tried to ask. The operator-facing number: a question that has
    /// been undeliverable for an hour is a different fact from one that just failed.
    pub first_attempt_ms: i64,
    pub last_attempt_ms: i64,
    pub attempts: u32,
    /// Verbatim reason from the last attempt, so the finding names the actual fault.
    pub last_error: String,
}

/// What `ask_durable` did. Three outcomes, kept apart on purpose: an error string alone
/// cannot distinguish "your question is safe and will retry" from "your question is gone".
#[derive(Debug, Clone, PartialEq)]
pub enum AskOutcome {
    /// Minted. The id is live in the inbox.
    Minted(String),
    /// Could not mint for a reason that may clear (no callsign yet, rate cap, open cap).
    /// The question is on disk and the next poll re-attempts it. `id` is the spool handle
    /// `withdraw_question` takes; `None` only when the spool was full (counted, not held).
    Spooled {
        reason: String,
        pending: usize,
        id: Option<String>,
    },
    /// Could not mint for a reason retrying will never fix (too long). Not spooled —
    /// but still reported, because a rejection the caller ignores is a lost question too.
    Rejected { reason: String },
}

/// Is this failure worth holding the question for? `callsign-required` is the canonical
/// yes: it is a deployment fault the operator fixes, and the question is still valid.
fn is_retriable(reason: &str) -> bool {
    reason == "callsign-required"
        || reason.starts_with("rate-limited")
        || reason.starts_with("open-cap")
}

/// The spool's max age from `NOSTROMO_PENDING_ASK_MAX_AGE_SECS`, else [`PENDING_MAX_AGE_MS`].
pub fn pending_max_age_ms() -> i64 {
    pending_max_age_from(std::env::var(PENDING_MAX_AGE_ENV).ok().as_deref())
}

/// A missing, unparsable or non-positive value falls back to the default.
fn pending_max_age_from(secs: Option<&str>) -> i64 {
    secs.and_then(|s| s.trim().parse::<i64>().ok())
        .filter(|s| *s > 0)
        .map(|s| s.saturating_mul(1000))
        .unwrap_or(PENDING_MAX_AGE_MS)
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
    /// Questions this ship tried to ask and could not mint. Rides the same atomic save as
    /// the inbox itself, so a broker restart cannot lose them. `#[serde(default)]` so a
    /// questions.json written before this existed still loads.
    #[serde(default)]
    pub pending: Vec<PendingAsk>,
    /// How many spooled questions were dropped because the spool was full. Non-zero is a
    /// severity-0 fact: the ship has been unable to ask for long enough to overflow.
    #[serde(default)]
    pub pending_overflow: u64,
    /// Highest spool handle ever issued (`spool-<n>`), so a handle is never reused.
    #[serde(default)]
    pub pending_counter: u64,
    /// How many spooled questions expired unsent (older than the max age).
    #[serde(default)]
    pub pending_expired: u64,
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
        let mut store: Self = match std::fs::read_to_string(&path) {
            Ok(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("questions.json unreadable ({e}); starting empty");
                Self::default()
            }),
            Err(_) => Self::default(),
        };
        // A file written before spool ids existed: give each held question its handle.
        store.assign_pending_ids();
        store
    }

    fn next_pending_id(&mut self) -> String {
        self.pending_counter += 1;
        format!("spool-{}", self.pending_counter)
    }

    /// Give every held question without a handle one.
    pub fn assign_pending_ids(&mut self) {
        for i in 0..self.pending.len() {
            if self.pending[i].id.is_empty() {
                self.pending[i].id = self.next_pending_id();
            }
        }
    }

    /// Drop every held question older than `max_age_ms` (from its first attempt), COUNTED
    /// in `pending_expired` and logged once here. An expired question is never sent.
    pub fn expire_pending(&mut self, now: i64, max_age_ms: i64) -> Vec<PendingAsk> {
        let (expired, kept): (Vec<PendingAsk>, Vec<PendingAsk>) = std::mem::take(&mut self.pending)
            .into_iter()
            .partition(|p| now - p.first_attempt_ms >= max_age_ms);
        self.pending = kept;
        for p in &expired {
            self.pending_expired += 1;
            tracing::warn!(
                id = %p.id,
                age_ms = now - p.first_attempt_ms,
                attempts = p.attempts,
                last_error = %p.last_error,
                question = %p.question.chars().take(80).collect::<String>(),
                "spooled question EXPIRED unsent — older than the max age; it will never be posted"
            );
        }
        expired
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

    /// Ask, and if it cannot be minted RIGHT NOW, hold it.
    ///
    /// This is the entry point every caller should use. `ask` returns a bare `Err(String)`,
    /// and a caller that merely surfaces that string has deleted the question — which is
    /// exactly what happened on 2026-09-07.
    #[allow(clippy::too_many_arguments)]
    pub fn ask_durable(
        &mut self,
        instance_id: &str,
        callsign: &str,
        question: &str,
        severity: Severity,
        context: &str,
        options: Vec<QuestionOption>,
        now: i64,
    ) -> AskOutcome {
        match self.ask(
            instance_id,
            callsign,
            question,
            severity,
            context,
            options.clone(),
            now,
        ) {
            Ok(id) => AskOutcome::Minted(id),
            Err(reason) if is_retriable(&reason) => {
                self.assign_pending_ids();
                let norm = normalize(&redact(question));
                // Same dedup rule as the inbox: a parked XO re-asking every tick must not
                // fill the spool any more than it may fill the question list.
                if let Some(p) = self
                    .pending
                    .iter_mut()
                    .find(|p| normalize(&p.question) == norm)
                {
                    p.attempts += 1;
                    p.last_attempt_ms = now;
                    p.last_error = reason.clone();
                    let id = Some(p.id.clone());
                    let pending = self.pending.len();
                    return AskOutcome::Spooled {
                        reason,
                        pending,
                        id,
                    };
                }
                if self.pending.len() >= MAX_PENDING {
                    self.pending_overflow += 1;
                    let pending = self.pending.len();
                    return AskOutcome::Spooled {
                        reason,
                        pending,
                        id: None,
                    };
                }
                let id = self.next_pending_id();
                self.pending.push(PendingAsk {
                    id: id.clone(),
                    question: redact(question),
                    severity,
                    context: redact(context),
                    options,
                    first_attempt_ms: now,
                    last_attempt_ms: now,
                    attempts: 1,
                    last_error: reason.clone(),
                });
                let pending = self.pending.len();
                AskOutcome::Spooled {
                    reason,
                    pending,
                    id: Some(id),
                }
            }
            Err(reason) => AskOutcome::Rejected { reason },
        }
    }

    /// Re-attempt every held question. Called on the broker's 20 s inbox cycle, so a fault
    /// that clears turns into a real question without anyone remembering to retry.
    /// Expires (never sends) any held question older than [`pending_max_age_ms`] first.
    /// Returns the ids that minted.
    pub fn drain_pending(&mut self, instance_id: &str, callsign: &str, now: i64) -> Vec<String> {
        self.assign_pending_ids();
        self.expire_pending(now, pending_max_age_ms());
        if self.pending.is_empty() {
            return Vec::new();
        }
        let mut minted = Vec::new();
        let held = std::mem::take(&mut self.pending);
        for mut p in held {
            match self.ask(
                instance_id,
                callsign,
                &p.question,
                p.severity,
                &p.context,
                p.options.clone(),
                now,
            ) {
                Ok(id) => minted.push(id),
                Err(reason) if is_retriable(&reason) => {
                    p.attempts += 1;
                    p.last_attempt_ms = now;
                    p.last_error = reason;
                    self.pending.push(p);
                }
                // A held question that has become permanently unmintable is dropped from
                // the spool but COUNTED, so it cannot leave silently.
                Err(_) => self.pending_overflow += 1,
            }
        }
        minted
    }

    /// The operator-facing view of the spool: what could not be asked, for how long, and
    /// why. Empty when nothing is held, so a consumer can treat non-empty as the finding
    /// without interpreting anything.
    pub fn pending_report(&self, now: i64) -> Vec<serde_json::Value> {
        let max_age = pending_max_age_ms();
        self.pending
            .iter()
            .map(|p| {
                serde_json::json!({
                    "id": p.id,
                    "expires_in_ms": (max_age - (now - p.first_attempt_ms)).max(0),
                    "question": p.question,
                    "severity": p.severity,
                    "context": p.context,
                    "attempts": p.attempts,
                    "undelivered_for_ms": (now - p.first_attempt_ms).max(0),
                    "last_error": p.last_error,
                })
            })
            .collect()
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
    /// refuses a withdraw — the XO must ack it. A spooled question's handle
    /// (`spool-<n>`) is accepted too: it leaves the spool and is never sent.
    pub fn withdraw(&mut self, id: &str) -> Result<(), String> {
        if let Some(i) = self
            .pending
            .iter()
            .position(|p| !p.id.is_empty() && p.id == id)
        {
            let p = self.pending.remove(i);
            tracing::info!(
                id,
                attempts = p.attempts,
                "spooled question withdrawn — it will never be posted"
            );
            return Ok(());
        }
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

    // ---- the PRODUCER half: a question that cannot be minted must not evaporate -------
    //
    // Measured incident, 2026-09-07: `ask_operator` was called twice and both returned
    // {"ok":false,"error":"callsign-required"} — the broker had started before
    // NOSTROMO_CALLSIGN was in .env. The two questions then CEASED TO EXIST: no artifact,
    // no retry, no queue, no alarm. Two high-severity blockers would have evaporated
    // silently if the orchestrator had not happened to read the error string.
    //
    // Every consumer-side protection shipped so far guards questions that made it INTO the
    // inbox. Nothing guarded a question that never got in.

    #[test]
    fn a_question_that_cannot_be_minted_is_SPOOLED_not_lost() {
        let mut s = QuestionStore::default();
        // No callsign — the exact incident.
        let r = s.ask_durable(
            "iid",
            "",
            "the cert run needs a decision",
            Severity::High,
            "ctx",
            vec![],
            1000,
        );
        assert!(
            matches!(r, AskOutcome::Spooled { .. }),
            "a mint failure must SPOOL, got {r:?}"
        );
        assert_eq!(
            s.pending.len(),
            1,
            "the question is on disk-backed state, not gone"
        );
        let p = &s.pending[0];
        assert_eq!(p.question, "the cert run needs a decision", "verbatim");
        assert_eq!(p.severity, Severity::High, "severity survives");
        assert_eq!(
            p.context, "ctx",
            "context survives — it is what lets the operator decide"
        );
        assert_eq!(p.last_error, "callsign-required");
        assert_eq!(p.attempts, 1);
    }

    #[test]
    fn a_spooled_question_is_re_attempted_and_mints_once_the_fault_clears() {
        let mut s = QuestionStore::default();
        s.ask_durable(
            "iid",
            "",
            "merge #6931 before or after the cert run?",
            Severity::High,
            "",
            vec![],
            1000,
        );
        assert_eq!(s.pending.len(), 1);
        // The callsign arrives (the operator restarted the broker with .env fixed).
        let minted = s.drain_pending("iid", "DALLAS", 2000);
        assert_eq!(
            minted.len(),
            1,
            "the spooled question mints on the next attempt"
        );
        assert!(
            minted[0].starts_with("DALLAS-q"),
            "and gets a real fleet id: {}",
            minted[0]
        );
        assert!(s.pending.is_empty(), "and leaves the spool");
        assert_eq!(s.questions.len(), 1, "it is now a real open question");
        assert_eq!(
            s.questions[0].question,
            "merge #6931 before or after the cert run?"
        );
    }

    #[test]
    fn a_still_broken_mint_keeps_the_question_and_counts_the_attempt() {
        let mut s = QuestionStore::default();
        s.ask_durable("iid", "", "q", Severity::Routine, "", vec![], 1000);
        let minted = s.drain_pending("iid", "", 2000); // still no callsign
        assert!(minted.is_empty());
        assert_eq!(
            s.pending.len(),
            1,
            "still held — a retriable failure delays, never deletes"
        );
        assert_eq!(
            s.pending[0].attempts, 2,
            "and the attempt is counted so the age is visible"
        );
    }

    #[test]
    fn re_asking_a_spooled_question_does_not_duplicate_it() {
        // A parked XO re-asking every tick must not fill the spool, exactly as it must not
        // fill the inbox — the dedup rule that already governs `ask`.
        let mut s = QuestionStore::default();
        for i in 0..5 {
            s.ask_durable(
                "iid",
                "",
                "same question",
                Severity::Routine,
                "",
                vec![],
                1000 + i,
            );
        }
        assert_eq!(s.pending.len(), 1, "one entry, five attempts");
        assert_eq!(s.pending[0].attempts, 5);
    }

    #[test]
    fn a_permanently_unmintable_question_is_NOT_spooled_forever() {
        // Retrying a 5KB question never helps. It must still be LOUD, but it must not sit
        // in the spool for ever pretending it is about to succeed.
        let mut s = QuestionStore::default();
        let huge = "x".repeat(MAX_QUESTION_BYTES + 1);
        let r = s.ask_durable("iid", "DALLAS", &huge, Severity::Routine, "", vec![], 1000);
        assert!(
            matches!(r, AskOutcome::Rejected { .. }),
            "a permanent failure is rejected, got {r:?}"
        );
        assert!(
            s.pending.is_empty(),
            "and not spooled — retrying it is not a plan"
        );
    }

    #[test]
    fn the_spool_is_bounded_and_says_so_rather_than_dropping_silently() {
        let mut s = QuestionStore::default();
        for i in 0..(MAX_PENDING + 3) {
            s.ask_durable(
                "iid",
                "",
                &format!("question {i}"),
                Severity::Routine,
                "",
                vec![],
                1000 + i as i64,
            );
        }
        assert_eq!(s.pending.len(), MAX_PENDING, "bounded");
        assert!(
            s.pending_overflow >= 3,
            "and the overflow is COUNTED, not silently discarded"
        );
    }

    #[test]
    fn the_spool_survives_a_round_trip_through_the_persisted_file() {
        // The whole point is durability. If it does not serialise, it is a variable.
        let mut s = QuestionStore::default();
        s.ask_durable("iid", "", "survive me", Severity::High, "why", vec![], 1000);
        let json = serde_json::to_string(&s).unwrap();
        let back: QuestionStore = serde_json::from_str(&json).unwrap();
        assert_eq!(back.pending.len(), 1);
        assert_eq!(back.pending[0].question, "survive me");
        assert_eq!(back.pending[0].severity, Severity::High);
        // …and an OLD questions.json with no `pending` key still loads.
        let old: QuestionStore =
            serde_json::from_str(r#"{"questions":[],"seq":0,"counter":0}"#).unwrap();
        assert!(old.pending.is_empty());
    }

    // ---- durability through the REAL persisted file --------------------------------
    //
    // The step that decides whether any of this is real: a spool that only lives in memory
    // would have lost the two 2026-09-07 questions all over again on the next broker start.
    // `NOSTROMO_REVIEW_OBSERVER_TERM_DIR` is process-global, so these serialise on one lock.
    static ENV_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    fn with_term_dir<T>(f: impl FnOnce(&std::path::Path) -> T) -> T {
        let _g = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let dir = tempfile::tempdir().expect("tempdir");
        let prev = std::env::var("NOSTROMO_REVIEW_OBSERVER_TERM_DIR").ok();
        std::env::set_var("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", dir.path());
        let out = f(dir.path());
        match prev {
            Some(p) => std::env::set_var("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", p),
            None => std::env::remove_var("NOSTROMO_REVIEW_OBSERVER_TERM_DIR"),
        }
        out
    }

    #[test]
    fn the_incident_reproduced_a_held_question_survives_a_broker_restart() {
        with_term_dir(|dir| {
            // 1. THE INCIDENT: no callsign, and a high-severity question is asked.
            let mut store = QuestionStore::load();
            let out = store.ask_durable(
                "iid",
                "", // NOSTROMO_CALLSIGN was not in .env when the broker started
                "Merge #6931 before or after the cert run?",
                Severity::High,
                "The cert run needs the label regex; #6931 changes it.",
                vec![],
                1_000,
            );
            match &out {
                AskOutcome::Spooled {
                    reason, pending, ..
                } => {
                    assert_eq!(reason, "callsign-required", "the real fault, named");
                    assert_eq!(*pending, 1);
                }
                other => panic!("a mint failure must SPOOL, got {other:?}"),
            }
            store.save().expect("save");

            // Genuinely on disk, not in a variable.
            let path = dir.join("questions.json");
            assert!(
                path.exists(),
                "questions.json must exist — this IS the durability claim"
            );
            let raw = std::fs::read_to_string(&path).expect("read");
            assert!(raw.contains("Merge #6931 before or after the cert run?"));

            // 2. THE BROKER RESTARTS. An in-memory queue loses the question exactly here.
            let mut after = QuestionStore::load();
            assert_eq!(
                after.pending.len(),
                1,
                "the held question survived the restart"
            );
            assert_eq!(after.pending[0].severity, Severity::High);
            assert_eq!(
                after.pending[0].context, "The cert run needs the label regex; #6931 changes it.",
                "and its context — without it the operator cannot decide"
            );

            // 3. The operator fixes .env; the next poll re-attempts it unprompted.
            let minted = after.drain_pending("iid", "DALLAS", 2_000);
            assert_eq!(minted.len(), 1, "it mints itself once the fault clears");
            assert!(
                minted[0].starts_with("DALLAS-q"),
                "with a real fleet id: {}",
                minted[0]
            );
            assert!(after.pending.is_empty());
            after.save().expect("save");

            // 4. And it is a real, answerable question after another restart.
            let final_store = QuestionStore::load();
            assert_eq!(
                final_store.open_ids().len(),
                1,
                "one open question the operator can answer"
            );
        });
    }

    #[test]
    fn the_spool_is_loud_the_moment_it_is_non_empty() {
        let mut store = QuestionStore::default();
        assert!(
            store.pending_report(5_000).is_empty(),
            "nothing held → nothing reported, so a consumer can treat non-empty as the finding"
        );
        store.ask_durable(
            "iid",
            "",
            "a blocker nobody can see yet",
            Severity::High,
            "",
            vec![],
            1_000,
        );
        let report = store.pending_report(5_000);
        assert_eq!(report.len(), 1);
        assert_eq!(report[0]["question"], "a blocker nobody can see yet");
        assert_eq!(
            report[0]["last_error"], "callsign-required",
            "the finding names the actual fault"
        );
        assert_eq!(
            report[0]["undelivered_for_ms"], 4_000,
            "and HOW LONG — a question stuck for an hour is a different fact from one that just failed"
        );
    }

    #[test]
    fn a_question_that_mints_normally_is_untouched_by_any_of_this() {
        // The control. Without it every assertion above could pass on a broker that spools
        // everything and mints nothing at all.
        let mut store = QuestionStore::default();
        match store.ask_durable(
            "iid",
            "RIPLEY",
            "ordinary question",
            Severity::Routine,
            "",
            vec![],
            1_000,
        ) {
            AskOutcome::Minted(id) => assert!(id.starts_with("RIPLEY-q"), "{id}"),
            other => panic!("a healthy ask must mint, got {other:?}"),
        }
        assert!(store.pending.is_empty(), "nothing spooled");
        assert!(
            store.pending_report(2_000).is_empty(),
            "and nothing reported"
        );
    }

    // ---- stale spooled asks (backlog spooled-asks-never-expire, 2026-10-06..10-11) ------
    //
    // Measured: a per-login ship (no callsign) held 4 decided legacy questions from closed
    // plans as pending_asks for up to 7 days (attempts 33125, undelivered_for_ms 638325861),
    // with a WARN every 20 s, no id withdraw_question could take, and every one of them
    // would have minted the moment a callsign was set.

    const DAY_MS: i64 = 24 * 60 * 60 * 1000;

    #[test]
    fn a_spooled_ask_older_than_the_max_age_never_mints() {
        let mut s = QuestionStore::default();
        s.ask_durable(
            "iid",
            "",
            "decided legacy question",
            Severity::High,
            "",
            vec![],
            1_000,
        );
        // Seven days later a callsign appears. The question is from a closed plan.
        let minted = s.drain_pending("iid", "DALLAS", 1_000 + 7 * DAY_MS);
        assert!(
            minted.is_empty(),
            "a week-old spooled ask must not mint: {minted:?}"
        );
        assert!(s.questions.is_empty(), "nothing reached the inbox");
        assert!(
            s.pending.is_empty(),
            "and it left the spool rather than being held for ever"
        );
    }

    #[test]
    fn a_spooled_ask_carries_an_id_that_withdraw_clears() {
        let mut s = QuestionStore::default();
        s.ask_durable(
            "iid",
            "",
            "already decided in the terminal",
            Severity::Routine,
            "",
            vec![],
            1_000,
        );
        let report = s.pending_report(2_000);
        let id = report[0]["id"]
            .as_str()
            .expect("a spooled ask names an id in pending_asks")
            .to_string();
        s.withdraw(&id)
            .expect("withdraw accepts a spooled ask's id");
        assert!(s.pending.is_empty(), "the withdrawn ask left the spool");
        assert!(
            s.drain_pending("iid", "DALLAS", 3_000).is_empty(),
            "and never mints once a callsign is set"
        );
    }

    #[test]
    fn an_old_spool_entry_without_an_id_gets_one_on_load() {
        with_term_dir(|dir| {
            // The pre-id persisted shape, verbatim field names.
            std::fs::write(
                dir.join("questions.json"),
                r#"{"counter":0,"seq":0,"questions":[],"pending":[
                    {"question":"legacy one","severity":"high","first_attempt_ms":1000,
                     "last_attempt_ms":2000,"attempts":2,"last_error":"callsign-required"},
                    {"question":"legacy two","severity":"routine","first_attempt_ms":1000,
                     "last_attempt_ms":2000,"attempts":2,"last_error":"callsign-required"}]}"#,
            )
            .unwrap();
            let s = QuestionStore::load();
            assert_eq!(s.pending.len(), 2, "the old file still loads");
            let a = serde_json::to_value(&s.pending[0]).unwrap()["id"].clone();
            let b = serde_json::to_value(&s.pending[1]).unwrap()["id"].clone();
            assert!(
                a.as_str().is_some_and(|x| !x.is_empty()),
                "assigned an id: {a}"
            );
            assert!(
                b.as_str().is_some_and(|x| !x.is_empty()),
                "assigned an id: {b}"
            );
            assert_ne!(a, b, "ids are distinct");
        });
    }

    #[test]
    fn ask_durable_returns_the_spool_id_and_a_re_ask_keeps_it() {
        let mut s = QuestionStore::default();
        let first = s.ask_durable(
            "iid",
            "",
            "same question",
            Severity::Routine,
            "",
            vec![],
            1_000,
        );
        let again = s.ask_durable(
            "iid",
            "",
            "  SAME   question ",
            Severity::Routine,
            "",
            vec![],
            2_000,
        );
        let other = s.ask_durable(
            "iid",
            "",
            "another question",
            Severity::Routine,
            "",
            vec![],
            3_000,
        );
        let id_of = |o: &AskOutcome| match o {
            AskOutcome::Spooled { id: Some(id), .. } => id.clone(),
            o => panic!("expected a spooled id, got {o:?}"),
        };
        assert_eq!(
            id_of(&first),
            s.pending[0].id,
            "the caller gets the handle withdraw takes"
        );
        assert_eq!(
            id_of(&first),
            id_of(&again),
            "a re-ask is the same spooled question"
        );
        assert_ne!(id_of(&first), id_of(&other));
        // An id that is neither spooled nor minted is still refused.
        assert_eq!(s.withdraw("spool-999"), Err("unknown-question".to_string()));
    }

    #[test]
    fn expiry_is_bounded_by_first_attempt_and_counted() {
        let mut s = QuestionStore::default();
        s.ask_durable("iid", "", "old", Severity::Routine, "", vec![], 0);
        s.ask_durable("iid", "", "new", Severity::Routine, "", vec![], DAY_MS / 2);
        // A re-ask does not refresh the age: the clock runs from the FIRST attempt.
        s.ask_durable("iid", "", "old", Severity::Routine, "", vec![], DAY_MS - 1);
        assert!(
            s.expire_pending(DAY_MS - 1, DAY_MS).is_empty(),
            "1 ms short: kept"
        );
        let gone = s.expire_pending(DAY_MS, DAY_MS);
        assert_eq!(gone.len(), 1);
        assert_eq!(gone[0].question, "old");
        assert_eq!(s.pending.len(), 1, "the younger question is still held");
        assert_eq!(s.pending_expired, 1, "expiry is counted, not silent");
        // While held, the report says when it will expire.
        assert_eq!(s.pending_report(DAY_MS)[0]["expires_in_ms"], DAY_MS / 2);
    }

    #[test]
    fn max_age_env_value_parses_or_falls_back() {
        assert_eq!(pending_max_age_from(None), PENDING_MAX_AGE_MS);
        assert_eq!(pending_max_age_from(Some("3600")), 3_600_000);
        assert_eq!(pending_max_age_from(Some(" 60 ")), 60_000);
        assert_eq!(pending_max_age_from(Some("0")), PENDING_MAX_AGE_MS);
        assert_eq!(pending_max_age_from(Some("-5")), PENDING_MAX_AGE_MS);
        assert_eq!(pending_max_age_from(Some("a day")), PENDING_MAX_AGE_MS);
    }

    #[test]
    fn option_key_is_a_number_and_says_so_when_it_is_not() {
        // 2026-09-07: `"key":"go"` failed with `invalid type: string "go", expected u8`,
        // and the tool description documented the field only as `{key,label,…}` — which
        // reads as a string key. The wire is u8 (Answer::option_key echoes it back), so the
        // fix is the description plus a message that names the field's meaning.
        let v: Vec<QuestionOption> =
            serde_json::from_str(r#"[{"key":1,"label":"before"}]"#).unwrap();
        assert_eq!(v[0].key, 1, "a number is the wire form");
        let v: Vec<QuestionOption> =
            serde_json::from_str(r#"[{"key":"2","label":"after"}]"#).unwrap();
        assert_eq!(
            v[0].key, 2,
            "a numeric string is accepted — quoting a number is a natural slip"
        );
        let e = serde_json::from_str::<Vec<QuestionOption>>(r#"[{"key":"go","label":"x"}]"#)
            .unwrap_err()
            .to_string();
        assert!(
            e.contains("NUMBER"),
            "the refusal names what the field is: {e}"
        );
        assert!(
            !e.contains("expected u8"),
            "and not a raw serde type error: {e}"
        );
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
