//! `nostromo-slack` — the broker-owned Slack Web API client (seam crate, owned by w2).
//!
//! Extracted from `broker/src/slack.rs` (S2.9). INDEPENDENT of the Claude-Code
//! Slack MCP OAuth: the bot token lives at `~/.nostromo-review-term/slack.token` (or the
//! env var `$OBSERVER_SLACK_TOKEN`), never inside `~/.nostromo-review-agent/.credentials.json`,
//! so an Anthropic-account failover can never touch it and there is no per-start
//! re-auth.
//!
//! The existing broker methods
//! ([`Slack::disabled`], [`Slack::load`], [`Slack::enabled`],
//! [`Slack::resolve_channel`], [`Slack::post_message`], [`Slack::history`]) keep
//! their exact signatures so the broker rewire is a drop-in import swap. S2.9
//! adds the Fleet-Inbox / digest surface consumed by the broker timer (w1) and
//! the Flag Bridge digest poster (w4):
//! [`Slack::post_message_thread`], [`Slack::update_message`], [`Slack::replies`],
//! [`Slack::pin`], [`Slack::unpin`], [`Slack::pins_list`], [`Slack::users_lookup`].
//!
//! Required Slack bot scopes: `chat:write`, `channels:read`, `channels:history`,
//! `groups:read`, `groups:history` (private channels), plus — new in S2.9 —
//! `pins:write` (pin/unpin), `pins:read` (pins_list) and `users:read.email`
//! (users_lookup). Invite the bot to every channel it must post to or read.

use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::Mutex;

/// Default Slack Web API base. Overridable via `$OBSERVER_SLACK_BASE_URL` (for a
/// fake-Slack test server) — the trailing `/method` is appended by the client.
pub const DEFAULT_BASE: &str = "https://slack.com/api";

#[derive(Clone)]
pub struct Slack {
    token: Option<Arc<String>>,
    base: Arc<String>,
    http: reqwest::Client,
    /// channel name -> id cache (resolved via conversations.list).
    chan_cache: Arc<Mutex<HashMap<String, String>>>,
}

impl Slack {
    /// A Slack that is not configured — every call returns a clear "not
    /// configured" error instead of panicking. Used in tests and when no token
    /// is present.
    pub fn disabled() -> Self {
        Self {
            token: None,
            base: Arc::new(DEFAULT_BASE.to_string()),
            http: reqwest::Client::new(),
            chan_cache: Arc::new(Mutex::new(HashMap::new())),
        }
    }

