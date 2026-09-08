//! The Fleet Inbox model (§9.6.1) — S5.5 read half. Ingests the frozen flag-wire
//! `question{event}` deltas across every docked ship and holds the live question
//! set the QUESTIONS screen renders and the digest (S5.6) summarises.
//!
//! The `Question` type mirrors the broker's `nostromo.question/1` (verified against
//! `broker/src/questions.rs` on main), decoded tolerantly so a newer ship never
//! crashes an older console (§9.8 T5). The console holds the model; the browser
//! only renders it (`viewer/assets/questions.mjs`).

use std::collections::HashMap;

use serde::{Deserialize, Serialize};

use crate::inbox_store::StoredQuestion;

/// `nostromo.question/1` severity. `#[serde(other)]` guards forward-compat.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    High,
    Routine,
    #[serde(other)]
    Unknown,
}

/// Question lifecycle status (the broker's `Status`, plus a forward-compat guard).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    Open,
    Answered,
    Acked,
    Withdrawn,
    Expired,
    #[serde(other)]
    Unknown,
}

/// A choice the XO offered (`options[]`), preferred-first. The console renders each as a
/// radio: `label` + a one-line `effect` (what it does / its tradeoff), the `recommended`
/// one badged and sorted first (S6 QUESTIONS UX, AskUserQuestion-style).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct QuestionOption {
    pub key: u8,
    pub label: String,
    /// One-line description of the option. Accepts `description` on the wire too (the
    /// operator's field name for the same thing) — a poser may send either.
    #[serde(default, alias = "description")]
    pub effect: String,
    /// The preferred choice — the console badges it "recommended" and orders it first.
    #[serde(default)]
    pub recommended: bool,
}

/// The answer once given — provenance (`by`) is stamped by the broker, never a client.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Answer {
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub option_key: Option<u8>,
    /// `console:<label>` / `slack:<user>` / `terminal` / `flag:<bot_id>`.
    pub by: String,
    pub at: i64,
}

/// A `🚩` Flag-XO answer candidate (never an accepted answer — recorded only).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct FlagCandidate {
    pub bot_id: String,
    pub text: String,
    pub ts: String,
}

/// `nostromo.question/1`. Missing optional fields default so an older broker's
/// JSON still parses; unknown enum values fall to `Unknown`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Question {
    #[serde(default)]
    pub schema: String,
    /// Fully-qualified `<CALLSIGN>-q<n>` — never a bare `q17` (§9.6.1).
    pub id: String,
    #[serde(default)]
    pub instance_id: String,
    #[serde(default)]
    pub callsign: String,
    #[serde(default = "sev_routine")]
    pub severity: Severity,
    #[serde(default)]
    pub question: String,
    /// A full plain-English paragraph the console renders ABOVE the question — the situation,
    /// why it's asked, and what each choice implies — so the captain can decide without the
    /// terminal (S6 QUESTIONS UX). Empty on a legacy question → the console omits it.
    #[serde(default)]
    pub context: String,
    #[serde(default)]
    pub options: Vec<QuestionOption>,
    #[serde(default)]
    pub asked_at: i64,
    #[serde(default)]
    pub seq: u64,
    #[serde(default = "status_open")]
    pub status: Status,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answer: Option<Answer>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ack_at: Option<i64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub slack_ts: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ack_slack_ts: Option<String>,
    #[serde(default)]
    pub flag_candidates: Vec<FlagCandidate>,
}

fn sev_routine() -> Severity {
    Severity::Routine
}
fn status_open() -> Status {
    Status::Open
}

impl Question {
    /// A Flag-XO question to the Captain is held under ship `FLAG` (§9.6.1).
    pub fn is_flag(&self) -> bool {
        self.callsign.eq_ignore_ascii_case("FLAG")
    }
    /// Awaiting an answer — drives the `? N` badge.
    ///
    /// `Unknown` counts as open. It is a lifecycle state a NEWER ship has and this console
    /// version does not model, and the two ways to be wrong about it are not symmetric:
    /// showing a question that turns out to be resolved is noise the operator can dismiss,
    /// while hiding one that is genuinely waiting is exactly the failure OP-15 exists to
    /// remove. Before this, an unmodelled status made a question decode successfully and
    /// then vanish from the badge, the list, the card and the digest — present in memory,
    /// invisible everywhere.
    pub fn is_open(&self) -> bool {
        matches!(self.status, Status::Open | Status::Unknown)
    }
    /// Open or answered-but-not-yet-acked — the live QUESTIONS list. `Unknown` is included
    /// for the same fail-toward-visible reason as [`Self::is_open`].
    pub fn is_active(&self) -> bool {
        matches!(
            self.status,
            Status::Open | Status::Answered | Status::Unknown
        )
    }
}

/// The ship's OWN account of its inbox, carried on every roster frame by a bridge that
/// has the OP-15 ship-side change (#348). This is the authoritative answer to "how many
/// questions are pending on that ship" — the console's own set is only what it has
/// managed to RECEIVE, which is a different thing and was the whole incident.
///
/// `fresh` is the bridge's own judgement that its last successful broker poll is recent
/// enough to quote; `open` is `null` when the bridge has never polled successfully, so an
/// unknown is never dressed up as a zero. An older bridge omits the block entirely, and
/// the console falls back to what it has received.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ShipInbox {
    #[serde(default)]
    pub fresh: bool,
    /// How many questions are OPEN on the ship. `None` = the ship could not say.
    #[serde(default)]
    pub open: Option<u64>,
    /// The ids of those questions — lets the console name exactly which ones it is
    /// missing, rather than only knowing that a number disagrees.
    #[serde(default)]
    pub open_ids: Option<Vec<String>>,
    #[serde(default)]
    pub oldest_open_asked_at: Option<i64>,
    #[serde(default)]
    pub broker_served_at: Option<i64>,
    #[serde(default)]
    pub observed_at: Option<i64>,
    /// How long ago the ship last managed to read its own inbox.
    #[serde(default)]
    pub stale_for_ms: Option<i64>,
}

