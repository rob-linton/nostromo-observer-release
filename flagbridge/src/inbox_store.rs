//! Durability for the Fleet Inbox (OP-15 B1/B3/B7): the pending QUESTIONS the console
//! is holding, and the ANSWER OUTBOX of answers it has accepted from the operator but
//! not yet delivered to the ship.
//!
//! Why both must be on disk. On 2026-09-06 the operator's docked ship had a pending
//! question the console never surfaced; `GET /api/questions` answered `{"open_badge":0}`
//! while the ship had been unread for 47 minutes. The console's question set was
//! IN-MEMORY ONLY and fed exclusively by a live push, so a restart — or a link that had
//! quietly stopped delivering — reset the fleet's pending work to "nothing pending". The
//! answer path had the mirror-image hole: an answer typed while the ship was unreachable
//! returned an error and was gone.
//!
//! The outbox deliberately mirrors the broker's push bus (`broker/src/bus.rs`), which
//! already solved this class for the ship half: a **bounded** per-target queue, **deduped**
//! by a stable key, **swept** on a short timer once the target is reachable again, and
//! **visible** while it waits (never a silent drop). Same bounds, same shape.
//!
//! Both files are written through [`crate::store`] — tmp + fsync + rename, mode 0600 —
//! because a queued answer carries the operator's words and a question carries the ship's.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use crate::inbox::Question;
use crate::store::{read_json, write_json_atomic_0600};

/// Bounded like the broker bus's per-target queue: at most this many pending answers are
/// held. The oldest is dropped (LOUDLY — `tracing::error!`) if the bound is ever hit.
pub const MAX_PENDING_ANSWERS: usize = 200;

/// …and held for at most this long. An answer older than a day is stale advice for a
/// question the ship has almost certainly resolved; it is dropped with a WARN, not
/// silently. (`broker/src/bus.rs` uses the same 24 h ceiling.)
pub const ANSWER_TTL_MS: i64 = 24 * 60 * 60 * 1000;

const SCHEMA: u32 = 1;

// ---- persisted questions ----------------------------------------------------

/// One question as the console last knew it, plus the console-side provenance that lets
/// the UI distinguish "the ship told me this just now" from "this survived a restart and
/// has not been re-confirmed by the ship yet".
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct StoredQuestion {
    pub question: Question,
    /// When the console first saw it (epoch ms).
    #[serde(default)]
    pub first_seen_ms: i64,
    /// When the ship last confirmed it (a delta or a reconnect replay). Older than the
    /// current link means "carried over, not re-confirmed".
    #[serde(default)]
    pub last_confirmed_ms: i64,
    /// When the question reached a terminal state (acked/withdrawn/expired), taken from
    /// the wire's own `ack_at`/`answer.at` — NOT the console clock — so a reconnect replay
    /// of month-old terminal records is pruned by its true age, not stamped fresh. `None`
    /// while the question is still open/answered. Never persisted (a live-session trail;
    /// [`InboxPersist`] writes open-only), so it is `skip_serializing_if` empty.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub resolved_ms: Option<i64>,
}

#[derive(Default, serde::Serialize, serde::Deserialize)]
struct QuestionsFile {
    schema: u32,
    #[serde(default)]
    questions: Vec<StoredQuestion>,
}

/// `<dir>/inbox.json` — the pending question set across restarts.
pub struct QuestionStore {
    path: PathBuf,
}

