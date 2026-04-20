//! Read user-prompt history from a Claude Code session's transcript JSONL.
//!
//! Each session keeps a transcript at the `transcript_path` hook payload
//! field, e.g. `~/.claude/projects/<encoded-cwd>/<session_id>.jsonl`. The
//! file is append-only and contains per-turn records of several shapes:
//!
//! * `{"type":"last-prompt","lastPrompt":"..."}` — written by both the CLI and
//!   the VS Code extension after each user turn. The CLI's
//!   `UserPromptSubmit` hook is authoritative for CLI sessions, but the VS
//!   Code extension does NOT fire it reliably, so this transcript scan is
//!   the only way to keep VS Code prompts fresh.
//! * `{"type":"user","message":{"content":"...<command-name>/foo</command-name>..."}}`
//!   — slash-command invocations. Written as plain user records, NOT as
//!   `last-prompt`, which is why they were historically invisible to the
//!   observer. Each invocation writes a short invocation record followed
//!   by an `isMeta:true` body record (the expanded command text); we only
//!   surface the invocation.
//! * `{"type":"system","subtype":"compact_boundary","parentUuid":null,...}`
//!   — written when `/compact` runs. Acts as a conversation reset. Any
//!   prompts before the last compact boundary are no longer relevant to
//!   the current conversation.
//!
//! `/clear` does NOT leave a marker in the JSONL — it spawns a brand-new
//! session (new sessionId, new JSONL file), so its "first prompt" is
//! naturally the first prompt in the new transcript.
//!
//! Returns a `Prompts` struct with:
//!   * `headline` — the first user prompt since the last reset (compact
//!     boundary or session start), i.e. "what is this conversation about?"
//!   * `recent`  — prompts since the last reset in newest-first order,
//!     capped at `limit`.

use anyhow::Result;
use serde::Deserialize;
use std::path::Path;
use tokio::io::{AsyncBufReadExt, BufReader};

#[derive(Debug, Clone, Default)]
pub struct Prompts {
    /// First user prompt since the last conversation reset (compact boundary
    /// or session start). `None` when the transcript has no prompts yet.
    pub headline: Option<String>,
    /// Newest-first list of prompts since the last reset, capped at `limit`.
    /// Each `f64` is a placeholder — no per-prompt timestamp is available.
    pub recent: Vec<(f64, String)>,
}

#[derive(Debug, Deserialize)]
struct LastPromptLine {
    #[serde(rename = "type")]
    ty: String,
    #[serde(rename = "lastPrompt")]
    last_prompt: Option<String>,
}

#[derive(Debug, Deserialize)]
struct SystemLine {
    #[serde(rename = "type")]
    ty: String,
    #[serde(default)]
    subtype: Option<String>,
}

#[derive(Debug, Deserialize)]
struct UserLine {
    #[serde(rename = "type")]
    ty: String,
    #[serde(default)]
    #[serde(rename = "isMeta")]
    is_meta: Option<bool>,
    #[serde(default)]
    message: Option<UserMessage>,
}

#[derive(Debug, Deserialize)]
struct UserMessage {
    #[serde(default)]
    content: Option<serde_json::Value>,
}

/// Kind of transcript event we care about during the walk.
#[derive(Debug)]
enum Entry {
    Prompt(String),
    Boundary,
}

/// Pull the `/foo` slash-command token out of a user-message content field.
/// Returns `None` if no `<command-name>` tag is present or it doesn't start
/// with `/`. Args inside `<command-message>` are intentionally ignored.
///
/// Handles both content shapes: a raw string, or an array of
/// `{type:"text", text:"..."}` parts.
fn extract_slash_command(content: &serde_json::Value) -> Option<String> {
    let text = content_as_string(content);
    let start = text.find("<command-name>")? + "<command-name>".len();
    let end = text[start..].find("</command-name>")?;
    let name = text[start..start + end].trim();
    if name.starts_with('/') {
        // Strip any trailing args — `/foo args` becomes `/foo`.
        let just_cmd = name.split_whitespace().next().unwrap_or(name);
        Some(just_cmd.to_string())
    } else {
        None
    }
}

fn content_as_string(content: &serde_json::Value) -> String {
    if let Some(s) = content.as_str() {
        return s.to_string();
    }
    if let Some(arr) = content.as_array() {
        let mut out = String::new();
        for part in arr {
            if part.get("type").and_then(|v| v.as_str()) == Some("text") {
                if let Some(t) = part.get("text").and_then(|v| v.as_str()) {
                    out.push_str(t);
                    out.push('\n');
                }
            }
        }
        return out;
    }
    String::new()
}