/// The flag-wire `question` delta event (`opened|answered|acked|withdrawn|expired`).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum QuestionEvent {
    Opened,
    Answered,
    Acked,
    Withdrawn,
    Expired,
}

impl QuestionEvent {
    /// Parse the wire `event` string; an unknown event is ignored (`None`).
    pub fn parse(s: &str) -> Option<QuestionEvent> {
        match s {
            "opened" => Some(QuestionEvent::Opened),
            "answered" => Some(QuestionEvent::Answered),
            "acked" => Some(QuestionEvent::Acked),
            "withdrawn" => Some(QuestionEvent::Withdrawn),
            "expired" => Some(QuestionEvent::Expired),
            _ => None,
        }
    }
    /// Whether this event removes the question from the live set.
    fn is_terminal(&self) -> bool {
        matches!(
            self,
            QuestionEvent::Acked | QuestionEvent::Withdrawn | QuestionEvent::Expired
        )
    }
}

/// How long a resolved (acked/withdrawn/expired) question lingers in the console's inbox
/// as a "recently resolved" trail. Aged by the wire's OWN resolution time (`ack_at` /
/// `answer.at`), not the console clock — long enough for an operator to notice a question
/// arrived and was answered (including away from this console), short enough not to clutter.
const RESOLVED_TTL_MS: i64 = 30 * 60 * 1000;
/// Hard cap on the retained resolved trail, so a reconnect replay of a ship's terminal
/// history (the broker keeps terminal records ~30 days) can never grow the set unbounded.
const MAX_RESOLVED: usize = 50;

/// The live fleet-wide question set, keyed by fully-qualified id. Opened/answered upsert;
/// terminal events (acked/withdrawn/expired) mark the question resolved and RETAIN it as a
/// bounded, TTL-pruned trail (they used to drop it — see [`FleetInbox::apply`]). The
/// full-set replay a console gets on connect and the deltas after it converge.
///
/// Every entry carries its console-side provenance ([`StoredQuestion`]): when the console
/// first saw it and when the ship last CONFIRMED it. That distinction is the whole point
/// of OP-15 — a question restored from disk, or one whose ship has since gone dark, is
/// still pending but is no longer *corroborated*, and the console must be able to say so
/// rather than quietly reporting a number it cannot stand behind.
#[derive(Default)]
pub struct FleetInbox {
    questions: HashMap<String, StoredQuestion>,
    /// Bumped on every mutation so the caller can persist only when something changed.
    revision: u64,
}

impl FleetInbox {
    pub fn new() -> Self {
        FleetInbox::default()
    }

    /// Apply one delta, stamping `now_ms` as the ship's confirmation of this question.
    /// Returns the resulting transition so the UI can animate (answered → "delivering",
    /// withdrawn → "XO resolved it", then clear).
    pub fn apply(&mut self, event: QuestionEvent, mut q: Question, now_ms: i64) -> InboxTransition {
        let id = q.id.clone();
        self.revision = self.revision.wrapping_add(1);
        let first_seen_ms = self
            .questions
            .get(&id)
            .map(|e| e.first_seen_ms)
            .unwrap_or(now_ms);
        let existed = self.questions.contains_key(&id);
        // A terminal delta from the ship SHOULD carry the full question state (answer +
        // ack_at), but if it omits them, keep what the earlier `answered` delta gave us so
        // the trail card can still read "answered at the terminal" instead of losing its
        // provenance (fail-toward-visible, same principle as the `Unknown` status).
        if event.is_terminal() {
            if let Some(prev) = self.questions.get(&id) {
                if q.answer.is_none() {
                    q.answer = prev.question.answer.clone();
                }
                if q.ack_at.is_none() {
                    q.ack_at = prev.question.ack_at;
                }
            }
        }
        // The set is keyed by the question id alone, because that is all an answer carries
        // back. Ids are `<CALLSIGN>-q<n>`, so a collision means two docked ships are using
        // the same callsign — a fleet misconfiguration in which one ship's question would
        // silently overwrite the other's, and one terminal event would clear both. It is
        // not something this console can fix, but it must never be silent.
        if let Some(prev) = self.questions.get(&id) {
            if !prev.question.instance_id.is_empty()
                && !q.instance_id.is_empty()
                && prev.question.instance_id != q.instance_id
            {
                tracing::error!(
                    question = %id,
                    holder = %prev.question.instance_id,
                    incoming = %q.instance_id,
                    "TWO SHIPS ARE USING THE SAME CALLSIGN — question id collision; one ship's question is being overwritten. Give the ships distinct callsigns."
                );
            }
        }
        // A terminal event no longer DROPS the question. Before this, a question answered
        // AWAY from this console — in the XO terminal, over Slack, by the Flag XO — was
        // received and then immediately removed, so an operator watching the console saw a
        // permanently empty inbox even as questions flowed (the reported incident). We now
        // retain it as a bounded, TTL-pruned "recently resolved" trail so the panel shows
        // that questions arrive AND resolve. The `? N` open badge is unaffected: a resolved
        // question is neither `is_open` nor `is_active`.
        let resolved_ms = if event.is_terminal() {
            // Age the trail by the wire's OWN resolution time, never the console clock, so
            // a reconnect replay of long-settled terminal records prunes out by true age
            // instead of being stamped fresh and re-seating a month of history.
            let at = q
                .ack_at
                .filter(|t| *t > 0)
                .or_else(|| q.answer.as_ref().map(|a| a.at).filter(|t| *t > 0))
                .unwrap_or(now_ms);
            // Reflect the terminal state on the card regardless of what the wire's `status`
            // field carried, so the viewer renders "cleared" / "XO resolved it" correctly.
            q.status = match event {
                QuestionEvent::Acked => Status::Acked,
                QuestionEvent::Withdrawn => Status::Withdrawn,
                QuestionEvent::Expired => Status::Expired,
                _ => q.status,
            };
            Some(at)
        } else {
            None
        };
        self.questions.insert(
            id.clone(),
            StoredQuestion {
                question: q,
                first_seen_ms,
                last_confirmed_ms: now_ms,
                resolved_ms,
            },
        );
        if resolved_ms.is_some() {
            self.prune_resolved(now_ms);
        }
        match event {
            QuestionEvent::Opened if !existed => InboxTransition::Opened(id),
            QuestionEvent::Answered => InboxTransition::Answered(id),
            QuestionEvent::Acked => InboxTransition::Cleared(id),
            QuestionEvent::Withdrawn => InboxTransition::Withdrawn(id),
            QuestionEvent::Expired => InboxTransition::Expired(id),
            _ => InboxTransition::Updated(id),
        }
    }

