//! Thin reqwest client for the live broker's read-only + input surface.
//! Every call injects the broker bearer token (never exposed to the browser).
//! The bridge talks to the broker over loopback, so the broker's Host allowlist
//! and localhost bind are satisfied with zero broker config change.

use crate::AppState;

use axum::{
    body::Bytes,
    http::{header, StatusCode},
    response::{IntoResponse, Response},
};
use serde_json::Value;

/// Forward a POST (input / control) to the broker and relay its status + body
/// back to the browser verbatim, so guard rejections (paused / user_active /
/// not-ready) surface with the broker's own message.
pub async fn proxy_post(state: &AppState, path: &str, body: Value) -> Response {
    let url = format!("{}{}", state.broker_http, path);
    match state
        .http
        .post(&url)
        .bearer_auth(&state.broker_token)
        .json(&body)
        .send()
        .await
    {
        Ok(resp) => {
            let status =
                StatusCode::from_u16(resp.status().as_u16()).unwrap_or(StatusCode::BAD_GATEWAY);
            let bytes = resp.bytes().await.unwrap_or_default();
            (status, [(header::CONTENT_TYPE, "application/json")], bytes).into_response()
        }
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Bytes::from(format!("{{\"error\":\"broker unreachable: {e}\"}}")),
        )
            .into_response(),
    }
}

/// Forward a read-only GET to the broker and relay its status + body verbatim
/// (S4.4 / H10). Read-only proxies (`/api/identity`, `/api/summary`, `/api/slots`,
/// `/api/panes/:id/scrollback`) that carry no secrets and preserve the broker's
/// own status codes. `/api/usage` does NOT use this — it must strip account
/// uuid/email first (see [`get_json`] + the derive step in `main.rs`).
pub async fn proxy_get(state: &AppState, path: &str) -> Response {
    let url = format!("{}{}", state.broker_http, path);
    match state
        .http
        .get(&url)
        .bearer_auth(&state.broker_token)
        .send()
        .await
    {
        Ok(resp) => {
            let status =
                StatusCode::from_u16(resp.status().as_u16()).unwrap_or(StatusCode::BAD_GATEWAY);
            let bytes = resp.bytes().await.unwrap_or_default();
            (status, [(header::CONTENT_TYPE, "application/json")], bytes).into_response()
        }
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            [(header::CONTENT_TYPE, "application/json")],
            Bytes::from(format!("{{\"error\":\"broker unreachable: {e}\"}}")),
        )
            .into_response(),
    }
}

/// Forward a POST to a broker pairing route using the **bridge token** caller
/// class (`/pairing/consume`), relaying the broker's status + body verbatim so a
/// 410/403/401/503 reaches the console with the broker's own error.
pub async fn proxy_post_bridge_token(state: &AppState, path: &str, body: Value) -> Response {
    let url = format!("{}{}", state.broker_http, path);
    match state
        .http
        .post(&url)
        .bearer_auth(&state.bridge_token)
        .json(&body)
        .send()
        .await
    {
        Ok(resp) => {
            let status =
                StatusCode::from_u16(resp.status().as_u16()).unwrap_or(StatusCode::BAD_GATEWAY);
            let bytes = resp.bytes().await.unwrap_or_default();
            (status, [(header::CONTENT_TYPE, "application/json")], bytes).into_response()
        }
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            [(header::CONTENT_TYPE, "application/json")],
            Bytes::from(format!("{{\"error\":\"broker unreachable: {e}\"}}")),
        )
            .into_response(),
    }
}

/// Announce the bridge's console endpoint to the broker (H4 / S3.3): the broker
/// reflects it at `/identity.console.{advertised,tls,version}` and the mint points
/// the Docking Code at it. No-op without an advertised address or a bridge token.
/// `tls` reflects [`AppState::serves_tls`] — the broker's mint refuses `tls:false`,
/// so a real Docking Code mints only once the bridge serves TLS (H9).
pub async fn announce(state: &AppState) {
    let Some(adv) = &state.advertise_addr else {
        return;
    };
    if state.bridge_token.is_empty() {
        return;
    }
    let body = serde_json::json!({
        "advertised_addr": adv,
        "version": env!("CARGO_PKG_VERSION"),
        "tls": state.serves_tls,
    });
    let url = format!("{}/bridge/announce", state.broker_http);
    if let Err(e) = state
        .http
        .post(&url)
        .bearer_auth(&state.bridge_token)
        .json(&body)
        .send()
        .await
    {
        tracing::debug!("bridge announce failed: {e}");
    }
}

/// GET a broker route with the **bridge token** caller class and parse the JSON
/// (`/pairing/clients/active` — the console peer-cache source).
pub async fn get_json_bridge_token(state: &AppState, path: &str) -> anyhow::Result<Value> {
    let url = format!("{}{}", state.broker_http, path);
    let resp = state
        .http
        .get(&url)
        .bearer_auth(&state.bridge_token)
        .send()
        .await?
        .error_for_status()?;
    Ok(resp.json::<Value>().await?)
}

/// GET a broker route and parse the JSON body (for routes the bridge must
/// transform before serving, e.g. `/usage` → derived-numbers-only).
pub async fn get_json(state: &AppState, path: &str) -> anyhow::Result<Value> {
    let url = format!("{}{}", state.broker_http, path);
    let resp = state
        .http
        .get(&url)
        .bearer_auth(&state.broker_token)
        .send()
        .await?
        .error_for_status()?;
    Ok(resp.json::<Value>().await?)
}

/// GET /panes — the fleet roster as raw JSON values.
pub async fn get_panes(state: &AppState) -> anyhow::Result<Vec<Value>> {
    let url = format!("{}/panes", state.broker_http);
    let resp = state
        .http
        .get(&url)
        .bearer_auth(&state.broker_token)
        .send()
        .await?
        .error_for_status()?;
    Ok(resp.json::<Vec<Value>>().await?)
}

/// Current plain-text viewport for a pane (used by the colour-less fallback
/// path before the broker has the `/output` endpoint). The roster already
/// carries cols/rows, so only the text is needed here.
pub async fn get_screen(state: &AppState, pane_id: &str) -> anyhow::Result<String> {
    let url = format!("{}/panes/{}/screen", state.broker_http, pane_id);
    let resp = state
        .http
        .get(&url)
        .bearer_auth(&state.broker_token)
        .send()
        .await?
        .error_for_status()?;
    let v: Value = resp.json().await?;
    Ok(v.get("text")
        .and_then(|t| t.as_str())
        .unwrap_or("")
        .to_string())
}
