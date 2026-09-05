//! `BridgeAdapter` — the only adapter that reaches another host (§9.4.3). It dials
//! a ship's `bridge` over the WireGuard endpoint carried in the Docking Code,
//! pins the ship's TLS identity, presents the durable credential, and consumes
//! `flag-wire v1`.
//!
//! Contract: conformed to the LANDED S4.2 bridge (bridge/src/main.rs on main, #249):
//! `POST /pair {cred(hex), client_id, client_label}` → broker `/pairing/consume`
//! (`{ok, client_id, scope, expires_at, first_bind, identity}`); every authed request
//! carries `Authorization: Bearer nkc1_<hex-cred>` (the bridge strips `nkc1_`,
//! hex-decodes, sha256-matches the peer cache); writes are `{text, press_enter,
//! submit, confirm?}` / `{key, confirm?}` / `{text, option_key?}` and the bridge
//! stamps `origin`/`by` server-side. Deny reasons map in `body_to_rejection`.
//!
//! Transport note: this dials over `http://` / `ws://` (fake ship, and a real bridge
//! reached through a loopback tunnel). The pinned-cert `wss` connector + reqwest
//! rustls backend for a DIRECT WireGuard dial land in S5.7 with the S4.6 MSRV check;
//! the pin-check control flow ("mismatch aborts before `/pair`") is already in place
//! and tested via an injected [`CertSource`].

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use async_stream::stream;
use async_trait::async_trait;
use futures_util::stream::{BoxStream, StreamExt};
use futures_util::SinkExt;
use serde_json::json;
use tokio::net::TcpStream;
use tokio_tungstenite::tungstenite::Message as WsMessage;
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream};

use crate::adapter::{
    AdapterCaps, AdapterError, AttachHint, ConnectError, ControlKey, HarnessAdapter, HarnessEvent,
    InputOpts, Origin, PaneRef, Rejection, SlotsView, StreamKind,
};
use crate::model::{
    ConsoleRecord, Health, Identity, PairingRecord, PaneSummary, Scope, Secret, Summary,
    UnpairReason, UsageView,
};
use crate::pin::{verify_pin, CertSource};
use crate::wire::Envelope;

use base64::Engine as _;

type UpstreamWs = WebSocketStream<MaybeTlsStream<TcpStream>>;

/// Reconnect backoff (§9.4.3: 0.5 → 15 s). Configurable so tests run fast while
/// exercising the real exponential-growth-and-cap path.
#[derive(Clone, Copy, Debug)]
pub struct BackoffConfig {
    pub base: Duration,
    pub cap: Duration,
    pub factor: u32,
}

impl Default for BackoffConfig {
    fn default() -> Self {
        BackoffConfig {
            base: Duration::from_millis(500),
            cap: Duration::from_secs(15),
            factor: 2,
        }
    }
}

impl BackoffConfig {
    /// The next backoff after `prev`, grown by `factor` and clamped to `cap`.
    /// Pure and total, so it is unit-tested directly for the exact sequence.
    pub fn next(&self, prev: Duration) -> Duration {
        let grown = prev.saturating_mul(self.factor.max(1));
        grown.min(self.cap)
    }
}

/// How to reach one ship's bridge.
#[derive(Clone, Debug)]
pub struct BridgeConfig {
    /// Base HTTP(S) URL, no trailing slash, e.g. `http://127.0.0.1:PORT` (fake) or
    /// `https://192.0.2.101:8922` (real). The WS base is derived (`http`→`ws`).
    pub base_http: String,
    pub base_ws: String,
    /// The console's stable client id (persisted outside the keychain — §9.5).
    pub client_id: String,
    pub client_label: String,
    pub client_version: String,
    pub backoff: BackoffConfig,
    /// Verify the ship's TLS SPKI against the record's pin before `/pair` via the
    /// injected [`CertSource`]. Default `true` (the S5.1 unit-test path). The daemon
    /// sets this `false` for the LIVE path because the pin is enforced by the TLS
    /// handshake instead (`pin` below + `https`/`wss`), which fails a bad pin before
    /// any HTTP request — the credential never leaves.
    pub verify_pin: bool,
    /// The Docking Code pin (12 or 32 bytes). When non-empty AND `base_http` is
    /// `https`, the adapter dials over TLS with a rustls config pinned to it
    /// (`crate::tls::pinned_client_config`), enforcing `sha256(SPKI)[:n] == pin`.
    pub pin: Vec<u8>,
}

