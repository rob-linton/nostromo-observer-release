//! Read user-prompt history from a Claude Code session's transcript JSONL.
//!
//! Each session keeps a transcript at the `transcript_path` hook payload
//! field, e.g. `~/.claude/projects/<encoded-cwd>/<session_id>.jsonl`. The
//! file contains per-turn records. Among them, `{"type":"last-prompt", ...}`
//! entries carry the user's most recently submitted prompt string. These
//! entries are written both by the CLI and by the VS Code extension — making
//! them the only reliable source of prompt text for VS Code sessions, where
//! the `UserPromptSubmit` hook does NOT fire consistently.
//!
//! Consecutive identical `last-prompt` values are squashed (the file rewrites
//! the same prompt many times while a turn progresses); the returned list
//! reflects distinct prompts in chronological order.

use anyhow::Result;
use serde::Deserialize;
use std::path::Path;
use tokio::io::{AsyncBufReadExt, BufReader};

#[derive(Debug, Deserialize)]
struct LastPromptLine {
    #[serde(rename = "type")]
    ty: String,
    #[serde(rename = "lastPrompt")]
    last_prompt: Option<String>,
}

/// Read the transcript and return up to `limit` distinct user prompts,
/// newest last. File-order is used for chronological ordering; no per-prompt
/// timestamp is available from the transcript, so each tuple's `f64` is 0.
///
/// Returns an empty vec on any I/O or parse error — the caller should treat
/// that as "no prompts available" rather than an error.
pub async fn last_prompts(path: &str, limit: usize) -> Result<Vec<(f64, String)>> {
    let p = Path::new(path);
    if !p.exists() {
        return Ok(Vec::new());
    }
    let file = match tokio::fs::File::open(p).await {
        Ok(f) => f,
        Err(_) => return Ok(Vec::new()),
    };
    let reader = BufReader::new(file);
    let mut lines = reader.lines();

    let mut distinct: Vec<String> = Vec::new();
    while let Some(line) = lines.next_line().await? {
        if line.is_empty() {
            continue;
        }
        if !line.contains("\"last-prompt\"") {
            continue; // fast-reject; avoid JSON parse on hot lines
        }
        let Ok(parsed) = serde_json::from_str::<LastPromptLine>(&line) else {
            continue;
        };
        if parsed.ty != "last-prompt" {
            continue;
        }
        let Some(p) = parsed.last_prompt else { continue };
        let trimmed = p.trim().to_string();
        if trimmed.is_empty() {
            continue;
        }
        // Squash consecutive duplicates (transcript rewrites the same
        // last-prompt many times per turn).
        if distinct.last().map(|s| s == &trimmed).unwrap_or(false) {
            continue;
        }
        distinct.push(trimmed);
    }

    if distinct.len() > limit {
        let start = distinct.len() - limit;
        distinct = distinct.split_off(start);
    }

    // Newest last in file -> reverse so caller gets newest-first, matching
    // the existing `last_prompts` wire shape.
    distinct.reverse();
    Ok(distinct.into_iter().map(|s| (0.0, s)).collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use tempfile::NamedTempFile;

    #[tokio::test]
    async fn reads_distinct_prompts() {
        let mut f = NamedTempFile::new().unwrap();
        writeln!(
            f,
            r#"{{"type":"last-prompt","lastPrompt":"first","sessionId":"s"}}"#
        )
        .unwrap();
        writeln!(
            f,
            r#"{{"type":"assistant","message":{{"content":"hi"}}}}"#
        )
        .unwrap();
        writeln!(
            f,
            r#"{{"type":"last-prompt","lastPrompt":"first","sessionId":"s"}}"#
        )
        .unwrap();
        writeln!(
            f,
            r#"{{"type":"last-prompt","lastPrompt":"second","sessionId":"s"}}"#
        )
        .unwrap();
        writeln!(
            f,
            r#"{{"type":"last-prompt","lastPrompt":"third","sessionId":"s"}}"#
        )
        .unwrap();
        f.flush().unwrap();
        let path = f.path().to_string_lossy().to_string();
        let out = last_prompts(&path, 5).await.unwrap();
        assert_eq!(out.len(), 3);
        // Newest first.
        assert_eq!(out[0].1, "third");
        assert_eq!(out[1].1, "second");
        assert_eq!(out[2].1, "first");
    }

    #[tokio::test]
    async fn missing_file_is_empty() {
        let out = last_prompts("/nonexistent/path.jsonl", 5).await.unwrap();
        assert!(out.is_empty());
    }

    #[tokio::test]
    async fn limit_caps_results() {
        let mut f = NamedTempFile::new().unwrap();
        for i in 0..20 {
            writeln!(
                f,
                r#"{{"type":"last-prompt","lastPrompt":"p{i}","sessionId":"s"}}"#
            )
            .unwrap();
        }
        f.flush().unwrap();
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.len(), 5);
        assert_eq!(out[0].1, "p19");
        assert_eq!(out[4].1, "p15");
    }
}
