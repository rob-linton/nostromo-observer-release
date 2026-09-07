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

use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::Mutex;

/// One operator entry in `~/.nostromo-review-term/slack-operators.json`. `scopes` are
/// `answer` and/or `plan` (a later teammate can be granted rights on chosen
/// ships only, MASTER_PLAN §9.6.1 / decision 16). S0.6 only needs the `user` id
/// for the `is_operator` classification; scope-specific enforcement is S2.8.
#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
pub struct OperatorEntry {
    pub user: String,
    #[serde(default)]
    pub scopes: Vec<String>,
}

/// Wire container so the file may be either `{"operators":[...]}` or a bare
/// `[...]` array — both are accepted.
#[derive(Deserialize)]
#[serde(untagged)]
enum OperatorsFile {
    Wrapped { operators: Vec<OperatorEntry> },
    Bare(Vec<OperatorEntry>),
}

/// Load the operator allowlist from `<dir>/slack-operators.json`. A missing or
/// unparseable file yields an empty allowlist (no operators), never an error —
/// Slack classification must never fail the tick.
pub fn load_operators(dir: &Path) -> Vec<OperatorEntry> {
    match std::fs::read_to_string(dir.join("slack-operators.json")) {
        // The JSON file is AUTHORITATIVE when present. A present-but-unparseable file stays
        // empty (an operator authored it; a corrupt file is their error to see, not one the
        // env should silently paper over).
        Ok(s) => match serde_json::from_str::<OperatorsFile>(&s) {
            Ok(OperatorsFile::Wrapped { operators }) => operators,
            Ok(OperatorsFile::Bare(v)) => v,
            Err(_) => Vec::new(),
        },
        // File ABSENT -> honour the documented deploy path: `setup.sh` writes
        // `NOSTROMO_SLACK_OPERATORS` into `.env` and claims it reaches the allowlist. Nothing
        // wrote the JSON, so before this an operator who followed the docs got an EMPTY
        // allowlist and every one of their own top-level `-ask` answers was dropped as
        // is_operator=false (DoD-8 gap). Parse the env var as the fallback allowlist.
        Err(_) => operators_from_env(std::env::var("NOSTROMO_SLACK_OPERATORS").ok().as_deref()),
    }
}

/// Parse the `NOSTROMO_SLACK_OPERATORS` env value (comma-separated Slack user ids) into the
/// allowlist, each id granted the default `answer` + `plan` scopes. Pure over its input so it
/// is tested without touching the process environment. `None`/empty -> no operators.
pub fn operators_from_env(val: Option<&str>) -> Vec<OperatorEntry> {
    val.unwrap_or("")
        .split(',')
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| OperatorEntry {
            user: s.to_string(),
            scopes: vec!["answer".to_string(), "plan".to_string()],
        })
        .collect()
}

/// Classify a Slack message's author for the FLAG-class / operator rules
/// (MASTER_PLAN §9.4.4, §9.6.1): a message carrying a `bot_id` is authored by a
/// **bot** and is NEVER the operator, regardless of any `user` field or text
/// prefix (red-team finding R-3.1). Otherwise it is a `user` message, and it is
/// the operator only if its `user` id is in the allowlist. Returns
/// `(author_kind, is_operator)`.
pub fn classify_author(msg: &Value, operators: &[OperatorEntry]) -> (&'static str, bool) {
    let has_bot = msg
        .get("bot_id")
        .map(|v| !v.is_null())
        .unwrap_or(false);
    if has_bot {
        return ("bot", false);
    }
    let is_operator = msg
        .get("user")
        .and_then(Value::as_str)
        .map(|u| operators.iter().any(|o| o.user == u))
        .unwrap_or(false);
    ("user", is_operator)
}

#[derive(Clone)]
pub struct Slack {
    token: Option<Arc<String>>,
    http: reqwest::Client,
    /// channel name -> id cache (resolved via conversations.list).
    chan_cache: Arc<Mutex<HashMap<String, String>>>,
    /// Operator allowlist (from `slack-operators.json`), used to stamp
    /// `is_operator` on polled messages. Loaded at construction; S2.8 adds live
    /// reloads via the broker Slack timer.
    operators: Arc<Vec<OperatorEntry>>,
    /// Web API base URL, `{base}/{method}`. Defaults to the real Slack endpoint;
    /// overridable via `$OBSERVER_SLACK_API_BASE` (a live mock) and by the
    /// in-crate `for_test` constructor (the fake-slack test server), so every
    /// Slack path is exercised by `cargo test` without touching slack.com.
    base: Arc<String>,
}

