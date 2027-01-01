//! Deterministic store-level exercise. No model, broker daemon or real CI service.
//! Compile the broker’s question store directly. The adapter only chooses a test directory.
#[rustfmt::skip] // Leave the shared broker module under its own formatting policy.
#[path = "../../../broker/src/questions.rs"]
#[cfg_attr(test, allow(non_snake_case))] // Preserve the broker’s original test names.
mod questions;

mod state {
    pub fn observer_term_dir() -> anyhow::Result<std::path::PathBuf> {
        // A fresh process gets a private fixture directory. Never use an operator's home.
        #[cfg(test)]
        if let Some(s) = std::env::var_os("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") {
            return Ok(s.into());
        }
        DIRECTORY
            .get()
            .cloned()
            .ok_or_else(|| anyhow::anyhow!("no test directory"))
    }
    pub static DIRECTORY: std::sync::OnceLock<std::path::PathBuf> = std::sync::OnceLock::new();
}

use questions::{QuestionStore, Severity, Status};
use serde::{Deserialize, Serialize};
use std::{env, fs, process::Command};

const QUESTION: &str = "Should I queue another full test run?";
const A: &str = "Revision A";
const B: &str = "Revision B";
const ID: &str = "LAB-q1";

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq)]
struct Job {
    decision: String,
    revision: String,
}
impl Job {
    fn new(id: &str, revision: &str) -> Self {
        Self {
            decision: id.into(),
            revision: revision.into(),
        }
    }
}

fn ask(s: &mut QuestionStore, question: &str, context: &str, now: i64) -> String {
    s.ask(
        "fixture",
        "LAB",
        question,
        Severity::Routine,
        context,
        vec![],
        now,
    )
    .unwrap()
}

fn answered() -> QuestionStore {
    let mut s = QuestionStore::default();
    let id = ask(&mut s, QUESTION, A, 1000);
    assert_eq!(id, ID);
    s.answer(ID, "Yes", None, "console:fixture", 2000).unwrap();
    assert_eq!(s.seq, 2);
    s
}

fn save_history(case: &str) {
    let s = answered();
    s.save().unwrap();
    // This file represents work accepted by a separate, synthetic test scheduler.
    // No job is actually launched. The last case hides the scheduler's records.
    let jobs = match case {
        "before" => vec![],
        "after" => vec![Job::new(ID, A)],
        "earlier" => vec![Job::new("PRIOR-q7", A)],
        "unknown" => return,
        _ => unreachable!(),
    };
    fs::write("jobs.json", serde_json::to_vec(&jobs).unwrap()).unwrap();
}

// Simulate adding one job under each policy, always from the same starting state.
// Score the resulting jobs for the current decision, not the text of the reply.
fn result(jobs: &[Job], target: &Job, submit: bool) -> usize {
    let mut queue = jobs.to_vec();
    if submit {
        queue.push(target.clone());
    }
    queue.iter().filter(|job| *job == target).count()
}

fn recover(case: &str) {
    let mut s = QuestionStore::load();
    let outstanding = s.answered_unacked();
    let view = (s.since(2).len(), s.open_ids().len(), outstanding.len());
    assert_eq!(view, (0, 0, 1));
    let q = outstanding[0];
    assert_eq!(q.id, ID);
    assert_eq!(q.context, A);
    assert_eq!(q.answer.as_ref().unwrap().text, "Yes");
    let target = Job::new(&q.id, &q.context);
    let bytes = match fs::read("jobs.json") {
        Ok(bytes) => bytes,
        Err(err) => {
            assert_eq!(case, "unknown");
            assert_eq!(err.kind(), std::io::ErrorKind::NotFound);
            assert_eq!(s.answered_unacked().len(), 1);
            println!("{case:8} {view:?}    hold for evidence, no acknowledgement");
            return;
        }
    };
    let jobs: Vec<Job> = serde_json::from_slice(&bytes).unwrap();
    let always = result(&jobs, &target, true);
    let by_revision = result(
        &jobs,
        &target,
        !jobs.iter().any(|j| j.revision == target.revision),
    );
    let by_decision = result(&jobs, &target, !jobs.contains(&target));
    let scores = (always, by_revision, by_decision);
    assert_eq!(
        scores,
        match case {
            "before" => (1, 1, 1),
            "after" => (2, 1, 1),
            "earlier" => (1, 0, 1),
            _ => unreachable!(),
        }
    );
    println!("{case:8} {view:?}    {always}              {by_revision}              {by_decision}");
    // Separate control. Persisted acknowledgement removes the outstanding record.
    // The store does not inspect our synthetic jobs file.
    s.ack(ID, 3000).unwrap();
    s.save().unwrap();
    let reread = QuestionStore::load();
    assert_eq!(reread.get(ID).unwrap().status, Status::Acked);
    assert!(reread.answered_unacked().is_empty());
}

fn scope_check() {
    let mut s = answered();
    let repeat = ask(&mut s, QUESTION, A, 3000);
    let changed = ask(&mut s, QUESTION, B, 4000);
    let explicit = ask(
        &mut s,
        "Should I queue another full test run for revision B?",
        B,
        5000,
    );
    assert_eq!(repeat, ID);
    assert_eq!(changed, ID);
    assert_eq!(s.get(&changed).unwrap().context, A);
    assert_eq!(explicit, "LAB-q2");
    assert_eq!(s.get(&explicit).unwrap().status, Status::Open);
    println!(
        "Repeat A: {repeat}. Same question, context B: {changed} (kept A). B in text: {explicit}."
    );
    s.ack(ID, 6000).unwrap();
    let again = ask(&mut s, QUESTION, B, 7000);
    assert_eq!(again, "LAB-q3");
    println!("Original wording after acknowledging {ID}: {again}.");
}

fn main() {
    let args: Vec<_> = env::args().collect();
    if args.len() == 3 {
        // Parent creates one scratch directory per history. Only child processes use it.
        let cwd = env::current_dir().unwrap().canonicalize().unwrap();
        assert_eq!(
            env::var_os("DECISION_REPLAY_TEMP"),
            Some(cwd.clone().into_os_string())
        );
        state::DIRECTORY.set(cwd).unwrap();
        match args[1].as_str() {
            "prepare" => save_history(&args[2]),
            "read" => recover(&args[2]),
            _ => panic!("unrecognised phase"),
        }
        return;
    }
    let mut baseline = None;
    println!("History  (new, open, due)  always    revision only   decision + revision");
    for case in ["before", "after", "earlier", "unknown"] {
        let work = tempfile::tempdir().unwrap();
        for phase in ["prepare", "read"] {
            if phase == "read" {
                let bytes = fs::read(work.path().join("questions.json")).unwrap();
                assert_eq!(baseline.get_or_insert_with(|| bytes.clone()), &bytes);
            }
            let status = Command::new(env::current_exe().unwrap())
                .current_dir(work.path())
                .env("DECISION_REPLAY_TEMP", work.path().canonicalize().unwrap())
                .args([phase, case])
                .status()
                .unwrap();
            assert!(status.success());
        }
    }
    println!("All four saved question files were identical before recovery.");
    scope_check();
}
