//! NOSTROMO headless worker driver — spawn `claude` as a headless streaming-json
//! process and drive it turn-by-turn over stdin/stdout, replacing the pty +
//! screen-scraping model for workers. See `nostromo-v3-phaseC-design.html`.
//!
//! Extracted from `broker/src/headless.rs::HeadlessSession` (MASTER_PLAN S8.1)
//! into a standalone crate so the broker (w1) and the console's Flag XO headless
//! driver (w4) run the byte-for-byte same NDJSON projection + turn-state machine.
//! This crate is deliberately PaneState-free: the broker keeps its own
//! `PaneState` → transcript / state adapters (`*_from_pane`) that call into the
//! pure functions here (`render_transcript`, `headless_state`).
//!
//! Command (proven on claude 2.1.259):
//!   claude -p --input-format stream-json --output-format stream-json
//!          --verbose [--include-partial-messages] normal permission checks
//!
//! Write one `{"type":"user",...}` line per turn to stdin (newline + flush);
//! read NDJSON events from stdout. The `result` event is the turn-complete
//! signal — assert its `is_error`, NOT the process exit code.
//! `normal permission checks` (= default) means the CLI emits
//! zero permission control-requests, so the driver never implements the control
//! protocol and can't wedge on an unanswered prompt.
//!
//! Backpressure: OS pipe buffers are ~64 KB, so stdout AND stderr are drained on
//! their own tasks — writing stdin without concurrently draining stdout
//! deadlocks. Every stdin write is newline-terminated and flushed.
//!
//! The stdout schema is officially undocumented (anthropics/claude-code#24596)
//! and drifts between versions — every event keeps its `raw` JSON and unknown
//! types fall through to `Other`, so nothing is lost to an incomplete
//! projection. Pin the claude version; snapshot real captures per version.

// C1: standalone driver. Some fields (each event's `raw` JSON, `is_turn_end`)
// aren't consumed by every caller — they are deliberately retained so the
// driver's shape is complete for both the broker and the console consumers.
#![allow(dead_code)]

use serde_json::{json, Value};
use std::process::Stdio;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::mpsc;

/// A parsed event projected from one NDJSON stdout line. `raw` keeps the full
/// object so the undocumented, drifting schema never loses data.
#[derive(Debug, Clone)]
pub enum HeadlessEvent {
    /// `system/init` — the session is up; carries id + model + permission mode.
    Init {
        session_id: String,
        model: String,
        permission_mode: String,
    },
    /// An assistant turn: extracted text plus the names of any tool_use blocks.
    Assistant {
        text: String,
        tool_uses: Vec<String>,
        raw: Value,
    },
    /// A `user` message echoed back (tool_result content fed to the model).
    User { raw: Value },
    /// A partial-message text delta (only with `--include-partial-messages`).
    Delta { text: String },
    /// The turn is complete. `is_error` is authoritative (NOT the exit code).
    Result {
        is_error: bool,
        result: Option<String>,
        cost_usd: f64,
        raw: Value,
    },
    /// Undocumented rate-limit/usage event — carries 5h utilization + resetsAt
    /// (the same data the ACCOUNTS panel polls for; free from the stream).
    RateLimit { raw: Value },
    /// Any other/unknown message type — kept verbatim (schema is undocumented).
    Other { kind: String, raw: Value },
}

impl HeadlessEvent {
    /// True for the terminal event of a turn (the driver's "idle/ready" signal).
    pub fn is_turn_end(&self) -> bool {
        matches!(self, HeadlessEvent::Result { .. })
    }
}