/// Default Slack Web API base.
const SLACK_API_BASE: &str = "https://slack.com/api";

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
            operators: Arc::new(Vec::new()),
            base: Arc::new(SLACK_API_BASE.to_string()),
        }
    }

    /// Construct a Slack pointed at a test server `base` (`{base}/{method}`) with
    /// an explicit token and operator allowlist. Test-only; used by the
    /// in-crate `fake_slack` server so the whole client path (resolve, post,
    /// history, classification) is a `cargo test`, never a call to slack.com.
    #[cfg(test)]
    pub fn for_test(base: impl Into<String>, token: Option<&str>, operators: Vec<OperatorEntry>) -> Self {
        Self {
            token: token.map(|t| Arc::new(t.to_string())),
            http: reqwest::Client::new(),
            chan_cache: Arc::new(Mutex::new(HashMap::new())),
            operators: Arc::new(operators),
            base: Arc::new(base.into()),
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
        let base = std::env::var("OBSERVER_SLACK_API_BASE")
            .ok()
            .map(|s| s.trim().trim_end_matches('/').to_string())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| SLACK_API_BASE.to_string());
        Self {
            token: token.map(Arc::new),
            http,
            chan_cache: Arc::new(Mutex::new(HashMap::new())),
            operators: Arc::new(load_operators(dir)),
            base: Arc::new(base),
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
    /// `{ok, channel, messages:[{ts,user,bot_id,text,author_kind,is_operator}], latest_ts}`.
    /// `author_kind` is `"bot"` or `"user"` and `is_operator` is true only for a
    /// `user` message whose author is in the operator allowlist — a `bot` is
    /// never the operator (see `classify_author`).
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
                        let (author_kind, is_operator) = classify_author(m, &self.operators);
                        json!({
                            "ts": m.get("ts"),
                            "user": m.get("user"),
                            "bot_id": m.get("bot_id"),
                            "text": m.get("text"),
                            "author_kind": author_kind,
                            "is_operator": is_operator,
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

#[cfg(test)]
mod tests {
    use super::*;

    /// `NOSTROMO_SLACK_OPERATORS` is process-global; any test that reads or writes it must hold
    /// this so cargo's parallel threads cannot see each other's env mutations.
    static ENV_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

    fn op(user: &str, scopes: &[&str]) -> OperatorEntry {
        OperatorEntry {
            user: user.to_string(),
            scopes: scopes.iter().map(|s| s.to_string()).collect(),
        }
    }

    #[test]
    fn classify_author_bot_never_operator() {
        let ops = vec![op("U_OP", &["answer", "plan"])];
        // Exhaustive over the author classes (non-vacuity: assert every case ran).
        let cases: Vec<(&str, Value, (&str, bool))> = vec![
            // A bot message is NEVER the operator — even if it also carries a
            // `user` field that IS in the allowlist (R-3.1).
            (
                "bot_with_allowlisted_user",
                json!({"bot_id": "B1", "user": "U_OP", "text": "hi"}),
                ("bot", false),
            ),
            (
                "bot_no_user",
                json!({"bot_id": "B2", "text": "hi"}),
                ("bot", false),
            ),
            // A user in the allowlist is the operator.
            (
                "allowlisted_user",
                json!({"user": "U_OP", "text": "DALLAS-q1: after"}),
                ("user", true),
            ),
            // A user NOT in the allowlist is a human but not the operator.
            (
                "other_human",
                json!({"user": "U_STRANGER", "text": "hello"}),
                ("user", false),
            ),
            // Neither user nor bot_id (e.g. a system/join message) -> user, not operator.
            (
                "no_author",
                json!({"text": "channel created"}),
                ("user", false),
            ),
            // bot_id explicitly null is not a bot.
            (
                "null_bot_id_allowlisted",
                json!({"bot_id": Value::Null, "user": "U_OP"}),
                ("user", true),
            ),
        ];
        let mut checked = 0;
        for (name, msg, want) in &cases {
            let got = classify_author(msg, &ops);
            assert_eq!(got, *want, "case {name}: classify_author mismatch");
            checked += 1;
        }
        assert_eq!(checked, 6, "non-vacuity: every author-class case must be checked");
    }

    #[test]
    fn env_allowlist_makes_a_configured_author_operator_via_the_documented_path() {
        // DoD-8: with NO slack-operators.json (the state the deploy docs actually leave), the
        // documented `NOSTROMO_SLACK_OPERATORS` env var MUST populate the allowlist so an
        // operator's own top-level `-ask` answer classifies is_operator=true. RED before the
        // env fallback existed (env ignored -> empty allowlist -> is_operator=false).
        let _g = ENV_LOCK.lock().unwrap();
        let dir = tempfile::tempdir().unwrap(); // no JSON file written -> file-absent branch
        std::env::set_var("NOSTROMO_SLACK_OPERATORS", " review-actor-2 ,U09ZZZZ , ");
        let ops = load_operators(dir.path());
        std::env::remove_var("NOSTROMO_SLACK_OPERATORS");

        // trimmed + empty-segment-dropped, default answer+plan scopes
        assert_eq!(ops, vec![op("review-actor-2", &["answer", "plan"]), op("U09ZZZZ", &["answer", "plan"])],
            "env ids parse into the allowlist with default scopes");
        // an author IN the env allowlist -> is_operator=true
        let (k, is_op) = classify_author(&serde_json::json!({"user":"review-actor-2","text":"GO run 10"}), &ops);
        assert_eq!(k, "user");
        assert!(is_op, "an env-configured operator id classifies is_operator=true");
        // an author NOT in it -> stays false
        let (_, stranger) = classify_author(&serde_json::json!({"user":"U_STRANGER","text":"GO"}), &ops);
        assert!(!stranger, "an author absent from the env allowlist stays is_operator=false");
        // a JSON file, when present, still WINS over the env (JSON authoritative)
        std::fs::write(dir.path().join("slack-operators.json"), r#"[{"user":"U_JSON"}]"#).unwrap();
        std::env::set_var("NOSTROMO_SLACK_OPERATORS", "review-actor-2");
        let ops2 = load_operators(dir.path());
        std::env::remove_var("NOSTROMO_SLACK_OPERATORS");
        assert_eq!(ops2, vec![op("U_JSON", &[])], "present JSON overrides the env fallback");
    }

    #[test]
    fn load_operators_accepts_both_shapes_and_missing() {
        let _g = ENV_LOCK.lock().unwrap();
        std::env::remove_var("NOSTROMO_SLACK_OPERATORS"); // deterministic: no env fallback here
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("slack-operators.json");

        // Missing file AND no env -> empty, never an error.
        assert!(load_operators(dir.path()).is_empty(), "missing file + no env -> empty");

        // Wrapped object form.
        std::fs::write(
            &p,
            r#"{"operators":[{"user":"U1","scopes":["answer"]},{"user":"U2","scopes":["answer","plan"]}]}"#,
        )
        .unwrap();
        let w = load_operators(dir.path());
        assert_eq!(w.len(), 2, "wrapped form parses both entries");
        assert_eq!(w[0], op("U1", &["answer"]));
        assert_eq!(w[1], op("U2", &["answer", "plan"]));

        // Bare array form.
        std::fs::write(&p, r#"[{"user":"U3"}]"#).unwrap();
        let b = load_operators(dir.path());
        assert_eq!(b.len(), 1, "bare array form parses");
        assert_eq!(b[0], op("U3", &[]), "missing scopes default to empty");

        // Garbage -> empty, never an error.
        std::fs::write(&p, "not json").unwrap();
        assert!(load_operators(dir.path()).is_empty(), "unparseable -> empty");
    }

    /// Both-halves end-to-end (S0.7): drive the REAL Slack client `history()`
    /// against the fake Slack server and assert the broker stamps
    /// `author_kind` / `is_operator` correctly — a bot is never the operator
    /// even when it carries an allowlisted `user`; only an allowlisted human is.
    #[tokio::test]
    async fn slack_author_class() {
        let fake = crate::fake_slack::spawn().await;
        // A channel id (>= 9 chars, C + uppercase/digits) so resolve_channel
        // short-circuits and we exercise conversations.history directly.
        let ch = "C0C988C854";
        fake.seed_history(
            ch,
            vec![
                // allowlisted human -> user / operator
                json!({"ts": "100.000001", "user": "U_OP", "text": "DALLAS-q1: after the cert run"}),
                // bot (with an allowlisted user field!) -> bot / NEVER operator
                json!({"ts": "101.000001", "bot_id": "BFLAG", "user": "U_OP", "text": "🚩 nf1|verb=ask.answer"}),
                // non-allowlisted human -> user / not operator
                json!({"ts": "102.000001", "user": "U_STRANGER", "text": "hi"}),
            ],
        );
        let slack = Slack::for_test(fake.base(), Some("xoxb-test"), vec![op("U_OP", &["answer", "plan"])]);

        let v = slack.history(ch, None, 30).await.expect("history ok");
        let msgs = v.get("messages").and_then(Value::as_array).expect("messages array");
        assert_eq!(msgs.len(), 3, "non-vacuity: all three messages returned oldest-first");

        let field = |i: usize, k: &str| msgs[i].get(k).cloned().unwrap_or(Value::Null);
        // msg0 — allowlisted human
        assert_eq!(field(0, "author_kind"), json!("user"));
        assert_eq!(field(0, "is_operator"), json!(true));
        // msg1 — bot, even though it carries an allowlisted `user`
        assert_eq!(field(1, "author_kind"), json!("bot"));
        assert_eq!(field(1, "is_operator"), json!(false), "a bot is NEVER the operator (R-3.1)");
        // msg2 — non-allowlisted human
        assert_eq!(field(2, "author_kind"), json!("user"));
        assert_eq!(field(2, "is_operator"), json!(false));
    }

    /// The fake server can script `429`s; today the client surfaces them as an
    /// error (S2.8 adds the `Retry-After` retry). Proves both the harness and the
    /// client's error path.
    #[tokio::test]
    async fn fake_slack_throttle_surfaces_error() {
        let fake = crate::fake_slack::spawn().await;
        let ch = "C0EF072035";
        fake.seed_history(ch, vec![json!({"ts": "200.000001", "user": "U_OP", "text": "x"})]);
        fake.set_throttle(1); // the next API call returns 429

        let slack = Slack::for_test(fake.base(), Some("xoxb-test"), vec![]);
        assert!(
            slack.history(ch, None, 30).await.is_err(),
            "a scripted 429 surfaces as an error"
        );
        assert!(
            slack.history(ch, None, 30).await.is_ok(),
            "once the throttle is exhausted, history succeeds"
        );
    }
}