impl BridgeConfig {
    /// Build from a base HTTP URL, deriving the WS base and defaulting the rest.
    pub fn new(base_http: impl Into<String>, client_id: impl Into<String>) -> Self {
        let base_http = base_http.into();
        let base_http = base_http.trim_end_matches('/').to_string();
        let base_ws = base_http.replacen("http", "ws", 1);
        BridgeConfig {
            base_http,
            base_ws,
            client_id: client_id.into(),
            client_label: "flag-bridge".to_string(),
            client_version: env!("CARGO_PKG_VERSION").to_string(),
            backoff: BackoffConfig::default(),
            verify_pin: true,
            pin: Vec::new(),
        }
    }
}

/// Live per-ship auth state, set by `connect`/`resume`.
#[derive(Default)]
struct AdapterState {
    instance_id: Option<String>,
    credential: Option<Secret>,
    scope: Option<Scope>,
}

pub struct BridgeAdapter {
    cfg: BridgeConfig,
    http: reqwest::Client,
    cert_source: Arc<dyn CertSource>,
    state: Arc<Mutex<AdapterState>>,
    /// The pinned rustls config for `https`/`wss`, or `None` for plaintext.
    tls: Option<Arc<rustls::ClientConfig>>,
}

impl BridgeAdapter {
    pub fn new(cfg: BridgeConfig, cert_source: Arc<dyn CertSource>) -> Self {
        // Pin the transport when dialing TLS with a pin (the LIVE secure path, S5.7).
        let tls = if cfg.base_http.starts_with("https") && !cfg.pin.is_empty() {
            Some(Arc::new(crate::tls::pinned_client_config(&cfg.pin)))
        } else {
            None
        };
        let http = match &tls {
            Some(c) => reqwest::Client::builder()
                .use_preconfigured_tls((**c).clone())
                .build()
                .unwrap_or_else(|_| reqwest::Client::new()),
            None => reqwest::Client::new(),
        };
        BridgeAdapter {
            cfg,
            http,
            cert_source,
            state: Arc::new(Mutex::new(AdapterState::default())),
            tls,
        }
    }

    /// Re-attach a stored console record without re-pairing (console restart):
    /// the credential and instance_id came from a prior successful `connect`.
    pub fn resume(&self, credential: Secret, instance_id: String, scope: Scope) {
        let mut st = self.state.lock().unwrap();
        st.credential = Some(credential);
        st.instance_id = Some(instance_id);
        st.scope = Some(scope);
    }

    fn credential(&self) -> Option<Secret> {
        self.state.lock().unwrap().credential.clone()
    }

    fn instance_id(&self) -> String {
        self.state
            .lock()
            .unwrap()
            .instance_id
            .clone()
            .unwrap_or_default()
    }

    /// The scope the ship granted at pair (`view`/`control`/`xo`), if known. Drives the
    /// console's arm-to-type gate (S6 Stage 2b): a `view` console never arms.
    pub fn scope(&self) -> Option<Scope> {
        self.state.lock().unwrap().scope
    }

    fn url(&self, path: &str) -> String {
        format!("{}{}", self.cfg.base_http, path)
    }

    /// A bearer-authenticated GET returning the parsed body, mapping status → error.
    async fn get_json<T: serde::de::DeserializeOwned>(
        &self,
        path: &str,
    ) -> Result<Option<T>, AdapterError> {
        let cred = self.credential().ok_or(AdapterError::NotConnected)?;
        let resp = self
            .http
            .get(self.url(path))
            .bearer_auth(nkc1_bearer(&cred))
            .send()
            .await
            .map_err(|e| AdapterError::Transport(e.to_string()))?;
        match resp.status().as_u16() {
            200 => {
                let body = resp
                    .bytes()
                    .await
                    .map_err(|e| AdapterError::Transport(e.to_string()))?;
                if body.is_empty() {
                    return Ok(None);
                }
                // `null` bodies decode to None via Option<T>.
                serde_json::from_slice::<Option<T>>(&body)
                    .map_err(|e| AdapterError::Decode(e.to_string()))
            }
            204 | 404 => Ok(None),
            401 => Err(AdapterError::Unauthorized),
            s => Err(AdapterError::Transport(format!("status {s}"))),
        }
    }
}

/// Milliseconds since the epoch (wall-clock; used only for LinkLost `since_ms`).
fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

