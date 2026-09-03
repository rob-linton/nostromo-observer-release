//! Broker-owned Slack Web API client — INDEPENDENT of the Claude-Code Slack MCP
//! OAuth. The bot token lives at `~/.nostromo-review-term/slack.token` (or the env var
//! `$OBSERVER_SLACK_TOKEN`), NEVER inside `~/.nostromo-review-agent/.credentials.json`. The
//! account-usage failover (usage.rs) hot-swaps `.credentials.json` and used to
//! clobber the Slack MCP's `mcpOAuth` token on every swap; routing Slack through
//! the broker with its own token means account failover can never touch it and
//! there is no per-start re-auth. The controller reaches Slack via the
//! `slack_send` / `slack_poll` MCP tools (mcp.rs).
//!
//! Required Slack app (bot) scopes: `chat:write`, `channels:read`,
//! `channels:history`, `groups:read`, `groups:history` (private channels).
//! Invite the bot to each channel it must post to / read.

use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::Mutex;

#[derive(Clone)]
pub struct Slack {
    token: Option<Arc<String>>,
    http: reqwest::Client,
    /// channel name -> id cache (resolved via conversations.list).
    chan_cache: Arc<Mutex<HashMap<String, String>>>,
}

impl Slack {
    /// A Slack that is not configured — every call returns a clear "not
    /// configured" error instead of panicking. Used in tests and when no token
    /// is present.
    #[cfg_attr(not(test), allow(dead_code))] // used by AppState::for_test
    pub fn disabled() -> Self {
        Self {
            token: None,
            http: reqwest::Client::new(),
            chan_cache: Arc::new(Mutex::new(HashMap::new())),
        }
    }

    /// Load the bot token from `$OBSERVER_SLACK_TOKEN`, else `<dir>/slack.token`.
    pub fn load(dir: &Path) -> Self {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_SLACK").as_deref() == Ok("1")) { return Self::disabled(); }
        let token = std::env::var("OBSERVER_SLACK_TOKEN")
            .ok()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .or_else(|| {
                std::fs::read_to_string(dir.join("slack.token"))
                    .ok()
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty())
            });
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(15))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self {
            token: token.map(Arc::new),
            http,
            chan_cache: Arc::new(Mutex::new(HashMap::new())),
        }
    }

    pub fn enabled(&self) -> bool {
        self.token.is_some()
    }

    fn tok(&self) -> Result<&str, String> {
        self.token.as_ref().map(|a| a.as_str()).ok_or_else(|| {
            "slack not configured — put a Slack bot token in $OBSERVER_SLACK_TOKEN \
             or ~/.nostromo-review-term/slack.token"
                .to_string()
        })
    }

    async fn api_get(&self, method: &str, query: &[(&str, &str)]) -> Result<Value, String> {
        let tok = self.tok()?;
        let resp = self
            .http
            .get(format!("https://slack.com/api/{method}"))
            .bearer_auth(tok)
            .query(query)
            .send()
            .await
            .map_err(|e| format!("slack {method}: {e}"))?;
        let v: Value = resp
            .json()
            .await
            .map_err(|e| format!("slack {method} decode: {e}"))?;
        if v.get("ok").and_then(Value::as_bool).unwrap_or(false) {
            Ok(v)
        } else {
            Err(format!(
                "slack {method} error: {}",
                v.get("error").and_then(Value::as_str).unwrap_or("unknown")
            ))
        }
    }

    async fn api_post(&self, method: &str, body: Value) -> Result<Value, String> {
        let tok = self.tok()?;
        let resp = self
            .http
            .post(format!("https://slack.com/api/{method}"))
            .bearer_auth(tok)
            .json(&body)
            .send()
            .await
            .map_err(|e| format!("slack {method}: {e}"))?;
        let v: Value = resp
            .json()
            .await
            .map_err(|e| format!("slack {method} decode: {e}"))?;
        if v.get("ok").and_then(Value::as_bool).unwrap_or(false) {
            Ok(v)
        } else {
            Err(format!(
                "slack {method} error: {}",
                v.get("error").and_then(Value::as_str).unwrap_or("unknown")
            ))
        }
    }

    /// Resolve a channel NAME (with or without a leading `#`) to its id, cached.
    /// If `channel` already looks like a Slack id (C…/G…/D…), return it as-is.
    pub async fn resolve_channel(&self, channel: &str) -> Result<String, String> {
        let name = channel.trim().trim_start_matches('#');
        let first = name.chars().next();
        if name.len() >= 9
            && matches!(first, Some('C') | Some('G') | Some('D'))
            && name.chars().all(|c| c.is_ascii_uppercase() || c.is_ascii_digit())
        {
            return Ok(name.to_string());
        }
        if let Some(id) = self.chan_cache.lock().await.get(name).cloned() {
            return Ok(id);
        }
        let mut cursor = String::new();
        loop {
            let mut q: Vec<(&str, &str)> =
                vec![("types", "public_channel,private_channel"), ("limit", "1000")];
            if !cursor.is_empty() {
                q.push(("cursor", cursor.as_str()));
            }
            let v = self.api_get("conversations.list", &q).await?;
            if let Some(chs) = v.get("channels").and_then(Value::as_array) {
                for ch in chs {
                    if ch.get("name").and_then(Value::as_str) == Some(name) {
                        if let Some(id) = ch.get("id").and_then(Value::as_str) {
                            self.chan_cache
                                .lock()
                                .await
                                .insert(name.to_string(), id.to_string());
                            return Ok(id.to_string());
                        }
                    }
                }
            }
            cursor = v
                .get("response_metadata")
                .and_then(|m| m.get("next_cursor"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            if cursor.is_empty() {
                break;
            }
        }
        Err(format!(
            "slack channel '#{name}' not found (is the bot invited to it?)"
        ))
    }

    /// Post `text` to `channel`. Returns `{ok, channel, ts}`.
    pub async fn post_message(&self, channel: &str, text: &str) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        let v = self
            .api_post("chat.postMessage", json!({"channel": id, "text": text}))
            .await?;
        Ok(json!({"ok": true, "channel": id, "ts": v.get("ts")}))
    }

    /// Read a channel's recent messages, oldest-first. `oldest` (a prior
    /// `latest_ts`) returns only newer messages. Returns
    /// `{ok, channel, messages:[{ts,user,bot_id,text}], latest_ts}`.
    pub async fn history(
        &self,
        channel: &str,
        oldest: Option<&str>,
        limit: u32,
    ) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        let lim = limit.clamp(1, 200).to_string();
        let mut q: Vec<(&str, &str)> = vec![("channel", id.as_str()), ("limit", lim.as_str())];
        if let Some(o) = oldest {
            if !o.is_empty() {
                q.push(("oldest", o));
            }
        }
        let v = self.api_get("conversations.history", &q).await?;
        let msgs: Vec<Value> = v
            .get("messages")
            .and_then(Value::as_array)
            .map(|arr| {
                // Slack returns newest-first; reverse to oldest-first.
                arr.iter()
                    .rev()
                    .map(|m| {
                        json!({
                            "ts": m.get("ts"),
                            "user": m.get("user"),
                            "bot_id": m.get("bot_id"),
                            "text": m.get("text"),
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();
        let latest = msgs
            .last()
            .and_then(|m| m.get("ts"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        Ok(json!({"ok": true, "channel": id, "messages": msgs, "latest_ts": latest}))
    }
}