/// Parse one NDJSON object into a `HeadlessEvent`. Pure + unit-tested against
/// real captures.
pub fn parse_event(v: &Value) -> HeadlessEvent {
    match v.get("type").and_then(Value::as_str).unwrap_or("") {
        "system" => {
            let sub = v.get("subtype").and_then(Value::as_str).unwrap_or("");
            if sub == "init" {
                HeadlessEvent::Init {
                    session_id: str_at(v, "session_id"),
                    model: str_at(v, "model"),
                    permission_mode: str_at(v, "permissionMode"),
                }
            } else {
                HeadlessEvent::Other {
                    kind: format!("system/{sub}"),
                    raw: v.clone(),
                }
            }
        }
        "assistant" => {
            let (text, tool_uses) = extract_assistant(v);
            HeadlessEvent::Assistant {
                text,
                tool_uses,
                raw: v.clone(),
            }
        }
        "user" => HeadlessEvent::User { raw: v.clone() },
        "stream_event" => HeadlessEvent::Delta {
            text: v
                .pointer("/event/delta/text")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
        },
        "result" => HeadlessEvent::Result {
            is_error: v.get("is_error").and_then(Value::as_bool).unwrap_or(false),
            result: v.get("result").and_then(Value::as_str).map(str::to_string),
            cost_usd: v.get("total_cost_usd").and_then(Value::as_f64).unwrap_or(0.0),
            raw: v.clone(),
        },
        "rate_limit_event" => HeadlessEvent::RateLimit { raw: v.clone() },
        other => HeadlessEvent::Other {
            kind: other.to_string(),
            raw: v.clone(),
        },
    }
}

fn str_at(v: &Value, key: &str) -> String {
    v.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

/// C-T: the semantic worker state derived from the headless event stream — the
/// CLEAN signal /tick uses to categorize a headless worker, in place of the pty
/// screen-scraping tells (spinner glyphs, an empty `❯` box, "context full"
/// warnings) that simply don't exist in a stream-json transcript.
///
///   "starting" — spawned, no events yet (warming up / before the first init)
///   "working"  — a turn is in progress (events after the last completed turn, or
///                events but no completed turn yet). Do NOT nudge — it's productive.
///   "idle"     — the last turn completed ok; awaiting the next turn. This is where
///                /tick DRIVES a headless worker (sends the next turn).
///   "error"    — the last completed turn ended is_error=true. Needs attention.
///
/// The ring is bounded, but state depends only on the TAIL (the last Result and
/// anything after it), which the ring always retains — so ring rollover is safe.
/// The MODEL the headless session is actually running, from the most recent
/// `system/init` event in its NDJSON.
///
/// This is the only place a pane's model exists as structured data. `PaneState` has no
/// model field and the broker emitted `"model"` nowhere, so the Flag Bridge console's
/// crew chips rendered a bare `?` for every pane — the field was never lost in transit,
/// it was never produced.
///
/// The LAST init wins, not the first: a respawn (context overflow, or the stdout-closed
/// path) emits a fresh `system/init`, and after one the earlier value describes a process
/// that no longer exists. Returns `None` when nothing has been captured yet, so an
/// unknown model stays honestly unknown rather than becoming a stale one.
///
/// The value is the model ID as the CLI reports it (`claude-opus-5`), which is the id
/// form `model_relay::extract_model_from_screen` also accepts — not the display form
/// ("Opus 4.8") a pty pane's status line yields. Both are emitted verbatim; nothing here
/// invents a mapping between them.
pub fn headless_model(ndjson_lines: &[&str]) -> Option<String> {
    ndjson_lines
        .iter()
        .rev()
        .map(|l| l.trim())
        .filter(|l| !l.is_empty())
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .map(|v| parse_event(&v))
        .find_map(|e| match e {
            HeadlessEvent::Init { model, .. } if !model.trim().is_empty() => Some(model),
            _ => None,
        })
}

/// The reasoning-effort levels claude reports for `/effort` (the five
/// `--effort` values plus the session-only `ultracode` mode).
pub const EFFORT_LEVELS: [&str; 6] = ["low", "medium", "high", "xhigh", "max", "ultracode"];

/// The effort level named in the result text of an `/effort` slash-command
/// turn: `Set effort level to xhigh (this session only): …` (a change) or
/// `Current effort level: xhigh (…)` (the read-only `/effort current` the term
/// sends as every headless worker's opening turn). `None` for any other text.
pub fn effort_from_result_text(text: &str) -> Option<String> {
    let t = text.trim_start();
    let rest = t
        .strip_prefix("Set effort level to ")
        .or_else(|| t.strip_prefix("Current effort level: "))?;
    let word: String = rest.chars().take_while(|c| c.is_ascii_alphabetic()).collect();
    EFFORT_LEVELS.contains(&word.as_str()).then_some(word)
}

/// The effort level a headless session is running at, from the NEWEST `/effort`
/// result in its NDJSON (see [`effort_from_result_text`]); ordinary model turns
/// are skipped. `None` until an `/effort` turn has completed (or once it has
/// scrolled out of a bounded ring).
pub fn headless_effort(ndjson_lines: &[&str]) -> Option<String> {
    ndjson_lines
        .iter()
        .rev()
        .map(|l| l.trim())
        .filter(|l| !l.is_empty())
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .map(|v| parse_event(&v))
        .find_map(|e| match e {
            HeadlessEvent::Result { result: Some(r), .. } => effort_from_result_text(&r),
            _ => None,
        })
}

pub fn headless_state(ndjson_lines: &[&str]) -> &'static str {
    let events: Vec<HeadlessEvent> = ndjson_lines
        .iter()
        .map(|l| l.trim())
        .filter(|l| !l.is_empty())
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .map(|v| parse_event(&v))
        .collect();
    if events.is_empty() {
        return "starting";
    }
    match events.iter().rposition(HeadlessEvent::is_turn_end) {
        // Events exist but no turn has completed → the first turn is running.
        None => "working",
        Some(idx) => {
            // A turn-shaped event AFTER the last Result = a new turn in progress.
            let new_turn = events[idx + 1..].iter().any(|e| {
                matches!(
                    e,
                    HeadlessEvent::Init { .. }
                        | HeadlessEvent::Assistant { .. }
                        | HeadlessEvent::Delta { .. }
                        | HeadlessEvent::User { .. }
                )
            });
            if new_turn {
                return "working";
            }
            match &events[idx] {
                HeadlessEvent::Result { is_error: true, .. } => "error",
                _ => "idle",
            }
        }
    }
}

