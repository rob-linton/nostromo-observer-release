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
        description = "List active term panes. role_filter: 'worker' (default) | 'controller' | 'all'. Returns pane_id, role, label, cwd, cols, rows, ready, paused, user_active, last_activity_at, idle_for_secs, dropped_output_frames."
    )]
    async fn list_panes(
        &self,
        Parameters(args): Parameters<ListPanesArgs>,
    ) -> Result<CallToolResult, McpError> {
        let filter = match args.role_filter.as_deref().unwrap_or("worker") {
            "worker" => Some(Role::Worker),
            "controller" => Some(Role::Controller),
            "all" => None,
            other => {
                return Err(McpError::invalid_params(
                    format!("unknown role_filter '{other}'"),
                    None,
                ));
            }
        };
        let panes = self.state.registry.list_with_role(filter);
        let arr: Vec<Value> = panes.iter().map(|p| {
            let ua_until = p.user_active_until_ms.load(Ordering::Relaxed);
            json!({
                "pane_id": p.pane_id.to_string(),
                "role": role_str(p.role),
                "label": p.label,
                "cwd": p.cwd,
                "cols": p.cols.load(Ordering::Relaxed),
                "rows": p.rows.load(Ordering::Relaxed),
                "ready": p.ready.load(Ordering::Relaxed),
                "paused": p.paused.load(Ordering::Relaxed),
                "user_active": ua_until > now_millis(),
                "last_activity_at_ms": p.last_activity_at_ms.load(Ordering::Relaxed),
                "idle_for_secs": ((now_millis() - p.last_activity_at_ms.load(Ordering::Relaxed)) / 1000).max(0),
                "dropped_output_frames": p.dropped_output_frames.load(Ordering::Relaxed),
                "connected": p.is_connected(),
                "bus_subscribed": p.is_connected(),
                "last_bus_ack_id": p.last_bus_ack_id.load(Ordering::Relaxed),
            })
        }).collect();
        Ok(CallToolResult::success(vec![Content::text(
            serde_json::to_string(&arr).unwrap_or_else(|_| "[]".into()),
        )]))
    }

    #[tool(
        description = "Read the recent screen of a pane as plain text — the on-screen viewport PLUS preceding scrollback, up to ~200 lines (the term ships each snapshot as viewport+scrollback, and if a snapshot is momentarily shorter this tops up from the scrollback ring). Returns two content blocks: a JSON metadata header ({pane_id, cols, rows}) and the screen text itself, with REAL newlines (not JSON-escaped `\\n` literals). cols/rows are the live viewport dimensions; the text may exceed `rows` lines because it includes scrollback."
    )]
    async fn read_screen(
        &self,
        Parameters(args): Parameters<PaneIdArg>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        let mut text = pane.screen_text.lock().await.clone();
        // Guarantee at least SCREEN_MIN_LINES lines so the controller always
        // sees real history, not just the ~30-50 on-screen rows. The term ships
        // each snapshot as viewport+scrollback (serializeRecent, up to ~200
        // lines), so screen_text is normally already ~200 lines; only top up
        // from the scrollback ring if a snapshot is momentarily shorter (warm-up
        // before scrollback has accumulated, or a pane that ships viewport-only).
        const SCREEN_MIN_LINES: usize = 200;
        let cur_lines = text.lines().count();
        if cur_lines < SCREEN_MIN_LINES {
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
        description = "Read the last N lines of a pane's scrollback (default 200). Returns two content blocks: JSON metadata ({pane_id, total_lines_available}) and the scrollback text with real newlines."
    )]
    async fn read_scrollback(
        &self,
        Parameters(args): Parameters<ScrollbackArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        let want = args.lines.unwrap_or(200);
        let ring = pane.ring_text.lock().await;
        let total = ring.len();
        let text = ring
            .last_n(want)
            .into_iter()
            .cloned()
            .collect::<Vec<_>>()
            .join("\n");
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
        description = "Send text into a worker pane (as if typed). press_enter defaults to true. Subject to server-side guards: refuses on controller target, inactive-controller caller, paused, user_active, or not-ready panes. Returns {ok, bytes_written} or {error, reason}."
    )]
    async fn send_input(
        &self,
        Parameters(args): Parameters<SendInputArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        if let Err(g) = check_send_guards(&self.state.registry, &pane, None, false) {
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
                guard_rejection: None,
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
        description = "Send a control key to a worker pane: 'C-c' | 'C-d' | 'esc' | 'enter'. Same guards as send_input."
    )]
    async fn send_control(
        &self,
        Parameters(args): Parameters<SendControlArgs>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        if let Err(g) = check_send_guards(&self.state.registry, &pane, None, false) {
            self.audit_guard(
                &pane.pane_id.to_string(),
                &pane.role,
                args.key.as_bytes(),
                &g,
            )
            .await;
            return Ok(guard_to_result(g));
        }
        let key = args.key.clone();
        pane.try_send(ServerToTerm::Control { key: args.key })
            .map_err(|e| McpError::internal_error(format!("send: {e}"), None))?;
        pane.bump_activity();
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
                guard_rejection: None,
            })
            .await;
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true}).to_string(),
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
                guard_rejection: None,
            })
            .await;
        Ok(CallToolResult::success(vec![Content::text(
            json!({"ok": true, "paused": args.paused}).to_string(),
        )]))
    }

    #[tool(
        description = "Cheap pre-flight: returns the live state of a pane (ready, paused, user_active, user_active_until_ms, connected). Use before calling send_input to avoid unnecessary tool invocations on blocked panes."
    )]
    async fn get_pane_status(
        &self,
        Parameters(args): Parameters<PaneIdArg>,
    ) -> Result<CallToolResult, McpError> {
        let pane = self.resolve_pane(&args.pane_id)?;
        let ua = pane.user_active_until_ms.load(Ordering::Relaxed);
        let body = json!({
            "pane_id": pane.pane_id.to_string(),
            "role": role_str(pane.role),
            "ready": pane.ready.load(Ordering::Relaxed),
            "paused": pane.paused.load(Ordering::Relaxed),
            "user_active": ua > now_millis(),
            "user_active_until_ms": if ua > 0 { Some(ua) } else { None },
            "connected": pane.is_connected(),
            "bus_subscribed": pane.is_connected(),
            "last_bus_ack_id": pane.last_bus_ack_id.load(Ordering::Relaxed),
            "label": pane.label,
            "cwd": pane.cwd,
        });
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
        description = "Read recent Slack messages from a channel via the broker's Slack app token. Pass since_ts (a prior latest_ts) to get only NEWER messages. Returns {ok, channel, messages:[{ts,user,bot_id,text}] (oldest-first), latest_ts} or {ok:false, error}. Skip any message whose text starts with the 🛰️ marker when polling — those are NOSTROMO's own posts."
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
        let workers = self.state.registry.list_with_role(Some(Role::Worker));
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
        description = "Spawn a worker on demand into an allocated slot: the broker asks the resident controller term to fork a new detached worker window that boots straight into `cwd` with `label`. `cwd` MUST be an allocated slot (list_slots) when slots are configured. Refuses if no controller term is running (the launcher) or a live worker already occupies that slot. Returns {ok, cwd, label} or {ok:false, error}."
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
        description = "Stop a worker: the broker sends a Kill down the target pane's own channel so its term closes gracefully (pty + window). Use this to spin a worker down when its slot has no pending work (B4). Refuses on a controller target or a user-active pane. Returns {ok, pane_id} or {ok:false, error}."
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
        pane.try_send(ServerToTerm::Kill {})
            .map_err(|e| McpError::internal_error(format!("stop: {e}"), None))?;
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
                guard_rejection: None,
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
                guard_rejection: Some(&g.to_string()),
            })
            .await;
    }
}

fn role_str(r: Role) -> &'static str {
    match r {
        Role::Worker => "worker",
        Role::Controller => "controller",
    }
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
        impl_.description = Some("Pty broker for Claude Code orchestrator v2".into());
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
                 list_panes/get_pane_status report bus_subscribed + last_bus_ack_id.",
            )
    }
}