impl QuestionStore {
    pub fn new(dir: &Path) -> Self {
        QuestionStore {
            path: dir.join("inbox.json"),
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// The questions the console was holding when it last wrote. Missing/corrupt → empty
    /// (boot must never fail on the store; the ships re-report on reconnect).
    pub fn load(&self) -> Vec<StoredQuestion> {
        read_json::<QuestionsFile>(&self.path, "inbox.json")
            .map(|f| f.questions)
            .unwrap_or_default()
    }

    pub fn save(&self, questions: &[StoredQuestion]) -> std::io::Result<()> {
        write_json_atomic_0600(
            &self.path,
            &QuestionsFile {
                schema: SCHEMA,
                questions: questions.to_vec(),
            },
        )
    }
}

// ---- the answer outbox ------------------------------------------------------

/// Why a queued answer is still queued — carried to the UI verbatim so "waiting" is never
/// mistaken for "sent".
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct PendingAnswer {
    /// The fully-qualified question id (`<CALLSIGN>-q<n>`) — also the dedup key, so a
    /// re-answer supersedes rather than double-sends.
    pub question_id: String,
    /// The ship that owns the question. Empty only if the console never knew it.
    #[serde(default)]
    pub instance_id: String,
    pub text: String,
    #[serde(default)]
    pub option_key: Option<u8>,
    pub queued_at_ms: i64,
    #[serde(default)]
    pub attempts: u32,
    #[serde(default)]
    pub last_attempt_ms: i64,
    /// The last delivery failure, verbatim from the ship or the transport.
    #[serde(default)]
    pub last_error: String,
}

#[derive(Default, serde::Serialize, serde::Deserialize)]
struct AnswersFile {
    schema: u32,
    #[serde(default)]
    pending: Vec<PendingAnswer>,
}

/// The bounded, deduped, persisted queue of answers awaiting delivery.
///
/// Keyed by question id, so answering the same question twice replaces the queued answer
/// (the operator's latest word wins) instead of sending two.
#[derive(Default)]
pub struct AnswerOutbox {
    pending: BTreeMap<String, PendingAnswer>,
}

impl AnswerOutbox {
    pub fn new() -> Self {
        AnswerOutbox::default()
    }

    /// Queue (or supersede) an answer. Returns the entry as queued.
    ///
    /// Bounds are enforced here, not by the sweeper, so the queue can never grow without
    /// limit between sweeps. Hitting either bound is an ERROR-level event: it means an
    /// answer the operator gave is being discarded.
    pub fn enqueue(&mut self, entry: PendingAnswer) -> PendingAnswer {
        let id = entry.question_id.clone();
        self.pending.insert(id.clone(), entry);
        while self.pending.len() > MAX_PENDING_ANSWERS {
            // Drop the OLDEST by queue time — never the one just added.
            let oldest = self
                .pending
                .values()
                .min_by_key(|p| (p.queued_at_ms, p.question_id.clone()))
                .map(|p| p.question_id.clone());
            match oldest {
                Some(q) if q != id => {
                    tracing::error!(
                        question = %q,
                        cap = MAX_PENDING_ANSWERS,
                        "answer outbox is FULL — dropping the oldest undelivered answer"
                    );
                    self.pending.remove(&q);
                }
                _ => break,
            }
        }
        self.pending
            .get(&id)
            .cloned()
            .expect("just inserted the entry")
    }

    /// Drop entries older than [`ANSWER_TTL_MS`]. Returns the dropped ids so the caller
    /// can log and audit them — an expiring answer is never silent.
    pub fn expire(&mut self, now_ms: i64) -> Vec<String> {
        let stale: Vec<String> = self
            .pending
            .values()
            .filter(|p| now_ms.saturating_sub(p.queued_at_ms) > ANSWER_TTL_MS)
            .map(|p| p.question_id.clone())
            .collect();
        for id in &stale {
            self.pending.remove(id);
            tracing::warn!(question = %id, "queued answer expired undelivered after 24 h");
        }
        stale
    }

    pub fn remove(&mut self, question_id: &str) -> Option<PendingAnswer> {
        self.pending.remove(question_id)
    }

    pub fn get(&self, question_id: &str) -> Option<&PendingAnswer> {
        self.pending.get(question_id)
    }

    /// Record a failed delivery attempt (keeps the entry queued).
    pub fn note_failure(&mut self, question_id: &str, now_ms: i64, error: &str) {
        if let Some(p) = self.pending.get_mut(question_id) {
            p.attempts = p.attempts.saturating_add(1);
            p.last_attempt_ms = now_ms;
            p.last_error = error.to_string();
        }
    }

    /// Everything still waiting, oldest first (the order the sweeper retries in).
    pub fn all(&self) -> Vec<&PendingAnswer> {
        let mut v: Vec<&PendingAnswer> = self.pending.values().collect();
        v.sort_by_key(|p| (p.queued_at_ms, p.question_id.clone()));
        v
    }

    pub fn len(&self) -> usize {
        self.pending.len()
    }

    pub fn is_empty(&self) -> bool {
        self.pending.is_empty()
    }

    /// How many answers are queued for one ship (the card's `pending_answers`).
    pub fn count_for_ship(&self, instance_id: &str) -> usize {
        self.pending
            .values()
            .filter(|p| p.instance_id == instance_id)
            .count()
    }

    pub fn restore(&mut self, entries: Vec<PendingAnswer>) {
        for e in entries {
            self.pending.insert(e.question_id.clone(), e);
        }
    }

    pub fn snapshot(&self) -> Vec<PendingAnswer> {
        self.all().into_iter().cloned().collect()
    }
}

/// `<dir>/answers.json` — the answer outbox across restarts.
pub struct AnswerStore {
    path: PathBuf,
}

impl AnswerStore {
    pub fn new(dir: &Path) -> Self {
        AnswerStore {
            path: dir.join("answers.json"),
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn load(&self) -> Vec<PendingAnswer> {
        read_json::<AnswersFile>(&self.path, "answers.json")
            .map(|f| f.pending)
            .unwrap_or_default()
    }

    pub fn save(&self, pending: &[PendingAnswer]) -> std::io::Result<()> {
        write_json_atomic_0600(
            &self.path,
            &AnswersFile {
                schema: SCHEMA,
                pending: pending.to_vec(),
            },
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::inbox::{Severity, Status};

    fn q(id: &str) -> Question {
        Question {
            schema: "nostromo.question/1".into(),
            id: id.into(),
            instance_id: "iid".into(),
            callsign: "DALLAS".into(),
            severity: Severity::High,
            question: "merge #6931 before or after?".into(),
            context: String::new(),
            options: vec![],
            asked_at: 1000,
            seq: 1,
            status: Status::Open,
            answer: None,
            ack_at: None,
            slack_ts: None,
            ack_slack_ts: None,
            flag_candidates: vec![],
        }
    }

    fn ans(id: &str, at: i64) -> PendingAnswer {
        PendingAnswer {
            question_id: id.into(),
            instance_id: "iid".into(),
            text: "option 1".into(),
            option_key: Some(1),
            queued_at_ms: at,
            attempts: 0,
            last_attempt_ms: 0,
            last_error: String::new(),
        }
    }

    #[test]
    fn a_pending_question_survives_a_write_read_cycle_with_its_provenance() {
        let dir = tempfile::tempdir().unwrap();
        let store = QuestionStore::new(dir.path());
        assert!(store.load().is_empty(), "no file yet → nothing pending");
        let stored = vec![StoredQuestion {
            question: q("DALLAS-q17"),
            first_seen_ms: 111,
            last_confirmed_ms: 222,
            resolved_ms: None,
        }];
        store.save(&stored).unwrap();
        let back = store.load();
        assert_eq!(back.len(), 1);
        assert_eq!(back[0].question.id, "DALLAS-q17");
        assert_eq!(back[0].question.severity, Severity::High);
        assert_eq!(back[0].first_seen_ms, 111);
        assert_eq!(back[0].last_confirmed_ms, 222);
    }

    #[test]
    fn a_corrupt_inbox_file_reads_as_empty_rather_than_panicking_at_boot() {
        let dir = tempfile::tempdir().unwrap();
        let store = QuestionStore::new(dir.path());
        std::fs::write(store.path(), b"{{{ truncated").unwrap();
        assert!(store.load().is_empty());
        store.save(&[]).unwrap();
        assert!(store.load().is_empty(), "and the file is recovered");
    }

    #[test]
    fn answering_the_same_question_twice_supersedes_rather_than_double_sends() {
        let mut ob = AnswerOutbox::new();
        ob.enqueue(ans("Q-1", 10));
        let mut second = ans("Q-1", 20);
        second.text = "changed my mind".into();
        ob.enqueue(second);
        assert_eq!(ob.len(), 1, "deduped by question id");
        assert_eq!(ob.get("Q-1").unwrap().text, "changed my mind");
    }

    #[test]
    fn the_outbox_is_bounded_and_drops_the_oldest_not_the_newest() {
        let mut ob = AnswerOutbox::new();
        for i in 0..(MAX_PENDING_ANSWERS + 5) {
            ob.enqueue(ans(&format!("Q-{i:04}"), i as i64));
        }
        assert_eq!(ob.len(), MAX_PENDING_ANSWERS, "bounded like the broker bus");
        assert!(ob.get("Q-0000").is_none(), "the oldest was evicted, loudly");
        let newest = format!("Q-{:04}", MAX_PENDING_ANSWERS + 4);
        assert!(
            ob.get(&newest).is_some(),
            "the answer just given is never the one dropped"
        );
    }

    #[test]
    fn entries_expire_after_the_ttl_and_report_which_ones() {
        let mut ob = AnswerOutbox::new();
        ob.enqueue(ans("Q-old", 0));
        ob.enqueue(ans("Q-new", ANSWER_TTL_MS));
        let dropped = ob.expire(ANSWER_TTL_MS + 1);
        assert_eq!(dropped, vec!["Q-old".to_string()]);
        assert_eq!(ob.len(), 1);
        assert!(ob.get("Q-new").is_some());
    }

    #[test]
    fn failures_accumulate_on_the_entry_so_waiting_is_explainable() {
        let mut ob = AnswerOutbox::new();
        ob.enqueue(ans("Q-1", 0));
        ob.note_failure("Q-1", 500, "transport: connection refused");
        ob.note_failure("Q-1", 900, "transport: connection refused");
        let p = ob.get("Q-1").unwrap();
        assert_eq!(p.attempts, 2);
        assert_eq!(p.last_attempt_ms, 900);
        assert_eq!(p.last_error, "transport: connection refused");
        assert!(
            ob.get("Q-1").is_some(),
            "still queued — never dropped on failure"
        );
    }

    #[test]
    fn a_queued_answer_survives_a_restart() {
        let dir = tempfile::tempdir().unwrap();
        let store = AnswerStore::new(dir.path());
        let mut ob = AnswerOutbox::new();
        ob.enqueue(ans("Q-1", 42));
        ob.note_failure("Q-1", 43, "ship not docked");
        store.save(&ob.snapshot()).unwrap();

        // …restart…
        let mut fresh = AnswerOutbox::new();
        fresh.restore(AnswerStore::new(dir.path()).load());
        let p = fresh.get("Q-1").expect("the answer outlived the process");
        assert_eq!(p.text, "option 1");
        assert_eq!(p.option_key, Some(1));
        assert_eq!(p.attempts, 1);
        assert_eq!(p.last_error, "ship not docked");
    }

    #[test]
    fn per_ship_counts_drive_the_card_badge() {
        let mut ob = AnswerOutbox::new();
        ob.enqueue(ans("Q-1", 1));
        let mut other = ans("Q-2", 2);
        other.instance_id = "iid-other".into();
        ob.enqueue(other);
        assert_eq!(ob.count_for_ship("iid"), 1);
        assert_eq!(ob.count_for_ship("iid-other"), 1);
        assert_eq!(ob.count_for_ship("iid-absent"), 0);
    }
}