/// The console bearer for an authed request: `nkc1_<hex-cred>`. The bridge strips
/// `nkc1_`, hex-decodes and sha256-matches the peer cache (bridge/src/auth.rs). NOT
/// used on `/pair`, whose body carries the bare hex `cred` (broker hex-decodes it).
fn nkc1_bearer(cred: &Secret) -> String {
    format!("nkc1_{}", cred.expose())
}

/// Map a guard-rejection body to a typed [`Rejection`] (the broker's frozen reason
/// strings — §7 wire freeze — plus the S4.2 console-auth deny reasons from
/// bridge/src/main.rs `deny_response`).
fn body_to_rejection(status: u16, body: &str) -> Rejection {
    let b = body.to_ascii_lowercase();
    if status == 401 || b.contains("unauthorized") {
        return Rejection::Unauthorized;
    }
    for (needle, rej) in [
        // S4.2 console-auth deny reasons (bridge/src/main.rs deny_response).
        ("view-scope", Rejection::ViewScope),
        ("control-window-closed", Rejection::OutsideControlWindow),
        ("xo-confirm-required", Rejection::XoConfirmRequired),
        ("broker-unreachable", Rejection::BrokerUnreachable),
        // broker guard reasons (frozen).
        ("inactive-controller", Rejection::InactiveController),
        ("console-active", Rejection::ConsoleActive),
        ("user-active", Rejection::UserActive),
        ("outside-control-window", Rejection::OutsideControlWindow),
        ("byte-whitelist", Rejection::ByteWhitelist),
        ("paused", Rejection::Paused),
        ("ready", Rejection::NotReady),
        ("role", Rejection::Role),
    ] {
        if b.contains(needle) {
            return rej;
        }
    }
    Rejection::Transport(format!("status {status}: {body}"))
}

enum WsConnErr {
    Unauthorized,
    Other(String),
}

/// Open the flag-wire WS with the bearer, distinguishing a 401 (revoked) from a
/// transport failure so the caller can go `Unpaired` vs `LinkLost`.
async fn ws_connect(
    ws_url: &str,
    bearer: &str,
    tls: Option<Arc<rustls::ClientConfig>>,
) -> Result<UpstreamWs, WsConnErr> {
    use tokio_tungstenite::tungstenite::client::IntoClientRequest;
    use tokio_tungstenite::tungstenite::http::header::AUTHORIZATION;
    let mut req = ws_url
        .into_client_request()
        .map_err(|e| WsConnErr::Other(e.to_string()))?;
    let val = format!("Bearer {bearer}")
        .parse()
        .map_err(|_| WsConnErr::Other("bad authorization header".into()))?;
    req.headers_mut().insert(AUTHORIZATION, val);
    // Pinned rustls connector for wss (a bad pin fails the handshake); plain otherwise.
    let connector = tls.map(tokio_tungstenite::Connector::Rustls);
    match tokio_tungstenite::connect_async_tls_with_config(req, None, false, connector).await {
        Ok((stream, _resp)) => Ok(stream),
        Err(tokio_tungstenite::tungstenite::Error::Http(resp)) if resp.status() == 401 => {
            Err(WsConnErr::Unauthorized)
        }
        Err(e) => Err(WsConnErr::Other(e.to_string())),
    }
}

