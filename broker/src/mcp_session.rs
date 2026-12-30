//! The `/mcp` Streamable HTTP service and its session lifetime.
//!
//! rmcp's `LocalSessionManager` reaps a session after `keep_alive` with no
//! traffic. The XO reaches the broker over MCP only for sends (send_input,
//! ask_operator and the like); its ticks read the fleet over plain HTTP, so an
//! hour without an MCP call is normal. The next call then carried a reaped
//! `Mcp-Session-Id`, got `404 Session not found`, and Claude Code marked
//! term-broker disconnected and reconnected, so the XO lost its broker tools
//! for 10 to 50 s, right after the send (backlog
//! `term-broker-mcp-drops-after-send-input`: broker.log shows
//! `keep alive timeout after 3600000ms` an hour after the previous call, then
//! two `create new session` lines in the same millisecond as the next send).

use crate::mcp::TermBroker;
use crate::state::AppState;

use rmcp::transport::streamable_http_server::session::{
    local::LocalSessionManager, SessionState, SessionStore, SessionStoreError,
};
use rmcp::transport::streamable_http_server::{StreamableHttpServerConfig, StreamableHttpService};
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// How long a session with no MCP traffic keeps its in-memory worker. rmcp's
/// default is 300 s, shorter than a `/super-tick`. The reaper only frees memory:
/// [`SessionMemory`] brings a reaped session back on its next request.
pub const MCP_SESSION_IDLE: Duration = Duration::from_secs(3600);

/// The most sessions [`SessionMemory`] remembers. The broker mints about two per
/// XO (re)connect, a few hundred a month, and each entry is the client's
/// `initialize` parameters (well under 1 KB). Past the cap the oldest is
/// forgotten, and that one client re-initializes once, as it did before.
pub const SESSION_MEMORY_MAX: usize = 256;

/// The broker's own record of the MCP sessions it minted, keyed by
/// `Mcp-Session-Id`, so rmcp can restore one its idle reaper closed instead of
/// answering 404. Only ids this broker issued are restored (an unknown id still
/// gets 404), and every request still passes the bearer + Host middleware.
/// Memory only: a broker restart forgets them, as before.
#[derive(Default)]
pub struct SessionMemory {
    inner: Mutex<SessionMemoryInner>,
}

#[derive(Default)]
struct SessionMemoryInner {
    by_id: HashMap<String, SessionState>,
    /// Insertion order, oldest first, for the [`SESSION_MEMORY_MAX`] cap.
    order: VecDeque<String>,
}

#[cfg(test)]
impl SessionMemory {
    fn remembered(&self) -> usize {
        self.inner
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .by_id
            .len()
    }
}

#[async_trait::async_trait]
impl SessionStore for SessionMemory {
    async fn load(&self, session_id: &str) -> Result<Option<SessionState>, SessionStoreError> {
        let inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        Ok(inner.by_id.get(session_id).cloned())
    }

    async fn store(&self, session_id: &str, state: &SessionState) -> Result<(), SessionStoreError> {
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if inner
            .by_id
            .insert(session_id.to_owned(), state.clone())
            .is_none()
        {
            inner.order.push_back(session_id.to_owned());
        }
        while inner.order.len() > SESSION_MEMORY_MAX {
            if let Some(old) = inner.order.pop_front() {
                inner.by_id.remove(&old);
            }
        }
        Ok(())
    }

    /// rmcp calls this on a client's `DELETE /mcp` (an explicit end of session).
    async fn delete(&self, session_id: &str) -> Result<(), SessionStoreError> {
        let mut inner = self.inner.lock().unwrap_or_else(|p| p.into_inner());
        if inner.by_id.remove(session_id).is_some() {
            inner.order.retain(|id| id != session_id);
        }
        Ok(())
    }
}

