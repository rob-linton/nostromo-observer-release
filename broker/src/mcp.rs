//! MCP server. Exposes the same data as the HTTP routes but as typed MCP
//! tools so the controller's Claude Code session gets first-class typed tool
//! calls rather than `Bash + curl`. Mounted at `/mcp` (streamable HTTP).

use crate::audit::{blake3_hex, AuditKind, AuditRow};
use crate::bus::{self, BusTarget};
use crate::error::GuardRejection;
use crate::registry::{check_send_guards, PaneId, Role, ServerToTerm};
use crate::state::AppState;
use crate::time_util::now_millis;

use rmcp::{
    handler::server::{router::tool::ToolRouter, wrapper::Parameters},
    model::*,
    schemars, tool, tool_handler, tool_router, ErrorData as McpError, ServerHandler,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::atomic::Ordering;

#[derive(Clone)]
pub struct TermBroker {
    state: AppState,
    // Populated and consumed by the `#[tool_router]` / `#[tool_handler]`
    // macros via codegen; rustc can't see through the macro so it flags
    // this as unread.
    #[allow(dead_code)]
    tool_router: ToolRouter<TermBroker>,
}

#[derive(Debug, Default, Deserialize, schemars::JsonSchema)]
pub struct ListPanesArgs {
    /// Filter by role: "worker" (default), "controller", or "all".
    #[serde(default)]
    pub role_filter: Option<String>,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct PaneIdArg {
    pub pane_id: String,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct ScrollbackArgs {
    pub pane_id: String,
    /// Number of lines to return (default 200).
    #[serde(default)]
    pub lines: Option<usize>,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SendInputArgs {
    pub pane_id: String,
    pub text: String,
    /// If true (default), append a newline after `text` so it's submitted.
    #[serde(default = "default_true")]
    pub press_enter: bool,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SendControlArgs {
    pub pane_id: String,
    /// One of "C-c", "C-d", "esc", "enter".
    pub key: String,
    /// H7 (S4.3): acknowledge that a second `C-c` to a pane within 5 s would EXIT
    /// Claude Code; required to send that second C-c (else refused
    /// `double-ctrl-c`). Default false.
    #[serde(default)]
    pub confirm_exit: bool,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SetPausedArgs {
    pub pane_id: String,
    pub paused: bool,
    #[serde(default)]
    pub reason: Option<String>,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct PublishBusArgs {
    /// Target: "broadcast" (all worker panes), a pane_id, or a label.
    pub to: String,
    /// Short event kind, e.g. "git_push", "memory_new", "heads_up".
    pub kind: String,
    /// The coordination message. Delivered into the target pane(s) as a
    /// `[bus]`-prefixed line and submitted, so the receiving Claude reads it.
    pub payload: String,
}

#[derive(Debug, Default, Deserialize, schemars::JsonSchema)]
pub struct ReadBusArgs {
    /// Return only events with id greater than this (default 0 = all in ring).
    #[serde(default)]
    pub since_id: Option<u64>,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SetTopicArgs {
    pub pane_id: String,
    /// A short clear-English description of what this pane is working on.
    pub topic: String,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SetHarnessSummaryArgs {
    /// The `nostromo.harness-summary/1` document, as a JSON string. Validated
    /// (schema id, <= 64 KB total, <= 2 KB per string) before it is stored.
    pub summary_json: String,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct AskOperatorArgs {
    /// The question in plain English, with enough context to decide without the terminal.
    pub question: String,
    /// `"high"` or `"routine"`.
    pub severity: String,
    /// Optional: a full plain-English CONTEXT paragraph shown ABOVE the question in the
    /// console — the situation, why it's asked, and what each choice implies — so the
    /// operator can decide without the terminal. Empty → the console omits it.
    #[serde(default)]
    pub context: Option<String>,
    /// Optional JSON array of `{key,label,effect,recommended?}` choices, as a string. Put the
    /// PREFERRED option first and flag it `"recommended":true` — the console badges it.
    #[serde(default)]
    pub options_json: Option<String>,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct QuestionIdArgs {
    /// The fully-qualified question id, e.g. `DALLAS-q17`; for `withdraw_question` also a spooled
    /// ask's id (`spool-<n>`). The parameter is always named `id`.
    pub id: String,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct AnswerQuestionArgs {
    /// The fully-qualified question id.
    pub id: String,
    /// The answer text.
    pub text: String,
    /// For a `high`-severity question, the operator's words quoted verbatim — must
    /// be present in the XO pane's text ring (the keystroke oracle).
    #[serde(default)]
    pub quoted_operator_text: Option<String>,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct PollAnswersArgs {}

/// A success `CallToolResult` carrying `v` as JSON text.
fn tool_ok(v: serde_json::Value) -> CallToolResult {
    CallToolResult::success(vec![Content::text(v.to_string())])
}

/// A `{ok:false,error}` result (returned as `success` so the controller parses
/// the JSON rather than getting an opaque tool error — matches set_harness_summary).
fn tool_err(msg: impl Into<String>) -> CallToolResult {
    CallToolResult::success(vec![Content::text(
        json!({"ok": false, "error": msg.into()}).to_string(),
    )])
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SlackSendArgs {
    /// Channel name (with or without '#') or a channel id.
    pub channel: String,
    /// The message text.
    pub text: String,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SlackPollArgs {
    /// Channel name (with or without '#') or a channel id.
    pub channel: String,
    /// Only return messages newer than this Slack ts (a prior poll's latest_ts).
    #[serde(default)]
    pub since_ts: Option<String>,
    /// Max messages to return (default 30, clamped 1..200).
    #[serde(default)]
    pub limit: Option<u32>,
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Default, Deserialize, schemars::JsonSchema)]
pub struct ListSlotsArgs {}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SpawnWorkerArgs {
    /// Absolute worker directory. Must be an allocated slot (see list_slots)
    /// when any slots are configured.
    pub cwd: String,
    /// Optional display label; defaults to the slot's label / basename(cwd).
    #[serde(default)]
    pub label: Option<String>,
    /// Start the worker with its window hidden (B5). Defaults to true — the
    /// managed fleet runs workers hidden; pass false to spawn visible.
    #[serde(default)]
    pub hidden: Option<bool>,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct StopWorkerArgs {
    /// pane_id of the worker to stop.
    pub pane_id: String,
}

#[derive(Debug, Deserialize, schemars::JsonSchema)]
pub struct SetWorkerVisibleArgs {
    /// pane_id of the worker whose window to hide/show.
    pub pane_id: String,
    /// true = show the window, false = hide it (pty + WS stay alive).
    pub visible: bool,
}

#[tool_router]
impl TermBroker {
    pub fn new(state: AppState) -> Self {
        Self {
            state,
            tool_router: Self::tool_router(),
        }
    }

    #[tool(
        description = "List active term panes. role_filter: 'worker' (default) | 'controller' | 'all'. Returns pane_id, role, label, cwd, cols, rows, ready, paused, headless, user_active, last_activity_at, idle_for_secs, dropped_output_frames, connected, bus_subscribed, last_bus_ack_id. For a headless (Phase C stream-json) worker — `headless:true` — also returns `headless_state`: the clean event-derived state 'starting' | 'working' | 'idle' | 'error' (idle = last turn done, awaiting the next → drive it; working = a turn is in flight → leave it; error = last turn is_error). Use headless_state to categorize a headless worker INSTEAD of screen-scraping pty tells (a stream-json worker has no spinner, no ❯ box, no context-full line)."
    )]
    async fn list_panes(
        &self,
        Parameters(args): Parameters<ListPanesArgs>,
    ) -> Result<CallToolResult, McpError> {
        // `role_filter` keys on the frozen wire values plus the literal `all`.
        let raw = args.role_filter.as_deref().unwrap_or(Role::Worker.wire());
        let filter = if raw == "all" {
            None
        } else {
            match Role::from_wire(raw) {
                Some(r) => Some(r),
                None => {
                    return Err(McpError::invalid_params(
                        format!("unknown role_filter '{raw}'"),
                        None,
                    ));
                }
            }
        };
        let panes = self.state.registry.list_with_role(filter);
        let mut arr: Vec<Value> = Vec::with_capacity(panes.len());
        for p in &panes {
            let ua_until = p.user_active_until_ms.load(Ordering::Relaxed);
            let headless = p.headless.load(Ordering::Relaxed);
            let mut obj = json!({
                "pane_id": p.pane_id.to_string(),
                "role": role_str(p.role),
                "label": p.label,
                "cwd": p.cwd,
                "cols": p.cols.load(Ordering::Relaxed),
                "rows": p.rows.load(Ordering::Relaxed),
                "ready": p.ready.load(Ordering::Relaxed),
                "paused": p.paused.load(Ordering::Relaxed),
                "headless": headless,
                "user_active": ua_until > now_millis(),
                // H7 (S4.3): /tick treats console_active like user_active.
                "console_active": p.is_console_active(),
                "last_activity_at_ms": p.last_activity_at_ms.load(Ordering::Relaxed),
                "idle_for_secs": ((now_millis() - p.last_activity_at_ms.load(Ordering::Relaxed)) / 1000).max(0),
                "dropped_output_frames": p.dropped_output_frames.load(Ordering::Relaxed),
                "connected": p.is_connected(),
                "bus_subscribed": p.is_connected(),
                "last_bus_ack_id": p.last_bus_ack_id.load(Ordering::Relaxed),
            });
            // C-T: for a headless worker, the clean event-derived state /tick uses
            // to categorize it (starting/working/idle/error) — no screen-scraping.
            if headless {
                obj["headless_state"] =
                    json!(crate::headless::headless_state_from_pane(p).await);
            }
            arr.push(obj);
        }
        Ok(CallToolResult::success(vec![Content::text(
            serde_json::to_string(&arr).unwrap_or_else(|_| "[]".into()),
        )]))
    }

    #[tool(
        description = "Read the recent screen of a pane as plain text — the on-screen viewport PLUS preceding scrollback, up to ~200 lines (the term ships each snapshot as viewport+scrollback, and if a snapshot is momentarily shorter this tops up from the scrollback ring). Returns two content blocks: a JSON metadata header ({pane_id, cols, rows}) and the screen text itself, with REAL newlines (not JSON-escaped `\\n` literals). For a HEADLESS (Phase C stream-json) worker there is no pty screen — this returns a compact rendered TRANSCRIPT of its event stream ([init]/assistant/[result] lines), NOT a viewport; use it to compose a specific nudge, but categorize the worker from `headless_state` (list_panes/get_pane_status), not by scraping this text."
    )]
    async fn read_screen(
        &self,
        Parameters(args): Parameters<PaneIdArg>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        // C2b: a headless worker's "screen" is a transcript rendered from the
        // NDJSON it shipped (there is no pty screen). Return that directly.
        let mut text = if pane.headless.load(Ordering::Relaxed) {
            crate::headless::transcript_from_pane(&pane).await
        } else {
            pane.screen_text.lock().await.clone()
        };
        // Guarantee at least SCREEN_MIN_LINES lines so the controller always
        // sees real history, not just the ~30-50 on-screen rows. The term ships
        // each snapshot as viewport+scrollback (serializeRecent, up to ~200
        // lines), so screen_text is normally already ~200 lines; only top up
        // from the scrollback ring if a snapshot is momentarily shorter (warm-up
        // before scrollback has accumulated, or a pane that ships viewport-only).
        // (Headless transcripts skip this — the transcript IS the content.)
        const SCREEN_MIN_LINES: usize = 200;
        let cur_lines = text.lines().count();
        if !pane.headless.load(Ordering::Relaxed) && cur_lines < SCREEN_MIN_LINES {
            let ring = pane.ring_text.lock().await;
            let scroll = ring
                .last_n(SCREEN_MIN_LINES)
                .into_iter()
                .cloned()
                .collect::<Vec<_>>();
            if scroll.len() > cur_lines {
                text = scroll.join("\n");
            }
        }
        let meta = json!({
            "pane_id": pane.pane_id.to_string(),
            "cols": pane.cols.load(Ordering::Relaxed),
            "rows": pane.rows.load(Ordering::Relaxed),
        })
        .to_string();
        // Two content blocks so neither has to be JSON-escaped:
        //   1. metadata (a small one-line JSON the controller can parse)
        //   2. raw screen text (real \n bytes, box-drawing chars, etc.)
        // Previously we wrapped both into one JSON-encoded string, which
        // turned every actual newline into the literal `\n` sequence in
        // the controller's display and similarly munged Latin-extended /
        // box-drawing code points into `\uXXXX` escapes.
        Ok(CallToolResult::success(vec![
            Content::text(meta),
            Content::text(text),
        ]))
    }

    #[tool(
        description = "Read the last N lines of a pane's scrollback (default 200). Returns two content blocks: JSON metadata ({pane_id, total_lines_available}) and the scrollback text with real newlines. For a HEADLESS worker this is the full rendered event TRANSCRIPT (tailed to N lines), since a stream-json worker has no pty text ring."
    )]
    async fn read_scrollback(
        &self,
        Parameters(args): Parameters<ScrollbackArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        let want = args.lines.unwrap_or(200);
        // C-T: a headless worker ships NDJSON to `ring_raw` (via Output frames) and
        // sends NO `Screen` frames, so `ring_text` is EMPTY for it. Render the full
        // transcript from `ring_raw` instead (same source as read_screen) — without
        // this, scrollback of a headless pane is blank and starves /super-tick's
        // plan-fidelity audit.
        let (text, total) = if pane.headless.load(Ordering::Relaxed) {
            let t = crate::headless::transcript_from_pane(&pane).await;
            let n = t.lines().count();
            // Honor `want` by tailing the rendered transcript.
            let tail = t
                .lines()
                .rev()
                .take(want)
                .collect::<Vec<_>>()
                .into_iter()
                .rev()
                .collect::<Vec<_>>()
                .join("\n");
            (tail, n)
        } else {
            let ring = pane.ring_text.lock().await;
            let total = ring.len();
            let text = ring
                .last_n(want)
                .into_iter()
                .cloned()
                .collect::<Vec<_>>()
                .join("\n");
            (text, total)
        };
        let meta = json!({
            "pane_id": pane.pane_id.to_string(),
            "total_lines_available": total,
        })
        .to_string();
        Ok(CallToolResult::success(vec![
            Content::text(meta),
            Content::text(text),
        ]))
    }

    #[tool(
        description = "Send text into a worker pane. For a pty worker it's typed as keystrokes (press_enter defaults to true). For a HEADLESS (Phase C stream-json) worker it is a single user TURN written to claude's stdin — it auto-submits, so press_enter is IGNORED and you must NOT follow it with send_control(enter). Subject to server-side guards: refuses on controller target, inactive-controller caller, paused, user_active, or not-ready panes. Returns {ok, bytes_written} or {error, reason}."
    )]
    async fn send_input(
        &self,
        Parameters(args): Parameters<SendInputArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        if let Err(g) = check_send_guards(&self.state.registry, &pane, None, false, None) {
            self.audit_guard(
                &pane.pane_id.to_string(),
                &pane.role,
                args.text.as_bytes(),
                &g,
            )
            .await;
            return Ok(guard_to_result(g));
        }
        let payload_hash = blake3_hex(args.text.as_bytes());
        let payload_len = args.text.len();
        let feed_text = args.text.clone();
        let target_label = pane.label.clone();
        pane.try_send(ServerToTerm::Input {
            text: args.text,
            press_enter: args.press_enter,
        })
        .map_err(|e| McpError::internal_error(format!("send: {e}"), None))?;
        pane.bump_activity();
        self.state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::SendInput,
                caller_addr: "127.0.0.1",
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: Some(payload_len),
                payload_blake3: Some(payload_hash),
                guard_rejection: None, submitted: None,
            })
            .await;
        // Surface the nudge in the NOSTROMO-LINK traffic log (most orchestrator
        // activity is send_input, not publish_bus_event).
        let from = self
            .state
            .registry
            .active_controller()
            .map(|c| c.label.clone())
            .unwrap_or_else(|| "controller".into());
        bus::record_injection(&self.state, from, "nudge".into(), feed_text, target_label).await;
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true, "bytes_written": payload_len}).to_string(),
        )]))
    }

    #[tool(
        description = "Send a control key to a worker pane: 'C-c' | 'C-d' | 'esc' | 'enter'. Same guards as send_input. For a HEADLESS worker only 'C-c' (or 'interrupt') is meaningful — it writes a stream-json interrupt control_request to claude's stdin (never a signal), ending the CURRENT turn while KEEPING the session alive (busy_stuck recovery, NOT a kill; use stop_worker to kill); the reply carries its request_id and the pane returns to headless_state idle. 'enter'/'esc'/'C-d' are no-ops on a headless worker (turns auto-submit; there is no input buffer to flush)."
    )]
    async fn send_control(
        &self,
        Parameters(args): Parameters<SendControlArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        if let Err(g) = check_send_guards(&self.state.registry, &pane, None, false, None) {
            self.audit_guard(
                &pane.pane_id.to_string(),
                &pane.role,
                args.key.as_bytes(),
                &g,
            )
            .await;
            return Ok(guard_to_result(g));
        }
        // H7 (S4.3): refuse a SECOND C-c within 5 s unless confirmed — a double
        // Ctrl-C exits Claude Code. Applies to the orchestrator's own sends too.
        let cc = crate::routes::is_ctrl_c(&args.key);
        if cc && pane.is_recent_ctrl_c() && !args.confirm_exit {
            let g = crate::error::GuardRejection::DoubleCtrlC;
            self.audit_guard(&pane.pane_id.to_string(), &pane.role, args.key.as_bytes(), &g)
                .await;
            return Ok(guard_to_result(g));
        }
        let key = args.key.clone();
        // Headless interrupt keys become the stdin control request (never the
        // term's SIGINT, which kills `claude -p`); see headless::control_message.
        let request_id = crate::headless::send_control_key(&pane, args.key)
            .map_err(|e| McpError::internal_error(format!("send: {e}"), None))?;
        pane.bump_activity();
        if cc {
            pane.mark_ctrl_c();
        }
        self.state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::SendControl,
                caller_addr: "127.0.0.1",
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: Some(key.len()),
                payload_blake3: Some(blake3_hex(key.as_bytes())),
                guard_rejection: None, submitted: None,
            })
            .await;
        let body = match request_id {
            Some(rid) => json!({"ok": true, "interrupt": "control_request", "request_id": rid}),
            None => json!({"ok": true}),
        };
        Ok(CallToolResult::success(vec![Content::text(
            body.to_string(),
        )]))
    }

    #[tool(
        description = "Set or clear hard-pause on a pane. The term UI title bar shows ⏸ while paused; send_input/send_control refuse on paused panes. Audited."
    )]
    async fn set_pane_paused(
        &self,
        Parameters(args): Parameters<SetPausedArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        pane.paused.store(args.paused, Ordering::Relaxed);
        let _ = pane.try_send(ServerToTerm::Paused {
            paused: args.paused,
        });
        self.state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::SetPaused,
                caller_addr: "127.0.0.1",
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: args.reason.as_ref().map(|r| r.len()),
                payload_blake3: args.reason.as_ref().map(|r| blake3_hex(r.as_bytes())),
                guard_rejection: None, submitted: None,
            })
            .await;
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true, "paused": args.paused}).to_string(),
        )]))
    }

    #[tool(
        description = "Cheap pre-flight: returns the live state of a pane (ready, paused, headless, user_active, user_active_until_ms, console_active, console_active_until_ms, console_active_by, connected). `console_active` means a remote console holds a driver lease — treat it like `user_active` (do NOT send: /tick would type over a live console operator). For a headless worker also returns `headless_state` (starting/working/idle/error — the event-derived state to categorize it by). Use before send_input to avoid injecting into blocked panes, and to see whether a headless worker is idle (drive it) vs working (leave it)."
    )]
    async fn get_pane_status(
        &self,
        Parameters(args): Parameters<PaneIdArg>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        let ua = pane.user_active_until_ms.load(Ordering::Relaxed);
        let console_lease = pane.console_lease();
        let headless = pane.headless.load(Ordering::Relaxed);
        let mut body = json!({
            "pane_id": pane.pane_id.to_string(),
            "role": role_str(pane.role),
            "ready": pane.ready.load(Ordering::Relaxed),
            "paused": pane.paused.load(Ordering::Relaxed),
            "headless": headless,
            "user_active": ua > now_millis(),
            "user_active_until_ms": if ua > 0 { Some(ua) } else { None },
            // H7 (S4.3): the console driver lease, exposed so /tick treats
            // console_active like user_active and can attribute the holder.
            "console_active": console_lease.is_some(),
            "console_active_until_ms": console_lease.as_ref().map(|(u, _)| *u),
            "console_active_by": console_lease.as_ref().map(|(_, c)| c.clone()),
            "connected": pane.is_connected(),
            "bus_subscribed": pane.is_connected(),
            "last_bus_ack_id": pane.last_bus_ack_id.load(Ordering::Relaxed),
            "label": pane.label,
            "cwd": pane.cwd,
        });
        // C-T: event-derived state for a headless worker (starting/working/idle/error).
        if headless {
            body["headless_state"] =
                json!(crate::headless::headless_state_from_pane(&pane).await);
        }
        Ok(CallToolResult::success(vec![Content::text(
            body.to_string(),
        )]))
    }

    #[tool(
        description = "Publish a coordination event onto the broker-native bus. to: 'broadcast' | pane_id | label. The event is pushed over each target worker's live WebSocket and injected as a '[bus]'-prefixed line (same guards as send_input: skips controller/paused/user_active/not-ready targets — those get QUEUED and delivered when the pane clears/reconnects, never silently dropped). Controller-only (workers have no MCP). Returns {id, delivered:[labels], queued:[labels], skipped:[labels]}."
    )]
    async fn publish_bus_event(
        &self,
        Parameters(args): Parameters<PublishBusArgs>,
    ) -> Result<CallToolResult, McpError> {
        let from = self
            .state
            .registry
            .active_controller()
            .map(|c| c.label.clone())
            .unwrap_or_else(|| "controller".into());
        let target = BusTarget::parse(&args.to);
        let res = bus::publish(&self.state, from, target, args.kind, args.payload).await;
        Ok(CallToolResult::success(vec![Content::text(
            res.to_string(),
        )]))
    }

    #[tool(
        description = "Read recent bus events from the broker's in-memory ring (newest publishes last). since_id filters to events newer than a given id. Returns a JSON array of {id, from, kind, payload, ts_ms}. Use to inspect what coordination events have been published; workers receive their own deliveries directly over the WS."
    )]
    async fn read_bus(
        &self,
        Parameters(args): Parameters<ReadBusArgs>,
    ) -> Result<CallToolResult, McpError> {
        let events = self.state.bus.read_since(args.since_id.unwrap_or(0)).await;
        Ok(CallToolResult::success(vec![Content::text(
            serde_json::to_string(&events).unwrap_or_else(|_| "[]".into()),
        )]))
    }

    #[tool(
        description = "Set a pane's current-activity topic: a short clear-English description of what it's working on. Surfaced in the GlobalBusFeed roster and shown in each term's CURRENT DIRECTIVE banner (as the fallback when the live OSC title is empty). The orchestrator (/tick) calls this per pane each cycle. Returns {ok}."
    )]
    async fn set_pane_topic(
        &self,
        Parameters(args): Parameters<SetTopicArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        pane.topic.store(std::sync::Arc::new(args.topic));
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true}).to_string(),
        )]))
    }

    #[tool(
        description = "Set this ship's Mission summary — the nostromo.harness-summary/1 document (passed as a JSON string in the one parameter, `summary_json`) that the Flag Bridge renders per ship. Written by /tick Step 8 each cycle. Validated (schema id, <=64 KB total, <=2 KB per string) before storing, then served at GET /summary. Returns {ok} or {ok:false, error}."
    )]
    async fn set_harness_summary(
        &self,
        Parameters(args): Parameters<SetHarnessSummaryArgs>,
    ) -> Result<CallToolResult, McpError> {
        let value: serde_json::Value = match serde_json::from_str(&args.summary_json) {
            Ok(v) => v,
            Err(e) => {
                return Ok(CallToolResult::success(vec![Content::text(
                    json!({"ok": false, "error": format!("invalid JSON: {e}")}).to_string(),
                )]))
            }
        };
        if let Err(e) = crate::summary::validate_summary(&value) {
            return Ok(CallToolResult::success(vec![Content::text(
                json!({"ok": false, "error": e}).to_string(),
            )]));
        }
        self.state
            .harness_summary
            .store(std::sync::Arc::new(value));
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true}).to_string(),
        )]))
    }

    #[tool(
        description = "Ask the operator a question via the Fleet Inbox (H16), replacing the old Slack ask post. severity is 'high' or 'routine'. context is an optional full plain-English context paragraph shown ABOVE the question in the console (the situation, why it's asked, what each choice implies) so the operator can decide without the terminal. options_json is an optional JSON array of {key,label,effect,recommended?} choices where key is the option's NUMBER (1, 2, 3 … — the digit the operator presses; a numeric string like \"1\" is accepted, a name like \"go\" is not) — put the PREFERRED option first with \"recommended\":true and the console badges it, ending in an implicit 'Something else…' free-text fallback. Dedups by text (a re-ask returns the same id), mints a fully-qualified id <CALLSIGN>-q<n>, caps <=20 open + <=6/10min. Returns {ok,id} or {ok:false,error}; a question that cannot be minted yet (e.g. no callsign) returns {ok:false,error,spooled:true,spool_id} and is held and retried, expiring unsent after 24h."
    )]
    async fn ask_operator(
        &self,
        Parameters(args): Parameters<AskOperatorArgs>,
    ) -> Result<CallToolResult, McpError> {
        let severity = match args.severity.to_lowercase().as_str() {
            "high" => crate::questions::Severity::High,
            "routine" | "" => crate::questions::Severity::Routine,
            other => return Ok(tool_err(format!("bad severity {other:?} (high|routine)"))),
        };
        let options: Vec<crate::questions::QuestionOption> = match args.options_json.as_deref() {
            Some(s) if !s.trim().is_empty() => match serde_json::from_str(s) {
                Ok(v) => v,
                Err(e) => return Ok(tool_err(format!("bad options_json: {e}"))),
            },
            _ => Vec::new(),
        };
        let instance_id = crate::identity::instance_id().to_string();
        let callsign = crate::identity::callsign().unwrap_or_default();
        let now = crate::time_util::now_millis();
        let result = {
            let mut store = self.state.questions.lock().await;
            let context = args.context.as_deref().unwrap_or("");
            let r = store.ask_durable(
                &instance_id,
                &callsign,
                &args.question,
                severity,
                context,
                options,
                now,
            );
            // Persist on EVERY outcome, not just success: a spooled question that is only
            // in memory is not durable, and an in-memory-only spool would have lost the
            // 2026-09-07 questions all over again on the next broker start.
            let _ = store.save();
            r
        };
        match result {
            crate::questions::AskOutcome::Minted(id) => {
                self.audit_question(AuditKind::QuestionAsked, &id, args.question.len())
                    .await;
                Ok(tool_ok(json!({"ok": true, "id": id})))
            }
            // The question could not be minted but has NOT been lost. `ok:false` still,
            // because no id exists to answer — but `spooled` says the question survived,
            // which a bare error string could never distinguish from deletion.
            crate::questions::AskOutcome::Spooled {
                reason,
                pending,
                id,
            } => {
                self.audit_question(AuditKind::QuestionAsked, "spooled", args.question.len())
                    .await;
                Ok(tool_ok(json!({
                    "ok": false,
                    "error": reason,
                    "spooled": true,
                    "pending": pending,
                    "spool_id": id,
                    "note": "the question is HELD on disk and will be re-attempted every 20s until it mints — it is delayed, not lost. poll_answers reports it as pending_asks. withdraw_question(id=<this spool_id>) drops it unsent; it also expires unsent after NOSTROMO_PENDING_ASK_MAX_AGE_SECS (default 24h)."
                })))
            }
            crate::questions::AskOutcome::Rejected { reason } => Ok(tool_err(reason)),
        }
    }

    #[tool(
        description = "Withdraw an open Fleet-Inbox question the XO resolved itself. The one parameter is `id`: the question id, or a spooled ask's spool_id (spool-<n>, from ask_operator or poll_answers pending_asks[].id), which then leaves the spool and is never posted. An already-answered question refuses withdraw (ack it instead). Returns {ok} or {ok:false,error}."
    )]
    async fn withdraw_question(
        &self,
        Parameters(args): Parameters<QuestionIdArgs>,
    ) -> Result<CallToolResult, McpError> {
        let mut store = self.state.questions.lock().await;
        match store.withdraw(&args.id) {
            Ok(()) => {
                let _ = store.save();
                Ok(tool_ok(json!({"ok": true, "id": args.id})))
            }
            Err(e) => Ok(tool_err(e)),
        }
    }

    #[tool(
        description = "Poll the Fleet Inbox for the XO: returns {answers:[answered-but-unacked question objects], open_ids:[...], flag_candidates:[{id,candidates}]} regardless of any cursor, so a cleared/overflowed XO re-orients each tick. Act on each answer, then ack_question(id). ALSO returns pending_asks: questions this ship COULD NOT mint (e.g. the broker has no NOSTROMO_CALLSIGN) and is holding on disk, each with id (spool-<n>) + attempts + undelivered_for_ms + expires_in_ms + last_error. A non-empty pending_asks is a first-class finding: the fleet has a question nobody can see yet. Fix the named fault and it mints itself within 20s; withdraw_question(id) drops one that is no longer wanted; one older than NOSTROMO_PENDING_ASK_MAX_AGE_SECS (default 24h) expires unsent and is counted in pending_expired."
    )]
    async fn poll_answers(
        &self,
        Parameters(_args): Parameters<PollAnswersArgs>,
    ) -> Result<CallToolResult, McpError> {
        let store = self.state.questions.lock().await;
        let answers: Vec<serde_json::Value> = store
            .answered_unacked()
            .iter()
            .map(|q| serde_json::to_value(q).unwrap_or(serde_json::Value::Null))
            .collect();
        let open_ids = store.open_ids();
        let flag_candidates: Vec<serde_json::Value> = store
            .questions
            .iter()
            .filter(|q| !q.flag_candidates.is_empty())
            .map(|q| json!({"id": q.id, "candidates": q.flag_candidates}))
            .collect();
        // FIRST-CLASS, not an error string a model may or may not read. Every tick polls
        // this; a non-empty `pending_asks` is a finding on its face — it names the question,
        // how long it has been undeliverable, and the fault blocking it.
        let pending_asks = store.pending_report(crate::time_util::now_millis());
        Ok(tool_ok(json!({
            "ok": true,
            "answers": answers,
            "open_ids": open_ids,
            "flag_candidates": flag_candidates,
            "pending_asks": pending_asks,
            "pending_overflow": store.pending_overflow,
            "pending_expired": store.pending_expired,
        })))
    }

    #[tool(
        description = "Ack a Fleet-Inbox answer once the XO acted on it: clears the console card. The one parameter is `id` (the question id from poll_answers). Only an answered question can be acked. Returns {ok} or {ok:false,error}."
    )]
    async fn ack_question(
        &self,
        Parameters(args): Parameters<QuestionIdArgs>,
    ) -> Result<CallToolResult, McpError> {
        let now = crate::time_util::now_millis();
        let ok = {
            let mut store = self.state.questions.lock().await;
            let r = store.ack(&args.id, now);
            if r.is_ok() {
                let _ = store.save();
            }
            r
        };
        match ok {
            Ok(()) => {
                self.audit_question(AuditKind::QuestionAcked, &args.id, args.id.len())
                    .await;
                Ok(tool_ok(json!({"ok": true, "id": args.id})))
            }
            Err(e) => Ok(tool_err(e)),
        }
    }

    #[tool(
        description = "Answer a Fleet-Inbox question from the TERMINAL (the operator typed the answer to the XO). Gated by the broker's keystroke oracle: accepted only when a human was at the XO pane within 10 min; a 'high'-severity answer also needs quoted_operator_text present verbatim in the pane. Otherwise returns {ok:false,error:'no-human-keystroke'|...}. Returns {ok,id} on success."
    )]
    async fn answer_question(
        &self,
        Parameters(args): Parameters<AnswerQuestionArgs>,
    ) -> Result<CallToolResult, McpError> {
        let now = crate::time_util::now_millis();
        // Look up the question's severity (and existence).
        let severity = {
            let store = self.state.questions.lock().await;
            match store.get(&args.id) {
                Some(q) => q.severity,
                None => return Ok(tool_err("unknown-question")),
            }
        };
        // Keystroke oracle against the active controller (XO) pane.
        let Some(xo) = self.state.registry.active_controller() else {
            return Ok(tool_err("no-xo-pane"));
        };
        let last_term = xo
            .last_term_to_server_at_ms
            .load(std::sync::atomic::Ordering::Relaxed);
        let user_active = xo.is_user_active();
        let pane_text = xo.screen_text.lock().await.clone();
        if let Err(e) = crate::questions::terminal_answer_ok(
            now,
            last_term,
            user_active,
            severity,
            args.quoted_operator_text.as_deref(),
            &pane_text,
        ) {
            return Ok(tool_err(e));
        }
        let ok = {
            let mut store = self.state.questions.lock().await;
            let r = store.answer(&args.id, &args.text, None, "terminal", now);
            if r.is_ok() {
                let _ = store.save();
            }
            r
        };
        match ok {
            Ok(()) => {
                self.audit_question(AuditKind::QuestionAnswered, &args.id, args.text.len())
                    .await;
                Ok(tool_ok(json!({"ok": true, "id": args.id})))
            }
            Err(e) => Ok(tool_err(e)),
        }
    }

    /// Emit a Fleet-Inbox audit row; `payload_blake3` carries the question id so
    /// the row joins to the decision log.
    async fn audit_question(&self, kind: AuditKind, id: &str, payload_len: usize) {
        self.state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind,
                caller_addr: "mcp",
                caller_pane_id: None,
                target_pane_id: None,
                role: None,
                payload_len: Some(payload_len),
                payload_blake3: Some(blake3_hex(id.as_bytes())),
                guard_rejection: None, submitted: None,
            })
            .await;
    }

    #[tool(
        description = "Post a message to Slack via the broker's OWN Slack app token (independent of the Claude account — survives account failover, needs no per-start re-auth). channel = a name (with or without '#') or a channel id. Returns {ok, channel, ts} or {ok:false, error}."
    )]
    async fn slack_send(
        &self,
        Parameters(args): Parameters<SlackSendArgs>,
    ) -> Result<CallToolResult, McpError> {
        match self.state.slack.post_message(&args.channel, &args.text).await {
            Ok(v) => Ok(CallToolResult::success(vec![Content::text(v.to_string())])),
            Err(e) => Ok(CallToolResult::error(vec![Content::text(
                json!({"ok": false, "error": e}).to_string(),
            )])),
        }
    }

    #[tool(
        description = "Read recent Slack messages from a channel via the broker's Slack app token. Pass since_ts (a prior latest_ts) to get only NEWER messages. Returns {ok, channel, messages:[{ts,user,bot_id,text,author_kind,is_operator}] (oldest-first), latest_ts} or {ok:false, error}. author_kind is 'bot' or 'user'; is_operator is true only for a 'user' message whose author is in the broker's operator allowlist (a bot is NEVER the operator). Skip any message whose text starts with the 🛰️ marker when polling — those are NOSTROMO's own posts."
    )]
    async fn slack_poll(
        &self,
        Parameters(args): Parameters<SlackPollArgs>,
    ) -> Result<CallToolResult, McpError> {
        match self
            .state
            .slack
            .history(
                &args.channel,
                args.since_ts.as_deref(),
                args.limit.unwrap_or(30),
            )
            .await
        {
            Ok(v) => Ok(CallToolResult::success(vec![Content::text(v.to_string())])),
            Err(e) => Ok(CallToolResult::error(vec![Content::text(
                json!({"ok": false, "error": e}).to_string(),
            )])),
        }
    }

    #[tool(
        description = "List the fleet's SLOTS — the allocated worker directories that define capacity, independent of which workers are running. For each slot: cwd, label, filled (a live worker is bound to it now), pane_id (if filled), idle_for_secs (if filled). Use this for slot-aware planning: split work / grade DoD by capacity, not by list_panes (which only sees RUNNING workers), so a spun-down slot still counts. Returns {capacity, slots:[...]}."
    )]
    async fn list_slots(
        &self,
        Parameters(_args): Parameters<ListSlotsArgs>,
    ) -> Result<CallToolResult, McpError> {
        let store = self.state.slots.lock().await;
        // Only CONNECTED workers fill a slot (a disconnected/ghost worker must
        // leave its slot restartable — see slots_view_json in routes.rs).
        let workers: Vec<_> = self
            .state
            .registry
            .list_with_role(Some(Role::Worker))
            .into_iter()
            .filter(|p| p.is_connected())
            .collect();
        let live_cwds: Vec<String> = workers.iter().map(|p| p.cwd.clone()).collect();
        let fill = crate::slots::fill_state(&store, &live_cwds);
        let slots: Vec<Value> = store
            .slots
            .iter()
            .enumerate()
            .map(|(i, s)| {
                let pane = workers
                    .iter()
                    .find(|p| crate::slots::normalize_cwd(&p.cwd) == s.cwd);
                json!({
                    "cwd": s.cwd,
                    "label": s.label,
                    "filled": fill.get(i).copied().unwrap_or(false),
                    "pane_id": pane.map(|p| p.pane_id.to_string()),
                    "idle_for_secs": pane.map(|p| {
                        ((now_millis() - p.last_activity_at_ms.load(Ordering::Relaxed)) / 1000)
                            .max(0)
                    }),
                })
            })
            .collect();
        let v = json!({ "capacity": store.capacity(), "slots": slots });
        Ok(CallToolResult::success(vec![Content::text(v.to_string())]))
    }

    #[tool(
        description = "Spawn a worker on demand into an allocated slot: the broker asks the resident controller term to fork a new detached worker window that boots straight into `cwd` with `label`. The new worker inherits the controller's CURRENT model and effort level at spawn, and follows later changes to either (effort: any standard level; ultracode is not relayed); when headless mode is enabled it comes up as a Phase C stream-json worker. `cwd` MUST be an allocated slot (list_slots) when slots are configured. Refuses if no controller term is running (the launcher) or a live worker already occupies that slot. Returns {ok, cwd, label} or {ok:false, error}."
    )]
    async fn spawn_worker(
        &self,
        Parameters(args): Parameters<SpawnWorkerArgs>,
    ) -> Result<CallToolResult, McpError> {
        // MCP default: hidden (the managed fleet). Shared with POST /spawn.
        match crate::spawn::spawn_worker_impl(
            &self.state,
            &args.cwd,
            args.label.as_deref(),
            args.hidden.unwrap_or(true),
        )
        .await
        {
            Ok(v) => Ok(CallToolResult::success(vec![Content::text(v.to_string())])),
            Err(e) => Ok(CallToolResult::error(vec![Content::text(
                json!({"ok": false, "error": e}).to_string(),
            )])),
        }
    }

    #[tool(
        description = "Stop a worker: the broker sends a Kill down the target pane's own channel so its term shuts down gracefully — closing its window and its claude process (a pty worker's pty; a HEADLESS worker's stream-json process, which the term group-kills: SIGTERM→SIGKILL of the process group, so the worker's Bash-tool children die too, no zombie, no orphan). Use this to spin a worker down when its slot has no pending work (B4). Refuses on a controller target or a user-active pane. Returns {ok, pane_id} or {ok:false, error}."
    )]
    async fn stop_worker(
        &self,
        Parameters(args): Parameters<StopWorkerArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        if pane.role == Role::Controller {
            return Ok(CallToolResult::error(vec![Content::text(
                json!({"ok": false, "error": "refusing to stop a controller pane"}).to_string(),
            )]));
        }
        if pane.is_user_active() {
            return Ok(CallToolResult::error(vec![Content::text(
                json!({"ok": false, "error": "pane is user-active; not stopping"}).to_string(),
            )]));
        }
        // H7 (S4.3): a live console driver lease is "a human is driving this pane"
        // just like user_active — never kill a worker out from under a remote
        // console operator. (This lifecycle path has its own guard, so the
        // console-active check must be applied here explicitly, not just in
        // check_send_guards.)
        if let Some((_, holder)) = pane.console_lease() {
            return Ok(CallToolResult::error(vec![Content::text(
                json!({"ok": false, "error": "pane is console-active; not stopping", "console_active_by": holder})
                    .to_string(),
            )]));
        }
        // Its WS drop then removes it outright (Registry::retire_if_stopped)
        // instead of leaving a connected:false ghost beside its respawn. Set
        // before the send so a fast close cannot beat it; cleared if not sent.
        pane.stop_requested
            .store(true, std::sync::atomic::Ordering::Relaxed);
        if let Err(e) = pane.try_send(ServerToTerm::Kill {}) {
            pane.stop_requested
                .store(false, std::sync::atomic::Ordering::Relaxed);
            return Err(McpError::internal_error(format!("stop: {e}"), None));
        }
        self.state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::StopWorker,
                caller_addr: "127.0.0.1",
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: Some(0),
                payload_blake3: Some(blake3_hex(b"")),
                guard_rejection: None, submitted: None,
            })
            .await;
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true, "pane_id": pane.pane_id.to_string()}).to_string(),
        )]))
    }

    #[tool(
        description = "Hide or show a worker's OS window without touching its pty or bus connection (B5). A hidden worker keeps running — still on the bus, still nudgeable — its window is just ordered out. Use for the managed-hidden-fleet UX. Refuses on a controller target. Returns {ok, pane_id, visible} or {ok:false, error}."
    )]
    async fn set_worker_visible(
        &self,
        Parameters(args): Parameters<SetWorkerVisibleArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        if pane.role == Role::Controller {
            return Ok(CallToolResult::error(vec![Content::text(
                json!({"ok": false, "error": "refusing to hide a controller pane"}).to_string(),
            )]));
        }
        pane.try_send(ServerToTerm::SetVisible {
            visible: args.visible,
        })
        .map_err(|e| McpError::internal_error(format!("set_visible: {e}"), None))?;
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true, "pane_id": pane.pane_id.to_string(), "visible": args.visible})
                .to_string(),
        )]))
    }

    // ----- helpers --------------------------------------------------------

    fn resolve_pane(
        &self,
        id: &str,
    ) -> Result<std::sync::Arc<crate::registry::PaneState>, McpError> {
        let parsed: PaneId = id
            .parse()
            .map_err(|_| McpError::invalid_params(format!("invalid pane_id: {id}"), None))?;
        self.state
            .registry
            .get(&parsed)
            .ok_or_else(|| McpError::invalid_params(format!("pane not found: {id}"), None))
    }

    async fn audit_guard(&self, pane_id: &str, role: &Role, payload: &[u8], g: &GuardRejection) {
        self.state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::GuardRejection,
                caller_addr: "127.0.0.1",
                caller_pane_id: None,
                target_pane_id: Some(pane_id),
                role: Some(role_str(*role)),
                payload_len: Some(payload.len()),
                payload_blake3: Some(blake3_hex(payload)),
                guard_rejection: Some(&g.to_string()), submitted: None,
            })
            .await;
    }
}