/// Convert one decoded envelope into zero or more `HarnessEvent`s, applying
/// seq-dedupe (`out` frames with `seq <= applied` are dropped; a `snap` always
/// applies and resets the cursor — the fanout.rs invariant, mirrored console-side).
fn convert(
    env: Envelope,
    instance_id: &str,
    cursors: &mut HashMap<String, u64>,
    out: &mut Vec<HarnessEvent>,
) {
    match env {
        Envelope::Roster {
            panes,
            broker,
            identity,
            summary,
        } => {
            if let Some(id) = identity {
                out.push(HarnessEvent::Identity(id));
            }
            if let Some(s) = summary {
                out.push(HarnessEvent::Summary(Some(s)));
            }
            out.push(HarnessEvent::Roster(panes));
            if broker.eq_ignore_ascii_case("offline") {
                out.push(HarnessEvent::Health(Health::Degraded));
            }
        }
        Envelope::Snap { id, seq, b64, kind } => {
            cursors.insert(id.clone(), seq);
            out.push(HarnessEvent::Snap {
                pane: PaneRef::new(instance_id, id),
                kind: StreamKind::parse(kind.as_deref()),
                seq,
                bytes: decode_b64(&b64),
            });
        }
        Envelope::Out { id, seq, b64, kind } => {
            let applied = cursors.get(&id).copied().unwrap_or(0);
            if seq <= applied {
                return; // stale / pre-snapshot / duplicate — drop (§ fanout.rs)
            }
            cursors.insert(id.clone(), seq);
            out.push(HarnessEvent::Out {
                pane: PaneRef::new(instance_id, id),
                kind: StreamKind::parse(kind.as_deref()),
                seq,
                bytes: decode_b64(&b64),
            });
        }
        Envelope::Question { event, question } => {
            // Drop an unknown event value rather than crash the stream (§9.8 T5).
            if let Some(ev) = crate::inbox::QuestionEvent::parse(&event) {
                out.push(HarnessEvent::Question {
                    event: ev,
                    question,
                });
            }
        }
        Envelope::Bus { ev } => out.push(HarnessEvent::Bus(ev)),
        Envelope::BusSnapshot { events } => {
            for ev in events {
                out.push(HarnessEvent::Bus(ev));
            }
        }
        Envelope::Clients { clients } => out.push(HarnessEvent::Clients(clients)),
        // whoami/ping/pong/unknown carry no fleet-model event in v1.
        Envelope::Whoami { .. }
        | Envelope::Ping { .. }
        | Envelope::Pong { .. }
        | Envelope::Unknown => {}
    }
}

fn decode_b64(s: &str) -> Vec<u8> {
    base64::engine::general_purpose::STANDARD
        .decode(s)
        .unwrap_or_default()
}

#[async_trait]
impl HarnessAdapter for BridgeAdapter {
    async fn connect(&self, rec: &PairingRecord) -> Result<(), ConnectError> {
        // 1. Pin check FIRST — before any credential leaves the console (§9.5/T6).
        // Skipped only when the transport is plaintext (`verify_pin=false`): there is
        // no TLS cert to pin, so the check is deferred with the wss transport.
        if self.cfg.verify_pin {
            let spki = self
                .cert_source
                .peer_spki(&self.cfg.base_http)
                .await
                .map_err(|e| ConnectError::Transport(e.to_string()))?;
            // A bad record (empty/oversized pin) is also refused BEFORE sending: any
            // pin failure aborts with nothing sent. `?` would need From; be explicit.
            if verify_pin(&spki, &rec.pin).is_err() {
                return Err(ConnectError::PinMismatch);
            }
        }

        // 2. Only now present the credential. Body carries the cred (never a URL).
        let body = json!({
            "cred": rec.credential.expose(),
            "client_id": rec.client_id,
            "client_label": self.cfg.client_label,
            "client_version": self.cfg.client_version,
        });
        let resp = self
            .http
            .post(self.url("/pair"))
            .json(&body)
            .send()
            .await
            .map_err(|e| ConnectError::Transport(e.to_string()))?;
        let status = resp.status().as_u16();
        let text = resp.text().await.unwrap_or_default();
        match status {
            200 => {
                let v: serde_json::Value =
                    serde_json::from_str(&text).map_err(|e| ConnectError::Decode(e.to_string()))?;
                let instance_id = v
                    .get("identity")
                    .and_then(|i| i.get("instance_id"))
                    .and_then(|x| x.as_str())
                    .map(str::to_string)
                    // fall back to the record's endpoint so PaneRefs are still unique
                    .unwrap_or_else(|| self.cfg.base_http.clone());
                let scope = match v.get("scope").and_then(|x| x.as_str()) {
                    Some("control") => Scope::Control,
                    Some("xo") => Scope::Xo,
                    _ => Scope::View,
                };
                let mut st = self.state.lock().unwrap();
                st.instance_id = Some(instance_id);
                st.credential = Some(rec.credential.clone());
                st.scope = Some(scope);
                Ok(())
            }
            401 => Err(ConnectError::Unauthorized),
            403 => Err(ConnectError::BoundElsewhere(text)),
            410 => Err(ConnectError::Expired),
            s => Err(ConnectError::Transport(format!("status {s}: {text}"))),
        }
    }

    async fn identity(&self) -> Result<Identity, AdapterError> {
        self.get_json::<Identity>("/api/identity")
            .await?
            .ok_or(AdapterError::NotConnected)
    }