/// Build the `/mcp` service: a fresh [`TermBroker`] per session (it holds only
/// the shared [`AppState`], so a restored session loses nothing), `idle` as the
/// in-memory reaper interval, and [`SessionMemory`] so a reaped session restores.
pub fn build_mcp_service(
    state: AppState,
    idle: Duration,
) -> StreamableHttpService<TermBroker, LocalSessionManager> {
    let mut mgr = LocalSessionManager::default();
    mgr.session_config.keep_alive = Some(idle);
    // `StreamableHttpServerConfig` is `#[non_exhaustive]`: start from the default.
    let mut config = StreamableHttpServerConfig::default();
    config.session_store = Some(Arc::new(SessionMemory::default()));
    StreamableHttpService::new(
        move || Ok(TermBroker::new(state.clone())),
        mgr.into(),
        config,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    struct Reply {
        status: u16,
        session_id: Option<String>,
        body: Value,
    }

    /// POST one JSON-RPC message to `/mcp` the way Claude Code does, and decode
    /// the SSE (or JSON) answer by name.
    async fn post(http: &reqwest::Client, url: &str, sid: Option<&str>, msg: Value) -> Reply {
        let mut req = http
            .post(url)
            .header("Content-Type", "application/json")
            .header("Accept", "application/json, text/event-stream")
            .json(&msg);
        if let Some(sid) = sid {
            req = req
                .header("Mcp-Session-Id", sid)
                .header("MCP-Protocol-Version", "2025-06-18");
        }
        let resp = req.send().await.expect("POST /mcp");
        let status = resp.status().as_u16();
        let session_id = resp
            .headers()
            .get("mcp-session-id")
            .and_then(|v| v.to_str().ok())
            .map(str::to_owned);
        let text = resp.text().await.unwrap_or_default();
        let body = text
            .lines()
            .filter_map(|l| l.strip_prefix("data:"))
            .map(str::trim)
            .filter(|d| !d.is_empty())
            .find_map(|d| serde_json::from_str::<Value>(d).ok())
            .or_else(|| serde_json::from_str(&text).ok())
            .unwrap_or(Value::Null);
        Reply {
            status,
            session_id,
            body,
        }
    }

    async fn serve(idle: Duration) -> String {
        let app =
            axum::Router::new().nest_service("/mcp", build_mcp_service(AppState::for_test(), idle));
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            axum::serve(listener, app).await.unwrap();
        });
        format!("http://{addr}/mcp")
    }

    async fn open_session(http: &reqwest::Client, url: &str) -> String {
        let init = post(
            http,
            url,
            None,
            json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{
                "protocolVersion":"2025-06-18","capabilities":{},
                "clientInfo":{"name":"idle-test","version":"0"}}}),
        )
        .await;
        assert_eq!(init.status, 200, "initialize: {}", init.body);
        let sid = init
            .session_id
            .expect("initialize must mint an Mcp-Session-Id");
        let ack = post(
            http,
            url,
            Some(&sid),
            json!({"jsonrpc":"2.0","method":"notifications/initialized"}),
        )
        .await;
        assert_eq!(ack.status, 202, "notifications/initialized");
        sid
    }

    fn tool_call(id: u64, name: &str, args: Value) -> Value {
        json!({"jsonrpc":"2.0","id":id,"method":"tools/call",
               "params":{"name":name,"arguments":args}})
    }

    /// The incident, end to end over real HTTP: a send, then a quiet spell longer
    /// than the reaper interval, then the next tool call on the SAME session id.
    /// Before the fix the reaper had closed the session and that call got
    /// `404 Session not found`, which makes Claude Code drop term-broker.
    #[tokio::test]
    async fn tool_call_after_idle_reap_keeps_the_session() {
        let idle = Duration::from_millis(300);
        let url = serve(idle).await;
        let http = reqwest::Client::new();
        let sid = open_session(&http, &url).await;

        let send = post(
            &http,
            &url,
            Some(&sid),
            tool_call(
                2,
                "send_input",
                json!({"pane_id":"no-such-pane","text":"x"}),
            ),
        )
        .await;
        assert_eq!(send.status, 200, "send_input round trip: {}", send.body);
        assert_eq!(
            send.body["id"], 2,
            "send_input answered by name: {}",
            send.body
        );

        // Let the reaper close the in-memory session.
        tokio::time::sleep(idle * 4).await;

        let after = post(&http, &url, Some(&sid), tool_call(3, "read_bus", json!({}))).await;
        assert_eq!(
            after.status, 200,
            "a tool call on a session the idle reaper closed must not get 404 \
             (that is what disconnects the XO's term-broker): {}",
            after.body
        );
        assert_eq!(after.body["id"], 3, "read_bus answered: {}", after.body);
        assert!(
            after.body["result"]["content"][0]["text"].is_string(),
            "read_bus must return its result, not an error: {}",
            after.body
        );
        // And it keeps working afterwards on the same id.
        let again = post(
            &http,
            &url,
            Some(&sid),
            tool_call(4, "list_slots", json!({})),
        )
        .await;
        assert_eq!(
            again.status, 200,
            "second call after restore: {}",
            again.body
        );
        assert_eq!(again.body["id"], 4);
    }

    /// The other half: the memory restores only ids this broker minted. A made-up
    /// session id still gets 404, so a client cannot conjure a session.
    #[tokio::test]
    async fn unknown_session_id_still_gets_404() {
        let url = serve(Duration::from_secs(3600)).await;
        let http = reqwest::Client::new();
        let _real = open_session(&http, &url).await;
        let bogus = post(
            &http,
            &url,
            Some("00000000-0000-4000-8000-12b9377cbe7e"),
            tool_call(2, "read_bus", json!({})),
        )
        .await;
        assert_eq!(
            bogus.status, 404,
            "an id the broker never issued: {}",
            bogus.body
        );
    }

    /// The memory is bounded: past the cap the oldest session is forgotten, and a
    /// DELETE forgets one at once.
    #[tokio::test]
    async fn session_memory_is_bounded_and_honours_delete() {
        let mem = SessionMemory::default();
        let state = SessionState::new(
            serde_json::from_value(json!({
            "protocolVersion":"2025-06-18","capabilities":{},
            "clientInfo":{"name":"t","version":"0"}}))
            .unwrap(),
        );
        for i in 0..SESSION_MEMORY_MAX + 5 {
            mem.store(&format!("s{i}"), &state).await.unwrap();
        }
        assert_eq!(mem.remembered(), SESSION_MEMORY_MAX);
        assert!(mem.load("s0").await.unwrap().is_none(), "oldest evicted");
        assert!(
            mem.load("s4").await.unwrap().is_none(),
            "oldest five evicted"
        );
        assert!(mem.load("s5").await.unwrap().is_some(), "sixth kept");
        // Re-storing a known id does not double-count it.
        mem.store("s5", &state).await.unwrap();
        assert_eq!(mem.remembered(), SESSION_MEMORY_MAX);
        mem.delete("s5").await.unwrap();
        assert!(mem.load("s5").await.unwrap().is_none(), "DELETE forgets it");
        assert_eq!(mem.remembered(), SESSION_MEMORY_MAX - 1);
    }
}