    /// Keep the recently-resolved trail bounded: drop resolved entries older than
    /// [`RESOLVED_TTL_MS`] (by their wire resolution time), and if more than
    /// [`MAX_RESOLVED`] remain, evict the oldest by resolution time. OPEN/ANSWERED
    /// (still-active) questions are never touched.
    fn prune_resolved(&mut self, now_ms: i64) {
        self.questions.retain(|_, e| match e.resolved_ms {
            Some(r) => now_ms.saturating_sub(r) <= RESOLVED_TTL_MS,
            None => true,
        });
        let mut resolved: Vec<(String, i64)> = self
            .questions
            .iter()
            .filter_map(|(id, e)| e.resolved_ms.map(|r| (id.clone(), r)))
            .collect();
        if resolved.len() > MAX_RESOLVED {
            resolved.sort_by(|a, b| a.1.cmp(&b.1).then_with(|| a.0.cmp(&b.0)));
            let excess = resolved.len() - MAX_RESOLVED;
            for (id, _) in resolved.into_iter().take(excess) {
                self.questions.remove(&id);
            }
        }
    }

    /// Re-seat the questions the console was holding when it last shut down (OP-15 B3).
    /// Their `last_confirmed_ms` is preserved exactly as persisted — they are pending but
    /// NOT re-confirmed, which is what lets [`Self::is_confirmed`] mark them carried-over
    /// until the ship's reconnect replay corroborates them.
    pub fn restore(&mut self, stored: impl IntoIterator<Item = StoredQuestion>) {
        for e in stored {
            if e.question.is_active() {
                self.questions.insert(e.question.id.clone(), e);
            }
        }
        self.revision = self.revision.wrapping_add(1);
    }

    /// Replace the whole set from a `since=0` full replay (console reconnect).
    pub fn replace_all(&mut self, questions: impl IntoIterator<Item = Question>, now_ms: i64) {
        self.questions = questions
            .into_iter()
            .filter(|q| q.is_active())
            .map(|q| {
                (
                    q.id.clone(),
                    StoredQuestion {
                        question: q,
                        first_seen_ms: now_ms,
                        last_confirmed_ms: now_ms,
                        resolved_ms: None,
                    },
                )
            })
            .collect();
        self.revision = self.revision.wrapping_add(1);
    }

    /// Drop every question owned by `instance_id` — an UNDOCKED ship (P1-server): its
    /// stream is gone, so no terminal event could ever clear them and nothing could
    /// route an answer. Returns the ids dropped (for the log). Order unspecified.
    pub fn remove_ship(&mut self, instance_id: &str) -> Vec<String> {
        let ids: Vec<String> = self
            .questions
            .values()
            .filter(|e| e.question.instance_id == instance_id)
            .map(|e| e.question.id.clone())
            .collect();
        for id in &ids {
            self.questions.remove(id);
        }
        if !ids.is_empty() {
            self.revision = self.revision.wrapping_add(1);
        }
        ids
    }

    /// The `? N` badge: questions still awaiting an answer.
    ///
    /// **This number is only meaningful alongside the per-ship reachability that produced
    /// it.** A zero here means "no OPEN question that this console can currently see" — it
    /// is NOT a statement that the fleet has nothing pending. The caller pairs it with
    /// `badge_state` so a `0` from an unreadable ship renders as UNKNOWN (OP-15 B5).
    pub fn open_count(&self) -> usize {
        self.questions
            .values()
            .filter(|e| e.question.is_open())
            .count()
    }

    /// This ship's OPEN questions (the fleet card's `open_questions`).
    pub fn open_count_for_ship(&self, instance_id: &str) -> usize {
        self.questions
            .values()
            .filter(|e| e.question.is_open() && e.question.instance_id == instance_id)
            .count()
    }

    /// This ship's OPEN + answered-unacked questions.
    pub fn active_count_for_ship(&self, instance_id: &str) -> usize {
        self.questions
            .values()
            .filter(|e| e.question.is_active() && e.question.instance_id == instance_id)
            .count()
    }

