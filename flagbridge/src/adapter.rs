//! The adapter boundary — the only thing the console UI and pairing code depend
//! on (§9.4.3). One trait, three implementations over the programme's life:
//! `BridgeAdapter` (today, the only one that reaches another host),
//! `BrokerDirectAdapter` (co-located / tunnelled to loopback), `FleetdAdapter`
//! (v3; `subscribe()` yields `ActivitySummary`, `input()` maps to SendMessage).

use async_trait::async_trait;
use futures_util::stream::BoxStream;

use crate::model::{
    ClientInfo, ConsoleRecord, Health, Identity, PairingRecord, PaneSummary, Summary, UsageView,
};

/// `<instance_id>/<pane_id>` — pane addressing is never a bare pane id (those are
/// regenerated on re-register) and never the per-host session index (§9.4.3).
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct PaneRef {
    pub instance_id: String,
    pub pane_id: String,
}

impl PaneRef {
    pub fn new(instance_id: impl Into<String>, pane_id: impl Into<String>) -> Self {
        PaneRef {
            instance_id: instance_id.into(),
            pane_id: pane_id.into(),
        }
    }
}

impl std::fmt::Display for PaneRef {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}/{}", self.instance_id, self.pane_id)
    }
}

/// The stream kind carried on `snap`/`out` (§9.4.3). `ActivitySummary` is for
/// fleetd's state-delivered events; `Pty`/`Ndjson` come off the bridge.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StreamKind {
    Pty,
    Ndjson,
    ActivitySummary,
}

impl StreamKind {
    /// Parse the optional `kind` field of a flag-wire `snap`/`out`; the legacy
    /// bridge omits it, so the default is `Pty` (headless is tagged explicitly).
    pub fn parse(s: Option<&str>) -> StreamKind {
        match s {
            Some("ndjson") => StreamKind::Ndjson,
            Some("activity") | Some("activity_summary") => StreamKind::ActivitySummary,
            _ => StreamKind::Pty,
        }
    }
}

/// What `subscribe()` yields. Roster/Identity/Summary/Snap/Out/Bus/Clients/Health
/// (§9.4.3). `question`/`sub`/`unsub` are added when w2's S4.5 freezes flag-wire v1.
#[derive(Clone, Debug)]
pub enum HarnessEvent {
    Roster(Vec<PaneSummary>),
    // Boxed: `Identity`/`Summary` dwarf the byte-stream variants, so an unboxed
    // enum would bloat every `Snap`/`Out`/`Health` event (clippy large_enum_variant).
    Identity(Box<Identity>),
    Summary(Option<Box<Summary>>),
    Snap {
        pane: PaneRef,
        kind: StreamKind,
        seq: u64,
        bytes: Vec<u8>,
    },
    Out {
        pane: PaneRef,
        kind: StreamKind,
        seq: u64,
        bytes: Vec<u8>,
    },
    Bus(serde_json::Value),
    Clients(Vec<ClientInfo>),
    /// This console's OWN identity on the ship's fan-out, from the `whoami` frame the
    /// bridge sends first on every connection. Needed because the console is itself one
    /// of the entries in [`HarnessEvent::Clients`] — without its own id it cannot tell
    /// which row is itself, and S11 would either double-count it or mark the wrong row
    /// "(you)". The original bridge viewer marks "you" the same way (`c.id === myClientId`).
    /// `whoami` is in the frozen flag-wire v1 set, so consuming it is not a wire change.
    Whoami {
        id: u64,
        ip: String,
    },
    Health(Health),
    /// A Fleet-Inbox delta (flag-wire v1). Boxed — a `Question` dwarfs the
    /// byte-stream variants.
    Question {
        event: crate::inbox::QuestionEvent,
        question: Box<crate::inbox::Question>,
    },
    /// The flag-wire link just came UP on a fresh WebSocket (OP-15 B2). The bridge's
    /// `send_initial` answers a new connection with the ship's CURRENT full state —
    /// roster, identity, summary and **every question the ship still holds** — so this
    /// event marks the start of the backfill window: anything raised while the link was
    /// down arrives immediately after it. `generation` counts connections on this
    /// subscription, so a consumer can tell a reconnect from the first connect.
    StreamUp {
        generation: u64,
    },
    /// The ship's own account of its inbox, off the roster frame (OP-15 #348). The
    /// console's own question set is what it has RECEIVED; this is what the ship SAYS is
    /// pending. When they disagree the console is missing something, and can now say so.
    ShipInbox(Box<crate::inbox::ShipInbox>),
    /// A heartbeat round-trip completed (`ping` → `pong`). Distinct from "the socket is
    /// open": a black-holed TCP connection stays open forever and delivers nothing, which
    /// is exactly how a console can sit for 47 minutes rendering a confident `online`
    /// over data it has not refreshed. A `Pong` is proof the ship is ANSWERING.
    Pong {
        rtt_ms: u32,
    },
}

