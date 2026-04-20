//! Daily-rolled JSONL log of every user prompt observed, across all sessions.
//!
//! One record per prompt: `{ts, date, cwd, session_id, prompt}`, one record
//! per line. File name is `prompts-YYYY-MM-DD.jsonl` in the configured
//! directory; the day is determined by the prompt's local-time date so a
//! prompt submitted just after midnight lands in the correct file.
//!
//! Slash commands (`/clear`, `/check-your-work`, …) are included — they come
//! through the same transcript-scan path as regular prompts.
//!
//! Logging is enabled iff `NOSTROMO_REVIEW_PROMPT_LOG_DIR` is set; otherwise every
//! call here is a silent no-op. All I/O errors are swallowed — this path must
//! never fail the ingest pipeline.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use time::format_description::well_known::Rfc3339;
use time::format_description::BorrowedFormatItem;
use time::macros::format_description;
use time::{OffsetDateTime, UtcOffset};
use tokio::{fs, io::AsyncWriteExt};

static LOCAL_OFFSET: OnceLock<UtcOffset> = OnceLock::new();

const DATE_FMT: &[BorrowedFormatItem<'static>] = format_description!("[year]-[month]-[day]");

/// Cache the local timezone offset. Must be called on the main thread BEFORE
/// the tokio runtime is built — `UtcOffset::current_local_offset` is unsound
/// once multiple threads exist on some platforms.
pub fn init_local_offset() {
    let off = UtcOffset::current_local_offset().unwrap_or(UtcOffset::UTC);
    let _ = LOCAL_OFFSET.set(off);
}

fn local_offset() -> UtcOffset {
    LOCAL_OFFSET.get().copied().unwrap_or(UtcOffset::UTC)
}

/// Resolve the log directory from the environment. `None` disables logging.
pub fn dir_from_env() -> Option<PathBuf> {
    std::env::var_os("NOSTROMO_REVIEW_PROMPT_LOG_DIR").map(PathBuf::from)
}

/// Append a single prompt record to today's log file. Creates the directory
/// and file as needed. Silent on error.
pub async fn log_prompt(dir: &Path, cwd: &str, session_id: &str, prompt: &str, ts: f64) {
    let offset = local_offset();
    let nanos = (ts * 1e9) as i128;
    let local = OffsetDateTime::from_unix_timestamp_nanos(nanos)
        .unwrap_or_else(|_| OffsetDateTime::now_utc())
        .to_offset(offset);

    let Ok(date) = local.format(DATE_FMT) else {
        return;
    };
    let ts_str = local.format(&Rfc3339).unwrap_or_default();

    if fs::create_dir_all(dir).await.is_err() {
        return;
    }
    let path = dir.join(format!("prompts-{date}.jsonl"));
    let line = serde_json::json!({
        "ts": ts_str,
        "date": date,
        "cwd": cwd,
        "session_id": session_id,
        "prompt": prompt,
    })
    .to_string();

    let Ok(mut f) = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .await
    else {
        return;
    };
    let _ = f.write_all(line.as_bytes()).await;
    let _ = f.write_all(b"\n").await;
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    #[tokio::test]
    async fn writes_line_per_call_and_rolls_by_date() {
        let tmp = TempDir::new().unwrap();
        let dir = tmp.path();

        // April 20, 2026 10:51:44 UTC
        let ts_a = 1776682304.0_f64;
        // One day later, should land in a different file.
        let ts_b = ts_a + 86400.0;

        log_prompt(dir, "/tmp/proj", "s1", "hello", ts_a).await;
        log_prompt(dir, "/tmp/proj", "s1", "/clear", ts_a).await;
        log_prompt(dir, "/tmp/proj", "s2", "next-day", ts_b).await;

        // Read back. File name is derived from local date — grab whatever's
        // there and assert we got exactly two files with the expected counts.
        let mut files: Vec<PathBuf> = std::fs::read_dir(dir)
            .unwrap()
            .filter_map(|e| e.ok().map(|e| e.path()))
            .collect();
        files.sort();
        assert_eq!(files.len(), 2, "expected two daily files, got {files:?}");

        let day1 = std::fs::read_to_string(&files[0]).unwrap();
        let day2 = std::fs::read_to_string(&files[1]).unwrap();
        assert_eq!(day1.lines().count(), 2);
        assert_eq!(day2.lines().count(), 1);
        assert!(day1.contains("\"prompt\":\"hello\""));
        assert!(day1.contains("\"prompt\":\"/clear\""));
        assert!(day2.contains("\"prompt\":\"next-day\""));
    }

    #[tokio::test]
    async fn appends_instead_of_truncating() {
        let tmp = TempDir::new().unwrap();
        let dir = tmp.path();
        let ts = 1776682304.0_f64;
        log_prompt(dir, "/a", "s", "first", ts).await;
        log_prompt(dir, "/a", "s", "second", ts).await;
        let files: Vec<_> = std::fs::read_dir(dir)
            .unwrap()
            .filter_map(|e| e.ok())
            .collect();
        assert_eq!(files.len(), 1);
        let body = std::fs::read_to_string(files[0].path()).unwrap();
        assert_eq!(body.lines().count(), 2);
    }
}