    /// The live QUESTIONS list: open + answered-unacked, severity-first then age.
    pub fn active_sorted(&self) -> Vec<&StoredQuestion> {
        let mut v: Vec<&StoredQuestion> = self
            .questions
            .values()
            .filter(|e| e.question.is_active())
            .collect();
        sort_severity_then_age(&mut v);
        v
    }

    /// The QUESTIONS-panel render set: every OPEN/ANSWERED question PLUS the bounded
    /// recently-resolved trail. Still-active questions (answerable) sort first, then the
    /// resolved trail; each band severity-first then oldest-first. The `? N` open badge
    /// still counts `is_open` only, so a resolved card can never inflate it.
    pub fn render_sorted(&self) -> Vec<&StoredQuestion> {
        let mut v: Vec<&StoredQuestion> = self.questions.values().collect();
        v.sort_by(|a, b| {
            resolved_rank(&a.question)
                .cmp(&resolved_rank(&b.question))
                .then_with(|| sev_rank(a.question.severity).cmp(&sev_rank(b.question.severity)))
                .then_with(|| a.question.asked_at.cmp(&b.question.asked_at))
                .then_with(|| a.question.id.cmp(&b.question.id))
        });
        v
    }

    /// The digest set: OPEN questions only, severity-first then oldest-first.
    pub fn digest_pending(&self) -> Vec<&Question> {
        let mut v: Vec<&StoredQuestion> = self
            .questions
            .values()
            .filter(|e| e.question.is_open())
            .collect();
        sort_severity_then_age(&mut v);
        v.into_iter().map(|e| &e.question).collect()
    }

    pub fn get(&self, id: &str) -> Option<&Question> {
        self.questions.get(id).map(|e| &e.question)
    }

    pub fn entry(&self, id: &str) -> Option<&StoredQuestion> {
        self.questions.get(id)
    }

    /// Whether the ship has corroborated this question since `since_ms` (normally the
    /// moment the current flag-wire link came up). `false` = carried over from disk or
    /// from a previous link, and not yet re-confirmed.
    pub fn is_confirmed(&self, id: &str, since_ms: i64) -> bool {
        self.questions
            .get(id)
            .is_some_and(|e| e.last_confirmed_ms >= since_ms)
    }

    /// The whole set, for tests and diagnosis.
    pub fn snapshot(&self) -> Vec<StoredQuestion> {
        let mut v: Vec<StoredQuestion> = self.questions.values().cloned().collect();
        v.sort_by(|a, b| a.question.id.cmp(&b.question.id));
        v
    }

    /// What gets written to disk (OP-15 B3): the questions still AWAITING AN ANSWER.
    ///
    /// Deliberately narrower than [`Self::snapshot`]. A ship's bridge replays its whole
    /// question store on every reconnect and the broker keeps terminal records for 30
    /// days, so `answered`-but-unacked entries stream back in constantly; persisting them
    /// too would grow the file without bound and re-seat a month of settled history at
    /// every boot. An answered question is no longer waiting on the operator — if the ship
    /// still holds it, the next replay puts it back.
    pub fn snapshot_pending(&self) -> Vec<StoredQuestion> {
        let mut v: Vec<StoredQuestion> = self
            .questions
            .values()
            .filter(|e| e.question.is_open())
            .cloned()
            .collect();
        v.sort_by(|a, b| a.question.id.cmp(&b.question.id));
        v
    }

    /// Questions this console holds for `instance_id` that the ship has NOT re-confirmed
    /// since `since_ms` (normally the moment the current link came up).
    ///
    /// A ship's reconnect replay is best-effort on the ship's side: if its bridge's own
    /// read of the broker fails at that moment, the console receives a roster and no
    /// questions at all, with no error and no retry. Rather than let that read as "the
    /// fleet is clear", the console keeps what it had and reports it as uncorroborated.
    pub fn unconfirmed_for_ship(&self, instance_id: &str, since_ms: i64) -> usize {
        self.questions
            .values()
            .filter(|e| {
                e.question.is_open()
                    && e.question.instance_id == instance_id
                    && e.last_confirmed_ms < since_ms
            })
            .count()
    }

    /// Monotonic mutation counter — the persistence task writes only when it moves.
    pub fn revision(&self) -> u64 {
        self.revision
    }

    pub fn len(&self) -> usize {
        self.questions.len()
    }

    pub fn is_empty(&self) -> bool {
        self.questions.is_empty()
    }
}

/// Severity band for sorting: High = 0 (first), Routine/Unknown = 1.
fn sev_rank(s: Severity) -> u8 {
    match s {
        Severity::High => 0,
        _ => 1,
    }
}

/// Render band: still-active (open/answered/unknown) = 0 (first, answerable), resolved
/// (acked/withdrawn/expired) = 1 (the trail below). Mirrors the viewer's `sortQuestions`.
fn resolved_rank(q: &Question) -> u8 {
    if q.is_active() {
        0
    } else {
        1
    }
}

/// Sort high-severity first, then oldest (smallest `asked_at`) first, then id.
fn sort_severity_then_age(v: &mut [&StoredQuestion]) {
    v.sort_by(|a, b| {
        sev_rank(a.question.severity)
            .cmp(&sev_rank(b.question.severity))
            .then_with(|| a.question.asked_at.cmp(&b.question.asked_at))
            .then_with(|| a.question.id.cmp(&b.question.id))
    });
}

/// The result of applying a delta, for the UI to animate.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum InboxTransition {
    Opened(String),
    Answered(String),
    Updated(String),
    Cleared(String),
    Withdrawn(String),
    Expired(String),
}

#[cfg(test)]
mod tests {
    use super::*;

