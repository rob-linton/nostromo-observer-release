
use crate::AppState;

use axum::{
    body::Bytes,
    http::{header, StatusCode},
    response::{IntoResponse, Response},
};
use serde_json::Value;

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
            (
                status,
                [(header::CONTENT_TYPE, "application/json")],
                bytes,
            )
                .into_response()
        }
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Bytes::from(format!("{{\"error\":\"broker unreachable: {e}\"}}")),
        )
            .into_response(),
    }
}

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
