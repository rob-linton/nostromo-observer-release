use serde::{Deserialize, Serialize};

/// Session state — derived on read from recent events.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SessionState {
    Starting,
    Idle,
    BusyTool,
    BusyThinking,
    WaitingInput,
    Error,
    Abandoned,
    Ended,
}

impl SessionState {
    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Starting => "starting",
            Self::Idle => "idle",
            Self::BusyTool => "busy_tool",
            Self::BusyThinking => "busy_thinking",
            Self::WaitingInput => "waiting_input",
            Self::Error => "error",
            Self::Abandoned => "abandoned",
            Self::Ended => "ended",
        }
    }
}

/// One row in the `events` table.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Event {
    pub id: i64,
    pub ts: f64,
    pub received_at: f64,
    pub session_id: String,
    pub hook_event: String,
    pub notification_kind: Option<String>,
    pub tool_name: Option<String>,
    pub tool_use_id: Option<String>,
    pub cwd: String,
    pub transcript_path: Option<String>,
    /// Raw JSON as TEXT. Deserialise downstream if needed.
    pub payload: String,
    pub summary: Option<String>,
    pub dedupe_key: String,
}

/// One row in the `sessions` table.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Session {
    pub session_id: String,
    pub cwd: String,
    pub project_name: String,
    pub started_at: f64,
    pub last_event_at: f64,
    pub last_event_id: i64,
    pub ended_at: Option<f64>,
    pub label: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Alert {
    pub id: i64,
    pub ts: f64,
    pub session_id: String,
    pub kind: AlertKind,
    pub trigger_event_id: i64,
    pub acknowledged: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AlertKind {
    WaitingInput,
    Error,
    IdleAfterWait,
}

impl AlertKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::WaitingInput => "waiting_input",
            Self::Error => "error",
            Self::IdleAfterWait => "idle_after_wait",
        }
    }
    pub fn parse(s: &str) -> Option<Self> {
        Some(match s {
            "waiting_input" => Self::WaitingInput,
            "error" => Self::Error,
            "idle_after_wait" => Self::IdleAfterWait,
            _ => return None,
        })
    }
}