    fn q(id: &str, callsign: &str, sev: Severity, status: Status, asked_at: i64) -> Question {
        Question {
            schema: "nostromo.question/1".into(),
            id: id.into(),
            instance_id: "iid".into(),
            callsign: callsign.into(),
            severity: sev,
            question: "merge #6931 before or after?".into(),
            context: String::new(),
            options: vec![],
            asked_at,
            seq: 1,
            status,
            answer: None,
            ack_at: None,
            slack_ts: None,
            ack_slack_ts: None,
            flag_candidates: vec![],
        }
    }

    #[test]
    fn decodes_a_broker_question_json() {
        let json = r#"{"schema":"nostromo.question/1","id":"DALLAS-q17","instance_id":"iid",
            "callsign":"DALLAS","severity":"high","question":"merge?","options":[{"key":1,"label":"before"}],
            "asked_at":1000,"seq":5,"status":"open","flag_candidates":[]}"#;
        let parsed: Question = serde_json::from_str(json).unwrap();
        assert_eq!(parsed.id, "DALLAS-q17");
        assert_eq!(parsed.severity, Severity::High);
        assert_eq!(parsed.status, Status::Open);
        assert_eq!(parsed.options[0].label, "before");
    }

    #[test]
    fn unknown_enum_values_do_not_crash_the_decode() {
        let json = r#"{"id":"X-q1","severity":"catastrophic","status":"frozen"}"#;
        let parsed: Question = serde_json::from_str(json).unwrap();
        assert_eq!(parsed.severity, Severity::Unknown);
        assert_eq!(parsed.status, Status::Unknown);
    }

    #[test]
    fn decodes_a_rich_question_with_context_and_recommended_options() {
        // S6 QUESTIONS UX: a poser supplies a context paragraph + preferred-first options,
        // each with a one-line effect and the recommended flag. `description` is accepted as
        // an alias for `effect` (the operator's field name).
        let json = r#"{"schema":"nostromo.question/1","id":"RIPLEY-q3","instance_id":"iid",
            "callsign":"RIPLEY","severity":"high",
            "question":"Merge #6931 before or after the cert run?",
            "context":"The cert run rotates the console TLS identity. #6931 changes the served asset path.",
            "options":[
              {"key":1,"label":"After the cert run","description":"Safest — no asset churn mid-rotation.","recommended":true},
              {"key":2,"label":"Before","effect":"Ships the fix sooner but risks a stale cert cache."}
            ],
            "asked_at":1000,"seq":5,"status":"open"}"#;
        let p: Question = serde_json::from_str(json).unwrap();
        assert!(p.context.len() > 20, "context paragraph parsed");
        assert_eq!(p.options.len(), 2);
        // `description` alias landed in `effect`.
        assert_eq!(p.options[0].effect, "Safest — no asset churn mid-rotation.");
        assert!(p.options[0].recommended, "the preferred option is flagged");
        // `effect` (the native field name) also works.
        assert_eq!(
            p.options[1].effect,
            "Ships the fix sooner but risks a stale cert cache."
        );
        assert!(!p.options[1].recommended);
    }

    #[test]
    fn a_legacy_question_with_no_context_or_options_still_parses() {
        // BACKWARD-COMPAT: the current live questions (RIPLEY-q1/q2) carry neither field.
        let json = r#"{"schema":"nostromo.question/1","id":"RIPLEY-q1","instance_id":"iid",
            "callsign":"RIPLEY","severity":"high","question":"Merge #6931 before or after?",
            "asked_at":1000,"seq":1,"status":"open"}"#;
        let p: Question = serde_json::from_str(json).unwrap();
        assert_eq!(
            p.context, "",
            "no context → empty (console omits the paragraph)"
        );
        assert!(
            p.options.is_empty(),
            "no options → console falls back to free-text"
        );
    }

    #[test]
    fn event_parse_and_terminal() {
        assert_eq!(QuestionEvent::parse("opened"), Some(QuestionEvent::Opened));
        assert_eq!(QuestionEvent::parse("acked"), Some(QuestionEvent::Acked));
        assert_eq!(QuestionEvent::parse("bogus"), None);
        assert!(QuestionEvent::Acked.is_terminal());
        assert!(!QuestionEvent::Opened.is_terminal());
    }

    #[test]
    fn open_answered_upsert_and_terminal_retains_as_resolved_trail() {
        let mut inbox = FleetInbox::new();
        let t = inbox.apply(
            QuestionEvent::Opened,
            q("D-q1", "DALLAS", Severity::High, Status::Open, 100),
            1_000,
        );
        assert_eq!(t, InboxTransition::Opened("D-q1".into()));
        assert_eq!(inbox.open_count(), 1);

        // Answered: still active (delivering), open_count drops.
        inbox.apply(
            QuestionEvent::Answered,
            q("D-q1", "DALLAS", Severity::High, Status::Answered, 100),
            1_100,
        );
        assert_eq!(inbox.open_count(), 0, "answered no longer needs an answer");
        assert_eq!(
            inbox.active_sorted().len(),
            1,
            "still in the live list until acked"
        );

        // Acked: the transition is still `Cleared`, but the question is RETAINED as a
        // recently-resolved trail entry instead of being dropped — this is the fix for the
        // "answered in the XO terminal never reaches the console inbox" incident.
        let t = inbox.apply(
            QuestionEvent::Acked,
            q("D-q1", "DALLAS", Severity::High, Status::Acked, 100),
            1_200,
        );
        assert_eq!(t, InboxTransition::Cleared("D-q1".into()));
        assert!(
            !inbox.is_empty(),
            "resolved question is retained, not dropped"
        );
        assert_eq!(
            inbox.open_count(),
            0,
            "resolved never counts toward the badge"
        );
        assert_eq!(
            inbox.active_sorted().len(),
            0,
            "resolved is not active (delivering)"
        );
        assert_eq!(
            inbox.render_sorted().len(),
            1,
            "but it stays in the QUESTIONS panel render set as a trail entry"
        );
        assert_eq!(inbox.get("D-q1").unwrap().status, Status::Acked);
    }

    #[test]
    fn a_question_answered_at_the_xo_terminal_stays_in_the_console_inbox() {
        // The reported incident: the operator answers a question in the XO TERMINAL, the
        // broker marks it answered (`by:"terminal"`) then acked, and the ship pushes both
        // deltas. Before the fix the `acked` delta DROPPED it, so an operator watching the
        // console saw a permanently empty inbox. It must now remain visible as a resolved
        // trail entry, with its provenance intact for the "answered at the terminal" label.
        let now = 2_000_000i64;
        let mut inbox = FleetInbox::new();
        inbox.apply(
            QuestionEvent::Opened,
            q("DALLAS-q7", "DALLAS", Severity::High, Status::Open, 100),
            now,
        );
        let mut answered = q("DALLAS-q7", "DALLAS", Severity::High, Status::Answered, 100);
        answered.answer = Some(Answer {
            text: "after the cert run".into(),
            option_key: Some(1),
            by: "terminal".into(),
            at: now + 10,
        });
        inbox.apply(QuestionEvent::Answered, answered, now + 10);
        let mut acked = q("DALLAS-q7", "DALLAS", Severity::High, Status::Acked, 100);
        acked.ack_at = Some(now + 20);
        inbox.apply(QuestionEvent::Acked, acked, now + 20);

        let rendered: Vec<&str> = inbox
            .render_sorted()
            .iter()
            .map(|e| e.question.id.as_str())
            .collect();
        assert_eq!(
            rendered,
            vec!["DALLAS-q7"],
            "the answered-in-terminal question stays visible in the panel"
        );
        let held = inbox.get("DALLAS-q7").unwrap();
        assert_eq!(held.status, Status::Acked);
        assert_eq!(
            held.answer.as_ref().unwrap().by,
            "terminal",
            "provenance is preserved so the card reads 'answered at the terminal'"
        );
        assert_eq!(
            inbox.open_count(),
            0,
            "resolved never inflates the ? N badge"
        );
    }

    #[test]
    fn resolved_trail_prunes_stale_terminals_by_their_wire_time() {
        // A reconnect replay of a ship's terminal history arrives "now" but must not bloat
        // the trail: each is aged by its OWN `ack_at`, so a long-settled one is dropped in
        // the same apply. Fresh resolutions linger; open questions are never pruned.
        let now = 10_000_000i64;
        let mut inbox = FleetInbox::new();

        let mut fresh = q("F-q1", "F", Severity::Routine, Status::Acked, 1);
        fresh.ack_at = Some(now);
        inbox.apply(QuestionEvent::Acked, fresh, now);
        assert_eq!(inbox.render_sorted().len(), 1, "a fresh resolution lingers");

        let mut stale = q("S-q1", "S", Severity::Routine, Status::Acked, 1);
        stale.ack_at = Some(now - RESOLVED_TTL_MS - 1);
        let t = inbox.apply(QuestionEvent::Acked, stale, now);
        assert_eq!(t, InboxTransition::Cleared("S-q1".into()));
        assert!(
            inbox.get("S-q1").is_none(),
            "a long-settled terminal replay is aged out immediately, not stamped fresh"
        );
        assert_eq!(inbox.render_sorted().len(), 1, "still just the fresh one");

        inbox.apply(
            QuestionEvent::Opened,
            q("O-q1", "O", Severity::High, Status::Open, 1),
            now,
        );
        let mut stale2 = q("S-q2", "S", Severity::Routine, Status::Acked, 1);
        stale2.ack_at = Some(now - RESOLVED_TTL_MS - 5);
        inbox.apply(QuestionEvent::Acked, stale2, now);
        assert!(
            inbox.get("O-q1").is_some(),
            "an open question is never pruned, regardless of age"
        );
    }

    #[test]
    fn resolved_trail_is_capped_and_never_evicts_open_questions() {
        let now = 5_000_000i64;
        let mut inbox = FleetInbox::new();
        inbox.apply(
            QuestionEvent::Opened,
            q("OPEN-q1", "O", Severity::High, Status::Open, 1),
            now,
        );
        // Push MAX_RESOLVED + 10 fresh resolutions (all within the TTL, increasing ack_at).
        for i in 0..(MAX_RESOLVED + 10) {
            let id = format!("R-q{i}");
            let mut a = q(&id, "R", Severity::Routine, Status::Acked, i as i64);
            a.ack_at = Some(now - (MAX_RESOLVED as i64 + 10 - i as i64));
            inbox.apply(QuestionEvent::Acked, a, now);
        }
        let resolved = inbox
            .render_sorted()
            .iter()
            .filter(|e| e.resolved_ms.is_some())
            .count();
        assert_eq!(resolved, MAX_RESOLVED, "the resolved trail is capped");
        assert!(
            inbox.get("OPEN-q1").is_some(),
            "the cap never evicts an open question"
        );
        assert!(
            inbox.get(&format!("R-q{}", MAX_RESOLVED + 9)).is_some(),
            "the newest resolution is kept"
        );
        assert!(
            inbox.get("R-q0").is_none(),
            "the oldest resolution is evicted"
        );
    }

    #[test]
    fn an_open_question_survives_a_restart_via_persist_and_restore() {
        // D (durability): a question that reached the console must survive a restart. The
        // live path persists `snapshot_pending()` (open-only) on every mutation and re-seats
        // it with `restore()` on boot. A resolved trail entry is deliberately NOT persisted
        // (the ship replays its store on reconnect; persisting settled history would grow the
        // file without bound), so only the still-pending question comes back.
        let now = 3_000_000i64;
        let mut live = FleetInbox::new();
        live.apply(
            QuestionEvent::Opened,
            q("D-q1", "DALLAS", Severity::High, Status::Open, 100),
            now,
        );
        let mut acked = q("D-q2", "DALLAS", Severity::Routine, Status::Acked, 100);
        acked.ack_at = Some(now);
        live.apply(QuestionEvent::Acked, acked, now);

        let persisted = live.snapshot_pending();
        assert_eq!(persisted.len(), 1, "open-only hits the disk");
        assert_eq!(persisted[0].question.id, "D-q1");

        let mut booted = FleetInbox::new();
        booted.restore(persisted);
        assert_eq!(
            booted.open_count(),
            1,
            "the pending question survived the restart"
        );
        assert!(booted.get("D-q1").is_some());
        assert!(
            booted.get("D-q2").is_none(),
            "the resolved trail is not durable by design"
        );
    }

    #[test]
    fn sorts_high_severity_then_oldest_first() {
        let mut inbox = FleetInbox::new();
        inbox.apply(
            QuestionEvent::Opened,
            q("A-q1", "A", Severity::Routine, Status::Open, 100),
            1,
        );
        inbox.apply(
            QuestionEvent::Opened,
            q("B-q1", "B", Severity::High, Status::Open, 300),
            1,
        );
        inbox.apply(
            QuestionEvent::Opened,
            q("C-q1", "C", Severity::High, Status::Open, 200),
            1,
        );
        let order: Vec<&str> = inbox
            .digest_pending()
            .iter()
            .map(|q| q.id.as_str())
            .collect();
        // High first (older C before newer B), then Routine A.
        assert_eq!(order, vec!["C-q1", "B-q1", "A-q1"]);
    }

    #[test]
    fn replace_all_drops_terminal_and_keeps_active() {
        let mut inbox = FleetInbox::new();
        inbox.replace_all(
            vec![
                q("A-q1", "A", Severity::High, Status::Open, 1),
                q("B-q1", "B", Severity::Routine, Status::Acked, 2), // terminal — dropped
                q("C-q1", "C", Severity::Routine, Status::Answered, 3),
            ],
            5_000,
        );
        assert_eq!(inbox.len(), 2, "acked one dropped on full replay");
        assert_eq!(inbox.open_count(), 1);
    }

    #[test]
    fn flag_ship_questions_are_recognised() {
        let fq = q("FLAG-q1", "FLAG", Severity::High, Status::Open, 1);
        assert!(fq.is_flag());
        assert!(!q("DALLAS-q1", "DALLAS", Severity::High, Status::Open, 1).is_flag());
    }

    #[test]
    fn provenance_records_first_sight_and_every_re_confirmation() {
        // OP-15: the console must be able to distinguish "the ship just told me this"
        // from "I am still carrying this from before the link died".
        let mut inbox = FleetInbox::new();
        inbox.apply(
            QuestionEvent::Opened,
            q("D-q1", "DALLAS", Severity::High, Status::Open, 100),
            1_000,
        );
        let e = inbox.entry("D-q1").unwrap();
        assert_eq!(e.first_seen_ms, 1_000);
        assert_eq!(e.last_confirmed_ms, 1_000);

        // the ship re-sends it on a reconnect replay — first_seen is preserved
        inbox.apply(
            QuestionEvent::Opened,
            q("D-q1", "DALLAS", Severity::High, Status::Open, 100),
            9_000,
        );
        let e = inbox.entry("D-q1").unwrap();
        assert_eq!(e.first_seen_ms, 1_000, "still the same question");
        assert_eq!(e.last_confirmed_ms, 9_000, "but freshly corroborated");
        assert!(inbox.is_confirmed("D-q1", 8_000));
        assert!(!inbox.is_confirmed("D-q1", 9_001));
    }

    #[test]
    fn restored_questions_are_pending_but_not_confirmed_by_the_current_link() {
        // B3: a restart must not empty the inbox — and must not pretend the ship has
        // spoken since. The restored question counts toward the badge; `is_confirmed`
        // against the new link's start time is false until the ship replays it.
        let mut inbox = FleetInbox::new();
        inbox.restore(vec![StoredQuestion {
            question: q("D-q1", "DALLAS", Severity::High, Status::Open, 100),
            first_seen_ms: 10,
            last_confirmed_ms: 20,
            resolved_ms: None,
        }]);
        assert_eq!(
            inbox.open_count(),
            1,
            "a restart does not clear pending work"
        );
        let link_up_at = 5_000;
        assert!(
            !inbox.is_confirmed("D-q1", link_up_at),
            "carried over — the ship has not re-confirmed it on this link"
        );

        // once the ship replays it on the new link it becomes confirmed
        inbox.apply(
            QuestionEvent::Opened,
            q("D-q1", "DALLAS", Severity::High, Status::Open, 100),
            5_500,
        );
        assert!(inbox.is_confirmed("D-q1", link_up_at));
        assert_eq!(
            inbox.entry("D-q1").unwrap().first_seen_ms,
            10,
            "the restored first-sight time survives the re-confirmation"
        );
    }

    #[test]
    fn restore_drops_questions_that_were_already_terminal() {
        let mut inbox = FleetInbox::new();
        inbox.restore(vec![
            StoredQuestion {
                question: q("A-q1", "A", Severity::High, Status::Open, 1),
                first_seen_ms: 1,
                last_confirmed_ms: 1,
                resolved_ms: None,
            },
            StoredQuestion {
                question: q("B-q1", "B", Severity::Routine, Status::Acked, 2),
                first_seen_ms: 1,
                last_confirmed_ms: 1,
                resolved_ms: None,
            },
        ]);
        assert_eq!(inbox.len(), 1);
        assert!(inbox.get("A-q1").is_some());
        assert!(
            inbox.get("B-q1").is_none(),
            "an acked question is not pending"
        );
    }

    #[test]
    fn per_ship_counts_only_count_that_ship() {
        let mut inbox = FleetInbox::new();
        let mut a = q("A-q1", "A", Severity::High, Status::Open, 1);
        a.instance_id = "iid-a".into();
        let mut b = q("B-q1", "B", Severity::High, Status::Open, 2);
        b.instance_id = "iid-b".into();
        let mut b2 = q("B-q2", "B", Severity::Routine, Status::Answered, 3);
        b2.instance_id = "iid-b".into();
        inbox.apply(QuestionEvent::Opened, a, 1);
        inbox.apply(QuestionEvent::Opened, b, 1);
        inbox.apply(QuestionEvent::Answered, b2, 1);
        assert_eq!(inbox.open_count_for_ship("iid-a"), 1);
        assert_eq!(
            inbox.open_count_for_ship("iid-b"),
            1,
            "answered is not open"
        );
        assert_eq!(inbox.active_count_for_ship("iid-b"), 2, "but it is active");
        assert_eq!(inbox.open_count_for_ship("iid-nope"), 0);
    }

    #[test]
    fn the_revision_moves_on_every_mutation_so_persistence_can_be_change_driven() {
        let mut inbox = FleetInbox::new();
        let r0 = inbox.revision();
        inbox.apply(
            QuestionEvent::Opened,
            q("D-q1", "DALLAS", Severity::High, Status::Open, 1),
            1,
        );
        let r1 = inbox.revision();
        assert_ne!(r0, r1);
        inbox.remove_ship("iid");
        assert_ne!(r1, inbox.revision(), "an undock is a change too");
    }

    #[test]
    fn a_snapshot_round_trips_through_restore() {
        let mut inbox = FleetInbox::new();
        inbox.apply(
            QuestionEvent::Opened,
            q("D-q1", "DALLAS", Severity::High, Status::Open, 100),
            1_000,
        );
        let snap = inbox.snapshot();
        let mut fresh = FleetInbox::new();
        fresh.restore(snap);
        assert_eq!(fresh.open_count(), 1);
        assert_eq!(fresh.entry("D-q1").unwrap().first_seen_ms, 1_000);
    }

    #[test]
    fn a_status_this_console_does_not_model_stays_visible_rather_than_vanishing() {
        // Regression for a silent drop: a newer ship's unmodelled `status` decoded to
        // `Unknown`, which was neither open nor active — so the question was held in
        // memory and shown NOWHERE. Fail toward visible.
        let json = r#"{"id":"NEW-q1","instance_id":"iid","callsign":"NEW","status":"escalated"}"#;
        let parsed: Question = serde_json::from_str(json).unwrap();
        assert_eq!(parsed.status, Status::Unknown);
        assert!(
            parsed.is_open(),
            "an unmodelled status still needs an answer"
        );
        assert!(parsed.is_active());

        let mut inbox = FleetInbox::new();
        inbox.apply(QuestionEvent::Opened, parsed, 1);
        assert_eq!(inbox.open_count(), 1, "counted in the badge");
        assert_eq!(inbox.active_sorted().len(), 1, "listed on the screen");
        assert_eq!(inbox.digest_pending().len(), 1, "and in the Slack digest");
        assert_eq!(inbox.snapshot_pending().len(), 1, "and persisted");
    }

    #[test]
    fn only_still_open_questions_are_persisted() {
        let mut inbox = FleetInbox::new();
        inbox.apply(
            QuestionEvent::Opened,
            q("A-q1", "A", Severity::High, Status::Open, 1),
            1,
        );
        inbox.apply(
            QuestionEvent::Answered,
            q("B-q1", "B", Severity::High, Status::Answered, 2),
            1,
        );
        assert_eq!(inbox.active_sorted().len(), 2, "both are on screen");
        let persisted = inbox.snapshot_pending();
        assert_eq!(persisted.len(), 1, "but only the unanswered one is written");
        assert_eq!(persisted[0].question.id, "A-q1");
    }

    #[test]
    fn unconfirmed_carryover_is_counted_per_ship() {
        let mut inbox = FleetInbox::new();
        let mut old = q("A-q1", "A", Severity::High, Status::Open, 1);
        old.instance_id = "iid-a".into();
        let mut fresh = q("A-q2", "A", Severity::High, Status::Open, 2);
        fresh.instance_id = "iid-a".into();
        inbox.apply(QuestionEvent::Opened, old, 1_000);
        inbox.apply(QuestionEvent::Opened, fresh, 6_000);
        // the link came up at 5_000: q1 predates it, q2 was confirmed on it
        assert_eq!(inbox.unconfirmed_for_ship("iid-a", 5_000), 1);
        assert_eq!(inbox.unconfirmed_for_ship("iid-a", 500), 0);
        assert_eq!(inbox.unconfirmed_for_ship("iid-b", 5_000), 0);
    }
}
