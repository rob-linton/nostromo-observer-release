//! Error type for HTTP handlers. Maps cleanly to status + JSON body.

use axum::{
    http::StatusCode,
    response::{IntoResponse, Response},
    Json,
};
use serde_json::json;

#[derive(Debug, thiserror::Error)]
pub enum AppError {
    #[error("unauthorized")]
    Unauthorized,
    #[error("forbidden: bad Host header")]
    BadHost,
    #[error("pane not found")]
    PaneNotFound,
    #[error("pane gone (closed or never registered)")]
    PaneGone,
    #[error("guard: {0}")]
    Guard(GuardRejection),
    #[error("bad request: {0}")]
    #[allow(dead_code)] // Reserved for future use; surfaces in IntoResponse.
    BadRequest(String),
    #[error("internal: {0}")]
    Internal(#[from] anyhow::Error),
    #[error("io: {0}")]
    Io(#[from] std::io::Error),
}

/// Server-side guard rejection. Precedence (per plan Operational invariants):
/// role -> inactive-controller -> paused -> user_active -> console_active -> ready.
/// `DoubleCtrlC` is a separate, key-specific refusal raised by the control
/// handlers (not part of the pane-state precedence chain).
#[derive(Debug, Clone, serde::Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum GuardRejection {
    Role { reason: &'static str },
    InactiveController { active_pane_id: Option<String> },
    Paused,
    UserActive { until_ms: i64 },
    /// H7 (S4.3): a remote console holds a live driver lease; another console or
    /// the MCP controller is refused until it lapses or is released.
    ConsoleActive { until_ms: i64, client: Option<String> },
    NotReady,
    /// H7 (S4.3): a second `C-c` to a pty pane within 5 s without
    /// `confirm_exit:true` (a double Ctrl-C exits Claude Code).
    DoubleCtrlC,
}

impl std::fmt::Display for GuardRejection {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            GuardRejection::Role { reason } => write!(f, "role:{reason}"),
            GuardRejection::InactiveController { .. } => write!(f, "inactive-controller"),
            GuardRejection::Paused => write!(f, "paused"),
            GuardRejection::UserActive { .. } => write!(f, "user-active"),
            GuardRejection::ConsoleActive { .. } => write!(f, "console-active"),
            GuardRejection::NotReady => write!(f, "not-ready"),
            GuardRejection::DoubleCtrlC => write!(f, "double-ctrl-c"),
        }
    }
}

impl IntoResponse for AppError {
    fn into_response(self) -> Response {
        let (status, body) = match &self {
            AppError::Unauthorized => {
                (StatusCode::UNAUTHORIZED, json!({ "error": "unauthorized" }))
            }
            AppError::BadHost => (StatusCode::FORBIDDEN, json!({ "error": "bad-host" })),
            AppError::PaneNotFound => (StatusCode::NOT_FOUND, json!({ "error": "not-found" })),
            AppError::PaneGone => (StatusCode::GONE, json!({ "error": "gone" })),
            AppError::Guard(g) => {
                let status = match g {
                    GuardRejection::NotReady => StatusCode::GONE,
                    // A double-C-c refusal is retryable with `confirm_exit:true`.
                    GuardRejection::DoubleCtrlC => StatusCode::CONFLICT,
                    _ => StatusCode::FORBIDDEN,
                };
                (status, json!({ "error": g.to_string(), "detail": g }))
            }
            AppError::BadRequest(m) => (
                StatusCode::BAD_REQUEST,
                json!({ "error": "bad-request", "detail": m }),
            ),
            AppError::Internal(e) => {
                tracing::error!("internal error: {e:?}");
                (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    json!({ "error": "internal" }),
                )
            }
            AppError::Io(e) => {
                tracing::error!("io error: {e:?}");
                (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    json!({ "error": "internal", "detail": e.to_string() }),
                )
            }
        };
        (status, Json(body)).into_response()
    }
}

pub type AppResult<T> = Result<T, AppError>;