/// C2b: render a compact, readable transcript from NDJSON lines, for
/// `read_screen` on a headless pane (the controller reads it to categorize
/// state — it is NOT a byte-for-byte mirror). Reuses `parse_event`. Skips
/// partials + rate-limit noise.
pub fn render_transcript(ndjson_lines: &[&str]) -> String {
    let mut out = String::new();
    for line in ndjson_lines {
        let l = line.trim();
        if l.is_empty() {
            continue;
        }
        let Ok(v) = serde_json::from_str::<Value>(l) else {
            continue;
        };
        match parse_event(&v) {
            HeadlessEvent::Init {
                session_id, model, ..
            } => out.push_str(&format!("[init] session={session_id} model={model}\n")),
            HeadlessEvent::Assistant {
                text, tool_uses, ..
            } => {
                if !text.trim().is_empty() {
                    out.push_str(&format!("\u{25b8} assistant: {}\n", text.trim()));
                }
                for t in tool_uses {
                    out.push_str(&format!("  \u{2699} {t}\n"));
                }
            }
            HeadlessEvent::User { .. } => out.push_str("  \u{21b3} tool_result\n"),
            HeadlessEvent::Result {
                is_error,
                result,
                cost_usd,
                ..
            } => {
                let tail = result
                    .as_deref()
                    .map(|r| format!(" \u{2014} {}", r.chars().take(80).collect::<String>()))
                    .unwrap_or_default();
                out.push_str(&format!(
                    "[result] {} ${cost_usd:.4}{tail}\n",
                    if is_error { "ERROR" } else { "ok" }
                ));
            }
            // Partials + rate-limit are transcript noise; skip.
            HeadlessEvent::Delta { .. }
            | HeadlessEvent::RateLimit { .. }
            | HeadlessEvent::Other { .. } => {}
        }
    }
    out
}

