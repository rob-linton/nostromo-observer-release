//! `flagbridge` — the NOSTROMO Flag Bridge console (library scaffold, S5.1).
//!
//! The console dials **in** to each ship's `bridge` over WireGuard (pinned TLS +
//! a durable `nkc1_` credential minted from a Docking Code), reads the frozen
//! `flag-wire v1` envelope set, and renders every harness as a card. All the UI
//! and pairing code depends on ONE seam — the [`HarnessAdapter`] trait (§9.4.3) —
//! so the same console works over today's `BridgeAdapter`, a co-located
//! `BrokerDirectAdapter`, and the v3 `FleetdAdapter` later.
//!
//! ## What S5.1 ships
//! - [`adapter`]: the `HarnessAdapter` trait and its boundary types, verbatim from §9.4.3.
//! - [`model`]: the fleet model types the adapter produces (identity, summary, roster,
//!   health, pairing record).
//! - [`wire`]: the `flag-wire v1` envelope structs — the frozen set **minus**
//!   `question`/`sub`/`unsub`, which are added when w2's S4.5 lands (bridge emits them).
//! - [`pin`]: the Docking-Code pin check (`sha256(SPKI)[..n] == pin`), structured so a
//!   mismatch aborts **before** any credential leaves the console (`POST /pair`).
//! - [`bridge_adapter`]: `BridgeAdapter`, the only adapter that reaches another host.
//!
//! ## What S5.1 does NOT ship yet (later stages)
//! - Real TLS transport + the pinned-cert wss connector (S5.7 / S4.6 MSRV check). Today the
//!   adapter dials the fake ship over `ws://` / `http://`; the pin-check control flow is in
//!   place and tested via an injected [`pin::CertSource`].
//! - The `flagbridge` server binary, login page, own TLS, systemd unit, port 8930 (S5.3).
//! - The QUESTIONS screen, Slack digest, fleet ranking service (S5.2/S5.5/S6). Card RANKING
//!   and nk1 PREVIEW live as `node --test` JS modules under `viewer/` in a sibling change.

pub mod activity;
pub mod adapter;
pub mod audit;
pub mod bridge_adapter;
pub mod digest;
pub mod flagxo;
pub mod fleet;
pub mod inbox;
pub mod inbox_store;
pub mod model;
pub mod peers;
pub mod pin;
pub mod role;
pub mod screen;
pub mod server;
pub mod store;
pub mod tls;
pub mod wire;

pub use adapter::{
    AdapterCaps, AdapterError, AttachHint, ConnectError, ControlKey, HarnessAdapter, HarnessEvent,
    InputOpts, Origin, PaneRef, Rejection, StreamKind,
};
pub use audit::{payload_blake3, AuditKind, AuditLog, AuditRow};
pub use bridge_adapter::{BackoffConfig, BridgeAdapter, BridgeConfig};
pub use digest::{render_digest, DigestPoster};
pub use fleet::{
    attention_of, controller_pane, derive_health, derive_xo_state, Alert, AlertDiff, AlertKind,
    AttentionTracker, LinkStatus, ShipSignals, WorkerSignal, XoState,
};
pub use inbox::{
    Answer, FleetInbox, InboxTransition, Question, QuestionEvent, QuestionOption, Severity, Status,
};
pub use model::{
    ClientInfo, ConsoleRecord, Health, Identity, LinkPath, PairingRecord, PaneSummary, Scope,
    Summary, UnpairReason, UsageView,
};
pub use pin::{verify_pin, CertSource, PinMismatch};
pub use wire::Envelope;