    async fn summary(&self) -> Result<Option<Summary>, AdapterError> {
        self.get_json::<Summary>("/api/summary").await
    }

    async fn roster(&self) -> Result<Vec<PaneSummary>, AdapterError> {
        Ok(self
            .get_json::<Vec<PaneSummary>>("/api/panes")
            .await?
            .unwrap_or_default())
    }

    fn subscribe(&self, panes: &[PaneRef]) -> BoxStream<'static, HarnessEvent> {
        // flag-wire v1 (S4.5): an empty `panes` streams every pane (the bridge
        // default); a non-empty list narrows this connection to those panes via a
        // `sub` frame, re-sent on each reconnect (the XO WALL "controllers only").
        // Only snap/out are filtered; the control plane is always delivered.
        let ws_url = format!("{}/ws", self.cfg.base_ws);
        let backoff_cfg = self.cfg.backoff;
        let credential = self.credential();
        let instance_id = self.instance_id();
        let sub_ids: Vec<String> = panes.iter().map(|p| p.pane_id.clone()).collect();
        let tls = self.tls.clone();

        stream! {
            let Some(cred) = credential else {
                // Not connected: surface a definitive fault, do not spin.
                yield HarnessEvent::Health(Health::Unpaired { reason: UnpairReason::Revoked });
                return;
            };
            let bearer = nkc1_bearer(&cred);
            let mut cursors: HashMap<String, u64> = HashMap::new();
            let mut backoff = backoff_cfg.base;
            loop {
                match ws_connect(&ws_url, &bearer, tls.clone()).await {
                    Ok(mut ws) => {
                        backoff = backoff_cfg.base; // reset on a good connection
                        // Narrow the pane-output subscription if asked (empty = all).
                        if !sub_ids.is_empty() {
                            let frame = json!({ "t": "sub", "panes": sub_ids }).to_string();
                            let _ = ws.send(WsMessage::Text(frame)).await;
                        }
                        while let Some(msg) = ws.next().await {
                            match msg {
                                Ok(WsMessage::Text(t)) => {
                                    if let Some(env) = Envelope::parse(&t) {
                                        let mut evs = Vec::new();
                                        convert(env, &instance_id, &mut cursors, &mut evs);
                                        for ev in evs { yield ev; }
                                    }
                                }
                                Ok(WsMessage::Close(_)) | Err(_) => break,
                                _ => {}
                            }
                        }
                        // Socket dropped → link lost; reconnect after backoff.
                        yield HarnessEvent::Health(Health::LinkLost { since_ms: now_ms() });
                    }
                    Err(WsConnErr::Unauthorized) => {
                        // Revoked/expired: no silent retry loop (§9.4.3). End here;
                        // re-pair is the caller's decision, at one probe/minute.
                        yield HarnessEvent::Health(Health::Unpaired { reason: UnpairReason::Revoked });
                        return;
                    }
                    Err(WsConnErr::Other(reason)) => {
                        tracing::debug!(reason = %reason, "flag-wire connect failed; link lost");
                        yield HarnessEvent::Health(Health::LinkLost { since_ms: now_ms() });
                    }
                }
                tokio::time::sleep(backoff).await;
                backoff = backoff_cfg.next(backoff);
            }
        }
        .boxed()
    }

    async fn input(&self, pane: &PaneRef, text: &str, opts: InputOpts) -> Result<(), Rejection> {
        let cred = self.credential().ok_or(Rejection::Unauthorized)?;
        let body = json!({ "text": text, "press_enter": opts.press_enter, "submit": opts.submit });
        let resp = self
            .http
            .post(self.url(&format!("/api/panes/{}/input", pane.pane_id)))
            .bearer_auth(nkc1_bearer(&cred))
            .json(&body)
            .send()
            .await
            .map_err(|e| Rejection::Transport(e.to_string()))?;
        let status = resp.status().as_u16();
        if (200..300).contains(&status) {
            Ok(())
        } else {
            let text = resp.text().await.unwrap_or_default();
            Err(body_to_rejection(status, &text))
        }
    }

    async fn control(
        &self,
        pane: &PaneRef,
        key: ControlKey,
        origin: Origin,
    ) -> Result<(), Rejection> {
        // The bridge stamps `origin` server-side from the peer record and drops any
        // client value (§9.8 T18); we pass ours only for the console's own audit.
        tracing::debug!(pane = %pane, key = key.wire(), ?origin, "console control send");
        let cred = self.credential().ok_or(Rejection::Unauthorized)?;
        let body = json!({ "key": key.wire() });
        let resp = self
            .http
            .post(self.url(&format!("/api/panes/{}/control", pane.pane_id)))
            .bearer_auth(nkc1_bearer(&cred))
            .json(&body)
            .send()
            .await
            .map_err(|e| Rejection::Transport(e.to_string()))?;
        let status = resp.status().as_u16();
        if (200..300).contains(&status) {
            Ok(())
        } else {
            let text = resp.text().await.unwrap_or_default();
            Err(body_to_rejection(status, &text))
        }
    }

    async fn set_paused(&self, pane: &PaneRef, paused: bool) -> Result<(), Rejection> {
        let cred = self.credential().ok_or(Rejection::Unauthorized)?;
        let resp = self
            .http
            .post(self.url(&format!("/api/panes/{}/paused", pane.pane_id)))
            .bearer_auth(nkc1_bearer(&cred))
            .json(&json!({ "paused": paused }))
            .send()
            .await
            .map_err(|e| Rejection::Transport(e.to_string()))?;
        let status = resp.status().as_u16();
        if (200..300).contains(&status) {
            Ok(())
        } else {
            let text = resp.text().await.unwrap_or_default();
            Err(body_to_rejection(status, &text))
        }
    }

    async fn answer_question(
        &self,
        id: &str,
        text: &str,
        option_key: Option<u8>,
    ) -> Result<(), Rejection> {
        let cred = self.credential().ok_or(Rejection::Unauthorized)?;
        let mut body = json!({ "text": text });
        if let Some(k) = option_key {
            body["option_key"] = json!(k);
        }
        // The bridge stamps `by` server-side and drops any client value (§9.6.1);
        // we never send provenance.
        let resp = self
            .http
            .post(self.url(&format!("/api/questions/{id}/answer")))
            .bearer_auth(nkc1_bearer(&cred))
            .json(&body)
            .send()
            .await
            .map_err(|e| Rejection::Transport(e.to_string()))?;
        let status = resp.status().as_u16();
        if (200..300).contains(&status) {
            Ok(())
        } else {
            let text = resp.text().await.unwrap_or_default();
            Err(body_to_rejection(status, &text))
        }
    }

    async fn scrollback(&self, pane: &PaneRef, lines: u32) -> Result<String, AdapterError> {
        let cred = self.credential().ok_or(AdapterError::NotConnected)?;
        let resp = self
            .http
            .get(self.url(&format!("/api/panes/{}/scrollback", pane.pane_id)))
            .query(&[("lines", lines)])
            .bearer_auth(nkc1_bearer(&cred))
            .send()
            .await
            .map_err(|e| AdapterError::Transport(e.to_string()))?;
        match resp.status().as_u16() {
            200 => resp
                .text()
                .await
                .map_err(|e| AdapterError::Transport(e.to_string())),
            401 => Err(AdapterError::Unauthorized),
            s => Err(AdapterError::Transport(format!("status {s}"))),
        }
    }

    async fn usage(&self) -> Result<Option<UsageView>, AdapterError> {
        self.get_json::<UsageView>("/api/usage").await
    }

    async fn slots(&self) -> Result<Option<SlotsView>, AdapterError> {
        self.get_json::<SlotsView>("/api/slots").await
    }

    async fn list_consoles(&self) -> Result<Vec<ConsoleRecord>, AdapterError> {
        let Some(v) = self
            .get_json::<serde_json::Value>("/api/pairing/clients/active")
            .await?
        else {
            return Ok(vec![]);
        };
        let clients = v
            .get("clients")
            .and_then(|c| c.as_array())
            .cloned()
            .unwrap_or_default();
        clients
            .into_iter()
            .map(|c| {
                serde_json::from_value::<ConsoleRecord>(c)
                    .map_err(|e| AdapterError::Decode(e.to_string()))
            })
            .collect()
    }

    fn attach_hint(&self, _pane: &PaneRef) -> AttachHint {
        // The bridge streams pty bytes we render ourselves.
        AttachHint::Inline
    }

    fn capabilities(&self) -> AdapterCaps {
        AdapterCaps {
            can_input: true,
            can_control: true,
            can_pair: true,
            stream_kinds: vec![StreamKind::Pty, StreamKind::Ndjson],
        }
    }
}