/// Extract concatenated text + tool_use names from an assistant message's
/// `content` blocks. `content` may be a string or an array of blocks.
fn extract_assistant(v: &Value) -> (String, Vec<String>) {
    let mut text = String::new();
    let mut tools = Vec::new();
    match v.pointer("/message/content") {
        Some(Value::String(s)) => text.push_str(s),
        Some(Value::Array(blocks)) => {
            for b in blocks {
                match b.get("type").and_then(Value::as_str) {
                    Some("text") => {
                        if let Some(t) = b.get("text").and_then(Value::as_str) {
                            text.push_str(t);
                        }
                    }
                    Some("tool_use") => {
                        if let Some(n) = b.get("name").and_then(Value::as_str) {
                            tools.push(n.to_string());
                        }
                    }
                    _ => {}
                }
            }
        }
        _ => {}
    }
    (text, tools)
}

/// Build the `claude` argv (everything after the program name) for a headless
/// session. `normal permission checks` is ALWAYS present so the session
/// never hangs on a permission prompt; `disallowed_tools`, when non-empty, adds
/// `--disallowedTools <comma-joined>`, which composes with bypass-permissions to
/// CODE-ENFORCE a tool deny-list (the Flag XO confinement: under
/// `normal permission checks` a settings.json deny-list is otherwise inert,
/// because the CLI emits no permission control-requests). Extracted as a pure fn
/// so the spawn argv is unit-testable without spawning `claude`.
pub fn build_claude_args(partial: bool, disallowed_tools: &[&str]) -> Vec<String> {
    let mut args = vec![
        "-p".to_string(),
        "--input-format".to_string(),
        "stream-json".to_string(),
        "--output-format".to_string(),
        "stream-json".to_string(),
        "--verbose".to_string(),
    ];
    if partial {
        args.push("--include-partial-messages".to_string());
    }
    // Keep normal CLI permissions in review mode.
    if !disallowed_tools.is_empty() {
        args.push("--disallowedTools".to_string());
        args.push(disallowed_tools.join(","));
    }
    args
}

/// A live headless `claude` worker process. Drop kills the child.
pub struct HeadlessSession {
    child: Child,
    stdin: Option<ChildStdin>,
    /// Parsed events from stdout, in order. Yields `None` when stdout closes
    /// (the process exited or its stream ended).
    pub events: mpsc::UnboundedReceiver<HeadlessEvent>,
}

impl HeadlessSession {
    /// Spawn `claude` headless in `cwd`. `partial` toggles
    /// `--include-partial-messages` (D2: on for the visible worker only). Workers
    /// use this — full tool access; no `--disallowedTools`.
    pub async fn spawn(cwd: &str, partial: bool) -> anyhow::Result<Self> {
        Self::spawn_with_disallowed(cwd, partial, &[]).await
    }