/// Options on an `input()` send. Mirrors the broker `InputBody` (§9.4.2 H7):
/// `submit:true` makes the broker send the separated Enter itself, so a
/// text-then-Enter pair can never be split by a dropped hop.
#[derive(Clone, Copy, Debug, Default)]
pub struct InputOpts {
    pub press_enter: bool,
    pub submit: bool,
    /// The operator's second-arm XO confirm, forwarded to the ship. The ship's bridge
    /// re-runs the XO-confirm gate (`console-auth::authorize_input`), so a controller-pane
    /// write is refused `xo-confirm-required` unless this reaches it — dropping it here (as
    /// the console did before) refuses the operator's typing even though they DID confirm.
    pub confirm: bool,
}

/// The named control keys the console can send. The four core keys (C-c/C-d/esc/enter) plus the
/// editing keys the "type into the selected tile" path needs (backspace/tab/arrows). All map to a
/// bridge `NamedKey` wire token (`console-auth::body`), which the bridge turns into a fixed,
/// audited byte sequence — the console never sends a raw escape.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ControlKey {
    CtrlC,
    CtrlD,
    Esc,
    Enter,
    Backspace,
    Tab,
    Up,
    Down,
    Left,
    Right,
    // Fuller terminal fidelity for the console home (PR-B). Each wire token below is one the bridge's
    // `NamedKey` accepts (kebab-case + the c-* renames), so the closed audited set holds end-to-end.
    Home,
    End,
    CtrlA,
    CtrlE,
    CtrlK,
    CtrlU,
    Newline,
    AltEnter,
}

impl ControlKey {
    /// The wire token the bridge's `NamedKey` accepts.
    pub fn wire(&self) -> &'static str {
        match self {
            ControlKey::CtrlC => "C-c",
            ControlKey::CtrlD => "C-d",
            ControlKey::Esc => "esc",
            ControlKey::Enter => "enter",
            ControlKey::Backspace => "backspace",
            ControlKey::Tab => "tab",
            ControlKey::Up => "up",
            ControlKey::Down => "down",
            ControlKey::Left => "left",
            ControlKey::Right => "right",
            ControlKey::Home => "home",
            ControlKey::End => "end",
            ControlKey::CtrlA => "c-a",
            ControlKey::CtrlE => "c-e",
            ControlKey::CtrlK => "c-k",
            ControlKey::CtrlU => "c-u",
            ControlKey::Newline => "newline",
            ControlKey::AltEnter => "alt-enter",
        }
    }
}

/// The attribution of a send. The bridge re-stamps `origin` server-side from the
/// authenticated peer record and drops any client-supplied value (§9.8 T18); the
/// console passes it for its own audit row only.
#[derive(Clone, Debug)]
pub struct Origin {
    pub kind: OriginKind,
    pub client_id: Option<String>,
    pub label: Option<String>,
    pub ip: Option<String>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum OriginKind {
    Human,
    Agent,
    System,
}

/// How the console should surface a pane (§9.4.3). `Inline` = we render the
/// stream ourselves; `External` = hand the operator a link/command (fleetd
/// `claude attach <id>` / Remote Control, which have no byte API).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum AttachHint {
    Inline,
    External { url_or_command: String },
}

/// What an adapter supports, so the UI can hide affordances it cannot serve.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AdapterCaps {
    pub can_input: bool,
    pub can_control: bool,
    pub can_pair: bool,
    pub stream_kinds: Vec<StreamKind>,
}

/// Slot counts (§9.4.2 H1 slot counts / H6). Minimal for S5.1.
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub struct SlotsView {
    #[serde(default)]
    pub total: u32,
    #[serde(default)]
    pub filled: u32,
    #[serde(default)]
    pub hidden: u32,
}

// ---- errors -----------------------------------------------------------------

/// A `connect()` failure. `PinMismatch` is returned **before** any credential is
/// sent to the server (§9.5 "abort on mismatch, nothing sent").
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum ConnectError {
    #[error("harness identity mismatch, nothing sent")]
    PinMismatch,
    #[error("unauthorized (credential revoked or unknown)")]
    Unauthorized,
    #[error("cred-bound-elsewhere: {0}")]
    BoundElsewhere(String),
    #[error("cred-expired")]
    Expired,
    #[error("transport: {0}")]
    Transport(String),
    #[error("decode: {0}")]
    Decode(String),
}

/// A read-path failure that is not itself a link-health signal.
#[derive(Debug, thiserror::Error)]
pub enum AdapterError {
    #[error("not connected")]
    NotConnected,
    #[error("unauthorized")]
    Unauthorized,
    #[error("transport: {0}")]
    Transport(String),
    #[error("decode: {0}")]
    Decode(String),
}