    /// Load the bot token from `$OBSERVER_SLACK_TOKEN`, else `<dir>/slack.token`.
    /// The API base is `$OBSERVER_SLACK_BASE_URL` when set, else [`DEFAULT_BASE`].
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
        let base = std::env::var("OBSERVER_SLACK_BASE_URL")
            .ok()
            .map(|s| s.trim().trim_end_matches('/').to_string())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| DEFAULT_BASE.to_string());
        Self::with_base(token, base)
    }

    /// Construct with an explicit token and API base URL — for tests and for
    /// pointing at a fake Slack server. Production uses [`Slack::load`].
    pub fn with_base(token: Option<String>, base: impl Into<String>) -> Self {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(15))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self {
            token: token.map(Arc::new),
            base: Arc::new(base.into().trim_end_matches('/').to_string()),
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
            .get(format!("{}/{method}", self.base))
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
            .post(format!("{}/{method}", self.base))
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
            && name
                .chars()
                .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit())
        {
            return Ok(name.to_string());
        }
        if let Some(id) = self.chan_cache.lock().await.get(name).cloned() {
            return Ok(id);
        }
        let mut cursor = String::new();
        loop {
            let mut q: Vec<(&str, &str)> = vec![
                ("types", "public_channel,private_channel"),
                ("limit", "1000"),
            ];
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

    /// Post `text` as a threaded reply under `thread_ts` in `channel`.
    /// Returns `{ok, channel, ts, thread_ts}`. (Fleet Inbox digest threads, S5.6.)
    pub async fn post_message_thread(
        &self,
        channel: &str,
        text: &str,
        thread_ts: &str,
    ) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        let v = self
            .api_post(
                "chat.postMessage",
                json!({"channel": id, "text": text, "thread_ts": thread_ts}),
            )
            .await?;
        Ok(json!({"ok": true, "channel": id, "ts": v.get("ts"), "thread_ts": thread_ts}))
    }

    /// Edit an existing message (`chat.update`). Used to keep the pinned digest
    /// current in place. Returns `{ok, channel, ts}`.
    pub async fn update_message(
        &self,
        channel: &str,
        ts: &str,
        text: &str,
    ) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        let v = self
            .api_post(
                "chat.update",
                json!({"channel": id, "ts": ts, "text": text}),
            )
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
        let msgs = normalize_messages(&v);
        let latest = last_ts(&msgs);
        Ok(json!({"ok": true, "channel": id, "messages": msgs, "latest_ts": latest}))
    }

    /// Read the replies in a thread (`conversations.replies`), oldest-first. The
    /// first message is the thread's parent. `oldest` returns only newer replies.
    /// Returns `{ok, channel, thread_ts, messages:[{ts,user,bot_id,text}], latest_ts}`.
    /// (Fleet Inbox digest-thread ingestion, S5.6 — the console routes operator
    /// replies here through the answer path.)
    pub async fn replies(
        &self,
        channel: &str,
        thread_ts: &str,
        oldest: Option<&str>,
        limit: u32,
    ) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        let lim = limit.clamp(1, 200).to_string();
        let mut q: Vec<(&str, &str)> = vec![
            ("channel", id.as_str()),
            ("ts", thread_ts),
            ("limit", lim.as_str()),
        ];
        if let Some(o) = oldest {
            if !o.is_empty() {
                q.push(("oldest", o));
            }
        }
        // conversations.replies already returns messages oldest-first.
        let v = self.api_get("conversations.replies", &q).await?;
        let msgs: Vec<Value> = v
            .get("messages")
            .and_then(Value::as_array)
            .map(|arr| arr.iter().map(project_message).collect())
            .unwrap_or_default();
        let latest = last_ts(&msgs);
        Ok(
            json!({"ok": true, "channel": id, "thread_ts": thread_ts, "messages": msgs, "latest_ts": latest}),
        )
    }

    /// Pin a message (`pins.add`). Returns `{ok, channel, ts}`.
    pub async fn pin(&self, channel: &str, ts: &str) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        self.api_post("pins.add", json!({"channel": id, "timestamp": ts}))
            .await?;
        Ok(json!({"ok": true, "channel": id, "ts": ts}))
    }

    /// Unpin a message (`pins.remove`). Returns `{ok, channel, ts}`.
    pub async fn unpin(&self, channel: &str, ts: &str) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        self.api_post("pins.remove", json!({"channel": id, "timestamp": ts}))
            .await?;
        Ok(json!({"ok": true, "channel": id, "ts": ts}))
    }

    /// List a channel's pinned items (`pins.list`). Returns `{ok, channel, items}`
    /// where each item is Slack's raw pin record (so the digest poster can find
    /// its own pinned message ts). Requires `pins:read`.
    pub async fn pins_list(&self, channel: &str) -> Result<Value, String> {
        let id = self.resolve_channel(channel).await?;
        let v = self
            .api_get("pins.list", &[("channel", id.as_str())])
            .await?;
        Ok(
            json!({"ok": true, "channel": id, "items": v.get("items").cloned().unwrap_or(json!([]))}),
        )
    }

    /// Look up a user by email (`users.lookupByEmail`). Returns
    /// `{ok, user_id, user}`. Used to resolve an operator's email to a Slack user
    /// id for the answer allowlist. Requires `users:read.email`.
    pub async fn users_lookup(&self, email: &str) -> Result<Value, String> {
        let v = self
            .api_get("users.lookupByEmail", &[("email", email)])
            .await?;
        let user_id = v
            .get("user")
            .and_then(|u| u.get("id"))
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        Ok(
            json!({"ok": true, "user_id": user_id, "user": v.get("user").cloned().unwrap_or(json!(null))}),
        )
    }
}