    /// As [`Self::spawn`], but code-enforce a tool deny-list via `--disallowedTools`
    /// (composes with `normal permission checks`). The Flag XO uses this so its
    /// shipped `settings.json` deny-list is actually enforced under bypass permissions
    /// (defense-in-depth; OS confinement remains the primary boundary). Pass an empty
    /// slice for the normal worker behaviour.
    pub async fn spawn_with_disallowed(
        cwd: &str,
        partial: bool,
        disallowed_tools: &[&str],
    ) -> anyhow::Result<Self> {
        if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_WORKERS").as_deref() == Ok("1")) {
            anyhow::bail!("review worker launches are off");
        }
        let agent_dir = std::env::var_os("NOSTROMO_REVIEW_AGENT_DIR")
            .map(std::path::PathBuf::from)
            .unwrap_or_else(|| std::path::PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join(".nostromo-review-agent"));
        if !agent_dir.is_absolute() { anyhow::bail!("Use an absolute review agent directory"); }
        let mut cmd = Command::new("claude");
        cmd.env("CLAUDE_CONFIG_DIR", &agent_dir)
           .env("CLAUDE_SECURESTORAGE_CONFIG_DIR", &agent_dir)
           .env_remove("ANTHROPIC_API_KEY")
           .env_remove("ANTHROPIC_AUTH_TOKEN")
           .env_remove("CLAUDE_CODE_OAUTH_TOKEN");
        cmd.args(build_claude_args(partial, disallowed_tools))
            .current_dir(cwd)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        let mut child = cmd.spawn().map_err(|e| anyhow::anyhow!("spawn claude: {e}"))?;
        let stdin = child.stdin.take();
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| anyhow::anyhow!("no stdout"))?;
        let stderr = child
            .stderr
            .take()
            .ok_or_else(|| anyhow::anyhow!("no stderr"))?;

        let (tx, rx) = mpsc::unbounded_channel();
        // stdout: NDJSON line reader → parsed events.
        tokio::spawn(async move {
            let mut lines = BufReader::new(stdout).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                let l = line.trim();
                if l.is_empty() {
                    continue;
                }
                if let Ok(v) = serde_json::from_str::<Value>(l) {
                    if tx.send(parse_event(&v)).is_err() {
                        break; // receiver dropped
                    }
                }
            }
        });
        // stderr: drain (logs/warnings, not protocol) so it never fills the pipe.
        tokio::spawn(async move {
            let mut lines = BufReader::new(stderr).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                if !line.trim().is_empty() {
                    tracing::debug!("headless stderr: {line}");
                }
            }
        });

        Ok(Self {
            child,
            stdin,
            events: rx,
        })
    }

    /// The child's OS pid **and** whether it is still running, as one call.
    ///
    /// These are deliberately not two accessors. `Child::try_wait` reaps on success and
    /// flips the handle to `FusedChild::Done`, after which `Child::id()` returns `None` —
    /// so the obvious `(alive(), pid())` pairing loses the pid on *exactly* the sample
    /// that reports the death, which is the one sample a heartbeat needs it on. Reading
    /// the id first makes that mis-ordering unrepresentable at the call site.
    ///
    /// Non-blocking. `try_wait` neither blocks nor drops stdin; an `Err` is reported as
    /// not-alive rather than swallowed, since a child we can no longer interrogate is not
    /// one we should report as healthy.
    pub fn child_status(&mut self) -> (Option<u32>, bool) {
        let pid = self.child.id();
        let alive = matches!(self.child.try_wait(), Ok(None));
        (pid, alive)
    }

    /// Write one user turn to stdin (newline-terminated + flushed).
    pub async fn send_turn(&mut self, text: &str) -> anyhow::Result<()> {
        let stdin = self
            .stdin
            .as_mut()
            .ok_or_else(|| anyhow::anyhow!("stdin closed"))?;
        let msg = json!({
            "type": "user",
            "message": { "role": "user", "content": text },
            "parent_tool_use_id": null,
        });
        let mut line = serde_json::to_vec(&msg)?;
        line.push(b'\n');
        stdin.write_all(&line).await?;
        stdin.flush().await?;
        Ok(())
    }

    /// Graceful stop: close stdin (EOF → natural exit), wait ~5 s, then kill.
    /// Never SIGTERM mid-turn — that leaves an unfinished, resumable turn.
    pub async fn stop(mut self) {
        self.stdin.take(); // drop → EOF on the child's stdin
        if tokio::time::timeout(Duration::from_secs(5), self.child.wait())
            .await
            .is_err()
        {
            let _ = self.child.start_kill();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // ---- flagxo tool confinement: the spawn argv (build_claude_args) ----
    #[test]
    fn worker_spawn_argv_has_no_disallowed_tools() {
        // A worker passes an empty deny-list — full tool access, so NO
        // `--disallowedTools`; bypass-permissions is still present so it never hangs.
        let args = build_claude_args(false, &[]);
        assert!(
            !args.iter().any(|a| a.contains("skip-permissions")),
            "workers retain CLI approval checks"
        );
        assert!(
            !args.iter().any(|a| a == "--disallowedTools"),
            "a normal worker spawn does NOT restrict tools"
        );
    }

    #[test]
    fn flagxo_spawn_argv_enforces_the_deny_list() {
        // The Flag XO passes its deny-list — the argv must carry `--disallowedTools`
        // with those tools, composed with (not replacing) bypass-permissions.
        let args = build_claude_args(false, &["Bash", "WebFetch", "WebSearch"]);
        let i = args
            .iter()
            .position(|a| a == "--disallowedTools")
            .expect("flagxo argv includes --disallowedTools");
        assert_eq!(
            args[i + 1], "Bash,WebFetch,WebSearch",
            "the three denied tools follow the flag, comma-joined"
        );
        assert!(
            !args.iter().any(|a| a.contains("skip-permissions")),
            "tool restrictions retain CLI approval checks"
        );
    }

    // ---- C-T: headless_state derivation ----
    fn line(v: Value) -> String {
        v.to_string()
    }

    #[test]
    fn state_starting_when_no_events() {
        assert_eq!(headless_state(&[]), "starting");
        assert_eq!(headless_state(&["", "  "]), "starting");
    }

    #[test]
    fn state_working_when_turn_running_with_no_result_yet() {
        let init = line(json!({"type":"system","subtype":"init","session_id":"s","model":"m"}));
        let asst = line(json!({"type":"assistant","message":{"content":[{"type":"text","text":"hi"}]}}));
        let lines = [init.as_str(), asst.as_str()];
        assert_eq!(headless_state(&lines), "working");
    }

    #[test]
    fn state_idle_after_a_clean_result() {
        let init = line(json!({"type":"system","subtype":"init","session_id":"s","model":"m"}));
        let asst = line(json!({"type":"assistant","message":{"content":[{"type":"text","text":"done"}]}}));
        let res = line(json!({"type":"result","is_error":false,"total_cost_usd":0.0,"result":"ok"}));
        let lines = [init.as_str(), asst.as_str(), res.as_str()];
        assert_eq!(headless_state(&lines), "idle");
    }

    #[test]
    fn state_error_when_last_result_is_error() {
        let res = line(json!({"type":"result","is_error":true,"total_cost_usd":0.0}));
        let lines = [res.as_str()];
        assert_eq!(headless_state(&lines), "error");
    }

    #[test]
    fn state_working_when_a_new_turn_started_after_a_result() {
        let res = line(json!({"type":"result","is_error":false,"total_cost_usd":0.0,"result":"ok"}));
        let init2 = line(json!({"type":"system","subtype":"init","session_id":"s","model":"m"}));
        let lines = [res.as_str(), init2.as_str()];
        assert_eq!(headless_state(&lines), "working");
    }

    #[test]
    fn state_idle_ignores_a_trailing_rate_limit_after_a_result() {
        // A rate-limit notice while idle does NOT mean a turn is running.
        let res = line(json!({"type":"result","is_error":false,"total_cost_usd":0.0,"result":"ok"}));
        let rl = line(json!({"type":"rate_limit_event","foo":1}));
        let lines = [res.as_str(), rl.as_str()];
        assert_eq!(headless_state(&lines), "idle");
    }

    #[test]
    fn state_matches_the_real_two_turn_worker_transcript() {
        // Two completed $0 slash-command turns (an `/effort` confirm, then a
        // `/model` confirm) → idle. Synthetic, modelled on the live sampleproject
        // shape; the effort level is the launch default (xhigh).
        let mk = |m: &str| {
            vec![
                line(json!({"type":"system","subtype":"init","session_id":"672f2ad0","model":"claude-opus-4-8"})),
                line(json!({"type":"assistant","message":{"content":[{"type":"text","text":m}]}})),
                line(json!({"type":"result","is_error":false,"total_cost_usd":0.0,"result":m})),
            ]
        };
        let mut owned: Vec<String> = vec![];
        owned.extend(mk("Set effort level to xhigh"));
        owned.extend(mk("Set model to Opus 4.8"));
        let lines: Vec<&str> = owned.iter().map(String::as_str).collect();
        assert_eq!(headless_state(&lines), "idle");
    }

    #[test]
    fn effort_from_result_text_reads_both_effort_replies() {
        // Real 2.1.280 result texts (captured 2026-09-23/24).
        assert_eq!(
            effort_from_result_text(
                "Current effort level: xhigh (Deeper reasoning than high, just below maximum (Fable 5, Opus 4.7+, Sonnet 5))"
            ),
            Some("xhigh".into())
        );
        assert_eq!(
            effort_from_result_text(
                "Set effort level to high (this session only): Comprehensive implementation"
            ),
            Some("high".into())
        );
        assert_eq!(
            effort_from_result_text(
                "Set effort level to ultracode (this session only): xhigh + dynamic workflow orchestration"
            ),
            Some("ultracode".into())
        );
        assert_eq!(effort_from_result_text("Set model to Opus 4.8"), None);
        assert_eq!(effort_from_result_text("Set effort level to bogus"), None);
        assert_eq!(effort_from_result_text("done"), None);
    }

    #[test]
    fn headless_effort_is_the_newest_effort_result_skipping_model_turns() {
        let res = |m: &str| {
            line(json!({"type":"result","is_error":false,"total_cost_usd":0.0,"result":m}))
        };
        let a = res("Current effort level: xhigh (…)");
        let b = res("Set effort level to medium (this session only): …");
        let c = res("here is the answer to your question");
        assert_eq!(headless_effort(&[a.as_str()]), Some("xhigh".into()));
        // newest effort result wins; a later ordinary model turn is skipped
        assert_eq!(
            headless_effort(&[a.as_str(), b.as_str(), c.as_str()]),
            Some("medium".into())
        );
        assert_eq!(headless_effort(&[c.as_str()]), None);
        assert_eq!(headless_effort(&[]), None);
    }

    // Golden captures from a REAL claude 2.1.259 turn (Phase C PoC), so the
    // parser is tested against the actual wire shapes, not doc guesses.
    #[test]
    fn parse_init() {
        let v = json!({
            "type": "system", "subtype": "init",
            "session_id": "9cd7c6f7-bfbf-49a1-acd3-217dd6a6b17f",
            "model": "claude-opus-4-8", "permissionMode": "default",
            "cwd": "/tmp/x", "tools": ["Bash", "Read"]
        });
        match parse_event(&v) {
            HeadlessEvent::Init { session_id, model, permission_mode } => {
                assert_eq!(session_id, "9cd7c6f7-bfbf-49a1-acd3-217dd6a6b17f");
                assert_eq!(model, "claude-opus-4-8");
                assert_eq!(permission_mode, "default");
            }
            e => panic!("expected Init, got {e:?}"),
        }
    }

    #[test]
    fn parse_assistant_text_and_tools() {
        let v = json!({
            "type": "assistant",
            "message": { "content": [
                { "type": "text", "text": "PONG" },
                { "type": "tool_use", "name": "Bash", "input": {} }
            ]}
        });
        match parse_event(&v) {
            HeadlessEvent::Assistant { text, tool_uses, .. } => {
                assert_eq!(text, "PONG");
                assert_eq!(tool_uses, vec!["Bash".to_string()]);
            }
            e => panic!("expected Assistant, got {e:?}"),
        }
    }

    #[test]
    fn parse_result_is_the_turn_end() {
        let v = json!({
            "type": "result", "subtype": "success", "is_error": false,
            "result": "PONG", "total_cost_usd": 0.087962,
            "session_id": "5bd032e4", "permission_denials": []
        });
        let ev = parse_event(&v);
        assert!(ev.is_turn_end(), "result must signal turn end");
        match ev {
            HeadlessEvent::Result { is_error, result, cost_usd, .. } => {
                assert!(!is_error);
                assert_eq!(result.as_deref(), Some("PONG"));
                assert!((cost_usd - 0.087962).abs() < 1e-9);
            }
            e => panic!("expected Result, got {e:?}"),
        }
    }

    #[test]
    fn parse_delta_and_rate_limit_and_unknown() {
        let d = json!({"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Hel"}}});
        assert!(matches!(parse_event(&d), HeadlessEvent::Delta { text } if text == "Hel"));

        // The undocumented type the live capture surfaced.
        let rl = json!({"type":"rate_limit_event","rate_limit_info":{"rateLimitType":"five_hour"}});
        assert!(matches!(parse_event(&rl), HeadlessEvent::RateLimit { .. }));

        // An unknown future type must fall through, not panic or drop.
        let u = json!({"type":"some_future_thing","x":1});
        assert!(matches!(parse_event(&u), HeadlessEvent::Other { kind, .. } if kind == "some_future_thing"));
    }

    #[test]
    fn render_transcript_is_readable() {
        let lines = vec![
            r#"{"type":"system","subtype":"init","session_id":"abc","model":"opus"}"#,
            r#"{"type":"assistant","message":{"content":[{"type":"text","text":"Running the tests."},{"type":"tool_use","name":"Bash"}]}}"#,
            r#"{"type":"stream_event","event":{"delta":{"text":"noise"}}}"#, // partials skipped
            r#"{"type":"rate_limit_event","rate_limit_info":{}}"#,           // noise skipped
            "",                                                              // blank skipped
            r#"garbage-not-json"#,                                           // tolerated
            r#"{"type":"result","subtype":"success","is_error":false,"result":"done","total_cost_usd":0.12}"#,
        ];
        let t = render_transcript(&lines);
        assert!(t.contains("[init] session=abc model=opus"), "init: {t}");
        assert!(t.contains("assistant: Running the tests."), "assistant: {t}");
        assert!(t.contains("Bash"), "tool: {t}");
        assert!(t.contains("[result] ok $0.1200"), "result: {t}");
        assert!(!t.contains("noise"), "partials must be skipped: {t}");
    }

    #[test]
    fn assistant_content_may_be_a_bare_string() {
        let v = json!({"type":"assistant","message":{"content":"hi there"}});
        match parse_event(&v) {
            HeadlessEvent::Assistant { text, tool_uses, .. } => {
                assert_eq!(text, "hi there");
                assert!(tool_uses.is_empty());
            }
            e => panic!("expected Assistant, got {e:?}"),
        }
    }

    // ---- the model a headless pane is actually running ---------------------------
    //
    // The Flag Bridge crew chips rendered a bare `?` on every pane. The field was never
    // lost in transit — it was never produced. `system/init` is the only place a pane's
    // model exists as structured data.

    #[test]
    fn headless_model_reads_the_init_event() {
        let lines = vec![
            r#"{"type":"system","subtype":"init","session_id":"s","model":"claude-opus-5","permissionMode":"default"}"#,
            r#"{"type":"assistant","message":{"content":[{"type":"text","text":"hi"}]}}"#,
        ];
        assert_eq!(headless_model(&lines), Some("claude-opus-5".to_string()));
    }

    #[test]
    fn the_last_init_wins_because_a_respawn_replaces_the_process() {
        // A respawn (context overflow, or stdout closing) emits a fresh init. After one,
        // the earlier value describes a process that no longer exists — reporting it
        // would be a confidently wrong model rather than an unknown one.
        let lines = vec![
            r#"{"type":"system","subtype":"init","model":"claude-sonnet-5"}"#,
            r#"{"type":"result","is_error":false,"total_cost_usd":0.01}"#,
            r#"{"type":"system","subtype":"init","model":"claude-opus-5"}"#,
        ];
        assert_eq!(headless_model(&lines), Some("claude-opus-5".to_string()));
    }

    #[test]
    fn an_unknown_model_stays_none_rather_than_becoming_empty_or_stale() {
        // None lets the chip keep its honest "?". Some("") would render a blank badge,
        // which reads as "no model" rather than "not reported yet".
        assert_eq!(headless_model(&[]), None);
        assert_eq!(headless_model(&[r#"{"type":"assistant"}"#]), None);
        // An init with a blank model must not count.
        assert_eq!(headless_model(&[r#"{"type":"system","subtype":"init","model":"  "}"#]), None);
        // Garbage lines are skipped, not panicked on — this is remote data.
        assert_eq!(headless_model(&["not json", "", "{"]), None);
    }

    #[test]
    fn a_blank_init_does_not_shadow_an_earlier_real_one() {
        // Scanning bottom-up, a later init with no model must fall through to the last
        // one that had a value rather than erasing it.
        let lines = vec![
            r#"{"type":"system","subtype":"init","model":"claude-opus-5"}"#,
            r#"{"type":"system","subtype":"init","model":""}"#,
        ];
        assert_eq!(headless_model(&lines), Some("claude-opus-5".to_string()));
    }
}