/// Read the transcript and return up to `limit` distinct user prompts since
/// the last conversation reset. Newest-first.
///
/// Returns an empty `Prompts` on any I/O or parse error — the caller should
/// treat that as "no prompts available" rather than an error.
pub async fn last_prompts(path: &str, limit: usize) -> Result<Prompts> {
    let p = Path::new(path);
    if !p.exists() {
        return Ok(Prompts::default());
    }
    let file = match tokio::fs::File::open(p).await {
        Ok(f) => f,
        Err(_) => return Ok(Prompts::default()),
    };
    let reader = BufReader::new(file);
    let mut lines = reader.lines();

    // Single-pass collection: preserve file order so we can find the last
    // compact_boundary and emit the first/last prompts since it.
    let mut entries: Vec<Entry> = Vec::new();

    while let Some(line) = lines.next_line().await? {
        if line.is_empty() {
            continue;
        }
        // Fast-reject lines that can't contribute to any entry we care about.
        let has_last_prompt = line.contains("\"last-prompt\"");
        let has_compact = line.contains("\"compact_boundary\"");
        let has_command_name = line.contains("<command-name>");
        if !(has_last_prompt || has_compact || has_command_name) {
            continue;
        }

        if has_last_prompt {
            if let Ok(parsed) = serde_json::from_str::<LastPromptLine>(&line) {
                if parsed.ty == "last-prompt" {
                    if let Some(p) = parsed.last_prompt {
                        let trimmed = p.trim().to_string();
                        if !trimmed.is_empty() {
                            entries.push(Entry::Prompt(trimmed));
                        }
                    }
                }
            }
        }
        if has_compact {
            if let Ok(parsed) = serde_json::from_str::<SystemLine>(&line) {
                if parsed.ty == "system" && parsed.subtype.as_deref() == Some("compact_boundary") {
                    entries.push(Entry::Boundary);
                }
            }
        }
        if has_command_name {
            if let Ok(parsed) = serde_json::from_str::<UserLine>(&line) {
                // Skip the expanded-command body record — we only want the
                // invocation.
                if parsed.ty == "user" && parsed.is_meta != Some(true) {
                    if let Some(msg) = parsed.message {
                        if let Some(content) = msg.content {
                            if let Some(cmd) = extract_slash_command(&content) {
                                entries.push(Entry::Prompt(cmd));
                            }
                        }
                    }
                }
            }
        }
    }

    // Find the last compact boundary; anything at or before it is pre-reset
    // and must not leak into `headline` / `recent`.
    let last_boundary = entries
        .iter()
        .enumerate()
        .rev()
        .find(|(_, e)| matches!(e, Entry::Boundary))
        .map(|(i, _)| i);

    let start_idx = match last_boundary {
        Some(i) => i + 1,
        None => 0,
    };

    // Collect prompts AFTER the boundary, squashing consecutive duplicates
    // (transcript rewrites the same last-prompt many times per turn).
    let mut distinct: Vec<String> = Vec::new();
    for e in &entries[start_idx..] {
        if let Entry::Prompt(s) = e {
            if distinct.last().map(|x| x == s).unwrap_or(false) {
                continue;
            }
            distinct.push(s.clone());
        }
    }

    let headline = distinct.first().cloned();

    // Newest-first, capped at `limit`.
    let mut recent: Vec<(f64, String)> = distinct.into_iter().rev().map(|s| (0.0, s)).collect();
    if recent.len() > limit {
        recent.truncate(limit);
    }

    Ok(Prompts { headline, recent })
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
        writeln!(f, r#"{{"type":"assistant","message":{{"content":"hi"}}}}"#).unwrap();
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
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.recent.len(), 3);
        assert_eq!(out.headline.as_deref(), Some("first"));
        // Newest first.
        assert_eq!(out.recent[0].1, "third");
        assert_eq!(out.recent[1].1, "second");
        assert_eq!(out.recent[2].1, "first");
    }

    #[tokio::test]
    async fn missing_file_is_empty() {
        let out = last_prompts("/nonexistent/path.jsonl", 5).await.unwrap();
        assert!(out.recent.is_empty());
        assert!(out.headline.is_none());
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
        assert_eq!(out.recent.len(), 5);
        assert_eq!(out.recent[0].1, "p19");
        assert_eq!(out.recent[4].1, "p15");
        // Headline is always the FIRST prompt since the last reset, not
        // the oldest in the capped window.
        assert_eq!(out.headline.as_deref(), Some("p0"));
    }

    #[tokio::test]
    async fn parses_slash_command_from_string_content() {
        let mut f = NamedTempFile::new().unwrap();
        writeln!(
            f,
            r#"{{"type":"user","message":{{"role":"user","content":"<command-message>foo</command-message>\n<command-name>/foo</command-name>"}},"uuid":"u1"}}"#
        )
        .unwrap();
        f.flush().unwrap();
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.recent.len(), 1);
        assert_eq!(out.recent[0].1, "/foo");
        assert_eq!(out.headline.as_deref(), Some("/foo"));
    }

    #[tokio::test]
    async fn parses_slash_command_from_array_content() {
        let mut f = NamedTempFile::new().unwrap();
        writeln!(
            f,
            r#"{{"type":"user","message":{{"role":"user","content":[{{"type":"text","text":"<command-name>/bar</command-name>"}}]}},"uuid":"u1"}}"#
        )
        .unwrap();
        f.flush().unwrap();
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.recent.len(), 1);
        assert_eq!(out.recent[0].1, "/bar");
    }

    #[tokio::test]
    async fn skips_is_meta_true_command_body() {
        let mut f = NamedTempFile::new().unwrap();
        // Invocation (NOT meta) — counts.
        writeln!(
            f,
            r##"{{"type":"user","message":{{"role":"user","content":"<command-name>/baz</command-name>"}},"uuid":"u1"}}"##
        )
        .unwrap();
        // Expanded body (isMeta:true) — should be ignored. Use ##-delimited
        // raw string because the `\n` escapes inside make a single-# raw
        // string ambiguous to the lexer.
        writeln!(
            f,
            r##"{{"type":"user","isMeta":true,"message":{{"role":"user","content":[{{"type":"text","text":"# /baz\n\nDo the thing.\n<command-name>/baz</command-name>"}}]}},"uuid":"u2"}}"##
        )
        .unwrap();
        f.flush().unwrap();
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.recent.len(), 1);
        assert_eq!(out.recent[0].1, "/baz");
    }

    #[tokio::test]
    async fn headline_is_first_prompt_after_compact_boundary() {
        let mut f = NamedTempFile::new().unwrap();
        writeln!(f, r#"{{"type":"last-prompt","lastPrompt":"old-one"}}"#).unwrap();
        writeln!(f, r#"{{"type":"last-prompt","lastPrompt":"old-two"}}"#).unwrap();
        writeln!(
            f,
            r#"{{"type":"system","subtype":"compact_boundary","parentUuid":null,"content":"Conversation compacted"}}"#
        )
        .unwrap();
        writeln!(
            f,
            r#"{{"type":"last-prompt","lastPrompt":"fix the auth bug"}}"#
        )
        .unwrap();
        writeln!(f, r#"{{"type":"last-prompt","lastPrompt":"follow-up"}}"#).unwrap();
        f.flush().unwrap();
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.headline.as_deref(), Some("fix the auth bug"));
        assert_eq!(out.recent.len(), 2);
        assert_eq!(out.recent[0].1, "follow-up");
        assert_eq!(out.recent[1].1, "fix the auth bug");
        // Pre-boundary prompts must NOT leak through.
        assert!(!out
            .recent
            .iter()
            .any(|(_, s)| s == "old-one" || s == "old-two"));
    }

    #[tokio::test]
    async fn no_boundary_means_headline_is_first_prompt() {
        let mut f = NamedTempFile::new().unwrap();
        writeln!(f, r#"{{"type":"last-prompt","lastPrompt":"alpha"}}"#).unwrap();
        writeln!(f, r#"{{"type":"last-prompt","lastPrompt":"beta"}}"#).unwrap();
        writeln!(f, r#"{{"type":"last-prompt","lastPrompt":"gamma"}}"#).unwrap();
        f.flush().unwrap();
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.headline.as_deref(), Some("alpha"));
    }

    #[tokio::test]
    async fn slash_command_arg_is_stripped() {
        // `<command-name>/foo arg1 arg2</command-name>` → just `/foo`.
        let mut f = NamedTempFile::new().unwrap();
        writeln!(
            f,
            r#"{{"type":"user","message":{{"role":"user","content":"<command-name>/foo arg1 arg2</command-name>"}},"uuid":"u1"}}"#
        )
        .unwrap();
        f.flush().unwrap();
        let out = last_prompts(&f.path().to_string_lossy(), 5).await.unwrap();
        assert_eq!(out.recent[0].1, "/foo");
    }
}