/// A server-side guard rejection on a write. Mirrors the broker's guard reason
/// strings (frozen — §7 wire freeze), plus the console-era additions.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum Rejection {
    #[error("role")]
    Role,
    #[error("inactive-controller")]
    InactiveController,
    #[error("paused")]
    Paused,
    #[error("user-active")]
    UserActive,
    #[error("console-active")]
    ConsoleActive,
    #[error("ready=false")]
    NotReady,
    /// The credential is `view` scope; a control write is refused (S4.2 console-auth).
    #[error("view-scope")]
    ViewScope,
    #[error("outside-control-window")]
    OutsideControlWindow,
    /// Typing into the XO needs the second-arm confirm (`confirm:true`).
    #[error("xo-confirm-required")]
    XoConfirmRequired,
    /// The bridge's peer cache is stale (broker unreachable) — Degraded, not a revoke.
    #[error("broker-unreachable")]
    BrokerUnreachable,
    #[error("byte-whitelist")]
    ByteWhitelist,
    #[error("unauthorized")]
    Unauthorized,
    #[error("unconfirmed, check the pane")]
    Unconfirmed,
    #[error("transport: {0}")]
    Transport(String),
}

/// The console-facing adapter seam (§9.4.3). `Send + Sync` so it lives behind
/// `Box<dyn HarnessAdapter>` in the fleet model; `async_trait` boxes the futures
/// so the trait is object-safe.
#[async_trait]
pub trait HarnessAdapter: Send + Sync {
    /// TLS pin check + auth. On a pin mismatch this returns `ConnectError::PinMismatch`
    /// having sent NOTHING to the server (the credential never leaves the console).
    async fn connect(&self, rec: &PairingRecord) -> Result<(), ConnectError>;

    /// Must work even when no pane is readable (§9.4.3): identity is the ship's
    /// name/host, independent of any controller pane being up.
    async fn identity(&self) -> Result<Identity, AdapterError>;

    async fn summary(&self) -> Result<Option<Summary>, AdapterError>;

    async fn roster(&self) -> Result<Vec<PaneSummary>, AdapterError>;

    /// The live event stream. Reconnects with backoff, dedupes `out` frames by
    /// seq, and yields `Health(Unpaired)` then ends on a 401 (no silent retry).
    fn subscribe(&self, panes: &[PaneRef]) -> BoxStream<'static, HarnessEvent>;

    async fn input(&self, pane: &PaneRef, text: &str, opts: InputOpts) -> Result<(), Rejection>;

    /// Send a named control key. `confirm` is the operator's second-arm XO confirm,
    /// forwarded to the ship — same reason as [`InputOpts::confirm`]: a named key
    /// (⏎/esc/C-c/…) into a controller pane is gated `xo-confirm-required` on the ship
    /// unless it reaches the bridge.
    async fn control(
        &self,
        pane: &PaneRef,
        key: ControlKey,
        origin: Origin,
        confirm: bool,
    ) -> Result<(), Rejection>;

    async fn set_paused(&self, pane: &PaneRef, paused: bool) -> Result<(), Rejection>;

    /// Answer a Fleet-Inbox question (control scope) — the S5.5 SEND write path
    /// (§9.6.1). POSTs to the bridge's `/api/questions/:id/answer`; the bridge stamps
    /// `by: console:<label>` server-side and runs the scope gate (a `view` credential
    /// is refused [`Rejection::ViewScope`]).
    async fn answer_question(
        &self,
        id: &str,
        text: &str,
        option_key: Option<u8>,
    ) -> Result<(), Rejection>;

    async fn scrollback(&self, pane: &PaneRef, lines: u32) -> Result<String, AdapterError>;

    async fn usage(&self) -> Result<Option<UsageView>, AdapterError>;

    /// ACTIVATE an account on the ship — the console usage CONTROL path (§9.8 accounts panel
    /// PR2, control scope). POSTs to the bridge `/api/usage/swap {label}`; the bridge scope-gates
    /// it (a `view` credential is refused [`Rejection::ViewScope`]) and resolves the LABEL to the
    /// account uuid server-side — the console never holds or sends the uuid. NO credential
    /// crosses the wire; the body is only "swap to <label>".
    async fn usage_swap(&self, label: &str) -> Result<(), Rejection>;

    /// Toggle the ship's auto-swap between AUTO and MANUAL (§9.8, control scope). POSTs to the
    /// bridge `/api/usage/autoswap {enabled}`; same scope gate as [`Self::usage_swap`].
    async fn usage_autoswap(&self, enabled: bool) -> Result<(), Rejection>;

    async fn slots(&self) -> Result<Option<SlotsView>, AdapterError>;

    /// The ship's paired-console list (`GET /api/pairing/clients/active`) for the
    /// DOCK / SETTINGS screens (§9.7). Read-only: the console cannot revoke — that is
    /// a ship-side action (the DOCKING panel / `POST /pairing/keys`).
    async fn list_consoles(&self) -> Result<Vec<ConsoleRecord>, AdapterError>;

    fn attach_hint(&self, pane: &PaneRef) -> AttachHint;

    fn capabilities(&self) -> AdapterCaps;
}