/// The MCP `list_panes` / audit JSONL `role` field. Delegates to the ONE frozen
/// mapper ([`Role::wire`]) — never hand-roll the strings here (DoD-1 wire freeze).
fn role_str(r: Role) -> &'static str {
    r.wire()
}

fn guard_to_result(g: GuardRejection) -> CallToolResult {
    let body = json!({
        "ok": false,
        "error": g.to_string(),
        "detail": &g,
    });
    // Use is_error so MCP clients can flag it without our reasoning agent
    // needing to parse strings.
    CallToolResult::error(vec![Content::text(body.to_string())])
}

#[tool_handler]
impl ServerHandler for TermBroker {
    fn get_info(&self) -> ServerInfo {
        let mut impl_ = Implementation::new("term-broker", env!("CARGO_PKG_VERSION"));
        impl_.title = Some("Term Broker (orchestrator v2)".into());
        impl_.description =
            Some("Broker for Claude Code orchestrator v2 (pty + Phase C headless workers)".into());
        ServerInfo::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(impl_)
            .with_instructions(
                "Tools for the orchestrator controller: list_panes, read_screen, \
                 read_scrollback, send_input, send_control, set_pane_paused, \
                 get_pane_status, publish_bus_event, read_bus, list_slots \
                 (fleet capacity = allocated worker dirs, for slot-aware planning), \
                 spawn_worker (on-demand spawn a worker into a slot) / stop_worker \
                 (spin a worker down) / set_worker_visible (hide/show a worker \
                 window without killing it), \
                 slack_send, \
                 slack_poll (Slack via the broker's own token — independent of the \
                 Claude account, survives failover, no re-auth). All send_* tools \
                 and bus deliveries refuse on controller targets, \
                 inactive-controller callers, paused panes, user-active panes, \
                 and not-ready panes (bus events queue instead of dropping). \
                 list_panes/get_pane_status report bus_subscribed + last_bus_ack_id. \
                 A worker may be HEADLESS (Phase C, `headless:true`) — a stream-json \
                 process with NO pty screen: categorize it by `headless_state` \
                 (starting/working/idle/error) from list_panes/get_pane_status, not \
                 by scraping read_screen (which returns its rendered event transcript); \
                 send_input is a stdin TURN that auto-submits (no send_control(enter)); \
                 send_control C-c is a stdin interrupt control_request (ends the \
                 turn, keeps the session; never a signal). A headless \
                 worker inherits the controller's model and effort at spawn and \
                 follows a live change to either (effort: the standard levels; \
                 ultracode is not relayed).",
            )
    }
}