/// Project a raw Slack message to the compact `{ts,user,bot_id,text}` shape.
fn project_message(m: &Value) -> Value {
    json!({
        "ts": m.get("ts"),
        "user": m.get("user"),
        "bot_id": m.get("bot_id"),
        "text": m.get("text"),
    })
}

/// `conversations.history` returns newest-first; project + reverse to oldest-first.
fn normalize_messages(v: &Value) -> Vec<Value> {
    v.get("messages")
        .and_then(Value::as_array)
        .map(|arr| arr.iter().rev().map(project_message).collect())
        .unwrap_or_default()
}

fn last_ts(msgs: &[Value]) -> String {
    msgs.last()
        .and_then(|m| m.get("ts"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    /// What the fake Slack captured from one request.
    #[derive(Debug)]
    struct Captured {
        method: String,
        path: String,
        query: String,
        auth: String,
        body: String,
    }

    fn find_subseq(hay: &[u8], needle: &[u8]) -> Option<usize> {
        hay.windows(needle.len()).position(|w| w == needle)
    }

    /// Start a fake Slack server that handles exactly ONE request, replies with
    /// `resp_json`, and returns the captured request. Returns `(base_url, handle)`.
    async fn fake_once(resp_json: &'static str) -> (String, tokio::task::JoinHandle<Captured>) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let base = format!("http://{addr}");
        let handle = tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut buf = Vec::new();
            let mut tmp = [0u8; 4096];
            loop {
                let n = sock.read(&mut tmp).await.unwrap();
                if n == 0 {
                    break;
                }
                buf.extend_from_slice(&tmp[..n]);
                if let Some(pos) = find_subseq(&buf, b"\r\n\r\n") {
                    let head = String::from_utf8_lossy(&buf[..pos]).to_string();
                    let clen = head
                        .lines()
                        .find_map(|l| {
                            let l = l.to_ascii_lowercase();
                            l.strip_prefix("content-length:")
                                .map(|v| v.trim().parse::<usize>().unwrap_or(0))
                        })
                        .unwrap_or(0);
                    let body_start = pos + 4;
                    while buf.len() < body_start + clen {
                        let n = sock.read(&mut tmp).await.unwrap();
                        if n == 0 {
                            break;
                        }
                        buf.extend_from_slice(&tmp[..n]);
                    }
                    let body = String::from_utf8_lossy(
                        &buf[body_start..(body_start + clen).min(buf.len())],
                    )
                    .to_string();
                    let first = head.lines().next().unwrap_or("").to_string();
                    let mut parts = first.split_whitespace();
                    let method = parts.next().unwrap_or("").to_string();
                    let target = parts.next().unwrap_or("");
                    let (path, query) = match target.split_once('?') {
                        Some((p, q)) => (p.to_string(), q.to_string()),
                        None => (target.to_string(), String::new()),
                    };
                    let auth = head
                        .lines()
                        .find_map(|l| {
                            l.to_ascii_lowercase()
                                .strip_prefix("authorization:")
                                .map(|_| l.split_once(':').map(|(_, v)| v.trim().to_string()))
                        })
                        .flatten()
                        .unwrap_or_default();
                    let resp = format!(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                        resp_json.len(),
                        resp_json
                    );
                    sock.write_all(resp.as_bytes()).await.unwrap();
                    sock.flush().await.unwrap();
                    return Captured {
                        method,
                        path,
                        query,
                        auth,
                        body,
                    };
                }
            }
            Captured {
                method: String::new(),
                path: String::new(),
                query: String::new(),
                auth: String::new(),
                body: String::new(),
            }
        });
        (base, handle)
    }

    fn client(base: &str) -> Slack {
        Slack::with_base(Some("synthetic-slack-test".to_string()), base)
    }

    #[tokio::test]
    async fn resolve_channel_id_short_circuits_without_network() {
        // No fake server is started — an id-shaped channel must not hit the wire.
        let s = client("http://127.0.0.1:1"); // unreachable on purpose
        assert_eq!(s.resolve_channel("C0152CD63").await.unwrap(), "C0152CD63");
        assert_eq!(s.resolve_channel("#C0152CD63").await.unwrap(), "C0152CD63");
    }

    #[tokio::test]
    async fn disabled_and_no_token_error_without_network() {
        assert!(!Slack::disabled().enabled());
        let err = Slack::disabled()
            .post_message("C0152CD63", "hi")
            .await
            .unwrap_err();
        assert!(err.contains("not configured"), "got: {err}");
        // load() from a dir with no token file and no env → disabled.
        let tmp = std::env::temp_dir().join(format!("nostromo-slack-empty-{}", std::process::id()));
        std::fs::create_dir_all(&tmp).unwrap();
        // Guard against a leaked env token in the test process.
        if std::env::var("OBSERVER_SLACK_TOKEN").is_err() {
            assert!(!Slack::load(&tmp).enabled());
        }
    }

    #[tokio::test]
    async fn post_message_sends_bearer_and_channel_text() {
        let (base, h) = fake_once(r#"{"ok":true,"ts":"1700000000.000100"}"#).await;
        let out = client(&base)
            .post_message("C0152CD63", "hello crew")
            .await
            .unwrap();
        assert_eq!(out["ts"], "1700000000.000100");
        assert_eq!(out["channel"], "C0152CD63");
        let req = h.await.unwrap();
        assert_eq!(req.method, "POST");
        assert_eq!(req.path, "/chat.postMessage");
        assert_eq!(req.auth, "Bearer synthetic-slack-test");
        let body: Value = serde_json::from_str(&req.body).unwrap();
        assert_eq!(body["channel"], "C0152CD63");
        assert_eq!(body["text"], "hello crew");
        assert!(
            body.get("thread_ts").is_none(),
            "plain post has no thread_ts"
        );
    }

    #[tokio::test]
    async fn post_message_thread_includes_thread_ts() {
        let (base, h) = fake_once(r#"{"ok":true,"ts":"1700000000.000200"}"#).await;
        let out = client(&base)
            .post_message_thread("C0152CD63", "reply", "1700000000.000100")
            .await
            .unwrap();
        assert_eq!(out["thread_ts"], "1700000000.000100");
        let req = h.await.unwrap();
        assert_eq!(req.path, "/chat.postMessage");
        let body: Value = serde_json::from_str(&req.body).unwrap();
        assert_eq!(body["thread_ts"], "1700000000.000100");
    }

    #[tokio::test]
    async fn update_message_hits_chat_update() {
        let (base, h) = fake_once(r#"{"ok":true,"ts":"1700000000.000100"}"#).await;
        let out = client(&base)
            .update_message("C0152CD63", "1700000000.000100", "edited digest")
            .await
            .unwrap();
        assert_eq!(out["ts"], "1700000000.000100");
        let req = h.await.unwrap();
        assert_eq!(req.path, "/chat.update");
        let body: Value = serde_json::from_str(&req.body).unwrap();
        assert_eq!(body["ts"], "1700000000.000100");
        assert_eq!(body["text"], "edited digest");
    }

    #[tokio::test]
    async fn history_reverses_to_oldest_first() {
        // Slack returns newest-first; the client must reverse to oldest-first.
        let (base, h) = fake_once(
            r#"{"ok":true,"messages":[
                {"ts":"3","user":"U3","text":"third"},
                {"ts":"2","bot_id":"B2","text":"second"},
                {"ts":"1","user":"U1","text":"first"}]}"#,
        )
        .await;
        let out = client(&base)
            .history("C0152CD63", Some("0"), 50)
            .await
            .unwrap();
        let msgs = out["messages"].as_array().unwrap();
        assert_eq!(msgs.len(), 3);
        assert_eq!(msgs[0]["ts"], "1", "oldest first");
        assert_eq!(msgs[2]["ts"], "3", "newest last");
        assert_eq!(msgs[1]["bot_id"], "B2");
        assert_eq!(out["latest_ts"], "3");
        let req = h.await.unwrap();
        assert_eq!(req.method, "GET");
        assert_eq!(req.path, "/conversations.history");
        assert!(req.query.contains("oldest=0"), "query was: {}", req.query);
        assert!(req.query.contains("limit=50"), "query was: {}", req.query);
    }

    #[tokio::test]
    async fn replies_keeps_chronological_order() {
        let (base, h) = fake_once(
            r#"{"ok":true,"messages":[
                {"ts":"10","user":"U1","text":"parent"},
                {"ts":"11","user":"U2","text":"reply-a"},
                {"ts":"12","user":"U3","text":"reply-b"}]}"#,
        )
        .await;
        let out = client(&base)
            .replies("C0152CD63", "10", None, 100)
            .await
            .unwrap();
        let msgs = out["messages"].as_array().unwrap();
        assert_eq!(msgs.len(), 3);
        assert_eq!(msgs[0]["ts"], "10", "parent first, order preserved");
        assert_eq!(msgs[2]["ts"], "12");
        assert_eq!(out["thread_ts"], "10");
        assert_eq!(out["latest_ts"], "12");
        let req = h.await.unwrap();
        assert_eq!(req.path, "/conversations.replies");
        assert!(req.query.contains("ts=10"), "query was: {}", req.query);
    }

    #[tokio::test]
    async fn pin_unpin_and_list() {
        let (base, h) = fake_once(r#"{"ok":true}"#).await;
        client(&base).pin("C0152CD63", "1.0").await.unwrap();
        let req = h.await.unwrap();
        assert_eq!(req.path, "/pins.add");
        let body: Value = serde_json::from_str(&req.body).unwrap();
        assert_eq!(body["timestamp"], "1.0");

        let (base, h) = fake_once(r#"{"ok":true}"#).await;
        client(&base).unpin("C0152CD63", "1.0").await.unwrap();
        assert_eq!(h.await.unwrap().path, "/pins.remove");

        let (base, h) = fake_once(
            r#"{"ok":true,"items":[{"type":"message","message":{"ts":"1.0","text":"pinned"}}]}"#,
        )
        .await;
        let out = client(&base).pins_list("C0152CD63").await.unwrap();
        assert_eq!(out["items"][0]["message"]["ts"], "1.0");
        let req = h.await.unwrap();
        assert_eq!(req.method, "GET");
        assert_eq!(req.path, "/pins.list");
    }

    #[tokio::test]
    async fn users_lookup_by_email() {
        let (base, h) =
            fake_once(r#"{"ok":true,"user":{"id":"U01ECE7D9E","name":"captain"}}"#).await;
        let out = client(&base)
            .users_lookup("captain@example.com")
            .await
            .unwrap();
        assert_eq!(out["user_id"], "U01ECE7D9E");
        assert_eq!(out["user"]["name"], "captain");
        let req = h.await.unwrap();
        assert_eq!(req.path, "/users.lookupByEmail");
        assert!(
            req.query.contains("email=captain%40example.com")
                || req.query.contains("email=captain@example.com"),
            "query was: {}",
            req.query
        );
    }

    #[tokio::test]
    async fn resolve_channel_by_name_via_conversations_list() {
        let (base, h) = fake_once(
            r#"{"ok":true,"channels":[{"name":"nostromo-fleet-ask","id":"C0CCC5CEFD"}]}"#,
        )
        .await;
        let id = client(&base)
            .resolve_channel("#nostromo-fleet-ask")
            .await
            .unwrap();
        assert_eq!(id, "C0CCC5CEFD");
        let req = h.await.unwrap();
        assert_eq!(req.path, "/conversations.list");
    }

    #[tokio::test]
    async fn api_error_surfaces_slack_error_code() {
        let (base, h) = fake_once(r#"{"ok":false,"error":"channel_not_found"}"#).await;
        let err = client(&base)
            .post_message("C0152CD63", "hi")
            .await
            .unwrap_err();
        assert!(err.contains("channel_not_found"), "got: {err}");
        let _ = h.await.unwrap();
    }
}
